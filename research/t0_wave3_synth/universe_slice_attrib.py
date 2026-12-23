"""波次 3 轨 C：联合条件成本接口（P1）、分档拆单与整手拒单监控（P6）、7 大底仓切片与 v1.1 26 列事件流导出器。

核心不变量：
1. P1 联合条件成本接口 CostModelInterface：必须传入 t_place 前可得的 cond_state
   {pred_drift_bp, queue_ahead_ratio, ofi_60s, spread_ticks} 并直接消费联合输出
   total_roundtrip_cost_bp / total_roundtrip_cost_ucb_bp / recommended_exit_mode；
   严禁下游用无条件 exit_maker_fill_prob 与扫单成本自行拼装；
2. 兼容 v2 固定吃单基线 LegacyV2FlatTakerCostModel：精确解析 Stage0 book.json 20 组
   （{XSHE.chinext, XSHE.main, XSHG.main, XSHG.star} x {csi300, csi500, csi1000, csi2000, other}）
   与 q_yuan=[50k..1000k]，对 20k/30k 单调插值并叠加 1-tick 最小半价差地板；
3. P6 分档拆单器 size_sliced_t0_order(...) 与按 pool_slice x 5 股价桶的 lot_reject_rate 遥测；
4. 7 大强制底仓切片（CSI300/CSI500/CSI1000/CSI2000/CSI1800/NON_INDEX_LIQUID/CUSTOM_VOL_DEPTH_TOP_BASKET），
   严禁在训练或信号生成前预过滤 CSI2000 / NON_INDEX_LIQUID，自定义篮子严格 <= T-1 滚动选出；
5. 契约 v1.1 精确 26 列 standardized_signal_stream Arrow/Parquet 导出、校验与 DevSealedCatalog 回读。
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    validate_iso_date,
)
from research.t0_eval_fixture.eval_kernel import (
    BOARDS,
    CHINEXT_LIMIT_MAX_SHARES,
    MAIN_LIMIT_MAX_SHARES,
    MAIN_LOT_SHARES,
    STAR_LIMIT_MAX_SHARES,
    STAR_MIN_SHARES,
    CausalLeakageError,
)
from research.t0_eval_fixture.execution import FEE_BP

MANDATORY_UNIVERSE_SLICES: tuple[str, ...] = (
    "CSI300",
    "CSI500",
    "CSI1000",
    "CSI2000",
    "CSI1800",
    "NON_INDEX_LIQUID",
    "CUSTOM_VOL_DEPTH_TOP_BASKET",
)
CUSTOM_BASKET_SLICE = "CUSTOM_VOL_DEPTH_TOP_BASKET"
NATIVE_POOL_SLICES: tuple[str, ...] = (
    "CSI300",
    "CSI500",
    "CSI1000",
    "CSI2000",
    "NON_INDEX_LIQUID",
)
POOL_SLICE_TO_BOOK_TOKEN: dict[str, str] = {
    "CSI300": "csi300",
    "CSI500": "csi500",
    "CSI1000": "csi1000",
    "CSI2000": "csi2000",
    "NON_INDEX_LIQUID": "other",
}
BOARD_TO_BOOK_PREFIX: dict[tuple[str, str], str] = {
    ("XSHE", "300"): "XSHE.chinext",
    ("XSHE", "00"): "XSHE.main",
    ("XSHG", "60"): "XSHG.main",
    ("XSHG", "688"): "XSHG.star",
}
BOOK_JSON_GROUPS_EXPECTED = 20

REQUIRED_COND_STATE_KEYS: tuple[str, ...] = (
    "pred_drift_bp",
    "queue_ahead_ratio",
    "ofi_60s",
    "spread_ticks",
)

MIN_NOTIONAL_BY_MODE: dict[str, float] = {
    "sliced_20k_30k": 10_000.0,
    "legacy_100k_parity": 20_000.0,
}

PRICE_BUCKET_LABELS: tuple[str, ...] = ("<=10", "10-30", "30-50", "50-100", ">100")

# 与 wave3_four_track_contracts.json v1.1 standardized_signal_stream 逐列精确对齐（26 列）
SIGNAL_STREAM_V11_COLUMNS: tuple[str, ...] = (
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

SIGNAL_STREAM_V11_SCHEMA = pa.schema([
    pa.field("date", pa.string(), nullable=False),
    pa.field("decision_at_ns", pa.int64(), nullable=False),
    pa.field("info_available_at_ns", pa.int64(), nullable=False),
    pa.field("exit_at_ns", pa.int64(), nullable=False),
    pa.field("horizon_tag", pa.string(), nullable=False),
    pa.field("code", pa.string(), nullable=False),
    pa.field("market", pa.string(), nullable=False),
    pa.field("board", pa.string(), nullable=False),
    pa.field("pool_slice", pa.string(), nullable=False),
    pa.field("regime_source", pa.string(), nullable=False),
    pa.field("side", pa.string(), nullable=False),
    pa.field("resid_edge_bp", pa.float64(), nullable=False),
    pa.field("resid_edge_lcb_bp", pa.float64(), nullable=False),
    pa.field("beta_h", pa.float64(), nullable=False),
    pa.field("beta_20d_mkt", pa.float64(), nullable=False),
    pa.field("mkt_drift_bp", pa.float64(), nullable=False),
    pa.field("mkt_drift_lcb_bp", pa.float64(), nullable=False),
    pa.field("mkt_drift_ucb_bp", pa.float64(), nullable=False),
    pa.field("gross_edge_lcb_bp", pa.float64(), nullable=False),
    pa.field("exec_mode", pa.string(), nullable=False),
    pa.field("cost_est_bp", pa.float64(), nullable=False),
    pa.field("cost_ucb_bp", pa.float64(), nullable=False),
    pa.field("net_edge_lcb_bp", pa.float64(), nullable=False),
    pa.field("prior_20d_3m_turnover_med_rmb", pa.float64(), nullable=False),
    pa.field("pre_opp_l2_depth_rmb", pa.float64(), nullable=False),
    pa.field("suggested_order_rmb", pa.float64(), nullable=False),
])
assert tuple(SIGNAL_STREAM_V11_SCHEMA.names) == SIGNAL_STREAM_V11_COLUMNS
assert len(SIGNAL_STREAM_V11_COLUMNS) == 26


# =============================================================================
# 一、7 切片到 Stage0 book.json 20 组的精确映射
# =============================================================================

def map_slice_to_book_json_group(market: str, board: str, native_pool_slice: str) -> str:
    """将 (market, board, native_pool_slice) 映射至 book.json 20 个原生组键之一。"""
    mkt = str(market).strip().upper()
    brd = str(board).strip()
    pool = str(native_pool_slice).strip().upper()
    prefix = BOARD_TO_BOOK_PREFIX.get((mkt, brd))
    if prefix is None:
        raise ValueError(f"无法识别的 (market, board) 组合: ({mkt!r}, {brd!r})")
    token = POOL_SLICE_TO_BOOK_TOKEN.get(pool)
    if token is None:
        raise ValueError(
            f"book.json 映射要求使用成分股原生 pool_slice（{NATIVE_POOL_SLICES}），实得 {native_pool_slice!r}"
        )
    return f"{prefix}.{token}"


# =============================================================================
# 二、P1 联合条件成本接口 CostModelInterface 与适配器
# =============================================================================

class CostModelInterface(Protocol):
    """契约 v1.1 轨 B AsymmetricExecCostModel 标准估算协议。"""

    def estimate(
        self,
        *,
        market: str,
        board: str,
        pool_slice: str,
        slot_idx: int,
        side: str,
        order_rmb: float,
        pre_mid: float,
        spread_bp: float,
        l2_depth_rmb: float,
        horizon: str,
        cond_state: Mapping[str, float],
    ) -> Mapping[str, Any]:
        ...


def _validate_cond_state(
    cond_state: Mapping[str, float],
    *,
    cond_state_avail_ns: int | None = None,
    decision_at_ns: int | None = None,
) -> dict[str, float]:
    if not isinstance(cond_state, Mapping):
        raise ValueError("cond_state 必须为映射对象")
    missing = [k for k in REQUIRED_COND_STATE_KEYS if k not in cond_state]
    if missing:
        raise ValueError(f"cond_state 缺少必要因果条件键: {missing}")
    out: dict[str, float] = {}
    for k in REQUIRED_COND_STATE_KEYS:
        v = float(cond_state[k])
        if not math.isfinite(v):
            raise ValueError(f"cond_state[{k!r}] 必须为有限值，实得 {v!r}")
        out[k] = v
    if cond_state_avail_ns is not None and decision_at_ns is not None:
        if int(cond_state_avail_ns) > int(decision_at_ns):
            raise CausalLeakageError(
                f"cond_state_avail_ns ({int(cond_state_avail_ns)}) > decision_at_ns ({int(decision_at_ns)})"
            )
    return out


def evaluate_conditional_cost(
    cost_model: CostModelInterface,
    *,
    market: str,
    board: str,
    pool_slice: str,
    slot_idx: int,
    side: str,
    order_rmb: float,
    pre_mid: float,
    spread_bp: float,
    l2_depth_rmb: float,
    horizon: str,
    cond_state: Mapping[str, float],
    cond_state_avail_ns: int | None = None,
    decision_at_ns: int | None = None,
) -> dict[str, Any]:
    """直接消费轨 B 联合条件成本输出，硬禁止使用无条件 p_bar 与 k_sweep 拼装。"""
    checked_state = _validate_cond_state(
        cond_state,
        cond_state_avail_ns=cond_state_avail_ns,
        decision_at_ns=decision_at_ns,
    )
    resp = cost_model.estimate(
        market=market,
        board=board,
        pool_slice=pool_slice,
        slot_idx=int(slot_idx),
        side=side,
        order_rmb=float(order_rmb),
        pre_mid=float(pre_mid),
        spread_bp=float(spread_bp),
        l2_depth_rmb=float(l2_depth_rmb),
        horizon=str(horizon),
        cond_state=checked_state,
    )
    for req_key in ("total_roundtrip_cost_bp", "total_roundtrip_cost_ucb_bp", "recommended_exit_mode"):
        if req_key not in resp:
            raise KeyError(f"CostModelInterface.estimate 返回缺少必须字段 {req_key!r}")
    c_est = float(resp["total_roundtrip_cost_bp"])
    c_ucb = float(resp["total_roundtrip_cost_ucb_bp"])
    if not (math.isfinite(c_est) and math.isfinite(c_ucb)):
        raise ValueError("CostModelInterface 返回的联合往返成本含非有限值")
    if c_est < -1e-9:
        raise ValueError(f"total_roundtrip_cost_bp 不能为负: {c_est}")
    if c_ucb + 1e-9 < c_est:
        raise ValueError(
            f"联合条件成本上界违约: total_roundtrip_cost_ucb_bp={c_ucb} < total_roundtrip_cost_bp={c_est}"
        )
    c_est = max(0.0, c_est)
    c_ucb = max(c_est, c_ucb)
    return {
        "cost_est_bp": c_est,
        "cost_ucb_bp": c_ucb,
        "exec_mode": str(resp["recommended_exit_mode"]),
        "lot_rejected": bool(resp.get("lot_rejected", False)),
        "nofill_adverse_drift_bp": float(resp.get("nofill_adverse_drift_bp", 0.0)),
    }


class TrackBConditionalCostAdapter:
    """包装任意轨 B AsymmetricExecCostModel，透传 cond_state 并校验联合输出不变量。"""

    def __init__(self, track_b_model: CostModelInterface) -> None:
        self._model = track_b_model

    def estimate(
        self,
        *,
        market: str,
        board: str,
        pool_slice: str,
        slot_idx: int,
        side: str,
        order_rmb: float,
        pre_mid: float,
        spread_bp: float,
        l2_depth_rmb: float,
        horizon: str,
        cond_state: Mapping[str, float],
    ) -> Mapping[str, Any]:
        checked = _validate_cond_state(cond_state)
        return self._model.estimate(
            market=market,
            board=board,
            pool_slice=pool_slice,
            slot_idx=slot_idx,
            side=side,
            order_rmb=order_rmb,
            pre_mid=pre_mid,
            spread_bp=spread_bp,
            l2_depth_rmb=l2_depth_rmb,
            horizon=horizon,
            cond_state=checked,
        )


class LegacyV2FlatTakerCostModel:
    """兼容波次 2 固定吃单基线：直接读取冻结 book.json 20 组并支持 20k/30k 单调插值 + 1-tick 地板。"""

    def __init__(
        self,
        book_doc: Mapping[str, Any],
        *,
        fee_bp: float = FEE_BP,
        ucb_buffer_bp: float = 1.5,
        tick_size_rmb: float = 0.01,
    ) -> None:
        self.fee_bp = float(fee_bp)
        self.ucb_buffer_bp = float(ucb_buffer_bp)
        self.tick_size_rmb = float(tick_size_rmb)
        self.q_yuan = np.asarray(
            book_doc.get("q_yuan", [50_000, 100_000, 200_000, 500_000, 1_000_000]),
            dtype=np.float64,
        )
        self.scale = float(book_doc.get("scale", 1_000_000.0))
        cutoffs = list(book_doc["cutoffs"])
        self.n_bins = len(cutoffs)
        self.slot_to_bin = self._map_default_slots(cutoffs)
        self._half_spread: dict[str, np.ndarray] = {}
        self._impact: dict[tuple[str, str], np.ndarray] = {}  # (group, side) -> shape (n_bins, n_q)

        groups = book_doc.get("groups", {})
        if not groups:
            raise ValueError("book.json 缺少 groups 数据")
        for g_key, entry in groups.items():
            cols = list(entry["columns"])
            vals = np.asarray(entry["values"], dtype=np.float64)
            cmap = {c: i for i, c in enumerate(cols)}
            if "book.half_spread" in cmap and "book.valid" in cmap:
                bv = vals[:, cmap["book.valid"]]
                hs = np.divide(
                    vals[:, cmap["book.half_spread"]],
                    bv * self.scale,
                    out=np.full(self.n_bins, np.nan),
                    where=bv > 0,
                )
            else:
                hs = vals[:, cmap["book.half_spread_bp"]]
            self._half_spread[g_key] = self._ffill_bfill(hs, default=5.0)
            for side in ("buy", "sell"):
                mat = np.full((self.n_bins, len(self.q_yuan)), np.nan, dtype=np.float64)
                for q_i, q_val in enumerate(self.q_yuan.tolist()):
                    if f"{side}.cost.{q_i}" in cmap and f"{side}.count.{q_i}" in cmap:
                        cnt = vals[:, cmap[f"{side}.count.{q_i}"]]
                        mat[:, q_i] = np.divide(
                            vals[:, cmap[f"{side}.cost.{q_i}"]],
                            cnt * self.scale,
                            out=np.full(self.n_bins, np.nan),
                            where=cnt > 0,
                        )
                    elif f"{side}.impact_bp.{int(q_val)}" in cmap:
                        mat[:, q_i] = vals[:, cmap[f"{side}.impact_bp.{int(q_val)}"]]
                # 保证沿票面档位非递减并回填缺值
                for b_i in range(self.n_bins):
                    row = mat[b_i]
                    hs_b = float(self._half_spread[g_key][b_i])
                    fin = np.flatnonzero(np.isfinite(row))
                    if len(fin) == 0:
                        mat[b_i] = hs_b
                    else:
                        filled = np.interp(np.arange(len(row)), fin, row[fin])
                        mat[b_i] = np.maximum.accumulate(np.maximum(hs_b, filled))
                self._impact[(g_key, side)] = mat

    @classmethod
    def from_book_json_path(cls, book_json_path: str | Path, **kwargs: Any) -> LegacyV2FlatTakerCostModel:
        doc = json.loads(Path(book_json_path).read_text(encoding="utf-8"))
        return cls(doc, **kwargs)

    @property
    def group_count(self) -> int:
        return len(self._half_spread)

    @staticmethod
    def _ffill_bfill(arr: np.ndarray, *, default: float) -> np.ndarray:
        fin = np.flatnonzero(np.isfinite(arr))
        if len(fin) == 0:
            return np.full(len(arr), float(default), dtype=np.float64)
        return np.maximum(0.0, np.interp(np.arange(len(arr)), fin, arr[fin]))

    @staticmethod
    def _map_default_slots(cutoffs: Sequence[str]) -> list[int]:
        from research.t0_track_b.panel_v2_schema import DECISION_CUTOFFS_HHMM_V2

        out: list[int] = []
        for hhmm in DECISION_CUTOFFS_HHMM_V2:
            if hhmm in cutoffs:
                out.append(list(cutoffs).index(hhmm))
            else:
                out.append(min(len(cutoffs) - 1, max(0, int(np.searchsorted(cutoffs, hhmm)))))
        return out

    def interpolate_one_way_impact_bp(
        self,
        *,
        group_key: str,
        side: str,
        bin_idx: int,
        order_rmb: float,
        pre_mid: float,
        spread_bp: float,
    ) -> float:
        """在 (0 -> half_spread_bp) 与 (q_yuan -> impact_q_bp) 上做单调线性插值并守住 1-tick 地板。"""
        tick_floor_hs = 0.5 * self.tick_size_rmb / max(float(pre_mid), 0.1) * 1e4
        obs_hs = max(0.5 * max(float(spread_bp), 0.0), float(self._half_spread[group_key][bin_idx]), tick_floor_hs)
        q_ext = np.concatenate(([0.0], self.q_yuan))
        imp_row = self._impact[(group_key, side)][bin_idx]
        imp_ext = np.concatenate(([obs_hs], np.maximum(obs_hs, imp_row)))
        imp_ext = np.maximum.accumulate(imp_ext)
        q_clamped = max(0.0, float(order_rmb))
        return float(np.interp(q_clamped, q_ext, imp_ext))

    def estimate(
        self,
        *,
        market: str,
        board: str,
        pool_slice: str,
        slot_idx: int,
        side: str,
        order_rmb: float,
        pre_mid: float,
        spread_bp: float,
        l2_depth_rmb: float,
        horizon: str,
        cond_state: Mapping[str, float],
    ) -> Mapping[str, Any]:
        _validate_cond_state(cond_state)
        g_key = map_slice_to_book_json_group(market, board, pool_slice)
        if g_key not in self._half_spread:
            raise KeyError(f"book.json 缺失分组 {g_key!r}")
        bin_idx = self.slot_to_bin[min(max(int(slot_idx), 0), len(self.slot_to_bin) - 1)]
        exit_side = "sell" if side == "buy" else "buy"
        entry_imp = self.interpolate_one_way_impact_bp(
            group_key=g_key, side=side, bin_idx=bin_idx,
            order_rmb=order_rmb, pre_mid=pre_mid, spread_bp=spread_bp,
        )
        exit_imp = self.interpolate_one_way_impact_bp(
            group_key=g_key, side=exit_side, bin_idx=bin_idx,
            order_rmb=order_rmb, pre_mid=pre_mid, spread_bp=spread_bp,
        )
        total_est = self.fee_bp + entry_imp + exit_imp
        return {
            "entry_cost_bp": float(entry_imp),
            "exit_expected_cost_bp": float(exit_imp),
            "exit_cost_lcb_bp": float(exit_imp),
            "exit_cost_ucb_bp": float(exit_imp + self.ucb_buffer_bp),
            "exit_maker_fill_prob": 0.0,
            "nofill_adverse_drift_bp": 0.0,
            "early_fill_opportunity_bp": 0.0,
            "recommended_exit_mode": "taker_immediate",
            "total_roundtrip_cost_bp": float(total_est),
            "total_roundtrip_cost_ucb_bp": float(total_est + self.ucb_buffer_bp),
            "lot_rejected": False,
        }


# =============================================================================
# 三、P6 分档拆单定量与 5 档股价桶整手拒单监控
# =============================================================================

def _price_bucket_of(price_rmb: float) -> str:
    if price_rmb <= 10.0:
        return "<=10"
    if price_rmb <= 30.0:
        return "10-30"
    if price_rmb <= 50.0:
        return "30-50"
    if price_rmb <= 100.0:
        return "50-100"
    return ">100"


def size_sliced_t0_order(
    *,
    board: str,
    side: str,
    ref_price: float,
    target_ticket_rmb: float,
    prior_20d_3m_turnover_med_rmb: float,
    pre_opp_l2_depth_rmb: float,
    inv_cap_rmb: float,
    mode: str = "sliced_20k_30k",
) -> tuple[int, float, bool, str]:
    """契约 v1.1 分档拆单与交易所整手取整。

    raw_budget_rmb = min(target_ticket_rmb, 0.10 * prior_20d_3m_turnover_med_rmb,
                         0.25 * pre_opp_l2_depth_rmb, inv_cap_rmb)
    返回 (shares, suggested_order_rmb, lot_rejected, reason)。
    """
    if board not in BOARDS:
        raise ValueError(f"未知板块: {board!r}")
    if side not in ("buy", "sell"):
        raise ValueError(f"未知方向: {side!r}")
    if mode not in MIN_NOTIONAL_BY_MODE:
        raise ValueError(f"未知拆单模式: {mode!r}")
    min_notional = MIN_NOTIONAL_BY_MODE[mode]

    if not (math.isfinite(ref_price) and ref_price > 0.0):
        return 0, 0.0, True, "invalid_ref_price"
    liq_cap = 0.10 * max(0.0, float(prior_20d_3m_turnover_med_rmb))
    depth_cap = 0.25 * max(0.0, float(pre_opp_l2_depth_rmb))
    raw_budget = min(float(target_ticket_rmb), liq_cap, depth_cap, max(0.0, float(inv_cap_rmb)))
    if raw_budget + 1e-9 < min_notional:
        return 0, 0.0, True, "below_min_notional"

    max_sh = int(math.floor(raw_budget / float(ref_price) + 1e-9))
    order_cap = (
        STAR_LIMIT_MAX_SHARES
        if board == "688"
        else (CHINEXT_LIMIT_MAX_SHARES if board == "300" else MAIN_LIMIT_MAX_SHARES)
    )
    capped = min(max_sh, order_cap)
    if board == "688":
        if capped < STAR_MIN_SHARES:
            return 0, 0.0, True, "below_star_200_min_lot"
        shares = capped
    else:
        shares = (capped // MAIN_LOT_SHARES) * MAIN_LOT_SHARES
        if shares < MAIN_LOT_SHARES:
            return 0, 0.0, True, "below_100_lot"

    notional = float(shares) * float(ref_price)
    if notional + 1e-9 < min_notional:
        return 0, 0.0, True, "below_min_notional_after_lot_rounding"
    return int(shares), notional, False, "ok"


def compute_lot_reject_telemetry(
    *,
    pool_slices: Sequence[str],
    ref_prices: Sequence[float],
    lot_rejected: Sequence[bool],
) -> dict[str, dict[str, dict[str, float | int]]]:
    """按 pool_slice x 5 档股价桶 ({<=10, 10-30, 30-50, 50-100, >100}) 统计整手拒单率。"""
    acc: dict[str, dict[str, list[int]]] = {}
    for ps, px, rej in zip(pool_slices, ref_prices, lot_rejected):
        p_key = str(ps)
        b_key = _price_bucket_of(float(px))
        slot = acc.setdefault(p_key, {b: [0, 0] for b in PRICE_BUCKET_LABELS})
        slot[b_key][0] += 1
        if bool(rej):
            slot[b_key][1] += 1
    out: dict[str, dict[str, dict[str, float | int]]] = {}
    for p_key in sorted(acc):
        out[p_key] = {}
        for b_key in PRICE_BUCKET_LABELS:
            tot, rej_c = acc[p_key][b_key]
            out[p_key][b_key] = {
                "total": int(tot),
                "rejected": int(rej_c),
                "lot_reject_rate": (float(rej_c) / float(tot)) if tot > 0 else 0.0,
            }
    assert_zero_security_codes(out)
    return out


# =============================================================================
# 四、<= T-1 因果自定义篮子与 7 大强制底仓切片归因
# =============================================================================

def select_causal_custom_vol_depth_basket(
    daily_vol_bp: np.ndarray,
    daily_l2_depth_rmb: np.ndarray,
    *,
    lookback_days: int = 20,
    top_k: int | None = None,
    top_pct: float = 0.20,
) -> np.ndarray:
    """严格仅用 <= T-1 滚动 20 日 vol * L2_depth 选出每日 CUSTOM_VOL_DEPTH_TOP_BASKET 布尔掩码 (n_days, n_codes)。

    d == 0 无历史，严格全 False（零前视）。并列时按 code_id 确定性打破平局。
    """
    vol = np.asarray(daily_vol_bp, dtype=np.float64)
    dep = np.asarray(daily_l2_depth_rmb, dtype=np.float64)
    if vol.shape != dep.shape or vol.ndim != 2:
        raise ValueError("daily_vol_bp 与 daily_l2_depth_rmb 必须为同形状二维数组 (n_days, n_codes)")
    n_days, n_codes = vol.shape
    out = np.zeros((n_days, n_codes), dtype=bool)
    if n_days == 0 or n_codes == 0:
        return out

    eff_k = int(top_k) if top_k is not None else max(1, int(math.ceil(float(top_pct) * n_codes)))
    eff_k = min(eff_k, n_codes)

    for d in range(1, n_days):
        lo = max(0, d - int(lookback_days))
        v_win = vol[lo:d]
        d_win = dep[lo:d]
        # 计算每只股票在 [lo, d-1] 窗口内的有效均值（全 NaN 视为无效不入选）
        score = np.full(n_codes, -np.inf, dtype=np.float64)
        for c in range(n_codes):
            vc = v_win[:, c]
            dc = d_win[:, c]
            ok = np.isfinite(vc) & np.isfinite(dc) & (vc > 0.0) & (dc > 0.0)
            if np.any(ok):
                score[c] = float(np.mean(vc[ok]) * np.mean(dc[ok]))
        valid_c = np.flatnonzero(np.isfinite(score))
        if len(valid_c) == 0:
            continue
        # 确定性降序排序，平局按 code_id 升序
        ranked = sorted(valid_c.tolist(), key=lambda c_i: (-score[c_i], c_i))
        chosen = ranked[:eff_k]
        out[d, chosen] = True
    return out


def attribute_seven_universe_slices(
    *,
    pool_slice: Sequence[str] | np.ndarray,
    net_edge_lcb_bp: np.ndarray,
    suggested_order_rmb: np.ndarray,
    side: Sequence[str] | np.ndarray,
    regime_source: Sequence[str] | np.ndarray,
    custom_basket_mask: np.ndarray,
    csi1800_mask: np.ndarray | None = None,
    dates: Sequence[str] | np.ndarray | None = None,
) -> dict[str, dict[str, Any]]:
    """原生输出全部 7 大强制底仓切片归因，绝不遗漏任一切片键且绝不预过滤 CSI2000/NON_INDEX_LIQUID。"""
    ps_arr = np.asarray([str(x).strip().upper() for x in pool_slice], dtype=object)
    net_arr = np.asarray(net_edge_lcb_bp, dtype=np.float64)
    ord_arr = np.asarray(suggested_order_rmb, dtype=np.float64)
    s_arr = np.asarray([str(x).strip().lower() for x in side], dtype=object)
    reg_arr = np.asarray([str(x) for x in regime_source], dtype=object)
    cb_mask = np.asarray(custom_basket_mask, dtype=bool)
    n = len(ps_arr)
    if any(len(a) != n for a in (net_arr, ord_arr, s_arr, reg_arr, cb_mask)):
        raise ValueError("attribute_seven_universe_slices 输入数组长度不一致")

    if csi1800_mask is None:
        m_1800 = np.isin(ps_arr, ["CSI300", "CSI500", "CSI1000"])
    else:
        m_1800 = np.asarray(csi1800_mask, dtype=bool)

    slice_masks: dict[str, np.ndarray] = {
        "CSI300": ps_arr == "CSI300",
        "CSI500": ps_arr == "CSI500",
        "CSI1000": ps_arr == "CSI1000",
        "CSI2000": ps_arr == "CSI2000",
        "CSI1800": m_1800,
        "NON_INDEX_LIQUID": ps_arr == "NON_INDEX_LIQUID",
        CUSTOM_BASKET_SLICE: cb_mask,
    }
    d_arr = None if dates is None else np.asarray([str(x)[:10] for x in dates], dtype=object)

    out: dict[str, dict[str, Any]] = {}
    for sl_name in MANDATORY_UNIVERSE_SLICES:
        m = slice_masks[sl_name]
        n_cand = int(np.sum(m))
        pos = m & np.isfinite(net_arr) & (net_arr > 0.0) & (ord_arr > 0.0)
        n_ent = int(np.sum(pos))
        if n_ent > 0:
            tot_notional = float(np.sum(ord_arr[pos]))
            expected_net_rmb = float(np.sum(ord_arr[pos] * net_arr[pos] * 1e-4))
            weighted_net_bp = float(expected_net_rmb / tot_notional * 1e4) if tot_notional > 0 else 0.0
            n_buy = int(np.sum(pos & (s_arr == "buy")))
            n_sell = int(np.sum(pos & (s_arr == "sell")))
            n_grid = int(np.sum(pos & (reg_arr == "grid18")))
            n_wake = int(np.sum(pos & (reg_arr == "confirmed_wakeup")))
            active_days = int(len(set(d_arr[pos].tolist()))) if d_arr is not None else 0
        else:
            tot_notional = 0.0
            expected_net_rmb = 0.0
            weighted_net_bp = 0.0
            n_buy = n_sell = n_grid = n_wake = active_days = 0
        out[sl_name] = {
            "candidate_rows": n_cand,
            "entered_rows": n_ent,
            "buy_entered_rows": n_buy,
            "sell_entered_rows": n_sell,
            "grid18_entered_rows": n_grid,
            "wakeup_entered_rows": n_wake,
            "active_days": active_days,
            "total_suggested_notional_rmb": tot_notional,
            "expected_net_lcb_rmb": expected_net_rmb,
            "notional_weighted_net_lcb_bp": weighted_net_bp,
        }
    assert_zero_security_codes(out)
    return out


# =============================================================================
# 五、契约 v1.1 精确 26 列 standardized_signal_stream Arrow/Parquet 导出与校验
# =============================================================================

def build_signal_stream_v11_table(columns_data: Mapping[str, Any]) -> pa.Table:
    """按契约 v1.1 精确 26 列顺序和类型构造 Arrow Table 并执行全不变量校验。"""
    missing = [c for c in SIGNAL_STREAM_V11_COLUMNS if c not in columns_data]
    if missing:
        raise KeyError(f"standardized_signal_stream v1.1 缺少必要列: {missing}")
    extra = [c for c in columns_data if c not in SIGNAL_STREAM_V11_COLUMNS]
    if extra:
        raise ValueError(f"standardized_signal_stream v1.1 包含未登记多余列: {extra}")

    arrays: list[pa.Array] = []
    for field in SIGNAL_STREAM_V11_SCHEMA:
        raw = columns_data[field.name]
        arrays.append(pa.array(raw, type=field.type))
    table = pa.Table.from_arrays(arrays, schema=SIGNAL_STREAM_V11_SCHEMA)
    validate_signal_stream_v11(table)
    return table


def validate_signal_stream_v11(
    table: pa.Table,
    *,
    max_date: str = DEV_MAX_DATE,
) -> dict[str, Any]:
    """校验 v1.1 标准事件流全部 26 列命名、顺序、类型、零空值、因果时戳链与置信区间顺序。"""
    if tuple(table.column_names) != SIGNAL_STREAM_V11_COLUMNS:
        raise ValueError(
            f"v1.1 事件流列不匹配: actual={table.column_names} vs expected={list(SIGNAL_STREAM_V11_COLUMNS)}"
        )
    for field in SIGNAL_STREAM_V11_SCHEMA:
        actual_type = table.schema.field(field.name).type
        if actual_type != field.type:
            raise TypeError(
                f"v1.1 列 {field.name!r} 类型不符: {actual_type} != {field.type}"
            )
        if table.column(field.name).null_count > 0:
            raise ValueError(f"v1.1 列 {field.name!r} 含空值 null")

    n = table.num_rows
    if n == 0:
        return {"rows": 0, "columns": 26, "valid": True}

    dates = table.column("date").to_pylist()
    max_d = validate_iso_date(max_date)
    for ds in set(dates):
        dc = validate_iso_date(ds)
        if dc > max_d:
            raise CausalLeakageError(f"v1.1 事件流日期越界: {dc} > {max_d}")

    dec = table.column("decision_at_ns").to_numpy()
    info = table.column("info_available_at_ns").to_numpy()
    ex = table.column("exit_at_ns").to_numpy()
    if np.any(info > dec):
        raise CausalLeakageError("v1.1 事件流违约：info_available_at_ns > decision_at_ns")
    if np.any(ex <= dec):
        raise CausalLeakageError("v1.1 事件流违约：exit_at_ns <= decision_at_ns")

    for num_col in (
        "resid_edge_bp", "resid_edge_lcb_bp", "beta_h", "beta_20d_mkt",
        "mkt_drift_bp", "mkt_drift_lcb_bp", "mkt_drift_ucb_bp",
        "gross_edge_lcb_bp", "cost_est_bp", "cost_ucb_bp", "net_edge_lcb_bp",
        "prior_20d_3m_turnover_med_rmb", "pre_opp_l2_depth_rmb", "suggested_order_rmb",
    ):
        arr = table.column(num_col).to_numpy()
        if not np.all(np.isfinite(arr)):
            raise ValueError(f"v1.1 列 {num_col!r} 含非有限值")

    r_bp = table.column("resid_edge_bp").to_numpy()
    r_lcb = table.column("resid_edge_lcb_bp").to_numpy()
    if np.any(r_lcb > r_bp + 1e-9):
        raise ValueError("v1.1 事件流违约：resid_edge_lcb_bp > resid_edge_bp")
    d_mu = table.column("mkt_drift_bp").to_numpy()
    d_lcb = table.column("mkt_drift_lcb_bp").to_numpy()
    d_ucb = table.column("mkt_drift_ucb_bp").to_numpy()
    if np.any(d_lcb > d_mu + 1e-9) or np.any(d_mu > d_ucb + 1e-9):
        raise ValueError("v1.1 事件流违约：mkt_drift 置信区间未满足 lcb <= mu <= ucb")
    c_est = table.column("cost_est_bp").to_numpy()
    c_ucb = table.column("cost_ucb_bp").to_numpy()
    if np.any(c_est < -1e-9) or np.any(c_ucb + 1e-9 < c_est):
        raise ValueError("v1.1 事件流违约：cost_ucb_bp < cost_est_bp 或为负")

    sides = set(table.column("side").to_pylist())
    if not sides.issubset({"buy", "sell"}):
        raise ValueError(f"v1.1 事件流非法 side 取值: {sides}")
    regimes = set(table.column("regime_source").to_pylist())
    if not regimes.issubset({"grid18", "confirmed_wakeup"}):
        raise ValueError(f"v1.1 事件流非法 regime_source 取值: {regimes}")

    return {
        "rows": int(n),
        "columns": 26,
        "min_date": min(dates),
        "max_date": max(dates),
        "valid": True,
    }


def export_signal_stream_v11_parquet(
    table: pa.Table,
    out_path: str | Path,
    *,
    max_date: str = DEV_MAX_DATE,
) -> dict[str, Any]:
    """校验并写出 Zstd-3 无损 Parquet，随后立即通过 DevSealedCatalog 回读复验。"""
    validate_signal_stream_v11(table, max_date=max_date)
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        table,
        p,
        compression="zstd",
        compression_level=3,
        write_statistics=True,
        row_group_size=max(1, table.num_rows),
    )
    cat = DevSealedCatalog(max_date=max_date)
    roundtrip = read_signal_stream_v11_parquet(p, catalog=cat)
    if roundtrip.num_rows != table.num_rows or tuple(roundtrip.column_names) != SIGNAL_STREAM_V11_COLUMNS:
        raise RuntimeError("v1.1 事件流 Parquet 回读行列不一致")
    return {
        "rows": int(roundtrip.num_rows),
        "columns": 26,
        "bytes": int(p.stat().st_size),
        "max_date": max_date,
        "roundtrip_verified": True,
    }


def read_signal_stream_v11_parquet(
    path: str | Path,
    *,
    catalog: DevSealedCatalog | None = None,
) -> pa.Table:
    """严格经 DevSealedCatalog 读取 v1.1 标准事件流 Parquet 并校验 26 列 Schema。"""
    cat = catalog if catalog is not None else DevSealedCatalog(max_date=DEV_MAX_DATE)
    tbl = cat.read_parquet(Path(path), date_col="date")
    validate_signal_stream_v11(tbl, max_date=cat.max_date)
    return tbl
