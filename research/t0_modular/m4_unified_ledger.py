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

from dataclasses import dataclass, field, replace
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
    unseal_date: str = ""  # 锁板腿跨日结转解锁交易日（YYYY-MM-DD；"" 表示当日释放）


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
    unseal_date: str = ""
    entry_mid_px: float = 0.0
    gross_mid_bp: float = 0.0
    entry_slip_bp: float = 0.0
    exit_slip_bp: float = 0.0
    fee_bp: float = FEE_ROUNDTRIP_BP
    f5_tail_loss_bp: float = 0.0
    settled_idx: int = -1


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
    cap_to_available_inventory: bool = True
    enforce_board_lot: bool = False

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


def _apply_board_lot(notional_rmb: float, mid_px: float, board_label: str, enforce_lot: bool) -> float:
    if (not enforce_lot) or (not (math.isfinite(mid_px) and mid_px > 0.0)):
        return float(notional_rmb)
    if board_label == "科创板":
        shares = int(math.floor(float(notional_rmb) / mid_px + 1e-9))
        return float(shares * mid_px) if shares >= 200 else 0.0
    lots = int(math.floor(float(notional_rmb) / (100.0 * mid_px) + 1e-9))
    return float((lots * 100.0) * mid_px) if lots >= 1 else 0.0


def run_unified_t1_ledger(
    *,
    orders: Sequence[LedgerIntentOrder],
    dates: Sequence[str],
    base_weights: Mapping[int, float],
    config: PortfolioConfig,
    base_weights_by_date: Mapping[str, Mapping[int, float]] | None = None,
    runtime_ledger: RuntimeInvocationLedger | None = None,
) -> LedgerRunResult:
    """统一单路径执行逐日逐笔 T+1 动态账簿结算、跨日锁板结转与守恒断言。"""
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
    carried_locks: list[dict[str, Any]] = []

    for day in dates:
        carried_locks = [c for c in carried_locks if str(c["unseal_date"]) > day]
        carried_cash_start = sum(float(c["locked_cash_rmb"]) for c in carried_locks)
        day_start_free_cash = max(0.0, base_free_cash - carried_cash_start)
        free_cash = day_start_free_cash
        reserved_cash = 0.0
        pending_cash_releases: list[tuple[int, float]] = []  # (release_ns, amount_rmb)
        expiry_heap: list[tuple[int, int, int, OpenLeg]] = []  # (planned_exit_ns, seq_id, code_idx, leg)
        heap_seq = 0
        day_weights = base_weights_by_date.get(day, base_weights) if base_weights_by_date is not None else base_weights
        inv_map: dict[int, StockInventoryState] = {
            int(c): StockInventoryState(old_sellable_rmb=spot_total_rmb * float(w))
            for c, w in day_weights.items()
        }
        for c_lk in carried_locks:
            st_c = inv_map.get(int(c_lk["code_idx"]))
            if st_c is not None:
                st_c.old_sellable_rmb = max(0.0, st_c.old_sellable_rmb - float(c_lk["locked_inv_rmb"]))
        day_start_settled_len = len(settled)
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

            # 3) 精确拆分内生对冲量 matched_rmb 与剩余新开仓量 residual_rmb
            matched_rmb = 0.0
            if config.enable_internal_netting:
                if o.side == Side.SELL_FIRST:
                    matched_rmb = min(st.open_buy_first_rmb, notional)
                else:
                    matched_rmb = min(st.open_sell_first_rmb, notional)
            residual_rmb = max(0.0, notional - matched_rmb)

            # 4) 仅对 residual_rmb 执行对称 A 股 T+1 老仓、影子价格、整手与资金校验
            planned_exit = max(o.decision_ns + 1, int(o.exit_ns) if o.exit_ns else (o.decision_ns + 5 * MINUTE_NS))
            residual_committed = False
            eff_residual = 0.0
            new_lg: OpenLeg | None = None
            residual_rej_reason: str | None = None
            if residual_rmb > 1e-6:
                if st.old_sellable_rmb <= 1e-6:
                    inv_rej_cnt += 1
                    residual_rej_reason = "insufficient_old_inventory"
                else:
                    cand_res = (
                        min(residual_rmb, st.old_sellable_rmb)
                        if config.cap_to_available_inventory
                        else residual_rmb
                    )
                    if cand_res > st.old_sellable_rmb + 1e-6:
                        inv_rej_cnt += 1
                        residual_rej_reason = "insufficient_old_inventory"
                    else:
                        cand_res = _apply_board_lot(cand_res, float(o.mid_px), o.board_label, config.enforce_board_lot)
                        if cand_res <= 1e-6:
                            inv_rej_cnt += 1
                            residual_rej_reason = "insufficient_old_inventory"
                        elif config.enable_t1_shadow_price and o.expected_net_edge_bp < compute_t1_shadow_price_bp(
                            o.decision_ns, max_shadow_bp=config.shadow_price_max_bp, runtime_ledger=runtime_ledger
                        ):
                            shadow_rej_cnt += 1
                            residual_rej_reason = "below_t1_shadow_price"
                        elif o.side == Side.BUY_FIRST:
                            if free_cash + 1e-6 < cand_res:
                                cash_rej_cnt += 1
                                residual_rej_reason = "insufficient_free_cash"
                            else:
                                free_cash -= cand_res
                                st.old_sellable_rmb -= cand_res
                                total_cash_committed_ledger += cand_res
                                st.intraday_bought_locked_rmb += cand_res
                                eff_residual = cand_res
                                new_lg = OpenLeg(
                                    order_id=o.order_id,
                                    side=Side.BUY_FIRST,
                                    notional_rmb=cand_res,
                                    extra_lock_rmb=0.0,
                                    planned_exit_ns=planned_exit,
                                    is_exit_locked=bool(o.is_exit_locked),
                                    unseal_date=str(o.unseal_date),
                                    entry_mid_px=float(o.mid_px),
                                    gross_mid_bp=float(o.realized_mid_gross_bp),
                                    entry_slip_bp=float(o.entry_slip_bp),
                                    exit_slip_bp=float(o.exit_slip_bp),
                                    fee_bp=float(o.fee_bp),
                                    f5_tail_loss_bp=float(o.f5_tail_loss_bp),
                                )
                                st.active_buy_legs.append(new_lg)
                                heap_seq += 1
                                heapq.heappush(expiry_heap, (planned_exit, heap_seq, o.code_idx, new_lg))
                                residual_committed = True
                        else:
                            if (
                                math.isfinite(o.limit_up_px)
                                and math.isfinite(o.mid_px)
                                and o.mid_px > 0.0
                                and 0.0 < o.limit_up_px <= o.mid_px * 1.5
                            ):
                                lu_mult = max(1.0, (o.limit_up_px / o.mid_px) * (1.0 + config.fee_rate_one_way))
                            elif (
                                math.isfinite(o.limit_up_px)
                                and math.isfinite(o.mid_px)
                                and o.mid_px > 0.0
                                and o.limit_up_px > o.mid_px * 1.5
                            ):
                                # 无涨跌幅新股日封顶按保守 1.24 倍预留准备金
                                lu_mult = 1.24
                            else:
                                lu_mult = config.limit_up_reserve_ratio
                            extra_lock = cand_res * (lu_mult - 1.0)
                            if free_cash + 1e-6 < extra_lock:
                                cash_rej_cnt += 1
                                residual_rej_reason = "insufficient_limit_up_reserve"
                            else:
                                st.old_sellable_rmb -= cand_res
                                free_cash -= extra_lock
                                total_cash_committed_ledger += extra_lock
                                reserved_cash += cand_res + extra_lock
                                eff_residual = cand_res
                                new_lg = OpenLeg(
                                    order_id=o.order_id,
                                    side=Side.SELL_FIRST,
                                    notional_rmb=cand_res,
                                    extra_lock_rmb=extra_lock,
                                    planned_exit_ns=planned_exit,
                                    is_exit_locked=bool(o.is_exit_locked),
                                    unseal_date=str(o.unseal_date),
                                    entry_mid_px=float(o.mid_px),
                                    gross_mid_bp=float(o.realized_mid_gross_bp),
                                    entry_slip_bp=float(o.entry_slip_bp),
                                    exit_slip_bp=float(o.exit_slip_bp),
                                    fee_bp=float(o.fee_bp),
                                    f5_tail_loss_bp=float(o.f5_tail_loss_bp),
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

            # 5) 内生对冲：截断原腿盈亏至 [t1, t_net]（绝不双计未来毛利或双倍税费）并安排唯一一次回款释放
            if matched_rmb > 1e-6:
                rem_to_close = matched_rmb
                matched_half_fee_rmb = 0.0
                target_legs = st.active_buy_legs if o.side == Side.SELL_FIRST else st.active_sell_legs
                released_now = 0.0
                for lg in target_legs:
                    if rem_to_close <= 1e-6:
                        break
                    if lg.released or lg.is_exit_locked or lg.notional_rmb <= 1e-6:
                        continue
                    take = min(lg.notional_rmb, rem_to_close)
                    if o.side == Side.SELL_FIRST:
                        lg.notional_rmb -= take
                        released_now += take
                    else:
                        frac = take / max(1e-6, lg.notional_rmb)
                        ext_rel = lg.extra_lock_rmb * frac
                        lg.notional_rmb -= take
                        lg.extra_lock_rmb -= ext_rel
                        reserved_cash -= (take + ext_rel)
                        released_now += ext_rel
                    rem_to_close -= take
                    if lg.notional_rmb <= 1e-6:
                        lg.released = True

                    if math.isfinite(o.mid_px) and o.mid_px > 0.0 and math.isfinite(lg.entry_mid_px) and lg.entry_mid_px > 0.0:
                        trunc_gross_bp = (
                            ((float(o.mid_px) / lg.entry_mid_px) - 1.0) * 1e4
                            if lg.side == Side.BUY_FIRST
                            else ((lg.entry_mid_px / float(o.mid_px)) - 1.0) * 1e4
                        )
                    else:
                        trunc_gross_bp = 0.0

                    # 冲回被截断部分原预记账毛利/离场滑点/半边税费/尾损，改记 [t1, t_net] 真实截断值
                    dg_rmb = take * (trunc_gross_bp - lg.gross_mid_bp) * 1e-4
                    dex_rmb = take * (0.0 - lg.exit_slip_bp) * 1e-4
                    dfee_rmb = take * (-0.5 * lg.fee_bp) * 1e-4
                    dtail_rmb = take * (0.0 - lg.f5_tail_loss_bp) * 1e-4
                    dnet_rmb = dg_rmb - dex_rmb - dfee_rmb - dtail_rmb
                    day_gross_rmb += dg_rmb
                    day_exit_slip_rmb += dex_rmb
                    day_fee_rmb += dfee_rmb
                    day_tail_rmb += dtail_rmb
                    day_pnl_rmb += dnet_rmb
                    matched_half_fee_rmb += take * (0.5 * lg.fee_bp) * 1e-4

                    if 0 <= lg.settled_idx < len(settled):
                        rec_old = settled[lg.settled_idx]
                        rn = max(1e-6, rec_old.notional_rmb)
                        ng = rec_old.gross_mid_bp + (take * (trunc_gross_bp - lg.gross_mid_bp)) / rn
                        nex = rec_old.exit_slip_bp + (take * (-lg.exit_slip_bp)) / rn
                        nfee = rec_old.fee_bp + (take * (-0.5 * lg.fee_bp)) / rn
                        ntail = rec_old.f5_tail_loss_bp + (take * (-lg.f5_tail_loss_bp)) / rn
                        nnet_bp = ng - rec_old.entry_slip_bp - nex - nfee - ntail
                        nnet_rmb = rn * nnet_bp * 1e-4
                        settled[lg.settled_idx] = replace(
                            rec_old,
                            gross_mid_bp=ng,
                            exit_slip_bp=nex,
                            fee_bp=nfee,
                            f5_tail_loss_bp=ntail,
                            net_trade_bp=nnet_bp,
                            net_pnl_rmb=nnet_rmb,
                            account_net_bp=(nnet_rmb / equity) * 1e4,
                        )

                if o.side == Side.SELL_FIRST:
                    st.active_buy_legs = [x for x in st.active_buy_legs if not x.released]
                else:
                    st.active_sell_legs = [x for x in st.active_sell_legs if not x.released]
                if released_now > 1e-6:
                    pending_cash_releases.append((o.decision_ns + config.receipt_delay_ns, released_now))
                internal_net_cnt += 1

                m_en_rmb = matched_rmb * float(o.entry_slip_bp) * 1e-4
                m_net_rmb = -m_en_rmb - matched_half_fee_rmb
                m_fee_bp = (matched_half_fee_rmb / matched_rmb) * 1e4
                day_entry_slip_rmb += m_en_rmb
                day_fee_rmb += matched_half_fee_rmb
                day_pnl_rmb += m_net_rmb
                settled.append(
                    SettledTradeRecord(
                        order_id=o.order_id,
                        date=day,
                        decision_ns=o.decision_ns,
                        code_idx=o.code_idx,
                        board_label=o.board_label,
                        side=o.side,
                        notional_rmb=matched_rmb,
                        gross_mid_bp=0.0,
                        entry_slip_bp=float(o.entry_slip_bp),
                        exit_slip_bp=0.0,
                        fee_bp=m_fee_bp,
                        f5_tail_loss_bp=0.0,
                        net_trade_bp=-float(o.entry_slip_bp) - m_fee_bp,
                        net_pnl_rmb=m_net_rmb,
                        account_net_bp=(m_net_rmb / equity) * 1e4,
                        is_internal_netting=True,
                        is_exit_locked=False,
                        session_bucket=o.session_bucket,
                        price_tick_tier=o.price_tick_tier,
                        exec_mode=o.exec_mode,
                    )
                )

            if residual_committed and eff_residual > 1e-6 and new_lg is not None:
                gross_rmb = eff_residual * (float(o.realized_mid_gross_bp) * 1e-4)
                en_slip_rmb = eff_residual * (float(o.entry_slip_bp) * 1e-4)
                ex_slip_rmb = eff_residual * (float(o.exit_slip_bp) * 1e-4)
                fee_rmb = eff_residual * (float(o.fee_bp) * 1e-4)
                tail_rmb = eff_residual * (float(o.f5_tail_loss_bp) * 1e-4)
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
                day_notional_rmb += eff_residual

                new_lg.settled_idx = len(settled)
                settled.append(
                    SettledTradeRecord(
                        order_id=o.order_id,
                        date=day,
                        decision_ns=o.decision_ns,
                        code_idx=o.code_idx,
                        board_label=o.board_label,
                        side=o.side,
                        notional_rmb=eff_residual,
                        gross_mid_bp=float(o.realized_mid_gross_bp),
                        entry_slip_bp=float(o.entry_slip_bp),
                        exit_slip_bp=float(o.exit_slip_bp),
                        fee_bp=float(o.fee_bp),
                        f5_tail_loss_bp=float(o.f5_tail_loss_bp),
                        net_trade_bp=net_bp_trade,
                        net_pnl_rmb=net_rmb,
                        account_net_bp=acct_bp,
                        is_internal_netting=False,
                        is_exit_locked=bool(o.is_exit_locked),
                        session_bucket=o.session_bucket,
                        price_tick_tier=o.price_tick_tier,
                        exec_mode=o.exec_mode,
                    )
                )

        # 日终结算未锁板在途腿；仍锁板且 unseal_date > day 的腿结转至未来开板日（继续冻结现金与老仓）
        new_carried_cash_today = 0.0
        for c_k, st_any in inv_map.items():
            for lg in st_any.active_buy_legs:
                if not lg.released:
                    if lg.is_exit_locked and lg.unseal_date and lg.unseal_date > day:
                        carried_locks.append({
                            "unseal_date": lg.unseal_date,
                            "code_idx": c_k,
                            "locked_cash_rmb": lg.notional_rmb,
                            "locked_inv_rmb": lg.notional_rmb,
                        })
                        new_carried_cash_today += lg.notional_rmb
                    else:
                        free_cash += lg.notional_rmb
                        total_cash_released_ledger += lg.notional_rmb
                    lg.released = True
            for lg in st_any.active_sell_legs:
                if not lg.released:
                    if lg.is_exit_locked and lg.unseal_date and lg.unseal_date > day:
                        carried_locks.append({
                            "unseal_date": lg.unseal_date,
                            "code_idx": c_k,
                            "locked_cash_rmb": lg.extra_lock_rmb,
                            "locked_inv_rmb": lg.notional_rmb,
                        })
                        new_carried_cash_today += lg.extra_lock_rmb
                    else:
                        free_cash += lg.extra_lock_rmb
                        total_cash_released_ledger += lg.extra_lock_rmb
                    reserved_cash -= (lg.notional_rmb + lg.extra_lock_rmb)
                    lg.released = True
        for _rel_ns, amt in pending_cash_releases:
            free_cash += amt
            total_cash_released_ledger += amt
        cash_roundtrip_err = abs((free_cash + new_carried_cash_today) - day_start_free_cash)
        commit_rel_err = abs(total_cash_committed_ledger - (total_cash_released_ledger + new_carried_cash_today))
        reserved_err = abs(reserved_cash)
        sum_day_settled_pnl = sum(t.net_pnl_rmb for t in settled[day_start_settled_len:])
        reconciled_pnl = day_gross_rmb - day_entry_slip_rmb - day_exit_slip_rmb - day_fee_rmb - day_tail_rmb
        cons_err = max(
            abs(day_pnl_rmb - reconciled_pnl),
            abs(day_pnl_rmb - sum_day_settled_pnl),
            cash_roundtrip_err,
            commit_rel_err,
            reserved_err,
        )
        max_cons_err = max(max_cons_err, cons_err)
        if cons_err > EQUITY_CONSERVATION_TOL_RMB:
            raise AssertionError(
                f"资金守恒误差越界 ({day}): pnl_err={abs(day_pnl_rmb - reconciled_pnl):.3e}, "
                f"settled_err={abs(day_pnl_rmb - sum_day_settled_pnl):.3e}, "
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
