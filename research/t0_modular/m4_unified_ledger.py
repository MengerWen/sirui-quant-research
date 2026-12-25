"""M4：统一单路径逐股净头寸 T+1 动态账簿与集中对冲底仓生成器。

根治要点：
1. 唯一一套账簿执行内核，彻底消灭预热与终考双轨脑裂；
2. 统一对称 sell_first_mode：绝不随 f_fut 切换而偷改买先权限或涨停准备金规则，
   明确区分 ALL_MKT_90_SPOT_10_CASH（90% 现货 + 10% 自由现金）与 ALL_MKT_100_SPOT_0_CASH（100% 现货 + 0 现金）；
3. 逐股日内净头寸内生对冲（Internal Cross-Side Netting）：
   买先多头遇反向卖先信号直接平今对冲并释放资金；卖先空头遇反向买先信号优先买回平仓并释放涨停准备金；
4. T+1 可卖老仓跨期影子价格 lambda_{i,t}：随剩余时段单调递减，保留老仓子弹给高确信度信号；
5. 300-500 只高 T0 容量集中对冲底仓（月末 <= T-1 事前选股、行业/市值约束、5%-10% 接力现金与期指对冲）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import heapq
import math
from typing import Any, Mapping, Sequence

import numpy as np

from .contracts import (
    ALL_MKT_90_SPOT_10_CASH,
    ALL_MKT_100_SPOT_0_CASH,
    CONCENTRATED_CAPACITY_BASKET,
    CLOSE_FORCE_EXIT_NS,
    DEFAULT_RECEIPT_DELAY_NS,
    EQUITY_CONSERVATION_TOL_RMB,
    FEE_ROUNDTRIP_BP,
    INITIAL_EQUITY_RMB,
    MINUTE_NS,
    RuntimeInvocationLedger,
    Side,
    compute_tick_burden_bp,
)


@dataclass(frozen=True)
class LedgerIntentOrder:
    """传入统一账簿 M4 的标准化单笔意图单。"""

    order_id: int
    date: str
    decision_ns: int
    code_idx: int
    board_label: str
    side: Side
    notional_rmb: float
    mid_px: float
    limit_up_px: float
    limit_down_px: float
    expected_net_edge_bp: float
    realized_mid_gross_bp: float  # 纯中价方向毛利（未扣点差、冲击与税费）
    entry_slip_bp: float  # 入场真实滑点
    exit_slip_bp: float  # 平仓真实滑点
    fee_bp: float = FEE_ROUNDTRIP_BP
    exit_ns: int = 0
    is_exit_locked: bool = False
    f5_tail_loss_bp: float = 0.0
    is_defensive_exit: bool = False
    continuation_lcb_bp: float | None = None
    session_bucket: str = "09:30-09:45(早盘开盘)"
    price_tick_tier: str = "5-20元(中跳负)"
    exec_mode: str = "active_sweep"
    intent_weight: float = 1.0  # 全意图分母权重（被动未成交按 D04 折算保留）


@dataclass(frozen=True)
class SettledTradeRecord:
    """账簿逐笔结算记录（严格匿名，无 6 位证券代码）。"""

    order_id: int
    date: str
    decision_ns: int
    code_idx: int
    board_label: str
    side: Side
    notional_rmb: float
    gross_mid_bp: float
    entry_slip_bp: float
    exit_slip_bp: float
    fee_bp: float
    f5_tail_loss_bp: float
    net_trade_bp: float
    net_pnl_rmb: float
    account_net_bp: float
    is_internal_netting: bool
    is_exit_locked: bool
    session_bucket: str
    price_tick_tier: str
    exec_mode: str


@dataclass(frozen=True)
class RejectedOrderRecord:
    order_id: int
    date: str
    decision_ns: int
    code_idx: int
    board_label: str
    side: Side
    reason: str
    expected_net_edge_bp: float
    gross_mid_bp: float


@dataclass
class OpenLeg:
    """单笔日内在途敞口腿，显式绑定本金、额外涨停准备金、计划退出时刻与锁板状态，严防双倍释放。"""

    order_id: int
    side: Side
    notional_rmb: float
    extra_lock_rmb: float
    planned_exit_ns: int
    is_exit_locked: bool = False
    released: bool = False


@dataclass
class StockInventoryState:
    """逐股 T+1 实时库存与日内敞口队列。"""

    old_sellable_rmb: float
    intraday_bought_locked_rmb: float = 0.0
    active_buy_legs: list[OpenLeg] = field(default_factory=list)
    active_sell_legs: list[OpenLeg] = field(default_factory=list)

    @property
    def open_buy_first_rmb(self) -> float:
        return sum(
            lg.notional_rmb
            for lg in self.active_buy_legs
            if not lg.released and not lg.is_exit_locked and lg.notional_rmb > 1e-6
        )

    @property
    def open_sell_first_rmb(self) -> float:
        return sum(
            lg.notional_rmb
            for lg in self.active_sell_legs
            if not lg.released and not lg.is_exit_locked and lg.notional_rmb > 1e-6
        )

    @property
    def reserved_limit_up_rmb(self) -> float:
        return sum(
            (lg.notional_rmb + lg.extra_lock_rmb)
            for lg in self.active_sell_legs
            if not lg.released and lg.notional_rmb > 1e-6
        )


@dataclass(frozen=True)
class PortfolioConfig:
    """统一底仓与资金配置（严禁绑定不对称 sell_first_mode）。"""

    template_name: str
    initial_equity_rmb: float = INITIAL_EQUITY_RMB
    spot_weight: float = 0.90
    free_cash_weight: float = 0.10
    futures_im_weight: float = 0.0  # 仅决定期指保证金占用与 Beta 对冲，绝不篡改 T0 交易权限
    f_fut: float = 0.0
    receipt_delay_ns: int = DEFAULT_RECEIPT_DELAY_NS
    enable_internal_netting: bool = True
    enable_t1_shadow_price: bool = True
    shadow_price_max_bp: float = 6.0  # 开盘初期老仓稀缺期权溢价上限（收盘前衰减至 0）
    limit_up_reserve_ratio: float = 1.12  # 卖出后按涨停价锁定买回准备金系数（20% 板按个股涨停价动态放大）
    fee_rate_one_way: float = 0.00034

    def __post_init__(self) -> None:
        total_w = self.spot_weight + self.free_cash_weight + self.futures_im_weight
        if abs(total_w - 1.0) > 1e-6:
            raise ValueError(f"资金权重之和必须为 1.0，实际={total_w:.6f}")


def make_standard_portfolio_config(
    template_name: str,
    *,
    f_fut: float = 0.0,
    enable_internal_netting: bool = True,
    enable_t1_shadow_price: bool = True,
) -> PortfolioConfig:
    """创建明确命名、对称交易规则的标准底仓模板。"""
    if template_name == ALL_MKT_100_SPOT_0_CASH:
        if f_fut != 0.0:
            raise ValueError("ALL_MKT_100_SPOT_0_CASH 要求 f_fut=0.0")
        return PortfolioConfig(
            template_name=template_name,
            spot_weight=1.0,
            free_cash_weight=0.0,
            futures_im_weight=0.0,
            f_fut=0.0,
            enable_internal_netting=enable_internal_netting,
            enable_t1_shadow_price=enable_t1_shadow_price,
        )
    if template_name == ALL_MKT_90_SPOT_10_CASH:
        # 不管 f_fut 是否为 0，保持相同的自由现金缓冲与对称双边规则，消除权限混淆
        im_w = min(0.15, max(0.0, float(f_fut) * 0.15))
        spot_w = 0.90 - im_w * 0.5
        cash_w = 1.0 - spot_w - im_w
        return PortfolioConfig(
            template_name=template_name,
            spot_weight=spot_w,
            free_cash_weight=cash_w,
            futures_im_weight=im_w,
            f_fut=float(f_fut),
            enable_internal_netting=enable_internal_netting,
            enable_t1_shadow_price=enable_t1_shadow_price,
        )
    if template_name == CONCENTRATED_CAPACITY_BASKET:
        # 集中 300-500 高 T0 容量篮子：90%-95% 现货 + 5%-10% 自由现金，或配 IM/IC 保证金
        im_w = min(0.15, max(0.0, float(f_fut) * 0.15))
        cash_w = 0.08 if im_w == 0.0 else max(0.05, 0.10 - im_w * 0.25)
        spot_w = 1.0 - cash_w - im_w
        return PortfolioConfig(
            template_name=template_name,
            spot_weight=spot_w,
            free_cash_weight=cash_w,
            futures_im_weight=im_w,
            f_fut=float(f_fut),
            enable_internal_netting=enable_internal_netting,
            enable_t1_shadow_price=enable_t1_shadow_price,
        )
    raise ValueError(f"未知底仓模板: {template_name}")


def compute_t1_shadow_price_bp(
    decision_ns: int,
    *,
    max_shadow_bp: float = 6.0,
    remaining_signal_rate: float = 1.0,
    runtime_ledger: RuntimeInvocationLedger | None = None,
) -> float:
    """计算 T+1 可卖老仓的跨期机会成本影子价格 lambda_{i,t}（收盘临近单调归零）。"""
    rem_ns = max(0, CLOSE_FORCE_EXIT_NS - int(decision_ns))
    # 一天约 4 小时连续竞价 (240 min)
    frac = min(1.0, float(rem_ns) / float(240 * MINUTE_NS))
    lam = float(max_shadow_bp) * math.sqrt(frac) * min(1.5, max(0.25, float(remaining_signal_rate)))
    if runtime_ledger is not None:
        runtime_ledger.record("t1_shadow_price_lambda", lam)
    return lam


def build_concentrated_capacity_basket_weights(
    *,
    code_indices: np.ndarray,
    prior_vol_bp: np.ndarray,
    prior_depth_rmb: np.ndarray,
    prior_mid_px: np.ndarray,
    prior_lock_rate: np.ndarray,
    industry_ids: np.ndarray | None = None,
    top_k: int = 400,
    max_single_weight: float = 0.008,
    max_industry_weight: float = 0.15,
) -> dict[int, float]:
    """严格基于月末 <= T-1 事前数据构建 300-500 只高 T0 容量集中对冲底仓权重。"""
    n = len(code_indices)
    if n == 0:
        return {}
    k = max(1, min(int(top_k), n))
    tau_bp = np.asarray(compute_tick_burden_bp(prior_mid_px), dtype=np.float64)
    vol = np.maximum(1.0, np.nan_to_num(prior_vol_bp, nan=1.0))
    depth = np.maximum(1.0, np.nan_to_num(prior_depth_rmb, nan=1.0))
    lock_pen = np.clip(1.0 - 4.0 * np.nan_to_num(prior_lock_rate, nan=0.05), 0.1, 1.0)
    tick_pen = 1.0 / np.maximum(1.0, tau_bp / 5.0)
    # 综合容量得分：高日内特质波动 x 厚盘口深度(开方降敏) x 低跳数负担 x 低锁板率
    score = vol * np.sqrt(depth) * tick_pen * lock_pen
    order = np.argsort(-score, kind="mergesort")

    ind_arr = np.zeros(n, dtype=np.int64) if industry_ids is None else np.asarray(industry_ids, dtype=np.int64)
    chosen: list[int] = []
    ind_cnt: dict[int, int] = {}
    max_ind_cnt = max(1, int(math.floor(max_industry_weight * float(k))))
    for pos in order:
        if len(chosen) >= k:
            break
        ind = int(ind_arr[pos])
        if ind_cnt.get(ind, 0) >= max_ind_cnt:
            continue
        chosen.append(int(pos))
        ind_cnt[ind] = ind_cnt.get(ind, 0) + 1
    if len(chosen) < k:
        chosen_set = set(chosen)
        for pos in order:
            if len(chosen) >= k:
                break
            if int(pos) not in chosen_set:
                chosen.append(int(pos))

    raw_w = np.maximum(1e-6, score[chosen])
    w = raw_w / float(np.sum(raw_w))
    # 迭代裁剪单票上限
    for _ in range(5):
        over = w > max_single_weight
        if not np.any(over):
            break
        excess = float(np.sum(w[over] - max_single_weight))
        w[over] = max_single_weight
        under = ~over
        if np.any(under):
            w[under] += excess * (w[under] / float(np.sum(w[under])))
    w = w / float(np.sum(w))
    return {int(code_indices[pos]): float(wt) for pos, wt in zip(chosen, w)}


@dataclass
class LedgerRunResult:
    template_name: str
    f_fut: float
    dates: list[str]
    daily_pure_t0_net_bp: list[float]
    daily_turnover_pct: list[float]
    settled_trades: list[SettledTradeRecord]
    rejected_orders: list[RejectedOrderRecord]
    internal_netting_count: int
    shadow_price_reject_count: int
    cash_reject_count: int
    inventory_reject_count: int
    max_conservation_err_rmb: float
    mean_pure_t0_net_bp: float
    sum_pure_t0_net_bp: float
    runtime_invocations: dict[str, dict[str, Any]] = field(default_factory=dict)


def run_unified_t1_ledger(
    *,
    orders: Sequence[LedgerIntentOrder],
    dates: Sequence[str],
    base_weights: Mapping[int, float],
    config: PortfolioConfig,
    base_weights_by_date: Mapping[str, Mapping[int, float]] | None = None,
    runtime_ledger: RuntimeInvocationLedger | None = None,
) -> LedgerRunResult:
    """统一单路径执行逐日逐笔 T+1 动态账簿结算与守恒断言。"""
    equity = float(config.initial_equity_rmb)
    spot_total_rmb = equity * float(config.spot_weight)
    base_free_cash = equity * float(config.free_cash_weight)

    orders_by_day: dict[str, list[LedgerIntentOrder]] = {}
    for o in orders:
        orders_by_day.setdefault(o.date, []).append(o)
    for d in orders_by_day:
        orders_by_day[d].sort(key=lambda x: (x.decision_ns, x.order_id))

    daily_bp: list[float] = []
    daily_to_pct: list[float] = []
    settled: list[SettledTradeRecord] = []
    rejected: list[RejectedOrderRecord] = []
    internal_net_cnt = 0
    shadow_rej_cnt = 0
    cash_rej_cnt = 0
    inv_rej_cnt = 0
    max_cons_err = 0.0

    for day in dates:
        free_cash = base_free_cash
        reserved_cash = 0.0
        pending_cash_releases: list[tuple[int, float]] = []  # (release_ns, amount_rmb)
        expiry_heap: list[tuple[int, int, int, OpenLeg]] = []  # (planned_exit_ns, seq_id, code_idx, leg)
        heap_seq = 0
        day_weights = base_weights_by_date.get(day, base_weights) if base_weights_by_date is not None else base_weights
        inv_map: dict[int, StockInventoryState] = {
            int(c): StockInventoryState(old_sellable_rmb=spot_total_rmb * float(w))
            for c, w in day_weights.items()
        }
        day_pnl_rmb = 0.0
        day_gross_rmb = 0.0
        day_entry_slip_rmb = 0.0
        day_exit_slip_rmb = 0.0
        day_fee_rmb = 0.0
        day_tail_rmb = 0.0
        day_notional_rmb = 0.0
        total_cash_released_ledger = 0.0
        total_cash_committed_ledger = 0.0

        day_orders = orders_by_day.get(day, [])
        for o in day_orders:
            # 1) 基于最小堆 O(log N) 结清已到期在途腿；锁板未平仓腿严禁盘中释放回款！
            while expiry_heap and expiry_heap[0][0] <= o.decision_ns:
                exp_ns, _sq, c_pop, lg = heapq.heappop(expiry_heap)
                if lg.released or lg.is_exit_locked:
                    continue
                if lg.side == Side.BUY_FIRST:
                    if lg.notional_rmb > 1e-6:
                        pending_cash_releases.append((exp_ns + config.receipt_delay_ns, lg.notional_rmb))
                    lg.notional_rmb = 0.0
                    lg.released = True
                    st_p = inv_map.get(c_pop)
                    if st_p is not None and len(st_p.active_buy_legs) > 8:
                        st_p.active_buy_legs = [x for x in st_p.active_buy_legs if not x.released]
                else:
                    if lg.extra_lock_rmb > 1e-6:
                        pending_cash_releases.append((exp_ns + config.receipt_delay_ns, lg.extra_lock_rmb))
                    reserved_cash -= (lg.notional_rmb + lg.extra_lock_rmb)
                    lg.notional_rmb = 0.0
                    lg.extra_lock_rmb = 0.0
                    lg.released = True
                    st_p = inv_map.get(c_pop)
                    if st_p is not None and len(st_p.active_sell_legs) > 8:
                        st_p.active_sell_legs = [x for x in st_p.active_sell_legs if not x.released]

            # 2) 释放已过回执延迟（>= 50ms）的平仓回款
            still_pending: list[tuple[int, float]] = []
            for rel_ns, amt in pending_cash_releases:
                if rel_ns <= o.decision_ns:
                    free_cash += amt
                    total_cash_released_ledger += amt
                else:
                    still_pending.append((rel_ns, amt))
            pending_cash_releases = still_pending

            st = inv_map.get(o.code_idx)
            if st is None:
                st = StockInventoryState(old_sellable_rmb=0.0)
                inv_map[o.code_idx] = st

            notional = float(o.notional_rmb)
            if notional <= 0.0:
                continue

            # 3) 精确拆分内生对冲量 matched_rmb 与剩余新开仓量 residual_rmb（严禁对未扣老仓/未锁资金敞口记账！）
            matched_rmb = 0.0
            if config.enable_internal_netting:
                if o.side == Side.SELL_FIRST:
                    matched_rmb = min(st.open_buy_first_rmb, notional)
                else:
                    matched_rmb = min(st.open_sell_first_rmb, notional)
            residual_rmb = max(0.0, notional - matched_rmb)

            # 4) 仅对 residual_rmb 执行对称 T+1 股份、影子价格与涨停准备金校验
            planned_exit = max(o.decision_ns + 1, int(o.exit_ns) if o.exit_ns else (o.decision_ns + 5 * MINUTE_NS))
            residual_committed = False
            residual_rej_reason: str | None = None
            if residual_rmb > 1e-6:
                if o.side == Side.BUY_FIRST:
                    if free_cash + 1e-6 < residual_rmb:
                        cash_rej_cnt += 1
                        residual_rej_reason = "insufficient_free_cash"
                    else:
                        free_cash -= residual_rmb
                        total_cash_committed_ledger += residual_rmb
                        st.intraday_bought_locked_rmb += residual_rmb
                        new_lg = OpenLeg(
                            order_id=o.order_id,
                            side=Side.BUY_FIRST,
                            notional_rmb=residual_rmb,
                            extra_lock_rmb=0.0,
                            planned_exit_ns=planned_exit,
                            is_exit_locked=bool(o.is_exit_locked),
                        )
                        st.active_buy_legs.append(new_lg)
                        heap_seq += 1
                        heapq.heappush(expiry_heap, (planned_exit, heap_seq, o.code_idx, new_lg))
                        residual_committed = True
                else:
                    if st.old_sellable_rmb + 1e-6 < residual_rmb:
                        inv_rej_cnt += 1
                        residual_rej_reason = "insufficient_old_inventory"
                    elif config.enable_t1_shadow_price and o.expected_net_edge_bp < compute_t1_shadow_price_bp(
                        o.decision_ns, max_shadow_bp=config.shadow_price_max_bp, runtime_ledger=runtime_ledger
                    ):
                        shadow_rej_cnt += 1
                        residual_rej_reason = "below_t1_shadow_price"
                    else:
                        if (
                            math.isfinite(o.limit_up_px)
                            and math.isfinite(o.mid_px)
                            and o.mid_px > 0.0
                            and 0.0 < o.limit_up_px <= o.mid_px * 1.5
                        ):
                            lu_mult = max(1.0, (o.limit_up_px / o.mid_px) * (1.0 + config.fee_rate_one_way))
                        elif math.isfinite(o.limit_up_px) and math.isfinite(o.mid_px) and o.mid_px > 0.0 and o.limit_up_px > o.mid_px * 1.5:
                            # 无涨跌幅新股日封顶按保守 1.24 倍预留准备金
                            lu_mult = 1.24
                        else:
                            lu_mult = config.limit_up_reserve_ratio
                        extra_lock = residual_rmb * (lu_mult - 1.0)
                        if free_cash + 1e-6 < extra_lock:
                            cash_rej_cnt += 1
                            residual_rej_reason = "insufficient_limit_up_reserve"
                        else:
                            st.old_sellable_rmb -= residual_rmb
                            free_cash -= extra_lock
                            total_cash_committed_ledger += extra_lock
                            reserved_cash += residual_rmb + extra_lock
                            new_lg = OpenLeg(
                                order_id=o.order_id,
                                side=Side.SELL_FIRST,
                                notional_rmb=residual_rmb,
                                extra_lock_rmb=extra_lock,
                                planned_exit_ns=planned_exit,
                                is_exit_locked=bool(o.is_exit_locked),
                            )
                            st.active_sell_legs.append(new_lg)
                            heap_seq += 1
                            heapq.heappush(expiry_heap, (planned_exit, heap_seq, o.code_idx, new_lg))
                            residual_committed = True

            if residual_rej_reason is not None and matched_rmb <= 1e-6:
                rejected.append(
                    RejectedOrderRecord(
                        order_id=o.order_id,
                        date=day,
                        decision_ns=o.decision_ns,
                        code_idx=o.code_idx,
                        board_label=o.board_label,
                        side=o.side,
                        reason=residual_rej_reason,
                        expected_net_edge_bp=o.expected_net_edge_bp,
                        gross_mid_bp=o.realized_mid_gross_bp,
                    )
                )
                continue
            if residual_rej_reason is not None and matched_rmb > 1e-6:
                rejected.append(
                    RejectedOrderRecord(
                        order_id=o.order_id,
                        date=day,
                        decision_ns=o.decision_ns,
                        code_idx=o.code_idx,
                        board_label=o.board_label,
                        side=o.side,
                        reason=f"residual_{residual_rej_reason}",
                        expected_net_edge_bp=o.expected_net_edge_bp,
                        gross_mid_bp=o.realized_mid_gross_bp,
                    )
                )

            # 5) 实际消减可对冲未锁板反向腿并安排唯一一次回款释放
            is_internal_net = False
            if matched_rmb > 1e-6:
                rem_to_close = matched_rmb
                if o.side == Side.SELL_FIRST:
                    released_now = 0.0
                    for lg in st.active_buy_legs:
                        if rem_to_close <= 1e-6:
                            break
                        if lg.released or lg.is_exit_locked or lg.notional_rmb <= 1e-6:
                            continue
                        take = min(lg.notional_rmb, rem_to_close)
                        lg.notional_rmb -= take
                        rem_to_close -= take
                        released_now += take
                        if lg.notional_rmb <= 1e-6:
                            lg.released = True
                    st.active_buy_legs = [x for x in st.active_buy_legs if not x.released]
                    if released_now > 1e-6:
                        pending_cash_releases.append((o.decision_ns + config.receipt_delay_ns, released_now))
                else:
                    released_extra = 0.0
                    for lg in st.active_sell_legs:
                        if rem_to_close <= 1e-6:
                            break
                        if lg.released or lg.is_exit_locked or lg.notional_rmb <= 1e-6:
                            continue
                        take = min(lg.notional_rmb, rem_to_close)
                        frac = take / max(1e-6, lg.notional_rmb)
                        ext_rel = lg.extra_lock_rmb * frac
                        lg.notional_rmb -= take
                        lg.extra_lock_rmb -= ext_rel
                        reserved_cash -= (take + ext_rel)
                        rem_to_close -= take
                        released_extra += ext_rel
                        if lg.notional_rmb <= 1e-6:
                            lg.released = True
                    st.active_sell_legs = [x for x in st.active_sell_legs if not x.released]
                    if released_extra > 1e-6:
                        pending_cash_releases.append((o.decision_ns + config.receipt_delay_ns, released_extra))
                is_internal_net = True
                internal_net_cnt += 1

            exec_notional = matched_rmb + (residual_rmb if residual_committed else 0.0)
            if exec_notional <= 1e-6:
                continue

            # 精确盈亏恒等式：净利严格按实占资金成交额 exec_notional 计量（零裸敞口记账）
            gross_rmb = exec_notional * (float(o.realized_mid_gross_bp) * 1e-4)
            en_slip_rmb = exec_notional * (float(o.entry_slip_bp) * 1e-4)
            ex_slip_rmb = exec_notional * (float(o.exit_slip_bp) * 1e-4)
            fee_rmb = exec_notional * (float(o.fee_bp) * 1e-4)
            tail_rmb = exec_notional * (float(o.f5_tail_loss_bp) * 1e-4)
            net_rmb = gross_rmb - en_slip_rmb - ex_slip_rmb - fee_rmb - tail_rmb
            net_bp_trade = (
                float(o.realized_mid_gross_bp)
                - float(o.entry_slip_bp)
                - float(o.exit_slip_bp)
                - float(o.fee_bp)
                - float(o.f5_tail_loss_bp)
            )
            acct_bp = (net_rmb / equity) * 1e4

            day_gross_rmb += gross_rmb
            day_entry_slip_rmb += en_slip_rmb
            day_exit_slip_rmb += ex_slip_rmb
            day_fee_rmb += fee_rmb
            day_tail_rmb += tail_rmb
            day_pnl_rmb += net_rmb
            day_notional_rmb += exec_notional

            settled.append(
                SettledTradeRecord(
                    order_id=o.order_id,
                    date=day,
                    decision_ns=o.decision_ns,
                    code_idx=o.code_idx,
                    board_label=o.board_label,
                    side=o.side,
                    notional_rmb=exec_notional,
                    gross_mid_bp=float(o.realized_mid_gross_bp),
                    entry_slip_bp=float(o.entry_slip_bp),
                    exit_slip_bp=float(o.exit_slip_bp),
                    fee_bp=float(o.fee_bp),
                    f5_tail_loss_bp=float(o.f5_tail_loss_bp),
                    net_trade_bp=net_bp_trade,
                    net_pnl_rmb=net_rmb,
                    account_net_bp=acct_bp,
                    is_internal_netting=is_internal_net,
                    is_exit_locked=bool(o.is_exit_locked),
                    session_bucket=o.session_bucket,
                    price_tick_tier=o.price_tick_tier,
                    exec_mode=o.exec_mode,
                )
            )

        # 日终结算全部未释放的在途本金、锁板敞口与待回款，硬断言资金与准备金守恒
        for st_any in inv_map.values():
            for lg in st_any.active_buy_legs:
                if not lg.released:
                    free_cash += lg.notional_rmb
                    total_cash_released_ledger += lg.notional_rmb
                    lg.released = True
            for lg in st_any.active_sell_legs:
                if not lg.released:
                    free_cash += lg.extra_lock_rmb
                    total_cash_released_ledger += lg.extra_lock_rmb
                    reserved_cash -= (lg.notional_rmb + lg.extra_lock_rmb)
                    lg.released = True
        for _rel_ns, amt in pending_cash_releases:
            free_cash += amt
            total_cash_released_ledger += amt
        cash_roundtrip_err = abs(free_cash - base_free_cash)
        commit_rel_err = abs(total_cash_committed_ledger - total_cash_released_ledger)
        reserved_err = abs(reserved_cash)
        reconciled_pnl = day_gross_rmb - day_entry_slip_rmb - day_exit_slip_rmb - day_fee_rmb - day_tail_rmb
        cons_err = max(abs(day_pnl_rmb - reconciled_pnl), cash_roundtrip_err, commit_rel_err, reserved_err)
        max_cons_err = max(max_cons_err, cons_err)
        if cons_err > EQUITY_CONSERVATION_TOL_RMB:
            raise AssertionError(
                f"资金守恒误差越界 ({day}): pnl_err={abs(day_pnl_rmb - reconciled_pnl):.3e}, "
                f"cash_rt_err={cash_roundtrip_err:.3e}, commit_rel_err={commit_rel_err:.3e}, "
                f"reserved_err={reserved_err:.3e}"
            )

        daily_bp.append((day_pnl_rmb / equity) * 1e4)
        daily_to_pct.append((day_notional_rmb / equity) * 100.0)

    sum_bp = float(sum(daily_bp))
    mean_bp = sum_bp / max(1, len(daily_bp))
    return LedgerRunResult(
        template_name=config.template_name,
        f_fut=float(config.f_fut),
        dates=list(dates),
        daily_pure_t0_net_bp=daily_bp,
        daily_turnover_pct=daily_to_pct,
        settled_trades=settled,
        rejected_orders=rejected,
        internal_netting_count=internal_net_cnt,
        shadow_price_reject_count=shadow_rej_cnt,
        cash_reject_count=cash_rej_cnt,
        inventory_reject_count=inv_rej_cnt,
        max_conservation_err_rmb=max_cons_err,
        mean_pure_t0_net_bp=mean_bp,
        sum_pure_t0_net_bp=sum_bp,
        runtime_invocations=(runtime_ledger.summary() if runtime_ledger is not None else {}),
    )
