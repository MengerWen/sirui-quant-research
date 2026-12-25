"""7 大底仓切片 × 参数化连续资金结构、预热期拐点曲线扫描与 7×4+Legacy 正式评估矩阵 (Wave 3 Track D v3)。

严格落实 wave3_four_track_contracts.json (v1.2 P10) 与 Opus 5.5 净室盲审补丁 P5/P6/P10：
1. 参数化连续资金结构 CapitalStructureConfig：
   (spot_ratio, futures_ratio, margin_rate, var_buffer_ratio, intraday_margin_credit_rmb,
    overnight_borrow_apr, allow_intraday_futures_hedge, sell_first_reserve_mode)，
   保留 PURE_SPOT_95_5 / FUTURES_CASH_CUSHION_80_20 / PURE_SPOT_100_0 作为特例工厂。
2. 7 大强制底仓切片（同台对比，零预筛排除）：
   CSI300 / CSI500 / CSI1000 / CSI2000 / CSI1800 / NON_INDEX_LIQUID / CUSTOM_VOL_DEPTH_TOP_BASKET
3. P10-2 预热期（<= 2024-06-28, 0 OOF）两条物理诊断拐点曲线扫描器 scan_warmup_capital_curves：
   - 曲线 A：期指等敞口替代比 f_fut in [0.00, 0.10, 0.20, 0.30, 0.40]（仅以 pure_t0_net_bp 锁拐点 f_fut* / c*）；
   - 曲线 B：两融日内信用额度 [0, 15M, 30M, 50M]（日内 0 息、F5 隔夜 6.5%，锁 credit_star_rmb）。
4. P10-3 + Opus (3)② 正式 308 日评估矩阵（7 切片 × 4 现实架构 + 波次 2 Legacy 100k Taker 对照臂 + 100/0 诊断底线），
   预锁 60m 为唯一主择优期限（短期限仅诊断），对接 eval_kernel.paired_daily_hac / BH-FDR / HLZ / TrialLedger (7->8, 2->3)。
5. book.json 20 组精确映射 + sub-50k (20k/30k) 单调插值与 0.5*tick/ref_price*1e4 地板。
6. 轨 C v1.1 26 列 Parquet 信号流加载器一律经 DevSealedCatalog.read_parquet 读取（AST 零裸读）。
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pyarrow as pa
from scipy.stats import norm

from algobench.ml.baseline_fill_rules import CLOSE_PM, MINUTE, SECOND
from algobench.ml.szse344_comparison_metrics import paired_hac
from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    validate_iso_date,
)
from research.t0_eval_fixture.eval_kernel import (
    CausalLeakageError,
    MAIN_LOT_SHARES,
    STAR_MIN_SHARES,
    TrialLedger,
    infer_board,
    paired_daily_hac,
)
from research.t0_eval_fixture.factor_factory import benjamini_hochberg_fdr
from research.t0_eval_fixture.gates import OOF
from research.t0_relay_ledger.dynamic_t1_ledger import (
    CandidateSignal,
    DEFAULT_ACK_LAG_NS,
    DEFAULT_BUY_FEE_RATE,
    DEFAULT_DYNAMIC_HEDGE_FEE_RATE,
    DEFAULT_DYNAMIC_HEDGE_MARGIN_RATE,
    DEFAULT_DYNAMIC_HEDGE_SLIPPAGE_BP,
    DEFAULT_OVERNIGHT_BORROW_APR,
    DEFAULT_SELL_FEE_RATE,
    DEFAULT_SEND_LAG_NS,
    DynamicT1RelayLedger,
    EQUITY_CONSERVATION_TOL_RMB,
    FuturesOverlayPosition,
    INITIAL_EQUITY_RMB,
    PRICE_BUCKETS,
    SELL_FIRST_MODE_LOCKED_NO_RELAY,
    SELL_FIRST_MODE_STRICT,
    TICK_SIZE_RMB,
    TRACK_C_SIGNAL_STREAM_V1_1_COLS,
    VALID_SELL_FIRST_MODES,
    classify_price_bucket,
    compute_limit_prices,
)

# =============================================================================
# 常量：7 大底仓切片、双现金制度、期指映射与 P10 曲线/正式架构
# =============================================================================

MANDATORY_PORTFOLIO_SLICES: tuple[str, ...] = (
    "CSI300",
    "CSI500",
    "CSI1000",
    "CSI2000",
    "CSI1800",
    "NON_INDEX_LIQUID",
    "CUSTOM_VOL_DEPTH_TOP_BASKET",
)

STANDARDIZED_CASH_REGIMES: tuple[str, ...] = (
    "PURE_SPOT_95_5",
    "FUTURES_CASH_CUSHION_80_20",
)

DIAGNOSTIC_CASH_REGIMES: tuple[str, ...] = (
    "PURE_SPOT_100_0",
)

CURVE_A_DEFAULT_F_FUT_GRID: tuple[float, ...] = (0.00, 0.10, 0.20, 0.30, 0.40)
CURVE_B_DEFAULT_CREDIT_GRID_RMB: tuple[float, ...] = (0.0, 15_000_000.0, 30_000_000.0, 50_000_000.0)

FORMAL_OOF_ARCHETYPES: tuple[str, ...] = (
    "ARCH1_PURE_SPOT_BASE",
    "ARCH2_FUTURES_CUSHION_KNEE",
    "ARCH3_MARGIN_INTRADAY_CREDIT",
    "ARCH4_DYNAMIC_FUTURES_ETF_HEDGE",
)
WAVE2_LEGACY_ARM_NAME = "WAVE2_LEGACY_100K_TAKER_PARITY"
DIAGNOSTIC_FLOOR_ARM_NAME = "PURE_SPOT_100_0"

PRIMARY_SELECTION_HORIZON = "60m"
REQUIRED_DIAGNOSTIC_SHORT_HORIZONS: tuple[str, ...] = ("5m", "15m", "30m")

FUTURES_DEFAULT_MARGIN_RATE = 0.15
FUTURES_DEFAULT_VAR_BUFFER_RATIO = 0.10
FUTURES_NOTIONAL_80_20_RMB = 20_000_000.0
FUTURES_IM_80_20_RMB = 3_000_000.0
FUTURES_VAR_BUFFER_80_20_RMB = 2_000_000.0
FUTURES_FREE_CASH_80_20_RMB = 15_000_000.0

FUTURES_BASIS_CONVERGENCE_BP_PER_DAY: dict[str, float] = {
    "IF": 0.5,
    "IC": 2.0,
    "IM": 2.0,
}

FUTURES_BENCHMARK_BY_SLICE: dict[str, tuple[tuple[str, float], ...]] = {
    "CSI300": (("IF", 1.0),),
    "CSI500": (("IC", 1.0),),
    "CSI1000": (("IM", 1.0),),
    "CSI2000": (("IM", 1.0),),
    "CSI1800": (("IC", 0.5), ("IM", 0.5)),
    "NON_INDEX_LIQUID": (("IM", 1.0),),
    "CUSTOM_VOL_DEPTH_TOP_BASKET": (("IC", 0.5), ("IM", 0.5)),
}

FUTURES_FAMILY_DEFAULT_PX: dict[str, float] = {
    "IF": 3800.0,
    "IC": 5500.0,
    "IM": 5800.0,
}

NATIVE_POOLS = ("csi300", "csi500", "csi1000", "csi2000", "other")
BOOK_MARKET_BOARDS = (
    "XSHE.chinext",
    "XSHE.main",
    "XSHG.main",
    "XSHG.star",
)

WARMUP_MAX_DATE = "2024-06-28"

# 预热期合成交易日（全部 <= 2024-06-28，0 OOF 日）
_SYNTH_WARMUP_CALENDAR: tuple[str, ...] = (
    "2024-05-20", "2024-05-21", "2024-05-22", "2024-05-23", "2024-05-24",
    "2024-05-27", "2024-05-28", "2024-05-29", "2024-05-30", "2024-05-31",
    "2024-06-03", "2024-06-04", "2024-06-05", "2024-06-06", "2024-06-07",
    "2024-06-11", "2024-06-12", "2024-06-13", "2024-06-14", "2024-06-17",
    "2024-06-18", "2024-06-19", "2024-06-20", "2024-06-21", "2024-06-24",
    "2024-06-25", "2024-06-26", "2024-06-27", "2024-06-28",
)


# =============================================================================
# book.json 20 组精确映射与 sub-50k 单调插值（含 1-tick 地板）
# =============================================================================

def map_constituent_to_book_group(
    market: str,
    board: str,
    native_pool: str,
    *,
    slice_name: str | None = None,
) -> str:
    """将成分股映射至冻结 Stage0 book.json 的 20 组键。

    CSI1800 / CUSTOM_VOL_DEPTH_TOP_BASKET 一律使用成分股原生 (exchange.board.pool)；
    NON_INDEX_LIQUID 映射至 other。
    """
    mkt = str(market).upper().strip()
    b = str(board).strip()
    if mkt == "XSHE":
        b_tag = "chinext" if b in ("300", "chinext") else "main"
    elif mkt == "XSHG":
        b_tag = "star" if b in ("688", "star") else "main"
    else:
        raise ValueError(f"未知市场: {market!r}")

    pool = str(native_pool).lower().strip()
    if pool in ("non_index_liquid", "non_index", "other"):
        pool = "other"
    elif slice_name == "NON_INDEX_LIQUID":
        pool = "other"
    if pool not in NATIVE_POOLS:
        raise ValueError(f"未知原生指数池: {native_pool!r} (合法: {NATIVE_POOLS})")
    return f"{mkt}.{b_tag}.{pool}"


class BookSliceImpactModel:
    """冻结 Stage0 book.json 20 组查询器，支持 20k/30k 单调亚 50k 插值与最小报价单位地板。"""

    def __init__(self, book_doc: Mapping[str, Any]) -> None:
        self.cutoffs = [str(c) for c in book_doc["cutoffs"]]
        self.cutoffs_ns = np.asarray([self._hhmm_to_ns(c) for c in self.cutoffs], dtype=np.int64)
        self.q_yuan = np.asarray([float(q) for q in book_doc.get("q_yuan", [50_000, 100_000, 200_000, 500_000, 1_000_000])], dtype=np.float64)
        self.scale = float(book_doc.get("scale", 1_000_000))
        self.groups_available = tuple(sorted(str(k) for k in book_doc.get("groups", {})))
        self._data: dict[str, dict[str, np.ndarray]] = {}

        for g_key, g_obj in book_doc.get("groups", {}).items():
            cols = [str(c) for c in g_obj["columns"]]
            col_idx = {c: i for i, c in enumerate(cols)}
            vals = np.asarray(g_obj["values"], dtype=np.float64)
            n_bins = vals.shape[0]
            hs_col = col_idx.get("book.half_spread_bp")
            if hs_col is not None:
                half_bp = np.nan_to_num(vals[:, hs_col], nan=0.0)
            else:
                half_bp = np.divide(
                    np.nan_to_num(vals[:, col_idx["book.half_spread"]], nan=0.0),
                    np.nan_to_num(vals[:, col_idx["book.valid"]], nan=0.0) * self.scale,
                    out=np.zeros(n_bins, dtype=np.float64),
                    where=np.nan_to_num(vals[:, col_idx["book.valid"]], nan=0.0) > 0,
                )
            entry: dict[str, np.ndarray] = {"half_spread_bp": self._fill_finite(half_bp)}
            for side in ("buy", "sell"):
                curves = np.zeros((n_bins, len(self.q_yuan)), dtype=np.float64)
                for q_i, q_val in enumerate(self.q_yuan):
                    q_int = int(round(q_val))
                    imp_k = f"{side}.impact_bp.{q_int}"
                    if imp_k in col_idx:
                        arr = vals[:, col_idx[imp_k]]
                    else:
                        c_k = col_idx[f"{side}.cost.{q_i}"]
                        n_k = col_idx[f"{side}.count.{q_i}"]
                        cnt = np.nan_to_num(vals[:, n_k], nan=0.0)
                        arr = np.divide(
                            np.nan_to_num(vals[:, c_k], nan=0.0),
                            cnt * self.scale,
                            out=np.full(n_bins, np.nan),
                            where=cnt > 0,
                        )
                    curves[:, q_i] = self._fill_finite(np.maximum(entry["half_spread_bp"], arr))
                # 强制跨档单调不减
                for q_i in range(1, len(self.q_yuan)):
                    curves[:, q_i] = np.maximum(curves[:, q_i], curves[:, q_i - 1])
                entry[side] = curves

                ins_rates = np.zeros((n_bins, len(self.q_yuan)), dtype=np.float64)
                for q_i, q_val in enumerate(self.q_yuan):
                    q_int = int(round(q_val))
                    ir_k = f"{side}.insufficient_rate.{q_int}"
                    if ir_k in col_idx:
                        arr_ir = np.nan_to_num(vals[:, col_idx[ir_k]], nan=0.0)
                    else:
                        cnt_k = col_idx.get(f"{side}.count.{q_i}")
                        ins_k = col_idx.get(f"{side}.insufficient.{q_i}")
                        if cnt_k is not None and ins_k is not None:
                            c_arr = np.nan_to_num(vals[:, cnt_k], nan=0.0)
                            i_arr = np.nan_to_num(vals[:, ins_k], nan=0.0)
                            tot_arr = c_arr + i_arr
                            arr_ir = np.divide(i_arr, tot_arr, out=np.zeros(n_bins, dtype=np.float64), where=tot_arr > 0)
                        else:
                            arr_ir = np.zeros(n_bins, dtype=np.float64)
                    ins_rates[:, q_i] = np.clip(self._fill_finite(arr_ir), 0.0, 1.0)
                for q_i in range(1, len(self.q_yuan)):
                    ins_rates[:, q_i] = np.maximum(ins_rates[:, q_i], ins_rates[:, q_i - 1])
                entry[f"{side}_insufficient_rate"] = ins_rates
            self._data[str(g_key)] = entry

    @staticmethod
    def _hhmm_to_ns(hhmm: str) -> int:
        parts = hhmm.strip().split(":")
        h, m = int(parts[0]), int(parts[1])
        s = int(parts[2]) if len(parts) > 2 else 0
        return ((h * 60 + m) * 60 + s) * SECOND

    @staticmethod
    def _fill_finite(arr: np.ndarray) -> np.ndarray:
        fin = np.flatnonzero(np.isfinite(arr))
        if not len(fin):
            return np.zeros_like(arr, dtype=np.float64)
        idx = np.arange(len(arr))
        return np.maximum(0.0, np.interp(idx, fin, arr[fin]))

    def lookup_impact_bp(
        self,
        *,
        market: str,
        board: str,
        native_pool: str,
        clock_ns: int,
        side: str,
        order_rmb: float,
        ref_price: float,
        slice_name: str | None = None,
    ) -> float:
        g_key = map_constituent_to_book_group(market, board, native_pool, slice_name=slice_name)
        if g_key not in self._data:
            raise KeyError(f"book.json 缺失分组: {g_key}")
        if side not in ("buy", "sell"):
            raise ValueError(f"未知方向: {side!r}")
        pos = int(np.searchsorted(self.cutoffs_ns, int(clock_ns), side="left"))
        pos = min(max(pos, 0), len(self.cutoffs_ns) - 1)
        g_entry = self._data[g_key]
        hs_bp = float(g_entry["half_spread_bp"][pos])
        tick_floor_bp = 0.5 * TICK_SIZE_RMB / max(float(ref_price), TICK_SIZE_RMB) * 1e4
        base_floor = max(hs_bp, tick_floor_bp)
        xs = np.concatenate(([0.0], self.q_yuan))
        ys = np.concatenate(([base_floor], np.maximum(base_floor, g_entry[side][pos])))
        q_clamped = float(np.clip(float(order_rmb), 0.0, xs[-1]))
        return float(np.interp(q_clamped, xs, ys))

    def lookup_group_d10_depth_proxy_rmb(
        self,
        *,
        market: str,
        board: str,
        native_pool: str,
        clock_ns: int,
        side: str,
        slice_name: str | None = None,
        min_depth_rmb: float = 20_000.0,
        max_extrap_depth_rmb: float = 10_000_000.0,
    ) -> float:
        """从 book.json insufficient_rate 分布反推板块池十档中位深度代理（无 400k 隐形死上限）。"""
        g_key = map_constituent_to_book_group(market, board, native_pool, slice_name=slice_name)
        if g_key not in self._data:
            raise KeyError(f"book.json 缺失分组: {g_key}")
        if side not in ("buy", "sell"):
            raise ValueError(f"未知方向: {side!r}")
        pos = int(np.searchsorted(self.cutoffs_ns, int(clock_ns), side="left"))
        pos = min(max(pos, 0), len(self.cutoffs_ns) - 1)
        rates = self._data[g_key].get(f"{side}_insufficient_rate")
        if rates is None or len(self.q_yuan) == 0:
            return float(max(min_depth_rmb, 200_000.0))
        r_row = np.asarray(rates[pos], dtype=np.float64)
        xs = np.concatenate(([0.0], self.q_yuan))
        fs = np.concatenate(([0.0], np.clip(r_row, 0.0, 1.0)))
        if float(fs[-1]) >= 0.50:
            d_med = float(np.interp(0.50, fs, xs))
        else:
            # 超过 50% 采样时十档深度大于 1M RMB：保守按尾概率反比外推（严禁硬封顶 400k）
            tail_p = max(0.10, 2.0 * float(fs[-1]))
            d_med = min(float(max_extrap_depth_rmb), float(xs[-1]) / tail_p)
        return float(max(float(min_depth_rmb), d_med))


# =============================================================================
# <= T-1 严格因果自定义选篮器 (CUSTOM_VOL_DEPTH_TOP_BASKET)
# =============================================================================

def select_causal_custom_vol_depth_basket(
    daily_metrics_rows: Sequence[Mapping[str, Any]],
    as_of_date: str,
    *,
    lookback_days: int = 20,
    top_k: int = 300,
    strict_reject_future: bool = True,
) -> dict[str, Any]:
    """严格仅用 < as_of_date 的 rolling_20d_vol_bp x rolling_20d_l2_depth_rmb 选出自定义高波动深盘口篮子。

    若 strict_reject_future=True 且输入含 date >= as_of_date 行，立即抛 CausalLeakageError。
    """
    as_of = validate_iso_date(str(as_of_date))
    if lookback_days < 1 or top_k < 1:
        raise ValueError("lookback_days 与 top_k 必须为正整数")

    history_days: set[str] = set()
    usable_rows: list[Mapping[str, Any]] = []
    for row in daily_metrics_rows:
        d = validate_iso_date(str(row["date"]))
        if d >= as_of:
            if strict_reject_future:
                raise CausalLeakageError(
                    f"CUSTOM_VOL_DEPTH_TOP_BASKET 检测到 >= T 未来/当日数据泄漏: row.date={d} >= as_of_date={as_of}"
                )
            continue
        history_days.add(d)
        usable_rows.append(row)

    if not history_days:
        raise CausalLeakageError(f"CUSTOM_VOL_DEPTH_TOP_BASKET 在 < {as_of} 无任何可用历史样本")

    selected_days = sorted(history_days)[-lookback_days:]
    selected_set = set(selected_days)

    scores: dict[str, list[float]] = {}
    meta_latest: dict[str, tuple[str, dict[str, Any]]] = {}
    for row in usable_rows:
        d = str(row["date"])
        if d not in selected_set:
            continue
        c = str(row["code"])
        vol = float(row["rolling_20d_vol_bp"])
        depth = float(row["rolling_20d_l2_depth_rmb"])
        if not (math.isfinite(vol) and math.isfinite(depth) and vol > 0.0 and depth > 0.0):
            continue
        scores.setdefault(c, []).append(vol * depth)
        prev = meta_latest.get(c)
        if prev is None or d >= prev[0]:
            meta_latest[c] = (
                d,
                {
                    "market": str(row["market"]),
                    "board": str(row["board"]),
                    "native_pool": str(row["native_pool"]),
                    "close": float(row.get("close", row.get("prev_close", 10.0))),
                },
            )

    if not scores:
        raise ValueError(f"CUSTOM_VOL_DEPTH_TOP_BASKET 在窗口 {selected_days[0]}..{selected_days[-1]} 无有效候选股")

    ranked = sorted(
        ((c, float(np.mean(vals))) for c, vals in scores.items()),
        key=lambda kv: (-kv[1], kv[0]),
    )[:top_k]
    score_sum = math.fsum(s for _, s in ranked)
    weights = {c: s / score_sum for c, s in ranked}
    constituent_meta = {c: meta_latest[c][1] for c, _ in ranked}
    return {
        "as_of_date": as_of,
        "lookback_window": [selected_days[0], selected_days[-1]],
        "n_history_days": len(selected_days),
        "weights": weights,
        "constituent_meta": constituent_meta,
    }


# =============================================================================
# 参数化连续资金结构配置 (P10-1) 与组合模板构建器
# =============================================================================

@dataclass(frozen=True)
class CapitalStructureConfig:
    """波次 3 v1.2 P10 通用连续参数化资金结构配置。

    核心八元组：
    (spot_ratio, futures_ratio, margin_rate, var_buffer_ratio,
     intraday_margin_credit_rmb, overnight_borrow_apr,
     allow_intraday_futures_hedge, sell_first_reserve_mode)
    """

    spot_ratio: float
    futures_ratio: float = 0.0
    margin_rate: float = FUTURES_DEFAULT_MARGIN_RATE
    var_buffer_ratio: float = FUTURES_DEFAULT_VAR_BUFFER_RATIO
    intraday_margin_credit_rmb: float = 0.0
    overnight_borrow_apr: float = DEFAULT_OVERNIGHT_BORROW_APR
    allow_intraday_futures_hedge: bool = False
    sell_first_reserve_mode: str = SELL_FIRST_MODE_STRICT
    name: str = "CUSTOM"
    dynamic_hedge_fee_rate: float = DEFAULT_DYNAMIC_HEDGE_FEE_RATE
    dynamic_hedge_slippage_bp: float = DEFAULT_DYNAMIC_HEDGE_SLIPPAGE_BP
    dynamic_hedge_margin_rate: float = DEFAULT_DYNAMIC_HEDGE_MARGIN_RATE
    dynamic_hedge_min_deadband_rmb: float = 0.0

    def __post_init__(self) -> None:
        sr = float(self.spot_ratio)
        fr = float(self.futures_ratio)
        mr = float(self.margin_rate)
        vr = float(self.var_buffer_ratio)
        cr = float(self.intraday_margin_credit_rmb)
        apr = float(self.overnight_borrow_apr)
        if not (math.isfinite(sr) and 0.0 < sr <= 1.0):
            raise ValueError(f"spot_ratio 必须位于 (0, 1]，当前 {sr}")
        if not (math.isfinite(fr) and 0.0 <= fr <= 1.0):
            raise ValueError(f"futures_ratio 必须位于 [0, 1]，当前 {fr}")
        if not (math.isfinite(mr) and 0.0 < mr <= 1.0):
            raise ValueError(f"margin_rate 必须位于 (0, 1]，当前 {mr}")
        if not (math.isfinite(vr) and 0.0 <= vr <= 1.0):
            raise ValueError(f"var_buffer_ratio 必须位于 [0, 1]，当前 {vr}")
        capital_used = sr + fr * (mr + vr)
        if capital_used > 1.0 + 1e-9:
            raise ValueError(
                f"资金占用超 100%: spot_ratio({sr}) + futures_ratio({fr})*(margin_rate({mr})+var_buffer_ratio({vr})) = {capital_used:.6f}"
            )
        if not (math.isfinite(cr) and cr >= 0.0):
            raise ValueError(f"intraday_margin_credit_rmb 必须为非负有限数: {cr}")
        if not (math.isfinite(apr) and apr >= 0.0):
            raise ValueError(f"overnight_borrow_apr 必须为非负有限数: {apr}")
        if self.sell_first_reserve_mode not in VALID_SELL_FIRST_MODES:
            raise ValueError(
                f"未知 sell_first_reserve_mode: {self.sell_first_reserve_mode!r} (合法: {VALID_SELL_FIRST_MODES})"
            )
        if not (math.isfinite(float(self.dynamic_hedge_fee_rate)) and float(self.dynamic_hedge_fee_rate) >= 0.0):
            raise ValueError("dynamic_hedge_fee_rate 必须为非负有限数")
        if not (math.isfinite(float(self.dynamic_hedge_slippage_bp)) and float(self.dynamic_hedge_slippage_bp) >= 0.0):
            raise ValueError("dynamic_hedge_slippage_bp 必须为非负有限数")
        if not (math.isfinite(float(self.dynamic_hedge_margin_rate)) and 0.0 < float(self.dynamic_hedge_margin_rate) <= 1.0):
            raise ValueError("dynamic_hedge_margin_rate 必须位于 (0, 1]")

    def as_tuple(self) -> tuple[float, float, float, float, float, float, bool, str]:
        return (
            float(self.spot_ratio),
            float(self.futures_ratio),
            float(self.margin_rate),
            float(self.var_buffer_ratio),
            float(self.intraday_margin_credit_rmb),
            float(self.overnight_borrow_apr),
            bool(self.allow_intraday_futures_hedge),
            str(self.sell_first_reserve_mode),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "spot_ratio": float(self.spot_ratio),
            "futures_ratio": float(self.futures_ratio),
            "margin_rate": float(self.margin_rate),
            "var_buffer_ratio": float(self.var_buffer_ratio),
            "intraday_margin_credit_rmb": float(self.intraday_margin_credit_rmb),
            "overnight_borrow_apr": float(self.overnight_borrow_apr),
            "allow_intraday_futures_hedge": bool(self.allow_intraday_futures_hedge),
            "sell_first_reserve_mode": str(self.sell_first_reserve_mode),
            "dynamic_hedge_fee_rate": float(self.dynamic_hedge_fee_rate),
            "dynamic_hedge_slippage_bp": float(self.dynamic_hedge_slippage_bp),
            "dynamic_hedge_margin_rate": float(self.dynamic_hedge_margin_rate),
            "dynamic_hedge_min_deadband_rmb": float(self.dynamic_hedge_min_deadband_rmb),
        }

    @classmethod
    def pure_spot_95_5(cls, *, name: str = "PURE_SPOT_95_5") -> CapitalStructureConfig:
        return cls(
            spot_ratio=0.95,
            futures_ratio=0.0,
            margin_rate=FUTURES_DEFAULT_MARGIN_RATE,
            var_buffer_ratio=FUTURES_DEFAULT_VAR_BUFFER_RATIO,
            intraday_margin_credit_rmb=0.0,
            overnight_borrow_apr=DEFAULT_OVERNIGHT_BORROW_APR,
            allow_intraday_futures_hedge=False,
            sell_first_reserve_mode=SELL_FIRST_MODE_STRICT,
            name=name,
        )

    @classmethod
    def futures_cash_cushion_80_20(
        cls,
        *,
        margin_rate: float = FUTURES_DEFAULT_MARGIN_RATE,
        var_buffer_ratio: float = FUTURES_DEFAULT_VAR_BUFFER_RATIO,
        name: str = "FUTURES_CASH_CUSHION_80_20",
    ) -> CapitalStructureConfig:
        return cls(
            spot_ratio=0.80,
            futures_ratio=0.20,
            margin_rate=margin_rate,
            var_buffer_ratio=var_buffer_ratio,
            intraday_margin_credit_rmb=0.0,
            overnight_borrow_apr=DEFAULT_OVERNIGHT_BORROW_APR,
            allow_intraday_futures_hedge=False,
            sell_first_reserve_mode=SELL_FIRST_MODE_STRICT,
            name=name,
        )

    @classmethod
    def pure_spot_100_0(cls, *, name: str = "PURE_SPOT_100_0") -> CapitalStructureConfig:
        return cls(
            spot_ratio=1.00,
            futures_ratio=0.0,
            margin_rate=FUTURES_DEFAULT_MARGIN_RATE,
            var_buffer_ratio=FUTURES_DEFAULT_VAR_BUFFER_RATIO,
            intraday_margin_credit_rmb=0.0,
            overnight_borrow_apr=DEFAULT_OVERNIGHT_BORROW_APR,
            allow_intraday_futures_hedge=False,
            sell_first_reserve_mode=SELL_FIRST_MODE_LOCKED_NO_RELAY,
            name=name,
        )

    @classmethod
    def futures_substitution(
        cls,
        f_fut: float,
        *,
        margin_rate: float = FUTURES_DEFAULT_MARGIN_RATE,
        var_buffer_ratio: float = FUTURES_DEFAULT_VAR_BUFFER_RATIO,
        sell_first_reserve_mode: str | None = None,
        name: str | None = None,
    ) -> CapitalStructureConfig:
        f = float(f_fut)
        if not (0.0 <= f < 1.0):
            raise ValueError(f"f_fut 必须位于 [0, 1)，当前 {f}")
        sr = round(1.0 - f, 10)
        eff_mode = (
            sell_first_reserve_mode
            if sell_first_reserve_mode is not None
            else (SELL_FIRST_MODE_LOCKED_NO_RELAY if f == 0.0 else SELL_FIRST_MODE_STRICT)
        )
        eff_name = name if name is not None else f"FUT_SUB_{int(round(sr * 100))}_{int(round(f * 100))}"
        return cls(
            spot_ratio=sr,
            futures_ratio=f,
            margin_rate=margin_rate,
            var_buffer_ratio=var_buffer_ratio,
            intraday_margin_credit_rmb=0.0,
            overnight_borrow_apr=DEFAULT_OVERNIGHT_BORROW_APR,
            allow_intraday_futures_hedge=False,
            sell_first_reserve_mode=eff_mode,
            name=eff_name,
        )

    @classmethod
    def margin_intraday_credit(
        cls,
        credit_rmb: float,
        *,
        spot_ratio: float = 0.95,
        overnight_borrow_apr: float = DEFAULT_OVERNIGHT_BORROW_APR,
        sell_first_reserve_mode: str = SELL_FIRST_MODE_STRICT,
        name: str | None = None,
    ) -> CapitalStructureConfig:
        eff_name = name if name is not None else f"MARGIN_CREDIT_{int(round(float(credit_rmb) / 1e6))}M"
        return cls(
            spot_ratio=spot_ratio,
            futures_ratio=0.0,
            margin_rate=FUTURES_DEFAULT_MARGIN_RATE,
            var_buffer_ratio=FUTURES_DEFAULT_VAR_BUFFER_RATIO,
            intraday_margin_credit_rmb=float(credit_rmb),
            overnight_borrow_apr=overnight_borrow_apr,
            allow_intraday_futures_hedge=False,
            sell_first_reserve_mode=sell_first_reserve_mode,
            name=eff_name,
        )

    @classmethod
    def dynamic_futures_etf_hedge(
        cls,
        *,
        spot_ratio: float = 0.95,
        futures_ratio: float = 0.0,
        margin_rate: float = FUTURES_DEFAULT_MARGIN_RATE,
        var_buffer_ratio: float = FUTURES_DEFAULT_VAR_BUFFER_RATIO,
        intraday_margin_credit_rmb: float = 0.0,
        overnight_borrow_apr: float = DEFAULT_OVERNIGHT_BORROW_APR,
        dynamic_hedge_fee_rate: float = DEFAULT_DYNAMIC_HEDGE_FEE_RATE,
        dynamic_hedge_slippage_bp: float = DEFAULT_DYNAMIC_HEDGE_SLIPPAGE_BP,
        dynamic_hedge_margin_rate: float = DEFAULT_DYNAMIC_HEDGE_MARGIN_RATE,
        dynamic_hedge_min_deadband_rmb: float = 0.0,
        name: str = "ARCH4_DYNAMIC_FUTURES_ETF_HEDGE",
    ) -> CapitalStructureConfig:
        return cls(
            spot_ratio=spot_ratio,
            futures_ratio=futures_ratio,
            margin_rate=margin_rate,
            var_buffer_ratio=var_buffer_ratio,
            intraday_margin_credit_rmb=intraday_margin_credit_rmb,
            overnight_borrow_apr=overnight_borrow_apr,
            allow_intraday_futures_hedge=True,
            sell_first_reserve_mode=SELL_FIRST_MODE_STRICT,
            name=name,
            dynamic_hedge_fee_rate=dynamic_hedge_fee_rate,
            dynamic_hedge_slippage_bp=dynamic_hedge_slippage_bp,
            dynamic_hedge_margin_rate=dynamic_hedge_margin_rate,
            dynamic_hedge_min_deadband_rmb=dynamic_hedge_min_deadband_rmb,
        )


@dataclass(frozen=True)
class PortfolioTemplate:
    """1 亿元整户底仓模板，彻底废除硬编码 20,000 股可卖上限。"""

    slice_name: str
    cash_regime: str
    as_of_date: str
    initial_equity_rmb: float
    target_spot_rmb: float
    actual_spot_mv_rmb: float
    free_cash_rmb: float
    futures_initial_margin_rmb: float
    futures_variation_cash_rmb: float
    futures_positions: tuple[FuturesOverlayPosition, ...]
    settled_shares: dict[str, int]
    initial_marks: dict[str, float]
    limit_up_prices: dict[str, float]
    limit_down_prices: dict[str, float]
    constituent_meta: dict[str, dict[str, Any]]
    avg_stock_notional_rmb: float
    max_stock_shares: int
    min_stock_shares: int
    sell_first_mode: str = SELL_FIRST_MODE_STRICT
    capital_config: CapitalStructureConfig | None = None
    dynamic_hedge_initial_marks: dict[str, float] | None = None

    def make_ledger(
        self,
        *,
        ack_lag_ns: int = DEFAULT_ACK_LAG_NS,
        send_lag_ns: int = DEFAULT_SEND_LAG_NS,
        buy_fee_rate: float = DEFAULT_BUY_FEE_RATE,
        sell_fee_rate: float = DEFAULT_SELL_FEE_RATE,
        record_history: bool = False,
        sell_first_mode: str | None = None,
        charge_full_unpaid_margin_interest: bool = True,
    ) -> DynamicT1RelayLedger:
        cfg = self.capital_config
        eff_mode = (
            str(sell_first_mode)
            if sell_first_mode is not None
            else (cfg.sell_first_reserve_mode if cfg is not None else self.sell_first_mode)
        )
        boards = {c: str(m.get("board", infer_board(c))) for c, m in self.constituent_meta.items()}
        allow_hedge = bool(cfg.allow_intraday_futures_hedge) if cfg is not None else False
        hedge_insts = FUTURES_BENCHMARK_BY_SLICE[self.slice_name] if allow_hedge else ()
        return DynamicT1RelayLedger(
            current_date=self.as_of_date,
            initial_equity_rmb=self.initial_equity_rmb,
            initial_free_cash_rmb=self.free_cash_rmb,
            initial_settled_shares=self.settled_shares,
            initial_marks=self.initial_marks,
            limit_up_prices=self.limit_up_prices,
            limit_down_prices=self.limit_down_prices,
            initial_futures_positions=self.futures_positions,
            futures_initial_margin_rmb=self.futures_initial_margin_rmb,
            futures_variation_cash_rmb=self.futures_variation_cash_rmb,
            buy_fee_rate=buy_fee_rate,
            sell_fee_rate=sell_fee_rate,
            ack_lag_ns=ack_lag_ns,
            send_lag_ns=send_lag_ns,
            record_history=record_history,
            sell_first_mode=eff_mode,
            code_boards=boards,
            intraday_margin_credit_rmb=(cfg.intraday_margin_credit_rmb if cfg is not None else 0.0),
            overnight_borrow_apr=(cfg.overnight_borrow_apr if cfg is not None else DEFAULT_OVERNIGHT_BORROW_APR),
            allow_intraday_futures_hedge=allow_hedge,
            dynamic_hedge_instruments=hedge_insts,
            dynamic_hedge_initial_marks=self.dynamic_hedge_initial_marks,
            dynamic_hedge_fee_rate=(cfg.dynamic_hedge_fee_rate if cfg is not None else DEFAULT_DYNAMIC_HEDGE_FEE_RATE),
            dynamic_hedge_slippage_bp=(cfg.dynamic_hedge_slippage_bp if cfg is not None else DEFAULT_DYNAMIC_HEDGE_SLIPPAGE_BP),
            dynamic_hedge_margin_rate=(cfg.dynamic_hedge_margin_rate if cfg is not None else DEFAULT_DYNAMIC_HEDGE_MARGIN_RATE),
            dynamic_hedge_min_deadband_rmb=(cfg.dynamic_hedge_min_deadband_rmb if cfg is not None else 0.0),
            charge_full_unpaid_margin_interest=charge_full_unpaid_margin_interest,
        )


def _min_lot_for_board(board: str) -> int:
    b = str(board)
    return STAR_MIN_SHARES if b in ("688", "star") else MAIN_LOT_SHARES


def build_portfolio_template(
    *,
    slice_name: str,
    cash_regime: str,
    as_of_date: str,
    weights: Mapping[str, float],
    prev_close_prices: Mapping[str, float],
    constituent_meta: Mapping[str, Mapping[str, Any]],
    initial_equity_rmb: float = INITIAL_EQUITY_RMB,
    futures_marks: Mapping[str, float] | None = None,
    futures_margin_rate: float = FUTURES_DEFAULT_MARGIN_RATE,
    exact_zero_cash_diagnostic: bool = False,
    sell_first_mode: str | None = None,
    capital_config: CapitalStructureConfig | None = None,
) -> PortfolioTemplate:
    """按 <= T-1 权重与收盘价换算各股真实整数手 t0_settled_shares，精确配齐 1 亿元十项守恒初态。"""
    if slice_name not in MANDATORY_PORTFOLIO_SLICES:
        raise ValueError(f"未知底仓切片: {slice_name!r}")
    all_regimes = STANDARDIZED_CASH_REGIMES + DIAGNOSTIC_CASH_REGIMES
    if capital_config is None:
        if cash_regime not in all_regimes:
            raise ValueError(f"未知现金制度: {cash_regime!r} (合法: {all_regimes})")
        if cash_regime == "PURE_SPOT_95_5":
            cfg = CapitalStructureConfig.pure_spot_95_5()
        elif cash_regime == "PURE_SPOT_100_0":
            cfg = CapitalStructureConfig.pure_spot_100_0()
        else:
            cfg = CapitalStructureConfig.futures_cash_cushion_80_20(margin_rate=futures_margin_rate)
    else:
        cfg = capital_config

    if sell_first_mode is None:
        eff_sell_mode = cfg.sell_first_reserve_mode
    else:
        eff_sell_mode = str(sell_first_mode)
        if eff_sell_mode not in VALID_SELL_FIRST_MODES:
            raise ValueError(f"未知 sell_first_mode: {eff_sell_mode!r} (合法: {VALID_SELL_FIRST_MODES})")
        cfg = CapitalStructureConfig(
            spot_ratio=cfg.spot_ratio,
            futures_ratio=cfg.futures_ratio,
            margin_rate=cfg.margin_rate,
            var_buffer_ratio=cfg.var_buffer_ratio,
            intraday_margin_credit_rmb=cfg.intraday_margin_credit_rmb,
            overnight_borrow_apr=cfg.overnight_borrow_apr,
            allow_intraday_futures_hedge=cfg.allow_intraday_futures_hedge,
            sell_first_reserve_mode=eff_sell_mode,
            name=cfg.name,
            dynamic_hedge_fee_rate=cfg.dynamic_hedge_fee_rate,
            dynamic_hedge_slippage_bp=cfg.dynamic_hedge_slippage_bp,
            dynamic_hedge_margin_rate=cfg.dynamic_hedge_margin_rate,
            dynamic_hedge_min_deadband_rmb=cfg.dynamic_hedge_min_deadband_rmb,
        )
    validate_iso_date(str(as_of_date))

    target_spot = float(cfg.spot_ratio) * float(initial_equity_rmb)
    fut_notional = float(cfg.futures_ratio) * float(initial_equity_rmb)
    fut_im = fut_notional * float(cfg.margin_rate)
    fut_var = fut_notional * float(cfg.var_buffer_ratio)

    clean_w = {str(c): float(w) for c, w in weights.items() if float(w) > 0.0}
    if not clean_w:
        raise ValueError(f"切片 {slice_name} 权重为空")
    w_sum = math.fsum(clean_w.values())
    norm_w = {c: w / w_sum for c, w in clean_w.items()}

    settled_shares: dict[str, int] = {}
    initial_marks: dict[str, float] = {}
    limit_ups: dict[str, float] = {}
    limit_downs: dict[str, float] = {}
    meta_out: dict[str, dict[str, Any]] = {}

    for c in sorted(norm_w):
        px = float(prev_close_prices[c])
        if not (math.isfinite(px) and px > 0.0):
            raise ValueError(f"无效前收价: {px}")
        meta = dict(constituent_meta[c])
        board = str(meta.get("board", infer_board(c)))
        is_st = bool(meta.get("is_st", False))
        ld_px, lu_px = compute_limit_prices(px, board, is_st=is_st)
        initial_marks[c] = px
        limit_downs[c] = ld_px
        limit_ups[c] = lu_px
        meta_out[c] = meta

        lot = _min_lot_for_board(board)
        raw_qty = (target_spot * norm_w[c]) / px
        if board in ("688", "star"):
            q = int(math.floor(raw_qty + 1e-9))
            q = q if q >= STAR_MIN_SHARES else 0
        else:
            q = (int(math.floor(raw_qty + 1e-9)) // lot) * lot
        settled_shares[c] = q

    spot_mv = math.fsum(float(q) * initial_marks[c] for c, q in settled_shares.items())
    residual = target_spot - spot_mv

    # 均衡整手余量回填：按距目标市值缺口从大到小每轮仅补 1 手，严防分散篮子残差集中堆入首只股票
    if residual > 0.0:
        import heapq

        fill_heap: list[tuple[float, str, int, float]] = []
        for c in norm_w:
            px = initial_marks[c]
            board = str(meta_out[c].get("board", infer_board(c)))
            step = 1 if (board in ("688", "star") and settled_shares[c] >= STAR_MIN_SHARES) else _min_lot_for_board(board)
            lot_cost = float(step) * px
            if lot_cost <= residual + 1e-9:
                gap_rmb = target_spot * norm_w[c] - float(settled_shares[c]) * px
                heapq.heappush(fill_heap, (-gap_rmb, c, step, lot_cost))
        while fill_heap and residual > 0.0:
            neg_gap, c, step, lot_cost = heapq.heappop(fill_heap)
            if lot_cost > residual + 1e-9:
                continue
            px = initial_marks[c]
            settled_shares[c] += step
            spot_mv += lot_cost
            residual -= lot_cost
            board = str(meta_out[c].get("board", infer_board(c)))
            next_step = 1 if (board in ("688", "star") and settled_shares[c] >= STAR_MIN_SHARES) else _min_lot_for_board(board)
            next_cost = float(next_step) * px
            if next_cost <= residual + 1e-9:
                new_gap = target_spot * norm_w[c] - float(settled_shares[c]) * px
                heapq.heappush(fill_heap, (-new_gap, c, next_step, next_cost))

    if exact_zero_cash_diagnostic and cash_regime == "PURE_SPOT_100_0" and fut_notional == 0.0:
        free_cash = 0.0
        eff_initial_eq = spot_mv
    else:
        eff_initial_eq = float(initial_equity_rmb)
        free_cash = max(0.0, eff_initial_eq - spot_mv - fut_im - fut_var)

    f_marks = dict(FUTURES_FAMILY_DEFAULT_PX)
    if futures_marks:
        for k, v in futures_marks.items():
            f_marks[str(k)] = float(v)

    fut_positions: list[FuturesOverlayPosition] = []
    if fut_notional > 0.0:
        for inst, frac in FUTURES_BENCHMARK_BY_SLICE[slice_name]:
            px = f_marks[inst]
            units = (fut_notional * frac) / px
            fut_positions.append(
                FuturesOverlayPosition(
                    instrument=inst,
                    units=units,
                    mark_px=px,
                    margin_rate=float(cfg.margin_rate),
                )
            )

    held_vals = [float(q) * initial_marks[c] for c, q in settled_shares.items() if q > 0]
    held_qs = [int(q) for q in settled_shares.values() if q > 0]
    return PortfolioTemplate(
        slice_name=slice_name,
        cash_regime=cash_regime,
        as_of_date=str(as_of_date),
        initial_equity_rmb=eff_initial_eq,
        target_spot_rmb=target_spot,
        actual_spot_mv_rmb=spot_mv,
        free_cash_rmb=free_cash,
        futures_initial_margin_rmb=fut_im,
        futures_variation_cash_rmb=fut_var,
        futures_positions=tuple(fut_positions),
        settled_shares={c: q for c, q in settled_shares.items() if q > 0},
        initial_marks=initial_marks,
        limit_up_prices=limit_ups,
        limit_down_prices=limit_downs,
        constituent_meta=meta_out,
        avg_stock_notional_rmb=(math.fsum(held_vals) / len(held_vals)) if held_vals else 0.0,
        max_stock_shares=max(held_qs) if held_qs else 0,
        min_stock_shares=min(held_qs) if held_qs else 0,
        sell_first_mode=eff_sell_mode,
        capital_config=cfg,
        dynamic_hedge_initial_marks=f_marks,
    )


# =============================================================================
# 轨 C v1.1 26 列信号流校验与密封 Parquet 读取（严禁裸读 Parquet）
# =============================================================================

def validate_track_c_signal_table(table: pa.Table) -> list[CandidateSignal]:
    """校验 Arrow 表精确包含轨 C v1.1 全部 26 列并转换为 CandidateSignal 列表。"""
    cols = set(table.schema.names)
    missing = [c for c in TRACK_C_SIGNAL_STREAM_V1_1_COLS if c not in cols]
    if missing:
        raise ValueError(f"信号流表缺少轨 C v1.1 必填列: {missing}")

    col_data = {c: table[c].to_pylist() for c in TRACK_C_SIGNAL_STREAM_V1_1_COLS}
    opt_cols = (
        "ref_price",
        "entry_exec_px",
        "exit_exec_px",
        "entry_snap_ns",
        "exit_snap_ns",
        "is_exit_f5_locked",
        "f5_settle_date",
        "f5_settle_clock_ns",
        "f5_settle_px",
        "entry_filled_ratio",
        "order_limit_px",
        "exit_ref_price",
        "marginal_t0_capacity_bp_per_rmb",
    )
    opt_data = {c: table[c].to_pylist() for c in opt_cols if c in cols}
    n = len(table)
    out: list[CandidateSignal] = []
    for i in range(n):
        kwargs: dict[str, Any] = {c: col_data[c][i] for c in TRACK_C_SIGNAL_STREAM_V1_1_COLS}
        kwargs["date"] = str(kwargs["date"])
        kwargs["decision_at_ns"] = int(kwargs["decision_at_ns"])
        kwargs["info_available_at_ns"] = int(kwargs["info_available_at_ns"])
        kwargs["exit_at_ns"] = int(kwargs["exit_at_ns"])
        for c in opt_data:
            val = opt_data[c][i]
            if val is not None:
                kwargs[c] = val
        out.append(CandidateSignal(**kwargs))
    return out


def load_track_c_signal_stream_sealed(
    parquet_path: str | Path,
    *,
    catalog: DevSealedCatalog | None = None,
    max_date: str = DEV_MAX_DATE,
) -> list[CandidateSignal]:
    """一律经 DevSealedCatalog.read_parquet 安全读取轨 C v1.1 26 列事件流。"""
    cat = catalog if catalog is not None else DevSealedCatalog(max_date=max_date)
    table = cat.read_parquet(Path(parquet_path))
    return validate_track_c_signal_table(table)


# =============================================================================
# 预热期确定性合成多日全切片数据集（<= 2024-06-28，0 OOF）
# =============================================================================

def _make_synth_code(board: str, idx: int) -> str:
    if board == "60":
        return f"60{idx:04d}"
    if board == "688":
        return f"688{idx:03d}"
    if board == "00":
        return f"00{idx:04d}"
    return f"30{idx:04d}"


def generate_synthetic_multiday_universe_and_signals(
    *,
    n_days: int = 10,
    seed: int = 20261223,
    book_model: BookSliceImpactModel | None = None,
    target_ticket_rmb: float = 30_000.0,
    include_stress_day: bool = True,
) -> dict[str, Any]:
    """生成覆盖 7 切片、4 板块、5 价格桶、CSI2000 分散小票、F5 跨夜锁死与期指 -10% 跌停的合成预热期数据。

    全部日期严格 <= 2024-06-28（0 OOF）。股票规模保持适中以兼顾真实分散特征与秒级本地复现。
    """
    if not (2 <= int(n_days) <= len(_SYNTH_WARMUP_CALENDAR)):
        raise ValueError(f"n_days 须位于 [2, {len(_SYNTH_WARMUP_CALENDAR)}]")
    rng = np.random.default_rng(int(seed))
    dates = list(_SYNTH_WARMUP_CALENDAR[: int(n_days)])
    assert max(dates) <= WARMUP_MAX_DATE

    # 构建 4 板块 x 5 原生池 x 5 价格桶均衡股票池（CSI2000 刻意提高只数体现分散小票单股 ~5万特征）
    price_anchors = [7.5, 18.0, 38.0, 72.0, 145.0]
    pool_specs = [
        ("csi300", 30),
        ("csi500", 40),
        ("csi1000", 50),
        ("csi2000", 80),
        ("other", 40),
    ]
    board_choices = (
        ("60", "XSHG"),
        ("688", "XSHG"),
        ("00", "XSHE"),
        ("300", "XSHE"),
    )

    universe: dict[str, dict[str, Any]] = {}
    code_seq = 1
    for pool_name, n_stk in pool_specs:
        for j in range(n_stk):
            b_code, mkt = board_choices[j % len(board_choices)]
            code = _make_synth_code(b_code, code_seq)
            code_seq += 1
            base_px = price_anchors[j % len(price_anchors)] * float(rng.uniform(0.92, 1.08))
            base_px = round(max(3.5, base_px), 2)
            # 按波动率 x 深度得分区分高弹性股票供 CUSTOM_VOL_DEPTH_TOP_BASKET 选取
            vol_bp = float(rng.uniform(60.0, 260.0))
            depth_rmb = float(rng.uniform(25_000.0, 400_000.0))
            turnover_3m = float(rng.uniform(120_000.0, 2_500_000.0))
            universe[code] = {
                "code": code,
                "market": mkt,
                "board": b_code,
                "native_pool": pool_name,
                "init_px": base_px,
                "vol_bp": vol_bp,
                "depth_rmb": depth_rmb,
                "turnover_3m": turnover_3m,
                "beta": float(rng.uniform(0.75, 1.35)),
            }

    # 为 CUSTOM_VOL_DEPTH_TOP_BASKET 生成严格 < dates[0] 的 T-1..T-20 历史指标
    pre_dates = ["2024-05-15", "2024-05-16", "2024-05-17"]
    custom_metrics: list[dict[str, Any]] = []
    for d_prev in pre_dates:
        for c, info in universe.items():
            custom_metrics.append({
                "date": d_prev,
                "code": c,
                "market": info["market"],
                "board": info["board"],
                "native_pool": info["native_pool"],
                "rolling_20d_vol_bp": info["vol_bp"] * float(rng.uniform(0.9, 1.1)),
                "rolling_20d_l2_depth_rmb": info["depth_rmb"] * float(rng.uniform(0.9, 1.1)),
                "close": info["init_px"],
            })
    custom_pick = select_causal_custom_vol_depth_basket(
        custom_metrics,
        dates[0],
        lookback_days=3,
        top_k=60,
        strict_reject_future=True,
    )

    # 7 个底仓切片的成分股集合
    slice_codes: dict[str, list[str]] = {
        "CSI300": [c for c, x in universe.items() if x["native_pool"] == "csi300"],
        "CSI500": [c for c, x in universe.items() if x["native_pool"] == "csi500"],
        "CSI1000": [c for c, x in universe.items() if x["native_pool"] == "csi1000"],
        "CSI2000": [c for c, x in universe.items() if x["native_pool"] == "csi2000"],
        "CSI1800": [c for c, x in universe.items() if x["native_pool"] in ("csi500", "csi1000")],
        "NON_INDEX_LIQUID": [c for c, x in universe.items() if x["native_pool"] == "other"],
        "CUSTOM_VOL_DEPTH_TOP_BASKET": sorted(custom_pick["weights"]),
    }

    slice_weights: dict[str, dict[str, float]] = {}
    for s_name, c_list in slice_codes.items():
        if s_name == "CUSTOM_VOL_DEPTH_TOP_BASKET":
            slice_weights[s_name] = dict(custom_pick["weights"])
        else:
            raw_w = rng.uniform(0.7, 1.3, size=len(c_list))
            raw_w /= raw_w.sum()
            slice_weights[s_name] = {c: float(w) for c, w in zip(c_list, raw_w)}

    # 生成每日收盘价、涨跌停价、纯现货指数基准与叠加贴水收敛基差的期指走势（含压力日 -9.5% 急跌）
    daily_close_marks: dict[str, dict[str, float]] = {}
    daily_limit_ups: dict[str, dict[str, float]] = {}
    daily_limit_downs: dict[str, dict[str, float]] = {}
    daily_futures_marks: dict[str, dict[str, float]] = {}
    daily_spot_index_marks: dict[str, dict[str, float]] = {}
    intraday_futures_marks: dict[tuple[str, int], dict[str, float]] = {}

    cur_px = {c: x["init_px"] for c, x in universe.items()}
    cur_fut = dict(FUTURES_FAMILY_DEFAULT_PX)
    cur_spot_idx = dict(FUTURES_FAMILY_DEFAULT_PX)
    stress_day_idx = min(len(dates) - 2, max(1, len(dates) // 2)) if include_stress_day else -1

    # 预处理非整点异步 confirmed_wakeup 脉冲时刻
    async_wakeup_clocks = (
        (10 * 60 + 2) * MINUTE + 17 * SECOND,
        (10 * 60 + 41) * MINUTE + 9 * SECOND,
        (13 * 60 + 22) * MINUTE + 31 * SECOND,
        (14 * 60 + 7) * MINUTE + 43 * SECOND,
    )

    for d_i, d_str in enumerate(dates):
        mkt_ret = -0.095 if d_i == stress_day_idx else float(rng.normal(0.0005, 0.011))
        prev_fut_day = dict(cur_fut)
        daily_limit_ups[d_str] = {}
        daily_limit_downs[d_str] = {}
        daily_close_marks[d_str] = {}
        for c, info in universe.items():
            prev_c = cur_px[c]
            ld, lu = compute_limit_prices(prev_c, info["board"])
            daily_limit_downs[d_str][c] = ld
            daily_limit_ups[d_str][c] = lu
            stk_ret = info["beta"] * mkt_ret + float(rng.normal(0.0, 0.012))
            next_c = float(np.clip(round(prev_c * (1.0 + stk_ret), 2), ld, lu))
            daily_close_marks[d_str][c] = next_c
            cur_px[c] = next_c
        daily_futures_marks[d_str] = {}
        daily_spot_index_marks[d_str] = {}
        for inst in ("IF", "IC", "IM"):
            basis_ret = FUTURES_BASIS_CONVERGENCE_BP_PER_DAY[inst] * 1e-4
            cur_spot_idx[inst] = round(cur_spot_idx[inst] * (1.0 + mkt_ret), 4)
            cur_fut[inst] = round(cur_fut[inst] * (1.0 + mkt_ret + basis_ret), 2)
            daily_spot_index_marks[d_str][inst] = cur_spot_idx[inst]
            daily_futures_marks[d_str][inst] = cur_fut[inst]
        # 因果日内期指插值轨（供 ARCH4 实时调仓）
        for frac_i, clk_ns in enumerate(async_wakeup_clocks):
            frac = float(frac_i + 1) / float(len(async_wakeup_clocks) + 1)
            intraday_futures_marks[(d_str, clk_ns)] = {
                inst: round(prev_fut_day[inst] + frac * (cur_fut[inst] - prev_fut_day[inst]), 2)
                for inst in ("IF", "IC", "IM")
            }

    # 生成标准 26 列候选信号流（每切片每日多波整点+接力，覆盖买卖双侧与 F5 跨夜场景）
    cutoff_minutes = (
        9 * 60 + 35,
        9 * 60 + 50,
        10 * 60 + 10,
        10 * 60 + 35,
        11 * 60 + 5,
        13 * 60 + 15,
        13 * 60 + 45,
        14 * 60 + 15,
        14 * 60 + 35,
    )
    signals: list[CandidateSignal] = []
    all_codes_sorted = sorted(universe)

    for d_i, d_str in enumerate(dates):
        for m_i, dec_min in enumerate(cutoff_minutes):
            dec_ns = dec_min * MINUTE
            exit_ns = min((14 * 60 + 55) * MINUTE, dec_ns + 15 * MINUTE)
            # 抽样全市场各切片活跃候选
            pick_n = min(len(all_codes_sorted), 70)
            chosen = rng.choice(all_codes_sorted, size=pick_n, replace=False)
            for c in chosen:
                info = universe[str(c)]
                side = "buy" if float(rng.random()) < 0.55 else "sell"
                ref_px = daily_close_marks[d_str][str(c)]
                lu = daily_limit_ups[d_str][str(c)]
                ld = daily_limit_downs[d_str][str(c)]
                resid_edge = float(rng.uniform(12.0, 42.0))
                resid_lcb = resid_edge - float(rng.uniform(3.0, 7.0))
                if book_model is not None:
                    cost_est = book_model.lookup_impact_bp(
                        market=info["market"],
                        board=info["board"],
                        native_pool=info["native_pool"],
                        clock_ns=dec_ns,
                        side=side,
                        order_rmb=target_ticket_rmb,
                        ref_price=ref_px,
                    ) * 1.4 + 6.8
                else:
                    cost_est = 10.5
                cost_ucb = cost_est + 2.5
                mkt_drift = float(rng.normal(0.0, 2.0))
                drift_adj = info["beta"] * (mkt_drift - 1.5 if side == "buy" else -(mkt_drift + 1.5))
                gross_lcb = resid_lcb + drift_adj
                net_lcb = gross_lcb - cost_ucb
                if net_lcb <= 0.0:
                    continue
                # 模拟温和正期望微观均值回归成交价与半价差滑点（含 F5 跨夜锁死样本）
                gross_realized_bp = float(rng.normal(14.5, 16.0))
                slip_bp_leg = max(0.25, 0.5 * max(0.0, cost_est - 6.8))
                if side == "buy":
                    in_px = round(min(lu, max(ld, ref_px * (1.0 + slip_bp_leg * 1e-4))), 2)
                    exit_ref_px = round(min(lu, max(ld, ref_px * (1.0 + gross_realized_bp * 1e-4))), 2)
                    out_px = round(min(lu, max(ld, exit_ref_px * (1.0 - slip_bp_leg * 1e-4))), 2)
                else:
                    in_px = round(min(lu, max(ld, ref_px * (1.0 - slip_bp_leg * 1e-4))), 2)
                    exit_ref_px = round(min(lu, max(ld, ref_px * (1.0 - gross_realized_bp * 1e-4))), 2)
                    out_px = round(min(lu, max(ld, exit_ref_px * (1.0 + slip_bp_leg * 1e-4))), 2)

                is_f5 = (
                    d_i < len(dates) - 1
                    and m_i == len(cutoff_minutes) - 1
                    and float(rng.random()) < 0.03
                )
                f5_d = dates[d_i + 1] if is_f5 else None
                f5_clk = (9 * 60 + 35) * MINUTE if is_f5 else None
                f5_px = round(daily_close_marks[dates[d_i + 1]][str(c)], 2) if is_f5 else None

                # pool_slice 字段记录原生切片标签，CSI300/500/1000/2000/NON_INDEX_LIQUID 一一对应
                pool_label = (
                    "NON_INDEX_LIQUID"
                    if info["native_pool"] == "other"
                    else info["native_pool"].upper()
                )
                signals.append(
                    CandidateSignal(
                        date=d_str,
                        decision_at_ns=dec_ns,
                        info_available_at_ns=dec_ns - 2 * SECOND,
                        exit_at_ns=exit_ns,
                        horizon_tag="15m",
                        code=str(c),
                        market=info["market"],
                        board=info["board"],
                        pool_slice=pool_label,
                        regime_source="grid18",
                        side=side,
                        resid_edge_bp=resid_edge,
                        resid_edge_lcb_bp=resid_lcb,
                        beta_h=info["beta"],
                        beta_20d_mkt=info["beta"],
                        mkt_drift_bp=mkt_drift,
                        mkt_drift_lcb_bp=mkt_drift - 1.5,
                        mkt_drift_ucb_bp=mkt_drift + 1.5,
                        gross_edge_lcb_bp=gross_lcb,
                        exec_mode="maker_then_sweep" if m_i % 2 == 0 else "taker_immediate",
                        cost_est_bp=cost_est,
                        cost_ucb_bp=cost_ucb,
                        net_edge_lcb_bp=net_lcb,
                        prior_20d_3m_turnover_med_rmb=info["turnover_3m"],
                        pre_opp_l2_depth_rmb=info["depth_rmb"],
                        suggested_order_rmb=target_ticket_rmb,
                        ref_price=ref_px,
                        entry_exec_px=in_px,
                        exit_exec_px=out_px,
                        exit_ref_price=exit_ref_px,
                        entry_snap_ns=dec_ns + 10_000_000,
                        is_exit_f5_locked=is_f5,
                        f5_settle_date=f5_d,
                        f5_settle_clock_ns=f5_clk,
                        f5_settle_px=f5_px,
                    )
                )

        # 注入非整点异步单边 confirmed_wakeup 脉冲（直测 Wave 2 U4 饿死 vs ARCH4 动态对冲救活 D3）
        for w_i, wk_ns in enumerate(async_wakeup_clocks):
            c_str = str(all_codes_sorted[(d_i * 17 + w_i * 29) % len(all_codes_sorted)])
            info = universe[c_str]
            side = "buy" if (d_i + w_i) % 2 == 0 else "sell"
            ref_px = daily_close_marks[d_str][c_str]
            lu = daily_limit_ups[d_str][c_str]
            ld = daily_limit_downs[d_str][c_str]
            cost_est = 9.5
            cost_ucb = 11.5
            gross_realized_bp = 19.0
            if side == "buy":
                in_px = round(min(lu, max(ld, ref_px * 1.0001)), 2)
                exit_ref_px = round(min(lu, max(ld, ref_px * (1.0 + gross_realized_bp * 1e-4))), 2)
                out_px = round(min(lu, max(ld, exit_ref_px * 0.9999)), 2)
            else:
                in_px = round(min(lu, max(ld, ref_px * 0.9999)), 2)
                exit_ref_px = round(min(lu, max(ld, ref_px * (1.0 - gross_realized_bp * 1e-4))), 2)
                out_px = round(min(lu, max(ld, exit_ref_px * 1.0001)), 2)
            pool_label = (
                "NON_INDEX_LIQUID" if info["native_pool"] == "other" else info["native_pool"].upper()
            )
            signals.append(
                CandidateSignal(
                    date=d_str,
                    decision_at_ns=wk_ns,
                    info_available_at_ns=wk_ns - 2 * SECOND,
                    exit_at_ns=min((14 * 60 + 55) * MINUTE, wk_ns + 15 * MINUTE),
                    horizon_tag="15m",
                    code=c_str,
                    market=info["market"],
                    board=info["board"],
                    pool_slice=pool_label,
                    regime_source="confirmed_wakeup",
                    side=side,
                    resid_edge_bp=28.0,
                    resid_edge_lcb_bp=22.0,
                    beta_h=info["beta"],
                    beta_20d_mkt=info["beta"],
                    mkt_drift_bp=0.0,
                    mkt_drift_lcb_bp=-1.0,
                    mkt_drift_ucb_bp=1.0,
                    gross_edge_lcb_bp=21.0,
                    exec_mode="maker_then_sweep",
                    cost_est_bp=cost_est,
                    cost_ucb_bp=cost_ucb,
                    net_edge_lcb_bp=9.5,
                    prior_20d_3m_turnover_med_rmb=info["turnover_3m"],
                    pre_opp_l2_depth_rmb=info["depth_rmb"],
                    suggested_order_rmb=target_ticket_rmb,
                    ref_price=ref_px,
                    entry_exec_px=in_px,
                    exit_exec_px=out_px,
                    exit_ref_price=exit_ref_px,
                    entry_snap_ns=wk_ns + 10_000_000,
                )
            )

    return {
        "dates": dates,
        "universe": universe,
        "slice_weights": slice_weights,
        "custom_basket_meta": {
            "lookback_window": custom_pick["lookback_window"],
            "n_selected": len(custom_pick["weights"]),
        },
        "daily_close_marks": daily_close_marks,
        "daily_limit_ups": daily_limit_ups,
        "daily_limit_downs": daily_limit_downs,
        "daily_futures_marks": daily_futures_marks,
        "daily_spot_index_marks": daily_spot_index_marks,
        "intraday_futures_marks": intraday_futures_marks,
        "signals": signals,
        "stress_day": dates[stress_day_idx] if stress_day_idx >= 0 else None,
    }


# =============================================================================
# 7 底仓 × 双现金制度 (+ 100/0 诊断对照) 同台赛马引擎
# =============================================================================

def _summarize_daily_pair(
    dates: Sequence[str],
    base_bp: Sequence[float],
    cand_bp: Sequence[float],
) -> dict[str, Any]:
    if len(dates) >= 2 and all(d >= OOF for d in dates) and len(dates) <= 308:
        res = paired_daily_hac(dates, base_bp, cand_bp, lag=5)
        return {
            "n_days": res["n_days"],
            "mean_delta_bp": float(res["mean_delta_bp"]),
            "se_bp": float(res["se_bp"]),
            "t_stat": res["t_stat"],
            "ci95_low_bp": float(res["ci95_low_bp"]),
            "ci95_high_bp": float(res["ci95_high_bp"]),
            "stat_backend": "frozen_eval_kernel.paired_daily_hac",
        }
    eff_lag = min(5, max(1, len(dates) - 1))
    raw = paired_hac(np.asarray(base_bp, dtype=np.float64), np.asarray(cand_bp, dtype=np.float64), lags=(eff_lag,))
    row = raw["lags"][str(eff_lag)]
    mean_d = float(raw["mean"])
    se_d = float(row["se"])
    return {
        "n_days": len(dates),
        "mean_delta_bp": mean_d,
        "se_bp": se_d,
        "t_stat": None if row["t"] is None else float(row["t"]),
        "ci95_low_bp": float(mean_d - 1.96 * se_d),
        "ci95_high_bp": float(mean_d + 1.96 * se_d),
        "stat_backend": "algobench.paired_hac_warmup_diagnostic",
    }


def _summarize_daily_series_hac(
    dates: Sequence[str],
    series_bp: Sequence[float],
) -> dict[str, Any]:
    zeros = [0.0] * len(dates)
    res = _summarize_daily_pair(dates, zeros, series_bp)
    arr = np.asarray(series_bp, dtype=np.float64)
    std = float(arr.std(ddof=1)) if len(arr) > 1 else 0.0
    t_val = res["t_stat"]
    if t_val is not None and math.isfinite(float(t_val)):
        p_two = float(2.0 * (1.0 - norm.cdf(abs(float(t_val)))))
    else:
        p_two = 1.0
    return {
        "n_days": res["n_days"],
        "mean_bp": float(res["mean_delta_bp"]),
        "se_bp": float(res["se_bp"]),
        "t_stat": t_val,
        "p_value_two_sided": p_two,
        "ci95_low_bp": float(res["ci95_low_bp"]),
        "ci95_high_bp": float(res["ci95_high_bp"]),
        "ci95_low_gt_zero": bool(float(res["ci95_low_bp"]) > 0.0),
        "hlz_z_ge_3": bool(t_val is not None and float(t_val) >= 3.0),
        "annualized_sharpe": float(arr.mean() / std * math.sqrt(252.0)) if std > 0.0 else 0.0,
        "stat_backend": res["stat_backend"],
    }


def _select_deterministic_knee(
    grid_x: Sequence[float],
    objective_y: Sequence[float],
    *,
    saturation_frac: float = 0.95,
) -> dict[str, Any]:
    """零人工干预的确定性边际饱和拐点锁定器（兼顾平台饱和与倒 U 型峰值）。"""
    if not grid_x or len(grid_x) != len(objective_y):
        raise ValueError("拐点扫描 grid_x 与 objective_y 须非空且等长")
    xs = [float(x) for x in grid_x]
    ys = [float(y) for y in objective_y]
    y0 = ys[0]
    y_max = max(ys)
    best_idx = int(np.argmax(np.asarray(ys, dtype=np.float64)))
    if y_max <= y0 + 1e-9:
        knee_idx = 0
    else:
        target = y0 + float(saturation_frac) * (y_max - y0)
        knee_idx = next((i for i, y in enumerate(ys) if y >= target - 1e-12), best_idx)
    marginal_deltas = [
        {
            "from_x": xs[i - 1],
            "to_x": xs[i],
            "delta_y": ys[i] - ys[i - 1],
            "slope": (ys[i] - ys[i - 1]) / (xs[i] - xs[i - 1]) if xs[i] != xs[i - 1] else 0.0,
        }
        for i in range(1, len(xs))
    ]
    return {
        "knee_index": int(knee_idx),
        "knee_x": xs[knee_idx],
        "knee_y": ys[knee_idx],
        "max_index": int(best_idx),
        "max_x": xs[best_idx],
        "max_y": ys[best_idx],
        "baseline_y": y0,
        "saturation_frac": float(saturation_frac),
        "marginal_deltas": marginal_deltas,
    }


def _assert_warmup_only(dates_sorted: Sequence[str], signals: Sequence[CandidateSignal]) -> str:
    if not dates_sorted:
        raise ValueError("预热期日期序列不能为空")
    max_d = max(dates_sorted)
    if max_d > WARMUP_MAX_DATE:
        raise CausalLeakageError(
            f"P10-2 预热期防火墙拦截: dates 含超界日期 max_date={max_d} > {WARMUP_MAX_DATE} (严禁触碰 OOF)"
        )
    for sig in signals:
        if str(sig.date) > WARMUP_MAX_DATE:
            raise CausalLeakageError(
                f"P10-2 预热期防火墙拦截: signal.date={sig.date} > {WARMUP_MAX_DATE} (严禁触碰 OOF)"
            )
    return sha256(",".join(dates_sorted).encode("utf-8")).hexdigest()


# =============================================================================
# P10-2 预热期两条物理诊断拐点曲线扫描器 (<= 2024-06-28, 0 OOF)
# =============================================================================

_CURVE_WORKER_CTX: dict[str, Any] = {}


def _init_warmup_curve_worker(ctx: dict[str, Any]) -> None:
    global _CURVE_WORKER_CTX
    _CURVE_WORKER_CTX = ctx


def _eval_warmup_curve_point(
    ctx: Mapping[str, Any],
    slice_idx: int,
    s_name: str,
    curve_kind: str,
    grid_idx: int,
    param_val: float,
) -> tuple[int, str, int, dict[str, Any], float, float, float]:
    dates_sorted = ctx["dates_sorted"]
    universe = ctx["universe"]
    s_weights = ctx["slice_weights"][s_name]
    slice_signals = ctx["signals_by_slice"][s_name]
    init_px = ctx["init_px"]
    init_fut_marks = ctx["init_fut_marks"]
    init_spot_idx = ctx["init_spot_idx"]
    initial_equity_rmb = float(ctx["initial_equity_rmb"])

    if curve_kind == "A":
        f_val = float(param_val)
        cfg = CapitalStructureConfig.futures_substitution(
            f_val,
            margin_rate=float(ctx["margin_rate"]),
            var_buffer_ratio=float(ctx["var_buffer_ratio"]),
        )
        tpl = build_portfolio_template(
            slice_name=s_name,
            cash_regime=cfg.name,
            as_of_date=dates_sorted[0],
            weights=s_weights,
            prev_close_prices=init_px,
            constituent_meta=universe,
            initial_equity_rmb=initial_equity_rmb,
            futures_marks=init_fut_marks,
            exact_zero_cash_diagnostic=(f_val == 0.0),
            capital_config=cfg,
        )
        ledger = tpl.make_ledger(
            ack_lag_ns=int(ctx["ack_lag_ns"]),
            send_lag_ns=int(ctx["send_lag_ns"]),
        )
        res = ledger.run_signal_stream(
            trading_dates=dates_sorted,
            signals=slice_signals,
            daily_close_marks=ctx["daily_close_marks"],
            daily_limit_ups=ctx["daily_limit_ups"],
            daily_limit_downs=ctx["daily_limit_downs"],
            daily_futures_marks=ctx["daily_futures_marks"],
            daily_spot_index_marks=ctx["daily_spot_index_marks"],
            initial_spot_index_marks=init_spot_idx,
            target_ticket_rmb=ctx["target_ticket_rmb"],
            min_notional_mode=str(ctx["min_notional_mode"]),
            strict_audit_each_day=True,
            enable_w4_rmb_replacement=bool(ctx["enable_w4_rmb_replacement"]),
            w4_switch_hysteresis_rmb=float(ctx["w4_switch_hysteresis_rmb"]),
            enable_w4_waterfilling_q_star=bool(ctx.get("enable_w4_waterfilling_q_star", False)),
            intraday_panel_quotes=ctx.get("intraday_panel_quotes"),
            daily_corp_actions=ctx.get("daily_corp_actions"),
            monthly_pit_rebalance=bool(ctx.get("monthly_pit_rebalance", False)),
            monthly_target_weights_by_date=(
                {
                    d_k: w_map[s_name]
                    for d_k, w_map in ctx["monthly_slice_weights_by_date"].items()
                    if s_name in w_map
                }
                if ctx.get("monthly_slice_weights_by_date")
                else None
            ),
        )
        sm = res["summary"]
        cons_err = float(sm["max_conservation_err_rmb"])
        four_col_err = max(
            float(sm["four_column_reconciliation_err_rmb"]),
            float(sm["account_total_four_col_reconciliation_err_rmb"]),
        )
        pure_bp = float(sm["pure_t0_net_bp"])
        pt = {
            "f_fut": f_val,
            "spot_ratio": float(cfg.spot_ratio),
            "initial_free_cash_rmb": float(tpl.free_cash_rmb),
            "initial_futures_im_rmb": float(tpl.futures_initial_margin_rmb),
            "initial_futures_var_rmb": float(tpl.futures_variation_cash_rmb),
            "sell_first_mode": sm["sell_first_mode"],
            "pure_t0_net_pnl_rmb": float(sm["pure_t0_net_pnl_rmb"]),
            "pure_t0_net_bp": pure_bp,
            "futures_overlay_basis_pnl_rmb": float(sm["futures_overlay_basis_pnl_rmb"]),
            "futures_overlay_basis_bp": float(sm["futures_overlay_basis_bp"]),
            "sellable_inventory_insufficiency_rate": float(sm["sellable_inventory_insufficiency_rate"]),
            "sellable_inventory_binding_rate": float(sm["sellable_inventory_binding_rate"]),
            "filled_entries": int(sm["filled_entries"]),
            "daily_turnover_multiple": float(sm["daily_turnover_multiple"]),
            "max_conservation_err_rmb": cons_err,
            "four_column_reconciliation_err_rmb": float(sm["four_column_reconciliation_err_rmb"]),
        }
        return slice_idx, "A", grid_idx, pt, pure_bp, cons_err, four_col_err

    c_val = float(param_val)
    cfg_b = CapitalStructureConfig.margin_intraday_credit(
        c_val,
        spot_ratio=float(ctx["curve_b_spot_ratio"]),
        overnight_borrow_apr=float(ctx["overnight_borrow_apr"]),
    )
    tpl_b = build_portfolio_template(
        slice_name=s_name,
        cash_regime=cfg_b.name,
        as_of_date=dates_sorted[0],
        weights=s_weights,
        prev_close_prices=init_px,
        constituent_meta=universe,
        initial_equity_rmb=initial_equity_rmb,
        futures_marks=init_fut_marks,
        capital_config=cfg_b,
    )
    ledger_b = tpl_b.make_ledger(
        ack_lag_ns=int(ctx["ack_lag_ns"]),
        send_lag_ns=int(ctx["send_lag_ns"]),
    )
    res_b = ledger_b.run_signal_stream(
        trading_dates=dates_sorted,
        signals=slice_signals,
        daily_close_marks=ctx["daily_close_marks"],
        daily_limit_ups=ctx["daily_limit_ups"],
        daily_limit_downs=ctx["daily_limit_downs"],
        daily_futures_marks=ctx["daily_futures_marks"],
        daily_spot_index_marks=ctx["daily_spot_index_marks"],
        initial_spot_index_marks=init_spot_idx,
        target_ticket_rmb=ctx["target_ticket_rmb"],
        min_notional_mode=str(ctx["min_notional_mode"]),
        strict_audit_each_day=True,
        enable_w4_rmb_replacement=bool(ctx["enable_w4_rmb_replacement"]),
        w4_switch_hysteresis_rmb=float(ctx["w4_switch_hysteresis_rmb"]),
        enable_w4_waterfilling_q_star=bool(ctx.get("enable_w4_waterfilling_q_star", False)),
        intraday_panel_quotes=ctx.get("intraday_panel_quotes"),
        daily_corp_actions=ctx.get("daily_corp_actions"),
        monthly_pit_rebalance=bool(ctx.get("monthly_pit_rebalance", False)),
        monthly_target_weights_by_date=(
            {
                d_k: w_map[s_name]
                for d_k, w_map in ctx["monthly_slice_weights_by_date"].items()
                if s_name in w_map
            }
            if ctx.get("monthly_slice_weights_by_date")
            else None
        ),
    )
    sm_b = res_b["summary"]
    cons_err = float(sm_b["max_conservation_err_rmb"])
    four_col_err = max(
        float(sm_b["four_column_reconciliation_err_rmb"]),
        float(sm_b["account_total_four_col_reconciliation_err_rmb"]),
    )
    net_after_int_bp = (
        float(sm_b["pure_t0_net_pnl_rmb"]) - float(sm_b["cum_margin_interest_rmb"])
    ) / initial_equity_rmb * 1e4
    obj_b = (
        float(sm_b["pure_t0_net_bp"])
        if str(ctx["curve_b_objective"]) == "pure_t0_net_bp"
        else net_after_int_bp
    )
    pt_b = {
        "intraday_margin_credit_rmb": c_val,
        "spot_ratio": float(cfg_b.spot_ratio),
        "daily_turnover_multiple": float(sm_b["daily_turnover_multiple"]),
        "filled_entries": int(sm_b["filled_entries"]),
        "margin_funded_buys_count": int(sm_b["margin_funded_buys_count"]),
        "peak_margin_borrowed_rmb": float(sm_b["peak_margin_borrowed_rmb"]),
        "peak_overnight_margin_borrowed_rmb": float(sm_b["peak_overnight_margin_borrowed_rmb"]),
        "overnight_margin_carry_events": int(sm_b["overnight_margin_carry_events"]),
        "pure_t0_net_pnl_rmb": float(sm_b["pure_t0_net_pnl_rmb"]),
        "pure_t0_net_bp": float(sm_b["pure_t0_net_bp"]),
        "cum_margin_interest_rmb": float(sm_b["cum_margin_interest_rmb"]),
        "f5_interest_drag_bp": float(sm_b["cum_margin_interest_bp"]),
        "net_after_interest_bp": net_after_int_bp,
        "max_conservation_err_rmb": cons_err,
        "four_column_reconciliation_err_rmb": float(sm_b["four_column_reconciliation_err_rmb"]),
    }
    return slice_idx, "B", grid_idx, pt_b, obj_b, cons_err, four_col_err


def _run_warmup_curve_point_task(
    task: tuple[int, str, str, int, float],
) -> tuple[int, str, int, dict[str, Any], float, float, float]:
    slice_idx, s_name, curve_kind, grid_idx, param_val = task
    return _eval_warmup_curve_point(_CURVE_WORKER_CTX, slice_idx, s_name, curve_kind, grid_idx, param_val)


def scan_warmup_capital_curves(
    *,
    dates: Sequence[str],
    universe: Mapping[str, Mapping[str, Any]],
    slice_weights: Mapping[str, Mapping[str, float]],
    signals: Sequence[CandidateSignal],
    daily_close_marks: Mapping[str, Mapping[str, float]],
    daily_limit_ups: Mapping[str, Mapping[str, float]],
    daily_limit_downs: Mapping[str, Mapping[str, float]],
    daily_futures_marks: Mapping[str, Mapping[str, float]] | None = None,
    daily_spot_index_marks: Mapping[str, Mapping[str, float]] | None = None,
    slices: Sequence[str] = MANDATORY_PORTFOLIO_SLICES,
    f_fut_grid: Sequence[float] = CURVE_A_DEFAULT_F_FUT_GRID,
    credit_grid_rmb: Sequence[float] = CURVE_B_DEFAULT_CREDIT_GRID_RMB,
    curve_b_spot_ratio: float = 0.95,
    margin_rate: float = FUTURES_DEFAULT_MARGIN_RATE,
    var_buffer_ratio: float = FUTURES_DEFAULT_VAR_BUFFER_RATIO,
    overnight_borrow_apr: float = DEFAULT_OVERNIGHT_BORROW_APR,
    saturation_frac: float = 0.95,
    ack_lag_ns: int = DEFAULT_ACK_LAG_NS,
    send_lag_ns: int = DEFAULT_SEND_LAG_NS,
    target_ticket_rmb: float | None = 30_000.0,
    min_notional_mode: str = "auto",
    initial_equity_rmb: float = INITIAL_EQUITY_RMB,
    data_source: str = "unspecified",
    require_real_117d_warmup: bool = False,
    curve_b_objective: str = "net_after_interest_bp",
    enable_w4_rmb_replacement: bool = False,
    w4_switch_hysteresis_rmb: float = 50.0,
    enable_w4_waterfilling_q_star: bool = False,
    arch2_min_f_fut: float = 0.0,
    intraday_panel_quotes: Mapping[tuple[str, str], Mapping[str, np.ndarray]] | None = None,
    daily_corp_actions: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
    monthly_pit_rebalance: bool = False,
    monthly_slice_weights_by_date: Mapping[str, Mapping[str, Mapping[str, float]]] | None = None,
    max_workers: int = 1,
) -> dict[str, Any]:
    """严格锁死 <= 2024-06-28 的两条预热期物理诊断拐点曲线扫描器（零人工干预确定性锁拐点）。"""
    dates_sorted = [validate_iso_date(str(d)) for d in dates]
    if dates_sorted != sorted(set(dates_sorted)):
        raise ValueError("dates 必须严格递增且无重复")
    if require_real_117d_warmup:
        if str(data_source) != "wenjie_real_warmup_117d":
            raise ValueError(
                f"Opus B1 门禁拒绝非真实预热数据源: data_source={data_source!r} != 'wenjie_real_warmup_117d'"
            )
        if len(dates_sorted) != 117:
            raise ValueError(
                f"Opus B1 门禁要求真实 117 日预热期: len(dates)={len(dates_sorted)} != 117"
            )
    warmup_dates_sha = _assert_warmup_only(dates_sorted, signals)
    if not (0.95 <= float(curve_b_spot_ratio) <= 1.00):
        raise ValueError(f"curve_b_spot_ratio 须位于 [0.95, 1.00]，当前 {curve_b_spot_ratio}")

    init_fut_marks = dict(FUTURES_FAMILY_DEFAULT_PX)
    if daily_futures_marks and dates_sorted[0] in daily_futures_marks:
        init_fut_marks.update(daily_futures_marks[dates_sorted[0]])
    init_spot_idx = dict(FUTURES_FAMILY_DEFAULT_PX)
    if daily_spot_index_marks and dates_sorted[0] in daily_spot_index_marks:
        init_spot_idx.update(daily_spot_index_marks[dates_sorted[0]])
    init_px = {str(c): float(info["init_px"]) for c, info in universe.items()}

    signals_by_slice: dict[str, list[CandidateSignal]] = {}
    tasks: list[tuple[int, str, str, int, float]] = []
    for s_idx, s_name in enumerate(slices):
        s_codes = set(slice_weights[s_name].keys())
        signals_by_slice[s_name] = [sig for sig in signals if sig.code in s_codes]
        for g_idx, f_fut in enumerate(f_fut_grid):
            tasks.append((s_idx, s_name, "A", g_idx, float(f_fut)))
        for g_idx, cred in enumerate(credit_grid_rmb):
            tasks.append((s_idx, s_name, "B", g_idx, float(cred)))

    shared_ctx: dict[str, Any] = {
        "dates_sorted": dates_sorted,
        "universe": universe,
        "slice_weights": {s_name: slice_weights[s_name] for s_name in slices},
        "signals_by_slice": signals_by_slice,
        "daily_close_marks": daily_close_marks,
        "daily_limit_ups": daily_limit_ups,
        "daily_limit_downs": daily_limit_downs,
        "daily_futures_marks": daily_futures_marks,
        "daily_spot_index_marks": daily_spot_index_marks,
        "init_fut_marks": init_fut_marks,
        "init_spot_idx": init_spot_idx,
        "init_px": init_px,
        "margin_rate": float(margin_rate),
        "var_buffer_ratio": float(var_buffer_ratio),
        "curve_b_spot_ratio": float(curve_b_spot_ratio),
        "overnight_borrow_apr": float(overnight_borrow_apr),
        "ack_lag_ns": int(ack_lag_ns),
        "send_lag_ns": int(send_lag_ns),
        "target_ticket_rmb": target_ticket_rmb,
        "min_notional_mode": str(min_notional_mode),
        "initial_equity_rmb": float(initial_equity_rmb),
        "curve_b_objective": str(curve_b_objective),
        "enable_w4_rmb_replacement": bool(enable_w4_rmb_replacement),
        "w4_switch_hysteresis_rmb": float(w4_switch_hysteresis_rmb),
        "enable_w4_waterfilling_q_star": bool(enable_w4_waterfilling_q_star),
        "intraday_panel_quotes": intraday_panel_quotes,
        "daily_corp_actions": daily_corp_actions,
        "monthly_pit_rebalance": bool(monthly_pit_rebalance),
        "monthly_slice_weights_by_date": monthly_slice_weights_by_date,
    }

    if int(max_workers) > 1 and len(tasks) > 1:
        from scripts._mp_safety import safe_mp_context

        eff_w = min(12, max(1, int(max_workers)), len(tasks))
        mp_ctx = safe_mp_context("forkserver")
        with ProcessPoolExecutor(
            max_workers=eff_w,
            mp_context=mp_ctx,
            initializer=_init_warmup_curve_worker,
            initargs=(shared_ctx,),
        ) as ex:
            results = list(ex.map(_run_warmup_curve_point_task, tasks))
    else:
        results = [
            _eval_warmup_curve_point(shared_ctx, s_idx, s_name, ck, g_idx, pv)
            for s_idx, s_name, ck, g_idx, pv in tasks
        ]

    results.sort(key=lambda r: (r[0], r[1], r[2]))
    pts_a_map: dict[str, list[dict[str, Any]]] = {s: [] for s in slices}
    objs_a_map: dict[str, list[float]] = {s: [] for s in slices}
    pts_b_map: dict[str, list[dict[str, Any]]] = {s: [] for s in slices}
    objs_b_map: dict[str, list[float]] = {s: [] for s in slices}
    max_cons_err = 0.0
    max_four_col_err = 0.0
    for s_idx, ck, _g_idx, pt, obj_v, cons_err, four_col_err in results:
        s_name = slices[s_idx]
        max_cons_err = max(max_cons_err, cons_err)
        max_four_col_err = max(max_four_col_err, four_col_err)
        if ck == "A":
            pts_a_map[s_name].append(pt)
            objs_a_map[s_name].append(obj_v)
        else:
            pts_b_map[s_name].append(pt)
            objs_b_map[s_name].append(obj_v)

    curve_a_by_slice: dict[str, Any] = {}
    curve_b_by_slice: dict[str, Any] = {}
    locked_knees: dict[str, dict[str, Any]] = {}
    for s_name in slices:
        pts_a = pts_a_map[s_name]
        objs_a = objs_a_map[s_name]
        grid_a_f = [float(x) for x in f_fut_grid]
        elig_a = [i for i, fv in enumerate(grid_a_f) if fv >= float(arch2_min_f_fut) - 1e-12]
        if float(arch2_min_f_fut) > 0.0 and elig_a:
            sub_knee = _select_deterministic_knee(
                [grid_a_f[i] for i in elig_a],
                [objs_a[i] for i in elig_a],
                saturation_frac=saturation_frac,
            )
            knee_a = {
                **sub_knee,
                "knee_index": int(elig_a[sub_knee["knee_index"]]),
                "max_index": int(elig_a[sub_knee["max_index"]]),
                "arch2_min_f_fut": float(arch2_min_f_fut),
                "diagnostic_zero_excluded_from_selection": bool(any(fv < float(arch2_min_f_fut) - 1e-12 for fv in grid_a_f)),
            }
        else:
            knee_a = _select_deterministic_knee(grid_a_f, objs_a, saturation_frac=saturation_frac)
        pt_a_star = pts_a[knee_a["knee_index"]]
        curve_a_by_slice[s_name] = {
            "points": pts_a,
            "knee": knee_a,
            "f_fut_star": float(pt_a_star["f_fut"]),
            "spot_ratio_star": float(pt_a_star["spot_ratio"]),
            "c_star_rmb": float(pt_a_star["initial_free_cash_rmb"]),
            "pure_t0_net_bp_at_star": float(pt_a_star["pure_t0_net_bp"]),
            "sellable_inventory_insufficiency_rate_at_star": float(pt_a_star["sellable_inventory_insufficiency_rate"]),
        }

        pts_b = pts_b_map[s_name]
        objs_b = objs_b_map[s_name]
        knee_b = _select_deterministic_knee([float(x) for x in credit_grid_rmb], objs_b, saturation_frac=saturation_frac)
        pt_b_star = pts_b[knee_b["knee_index"]]
        curve_b_by_slice[s_name] = {
            "points": pts_b,
            "knee": knee_b,
            "credit_star_rmb": float(pt_b_star["intraday_margin_credit_rmb"]),
            "net_after_interest_bp_at_star": float(pt_b_star["net_after_interest_bp"]),
            "f5_interest_drag_bp_at_star": float(pt_b_star["f5_interest_drag_bp"]),
        }

        f_star_v = float(pt_a_star["f_fut"])
        c_star_v = float(pt_b_star["intraday_margin_credit_rmb"])
        locked_knees[s_name] = {
            "f_fut_star": f_star_v,
            "spot_ratio_star": float(pt_a_star["spot_ratio"]),
            "c_star_rmb": float(pt_a_star["initial_free_cash_rmb"]),
            "credit_star_rmb": c_star_v,
            "curve_b_spot_ratio": float(curve_b_spot_ratio),
            "arch2_degenerated_to_zero": bool(f_star_v <= 1e-12),
            "arch2_structural_ref_f_fut": (0.20 if f_star_v <= 1e-12 else None),
            "arch3_degenerated_to_zero": bool(c_star_v <= 1e-6),
            "arch3_structural_ref_credit_rmb": (30_000_000.0 if c_star_v <= 1e-6 else None),
        }

    payload: dict[str, Any] = {
        "schema": "t0fp.wave3.track_d_warmup_capital_curves.v1",
        "data_source": str(data_source),
        "dates": dates_sorted,
        "n_days": len(dates_sorted),
        "max_date": max(dates_sorted),
        "warmup_cutoff_date": WARMUP_MAX_DATE,
        "warmup_dates_sha256": warmup_dates_sha,
        "oof_days_touched": 0,
        "trial_budget_consumed": 0,
        "slices": list(slices),
        "f_fut_grid": [float(x) for x in f_fut_grid],
        "credit_grid_rmb": [float(x) for x in credit_grid_rmb],
        "curve_b_spot_ratio": float(curve_b_spot_ratio),
        "overnight_borrow_apr": float(overnight_borrow_apr),
        "saturation_frac": float(saturation_frac),
        "objective_curve_a": "pure_t0_net_bp_excluding_futures_basis",
        "objective_curve_b": (
            "pure_t0_net_bp"
            if str(curve_b_objective) == "pure_t0_net_bp"
            else "pure_t0_net_bp_minus_f5_overnight_margin_interest_bp"
        ),
        "target_ticket_rmb": target_ticket_rmb,
        "min_notional_mode": min_notional_mode,
        "arch2_min_f_fut": float(arch2_min_f_fut),
        "enable_w4_rmb_replacement": bool(enable_w4_rmb_replacement),
        "curve_a_futures_substitution": curve_a_by_slice,
        "curve_b_margin_intraday_credit": curve_b_by_slice,
        "locked_oof_knees_by_slice": locked_knees,
        "max_conservation_err_rmb": max_cons_err,
        "max_four_col_reconciliation_err_rmb": max_four_col_err,
        "passed": bool(
            max_cons_err < EQUITY_CONSERVATION_TOL_RMB
            and max_four_col_err < EQUITY_CONSERVATION_TOL_RMB
        ),
    }
    assert_zero_security_codes(payload)
    return payload



# =============================================================================
# P10-3 + Opus (3)② 正式 308 日评估矩阵 (7×4+Legacy+100/0) 与 TrialLedger 接口
# =============================================================================

def build_formal_oof_archetype_configs(
    slice_name: str,
    *,
    locked_knee: Mapping[str, Any] | None = None,
    margin_rate: float = FUTURES_DEFAULT_MARGIN_RATE,
    var_buffer_ratio: float = FUTURES_DEFAULT_VAR_BUFFER_RATIO,
    overnight_borrow_apr: float = DEFAULT_OVERNIGHT_BORROW_APR,
    dynamic_hedge_fee_rate: float = DEFAULT_DYNAMIC_HEDGE_FEE_RATE,
    dynamic_hedge_slippage_bp: float = DEFAULT_DYNAMIC_HEDGE_SLIPPAGE_BP,
    dynamic_hedge_margin_rate: float = DEFAULT_DYNAMIC_HEDGE_MARGIN_RATE,
    dynamic_hedge_min_deadband_rmb: float = 0.0,
    include_100_0_diagnostic: bool = True,
    attach_degenerate_structural_refs: bool = False,
) -> dict[str, CapitalStructureConfig]:
    """构建单切片事前锁定的 4 类代表现实账户架构 + Wave 2 Legacy 对照臂 + 可选 100/0 诊断底线。"""
    if slice_name not in MANDATORY_PORTFOLIO_SLICES:
        raise ValueError(f"未知底仓切片: {slice_name!r}")
    f_fut_star = float(locked_knee["f_fut_star"]) if locked_knee and "f_fut_star" in locked_knee else 0.20
    credit_star = float(locked_knee["credit_star_rmb"]) if locked_knee and "credit_star_rmb" in locked_knee else 30_000_000.0
    cb_spot = float(locked_knee.get("curve_b_spot_ratio", 0.95)) if locked_knee else 0.95

    out: dict[str, CapitalStructureConfig] = {
        "ARCH1_PURE_SPOT_BASE": CapitalStructureConfig.pure_spot_95_5(name="ARCH1_PURE_SPOT_BASE"),
        "ARCH2_FUTURES_CUSHION_KNEE": CapitalStructureConfig.futures_substitution(
            f_fut_star,
            margin_rate=margin_rate,
            var_buffer_ratio=var_buffer_ratio,
            sell_first_reserve_mode=(SELL_FIRST_MODE_STRICT if f_fut_star > 0.0 else SELL_FIRST_MODE_LOCKED_NO_RELAY),
            name="ARCH2_FUTURES_CUSHION_KNEE",
        ),
        "ARCH3_MARGIN_INTRADAY_CREDIT": CapitalStructureConfig.margin_intraday_credit(
            credit_star,
            spot_ratio=cb_spot,
            overnight_borrow_apr=overnight_borrow_apr,
            name="ARCH3_MARGIN_INTRADAY_CREDIT",
        ),
        "ARCH4_DYNAMIC_FUTURES_ETF_HEDGE": CapitalStructureConfig.dynamic_futures_etf_hedge(
            spot_ratio=0.95,
            futures_ratio=0.0,
            margin_rate=margin_rate,
            var_buffer_ratio=var_buffer_ratio,
            intraday_margin_credit_rmb=0.0,
            overnight_borrow_apr=overnight_borrow_apr,
            dynamic_hedge_fee_rate=dynamic_hedge_fee_rate,
            dynamic_hedge_slippage_bp=dynamic_hedge_slippage_bp,
            dynamic_hedge_margin_rate=dynamic_hedge_margin_rate,
            dynamic_hedge_min_deadband_rmb=dynamic_hedge_min_deadband_rmb,
            name="ARCH4_DYNAMIC_FUTURES_ETF_HEDGE",
        ),
        WAVE2_LEGACY_ARM_NAME: CapitalStructureConfig.pure_spot_95_5(name=WAVE2_LEGACY_ARM_NAME),
    }
    if attach_degenerate_structural_refs:
        if f_fut_star <= 1e-12:
            out["ARCH2_FIXED_20PCT_REF"] = CapitalStructureConfig.futures_substitution(
                0.20,
                margin_rate=margin_rate,
                var_buffer_ratio=var_buffer_ratio,
                sell_first_reserve_mode=SELL_FIRST_MODE_STRICT,
                name="ARCH2_FIXED_20PCT_REF",
            )
        if credit_star <= 1e-6:
            out["ARCH3_FIXED_30M_REF"] = CapitalStructureConfig.margin_intraday_credit(
                30_000_000.0,
                spot_ratio=cb_spot,
                overnight_borrow_apr=overnight_borrow_apr,
                name="ARCH3_FIXED_30M_REF",
            )
    if include_100_0_diagnostic:
        out[DIAGNOSTIC_FLOOR_ARM_NAME] = CapitalStructureConfig.pure_spot_100_0(name=DIAGNOSTIC_FLOOR_ARM_NAME)
    return out


def verify_inherited_trial_ledgers(
    xshe_ledger_path: str | Path,
    xshg_ledger_path: str | Path,
    *,
    expected_xshe: int = 7,
    expected_xshg: int = 2,
) -> dict[str, Any]:
    """严格只读核验波次 3 继承的真实 TrialLedger 底数（运行前必须 XSHE==7, XSHG==2）。"""
    p_sz = Path(xshe_ledger_path)
    p_sh = Path(xshg_ledger_path)
    if not p_sz.is_file():
        raise FileNotFoundError(f"XSHE TrialLedger 不存在: {p_sz}")
    if not p_sh.is_file():
        raise FileNotFoundError(f"XSHG TrialLedger 不存在: {p_sh}")
    doc_sz = json.loads(p_sz.read_text(encoding="utf-8"))
    doc_sh = json.loads(p_sh.read_text(encoding="utf-8"))
    assert_zero_security_codes(doc_sz)
    assert_zero_security_codes(doc_sh)

    cnt_sz = int(doc_sz["trial_count"])
    cnt_sh = int(doc_sh["trial_count"])
    if doc_sz.get("market") != "XSHE" or cnt_sz != int(expected_xshe):
        raise ValueError(f"XSHE TrialLedger 运行前底数不符: market={doc_sz.get('market')}, trial_count={cnt_sz} != {expected_xshe}")
    if doc_sh.get("market") != "XSHG" or cnt_sh != int(expected_xshg):
        raise ValueError(f"XSHG TrialLedger 运行前底数不符: market={doc_sh.get('market')}, trial_count={cnt_sh} != {expected_xshg}")

    res = {
        "xshe_pre_trial_count": cnt_sz,
        "xshg_pre_trial_count": cnt_sh,
        "xshe_expected_post_trial_count": cnt_sz + 1,
        "xshg_expected_post_trial_count": cnt_sh + 1,
        "xshe_post_bonferroni_two_sided_95_z": float(norm.ppf(1.0 - 0.025 / float(cnt_sz + 1))),
        "xshg_post_bonferroni_two_sided_95_z": float(norm.ppf(1.0 - 0.025 / float(cnt_sh + 1))),
        "xshe_stagnation_circuit_breaker": bool(doc_sz.get("stagnation_circuit_breaker", False)),
        "xshg_stagnation_circuit_breaker": bool(doc_sh.get("stagnation_circuit_breaker", False)),
        "read_only_check": True,
    }
    assert_zero_security_codes(res)
    return res


def record_wave3_joint_oof_trial_ledgers(
    *,
    xshe_ledger_path: str | Path,
    xshg_ledger_path: str | Path,
    wave_id: str,
    hypothesis_family: str,
    oof_dates: Sequence[str],
    xshe_neutral_hac: Mapping[str, Any],
    xshg_neutral_hac: Mapping[str, Any],
    xshe_pessimistic_hac: Mapping[str, Any] | None = None,
    xshg_pessimistic_hac: Mapping[str, Any] | None = None,
    primary_horizon: str = PRIMARY_SELECTION_HORIZON,
    expected_pre_xshe: int = 7,
    expected_pre_xshg: int = 2,
    dry_run: bool = True,
) -> dict[str, Any]:
    """与冻结 eval_kernel.TrialLedger 无缝对接的唯一一次联合 OOF 登记器（7->8, 2->3）。"""
    if str(primary_horizon) != PRIMARY_SELECTION_HORIZON:
        raise ValueError(f"预注册主择优期限锁死为 {PRIMARY_SELECTION_HORIZON!r}，拒绝 {primary_horizon!r}")
    checked_dates = [validate_iso_date(str(d)) for d in oof_dates]
    if len(checked_dates) < 2 or len(checked_dates) > 308 or any(d < OOF for d in checked_dates):
        raise ValueError("TrialLedger 登记仅允许 >= 2024-07-01 且 N in [2, 308] 的正式 OOF 日期")

    pre = verify_inherited_trial_ledgers(
        xshe_ledger_path,
        xshg_ledger_path,
        expected_xshe=expected_pre_xshe,
        expected_xshg=expected_pre_xshg,
    )
    if dry_run:
        return {
            "dry_run": True,
            "primary_selection_horizon": PRIMARY_SELECTION_HORIZON,
            "pre_check": pre,
            "would_increment_to": {"XSHE": expected_pre_xshe + 1, "XSHG": expected_pre_xshg + 1},
        }

    led_sz = TrialLedger(xshe_ledger_path, market="XSHE")
    led_sh = TrialLedger(xshg_ledger_path, market="XSHG")
    e_sz = led_sz.record_wave(
        wave_id=f"{wave_id}_xshe",
        hypothesis_family=hypothesis_family,
        neutral_hac=xshe_neutral_hac,
        pessimistic_hac=xshe_pessimistic_hac,
        scope_expanded=True,
        metric_aggregation="daily_total",
    )
    e_sh = led_sh.record_wave(
        wave_id=f"{wave_id}_xshg",
        hypothesis_family=hypothesis_family,
        neutral_hac=xshg_neutral_hac,
        pessimistic_hac=xshg_pessimistic_hac,
        scope_expanded=True,
        metric_aggregation="daily_total",
    )
    if led_sz.trial_count != expected_pre_xshe + 1 or led_sh.trial_count != expected_pre_xshg + 1:
        raise RuntimeError(
            f"TrialLedger 递增结果异常: XSHE={led_sz.trial_count}, XSHG={led_sh.trial_count}"
        )
    out = {
        "dry_run": False,
        "primary_selection_horizon": PRIMARY_SELECTION_HORIZON,
        "pre_check": pre,
        "post_trial_counts": {"XSHE": led_sz.trial_count, "XSHG": led_sh.trial_count},
        "xshe_entry": e_sz,
        "xshg_entry": e_sh,
    }
    assert_zero_security_codes(out)
    return out


def summarize_formal_oof_statistics(
    *,
    dates: Sequence[str],
    slices: Sequence[str],
    arms: Mapping[str, Mapping[str, Any]],
    primary_archetypes: Sequence[str] = FORMAL_OOF_ARCHETYPES,
    legacy_arm_name: str = WAVE2_LEGACY_ARM_NAME,
    primary_horizon: str = PRIMARY_SELECTION_HORIZON,
    horizons_evaluated: Sequence[str] = ("5m", "15m", "30m", "60m"),
    expected_post_xshe_trials: int = 8,
    expected_post_xshg_trials: int = 3,
) -> dict[str, Any]:
    """跨 7×4=28 主臂计算 HAC/BH-FDR/HLZ、相对 Legacy & ARCH1 配对差以及 D3 异步唤醒救活汇总。"""
    is_oof = len(dates) >= 2 and all(d >= OOF for d in dates) and len(dates) <= 308
    bonf_z_xshe = float(norm.ppf(1.0 - 0.025 / float(max(1, expected_post_xshe_trials))))
    bonf_z_xshg = float(norm.ppf(1.0 - 0.025 / float(max(1, expected_post_xshg_trials))))
    bonf_z_max = max(bonf_z_xshe, bonf_z_xshg)

    primary_keys: list[str] = []
    per_arm_stats: dict[str, dict[str, Any]] = {}
    raw_p_values: list[float] = []
    d3_wakeup_rescue: dict[str, dict[str, Any]] = {}

    for s_name in slices:
        legacy_key = f"{s_name}__{legacy_arm_name}"
        arch1_key = f"{s_name}__ARCH1_PURE_SPOT_BASE"
        arch4_key = f"{s_name}__ARCH4_DYNAMIC_FUTURES_ETF_HEDGE"
        legacy_arm = arms.get(legacy_key)
        arch1_arm = arms.get(arch1_key)
        arch4_arm = arms.get(arch4_key)

        for arch in primary_archetypes:
            k = f"{s_name}__{arch}"
            if k not in arms:
                continue
            arm = arms[k]
            pure_hac = _summarize_daily_series_hac(dates, arm["daily_pure_t0_net_bp"])
            four_hac = _summarize_daily_series_hac(dates, arm["daily_four_col_excess_net_bp"])
            acct_hac = _summarize_daily_series_hac(dates, arm["daily_total_pnl_bp"])

            vs_legacy = (
                _summarize_daily_pair(dates, legacy_arm["daily_pure_t0_net_bp"], arm["daily_pure_t0_net_bp"])
                if legacy_arm is not None
                else None
            )
            vs_arch1 = (
                _summarize_daily_pair(dates, arch1_arm["daily_pure_t0_net_bp"], arm["daily_pure_t0_net_bp"])
                if arch1_arm is not None and k != arch1_key
                else None
            )
            bonf_low = float(pure_hac["mean_bp"] - bonf_z_max * pure_hac["se_bp"])
            per_arm_stats[k] = {
                "slice_name": s_name,
                "archetype": arch,
                "pure_t0_hac": pure_hac,
                "four_col_excess_hac": four_hac,
                "account_total_hac": acct_hac,
                "delta_vs_legacy_pure_t0_hac": vs_legacy,
                "delta_vs_arch1_pure_t0_hac": vs_arch1,
                "bonferroni_xshe8_xshg3_z": bonf_z_max,
                "bonferroni_ci95_low_bp": bonf_low,
                "bonferroni_ci95_low_gt_zero": bool(bonf_low > 0.0),
            }
            primary_keys.append(k)
            raw_p_values.append(float(pure_hac["p_value_two_sided"]))

        if arch4_arm is not None and legacy_arm is not None:
            sm4 = arch4_arm["summary"]
            sml = legacy_arm["summary"]
            bs4 = arch4_arm["by_side"]
            bsl = legacy_arm["by_side"]
            d3_wakeup_rescue[s_name] = {
                "legacy_confirmed_wakeup_filled": int(sml["confirmed_wakeup_filled_entries"]),
                "arch4_confirmed_wakeup_filled": int(sm4["confirmed_wakeup_filled_entries"]),
                "wakeup_entries_delta": int(sm4["confirmed_wakeup_filled_entries"]) - int(sml["confirmed_wakeup_filled_entries"]),
                "legacy_unilateral_filled": int(sml["unilateral_signal_filled_entries"]),
                "arch4_unilateral_filled": int(sm4["unilateral_signal_filled_entries"]),
                "legacy_sell_first_f5_locked": int(bsl["sell_first"]["f5_locked_count"]),
                "arch4_sell_first_f5_locked": int(bs4["sell_first"]["f5_locked_count"]),
                "arch4_dynamic_hedge_trades": int(sm4["dynamic_hedge_trades_count"]),
                "arch4_dynamic_hedge_fees_rmb": float(sm4["dynamic_hedge_fees_rmb"]),
                "arch4_dynamic_hedge_slippage_rmb": float(sm4["dynamic_hedge_slippage_rmb"]),
                "arch4_dynamic_hedge_net_pnl_rmb": float(sm4["dynamic_hedge_net_pnl_rmb"]),
                "arch4_vs_legacy_pure_t0_delta_bp": float(sm4["pure_t0_net_bp"]) - float(sml["pure_t0_net_bp"]),
                "arch4_vs_legacy_four_col_excess_delta_bp": (
                    float(sm4["four_column_pnl_decomposition"]["four_column_excess_net_bp"])
                    - float(sml["four_column_pnl_decomposition"]["four_column_excess_net_bp"])
                ),
            }

    q_vals = benjamini_hochberg_fdr(raw_p_values)
    for k, q_v in zip(primary_keys, q_vals.tolist()):
        per_arm_stats[k]["bh_fdr_q_value"] = float(q_v)
        per_arm_stats[k]["bh_fdr_sig_0_05"] = bool(q_v <= 0.05)

    diag_horizons = [str(h) for h in horizons_evaluated if str(h) != str(primary_horizon)]
    return {
        "is_oof_verdict": bool(is_oof),
        "primary_selection_horizon": str(primary_horizon),
        "horizons_evaluated": [str(h) for h in horizons_evaluated],
        "diagnostic_only_horizons": diag_horizons,
        "multiple_testing_family_size": len(primary_keys),
        "expected_post_trial_counts": {
            "XSHE": int(expected_post_xshe_trials),
            "XSHG": int(expected_post_xshg_trials),
        },
        "bonferroni_two_sided_95_z_xshe": bonf_z_xshe,
        "bonferroni_two_sided_95_z_xshg": bonf_z_xshg,
        "per_arm_stats": per_arm_stats,
        "d3_wakeup_rescue_summary": d3_wakeup_rescue,
    }


_FORMAL_MAT_WORKER_CTX: dict[str, Any] = {}


def _init_formal_matrix_worker(ctx: dict[str, Any]) -> None:
    global _FORMAL_MAT_WORKER_CTX
    _FORMAL_MAT_WORKER_CTX = ctx


def _eval_formal_matrix_arm(
    ctx: Mapping[str, Any],
    task_idx: int,
    s_name: str,
    arm_name: str,
    cfg: CapitalStructureConfig,
) -> tuple[int, str, str, dict[str, Any], float, float, float, int]:
    dates_sorted = ctx["dates_sorted"]
    universe = ctx["universe"]
    s_weights = ctx["slice_weights"][s_name]
    slice_signals = ctx["signals_by_slice"][s_name]
    init_px = ctx["init_px"]
    init_fut_marks = ctx["init_fut_marks"]
    init_spot_idx = ctx["init_spot_idx"]
    book_model = ctx["book_model"]
    ext_slip_fn = ctx["legacy_taker_extra_slip_bp_by_code_or_fn"]
    is_legacy = arm_name == WAVE2_LEGACY_ARM_NAME
    is_floor = arm_name == DIAGNOSTIC_FLOOR_ARM_NAME
    is_struct_ref = arm_name in ("ARCH2_FIXED_20PCT_REF", "ARCH3_FIXED_30M_REF")

    eff_legacy_slip_fn: Callable[[CandidateSignal, float], float] | None = None
    if is_legacy:
        if ext_slip_fn is not None:
            eff_legacy_slip_fn = ext_slip_fn
        elif book_model is not None:
            def _default_legacy_slip(sig: CandidateSignal, ticket_rmb: float) -> float:
                native = "other" if sig.pool_slice == "NON_INDEX_LIQUID" else sig.pool_slice.lower()
                px = float(sig.ref_price if sig.ref_price is not None else 10.0)
                imp_100k = book_model.lookup_impact_bp(
                    market=sig.market, board=sig.board, native_pool=native,
                    clock_ns=sig.exit_at_ns, side=("sell" if sig.side == "buy" else "buy"),
                    order_rmb=100_000.0, ref_price=px, slice_name=sig.pool_slice,
                )
                imp_cur = book_model.lookup_impact_bp(
                    market=sig.market, board=sig.board, native_pool=native,
                    clock_ns=sig.exit_at_ns, side=("sell" if sig.side == "buy" else "buy"),
                    order_rmb=ticket_rmb, ref_price=px, slice_name=sig.pool_slice,
                )
                return max(0.0, imp_100k - imp_cur)
            eff_legacy_slip_fn = _default_legacy_slip

    tpl = build_portfolio_template(
        slice_name=s_name,
        cash_regime=arm_name,
        as_of_date=dates_sorted[0],
        weights=s_weights,
        prev_close_prices=init_px,
        constituent_meta=universe,
        futures_marks=init_fut_marks,
        exact_zero_cash_diagnostic=is_floor,
        capital_config=cfg,
    )
    ledger = tpl.make_ledger(ack_lag_ns=int(ctx["ack_lag_ns"]), send_lag_ns=int(ctx["send_lag_ns"]))
    res = ledger.run_signal_stream(
        trading_dates=dates_sorted,
        signals=slice_signals,
        daily_close_marks=ctx["daily_close_marks"],
        daily_limit_ups=ctx["daily_limit_ups"],
        daily_limit_downs=ctx["daily_limit_downs"],
        daily_futures_marks=ctx["daily_futures_marks"],
        daily_spot_index_marks=ctx["daily_spot_index_marks"],
        initial_spot_index_marks=init_spot_idx,
        intraday_futures_marks=ctx["intraday_futures_marks"],
        daily_futures_limit_states=ctx["daily_futures_limit_states"],
        target_ticket_rmb=(100_000.0 if is_legacy else ctx["target_ticket_rmb"]),
        min_notional_mode=("legacy_100k_parity" if is_legacy else str(ctx["min_notional_mode"])),
        strict_audit_each_day=True,
        u4_same_timestamp_beta_pair=is_legacy,
        legacy_taker_extra_slip_bp_by_code_or_fn=eff_legacy_slip_fn,
        enable_w4_rmb_replacement=(False if is_legacy else bool(ctx["enable_w4_rmb_replacement"])),
        w4_switch_hysteresis_rmb=float(ctx["w4_switch_hysteresis_rmb"]),
        enable_w4_waterfilling_q_star=(False if is_legacy else bool(ctx.get("enable_w4_waterfilling_q_star", False))),
        intraday_panel_quotes=(None if is_legacy else ctx.get("intraday_panel_quotes")),
        daily_corp_actions=ctx.get("daily_corp_actions"),
        monthly_pit_rebalance=(False if is_legacy else bool(ctx.get("monthly_pit_rebalance", False))),
        monthly_target_weights_by_date=(
            {
                d_k: w_map[s_name]
                for d_k, w_map in ctx["monthly_slice_weights_by_date"].items()
                if s_name in w_map
            }
            if (not is_legacy and ctx.get("monthly_slice_weights_by_date"))
            else None
        ),
    )
    sm = res["summary"]
    bs = sm["by_side"]
    cons_err = float(sm["max_conservation_err_rmb"])
    side_err = float(bs["d1_summary"]["side_reconciliation_err_rmb"])
    four_col_err = max(
        float(sm["four_column_reconciliation_err_rmb"]),
        float(sm["account_total_four_col_reconciliation_err_rmb"]),
    )
    arm_doc = {
        "slice_name": s_name,
        "archetype": arm_name,
        "capital_config": cfg.to_dict(),
        "is_legacy_parity_arm": is_legacy,
        "is_diagnostic_floor": is_floor,
        "is_non_selecting_structural_ref": is_struct_ref,
        "u4_same_timestamp_beta_pair": is_legacy,
        "n_constituents": len(tpl.settled_shares),
        "initial_spot_mv_rmb": tpl.actual_spot_mv_rmb,
        "initial_free_cash_rmb": tpl.free_cash_rmb,
        "initial_futures_im_rmb": tpl.futures_initial_margin_rmb,
        "initial_futures_var_rmb": tpl.futures_variation_cash_rmb,
        "futures_family": "+".join(p.instrument for p in tpl.futures_positions) or "NONE",
        "dynamic_hedge_family": (
            "+".join(inst for inst, _ in FUTURES_BENCHMARK_BY_SLICE[s_name])
            if cfg.allow_intraday_futures_hedge
            else "NONE"
        ),
        "four_column_pnl_decomposition": sm["four_column_pnl_decomposition"],
        "by_side": bs,
        "summary": sm,
        "daily_pure_t0_net_bp": [float(r["day_pure_t0_net_bp"]) for r in res["daily_records"]],
        "daily_futures_overlay_basis_bp": [float(r["day_futures_overlay_basis_bp"]) for r in res["daily_records"]],
        "daily_dynamic_hedge_net_bp": [float(r["day_dynamic_hedge_net_bp"]) for r in res["daily_records"]],
        "daily_margin_interest_bp": [float(r["day_margin_interest_bp"]) for r in res["daily_records"]],
        "daily_four_col_excess_net_bp": [float(r["day_four_col_excess_net_bp"]) for r in res["daily_records"]],
        "daily_t0_excess_bp": [float(r["day_t0_excess_bp"]) for r in res["daily_records"]],
        "daily_total_pnl_bp": [float(r["day_total_pnl_bp"]) for r in res["daily_records"]],
    }
    return task_idx, s_name, arm_name, arm_doc, cons_err, side_err, four_col_err, int(sm["event_count"])


def _run_formal_matrix_arm_task(
    task: tuple[int, str, str, CapitalStructureConfig],
) -> tuple[int, str, str, dict[str, Any], float, float, float, int]:
    task_idx, s_name, arm_name, cfg = task
    return _eval_formal_matrix_arm(_FORMAL_MAT_WORKER_CTX, task_idx, s_name, arm_name, cfg)


def run_formal_oof_evaluation_matrix(
    *,
    dates: Sequence[str],
    universe: Mapping[str, Mapping[str, Any]],
    slice_weights: Mapping[str, Mapping[str, float]],
    signals: Sequence[CandidateSignal],
    daily_close_marks: Mapping[str, Mapping[str, float]],
    daily_limit_ups: Mapping[str, Mapping[str, float]],
    daily_limit_downs: Mapping[str, Mapping[str, float]],
    daily_futures_marks: Mapping[str, Mapping[str, float]] | None = None,
    daily_spot_index_marks: Mapping[str, Mapping[str, float]] | None = None,
    intraday_futures_marks: Mapping[tuple[str, int], Mapping[str, float]] | None = None,
    daily_futures_limit_states: Mapping[str, Mapping[str, Mapping[str, bool]]] | None = None,
    warmup_curves_receipt: Mapping[str, Any] | None = None,
    locked_knees_by_slice: Mapping[str, Mapping[str, Any]] | None = None,
    slices: Sequence[str] = MANDATORY_PORTFOLIO_SLICES,
    include_100_0_diagnostic: bool = True,
    primary_horizon: str = PRIMARY_SELECTION_HORIZON,
    horizons_evaluated: Sequence[str] = ("5m", "15m", "30m", "60m"),
    ack_lag_ns: int = DEFAULT_ACK_LAG_NS,
    send_lag_ns: int = DEFAULT_SEND_LAG_NS,
    target_ticket_rmb: float | None = 30_000.0,
    min_notional_mode: str = "sliced_20k_30k",
    legacy_taker_extra_slip_bp_by_code_or_fn: Callable[[CandidateSignal, float], float] | None = None,
    book_model: BookSliceImpactModel | None = None,
    attach_degenerate_structural_refs: bool = False,
    enable_w4_rmb_replacement: bool = False,
    w4_switch_hysteresis_rmb: float = 50.0,
    enable_w4_waterfilling_q_star: bool = False,
    intraday_panel_quotes: Mapping[tuple[str, str], Mapping[str, np.ndarray]] | None = None,
    daily_corp_actions: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
    monthly_pit_rebalance: bool = False,
    monthly_slice_weights_by_date: Mapping[str, Mapping[str, Mapping[str, float]]] | None = None,
    dynamic_hedge_min_deadband_rmb: float = 0.0,
    expected_post_xshe_trials: int = 8,
    expected_post_xshg_trials: int = 3,
    max_workers: int = 1,
) -> dict[str, Any]:
    """执行正式 308 日预注册 7 切片 × (4 现实架构 + Wave 2 Legacy 100k Taker + 可选 100/0) 评估矩阵。"""
    if str(primary_horizon) != PRIMARY_SELECTION_HORIZON:
        raise ValueError(f"预注册主择优期限必须锁定为 {PRIMARY_SELECTION_HORIZON!r}，当前 {primary_horizon!r}")
    h_set = {str(h) for h in horizons_evaluated}
    if PRIMARY_SELECTION_HORIZON not in h_set or not (h_set & set(REQUIRED_DIAGNOSTIC_SHORT_HORIZONS)):
        raise ValueError(
            f"对齐 wave_spec_schema 规定：horizons_evaluated 必须同时包含 {PRIMARY_SELECTION_HORIZON!r} "
            f"及至少一个短期限 {REQUIRED_DIAGNOSTIC_SHORT_HORIZONS}"
        )

    dates_sorted = [validate_iso_date(str(d)) for d in dates]
    knees_src: Mapping[str, Mapping[str, Any]] = {}
    if locked_knees_by_slice is not None:
        knees_src = locked_knees_by_slice
    elif warmup_curves_receipt is not None and "locked_oof_knees_by_slice" in warmup_curves_receipt:
        knees_src = warmup_curves_receipt["locked_oof_knees_by_slice"]

    init_fut_marks = dict(FUTURES_FAMILY_DEFAULT_PX)
    if daily_futures_marks and dates_sorted[0] in daily_futures_marks:
        init_fut_marks.update(daily_futures_marks[dates_sorted[0]])
    init_spot_idx = dict(FUTURES_FAMILY_DEFAULT_PX)
    if daily_spot_index_marks and dates_sorted[0] in daily_spot_index_marks:
        init_spot_idx.update(daily_spot_index_marks[dates_sorted[0]])
    init_px = {str(c): float(info["init_px"]) for c, info in universe.items()}

    signals_by_slice: dict[str, list[CandidateSignal]] = {}
    tasks: list[tuple[int, str, str, CapitalStructureConfig]] = []
    arm_names_order: list[str] = []
    for s_name in slices:
        s_codes = set(slice_weights[s_name].keys())
        signals_by_slice[s_name] = [sig for sig in signals if sig.code in s_codes]
        configs = build_formal_oof_archetype_configs(
            s_name,
            locked_knee=knees_src.get(s_name),
            dynamic_hedge_min_deadband_rmb=dynamic_hedge_min_deadband_rmb,
            include_100_0_diagnostic=include_100_0_diagnostic,
            attach_degenerate_structural_refs=attach_degenerate_structural_refs,
        )
        for arm_name, cfg in configs.items():
            if arm_name not in arm_names_order:
                arm_names_order.append(arm_name)
            tasks.append((len(tasks), s_name, arm_name, cfg))

    shared_ctx: dict[str, Any] = {
        "dates_sorted": dates_sorted,
        "universe": universe,
        "slice_weights": {s_name: slice_weights[s_name] for s_name in slices},
        "signals_by_slice": signals_by_slice,
        "daily_close_marks": daily_close_marks,
        "daily_limit_ups": daily_limit_ups,
        "daily_limit_downs": daily_limit_downs,
        "daily_futures_marks": daily_futures_marks,
        "daily_spot_index_marks": daily_spot_index_marks,
        "intraday_futures_marks": intraday_futures_marks,
        "daily_futures_limit_states": daily_futures_limit_states,
        "init_fut_marks": init_fut_marks,
        "init_spot_idx": init_spot_idx,
        "init_px": init_px,
        "ack_lag_ns": int(ack_lag_ns),
        "send_lag_ns": int(send_lag_ns),
        "target_ticket_rmb": target_ticket_rmb,
        "min_notional_mode": str(min_notional_mode),
        "legacy_taker_extra_slip_bp_by_code_or_fn": legacy_taker_extra_slip_bp_by_code_or_fn,
        "book_model": book_model,
        "enable_w4_rmb_replacement": bool(enable_w4_rmb_replacement),
        "w4_switch_hysteresis_rmb": float(w4_switch_hysteresis_rmb),
        "enable_w4_waterfilling_q_star": bool(enable_w4_waterfilling_q_star),
        "intraday_panel_quotes": intraday_panel_quotes,
        "daily_corp_actions": daily_corp_actions,
        "monthly_pit_rebalance": bool(monthly_pit_rebalance),
        "monthly_slice_weights_by_date": monthly_slice_weights_by_date,
    }

    if int(max_workers) > 1 and len(tasks) > 1 and legacy_taker_extra_slip_bp_by_code_or_fn is None:
        from scripts._mp_safety import safe_mp_context

        eff_w = min(12, max(1, int(max_workers)), len(tasks))
        mp_ctx = safe_mp_context("forkserver")
        with ProcessPoolExecutor(
            max_workers=eff_w,
            mp_context=mp_ctx,
            initializer=_init_formal_matrix_worker,
            initargs=(shared_ctx,),
        ) as ex:
            results = list(ex.map(_run_formal_matrix_arm_task, tasks))
    else:
        results = [
            _eval_formal_matrix_arm(shared_ctx, task_idx, s_name, arm_name, cfg)
            for task_idx, s_name, arm_name, cfg in tasks
        ]

    results.sort(key=lambda r: r[0])
    arms: dict[str, dict[str, Any]] = {}
    max_cons_err = 0.0
    max_side_err = 0.0
    max_four_col_err = 0.0
    total_events = 0
    total_arms = 0
    for _idx, s_name, arm_name, arm_doc, cons_err, side_err, four_col_err, ev_cnt in results:
        arms[f"{s_name}__{arm_name}"] = arm_doc
        max_cons_err = max(max_cons_err, cons_err)
        max_side_err = max(max_side_err, side_err)
        max_four_col_err = max(max_four_col_err, four_col_err)
        total_events += ev_cnt
        total_arms += 1

    stats_summary = summarize_formal_oof_statistics(
        dates=dates_sorted,
        slices=slices,
        arms=arms,
        primary_archetypes=FORMAL_OOF_ARCHETYPES,
        legacy_arm_name=WAVE2_LEGACY_ARM_NAME,
        primary_horizon=primary_horizon,
        horizons_evaluated=horizons_evaluated,
        expected_post_xshe_trials=expected_post_xshe_trials,
        expected_post_xshg_trials=expected_post_xshg_trials,
    )
    oof_days_touched = sum(1 for d in dates_sorted if d >= OOF)
    payload: dict[str, Any] = {
        "schema": "t0fp.wave3.track_d_formal_oof_matrix.v1",
        "dates": dates_sorted,
        "n_days": len(dates_sorted),
        "oof_days_touched": oof_days_touched,
        "n_slices": len(slices),
        "arm_names": arm_names_order,
        "total_arms": total_arms,
        "primary_selection_horizon": PRIMARY_SELECTION_HORIZON,
        "horizons_evaluated": [str(h) for h in horizons_evaluated],
        "diagnostic_only_horizons": [str(h) for h in horizons_evaluated if str(h) != PRIMARY_SELECTION_HORIZON],
        "ack_lag_ns": int(ack_lag_ns),
        "send_lag_ns": int(send_lag_ns),
        "locked_knees_used": {s: dict(knees_src[s]) for s in slices if s in knees_src},
        "max_conservation_err_rmb": max_cons_err,
        "max_side_reconciliation_err_rmb": max_side_err,
        "max_four_col_reconciliation_err_rmb": max_four_col_err,
        "total_ledger_events": total_events,
        "arms": arms,
        "statistics": stats_summary,
    }
    assert_zero_security_codes(payload)
    return payload



def run_fair_portfolio_race(
    *,
    dates: Sequence[str],
    universe: Mapping[str, Mapping[str, Any]],
    slice_weights: Mapping[str, Mapping[str, float]],
    signals: Sequence[CandidateSignal],
    daily_close_marks: Mapping[str, Mapping[str, float]],
    daily_limit_ups: Mapping[str, Mapping[str, float]],
    daily_limit_downs: Mapping[str, Mapping[str, float]],
    daily_futures_marks: Mapping[str, Mapping[str, float]] | None = None,
    daily_spot_index_marks: Mapping[str, Mapping[str, float]] | None = None,
    slices: Sequence[str] = MANDATORY_PORTFOLIO_SLICES,
    include_100_0_diagnostic: bool = True,
    ack_lag_ns: int = DEFAULT_ACK_LAG_NS,
    send_lag_ns: int = DEFAULT_SEND_LAG_NS,
    target_ticket_rmb: float | None = 30_000.0,
    min_notional_mode: str = "auto",
) -> dict[str, Any]:
    """在同一条 v1.1 信号流上公平对比 7 大底仓切片 × 双标准化现金制度（+ PURE_SPOT_100_0 诊断对照）。"""
    dates_sorted = [validate_iso_date(str(d)) for d in dates]
    regimes = list(STANDARDIZED_CASH_REGIMES)
    if include_100_0_diagnostic:
        regimes.extend(DIAGNOSTIC_CASH_REGIMES)

    init_fut_marks = dict(FUTURES_FAMILY_DEFAULT_PX)
    if daily_futures_marks and dates_sorted[0] in daily_futures_marks:
        # 初期基准价设在首日之前相同量级以保证公平比较
        init_fut_marks.update(daily_futures_marks[dates_sorted[0]])
    init_spot_idx = dict(FUTURES_FAMILY_DEFAULT_PX)
    if daily_spot_index_marks and dates_sorted[0] in daily_spot_index_marks:
        init_spot_idx.update(daily_spot_index_marks[dates_sorted[0]])

    init_px = {str(c): float(info["init_px"]) for c, info in universe.items()}
    arms: dict[str, dict[str, Any]] = {}
    paired_vs_95_5: dict[str, dict[str, Any]] = {}
    pure_spot_100_0_diagnostics: dict[str, dict[str, Any]] = {}
    max_err_global = 0.0
    max_side_recon_err_global = 0.0
    max_four_col_err_global = 0.0
    total_events_global = 0
    total_arms = 0

    for s_name in slices:
        s_weights = slice_weights[s_name]
        s_codes = set(s_weights.keys())
        # 仅喂入本底仓切片真实持有的成分股信号（公平体现分散持仓与 T+1 约束差异）
        slice_signals = [sig for sig in signals if sig.code in s_codes]
        s_daily_excess: dict[str, list[float]] = {}
        s_daily_total: dict[str, list[float]] = {}

        for regime in regimes:
            arm_key = f"{s_name}__{regime}"
            tpl = build_portfolio_template(
                slice_name=s_name,
                cash_regime=regime,
                as_of_date=dates_sorted[0],
                weights=s_weights,
                prev_close_prices=init_px,
                constituent_meta=universe,
                futures_marks=init_fut_marks,
                exact_zero_cash_diagnostic=(regime == "PURE_SPOT_100_0"),
            )
            ledger = tpl.make_ledger(ack_lag_ns=ack_lag_ns, send_lag_ns=send_lag_ns)
            res = ledger.run_signal_stream(
                trading_dates=dates_sorted,
                signals=slice_signals,
                daily_close_marks=daily_close_marks,
                daily_limit_ups=daily_limit_ups,
                daily_limit_downs=daily_limit_downs,
                daily_futures_marks=daily_futures_marks,
                daily_spot_index_marks=daily_spot_index_marks,
                initial_spot_index_marks=init_spot_idx,
                target_ticket_rmb=target_ticket_rmb,
                min_notional_mode=min_notional_mode,
                strict_audit_each_day=True,
            )
            sm = res["summary"]
            bs = sm["by_side"]
            max_err_global = max(max_err_global, float(sm["max_conservation_err_rmb"]))
            max_side_recon_err_global = max(
                max_side_recon_err_global,
                float(bs["d1_summary"]["side_reconciliation_err_rmb"]),
            )
            max_four_col_err_global = max(
                max_four_col_err_global,
                float(sm["four_column_reconciliation_err_rmb"]),
                float(sm["account_total_four_col_reconciliation_err_rmb"]),
            )
            total_events_global += int(sm["event_count"])
            total_arms += 1
            s_daily_excess[regime] = [float(r["day_t0_excess_bp"]) for r in res["daily_records"]]
            s_daily_total[regime] = [float(r["day_total_pnl_bp"]) for r in res["daily_records"]]

            arms[arm_key] = {
                "slice_name": s_name,
                "cash_regime": regime,
                "sell_first_mode": sm["sell_first_mode"],
                "n_constituents": len(tpl.settled_shares),
                "avg_stock_notional_rmb": tpl.avg_stock_notional_rmb,
                "min_stock_shares": tpl.min_stock_shares,
                "max_stock_shares": tpl.max_stock_shares,
                "initial_spot_mv_rmb": tpl.actual_spot_mv_rmb,
                "initial_free_cash_rmb": tpl.free_cash_rmb,
                "initial_futures_im_rmb": tpl.futures_initial_margin_rmb,
                "initial_futures_var_rmb": tpl.futures_variation_cash_rmb,
                "futures_family": "+".join(p.instrument for p in tpl.futures_positions) or "NONE",
                "candidate_signals_in_slice": len(slice_signals),
                "four_column_pnl_decomposition": sm["four_column_pnl_decomposition"],
                "by_side": bs,
                "summary": sm,
                "daily_t0_excess_bp": s_daily_excess[regime],
                "daily_total_pnl_bp": s_daily_total[regime],
                "daily_pure_t0_net_bp": [float(r["day_pure_t0_net_bp"]) for r in res["daily_records"]],
                "daily_futures_overlay_basis_bp": [float(r["day_futures_overlay_basis_bp"]) for r in res["daily_records"]],
            }
            if regime == "PURE_SPOT_100_0":
                pure_spot_100_0_diagnostics[s_name] = {
                    "sell_first_mode": sm["sell_first_mode"],
                    "sell_first_filled_entries": int(bs["sell_first"]["filled_entries"]),
                    "sell_first_filled_exits": int(bs["sell_first"]["filled_exits"]),
                    "buy_first_filled_entries": int(bs["buy_first"]["filled_entries"]),
                    "relay_funded_buys_count": int(sm["relay_funded_buys_count"]),
                    "relay_cash_inflows_rmb": float(sm["relay_cash_inflows_rmb"]),
                    "forced_underweight_events": int(sm["forced_underweight_events"]),
                    "underweight_gt_1_lot_events": int(sm["underweight_gt_1_lot_events"]),
                    "peak_underweight_notional_rmb": float(sm["peak_underweight_notional_rmb"]),
                    "eod_underweight_notional_rmb": float(sm["eod_underweight_notional_rmb"]),
                    "underweight_mtm_pnl_rmb": float(sm["underweight_mtm_pnl_rmb"]),
                    "underweight_recovery_cash_rmb": float(sm["underweight_recovery_cash_rmb"]),
                    "total_t0_excess_pnl_rmb": float(sm["total_t0_excess_pnl_rmb"]),
                    "max_conservation_err_rmb": float(sm["max_conservation_err_rmb"]),
                }

        paired_vs_95_5[s_name] = {
            "futures_80_20_minus_spot_95_5_t0_excess_bp": _summarize_daily_pair(
                dates_sorted,
                s_daily_excess["PURE_SPOT_95_5"],
                s_daily_excess["FUTURES_CASH_CUSHION_80_20"],
            ),
            "futures_80_20_minus_spot_95_5_total_bp": _summarize_daily_pair(
                dates_sorted,
                s_daily_total["PURE_SPOT_95_5"],
                s_daily_total["FUTURES_CASH_CUSHION_80_20"],
            ),
        }

    oof_days_touched = sum(1 for d in dates_sorted if d >= OOF)
    payload: dict[str, Any] = {
        "schema": "t0fp.wave3.track_d_fair_portfolio_race.v3",
        "dates": dates_sorted,
        "n_days": len(dates_sorted),
        "oof_days_touched": oof_days_touched,
        "n_slices": len(slices),
        "regimes": regimes,
        "total_arms": total_arms,
        "ack_lag_ns": int(ack_lag_ns),
        "send_lag_ns": int(send_lag_ns),
        "target_ticket_rmb": target_ticket_rmb,
        "min_notional_mode": min_notional_mode,
        "max_conservation_err_rmb": max_err_global,
        "max_side_reconciliation_err_rmb": max_side_recon_err_global,
        "max_four_col_reconciliation_err_rmb": max_four_col_err_global,
        "total_ledger_events": total_events_global,
        "arms": arms,
        "pure_spot_100_0_diagnostics": pure_spot_100_0_diagnostics,
        "paired_regime_comparisons": paired_vs_95_5,
    }
    assert_zero_security_codes(payload)
    return payload


def build_t0_capacity_concentrated_weights(
    *,
    as_of_date: str,
    dates_all: Sequence[str],
    candidate_codes: Sequence[str],
    combined_vol_bp: Mapping[str, Mapping[str, float]],
    combined_depth_rmb: Mapping[str, Mapping[str, float]],
    combined_turnover_3m: Mapping[str, Mapping[str, float]] | None = None,
    top_k: int = 350,
    lookback_days: int = 20,
    max_weight_per_stock: float = 0.015,
) -> tuple[dict[str, float], dict[str, Any]]:
    """严格因果（仅使用 < as_of_date 历史窗）构造高 T0 容量精选实物底仓权重。

    在候选宽基成分内，按 `事前 20 日波动率(bp) * sqrt(事前十档深度/成交额代理)` 优选 Top `top_k` 只股票，
    用于与 1,800 只市值加权薄底仓做跟踪误差约束下的单变量底仓对照。
    """
    as_of = validate_iso_date(str(as_of_date)[:10])
    hist_dates = [d for d in sorted(str(x)[:10] for x in dates_all) if d < as_of][-int(max(1, lookback_days)) :]
    if not hist_dates:
        return {}, {"as_of_date": as_of, "hist_days": 0, "selected_count": 0, "top_k": int(top_k)}

    scored: list[tuple[float, str]] = []
    for raw_c in sorted({str(c).strip() for c in candidate_codes}):
        vols: list[float] = []
        deps: list[float] = []
        for hd in hist_dates:
            vv = (combined_vol_bp.get(hd) or {}).get(raw_c)
            if vv is not None and math.isfinite(float(vv)) and float(vv) > 0.0:
                vols.append(float(vv))
            dv = (combined_depth_rmb.get(hd) or {}).get(raw_c)
            if dv is not None and math.isfinite(float(dv)) and float(dv) > 0.0:
                deps.append(float(dv))
            elif combined_turnover_3m is not None:
                tv = (combined_turnover_3m.get(hd) or {}).get(raw_c)
                if tv is not None and math.isfinite(float(tv)) and float(tv) > 0.0:
                    deps.append(0.5 * float(tv))
        if not vols or not deps:
            continue
        med_vol = float(np.median(vols))
        med_dep = float(np.median(deps))
        cap_score = med_vol * math.sqrt(max(0.0, med_dep))
        if math.isfinite(cap_score) and cap_score > 0.0:
            scored.append((cap_score, raw_c))

    scored.sort(key=lambda kv: (-kv[0], kv[1]))
    picked = scored[: max(1, int(top_k))]
    if not picked:
        return {}, {"as_of_date": as_of, "hist_days": len(hist_dates), "selected_count": 0, "top_k": int(top_k)}

    # 按评分平方根温和加权并施加单票上限，再归一化至 1.0
    raw_w = {c: math.sqrt(max(sc, 1e-12)) for sc, c in picked}
    w_sum = sum(raw_w.values())
    weights = {c: v / w_sum for c, v in raw_w.items()}
    cap = float(max_weight_per_stock)
    if cap > 0.0 and cap * len(weights) >= 1.0:
        for _ in range(len(weights)):
            over = {c: w for c, w in weights.items() if w > cap + 1e-12}
            if not over:
                break
            excess = sum(w - cap for w in over.values())
            under = [c for c in weights if c not in over]
            under_sum = sum(weights[c] for c in under)
            if not under or under_sum <= 0.0:
                break
            for c in over:
                weights[c] = cap
            for c in under:
                weights[c] += excess * (weights[c] / under_sum)
    final_sum = sum(weights.values())
    weights = {c: v / final_sum for c, v in weights.items()}
    return weights, {
        "as_of_date": as_of,
        "hist_days": len(hist_dates),
        "candidates_scored": len(scored),
        "selected_count": len(weights),
        "top_k": int(top_k),
        "max_weight": max(weights.values()),
    }
