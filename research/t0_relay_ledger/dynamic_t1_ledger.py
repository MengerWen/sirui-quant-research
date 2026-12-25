"""1 亿元整户 A 股 T+1 动态现金接力与参数化两融/动态对冲账簿引擎 (Wave 3 Track D v3)。

严格落实 wave3_four_track_contracts.json (v1.2 P10) 与 Opus 5.5 净室盲审补丁 P3/P4/P6/P10：
1. 完备十项纳秒权益守恒（每次事件转移后 O(1) 校验 |LHS - RHS| < 1e-6 RMB）：
   (free_cash_rmb - margin_borrowed_principal_rmb)
   + pending_buy_frozen_cash_rmb
   + reserved_buyback_cash_rmb
   + underweight_recovery_cash_rmb
   + settled_spot_mv_rmb
   + intraday_bought_locked_mv_rmb
   + futures_initial_margin_rmb
   + futures_variation_cash_rmb
   + cum_fees_rmb
   + cum_margin_interest_rmb
   == initial_equity_rmb + cum_gross_mtm_pnl_rmb
   注：base_underweight_shares 为相对被动底仓的未持仓欠配跟踪备忘（非借券负债），
   出售老股已减少 settled_spot_mv_rmb 并将回款入 underweight_recovery_cash_rmb，
   故真实净资产守恒式不可扣减 base_underweight_mv_rmb。
2. A 股 T+1 股份硬顶：废除硬编码 20,000 股，全部由组合模板按 <=T-1 权重与收盘价换算各股
   真实 t0_settled_shares[code]；当日买入股（含买先开仓与卖先买回）收盘前锁定不可卖。
3. P4 卖先买回准备金防重复占用（Anti-Double-Spend）：
   卖先卖出老股 A 开仓回款全额锁入 reserved_buyback_cash_rmb = filled_shares * limit_up_px(code, date) * (1 + buy_fee_rate)
   直至 A 完成买回平仓；唯有初始自由现金垫、买先平仓确认回款（于 t_ack_ns = t_fill_exch_ns + ack_lag_ns 到账）
   及卖先买回释放的余量可供给 t_decision_B_ns >= t_ack_ns 的跨票买单按净边际优先级抢占接力。
4. P10-1 两融日内信用账户与动态期指对冲：
   intraday_margin_credit_rmb 扩充买先购买力，当日平仓归还本金 0 利息，仅因 F5 跌停顺延跨夜的
   买先占用融资额按 borrowed_overnight_rmb * overnight_borrow_apr / 365.0 * calendar_days 计提
   cum_margin_interest_rmb；allow_intraday_futures_hedge=True 允许承接异步 ConfirmedWakeupModel
   与单边净优势信号并实时对冲残余净 Beta 敞口（扣真实对冲手续费与滑点）。
5. 四分列损益精确对账（误差 < 1e-6 RMB）：
   pure_t0_net_pnl_rmb + futures_overlay_basis_pnl_rmb + dynamic_hedge_net_pnl_rmb - cum_margin_interest_rmb
   与整户相对等敞口现货基准的超额净收益精确对账，绝不把期指贴水红利混充 T0 交易超额。
6. P3 因果回报时延与 F5 跨夜结算：
   ack_lag_ns 从同目录 events.json 的 trade.latency 直方图实算 p95 桶上界（若退化为 0 或缺失则
   保守保底 >= 50ms，严禁取 0，严禁对 23 个桶上界数组直接求 np.percentile）；
   F5 锁死复用冻结 eval_kernel._resolve_f5_return_and_release / features_and_models.lookup_f5_settlement。
7. P6 分档拆单器 size_sliced_t0_order：
   纳入 0.25 * pre_opp_l2_depth_rmb 上限，20k/30k 档支持 10,000 元下限消除 50-100 元整手断崖，
   保留 legacy_100k_parity (20,000 元下限) 对照并按 pool_slice x price_bucket 分层统计整手拒单率。
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field, replace
from datetime import date as _date
from decimal import Decimal, ROUND_HALF_UP
import heapq
import math
from typing import Any, Callable, Mapping, Sequence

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
DEFAULT_OVERNIGHT_BORROW_APR = 0.065
DEFAULT_DYNAMIC_HEDGE_FEE_RATE = 1.25e-4  # 1.25 bp/边
DEFAULT_DYNAMIC_HEDGE_SLIPPAGE_BP = 0.75  # 0.75 bp/边
DEFAULT_DYNAMIC_HEDGE_MARGIN_RATE = 0.15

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

_EPS_CASH = 1e-7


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
class W4ConcaveSizingSpec:
    """波次 4 实时注水分配 q*(Λ_t) 与单一共享成交/目标计价函数所需的因果凹参数契约。"""

    board: str
    side: str
    ref_price: float
    limit_down_px: float
    limit_up_px: float
    gross_edge_lcb_bp: float
    horizon_minutes: float
    d10_opp_rmb: float
    prior_20d_3m_turnover_med_rmb: float
    phi: float = 0.70
    base_half_spread_bp: float = 5.0
    exit_impact_base_ucb_bp: float = 6.0
    exit_impact_slope_bp_per_util: float = 12.0
    calibrated_maker_cap_rmb: float = 100_000.0
    max_entry_notional_rmb: float = 1_000_000.0
    edge_is_base_spread_net: bool = True
    entry_base_px: float | None = None
    realized_exit_base_px: float | None = None
    book_entry_curve_xs: tuple[float, ...] | None = None
    book_entry_curve_ys: tuple[float, ...] | None = None
    book_exit_curve_xs: tuple[float, ...] | None = None
    book_exit_curve_ys: tuple[float, ...] | None = None
    maker_exit_curve_xs: tuple[float, ...] | None = None
    maker_exit_curve_ys: tuple[float, ...] | None = None
    lambda_t_bp_per_min: float = 0.0
    order_type: str = "limit"
    clip_exec_prices_to_limits: bool = True
    bid1: float | None = None
    ask1: float | None = None
    last_px: float | None = None
    realized_entry_base_px: float | None = None
    realized_entry_sweep_extra_bp: float | None = None
    realized_exit_sweep_extra_bp: float | None = None
    realized_entry_d10_rmb: float | None = None
    horizon_tag: str = ""
    expected_f5_tail_loss_bp: float | None = None


def _coerce_w4_sizing_spec(raw: Any) -> W4ConcaveSizingSpec:
    if isinstance(raw, W4ConcaveSizingSpec):
        return raw
    sd = dict(raw)
    for ck in (
        "book_entry_curve_xs",
        "book_entry_curve_ys",
        "book_exit_curve_xs",
        "book_exit_curve_ys",
        "maker_exit_curve_xs",
        "maker_exit_curve_ys",
    ):
        if ck in sd and sd[ck] is not None and not isinstance(sd[ck], tuple):
            sd[ck] = tuple(float(v) for v in sd[ck])
    return W4ConcaveSizingSpec(**sd)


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
    entry_futures_px: float | None = None
    exit_futures_px: float | None = None
    marginal_t0_capacity_bp_per_rmb: float = 0.0
    w4_sizing_spec: W4ConcaveSizingSpec | None = None
    w4_horizon_specs: Mapping[str, W4ConcaveSizingSpec] | None = None
    w4_horizon_exec_meta: Mapping[str, Mapping[str, Any]] | None = None
    w4_bellman_checkpoints: tuple[dict[str, Any], ...] | None = None
    w4_expected_f5_tail_loss_bp_by_h: Mapping[str, float] | None = None

    def __post_init__(self) -> None:
        if isinstance(self.w4_sizing_spec, Mapping):
            object.__setattr__(self, "w4_sizing_spec", _coerce_w4_sizing_spec(self.w4_sizing_spec))
        if self.w4_horizon_specs is not None:
            conv = {str(k): _coerce_w4_sizing_spec(v) for k, v in self.w4_horizon_specs.items()}
            object.__setattr__(self, "w4_horizon_specs", conv)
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
            if self.f5_settle_date is None and self.f5_settle_px is None:
                if self.f5_settle_clock_ns is not None:
                    _require_int_ns(self.f5_settle_clock_ns, "f5_settle_clock_ns")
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
    """任意纳秒事件点的十项权益守恒快照。"""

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
    margin_borrowed_principal_rmb: float = 0.0
    cum_margin_interest_rmb: float = 0.0
    dynamic_hedge_net_pnl_rmb: float = 0.0
    dynamic_hedge_fees_rmb: float = 0.0
    futures_overlay_mtm_pnl_rmb: float = 0.0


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
    if min_notional_mode == "continuous_q_star":
        return 0.0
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
    margin_drawn_rmb: float = 0.0
    beta_h: float = 1.0
    regime_source: str = "grid18"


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
    margin_drawn_rmb: float = 0.0
    beta_h: float = 1.0
    regime_source: str = "grid18"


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
    beta_h: float = 1.0
    regime_source: str = "grid18"


class _CompSum:
    """106-bit Neumaier/TwoSum 补偿累加器，抑制 1 亿元尺度下高频小额加减的 float64 ULP 漂移。"""

    __slots__ = ("hi", "lo")

    def __init__(self, init: float = 0.0) -> None:
        self.hi = float(init)
        self.lo = 0.0

    def add(self, delta: float) -> None:
        d = float(delta)
        if d == 0.0:
            return
        hi = self.hi
        s = hi + d
        if abs(hi) >= abs(d):
            lo = self.lo + ((hi - s) + d)
        else:
            lo = self.lo + ((d - s) + hi)
        s2 = s + lo
        self.lo = (s - s2) + lo
        self.hi = s2

    def set(self, val: float) -> None:
        self.hi = float(val)
        self.lo = 0.0

    def copy_from(self, other: _CompSum) -> None:
        self.hi = other.hi
        self.lo = other.lo

    def pair(self) -> tuple[float, float]:
        return (self.hi, self.lo)

    @property
    def value(self) -> float:
        return self.hi + self.lo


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
        intraday_margin_credit_rmb: float = 0.0,
        overnight_borrow_apr: float = DEFAULT_OVERNIGHT_BORROW_APR,
        allow_intraday_futures_hedge: bool = False,
        dynamic_hedge_instruments: Sequence[tuple[str, float]] = (),
        dynamic_hedge_initial_marks: Mapping[str, float] | None = None,
        dynamic_hedge_fee_rate: float = DEFAULT_DYNAMIC_HEDGE_FEE_RATE,
        dynamic_hedge_slippage_bp: float = DEFAULT_DYNAMIC_HEDGE_SLIPPAGE_BP,
        dynamic_hedge_margin_rate: float = DEFAULT_DYNAMIC_HEDGE_MARGIN_RATE,
        dynamic_hedge_min_deadband_rmb: float = 0.0,
        charge_full_unpaid_margin_interest: bool = False,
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
        if not (math.isfinite(float(intraday_margin_credit_rmb)) and float(intraday_margin_credit_rmb) >= 0.0):
            raise ValueError(f"intraday_margin_credit_rmb 必须为非负有限数: {intraday_margin_credit_rmb}")
        if not (math.isfinite(float(overnight_borrow_apr)) and float(overnight_borrow_apr) >= 0.0):
            raise ValueError(f"overnight_borrow_apr 必须为非负有限数: {overnight_borrow_apr}")
        if not (math.isfinite(float(dynamic_hedge_fee_rate)) and float(dynamic_hedge_fee_rate) >= 0.0):
            raise ValueError(f"dynamic_hedge_fee_rate 必须为非负有限数: {dynamic_hedge_fee_rate}")
        if not (math.isfinite(float(dynamic_hedge_slippage_bp)) and float(dynamic_hedge_slippage_bp) >= 0.0):
            raise ValueError(f"dynamic_hedge_slippage_bp 必须为非负有限数: {dynamic_hedge_slippage_bp}")
        if not (math.isfinite(float(dynamic_hedge_margin_rate)) and 0.0 < float(dynamic_hedge_margin_rate) <= 1.0):
            raise ValueError(f"dynamic_hedge_margin_rate 必须位于 (0, 1]: {dynamic_hedge_margin_rate}")
        if not (math.isfinite(float(dynamic_hedge_min_deadband_rmb)) and float(dynamic_hedge_min_deadband_rmb) >= 0.0):
            raise ValueError(f"dynamic_hedge_min_deadband_rmb 必须为非负有限数: {dynamic_hedge_min_deadband_rmb}")

        self.current_date = str(current_date)
        self.initial_equity_rmb = float(initial_equity_rmb)
        self.buy_fee_rate = float(buy_fee_rate)
        self.sell_fee_rate = float(sell_fee_rate)
        self.ack_lag_ns = ack_checked
        self.send_lag_ns = send_checked
        self.conservation_tol_rmb = float(conservation_tol_rmb)
        self.record_history = bool(record_history)
        self.sell_first_mode = str(sell_first_mode)
        self.intraday_margin_credit_rmb = float(intraday_margin_credit_rmb)
        self.overnight_borrow_apr = float(overnight_borrow_apr)
        self.allow_intraday_futures_hedge = bool(allow_intraday_futures_hedge)
        if dynamic_hedge_instruments:
            w_sum = math.fsum(float(w) for _, w in dynamic_hedge_instruments)
            if w_sum <= 0.0:
                raise ValueError("dynamic_hedge_instruments 权重之和必须为正")
            self.dynamic_hedge_instruments: tuple[tuple[str, float], ...] = tuple(
                (str(inst), float(w) / w_sum) for inst, w in dynamic_hedge_instruments if float(w) > 0.0
            )
        else:
            self.dynamic_hedge_instruments = ()
        self.dynamic_hedge_fee_rate = float(dynamic_hedge_fee_rate)
        self.dynamic_hedge_slippage_bp = float(dynamic_hedge_slippage_bp)
        self.dynamic_hedge_margin_rate = float(dynamic_hedge_margin_rate)
        self.dynamic_hedge_min_deadband_rmb = float(dynamic_hedge_min_deadband_rmb)
        self.charge_full_unpaid_margin_interest = bool(charge_full_unpaid_margin_interest)
        self._code_boards: dict[str, str] = (
            {str(k): _norm_board(str(k), v) for k, v in code_boards.items()}
            if code_boards
            else {}
        )

        # 现金、两融信用、费用与三桶 MTM 账户（106-bit Neumaier 补偿累加防 5e7~1e8 尺度 ULP 累积漂移）
        self._free_cash_hi_rmb: float = max(0.0, float(initial_free_cash_rmb))
        self._free_cash_lo_rmb: float = 0.0
        self.initial_free_cash_rmb = self.free_cash_rmb
        self._margin_borrowed_cs = _CompSum(0.0)
        self._capitalized_interest_in_margin_rmb = 0.0
        self.max_unbilled_overnight_margin_rmb = 0.0
        self._cum_margin_interest_cs = _CompSum(0.0)
        self._pending_buy_frozen_cs = _CompSum(0.0)
        self._reserved_buyback_cs = _CompSum(0.0)
        self._underweight_recovery_cs = _CompSum(0.0)
        self._futures_im_cs = _CompSum(max(0.0, float(futures_initial_margin_rmb)))
        self._futures_variation_cs = _CompSum(max(0.0, float(futures_variation_cash_rmb)))
        self._cum_fees_cs = _CompSum(0.0)
        self._cum_stock_fees_cs = _CompSum(0.0)
        self._cum_dynamic_hedge_fees_cs = _CompSum(0.0)
        self.cum_dynamic_hedge_slippage_rmb = 0.0
        self._cum_gross_mtm_cs = _CompSum(0.0)
        self._cum_spot_gross_mtm_cs = _CompSum(0.0)
        self._cum_dynamic_hedge_gross_mtm_cs = _CompSum(0.0)

        # 持仓与行情
        self.t0_settled_shares: dict[str, int] = {}
        self.settled_live_shares: dict[str, int] = {}
        self.intraday_bought_shares: dict[str, int] = {}
        self.pending_sell_order_shares: dict[str, int] = {}
        self.reserved_buy_first_exit_shares: dict[str, int] = {}
        self.cum_sold_shares: dict[str, int] = {}
        self.base_underweight_shares: dict[str, int] = {}
        self.underweight_recovery_cash_by_code: dict[str, float] = {}
        # W4-P9 零股残余挂账跟踪（物理股份仍在 settled/intraday_bought 或待回补池，仅作独立归因与盯市）
        self.rebalance_pending_shares: dict[str, int] = {}
        self._rb_long_shares: dict[str, int] = {}
        self._rb_long_cost_basis_rmb: float = 0.0
        self._rb_short_shares: dict[str, int] = {}
        self._rb_short_proceeds_basis_rmb: float = 0.0
        self._rebalance_pending_mv_rmb: float = 0.0
        self.cum_rebalance_pending_mtm_pnl_rmb: float = 0.0
        self.odd_lot_residual_events: int = 0
        # AC5 边际容量钩子（逐股内部记录，对外摘要仅输出脱敏聚合标量）
        self.marginal_t0_capacity_bp_per_rmb: dict[str, float] = {}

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
        init_live_cs = _CompSum(0.0)
        for mv_v in mv_terms:
            init_live_cs.add(mv_v)
        self._settled_live_mv_cs = init_live_cs
        self._awaiting_ack_proceeds_mv_cs = _CompSum(0.0)
        self._intraday_bought_locked_mv_cs = _CompSum(0.0)
        self._base_underweight_mv_rmb = 0.0

        self.futures_positions: dict[str, FuturesOverlayPosition] = {
            p.instrument: FuturesOverlayPosition(p.instrument, float(p.units), float(p.mark_px), float(p.margin_rate))
            for p in initial_futures_positions
        }
        self._init_fut_total_cash = self.futures_initial_margin_rmb + self.futures_variation_cash_rmb
        self._cum_futures_mtm_cs = _CompSum(0.0)
        self.futures_mtm_pnl_by_instrument: dict[str, float] = {
            inst: 0.0 for inst in self.futures_positions
        }

        # 动态期指/宽基 ETF 对冲头寸（与被动底仓替代 futures_positions 物理隔离）
        self.dynamic_hedge_positions: dict[str, FuturesOverlayPosition] = {}
        self.dynamic_hedge_mtm_pnl_by_instrument: dict[str, float] = {}
        self._dynamic_hedge_ref_px: dict[str, float] = {}
        for inst, pos in self.futures_positions.items():
            self._dynamic_hedge_ref_px[inst] = float(pos.mark_px)
        if dynamic_hedge_initial_marks:
            for inst, px in dynamic_hedge_initial_marks.items():
                px_f = float(px)
                if math.isfinite(px_f) and px_f > 0.0:
                    self._dynamic_hedge_ref_px[str(inst)] = px_f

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
        self.peak_margin_borrowed_rmb = 0.0
        self.peak_overnight_margin_borrowed_rmb = 0.0
        self.overnight_margin_carry_events = 0
        self.margin_funded_buys_count = 0
        self.total_margin_drawn_rmb = 0.0
        self.total_margin_repaid_rmb = 0.0
        self.dynamic_hedge_trades_count = 0
        self.dynamic_hedge_notional_rmb = 0.0
        self.dynamic_hedge_deadband_skips = 0
        self.peak_unhedged_beta_notional_rmb = 0.0
        self.peak_post_hedge_residual_beta_notional_rmb = 0.0
        # W4-P17 中金所期指涨跌停不可强平顺延 T+1 遥测
        self.cffex_limit_lock_blocked_events = 0
        self.cffex_forced_carry_events = 0
        self.cffex_forced_carry_notional_rmb = 0.0
        self.cffex_forced_carry_deficit_rmb = 0.0
        self.peak_cffex_margin_deficit_rmb = 0.0
        self._last_futures_limit_states: dict[str, dict[str, Any]] = {}
        self.confirmed_wakeup_filled_entries = 0
        self.grid18_filled_entries = 0
        self.unilateral_signal_filled_entries = 0
        self.w4_inline_horizon_switches_count = 0
        self.w4_horizon_selection_counts: dict[str, int] = {}
        self.w4_inline_lambda_t_bp_per_min_max = 0.0
        self.w4_inline_bellman_stops = 0
        self.w4_multi_incumbent_replacements = 0
        self.w4_replacement_incumbents_evicted_total = 0
        self.w4_inline_bellman_eval_trace: list[dict[str, Any]] = []
        self._last_lambda_t_bp_per_min = 0.0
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

        self._side_realized_cs: dict[str, _CompSum] = {"buy_first": _CompSum(0.0), "sell_first": _CompSum(0.0)}
        self._side_fees_cs: dict[str, _CompSum] = {"buy_first": _CompSum(0.0), "sell_first": _CompSum(0.0)}
        self._side_f5_realized_cs: dict[str, _CompSum] = {"buy_first": _CompSum(0.0), "sell_first": _CompSum(0.0)}
        self._side_f5_fees_cs: dict[str, _CompSum] = {"buy_first": _CompSum(0.0), "sell_first": _CompSum(0.0)}

        # 初态守恒硬校验
        self._assert_invariants(self._last_ts_abs_ns)

    @property
    def margin_borrowed_principal_rmb(self) -> float:
        return self._margin_borrowed_cs.value

    @margin_borrowed_principal_rmb.setter
    def margin_borrowed_principal_rmb(self, value: float) -> None:
        self._margin_borrowed_cs.set(value)

    @property
    def cum_margin_interest_rmb(self) -> float:
        return self._cum_margin_interest_cs.value

    @cum_margin_interest_rmb.setter
    def cum_margin_interest_rmb(self, value: float) -> None:
        self._cum_margin_interest_cs.set(value)

    @property
    def pending_buy_frozen_cash_rmb(self) -> float:
        return self._pending_buy_frozen_cs.value

    @pending_buy_frozen_cash_rmb.setter
    def pending_buy_frozen_cash_rmb(self, value: float) -> None:
        self._pending_buy_frozen_cs.set(value)

    @property
    def reserved_buyback_cash_rmb(self) -> float:
        return self._reserved_buyback_cs.value

    @reserved_buyback_cash_rmb.setter
    def reserved_buyback_cash_rmb(self, value: float) -> None:
        self._reserved_buyback_cs.set(value)

    @property
    def underweight_recovery_cash_rmb(self) -> float:
        return self._underweight_recovery_cs.value

    @underweight_recovery_cash_rmb.setter
    def underweight_recovery_cash_rmb(self, value: float) -> None:
        self._underweight_recovery_cs.set(value)

    @property
    def futures_initial_margin_rmb(self) -> float:
        return self._futures_im_cs.value

    @futures_initial_margin_rmb.setter
    def futures_initial_margin_rmb(self, value: float) -> None:
        self._futures_im_cs.set(value)

    @property
    def futures_variation_cash_rmb(self) -> float:
        return self._futures_variation_cs.value

    @futures_variation_cash_rmb.setter
    def futures_variation_cash_rmb(self, value: float) -> None:
        self._futures_variation_cs.set(value)

    @property
    def _settled_live_mv_rmb(self) -> float:
        return self._settled_live_mv_cs.value

    @_settled_live_mv_rmb.setter
    def _settled_live_mv_rmb(self, value: float) -> None:
        self._settled_live_mv_cs.set(value)

    @property
    def _awaiting_ack_proceeds_mv_rmb(self) -> float:
        return self._awaiting_ack_proceeds_mv_cs.value

    @_awaiting_ack_proceeds_mv_rmb.setter
    def _awaiting_ack_proceeds_mv_rmb(self, value: float) -> None:
        self._awaiting_ack_proceeds_mv_cs.set(value)

    @property
    def _intraday_bought_locked_mv_rmb(self) -> float:
        return self._intraday_bought_locked_mv_cs.value

    @_intraday_bought_locked_mv_rmb.setter
    def _intraday_bought_locked_mv_rmb(self, value: float) -> None:
        self._intraday_bought_locked_mv_cs.set(value)

    @property
    def cum_fees_rmb(self) -> float:
        return self._cum_fees_cs.value

    @cum_fees_rmb.setter
    def cum_fees_rmb(self, value: float) -> None:
        self._cum_fees_cs.set(value)

    @property
    def cum_stock_fees_rmb(self) -> float:
        return self._cum_stock_fees_cs.value

    @cum_stock_fees_rmb.setter
    def cum_stock_fees_rmb(self, value: float) -> None:
        self._cum_stock_fees_cs.set(value)

    @property
    def cum_dynamic_hedge_fees_rmb(self) -> float:
        return self._cum_dynamic_hedge_fees_cs.value

    @cum_dynamic_hedge_fees_rmb.setter
    def cum_dynamic_hedge_fees_rmb(self, value: float) -> None:
        self._cum_dynamic_hedge_fees_cs.set(value)

    @property
    def cum_gross_mtm_pnl_rmb(self) -> float:
        return self._cum_gross_mtm_cs.value

    @cum_gross_mtm_pnl_rmb.setter
    def cum_gross_mtm_pnl_rmb(self, value: float) -> None:
        self._cum_gross_mtm_cs.set(value)

    @property
    def cum_spot_gross_mtm_pnl_rmb(self) -> float:
        return self._cum_spot_gross_mtm_cs.value

    @cum_spot_gross_mtm_pnl_rmb.setter
    def cum_spot_gross_mtm_pnl_rmb(self, value: float) -> None:
        self._cum_spot_gross_mtm_cs.set(value)

    @property
    def cum_futures_mtm_pnl_rmb(self) -> float:
        return self._cum_futures_mtm_cs.value

    @cum_futures_mtm_pnl_rmb.setter
    def cum_futures_mtm_pnl_rmb(self, value: float) -> None:
        self._cum_futures_mtm_cs.set(value)

    @property
    def cum_dynamic_hedge_gross_mtm_rmb(self) -> float:
        return self._cum_dynamic_hedge_gross_mtm_cs.value

    @cum_dynamic_hedge_gross_mtm_rmb.setter
    def cum_dynamic_hedge_gross_mtm_rmb(self, value: float) -> None:
        self._cum_dynamic_hedge_gross_mtm_cs.set(value)

    @property
    def settled_spot_mv_rmb(self) -> float:
        return self._settled_live_mv_cs.value + self._awaiting_ack_proceeds_mv_cs.value

    @property
    def intraday_bought_locked_mv_rmb(self) -> float:
        return self._intraday_bought_locked_mv_cs.value

    @property
    def base_underweight_mv_rmb(self) -> float:
        return self._base_underweight_mv_rmb

    @property
    def available_margin_credit_rmb(self) -> float:
        return max(0.0, self.intraday_margin_credit_rmb - self._margin_borrowed_cs.value)

    @property
    def available_buying_power_rmb(self) -> float:
        return self.free_cash_rmb + self.available_margin_credit_rmb

    @property
    def total_equity_net_rmb(self) -> float:
        return math.fsum((
            self.initial_equity_rmb,
            self._cum_gross_mtm_cs.hi,
            self._cum_gross_mtm_cs.lo,
            -self._cum_fees_cs.hi,
            -self._cum_fees_cs.lo,
            -self._cum_margin_interest_cs.hi,
            -self._cum_margin_interest_cs.lo,
        ))

    @property
    def free_cash_rmb(self) -> float:
        return self._free_cash_hi_rmb + self._free_cash_lo_rmb

    @free_cash_rmb.setter
    def free_cash_rmb(self, value: float) -> None:
        self._free_cash_hi_rmb = float(value)
        self._free_cash_lo_rmb = 0.0

    def _add_free_cash(self, delta: float) -> None:
        d = float(delta)
        if d == 0.0:
            return
        hi = self._free_cash_hi_rmb
        s = hi + d
        if abs(hi) >= abs(d):
            lo = self._free_cash_lo_rmb + ((hi - s) + d)
        else:
            lo = self._free_cash_lo_rmb + ((d - s) + hi)
        s2 = s + lo
        self._free_cash_lo_rmb = (s - s2) + lo
        self._free_cash_hi_rmb = s2

    def _debit_cash_or_margin(
        self,
        amount_rmb: float,
        *,
        allow_margin: bool = True,
        allow_uncapped_margin: bool = False,
    ) -> tuple[float, float]:
        """扣减现金：优先消耗 free_cash_rmb，不足部分按授权计入 margin_borrowed_principal_rmb。"""
        amt = float(amount_rmb)
        if amt <= 0.0:
            return 0.0, 0.0
        cash_part = min(amt, self.free_cash_rmb)
        rem = amt - cash_part
        if rem > _EPS_CASH:
            if not allow_margin:
                raise CashDeficitError(f"自由现金不足: need={amt:.6f}, free_cash={self.free_cash_rmb:.6f}")
            if not allow_uncapped_margin and self.available_margin_credit_rmb + _EPS_CASH < rem:
                raise CashDeficitError(
                    f"自由现金与两融信用额度不足: need={amt:.6f}, free_cash={self.free_cash_rmb:.6f}, "
                    f"avail_credit={self.available_margin_credit_rmb:.6f}"
                )
            if not allow_uncapped_margin and rem > self.available_margin_credit_rmb:
                rem = self.available_margin_credit_rmb
            self._add_free_cash(-cash_part)
            self._margin_borrowed_cs.add(rem)
            self.total_margin_drawn_rmb += rem
            if self._margin_borrowed_cs.value > self.peak_margin_borrowed_rmb:
                self.peak_margin_borrowed_rmb = self._margin_borrowed_cs.value
            return cash_part, rem
        self._add_free_cash(-cash_part)
        return cash_part, 0.0

    def _credit_cash_and_repay_margin(self, amount_rmb: float) -> tuple[float, float]:
        """资金回笼：优先归还日内两融借款本金，余量入 free_cash_rmb。"""
        amt = float(amount_rmb)
        if amt <= 0.0:
            return 0.0, 0.0
        repay = min(amt, self._margin_borrowed_cs.value)
        if repay > 0.0:
            self._margin_borrowed_cs.add(-repay)
            if self._margin_borrowed_cs.value < _EPS_CASH:
                self._margin_borrowed_cs.set(0.0)
            self._capitalized_interest_in_margin_rmb = min(
                self._capitalized_interest_in_margin_rmb, self._margin_borrowed_cs.value
            )
            self.total_margin_repaid_rmb += repay
        cash_part = amt - repay
        if cash_part > 0.0:
            self._add_free_cash(cash_part)
        return repay, cash_part

    def current_stock_t0_net_beta_notional_rmb(self) -> float:
        """当前未平仓股票 T0 腿的净 Beta 敞口（买先为正，卖先为负）。"""
        terms: list[float] = []
        for leg in self._open_legs.values():
            if leg.closed or leg.remaining_shares <= 0:
                continue
            mark = self.last_mark_px.get(leg.code, leg.entry_avg_px)
            sign = 1.0 if leg.side == "buy" else -1.0
            terms.append(sign * float(leg.remaining_shares) * float(mark) * float(leg.beta_h))
        for lot in self._awaiting_ack_sold_lots.values():
            if lot.leg_role == "sell_first_entry":
                pend = self._pending_sell_entry_orders.get(lot.order_id)
                beta_h = float(pend.beta_h) if pend is not None else 1.0
                mark = self.last_mark_px.get(lot.code, lot.fill_px)
                terms.append(-float(lot.filled_shares) * float(mark) * beta_h)
        return math.fsum(terms)

    def current_dynamic_hedge_notional_rmb(self) -> float:
        """当前日内动态对冲期指/宽基 ETF 头寸的带符号名义敞口。"""
        return math.fsum(
            float(pos.units) * float(pos.mark_px) for pos in self.dynamic_hedge_positions.values()
        )

    def _combined_futures_target_im(self) -> float:
        passive_im = math.fsum(
            abs(float(p.units)) * float(p.mark_px) * float(p.margin_rate)
            for p in self.futures_positions.values()
        )
        dyn_im = math.fsum(
            abs(float(p.units)) * float(p.mark_px) * float(p.margin_rate)
            for p in self.dynamic_hedge_positions.values()
        )
        return passive_im + dyn_im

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
            self._add_free_cash(-pull)
            self._reserved_buyback_cs.add(pull)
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
        lhs_terms = (
            self._free_cash_hi_rmb,
            self._free_cash_lo_rmb,
            -self._margin_borrowed_cs.hi,
            -self._margin_borrowed_cs.lo,
            self._pending_buy_frozen_cs.hi,
            self._pending_buy_frozen_cs.lo,
            self._reserved_buyback_cs.hi,
            self._reserved_buyback_cs.lo,
            self._underweight_recovery_cs.hi,
            self._underweight_recovery_cs.lo,
            self._settled_live_mv_cs.hi,
            self._settled_live_mv_cs.lo,
            self._awaiting_ack_proceeds_mv_cs.hi,
            self._awaiting_ack_proceeds_mv_cs.lo,
            self._intraday_bought_locked_mv_cs.hi,
            self._intraday_bought_locked_mv_cs.lo,
            self._futures_im_cs.hi,
            self._futures_im_cs.lo,
            self._futures_variation_cs.hi,
            self._futures_variation_cs.lo,
            self._cum_fees_cs.hi,
            self._cum_fees_cs.lo,
            self._cum_margin_interest_cs.hi,
            self._cum_margin_interest_cs.lo,
        )
        lhs = math.fsum(lhs_terms)
        rhs = math.fsum((
            self.initial_equity_rmb,
            self._cum_gross_mtm_cs.hi,
            self._cum_gross_mtm_cs.lo,
        ))
        err = abs(math.fsum((
            *lhs_terms,
            -self.initial_equity_rmb,
            -self._cum_gross_mtm_cs.hi,
            -self._cum_gross_mtm_cs.lo,
        )))
        return lhs, rhs, err

    def _resync_pending_buy_frozen_cash(self) -> None:
        exact_cs = _CompSum(0.0)
        for o in self._pending_buy_orders.values():
            rem = max(0.0, o.frozen_cash_rmb - o.consumed_cash_rmb)
            if rem > 0.0:
                exact_cs.add(rem)
        if abs(self._pending_buy_frozen_cs.value - exact_cs.value) < self.conservation_tol_rmb:
            self._pending_buy_frozen_cs.copy_from(exact_cs)

    def _resync_reserved_buyback_cash_if_empty(self) -> None:
        if (
            not self._pending_sell_entry_orders
            and not any(leg.side == "sell" and not leg.closed for leg in self._open_legs.values())
            and abs(self._reserved_buyback_cs.value) < self.conservation_tol_rmb
        ):
            self._reserved_buyback_cs.set(0.0)

    def _assert_invariants(self, ts_abs_ns: int) -> LedgerSnapshot:
        lhs, rhs, err = self._conservation_lhs_rhs()
        if not (math.isfinite(lhs) and math.isfinite(rhs) and err < self.conservation_tol_rmb):
            raise LedgerConservationError(
                f"十项权益守恒违约 @ts={ts_abs_ns}: LHS={lhs:.9f}, RHS={rhs:.9f}, |err|={err:.3e} >= {self.conservation_tol_rmb:.1e}"
            )
        if self.free_cash_rmb < -_EPS_CASH:
            raise CashDeficitError(f"自由现金为负 @ts={ts_abs_ns}: free_cash_rmb={self.free_cash_rmb:.9f}")
        if self.margin_borrowed_principal_rmb < -_EPS_CASH:
            raise CashDeficitError(f"两融借款本金为负: {self.margin_borrowed_principal_rmb:.9f}")
        if self.cum_margin_interest_rmb < -_EPS_CASH:
            raise CashDeficitError(f"累计两融利息为负: {self.cum_margin_interest_rmb:.9f}")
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
        if abs(self.margin_borrowed_principal_rmb) < _EPS_CASH and self.margin_borrowed_principal_rmb < 0.0:
            self.margin_borrowed_principal_rmb = 0.0
        for _bucket_attr in (
            "pending_buy_frozen_cash_rmb",
            "reserved_buyback_cash_rmb",
            "underweight_recovery_cash_rmb",
            "futures_variation_cash_rmb",
        ):
            _bval = float(getattr(self, _bucket_attr))
            if -_EPS_CASH < _bval < 0.0:
                setattr(self, _bucket_attr, 0.0)
                if self.free_cash_rmb >= -_bval:
                    self._add_free_cash(_bval)

        self.event_count += 1
        self._last_ts_abs_ns = max(self._last_ts_abs_ns, int(ts_abs_ns))
        if err > self.max_conservation_err_rmb:
            self.max_conservation_err_rmb = err
        if self.free_cash_rmb < self.min_free_cash_rmb:
            self.min_free_cash_rmb = self.free_cash_rmb
        if self.margin_borrowed_principal_rmb > self.peak_margin_borrowed_rmb:
            self.peak_margin_borrowed_rmb = self.margin_borrowed_principal_rmb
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
            margin_borrowed_principal_rmb=self.margin_borrowed_principal_rmb,
            cum_margin_interest_rmb=self.cum_margin_interest_rmb,
            dynamic_hedge_net_pnl_rmb=self.cum_dynamic_hedge_gross_mtm_rmb - self.cum_dynamic_hedge_fees_rmb,
            dynamic_hedge_fees_rmb=self.cum_dynamic_hedge_fees_rmb,
            futures_overlay_mtm_pnl_rmb=self.cum_futures_mtm_pnl_rmb,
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
            margin_borrowed_principal_rmb=self.margin_borrowed_principal_rmb,
            cum_margin_interest_rmb=self.cum_margin_interest_rmb,
            dynamic_hedge_net_pnl_rmb=self.cum_dynamic_hedge_gross_mtm_rmb - self.cum_dynamic_hedge_fees_rmb,
            dynamic_hedge_fees_rmb=self.cum_dynamic_hedge_fees_rmb,
            futures_overlay_mtm_pnl_rmb=self.cum_futures_mtm_pnl_rmb,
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
        mtm_sum = math.fsum((
            self.cum_spot_gross_mtm_pnl_rmb,
            self.cum_futures_mtm_pnl_rmb,
            self.cum_dynamic_hedge_gross_mtm_rmb,
        ))
        fee_sum = self.cum_stock_fees_rmb + self.cum_dynamic_hedge_fees_rmb
        diffs = (
            abs(exact_live - self._settled_live_mv_rmb),
            abs(exact_locked - self._intraday_bought_locked_mv_rmb),
            abs(exact_uw_mv - self._base_underweight_mv_rmb),
            abs(exact_await - self._awaiting_ack_proceeds_mv_rmb),
            abs(exact_pending_buy - self.pending_buy_frozen_cash_rmb),
            abs(exact_buyback - self.reserved_buyback_cash_rmb),
            abs(exact_uw_cash - self.underweight_recovery_cash_rmb),
            abs(exact_deficit - self.total_reserve_deficit_rmb),
            abs(mtm_sum - self.cum_gross_mtm_pnl_rmb),
            abs(fee_sum - self.cum_fees_rmb),
        )
        max_diff = max(diffs)
        if max_diff >= self.conservation_tol_rmb:
            raise LedgerConservationError(f"增量账簿与全量 fsum/分桶对账漂移: diffs={diffs}")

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
            | set(self.rebalance_pending_shares)
            | set(open_buy_by_code)
            | set(open_sell_by_code)
            | set(await_sell_entry_by_code)
            | set(await_buy_exit_by_code)
        )
        for c in all_codes:
            # 买先平仓在 fill 时已减 settled_live 与 open_buy_remaining，故二者同步下降，不影响 lhs
            # W4-P9：零股残余挂账 (+q 多头零股 / -q 空头零股) 从 open_buy/open_sell 迁移至 rebalance_pending_shares
            lhs_q = (
                self.settled_live_shares.get(c, 0)
                + self.intraday_bought_shares.get(c, 0)
                - open_buy_by_code.get(c, 0)
                + open_sell_by_code.get(c, 0)
                + await_sell_entry_by_code.get(c, 0)
                + self.base_underweight_shares.get(c, 0)
                - self.rebalance_pending_shares.get(c, 0)
            )
            rhs_q = self._initial_base_shares.get(c, 0)
            if lhs_q != rhs_q:
                raise LedgerConservationError(
                    f"精确整数股份守恒违约: lhs={lhs_q}, rhs={rhs_q}, "
                    f"live={self.settled_live_shares.get(c, 0)}, locked={self.intraday_bought_shares.get(c, 0)}, "
                    f"open_buy={open_buy_by_code.get(c, 0)}, open_sell={open_sell_by_code.get(c, 0)}, "
                    f"await_se={await_sell_entry_by_code.get(c, 0)}, uw={self.base_underweight_shares.get(c, 0)}, "
                    f"rb_pend={self.rebalance_pending_shares.get(c, 0)}"
                )

        # 106-bit 补偿重锚，保留 hi/lo 双字精度，杜绝 ~1e8 市值截断丢失 lo 字
        exact_live_cs = _CompSum(0.0)
        for c, q in self.settled_live_shares.items():
            if q != 0:
                exact_live_cs.add(float(q) * self.last_mark_px[c])
        exact_locked_cs = _CompSum(0.0)
        for c, q in self.intraday_bought_shares.items():
            if q != 0:
                exact_locked_cs.add(float(q) * self.last_mark_px[c])
        exact_await_cs = _CompSum(0.0)
        for lot in self._awaiting_ack_sold_lots.values():
            exact_await_cs.add(lot.gross_rmb)
        exact_pending_buy_cs = _CompSum(0.0)
        for o in self._pending_buy_orders.values():
            if not o.acked:
                exact_pending_buy_cs.add(o.frozen_cash_rmb)
                exact_pending_buy_cs.add(-o.consumed_cash_rmb)
        exact_buyback_cs = _CompSum(0.0)
        for leg in self._open_legs.values():
            if leg.side == "sell" and not leg.closed:
                exact_buyback_cs.add(leg.reserved_cash_rmb)
        for o in self._pending_sell_entry_orders.values():
            if not o.acked:
                exact_buyback_cs.add(o.topup_at_send_rmb)
        exact_uw_cash_cs = _CompSum(0.0)
        for v_uw in self.underweight_recovery_cash_by_code.values():
            exact_uw_cash_cs.add(v_uw)
        self._settled_live_mv_cs.copy_from(exact_live_cs)
        self._intraday_bought_locked_mv_cs.copy_from(exact_locked_cs)
        self._base_underweight_mv_rmb = exact_uw_mv
        self._awaiting_ack_proceeds_mv_cs.copy_from(exact_await_cs)
        self._pending_buy_frozen_cs.copy_from(exact_pending_buy_cs)
        self._reserved_buyback_cs.copy_from(exact_buyback_cs)
        self._underweight_recovery_cs.copy_from(exact_uw_cash_cs)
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
            if live_q:
                new_l = float(live_q) * float(new_px)
                old_l = float(live_q) * old_px
                self._settled_live_mv_cs.add(new_l)
                self._settled_live_mv_cs.add(-old_l)
                self._cum_spot_gross_mtm_cs.add(new_l)
                self._cum_spot_gross_mtm_cs.add(-old_l)
                self._cum_gross_mtm_cs.add(new_l)
                self._cum_gross_mtm_cs.add(-old_l)
            if lock_q:
                new_k = float(lock_q) * float(new_px)
                old_k = float(lock_q) * old_px
                self._intraday_bought_locked_mv_cs.add(new_k)
                self._intraday_bought_locked_mv_cs.add(-old_k)
                self._cum_spot_gross_mtm_cs.add(new_k)
                self._cum_spot_gross_mtm_cs.add(-old_k)
                self._cum_gross_mtm_cs.add(new_k)
                self._cum_gross_mtm_cs.add(-old_k)
            if uw_q > 0:
                d_uw = float(uw_q) * delta_px
                self._base_underweight_mv_rmb += d_uw
                self.cum_underweight_mtm_pnl_rmb -= d_uw
            rb_q = self.rebalance_pending_shares.get(c, 0)
            if rb_q != 0:
                d_rb = float(rb_q) * delta_px
                self._rebalance_pending_mv_rmb += d_rb
                self.cum_rebalance_pending_mtm_pnl_rmb += d_rb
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
        """被动替代期指逐日/盘中盯市，扣划变动保证金并按合并保证金重锚初始保证金，必要时追保。"""
        total_delta_mtm = 0.0
        for inst, px in new_marks.items():
            px_f = float(px)
            if math.isfinite(px_f) and px_f > 0.0:
                self._dynamic_hedge_ref_px[str(inst)] = px_f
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

        self._cum_futures_mtm_cs.add(total_delta_mtm)
        self._cum_gross_mtm_cs.add(total_delta_mtm)
        self._futures_variation_cs.add(total_delta_mtm)

        im_delta = 0.0
        if reanchor_initial_margin and (self.futures_positions or self.dynamic_hedge_positions):
            target_im = self._combined_futures_target_im()
            im_delta = target_im - self._futures_im_cs.value
            self._futures_im_cs.add(im_delta)
            self._futures_variation_cs.add(-im_delta)

        margin_call_rmb = 0.0
        if self._futures_variation_cs.value < 0.0:
            need = -self._futures_variation_cs.value
            allow_m = self.intraday_margin_credit_rmb > 0.0
            avail_tot = self.free_cash_rmb + (self.available_margin_credit_rmb if allow_m else 0.0)
            if avail_tot + _EPS_CASH < need:
                if not allow_partial_margin_call_shortfall:
                    raise CashDeficitError(
                        f"期指追保不足: need={need:.2f}, free_cash={self.free_cash_rmb:.2f}"
                    )
                raise CashDeficitError(f"期指追保仍存在缺口 shortfall={need - avail_tot:.2f}")
            cash_pulled, margin_pulled = self._debit_cash_or_margin(need, allow_margin=allow_m)
            margin_call_rmb = cash_pulled + margin_pulled
            self._futures_variation_cs.add(margin_call_rmb)
            self.total_margin_calls_rmb += margin_call_rmb
            self.margin_call_events += 1

        self._assert_invariants(ts_abs_ns)
        return {
            "delta_mtm_rmb": total_delta_mtm,
            "im_delta_rmb": im_delta,
            "margin_call_rmb": margin_call_rmb,
        }

    @staticmethod
    def _copy_futures_limit_states(
        limit_states: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        """复制期指涨跌停状态，保留 bool 封板标记与可选盘中首次封板纳秒时刻 first_limit_*_ns。"""
        out: dict[str, dict[str, Any]] = {}
        for k, v in limit_states.items():
            entry: dict[str, Any] = {
                "limit_up_locked": bool(v.get("limit_up_locked", False)),
                "limit_down_locked": bool(v.get("limit_down_locked", False)),
            }
            for tk in ("first_limit_up_ns", "first_limit_down_ns"):
                if tk in v:
                    tv = v[tk]
                    entry[tk] = None if tv is None else int(tv)
            out[str(k)] = entry
        return out

    @staticmethod
    def _is_futures_trade_blocked(
        inst: str,
        delta_units: float,
        limit_states: Mapping[str, Mapping[str, Any]] | None,
        *,
        now_clock_ns: int | None = None,
    ) -> bool:
        """W4-P17：判定中金所期指合约是否因涨跌停封板禁止向目标方向成交（盘中严格按首次封板时刻因果判断）。"""
        if not limit_states or delta_units == 0.0:
            return False
        st = limit_states.get(inst)
        if not st:
            return False
        eod_close_ns = 54_000_000_000_000  # 15:00:00
        if delta_units < 0.0 and bool(st.get("limit_down_locked", False)):
            first_dn = st.get("first_limit_down_ns")
            if now_clock_ns is not None and int(now_clock_ns) < eod_close_ns and first_dn is not None:
                return int(now_clock_ns) >= int(first_dn)
            return True
        if delta_units > 0.0 and bool(st.get("limit_up_locked", False)):
            first_up = st.get("first_limit_up_ns")
            if now_clock_ns is not None and int(now_clock_ns) < eod_close_ns and first_up is not None:
                return int(now_clock_ns) >= int(first_up)
            return True
        return False

    def route_odd_lot_residual_to_rebalance_pending(
        self,
        leg_id: str,
        residual_shares: int,
        ts_abs_ns: int,
    ) -> int:
        """W4-P9：将部分成交后 LegalClose 无法平掉的零股残余转入 rebalance_pending_shares 独立盯市。

        买先剩余 r 股仍物理位于 intraday_bought/settled_live（记为 +r）；
        卖先剩余 r 股未买回空头记为 -r，其买回准备金保持冻结于同票欠配回补池，保证十项守恒与精确股份守恒零误差。
        """
        r = int(residual_shares)
        if r <= 0:
            return 0
        leg = self._open_legs[leg_id]
        if leg.closed or r > leg.remaining_shares:
            raise ValueError(f"零股残余转移参数非法: closed={leg.closed}, r={r}, rem={leg.remaining_shares}")
        c = leg.code
        mark_px = float(self.last_mark_px.get(c, leg.entry_avg_px))
        if leg.side == "buy":
            rel_res = min(r, leg.reserved_exit_shares)
            if rel_res > 0:
                leg.reserved_exit_shares -= rel_res
                self.reserved_buy_first_exit_shares[c] = max(0, self.reserved_buy_first_exit_shares.get(c, 0) - rel_res)
                if self.reserved_buy_first_exit_shares.get(c, 0) == 0:
                    self.reserved_buy_first_exit_shares.pop(c, None)
            leg.remaining_shares -= r
            self.rebalance_pending_shares[c] = self.rebalance_pending_shares.get(c, 0) + r
            self._rb_long_shares[c] = self._rb_long_shares.get(c, 0) + r
            self._rb_long_cost_basis_rmb += float(r) * float(leg.entry_avg_px)
            self._rebalance_pending_mv_rmb += float(r) * mark_px
            if leg.remaining_shares == 0:
                leg.closed = True
                leg.f5_locked = False
                self._active_locks.discard((c, "buy"))
        else:
            # 卖先空头零股残余：按比例将对应准备金留存 underweight_recovery_cash_rmb 防重复花费
            rem_before = leg.remaining_shares
            hold_res = leg.reserved_cash_rmb * (float(r) / float(rem_before)) if rem_before > 0 else 0.0
            hold_res = min(leg.reserved_cash_rmb, max(0.0, hold_res))
            leg.reserved_cash_rmb -= hold_res
            self._reserved_buyback_cs.add(-hold_res)
            if hold_res > 0.0:
                self.underweight_recovery_cash_by_code[c] = self.underweight_recovery_cash_by_code.get(c, 0.0) + hold_res
                self._underweight_recovery_cs.add(hold_res)
            leg.remaining_shares -= r
            self.rebalance_pending_shares[c] = self.rebalance_pending_shares.get(c, 0) - r
            self._rb_short_shares[c] = self._rb_short_shares.get(c, 0) + r
            self._rb_short_proceeds_basis_rmb += float(r) * float(leg.entry_avg_px)
            self._rebalance_pending_mv_rmb -= float(r) * mark_px
            if leg.remaining_shares == 0:
                leg.reserve_deficit_rmb = 0.0
                self._recompute_total_reserve_deficit()
                leg.closed = True
                leg.f5_locked = False
                rem_res = max(0.0, leg.reserved_cash_rmb)
                if rem_res > 0.0:
                    self._reserved_buyback_cs.add(-rem_res)
                    leg.reserved_cash_rmb = 0.0
                    self._credit_cash_and_repay_margin(rem_res)
                self._active_locks.discard((c, "sell"))
        if self.rebalance_pending_shares.get(c, 0) == 0:
            self.rebalance_pending_shares.pop(c, None)
        self.odd_lot_residual_events += 1
        self._assert_invariants(int(ts_abs_ns))
        return r

    def mark_dynamic_hedge_futures(
        self,
        new_marks: Mapping[str, float],
        ts_abs_ns: int,
        *,
        reanchor_initial_margin: bool = True,
        futures_limit_states: Mapping[str, Mapping[str, Any]] | None = None,
        now_clock_ns: int | None = None,
    ) -> dict[str, float]:
        """日内动态对冲期指/宽基 ETF 单独盯市（落实 W4-P17 涨跌停不可强平顺延 T+1 护栏）。"""
        if futures_limit_states is not None:
            self._last_futures_limit_states = self._copy_futures_limit_states(futures_limit_states)
        eff_limits = futures_limit_states if futures_limit_states is not None else self._last_futures_limit_states
        eff_clock = now_clock_ns
        if eff_clock is None and ts_abs_ns is not None:
            rem = int(ts_abs_ns) % 86_400_000_000_000
            if rem > 0:
                eff_clock = rem

        for inst, px in new_marks.items():
            px_f = float(px)
            if math.isfinite(px_f) and px_f > 0.0:
                self._dynamic_hedge_ref_px[str(inst)] = px_f
        total_delta_mtm = 0.0
        for inst, pos in self.dynamic_hedge_positions.items():
            if inst not in new_marks:
                continue
            new_px = float(new_marks[inst])
            if not (math.isfinite(new_px) and new_px > 0.0):
                raise ValueError(f"无效动态对冲价格: {new_px}")
            delta = float(pos.units) * (new_px - float(pos.mark_px))
            pos.mark_px = new_px
            total_delta_mtm += delta
            self.dynamic_hedge_mtm_pnl_by_instrument[inst] = (
                self.dynamic_hedge_mtm_pnl_by_instrument.get(inst, 0.0) + delta
            )

        self._cum_dynamic_hedge_gross_mtm_cs.add(total_delta_mtm)
        self._cum_gross_mtm_cs.add(total_delta_mtm)
        self._futures_variation_cs.add(total_delta_mtm)

        im_delta = 0.0
        if reanchor_initial_margin and (self.futures_positions or self.dynamic_hedge_positions):
            target_im = self._combined_futures_target_im()
            im_delta = target_im - self._futures_im_cs.value
            self._futures_im_cs.add(im_delta)
            self._futures_variation_cs.add(-im_delta)

        margin_call_rmb = 0.0
        any_locked_skip = False
        locked_carry_notional_now = 0.0
        if self._futures_variation_cs.value < 0.0:
            need = -self._futures_variation_cs.value
            allow_m = self.intraday_margin_credit_rmb > 0.0
            if not allow_m and need > self.free_cash_rmb + _EPS_CASH:
                # 自由现金不足追保时先划拨可用现金，再按 CFFEX 强平规则等比压降未封板动态对冲头寸释放 IM
                if self.free_cash_rmb > _EPS_CASH:
                    cash_pulled, margin_pulled = self._debit_cash_or_margin(
                        self.free_cash_rmb, allow_margin=False
                    )
                    pulled = cash_pulled + margin_pulled
                    self._futures_variation_cs.add(pulled)
                    margin_call_rmb += pulled
                    self.total_margin_calls_rmb += pulled
                    self.margin_call_events += 1
                slip_rate = self.dynamic_hedge_slippage_bp * 1e-4
                fee_rate = self.dynamic_hedge_fee_rate
                for attempt in range(2):
                    if self.futures_variation_cash_rmb >= -_EPS_CASH or not self.dynamic_hedge_positions:
                        break
                    shortfall = -self.futures_variation_cash_rmb
                    unlocked_insts = [
                        inst for inst, pos in self.dynamic_hedge_positions.items()
                        if not self._is_futures_trade_blocked(inst, -float(pos.units), eff_limits, now_clock_ns=eff_clock)
                    ]
                    locked_insts = [
                        inst for inst in self.dynamic_hedge_positions.keys()
                        if inst not in unlocked_insts
                    ]
                    if locked_insts:
                        any_locked_skip = True
                        self.cffex_limit_lock_blocked_events += len(locked_insts)
                    dyn_im_unlocked = math.fsum(
                        abs(float(self.dynamic_hedge_positions[inst].units))
                        * float(self.dynamic_hedge_positions[inst].mark_px)
                        * float(self.dynamic_hedge_positions[inst].margin_rate)
                        for inst in unlocked_insts
                    )
                    if dyn_im_unlocked <= 0.0:
                        break
                    liq_frac = 1.0 if attempt == 1 else min(1.0, (shortfall * 1.05) / max(dyn_im_unlocked * 0.95, 1e-6))
                    for inst in unlocked_insts:
                        pos = self.dynamic_hedge_positions[inst]
                        cur_units = float(pos.units)
                        ref_px = float(pos.mark_px)
                        delta_units = -cur_units * liq_frac
                        sign_d = 1.0 if delta_units > 0.0 else -1.0
                        exec_px = ref_px * (1.0 + sign_d * slip_rate)
                        slip_pnl = delta_units * (ref_px - exec_px)  # 恒 <= 0
                        trade_notional = abs(delta_units) * exec_px
                        fee = trade_notional * fee_rate
                        new_units = cur_units + delta_units
                        if abs(new_units) * ref_px < 1e-6 or liq_frac >= 1.0 - 1e-12:
                            self.dynamic_hedge_positions.pop(inst, None)
                        else:
                            pos.units = new_units
                        self._cum_dynamic_hedge_gross_mtm_cs.add(slip_pnl)
                        self._cum_gross_mtm_cs.add(slip_pnl)
                        self.cum_dynamic_hedge_slippage_rmb += -slip_pnl
                        self._cum_dynamic_hedge_fees_cs.add(fee)
                        self._cum_fees_cs.add(fee)
                        self._futures_variation_cs.add(slip_pnl)
                        self._futures_variation_cs.add(-fee)
                        self.dynamic_hedge_mtm_pnl_by_instrument[inst] = (
                            self.dynamic_hedge_mtm_pnl_by_instrument.get(inst, 0.0) + slip_pnl
                        )
                        self.dynamic_hedge_trades_count += 1
                        self.dynamic_hedge_notional_rmb += trade_notional
                    new_target_im = self._combined_futures_target_im()
                    rel_im_delta = new_target_im - self._futures_im_cs.value
                    self._futures_im_cs.add(rel_im_delta)
                    self._futures_variation_cs.add(-rel_im_delta)
                    im_delta += rel_im_delta
            if self._futures_variation_cs.value < -_EPS_CASH:
                need = -self._futures_variation_cs.value
                if any_locked_skip:
                    # W4-P17：因封板无法平仓造成的强制顺延保证金缺口，记入隔夜融资并全额计提利息，禁虚构成交
                    locked_carry_notional_now = math.fsum(
                        abs(float(pos.units)) * float(pos.mark_px)
                        for inst, pos in self.dynamic_hedge_positions.items()
                        if self._is_futures_trade_blocked(inst, -float(pos.units), eff_limits, now_clock_ns=eff_clock)
                    )
                    self.cffex_forced_carry_events += 1
                    self.cffex_forced_carry_notional_rmb += locked_carry_notional_now
                    self.cffex_forced_carry_deficit_rmb = need
                    if need > self.peak_cffex_margin_deficit_rmb:
                        self.peak_cffex_margin_deficit_rmb = need
                    cash_pulled, margin_pulled = self._debit_cash_or_margin(
                        need, allow_margin=True, allow_uncapped_margin=True
                    )
                else:
                    cash_pulled, margin_pulled = self._debit_cash_or_margin(need, allow_margin=allow_m)
                pulled = cash_pulled + margin_pulled
                self._futures_variation_cs.add(pulled)
                margin_call_rmb += pulled
                self.total_margin_calls_rmb += pulled
                self.margin_call_events += 1

        self._assert_invariants(ts_abs_ns)
        return {
            "delta_mtm_rmb": total_delta_mtm,
            "im_delta_rmb": im_delta,
            "margin_call_rmb": margin_call_rmb,
            "forced_carry_due_to_limit_lock": bool(any_locked_skip and locked_carry_notional_now > 0.0),
            "forced_carry_notional_rmb": locked_carry_notional_now,
            "forced_carry_deficit_rmb": (self.cffex_forced_carry_deficit_rmb if any_locked_skip else 0.0),
        }

    def rebalance_dynamic_hedge(
        self,
        ts_abs_ns: int,
        *,
        futures_marks: Mapping[str, float] | None = None,
        futures_limit_states: Mapping[str, Mapping[str, Any]] | None = None,
        now_clock_ns: int | None = None,
    ) -> dict[str, Any]:
        """按当前未平仓股票 T0 腿残余净 Beta 实时调仓动态期指/ETF 对冲头寸，扣真实手续费与滑点。"""
        if not self.allow_intraday_futures_hedge or not self.dynamic_hedge_instruments:
            return {"traded": False, "delta_notional_rmb": 0.0, "fees_rmb": 0.0, "slippage_rmb": 0.0}

        if futures_limit_states is not None:
            self._last_futures_limit_states = self._copy_futures_limit_states(futures_limit_states)
        eff_limits = futures_limit_states if futures_limit_states is not None else self._last_futures_limit_states
        eff_clock = now_clock_ns
        if eff_clock is None and ts_abs_ns is not None:
            rem = int(ts_abs_ns) % 86_400_000_000_000
            if rem > 0:
                eff_clock = rem

        if futures_marks:
            self.mark_dynamic_hedge_futures(
                futures_marks,
                ts_abs_ns,
                reanchor_initial_margin=True,
                futures_limit_states=eff_limits,
                now_clock_ns=eff_clock,
            )

        net_beta_notional = self.current_stock_t0_net_beta_notional_rmb()
        if abs(net_beta_notional) > self.peak_unhedged_beta_notional_rmb:
            self.peak_unhedged_beta_notional_rmb = abs(net_beta_notional)

        target_total = 0.0 if abs(net_beta_notional) < 1e-6 else -net_beta_notional
        # ARCH4 最小净敞口死区：仅在仍有非零目标敞口且变化小于死区时跳过调仓，降低无效换手摩擦
        if (
            self.dynamic_hedge_min_deadband_rmb > 0.0
            and target_total != 0.0
            and abs(target_total - self.current_dynamic_hedge_notional_rmb()) < self.dynamic_hedge_min_deadband_rmb
        ):
            self.dynamic_hedge_deadband_skips += 1
            return {
                "traded": False,
                "deadband_skipped": True,
                "trades_count": 0,
                "delta_notional_rmb": 0.0,
                "fees_rmb": 0.0,
                "slippage_rmb": 0.0,
                "residual_beta_notional_rmb": abs(net_beta_notional + self.current_dynamic_hedge_notional_rmb()),
            }
        slip_rate = self.dynamic_hedge_slippage_bp * 1e-4
        fee_rate = self.dynamic_hedge_fee_rate
        margin_rate = self.dynamic_hedge_margin_rate
        allow_m = self.intraday_margin_credit_rmb > 0.0

        tot_delta_notional = 0.0
        tot_fees = 0.0
        tot_slip = 0.0
        trades_now = 0
        pending_im_delta = self._combined_futures_target_im() - self.futures_initial_margin_rmb

        def _live_avail_budget() -> float:
            return (
                self.futures_variation_cash_rmb
                - pending_im_delta
                + self.free_cash_rmb
                + (self.available_margin_credit_rmb if allow_m else 0.0)
            )

        def _apply_dyn_trade(
            inst: str,
            ref_px: float,
            pos: FuturesOverlayPosition | None,
            cur_units: float,
            delta_units: float,
        ) -> None:
            nonlocal pending_im_delta, tot_delta_notional, tot_fees, tot_slip, trades_now
            sign_d = 1.0 if delta_units > 0.0 else -1.0
            exec_px = ref_px * (1.0 + sign_d * slip_rate)
            slip_pnl = delta_units * (ref_px - exec_px)  # 恒 <= 0
            trade_notional = abs(delta_units) * exec_px
            fee = trade_notional * fee_rate
            old_im_inst = (
                abs(cur_units) * float(pos.mark_px) * float(pos.margin_rate) if pos is not None else 0.0
            )
            new_units = cur_units + delta_units
            if abs(new_units) * ref_px < 1e-6:
                self.dynamic_hedge_positions.pop(inst, None)
                new_im_inst = 0.0
            elif pos is None:
                self.dynamic_hedge_positions[inst] = FuturesOverlayPosition(
                    instrument=inst, units=new_units, mark_px=ref_px, margin_rate=margin_rate
                )
                new_im_inst = abs(new_units) * ref_px * margin_rate
            else:
                pos.units = new_units
                pos.mark_px = ref_px
                new_im_inst = abs(new_units) * ref_px * float(pos.margin_rate)

            pending_im_delta += new_im_inst - old_im_inst
            self._cum_dynamic_hedge_gross_mtm_cs.add(slip_pnl)
            self._cum_gross_mtm_cs.add(slip_pnl)
            self.cum_dynamic_hedge_slippage_rmb += -slip_pnl
            self._cum_dynamic_hedge_fees_cs.add(fee)
            self._cum_fees_cs.add(fee)
            self._futures_variation_cs.add(slip_pnl)
            self._futures_variation_cs.add(-fee)
            self.dynamic_hedge_mtm_pnl_by_instrument[inst] = (
                self.dynamic_hedge_mtm_pnl_by_instrument.get(inst, 0.0) + slip_pnl
            )
            self.dynamic_hedge_trades_count += 1
            self.dynamic_hedge_notional_rmb += trade_notional
            tot_delta_notional += trade_notional
            tot_fees += fee
            tot_slip += -slip_pnl
            trades_now += 1

        candidates_red: list[tuple[str, float, FuturesOverlayPosition | None, float, float, float, float]] = []
        candidates_exp: list[tuple[str, float, FuturesOverlayPosition | None, float, float, float, float]] = []
        for inst, weight in self.dynamic_hedge_instruments:
            ref_px = self._dynamic_hedge_ref_px.get(inst)
            if ref_px is None and inst in self.futures_positions:
                ref_px = float(self.futures_positions[inst].mark_px)
            if ref_px is None and inst in self.dynamic_hedge_positions:
                ref_px = float(self.dynamic_hedge_positions[inst].mark_px)
            if ref_px is None or not (math.isfinite(ref_px) and ref_px > 0.0):
                continue

            pos = self.dynamic_hedge_positions.get(inst)
            cur_units = float(pos.units) if pos is not None else 0.0
            target_units = (target_total * float(weight)) / ref_px
            raw_delta = target_units - cur_units
            if abs(raw_delta) * ref_px < 1.0:
                continue
            if self._is_futures_trade_blocked(inst, raw_delta, eff_limits, now_clock_ns=eff_clock):
                self.cffex_limit_lock_blocked_events += 1
                continue

            cur_abs = abs(cur_units)
            new_abs = abs(cur_units + raw_delta)
            item = (inst, ref_px, pos, cur_units, raw_delta, cur_abs, new_abs)
            if new_abs <= cur_abs:
                candidates_red.append(item)
            else:
                candidates_exp.append(item)

        # Pass 1: 先执行减仓释放保证金，实时扣减 pending_im_delta，杜绝跨品种重复花用同一份自由现金
        for inst, ref_px, pos, cur_units, raw_delta, cur_abs, new_abs in candidates_red:
            old_im_inst = (
                cur_abs * float(pos.mark_px) * float(pos.margin_rate) if pos is not None else 0.0
            )
            eff_mr = float(pos.margin_rate) if pos is not None else margin_rate
            im_release = max(0.0, old_im_inst - new_abs * ref_px * eff_mr)
            est_fric = abs(raw_delta) * ref_px * (slip_rate + fee_rate * (1.0 + slip_rate))
            avail_budget = _live_avail_budget()
            delta_units = raw_delta
            if est_fric > avail_budget + im_release:
                if cur_units != 0.0 and cur_units * (cur_units + raw_delta) < 0.0:
                    delta_units = -cur_units
                    if abs(delta_units) * ref_px < 1.0:
                        continue
                else:
                    continue
            _apply_dyn_trade(inst, ref_px, pos, cur_units, delta_units)

        # Pass 2: 扩仓按全部扩仓品种联合需要与当前实时可用预算统一等比限幅，逐笔更新 pending_im_delta
        if candidates_exp:
            avail_budget = _live_avail_budget()
            fric_per_unit = slip_rate + fee_rate * (1.0 + slip_rate)
            total_exp_need = 0.0
            exp_needs: list[float] = []
            for _inst, ref_px, pos, _cur_units, raw_delta, cur_abs, new_abs in candidates_exp:
                old_im_inst = (
                    cur_abs * float(pos.mark_px) * float(pos.margin_rate) if pos is not None else 0.0
                )
                eff_mr = float(pos.margin_rate) if pos is not None else margin_rate
                extra_im = max(0.0, new_abs * ref_px * eff_mr - old_im_inst)
                est_fric = abs(raw_delta) * ref_px * fric_per_unit
                need_i = extra_im + est_fric
                exp_needs.append(need_i)
                total_exp_need += need_i

            if total_exp_need > avail_budget and total_exp_need > 0.0:
                if avail_budget <= 1.0:
                    global_scale = 0.0
                else:
                    global_scale = max(0.0, (avail_budget * 0.99) / total_exp_need)
            else:
                global_scale = 1.0

            if global_scale > 0.0:
                for (inst, ref_px, pos, cur_units, raw_delta, cur_abs, _new_abs), _need_i in zip(
                    candidates_exp, exp_needs
                ):
                    delta_units = raw_delta * global_scale
                    if abs(delta_units) * ref_px < 1.0:
                        continue
                    live_avail = _live_avail_budget()
                    old_im_inst = (
                        cur_abs * float(pos.mark_px) * float(pos.margin_rate) if pos is not None else 0.0
                    )
                    eff_mr = float(pos.margin_rate) if pos is not None else margin_rate
                    new_abs_d = abs(cur_units + delta_units)
                    extra_im_d = max(0.0, new_abs_d * ref_px * eff_mr - old_im_inst)
                    est_fric_d = abs(delta_units) * ref_px * fric_per_unit
                    need_d = extra_im_d + est_fric_d
                    cap_d = max(0.0, live_avail * 0.999)
                    if need_d > cap_d and need_d > 0.0:
                        if cap_d <= 1.0:
                            continue
                        delta_units *= cap_d / need_d
                        if abs(delta_units) * ref_px < 1.0:
                            continue
                    _apply_dyn_trade(inst, ref_px, pos, cur_units, delta_units)

        target_im = self._combined_futures_target_im()
        im_delta = target_im - self._futures_im_cs.value
        self._futures_im_cs.add(im_delta)
        self._futures_variation_cs.add(-im_delta)

        if self._futures_variation_cs.value < 0.0:
            need = -self._futures_variation_cs.value
            cash_pulled, margin_pulled = self._debit_cash_or_margin(
                need, allow_margin=allow_m, allow_uncapped_margin=allow_m
            )
            pulled = cash_pulled + margin_pulled
            self._futures_variation_cs.add(pulled)
            self.total_margin_calls_rmb += pulled
            self.margin_call_events += 1

        # 无被动期指且无动态持仓时将剩余变动保证金归还现金/偿还融资
        if not self.futures_positions and not self.dynamic_hedge_positions and self._futures_im_cs.value <= _EPS_CASH:
            if self._futures_im_cs.value != 0.0:
                self._futures_variation_cs.add(self._futures_im_cs.hi)
                self._futures_variation_cs.add(self._futures_im_cs.lo)
                self._futures_im_cs.set(0.0)
            if self._futures_variation_cs.value > 0.0:
                var_rel = self._futures_variation_cs.value
                self._futures_variation_cs.set(0.0)
                self._credit_cash_and_repay_margin(var_rel)

        residual = abs(self.current_stock_t0_net_beta_notional_rmb() + self.current_dynamic_hedge_notional_rmb())
        if residual > self.peak_post_hedge_residual_beta_notional_rmb:
            self.peak_post_hedge_residual_beta_notional_rmb = residual

        self._assert_invariants(ts_abs_ns)
        return {
            "traded": trades_now > 0,
            "trades_count": trades_now,
            "delta_notional_rmb": tot_delta_notional,
            "fees_rmb": tot_fees,
            "slippage_rmb": tot_slip,
            "residual_beta_notional_rmb": residual,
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
        beta_h: float = 1.0,
        regime_source: str = "grid18",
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
        allow_m = self.intraday_margin_credit_rmb > 0.0
        avail_bp = self.free_cash_rmb + (self.available_margin_credit_rmb if allow_m else 0.0)
        if avail_bp + _EPS_CASH < frozen:
            reason = "insufficient_free_cash_and_margin_credit" if allow_m else "insufficient_free_cash"
            self._inc_reject(reason)
            return False, reason
        frozen = min(frozen, avail_bp) if frozen > avail_bp else frozen

        # 判定本笔是否依赖前期回报释放后的接力现金（低于初始自由现金或发生在首次回款释放之后）
        funded_by_relay = (
            self._last_relay_release_ack_ns >= 0
            and int(t_decision_ns) >= self._last_relay_release_ack_ns
            and self.relay_cash_inflows_rmb > 0.0
        )

        _cash_part, margin_part = self._debit_cash_or_margin(frozen, allow_margin=allow_m)
        self._pending_buy_frozen_cs.add(frozen)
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
            margin_drawn_rmb=margin_part,
            beta_h=float(beta_h),
            regime_source=str(regime_source),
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
            self._pending_buy_frozen_cs.add(-total_outlay)
            self._resync_pending_buy_frozen_cash()
            self._cum_fees_cs.add(float(ev.fee_rmb))
            self._cum_stock_fees_cs.add(float(ev.fee_rmb))

            c = order.code
            old_px = self.last_mark_px.get(c, float(ev.fill_px))
            self.last_mark_px.setdefault(c, old_px)
            self.intraday_bought_shares[c] = self.intraday_bought_shares.get(c, 0) + q_fill
            old_mv_bf = float(q_fill) * old_px
            self._intraday_bought_locked_mv_cs.add(old_mv_bf)
            self._cum_spot_gross_mtm_cs.add(old_mv_bf)
            self._cum_spot_gross_mtm_cs.add(-gross)
            self._cum_gross_mtm_cs.add(old_mv_bf)
            self._cum_gross_mtm_cs.add(-gross)
            # 修正因 total_outlay clamp 造成的极微差（保证 LHS_delta == RHS_delta）
            adj = (gross + float(ev.fee_rmb)) - total_outlay
            if adj != 0.0:
                self._cum_spot_gross_mtm_cs.add(adj)
                self._cum_gross_mtm_cs.add(adj)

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
                beta_h=order.beta_h,
                regime_source=order.regime_source,
            )
            self.filled_entries += 1
            self.total_notional_rmb += gross
            if order.funded_by_relay_cash:
                self.relay_funded_buys_count += 1
            if order.margin_drawn_rmb > 0.0:
                self.margin_funded_buys_count += 1
            if order.regime_source == "confirmed_wakeup":
                self.confirmed_wakeup_filled_entries += 1
            else:
                self.grid18_filled_entries += 1
            st_bf = self._side_stats["buy_first"]
            st_bf["filled_entries"] += 1
            st_bf["entry_notional_rmb"] += gross
            self._side_fees_cs["buy_first"].add(float(ev.fee_rmb))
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
        self._pending_buy_frozen_cs.add(-refund)
        self._resync_pending_buy_frozen_cash()
        self._credit_cash_and_repay_margin(refund)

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
            leg.f5_settle_date = None if ev.f5_settle_date is None else str(ev.f5_settle_date)
            leg.f5_settle_clock_ns = None if ev.f5_settle_clock_ns is None else int(ev.f5_settle_clock_ns)
            leg.f5_settle_px = None if ev.f5_settle_px is None else float(ev.f5_settle_px)
            self.f5_locked_events += 1
            st_bf = self._side_stats["buy_first"]
            st_bf["f5_locked_count"] += 1
            if not leg.had_f5_lock:
                self._side_f5_fees_cs["buy_first"].add(leg.entry_fee_rmb)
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
            old_mv_bx = float(q_fill) * old_px
            self._settled_live_mv_cs.add(-old_mv_bx)
            self._awaiting_ack_proceeds_mv_cs.add(gross)
            self._cum_spot_gross_mtm_cs.add(gross)
            self._cum_spot_gross_mtm_cs.add(-old_mv_bx)
            self._cum_gross_mtm_cs.add(gross)
            self._cum_gross_mtm_cs.add(-old_mv_bx)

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
            self._side_realized_cs["buy_first"].add(realized_g)
            if order.ref_px is not None and order.ref_px > 0.0:
                st_bf["slippage_rmb"] += float(q_fill) * (float(order.ref_px) - float(ev.fill_px))
            if leg.had_f5_lock:
                self._side_f5_realized_cs["buy_first"].add(realized_g)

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
            self._awaiting_ack_proceeds_mv_cs.add(-lot.gross_rmb)
            self._cum_fees_cs.add(lot.fee_rmb)
            self._cum_stock_fees_cs.add(lot.fee_rmb)
            self._side_fees_cs["buy_first"].add(lot.fee_rmb)
            if leg.had_f5_lock:
                self._side_f5_fees_cs["buy_first"].add(lot.fee_rmb)
            net_inflow = max(0.0, net_proceeds)
            self._credit_cash_and_repay_margin(net_inflow)
            replenished = 0.0
            if self.total_reserve_deficit_rmb > _EPS_CASH and self.free_cash_rmb > _EPS_CASH:
                replenished = self.replenish_reserve_deficits(int(t_ack_ns))
            released_cash = max(0.0, net_inflow - replenished)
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
        beta_h: float = 1.0,
        regime_source: str = "grid18",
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
        margin_drawn = 0.0
        if self.sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
            topup = 0.0
        else:
            required_reserve = float(q) * lu_px * (1.0 + self.buy_fee_rate)
            worst_net_proceeds = float(q) * float(order_limit_px) * (1.0 - self.sell_fee_rate)
            topup = max(0.0, required_reserve - worst_net_proceeds)
            allow_m = self.intraday_margin_credit_rmb > 0.0
            avail_bp = self.free_cash_rmb + (self.available_margin_credit_rmb if allow_m else 0.0)
            if avail_bp + _EPS_CASH < topup:
                self._inc_reject("insufficient_buyback_reserve_topup")
                return False, "insufficient_buyback_reserve_topup"
            topup = min(topup, avail_bp) if topup > avail_bp else topup

        if topup > 0.0:
            _cash_part, margin_drawn = self._debit_cash_or_margin(
                topup, allow_margin=(self.intraday_margin_credit_rmb > 0.0)
            )
            self._reserved_buyback_cs.add(topup)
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
            margin_drawn_rmb=margin_drawn,
            beta_h=float(beta_h),
            regime_source=str(regime_source),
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
            old_mv_se = float(q_fill) * old_px
            self._settled_live_mv_cs.add(-old_mv_se)
            self._awaiting_ack_proceeds_mv_cs.add(gross)
            self._cum_spot_gross_mtm_cs.add(gross)
            self._cum_spot_gross_mtm_cs.add(-old_mv_se)
            self._cum_gross_mtm_cs.add(gross)
            self._cum_gross_mtm_cs.add(-old_mv_se)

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
                self._reserved_buyback_cs.add(-order.topup_at_send_rmb)
                self._credit_cash_and_repay_margin(order.topup_at_send_rmb)
            self._active_locks.discard((c, "sell"))
            self._assert_invariants(int(t_ack_ns))
            return 0.0

        lot = self._awaiting_ack_sold_lots.pop(order_id)
        net_proceeds = lot.gross_rmb - lot.fee_rmb
        if net_proceeds < -_EPS_CASH:
            raise CashDeficitError("卖先税费超成交额")
        net_proceeds = max(0.0, net_proceeds)

        self._awaiting_ack_proceeds_mv_cs.add(-lot.gross_rmb)
        self._cum_fees_cs.add(lot.fee_rmb)
        self._cum_stock_fees_cs.add(lot.fee_rmb)
        st_sf = self._side_stats["sell_first"]
        st_sf["filled_entries"] += 1
        st_sf["entry_notional_rmb"] += lot.gross_rmb
        self._side_fees_cs["sell_first"].add(lot.fee_rmb)
        if order.regime_source == "confirmed_wakeup":
            self.confirmed_wakeup_filled_entries += 1
        else:
            self.grid18_filled_entries += 1
        if order.ref_px is not None and order.ref_px > 0.0:
            st_sf["slippage_rmb"] += float(order.filled_shares) * (float(order.ref_px) - lot.fill_px)
        if order.estimated_impact_cost_rmb > 0.0 and order.qty > 0:
            st_sf["estimated_impact_cost_rmb"] += float(order.estimated_impact_cost_rmb) * (
                float(order.filled_shares) / float(order.qty)
            )

        # 净回款全部先进入卖先买回准备金账户
        self._reserved_buyback_cs.add(net_proceeds)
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
                    self._reserved_buyback_cs.add(-excess_refund)
                    self._credit_cash_and_repay_margin(excess_refund)
                final_reserve = target_reserve
            else:
                shortfall = target_reserve - leg_cash
                allow_m = self.intraday_margin_credit_rmb > 0.0
                avail_bp = self.free_cash_rmb + (self.available_margin_credit_rmb if allow_m else 0.0)
                if avail_bp + _EPS_CASH < shortfall:
                    raise CashDeficitError(
                        f"卖先买回准备金不足以覆盖涨停价: shortfall={shortfall:.2f}, free_cash={self.free_cash_rmb:.2f}"
                    )
                pull_c, pull_m = self._debit_cash_or_margin(shortfall, allow_margin=allow_m)
                pull = pull_c + pull_m
                self._reserved_buyback_cs.add(pull)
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
            beta_h=order.beta_h,
            regime_source=order.regime_source,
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
        self._underweight_recovery_cs.add(-used_frozen)
        if new_frozen > _EPS_CASH:
            self.underweight_recovery_cash_by_code[c] = new_frozen
        else:
            self.underweight_recovery_cash_by_code.pop(c, None)
            if new_frozen > 0.0:
                self._underweight_recovery_cs.add(-new_frozen)
                self._add_free_cash(new_frozen)

        rem_outlay = outlay - used_frozen
        if rem_outlay > 0.0:
            free_pulled = min(rem_outlay, self.free_cash_rmb)
            self._add_free_cash(-free_pulled)
            eps = rem_outlay - free_pulled
            if eps > 1e-6:
                raise CashDeficitError(f"欠配回补资金不足: rem_outlay={rem_outlay:.6f}, free={self.free_cash_rmb:.6f}")
            if eps > 0.0:
                self._cum_spot_gross_mtm_cs.add(eps)
                self._cum_gross_mtm_cs.add(eps)

        old_px = self.last_mark_px.get(c, float(fill_px))
        self._cum_fees_cs.add(fee)
        self._cum_stock_fees_cs.add(fee)
        rem_uw = uw_q - q_rec
        if rem_uw == 0:
            self.base_underweight_shares.pop(c, None)
            leftover = self.underweight_recovery_cash_by_code.pop(c, 0.0)
            if leftover > 0.0:
                self._underweight_recovery_cs.add(-leftover)
                self._credit_cash_and_repay_margin(leftover)
        else:
            self.base_underweight_shares[c] = rem_uw

        self._base_underweight_mv_rmb -= float(q_rec) * old_px
        if abs(self._base_underweight_mv_rmb) < _EPS_CASH:
            self._base_underweight_mv_rmb = 0.0
        self.cum_underweight_mtm_pnl_rmb += float(q_rec) * (old_px - float(fill_px))
        self.intraday_bought_shares[c] = self.intraday_bought_shares.get(c, 0) + q_rec
        old_mv_rec = float(q_rec) * old_px
        self._intraday_bought_locked_mv_cs.add(old_mv_rec)
        self._cum_spot_gross_mtm_cs.add(old_mv_rec)
        self._cum_spot_gross_mtm_cs.add(-gross)
        self._cum_gross_mtm_cs.add(old_mv_rec)
        self._cum_gross_mtm_cs.add(-gross)
        self.underweight_recovered_shares += q_rec
        self.total_notional_rmb += gross
        st_sf = self._side_stats["sell_first"]
        st_sf["exit_notional_rmb"] += gross
        self._side_fees_cs["sell_first"].add(fee)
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
            leg.f5_settle_date = None if ev.f5_settle_date is None else str(ev.f5_settle_date)
            leg.f5_settle_clock_ns = None if ev.f5_settle_clock_ns is None else int(ev.f5_settle_clock_ns)
            leg.f5_settle_px = None if ev.f5_settle_px is None else float(ev.f5_settle_px)
            self.f5_locked_events += 1
            st_sf = self._side_stats["sell_first"]
            st_sf["f5_locked_count"] += 1
            if not leg.had_f5_lock:
                self._side_f5_fees_cs["sell_first"].add(leg.entry_fee_rmb)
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
                self._reserved_buyback_cs.add(-used_reserve)
                rem_outlay = outlay - used_reserve
                if rem_outlay > 0.0:
                    free_pulled = 0.0
                    if leg.sell_first_mode == SELL_FIRST_MODE_STRICT:
                        free_pulled = min(rem_outlay, self.free_cash_rmb)
                        self._add_free_cash(-free_pulled)
                    unpaid_eps = rem_outlay - free_pulled
                    if unpaid_eps > 1e-6:
                        raise CashDeficitError(
                            f"卖先买回扣款超过可用资金: unpaid={unpaid_eps:.6f}, "
                            f"mode={leg.sell_first_mode}, reserved={leg.reserved_cash_rmb:.2f}, free={self.free_cash_rmb:.2f}"
                        )
                    if unpaid_eps > 0.0:
                        self._cum_spot_gross_mtm_cs.add(unpaid_eps)
                        self._cum_gross_mtm_cs.add(unpaid_eps)

                gross_afford = float(q_afford) * fill_px
                self._cum_fees_cs.add(actual_fee)
                self._cum_stock_fees_cs.add(actual_fee)
                old_px = self.last_mark_px.get(c, fill_px)
                self.intraday_bought_shares[c] = self.intraday_bought_shares.get(c, 0) + q_afford
                old_mv_sx = float(q_afford) * old_px
                self._intraday_bought_locked_mv_cs.add(old_mv_sx)
                self._cum_spot_gross_mtm_cs.add(old_mv_sx)
                self._cum_spot_gross_mtm_cs.add(-gross_afford)
                self._cum_gross_mtm_cs.add(old_mv_sx)
                self._cum_gross_mtm_cs.add(-gross_afford)
                self.filled_exits += 1
                self.total_notional_rmb += gross_afford
                st_sf = self._side_stats["sell_first"]
                st_sf["filled_exits"] += 1
                st_sf["exit_notional_rmb"] += gross_afford
                realized_g = float(q_afford) * (leg.entry_avg_px - fill_px)
                self._side_realized_cs["sell_first"].add(realized_g)
                self._side_fees_cs["sell_first"].add(actual_fee)
                if order.ref_px is not None and order.ref_px > 0.0:
                    st_sf["slippage_rmb"] += float(q_afford) * (fill_px - float(order.ref_px))
                if leg.had_f5_lock:
                    self._side_f5_realized_cs["sell_first"].add(realized_g)
                    self._side_f5_fees_cs["sell_first"].add(actual_fee)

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
                    self._side_f5_realized_cs["sell_first"].add(float(q_uw) * (leg.entry_avg_px - fill_px))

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
            self._reserved_buyback_cs.add(-rem_res)
            leg.reserved_cash_rmb = 0.0

            c = leg.code
            if self.base_underweight_shares.get(c, 0) > 0 or leg.had_underweight_transfer:
                if rem_res > 0.0:
                    self.underweight_recovery_cash_by_code[c] = (
                        self.underweight_recovery_cash_by_code.get(c, 0.0) + rem_res
                    )
                    self._underweight_recovery_cs.add(rem_res)
                if order.last_fill_px > 0.0 and self.base_underweight_shares.get(c, 0) > 0:
                    self._resync_reserved_buyback_cash_if_empty()
                    self.recover_underweight_shares(c, order.last_fill_px, int(t_ack_ns), use_free_cash=False)
                    return 0.0
                self._resync_reserved_buyback_cash_if_empty()
                self._assert_invariants(int(t_ack_ns))
                return 0.0

            self._credit_cash_and_repay_margin(rem_res)
            released_surplus = rem_res
            if leg.sell_first_mode == SELL_FIRST_MODE_STRICT:
                if self.total_reserve_deficit_rmb > _EPS_CASH and self.free_cash_rmb > _EPS_CASH:
                    replenished = self.replenish_reserve_deficits(int(t_ack_ns))
                    released_surplus = max(0.0, released_surplus - replenished)
                if released_surplus > 0.0:
                    self.relay_cash_inflows_rmb += released_surplus
                    self.sell_first_surplus_released_rmb += released_surplus
                    self._last_relay_release_ack_ns = max(self._last_relay_release_ack_ns, int(t_ack_ns))

        self._resync_reserved_buyback_cash_if_empty()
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
        bf_open_unr = (
            math.fsum(float(q) * self.last_mark_px.get(c, 0.0) for c, q in self._rb_long_shares.items() if q != 0)
            - self._rb_long_cost_basis_rmb
        )
        sf_open_unr = (
            self._rb_short_proceeds_basis_rmb
            - math.fsum(float(q) * self.last_mark_px.get(c, 0.0) for c, q in self._rb_short_shares.items() if q != 0)
        )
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
        st_bf["realized_closed_gross_pnl_rmb"] = self._side_realized_cs["buy_first"].value
        st_bf["fees_rmb"] = self._side_fees_cs["buy_first"].value
        st_bf["f5_realized_gross_pnl_rmb"] = self._side_f5_realized_cs["buy_first"].value
        st_bf["f5_fees_rmb"] = self._side_f5_fees_cs["buy_first"].value
        bf_gross = math.fsum((self._side_realized_cs["buy_first"].hi, self._side_realized_cs["buy_first"].lo, bf_open_unr))
        bf_fees = self._side_fees_cs["buy_first"].value
        bf_net = bf_gross - bf_fees
        bf_f5_gross = self._side_f5_realized_cs["buy_first"].value
        bf_f5_fees = self._side_f5_fees_cs["buy_first"].value
        bf_f5_net = bf_f5_gross - bf_f5_fees

        st_sf = self._side_stats["sell_first"]
        st_sf["realized_closed_gross_pnl_rmb"] = self._side_realized_cs["sell_first"].value
        st_sf["fees_rmb"] = self._side_fees_cs["sell_first"].value
        st_sf["f5_realized_gross_pnl_rmb"] = self._side_f5_realized_cs["sell_first"].value
        st_sf["f5_fees_rmb"] = self._side_f5_fees_cs["sell_first"].value
        sf_realized = self._side_realized_cs["sell_first"].value
        sf_gross = math.fsum((
            self._side_realized_cs["sell_first"].hi,
            self._side_realized_cs["sell_first"].lo,
            sf_open_unr,
            float(self.cum_underweight_mtm_pnl_rmb),
        ))
        sf_fees = self._side_fees_cs["sell_first"].value
        sf_net = sf_gross - sf_fees
        sf_f5_gross = self._side_f5_realized_cs["sell_first"].value
        sf_f5_fees = self._side_f5_fees_cs["sell_first"].value
        sf_f5_net = sf_f5_gross - sf_f5_fees

        bf_net_bp = bf_net * bp_scale
        sf_net_bp = sf_net * bp_scale
        tot_side_net = bf_net + sf_net
        tot_side_fees = bf_fees + sf_fees
        if total_t0_excess_pnl_rmb is not None:
            recon_err = abs(tot_side_net - float(total_t0_excess_pnl_rmb))
        else:
            recon_err = abs(tot_side_fees - self.cum_stock_fees_rmb)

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
        futures_limit_states: Mapping[str, Mapping[str, bool]] | None = None,
        reanchor_futures_margin: bool = True,
        corp_actions: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """日终 T+1 结转：解锁当日买入股、对 F5 跌停跨夜买先融资按自然日计提过夜息、保留跨夜 F5 持仓锁与准备金追补。"""
        validate_iso_date(next_date)
        if next_date <= self.current_date:
            raise RelayCausalityError(f"结转日期必须严格递增: {next_date} <= {self.current_date}")

        calendar_days = (_date.fromisoformat(str(next_date)) - _date.fromisoformat(self.current_date)).days
        # 日终自动用残留自由现金冲抵两融借款本金（确保当日平仓回款归还后精确 0 过夜息）
        if self.free_cash_rmb > 0.0 and self._margin_borrowed_cs.value > 0.0:
            offset_amt = min(self.free_cash_rmb, self._margin_borrowed_cs.value)
            self._add_free_cash(-offset_amt)
            self._margin_borrowed_cs.add(-offset_amt)
            if self._margin_borrowed_cs.value < _EPS_CASH:
                self._margin_borrowed_cs.set(0.0)
            self._capitalized_interest_in_margin_rmb = min(
                self._capitalized_interest_in_margin_rmb, self._margin_borrowed_cs.value
            )
            self.total_margin_repaid_rmb += offset_amt

        pre_interest_margin = self.margin_borrowed_principal_rmb
        open_buy_f5_cost_cap = math.fsum(
            float(leg.remaining_shares) * float(leg.entry_avg_px) + float(leg.entry_fee_rmb)
            for leg in self._open_legs.values()
            if leg.side == "buy" and not leg.closed and leg.remaining_shares > 0
        )
        if self.charge_full_unpaid_margin_interest:
            borrowed_overnight_rmb = pre_interest_margin
        else:
            # 覆盖全部未还非利息本金（防止卖先追保/日内亏损失血漏计），仅排除已资本化利息复利以兼容单利基线
            non_interest_principal = max(0.0, pre_interest_margin - self._capitalized_interest_in_margin_rmb)
            borrowed_overnight_rmb = max(min(pre_interest_margin, open_buy_f5_cost_cap), non_interest_principal)
        unbilled_margin_rmb = max(0.0, pre_interest_margin - borrowed_overnight_rmb)
        if unbilled_margin_rmb > self.max_unbilled_overnight_margin_rmb:
            self.max_unbilled_overnight_margin_rmb = unbilled_margin_rmb
        if self.charge_full_unpaid_margin_interest and unbilled_margin_rmb > 1e-6:
            raise LedgerConservationError(
                f"隔夜未计息融资本金越界: {pre_interest_margin:.6f} - {borrowed_overnight_rmb:.6f} > 1e-6"
            )
        overnight_interest_rmb = 0.0
        if borrowed_overnight_rmb > _EPS_CASH and self.overnight_borrow_apr > 0.0 and calendar_days > 0:
            overnight_interest_rmb = (
                borrowed_overnight_rmb * self.overnight_borrow_apr / 365.0 * float(calendar_days)
            )
            self._cum_margin_interest_cs.add(overnight_interest_rmb)
            _cash_i, margin_i = self._debit_cash_or_margin(
                overnight_interest_rmb, allow_margin=True, allow_uncapped_margin=True
            )
            self._capitalized_interest_in_margin_rmb += margin_i
            self.overnight_margin_carry_events += 1
            if borrowed_overnight_rmb > self.peak_overnight_margin_borrowed_rmb:
                self.peak_overnight_margin_borrowed_rmb = borrowed_overnight_rmb

        rolled_shares_total = 0
        for c, q in list(self.intraday_bought_shares.items()):
            if q > 0:
                self.settled_live_shares[c] = self.settled_live_shares.get(c, 0) + q
                rolled_shares_total += q
        self.intraday_bought_shares.clear()
        self._settled_live_mv_cs.add(self._intraday_bought_locked_mv_cs.hi)
        self._settled_live_mv_cs.add(self._intraday_bought_locked_mv_cs.lo)
        self._intraday_bought_locked_mv_cs.set(0.0)

        # P0-11：除权除息因果复权（在 next_marks 与跨夜 F5 准备金追补前执行，维持十项权益守恒）
        corp_actions_applied = 0
        if corp_actions:
            for c, ca in corp_actions.items():
                share_mult = float(ca.get("share_mult", 1.0))
                cash_div_ps = float(ca.get("cash_div_per_share", 0.0))
                if not (math.isfinite(share_mult) and share_mult > 0.0):
                    continue
                if not (math.isfinite(cash_div_ps) and cash_div_ps >= 0.0):
                    continue
                if abs(share_mult - 1.0) <= 1e-6 and cash_div_ps <= 0.0:
                    continue
                old_px = self.last_mark_px.get(c)
                if old_px is None or not (math.isfinite(float(old_px)) and float(old_px) > 0.0):
                    continue
                old_px_f = float(old_px)
                new_px = max(TICK_SIZE_RMB, (old_px_f - cash_div_ps) / share_mult)
                corp_actions_applied += 1

                # 与 run_signal_stream 影子 base_shares 逐比特同步缩放 _initial_base_shares
                old_base = self._initial_base_shares.get(c, 0)
                new_base = int(math.floor(float(old_base) * share_mult + 1e-9)) if old_base > 0 else 0
                if new_base > 0:
                    self._initial_base_shares[c] = new_base
                else:
                    self._initial_base_shares.pop(c, None)

                open_buy_q = 0
                open_sell_q = 0
                for leg in self._open_legs.values():
                    if leg.code != c or leg.closed or leg.remaining_shares <= 0:
                        continue
                    old_rem = int(leg.remaining_shares)
                    old_ent_px = float(leg.entry_avg_px)
                    new_rem = int(math.floor(float(old_rem) * share_mult + 1e-9))
                    leg.entry_filled_shares = int(math.floor(float(leg.entry_filled_shares) * share_mult + 1e-9))
                    if new_rem > 0:
                        # 按股数缩放后精确保持除权前后未实现毛损益不变，避免非整数复权截断破坏 D1 对账
                        leg.entry_avg_px = new_px - (float(old_rem) / float(new_rem)) * (old_px_f - old_ent_px)
                        leg.remaining_shares = new_rem
                        if leg.side == "buy":
                            leg_pend_exit_q = 0
                            for po in self._pending_exit_orders.values():
                                if (
                                    po.leg_id == leg.leg_id
                                    and po.leg_role == "buy_first_exit"
                                    and not po.acked
                                    and not po.fill_received
                                ):
                                    old_po_q = int(po.qty)
                                    new_po_q = min(new_rem, int(math.floor(float(old_po_q) * share_mult + 1e-9)))
                                    po.qty = new_po_q
                                    nxt_pend_q = max(
                                        0, self.pending_sell_order_shares.get(c, 0) + (new_po_q - old_po_q)
                                    )
                                    if nxt_pend_q > 0:
                                        self.pending_sell_order_shares[c] = nxt_pend_q
                                    else:
                                        self.pending_sell_order_shares.pop(c, None)
                                    leg_pend_exit_q += new_po_q
                            if leg_pend_exit_q > 0:
                                leg.reserved_exit_shares = max(0, new_rem - leg_pend_exit_q)
                            elif leg.reserved_exit_shares > 0:
                                leg.reserved_exit_shares = new_rem
                            open_buy_q += new_rem
                        else:
                            open_sell_q += new_rem
                    else:
                        if leg.side == "buy":
                            res_pnl = float(old_rem) * (old_px_f - old_ent_px)
                            self._side_realized_cs["buy_first"].add(res_pnl)
                            if leg.had_f5_lock:
                                self._side_f5_realized_cs["buy_first"].add(res_pnl)
                            for po in self._pending_exit_orders.values():
                                if (
                                    po.leg_id == leg.leg_id
                                    and po.leg_role == "buy_first_exit"
                                    and not po.acked
                                    and not po.fill_received
                                ):
                                    old_po_q = int(po.qty)
                                    po.qty = 0
                                    nxt_pend_q = self.pending_sell_order_shares.get(c, 0) - old_po_q
                                    if nxt_pend_q > 0:
                                        self.pending_sell_order_shares[c] = nxt_pend_q
                                    else:
                                        self.pending_sell_order_shares.pop(c, None)
                            leg.reserved_exit_shares = 0
                            leg.remaining_shares = 0
                            leg.closed = True
                            leg.f5_locked = False
                            self._active_locks.discard((c, "buy"))
                        else:
                            res_pnl = float(old_rem) * (old_ent_px - old_px_f)
                            self._side_realized_cs["sell_first"].add(res_pnl)
                            if leg.had_f5_lock:
                                self._side_f5_realized_cs["sell_first"].add(res_pnl)
                            rem_res = max(0.0, float(leg.reserved_cash_rmb))
                            if rem_res > 0.0:
                                self._reserved_buyback_cs.add(-rem_res)
                                leg.reserved_cash_rmb = 0.0
                                self._credit_cash_and_repay_margin(rem_res)
                            leg.reserve_deficit_rmb = 0.0
                            leg.remaining_shares = 0
                            leg.closed = True
                            leg.f5_locked = False
                            self._active_locks.discard((c, "sell"))
                            self._recompute_total_reserve_deficit()
                            self._resync_reserved_buyback_cash_if_empty()

                new_res_q = sum(
                    leg.reserved_exit_shares
                    for leg in self._open_legs.values()
                    if leg.code == c and leg.side == "buy" and not leg.closed and leg.remaining_shares > 0
                )
                if new_res_q > 0:
                    self.reserved_buy_first_exit_shares[c] = int(new_res_q)
                else:
                    self.reserved_buy_first_exit_shares.pop(c, None)

                await_se_q = 0
                for lot in self._awaiting_ack_sold_lots.values():
                    if lot.code != c or lot.leg_role != "sell_first_entry" or lot.filled_shares <= 0:
                        continue
                    old_aq = int(lot.filled_shares)
                    old_afp = float(lot.fill_px)
                    new_aq = int(math.floor(float(old_aq) * share_mult + 1e-9))
                    if new_aq > 0:
                        lot.fill_px = new_px - (float(old_aq) / float(new_aq)) * (old_px_f - old_afp)
                        lot.filled_shares = new_aq
                        await_se_q += new_aq
                    else:
                        self._side_realized_cs["sell_first"].add(float(old_aq) * (old_afp - old_px_f))
                        lot.filled_shares = 0

                uw_q = self.base_underweight_shares.get(c, 0)
                new_uw = int(math.floor(float(uw_q) * share_mult + 1e-9)) if uw_q > 0 else 0
                if uw_q > 0:
                    if new_uw > 0:
                        self.base_underweight_shares[c] = new_uw
                    else:
                        self.base_underweight_shares.pop(c, None)
                    self._base_underweight_mv_rmb += float(new_uw) * new_px - float(uw_q) * old_px_f

                rb_l_old = self._rb_long_shares.get(c, 0)
                rb_l_new = int(math.floor(float(rb_l_old) * share_mult + 1e-9)) if rb_l_old > 0 else 0
                if rb_l_old > 0:
                    self._rb_long_cost_basis_rmb += float(rb_l_new) * new_px - float(rb_l_old) * old_px_f
                    if rb_l_new > 0:
                        self._rb_long_shares[c] = rb_l_new
                    else:
                        self._rb_long_shares.pop(c, None)

                rb_s_old = self._rb_short_shares.get(c, 0)
                rb_s_new = int(math.floor(float(rb_s_old) * share_mult + 1e-9)) if rb_s_old > 0 else 0
                if rb_s_old > 0:
                    self._rb_short_proceeds_basis_rmb += float(rb_s_new) * new_px - float(rb_s_old) * old_px_f
                    if rb_s_new > 0:
                        self._rb_short_shares[c] = rb_s_new
                    else:
                        self._rb_short_shares.pop(c, None)

                old_rb = self.rebalance_pending_shares.get(c, 0)
                if rb_l_old > 0 or rb_s_old > 0:
                    new_rb = rb_l_new - rb_s_new
                elif old_rb != 0:
                    new_rb = int(math.trunc(float(old_rb) * share_mult))
                else:
                    new_rb = 0
                if old_rb != 0 or new_rb != 0:
                    if new_rb != 0:
                        self.rebalance_pending_shares[c] = new_rb
                    else:
                        self.rebalance_pending_shares.pop(c, None)
                    self._rebalance_pending_mv_rmb += float(new_rb) * new_px - float(old_rb) * old_px_f

                old_live = self.settled_live_shares.get(c, 0)
                new_live = new_base + open_buy_q - open_sell_q - await_se_q - new_uw + new_rb
                if new_live < 0 and old_base == 0:
                    new_live = int(math.floor(float(old_live) * share_mult + 1e-9))
                elif new_live < 0:
                    # 多桶 floor 次可加性致极端负残余时按欠配 -> 零股空头 -> 卖先腿顺序消缺，保非负与精确股份守恒
                    def_q = -new_live
                    if new_uw > 0 and def_q > 0:
                        take_uw = min(new_uw, def_q)
                        new_uw -= take_uw
                        def_q -= take_uw
                        if new_uw > 0:
                            self.base_underweight_shares[c] = new_uw
                        else:
                            self.base_underweight_shares.pop(c, None)
                        self._base_underweight_mv_rmb -= float(take_uw) * new_px
                    if rb_s_new > 0 and def_q > 0:
                        take_rbs = min(rb_s_new, def_q)
                        rb_s_new -= take_rbs
                        def_q -= take_rbs
                        self._rb_short_proceeds_basis_rmb -= float(take_rbs) * new_px
                        if rb_s_new > 0:
                            self._rb_short_shares[c] = rb_s_new
                        else:
                            self._rb_short_shares.pop(c, None)
                        new_rb = rb_l_new - rb_s_new
                        if new_rb != 0:
                            self.rebalance_pending_shares[c] = new_rb
                        else:
                            self.rebalance_pending_shares.pop(c, None)
                        self._rebalance_pending_mv_rmb += float(take_rbs) * new_px
                    if def_q > 0:
                        for leg in self._open_legs.values():
                            if def_q <= 0:
                                break
                            if leg.code == c and leg.side == "sell" and not leg.closed and leg.remaining_shares > 0:
                                take_s = min(leg.remaining_shares, def_q)
                                cur_r = leg.remaining_shares
                                cur_ep = leg.entry_avg_px
                                nxt_r = cur_r - take_s
                                open_sell_q -= take_s
                                def_q -= take_s
                                if nxt_r > 0:
                                    leg.entry_avg_px = new_px - (float(cur_r) / float(nxt_r)) * (new_px - cur_ep)
                                    leg.remaining_shares = nxt_r
                                else:
                                    res_p = float(cur_r) * (cur_ep - new_px)
                                    self._side_realized_cs["sell_first"].add(res_p)
                                    if leg.had_f5_lock:
                                        self._side_f5_realized_cs["sell_first"].add(res_p)
                                    rem_res = max(0.0, float(leg.reserved_cash_rmb))
                                    if rem_res > 0.0:
                                        self._reserved_buyback_cs.add(-rem_res)
                                        leg.reserved_cash_rmb = 0.0
                                        self._credit_cash_and_repay_margin(rem_res)
                                    leg.reserve_deficit_rmb = 0.0
                                    leg.remaining_shares = 0
                                    leg.closed = True
                                    leg.f5_locked = False
                                    self._active_locks.discard((c, "sell"))
                                    self._recompute_total_reserve_deficit()
                                    self._resync_reserved_buyback_cash_if_empty()
                    new_live = max(0, new_base + open_buy_q - open_sell_q - await_se_q - new_uw + new_rb)

                if old_live > 0 or new_live > 0:
                    old_mv = float(old_live) * old_px_f
                    new_mv = float(new_live) * new_px
                    if new_live > 0:
                        self.settled_live_shares[c] = new_live
                    else:
                        self.settled_live_shares.pop(c, None)
                    self._settled_live_mv_cs.add(new_mv)
                    self._settled_live_mv_cs.add(-old_mv)
                    adj_cash = old_mv - new_mv
                    if adj_cash >= 0.0 or self.free_cash_rmb + adj_cash >= 0.0:
                        self._add_free_cash(adj_cash)
                    else:
                        avail_fc = max(0.0, self.free_cash_rmb)
                        if avail_fc > 0.0:
                            self._add_free_cash(-avail_fc)
                        rem_neg = (-adj_cash) - avail_fc
                        if rem_neg > 0.0:
                            # 零现金诊断臂无法由自由现金冲抵微小负差额时，以正值 rem_neg 同步入总/现货/分侧损益保持四项对账
                            self._cum_spot_gross_mtm_cs.add(rem_neg)
                            self._cum_gross_mtm_cs.add(rem_neg)
                            side_k = (
                                "sell_first"
                                if (open_sell_q > 0 or await_se_q > 0 or new_uw > 0 or rb_s_new > 0)
                                else "buy_first"
                            )
                            self._side_realized_cs[side_k].add(rem_neg)

                if c in self.limit_up_px and (not next_limit_ups or c not in next_limit_ups):
                    self.limit_up_px[c] = max(TICK_SIZE_RMB, (float(self.limit_up_px[c]) - cash_div_ps) / share_mult)
                if c in self.limit_down_px and (not next_limit_downs or c not in next_limit_downs):
                    self.limit_down_px[c] = max(TICK_SIZE_RMB, (float(self.limit_down_px[c]) - cash_div_ps) / share_mult)
                self.last_mark_px[c] = new_px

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
                        new_r = float(live_q) * px_f
                        old_r = float(live_q) * old_px
                        self._settled_live_mv_cs.add(new_r)
                        self._settled_live_mv_cs.add(-old_r)
                        self._cum_spot_gross_mtm_cs.add(new_r)
                        self._cum_spot_gross_mtm_cs.add(-old_r)
                        self._cum_gross_mtm_cs.add(new_r)
                        self._cum_gross_mtm_cs.add(-old_r)
                    uw_q = self.base_underweight_shares.get(c, 0)
                    if uw_q > 0:
                        d_uw = float(uw_q) * delta_px
                        self._base_underweight_mv_rmb += d_uw
                        self.cum_underweight_mtm_pnl_rmb -= d_uw
                        if self._base_underweight_mv_rmb > self.peak_underweight_notional_rmb:
                            self.peak_underweight_notional_rmb = self._base_underweight_mv_rmb
                    rb_q = self.rebalance_pending_shares.get(c, 0)
                    if rb_q != 0:
                        d_rb = float(rb_q) * delta_px
                        self._rebalance_pending_mv_rmb += d_rb
                        self.cum_rebalance_pending_mtm_pnl_rmb += d_rb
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
                        self._add_free_cash(-pull)
                        self._reserved_buyback_cs.add(pull)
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
            if self.dynamic_hedge_positions:
                self.mark_dynamic_hedge_futures(
                    futures_marks,
                    _offset(self.current_date),
                    reanchor_initial_margin=reanchor_futures_margin,
                    futures_limit_states=futures_limit_states,
                    now_clock_ns=None,
                )
                if self.cffex_forced_carry_deficit_rmb > _EPS_CASH and futures_limit_states is not None:
                    still_locked = any(
                        self._is_futures_trade_blocked(inst, -float(pos.units), futures_limit_states)
                        for inst, pos in self.dynamic_hedge_positions.items()
                    )
                    if not still_locked:
                        self.cffex_forced_carry_deficit_rmb = 0.0
        elif futures_limit_states is not None:
            self._last_futures_limit_states = self._copy_futures_limit_states(futures_limit_states)
            self._assert_invariants(_offset(self.current_date))
        else:
            self._assert_invariants(_offset(self.current_date))

        return {
            "date": self.current_date,
            "calendar_days": int(calendar_days),
            "borrowed_overnight_rmb": borrowed_overnight_rmb,
            "unbilled_overnight_margin_rmb": unbilled_margin_rmb,
            "max_unbilled_overnight_margin_rmb": self.max_unbilled_overnight_margin_rmb,
            "overnight_margin_interest_rmb": overnight_interest_rmb,
            "rolled_shares_total": rolled_shares_total,
            "reserve_topup_rmb": reserve_topup_rmb,
            "total_reserve_deficit_rmb": total_deficit,
            "corp_actions_applied": int(corp_actions_applied),
            "futures_settlement": fut_info,
        }

    def apply_monthly_pit_base_rebalance(
        self,
        *,
        delta_shares: Mapping[str, int],
        ref_marks: Mapping[str, float],
        ts_abs_ns: int,
    ) -> dict[str, Any]:
        """P0-17(c)：零 T0 盈亏跳变的月度 PIT 自由底仓同步调仓（先减后加、不动锁仓、绝不透支现金）。"""
        applied: dict[str, int] = {}
        sell_notional = 0.0
        buy_notional = 0.0

        # 第一阶段：先减仓（严格保护 buy-first 预留与在途卖单锁仓）
        for c in sorted(delta_shares.keys()):
            dq = int(delta_shares[c])
            if dq >= 0:
                continue
            px_raw = ref_marks.get(c, self.last_mark_px.get(c, 0.0))
            px = float(px_raw)
            if not (math.isfinite(px) and px > 0.0):
                continue
            if c in self.last_mark_px and self.last_mark_px[c] != px:
                self.mark_stock_price(c, px, int(ts_abs_ns))
            elif c not in self.last_mark_px:
                self.last_mark_px[c] = px
            cur_live = self.settled_live_shares.get(c, 0)
            cur_base = self._initial_base_shares.get(c, 0)
            locked = self.reserved_buy_first_exit_shares.get(c, 0) + self.pending_sell_order_shares.get(c, 0)
            max_sell = max(0, min(cur_live - locked, cur_base))
            sell_q = min(-dq, max_sell)
            if sell_q <= 0:
                continue
            mv_dec = float(sell_q) * px
            new_q = cur_live - sell_q
            if new_q > 0:
                self.settled_live_shares[c] = new_q
                self.t0_settled_shares[c] = new_q
            else:
                self.settled_live_shares.pop(c, None)
                self.t0_settled_shares.pop(c, None)
            new_base = cur_base - sell_q
            if new_base > 0:
                self._initial_base_shares[c] = new_base
            else:
                self._initial_base_shares.pop(c, None)
            self._settled_live_mv_cs.add(-mv_dec)
            self._add_free_cash(mv_dec)
            applied[c] = -sell_q
            sell_notional += mv_dec

        # 第二阶段：再加仓（按可用自由现金封顶，严禁造成现金缺口）
        for c in sorted(delta_shares.keys()):
            dq = int(delta_shares[c])
            if dq <= 0:
                continue
            px_raw = ref_marks.get(c, self.last_mark_px.get(c, 0.0))
            px = float(px_raw)
            if not (math.isfinite(px) and px > 0.0):
                continue
            if c in self.last_mark_px and self.last_mark_px[c] != px:
                self.mark_stock_price(c, px, int(ts_abs_ns))
            elif c not in self.last_mark_px:
                self.last_mark_px[c] = px
            max_buy_q = int(math.floor(max(0.0, self.free_cash_rmb) / px))
            buy_q = min(dq, max_buy_q)
            if buy_q <= 0:
                continue
            mv_inc = float(buy_q) * px
            new_q = self.settled_live_shares.get(c, 0) + buy_q
            self.settled_live_shares[c] = new_q
            self.t0_settled_shares[c] = new_q
            self._initial_base_shares[c] = self._initial_base_shares.get(c, 0) + buy_q
            self._settled_live_mv_cs.add(mv_inc)
            self._add_free_cash(-mv_inc)
            applied[c] = applied.get(c, 0) + buy_q
            buy_notional += mv_inc

        self._assert_invariants(int(ts_abs_ns))
        return {
            "applied_deltas": applied,
            "sell_notional_rmb": float(sell_notional),
            "buy_notional_rmb": float(buy_notional),
            "residual_free_cash_rmb": float(self.free_cash_rmb),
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
        daily_spot_index_marks: Mapping[str, Mapping[str, float]] | None = None,
        initial_spot_index_marks: Mapping[str, float] | None = None,
        intraday_futures_marks: Mapping[tuple[str, int], Mapping[str, float]] | None = None,
        daily_futures_limit_states: Mapping[str, Mapping[str, Mapping[str, bool]]] | None = None,
        target_ticket_rmb: float | None = None,
        min_notional_mode: str = "auto",
        strict_audit_each_day: bool = True,
        u4_same_timestamp_beta_pair: bool = False,
        u4_beta_imbalance_tol_ratio: float = 0.20,
        legacy_taker_extra_slip_bp_by_code_or_fn: Callable[[CandidateSignal, float], float] | None = None,
        enable_w4_rmb_replacement: bool = False,
        w4_switch_hysteresis_rmb: float = 50.0,
        enable_w4_waterfilling_q_star: bool = False,
        intraday_panel_quotes: Mapping[tuple[str, str], Mapping[str, np.ndarray]] | None = None,
        daily_corp_actions: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
        monthly_pit_rebalance: bool = False,
        monthly_target_weights_by_date: Mapping[str, Mapping[str, float]] | None = None,
    ) -> dict[str, Any]:
        """按纳秒因果优先队列回放标准化 26 列信号流，严格四分列剥离纯 T0、期指贴水基差、动态对冲净损益与两融过夜息。"""
        if not trading_dates:
            raise ValueError("trading_dates 不能为空")
        dates_sorted = [validate_iso_date(str(d)) for d in trading_dates]
        if dates_sorted != sorted(set(dates_sorted)):
            raise ValueError("trading_dates 必须严格递增且无重复")
        date_set = set(dates_sorted)

        # 预处理日内期指因果索引（严格查 <= local_ns 的最新行情）
        intraday_fut_idx: dict[str, tuple[list[int], list[Mapping[str, float]]]] = {}
        if intraday_futures_marks:
            grouped: dict[str, list[tuple[int, Mapping[str, float]]]] = {}
            for (d_k, clk_k), m_dict in intraday_futures_marks.items():
                d_s = str(d_k)
                if d_s in date_set:
                    grouped.setdefault(d_s, []).append((int(clk_k), m_dict))
            for d_s, pairs in grouped.items():
                pairs.sort(key=lambda x: x[0])
                intraday_fut_idx[d_s] = ([p[0] for p in pairs], [p[1] for p in pairs])

        def _causal_intraday_fut(d_s: str, local_ns: int) -> Mapping[str, float] | None:
            entry = intraday_fut_idx.get(d_s)
            if not entry:
                return None
            clks, dicts = entry
            pos = bisect_right(clks, int(local_ns)) - 1
            return dicts[pos] if pos >= 0 else None

        # 同步构建零 T0 影子底仓与期指纯现货等价基准以精确执行四分列拆账
        base_shares = dict(self.t0_settled_shares)
        base_marks = dict(self.last_mark_px)
        base_fut_units = {k: p.units for k, p in self.futures_positions.items()}
        base_fut_marks = {k: p.mark_px for k, p in self.futures_positions.items()}
        base_spot_idx_marks: dict[str, float] | None = None
        if initial_spot_index_marks:
            base_spot_idx_marks = {str(k): float(v) for k, v in initial_spot_index_marks.items()}
        elif daily_spot_index_marks and dates_sorted[0] in daily_spot_index_marks:
            base_spot_idx_marks = {str(k): float(v) for k, v in daily_spot_index_marks[dates_sorted[0]].items()}

        base_spot_prev = math.fsum(float(q) * base_marks[c] for c, q in base_shares.items() if q != 0)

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
        # P6 分层整手拒单率遥测：pool_slice -> price_bucket -> {attempts, lot_rejected, other_rejected, submitted}
        telemetry: dict[str, dict[str, dict[str, int]]] = {}

        def _tele_cell(p_slice: str, p_bucket: str) -> dict[str, int]:
            by_pb = telemetry.setdefault(p_slice, {})
            return by_pb.setdefault(p_bucket, {"attempts": 0, "lot_rejected": 0, "other_rejected": 0, "submitted": 0})

        order_counter = 0
        leg_counter = 0
        date_to_idx = {d: i for i, d in enumerate(dates_sorted)}
        unilateral_leg_ids: set[str] = set()
        counted_unilateral_legs: set[str] = set()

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
        day_fees_prev_pair = (0.0, 0.0)
        day_stock_fees_prev_pair = (0.0, 0.0)
        day_spot_gross_mtm_prev_pair = (0.0, 0.0)
        day_dyn_hedge_gross_mtm_prev_pair = (0.0, 0.0)
        day_dyn_hedge_fees_prev_pair = (0.0, 0.0)
        day_margin_interest_prev_pair = (0.0, 0.0)
        ledger_equity_prev_pair = (
            self.initial_equity_rmb,
            math.fsum((
                self._cum_gross_mtm_cs.hi,
                self._cum_gross_mtm_cs.lo,
                -self._cum_fees_cs.hi,
                -self._cum_fees_cs.lo,
                -self._cum_margin_interest_cs.hi,
                -self._cum_margin_interest_cs.lo,
            )),
        )
        day_relay_prev = 0
        day_f5_prev = 0
        day_margin_calls_prev = 0
        day_rejects_prev = sum(self.reject_counts.values())
        total_signal_attempts = 0
        inventory_insufficient_rejects = 0
        cash_insufficient_rejects = 0
        inventory_binding_count = 0
        active_leg_signals: dict[str, CandidateSignal] = {}
        replaced_leg_ids: set[str] = set()
        # R1-P0-5: 支持多老仓水线组合换仓（group_id -> 待全部 ack 完成释放后再按真实 avail_b 定量挑战者 B）
        leg_to_rep_group: dict[str, int] = {}
        rep_groups: dict[int, dict[str, Any]] = {}
        rep_group_counter = 0
        bellman_stopped_lids: set[str] = set()
        bellman_hysteresis_by_lid: dict[str, int] = {}
        w4_rep_evals = 0
        w4_rep_triggered = 0
        w4_rep_executed = 0
        w4_rep_blocked_lock = 0
        w4_rep_rejected_hyst = 0
        w4_rep_skipped_stale_quote = 0
        w4_eval_rep_fn: Any = None
        w4_eval_bellman_fn: Any = None
        w4_wf_batches = 0
        w4_wf_pos_lambda_batches = 0
        w4_wf_lambdas: list[float] = []
        w4_wf_eval_fn: Any = None
        w4_wf_solve_fn: Any = None
        w4_solve_q_star_fn: Any = None
        w4_eval_bellman_live_costs_fn: Any = None
        w4_eval_bellman_ioc_stop_fn: Any = None
        has_w4_bellman = any(bool(s.w4_bellman_checkpoints) for s in signals)
        if enable_w4_rmb_replacement:
            from research.t0_wave4_joint_oof.stopping_and_replacement import evaluate_rmb_replacement as _eval_rep
            w4_eval_rep_fn = _eval_rep
        if has_w4_bellman:
            from research.t0_wave4_joint_oof.stopping_and_replacement import (
                StoppingAndReplacementConfig as _StopCfg,
                evaluate_bellman_continuation_rmb as _eval_bellman,
            )
            w4_eval_bellman_fn = _eval_bellman
            w4_bellman_cfg = _StopCfg(switch_hysteresis_rmb=float(w4_switch_hysteresis_rmb))
        else:
            w4_bellman_cfg = None
        if enable_w4_waterfilling_q_star or enable_w4_rmb_replacement or has_w4_bellman:
            from research.t0_wave4_joint_oof.continuous_sizing import (
                evaluate_bellman_ioc_stop_execution as _eval_bm_ioc_stop,
                evaluate_bellman_live_exit_costs_bp as _eval_bm_live_costs,
                evaluate_q_execution_and_objective as _eval_q_obj,
                solve_batch_waterfilling_q_star as _solve_wf,
                solve_optimal_order_shares_q_star as _solve_q_star,
            )
            w4_wf_eval_fn = _eval_q_obj
            w4_wf_solve_fn = _solve_wf
            w4_solve_q_star_fn = _solve_q_star
            w4_eval_bellman_live_costs_fn = _eval_bm_live_costs
            w4_eval_bellman_ioc_stop_fn = _eval_bm_ioc_stop
        monthly_rebalance_events = 0
        corp_actions_total_applied = 0

        def _apply_horizon_meta(sig_base: CandidateSignal, sel_h: str, sel_spec: W4ConcaveSizingSpec | None) -> CandidateSignal:
            upd_kw: dict[str, Any] = {"horizon_tag": str(sel_h)}
            if sel_spec is not None:
                upd_kw["w4_sizing_spec"] = sel_spec
            meta_map = sig_base.w4_horizon_exec_meta
            if meta_map and sel_h in meta_map:
                hm = meta_map[sel_h]
                is_h_f5_locked = bool(hm.get("is_exit_f5_locked", False))
                for mk in (
                    "exit_at_ns",
                    "exit_snap_ns",
                    "entry_exec_px",
                    "exit_exec_px",
                    "exit_ref_price",
                    "is_exit_f5_locked",
                    "f5_settle_date",
                    "f5_settle_clock_ns",
                    "f5_settle_px",
                    "exec_mode",
                    "entry_filled_ratio",
                ):
                    if mk in ("f5_settle_date", "f5_settle_clock_ns", "f5_settle_px") and not is_h_f5_locked:
                        upd_kw[mk] = None
                    elif mk in hm and hm[mk] is not None:
                        upd_kw[mk] = hm[mk]
            return replace(sig_base, **upd_kw)

        def _lookup_causal_panel_quote(
            d_q: str,
            c_q: str,
            target_ns: int,
            *,
            max_staleness_ns: int = 15 * SECOND,
        ) -> dict[str, float | int] | None:
            if not intraday_panel_quotes:
                return None
            rec = intraday_panel_quotes.get((d_q, c_q))
            if rec is None:
                return None
            ts_arr = rec.get("decision_at_ns")
            if ts_arr is None or len(ts_arr) == 0:
                return None
            idx = int(np.searchsorted(ts_arr, int(target_ns), side="right")) - 1
            if idx < 0:
                return None
            t_obs = int(ts_arr[idx])
            if int(target_ns) - t_obs > int(max_staleness_ns):
                return None
            pb = float(rec["pre_bid1"][idx])
            pa_q = float(rec["pre_ask1"][idx])
            if not (math.isfinite(pb) and math.isfinite(pa_q) and pb > 0.0 and pa_q > 0.0):
                return None
            en_b = float(rec["entry_next_bid1"][idx]) if "entry_next_bid1" in rec else math.nan
            en_a = float(rec["entry_next_ask1"][idx]) if "entry_next_ask1" in rec else math.nan
            buy_sw = float(rec["entry_buy_sweep_extra_bp"][idx]) if "entry_buy_sweep_extra_bp" in rec else math.nan
            sell_sw = float(rec["entry_sell_sweep_extra_bp"][idx]) if "entry_sell_sweep_extra_bp" in rec else math.nan
            sf_v = int(rec["state_flags"][idx]) if "state_flags" in rec else 0
            d10a = float(rec["pre_d10_ask_rmb"][idx]) if "pre_d10_ask_rmb" in rec else math.nan
            d10b = float(rec["pre_d10_bid_rmb"][idx]) if "pre_d10_bid_rmb" in rec else math.nan
            return {
                "decision_at_ns": t_obs,
                "pre_bid1": pb,
                "pre_ask1": pa_q,
                "entry_next_bid1": en_b,
                "entry_next_ask1": en_a,
                "entry_buy_sweep_extra_bp": buy_sw,
                "entry_sell_sweep_extra_bp": sell_sw,
                "state_flags": sf_v,
                "pre_d10_ask_rmb": d10a,
                "pre_d10_bid_rmb": d10b,
            }

        def _resolve_inline_f5_from_panel(
            d_start: str,
            c_q: str,
            exit_side_q: str,
            exit_ns_q: int,
        ) -> tuple[str | None, int | None, float | None]:
            if not intraday_panel_quotes:
                return None, None, None
            start_i = date_to_idx.get(d_start, -1)
            if start_i < 0:
                return None, None, None
            for di2 in range(start_i, len(dates_sorted)):
                d2 = dates_sorted[di2]
                rec = intraday_panel_quotes.get((d2, c_q))
                if rec is None:
                    continue
                ts_arr = rec.get("decision_at_ns")
                if ts_arr is None or len(ts_arr) == 0:
                    continue
                j0 = int(np.searchsorted(ts_arr, int(exit_ns_q), side="right")) if di2 == start_i else 0
                en_b_arr = rec.get("entry_next_bid1")
                en_a_arr = rec.get("entry_next_ask1")
                sf_arr = rec.get("state_flags")
                ld_d2 = float(daily_limit_downs.get(d2, {}).get(c_q, self.limit_down_px.get(c_q, 0.0))) if daily_limit_downs else float(self.limit_down_px.get(c_q, 0.0))
                lu_d2 = float(daily_limit_ups.get(d2, {}).get(c_q, self.limit_up_px.get(c_q, math.inf))) if daily_limit_ups else float(self.limit_up_px.get(c_q, math.inf))
                for j in range(j0, len(ts_arr)):
                    sf_j = int(sf_arr[j]) if sf_arr is not None else 0
                    if (sf_j & (1 << 2)) != 0:  # FLAG_L1_HALTED
                        continue
                    if exit_side_q == "sell":
                        if (sf_j & (1 << 6)) != 0:  # FLAG_ENTRY_NEXT_SELL_LOCKED
                            continue
                        px_j = float(en_b_arr[j]) if en_b_arr is not None else math.nan
                        if not (math.isfinite(px_j) and px_j > 0.0):
                            continue
                        if ld_d2 > 0.0 and px_j <= ld_d2 + 1e-4:
                            continue
                    else:
                        if (sf_j & (1 << 5)) != 0:  # FLAG_ENTRY_NEXT_BUY_LOCKED
                            continue
                        px_j = float(en_a_arr[j]) if en_a_arr is not None else math.nan
                        if not (math.isfinite(px_j) and px_j > 0.0):
                            continue
                        if math.isfinite(lu_d2) and px_j >= lu_d2 - 1e-4:
                            continue
                    return d2, min(CLOSE_PM, int(ts_arr[j]) + 3 * SECOND), float(px_j)
            return None, None, None

        # 惰性导入波次 2 U4 离散 Beta 配平算子（仅 legacy 对照臂使用，避免模块循环导入）
        u4_pair_cls: Any = None
        u4_pair_fn: Any = None
        if u4_same_timestamp_beta_pair:
            from research.t0_wave2.dual_base_synthesis_v1 import (
                BetaPairCandidate,
                _greedy_beta_balanced_prefix,
            )
            u4_pair_cls = BetaPairCandidate
            u4_pair_fn = _greedy_beta_balanced_prefix

        while heap:
            ts_abs, _phase, _sq, kind, payload = heapq.heappop(heap)

            if kind == "decision_batch":
                d_str, dec_ns, batch = payload
                if d_str != self.current_date:
                    continue
                is_unilateral_batch = len({s.side for s in batch}) == 1
                day_offset_ns = _offset(d_str)
                # 因果刷新本批个股最新盯市价（经 mark_stock_price 保持十项权益守恒，杜绝陈旧收盘价误判换仓）
                for sig_m in batch:
                    if sig_m.ref_price is not None and math.isfinite(float(sig_m.ref_price)) and float(sig_m.ref_price) > 0.0:
                        px_m = float(sig_m.ref_price)
                        if sig_m.code in self.last_mark_px:
                            if self.last_mark_px[sig_m.code] != px_m:
                                self.mark_stock_price(sig_m.code, px_m, day_offset_ns + dec_ns)
                        else:
                            self.last_mark_px[sig_m.code] = px_m

                # 第一阶段：预校验与定量（供 U4 同刻 Beta 配平、W4 注水分配或直接发单）
                def _strip_realized_spec_fields(sp_in: W4ConcaveSizingSpec) -> W4ConcaveSizingSpec:
                    return replace(
                        sp_in,
                        realized_exit_base_px=None,
                        realized_entry_base_px=None,
                        realized_entry_sweep_extra_bp=None,
                        realized_exit_sweep_extra_bp=None,
                        realized_entry_d10_rmb=None,
                    )

                def _eval_challenger_proj_gain(
                    sig_r: CandidateSignal,
                    board_r: str,
                    ref_px_r: float,
                    ld_px_r: float,
                    lu_px_r: float,
                    proj_avail_rmb: float,
                    desired_shares_r: int,
                ) -> tuple[int, float, float]:
                    """B1: 严格在 <= t0 事前口径下评估挑战者 B 的连续最优 (q*, ex_ante_net_gain_rmb, c_needed)。"""
                    uncomm_r = self.uncommitted_sellable_shares(sig_r.code)
                    if uncomm_r <= 0:
                        return 0, 0.0, 0.0
                    if sig_r.w4_horizon_specs and w4_wf_solve_fn is not None:
                        ex_ante_h_specs = {
                            str(hk): _strip_realized_spec_fields(hv)
                            for hk, hv in sig_r.w4_horizon_specs.items()
                        }
                        ex_ante_base_spec = (
                            _strip_realized_spec_fields(sig_r.w4_sizing_spec)
                            if sig_r.w4_sizing_spec is not None
                            else next(iter(ex_ante_h_specs.values()))
                        )
                        wf_r = w4_wf_solve_fn(
                            [{
                                "sig": sig_r,
                                "spec": ex_ante_base_spec,
                                "horizon_specs": ex_ante_h_specs,
                                "horizon_tag": sig_r.horizon_tag,
                                "code": sig_r.code,
                                "uncommitted_sellable_shares": int(uncomm_r),
                            }],
                            avail_purchasing_power_rmb=max(0.0, float(proj_avail_rmb)),
                            buy_fee_rate=self.buy_fee_rate,
                            sell_fee_rate=self.sell_fee_rate,
                            sell_first_mode=self.sell_first_mode,
                            uncommitted_by_code={sig_r.code: int(uncomm_r)},
                        )
                        al = wf_r["allocations"][0]
                        if int(al["q_star"]) <= 0:
                            return 0, 0.0, 0.0
                        return (
                            int(al["q_star"]),
                            float(al["ex_ante_expected_net_pnl_rmb"]),
                            float(al["encumbered_rmb"]),
                        )
                    if sig_r.w4_sizing_spec is not None and w4_solve_q_star_fn is not None and w4_wf_eval_fn is not None:
                        sp_r = _strip_realized_spec_fields(sig_r.w4_sizing_spec)
                        qr_r = w4_solve_q_star_fn(
                            board=sp_r.board,
                            side=sp_r.side,
                            ref_price=sp_r.ref_price,
                            limit_down_px=ld_px_r,
                            limit_up_px=lu_px_r,
                            gross_edge_lcb_bp=sp_r.gross_edge_lcb_bp,
                            horizon_minutes=sp_r.horizon_minutes,
                            lambda_t_bp_per_min=sp_r.lambda_t_bp_per_min,
                            d10_opp_rmb=sp_r.d10_opp_rmb,
                            prior_20d_3m_turnover_med_rmb=sp_r.prior_20d_3m_turnover_med_rmb,
                            phi=sp_r.phi,
                            buy_fee_rate=self.buy_fee_rate,
                            sell_fee_rate=self.sell_fee_rate,
                            free_cash_rmb=max(0.0, float(proj_avail_rmb)),
                            sellable_shares=int(uncomm_r),
                            base_half_spread_bp=sp_r.base_half_spread_bp,
                            exit_impact_base_ucb_bp=sp_r.exit_impact_base_ucb_bp,
                            exit_impact_slope_bp_per_util=sp_r.exit_impact_slope_bp_per_util,
                            book_entry_curve=(
                                (np.asarray(sp_r.book_entry_curve_xs), np.asarray(sp_r.book_entry_curve_ys))
                                if (sp_r.book_entry_curve_xs is not None and sp_r.book_entry_curve_ys is not None)
                                else None
                            ),
                            book_exit_curve=(
                                (np.asarray(sp_r.book_exit_curve_xs), np.asarray(sp_r.book_exit_curve_ys))
                                if (sp_r.book_exit_curve_xs is not None and sp_r.book_exit_curve_ys is not None)
                                else None
                            ),
                            maker_exit_curve=(
                                (np.asarray(sp_r.maker_exit_curve_xs), np.asarray(sp_r.maker_exit_curve_ys))
                                if (sp_r.maker_exit_curve_xs is not None and sp_r.maker_exit_curve_ys is not None)
                                else None
                            ),
                            order_type=sp_r.order_type,
                            max_entry_notional_rmb=sp_r.max_entry_notional_rmb,
                            calibrated_maker_cap_rmb=sp_r.calibrated_maker_cap_rmb,
                            edge_is_base_spread_net=sp_r.edge_is_base_spread_net,
                            entry_base_px=sp_r.entry_base_px,
                            clip_exec_prices_to_limits=sp_r.clip_exec_prices_to_limits,
                            bid1=sp_r.bid1,
                            ask1=sp_r.ask1,
                            last_px=sp_r.last_px,
                        )
                        if int(qr_r.q_star) <= 0:
                            return 0, 0.0, 0.0
                        ev_r = w4_wf_eval_fn(
                            spec=sp_r,
                            qty=int(qr_r.q_star),
                            exit_base_px=None,
                            buy_fee_rate=self.buy_fee_rate,
                            sell_fee_rate=self.sell_fee_rate,
                            sell_first_mode=self.sell_first_mode,
                            use_realized_entry_sweep=False,
                            use_realized_exit_sweep=False,
                        )
                        return int(qr_r.q_star), float(ev_r.expected_net_pnl_rmb), float(ev_r.encumbered_capital_rmb)
                    # 非凹规格退回线性估算（对齐原 evaluate_rmb_replacement）
                    cage_r = compute_price_cage_limit(ref_px_r, sig_r.side, board_r, ld_px_r, lu_px_r)
                    unit_r = (
                        cage_r * (1.0 + self.buy_fee_rate)
                        if sig_r.side == "buy"
                        else max(0.0, lu_px_r * (1.0 + self.buy_fee_rate) - cage_r * (1.0 - self.sell_fee_rate))
                    )
                    q_cap_r = int(math.floor(max(0.0, float(proj_avail_rmb)) / max(unit_r, 1e-6)))
                    q_fund = max(0, min(int(desired_shares_r), int(uncomm_r), q_cap_r))
                    if q_fund <= 0:
                        return 0, 0.0, 0.0
                    gain_r = float(q_fund) * ref_px_r * max(0.0, float(sig_r.net_edge_lcb_bp)) * 1e-4
                    return q_fund, gain_r, float(q_fund) * unit_r

                def _try_w4_rmb_replacement(
                    *,
                    sig_r: CandidateSignal,
                    board_r: str,
                    ref_px_r: float,
                    lu_px_r: float,
                    ld_px_r: float,
                    order_limit_px_r: float,
                    tgt_ticket_r: float,
                    avail_bp_r: float,
                    desired_shares_r: int,
                    cell_r: dict[str, int],
                ) -> bool:
                    nonlocal w4_rep_evals, w4_rep_blocked_lock, w4_rep_triggered, w4_rep_rejected_hyst
                    nonlocal w4_rep_skipped_stale_quote, rep_group_counter
                    pending_exit_lids = {o.leg_id for o in self._pending_exit_orders.values()}
                    scored_incs: list[tuple[float, float, float, Any, CandidateSignal, dict[str, float | int], float, float, float, float, float]] = []
                    for leg_a in self._open_legs.values():
                        if (
                            leg_a.closed
                            or leg_a.remaining_shares <= 0
                            or leg_a.code == sig_r.code
                            or leg_a.leg_id in replaced_leg_ids
                            or leg_a.leg_id in pending_exit_lids
                            or leg_a.leg_id in leg_to_rep_group
                        ):
                            continue
                        sig_a = active_leg_signals.get(leg_a.leg_id)
                        if sig_a is None:
                            continue
                        # P0-8：强校验 [dec_ns-15s, dec_ns] 新鲜有效因果盘口（缺失或过期 fail-closed，严禁 last_mark_px 幽灵成交）
                        q_a = _lookup_causal_panel_quote(d_str, leg_a.code, dec_ns, max_staleness_ns=15 * SECOND)
                        if q_a is None:
                            w4_rep_skipped_stale_quote += 1
                            continue
                        pre_b_a = float(q_a["pre_bid1"])
                        pre_a_a = float(q_a["pre_ask1"])
                        mid_a = 0.5 * (pre_b_a + pre_a_a)
                        px_a = pre_b_a if leg_a.side == "buy" else pre_a_a
                        brd_a = self._board_for_code(leg_a.code)
                        ld_a = float(self.limit_down_px.get(leg_a.code, compute_limit_prices(mid_a, brd_a)[0]))
                        lu_a = float(self.limit_up_px.get(leg_a.code, compute_limit_prices(mid_a, brd_a)[1]))
                        dur_a = max(1, int(sig_a.exit_at_ns) - int(sig_a.decision_at_ns))
                        rem_frac = max(0.0, min(1.0, float(int(sig_a.exit_at_ns) - dec_ns) / float(dur_a))) if sig_a.date == d_str else 0.0
                        rem_hold_bp = max(0.0, float(sig_a.resid_edge_lcb_bp) * rem_frac)
                        roundtrip_fee_bp = (self.buy_fee_rate + self.sell_fee_rate) * 1e4
                        exit_ucb_bp = max(0.0, (float(sig_a.cost_ucb_bp) - roundtrip_fee_bp) * 0.5)
                        not_a = float(leg_a.remaining_shares) * mid_a
                        sf_a = int(q_a["state_flags"])
                        a_halted = bool((sf_a & (1 << 2)) != 0)
                        a_lck = bool(
                            leg_a.f5_locked
                            or a_halted
                            or (leg_a.side == "buy" and pre_b_a <= ld_a + 1e-4)
                            or (leg_a.side == "sell" and pre_a_a >= lu_a - 1e-4)
                        )
                        if a_lck:
                            w4_rep_blocked_lock += 1
                            continue
                        exit_side_a = "sell" if leg_a.side == "buy" else "buy"
                        d10_opp_raw = float(q_a["pre_d10_bid_rmb"] if exit_side_a == "sell" else q_a["pre_d10_ask_rmb"])
                        d10_opp_a = (
                            d10_opp_raw
                            if (math.isfinite(d10_opp_raw) and d10_opp_raw > 0.0)
                            else max(1.0, float(sig_a.pre_opp_l2_depth_rmb))
                        )
                        half_sp_a = max(0.0, (pre_a_a - pre_b_a) / max(mid_a, 1e-6) * 0.5e4)
                        base_spec_a = sig_a.w4_sizing_spec
                        spec_a_ioc = W4ConcaveSizingSpec(
                            board=brd_a,
                            side=exit_side_a,
                            ref_price=mid_a,
                            limit_down_px=ld_a,
                            limit_up_px=lu_a,
                            gross_edge_lcb_bp=0.0,
                            horizon_minutes=0.0,
                            d10_opp_rmb=d10_opp_a,
                            prior_20d_3m_turnover_med_rmb=max(1.0, float(sig_a.prior_20d_3m_turnover_med_rmb)),
                            phi=(float(base_spec_a.phi) if base_spec_a is not None else 0.70),
                            base_half_spread_bp=half_sp_a,
                            exit_impact_base_ucb_bp=(float(base_spec_a.exit_impact_base_ucb_bp) if base_spec_a is not None else 6.0),
                            exit_impact_slope_bp_per_util=(float(base_spec_a.exit_impact_slope_bp_per_util) if base_spec_a is not None else 12.0),
                            calibrated_maker_cap_rmb=0.0,
                            max_entry_notional_rmb=1_000_000.0,
                            edge_is_base_spread_net=True,
                            entry_base_px=px_a,
                            book_entry_curve_xs=(base_spec_a.book_exit_curve_xs if base_spec_a is not None else None),
                            book_entry_curve_ys=(base_spec_a.book_exit_curve_ys if base_spec_a is not None else None),
                            book_exit_curve_xs=(base_spec_a.book_exit_curve_xs if base_spec_a is not None else None),
                            book_exit_curve_ys=(base_spec_a.book_exit_curve_ys if base_spec_a is not None else None),
                            bid1=pre_b_a,
                            ask1=pre_a_a,
                            last_px=mid_a,
                        )
                        ev_a_dec = w4_wf_eval_fn(
                            spec=spec_a_ioc,
                            qty=int(leg_a.remaining_shares),
                            buy_fee_rate=self.buy_fee_rate,
                            sell_fee_rate=self.sell_fee_rate,
                            use_realized_entry_sweep=False,
                            use_realized_exit_sweep=False,
                        )
                        est_exit_px_a = float(ev_a_dec.entry_exec_px)
                        est_exit_ucb_bp = max(
                            exit_ucb_bp,
                            abs(est_exit_px_a - mid_a) / max(mid_a, 1e-6) * 1e4,
                        )
                        if leg_a.side == "buy":
                            r_a_exp = max(0.0, float(leg_a.remaining_shares) * est_exit_px_a * (1.0 - self.sell_fee_rate))
                        else:
                            buyback_cost_a = float(leg_a.remaining_shares) * est_exit_px_a * (1.0 + self.buy_fee_rate)
                            r_a_exp = max(0.0, float(leg_a.reserved_cash_rmb) - buyback_cost_a)
                        a_loss_rmb = (rem_hold_bp + est_exit_ucb_bp) * not_a * 1e-4
                        if r_a_exp <= 1e-6:
                            continue
                        waterline_score = a_loss_rmb / r_a_exp
                        scored_incs.append((
                            waterline_score, r_a_exp, a_loss_rmb, leg_a, sig_a, q_a,
                            px_a, ld_a, lu_a, mid_a, est_exit_px_a,
                        ))

                    if not scored_incs:
                        return False
                    w4_rep_evals += 1
                    # R1-P0-5: 按边际损失/释放现金水线升序排列全部合格老仓（取消 top-3 截断）
                    scored_incs.sort(key=lambda t: (t[0], t[2], t[3].leg_id))

                    # 计算挑战者 B 现资金基线净利与无约束最大需求资金
                    q_base_b, gain_base_b, _c_base_b = _eval_challenger_proj_gain(
                        sig_r, board_r, ref_px_r, ld_px_r, lu_px_r, avail_bp_r, desired_shares_r
                    )
                    uncon_bp_ref = max(avail_bp_r + sum(t[1] for t in scored_incs), float(desired_shares_r) * ref_px_r * 1.1)
                    _q_uncon_b, _gain_uncon_b, c_b_uncon = _eval_challenger_proj_gain(
                        sig_r, board_r, ref_px_r, ld_px_r, lu_px_r, uncon_bp_ref, desired_shares_r
                    )

                    best_k = 0
                    best_net_gain = -math.inf
                    best_q_b = 0
                    cum_rel = 0.0
                    cum_loss = 0.0
                    for k_idx, item_a in enumerate(scored_incs, start=1):
                        cum_rel += item_a[1]
                        cum_loss += item_a[2]
                        proj_bp = avail_bp_r + cum_rel
                        q_k, gain_k, _c_k = _eval_challenger_proj_gain(
                            sig_r, board_r, ref_px_r, ld_px_r, lu_px_r, proj_bp, desired_shares_r
                        )
                        net_gain_k = (gain_k - gain_base_b) - cum_loss
                        if q_k > q_base_b and net_gain_k > best_net_gain:
                            best_net_gain = net_gain_k
                            best_k = k_idx
                            best_q_b = q_k
                        if proj_bp >= max(c_b_uncon, 1e-6) and c_b_uncon > 0.0:
                            break

                    if best_k <= 0 or best_q_b <= 0 or best_net_gain <= float(w4_switch_hysteresis_rmb):
                        w4_rep_rejected_hyst += 1
                        return False

                    chosen_incs = scored_incs[:best_k]
                    w4_rep_triggered += 1
                    if len(chosen_incs) >= 2:
                        self.w4_multi_incumbent_replacements += 1
                    self.w4_replacement_incumbents_evicted_total += len(chosen_incs)

                    rep_group_counter += 1
                    gid = rep_group_counter
                    pending_lids_set = {it[3].leg_id for it in chosen_incs}
                    rep_groups[gid] = {
                        "pending_lids": pending_lids_set,
                        "any_closed": False,
                        "challenger": (sig_r, board_r, ref_px_r, lu_px_r, ld_px_r, order_limit_px_r, tgt_ticket_r),
                    }
                    t_sw_fill_local = min(CLOSE_PM, int(dec_ns) + 3 * SECOND)
                    t_sw_send = day_offset_ns + dec_ns + self.send_lag_ns

                    for _ws, _ra, _la, leg_a, sig_a, q_a, px_a, ld_a, lu_a, mid_a, _est_px_a in chosen_incs:
                        replaced_leg_ids.add(leg_a.leg_id)
                        leg_to_rep_group[leg_a.leg_id] = gid
                        exit_side_a = "sell" if leg_a.side == "buy" else "buy"
                        brd_a = self._board_for_code(leg_a.code)
                        pre_b_a = float(q_a["pre_bid1"])
                        pre_a_a = float(q_a["pre_ask1"])
                        d10_opp_raw = float(q_a["pre_d10_bid_rmb"] if exit_side_a == "sell" else q_a["pre_d10_ask_rmb"])
                        d10_opp_a = (
                            d10_opp_raw
                            if (math.isfinite(d10_opp_raw) and d10_opp_raw > 0.0)
                            else max(1.0, float(sig_a.pre_opp_l2_depth_rmb))
                        )
                        half_sp_a = max(0.0, (pre_a_a - pre_b_a) / max(mid_a, 1e-6) * 0.5e4)
                        base_spec_a = sig_a.w4_sizing_spec
                        spec_a_ioc = W4ConcaveSizingSpec(
                            board=brd_a,
                            side=exit_side_a,
                            ref_price=mid_a,
                            limit_down_px=ld_a,
                            limit_up_px=lu_a,
                            gross_edge_lcb_bp=0.0,
                            horizon_minutes=0.0,
                            d10_opp_rmb=d10_opp_a,
                            prior_20d_3m_turnover_med_rmb=max(1.0, float(sig_a.prior_20d_3m_turnover_med_rmb)),
                            phi=(float(base_spec_a.phi) if base_spec_a is not None else 0.70),
                            base_half_spread_bp=half_sp_a,
                            exit_impact_base_ucb_bp=(float(base_spec_a.exit_impact_base_ucb_bp) if base_spec_a is not None else 6.0),
                            exit_impact_slope_bp_per_util=(float(base_spec_a.exit_impact_slope_bp_per_util) if base_spec_a is not None else 12.0),
                            calibrated_maker_cap_rmb=0.0,
                            max_entry_notional_rmb=1_000_000.0,
                            edge_is_base_spread_net=True,
                            entry_base_px=px_a,
                            book_entry_curve_xs=(base_spec_a.book_exit_curve_xs if base_spec_a is not None else None),
                            book_entry_curve_ys=(base_spec_a.book_exit_curve_ys if base_spec_a is not None else None),
                            book_exit_curve_xs=(base_spec_a.book_exit_curve_xs if base_spec_a is not None else None),
                            book_exit_curve_ys=(base_spec_a.book_exit_curve_ys if base_spec_a is not None else None),
                            bid1=pre_b_a,
                            ask1=pre_a_a,
                            last_px=mid_a,
                        )
                        # P0-8：实盘 IOC 成交按 dec_ns+3s 因果盘口与封板位独立裁决
                        sf_exec_a = int(q_a["state_flags"])
                        en_b_a = float(q_a["entry_next_bid1"])
                        en_a_a = float(q_a["entry_next_ask1"])
                        en_sw_bp_a = float(
                            q_a["entry_sell_sweep_extra_bp"] if exit_side_a == "sell" else q_a["entry_buy_sweep_extra_bp"]
                        )
                        en_base_a = en_b_a if exit_side_a == "sell" else en_a_a
                        exec_lck_a = bool(
                            ((sf_exec_a & (1 << 2)) != 0)
                            or (exit_side_a == "sell" and (sf_exec_a & (1 << 6)) != 0)
                            or (exit_side_a == "buy" and (sf_exec_a & (1 << 5)) != 0)
                            or not (math.isfinite(en_base_a) and en_base_a > 0.0)
                            or (exit_side_a == "sell" and en_base_a <= ld_a + 1e-4)
                            or (exit_side_a == "buy" and en_base_a >= lu_a - 1e-4)
                        )
                        if exec_lck_a:
                            f5_d, f5_clk, f5_px = _resolve_inline_f5_from_panel(d_str, leg_a.code, exit_side_a, t_sw_fill_local)
                            sig_a_sw = replace(
                                sig_a,
                                exec_mode="ioc_sweep",
                                ref_price=mid_a,
                                exit_ref_price=px_a,
                                exit_snap_ns=t_sw_fill_local,
                                is_exit_f5_locked=True,
                                f5_settle_date=f5_d,
                                f5_settle_clock_ns=f5_clk,
                                f5_settle_px=f5_px,
                            )
                        else:
                            spec_a_exec = replace(
                                spec_a_ioc,
                                realized_entry_base_px=en_base_a,
                                realized_entry_sweep_extra_bp=(en_sw_bp_a if math.isfinite(en_sw_bp_a) else None),
                            )
                            ev_a_exec = w4_wf_eval_fn(
                                spec=spec_a_exec,
                                qty=int(leg_a.remaining_shares),
                                buy_fee_rate=self.buy_fee_rate,
                                sell_fee_rate=self.sell_fee_rate,
                                use_realized_entry_sweep=True,
                                use_realized_exit_sweep=False,
                            )
                            sw_px = float(min(lu_a, max(ld_a, float(ev_a_exec.entry_exec_px))))
                            sig_a_sw = replace(
                                sig_a,
                                exec_mode="ioc_sweep",
                                ref_price=mid_a,
                                exit_exec_px=sw_px,
                                exit_ref_price=en_base_a,
                                exit_snap_ns=t_sw_fill_local,
                                is_exit_f5_locked=False,
                                f5_settle_date=None,
                                f5_settle_clock_ns=None,
                                f5_settle_px=None,
                            )
                        _push(t_sw_send, _PHASE_EXIT_SEND, "exit_send", (leg_a.leg_id, sig_a_sw, False))
                    cell_r["other_rejected"] += 1
                    return True

                prepared_items: list[tuple[CandidateSignal, str, float, float, float, float, SizedOrderResult, dict[str, int]]] = []
                if enable_w4_waterfilling_q_star and not u4_same_timestamp_beta_pair:
                    wf_candidates: list[dict[str, Any]] = []
                    seen_batch_lock: set[tuple[str, str]] = set()
                    uncomm_map: dict[str, int] = {}
                    avail_bp_wf = self.free_cash_rmb + (
                        self.available_margin_credit_rmb if self.intraday_margin_credit_rmb > 0.0 else 0.0
                    )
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
                        cell = _tele_cell(sig.pool_slice, classify_price_bucket(ref_px))
                        cell["attempts"] += 1
                        total_signal_attempts += 1

                        if sig.side == "buy" and self.sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
                            self._inc_reject("locked_proceeds_no_relay_forbids_buy_first")
                            cell["other_rejected"] += 1
                            continue
                        if sig.side == "sell" and self.total_reserve_deficit_rmb > 1e-6:
                            self._inc_reject("overnight_reserve_deficit_blocks_new_sell_first")
                            cell["other_rejected"] += 1
                            continue
                        if (c, sig.side) in self._active_locks or (c, sig.side) in seen_batch_lock:
                            self._inc_reject("overlap_active_lock")
                            cell["other_rejected"] += 1
                            continue
                        uncommitted = self.uncommitted_sellable_shares(c)
                        if uncommitted <= 0:
                            self._inc_reject("no_t1_sellable_inventory")
                            inventory_insufficient_rejects += 1
                            cell["other_rejected"] += 1
                            continue
                        uncomm_map[c] = int(uncommitted)
                        seen_batch_lock.add((c, sig.side))
                        order_limit_px = float(
                            sig.order_limit_px
                            if sig.order_limit_px is not None
                            else compute_price_cage_limit(ref_px, sig.side, board, ld_px, lu_px)
                        )
                        if sig.w4_sizing_spec is not None:
                            spec_use = sig.w4_sizing_spec
                        else:
                            h_min_fb = 15.0
                            if sig.horizon_tag == "3m":
                                h_min_fb = 3.0
                            elif sig.horizon_tag == "5m":
                                h_min_fb = 5.0
                            elif sig.horizon_tag == "30m":
                                h_min_fb = 30.0
                            elif sig.horizon_tag == "60m":
                                h_min_fb = 60.0
                            elif sig.horizon_tag == "session_end":
                                h_min_fb = 120.0
                            spec_use = W4ConcaveSizingSpec(
                                board=board,
                                side=sig.side,
                                ref_price=ref_px,
                                limit_down_px=ld_px,
                                limit_up_px=lu_px,
                                gross_edge_lcb_bp=float(sig.gross_edge_lcb_bp),
                                horizon_minutes=h_min_fb,
                                d10_opp_rmb=max(1.0, float(sig.pre_opp_l2_depth_rmb)),
                                prior_20d_3m_turnover_med_rmb=max(1.0, float(sig.prior_20d_3m_turnover_med_rmb)),
                                phi=0.70,
                                calibrated_maker_cap_rmb=100_000.0,
                                max_entry_notional_rmb=1_000_000.0,
                                edge_is_base_spread_net=True,
                                entry_base_px=(float(sig.entry_exec_px) if sig.entry_exec_px is not None else ref_px),
                                realized_exit_base_px=(float(sig.exit_exec_px) if sig.exit_exec_px is not None else None),
                            )
                        wf_entry: dict[str, Any] = {
                            "sig": sig,
                            "spec": spec_use,
                            "code": c,
                            "board": board,
                            "ref_px": ref_px,
                            "lu_px": lu_px,
                            "ld_px": ld_px,
                            "order_limit_px": order_limit_px,
                            "uncommitted_sellable_shares": int(uncommitted),
                            "cell": cell,
                        }
                        if sig.w4_horizon_specs:
                            wf_entry["horizon_specs"] = sig.w4_horizon_specs
                            wf_entry["horizon_tag"] = sig.horizon_tag
                        wf_candidates.append(wf_entry)

                    if wf_candidates:
                        wf_res = w4_wf_solve_fn(
                            wf_candidates,
                            avail_purchasing_power_rmb=avail_bp_wf,
                            buy_fee_rate=self.buy_fee_rate,
                            sell_fee_rate=self.sell_fee_rate,
                            sell_first_mode=self.sell_first_mode,
                            uncommitted_by_code=uncomm_map,
                        )
                        w4_wf_batches += 1
                        lam_val = float(wf_res["lambda_t_rmb_per_rmb"])
                        lam_bp_min_live = float(wf_res.get("lambda_t_bp_per_min", lam_val / 15.0 * 1e4))
                        self._last_lambda_t_bp_per_min = lam_bp_min_live
                        if lam_bp_min_live > self.w4_inline_lambda_t_bp_per_min_max:
                            self.w4_inline_lambda_t_bp_per_min_max = lam_bp_min_live
                        w4_wf_lambdas.append(lam_val)
                        if lam_val > 0.0:
                            w4_wf_pos_lambda_batches += 1
                        for cand_item, alloc in zip(wf_candidates, wf_res["allocations"]):
                            sig_c = cand_item["sig"]
                            spec_c = cand_item["spec"]
                            cell_c = cand_item["cell"]
                            sel_h = alloc.get("selected_horizon")
                            if sel_h is not None and sig_c.w4_horizon_specs and str(sel_h) in sig_c.w4_horizon_specs:
                                if str(sel_h) != str(sig_c.horizon_tag):
                                    self.w4_inline_horizon_switches_count += 1
                                self.w4_horizon_selection_counts[str(sel_h)] = (
                                    self.w4_horizon_selection_counts.get(str(sel_h), 0) + 1
                                )
                                spec_c = sig_c.w4_horizon_specs[str(sel_h)]
                                sig_c = _apply_horizon_meta(sig_c, str(sel_h), spec_c)
                            q_alloc = int(alloc["q_star"])
                            q_uncon = int(alloc["unconstrained_q_star"])
                            if (
                                q_alloc < q_uncon
                                and wf_res["cash_constrained"]
                                and enable_w4_rmb_replacement
                                and self._open_legs
                                and _try_w4_rmb_replacement(
                                    sig_r=sig_c,
                                    board_r=cand_item["board"],
                                    ref_px_r=cand_item["ref_px"],
                                    lu_px_r=cand_item["lu_px"],
                                    ld_px_r=cand_item["ld_px"],
                                    order_limit_px_r=cand_item["order_limit_px"],
                                    tgt_ticket_r=float(q_uncon) * cand_item["ref_px"],
                                    avail_bp_r=avail_bp_wf,
                                    desired_shares_r=q_uncon,
                                    cell_r=cell_c,
                                )
                            ):
                                continue
                            if q_alloc <= 0:
                                rsn_wf = str(alloc["reason"])
                                self._inc_reject(rsn_wf)
                                if q_uncon > 0 and wf_res["cash_constrained"]:
                                    cash_insufficient_rejects += 1
                                elif rsn_wf in _LOT_REJECT_REASONS:
                                    cell_c["lot_rejected"] += 1
                                cell_c["other_rejected"] += (0 if rsn_wf in _LOT_REJECT_REASONS else 1)
                                continue
                            ev_q = alloc["eval_result"]
                            if ev_q is None:
                                ev_q = w4_wf_eval_fn(
                                    spec=spec_c,
                                    qty=q_alloc,
                                    exit_base_px=spec_c.realized_exit_base_px,
                                    buy_fee_rate=self.buy_fee_rate,
                                    sell_fee_rate=self.sell_fee_rate,
                                    lambda_cash_rmb_per_rmb=lam_val,
                                )
                            elif (
                                spec_c.realized_exit_base_px is None
                                and spec_c.realized_entry_base_px is not None
                            ):
                                ev_q = w4_wf_eval_fn(
                                    spec=spec_c,
                                    qty=q_alloc,
                                    exit_base_px=None,
                                    buy_fee_rate=self.buy_fee_rate,
                                    sell_fee_rate=self.sell_fee_rate,
                                    lambda_cash_rmb_per_rmb=lam_val,
                                    use_realized_entry_sweep=True,
                                )
                            # 严格共用 evaluate_q_execution_and_objective 的入/平执行价、成本与超笼截断成交比例
                            eff_exit_px = (
                                float(ev_q.exit_exec_px)
                                if (spec_c.realized_exit_base_px is not None or sig_c.exit_exec_px is None)
                                else float(sig_c.exit_exec_px)
                            )
                            eff_entry_px = float(ev_q.entry_exec_px)
                            eff_fill_ratio = min(float(sig_c.entry_filled_ratio), float(ev_q.entry_filled_ratio))
                            eff_cost_est_bp = (
                                (float(ev_q.entry_impact_rmb) + float(ev_q.exit_impact_rmb) + float(ev_q.total_fee_rmb))
                                / max(float(ev_q.notional_rmb), 1e-6)
                                * 1e4
                            )
                            sig_upd = replace(
                                sig_c,
                                suggested_order_rmb=float(q_alloc) * cand_item["ref_px"],
                                entry_exec_px=eff_entry_px,
                                exit_exec_px=eff_exit_px,
                                exit_ref_price=eff_exit_px,
                                order_limit_px=float(ev_q.price_cage_limit_px),
                                cost_est_bp=eff_cost_est_bp,
                                entry_filled_ratio=eff_fill_ratio,
                                marginal_t0_capacity_bp_per_rmb=float(alloc["marginal_net_per_rmb"]),
                            )
                            sized_wf = SizedOrderResult(
                                shares=q_alloc,
                                planned_notional_rmb=float(ev_q.notional_rmb),
                                raw_budget_rmb=float(q_alloc) * cand_item["ref_px"],
                                min_notional_rmb=0.0,
                                price_bucket=classify_price_bucket(cand_item["ref_px"]),
                                reason="ok",
                                lot_rejected=False,
                                binding_cap=("waterfilling_lambda_t" if lam_val > 0.0 else "w4_concave_q_star"),
                            )
                            prepared_items.append((
                                sig_upd,
                                cand_item["board"],
                                cand_item["ref_px"],
                                cand_item["lu_px"],
                                cand_item["ld_px"],
                                float(ev_q.price_cage_limit_px),
                                sized_wf,
                                cell_c,
                            ))
                else:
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

                        order_limit_px = float(
                            sig.order_limit_px
                            if sig.order_limit_px is not None
                            else compute_price_cage_limit(ref_px, sig.side, board, ld_px, lu_px)
                        )
                        tgt_ticket = float(
                            target_ticket_rmb
                            if target_ticket_rmb is not None
                            else (
                                min(1_000_000.0, float(sig.suggested_order_rmb))
                                if min_notional_mode == "continuous_q_star"
                                else float(sig.suggested_order_rmb)
                            )
                        )
                        cell = _tele_cell(sig.pool_slice, classify_price_bucket(ref_px))
                        cell["attempts"] += 1
                        total_signal_attempts += 1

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
                            inventory_insufficient_rejects += 1
                            cell["other_rejected"] += 1
                            continue

                        inv_cap_rmb = float(uncommitted) * ref_px
                        free_cash_cap: float | None = None
                        avail_bp = self.free_cash_rmb + (
                            self.available_margin_credit_rmb if self.intraday_margin_credit_rmb > 0.0 else 0.0
                        )
                        if sig.side == "buy":
                            free_cash_cap = avail_bp * ref_px / (order_limit_px * (1.0 + self.buy_fee_rate))
                        elif self.sell_first_mode == SELL_FIRST_MODE_STRICT:
                            per_sh_topup = max(
                                0.0,
                                lu_px * (1.0 + self.buy_fee_rate) - order_limit_px * (1.0 - self.sell_fee_rate),
                            )
                            if per_sh_topup > 0.0:
                                free_cash_cap = (avail_bp / per_sh_topup) * ref_px

                        # 在 U4 配平模式下先不按余额提前剔除（或使用当前可用购买力上限），保持配平口径一致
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
                        # W4-P4/P5/P6/P7：满仓/资金受限体制下评估人民币净增益换仓（先触发 A 主动扫单，待 t_ack_A 释放回款再定量发 B）
                        if (
                            enable_w4_rmb_replacement
                            and not u4_same_timestamp_beta_pair
                            and sized.binding_cap == "free_cash_cap"
                            and self._open_legs
                        ):
                            sized_full = size_sliced_t0_order(
                                board=board,
                                side=sig.side,
                                ref_price=ref_px,
                                target_ticket_rmb=tgt_ticket,
                                prior_20d_3m_turnover_med_rmb=float(sig.prior_20d_3m_turnover_med_rmb),
                                pre_opp_l2_depth_rmb=float(sig.pre_opp_l2_depth_rmb),
                                inv_cap_rmb=inv_cap_rmb,
                                sellable_shares=uncommitted,
                                free_cash_cap_rmb=None,
                                min_notional_mode=min_notional_mode,
                            )
                            if (
                                sized_full.shares > sized.shares
                                and _try_w4_rmb_replacement(
                                    sig_r=sig,
                                    board_r=board,
                                    ref_px_r=ref_px,
                                    lu_px_r=lu_px,
                                    ld_px_r=ld_px,
                                    order_limit_px_r=order_limit_px,
                                    tgt_ticket_r=tgt_ticket,
                                    avail_bp_r=avail_bp,
                                    desired_shares_r=int(sized_full.shares),
                                    cell_r=cell,
                                )
                            ):
                                continue
                        if sized.shares <= 0:
                            self._inc_reject(sized.reason)
                            if sized.binding_cap in ("inventory_cap", "t1_sellable_shares"):
                                inventory_binding_count += 1
                                if sized.reason in ("no_t1_sellable_inventory", "below_100_lot", "below_star_200_min_lot", "below_min_notional_budget"):
                                    inventory_insufficient_rejects += 1
                            elif sized.binding_cap == "free_cash_cap":
                                cash_insufficient_rejects += 1
                            if sized.lot_rejected:
                                cell["lot_rejected"] += 1
                            else:
                                cell["other_rejected"] += 1
                            continue
                        if sized.binding_cap in ("inventory_cap", "t1_sellable_shares"):
                            inventory_binding_count += 1
                        prepared_items.append((sig, board, ref_px, lu_px, ld_px, order_limit_px, sized, cell))

                # 若开启波次 2 U4 同刻跨股 Beta 配平：单边/异步唤醒直接 0 成交饿死
                if u4_same_timestamp_beta_pair and prepared_items:
                    buys_cand: list[Any] = []
                    sells_cand: list[Any] = []
                    for pos_i, item in enumerate(prepared_items):
                        sig_i, board_i, _ref_i, _lu_i, _ld_i, _ol_i, sized_i, _cell_i = item
                        b20 = max(0.1, float(sig_i.beta_20d_mkt if math.isfinite(sig_i.beta_20d_mkt) else 1.0))
                        cand_obj = u4_pair_cls(
                            row_pos=pos_i,
                            code=sig_i.code,
                            board=board_i,
                            side=sig_i.side,
                            net_edge_bp=float(sig_i.net_edge_lcb_bp),
                            beta_20d=b20,
                            planned_shares=int(sized_i.shares),
                            planned_notional_rmb=float(sized_i.planned_notional_rmb),
                            release_abs_ns=day_offset_ns + int(sig_i.exit_at_ns),
                        )
                        if sig_i.side == "buy":
                            buys_cand.append(cand_obj)
                        else:
                            sells_cand.append(cand_obj)
                    sel_b, sel_s, _u4_metrics = u4_pair_fn(
                        buys_cand, sells_cand, beta_imbalance_tol_ratio=float(u4_beta_imbalance_tol_ratio)
                    )
                    kept_pos = {c.row_pos for c in sel_b} | {c.row_pos for c in sel_s}
                    next_items = []
                    for pos_i, item in enumerate(prepared_items):
                        if pos_i in kept_pos:
                            next_items.append(item)
                        else:
                            self._inc_reject("u4_unpaired_rejected")
                            item[7]["other_rejected"] += 1
                    prepared_items = next_items

                # 第二阶段：按优先顺序提交正式委托
                for sig, board, ref_px, lu_px, ld_px, order_limit_px, sized, cell in prepared_items:
                    c = sig.code
                    t_send_ns = dec_ns + self.send_lag_ns
                    t_send_abs = day_offset_ns + t_send_ns
                    oid = _next_order_id("en")
                    lid = _next_leg_id()
                    est_impact_rmb = float(sized.planned_notional_rmb) * max(0.0, float(sig.cost_est_bp)) * 1e-4
                    if sig.side == "buy":
                        ok, _reason = self.submit_buy_first_entry(
                            order_id=oid,
                            leg_id=lid,
                            code=c,
                            qty=sized.shares,
                            order_limit_px=order_limit_px,
                            t_decision_ns=t_send_abs - self.send_lag_ns,
                            t_order_send_ns=t_send_abs,
                            ref_px=ref_px,
                            estimated_impact_cost_rmb=est_impact_rmb,
                            beta_h=float(sig.beta_h if math.isfinite(sig.beta_h) else 1.0),
                            regime_source=str(sig.regime_source),
                        )
                    else:
                        ok, _reason = self.submit_sell_first_entry(
                            order_id=oid,
                            leg_id=lid,
                            code=c,
                            qty=sized.shares,
                            order_limit_px=order_limit_px,
                            t_decision_ns=t_send_abs - self.send_lag_ns,
                            t_order_send_ns=t_send_abs,
                            ref_px=ref_px,
                            estimated_impact_cost_rmb=est_impact_rmb,
                            beta_h=float(sig.beta_h if math.isfinite(sig.beta_h) else 1.0),
                            regime_source=str(sig.regime_source),
                        )
                    if not ok:
                        if _reason in (
                            "insufficient_free_cash",
                            "insufficient_free_cash_and_margin_credit",
                            "insufficient_buyback_reserve_topup",
                        ):
                            cash_insufficient_rejects += 1
                        cell["other_rejected"] += 1
                        continue

                    if is_unilateral_batch:
                        unilateral_leg_ids.add(lid)
                    cell["submitted"] += 1
                    t_fill_abs = day_offset_ns + int(
                        sig.entry_snap_ns if sig.entry_snap_ns is not None else (t_send_ns + 1_000_000)
                    )
                    if t_fill_abs < t_send_abs:
                        t_fill_abs = t_send_abs + 1_000_000
                    t_ack_abs = t_fill_abs + self.ack_lag_ns
                    fill_px = float(sig.entry_exec_px if sig.entry_exec_px is not None else ref_px)
                    fill_ratio = float(sig.entry_filled_ratio)
                    if sig.side == "buy" and fill_px > order_limit_px + _EPS_CASH:
                        q_fill = 0
                    elif sig.side == "sell" and fill_px < order_limit_px - _EPS_CASH:
                        q_fill = 0
                    else:
                        q_fill = int(math.floor(sized.shares * fill_ratio + 1e-9))
                    if (
                        q_fill > 0
                        and math.isfinite(float(sig.marginal_t0_capacity_bp_per_rmb))
                        and float(sig.marginal_t0_capacity_bp_per_rmb) != 0.0
                    ):
                        self.marginal_t0_capacity_bp_per_rmb[c] = float(sig.marginal_t0_capacity_bp_per_rmb)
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
                local_ns = ts_abs - _offset(self.current_date)
                fut_now = _causal_intraday_fut(self.current_date, local_ns) if self.allow_intraday_futures_hedge else None
                fut_lim_now = daily_futures_limit_states.get(self.current_date) if daily_futures_limit_states else None
                if leg_role == "buy_first_entry":
                    self.on_buy_first_entry_ack(oid, ts_abs)
                    leg = self._open_legs.get(lid)
                    if leg is not None and leg.remaining_shares > 0:
                        active_leg_signals[lid] = sig
                        if lid in unilateral_leg_ids and lid not in counted_unilateral_legs:
                            counted_unilateral_legs.add(lid)
                            self.unilateral_signal_filled_entries += 1
                        if self.allow_intraday_futures_hedge:
                            self.rebalance_dynamic_hedge(ts_abs, futures_marks=fut_now, futures_limit_states=fut_lim_now, now_clock_ns=local_ns)
                        exit_send_abs = max(ts_abs + self.send_lag_ns, _offset(sig.date) + int(sig.exit_at_ns))
                        if sig.w4_bellman_checkpoints and w4_eval_bellman_fn is not None:
                            d_off_ck = _offset(sig.date)
                            for ck in sig.w4_bellman_checkpoints:
                                ck_ns = int(ck["sub_t_ns"])
                                ck_abs = d_off_ck + ck_ns
                                if ts_abs < ck_abs < exit_send_abs:
                                    _push(ck_abs, _PHASE_DECISION_BATCH, "w4_bellman_check", (lid, sig, ck))
                        _push(exit_send_abs, _PHASE_EXIT_SEND, "exit_send", (lid, sig, False))
                elif leg_role == "sell_first_entry":
                    self.on_sell_first_entry_ack(oid, ts_abs)
                    leg = self._open_legs.get(lid)
                    if leg is not None and leg.remaining_shares > 0:
                        active_leg_signals[lid] = sig
                        if lid in unilateral_leg_ids and lid not in counted_unilateral_legs:
                            counted_unilateral_legs.add(lid)
                            self.unilateral_signal_filled_entries += 1
                        if self.allow_intraday_futures_hedge:
                            self.rebalance_dynamic_hedge(ts_abs, futures_marks=fut_now, futures_limit_states=fut_lim_now, now_clock_ns=local_ns)
                        exit_send_abs = max(ts_abs + self.send_lag_ns, _offset(sig.date) + int(sig.exit_at_ns))
                        if sig.w4_bellman_checkpoints and w4_eval_bellman_fn is not None:
                            d_off_ck = _offset(sig.date)
                            for ck in sig.w4_bellman_checkpoints:
                                ck_ns = int(ck["sub_t_ns"])
                                ck_abs = d_off_ck + ck_ns
                                if ts_abs < ck_abs < exit_send_abs:
                                    _push(ck_abs, _PHASE_DECISION_BATCH, "w4_bellman_check", (lid, sig, ck))
                        _push(exit_send_abs, _PHASE_EXIT_SEND, "exit_send", (lid, sig, False))
                elif leg_role in ("buy_first_exit", "sell_first_exit"):
                    if leg_role == "buy_first_exit":
                        self.on_buy_first_exit_ack(oid, ts_abs)
                    else:
                        self.on_sell_first_exit_ack(oid, ts_abs)
                    leg_after = self._open_legs.get(lid)
                    if leg_after is None or leg_after.closed:
                        active_leg_signals.pop(lid, None)
                    if self.allow_intraday_futures_hedge:
                        self.rebalance_dynamic_hedge(ts_abs, futures_marks=fut_now, futures_limit_states=fut_lim_now, now_clock_ns=local_ns)
                    # R1-P0-5：多老仓水线组合换仓，等全部老仓腿均已完成 ack/释放或转 F5 后，按真实已回执可用现金定量挑战者 B
                    gid_rep = leg_to_rep_group.pop(lid, None)
                    rep_item: tuple[Any, ...] | None = None
                    grp_any_closed = False
                    if gid_rep is not None and gid_rep in rep_groups:
                        grp = rep_groups[gid_rep]
                        grp["any_closed"] = bool(grp["any_closed"] or leg_after is None or leg_after.closed)
                        grp["pending_lids"].discard(lid)
                        if not grp["pending_lids"]:
                            grp_any_closed = bool(grp["any_closed"])
                            rep_groups.pop(gid_rep, None)
                            rep_item = grp["challenger"]
                    if rep_item is not None and grp_any_closed:
                        sig_b, brd_b, ref_b, lu_b, ld_b, ol_b, tgt_b = rep_item
                        d_off_b = _offset(sig_b.date)
                        if (
                            sig_b.date == self.current_date
                            and ts_abs + self.send_lag_ns < d_off_b + int(sig_b.exit_at_ns)
                            and (sig_b.code, sig_b.side) not in self._active_locks
                            and self.total_reserve_deficit_rmb <= 1e-6
                            and not (sig_b.side == "buy" and self.sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY)
                        ):
                            uncomm_b = self.uncommitted_sellable_shares(sig_b.code)
                            if uncomm_b > 0:
                                avail_b = self.free_cash_rmb + (
                                    self.available_margin_credit_rmb if self.intraday_margin_credit_rmb > 0.0 else 0.0
                                )
                                shares_b = 0
                                est_imp_b = 0.0
                                fill_px_b = float(sig_b.entry_exec_px if sig_b.entry_exec_px is not None else ref_b)
                                fill_ratio_b = float(sig_b.entry_filled_ratio)
                                if sig_b.w4_horizon_specs and w4_wf_solve_fn is not None:
                                    wf_b = w4_wf_solve_fn(
                                        [{
                                            "sig": sig_b,
                                            "spec": (sig_b.w4_sizing_spec or next(iter(sig_b.w4_horizon_specs.values()))),
                                            "horizon_specs": sig_b.w4_horizon_specs,
                                            "horizon_tag": sig_b.horizon_tag,
                                            "code": sig_b.code,
                                            "uncommitted_sellable_shares": int(uncomm_b),
                                        }],
                                        avail_purchasing_power_rmb=avail_b,
                                        buy_fee_rate=self.buy_fee_rate,
                                        sell_fee_rate=self.sell_fee_rate,
                                        sell_first_mode=self.sell_first_mode,
                                        uncommitted_by_code={sig_b.code: int(uncomm_b)},
                                    )
                                    al_b = wf_b["allocations"][0]
                                    sel_h_b = al_b.get("selected_horizon")
                                    if sel_h_b is not None and str(sel_h_b) in sig_b.w4_horizon_specs:
                                        sig_b = _apply_horizon_meta(sig_b, str(sel_h_b), sig_b.w4_horizon_specs[str(sel_h_b)])
                                    shares_b = int(al_b["q_star"])
                                    ev_b = al_b["eval_result"]
                                    if shares_b > 0 and ev_b is not None:
                                        ol_b = float(ev_b.price_cage_limit_px)
                                        fill_px_b = float(ev_b.entry_exec_px)
                                        fill_ratio_b = min(float(sig_b.entry_filled_ratio), float(ev_b.entry_filled_ratio))
                                        est_imp_b = float(ev_b.entry_impact_rmb) + float(ev_b.exit_impact_rmb) + float(ev_b.total_fee_rmb)
                                        sig_b = replace(
                                            sig_b,
                                            suggested_order_rmb=float(shares_b) * ref_b,
                                            entry_exec_px=fill_px_b,
                                            exit_exec_px=(
                                                float(ev_b.exit_exec_px)
                                                if ((sig_b.w4_sizing_spec is not None and sig_b.w4_sizing_spec.realized_exit_base_px is not None) or sig_b.exit_exec_px is None)
                                                else float(sig_b.exit_exec_px)
                                            ),
                                            order_limit_px=ol_b,
                                            entry_filled_ratio=fill_ratio_b,
                                            marginal_t0_capacity_bp_per_rmb=float(al_b["marginal_net_per_rmb"]),
                                        )
                                elif sig_b.w4_sizing_spec is not None and w4_solve_q_star_fn is not None and w4_wf_eval_fn is not None:
                                    sp_b = sig_b.w4_sizing_spec
                                    q_res_b = w4_solve_q_star_fn(
                                        board=sp_b.board,
                                        side=sp_b.side,
                                        ref_price=sp_b.ref_price,
                                        limit_down_px=ld_b,
                                        limit_up_px=lu_b,
                                        gross_edge_lcb_bp=sp_b.gross_edge_lcb_bp,
                                        horizon_minutes=sp_b.horizon_minutes,
                                        lambda_t_bp_per_min=sp_b.lambda_t_bp_per_min,
                                        d10_opp_rmb=sp_b.d10_opp_rmb,
                                        prior_20d_3m_turnover_med_rmb=sp_b.prior_20d_3m_turnover_med_rmb,
                                        phi=sp_b.phi,
                                        buy_fee_rate=self.buy_fee_rate,
                                        sell_fee_rate=self.sell_fee_rate,
                                        free_cash_rmb=avail_b,
                                        sellable_shares=uncomm_b,
                                        base_half_spread_bp=sp_b.base_half_spread_bp,
                                        exit_impact_base_ucb_bp=sp_b.exit_impact_base_ucb_bp,
                                        exit_impact_slope_bp_per_util=sp_b.exit_impact_slope_bp_per_util,
                                        book_entry_curve=(
                                            (np.asarray(sp_b.book_entry_curve_xs), np.asarray(sp_b.book_entry_curve_ys))
                                            if (sp_b.book_entry_curve_xs is not None and sp_b.book_entry_curve_ys is not None)
                                            else None
                                        ),
                                        book_exit_curve=(
                                            (np.asarray(sp_b.book_exit_curve_xs), np.asarray(sp_b.book_exit_curve_ys))
                                            if (sp_b.book_exit_curve_xs is not None and sp_b.book_exit_curve_ys is not None)
                                            else None
                                        ),
                                        maker_exit_curve=(
                                            (np.asarray(sp_b.maker_exit_curve_xs), np.asarray(sp_b.maker_exit_curve_ys))
                                            if (sp_b.maker_exit_curve_xs is not None and sp_b.maker_exit_curve_ys is not None)
                                            else None
                                        ),
                                        order_type=sp_b.order_type,
                                        max_entry_notional_rmb=sp_b.max_entry_notional_rmb,
                                        calibrated_maker_cap_rmb=sp_b.calibrated_maker_cap_rmb,
                                        edge_is_base_spread_net=sp_b.edge_is_base_spread_net,
                                        entry_base_px=sp_b.entry_base_px,
                                        clip_exec_prices_to_limits=sp_b.clip_exec_prices_to_limits,
                                        bid1=sp_b.bid1,
                                        ask1=sp_b.ask1,
                                        last_px=sp_b.last_px,
                                    )
                                    shares_b = int(q_res_b.q_star)
                                    if shares_b > 0:
                                        ev_b = w4_wf_eval_fn(
                                            spec=sp_b,
                                            qty=shares_b,
                                            exit_base_px=sp_b.realized_exit_base_px,
                                            buy_fee_rate=self.buy_fee_rate,
                                            sell_fee_rate=self.sell_fee_rate,
                                            sell_first_mode=self.sell_first_mode,
                                            use_realized_entry_sweep=(sp_b.realized_entry_base_px is not None),
                                        )
                                        ol_b = float(ev_b.price_cage_limit_px)
                                        fill_px_b = float(ev_b.entry_exec_px)
                                        fill_ratio_b = min(float(sig_b.entry_filled_ratio), float(ev_b.entry_filled_ratio))
                                        est_imp_b = float(ev_b.entry_impact_rmb) + float(ev_b.exit_impact_rmb) + float(ev_b.total_fee_rmb)
                                        sig_b = replace(
                                            sig_b,
                                            suggested_order_rmb=float(shares_b) * ref_b,
                                            entry_exec_px=fill_px_b,
                                            exit_exec_px=(
                                                float(ev_b.exit_exec_px)
                                                if (sp_b.realized_exit_base_px is not None or sig_b.exit_exec_px is None)
                                                else float(sig_b.exit_exec_px)
                                            ),
                                            order_limit_px=ol_b,
                                            entry_filled_ratio=fill_ratio_b,
                                            marginal_t0_capacity_bp_per_rmb=float(q_res_b.marginal_t0_capacity_bp_per_rmb),
                                        )
                                else:
                                    fc_b: float | None = None
                                    if sig_b.side == "buy":
                                        fc_b = avail_b * ref_b / (ol_b * (1.0 + self.buy_fee_rate))
                                    elif self.sell_first_mode == SELL_FIRST_MODE_STRICT:
                                        ps_top_b = max(0.0, lu_b * (1.0 + self.buy_fee_rate) - ol_b * (1.0 - self.sell_fee_rate))
                                        if ps_top_b > 0.0:
                                            fc_b = (avail_b / ps_top_b) * ref_b
                                    sized_b = size_sliced_t0_order(
                                        board=brd_b,
                                        side=sig_b.side,
                                        ref_price=ref_b,
                                        target_ticket_rmb=tgt_b,
                                        prior_20d_3m_turnover_med_rmb=float(sig_b.prior_20d_3m_turnover_med_rmb),
                                        pre_opp_l2_depth_rmb=float(sig_b.pre_opp_l2_depth_rmb),
                                        inv_cap_rmb=float(uncomm_b) * ref_b,
                                        sellable_shares=uncomm_b,
                                        free_cash_cap_rmb=fc_b,
                                        min_notional_mode=min_notional_mode,
                                    )
                                    shares_b = int(sized_b.shares)
                                    est_imp_b = float(sized_b.planned_notional_rmb) * max(0.0, float(sig_b.cost_est_bp)) * 1e-4
                                if shares_b > 0:
                                    oid_b = _next_order_id("en")
                                    lid_b = _next_leg_id()
                                    t_send_b = ts_abs
                                    if sig_b.side == "buy":
                                        ok_b, _ = self.submit_buy_first_entry(
                                            order_id=oid_b, leg_id=lid_b, code=sig_b.code, qty=shares_b,
                                            order_limit_px=ol_b, t_decision_ns=t_send_b, t_order_send_ns=t_send_b,
                                            ref_px=ref_b, estimated_impact_cost_rmb=est_imp_b,
                                            beta_h=float(sig_b.beta_h if math.isfinite(sig_b.beta_h) else 1.0),
                                            regime_source=str(sig_b.regime_source),
                                        )
                                    else:
                                        ok_b, _ = self.submit_sell_first_entry(
                                            order_id=oid_b, leg_id=lid_b, code=sig_b.code, qty=shares_b,
                                            order_limit_px=ol_b, t_decision_ns=t_send_b, t_order_send_ns=t_send_b,
                                            ref_px=ref_b, estimated_impact_cost_rmb=est_imp_b,
                                            beta_h=float(sig_b.beta_h if math.isfinite(sig_b.beta_h) else 1.0),
                                            regime_source=str(sig_b.regime_source),
                                        )
                                    if ok_b:
                                        t_fill_b = t_send_b + 1_000_000
                                        t_ack_b = t_fill_b + self.ack_lag_ns
                                        if sig_b.side == "buy" and fill_px_b > ol_b + _EPS_CASH:
                                            q_fb = 0
                                        elif sig_b.side == "sell" and fill_px_b < ol_b - _EPS_CASH:
                                            q_fb = 0
                                        else:
                                            q_fb = int(math.floor(shares_b * fill_ratio_b + 1e-9))
                                        if q_fb > 0:
                                            w4_rep_executed += 1
                                            if (
                                                math.isfinite(float(sig_b.marginal_t0_capacity_bp_per_rmb))
                                                and float(sig_b.marginal_t0_capacity_bp_per_rmb) != 0.0
                                            ):
                                                self.marginal_t0_capacity_bp_per_rmb[sig_b.code] = float(
                                                    sig_b.marginal_t0_capacity_bp_per_rmb
                                                )
                                        fr_b = self.buy_fee_rate if sig_b.side == "buy" else self.sell_fee_rate
                                        fev_b = FillEvent(
                                            order_id=oid_b,
                                            leg_role=("buy_first_entry" if sig_b.side == "buy" else "sell_first_entry"),
                                            code=sig_b.code, side=sig_b.side,
                                            t_order_send_ns=t_send_b, t_fill_exch_ns=t_fill_b, t_ack_ns=t_ack_b,
                                            filled_shares=q_fb, fill_px=fill_px_b, fee_rmb=float(q_fb) * fill_px_b * fr_b,
                                        )
                                        _push(t_fill_b, _PHASE_FILL_EXCH, "fill", (fev_b, lid_b, sig_b))
                                        _push(t_ack_b, _PHASE_ACK, "ack", (oid_b, fev_b.leg_role, lid_b, sig_b))

            elif kind == "w4_bellman_check":
                # R1-P0-4 / B2: 决策前仅用 <= sub_t_ns 因果字段与实时 leg.remaining_shares 重算冲击；退出后再按 100% IOC 扫单计价
                lid, sig_ck, ck = payload
                leg = self._open_legs.get(lid)
                if (
                    leg is None
                    or leg.closed
                    or leg.remaining_shares <= 0
                    or lid in bellman_stopped_lids
                    or lid in replaced_leg_ids
                    or w4_eval_bellman_fn is None
                    or w4_bellman_cfg is None
                ):
                    continue
                if any(o.leg_id == lid for o in self._pending_exit_orders.values()):
                    continue
                sub_t_ns = int(ck["sub_t_ns"])
                if sub_t_ns >= int(sig_ck.exit_at_ns):
                    continue
                qty_live = int(leg.remaining_shares)
                brd_ck = self._board_for_code(leg.code)
                mark_ck = float(ck.get("mark_price", self.last_mark_px.get(leg.code, sig_ck.ref_price or 1.0)))
                ld_raw_ck = ck.get("ld_px")
                lu_raw_ck = ck.get("lu_px")
                sub_ld = (
                    float(ld_raw_ck)
                    if (ld_raw_ck is not None and math.isfinite(float(ld_raw_ck)) and float(ld_raw_ck) > 0.0)
                    else float(self.limit_down_px.get(leg.code, compute_limit_prices(mark_ck, brd_ck)[0]))
                )
                sub_lu = (
                    float(lu_raw_ck)
                    if (lu_raw_ck is not None and math.isfinite(float(lu_raw_ck)) and float(lu_raw_ck) > 0.0)
                    else float(self.limit_up_px.get(leg.code, compute_limit_prices(mark_ck, brd_ck)[1]))
                )
                spec_sweep_live: W4ConcaveSizingSpec | None = None
                if sig_ck.w4_sizing_spec is not None and w4_eval_bellman_live_costs_fn is not None:
                    c_sweep_live_bp, c_maker_live_bp, spec_sweep_live = w4_eval_bellman_live_costs_fn(
                        sig_ck.w4_sizing_spec,
                        qty=qty_live,
                        sub_pre_bid1=ck.get("sub_pre_bid1"),
                        sub_pre_ask1=ck.get("sub_pre_ask1"),
                        sub_spread_bp=ck.get("sub_spread_bp"),
                        sub_pre_d10_opp_rmb=ck.get("sub_pre_d10_opp_rmb"),
                        sub_pre_sweep_25k_bp=ck.get("sub_pre_sweep_25k_bp"),
                        sub_pre_sweep_100k_bp=ck.get("sub_pre_sweep_100k_bp"),
                        ld_px=sub_ld,
                        lu_px=sub_lu,
                        mark_price=mark_ck,
                        buy_fee_rate=self.buy_fee_rate,
                        sell_fee_rate=self.sell_fee_rate,
                        sell_first_mode=self.sell_first_mode,
                    )
                    mark_ck = float(spec_sweep_live.ref_price)
                else:
                    c_sweep_live_bp = float(ck.get("c_sweep_now_bp", 0.0))
                    c_maker_live_bp = ck.get("c_maker_by_horizon_bp", 0.0)
                e_f5_arg = (
                    sig_ck.w4_expected_f5_tail_loss_bp_by_h
                    if sig_ck.w4_expected_f5_tail_loss_bp_by_h is not None
                    else ck.get("expected_f5_tail_loss_bp")
                )
                prev_cnt = bellman_hysteresis_by_lid.get(lid, 0)
                bm_res = w4_eval_bellman_fn(
                    now_ns=sub_t_ns,
                    clock_source=str(ck.get("clock_source", "unified_intraday")),
                    qty=qty_live,
                    mark_price=mark_ck,
                    board=brd_ck,
                    mu_mid_lcb_by_horizon_bp=ck.get("sub_cont_map", {}),
                    p_lock_by_horizon=ck.get("sub_haz_map", ck.get("sub_p_haz", 0.0)),
                    c_sweep_now_bp=c_sweep_live_bp,
                    c_maker_by_horizon_bp=c_maker_live_bp,
                    expected_f5_tail_loss_bp=e_f5_arg,
                    lambda_t_bp_per_min=float(self._last_lambda_t_bp_per_min),
                    consecutive_neg_checks=prev_cnt,
                    cfg=w4_bellman_cfg,
                    spread_bp=ck.get("sub_spread_bp"),
                    is_urgent_defensive=(str(ck.get("clock_source", "")) == "defensive_wakeup"),
                )
                bellman_hysteresis_by_lid[lid] = int(bm_res.get("new_consecutive_neg_checks", 0))
                trace_rec: dict[str, Any] | None = None
                if self.record_history:
                    trace_rec = {
                        "sub_t_ns": sub_t_ns,
                        "qty": qty_live,
                        "mark_price": float(mark_ck),
                        "c_sweep_live_bp": float(c_sweep_live_bp),
                        "c_maker_live_bp": (
                            float(c_maker_live_bp) if isinstance(c_maker_live_bp, (int, float)) else None
                        ),
                        "delta_v_rmb": float(bm_res.get("delta_v_rmb", 0.0)),
                        "action": str(bm_res.get("action", "hold")),
                        "reason": str(bm_res.get("reason", "")),
                        "stop_exec_px": None,
                    }
                    self.w4_inline_bellman_eval_trace.append(trace_rec)
                if bm_res.get("action") == "exit":
                    t_exit_stop = min(CLOSE_PM, sub_t_ns + 3 * SECOND)
                    if bool(ck.get("sub_exit_locked_t3", False)):
                        bellman_stopped_lids.add(lid)
                        self.w4_inline_bellman_stops += 1
                        sig_stop = replace(
                            sig_ck,
                            exit_at_ns=t_exit_stop,
                            exit_snap_ns=t_exit_stop,
                            is_exit_f5_locked=True,
                            f5_settle_date=ck.get("f5_settle_date"),
                            f5_settle_clock_ns=ck.get("f5_settle_clock_ns"),
                            f5_settle_px=ck.get("f5_settle_px"),
                        )
                    else:
                        touch_raw = ck.get("sub_exit_touch_px", ck.get("sub_exit_exec_px"))
                        if touch_raw is None or not (math.isfinite(float(touch_raw)) and float(touch_raw) > 0.0):
                            continue
                        touch_px = float(touch_raw)
                        sub_exit_sw = ck.get("sub_exit_sweep_extra_bp")
                        sub_exit_d10 = ck.get("sub_exit_d10_rmb")
                        if spec_sweep_live is None and w4_eval_bellman_ioc_stop_fn is not None:
                            sp_raw_d10 = ck.get("sub_pre_d10_opp_rmb")
                            d10_fb = (
                                float(sp_raw_d10)
                                if (sp_raw_d10 is not None and math.isfinite(float(sp_raw_d10)) and float(sp_raw_d10) > 0.0)
                                else max(1.0, float(sig_ck.pre_opp_l2_depth_rmb))
                            )
                            sp_raw_bp = ck.get("sub_spread_bp")
                            hs_fb = (
                                max(0.5, 0.5 * float(sp_raw_bp))
                                if (sp_raw_bp is not None and math.isfinite(float(sp_raw_bp)) and float(sp_raw_bp) >= 0.0)
                                else 0.5
                            )
                            spec_sweep_live = W4ConcaveSizingSpec(
                                board=brd_ck,
                                side=leg.side,
                                ref_price=mark_ck,
                                limit_down_px=sub_ld,
                                limit_up_px=sub_lu,
                                gross_edge_lcb_bp=0.0,
                                horizon_minutes=0.0,
                                d10_opp_rmb=d10_fb,
                                prior_20d_3m_turnover_med_rmb=max(1.0, float(sig_ck.prior_20d_3m_turnover_med_rmb)),
                                phi=0.70,
                                base_half_spread_bp=hs_fb,
                                calibrated_maker_cap_rmb=0.0,
                                edge_is_base_spread_net=True,
                                bid1=ck.get("sub_pre_bid1"),
                                ask1=ck.get("sub_pre_ask1"),
                                last_px=mark_ck,
                            )
                        if spec_sweep_live is not None and w4_eval_bellman_ioc_stop_fn is not None:
                            stop_px, _ev_stop = w4_eval_bellman_ioc_stop_fn(
                                spec_sweep_live,
                                qty=qty_live,
                                sub_exit_touch_px=touch_px,
                                sub_exit_sweep_extra_bp=sub_exit_sw,
                                sub_exit_d10_rmb=sub_exit_d10,
                                buy_fee_rate=self.buy_fee_rate,
                                sell_fee_rate=self.sell_fee_rate,
                                sell_first_mode=self.sell_first_mode,
                            )
                        else:
                            stop_px = float(min(sub_lu, max(sub_ld, touch_px)))
                        bellman_stopped_lids.add(lid)
                        self.w4_inline_bellman_stops += 1
                        if trace_rec is not None:
                            trace_rec["stop_exec_px"] = float(stop_px)
                        sig_stop = replace(
                            sig_ck,
                            exit_at_ns=t_exit_stop,
                            exit_snap_ns=t_exit_stop,
                            exit_exec_px=stop_px,
                            exit_ref_price=touch_px,
                            exec_mode="ioc_sweep",
                            is_exit_f5_locked=False,
                            f5_settle_date=None,
                            f5_settle_clock_ns=None,
                            f5_settle_px=None,
                        )
                    t_stop_send = _offset(sig_ck.date) + sub_t_ns + self.send_lag_ns
                    _push(t_stop_send, _PHASE_EXIT_SEND, "exit_send", (lid, sig_stop, False))

            elif kind == "exit_send":
                lid, sig, is_f5_retry = payload
                leg = self._open_legs.get(lid)
                if leg is None or leg.closed or leg.remaining_shares <= 0:
                    continue
                if any(o.leg_id == lid for o in self._pending_exit_orders.values()):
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
                    s_date_opt = sig.f5_settle_date
                    s_clk = int(sig.f5_settle_clock_ns if sig.f5_settle_clock_ns is not None else CLOSE_PM)
                    s_px_raw = sig.f5_settle_px
                    s_px = (
                        float(s_px_raw)
                        if (s_px_raw is not None and math.isfinite(float(s_px_raw)) and float(s_px_raw) > 0.0)
                        else float(self.last_mark_px[leg.code])
                    )
                    t_fill_abs = ts_abs + 1_000_000
                    if sig.exit_snap_ns is not None:
                        t_fill_abs = max(t_fill_abs, _offset(sig.date) + int(sig.exit_snap_ns))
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
                        f5_settle_date=(str(s_date_opt) if s_date_opt is not None else None),
                        f5_settle_clock_ns=(s_clk if s_date_opt is not None else None),
                        f5_settle_px=(float(s_px) if s_date_opt is not None else None),
                    )
                    _push(t_fill_abs, _PHASE_FILL_EXCH, "fill", (fev, lid, sig))
                    _push(t_ack_abs, _PHASE_ACK, "ack", (oid, leg_role, lid, sig))
                    if s_date_opt is not None:
                        s_date = str(s_date_opt)
                        if s_date in date_set and s_date >= self.current_date:
                            retry_abs = max(t_ack_abs + self.send_lag_ns, _offset(s_date) + s_clk)
                            _push(retry_abs, _PHASE_EXIT_SEND, "exit_send", (lid, sig, True))
                        else:
                            pending_f5_retries[lid] = sig
                    else:
                        pending_f5_retries[lid] = sig
                else:
                    if is_f5_retry:
                        exit_px = float(sig.f5_settle_px if sig.f5_settle_px is not None else self.last_mark_px[leg.code])
                    else:
                        exit_px = float(sig.exit_exec_px if sig.exit_exec_px is not None else self.last_mark_px[leg.code])
                        if legacy_taker_extra_slip_bp_by_code_or_fn is not None and sig.exec_mode == "maker_then_sweep":
                            tgt_t = float(target_ticket_rmb if target_ticket_rmb is not None else sig.suggested_order_rmb)
                            extra_bp = max(0.0, float(legacy_taker_extra_slip_bp_by_code_or_fn(sig, tgt_t)))
                            if extra_bp > 0.0:
                                ld_c = float(self.limit_down_px.get(leg.code, TICK_SIZE_RMB))
                                lu_c = float(self.limit_up_px.get(leg.code, exit_px * 1.2))
                                if exit_side == "sell":
                                    exit_px = max(ld_c, exit_px * (1.0 - extra_bp * 1e-4))
                                else:
                                    exit_px = min(lu_c, exit_px * (1.0 + extra_bp * 1e-4))
                    t_fill_abs = ts_abs + 1_000_000
                    if not is_f5_retry and sig.exit_snap_ns is not None:
                        t_fill_abs = max(t_fill_abs, _offset(sig.date) + int(sig.exit_snap_ns))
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
                            or c in self.rebalance_pending_shares
                            or c in self._initial_base_shares
                            or c in open_leg_codes
                        ):
                            self.mark_stock_price(c, float(px), ts_abs)
                        if c in base_shares:
                            base_marks[c] = float(px)
                    for c_b in base_shares:
                        if c_b not in c_marks and c_b in self.last_mark_px:
                            base_marks[c_b] = float(self.last_mark_px[c_b])
                else:
                    for c_b in base_shares:
                        if c_b in self.last_mark_px:
                            base_marks[c_b] = float(self.last_mark_px[c_b])

                day_base_spot_now = math.fsum(float(q) * base_marks[c] for c, q in base_shares.items() if q != 0)
                day_base_spot_pnl_rmb = day_base_spot_now - base_spot_prev
                r_spot_slice = (day_base_spot_pnl_rmb / base_spot_prev) if base_spot_prev > 0.0 else 0.0

                day_fut_overlay_mtm_rmb = 0.0
                day_fut_matched_spot_beta_pnl_rmb = 0.0
                if daily_futures_marks and d_str in daily_futures_marks:
                    f_marks = daily_futures_marks[d_str]
                    for inst, units in base_fut_units.items():
                        if inst not in f_marks:
                            continue
                        px_prev = float(base_fut_marks[inst])
                        px_f = float(f_marks[inst])
                        notional_prev = float(units) * px_prev
                        day_fut_overlay_mtm_rmb += float(units) * (px_f - px_prev)
                        base_fut_marks[inst] = px_f
                        if (
                            daily_spot_index_marks
                            and d_str in daily_spot_index_marks
                            and inst in daily_spot_index_marks[d_str]
                            and base_spot_idx_marks is not None
                            and inst in base_spot_idx_marks
                        ):
                            idx_prev = float(base_spot_idx_marks[inst])
                            idx_now = float(daily_spot_index_marks[d_str][inst])
                            r_idx = (idx_now / idx_prev - 1.0) if idx_prev > 0.0 else r_spot_slice
                            base_spot_idx_marks[inst] = idx_now
                        else:
                            r_idx = r_spot_slice
                        day_fut_matched_spot_beta_pnl_rmb += notional_prev * r_idx
                    self.mark_futures_and_settle_variation(f_marks, ts_abs, reanchor_initial_margin=True)
                    if self.dynamic_hedge_positions:
                        self.mark_dynamic_hedge_futures(
                            f_marks,
                            ts_abs,
                            reanchor_initial_margin=True,
                            futures_limit_states=(daily_futures_limit_states.get(d_str) if daily_futures_limit_states else None),
                            now_clock_ns=54_005_000_000_000,
                        )
                elif daily_spot_index_marks and d_str in daily_spot_index_marks and base_spot_idx_marks is not None:
                    for inst, idx_v in daily_spot_index_marks[d_str].items():
                        base_spot_idx_marks[str(inst)] = float(idx_v)

                if strict_audit_each_day:
                    self.assert_exact_spot_mv_audit()

                cur_ledger_eq = self.total_equity_net_rmb
                cur_eq_pair = (
                    self.initial_equity_rmb,
                    math.fsum((
                        self._cum_gross_mtm_cs.hi,
                        self._cum_gross_mtm_cs.lo,
                        -self._cum_fees_cs.hi,
                        -self._cum_fees_cs.lo,
                        -self._cum_margin_interest_cs.hi,
                        -self._cum_margin_interest_cs.lo,
                    )),
                )
                day_total_pnl_rmb = math.fsum((
                    cur_eq_pair[0], cur_eq_pair[1],
                    -ledger_equity_prev_pair[0], -ledger_equity_prev_pair[1],
                ))
                day_spot_gross_mtm = math.fsum((
                    self._cum_spot_gross_mtm_cs.hi, self._cum_spot_gross_mtm_cs.lo,
                    -day_spot_gross_mtm_prev_pair[0], -day_spot_gross_mtm_prev_pair[1],
                ))
                day_stock_fees = math.fsum((
                    self._cum_stock_fees_cs.hi, self._cum_stock_fees_cs.lo,
                    -day_stock_fees_prev_pair[0], -day_stock_fees_prev_pair[1],
                ))
                day_pure_t0_net_pnl_rmb = (day_spot_gross_mtm - day_stock_fees) - day_base_spot_pnl_rmb
                day_futures_overlay_basis_pnl_rmb = day_fut_overlay_mtm_rmb - day_fut_matched_spot_beta_pnl_rmb
                day_dyn_hedge_gross_mtm = math.fsum((
                    self._cum_dynamic_hedge_gross_mtm_cs.hi, self._cum_dynamic_hedge_gross_mtm_cs.lo,
                    -day_dyn_hedge_gross_mtm_prev_pair[0], -day_dyn_hedge_gross_mtm_prev_pair[1],
                ))
                day_dyn_hedge_fees = math.fsum((
                    self._cum_dynamic_hedge_fees_cs.hi, self._cum_dynamic_hedge_fees_cs.lo,
                    -day_dyn_hedge_fees_prev_pair[0], -day_dyn_hedge_fees_prev_pair[1],
                ))
                day_dynamic_hedge_net_pnl_rmb = day_dyn_hedge_gross_mtm - day_dyn_hedge_fees
                day_margin_interest_rmb = math.fsum((
                    self._cum_margin_interest_cs.hi, self._cum_margin_interest_cs.lo,
                    -day_margin_interest_prev_pair[0], -day_margin_interest_prev_pair[1],
                ))
                day_equal_exposure_spot_bench_pnl_rmb = day_base_spot_pnl_rmb + day_fut_matched_spot_beta_pnl_rmb
                day_four_col_excess_net_pnl_rmb = (
                    day_pure_t0_net_pnl_rmb
                    + day_futures_overlay_basis_pnl_rmb
                    + day_dynamic_hedge_net_pnl_rmb
                    - day_margin_interest_rmb
                )
                day_four_col_recon_err = abs(
                    (day_equal_exposure_spot_bench_pnl_rmb + day_four_col_excess_net_pnl_rmb) - day_total_pnl_rmb
                )
                if day_four_col_recon_err >= self.conservation_tol_rmb:
                    raise LedgerConservationError(
                        f"日度四分列损益对账违约 @date={d_str}: err={day_four_col_recon_err:.3e} >= {self.conservation_tol_rmb:.1e}"
                    )

                day_base_pnl_rmb = day_base_spot_pnl_rmb + day_fut_overlay_mtm_rmb
                day_t0_excess_pnl_rmb = day_total_pnl_rmb - day_base_pnl_rmb

                day_entries = self.filled_entries - day_filled_entries_prev
                day_notional = self.total_notional_rmb - day_notional_prev
                day_fees = math.fsum((
                    self._cum_fees_cs.hi, self._cum_fees_cs.lo,
                    -day_fees_prev_pair[0], -day_fees_prev_pair[1],
                ))
                day_relay = self.relay_funded_buys_count - day_relay_prev
                day_f5 = self.f5_locked_events - day_f5_prev
                day_mcall = self.margin_call_events - day_margin_calls_prev
                cur_rejects_total = sum(self.reject_counts.values())
                day_rejects = cur_rejects_total - day_rejects_prev
                bp_scale = 1e4 / self.initial_equity_rmb

                daily_records.append({
                    "date": d_str,
                    "end_equity_rmb": cur_ledger_eq,
                    "day_total_pnl_rmb": day_total_pnl_rmb,
                    "day_total_pnl_bp": day_total_pnl_rmb * bp_scale,
                    "day_passive_base_pnl_rmb": day_base_pnl_rmb,
                    "day_equal_exposure_spot_bench_pnl_rmb": day_equal_exposure_spot_bench_pnl_rmb,
                    "day_t0_excess_pnl_rmb": day_t0_excess_pnl_rmb,
                    "day_t0_excess_bp": day_t0_excess_pnl_rmb * bp_scale,
                    "day_pure_t0_net_pnl_rmb": day_pure_t0_net_pnl_rmb,
                    "day_pure_t0_net_bp": day_pure_t0_net_pnl_rmb * bp_scale,
                    "day_futures_overlay_mtm_pnl_rmb": day_fut_overlay_mtm_rmb,
                    "day_futures_matched_spot_beta_pnl_rmb": day_fut_matched_spot_beta_pnl_rmb,
                    "day_futures_overlay_basis_pnl_rmb": day_futures_overlay_basis_pnl_rmb,
                    "day_futures_overlay_basis_bp": day_futures_overlay_basis_pnl_rmb * bp_scale,
                    "day_dynamic_hedge_net_pnl_rmb": day_dynamic_hedge_net_pnl_rmb,
                    "day_dynamic_hedge_net_bp": day_dynamic_hedge_net_pnl_rmb * bp_scale,
                    "day_dynamic_hedge_fees_rmb": day_dyn_hedge_fees,
                    "day_margin_interest_rmb": day_margin_interest_rmb,
                    "day_margin_interest_bp": day_margin_interest_rmb * bp_scale,
                    "day_four_col_excess_net_pnl_rmb": day_four_col_excess_net_pnl_rmb,
                    "day_four_col_excess_net_bp": day_four_col_excess_net_pnl_rmb * bp_scale,
                    "day_four_col_reconciliation_err_rmb": day_four_col_recon_err,
                    "day_filled_entries": day_entries,
                    "day_notional_rmb": day_notional,
                    "day_turnover_pct": day_notional / self.initial_equity_rmb * 100.0,
                    "day_fees_rmb": day_fees,
                    "day_relay_funded_buys": day_relay,
                    "day_f5_locked_events": day_f5,
                    "day_margin_call_events": day_mcall,
                    "day_rejects": day_rejects,
                    "eod_free_cash_rmb": self.free_cash_rmb,
                    "eod_margin_borrowed_principal_rmb": self.margin_borrowed_principal_rmb,
                    "eod_reserved_buyback_cash_rmb": self.reserved_buyback_cash_rmb,
                    "eod_futures_initial_margin_rmb": self.futures_initial_margin_rmb,
                    "eod_futures_variation_cash_rmb": self.futures_variation_cash_rmb,
                    "eod_open_f5_legs": sum(1 for leg in self._open_legs.values() if not leg.closed),
                })

                ledger_equity_prev_pair = cur_eq_pair
                base_spot_prev = day_base_spot_now
                day_filled_entries_prev = self.filled_entries
                day_notional_prev = self.total_notional_rmb
                day_fees_prev_pair = self._cum_fees_cs.pair()
                day_stock_fees_prev_pair = self._cum_stock_fees_cs.pair()
                day_spot_gross_mtm_prev_pair = self._cum_spot_gross_mtm_cs.pair()
                day_dyn_hedge_gross_mtm_prev_pair = self._cum_dynamic_hedge_gross_mtm_cs.pair()
                day_dyn_hedge_fees_prev_pair = self._cum_dynamic_hedge_fees_cs.pair()
                day_margin_interest_prev_pair = self._cum_margin_interest_cs.pair()
                day_relay_prev = self.relay_funded_buys_count
                day_f5_prev = self.f5_locked_events
                day_margin_calls_prev = self.margin_call_events
                day_rejects_prev = cur_rejects_total

                # 2) 若存在下一交易日，执行 T+1 日终结转（含除权复权、F5 跌停跨夜融资计息与自然月首日 PIT 调仓）
                if d_idx + 1 < len(dates_sorted):
                    next_d = dates_sorted[d_idx + 1]
                    ca_next = daily_corp_actions.get(next_d) if daily_corp_actions else None
                    roll_info = self.end_of_day_rollover(
                        next_d,
                        next_limit_ups=(daily_limit_ups.get(next_d) if daily_limit_ups else None),
                        next_limit_downs=(daily_limit_downs.get(next_d) if daily_limit_downs else None),
                        futures_limit_states=(daily_futures_limit_states.get(next_d) if daily_futures_limit_states else None),
                        corp_actions=ca_next,
                    )
                    corp_actions_total_applied += int(roll_info.get("corp_actions_applied", 0))
                    if ca_next:
                        for c_ca, ca_rec in ca_next.items():
                            sm_ca = float(ca_rec.get("share_mult", 1.0))
                            cd_ca = float(ca_rec.get("cash_div_per_share", 0.0))
                            if (
                                not (math.isfinite(sm_ca) and sm_ca > 0.0)
                                or not (math.isfinite(cd_ca) and cd_ca >= 0.0)
                                or (abs(sm_ca - 1.0) <= 1e-6 and cd_ca <= 0.0)
                            ):
                                continue
                            if c_ca in base_shares and base_shares[c_ca] > 0:
                                old_bq = base_shares[c_ca]
                                old_bp = float(base_marks.get(c_ca, self.last_mark_px.get(c_ca, 0.0)))
                                if old_bp > 0.0:
                                    new_bq = int(math.floor(float(old_bq) * sm_ca + 1e-9))
                                    new_bp = max(TICK_SIZE_RMB, (old_bp - cd_ca) / sm_ca)
                                    base_spot_prev += float(new_bq) * new_bp - float(old_bq) * old_bp
                                    if new_bq > 0:
                                        base_shares[c_ca] = new_bq
                                    else:
                                        base_shares.pop(c_ca, None)
                                    base_marks[c_ca] = new_bp
                    if monthly_pit_rebalance and monthly_target_weights_by_date and next_d[:7] != d_str[:7]:
                        w_next = monthly_target_weights_by_date.get(next_d)
                        if w_next:
                            raw_prev_close = (
                                dict(daily_close_marks.get(d_str, {})) if daily_close_marks else {}
                            )
                            if ca_next:
                                for c_ca, ca_rec in ca_next.items():
                                    old_p_raw = raw_prev_close.get(c_ca)
                                    if old_p_raw is None:
                                        continue
                                    old_p = float(old_p_raw)
                                    sm_ca = float(ca_rec.get("share_mult", 1.0))
                                    cd_ca = float(ca_rec.get("cash_div_per_share", 0.0))
                                    if (
                                        not (math.isfinite(old_p) and old_p > 0.0)
                                        or not (math.isfinite(sm_ca) and sm_ca > 0.0)
                                        or not (math.isfinite(cd_ca) and cd_ca >= 0.0)
                                        or (abs(sm_ca - 1.0) <= 1e-6 and cd_ca <= 0.0)
                                    ):
                                        continue
                                    raw_prev_close[c_ca] = max(TICK_SIZE_RMB, (old_p - cd_ca) / sm_ca)
                            ref_m = {
                                **base_marks,
                                **self.last_mark_px,
                                **raw_prev_close,
                            }
                            base_mv_cur = math.fsum(
                                float(q_b) * float(ref_m.get(c_b, 0.0))
                                for c_b, q_b in base_shares.items()
                                if q_b > 0 and float(ref_m.get(c_b, 0.0)) > 0.0
                            )
                            if base_mv_cur > 0.0:
                                delta_q_map: dict[str, int] = {}
                                all_reb_codes = set(base_shares.keys()) | set(w_next.keys())
                                for c_rb in sorted(all_reb_codes):
                                    px_rb = float(ref_m.get(c_rb, 0.0))
                                    if not (math.isfinite(px_rb) and px_rb > 0.0):
                                        continue
                                    wt_rb = max(0.0, float(w_next.get(c_rb, 0.0)))
                                    brd_rb = self._board_for_code(c_rb)
                                    if brd_rb == "688":
                                        raw_t = int(math.floor(base_mv_cur * wt_rb / px_rb))
                                        tgt_q = raw_t if raw_t >= 200 else 0
                                    else:
                                        tgt_q = (int(math.floor(base_mv_cur * wt_rb / px_rb)) // 100) * 100
                                    dq_rb = tgt_q - int(base_shares.get(c_rb, 0))
                                    if dq_rb != 0:
                                        delta_q_map[c_rb] = dq_rb
                                if delta_q_map:
                                    reb_res = self.apply_monthly_pit_base_rebalance(
                                        delta_shares=delta_q_map,
                                        ref_marks=ref_m,
                                        ts_abs_ns=_offset(next_d),
                                    )
                                    for c_ap, dq_ap in reb_res["applied_deltas"].items():
                                        px_ap = float(ref_m[c_ap])
                                        new_bq_ap = int(base_shares.get(c_ap, 0)) + int(dq_ap)
                                        if new_bq_ap > 0:
                                            base_shares[c_ap] = new_bq_ap
                                        else:
                                            base_shares.pop(c_ap, None)
                                        base_marks[c_ap] = px_ap
                                        base_spot_prev += float(dq_ap) * px_ap
                                    if reb_res["applied_deltas"]:
                                        monthly_rebalance_events += 1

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

        bp_scale = 1e4 / self.initial_equity_rmb
        total_pnl_rmb = self.total_equity_net_rmb - self.initial_equity_rmb
        total_t0_excess_pnl_rmb = math.fsum(r["day_t0_excess_pnl_rmb"] for r in daily_records)
        total_pure_t0_net_pnl_rmb = math.fsum(r["day_pure_t0_net_pnl_rmb"] for r in daily_records)
        total_futures_overlay_basis_pnl_rmb = math.fsum(r["day_futures_overlay_basis_pnl_rmb"] for r in daily_records)
        total_dynamic_hedge_net_pnl_rmb = math.fsum(r["day_dynamic_hedge_net_pnl_rmb"] for r in daily_records)
        total_margin_interest_rmb = math.fsum(r["day_margin_interest_rmb"] for r in daily_records)
        total_equal_exposure_spot_bench_pnl_rmb = math.fsum(
            r["day_equal_exposure_spot_bench_pnl_rmb"] for r in daily_records
        )
        four_col_excess_net_pnl_rmb = math.fsum(
            (
                total_pure_t0_net_pnl_rmb,
                total_futures_overlay_basis_pnl_rmb,
                total_dynamic_hedge_net_pnl_rmb,
                -total_margin_interest_rmb,
            )
        )
        reported_four_col_excess_sum = math.fsum(r["day_four_col_excess_net_pnl_rmb"] for r in daily_records)
        four_col_recon_err = abs(four_col_excess_net_pnl_rmb - reported_four_col_excess_sum)
        acct_total_four_col_recon_err = abs(
            (total_equal_exposure_spot_bench_pnl_rmb + four_col_excess_net_pnl_rmb) - total_pnl_rmb
        )
        if four_col_recon_err >= self.conservation_tol_rmb or acct_total_four_col_recon_err >= self.conservation_tol_rmb:
            raise LedgerConservationError(
                f"汇总四分列对账违约: excess_err={four_col_recon_err:.3e}, acct_err={acct_total_four_col_recon_err:.3e}"
            )

        by_side = self.get_by_side_breakdown(total_t0_excess_pnl_rmb=total_pure_t0_net_pnl_rmb)
        inv_insuff_rate = (
            float(inventory_insufficient_rejects) / float(total_signal_attempts)
            if total_signal_attempts > 0
            else 0.0
        )
        inv_bind_rate = (
            float(inventory_binding_count) / float(total_signal_attempts)
            if total_signal_attempts > 0
            else 0.0
        )
        daily_turnover_multiple = (
            self.total_notional_rmb / (float(len(dates_sorted)) * self.initial_equity_rmb)
            if dates_sorted and self.initial_equity_rmb > 0.0
            else 0.0
        )

        four_col_doc = {
            "pure_t0_net_pnl_rmb": total_pure_t0_net_pnl_rmb,
            "pure_t0_net_bp": total_pure_t0_net_pnl_rmb * bp_scale,
            "futures_overlay_basis_pnl_rmb": total_futures_overlay_basis_pnl_rmb,
            "futures_overlay_basis_bp": total_futures_overlay_basis_pnl_rmb * bp_scale,
            "dynamic_hedge_net_pnl_rmb": total_dynamic_hedge_net_pnl_rmb,
            "dynamic_hedge_net_bp": total_dynamic_hedge_net_pnl_rmb * bp_scale,
            "cum_margin_interest_rmb": total_margin_interest_rmb,
            "cum_margin_interest_bp": total_margin_interest_rmb * bp_scale,
            "margin_interest_drag_rmb": -total_margin_interest_rmb,
            "margin_interest_drag_bp": -total_margin_interest_rmb * bp_scale,
            "equal_exposure_spot_bench_pnl_rmb": total_equal_exposure_spot_bench_pnl_rmb,
            "four_column_excess_net_pnl_rmb": four_col_excess_net_pnl_rmb,
            "four_column_excess_net_bp": four_col_excess_net_pnl_rmb * bp_scale,
            "four_column_reconciliation_err_rmb": four_col_recon_err,
            "account_total_four_col_reconciliation_err_rmb": acct_total_four_col_recon_err,
        }

        return {
            "dates": dates_sorted,
            "daily_records": daily_records,
            "final_snapshot": self.snapshot().__dict__,
            "summary": {
                "sell_first_mode": self.sell_first_mode,
                "initial_equity_rmb": self.initial_equity_rmb,
                "final_equity_rmb": self.total_equity_net_rmb,
                "total_pnl_rmb": total_pnl_rmb,
                "total_pnl_bp": total_pnl_rmb * bp_scale,
                "total_t0_excess_pnl_rmb": total_t0_excess_pnl_rmb,
                "total_t0_excess_bp": math.fsum(r["day_t0_excess_bp"] for r in daily_records),
                "pure_t0_net_pnl_rmb": total_pure_t0_net_pnl_rmb,
                "pure_t0_net_bp": total_pure_t0_net_pnl_rmb * bp_scale,
                "futures_overlay_basis_pnl_rmb": total_futures_overlay_basis_pnl_rmb,
                "futures_overlay_basis_bp": total_futures_overlay_basis_pnl_rmb * bp_scale,
                "dynamic_hedge_net_pnl_rmb": total_dynamic_hedge_net_pnl_rmb,
                "dynamic_hedge_net_bp": total_dynamic_hedge_net_pnl_rmb * bp_scale,
                "dynamic_hedge_gross_mtm_rmb": self.cum_dynamic_hedge_gross_mtm_rmb,
                "dynamic_hedge_fees_rmb": self.cum_dynamic_hedge_fees_rmb,
                "dynamic_hedge_slippage_rmb": self.cum_dynamic_hedge_slippage_rmb,
                "dynamic_hedge_trades_count": self.dynamic_hedge_trades_count,
                "dynamic_hedge_notional_rmb": self.dynamic_hedge_notional_rmb,
                "peak_unhedged_beta_notional_rmb": self.peak_unhedged_beta_notional_rmb,
                "peak_post_hedge_residual_beta_notional_rmb": self.peak_post_hedge_residual_beta_notional_rmb,
                "cum_margin_interest_rmb": total_margin_interest_rmb,
                "cum_margin_interest_bp": total_margin_interest_rmb * bp_scale,
                "margin_interest_drag_rmb": -total_margin_interest_rmb,
                "margin_interest_drag_bp": -total_margin_interest_rmb * bp_scale,
                "equal_exposure_spot_bench_pnl_rmb": total_equal_exposure_spot_bench_pnl_rmb,
                "four_column_excess_net_pnl_rmb": four_col_excess_net_pnl_rmb,
                "four_column_excess_net_bp": four_col_excess_net_pnl_rmb * bp_scale,
                "four_column_reconciliation_err_rmb": four_col_recon_err,
                "account_total_four_col_reconciliation_err_rmb": acct_total_four_col_recon_err,
                "four_column_pnl_decomposition": four_col_doc,
                "cum_fees_rmb": self.cum_fees_rmb,
                "cum_stock_fees_rmb": self.cum_stock_fees_rmb,
                "total_notional_rmb": self.total_notional_rmb,
                "daily_turnover_multiple": daily_turnover_multiple,
                "filled_entries": self.filled_entries,
                "filled_exits": self.filled_exits,
                "confirmed_wakeup_filled_entries": self.confirmed_wakeup_filled_entries,
                "grid18_filled_entries": self.grid18_filled_entries,
                "unilateral_signal_filled_entries": self.unilateral_signal_filled_entries,
                "total_signal_attempts": total_signal_attempts,
                "inventory_insufficient_rejects": inventory_insufficient_rejects,
                "cash_insufficient_rejects": cash_insufficient_rejects,
                "sellable_inventory_insufficiency_rate": inv_insuff_rate,
                "sellable_inventory_binding_rate": inv_bind_rate,
                "odd_lot_residual_shares": int(sum(abs(v) for v in self.rebalance_pending_shares.values())),
                "odd_lot_residual_events": int(self.odd_lot_residual_events),
                "rebalance_pending_notional_rmb": float(
                    math.fsum(abs(float(q)) * self.last_mark_px.get(c, 0.0) for c, q in self.rebalance_pending_shares.items())
                ),
                "rebalance_pending_mtm_pnl_rmb": float(self.cum_rebalance_pending_mtm_pnl_rmb),
                "dynamic_hedge_deadband_skips": int(self.dynamic_hedge_deadband_skips),
                "w4_rmb_replacement_enabled": bool(enable_w4_rmb_replacement),
                "w4_rmb_replacement_evals": int(w4_rep_evals),
                "w4_rmb_replacement_triggered_count": int(w4_rep_triggered),
                "w4_rmb_replacement_executed_count": int(w4_rep_executed),
                "w4_rmb_replacement_blocked_limit_lock_count": int(w4_rep_blocked_lock),
                "w4_rmb_replacement_rejected_hysteresis_count": int(w4_rep_rejected_hyst),
                "w4_rmb_replacement_skipped_stale_quote_count": int(w4_rep_skipped_stale_quote),
                "corp_actions_applied_count": int(corp_actions_total_applied),
                "monthly_pit_rebalance_enabled": bool(monthly_pit_rebalance),
                "monthly_pit_rebalance_events": int(monthly_rebalance_events),
                "w4_waterfilling_enabled": bool(enable_w4_waterfilling_q_star),
                "w4_waterfilling_batches_count": int(w4_wf_batches),
                "w4_waterfilling_positive_lambda_batches": int(w4_wf_pos_lambda_batches),
                "w4_waterfilling_max_lambda_rmb_per_rmb": (float(max(w4_wf_lambdas)) if w4_wf_lambdas else 0.0),
                "w4_waterfilling_mean_lambda_rmb_per_rmb": (float(sum(w4_wf_lambdas) / len(w4_wf_lambdas)) if w4_wf_lambdas else 0.0),
                "w4_waterfilling_last_lambda_rmb_per_rmb": (float(w4_wf_lambdas[-1]) if w4_wf_lambdas else 0.0),
                "w4_inline_horizon_switches_count": int(self.w4_inline_horizon_switches_count),
                "w4_horizon_selection_counts": dict(sorted(self.w4_horizon_selection_counts.items())),
                "w4_inline_lambda_t_bp_per_min_max": float(self.w4_inline_lambda_t_bp_per_min_max),
                "w4_inline_bellman_stops": int(self.w4_inline_bellman_stops),
                "w4_multi_incumbent_replacements": int(self.w4_multi_incumbent_replacements),
                "w4_replacement_incumbents_evicted_total": int(self.w4_replacement_incumbents_evicted_total),
                "cffex_limit_lock_blocked_events": int(self.cffex_limit_lock_blocked_events),
                "cffex_forced_carry_events": int(self.cffex_forced_carry_events),
                "cffex_forced_carry_notional_rmb": float(self.cffex_forced_carry_notional_rmb),
                "peak_cffex_margin_deficit_rmb": float(self.peak_cffex_margin_deficit_rmb),
                "marginal_t0_capacity_bp_per_rmb_summary": (
                    {
                        "count": len(self.marginal_t0_capacity_bp_per_rmb),
                        "p50": float(np.percentile(list(self.marginal_t0_capacity_bp_per_rmb.values()), 50)),
                        "p90": float(np.percentile(list(self.marginal_t0_capacity_bp_per_rmb.values()), 90)),
                        "mean": float(np.mean(list(self.marginal_t0_capacity_bp_per_rmb.values()))),
                    }
                    if self.marginal_t0_capacity_bp_per_rmb
                    else {"count": 0, "p50": 0.0, "p90": 0.0, "mean": 0.0}
                ),
                "relay_funded_buys_count": self.relay_funded_buys_count,
                "relay_cash_inflows_rmb": self.relay_cash_inflows_rmb,
                "buy_first_exit_inflows_rmb": self.buy_first_exit_inflows_rmb,
                "sell_first_surplus_released_rmb": self.sell_first_surplus_released_rmb,
                "intraday_margin_credit_rmb": self.intraday_margin_credit_rmb,
                "overnight_borrow_apr": self.overnight_borrow_apr,
                "margin_funded_buys_count": self.margin_funded_buys_count,
                "total_margin_drawn_rmb": self.total_margin_drawn_rmb,
                "total_margin_repaid_rmb": self.total_margin_repaid_rmb,
                "peak_margin_borrowed_rmb": self.peak_margin_borrowed_rmb,
                "peak_overnight_margin_borrowed_rmb": self.peak_overnight_margin_borrowed_rmb,
                "max_unbilled_overnight_margin_rmb": self.max_unbilled_overnight_margin_rmb,
                "overnight_margin_carry_events": self.overnight_margin_carry_events,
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
