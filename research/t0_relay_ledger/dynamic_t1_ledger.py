"""1 亿元整户 A 股 T+1 动态现金接力与防卖先回款重复占用账簿引擎 (Wave 3 Track D)。

严格落实 wave3_four_track_contracts.json (v1.1) 与 Opus 5.5 写码前净室盲审补丁 P3/P4/P6：
1. 完备八项纳秒权益守恒（每次事件转移后 O(1) 校验 |LHS - RHS| < 1e-6 RMB）：
   free_cash_rmb + pending_buy_frozen_cash_rmb + reserved_buyback_cash_rmb
   + settled_spot_mv_rmb + intraday_bought_locked_mv_rmb
   + futures_initial_margin_rmb + futures_variation_cash_rmb + cum_fees_rmb
   == initial_equity_rmb + cum_gross_mtm_pnl_rmb
2. A 股 T+1 股份硬顶：废除硬编码 20,000 股，全部由组合模板按 <=T-1 权重与收盘价换算各股
   真实 t0_settled_shares[code]；当日买入股（含买先开仓与卖先买回）收盘前锁定不可卖。
3. P4 卖先买回准备金防重复占用（Anti-Double-Spend）：
   卖先卖出老股 A 开仓回款全额锁入 reserved_buyback_cash_rmb = filled_shares * limit_up_px(code, date)
   * (1 + buy_fee_rate) 直至 A 完成买回平仓；唯有初始自由现金垫、买先平仓确认回款
   （于 t_ack_ns = t_fill_exch_ns + ack_lag_ns 到账）及卖先买回释放的余量可供给
   t_decision_B_ns >= t_ack_ns 的跨票买单按净边际优先级抢占接力。
4. P3 因果回报时延与 F5 跨夜结算：
   ack_lag_ns 从同目录 events.json 的 trade.latency 直方图实算 p95 桶上界（若退化为 0 或缺失则
   保守保底 >= 50ms，严禁取 0，严禁对 23 个桶上界数组直接求 np.percentile）；
   F5 锁死复用冻结 eval_kernel._resolve_f5_return_and_release / features_and_models.lookup_f5_settlement。
5. P6 分档拆单器 size_sliced_t0_order：
   纳入 0.25 * pre_opp_l2_depth_rmb 上限，20k/30k 档支持 10,000 元下限消除 50-100 元整手断崖，
   保留 legacy_100k_parity (20,000 元下限) 对照并按 pool_slice x price_bucket 分层统计整手拒单率。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date as _date
from decimal import Decimal, ROUND_HALF_UP
import heapq
import math
from typing import Any, Mapping, Sequence

import numpy as np

from algobench.ml.baseline_fill_rules import (
    BUY_FEE,
    CLOSE_PM,
    DAY,
    MINUTE,
    OPEN_AM,
    OPEN_PM,
    CLOSE_AM,
    SECOND,
    SELL_FEE,
)
from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, validate_iso_date
from research.t0_eval_fixture.eval_kernel import (
    BOARDS,
    CHINEXT_LIMIT_MAX_SHARES,
    CausalLeakageError,
    DEFAULT_PRINCIPAL_RMB,
    MAIN_LIMIT_MAX_SHARES,
    MAIN_LOT_SHARES,
    SIDES,
    STAR_LIMIT_MAX_SHARES,
    STAR_MIN_SHARES,
    SignalEvent,
    _resolve_f5_return_and_release,
    infer_board,
)
from research.t0_eval_fixture.execution import Quote, _offset
from research.t0_wave1_xshg.features_and_models import lookup_f5_settlement

# =============================================================================
# 契约常量与标准 26 列 Schema
# =============================================================================

INITIAL_EQUITY_RMB = float(DEFAULT_PRINCIPAL_RMB)  # 100,000,000.0
EQUITY_CONSERVATION_TOL_RMB = 1e-6

DEFAULT_BUY_FEE_RATE = float(BUY_FEE)  # 0.9e-4
DEFAULT_SELL_FEE_RATE = float(SELL_FEE)  # 5.9e-4

DEFAULT_ACK_LAG_NS = 50_000_000  # 50 ms 保守地板
STRESS_ACK_LAG_NS = 500_000_000  # 500 ms 压力档
DEFAULT_SEND_LAG_NS = 5_000_000  # 5 ms 发单在途时延

TARGET_TICKET_BUCKETS_RMB = (20_000.0, 30_000.0, 50_000.0, 100_000.0)
MIN_NOTIONAL_SLICED_20K_30K_RMB = 10_000.0
MIN_NOTIONAL_LEGACY_100K_RMB = 20_000.0
PRIOR_TURNOVER_CAP_RATIO = 0.10
OPP_L2_DEPTH_CAP_RATIO = 0.25

SELL_FIRST_MODE_STRICT = "strict_limit_up_reserve"
SELL_FIRST_MODE_LOCKED_NO_RELAY = "locked_proceeds_no_relay"
VALID_SELL_FIRST_MODES: tuple[str, ...] = (
    SELL_FIRST_MODE_STRICT,
    SELL_FIRST_MODE_LOCKED_NO_RELAY,
)

PRICE_BUCKETS: tuple[str, ...] = ("<=10", "10-30", "30-50", "50-100", ">100")
VALID_LEG_ROLES: tuple[str, ...] = (
    "buy_first_entry",
    "buy_first_exit",
    "sell_first_entry",
    "sell_first_exit",
)

TRACK_C_SIGNAL_STREAM_V1_1_COLS: tuple[str, ...] = (
    "date",
    "decision_at_ns",
    "info_available_at_ns",
    "exit_at_ns",
    "horizon_tag",
    "code",
    "market",
    "board",
    "pool_slice",
    "regime_source",
    "side",
    "resid_edge_bp",
    "resid_edge_lcb_bp",
    "beta_h",
    "beta_20d_mkt",
    "mkt_drift_bp",
    "mkt_drift_lcb_bp",
    "mkt_drift_ucb_bp",
    "gross_edge_lcb_bp",
    "exec_mode",
    "cost_est_bp",
    "cost_ucb_bp",
    "net_edge_lcb_bp",
    "prior_20d_3m_turnover_med_rmb",
    "pre_opp_l2_depth_rmb",
    "suggested_order_rmb",
)

TICK_SIZE_RMB = 0.01

# 同一纳秒时间戳内的确定性分相优先级（确保 ACK 先释放现金再供同刻决策抢占）
_PHASE_ACK = 0
_PHASE_FILL_EXCH = 1
_PHASE_EXIT_SEND = 2
_PHASE_DECISION_BATCH = 3
_PHASE_EOD_ROLLOVER = 4

_LOT_REJECT_REASONS = frozenset({
    "below_100_lot",
    "below_star_200_min_lot",
    "below_min_notional_after_lot_rounding",
})

_EPS_CASH = 1e-9


# =============================================================================
# 异常类型
# =============================================================================

class LedgerConservationError(RuntimeError):
    """完备八项纳秒权益守恒违约 (|LHS - RHS| >= 1e-6 RMB)。"""


class T1InventoryViolationError(RuntimeError):
    """A 股 T+1 股份上限违约（超卖、卖出当日锁定股或未预留平仓股）。"""


class CashDeficitError(RuntimeError):
    """自由现金或买回准备金不足导致穿仓。"""


class RelayCausalityError(CausalLeakageError):
    """跨票接力时序违约、回报时延非法或信号因果链违约。"""


# =============================================================================
# 数据契约类
# =============================================================================

def _require_int_ns(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise RelayCausalityError(f"{name} 必须为精确整数纳秒时间戳，当前为 {type(value).__name__}")
    return int(value)


def _norm_board(code: str, board: str | None) -> str:
    if board is None:
        return infer_board(code)
    b = str(board).strip()
    alias = {"sse_main": "60", "star": "688", "szse_main": "00", "chinext": "300"}
    b = alias.get(b, b)
    if b in BOARDS:
        return b
    return infer_board(code)


@dataclass(frozen=True)
class CandidateSignal:
    """对齐轨 C standardized_signal_stream v1.1 的 26 列候选信号，附可选仿真成交价格字段。"""

    date: str
    decision_at_ns: int
    info_available_at_ns: int
    exit_at_ns: int
    horizon_tag: str
    code: str
    market: str
    board: str
    pool_slice: str
    regime_source: str
    side: str
    resid_edge_bp: float
    resid_edge_lcb_bp: float
    beta_h: float
    beta_20d_mkt: float
    mkt_drift_bp: float
    mkt_drift_lcb_bp: float
    mkt_drift_ucb_bp: float
    gross_edge_lcb_bp: float
    exec_mode: str
    cost_est_bp: float
    cost_ucb_bp: float
    net_edge_lcb_bp: float
    prior_20d_3m_turnover_med_rmb: float
    pre_opp_l2_depth_rmb: float
    suggested_order_rmb: float
    # 可选仿真成交与 F5 字段（不改变 v1.1 26 列标准契约）
    ref_price: float | None = None
    entry_exec_px: float | None = None
    exit_exec_px: float | None = None
    entry_snap_ns: int | None = None
    exit_snap_ns: int | None = None
    is_exit_f5_locked: bool = False
    f5_settle_date: str | None = None
    f5_settle_clock_ns: int | None = None
    f5_settle_px: float | None = None
    entry_filled_ratio: float = 1.0
    order_limit_px: float | None = None
    exit_ref_price: float | None = None

    def __post_init__(self) -> None:
        validate_iso_date(str(self.date))
        t_info = _require_int_ns(self.info_available_at_ns, "info_available_at_ns")
        t_dec = _require_int_ns(self.decision_at_ns, "decision_at_ns")
        t_exit = _require_int_ns(self.exit_at_ns, "exit_at_ns")
        if not (t_info <= t_dec < t_exit):
            raise RelayCausalityError(
                f"信号因果时序违约: info_available_at_ns={t_info}, decision_at_ns={t_dec}, exit_at_ns={t_exit}"
            )
        if self.side not in SIDES:
            raise ValueError(f"非法信号方向 side={self.side!r}")
        _norm_board(self.code, self.board)
        if not math.isfinite(float(self.net_edge_lcb_bp)):
            raise ValueError("net_edge_lcb_bp 必须有限")
        if not (0.0 <= float(self.entry_filled_ratio) <= 1.0):
            raise ValueError("entry_filled_ratio 必须位于 [0, 1]")


@dataclass(frozen=True)
class FillEvent:
    """对齐轨 D fill_event_schema 的 14 字段成交回报事件。"""

    order_id: str
    leg_role: str
    code: str
    side: str
    t_order_send_ns: int
    t_fill_exch_ns: int
    t_ack_ns: int
    filled_shares: int
    fill_px: float
    fee_rmb: float
    is_f5_locked: bool = False
    f5_settle_date: str | None = None
    f5_settle_clock_ns: int | None = None
    f5_settle_px: float | None = None

    def __post_init__(self) -> None:
        if self.leg_role not in VALID_LEG_ROLES:
            raise ValueError(f"未知 leg_role: {self.leg_role!r}")
        if self.side not in SIDES:
            raise ValueError(f"未知 side: {self.side!r}")
        if isinstance(self.filled_shares, bool) or not isinstance(self.filled_shares, (int, np.integer)):
            raise ValueError("filled_shares 必须为精确整数（严禁用浮点期望成交 p*qty 入账）")
        if int(self.filled_shares) < 0:
            raise ValueError("filled_shares 不能为负")
        t_send = _require_int_ns(self.t_order_send_ns, "t_order_send_ns")
        t_fill = _require_int_ns(self.t_fill_exch_ns, "t_fill_exch_ns")
        t_ack = _require_int_ns(self.t_ack_ns, "t_ack_ns")
        if not self.is_f5_locked:
            if not (t_send <= t_fill < t_ack):
                raise RelayCausalityError(
                    f"非 F5 成交回报时延违约（严禁 ack_lag_ns <= 0）: send={t_send}, fill={t_fill}, ack={t_ack}"
                )
        else:
            if self.f5_settle_date is None or self.f5_settle_clock_ns is None or self.f5_settle_px is None:
                raise ValueError("F5 锁死事件必须提供 f5_settle_date / f5_settle_clock_ns / f5_settle_px")
            validate_iso_date(str(self.f5_settle_date))
            _require_int_ns(self.f5_settle_clock_ns, "f5_settle_clock_ns")
            if not (math.isfinite(float(self.f5_settle_px)) and float(self.f5_settle_px) > 0.0):
                raise ValueError("f5_settle_px 必须为有限正数")
        if int(self.filled_shares) > 0 and not (math.isfinite(float(self.fill_px)) and float(self.fill_px) > 0.0):
            raise ValueError("有成交回报的 fill_px 必须有限且为正")
        if not (math.isfinite(float(self.fee_rmb)) and float(self.fee_rmb) >= 0.0):
            raise ValueError("fee_rmb 必须为非负有限数")


@dataclass
class FuturesOverlayPosition:
    """宽基股指期货多头替代底仓头寸（使用 IF/IC/IM 族名，不含具体合约月份代码）。"""

    instrument: str
    units: float
    mark_px: float
    margin_rate: float = 0.15

    def __post_init__(self) -> None:
        if not self.instrument or not isinstance(self.instrument, str):
            raise ValueError("instrument 必须为非空字符串")
        if not (math.isfinite(float(self.units)) and math.isfinite(float(self.mark_px)) and float(self.mark_px) > 0.0):
            raise ValueError("期货头寸手数与盯市价必须合法")
        if not (0.0 < float(self.margin_rate) <= 1.0):
            raise ValueError("margin_rate 必须位于 (0, 1]")


@dataclass(frozen=True)
class LedgerSnapshot:
    """任意纳秒事件点的八项权益守恒快照。"""

    ts_abs_ns: int
    date: str
    free_cash_rmb: float
    pending_buy_frozen_cash_rmb: float
    reserved_buyback_cash_rmb: float
    settled_spot_mv_rmb: float
    intraday_bought_locked_mv_rmb: float
    futures_initial_margin_rmb: float
    futures_variation_cash_rmb: float
    cum_fees_rmb: float
    initial_equity_rmb: float
    cum_gross_mtm_pnl_rmb: float
    conservation_err_rmb: float
    total_equity_net_rmb: float
    underweight_recovery_cash_rmb: float = 0.0
    base_underweight_mv_rmb: float = 0.0
    total_reserve_deficit_rmb: float = 0.0


@dataclass(frozen=True)
class SizedOrderResult:
    """P6 分档拆单器输出。"""

    shares: int
    planned_notional_rmb: float
    raw_budget_rmb: float
    min_notional_rmb: float
    price_bucket: str
    reason: str
    lot_rejected: bool
    binding_cap: str


# =============================================================================
# 交易所规则价格工具、时延直方图与 P6 分档拆单器
# =============================================================================

def classify_price_bucket(price: float) -> str:
    p = float(price)
    if p <= 10.0:
        return "<=10"
    if p <= 30.0:
        return "10-30"
    if p <= 50.0:
        return "30-50"
    if p <= 100.0:
        return "50-100"
    return ">100"


def round_tick_half_up(price: float, tick: float = TICK_SIZE_RMB) -> float:
    t = Decimal(str(tick))
    d = (Decimal(str(float(price))) / t).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * t
    return float(d)


def compute_limit_prices(
    prev_close: float,
    board: str,
    *,
    is_st: bool = False,
) -> tuple[float, float]:
    """按沪深交易规则计算涨跌幅限制价格（前收 x (1 ± 比例)，四舍五入至 0.01 元）。"""
    if not (math.isfinite(prev_close) and prev_close > 0.0):
        raise ValueError(f"前收盘价必须有限且为正: {prev_close}")
    b = _norm_board("", board) if board in BOARDS or board in {"sse_main", "star", "szse_main", "chinext"} else str(board)
    if b in ("688", "300"):
        ratio = 0.20
    else:
        ratio = 0.05 if is_st else 0.10
    down_px = max(TICK_SIZE_RMB, round_tick_half_up(prev_close * (1.0 - ratio)))
    up_px = max(down_px, round_tick_half_up(prev_close * (1.0 + ratio)))
    return down_px, up_px


def compute_price_cage_limit(
    ref_price: float,
    side: str,
    board: str,
    limit_down_px: float,
    limit_up_px: float,
) -> float:
    """连续竞价有效申报价格范围（沪 3.3.14/6.8；深 3.3.16），并裁剪在涨跌停内。"""
    if side not in SIDES:
        raise ValueError(f"未知方向: {side!r}")
    b = str(board)
    if side == "buy":
        if b == "688":
            raw = ref_price * 1.02
        else:
            raw = max(ref_price * 1.02, ref_price + 10.0 * TICK_SIZE_RMB)
        return float(min(limit_up_px, max(limit_down_px, round_tick_half_up(raw))))
    if b == "688":
        raw = ref_price * 0.98
    else:
        raw = min(ref_price * 0.98, ref_price - 10.0 * TICK_SIZE_RMB)
    return float(max(limit_down_px, min(limit_up_px, round_tick_half_up(raw))))


def _histogram_quantile_upper_ns(
    doc: Mapping[str, Any],
    *,
    metric_prefix: str,
    quantile: float,
    market: str | None = None,
) -> tuple[int | None, int, list[int]]:
    upper_raw = doc.get("latency_upper_ns")
    if not isinstance(upper_raw, Sequence) or isinstance(upper_raw, (str, bytes)) or not upper_raw:
        raise ValueError("直方图文档缺少合法 latency_upper_ns 桶上界数组")
    uppers = [int(x) for x in upper_raw]
    n_bins = len(uppers)
    counts = np.zeros(n_bins, dtype=np.int64)
    for g_name, g_obj in doc.get("groups", {}).items():
        if market is not None and not str(g_name).startswith(f"{market}."):
            continue
        cols = list(g_obj.get("columns", ()))
        col_idx = {str(c): i for i, c in enumerate(cols)}
        values = g_obj.get("values", ())
        for b_i in range(n_bins):
            col_name = f"{metric_prefix}.{b_i}"
            j = col_idx.get(col_name)
            if j is None:
                continue
            for row in values:
                val = row[j]
                if val is not None:
                    counts[b_i] += int(val)
    total = int(counts.sum())
    if total <= 0:
        return None, 0, uppers
    cdf = np.cumsum(counts, dtype=np.int64)
    target = float(quantile) * float(total)
    pos = int(np.searchsorted(cdf, target, side="left"))
    pos = min(max(pos, 0), n_bins - 1)
    return int(uppers[pos]), total, uppers


def estimate_ack_lag_ns_from_histogram(
    events_doc: Mapping[str, Any] | None,
    *,
    quantile: float = 0.95,
    metric_prefix: str = "trade.latency",
    market: str | None = None,
    min_ack_lag_ns: int = DEFAULT_ACK_LAG_NS,
    clock_doc: Mapping[str, Any] | None = None,
    use_clock_fallback: bool = False,
) -> dict[str, Any]:
    """从 events.json 的 23 档延迟直方图频数实算 p95 桶上界作为 ack_lag_ns。

    严禁对 23 个桶上界数组直接求 np.percentile；严禁返回 ack_lag_ns <= 0。
    当 events.json 缺失、无匹配市场组或全部频数落在 0ns 退化桶（如沪市 received_time == data_time）时，
    标记 degenerate_zero_clock=True，默认保底 >= min_ack_lag_ns（50ms），仅当显式启用
    use_clock_fallback=True 且提供 clock_doc 时回退至 clock.latency 分位数（仍保底 >= min_ack_lag_ns）。
    """
    if not (0.0 < float(quantile) <= 1.0):
        raise ValueError("quantile 必须位于 (0, 1]")
    min_lag = _require_int_ns(min_ack_lag_ns, "min_ack_lag_ns")
    if min_lag <= 0:
        raise RelayCausalityError(f"min_ack_lag_ns 必须严格为正（严禁取 0），当前为 {min_lag}")

    raw_q_ns: int | None = None
    total_obs = 0
    if events_doc is not None:
        raw_q_ns, total_obs, _ = _histogram_quantile_upper_ns(
            events_doc,
            metric_prefix=metric_prefix,
            quantile=quantile,
            market=market,
        )

    clock_q_ns: int | None = None
    clock_obs = 0
    if clock_doc is not None:
        clock_q_ns, clock_obs, _ = _histogram_quantile_upper_ns(
            clock_doc,
            metric_prefix="clock.latency",
            quantile=quantile,
            market=market,
        )

    degenerate = raw_q_ns is None or raw_q_ns <= 0
    source = "events_histogram"
    if not degenerate and raw_q_ns is not None:
        eff_ns = max(min_lag, int(raw_q_ns))
        if raw_q_ns < min_lag:
            source = "events_histogram_floored"
    elif use_clock_fallback and clock_q_ns is not None and clock_q_ns > 0:
        eff_ns = max(min_lag, int(clock_q_ns))
        source = "clock_histogram_fallback"
    else:
        eff_ns = min_lag
        source = "conservative_default_floor"

    return {
        "effective_ack_lag_ns": int(eff_ns),
        "raw_events_quantile_ns": raw_q_ns,
        "events_total_obs": int(total_obs),
        "clock_quantile_ns": clock_q_ns,
        "clock_total_obs": int(clock_obs),
        "quantile": float(quantile),
        "metric_prefix": metric_prefix,
        "market_filter": market if market is not None else "ALL",
        "min_ack_lag_ns": int(min_lag),
        "degenerate_zero_clock": bool(degenerate),
        "source": source,
    }


def resolve_min_notional_rmb(target_ticket_rmb: float, min_notional_mode: str = "auto") -> float:
    if min_notional_mode == "sliced_20k_30k":
        return MIN_NOTIONAL_SLICED_20K_30K_RMB
    if min_notional_mode == "legacy_100k_parity":
        return MIN_NOTIONAL_LEGACY_100K_RMB
    if min_notional_mode == "auto":
        return MIN_NOTIONAL_SLICED_20K_30K_RMB if float(target_ticket_rmb) <= 30_000.0 else MIN_NOTIONAL_LEGACY_100K_RMB
    raise ValueError(f"未知 min_notional_mode: {min_notional_mode!r}")


def size_sliced_t0_order(
    *,
    board: str,
    side: str,
    ref_price: float,
    target_ticket_rmb: float,
    prior_20d_3m_turnover_med_rmb: float,
    pre_opp_l2_depth_rmb: float,
    inv_cap_rmb: float,
    sellable_shares: int | None = None,
    free_cash_cap_rmb: float | None = None,
    min_notional_mode: str = "auto",
) -> SizedOrderResult:
    """波次 3 P6 分档拆单定量器（独立于冻结 eval_kernel.size_compromise_100k_order）：

    raw_budget_rmb = min(target_ticket_rmb, 0.10 * prior_20d_3m_turnover_med_rmb,
                         0.25 * pre_opp_l2_depth_rmb, inv_cap_rmb[, free_cash_cap_rmb])
    严格执行科创板 688（200 股起 + 1 股递增，卖余额 <200 股一次性全清）与主板/创业板（100 股整手，
    卖余额含零股且一次性全清解锁），并精确标记 lot_rejected 供分层拒单率监控。
    """
    if side not in SIDES:
        raise ValueError(f"未知方向: {side!r}")
    b = _norm_board("", board) if board in BOARDS or board in {"sse_main", "star", "szse_main", "chinext"} else str(board)
    if b not in BOARDS:
        raise ValueError(f"未知板块: {board!r}")
    p_bucket = classify_price_bucket(ref_price) if (math.isfinite(ref_price) and ref_price > 0.0) else "<=10"
    min_notional = resolve_min_notional_rmb(target_ticket_rmb, min_notional_mode)

    if not (math.isfinite(ref_price) and ref_price > 0.0):
        return SizedOrderResult(0, 0.0, 0.0, min_notional, p_bucket, "invalid_ref_price", False, "price")
    if not (math.isfinite(target_ticket_rmb) and target_ticket_rmb > 0.0):
        return SizedOrderResult(0, 0.0, 0.0, min_notional, p_bucket, "invalid_target_ticket", False, "target")
    if not (math.isfinite(prior_20d_3m_turnover_med_rmb) and prior_20d_3m_turnover_med_rmb > 0.0):
        return SizedOrderResult(0, 0.0, 0.0, min_notional, p_bucket, "zero_prior_liquidity", False, "turnover_cap")
    if not (math.isfinite(pre_opp_l2_depth_rmb) and pre_opp_l2_depth_rmb > 0.0):
        return SizedOrderResult(0, 0.0, 0.0, min_notional, p_bucket, "zero_opp_l2_depth", False, "l2_depth_cap")
    if sellable_shares is not None and int(sellable_shares) <= 0:
        return SizedOrderResult(0, 0.0, 0.0, min_notional, p_bucket, "no_t1_sellable_inventory", False, "inventory_cap")

    caps: list[tuple[str, float]] = [
        ("target_ticket", float(target_ticket_rmb)),
        ("turnover_10pct", PRIOR_TURNOVER_CAP_RATIO * float(prior_20d_3m_turnover_med_rmb)),
        ("opp_l2_depth_25pct", OPP_L2_DEPTH_CAP_RATIO * float(pre_opp_l2_depth_rmb)),
        ("inventory_cap", max(0.0, float(inv_cap_rmb))),
    ]
    if sellable_shares is not None:
        caps.append(("t1_sellable_shares", float(int(sellable_shares)) * float(ref_price)))
    if free_cash_cap_rmb is not None:
        caps.append(("free_cash_cap", max(0.0, float(free_cash_cap_rmb))))

    binding_cap, raw_budget = min(caps, key=lambda kv: kv[1])
    if raw_budget + _EPS_CASH < min_notional:
        return SizedOrderResult(0, 0.0, raw_budget, min_notional, p_bucket, "below_min_notional_budget", False, binding_cap)

    max_shares_cash = int(math.floor(raw_budget / float(ref_price) + 1e-9))
    if sellable_shares is not None:
        max_shares = min(max_shares_cash, int(sellable_shares))
    else:
        max_shares = max_shares_cash
    if max_shares <= 0:
        return SizedOrderResult(0, 0.0, raw_budget, min_notional, p_bucket, "below_100_lot", True, binding_cap)

    board_order_cap = (
        STAR_LIMIT_MAX_SHARES
        if b == "688"
        else (CHINEXT_LIMIT_MAX_SHARES if b == "300" else MAIN_LIMIT_MAX_SHARES)
    )
    capped = min(max_shares, board_order_cap)

    if b == "688":
        if capped >= STAR_MIN_SHARES:
            shares = capped
        elif side == "sell" and sellable_shares is not None and int(sellable_shares) < STAR_MIN_SHARES and capped == int(sellable_shares):
            shares = capped
        else:
            return SizedOrderResult(0, 0.0, raw_budget, min_notional, p_bucket, "below_star_200_min_lot", True, binding_cap)
    else:
        if side == "sell" and sellable_shares is not None and capped == int(sellable_shares) and (capped % MAIN_LOT_SHARES != 0):
            shares = capped
        else:
            shares = (capped // MAIN_LOT_SHARES) * MAIN_LOT_SHARES
            if shares < MAIN_LOT_SHARES:
                return SizedOrderResult(0, 0.0, raw_budget, min_notional, p_bucket, "below_100_lot", True, binding_cap)

    planned = float(shares) * float(ref_price)
    if planned + _EPS_CASH < min_notional:
        return SizedOrderResult(
            0,
            0.0,
            raw_budget,
            min_notional,
            p_bucket,
            "below_min_notional_after_lot_rounding",
            True,
            binding_cap,
        )

    return SizedOrderResult(int(shares), planned, raw_budget, min_notional, p_bucket, "ok", False, binding_cap)


# =============================================================================
# F5 跨夜结算适配器（直接复用冻结实现）
# =============================================================================

def resolve_f5_from_eval_kernel_event(
    ev: SignalEvent,
    entry_price: float,
    *,
    f5_quotes_by_code: Mapping[str, Sequence[Quote]] | None = None,
    through_date: str = DEV_MAX_DATE,
) -> tuple[str, int, float]:
    """直接复用冻结 eval_kernel._resolve_f5_return_and_release，转为 (date, clock_ns, settle_px)。"""
    gross_bp, mat_date_or_open, rel_abs_ns = _resolve_f5_return_and_release(
        ev,
        float(entry_price),
        f5_quotes_by_code=f5_quotes_by_code,
        through_date=through_date,
    )
    if mat_date_or_open == "open":
        settle_date = str(through_date)
        settle_clock_ns = int(CLOSE_PM)
    else:
        settle_date = str(mat_date_or_open)
        settle_clock_ns = int(rel_abs_ns % DAY)
    ret = float(gross_bp) * 1e-4
    if ev.side == "buy":
        settle_px = float(entry_price) * (1.0 + ret)
    else:
        denom = 1.0 + ret
        settle_px = float(entry_price) / denom if denom > 1e-9 else float(entry_price) * 1e3
    return settle_date, settle_clock_ns, max(TICK_SIZE_RMB, float(settle_px))


def resolve_f5_from_lookup_table(
    f5_tables: Mapping[str, np.ndarray],
    *,
    side: str,
    day_idx: int,
    t_exit_ns: int,
    code_id: int,
    ckpt_times_ns: np.ndarray,
    cum_adj: np.ndarray,
    terminal_mark_unadj: np.ndarray,
    trading_dates: Sequence[str],
) -> tuple[str, int, float]:
    """直接复用 research.t0_wave1_xshg.features_and_models.lookup_f5_settlement。"""
    if side not in SIDES:
        raise ValueError(f"未知 side: {side!r}")
    res_day, res_clk, _res_clean, res_exec = lookup_f5_settlement(
        f5_tables,
        side_tag=side,
        day_idx=np.asarray([int(day_idx)], dtype=np.int64),
        t_exit_ns=np.asarray([int(t_exit_ns)], dtype=np.int64),
        code_id=np.asarray([int(code_id)], dtype=np.int64),
        ckpt_times_ns=ckpt_times_ns,
        cum_adj=cum_adj,
        terminal_mark_unadj=terminal_mark_unadj,
    )
    r_d = int(res_day[0])
    n_days = len(trading_dates)
    settle_date = str(trading_dates[min(max(r_d, 0), n_days - 1)])
    settle_clk = int(res_clk[0])
    settle_px = float(res_exec[0])
    if not (math.isfinite(settle_px) and settle_px > 0.0):
        raise ValueError(f"lookup_f5_settlement 返回非法结算价: {settle_px}")
    return settle_date, settle_clk, settle_px


# =============================================================================
# 内部状态对象
# =============================================================================

@dataclass
class _PendingBuyEntryOrder:
    order_id: str
    leg_id: str
    code: str
    qty: int
    order_limit_px: float
    frozen_cash_rmb: float
    consumed_cash_rmb: float = 0.0
    filled_shares: int = 0
    t_decision_ns: int = 0
    t_order_send_ns: int = 0
    fill_received: bool = False
    acked: bool = False
    funded_by_relay_cash: bool = False
    ref_px: float | None = None
    estimated_impact_cost_rmb: float = 0.0


@dataclass
class _PendingSellFirstEntryOrder:
    order_id: str
    leg_id: str
    code: str
    qty: int
    order_limit_px: float
    limit_up_px_at_send: float
    topup_at_send_rmb: float
    filled_shares: int = 0
    t_decision_ns: int = 0
    t_order_send_ns: int = 0
    fill_received: bool = False
    acked: bool = False
    ref_px: float | None = None
    estimated_impact_cost_rmb: float = 0.0
    sell_first_mode: str = SELL_FIRST_MODE_STRICT


@dataclass
class _PendingExitOrder:
    order_id: str
    leg_id: str
    leg_role: str  # "buy_first_exit" | "sell_first_exit"
    code: str
    qty: int
    filled_shares: int = 0
    t_order_send_ns: int = 0
    fill_received: bool = False
    acked: bool = False
    is_f5_locked: bool = False
    ref_px: float | None = None
    underweight_transferred_shares: int = 0
    last_fill_px: float = 0.0


@dataclass
class _AwaitingAckSoldLot:
    order_id: str
    leg_id: str
    leg_role: str  # "buy_first_exit" | "sell_first_entry"
    code: str
    filled_shares: int
    fill_px: float
    gross_rmb: float
    fee_rmb: float
    t_ack_ns: int


@dataclass
class _OpenLeg:
    leg_id: str
    side: str  # "buy" (buy-first) | "sell" (sell-first)
    code: str
    open_date: str
    remaining_shares: int
    entry_filled_shares: int
    entry_avg_px: float
    reserved_exit_shares: int = 0  # buy-first 预留的可卖老股
    reserved_cash_rmb: float = 0.0  # sell-first 锁定的买回准备金
    reserve_deficit_rmb: float = 0.0  # D-1 跨夜追保未补齐缺口
    sell_first_mode: str = SELL_FIRST_MODE_STRICT
    entry_fee_rmb: float = 0.0
    had_f5_lock: bool = False
    had_underweight_transfer: bool = False
    f5_locked: bool = False
    f5_settle_date: str | None = None
    f5_settle_clock_ns: int | None = None
    f5_settle_px: float | None = None
    closed: bool = False


# =============================================================================
# 核心状态机：DynamicT1RelayLedger
# =============================================================================

class DynamicT1RelayLedger:
    """1 亿元整户 A 股 T+1 动态现金接力与防卖先回款重复占用状态机。"""

    def __init__(
        self,
        *,
        current_date: str,
        initial_equity_rmb: float = INITIAL_EQUITY_RMB,
        initial_free_cash_rmb: float,
        initial_settled_shares: Mapping[str, int],
        initial_marks: Mapping[str, float],
        limit_up_prices: Mapping[str, float],
        limit_down_prices: Mapping[str, float],
        initial_futures_positions: Sequence[FuturesOverlayPosition] = (),
        futures_initial_margin_rmb: float = 0.0,
        futures_variation_cash_rmb: float = 0.0,
        buy_fee_rate: float = DEFAULT_BUY_FEE_RATE,
        sell_fee_rate: float = DEFAULT_SELL_FEE_RATE,
        ack_lag_ns: int = DEFAULT_ACK_LAG_NS,
        send_lag_ns: int = DEFAULT_SEND_LAG_NS,
        conservation_tol_rmb: float = EQUITY_CONSERVATION_TOL_RMB,
        record_history: bool = False,
        sell_first_mode: str = SELL_FIRST_MODE_STRICT,
        code_boards: Mapping[str, str] | None = None,
    ) -> None:
        validate_iso_date(current_date)
        if sell_first_mode not in VALID_SELL_FIRST_MODES:
            raise ValueError(f"未知 sell_first_mode: {sell_first_mode!r} (合法: {VALID_SELL_FIRST_MODES})")
        ack_checked = _require_int_ns(ack_lag_ns, "ack_lag_ns")
        send_checked = _require_int_ns(send_lag_ns, "send_lag_ns")
        if ack_checked <= 0:
            raise RelayCausalityError(f"ack_lag_ns 必须严格 > 0（严禁取 0），当前为 {ack_checked}")
        if send_checked < 0:
            raise RelayCausalityError(f"send_lag_ns 不能为负，当前为 {send_checked}")
        if initial_free_cash_rmb < -_EPS_CASH:
            raise CashDeficitError(f"初始自由现金不能为负: {initial_free_cash_rmb}")
        if futures_initial_margin_rmb < -_EPS_CASH or futures_variation_cash_rmb < -_EPS_CASH:
            raise CashDeficitError("初始期指保证金与变动保证金缓冲不能为负")

        self.current_date = str(current_date)
        self.initial_equity_rmb = float(initial_equity_rmb)
        self.buy_fee_rate = float(buy_fee_rate)
        self.sell_fee_rate = float(sell_fee_rate)
        self.ack_lag_ns = ack_checked
        self.send_lag_ns = send_checked
        self.conservation_tol_rmb = float(conservation_tol_rmb)
        self.record_history = bool(record_history)
        self.sell_first_mode = str(sell_first_mode)
        self._code_boards: dict[str, str] = (
            {str(k): _norm_board(str(k), v) for k, v in code_boards.items()}
            if code_boards
            else {}
        )

        # 现金与费用账户
        self.free_cash_rmb = max(0.0, float(initial_free_cash_rmb))
        self.initial_free_cash_rmb = self.free_cash_rmb
        self.pending_buy_frozen_cash_rmb = 0.0
        self.reserved_buyback_cash_rmb = 0.0
        self.underweight_recovery_cash_rmb = 0.0
        self.futures_initial_margin_rmb = max(0.0, float(futures_initial_margin_rmb))
        self.futures_variation_cash_rmb = max(0.0, float(futures_variation_cash_rmb))
        self.cum_fees_rmb = 0.0
        self.cum_gross_mtm_pnl_rmb = 0.0

        # 持仓与行情
        self.t0_settled_shares: dict[str, int] = {}
        self.settled_live_shares: dict[str, int] = {}
        self.intraday_bought_shares: dict[str, int] = {}
        self.pending_sell_order_shares: dict[str, int] = {}
        self.reserved_buy_first_exit_shares: dict[str, int] = {}
        self.cum_sold_shares: dict[str, int] = {}
        self.base_underweight_shares: dict[str, int] = {}
        self.underweight_recovery_cash_by_code: dict[str, float] = {}

        self.last_mark_px: dict[str, float] = {str(k): float(v) for k, v in initial_marks.items()}
        self.limit_up_px: dict[str, float] = {str(k): float(v) for k, v in limit_up_prices.items()}
        self.limit_down_px: dict[str, float] = {str(k): float(v) for k, v in limit_down_prices.items()}

        mv_terms: list[float] = []
        for code, qty in initial_settled_shares.items():
            q = int(qty)
            if q < 0:
                raise T1InventoryViolationError(f"初始底仓股数不能为负: {q}")
            if q == 0:
                continue
            c = str(code)
            px = self.last_mark_px[c]
            if not (math.isfinite(px) and px > 0.0):
                raise ValueError(f"初始持仓缺乏有效盯市价: {px}")
            self.t0_settled_shares[c] = q
            self.settled_live_shares[c] = q
            mv_terms.append(float(q) * px)

        self._initial_base_shares: dict[str, int] = dict(self.t0_settled_shares)
        self._settled_live_mv_rmb = math.fsum(mv_terms)
        self._awaiting_ack_proceeds_mv_rmb = 0.0
        self._intraday_bought_locked_mv_rmb = 0.0
        self._base_underweight_mv_rmb = 0.0

        self.futures_positions: dict[str, FuturesOverlayPosition] = {
            p.instrument: FuturesOverlayPosition(p.instrument, float(p.units), float(p.mark_px), float(p.margin_rate))
            for p in initial_futures_positions
        }
        self._init_fut_total_cash = self.futures_initial_margin_rmb + self.futures_variation_cash_rmb
        self.cum_futures_mtm_pnl_rmb = 0.0
        self.futures_mtm_pnl_by_instrument: dict[str, float] = {
            inst: 0.0 for inst in self.futures_positions
        }

        # 订单、在途回报、持仓腿与互斥锁
        self._pending_buy_orders: dict[str, _PendingBuyEntryOrder] = {}
        self._pending_sell_entry_orders: dict[str, _PendingSellFirstEntryOrder] = {}
        self._pending_exit_orders: dict[str, _PendingExitOrder] = {}
        self._awaiting_ack_sold_lots: dict[str, _AwaitingAckSoldLot] = {}
        self._open_legs: dict[str, _OpenLeg] = {}
        self._active_locks: set[tuple[str, str]] = set()
        self._last_relay_release_ack_ns: int = -1

        # 审计与遥测
        self.event_count = 0
        self.max_conservation_err_rmb = 0.0
        self.min_free_cash_rmb = self.free_cash_rmb
        self.peak_reserved_buyback_cash_rmb = 0.0
        self.peak_pending_buy_frozen_cash_rmb = 0.0
        self.relay_funded_buys_count = 0
        self.relay_cash_inflows_rmb = 0.0
        self.buy_first_exit_inflows_rmb = 0.0
        self.sell_first_surplus_released_rmb = 0.0
        self.margin_call_events = 0
        self.total_margin_calls_rmb = 0.0
        self.reserve_topup_shortfall_events = 0
        self.reserve_topup_shortfall_rmb = 0.0
        self.total_reserve_deficit_rmb = 0.0
        self.peak_reserve_deficit_rmb = 0.0
        self.cum_underweight_mtm_pnl_rmb = 0.0
        self.peak_underweight_notional_rmb = 0.0
        self.forced_underweight_events = 0
        self.total_forced_underweight_shares = 0
        self.underweight_recovered_shares = 0
        self.underweight_gt_1_lot_events = 0
        self.f5_locked_events = 0
        self.filled_entries = 0
        self.filled_exits = 0
        self.total_notional_rmb = 0.0
        self.reject_counts: dict[str, int] = {}
        self.snapshots: list[LedgerSnapshot] = []
        self._last_ts_abs_ns = _offset(self.current_date)

        # 波次 2 D1 分侧拆账累计器
        self._side_stats: dict[str, dict[str, Any]] = {
            "buy_first": {
                "filled_entries": 0,
                "filled_exits": 0,
                "entry_notional_rmb": 0.0,
                "exit_notional_rmb": 0.0,
                "realized_closed_gross_pnl_rmb": 0.0,
                "fees_rmb": 0.0,
                "slippage_rmb": 0.0,
                "estimated_impact_cost_rmb": 0.0,
                "f5_locked_count": 0,
                "f5_realized_gross_pnl_rmb": 0.0,
                "f5_fees_rmb": 0.0,
            },
            "sell_first": {
                "filled_entries": 0,
                "filled_exits": 0,
                "entry_notional_rmb": 0.0,
                "exit_notional_rmb": 0.0,
                "realized_closed_gross_pnl_rmb": 0.0,
                "fees_rmb": 0.0,
                "slippage_rmb": 0.0,
                "estimated_impact_cost_rmb": 0.0,
                "f5_locked_count": 0,
                "f5_realized_gross_pnl_rmb": 0.0,
                "f5_fees_rmb": 0.0,
            },
        }

        # 初态守恒硬校验
        self._assert_invariants(self._last_ts_abs_ns)

    @property
    def settled_spot_mv_rmb(self) -> float:
        return self._settled_live_mv_rmb + self._awaiting_ack_proceeds_mv_rmb

    @property
    def intraday_bought_locked_mv_rmb(self) -> float:
        return self._intraday_bought_locked_mv_rmb

    @property
    def base_underweight_mv_rmb(self) -> float:
        return self._base_underweight_mv_rmb

    @property
    def total_equity_net_rmb(self) -> float:
        return self.initial_equity_rmb + self.cum_gross_mtm_pnl_rmb - self.cum_fees_rmb

    def _board_for_code(self, code: str) -> str:
        b = self._code_boards.get(code)
        if b is not None:
            return b
        return infer_board(code)

    def _recompute_total_reserve_deficit(self) -> float:
        total = math.fsum(
            leg.reserve_deficit_rmb
            for leg in self._open_legs.values()
            if leg.side == "sell" and not leg.closed and leg.reserve_deficit_rmb > 0.0
        )
        if total < _EPS_CASH:
            total = 0.0
        self.total_reserve_deficit_rmb = total
        if total > self.peak_reserve_deficit_rmb:
            self.peak_reserve_deficit_rmb = total
        return total

    def _max_affordable_buyback_shares(
        self,
        code: str,
        max_shares: int,
        fill_px: float,
        eff_fee_rate: float,
        avail_cash_rmb: float,
    ) -> int:
        if max_shares <= 0 or fill_px <= 0.0 or avail_cash_rmb <= 0.0:
            return 0
        unit_cost = float(fill_px) * (1.0 + max(0.0, float(eff_fee_rate)))
        raw_q = int(math.floor(float(avail_cash_rmb) / unit_cost + 1e-9))
        q = min(int(max_shares), max(0, raw_q))
        board = self._board_for_code(code)
        if board == "688":
            if q < STAR_MIN_SHARES:
                return 0
        else:
            q = (q // MAIN_LOT_SHARES) * MAIN_LOT_SHARES
            if q < MAIN_LOT_SHARES:
                return 0
        # 二次防浮点舍入越界校验
        while q > 0 and float(q) * unit_cost > float(avail_cash_rmb) + _EPS_CASH:
            if board == "688":
                q -= 1
                if q < STAR_MIN_SHARES:
                    return 0
            else:
                q -= MAIN_LOT_SHARES
        return max(0, q)

    def replenish_reserve_deficits(self, ts_abs_ns: int) -> float:
        """当自由现金回笼时优先补齐跨夜卖先腿准备金缺口（strict_limit_up_reserve）。"""
        if self.total_reserve_deficit_rmb <= _EPS_CASH or self.free_cash_rmb <= _EPS_CASH:
            return 0.0
        pulled_total = 0.0
        for leg_id in sorted(self._open_legs):
            if self.free_cash_rmb <= _EPS_CASH:
                break
            leg = self._open_legs[leg_id]
            if (
                leg.side != "sell"
                or leg.closed
                or leg.sell_first_mode != SELL_FIRST_MODE_STRICT
                or leg.reserve_deficit_rmb <= _EPS_CASH
            ):
                continue
            pull = min(leg.reserve_deficit_rmb, self.free_cash_rmb)
            self.free_cash_rmb -= pull
            self.reserved_buyback_cash_rmb += pull
            leg.reserved_cash_rmb += pull
            leg.reserve_deficit_rmb -= pull
            if leg.reserve_deficit_rmb < _EPS_CASH:
                leg.reserve_deficit_rmb = 0.0
            pulled_total += pull
        self._recompute_total_reserve_deficit()
        return pulled_total

    def uncommitted_sellable_shares(self, code: str) -> int:
        live = self.settled_live_shares.get(code, 0)
        pending = self.pending_sell_order_shares.get(code, 0)
        reserved = self.reserved_buy_first_exit_shares.get(code, 0)
        return live - pending - reserved

    def _inc_reject(self, reason: str) -> None:
        self.reject_counts[reason] = self.reject_counts.get(reason, 0) + 1

    def _conservation_lhs_rhs(self) -> tuple[float, float, float]:
        lhs = math.fsum((
            self.free_cash_rmb,
            self.pending_buy_frozen_cash_rmb,
            self.reserved_buyback_cash_rmb,
            self.underweight_recovery_cash_rmb,
            self.settled_spot_mv_rmb,
            self.intraday_bought_locked_mv_rmb,
            self.futures_initial_margin_rmb,
            self.futures_variation_cash_rmb,
            self.cum_fees_rmb,
        ))
        rhs = self.initial_equity_rmb + self.cum_gross_mtm_pnl_rmb
        return lhs, rhs, abs(lhs - rhs)

    def _assert_invariants(self, ts_abs_ns: int) -> LedgerSnapshot:
        lhs, rhs, err = self._conservation_lhs_rhs()
        if not (math.isfinite(lhs) and math.isfinite(rhs) and err < self.conservation_tol_rmb):
            raise LedgerConservationError(
                f"九项权益守恒违约 @ts={ts_abs_ns}: LHS={lhs:.9f}, RHS={rhs:.9f}, |err|={err:.3e} >= {self.conservation_tol_rmb:.1e}"
            )
        if self.free_cash_rmb < -_EPS_CASH:
            raise CashDeficitError(f"自由现金为负 @ts={ts_abs_ns}: free_cash_rmb={self.free_cash_rmb:.9f}")
        if self.pending_buy_frozen_cash_rmb < -_EPS_CASH:
            raise CashDeficitError(f"在途买单冻结现金为负: {self.pending_buy_frozen_cash_rmb:.9f}")
        if self.reserved_buyback_cash_rmb < -_EPS_CASH:
            raise CashDeficitError(f"卖先买回准备金为负: {self.reserved_buyback_cash_rmb:.9f}")
        if self.underweight_recovery_cash_rmb < -_EPS_CASH:
            raise CashDeficitError(f"欠配回补冻结现金为负: {self.underweight_recovery_cash_rmb:.9f}")
        if self.futures_variation_cash_rmb < -_EPS_CASH:
            raise CashDeficitError(f"期指变动保证金为负: {self.futures_variation_cash_rmb:.9f}")

        if abs(self.free_cash_rmb) < _EPS_CASH and self.free_cash_rmb < 0.0:
            self.free_cash_rmb = 0.0
        if abs(self.pending_buy_frozen_cash_rmb) < _EPS_CASH and self.pending_buy_frozen_cash_rmb < 0.0:
            self.pending_buy_frozen_cash_rmb = 0.0
        if abs(self.reserved_buyback_cash_rmb) < _EPS_CASH and self.reserved_buyback_cash_rmb < 0.0:
            self.reserved_buyback_cash_rmb = 0.0
        if abs(self.underweight_recovery_cash_rmb) < _EPS_CASH and self.underweight_recovery_cash_rmb < 0.0:
            self.underweight_recovery_cash_rmb = 0.0
        if abs(self.futures_variation_cash_rmb) < _EPS_CASH and self.futures_variation_cash_rmb < 0.0:
            self.futures_variation_cash_rmb = 0.0

        self.event_count += 1
        self._last_ts_abs_ns = max(self._last_ts_abs_ns, int(ts_abs_ns))
        if err > self.max_conservation_err_rmb:
            self.max_conservation_err_rmb = err
        if self.free_cash_rmb < self.min_free_cash_rmb:
            self.min_free_cash_rmb = self.free_cash_rmb
        if self.reserved_buyback_cash_rmb > self.peak_reserved_buyback_cash_rmb:
            self.peak_reserved_buyback_cash_rmb = self.reserved_buyback_cash_rmb
        if self.pending_buy_frozen_cash_rmb > self.peak_pending_buy_frozen_cash_rmb:
            self.peak_pending_buy_frozen_cash_rmb = self.pending_buy_frozen_cash_rmb
        if self._base_underweight_mv_rmb > self.peak_underweight_notional_rmb:
            self.peak_underweight_notional_rmb = self._base_underweight_mv_rmb
        if self.total_reserve_deficit_rmb > self.peak_reserve_deficit_rmb:
            self.peak_reserve_deficit_rmb = self.total_reserve_deficit_rmb

        snap = LedgerSnapshot(
            ts_abs_ns=int(ts_abs_ns),
            date=self.current_date,
            free_cash_rmb=self.free_cash_rmb,
            pending_buy_frozen_cash_rmb=self.pending_buy_frozen_cash_rmb,
            reserved_buyback_cash_rmb=self.reserved_buyback_cash_rmb,
            settled_spot_mv_rmb=self.settled_spot_mv_rmb,
            intraday_bought_locked_mv_rmb=self.intraday_bought_locked_mv_rmb,
            futures_initial_margin_rmb=self.futures_initial_margin_rmb,
            futures_variation_cash_rmb=self.futures_variation_cash_rmb,
            cum_fees_rmb=self.cum_fees_rmb,
            initial_equity_rmb=self.initial_equity_rmb,
            cum_gross_mtm_pnl_rmb=self.cum_gross_mtm_pnl_rmb,
            conservation_err_rmb=err,
            total_equity_net_rmb=self.total_equity_net_rmb,
            underweight_recovery_cash_rmb=self.underweight_recovery_cash_rmb,
            base_underweight_mv_rmb=self._base_underweight_mv_rmb,
            total_reserve_deficit_rmb=self.total_reserve_deficit_rmb,
        )
        if self.record_history:
            self.snapshots.append(snap)
        return snap

    def snapshot(self, ts_abs_ns: int | None = None) -> LedgerSnapshot:
        ts = self._last_ts_abs_ns if ts_abs_ns is None else int(ts_abs_ns)
        _, _, err = self._conservation_lhs_rhs()
        return LedgerSnapshot(
            ts_abs_ns=ts,
            date=self.current_date,
            free_cash_rmb=self.free_cash_rmb,
            pending_buy_frozen_cash_rmb=self.pending_buy_frozen_cash_rmb,
            reserved_buyback_cash_rmb=self.reserved_buyback_cash_rmb,
            settled_spot_mv_rmb=self.settled_spot_mv_rmb,
            intraday_bought_locked_mv_rmb=self.intraday_bought_locked_mv_rmb,
            futures_initial_margin_rmb=self.futures_initial_margin_rmb,
            futures_variation_cash_rmb=self.futures_variation_cash_rmb,
            cum_fees_rmb=self.cum_fees_rmb,
            initial_equity_rmb=self.initial_equity_rmb,
            cum_gross_mtm_pnl_rmb=self.cum_gross_mtm_pnl_rmb,
            conservation_err_rmb=err,
            total_equity_net_rmb=self.total_equity_net_rmb,
            underweight_recovery_cash_rmb=self.underweight_recovery_cash_rmb,
            base_underweight_mv_rmb=self._base_underweight_mv_rmb,
            total_reserve_deficit_rmb=self.total_reserve_deficit_rmb,
        )

    def assert_exact_spot_mv_audit(self) -> float:
        """全量 math.fsum 核对增量账簿与每只股票精确整数股份守恒，确保零累计浮点漂移。"""
        exact_live = math.fsum(
            float(q) * self.last_mark_px[c] for c, q in self.settled_live_shares.items() if q != 0
        )
        exact_locked = math.fsum(
            float(q) * self.last_mark_px[c] for c, q in self.intraday_bought_shares.items() if q != 0
        )
        exact_uw_mv = math.fsum(
            float(q) * self.last_mark_px[c] for c, q in self.base_underweight_shares.items() if q != 0
        )
        exact_await = math.fsum(lot.gross_rmb for lot in self._awaiting_ack_sold_lots.values())
        exact_pending_buy = math.fsum(
            o.frozen_cash_rmb - o.consumed_cash_rmb for o in self._pending_buy_orders.values() if not o.acked
        )
        exact_buyback = math.fsum(
            leg.reserved_cash_rmb for leg in self._open_legs.values() if leg.side == "sell" and not leg.closed
        ) + math.fsum(
            o.topup_at_send_rmb for o in self._pending_sell_entry_orders.values() if not o.acked
        )
        exact_uw_cash = math.fsum(self.underweight_recovery_cash_by_code.values())
        exact_deficit = math.fsum(
            leg.reserve_deficit_rmb
            for leg in self._open_legs.values()
            if leg.side == "sell" and not leg.closed and leg.reserve_deficit_rmb > 0.0
        )
        diffs = (
            abs(exact_live - self._settled_live_mv_rmb),
            abs(exact_locked - self._intraday_bought_locked_mv_rmb),
            abs(exact_uw_mv - self._base_underweight_mv_rmb),
            abs(exact_await - self._awaiting_ack_proceeds_mv_rmb),
            abs(exact_pending_buy - self.pending_buy_frozen_cash_rmb),
            abs(exact_buyback - self.reserved_buyback_cash_rmb),
            abs(exact_uw_cash - self.underweight_recovery_cash_rmb),
            abs(exact_deficit - self.total_reserve_deficit_rmb),
        )
        max_diff = max(diffs)
        if max_diff >= self.conservation_tol_rmb:
            raise LedgerConservationError(f"增量账簿与全量 fsum 对账漂移: diffs={diffs}")

        # 精确整数股份守恒核验
        open_buy_by_code: dict[str, int] = {}
        open_sell_by_code: dict[str, int] = {}
        for leg in self._open_legs.values():
            if leg.closed or leg.remaining_shares == 0:
                continue
            if leg.side == "buy":
                open_buy_by_code[leg.code] = open_buy_by_code.get(leg.code, 0) + leg.remaining_shares
            else:
                open_sell_by_code[leg.code] = open_sell_by_code.get(leg.code, 0) + leg.remaining_shares
        await_buy_exit_by_code: dict[str, int] = {}
        await_sell_entry_by_code: dict[str, int] = {}
        for lot in self._awaiting_ack_sold_lots.values():
            if lot.leg_role == "sell_first_entry":
                await_sell_entry_by_code[lot.code] = await_sell_entry_by_code.get(lot.code, 0) + lot.filled_shares
            elif lot.leg_role == "buy_first_exit":
                await_buy_exit_by_code[lot.code] = await_buy_exit_by_code.get(lot.code, 0) + lot.filled_shares

        all_codes = (
            set(self._initial_base_shares)
            | set(self.settled_live_shares)
            | set(self.intraday_bought_shares)
            | set(self.base_underweight_shares)
            | set(open_buy_by_code)
            | set(open_sell_by_code)
            | set(await_sell_entry_by_code)
            | set(await_buy_exit_by_code)
        )
        for c in all_codes:
            # 买先平仓在 fill 时已减 settled_live 与 open_buy_remaining，故二者同步下降，不影响 lhs
            lhs_q = (
                self.settled_live_shares.get(c, 0)
                + self.intraday_bought_shares.get(c, 0)
                - open_buy_by_code.get(c, 0)
                + open_sell_by_code.get(c, 0)
                + await_sell_entry_by_code.get(c, 0)
                + self.base_underweight_shares.get(c, 0)
            )
            rhs_q = self._initial_base_shares.get(c, 0)
            if lhs_q != rhs_q:
                raise LedgerConservationError(
                    f"精确整数股份守恒违约: lhs={lhs_q}, rhs={rhs_q}, "
                    f"live={self.settled_live_shares.get(c, 0)}, locked={self.intraday_bought_shares.get(c, 0)}, "
                    f"open_buy={open_buy_by_code.get(c, 0)}, open_sell={open_sell_by_code.get(c, 0)}, "
                    f"await_se={await_sell_entry_by_code.get(c, 0)}, uw={self.base_underweight_shares.get(c, 0)}"
                )

        # 重锚至精确 fsum
        self._settled_live_mv_rmb = exact_live
        self._intraday_bought_locked_mv_rmb = exact_locked
        self._base_underweight_mv_rmb = exact_uw_mv
        self._awaiting_ack_proceeds_mv_rmb = exact_await
        self.pending_buy_frozen_cash_rmb = exact_pending_buy
        self.reserved_buyback_cash_rmb = exact_buyback
        self.underweight_recovery_cash_rmb = exact_uw_cash
        self.total_reserve_deficit_rmb = 0.0 if exact_deficit < _EPS_CASH else exact_deficit
        return max_diff

    # -------------------------------------------------------------------------
    # 行情盯市与期指保证金
    # -------------------------------------------------------------------------

    def mark_stock_price(self, code: str, new_px: float, ts_abs_ns: int) -> None:
        if not (math.isfinite(new_px) and new_px > 0.0):
            raise ValueError(f"无效盯市价格: {new_px}")
        c = str(code)
        old_px = self.last_mark_px.get(c, float(new_px))
        if old_px != float(new_px):
            delta_px = float(new_px) - old_px
            live_q = self.settled_live_shares.get(c, 0)
            lock_q = self.intraday_bought_shares.get(c, 0)
            uw_q = self.base_underweight_shares.get(c, 0)
            d_live = float(live_q) * delta_px
            d_lock = float(lock_q) * delta_px
            self._settled_live_mv_rmb += d_live
            self._intraday_bought_locked_mv_rmb += d_lock
            self.cum_gross_mtm_pnl_rmb += d_live + d_lock
            if uw_q > 0:
                d_uw = float(uw_q) * delta_px
                self._base_underweight_mv_rmb += d_uw
                self.cum_underweight_mtm_pnl_rmb -= d_uw
            self.last_mark_px[c] = float(new_px)
        self._assert_invariants(ts_abs_ns)

    def mark_futures_and_settle_variation(
        self,
        new_marks: Mapping[str, float],
        ts_abs_ns: int,
        *,
        reanchor_initial_margin: bool = True,
        allow_partial_margin_call_shortfall: bool = False,
    ) -> dict[str, float]:
        """期指逐日/盘中盯市，扣划变动保证金并按 margin_rate 重锚初始保证金，必要时从 free_cash 追保。"""
        total_delta_mtm = 0.0
        for inst, pos in self.futures_positions.items():
            if inst not in new_marks:
                continue
            new_px = float(new_marks[inst])
            if not (math.isfinite(new_px) and new_px > 0.0):
                raise ValueError(f"无效期指价格: {new_px}")
            delta = float(pos.units) * (new_px - float(pos.mark_px))
            pos.mark_px = new_px
            total_delta_mtm += delta
            self.futures_mtm_pnl_by_instrument[inst] = self.futures_mtm_pnl_by_instrument.get(inst, 0.0) + delta

        self.cum_futures_mtm_pnl_rmb += total_delta_mtm
        self.cum_gross_mtm_pnl_rmb += total_delta_mtm
        self.futures_variation_cash_rmb += total_delta_mtm

        im_delta = 0.0
        if reanchor_initial_margin and self.futures_positions:
            target_im = math.fsum(
                abs(float(p.units)) * float(p.mark_px) * float(p.margin_rate)
                for p in self.futures_positions.values()
            )
            im_delta = target_im - self.futures_initial_margin_rmb
            self.futures_initial_margin_rmb += im_delta
            self.futures_variation_cash_rmb -= im_delta

        margin_call_rmb = 0.0
        shortfall_rmb = 0.0
        if self.futures_variation_cash_rmb < 0.0:
            need = -self.futures_variation_cash_rmb
            if self.free_cash_rmb + _EPS_CASH < need:
                if not allow_partial_margin_call_shortfall:
                    raise CashDeficitError(
                        f"期指追保不足: need={need:.2f}, free_cash={self.free_cash_rmb:.2f}"
                    )
                margin_call_rmb = self.free_cash_rmb
                shortfall_rmb = need - margin_call_rmb
                self.free_cash_rmb = 0.0
                self.futures_variation_cash_rmb += margin_call_rmb
                # 仅在显式允许欠缴诊断时将 shortfall 暂记负缺口会触发非负断言，故直接报错
                raise CashDeficitError(f"期指追保仍存在缺口 shortfall={shortfall_rmb:.2f}")
            margin_call_rmb = min(need, self.free_cash_rmb)
            self.free_cash_rmb -= margin_call_rmb
            self.futures_variation_cash_rmb += margin_call_rmb
            self.total_margin_calls_rmb += margin_call_rmb
            self.margin_call_events += 1

        self._assert_invariants(ts_abs_ns)
        return {
            "delta_mtm_rmb": total_delta_mtm,
            "im_delta_rmb": im_delta,
            "margin_call_rmb": margin_call_rmb,
        }

    # -------------------------------------------------------------------------
    # 买先腿（buy_first_entry / buy_first_exit）
    # -------------------------------------------------------------------------

    def submit_buy_first_entry(
        self,
        *,
        order_id: str,
        leg_id: str,
        code: str,
        qty: int,
        order_limit_px: float,
        t_decision_ns: int,
        t_order_send_ns: int,
        enforce_t1_exit_cover: bool = True,
        ref_px: float | None = None,
        estimated_impact_cost_rmb: float = 0.0,
    ) -> tuple[bool, str]:
        if self.sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
            self._inc_reject("locked_proceeds_no_relay_forbids_buy_first")
            return False, "locked_proceeds_no_relay_forbids_buy_first"
        c = str(code)
        q = int(qty)
        if q <= 0 or not (math.isfinite(order_limit_px) and order_limit_px > 0.0):
            return False, "invalid_order_params"
        if _require_int_ns(t_order_send_ns, "t_order_send_ns") < _require_int_ns(t_decision_ns, "t_decision_ns"):
            raise RelayCausalityError("发单时戳早于决策时戳")
        if (c, "buy") in self._active_locks:
            self._inc_reject("overlap_active_lock")
            return False, "overlap_active_lock"
        if enforce_t1_exit_cover and self.uncommitted_sellable_shares(c) < q:
            self._inc_reject("insufficient_t1_sellable_cover")
            return False, "insufficient_t1_sellable_cover"

        frozen = float(q) * float(order_limit_px) * (1.0 + self.buy_fee_rate)
        if self.free_cash_rmb + _EPS_CASH < frozen:
            self._inc_reject("insufficient_free_cash")
            return False, "insufficient_free_cash"
        frozen = min(frozen, self.free_cash_rmb) if frozen > self.free_cash_rmb else frozen

        # 判定本笔是否依赖前期回报释放后的接力现金（低于初始自由现金或发生在首次回款释放之后）
        funded_by_relay = (
            self._last_relay_release_ack_ns >= 0
            and int(t_decision_ns) >= self._last_relay_release_ack_ns
            and self.relay_cash_inflows_rmb > 0.0
        )

        self.free_cash_rmb -= frozen
        self.pending_buy_frozen_cash_rmb += frozen
        if enforce_t1_exit_cover:
            self.reserved_buy_first_exit_shares[c] = self.reserved_buy_first_exit_shares.get(c, 0) + q
        self._active_locks.add((c, "buy"))
        self._pending_buy_orders[order_id] = _PendingBuyEntryOrder(
            order_id=order_id,
            leg_id=leg_id,
            code=c,
            qty=q,
            order_limit_px=float(order_limit_px),
            frozen_cash_rmb=frozen,
            t_decision_ns=int(t_decision_ns),
            t_order_send_ns=int(t_order_send_ns),
            funded_by_relay_cash=funded_by_relay,
            ref_px=(None if ref_px is None else float(ref_px)),
            estimated_impact_cost_rmb=max(0.0, float(estimated_impact_cost_rmb)),
        )
        self._assert_invariants(int(t_order_send_ns))
        return True, "ok"

    def on_buy_first_entry_fill(self, ev: FillEvent) -> None:
        if ev.leg_role != "buy_first_entry":
            raise ValueError("leg_role 必须为 buy_first_entry")
        order = self._pending_buy_orders[ev.order_id]
        if order.fill_received:
            raise ValueError(f"重复回报 fill: {ev.order_id}")
        q_fill = int(ev.filled_shares)
        if q_fill > order.qty:
            raise ValueError(f"成交股数超过委托量: {q_fill} > {order.qty}")

        order.fill_received = True
        order.filled_shares = q_fill
        if q_fill > 0:
            gross = float(q_fill) * float(ev.fill_px)
            total_outlay = gross + float(ev.fee_rmb)
            if total_outlay > order.frozen_cash_rmb + 1e-6:
                raise CashDeficitError(
                    f"买先入场成交支出超冻结额: outlay={total_outlay:.6f} > frozen={order.frozen_cash_rmb:.6f}"
                )
            if total_outlay > order.frozen_cash_rmb:
                # 仅在极小 1e-6 浮点容差内吸收
                total_outlay = order.frozen_cash_rmb
            order.consumed_cash_rmb = total_outlay
            self.pending_buy_frozen_cash_rmb -= total_outlay
            self.cum_fees_rmb += float(ev.fee_rmb)

            c = order.code
            old_px = self.last_mark_px.get(c, float(ev.fill_px))
            self.last_mark_px.setdefault(c, old_px)
            self.intraday_bought_shares[c] = self.intraday_bought_shares.get(c, 0) + q_fill
            self._intraday_bought_locked_mv_rmb += float(q_fill) * old_px
            # gross_mtm 相对 old_px 的瞬间成交盈亏（含卖出价与成交价差额）
            self.cum_gross_mtm_pnl_rmb += float(q_fill) * (old_px - float(ev.fill_px))
            # 修正因 total_outlay clamp 造成的极微差（保证 LHS_delta == RHS_delta）
            adj = (gross + float(ev.fee_rmb)) - total_outlay
            if adj != 0.0:
                self.cum_gross_mtm_pnl_rmb += adj

            self._open_legs[order.leg_id] = _OpenLeg(
                leg_id=order.leg_id,
                side="buy",
                code=c,
                open_date=self.current_date,
                remaining_shares=q_fill,
                entry_filled_shares=q_fill,
                entry_avg_px=float(ev.fill_px),
                reserved_exit_shares=q_fill,
                entry_fee_rmb=float(ev.fee_rmb),
            )
            self.filled_entries += 1
            self.total_notional_rmb += gross
            if order.funded_by_relay_cash:
                self.relay_funded_buys_count += 1
            st_bf = self._side_stats["buy_first"]
            st_bf["filled_entries"] += 1
            st_bf["entry_notional_rmb"] += gross
            st_bf["fees_rmb"] += float(ev.fee_rmb)
            if order.ref_px is not None and order.ref_px > 0.0:
                st_bf["slippage_rmb"] += float(q_fill) * (float(ev.fill_px) - float(order.ref_px))
            if order.estimated_impact_cost_rmb > 0.0 and order.qty > 0:
                st_bf["estimated_impact_cost_rmb"] += float(order.estimated_impact_cost_rmb) * (
                    float(q_fill) / float(order.qty)
                )

        self._assert_invariants(int(ev.t_fill_exch_ns))

    def on_buy_first_entry_ack(self, order_id: str, t_ack_ns: int) -> float:
        order = self._pending_buy_orders[order_id]
        if not order.fill_received:
            raise RelayCausalityError("收到 ack 前尚未记录 fill_exch")
        self._pending_buy_orders.pop(order_id)
        order.acked = True
        refund = max(0.0, order.frozen_cash_rmb - order.consumed_cash_rmb)
        self.pending_buy_frozen_cash_rmb -= refund
        self.free_cash_rmb += refund

        unfilled = order.qty - order.filled_shares
        if unfilled > 0 and self.reserved_buy_first_exit_shares.get(order.code, 0) >= unfilled:
            self.reserved_buy_first_exit_shares[order.code] -= unfilled
            if self.reserved_buy_first_exit_shares[order.code] == 0:
                self.reserved_buy_first_exit_shares.pop(order.code, None)

        if order.filled_shares == 0:
            self._active_locks.discard((order.code, "buy"))

        self._assert_invariants(int(t_ack_ns))
        return refund

    def submit_buy_first_exit(
        self,
        *,
        order_id: str,
        leg_id: str,
        qty: int | None = None,
        t_order_send_ns: int,
        ref_px: float | None = None,
    ) -> tuple[bool, str]:
        leg = self._open_legs[leg_id]
        if leg.side != "buy" or leg.closed:
            return False, "invalid_buy_leg"
        q = leg.remaining_shares if qty is None else int(qty)
        if q <= 0 or q > leg.remaining_shares:
            return False, "invalid_exit_qty"
        c = leg.code
        live = self.settled_live_shares.get(c, 0)
        sold = self.cum_sold_shares.get(c, 0)
        pend = self.pending_sell_order_shares.get(c, 0)
        t0_cap = self.t0_settled_shares.get(c, 0)
        if live < q or sold + pend + q > t0_cap:
            raise T1InventoryViolationError(
                f"买先平仓突破 T+1 可卖硬顶: live={live}, sold={sold}, pend={pend}, q={q}, t0={t0_cap}"
            )
        if leg.reserved_exit_shares < q:
            raise T1InventoryViolationError(
                f"买先平仓预留股不足: reserved={leg.reserved_exit_shares}, q={q}"
            )
        leg.reserved_exit_shares -= q
        self.reserved_buy_first_exit_shares[c] -= q
        if self.reserved_buy_first_exit_shares[c] == 0:
            self.reserved_buy_first_exit_shares.pop(c, None)
        self.pending_sell_order_shares[c] = pend + q

        self._pending_exit_orders[order_id] = _PendingExitOrder(
            order_id=order_id,
            leg_id=leg_id,
            leg_role="buy_first_exit",
            code=c,
            qty=q,
            t_order_send_ns=int(t_order_send_ns),
            ref_px=(None if ref_px is None else float(ref_px)),
        )
        self._assert_invariants(int(t_order_send_ns))
        return True, "ok"

    def on_buy_first_exit_fill(self, ev: FillEvent) -> None:
        if ev.leg_role != "buy_first_exit":
            raise ValueError("leg_role 必须为 buy_first_exit")
        order = self._pending_exit_orders[ev.order_id]
        leg = self._open_legs[order.leg_id]
        c = order.code
        order.fill_received = True

        if ev.is_f5_locked:
            # F5 跌停锁死：资金/股份/互斥锁全部跨夜留存，退回预留池防被他单卖穿
            order.is_f5_locked = True
            self.pending_sell_order_shares[c] -= order.qty
            if self.pending_sell_order_shares[c] == 0:
                self.pending_sell_order_shares.pop(c, None)
            leg.reserved_exit_shares += order.qty
            self.reserved_buy_first_exit_shares[c] = self.reserved_buy_first_exit_shares.get(c, 0) + order.qty
            leg.f5_locked = True
            leg.f5_settle_date = str(ev.f5_settle_date)
            leg.f5_settle_clock_ns = int(ev.f5_settle_clock_ns)  # type: ignore[arg-type]
            leg.f5_settle_px = float(ev.f5_settle_px)  # type: ignore[arg-type]
            self.f5_locked_events += 1
            st_bf = self._side_stats["buy_first"]
            st_bf["f5_locked_count"] += 1
            if not leg.had_f5_lock:
                st_bf["f5_fees_rmb"] += leg.entry_fee_rmb
                leg.had_f5_lock = True
            self._assert_invariants(int(ev.t_fill_exch_ns))
            return

        q_fill = int(ev.filled_shares)
        if q_fill > order.qty:
            raise ValueError(f"平仓成交超过委托量: {q_fill} > {order.qty}")
        order.filled_shares = q_fill
        if q_fill > 0:
            sold_now = self.cum_sold_shares.get(c, 0) + q_fill
            t0_cap = self.t0_settled_shares.get(c, 0)
            if sold_now > t0_cap:
                raise T1InventoryViolationError(
                    f"A 股 T+1 卖出累计违约: {sold_now} > {t0_cap}"
                )
            self.settled_live_shares[c] -= q_fill
            self.pending_sell_order_shares[c] -= q_fill
            if self.pending_sell_order_shares[c] == 0:
                self.pending_sell_order_shares.pop(c, None)
            self.cum_sold_shares[c] = sold_now
            leg.remaining_shares -= q_fill

            old_px = self.last_mark_px.get(c, float(ev.fill_px))
            gross = float(q_fill) * float(ev.fill_px)
            self._settled_live_mv_rmb -= float(q_fill) * old_px
            self._awaiting_ack_proceeds_mv_rmb += gross
            self.cum_gross_mtm_pnl_rmb += float(q_fill) * (float(ev.fill_px) - old_px)

            self._awaiting_ack_sold_lots[ev.order_id] = _AwaitingAckSoldLot(
                order_id=ev.order_id,
                leg_id=leg.leg_id,
                leg_role="buy_first_exit",
                code=c,
                filled_shares=q_fill,
                fill_px=float(ev.fill_px),
                gross_rmb=gross,
                fee_rmb=float(ev.fee_rmb),
                t_ack_ns=int(ev.t_ack_ns),
            )
            self.filled_exits += 1
            self.total_notional_rmb += gross
            st_bf = self._side_stats["buy_first"]
            st_bf["filled_exits"] += 1
            st_bf["exit_notional_rmb"] += gross
            realized_g = float(q_fill) * (float(ev.fill_px) - leg.entry_avg_px)
            st_bf["realized_closed_gross_pnl_rmb"] += realized_g
            if order.ref_px is not None and order.ref_px > 0.0:
                st_bf["slippage_rmb"] += float(q_fill) * (float(order.ref_px) - float(ev.fill_px))
            if leg.had_f5_lock:
                st_bf["f5_realized_gross_pnl_rmb"] += realized_g

        self._assert_invariants(int(ev.t_fill_exch_ns))

    def on_buy_first_exit_ack(self, order_id: str, t_ack_ns: int) -> float:
        order = self._pending_exit_orders[order_id]
        if not order.fill_received:
            raise RelayCausalityError("收到平仓 ack 前尚未记录 fill_exch")
        lot_peek = self._awaiting_ack_sold_lots.get(order_id)
        if not order.is_f5_locked and lot_peek is not None and int(t_ack_ns) < lot_peek.t_ack_ns:
            raise RelayCausalityError(
                f"禁止提前动用未到账平仓回款: now={t_ack_ns} < t_ack={lot_peek.t_ack_ns}"
            )
        self._pending_exit_orders.pop(order_id)
        order.acked = True
        leg = self._open_legs[order.leg_id]
        c = order.code

        if order.is_f5_locked:
            # 仅为本次 F5 锁死尝试的回执确认，持仓与锁继续跨夜保留
            self._assert_invariants(int(t_ack_ns))
            return 0.0

        unfilled = order.qty - order.filled_shares
        if unfilled > 0:
            self.pending_sell_order_shares[c] -= unfilled
            if self.pending_sell_order_shares[c] == 0:
                self.pending_sell_order_shares.pop(c, None)
            leg.reserved_exit_shares += unfilled
            self.reserved_buy_first_exit_shares[c] = self.reserved_buy_first_exit_shares.get(c, 0) + unfilled

        released_cash = 0.0
        lot = self._awaiting_ack_sold_lots.pop(order_id, None)
        if lot is not None:
            net_proceeds = lot.gross_rmb - lot.fee_rmb
            if net_proceeds < -_EPS_CASH:
                raise CashDeficitError(f"平仓税费超成交额: {lot.fee_rmb} > {lot.gross_rmb}")
            self._awaiting_ack_proceeds_mv_rmb -= lot.gross_rmb
            self.cum_fees_rmb += lot.fee_rmb
            st_bf = self._side_stats["buy_first"]
            st_bf["fees_rmb"] += lot.fee_rmb
            if leg.had_f5_lock:
                st_bf["f5_fees_rmb"] += lot.fee_rmb
            released_cash = max(0.0, net_proceeds)
            self.free_cash_rmb += released_cash
            if self.total_reserve_deficit_rmb > _EPS_CASH and self.free_cash_rmb > _EPS_CASH:
                replenished = self.replenish_reserve_deficits(int(t_ack_ns))
                released_cash = max(0.0, released_cash - replenished)
            if released_cash > 0.0:
                self.relay_cash_inflows_rmb += released_cash
                self.buy_first_exit_inflows_rmb += released_cash
                self._last_relay_release_ack_ns = max(self._last_relay_release_ack_ns, int(t_ack_ns))

        if leg.remaining_shares == 0:
            leg.closed = True
            leg.f5_locked = False
            self._active_locks.discard((c, "buy"))

        self._assert_invariants(int(t_ack_ns))
        return released_cash

    # -------------------------------------------------------------------------
    # 卖先腿（sell_first_entry / sell_first_exit）：P4 防回款重复占用
    # -------------------------------------------------------------------------

    def submit_sell_first_entry(
        self,
        *,
        order_id: str,
        leg_id: str,
        code: str,
        qty: int,
        order_limit_px: float,
        t_decision_ns: int,
        t_order_send_ns: int,
        ref_px: float | None = None,
        estimated_impact_cost_rmb: float = 0.0,
    ) -> tuple[bool, str]:
        if self.total_reserve_deficit_rmb > 1e-6:
            self._inc_reject("overnight_reserve_deficit_blocks_new_sell_first")
            return False, "overnight_reserve_deficit_blocks_new_sell_first"
        c = str(code)
        q = int(qty)
        if q <= 0 or not (math.isfinite(order_limit_px) and order_limit_px > 0.0):
            return False, "invalid_order_params"
        if _require_int_ns(t_order_send_ns, "t_order_send_ns") < _require_int_ns(t_decision_ns, "t_decision_ns"):
            raise RelayCausalityError("发单时戳早于决策时戳")
        if (c, "sell") in self._active_locks:
            self._inc_reject("overlap_active_lock")
            return False, "overlap_active_lock"

        uncommitted = self.uncommitted_sellable_shares(c)
        sold = self.cum_sold_shares.get(c, 0)
        pend = self.pending_sell_order_shares.get(c, 0)
        t0_cap = self.t0_settled_shares.get(c, 0)
        if uncommitted < q or sold + pend + q > t0_cap:
            self._inc_reject("insufficient_t1_sellable_shares")
            return False, "insufficient_t1_sellable_shares"

        lu_px = float(self.limit_up_px[c])
        if self.sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
            topup = 0.0
        else:
            required_reserve = float(q) * lu_px * (1.0 + self.buy_fee_rate)
            worst_net_proceeds = float(q) * float(order_limit_px) * (1.0 - self.sell_fee_rate)
            topup = max(0.0, required_reserve - worst_net_proceeds)
            if self.free_cash_rmb + _EPS_CASH < topup:
                self._inc_reject("insufficient_buyback_reserve_topup")
                return False, "insufficient_buyback_reserve_topup"
            topup = min(topup, self.free_cash_rmb) if topup > self.free_cash_rmb else topup

        if topup > 0.0:
            self.free_cash_rmb -= topup
            self.reserved_buyback_cash_rmb += topup
        self.pending_sell_order_shares[c] = pend + q
        self._active_locks.add((c, "sell"))
        self._pending_sell_entry_orders[order_id] = _PendingSellFirstEntryOrder(
            order_id=order_id,
            leg_id=leg_id,
            code=c,
            qty=q,
            order_limit_px=float(order_limit_px),
            limit_up_px_at_send=lu_px,
            topup_at_send_rmb=topup,
            t_decision_ns=int(t_decision_ns),
            t_order_send_ns=int(t_order_send_ns),
            ref_px=(None if ref_px is None else float(ref_px)),
            estimated_impact_cost_rmb=max(0.0, float(estimated_impact_cost_rmb)),
            sell_first_mode=self.sell_first_mode,
        )
        self._assert_invariants(int(t_order_send_ns))
        return True, "ok"

    def on_sell_first_entry_fill(self, ev: FillEvent) -> None:
        if ev.leg_role != "sell_first_entry":
            raise ValueError("leg_role 必须为 sell_first_entry")
        order = self._pending_sell_entry_orders[ev.order_id]
        if order.fill_received:
            raise ValueError(f"重复卖先 fill: {ev.order_id}")
        q_fill = int(ev.filled_shares)
        if q_fill > order.qty:
            raise ValueError("成交股数超过委托量")
        order.fill_received = True
        order.filled_shares = q_fill
        c = order.code

        if q_fill > 0:
            sold_now = self.cum_sold_shares.get(c, 0) + q_fill
            t0_cap = self.t0_settled_shares.get(c, 0)
            if sold_now > t0_cap:
                raise T1InventoryViolationError(
                    f"卖先开仓突破 T+1 可卖硬顶: {sold_now} > {t0_cap}"
                )
            self.settled_live_shares[c] -= q_fill
            self.pending_sell_order_shares[c] -= q_fill
            if self.pending_sell_order_shares[c] == 0:
                self.pending_sell_order_shares.pop(c, None)
            self.cum_sold_shares[c] = sold_now

            old_px = self.last_mark_px.get(c, float(ev.fill_px))
            gross = float(q_fill) * float(ev.fill_px)
            self._settled_live_mv_rmb -= float(q_fill) * old_px
            self._awaiting_ack_proceeds_mv_rmb += gross
            self.cum_gross_mtm_pnl_rmb += float(q_fill) * (float(ev.fill_px) - old_px)

            self._awaiting_ack_sold_lots[ev.order_id] = _AwaitingAckSoldLot(
                order_id=ev.order_id,
                leg_id=order.leg_id,
                leg_role="sell_first_entry",
                code=c,
                filled_shares=q_fill,
                fill_px=float(ev.fill_px),
                gross_rmb=gross,
                fee_rmb=float(ev.fee_rmb),
                t_ack_ns=int(ev.t_ack_ns),
            )
            self.filled_entries += 1
            self.total_notional_rmb += gross

        self._assert_invariants(int(ev.t_fill_exch_ns))

    def on_sell_first_entry_ack(self, order_id: str, t_ack_ns: int) -> float:
        """P4/locked_proceeds 核心：卖先开仓净回款全额锁入 reserved_buyback_cash_rmb，绝不流入 free_cash_rmb。"""
        order = self._pending_sell_entry_orders[order_id]
        if not order.fill_received:
            raise RelayCausalityError("收到卖先 ack 前尚未记录 fill_exch")
        lot_peek = self._awaiting_ack_sold_lots.get(order_id)
        if order.filled_shares > 0 and lot_peek is not None and int(t_ack_ns) < lot_peek.t_ack_ns:
            raise RelayCausalityError(
                f"禁止提前结算在途卖先回款: now={t_ack_ns} < t_ack={lot_peek.t_ack_ns}"
            )
        self._pending_sell_entry_orders.pop(order_id)
        order.acked = True
        c = order.code

        unfilled = order.qty - order.filled_shares
        if unfilled > 0:
            self.pending_sell_order_shares[c] -= unfilled
            if self.pending_sell_order_shares[c] == 0:
                self.pending_sell_order_shares.pop(c, None)

        if order.filled_shares == 0:
            if order.topup_at_send_rmb > 0.0:
                self.reserved_buyback_cash_rmb -= order.topup_at_send_rmb
                self.free_cash_rmb += order.topup_at_send_rmb
            self._active_locks.discard((c, "sell"))
            self._assert_invariants(int(t_ack_ns))
            return 0.0

        lot = self._awaiting_ack_sold_lots.pop(order_id)
        net_proceeds = lot.gross_rmb - lot.fee_rmb
        if net_proceeds < -_EPS_CASH:
            raise CashDeficitError("卖先税费超成交额")
        net_proceeds = max(0.0, net_proceeds)

        self._awaiting_ack_proceeds_mv_rmb -= lot.gross_rmb
        self.cum_fees_rmb += lot.fee_rmb
        st_sf = self._side_stats["sell_first"]
        st_sf["filled_entries"] += 1
        st_sf["entry_notional_rmb"] += lot.gross_rmb
        st_sf["fees_rmb"] += lot.fee_rmb
        if order.ref_px is not None and order.ref_px > 0.0:
            st_sf["slippage_rmb"] += float(order.filled_shares) * (float(order.ref_px) - lot.fill_px)
        if order.estimated_impact_cost_rmb > 0.0 and order.qty > 0:
            st_sf["estimated_impact_cost_rmb"] += float(order.estimated_impact_cost_rmb) * (
                float(order.filled_shares) / float(order.qty)
            )

        # 净回款全部先进入卖先买回准备金账户
        self.reserved_buyback_cash_rmb += net_proceeds
        leg_cash = order.topup_at_send_rmb + net_proceeds

        if order.sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
            # 100% 锁死本腿实收净回款，零跨票接力，零触碰 free_cash_rmb
            final_reserve = leg_cash
        else:
            target_reserve = float(order.filled_shares) * order.limit_up_px_at_send * (1.0 + self.buy_fee_rate)
            if leg_cash >= target_reserve:
                # 仅退回发送时多冻结的准备金补足余量（绝不将必需买回准备金放出）
                excess_refund = leg_cash - target_reserve
                if excess_refund > 0.0:
                    self.reserved_buyback_cash_rmb -= excess_refund
                    self.free_cash_rmb += excess_refund
                final_reserve = target_reserve
            else:
                shortfall = target_reserve - leg_cash
                if self.free_cash_rmb + _EPS_CASH < shortfall:
                    raise CashDeficitError(
                        f"卖先买回准备金不足以覆盖涨停价: shortfall={shortfall:.2f}, free_cash={self.free_cash_rmb:.2f}"
                    )
                pull = min(shortfall, self.free_cash_rmb)
                self.free_cash_rmb -= pull
                self.reserved_buyback_cash_rmb += pull
                final_reserve = leg_cash + pull

        self._open_legs[order.leg_id] = _OpenLeg(
            leg_id=order.leg_id,
            side="sell",
            code=c,
            open_date=self.current_date,
            remaining_shares=order.filled_shares,
            entry_filled_shares=order.filled_shares,
            entry_avg_px=lot.fill_px,
            reserved_cash_rmb=final_reserve,
            sell_first_mode=order.sell_first_mode,
            entry_fee_rmb=lot.fee_rmb,
        )
        self._assert_invariants(int(t_ack_ns))
        return final_reserve

    def submit_sell_first_exit(
        self,
        *,
        order_id: str,
        leg_id: str,
        qty: int | None = None,
        t_order_send_ns: int,
        ref_px: float | None = None,
    ) -> tuple[bool, str]:
        leg = self._open_legs[leg_id]
        if leg.side != "sell" or leg.closed:
            return False, "invalid_sell_leg"
        q = leg.remaining_shares if qty is None else int(qty)
        if q <= 0 or q > leg.remaining_shares:
            return False, "invalid_exit_qty"
        self._pending_exit_orders[order_id] = _PendingExitOrder(
            order_id=order_id,
            leg_id=leg_id,
            leg_role="sell_first_exit",
            code=leg.code,
            qty=q,
            t_order_send_ns=int(t_order_send_ns),
            ref_px=(None if ref_px is None else float(ref_px)),
        )
        self._assert_invariants(int(t_order_send_ns))
        return True, "ok"

    def recover_underweight_shares(
        self,
        code: str,
        fill_px: float,
        ts_abs_ns: int,
        *,
        use_free_cash: bool = False,
    ) -> int:
        """使用同票冻结的欠配回补现金（可选叠加自由现金）买回最大可负担整手欠配股。"""
        c = str(code)
        uw_q = self.base_underweight_shares.get(c, 0)
        if uw_q <= 0 or not (math.isfinite(fill_px) and fill_px > 0.0):
            self._assert_invariants(int(ts_abs_ns))
            return 0
        frozen_c = self.underweight_recovery_cash_by_code.get(c, 0.0)
        avail = frozen_c + (self.free_cash_rmb if use_free_cash else 0.0)
        q_rec = self._max_affordable_buyback_shares(c, uw_q, float(fill_px), self.buy_fee_rate, avail)
        if q_rec <= 0:
            self._assert_invariants(int(ts_abs_ns))
            return 0

        gross = float(q_rec) * float(fill_px)
        fee = gross * self.buy_fee_rate
        outlay = gross + fee
        used_frozen = min(outlay, frozen_c)
        new_frozen = frozen_c - used_frozen
        self.underweight_recovery_cash_rmb -= used_frozen
        if new_frozen > _EPS_CASH:
            self.underweight_recovery_cash_by_code[c] = new_frozen
        else:
            self.underweight_recovery_cash_by_code.pop(c, None)
            if new_frozen > 0.0:
                self.underweight_recovery_cash_rmb -= new_frozen
                self.free_cash_rmb += new_frozen

        rem_outlay = outlay - used_frozen
        if rem_outlay > 0.0:
            free_pulled = min(rem_outlay, self.free_cash_rmb)
            self.free_cash_rmb -= free_pulled
            eps = rem_outlay - free_pulled
            if eps > 1e-6:
                raise CashDeficitError(f"欠配回补资金不足: rem_outlay={rem_outlay:.6f}, free={self.free_cash_rmb:.6f}")
            if eps > 0.0:
                self.cum_gross_mtm_pnl_rmb += eps

        old_px = self.last_mark_px.get(c, float(fill_px))
        self.cum_fees_rmb += fee
        rem_uw = uw_q - q_rec
        if rem_uw == 0:
            self.base_underweight_shares.pop(c, None)
            leftover = self.underweight_recovery_cash_by_code.pop(c, 0.0)
            if leftover > 0.0:
                self.underweight_recovery_cash_rmb -= leftover
                self.free_cash_rmb += leftover
        else:
            self.base_underweight_shares[c] = rem_uw

        self._base_underweight_mv_rmb -= float(q_rec) * old_px
        if abs(self._base_underweight_mv_rmb) < _EPS_CASH:
            self._base_underweight_mv_rmb = 0.0
        self.cum_underweight_mtm_pnl_rmb += float(q_rec) * (old_px - float(fill_px))
        self.intraday_bought_shares[c] = self.intraday_bought_shares.get(c, 0) + q_rec
        self._intraday_bought_locked_mv_rmb += float(q_rec) * old_px
        self.cum_gross_mtm_pnl_rmb += float(q_rec) * (old_px - float(fill_px))
        self.underweight_recovered_shares += q_rec
        self.total_notional_rmb += gross
        st_sf = self._side_stats["sell_first"]
        st_sf["exit_notional_rmb"] += gross
        st_sf["fees_rmb"] += fee
        self._assert_invariants(int(ts_abs_ns))
        return q_rec

    def on_sell_first_exit_fill(self, ev: FillEvent) -> None:
        if ev.leg_role != "sell_first_exit":
            raise ValueError("leg_role 必须为 sell_first_exit")
        order = self._pending_exit_orders[ev.order_id]
        leg = self._open_legs[order.leg_id]
        c = order.code
        order.fill_received = True

        if ev.is_f5_locked:
            # F5 涨停买不回：买回准备金与互斥锁跨夜保持不释放
            order.is_f5_locked = True
            leg.f5_locked = True
            leg.f5_settle_date = str(ev.f5_settle_date)
            leg.f5_settle_clock_ns = int(ev.f5_settle_clock_ns)  # type: ignore[arg-type]
            leg.f5_settle_px = float(ev.f5_settle_px)  # type: ignore[arg-type]
            self.f5_locked_events += 1
            st_sf = self._side_stats["sell_first"]
            st_sf["f5_locked_count"] += 1
            if not leg.had_f5_lock:
                st_sf["f5_fees_rmb"] += leg.entry_fee_rmb
                leg.had_f5_lock = True
            self._assert_invariants(int(ev.t_fill_exch_ns))
            return

        q_req = int(ev.filled_shares)
        if q_req > order.qty:
            raise ValueError("买回成交股数超委托量")

        q_afford = 0
        q_uw = 0
        if q_req > 0:
            fill_px = float(ev.fill_px)
            order.last_fill_px = fill_px
            eff_fee_rate = (
                float(ev.fee_rmb) / (float(q_req) * fill_px)
                if fill_px > 0.0
                else self.buy_fee_rate
            )
            full_outlay = float(q_req) * fill_px + float(ev.fee_rmb)
            if leg.sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
                avail_cash = leg.reserved_cash_rmb
            else:
                avail_cash = leg.reserved_cash_rmb + self.free_cash_rmb

            if full_outlay <= avail_cash + 1e-6:
                q_afford = q_req
                q_uw = 0
                actual_fee = float(ev.fee_rmb)
                outlay = full_outlay
            else:
                q_afford = self._max_affordable_buyback_shares(c, q_req, fill_px, eff_fee_rate, avail_cash)
                q_uw = q_req - q_afford
                actual_fee = float(q_afford) * fill_px * eff_fee_rate
                outlay = float(q_afford) * fill_px + actual_fee

            if q_afford > 0:
                used_reserve = min(outlay, leg.reserved_cash_rmb)
                leg.reserved_cash_rmb -= used_reserve
                self.reserved_buyback_cash_rmb -= used_reserve
                rem_outlay = outlay - used_reserve
                if rem_outlay > 0.0:
                    free_pulled = 0.0
                    if leg.sell_first_mode == SELL_FIRST_MODE_STRICT:
                        free_pulled = min(rem_outlay, self.free_cash_rmb)
                        self.free_cash_rmb -= free_pulled
                    unpaid_eps = rem_outlay - free_pulled
                    if unpaid_eps > 1e-6:
                        raise CashDeficitError(
                            f"卖先买回扣款超过可用资金: unpaid={unpaid_eps:.6f}, "
                            f"mode={leg.sell_first_mode}, reserved={leg.reserved_cash_rmb:.2f}, free={self.free_cash_rmb:.2f}"
                        )
                    if unpaid_eps > 0.0:
                        self.cum_gross_mtm_pnl_rmb += unpaid_eps

                gross_afford = float(q_afford) * fill_px
                self.cum_fees_rmb += actual_fee
                old_px = self.last_mark_px.get(c, fill_px)
                self.intraday_bought_shares[c] = self.intraday_bought_shares.get(c, 0) + q_afford
                self._intraday_bought_locked_mv_rmb += float(q_afford) * old_px
                self.cum_gross_mtm_pnl_rmb += float(q_afford) * (old_px - fill_px)
                self.filled_exits += 1
                self.total_notional_rmb += gross_afford
                st_sf = self._side_stats["sell_first"]
                st_sf["filled_exits"] += 1
                st_sf["exit_notional_rmb"] += gross_afford
                realized_g = float(q_afford) * (leg.entry_avg_px - fill_px)
                st_sf["realized_closed_gross_pnl_rmb"] += realized_g
                st_sf["fees_rmb"] += actual_fee
                if order.ref_px is not None and order.ref_px > 0.0:
                    st_sf["slippage_rmb"] += float(q_afford) * (fill_px - float(order.ref_px))
                if leg.had_f5_lock:
                    st_sf["f5_realized_gross_pnl_rmb"] += realized_g
                    st_sf["f5_fees_rmb"] += actual_fee

            if q_uw > 0:
                old_px = self.last_mark_px.get(c, fill_px)
                self.base_underweight_shares[c] = self.base_underweight_shares.get(c, 0) + q_uw
                self._base_underweight_mv_rmb += float(q_uw) * old_px
                self.cum_underweight_mtm_pnl_rmb += float(q_uw) * (leg.entry_avg_px - old_px)
                if self._base_underweight_mv_rmb > self.peak_underweight_notional_rmb:
                    self.peak_underweight_notional_rmb = self._base_underweight_mv_rmb
                self.forced_underweight_events += 1
                self.total_forced_underweight_shares += q_uw
                if q_uw > MAIN_LOT_SHARES:
                    self.underweight_gt_1_lot_events += 1
                leg.had_underweight_transfer = True
                order.underweight_transferred_shares = q_uw
                if leg.had_f5_lock:
                    self._side_stats["sell_first"]["f5_realized_gross_pnl_rmb"] += float(q_uw) * (
                        leg.entry_avg_px - fill_px
                    )

            leg.remaining_shares -= q_req
            if leg.remaining_shares == 0:
                leg.reserve_deficit_rmb = 0.0
            elif leg.sell_first_mode == SELL_FIRST_MODE_STRICT:
                lu_now = float(self.limit_up_px.get(c, self.last_mark_px.get(c, 0.0) * 1.2))
                new_target = float(leg.remaining_shares) * lu_now * (1.0 + self.buy_fee_rate)
                deficit = max(0.0, new_target - leg.reserved_cash_rmb)
                leg.reserve_deficit_rmb = 0.0 if deficit < _EPS_CASH else deficit
            else:
                leg.reserve_deficit_rmb = 0.0
            self._recompute_total_reserve_deficit()

        order.filled_shares = q_afford
        self._assert_invariants(int(ev.t_fill_exch_ns))

    def on_sell_first_exit_ack(self, order_id: str, t_ack_ns: int) -> float:
        """卖先买回平仓确认：strict 模式释放买回余量并优先补缺口；欠配腿余钱继续冻结于同票回补池。"""
        order = self._pending_exit_orders[order_id]
        if not order.fill_received:
            raise RelayCausalityError("收到卖先平仓 ack 前尚未记录 fill_exch")
        self._pending_exit_orders.pop(order_id)
        order.acked = True
        leg = self._open_legs[order.leg_id]

        if order.is_f5_locked:
            self._assert_invariants(int(t_ack_ns))
            return 0.0

        released_surplus = 0.0
        if leg.remaining_shares == 0:
            leg.reserve_deficit_rmb = 0.0
            self._recompute_total_reserve_deficit()
            leg.closed = True
            leg.f5_locked = False
            self._active_locks.discard((leg.code, "sell"))

            rem_res = max(0.0, leg.reserved_cash_rmb)
            self.reserved_buyback_cash_rmb -= rem_res
            leg.reserved_cash_rmb = 0.0

            c = leg.code
            if self.base_underweight_shares.get(c, 0) > 0 or leg.had_underweight_transfer:
                if rem_res > 0.0:
                    self.underweight_recovery_cash_by_code[c] = (
                        self.underweight_recovery_cash_by_code.get(c, 0.0) + rem_res
                    )
                    self.underweight_recovery_cash_rmb += rem_res
                if order.last_fill_px > 0.0 and self.base_underweight_shares.get(c, 0) > 0:
                    self.recover_underweight_shares(c, order.last_fill_px, int(t_ack_ns), use_free_cash=False)
                    return 0.0
                self._assert_invariants(int(t_ack_ns))
                return 0.0

            self.free_cash_rmb += rem_res
            released_surplus = rem_res
            if leg.sell_first_mode == SELL_FIRST_MODE_STRICT:
                if self.total_reserve_deficit_rmb > _EPS_CASH and self.free_cash_rmb > _EPS_CASH:
                    replenished = self.replenish_reserve_deficits(int(t_ack_ns))
                    released_surplus = max(0.0, released_surplus - replenished)
                if released_surplus > 0.0:
                    self.relay_cash_inflows_rmb += released_surplus
                    self.sell_first_surplus_released_rmb += released_surplus
                    self._last_relay_release_ack_ns = max(self._last_relay_release_ack_ns, int(t_ack_ns))

        self._assert_invariants(int(t_ack_ns))
        return released_surplus

    # -------------------------------------------------------------------------
    # 波次 2 D1 分侧拆账
    # -------------------------------------------------------------------------

    def get_by_side_breakdown(
        self,
        *,
        total_t0_excess_pnl_rmb: float | None = None,
    ) -> dict[str, Any]:
        """输出对齐波次 2 终审 D1 的 buy_first / sell_first / futures_leg 分侧拆账与对账误差。"""
        bf_open_unr = 0.0
        sf_open_unr = 0.0
        for leg in self._open_legs.values():
            if leg.closed or leg.remaining_shares <= 0:
                continue
            mark = self.last_mark_px.get(leg.code, leg.entry_avg_px)
            if leg.side == "buy":
                bf_open_unr += float(leg.remaining_shares) * (mark - leg.entry_avg_px)
            else:
                sf_open_unr += float(leg.remaining_shares) * (leg.entry_avg_px - mark)
        for lot in self._awaiting_ack_sold_lots.values():
            if lot.leg_role == "sell_first_entry":
                mark = self.last_mark_px.get(lot.code, lot.fill_px)
                sf_open_unr += float(lot.filled_shares) * (lot.fill_px - mark)

        inv_eq = self.initial_equity_rmb if self.initial_equity_rmb > 0.0 else 1.0
        bp_scale = 1e4 / inv_eq

        st_bf = self._side_stats["buy_first"]
        bf_gross = float(st_bf["realized_closed_gross_pnl_rmb"]) + bf_open_unr
        bf_fees = float(st_bf["fees_rmb"])
        bf_net = bf_gross - bf_fees
        bf_f5_gross = float(st_bf["f5_realized_gross_pnl_rmb"])
        bf_f5_fees = float(st_bf["f5_fees_rmb"])
        bf_f5_net = bf_f5_gross - bf_f5_fees

        st_sf = self._side_stats["sell_first"]
        sf_realized = float(st_sf["realized_closed_gross_pnl_rmb"])
        sf_gross = sf_realized + sf_open_unr + float(self.cum_underweight_mtm_pnl_rmb)
        sf_fees = float(st_sf["fees_rmb"])
        sf_net = sf_gross - sf_fees
        sf_f5_gross = float(st_sf["f5_realized_gross_pnl_rmb"])
        sf_f5_fees = float(st_sf["f5_fees_rmb"])
        sf_f5_net = sf_f5_gross - sf_f5_fees

        bf_net_bp = bf_net * bp_scale
        sf_net_bp = sf_net * bp_scale
        tot_side_net = bf_net + sf_net
        tot_side_fees = bf_fees + sf_fees
        if total_t0_excess_pnl_rmb is not None:
            recon_err = abs(tot_side_net - float(total_t0_excess_pnl_rmb))
        else:
            recon_err = abs(tot_side_fees - self.cum_fees_rmb)

        fut_gross = float(self.cum_futures_mtm_pnl_rmb)
        return {
            "buy_first": {
                "filled_entries": int(st_bf["filled_entries"]),
                "filled_exits": int(st_bf["filled_exits"]),
                "entry_notional_rmb": float(st_bf["entry_notional_rmb"]),
                "exit_notional_rmb": float(st_bf["exit_notional_rmb"]),
                "notional_rmb": float(st_bf["entry_notional_rmb"]) + float(st_bf["exit_notional_rmb"]),
                "gross_pnl_rmb": bf_gross,
                "gross_pnl_bp": bf_gross * bp_scale,
                "fees_rmb": bf_fees,
                "slippage_rmb": float(st_bf["slippage_rmb"]),
                "estimated_impact_cost_rmb": float(st_bf["estimated_impact_cost_rmb"]),
                "net_pnl_rmb": bf_net,
                "net_pnl_bp": bf_net_bp,
                "f5_locked_count": int(st_bf["f5_locked_count"]),
                "f5_gross_pnl_rmb": bf_f5_gross,
                "f5_fees_rmb": bf_f5_fees,
                "f5_net_pnl_rmb": bf_f5_net,
                "f5_pnl_bp": bf_f5_net * bp_scale,
            },
            "sell_first": {
                "filled_entries": int(st_sf["filled_entries"]),
                "filled_exits": int(st_sf["filled_exits"]),
                "entry_notional_rmb": float(st_sf["entry_notional_rmb"]),
                "exit_notional_rmb": float(st_sf["exit_notional_rmb"]),
                "notional_rmb": float(st_sf["entry_notional_rmb"]) + float(st_sf["exit_notional_rmb"]),
                "realized_closed_gross_pnl_rmb": sf_realized,
                "open_unrealized_gross_pnl_rmb": sf_open_unr,
                "underweight_mtm_pnl_rmb": float(self.cum_underweight_mtm_pnl_rmb),
                "forced_underweight_events": int(self.forced_underweight_events),
                "underweight_gt_1_lot_events": int(self.underweight_gt_1_lot_events),
                "peak_underweight_notional_rmb": float(self.peak_underweight_notional_rmb),
                "gross_pnl_rmb": sf_gross,
                "gross_pnl_bp": sf_gross * bp_scale,
                "fees_rmb": sf_fees,
                "slippage_rmb": float(st_sf["slippage_rmb"]),
                "estimated_impact_cost_rmb": float(st_sf["estimated_impact_cost_rmb"]),
                "net_pnl_rmb": sf_net,
                "net_pnl_bp": sf_net_bp,
                "f5_locked_count": int(st_sf["f5_locked_count"]),
                "f5_gross_pnl_rmb": sf_f5_gross,
                "f5_fees_rmb": sf_f5_fees,
                "f5_net_pnl_rmb": sf_f5_net,
                "f5_pnl_bp": sf_f5_net * bp_scale,
            },
            "futures_leg": {
                "gross_pnl_rmb": fut_gross,
                "fees_rmb": 0.0,
                "net_pnl_rmb": fut_gross,
                "net_pnl_bp": fut_gross * bp_scale,
                "pnl_by_instrument_rmb": {
                    str(k): float(v) for k, v in sorted(self.futures_mtm_pnl_by_instrument.items())
                },
                "margin_call_events": int(self.margin_call_events),
                "total_margin_calls_rmb": float(self.total_margin_calls_rmb),
            },
            "d1_summary": {
                "common_upward_drift_bp": 0.5 * (bf_net_bp - sf_net_bp),
                "half_paired_net_bp": 0.5 * (bf_net_bp + sf_net_bp),
                "total_t0_side_net_pnl_rmb": tot_side_net,
                "total_t0_side_fees_rmb": tot_side_fees,
                "side_reconciliation_err_rmb": recon_err,
            },
        }

    # -------------------------------------------------------------------------
    # 日终结转与 T+1 解锁
    # -------------------------------------------------------------------------

    def end_of_day_rollover(
        self,
        next_date: str,
        *,
        next_marks: Mapping[str, float] | None = None,
        next_limit_ups: Mapping[str, float] | None = None,
        next_limit_downs: Mapping[str, float] | None = None,
        futures_marks: Mapping[str, float] | None = None,
        reanchor_futures_margin: bool = True,
    ) -> dict[str, Any]:
        """日终 T+1 结转：当日买入锁定股解锁为次日可卖底仓，保留跨夜 F5 持仓锁与准备金追补。"""
        validate_iso_date(next_date)
        if next_date <= self.current_date:
            raise RelayCausalityError(f"结转日期必须严格递增: {next_date} <= {self.current_date}")

        rolled_shares_total = 0
        for c, q in list(self.intraday_bought_shares.items()):
            if q > 0:
                self.settled_live_shares[c] = self.settled_live_shares.get(c, 0) + q
                rolled_shares_total += q
        self.intraday_bought_shares.clear()
        self._settled_live_mv_rmb += self._intraday_bought_locked_mv_rmb
        self._intraday_bought_locked_mv_rmb = 0.0

        # T+1 新一日可卖硬顶重置为昨日结转后实时持仓
        self.t0_settled_shares = {c: q for c, q in self.settled_live_shares.items() if q > 0}
        self.cum_sold_shares.clear()
        self.current_date = str(next_date)
        self._last_relay_release_ack_ns = -1

        if next_marks:
            for c, px in next_marks.items():
                px_f = float(px)
                if not (math.isfinite(px_f) and px_f > 0.0):
                    continue
                old_px = self.last_mark_px.get(c, px_f)
                if old_px != px_f:
                    delta_px = px_f - old_px
                    live_q = self.settled_live_shares.get(c, 0)
                    if live_q:
                        d_mv = float(live_q) * delta_px
                        self._settled_live_mv_rmb += d_mv
                        self.cum_gross_mtm_pnl_rmb += d_mv
                    uw_q = self.base_underweight_shares.get(c, 0)
                    if uw_q > 0:
                        d_uw = float(uw_q) * delta_px
                        self._base_underweight_mv_rmb += d_uw
                        self.cum_underweight_mtm_pnl_rmb -= d_uw
                        if self._base_underweight_mv_rmb > self.peak_underweight_notional_rmb:
                            self.peak_underweight_notional_rmb = self._base_underweight_mv_rmb
                    self.last_mark_px[c] = px_f

        if next_limit_ups:
            for c, lu in next_limit_ups.items():
                self.limit_up_px[c] = float(lu)
        if next_limit_downs:
            for c, ld in next_limit_downs.items():
                self.limit_down_px[c] = float(ld)

        # 跨夜 F5 卖先腿若次日涨停价上移，strict 模式须从 free_cash 追补准备金至新涨停上限并维护缺口
        reserve_topup_rmb = 0.0
        for leg in self._open_legs.values():
            if leg.side == "sell" and not leg.closed and leg.remaining_shares > 0:
                if leg.sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
                    leg.reserve_deficit_rmb = 0.0
                    continue
                new_lu = float(self.limit_up_px.get(leg.code, self.last_mark_px.get(leg.code, 0.0) * 1.2))
                new_target = float(leg.remaining_shares) * new_lu * (1.0 + self.buy_fee_rate)
                if new_target > leg.reserved_cash_rmb + _EPS_CASH:
                    need = new_target - leg.reserved_cash_rmb
                    pull = min(need, self.free_cash_rmb)
                    if pull > 0.0:
                        self.free_cash_rmb -= pull
                        self.reserved_buyback_cash_rmb += pull
                        leg.reserved_cash_rmb += pull
                        reserve_topup_rmb += pull
                    deficit = max(0.0, new_target - leg.reserved_cash_rmb)
                    leg.reserve_deficit_rmb = 0.0 if deficit < _EPS_CASH else deficit
                    if need > pull + _EPS_CASH:
                        self.reserve_topup_shortfall_events += 1
                        self.reserve_topup_shortfall_rmb += (need - pull)
                else:
                    leg.reserve_deficit_rmb = 0.0
        total_deficit = self._recompute_total_reserve_deficit()

        fut_info = {"delta_mtm_rmb": 0.0, "im_delta_rmb": 0.0, "margin_call_rmb": 0.0}
        if futures_marks:
            fut_info = self.mark_futures_and_settle_variation(
                futures_marks,
                _offset(self.current_date),
                reanchor_initial_margin=reanchor_futures_margin,
            )
        else:
            self._assert_invariants(_offset(self.current_date))

        return {
            "date": self.current_date,
            "rolled_shares_total": rolled_shares_total,
            "reserve_topup_rmb": reserve_topup_rmb,
            "total_reserve_deficit_rmb": total_deficit,
            "futures_settlement": fut_info,
        }

    # -------------------------------------------------------------------------
    # 事件驱动信号流主回放引擎 (heapq 优先队列)
    # -------------------------------------------------------------------------

    def run_signal_stream(
        self,
        *,
        trading_dates: Sequence[str],
        signals: Sequence[CandidateSignal],
        daily_close_marks: Mapping[str, Mapping[str, float]] | None = None,
        daily_limit_ups: Mapping[str, Mapping[str, float]] | None = None,
        daily_limit_downs: Mapping[str, Mapping[str, float]] | None = None,
        daily_futures_marks: Mapping[str, Mapping[str, float]] | None = None,
        target_ticket_rmb: float | None = None,
        min_notional_mode: str = "auto",
        strict_audit_each_day: bool = True,
    ) -> dict[str, Any]:
        """按纳秒因果优先队列回放标准化 26 列信号流，同步运行零 T0 被动底仓对照以精确剥离超额净收益。"""
        if not trading_dates:
            raise ValueError("trading_dates 不能为空")
        dates_sorted = [validate_iso_date(str(d)) for d in trading_dates]
        if dates_sorted != sorted(set(dates_sorted)):
            raise ValueError("trading_dates 必须严格递增且无重复")
        date_set = set(dates_sorted)

        # 同步构建零 T0 影子底仓以精准分离被动 Beta 收益与纯 T0 超额净收益
        base_shares = dict(self.t0_settled_shares)
        base_marks = dict(self.last_mark_px)
        base_fut_units = {k: p.units for k, p in self.futures_positions.items()}
        base_fut_marks = {k: p.mark_px for k, p in self.futures_positions.items()}
        base_fut_cum_mtm = 0.0
        base_cash = (
            self.free_cash_rmb
            + self.futures_initial_margin_rmb
            + self.futures_variation_cash_rmb
        )
        base_equity_prev = self.initial_equity_rmb
        ledger_equity_prev = self.total_equity_net_rmb

        # 按 (date, decision_at_ns) 聚合成批，同刻按 net_edge_lcb_bp 降序抢占
        decision_batches: dict[tuple[str, int], list[CandidateSignal]] = {}
        for sig in signals:
            if sig.date not in date_set:
                continue
            if float(sig.net_edge_lcb_bp) <= 0.0:
                continue
            key = (sig.date, int(sig.decision_at_ns))
            decision_batches.setdefault(key, []).append(sig)

        # 优先队列元素: (ts_abs_ns, phase, seq, kind, payload)
        heap: list[tuple[int, int, int, str, Any]] = []
        seq = 0

        def _push(ts_abs: int, phase: int, kind: str, payload: Any) -> None:
            nonlocal seq
            seq += 1
            heapq.heappush(heap, (int(ts_abs), int(phase), seq, kind, payload))

        for (d_str, dec_ns), batch in decision_batches.items():
            # 稳定排序：高净边际优先抢占自由接力现金
            batch.sort(key=lambda s: (-float(s.net_edge_lcb_bp), s.code, s.side, s.horizon_tag))
            _push(_offset(d_str) + dec_ns, _PHASE_DECISION_BATCH, "decision_batch", (d_str, dec_ns, batch))

        for d_str in dates_sorted:
            # 每日 15:00:05 记为日终盯市点（实际结转到下一交易日 00:00:00）
            _push(_offset(d_str) + (15 * 3600 + 5) * SECOND, _PHASE_EOD_ROLLOVER, "eod_mark", d_str)

        daily_records: list[dict[str, Any]] = []
        # P6 分层整手拒单率遥测：pool_slice -> price_bucket -> {attempts, lot_rejected, other_rejected, filled}
        telemetry: dict[str, dict[str, dict[str, int]]] = {}

        def _tele_cell(p_slice: str, p_bucket: str) -> dict[str, int]:
            by_pb = telemetry.setdefault(p_slice, {})
            return by_pb.setdefault(p_bucket, {"attempts": 0, "lot_rejected": 0, "other_rejected": 0, "submitted": 0})

        order_counter = 0
        leg_counter = 0
        date_to_idx = {d: i for i, d in enumerate(dates_sorted)}

        def _next_order_id(prefix: str) -> str:
            nonlocal order_counter
            order_counter += 1
            return f"{prefix}_{order_counter}"

        def _next_leg_id() -> str:
            nonlocal leg_counter
            leg_counter += 1
            return f"leg_{leg_counter}"

        pending_f5_retries: dict[str, CandidateSignal] = {}
        day_filled_entries_prev = 0
        day_notional_prev = 0.0
        day_fees_prev = 0.0
        day_relay_prev = 0
        day_f5_prev = 0
        day_margin_calls_prev = 0
        day_rejects_prev = sum(self.reject_counts.values())

        while heap:
            ts_abs, _phase, _sq, kind, payload = heapq.heappop(heap)

            if kind == "decision_batch":
                d_str, dec_ns, batch = payload
                if d_str != self.current_date:
                    continue
                for sig in batch:
                    c = sig.code
                    board = _norm_board(c, sig.board)
                    ref_px = float(sig.ref_price if sig.ref_price is not None else self.last_mark_px.get(c, 0.0))
                    if not (math.isfinite(ref_px) and ref_px > 0.0):
                        self._inc_reject("missing_ref_price")
                        continue
                    lu_px = float(self.limit_up_px.get(c, compute_limit_prices(ref_px, board)[1]))
                    ld_px = float(self.limit_down_px.get(c, compute_limit_prices(ref_px, board)[0]))
                    self.limit_up_px.setdefault(c, lu_px)
                    self.limit_down_px.setdefault(c, ld_px)
                    self.last_mark_px.setdefault(c, ref_px)

                    t_send_ns = dec_ns + self.send_lag_ns
                    t_send_abs = _offset(d_str) + t_send_ns
                    order_limit_px = float(
                        sig.order_limit_px
                        if sig.order_limit_px is not None
                        else compute_price_cage_limit(ref_px, sig.side, board, ld_px, lu_px)
                    )
                    tgt_ticket = float(target_ticket_rmb if target_ticket_rmb is not None else sig.suggested_order_rmb)
                    cell = _tele_cell(sig.pool_slice, classify_price_bucket(ref_px))
                    cell["attempts"] += 1

                    # 检查模式硬限制、跨夜追保缺口与活跃锁先于拆单，避免误计为整手拒单
                    if sig.side == "buy" and self.sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
                        self._inc_reject("locked_proceeds_no_relay_forbids_buy_first")
                        cell["other_rejected"] += 1
                        continue
                    if sig.side == "sell" and self.total_reserve_deficit_rmb > 1e-6:
                        self._inc_reject("overnight_reserve_deficit_blocks_new_sell_first")
                        cell["other_rejected"] += 1
                        continue
                    if (c, sig.side) in self._active_locks:
                        self._inc_reject("overlap_active_lock")
                        cell["other_rejected"] += 1
                        continue

                    uncommitted = self.uncommitted_sellable_shares(c)
                    if uncommitted <= 0:
                        self._inc_reject("no_t1_sellable_inventory")
                        cell["other_rejected"] += 1
                        continue

                    inv_cap_rmb = float(uncommitted) * ref_px
                    free_cash_cap: float | None = None
                    if sig.side == "buy":
                        # 预留买单上限按 order_limit_px*(1+buy_fee) 折算，确保不透支
                        free_cash_cap = self.free_cash_rmb * ref_px / (order_limit_px * (1.0 + self.buy_fee_rate))
                    elif self.sell_first_mode == SELL_FIRST_MODE_STRICT:
                        # 卖先补足保证金 per share = max(0, lu*(1+bf) - order_limit*(1-sf))
                        per_sh_topup = max(
                            0.0,
                            lu_px * (1.0 + self.buy_fee_rate) - order_limit_px * (1.0 - self.sell_fee_rate),
                        )
                        if per_sh_topup > 0.0:
                            free_cash_cap = (self.free_cash_rmb / per_sh_topup) * ref_px

                    sized = size_sliced_t0_order(
                        board=board,
                        side=sig.side,
                        ref_price=ref_px,
                        target_ticket_rmb=tgt_ticket,
                        prior_20d_3m_turnover_med_rmb=float(sig.prior_20d_3m_turnover_med_rmb),
                        pre_opp_l2_depth_rmb=float(sig.pre_opp_l2_depth_rmb),
                        inv_cap_rmb=inv_cap_rmb,
                        sellable_shares=uncommitted,
                        free_cash_cap_rmb=free_cash_cap,
                        min_notional_mode=min_notional_mode,
                    )
                    if sized.shares <= 0:
                        self._inc_reject(sized.reason)
                        if sized.lot_rejected:
                            cell["lot_rejected"] += 1
                        else:
                            cell["other_rejected"] += 1
                        continue

                    oid = _next_order_id("en")
                    lid = _next_leg_id()
                    est_impact_rmb = float(sized.planned_notional_rmb) * max(0.0, float(sig.cost_est_bp)) * 1e-4
                    if sig.side == "buy":
                        ok, reason = self.submit_buy_first_entry(
                            order_id=oid,
                            leg_id=lid,
                            code=c,
                            qty=sized.shares,
                            order_limit_px=order_limit_px,
                            t_decision_ns=t_send_abs - self.send_lag_ns,
                            t_order_send_ns=t_send_abs,
                            ref_px=ref_px,
                            estimated_impact_cost_rmb=est_impact_rmb,
                        )
                    else:
                        ok, reason = self.submit_sell_first_entry(
                            order_id=oid,
                            leg_id=lid,
                            code=c,
                            qty=sized.shares,
                            order_limit_px=order_limit_px,
                            t_decision_ns=t_send_abs - self.send_lag_ns,
                            t_order_send_ns=t_send_abs,
                            ref_px=ref_px,
                            estimated_impact_cost_rmb=est_impact_rmb,
                        )
                    if not ok:
                        cell["other_rejected"] += 1
                        continue

                    cell["submitted"] += 1
                    t_fill_abs = _offset(d_str) + int(
                        sig.entry_snap_ns if sig.entry_snap_ns is not None else (t_send_ns + 1_000_000)
                    )
                    if t_fill_abs < t_send_abs:
                        t_fill_abs = t_send_abs + 1_000_000
                    t_ack_abs = t_fill_abs + self.ack_lag_ns
                    fill_px = float(sig.entry_exec_px if sig.entry_exec_px is not None else ref_px)
                    fill_ratio = float(sig.entry_filled_ratio)
                    # 价格笼子保护：市价越界视为未成交
                    if sig.side == "buy" and fill_px > order_limit_px + _EPS_CASH:
                        q_fill = 0
                    elif sig.side == "sell" and fill_px < order_limit_px - _EPS_CASH:
                        q_fill = 0
                    else:
                        q_fill = int(math.floor(sized.shares * fill_ratio + 1e-9))
                    fee_rate = self.buy_fee_rate if sig.side == "buy" else self.sell_fee_rate
                    fee_rmb = float(q_fill) * fill_px * fee_rate
                    leg_role = "buy_first_entry" if sig.side == "buy" else "sell_first_entry"
                    fev = FillEvent(
                        order_id=oid,
                        leg_role=leg_role,
                        code=c,
                        side=sig.side,
                        t_order_send_ns=t_send_abs,
                        t_fill_exch_ns=t_fill_abs,
                        t_ack_ns=t_ack_abs,
                        filled_shares=q_fill,
                        fill_px=fill_px,
                        fee_rmb=fee_rmb,
                    )
                    _push(t_fill_abs, _PHASE_FILL_EXCH, "fill", (fev, lid, sig))
                    _push(t_ack_abs, _PHASE_ACK, "ack", (oid, leg_role, lid, sig))

            elif kind == "fill":
                fev, lid, sig = payload
                if fev.leg_role == "buy_first_entry":
                    self.on_buy_first_entry_fill(fev)
                elif fev.leg_role == "sell_first_entry":
                    self.on_sell_first_entry_fill(fev)
                elif fev.leg_role == "buy_first_exit":
                    self.on_buy_first_exit_fill(fev)
                elif fev.leg_role == "sell_first_exit":
                    self.on_sell_first_exit_fill(fev)

            elif kind == "ack":
                oid, leg_role, lid, sig = payload
                if leg_role == "buy_first_entry":
                    self.on_buy_first_entry_ack(oid, ts_abs)
                    leg = self._open_legs.get(lid)
                    if leg is not None and leg.remaining_shares > 0:
                        exit_send_abs = max(ts_abs + self.send_lag_ns, _offset(sig.date) + int(sig.exit_at_ns))
                        _push(exit_send_abs, _PHASE_EXIT_SEND, "exit_send", (lid, sig, False))
                elif leg_role == "sell_first_entry":
                    self.on_sell_first_entry_ack(oid, ts_abs)
                    leg = self._open_legs.get(lid)
                    if leg is not None and leg.remaining_shares > 0:
                        exit_send_abs = max(ts_abs + self.send_lag_ns, _offset(sig.date) + int(sig.exit_at_ns))
                        _push(exit_send_abs, _PHASE_EXIT_SEND, "exit_send", (lid, sig, False))
                elif leg_role == "buy_first_exit":
                    self.on_buy_first_exit_ack(oid, ts_abs)
                elif leg_role == "sell_first_exit":
                    self.on_sell_first_exit_ack(oid, ts_abs)

            elif kind == "exit_send":
                lid, sig, is_f5_retry = payload
                leg = self._open_legs.get(lid)
                if leg is None or leg.closed or leg.remaining_shares <= 0:
                    continue
                oid = _next_order_id("ex")
                exit_ref = float(
                    sig.exit_ref_price
                    if sig.exit_ref_price is not None
                    else (
                        sig.f5_settle_px
                        if (is_f5_retry and sig.f5_settle_px is not None)
                        else (sig.exit_exec_px if sig.exit_exec_px is not None else self.last_mark_px[leg.code])
                    )
                )
                if leg.side == "buy":
                    ok, _ = self.submit_buy_first_exit(
                        order_id=oid, leg_id=lid, t_order_send_ns=ts_abs, ref_px=exit_ref
                    )
                    leg_role = "buy_first_exit"
                    exit_side = "sell"
                    fee_rate = self.sell_fee_rate
                else:
                    ok, _ = self.submit_sell_first_exit(
                        order_id=oid, leg_id=lid, t_order_send_ns=ts_abs, ref_px=exit_ref
                    )
                    leg_role = "sell_first_exit"
                    exit_side = "buy"
                    fee_rate = self.buy_fee_rate
                if not ok:
                    continue

                if sig.is_exit_f5_locked and not is_f5_retry:
                    s_date = str(sig.f5_settle_date or self.current_date)
                    s_clk = int(sig.f5_settle_clock_ns if sig.f5_settle_clock_ns is not None else CLOSE_PM)
                    s_px = float(sig.f5_settle_px if sig.f5_settle_px is not None else self.last_mark_px[leg.code])
                    t_fill_abs = ts_abs + 1_000_000
                    t_ack_abs = t_fill_abs + self.ack_lag_ns
                    fev = FillEvent(
                        order_id=oid,
                        leg_role=leg_role,
                        code=leg.code,
                        side=exit_side,
                        t_order_send_ns=ts_abs,
                        t_fill_exch_ns=t_fill_abs,
                        t_ack_ns=t_ack_abs,
                        filled_shares=0,
                        fill_px=0.0,
                        fee_rmb=0.0,
                        is_f5_locked=True,
                        f5_settle_date=s_date,
                        f5_settle_clock_ns=s_clk,
                        f5_settle_px=s_px,
                    )
                    _push(t_fill_abs, _PHASE_FILL_EXCH, "fill", (fev, lid, sig))
                    _push(t_ack_abs, _PHASE_ACK, "ack", (oid, leg_role, lid, sig))
                    if s_date in date_set and s_date >= self.current_date:
                        retry_abs = max(t_ack_abs + self.send_lag_ns, _offset(s_date) + s_clk)
                        _push(retry_abs, _PHASE_EXIT_SEND, "exit_send", (lid, sig, True))
                    else:
                        pending_f5_retries[lid] = sig
                else:
                    if is_f5_retry:
                        exit_px = float(sig.f5_settle_px if sig.f5_settle_px is not None else self.last_mark_px[leg.code])
                    else:
                        exit_px = float(sig.exit_exec_px if sig.exit_exec_px is not None else self.last_mark_px[leg.code])
                    t_fill_abs = ts_abs + 1_000_000
                    t_ack_abs = t_fill_abs + self.ack_lag_ns
                    q_fill = leg.remaining_shares
                    fee_rmb = float(q_fill) * exit_px * fee_rate
                    fev = FillEvent(
                        order_id=oid,
                        leg_role=leg_role,
                        code=leg.code,
                        side=exit_side,
                        t_order_send_ns=ts_abs,
                        t_fill_exch_ns=t_fill_abs,
                        t_ack_ns=t_ack_abs,
                        filled_shares=q_fill,
                        fill_px=exit_px,
                        fee_rmb=fee_rmb,
                    )
                    _push(t_fill_abs, _PHASE_FILL_EXCH, "fill", (fev, lid, sig))
                    _push(t_ack_abs, _PHASE_ACK, "ack", (oid, leg_role, lid, sig))

            elif kind == "eod_mark":
                d_str = payload
                d_idx = date_to_idx[d_str]
                # 1) 当日收盘股票与期指盯市（覆盖欠配与未平腿持仓防漏盯市）
                if daily_close_marks and d_str in daily_close_marks:
                    c_marks = daily_close_marks[d_str]
                    open_leg_codes = {leg.code for leg in self._open_legs.values() if not leg.closed}
                    for c, px in c_marks.items():
                        if (
                            c in self.settled_live_shares
                            or c in self.intraday_bought_shares
                            or c in self.base_underweight_shares
                            or c in open_leg_codes
                        ):
                            self.mark_stock_price(c, float(px), ts_abs)
                        if c in base_shares:
                            base_marks[c] = float(px)
                if daily_futures_marks and d_str in daily_futures_marks:
                    f_marks = daily_futures_marks[d_str]
                    for inst, px in f_marks.items():
                        if inst in base_fut_units:
                            px_f = float(px)
                            base_fut_cum_mtm += float(base_fut_units[inst]) * (px_f - base_fut_marks[inst])
                            base_fut_marks[inst] = px_f
                    self.mark_futures_and_settle_variation(f_marks, ts_abs, reanchor_initial_margin=True)

                if strict_audit_each_day:
                    self.assert_exact_spot_mv_audit()

                cur_ledger_eq = self.total_equity_net_rmb
                day_total_pnl_rmb = cur_ledger_eq - ledger_equity_prev
                day_base_spot_now = math.fsum(float(q) * base_marks[c] for c, q in base_shares.items() if q != 0)
                base_eq_now_simple = base_cash + day_base_spot_now + base_fut_cum_mtm
                day_base_pnl_rmb = base_eq_now_simple - base_equity_prev
                day_t0_excess_pnl_rmb = day_total_pnl_rmb - day_base_pnl_rmb

                day_entries = self.filled_entries - day_filled_entries_prev
                day_notional = self.total_notional_rmb - day_notional_prev
                day_fees = self.cum_fees_rmb - day_fees_prev
                day_relay = self.relay_funded_buys_count - day_relay_prev
                day_f5 = self.f5_locked_events - day_f5_prev
                day_mcall = self.margin_call_events - day_margin_calls_prev
                cur_rejects_total = sum(self.reject_counts.values())
                day_rejects = cur_rejects_total - day_rejects_prev

                daily_records.append({
                    "date": d_str,
                    "end_equity_rmb": cur_ledger_eq,
                    "day_total_pnl_rmb": day_total_pnl_rmb,
                    "day_total_pnl_bp": day_total_pnl_rmb / self.initial_equity_rmb * 1e4,
                    "day_passive_base_pnl_rmb": day_base_pnl_rmb,
                    "day_t0_excess_pnl_rmb": day_t0_excess_pnl_rmb,
                    "day_t0_excess_bp": day_t0_excess_pnl_rmb / self.initial_equity_rmb * 1e4,
                    "day_filled_entries": day_entries,
                    "day_notional_rmb": day_notional,
                    "day_turnover_pct": day_notional / self.initial_equity_rmb * 100.0,
                    "day_fees_rmb": day_fees,
                    "day_relay_funded_buys": day_relay,
                    "day_f5_locked_events": day_f5,
                    "day_margin_call_events": day_mcall,
                    "day_rejects": day_rejects,
                    "eod_free_cash_rmb": self.free_cash_rmb,
                    "eod_reserved_buyback_cash_rmb": self.reserved_buyback_cash_rmb,
                    "eod_futures_initial_margin_rmb": self.futures_initial_margin_rmb,
                    "eod_futures_variation_cash_rmb": self.futures_variation_cash_rmb,
                    "eod_open_f5_legs": sum(1 for leg in self._open_legs.values() if not leg.closed),
                })

                ledger_equity_prev = cur_ledger_eq
                base_equity_prev = base_eq_now_simple
                day_filled_entries_prev = self.filled_entries
                day_notional_prev = self.total_notional_rmb
                day_fees_prev = self.cum_fees_rmb
                day_relay_prev = self.relay_funded_buys_count
                day_f5_prev = self.f5_locked_events
                day_margin_calls_prev = self.margin_call_events
                day_rejects_prev = cur_rejects_total

                # 2) 若存在下一交易日，执行 T+1 日终结转（仅在无未处理在途 ack 时）
                if d_idx + 1 < len(dates_sorted):
                    next_d = dates_sorted[d_idx + 1]
                    self.end_of_day_rollover(
                        next_d,
                        next_limit_ups=(daily_limit_ups.get(next_d) if daily_limit_ups else None),
                        next_limit_downs=(daily_limit_downs.get(next_d) if daily_limit_downs else None),
                    )

        # 计算分层整手拒单率
        lot_reject_telemetry: dict[str, dict[str, dict[str, Any]]] = {}
        for p_slice in sorted(telemetry):
            pb_out: dict[str, dict[str, Any]] = {}
            for pb in PRICE_BUCKETS:
                cell = telemetry[p_slice].get(pb)
                if not cell:
                    continue
                att = cell["attempts"]
                lr = cell["lot_rejected"]
                pb_out[pb] = {
                    "attempts": att,
                    "submitted": cell["submitted"],
                    "lot_rejected": lr,
                    "other_rejected": cell["other_rejected"],
                    "lot_reject_rate": (float(lr) / float(att)) if att > 0 else 0.0,
                }
            lot_reject_telemetry[p_slice] = pb_out

        total_t0_excess_pnl_rmb = math.fsum(r["day_t0_excess_pnl_rmb"] for r in daily_records)
        by_side = self.get_by_side_breakdown(total_t0_excess_pnl_rmb=total_t0_excess_pnl_rmb)

        return {
            "dates": dates_sorted,
            "daily_records": daily_records,
            "final_snapshot": self.snapshot().__dict__,
            "summary": {
                "sell_first_mode": self.sell_first_mode,
                "initial_equity_rmb": self.initial_equity_rmb,
                "final_equity_rmb": self.total_equity_net_rmb,
                "total_pnl_rmb": self.total_equity_net_rmb - self.initial_equity_rmb,
                "total_pnl_bp": (self.total_equity_net_rmb - self.initial_equity_rmb) / self.initial_equity_rmb * 1e4,
                "total_t0_excess_pnl_rmb": total_t0_excess_pnl_rmb,
                "total_t0_excess_bp": math.fsum(r["day_t0_excess_bp"] for r in daily_records),
                "cum_fees_rmb": self.cum_fees_rmb,
                "total_notional_rmb": self.total_notional_rmb,
                "filled_entries": self.filled_entries,
                "filled_exits": self.filled_exits,
                "relay_funded_buys_count": self.relay_funded_buys_count,
                "relay_cash_inflows_rmb": self.relay_cash_inflows_rmb,
                "buy_first_exit_inflows_rmb": self.buy_first_exit_inflows_rmb,
                "sell_first_surplus_released_rmb": self.sell_first_surplus_released_rmb,
                "f5_locked_events": self.f5_locked_events,
                "margin_call_events": self.margin_call_events,
                "total_margin_calls_rmb": self.total_margin_calls_rmb,
                "reserve_topup_shortfall_events": self.reserve_topup_shortfall_events,
                "reserve_topup_shortfall_rmb": self.reserve_topup_shortfall_rmb,
                "total_reserve_deficit_rmb": self.total_reserve_deficit_rmb,
                "peak_reserve_deficit_rmb": self.peak_reserve_deficit_rmb,
                "forced_underweight_events": self.forced_underweight_events,
                "total_forced_underweight_shares": self.total_forced_underweight_shares,
                "underweight_recovered_shares": self.underweight_recovered_shares,
                "underweight_gt_1_lot_events": self.underweight_gt_1_lot_events,
                "peak_underweight_notional_rmb": self.peak_underweight_notional_rmb,
                "eod_underweight_notional_rmb": self._base_underweight_mv_rmb,
                "underweight_mtm_pnl_rmb": self.cum_underweight_mtm_pnl_rmb,
                "underweight_recovery_cash_rmb": self.underweight_recovery_cash_rmb,
                "max_conservation_err_rmb": self.max_conservation_err_rmb,
                "min_free_cash_rmb": self.min_free_cash_rmb,
                "peak_reserved_buyback_cash_rmb": self.peak_reserved_buyback_cash_rmb,
                "peak_pending_buy_frozen_cash_rmb": self.peak_pending_buy_frozen_cash_rmb,
                "event_count": self.event_count,
                "reject_counts": dict(sorted(self.reject_counts.items())),
                "lot_reject_telemetry": lot_reject_telemetry,
                "unresolved_open_legs": sum(1 for leg in self._open_legs.values() if not leg.closed),
                "by_side": by_side,
            },
        }
