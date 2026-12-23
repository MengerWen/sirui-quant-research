"""7 大底仓切片 × 双标准化现金制度同台赛马模板与信号流加载器 (Wave 3 Track D)。

严格落实 wave3_four_track_contracts.json (v1.1) 与 Opus 5.5 写码前净室盲审补丁 P5/P6：
1. 7 大强制底仓切片（同台对比，零预筛排除）：
   CSI300 / CSI500 / CSI1000 / CSI2000 / CSI1800 / NON_INDEX_LIQUID / CUSTOM_VOL_DEPTH_TOP_BASKET
2. 双标准化公平现金制度（+ PURE_SPOT_100_0 极端诊断对照）：
   - PURE_SPOT_95_5: 95% 现货底仓 + 5% 自由现金缓冲 (5,000,000 RMB)
   - FUTURES_CASH_CUSHION_80_20: 80% 现货 (80,000,000 RMB) + 20% 匹配宽基多头期指
     (IF/IC/IM/IC+IM 族名, 20,000,000 RMB 名义本金, margin_rate=0.15 -> 300万初始保证金
      + 200万逐日盯市压力缓冲 + 1,500万自由接力现金)
   - PURE_SPOT_100_0: 100% 现货 + 0 现金诊断对照
3. 废除硬编码 20,000 股可卖上限：一律由 <= T-1 权重与收盘价换算各股真实 A 股整数手 t0_settled_shares。
4. book.json 20 组精确映射 + sub-50k (20k/30k) 单调插值与 0.5*tick/ref_price*1e4 地板。
5. CUSTOM_VOL_DEPTH_TOP_BASKET 严格 <= T-1 因果滚动选篮器。
6. 轨 C v1.1 26 列 Parquet 信号流加载器一律经 DevSealedCatalog.read_parquet 读取（AST 零裸读）。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pyarrow as pa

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
    infer_board,
    paired_daily_hac,
)
from research.t0_eval_fixture.gates import OOF
from research.t0_relay_ledger.dynamic_t1_ledger import (
    CandidateSignal,
    DEFAULT_ACK_LAG_NS,
    DEFAULT_BUY_FEE_RATE,
    DEFAULT_SELL_FEE_RATE,
    DEFAULT_SEND_LAG_NS,
    DynamicT1RelayLedger,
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
# 常量：7 大底仓切片、双现金制度与期指映射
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

FUTURES_DEFAULT_MARGIN_RATE = 0.15
FUTURES_NOTIONAL_80_20_RMB = 20_000_000.0
FUTURES_IM_80_20_RMB = 3_000_000.0
FUTURES_VAR_BUFFER_80_20_RMB = 2_000_000.0
FUTURES_FREE_CASH_80_20_RMB = 15_000_000.0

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
# 组合模板构建器（7 底仓 × 双现金制度 + PURE_SPOT_100_0 诊断）
# =============================================================================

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

    def make_ledger(
        self,
        *,
        ack_lag_ns: int = DEFAULT_ACK_LAG_NS,
        send_lag_ns: int = DEFAULT_SEND_LAG_NS,
        buy_fee_rate: float = DEFAULT_BUY_FEE_RATE,
        sell_fee_rate: float = DEFAULT_SELL_FEE_RATE,
        record_history: bool = False,
        sell_first_mode: str | None = None,
    ) -> DynamicT1RelayLedger:
        eff_mode = self.sell_first_mode if sell_first_mode is None else str(sell_first_mode)
        boards = {c: str(m.get("board", infer_board(c))) for c, m in self.constituent_meta.items()}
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
) -> PortfolioTemplate:
    """按 <= T-1 权重与收盘价换算各股真实整数手 t0_settled_shares，精确配齐 1 亿元九项守恒初态。"""
    if slice_name not in MANDATORY_PORTFOLIO_SLICES:
        raise ValueError(f"未知底仓切片: {slice_name!r}")
    all_regimes = STANDARDIZED_CASH_REGIMES + DIAGNOSTIC_CASH_REGIMES
    if cash_regime not in all_regimes:
        raise ValueError(f"未知现金制度: {cash_regime!r} (合法: {all_regimes})")
    if sell_first_mode is None:
        eff_sell_mode = (
            SELL_FIRST_MODE_LOCKED_NO_RELAY
            if cash_regime == "PURE_SPOT_100_0"
            else SELL_FIRST_MODE_STRICT
        )
    else:
        eff_sell_mode = str(sell_first_mode)
        if eff_sell_mode not in VALID_SELL_FIRST_MODES:
            raise ValueError(f"未知 sell_first_mode: {eff_sell_mode!r} (合法: {VALID_SELL_FIRST_MODES})")
    validate_iso_date(str(as_of_date))

    scale_eq = float(initial_equity_rmb) / INITIAL_EQUITY_RMB
    if cash_regime == "PURE_SPOT_95_5":
        target_spot = 0.95 * float(initial_equity_rmb)
        fut_notional = 0.0
        fut_im = 0.0
        fut_var = 0.0
    elif cash_regime == "PURE_SPOT_100_0":
        target_spot = 1.00 * float(initial_equity_rmb)
        fut_notional = 0.0
        fut_im = 0.0
        fut_var = 0.0
    else:  # FUTURES_CASH_CUSHION_80_20
        target_spot = 0.80 * float(initial_equity_rmb)
        fut_notional = FUTURES_NOTIONAL_80_20_RMB * scale_eq
        fut_im = fut_notional * float(futures_margin_rate)
        fut_var = FUTURES_VAR_BUFFER_80_20_RMB * scale_eq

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

    if exact_zero_cash_diagnostic and cash_regime == "PURE_SPOT_100_0":
        free_cash = 0.0
        eff_initial_eq = spot_mv
    else:
        eff_initial_eq = float(initial_equity_rmb)
        free_cash = max(0.0, eff_initial_eq - spot_mv - fut_im - fut_var)

    fut_positions: list[FuturesOverlayPosition] = []
    if fut_notional > 0.0:
        f_marks = dict(FUTURES_FAMILY_DEFAULT_PX)
        if futures_marks:
            for k, v in futures_marks.items():
                f_marks[str(k)] = float(v)
        for inst, frac in FUTURES_BENCHMARK_BY_SLICE[slice_name]:
            px = f_marks[inst]
            units = (fut_notional * frac) / px
            fut_positions.append(
                FuturesOverlayPosition(
                    instrument=inst,
                    units=units,
                    mark_px=px,
                    margin_rate=float(futures_margin_rate),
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

    # 生成每日收盘价、涨跌停价、期指走势（含压力日 -9.5% 急跌）
    daily_close_marks: dict[str, dict[str, float]] = {}
    daily_limit_ups: dict[str, dict[str, float]] = {}
    daily_limit_downs: dict[str, dict[str, float]] = {}
    daily_futures_marks: dict[str, dict[str, float]] = {}

    cur_px = {c: x["init_px"] for c, x in universe.items()}
    cur_fut = dict(FUTURES_FAMILY_DEFAULT_PX)
    stress_day_idx = min(len(dates) - 2, max(1, len(dates) // 2)) if include_stress_day else -1

    for d_i, d_str in enumerate(dates):
        mkt_ret = -0.095 if d_i == stress_day_idx else float(rng.normal(0.0005, 0.011))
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
        for inst in ("IF", "IC", "IM"):
            cur_fut[inst] = round(cur_fut[inst] * (1.0 + mkt_ret), 2)
            daily_futures_marks[d_str][inst] = cur_fut[inst]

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
                        regime_source="grid18" if m_i % 2 == 0 else "confirmed_wakeup",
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

    init_px = {str(c): float(info["init_px"]) for c, info in universe.items()}
    arms: dict[str, dict[str, Any]] = {}
    paired_vs_95_5: dict[str, dict[str, Any]] = {}
    pure_spot_100_0_diagnostics: dict[str, dict[str, Any]] = {}
    max_err_global = 0.0
    max_side_recon_err_global = 0.0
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
                "by_side": bs,
                "summary": sm,
                "daily_t0_excess_bp": s_daily_excess[regime],
                "daily_total_pnl_bp": s_daily_total[regime],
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
        "schema": "t0fp.wave3.track_d_fair_portfolio_race.v2",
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
        "total_ledger_events": total_events_global,
        "arms": arms,
        "pure_spot_100_0_diagnostics": pure_spot_100_0_diagnostics,
        "paired_regime_comparisons": paired_vs_95_5,
    }
    assert_zero_security_codes(payload)
    return payload
