"""波次 3 轨 B（P1 / R1–R7）：消除条件逆向未成交偏差的平仓被动挂单逐笔队列回放器与非对称执行成本模型。

落实全部 R1–R7 硬契约：
- R1 标签锚定：被动成交（t_fill <= T）与超时余量扫单（T+3s 或 F5 顺延）两分支统一锚定轨 C 标签终点中间价 m_T；
  `c = side_sign_exit * (m_T - X) / m_T * 1e4`，完整计入未成交逆向漂移与提前成交踏空；
- R2 因果条件化：`estimate()` 强制接收 `t_place` 前可得的 `cond_state={pred_drift_bp, queue_ahead_ratio, ofi_60s, spread_ticks}`，
  按有符号平仓预测漂移至少分 3 档标定（adverse / neutral / favorable）；
- R3 保守队列物理：`t_place + send_lat` 排入本方一档队尾，仅当累计对手主动成交 >= Q_ahead + q_own 或价格严格穿透挂单价才成交；
  未由 `order_id` 证明位于本方之前的撤单保守按排在自身之后处理；深市剥离非限价单与 <1s FAK 部分成交残单撤单；
  部分成交余量超时扫单，遇对手涨跌停锁死强制转 F5 顺延清算；
- R4 事前模式选择：在 `t_place` 事前比较 `maker_then_sweep` 与 `taker_immediate`，锚定成本劣于吃单的分档自动关闭挂单；
- R5 联合输出：直接输出联合 `E[c|z]`、LCB/UCB 及诊断 `nofill_adverse_drift_bp`，禁止下游拼装无条件边际量；
- R6 双侧对称：买先腿（卖侧挂卖一）与卖先腿（买侧挂买一）严格镜像对称；
- R7 证伪审计：显式记录朴素无条件拼装成本 vs `m_T` 锚定不利分档条件成本偏差及自动回退结果。
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture.dev_catalog import (
    CatalogBoundaryError,
    assert_zero_security_codes,
    validate_iso_date,
)
from research.t0_eval_fixture.eval_kernel import CausalLeakageError, SIDES
from research.t0_eval_fixture.execution import DAY, FEE_BP
from research.t0_track_b.panel_v2_schema import PM_AUCTION_NS, SECOND_NS

from .sliced_entry_impact import (
    DEFAULT_ACK_LAG_NS,
    DEFAULT_SEND_LAT_NS,
    DEFAULT_TICK_SIZE_RMB,
    LatencyProfile,
    MANDATORY_POOL_SLICES,
    SlicedBookImpactModel,
    normalize_market_board,
    size_sliced_t0_order,
)

REQUIRED_COND_STATE_KEYS: tuple[str, ...] = (
    "pred_drift_bp",
    "queue_ahead_ratio",
    "ofi_60s",
    "spread_ticks",
)
WARMUP_CUTOFF_DATE = "2024-06-28"
DRIFT_BIN_NAMES: tuple[str, ...] = ("adverse", "neutral", "favorable")
LCB_UCB_Z_95 = 1.6448536269514722
_PX_EPS = 1e-6


def exit_side_sign(entry_side: str) -> float:
    """返回平仓成本符号：`buy` 先腿平仓为卖出（+1），`sell` 先腿平仓为买入（-1）。"""
    if entry_side == "buy":
        return 1.0
    if entry_side == "sell":
        return -1.0
    raise ValueError(f"未知开仓方向: {entry_side!r}")


def validate_cond_state(
    cond_state: Mapping[str, Any],
    *,
    t_place_ns: int | None = None,
) -> dict[str, float]:
    """校验 R2 因果条件状态：字段齐备、数值有限非负约束及 `available_at_ns <= t_place_ns`。"""
    if not isinstance(cond_state, Mapping):
        raise ValueError("cond_state 必须为映射对象")
    missing = [k for k in REQUIRED_COND_STATE_KEYS if k not in cond_state]
    if missing:
        raise ValueError(f"cond_state 缺少必需字段: {missing}")

    if "available_at_ns" in cond_state and cond_state["available_at_ns"] is not None:
        avail_ns = cond_state["available_at_ns"]
        if isinstance(avail_ns, bool) or not isinstance(avail_ns, (int, np.integer)):
            raise CausalLeakageError("cond_state.available_at_ns 必须为整数纳秒时间戳")
        if t_place_ns is not None and int(avail_ns) > int(t_place_ns):
            raise CausalLeakageError(
                f"cond_state 违反因果约束: available_at_ns={int(avail_ns)} > t_place_ns={int(t_place_ns)}"
            )

    out: dict[str, float] = {}
    for k in REQUIRED_COND_STATE_KEYS:
        val = float(cond_state[k])
        if not math.isfinite(val):
            raise ValueError(f"cond_state.{k} 必须为有限实数: {cond_state[k]!r}")
        out[k] = val
    if out["queue_ahead_ratio"] < 0.0:
        raise ValueError("cond_state.queue_ahead_ratio 不能为负")
    if out["spread_ticks"] < 0.0:
        raise ValueError("cond_state.spread_ticks 不能为负")
    return out


def validate_warmup_calibration_dates(dates: Sequence[str]) -> tuple[list[str], str]:
    """预热期标签防火墙：硬断言全部标定日期 `<= 2024-06-28` 并计算集合 SHA-256。"""
    if not dates:
        raise ValueError("标定日期列表不能为空")
    norm = sorted({validate_iso_date(str(d)) for d in dates})
    bad = [d for d in norm if d > WARMUP_CUTOFF_DATE]
    if bad:
        raise CatalogBoundaryError(
            f"预热期标定防火墙阻断越界日期（允许 <= {WARMUP_CUTOFF_DATE}）: {bad[:5]}"
        )
    digest = sha256(",".join(norm).encode("utf-8")).hexdigest()
    return norm, digest


@dataclass(slots=True)
class L2TickEvent:
    """单条逐笔委托/成交/撤单事件（单位：价为元，量为股，时间为当日北京时间纳秒）。"""

    event_time_ns: int
    receive_time_ns: int
    kind: str  # "order" | "trade" | "cancel"
    channel_no: int
    seq: int
    price: float
    qty: int
    side: str  # "B" | "S" | "N"
    order_id: int = 0
    bid_id: int = 0
    ask_id: int = 0
    ord_type: str = "L"


@dataclass(frozen=True)
class BookSnapshotState:
    """十档盘口快照状态（买/卖档位按最优价格升序/降序排列）。"""

    event_time_ns: int
    receive_time_ns: int
    bid_levels: tuple[tuple[float, int], ...]
    ask_levels: tuple[tuple[float, int], ...]
    halted: bool | None = False
    limit_up_px: float = 0.0
    limit_down_px: float = 0.0

    def valid_bid1(self) -> tuple[float, int] | None:
        if self.halted is not False or not self.bid_levels:
            return None
        px, qty = self.bid_levels[0]
        if not (math.isfinite(px) and px > 0.0 and qty > 0):
            return None
        return float(px), int(qty)

    def valid_ask1(self) -> tuple[float, int] | None:
        if self.halted is not False or not self.ask_levels:
            return None
        px, qty = self.ask_levels[0]
        if not (math.isfinite(px) and px > 0.0 and qty > 0):
            return None
        return float(px), int(qty)

    def mid_price(self) -> float | None:
        b = self.valid_bid1()
        a = self.valid_ask1()
        if b is None or a is None or a[0] < b[0]:
            return None
        return 0.5 * (b[0] + a[0])

    def reference_mid_or_touch(self, entry_side: str) -> float | None:
        mid = self.mid_price()
        if mid is not None:
            return mid
        b = self.valid_bid1()
        a = self.valid_ask1()
        if entry_side == "buy":
            # 正常先取买一；跌停封板买盘空时取幸存卖一（跌停价），避免将 F5 跨日顺延损耗归零
            if b is not None:
                return b[0]
            return a[0] if a is not None else None
        if a is not None:
            return a[0]
        return b[0] if b is not None else None


@dataclass(frozen=True)
class F5SettlementInfo:
    """涨跌停锁死或停牌时的 F5 确定性顺延清算结果。"""

    settle_px: float
    settle_date: str
    settle_clock_ns: int


@dataclass
class QueueReplayDiag:
    non_limit_orders_stripped: int = 0
    non_limit_cancels_stripped: int = 0
    fak_cancels_stripped: int = 0
    cancels_proven_ahead: int = 0
    cancels_attributed_behind: int = 0
    r_invalid_events_dropped: int = 0
    closing_auction_events_excluded: int = 0
    strict_cross_triggered: bool = False


@dataclass(frozen=True)
class MakerExitReplayRecord:
    """单次平仓被动挂单逐笔队列回放的完整锚定结果。"""

    date: str
    market: str
    board: str
    pool_slice: str
    slot_idx: int
    horizon: str
    entry_side: str
    exit_side: str
    q_own_shares: int
    q_ahead_init_shares: int
    limit_px: float
    m_t_place: float
    m_T: float
    m_T_plus_3s: float
    filled_maker_shares: int
    swept_rem_shares: int
    fill_fraction: float
    maker_fill_time_ns: int | None
    realized_exit_px: float
    exit_cost_anchored_bp: float
    taker_exit_cost_bp: float
    maker_half_spread_bp: float
    nofill_adverse_drift_bp: float
    early_fill_opportunity_bp: float
    sweep_impact_at_timeout_bp: float
    is_f5_locked: bool
    f5_settle_date: str | None
    f5_settle_clock_ns: int | None
    f5_settle_px: float | None
    cond_state: dict[str, float]
    diag: QueueReplayDiag = field(default_factory=QueueReplayDiag)
    ticket_rmb: float = 0.0
    native_pool: str = ""
    in_custom_basket: bool = False


@dataclass(slots=True)
class _OrderMeta:
    e_ns: int
    price: float
    qty: int
    side: str
    is_pure_limit: bool
    traded_qty: int = 0
    earliest_trade_e: int = 10**18


def sweep_book_ladder_shares(
    levels: Sequence[tuple[float, int]],
    shares_needed: int,
    *,
    is_buy_sweep: bool,
    halted: bool | None = False,
) -> tuple[bool, float]:
    """按股数保守扫十档对手盘；停牌/空档/乱序/十档总深度不足一律 fail-closed 返回 `(True, 0.0)`。"""
    if shares_needed <= 0:
        raise ValueError(f"shares_needed 必须为正整数: {shares_needed!r}")
    if halted is not False or not levels:
        return True, 0.0

    rem = int(shares_needed)
    cost_rmb = 0.0
    prev_px: float | None = None
    for lv in levels[:10]:
        px = float(lv[0])
        qty = int(lv[1])
        if px == 0.0 and qty == 0:
            break
        if not (math.isfinite(px) and px > 0.0 and qty > 0):
            return True, 0.0
        if prev_px is not None:
            if is_buy_sweep and px <= prev_px - _PX_EPS:
                return True, 0.0
            if (not is_buy_sweep) and px >= prev_px + _PX_EPS:
                return True, 0.0
        prev_px = px
        take = min(rem, qty)
        cost_rmb += take * px
        rem -= take
        if rem == 0:
            break

    if rem > 0:
        return True, 0.0
    return False, cost_rmb / float(shares_needed)


def _infer_aggressive_side(ev: L2TickEvent) -> str:
    if ev.bid_id > 0 and ev.ask_id > 0 and ev.bid_id != ev.ask_id:
        return "B" if ev.bid_id > ev.ask_id else "S"
    if ev.side in ("B", "S"):
        return ev.side
    return "N"


def replay_maker_exit_window(
    *,
    date: str,
    market: str,
    board: str,
    pool_slice: str,
    slot_idx: int,
    horizon: str,
    entry_side: str,
    q_own_shares: int,
    t_place_ns: int,
    t_exit_ns: int,
    send_lat_ns: int,
    pre_place_snapshot: BookSnapshotState,
    horizon_T_snapshot: BookSnapshotState,
    timeout_sweep_snapshot: BookSnapshotState,
    events: Sequence[L2TickEvent],
    cond_state: Mapping[str, Any],
    ahead_order_ids: Mapping[tuple[int, int], int] | None = None,
    intermediate_snapshots: Sequence[BookSnapshotState] = (),
    f5_settlement: F5SettlementInfo | None = None,
    timeout_sweep_lag_ns: int = 3 * SECOND_NS,
    ticket_rmb: float = 0.0,
    native_pool: str = "",
    in_custom_basket: bool = False,
) -> MakerExitReplayRecord:
    """保守逐笔排队回放器：严格落实 R1（m_T 锚定）、R3（队尾/撤单/深市语义/部分成交/F5）与 R6（双侧对称）。"""
    d_checked = validate_iso_date(date)
    m_code, _, k_board = normalize_market_board(market, board)
    sign_exit = exit_side_sign(entry_side)
    exit_side = "sell" if entry_side == "buy" else "buy"
    passive_side_char = "S" if entry_side == "buy" else "B"
    opp_agg_char = "B" if entry_side == "buy" else "S"
    is_buy_sweep_exit = exit_side == "buy"

    if q_own_shares <= 0:
        raise ValueError(f"q_own_shares 必须为正整数: {q_own_shares!r}")
    if send_lat_ns <= 0:
        raise ValueError(f"send_lat_ns 必须严格为正: {send_lat_ns!r}")
    if not (0 <= t_place_ns < t_exit_ns < PM_AUCTION_NS):
        raise ValueError("平仓挂单时间窗必须满足 0 <= t_place_ns < t_exit_ns < 14:57:00")
    if timeout_sweep_lag_ns < 0:
        raise ValueError("timeout_sweep_lag_ns 不能为负")
    if max(pre_place_snapshot.event_time_ns, pre_place_snapshot.receive_time_ns) > t_place_ns:
        raise CausalLeakageError("pre_place_snapshot 晚于 t_place_ns，违反因果约束")

    cs_clean = validate_cond_state(cond_state, t_place_ns=t_place_ns)
    t_snap = int(pre_place_snapshot.event_time_ns)
    m_t_place = pre_place_snapshot.mid_price()
    own_l1 = pre_place_snapshot.valid_ask1() if entry_side == "buy" else pre_place_snapshot.valid_bid1()
    if m_t_place is None or own_l1 is None:
        raise ValueError("pre_place_snapshot 缺少合法双边盘口或挂单侧一档报价")
    p_lim, q_l1_init = own_l1

    m_T = horizon_T_snapshot.reference_mid_or_touch(entry_side)
    if m_T is None or m_T <= 0.0:
        if f5_settlement is None or f5_settlement.settle_px <= 0.0:
            raise ValueError("horizon_T_snapshot 无法获取有效参考中间价 m_T 且未提供 F5 估值")
        m_T = float(f5_settlement.settle_px)

    m_T_plus_3s_opt = timeout_sweep_snapshot.reference_mid_or_touch(entry_side)
    m_T_plus_3s = m_T_plus_3s_opt if (m_T_plus_3s_opt is not None and m_T_plus_3s_opt > 0.0) else m_T

    t_arr_ns = int(t_place_ns) + int(send_lat_ns)
    diag = QueueReplayDiag()

    # 仅保留合法接收时钟与连续竞价 (< 14:57:00) 的逐笔事件，按 (event_time_ns, seq) 因果排序
    clean_events: list[L2TickEvent] = []
    for ev in events:
        if ev.event_time_ns >= PM_AUCTION_NS:
            diag.closing_auction_events_excluded += 1
            continue
        if ev.receive_time_ns < 0 or ev.receive_time_ns >= DAY:
            diag.r_invalid_events_dropped += 1
            continue
        if ev.qty <= 0 and ev.kind != "order":
            continue
        if ev.event_time_ns <= t_exit_ns:
            clean_events.append(ev)
    clean_events.sort(key=lambda e: (e.event_time_ns, e.seq, 0 if e.kind == "order" else (1 if e.kind == "trade" else 2)))

    order_table: dict[tuple[int, int], _OrderMeta] = {}
    ahead_orders: dict[tuple[int, int], int] = {}
    if ahead_order_ids:
        for (ch, oid), qty in ahead_order_ids.items():
            if oid > 0 and qty > 0:
                ahead_orders[(int(ch), int(oid))] = int(qty)
    explicit_ahead_keys = set(ahead_orders.keys())

    q_ahead = int(q_l1_init)
    if ahead_orders:
        q_ahead = max(q_ahead, sum(ahead_orders.values()))

    def _register_order(ev: L2TickEvent, *, can_be_ahead: bool) -> None:
        pure_limit = ev.ord_type == "L" and math.isfinite(ev.price) and ev.price > 0.0 and ev.qty > 0
        if not pure_limit:
            diag.non_limit_orders_stripped += 1
        key = (ev.channel_no, ev.order_id)
        if ev.order_id > 0:
            if key not in order_table:
                order_table[key] = _OrderMeta(
                    e_ns=ev.event_time_ns,
                    price=float(ev.price),
                    qty=int(ev.qty),
                    side=ev.side,
                    is_pure_limit=pure_limit,
                )
            elif ev.event_time_ns < order_table[key].e_ns:
                order_table[key] = _OrderMeta(
                    e_ns=ev.event_time_ns,
                    price=float(ev.price),
                    qty=int(ev.qty),
                    side=ev.side,
                    is_pure_limit=pure_limit,
                )
        if (
            can_be_ahead
            and pure_limit
            and ev.order_id > 0
            and ev.side == passive_side_char
            and abs(ev.price - p_lim) <= _PX_EPS
        ):
            # (t_snap, t_arr_ns] 期间新挂入本方一档的限价单均排在我方之前，必须同步计入 q_ahead
            if key not in ahead_orders:
                ahead_orders[key] = int(ev.qty)
                if ev.event_time_ns > t_snap:
                    nonlocal q_ahead
                    q_ahead += int(ev.qty)

    def _handle_cancel(ev: L2TickEvent, *, apply_to_q_ahead: bool = True) -> None:
        nonlocal q_ahead
        key = (ev.channel_no, ev.order_id)
        meta = order_table.get(key)
        if meta is not None:
            if not meta.is_pure_limit:
                diag.non_limit_cancels_stripped += 1
                return
            if (
                m_code == "XSHE"
                and meta.traded_qty > 0
                and meta.earliest_trade_e <= ev.event_time_ns
                and (ev.event_time_ns - meta.e_ns) < SECOND_NS
            ):
                # 深市 <1s 且发生过成交的残单撤单视为 FAK/IOC 自动撤单，严禁虚减队头
                diag.fak_cancels_stripped += 1
                return
        if not apply_to_q_ahead:
            # <= t_snap 的撤单已反映在 pre_place_snapshot 初始 q_l1_init 中，仅维护非显式先验单残量，不重复扣减 q_ahead
            if ev.order_id > 0 and key in ahead_orders and key not in explicit_ahead_keys and ahead_orders[key] > 0:
                dec = min(int(ev.qty), ahead_orders[key])
                ahead_orders[key] -= dec
            return
        if ev.order_id > 0 and key in ahead_orders and ahead_orders[key] > 0:
            dec = min(int(ev.qty), ahead_orders[key])
            ahead_orders[key] -= dec
            q_ahead = max(0, q_ahead - dec)
            diag.cancels_proven_ahead += 1
        else:
            # 无法用 order_id 证明排在自身之前的撤单，保守归因在自身之后
            diag.cancels_attributed_behind += 1

    # 预先按时序记录中间快照以便获取提前成交时刻近似中间价与盘口严格穿透检查
    snaps_sorted = sorted(
        (s for s in intermediate_snapshots if t_arr_ns < s.event_time_ns <= t_exit_ns),
        key=lambda s: s.event_time_ns,
    )
    snap_ptr = 0
    last_mid = float(m_t_place)

    remaining = int(q_own_shares)
    filled_maker = 0
    fill_weighted_time_num = 0.0
    fill_mid_weighted_num = 0.0
    last_fill_time_ns: int | None = None

    def _advance_snapshots_up_to(ts_ns: int) -> None:
        nonlocal snap_ptr, last_mid, remaining, filled_maker, q_ahead, last_fill_time_ns
        nonlocal fill_weighted_time_num, fill_mid_weighted_num
        while snap_ptr < len(snaps_sorted) and snaps_sorted[snap_ptr].event_time_ns <= ts_ns:
            sn = snaps_sorted[snap_ptr]
            snap_ptr += 1
            if remaining <= 0:
                continue
            crossed = False
            if entry_side == "buy":
                b1 = sn.valid_bid1()
                if b1 is not None and b1[0] > p_lim + _PX_EPS:
                    crossed = True
            else:
                a1 = sn.valid_ask1()
                if a1 is not None and a1[0] < p_lim - _PX_EPS:
                    crossed = True
            if crossed:
                diag.strict_cross_triggered = True
                fill_now = remaining
                filled_maker += fill_now
                remaining = 0
                q_ahead = 0
                last_fill_time_ns = sn.event_time_ns
                fill_weighted_time_num += fill_now * float(sn.event_time_ns)
                fill_mid_weighted_num += fill_now * float(last_mid)
            sm = sn.mid_price()
            if sm is not None:
                last_mid = sm

    # 第一阶段：<= t_arr_ns，建立订单映射与队头（我方尚未上簿，不产生成交；q_ahead 增减下界统一对齐 > t_snap）
    post_arr_events: list[L2TickEvent] = []
    for ev in clean_events:
        if ev.event_time_ns <= t_arr_ns:
            if ev.kind == "order":
                _register_order(ev, can_be_ahead=True)
            elif ev.kind == "cancel":
                _handle_cancel(ev, apply_to_q_ahead=(ev.event_time_ns > t_snap))
            elif ev.kind == "trade":
                if ev.bid_id > 0:
                    m_b = order_table.get((ev.channel_no, ev.bid_id))
                    if m_b is not None:
                        m_b.traded_qty += int(ev.qty)
                        m_b.earliest_trade_e = min(m_b.earliest_trade_e, ev.event_time_ns)
                if ev.ask_id > 0:
                    m_a = order_table.get((ev.channel_no, ev.ask_id))
                    if m_a is not None:
                        m_a.traded_qty += int(ev.qty)
                        m_a.earliest_trade_e = min(m_a.earliest_trade_e, ev.event_time_ns)
                passive_oid = ev.ask_id if entry_side == "buy" else ev.bid_id
                passive_key = (ev.channel_no, passive_oid)
                if (
                    passive_oid > 0
                    and passive_key in ahead_orders
                    and not (ev.event_time_ns <= t_snap and passive_key in explicit_ahead_keys)
                ):
                    dec_p = min(int(ev.qty), ahead_orders[passive_key])
                    ahead_orders[passive_key] -= dec_p
                if ev.event_time_ns > t_snap:
                    agg = _infer_aggressive_side(ev)
                    if abs(ev.price - p_lim) <= _PX_EPS and agg == opp_agg_char:
                        q_ahead = max(0, q_ahead - int(ev.qty))
        else:
            post_arr_events.append(ev)

    # 第二阶段：(t_arr_ns, t_exit_ns] 保守 FIFO 排队撮合
    for ev in post_arr_events:
        _advance_snapshots_up_to(ev.event_time_ns)
        if ev.kind == "order":
            _register_order(ev, can_be_ahead=False)
            continue
        if ev.kind == "cancel":
            _handle_cancel(ev)
            continue
        if ev.kind != "trade":
            continue

        if ev.bid_id > 0:
            m_b = order_table.get((ev.channel_no, ev.bid_id))
            if m_b is not None:
                m_b.traded_qty += int(ev.qty)
                m_b.earliest_trade_e = min(m_b.earliest_trade_e, ev.event_time_ns)
        if ev.ask_id > 0:
            m_a = order_table.get((ev.channel_no, ev.ask_id))
            if m_a is not None:
                m_a.traded_qty += int(ev.qty)
                m_a.earliest_trade_e = min(m_a.earliest_trade_e, ev.event_time_ns)

        if remaining <= 0:
            continue

        price_through = (
            (ev.price > p_lim + _PX_EPS)
            if entry_side == "buy"
            else (ev.price < p_lim - _PX_EPS)
        )
        if price_through:
            diag.strict_cross_triggered = True
            fill_now = remaining
            filled_maker += fill_now
            remaining = 0
            q_ahead = 0
            last_fill_time_ns = ev.event_time_ns
            fill_weighted_time_num += fill_now * float(ev.event_time_ns)
            fill_mid_weighted_num += fill_now * float(last_mid)
            continue

        if abs(ev.price - p_lim) <= _PX_EPS:
            agg = _infer_aggressive_side(ev)
            if agg != opp_agg_char:
                continue
            passive_oid = ev.ask_id if entry_side == "buy" else ev.bid_id
            if passive_oid > 0 and (ev.channel_no, passive_oid) in ahead_orders:
                dec_p = min(int(ev.qty), ahead_orders[(ev.channel_no, passive_oid)])
                ahead_orders[(ev.channel_no, passive_oid)] -= dec_p

            if ev.qty <= q_ahead:
                q_ahead -= int(ev.qty)
            else:
                surplus = int(ev.qty) - q_ahead
                q_ahead = 0
                fill_now = min(remaining, surplus)
                filled_maker += fill_now
                remaining -= fill_now
                last_fill_time_ns = ev.event_time_ns
                fill_weighted_time_num += fill_now * float(ev.event_time_ns)
                fill_mid_weighted_num += fill_now * float(last_mid)

    _advance_snapshots_up_to(t_exit_ns)

    # 第三阶段：未成交余量超时扫单或遇涨跌停转 F5 顺延清算
    swept_rem = remaining
    is_f5_locked = False
    f5_date: str | None = None
    f5_clk: int | None = None
    f5_px: float | None = None
    p_rem = p_lim

    if swept_rem > 0:
        timeout_ladder = timeout_sweep_snapshot.ask_levels if is_buy_sweep_exit else timeout_sweep_snapshot.bid_levels
        locked, sweep_vwap = sweep_book_ladder_shares(
            timeout_ladder,
            swept_rem,
            is_buy_sweep=is_buy_sweep_exit,
            halted=timeout_sweep_snapshot.halted,
        )
        if locked:
            if f5_settlement is None or not (math.isfinite(f5_settlement.settle_px) and f5_settlement.settle_px > 0.0):
                raise ValueError("超时余量平仓遭遇涨跌停锁死或十档深度不足，必须提供合法 f5_settlement")
            is_f5_locked = True
            p_rem = float(f5_settlement.settle_px)
            f5_date = validate_iso_date(f5_settlement.settle_date)
            f5_clk = int(f5_settlement.settle_clock_ns)
            f5_px = p_rem
        else:
            p_rem = float(sweep_vwap)

    realized_exit_px = (filled_maker * p_lim + swept_rem * p_rem) / float(q_own_shares)
    exit_cost_anchored_bp = sign_exit * (m_T - realized_exit_px) / m_T * 1e4

    # 诊断分解（R1）
    if swept_rem > 0:
        anchor_after = p_rem if is_f5_locked else m_T_plus_3s
        nofill_adverse_drift_bp = sign_exit * (m_T - anchor_after) / m_T * 1e4
        sweep_impact_at_timeout_bp = (
            0.0 if is_f5_locked else sign_exit * (m_T_plus_3s - p_rem) / m_T * 1e4
        )
    else:
        nofill_adverse_drift_bp = 0.0
        sweep_impact_at_timeout_bp = 0.0

    if filled_maker > 0:
        m_at_fill = fill_mid_weighted_num / float(filled_maker)
        early_fill_opportunity_bp = sign_exit * (m_T - m_at_fill) / m_T * 1e4
    else:
        early_fill_opportunity_bp = 0.0

    # 同一终点时刻 T 反事实全量吃单成本（统一锚定 m_T）
    taker_ladder_T = horizon_T_snapshot.ask_levels if is_buy_sweep_exit else horizon_T_snapshot.bid_levels
    t_locked, t_vwap = sweep_book_ladder_shares(
        taker_ladder_T,
        int(q_own_shares),
        is_buy_sweep=is_buy_sweep_exit,
        halted=horizon_T_snapshot.halted,
    )
    if t_locked:
        if f5_settlement is None or not (math.isfinite(f5_settlement.settle_px) and f5_settlement.settle_px > 0.0):
            raise ValueError("终点 T 对手盘锁死，计算 taker_exit_cost_bp 须提供合法 f5_settlement")
        p_taker_T = float(f5_settlement.settle_px)
    else:
        p_taker_T = float(t_vwap)
    taker_exit_cost_bp = sign_exit * (m_T - p_taker_T) / m_T * 1e4
    maker_half_spread_bp = abs(p_lim - m_t_place) / m_t_place * 1e4

    return MakerExitReplayRecord(
        date=d_checked,
        market=m_code,
        board=k_board,
        pool_slice=str(pool_slice).strip().upper(),
        slot_idx=int(slot_idx),
        horizon=str(horizon),
        entry_side=entry_side,
        exit_side=exit_side,
        q_own_shares=int(q_own_shares),
        q_ahead_init_shares=int(q_l1_init),
        limit_px=float(p_lim),
        m_t_place=float(m_t_place),
        m_T=float(m_T),
        m_T_plus_3s=float(m_T_plus_3s),
        filled_maker_shares=int(filled_maker),
        swept_rem_shares=int(swept_rem),
        fill_fraction=float(filled_maker) / float(q_own_shares),
        maker_fill_time_ns=last_fill_time_ns,
        realized_exit_px=float(realized_exit_px),
        exit_cost_anchored_bp=float(exit_cost_anchored_bp),
        taker_exit_cost_bp=float(taker_exit_cost_bp),
        maker_half_spread_bp=float(maker_half_spread_bp),
        nofill_adverse_drift_bp=float(nofill_adverse_drift_bp),
        early_fill_opportunity_bp=float(early_fill_opportunity_bp),
        sweep_impact_at_timeout_bp=float(sweep_impact_at_timeout_bp),
        is_f5_locked=is_f5_locked,
        f5_settle_date=f5_date,
        f5_settle_clock_ns=f5_clk,
        f5_settle_px=f5_px,
        cond_state=cs_clean,
        diag=diag,
        ticket_rmb=float(ticket_rmb),
        native_pool=str(native_pool),
        in_custom_basket=bool(in_custom_basket),
    )


def _day_clustered_se(dates: Sequence[str], values: np.ndarray) -> tuple[float, int]:
    """优先按交易日聚类计算均值标准误，避免日内重复样本低估不确定度。"""
    n = len(values)
    if n <= 1:
        return 0.0, len(set(dates))
    by_day: dict[str, list[float]] = defaultdict(list)
    for d, v in zip(dates, values):
        by_day[d].append(float(v))
    n_days = len(by_day)
    if n_days >= 2:
        day_means = np.asarray([float(np.mean(vs)) for vs in by_day.values()], dtype=np.float64)
        return float(np.std(day_means, ddof=1) / math.sqrt(n_days)), n_days
    return float(np.std(values, ddof=1) / math.sqrt(n)), n_days


def _classify_drift_bin(signed_exit_drift_bp: float, edges: Sequence[float]) -> str:
    """将有符号平仓预测漂移 `sign_exit * pred_drift_bp` 映射到 >=3 档分桶。

    符号约定：`signed_exit_drift_bp > 0` 表示市场朝对平仓**有利**方向变动（例如卖平仓时价格上涨）；
    `signed_exit_drift_bp < 0` 表示朝对平仓**不利**方向变动（易踏空且超时扫单价恶化）。
    """
    e0, e1 = float(edges[0]), float(edges[1])
    if len(edges) == 2:
        if signed_exit_drift_bp <= e0:
            return "adverse"
        if signed_exit_drift_bp >= e1:
            return "favorable"
        return "neutral"
    pos = int(np.searchsorted(np.asarray(edges, dtype=np.float64), signed_exit_drift_bp, side="left"))
    if pos == 0:
        return "adverse"
    if pos >= len(edges):
        return "favorable"
    return f"bin_{pos}"


def _build_cell_stats(
    recs: Sequence[MakerExitReplayRecord],
    *,
    ci_z: float,
    min_bin_obs: int,
) -> dict[str, Any]:
    dates = [r.date for r in recs]
    c_maker = np.asarray([r.exit_cost_anchored_bp for r in recs], dtype=np.float64)
    c_taker = np.asarray([r.taker_exit_cost_bp for r in recs], dtype=np.float64)
    p_fill = np.asarray([r.fill_fraction for r in recs], dtype=np.float64)
    f5_arr = np.asarray([1.0 if r.is_f5_locked else 0.0 for r in recs], dtype=np.float64)

    m_mean = float(np.mean(c_maker))
    m_se, n_days = _day_clustered_se(dates, c_maker)
    t_mean = float(np.mean(c_taker))
    t_se, _ = _day_clustered_se(dates, c_taker)

    unfilled = [r.nofill_adverse_drift_bp for r in recs if r.swept_rem_shares > 0]
    filled = [r.early_fill_opportunity_bp for r in recs if r.filled_maker_shares > 0]
    nofill_adv = float(np.mean(unfilled)) if unfilled else 0.0
    early_opp = float(np.mean(filled)) if filled else 0.0

    q_arr = np.asarray([r.cond_state["queue_ahead_ratio"] for r in recs], dtype=np.float64)
    ofi_arr = np.asarray(
        [exit_side_sign(r.entry_side) * r.cond_state["ofi_60s"] for r in recs],
        dtype=np.float64,
    )
    sp_arr = np.asarray([r.cond_state["spread_ticks"] for r in recs], dtype=np.float64)

    m_lcb = m_mean - ci_z * m_se
    m_ucb = m_mean + ci_z * m_se
    t_lcb = t_mean - ci_z * t_se
    t_ucb = t_mean + ci_z * t_se

    # R4：锚定成本期望与 UCB 均优于吃单时才开启挂单，否则在 t_place 事前自动关闭挂单回退吃单
    use_maker = (len(recs) >= min_bin_obs) and (m_mean < t_mean) and (m_ucb <= t_ucb)
    return {
        "n_obs": len(recs),
        "n_days": int(n_days),
        "maker_expected_cost_bp": m_mean,
        "maker_cost_se_bp": m_se,
        "maker_cost_lcb_bp": m_lcb,
        "maker_cost_ucb_bp": m_ucb,
        "taker_expected_cost_bp": t_mean,
        "taker_cost_se_bp": t_se,
        "taker_cost_lcb_bp": t_lcb,
        "taker_cost_ucb_bp": t_ucb,
        "exit_maker_fill_prob": float(np.mean(p_fill)),
        "nofill_adverse_drift_bp": nofill_adv,
        "early_fill_opportunity_bp": early_opp,
        "f5_lock_rate": float(np.mean(f5_arr)),
        "recommended_exit_mode": "maker_then_sweep" if use_maker else "taker_immediate",
        "cond_centroids": {
            "queue_ahead_ratio": float(np.mean(q_arr)),
            "signed_ofi_60s": float(np.mean(ofi_arr)),
            "spread_ticks": float(np.mean(sp_arr)),
        },
    }


_TICKET_BUCKET_ANCHORS: tuple[tuple[float, str], ...] = (
    (20_000.0, "20k"),
    (30_000.0, "30k"),
    (50_000.0, "50k"),
    (100_000.0, "100k"),
    (200_000.0, "200k"),
    (300_000.0, "300k"),
)


def _ticket_bucket_label(order_rmb: float) -> str:
    """将正名义金额映射到最近的 {20k, 30k, 50k, 100k, 200k, 300k} 分档标签。"""
    val = float(order_rmb)
    if not (math.isfinite(val) and val > 0.0):
        raise ValueError(f"order_rmb 必须为有限正数: {order_rmb!r}")
    return min(_TICKET_BUCKET_ANCHORS, key=lambda pair: abs(val - pair[0]))[1]


def _slices_for_record(rec: MakerExitReplayRecord) -> list[str]:
    """返回单条回放记录所属的 7 切片映射列表（含 CSI1800 并集与自定义篮子标记）。"""
    out: list[str] = []
    seen: set[str] = set()
    p = str(rec.pool_slice).strip().upper()
    candidates = [p]
    if p in ("CSI500", "CSI1000"):
        candidates.append("CSI1800")
    if rec.in_custom_basket:
        candidates.append("CUSTOM_VOL_DEPTH_TOP_BASKET")
    for sl in candidates:
        if sl and sl not in seen:
            seen.add(sl)
            out.append(sl)
    return out


def _compute_r7_audit(
    recs: Sequence[MakerExitReplayRecord],
    edges: Sequence[float],
    cells_by_key: Mapping[str, Mapping[str, Any]],
    fallback_by_sb: Mapping[str, Mapping[str, Any]],
    global_by_bin: Mapping[str, Mapping[str, Any]],
    min_bin_obs: int,
) -> dict[str, Any]:
    """定量证伪朴素无条件拼装成本 vs m_T 锚定不利分档条件成本。"""
    p_bar = float(np.mean([r.fill_fraction for r in recs]))
    mean_hs = float(np.mean([r.maker_half_spread_bp for r in recs]))
    mean_taker = float(np.mean([r.taker_exit_cost_bp for r in recs]))
    naive_unconditional_bp = p_bar * (-mean_hs) + (1.0 - p_bar) * mean_taker

    always_maker_bp = float(np.mean([r.exit_cost_anchored_bp for r in recs]))
    always_taker_bp = mean_taker
    mean_nofill_adv = (
        float(np.mean([r.nofill_adverse_drift_bp for r in recs if r.swept_rem_shares > 0]))
        if any(r.swept_rem_shares > 0 for r in recs)
        else 0.0
    )
    mean_early_opp = (
        float(np.mean([r.early_fill_opportunity_bp for r in recs if r.filled_maker_shares > 0]))
        if any(r.filled_maker_shares > 0 for r in recs)
        else 0.0
    )
    f5_rate = float(np.mean([1.0 if r.is_f5_locked else 0.0 for r in recs]))

    ex_ante_costs: list[float] = []
    for r in recs:
        sd = exit_side_sign(r.entry_side) * r.cond_state["pred_drift_bp"]
        b_name = _classify_drift_bin(sd, edges)
        stat = cells_by_key.get(f"{r.market}.{r.board}.{r.entry_side}.{b_name}")
        if stat is None or int(stat["n_obs"]) < min_bin_obs:
            stat = fallback_by_sb.get(f"{r.entry_side}.{b_name}", global_by_bin.get(b_name))
        if stat is not None and stat["recommended_exit_mode"] == "maker_then_sweep":
            ex_ante_costs.append(r.exit_cost_anchored_bp)
        else:
            ex_ante_costs.append(r.taker_exit_cost_bp)
    ex_ante_policy_bp = float(np.mean(ex_ante_costs))

    adv_recs = [
        r for r in recs
        if _classify_drift_bin(exit_side_sign(r.entry_side) * r.cond_state["pred_drift_bp"], edges) == "adverse"
    ]
    if adv_recs:
        adv_maker_bp = float(np.mean([r.exit_cost_anchored_bp for r in adv_recs]))
        adv_taker_bp = float(np.mean([r.taker_exit_cost_bp for r in adv_recs]))
        adv_fill_prob = float(np.mean([r.fill_fraction for r in adv_recs]))
        adv_unfilled = [r.nofill_adverse_drift_bp for r in adv_recs if r.swept_rem_shares > 0]
        adv_nofill_bp = float(np.mean(adv_unfilled)) if adv_unfilled else 0.0
        adv_gap_bp = adv_maker_bp - naive_unconditional_bp
        adv_stat = global_by_bin.get("adverse")
        if len(adv_recs) == len(recs) or adv_stat is None:
            adv_disabled = adv_maker_bp >= adv_taker_bp
        else:
            adv_disabled = adv_stat["recommended_exit_mode"] == "taker_immediate"
    else:
        adv_maker_bp = always_maker_bp
        adv_taker_bp = always_taker_bp
        adv_fill_prob = p_bar
        adv_nofill_bp = mean_nofill_adv
        adv_gap_bp = 0.0
        adv_disabled = True

    return {
        "n_records": len(recs),
        "n_days": len({r.date for r in recs}),
        "unconditional_fill_prob_p_bar": p_bar,
        "mean_maker_half_spread_bp": mean_hs,
        "naive_unconditional_cost_bp": naive_unconditional_bp,
        "adverse_bin_n_obs": len(adv_recs),
        "adverse_bin_fill_prob": adv_fill_prob,
        "adverse_bin_nofill_adverse_drift_bp": adv_nofill_bp,
        "adverse_bin_anchored_maker_cost_bp": adv_maker_bp,
        "adverse_bin_taker_cost_bp": adv_taker_bp,
        "adverse_bin_gap_vs_naive_bp": adv_gap_bp,
        "adverse_bin_maker_auto_disabled": bool(adv_disabled),
        "mean_nofill_adverse_drift_bp": mean_nofill_adv,
        "mean_early_fill_opportunity_bp": mean_early_opp,
        "f5_lock_rate": f5_rate,
        "always_maker_cost_bp": always_maker_bp,
        "always_taker_cost_bp": always_taker_bp,
        "ex_ante_policy_cost_bp": ex_ante_policy_bp,
        "ex_ante_saving_vs_always_maker_bp": always_maker_bp - ex_ante_policy_bp,
        "ex_ante_saving_vs_always_taker_bp": always_taker_bp - ex_ante_policy_bp,
    }


@dataclass(frozen=True)
class ConditionalExitCalibrationTable:
    """条件化平仓联合成本标定表（严格绑定 <=2024-06-28 预热期，零 OOF 标签泄漏）。"""

    schema: str
    source_mode: str
    max_calibration_date: str
    warmup_dates_count: int
    warmup_dates_sha256: str
    oof_label_days_touched: int
    drift_bin_edges: tuple[float, ...]
    ci_z: float
    min_bin_obs: int
    cells_by_key: dict[str, dict[str, Any]]
    fallback_by_side_bin: dict[str, dict[str, Any]]
    global_by_bin: dict[str, dict[str, Any]]
    r7_falsification_audit: dict[str, Any]
    cells_by_board_ticket_horizon: dict[str, dict[str, Any]] = field(default_factory=dict)
    cells_by_board_ticket: dict[str, dict[str, Any]] = field(default_factory=dict)
    cells_by_slice_ticket_horizon: dict[str, dict[str, Any]] = field(default_factory=dict)
    cells_by_horizon: dict[str, dict[str, Any]] = field(default_factory=dict)
    r7_by_ticket_rmb: dict[str, dict[str, Any]] = field(default_factory=dict)
    r7_by_horizon: dict[str, dict[str, Any]] = field(default_factory=dict)
    r7_by_slice: dict[str, dict[str, Any]] = field(default_factory=dict)
    r7_by_market_board: dict[str, dict[str, Any]] = field(default_factory=dict)
    calibration_metadata: dict[str, Any] = field(default_factory=dict)
    max_calibrated_maker_exit_notional_rmb: float | None = None
    maker_exit_notional_buckets_rmb: tuple[int, ...] | None = None
    stratified_phi_table: dict[str, Any] | None = None

    def lookup(
        self,
        *,
        market: str,
        board: str,
        entry_side: str,
        signed_exit_drift_bp: float,
        order_rmb: float | None = None,
        horizon: str | None = None,
        pool_slice: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        m_code, _, k_board = normalize_market_board(market, board)
        b_name = _classify_drift_bin(float(signed_exit_drift_bp), self.drift_bin_edges)
        tk = _ticket_bucket_label(float(order_rmb)) if (order_rmb is not None and float(order_rmb) > 0.0) else None
        h_key = str(horizon).strip() if horizon else None

        if tk is not None and h_key is not None:
            bth_key = f"{m_code}.{k_board}.{tk}.{h_key}.{entry_side}.{b_name}"
            if bth_key in self.cells_by_board_ticket_horizon and int(self.cells_by_board_ticket_horizon[bth_key]["n_obs"]) >= self.min_bin_obs:
                return b_name, self.cells_by_board_ticket_horizon[bth_key]
        if tk is not None:
            bt_key = f"{m_code}.{k_board}.{tk}.{entry_side}.{b_name}"
            if bt_key in self.cells_by_board_ticket and int(self.cells_by_board_ticket[bt_key]["n_obs"]) >= self.min_bin_obs:
                return b_name, self.cells_by_board_ticket[bt_key]
        if pool_slice and tk is not None and h_key is not None:
            sl_key = f"{str(pool_slice).strip().upper()}.{tk}.{h_key}.{entry_side}.{b_name}"
            if sl_key in self.cells_by_slice_ticket_horizon and int(self.cells_by_slice_ticket_horizon[sl_key]["n_obs"]) >= self.min_bin_obs:
                return b_name, self.cells_by_slice_ticket_horizon[sl_key]
        full_key = f"{m_code}.{k_board}.{entry_side}.{b_name}"
        if full_key in self.cells_by_key and int(self.cells_by_key[full_key]["n_obs"]) >= self.min_bin_obs:
            return b_name, self.cells_by_key[full_key]
        if h_key is not None:
            hb_key = f"{h_key}.{entry_side}.{b_name}"
            if hb_key in self.cells_by_horizon and int(self.cells_by_horizon[hb_key]["n_obs"]) >= self.min_bin_obs:
                return b_name, self.cells_by_horizon[hb_key]
        sb_key = f"{entry_side}.{b_name}"
        if sb_key in self.fallback_by_side_bin and int(self.fallback_by_side_bin[sb_key]["n_obs"]) >= self.min_bin_obs:
            return b_name, self.fallback_by_side_bin[sb_key]
        if b_name in self.global_by_bin:
            return b_name, self.global_by_bin[b_name]
        # 若某桶空样本，保守返回任一已有桶中最差的吃单成本
        worst = max(self.global_by_bin.values(), key=lambda c: float(c["taker_cost_ucb_bp"]))
        return b_name, worst

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "schema": self.schema,
            "source_mode": self.source_mode,
            "max_calibration_date": self.max_calibration_date,
            "warmup_dates_count": int(self.warmup_dates_count),
            "warmup_dates_sha256": self.warmup_dates_sha256,
            "oof_label_days_touched": int(self.oof_label_days_touched),
            "drift_bin_edges": [float(x) for x in self.drift_bin_edges],
            "ci_z": float(self.ci_z),
            "min_bin_obs": int(self.min_bin_obs),
            "cells_by_key": self.cells_by_key,
            "cells_by_board_ticket_horizon": self.cells_by_board_ticket_horizon,
            "cells_by_board_ticket": self.cells_by_board_ticket,
            "cells_by_slice_ticket_horizon": self.cells_by_slice_ticket_horizon,
            "cells_by_horizon": self.cells_by_horizon,
            "fallback_by_side_bin": self.fallback_by_side_bin,
            "global_by_bin": self.global_by_bin,
            "r7_falsification_audit": self.r7_falsification_audit,
            "r7_by_ticket_rmb": self.r7_by_ticket_rmb,
            "r7_by_horizon": self.r7_by_horizon,
            "r7_by_slice": self.r7_by_slice,
            "r7_by_market_board": self.r7_by_market_board,
            "calibration_metadata": self.calibration_metadata,
        }
        if self.max_calibrated_maker_exit_notional_rmb is not None:
            payload["max_calibrated_maker_exit_notional_rmb"] = float(
                self.max_calibrated_maker_exit_notional_rmb
            )
            payload["oof_days_touched"] = 0
        if self.maker_exit_notional_buckets_rmb is not None:
            payload["maker_exit_notional_buckets_rmb"] = [
                int(x) for x in self.maker_exit_notional_buckets_rmb
            ]
        if self.stratified_phi_table is not None:
            payload["stratified_phi_table"] = self.stratified_phi_table
        assert_zero_security_codes(payload)
        return payload

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> ConditionalExitCalibrationTable:
        max_d = validate_iso_date(str(doc["max_calibration_date"]))
        if max_d > WARMUP_CUTOFF_DATE:
            raise CatalogBoundaryError(f"拒绝加载越界标定表: max_calibration_date={max_d} > {WARMUP_CUTOFF_DATE}")
        if int(doc.get("oof_label_days_touched", -1)) != 0:
            raise CatalogBoundaryError("标定表 oof_label_days_touched 必须严格为 0")
        if "oof_days_touched" in doc and int(doc["oof_days_touched"]) != 0:
            raise CatalogBoundaryError("标定表 oof_days_touched 必须严格为 0")
        edges = tuple(float(x) for x in doc["drift_bin_edges"])
        if len(edges) < 2 or any(edges[i + 1] <= edges[i] for i in range(len(edges) - 1)):
            raise ValueError("drift_bin_edges 必须至少含 2 个严格递增边界以形成 >=3 档")
        raw_max_cap = doc.get("max_calibrated_maker_exit_notional_rmb")
        raw_buckets = doc.get("maker_exit_notional_buckets_rmb")
        raw_phi = doc.get("stratified_phi_table")
        return cls(
            schema=str(doc["schema"]),
            source_mode=str(doc["source_mode"]),
            max_calibration_date=max_d,
            warmup_dates_count=int(doc["warmup_dates_count"]),
            warmup_dates_sha256=str(doc["warmup_dates_sha256"]),
            oof_label_days_touched=0,
            drift_bin_edges=edges,
            ci_z=float(doc["ci_z"]),
            min_bin_obs=int(doc["min_bin_obs"]),
            cells_by_key={str(k): dict(v) for k, v in doc["cells_by_key"].items()},
            fallback_by_side_bin={str(k): dict(v) for k, v in doc["fallback_by_side_bin"].items()},
            global_by_bin={str(k): dict(v) for k, v in doc["global_by_bin"].items()},
            r7_falsification_audit=dict(doc["r7_falsification_audit"]),
            cells_by_board_ticket_horizon={str(k): dict(v) for k, v in doc.get("cells_by_board_ticket_horizon", {}).items()},
            cells_by_board_ticket={str(k): dict(v) for k, v in doc.get("cells_by_board_ticket", {}).items()},
            cells_by_slice_ticket_horizon={str(k): dict(v) for k, v in doc.get("cells_by_slice_ticket_horizon", {}).items()},
            cells_by_horizon={str(k): dict(v) for k, v in doc.get("cells_by_horizon", {}).items()},
            r7_by_ticket_rmb={str(k): dict(v) for k, v in doc.get("r7_by_ticket_rmb", {}).items()},
            r7_by_horizon={str(k): dict(v) for k, v in doc.get("r7_by_horizon", {}).items()},
            r7_by_slice={str(k): dict(v) for k, v in doc.get("r7_by_slice", {}).items()},
            r7_by_market_board={str(k): dict(v) for k, v in doc.get("r7_by_market_board", {}).items()},
            calibration_metadata=dict(doc.get("calibration_metadata", {})),
            max_calibrated_maker_exit_notional_rmb=(
                float(raw_max_cap) if raw_max_cap is not None else None
            ),
            maker_exit_notional_buckets_rmb=(
                tuple(int(round(float(x))) for x in raw_buckets)
                if raw_buckets is not None
                else None
            ),
            stratified_phi_table=(
                dict(raw_phi) if isinstance(raw_phi, Mapping) else None
            ),
        )


def calibrate_from_replay_records(
    records: Sequence[MakerExitReplayRecord],
    *,
    drift_bin_edges: Sequence[float] | None = None,
    use_empirical_terciles: bool = False,
    ci_z: float = LCB_UCB_Z_95,
    min_bin_obs: int = 10,
    source_mode: str = "warmup_replay",
    calibration_metadata: Mapping[str, Any] | None = None,
    schema: str = "t0fp.wave3.conditional_exit_calibration.v1",
    max_calibrated_maker_exit_notional_rmb: float | None = None,
    maker_exit_notional_buckets_rmb: Sequence[float] | None = None,
    stratified_phi_table: Mapping[str, Any] | None = None,
) -> ConditionalExitCalibrationTable:
    """将预热期逐笔回放记录按有符号预测漂移分 >=3 档标定，并生成全维 R7 证伪审计。"""
    if not records:
        raise ValueError("标定回放记录不能为空")
    norm_dates, dates_sha = validate_warmup_calibration_dates([r.date for r in records])

    signed_drifts = np.asarray(
        [exit_side_sign(r.entry_side) * r.cond_state["pred_drift_bp"] for r in records],
        dtype=np.float64,
    )
    if drift_bin_edges is not None:
        edges = tuple(float(x) for x in drift_bin_edges)
    elif use_empirical_terciles:
        q33, q67 = np.quantile(signed_drifts, [1.0 / 3.0, 2.0 / 3.0])
        if q67 <= q33 + 1e-9:
            edges = (-5.0, 5.0)
        else:
            edges = (float(q33), float(q67))
    else:
        edges = (-5.0, 5.0)

    if len(edges) < 2 or any(edges[i + 1] <= edges[i] for i in range(len(edges) - 1)):
        raise ValueError("标定分档边界必须至少含 2 个严格递增阈值（>= 3 档）")

    by_full: dict[str, list[MakerExitReplayRecord]] = defaultdict(list)
    by_bth: dict[str, list[MakerExitReplayRecord]] = defaultdict(list)
    by_bt: dict[str, list[MakerExitReplayRecord]] = defaultdict(list)
    by_sl_th: dict[str, list[MakerExitReplayRecord]] = defaultdict(list)
    by_horizon_bin: dict[str, list[MakerExitReplayRecord]] = defaultdict(list)
    by_sb: dict[str, list[MakerExitReplayRecord]] = defaultdict(list)
    by_global: dict[str, list[MakerExitReplayRecord]] = defaultdict(list)

    r7_grp_ticket: dict[str, list[MakerExitReplayRecord]] = defaultdict(list)
    r7_grp_horizon: dict[str, list[MakerExitReplayRecord]] = defaultdict(list)
    r7_grp_slice: dict[str, list[MakerExitReplayRecord]] = defaultdict(list)
    r7_grp_mb: dict[str, list[MakerExitReplayRecord]] = defaultdict(list)

    for r in records:
        sd = exit_side_sign(r.entry_side) * r.cond_state["pred_drift_bp"]
        b_name = _classify_drift_bin(sd, edges)
        by_full[f"{r.market}.{r.board}.{r.entry_side}.{b_name}"].append(r)
        by_sb[f"{r.entry_side}.{b_name}"].append(r)
        by_global[b_name].append(r)
        by_horizon_bin[f"{r.horizon}.{r.entry_side}.{b_name}"].append(r)

        r7_grp_horizon[str(r.horizon)].append(r)
        r7_grp_mb[f"{r.market}.{r.board}"].append(r)

        tk_label = _ticket_bucket_label(r.ticket_rmb) if r.ticket_rmb > 0.0 else None
        if tk_label is not None:
            by_bth[f"{r.market}.{r.board}.{tk_label}.{r.horizon}.{r.entry_side}.{b_name}"].append(r)
            by_bt[f"{r.market}.{r.board}.{tk_label}.{r.entry_side}.{b_name}"].append(r)
            r7_grp_ticket[tk_label].append(r)

        for sl in _slices_for_record(r):
            r7_grp_slice[sl].append(r)
            if tk_label is not None:
                by_sl_th[f"{sl}.{tk_label}.{r.horizon}.{r.entry_side}.{b_name}"].append(r)

    cells_by_key = {
        k: _build_cell_stats(v, ci_z=ci_z, min_bin_obs=min_bin_obs)
        for k, v in sorted(by_full.items())
    }
    cells_by_bth = {
        k: _build_cell_stats(v, ci_z=ci_z, min_bin_obs=min_bin_obs)
        for k, v in sorted(by_bth.items())
    }
    cells_by_bt = {
        k: _build_cell_stats(v, ci_z=ci_z, min_bin_obs=min_bin_obs)
        for k, v in sorted(by_bt.items())
    }
    cells_by_sl_th = {
        k: _build_cell_stats(v, ci_z=ci_z, min_bin_obs=min_bin_obs)
        for k, v in sorted(by_sl_th.items())
    }
    cells_by_h = {
        k: _build_cell_stats(v, ci_z=ci_z, min_bin_obs=min_bin_obs)
        for k, v in sorted(by_horizon_bin.items())
    }
    fallback_by_sb = {
        k: _build_cell_stats(v, ci_z=ci_z, min_bin_obs=min_bin_obs)
        for k, v in sorted(by_sb.items())
    }
    global_by_bin = {
        k: _build_cell_stats(v, ci_z=ci_z, min_bin_obs=min_bin_obs)
        for k, v in sorted(by_global.items())
    }

    r7_audit = _compute_r7_audit(records, edges, cells_by_key, fallback_by_sb, global_by_bin, min_bin_obs)
    r7_by_ticket = {
        k: _compute_r7_audit(v, edges, cells_by_key, fallback_by_sb, global_by_bin, min_bin_obs)
        for k, v in sorted(r7_grp_ticket.items())
    }
    r7_by_horizon = {
        k: _compute_r7_audit(v, edges, cells_by_key, fallback_by_sb, global_by_bin, min_bin_obs)
        for k, v in sorted(r7_grp_horizon.items())
    }
    r7_by_slice = {
        k: _compute_r7_audit(v, edges, cells_by_key, fallback_by_sb, global_by_bin, min_bin_obs)
        for k, v in sorted(r7_grp_slice.items())
    }
    r7_by_mb = {
        k: _compute_r7_audit(v, edges, cells_by_key, fallback_by_sb, global_by_bin, min_bin_obs)
        for k, v in sorted(r7_grp_mb.items())
    }

    meta_dict = dict(calibration_metadata) if calibration_metadata else {}
    meta_dict.setdefault("mandatory_slices_expected", list(MANDATORY_POOL_SLICES))
    meta_dict.setdefault("mandatory_slices_covered", sorted(r7_by_slice.keys()))

    return ConditionalExitCalibrationTable(
        schema=str(schema),
        source_mode=str(source_mode),
        max_calibration_date=norm_dates[-1],
        warmup_dates_count=len(norm_dates),
        warmup_dates_sha256=dates_sha,
        oof_label_days_touched=0,
        drift_bin_edges=edges,
        ci_z=float(ci_z),
        min_bin_obs=int(min_bin_obs),
        cells_by_key=cells_by_key,
        fallback_by_side_bin=fallback_by_sb,
        global_by_bin=global_by_bin,
        r7_falsification_audit=r7_audit,
        cells_by_board_ticket_horizon=cells_by_bth,
        cells_by_board_ticket=cells_by_bt,
        cells_by_slice_ticket_horizon=cells_by_sl_th,
        cells_by_horizon=cells_by_h,
        r7_by_ticket_rmb=r7_by_ticket,
        r7_by_horizon=r7_by_horizon,
        r7_by_slice=r7_by_slice,
        r7_by_market_board=r7_by_mb,
        calibration_metadata=meta_dict,
        max_calibrated_maker_exit_notional_rmb=(
            float(max_calibrated_maker_exit_notional_rmb)
            if max_calibrated_maker_exit_notional_rmb is not None
            else None
        ),
        maker_exit_notional_buckets_rmb=(
            tuple(int(round(float(x))) for x in maker_exit_notional_buckets_rmb)
            if maker_exit_notional_buckets_rmb is not None
            else None
        ),
        stratified_phi_table=(
            dict(stratified_phi_table) if stratified_phi_table is not None else None
        ),
    )


class AsymmetricExecCostModel:
    """波次 3 轨 B 对外统一非对称执行成本接口。"""

    def __init__(
        self,
        book_model: SlicedBookImpactModel,
        calibration_table: ConditionalExitCalibrationTable | None = None,
        *,
        latency_profile: LatencyProfile | None = None,
        fee_bp: float = FEE_BP,
        default_send_lat_ns: int = DEFAULT_SEND_LAT_NS,
    ) -> None:
        self.book_model = book_model
        self.calibration_table = calibration_table
        self.latency_profile = latency_profile
        self.fee_bp = float(fee_bp)
        self.default_send_lat_ns = int(default_send_lat_ns)
        self.ack_lag_ns = (
            int(latency_profile.effective_ack_lag_ns)
            if latency_profile is not None
            else DEFAULT_ACK_LAG_NS
        )

    @classmethod
    def from_calibration_json(
        cls,
        book_json_path: str | Path,
        calibration_json_path: str | Path,
        *,
        latency_profile: LatencyProfile | None = None,
        fee_bp: float = FEE_BP,
    ) -> AsymmetricExecCostModel:
        book_model = SlicedBookImpactModel.from_book_json_path(book_json_path)
        cal_doc = json.loads(Path(calibration_json_path).read_text(encoding="utf-8"))
        cal_table = ConditionalExitCalibrationTable.from_dict(cal_doc)
        return cls(
            book_model=book_model,
            calibration_table=cal_table,
            latency_profile=latency_profile,
            fee_bp=fee_bp,
        )

    def estimate(
        self,
        market: str,
        board: str,
        pool_slice: str,
        slot_idx: int | str,
        side: str,
        order_rmb: float,
        pre_mid: float,
        spread_bp: float,
        l2_depth_rmb: float,
        horizon: str,
        cond_state: Mapping[str, Any],
        *,
        t_place_ns: int | None = None,
        native_pool: str | None = None,
        prior_20d_3m_turnover_med_rmb: float | None = None,
        inv_cap_rmb: float | None = None,
        min_notional_mode: str = "auto",
        tick_size: float = DEFAULT_TICK_SIZE_RMB,
    ) -> dict[str, Any]:
        """返回联合条件成本与事前平仓模式，下游严禁拆分无条件边际量自行拼接。"""
        if side not in SIDES:
            raise ValueError(f"未知开仓方向: {side!r}")
        _, _, k_board = normalize_market_board(market, board)
        cs = validate_cond_state(cond_state, t_place_ns=t_place_ns)
        sign_exit = exit_side_sign(side)
        signed_exit_drift_bp = sign_exit * cs["pred_drift_bp"]

        eff_turnover = (
            float(prior_20d_3m_turnover_med_rmb)
            if prior_20d_3m_turnover_med_rmb is not None
            else max(float(order_rmb) * 20.0, 1.0)
        )
        eff_depth = float(l2_depth_rmb) if (math.isfinite(l2_depth_rmb) and l2_depth_rmb > 0.0) else 0.0
        sizing = size_sliced_t0_order(
            board=k_board,
            market=market,
            side=side,
            ref_price=float(pre_mid),
            target_ticket_rmb=float(order_rmb),
            prior_20d_3m_turnover_med_rmb=eff_turnover,
            pre_opp_l2_depth_rmb=eff_depth,
            inv_cap_rmb=inv_cap_rmb,
            min_notional_mode=min_notional_mode,
        )
        eff_order_rmb = sizing.planned_notional_rmb if sizing.shares > 0 else float(order_rmb)

        entry_res = self.book_model.estimate_entry_impact_bp(
            market=market,
            board=board,
            pool_slice=pool_slice,
            slot_idx=slot_idx,
            side=side,
            order_rmb=eff_order_rmb,
            pre_mid=pre_mid,
            spread_bp=spread_bp,
            l2_depth_rmb=l2_depth_rmb,
            tick_size=tick_size,
            native_pool=native_pool,
        )
        entry_cost_bp = float(entry_res["entry_cost_bp"])

        if self.calibration_table is not None:
            drift_bin, cell = self.calibration_table.lookup(
                market=market,
                board=board,
                entry_side=side,
                signed_exit_drift_bp=signed_exit_drift_bp,
                order_rmb=eff_order_rmb,
                horizon=str(horizon),
                pool_slice=pool_slice,
            )
            maker_exp = float(cell["maker_expected_cost_bp"])
            maker_lcb = float(cell["maker_cost_lcb_bp"])
            maker_ucb = float(cell["maker_cost_ucb_bp"])
            taker_exp = float(cell["taker_expected_cost_bp"])
            taker_lcb = float(cell["taker_cost_lcb_bp"])
            taker_ucb = float(cell["taker_cost_ucb_bp"])
            rec_mode = str(cell["recommended_exit_mode"])
            fill_prob = float(cell["exit_maker_fill_prob"])
            nofill_adv = float(cell["nofill_adverse_drift_bp"])
            early_opp = float(cell["early_fill_opportunity_bp"])
        else:
            # 未挂标定表时的保守解析先验（不利漂移强制回退吃单，避免盲目挂单）
            exit_side = "sell" if side == "buy" else "buy"
            taker_res = self.book_model.estimate_entry_impact_bp(
                market=market,
                board=board,
                pool_slice=pool_slice,
                slot_idx=slot_idx,
                side=exit_side,
                order_rmb=eff_order_rmb,
                pre_mid=pre_mid,
                spread_bp=spread_bp,
                l2_depth_rmb=l2_depth_rmb,
                tick_size=tick_size,
                native_pool=native_pool,
            )
            hs_bp = float(taker_res["half_spread_used_bp"])
            taker_exp = float(taker_res["entry_cost_bp"])
            taker_lcb = max(0.0, taker_exp - 2.0)
            taker_ucb = taker_exp + 2.0
            drift_bin = "adverse" if signed_exit_drift_bp <= -5.0 else (
                "favorable" if signed_exit_drift_bp >= 5.0 else "neutral"
            )
            fill_prob = 0.25 if drift_bin == "adverse" else (0.70 if drift_bin == "favorable" else 0.55)
            nofill_adv = max(0.0, -signed_exit_drift_bp) + (2.0 if drift_bin == "adverse" else 0.0)
            early_opp = max(0.0, 0.25 * signed_exit_drift_bp)
            maker_exp = fill_prob * (-hs_bp + early_opp) + (1.0 - fill_prob) * (taker_exp + nofill_adv)
            maker_lcb = maker_exp - 2.5
            maker_ucb = maker_exp + 2.5
            rec_mode = "maker_then_sweep" if (maker_exp < taker_exp and maker_ucb <= taker_ucb) else "taker_immediate"

        if rec_mode == "maker_then_sweep":
            exit_exp = maker_exp
            exit_lcb = maker_lcb
            exit_ucb = maker_ucb
        else:
            exit_exp = taker_exp
            exit_lcb = taker_lcb
            exit_ucb = taker_ucb

        total_bp = entry_cost_bp + exit_exp + self.fee_bp
        total_ucb_bp = entry_cost_bp + exit_ucb + self.fee_bp

        return {
            "entry_cost_bp": entry_cost_bp,
            "exit_expected_cost_bp": exit_exp,
            "exit_cost_lcb_bp": exit_lcb,
            "exit_cost_ucb_bp": exit_ucb,
            "exit_maker_fill_prob": fill_prob if rec_mode == "maker_then_sweep" else 0.0,
            "nofill_adverse_drift_bp": nofill_adv,
            "early_fill_opportunity_bp": early_opp,
            "recommended_exit_mode": rec_mode,
            "total_roundtrip_cost_bp": total_bp,
            "total_roundtrip_cost_ucb_bp": total_ucb_bp,
            "lot_rejected": bool(sizing.lot_rejected),
            "budget_rejected": bool(sizing.budget_rejected),
            "effective_shares": int(sizing.shares),
            "effective_order_rmb": float(eff_order_rmb),
            "fee_bp": self.fee_bp,
            "drift_bin": drift_bin,
            "horizon": str(horizon),
            "maker_exit_expected_cost_bp": maker_exp,
            "taker_exit_expected_cost_bp": taker_exp,
        }


__all__ = [
    "AsymmetricExecCostModel",
    "BookSnapshotState",
    "ConditionalExitCalibrationTable",
    "DRIFT_BIN_NAMES",
    "F5SettlementInfo",
    "L2TickEvent",
    "LCB_UCB_Z_95",
    "MakerExitReplayRecord",
    "QueueReplayDiag",
    "REQUIRED_COND_STATE_KEYS",
    "WARMUP_CUTOFF_DATE",
    "calibrate_from_replay_records",
    "exit_side_sign",
    "replay_maker_exit_window",
    "sweep_book_ladder_shares",
    "validate_cond_state",
    "validate_warmup_calibration_dates",
]
