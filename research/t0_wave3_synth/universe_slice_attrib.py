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

from .market_drift_guard import POOL_TO_BENCHMARK
from .split_regime_lgbm import WARMUP_CUTOFF_DATE

TRACK_B_CALIBRATION_SCHEMA = "t0fp.wave3.conditional_exit_calibration.v1"
D1_SIDE_KEYS: tuple[str, str] = ("buy_first", "sell_first")
_MARKET_ALIASES: dict[str, str] = {
    "XSHE": "XSHE",
    "SZ": "XSHE",
    "SZSE": "XSHE",
    "XSHG": "XSHG",
    "SH": "XSHG",
    "SSE": "XSHG",
}
_SIDE_NORMALIZATION: dict[str, str] = {
    "buy": "buy",
    "buy_first": "buy",
    "sell": "sell",
    "sell_first": "sell",
}
_CALIBRATION_CELL_FLOAT_KEYS: tuple[str, ...] = (
    "maker_expected_cost_bp",
    "maker_cost_se_bp",
    "maker_cost_lcb_bp",
    "maker_cost_ucb_bp",
    "taker_expected_cost_bp",
    "taker_cost_se_bp",
    "taker_cost_lcb_bp",
    "taker_cost_ucb_bp",
    "exit_maker_fill_prob",
    "nofill_adverse_drift_bp",
    "early_fill_opportunity_bp",
    "f5_lock_rate",
)
_CALIBRATION_DIAG_KEYS: tuple[str, ...] = (
    "exit_maker_fill_prob",
    "nofill_adverse_drift_bp",
    "early_fill_opportunity_bp",
    "f5_lock_rate",
)
_TICKET_BUCKET_ANCHORS: tuple[tuple[float, str], ...] = (
    (20_000.0, "20k"),
    (30_000.0, "30k"),
    (50_000.0, "50k"),
    (100_000.0, "100k"),
)
CALIBRATED_EXIT_HORIZONS: tuple[str, ...] = ("5m", "15m", "30m", "60m", "session_end")
DIAGNOSTIC_HORIZON_FALLBACK_MAP: dict[str, str] = {"3m": "5m"}
DEFAULT_3M_SE_FLOOR_BP = 1.0


def resolve_ticket_bucket_label(order_rmb: float) -> str:
    """将正名义金额映射到最近的 {20k, 30k, 50k, 100k} 分档标签。"""
    val = float(order_rmb)
    if not (math.isfinite(val) and val > 0.0):
        raise ValueError(f"order_rmb 必须为有限正数: {order_rmb!r}")
    return min(_TICKET_BUCKET_ANCHORS, key=lambda pair: abs(val - pair[0]))[1]


def resolve_calibration_horizon(horizon: str) -> tuple[str, bool]:
    """返回 (查表期限键, 是否触发 3m->5m 诊断回退)。"""
    h = str(horizon).strip()
    if h in DIAGNOSTIC_HORIZON_FALLBACK_MAP:
        return DIAGNOSTIC_HORIZON_FALLBACK_MAP[h], True
    if h in CALIBRATED_EXIT_HORIZONS:
        return h, False
    raise ValueError(
        f"未知平仓期限 {horizon!r}；支持 {list(CALIBRATED_EXIT_HORIZONS)} 及诊断回退 {list(DIAGNOSTIC_HORIZON_FALLBACK_MAP)}"
    )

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


def _normalize_market_board(market: str, board: str) -> tuple[str, str]:
    m_raw = str(market).strip().upper()
    mkt = _MARKET_ALIASES.get(m_raw)
    if mkt is None:
        raise ValueError(f"未知交易所标识: {market!r}")
    b_raw = str(board).strip().lower()
    if b_raw in ("60", "sse_main"):
        if mkt != "XSHG":
            raise ValueError(f"冲突的交易所/板块组合: market={market!r}, board={board!r}")
        return "XSHG", "60"
    if b_raw in ("688", "star"):
        if mkt != "XSHG":
            raise ValueError(f"冲突的交易所/板块组合: market={market!r}, board={board!r}")
        return "XSHG", "688"
    if b_raw in ("00", "szse_main"):
        if mkt != "XSHE":
            raise ValueError(f"冲突的交易所/板块组合: market={market!r}, board={board!r}")
        return "XSHE", "00"
    if b_raw in ("300", "chinext"):
        if mkt != "XSHE":
            raise ValueError(f"冲突的交易所/板块组合: market={market!r}, board={board!r}")
        return "XSHE", "300"
    if b_raw == "main":
        return (mkt, "60") if mkt == "XSHG" else (mkt, "00")
    raise ValueError(f"未知板块标识: {board!r}")


def _exit_side_sign(side: str) -> float:
    s_norm = _SIDE_NORMALIZATION.get(str(side).strip().lower())
    if s_norm == "buy":
        return 1.0
    if s_norm == "sell":
        return -1.0
    raise ValueError(f"非法方向取值: {side!r}")


def _classify_drift_bin(signed_exit_drift_bp: float, edges: Sequence[float]) -> str:
    if len(edges) == 2:
        if signed_exit_drift_bp <= float(edges[0]):
            return "adverse"
        if signed_exit_drift_bp >= float(edges[1]):
            return "favorable"
        return "neutral"
    pos = int(np.searchsorted(np.asarray(edges, dtype=np.float64), signed_exit_drift_bp, side="left"))
    if pos == 0:
        return "adverse"
    if pos >= len(edges):
        return "favorable"
    return f"bin_{pos}"


def _validate_calibration_cell(cell: Mapping[str, Any], *, cell_label: str) -> dict[str, Any]:
    if not isinstance(cell, Mapping):
        raise ValueError(f"标定桶 {cell_label!r} 必须为映射对象")
    out: dict[str, Any] = dict(cell)
    n_obs_raw = cell.get("n_obs", 0)
    if isinstance(n_obs_raw, bool) or not isinstance(n_obs_raw, (int, np.integer)) or int(n_obs_raw) < 0:
        raise ValueError(f"标定桶 {cell_label!r} 的 n_obs 非法: {n_obs_raw!r}")
    out["n_obs"] = int(n_obs_raw)
    for k in _CALIBRATION_CELL_FLOAT_KEYS:
        if k not in cell:
            raise KeyError(f"标定桶 {cell_label!r} 缺少必须字段 {k!r}")
        v = float(cell[k])
        if not math.isfinite(v):
            raise ValueError(f"标定桶 {cell_label!r} 字段 {k!r} 非有限值: {cell[k]!r}")
        out[k] = v
    for prefix in ("maker", "taker"):
        se = out[f"{prefix}_cost_se_bp"]
        lcb = out[f"{prefix}_cost_lcb_bp"]
        mu = out[f"{prefix}_expected_cost_bp"]
        ucb = out[f"{prefix}_cost_ucb_bp"]
        if se < -1e-12:
            raise ValueError(f"标定桶 {cell_label!r} 的 {prefix}_cost_se_bp 不能为负: {se}")
        if lcb > mu + 1e-9 or mu > ucb + 1e-9:
            raise ValueError(
                f"标定桶 {cell_label!r} 的 {prefix} 置信区间排序违约: lcb={lcb}, mu={mu}, ucb={ucb}"
            )
    if "recommended_exit_mode" in cell:
        out["recommended_exit_mode"] = str(cell["recommended_exit_mode"])
    else:
        out["recommended_exit_mode"] = "taker_immediate"
    return out


def _shrink_joint_cells(
    child: Mapping[str, Any],
    parent: Mapping[str, Any],
    *,
    weight: float,
    ci_z: float,
    parent_supported: bool,
) -> dict[str, Any]:
    """仅对联合 m_T 锚定成本矩做层级收缩回退，严禁用 exit_maker_fill_prob 拆拼成本。"""
    w = min(max(float(weight), 0.0), 1.0)
    one_minus_w = 1.0 - w
    out: dict[str, Any] = {
        "n_obs": int(child["n_obs"]),
        "n_days": int(child.get("n_days", parent.get("n_days", 0))),
    }
    for prefix in ("maker", "taker"):
        c_mu = float(child[f"{prefix}_expected_cost_bp"])
        p_mu = float(parent[f"{prefix}_expected_cost_bp"])
        mu = w * c_mu + one_minus_w * p_mu

        c_se = max(0.0, float(child[f"{prefix}_cost_se_bp"]))
        p_se = max(0.0, float(parent[f"{prefix}_cost_se_bp"]))
        # 保守 SE 地板：稀疏子桶（如 n_obs=1 且 se=0）不得压低父桶不确定度
        eff_se_child = max(c_se, p_se)
        se = w * eff_se_child + one_minus_w * p_se

        c_ucb = float(child[f"{prefix}_cost_ucb_bp"])
        p_ucb = float(parent[f"{prefix}_cost_ucb_bp"])
        ucb = max(mu + ci_z * se, w * c_ucb + one_minus_w * p_ucb, mu)

        c_lcb = float(child[f"{prefix}_cost_lcb_bp"])
        p_lcb = float(parent[f"{prefix}_cost_lcb_bp"])
        lcb = min(mu - ci_z * se, w * c_lcb + one_minus_w * p_lcb, mu)

        out[f"{prefix}_expected_cost_bp"] = mu
        out[f"{prefix}_cost_se_bp"] = se
        out[f"{prefix}_cost_lcb_bp"] = lcb
        out[f"{prefix}_cost_ucb_bp"] = ucb

    for diag_k in _CALIBRATION_DIAG_KEYS:
        out[diag_k] = w * float(child[diag_k]) + one_minus_w * float(parent[diag_k])

    use_maker = (
        bool(parent_supported)
        and (out["maker_expected_cost_bp"] < out["taker_expected_cost_bp"])
        and (out["maker_cost_ucb_bp"] <= out["taker_cost_ucb_bp"])
    )
    out["recommended_exit_mode"] = "maker_then_sweep" if use_maker else "taker_immediate"
    return out


class _TrackBCalibrationJsonCostModel:
    """读取轨 B conditional_exit_calibration.v1 标定表 JSON 的联合条件成本模型。

    平仓 m_T 锚定成本严格按沪深/板块隔离的五级保守收缩链查表：
      cells_by_board_ticket_horizon (480) -> cells_by_board_ticket (96) ->
      cells_by_key (24) -> fallback_by_side_bin (6) -> global_by_bin (3)。
    硬不变量 5：禁止读取混市场的 cells_by_slice_ticket_horizon 作为主表。
    开仓扫单成本绑定冻结 book.json 20 组 {exchange}.{board}.{pool} 曲线，
    同板块内精确区分 CSI300 与 CSI2000 的开仓深度和半价差。
    """

    def __init__(
        self,
        cal_doc: Mapping[str, Any],
        *,
        entry_cost_model: LegacyV2FlatTakerCostModel | None = None,
        fee_bp: float = FEE_BP,
        tick_size_rmb: float = 0.01,
        diagnostic_3m_se_floor_bp: float = DEFAULT_3M_SE_FLOOR_BP,
        enforce_warmup_firewall: bool = True,
        warmup_cutoff_date: str = WARMUP_CUTOFF_DATE,
    ) -> None:
        if not isinstance(cal_doc, Mapping):
            raise ValueError("轨 B 标定 JSON 顶层必须为映射对象")
        schema = str(cal_doc.get("schema", ""))
        if schema != TRACK_B_CALIBRATION_SCHEMA:
            raise ValueError(
                f"轨 B 标定 JSON schema 不符: {schema!r} != {TRACK_B_CALIBRATION_SCHEMA!r}"
            )
        max_d = validate_iso_date(str(cal_doc["max_calibration_date"]))
        cutoff = validate_iso_date(str(warmup_cutoff_date))
        if enforce_warmup_firewall and max_d > cutoff:
            raise CausalLeakageError(
                f"轨 B 标定表越界拦截: max_calibration_date={max_d} > {cutoff}"
            )
        oof_touched_raw = cal_doc.get("oof_label_days_touched", -1)
        if isinstance(oof_touched_raw, bool) or not isinstance(oof_touched_raw, (int, np.integer)):
            raise CausalLeakageError(
                f"轨 B 标定表 oof_label_days_touched 非法: {oof_touched_raw!r}"
            )
        oof_touched = int(oof_touched_raw)
        if enforce_warmup_firewall and oof_touched != 0:
            raise CausalLeakageError(
                f"轨 B 标定表违约: oof_label_days_touched={oof_touched} != 0"
            )

        raw_edges = cal_doc.get("drift_bin_edges")
        if not isinstance(raw_edges, (list, tuple)) or len(raw_edges) < 2:
            raise ValueError("drift_bin_edges 必须至少含 2 个递增阈值以形成 >=3 档")
        edges = tuple(float(x) for x in raw_edges)
        if any(not math.isfinite(x) for x in edges) or any(
            edges[i + 1] <= edges[i] for i in range(len(edges) - 1)
        ):
            raise ValueError("drift_bin_edges 必须为严格递增有限实数序列")

        min_obs_raw = cal_doc.get("min_bin_obs", 10)
        if isinstance(min_obs_raw, bool) or not isinstance(min_obs_raw, (int, np.integer)) or int(min_obs_raw) < 1:
            raise ValueError(f"min_bin_obs 必须为正整数: {min_obs_raw!r}")
        ci_z = float(cal_doc.get("ci_z", 1.6448536269514722))
        if not (math.isfinite(ci_z) and ci_z > 0.0):
            raise ValueError(f"ci_z 必须为有限正数: {ci_z!r}")
        se_floor_3m = float(diagnostic_3m_se_floor_bp)
        if not (math.isfinite(se_floor_3m) and se_floor_3m >= 0.0):
            raise ValueError(f"diagnostic_3m_se_floor_bp 必须为有限非负数: {diagnostic_3m_se_floor_bp!r}")

        raw_global = cal_doc.get("global_by_bin")
        if not isinstance(raw_global, Mapping) or not raw_global:
            raise ValueError("轨 B 标定表缺少非空 global_by_bin")
        raw_bth = cal_doc.get("cells_by_board_ticket_horizon", {})
        raw_bt = cal_doc.get("cells_by_board_ticket", {})
        raw_cells = cal_doc.get("cells_by_key", {})
        raw_fallback = cal_doc.get("fallback_by_side_bin", {})
        if any(not isinstance(m, Mapping) for m in (raw_bth, raw_bt, raw_cells, raw_fallback)):
            raise ValueError(
                "cells_by_board_ticket_horizon / cells_by_board_ticket / cells_by_key / fallback_by_side_bin 必须为映射对象"
            )

        self.schema = schema
        self.source_mode = str(cal_doc.get("source_mode", "unknown"))
        self.max_calibration_date = max_d
        self.warmup_dates_count = int(cal_doc.get("warmup_dates_count", 0))
        self.warmup_dates_sha256 = str(cal_doc.get("warmup_dates_sha256", ""))
        self.oof_label_days_touched = oof_touched
        self.drift_bin_edges = edges
        self.ci_z = ci_z
        self.min_bin_obs = int(min_obs_raw)
        self.fee_bp = float(fee_bp)
        self.tick_size_rmb = float(tick_size_rmb)
        self.diagnostic_3m_se_floor_bp = se_floor_3m
        self._entry_model = entry_cost_model

        # 刻意不加载混市场的 cells_by_slice_ticket_horizon，严守沪深及 10%/20% 板块物理隔离
        self.cells_by_board_ticket_horizon: dict[str, dict[str, Any]] = {
            str(k): _validate_calibration_cell(v, cell_label=f"cells_by_board_ticket_horizon.{k}")
            for k, v in raw_bth.items()
        }
        self.cells_by_board_ticket: dict[str, dict[str, Any]] = {
            str(k): _validate_calibration_cell(v, cell_label=f"cells_by_board_ticket.{k}")
            for k, v in raw_bt.items()
        }
        self.cells_by_key: dict[str, dict[str, Any]] = {
            str(k): _validate_calibration_cell(v, cell_label=f"cells_by_key.{k}")
            for k, v in raw_cells.items()
        }
        self.fallback_by_side_bin: dict[str, dict[str, Any]] = {
            str(k): _validate_calibration_cell(v, cell_label=f"fallback_by_side_bin.{k}")
            for k, v in raw_fallback.items()
        }
        self.global_by_bin: dict[str, dict[str, Any]] = {
            str(k): _validate_calibration_cell(v, cell_label=f"global_by_bin.{k}")
            for k, v in raw_global.items()
        }
        self.r7_falsification_audit = dict(cal_doc.get("r7_falsification_audit", {}))
        self.group_count = int(entry_cost_model.group_count) if entry_cost_model is not None else 0
        meta: dict[str, Any] = {
            "schema": self.schema,
            "source_mode": self.source_mode,
            "max_calibration_date": self.max_calibration_date,
            "warmup_dates_count": self.warmup_dates_count,
            "warmup_dates_sha256": self.warmup_dates_sha256,
            "oof_label_days_touched": self.oof_label_days_touched,
            "drift_bin_edges": list(self.drift_bin_edges),
            "ci_z": self.ci_z,
            "min_bin_obs": self.min_bin_obs,
            "n_cells_board_ticket_horizon": len(self.cells_by_board_ticket_horizon),
            "n_cells_board_ticket": len(self.cells_by_board_ticket),
            "n_cells": len(self.cells_by_key),
            "n_fallback_side_bins": len(self.fallback_by_side_bin),
            "n_global_bins": len(self.global_by_bin),
            "ignored_mixed_market_slice_table": True,
            "lookup_hierarchy": [
                "cells_by_board_ticket_horizon",
                "cells_by_board_ticket",
                "cells_by_key",
                "fallback_by_side_bin",
                "global_by_bin",
            ],
            "diagnostic_3m_fallback_horizon": "5m",
            "diagnostic_3m_se_floor_bp": self.diagnostic_3m_se_floor_bp,
            "r7_falsification_audit": self.r7_falsification_audit,
            "entry_cost_source": (
                "legacy_v2_book_json" if entry_cost_model is not None else "spread_tick_floor_with_depth_cap"
            ),
        }
        assert_zero_security_codes(meta)
        self.calibration_meta = meta

    def _lookup_joint_cell(
        self,
        *,
        market_code: str,
        kernel_board: str,
        ticket_bucket: str,
        horizon: str,
        side: str,
        signed_exit_drift_bp: float,
    ) -> tuple[str, dict[str, Any], str, float, str, bool, str]:
        drift_bin = _classify_drift_bin(signed_exit_drift_bp, self.drift_bin_edges)
        eff_horizon, from_3m = resolve_calibration_horizon(horizon)

        key_bth = f"{market_code}.{kernel_board}.{ticket_bucket}.{eff_horizon}.{side}.{drift_bin}"
        key_bt = f"{market_code}.{kernel_board}.{ticket_bucket}.{side}.{drift_bin}"
        key_board = f"{market_code}.{kernel_board}.{side}.{drift_bin}"
        key_sb = f"{side}.{drift_bin}"

        cell_bth = self.cells_by_board_ticket_horizon.get(key_bth)
        cell_bt = self.cells_by_board_ticket.get(key_bt)
        cell_board = self.cells_by_key.get(key_board)
        cell_sb = self.fallback_by_side_bin.get(key_sb)
        cell_global = self.global_by_bin.get(drift_bin)

        # L4: global_by_bin
        if cell_global is not None:
            sup_l4 = int(cell_global["n_obs"]) >= self.min_bin_obs
            res_l4 = dict(cell_global)
            if not sup_l4:
                res_l4["recommended_exit_mode"] = "taker_immediate"
            lvl_l4 = "global_by_bin" if sup_l4 else "global_sparse_taker"
            key_l4 = f"global_by_bin.{drift_bin}"
        else:
            worst_key, worst_val = max(
                self.global_by_bin.items(), key=lambda kv: float(kv[1]["taker_cost_ucb_bp"])
            )
            res_l4 = dict(worst_val)
            res_l4["recommended_exit_mode"] = "taker_immediate"
            sup_l4 = False
            lvl_l4 = "global_worst_taker"
            key_l4 = f"global_by_bin.{worst_key}"

        # L3: fallback_by_side_bin
        if cell_sb is not None and int(cell_sb["n_obs"]) >= self.min_bin_obs:
            res_l3, sup_l3, lvl_l3, w_l3, key_l3 = dict(cell_sb), True, "fallback_by_side_bin", 1.0, key_sb
        elif cell_sb is not None and int(cell_sb["n_obs"]) > 0:
            w_l3 = float(cell_sb["n_obs"]) / float(self.min_bin_obs)
            res_l3 = _shrink_joint_cells(cell_sb, res_l4, weight=w_l3, ci_z=self.ci_z, parent_supported=sup_l4)
            sup_l3, lvl_l3, key_l3 = sup_l4, "shrunk_side_bin_to_global", key_sb
        else:
            res_l3, sup_l3, lvl_l3, w_l3, key_l3 = res_l4, sup_l4, lvl_l4, 0.0, key_l4

        # L2: cells_by_key ({market}.{board}.{side}.{drift_bin})
        if cell_board is not None and int(cell_board["n_obs"]) >= self.min_bin_obs:
            res_l2, sup_l2, lvl_l2, w_l2, key_l2 = dict(cell_board), True, "exact_cell", 1.0, key_board
        elif cell_board is not None and int(cell_board["n_obs"]) > 0:
            w_l2 = float(cell_board["n_obs"]) / float(self.min_bin_obs)
            res_l2 = _shrink_joint_cells(cell_board, res_l3, weight=w_l2, ci_z=self.ci_z, parent_supported=sup_l3)
            sup_l2 = sup_l3
            lvl_l2 = "shrunk_cell_to_side_bin" if cell_sb is not None else "shrunk_cell_to_global"
            key_l2 = key_board
        else:
            res_l2, sup_l2, lvl_l2, w_l2, key_l2 = res_l3, sup_l3, lvl_l3, (w_l3 if lvl_l3 == "shrunk_side_bin_to_global" else 0.0), key_l3

        # L1: cells_by_board_ticket ({market}.{board}.{ticket}.{side}.{drift_bin})
        if cell_bt is not None and int(cell_bt["n_obs"]) >= self.min_bin_obs:
            res_l1, sup_l1, lvl_l1, w_l1, key_l1 = dict(cell_bt), True, "exact_board_ticket", 1.0, key_bt
        elif cell_bt is not None and int(cell_bt["n_obs"]) > 0:
            w_l1 = float(cell_bt["n_obs"]) / float(self.min_bin_obs)
            res_l1 = _shrink_joint_cells(cell_bt, res_l2, weight=w_l1, ci_z=self.ci_z, parent_supported=sup_l2)
            sup_l1 = sup_l2
            lvl_l1 = "shrunk_board_ticket_to_cell" if cell_board is not None else "shrunk_board_ticket_to_parent"
            key_l1 = key_bt
        else:
            res_l1, sup_l1, lvl_l1, w_l1, key_l1 = res_l2, sup_l2, lvl_l2, w_l2, key_l2

        # L0: cells_by_board_ticket_horizon ({market}.{board}.{ticket}.{horizon}.{side}.{drift_bin})
        if cell_bth is not None and int(cell_bth["n_obs"]) >= self.min_bin_obs:
            res_out, lvl_out, w_out, key_out = dict(cell_bth), "exact_board_ticket_horizon", 1.0, key_bth
        elif cell_bth is not None and int(cell_bth["n_obs"]) > 0:
            w_out = float(cell_bth["n_obs"]) / float(self.min_bin_obs)
            res_out = _shrink_joint_cells(cell_bth, res_l1, weight=w_out, ci_z=self.ci_z, parent_supported=sup_l1)
            lvl_out = (
                "shrunk_board_ticket_horizon_to_board_ticket"
                if cell_bt is not None
                else "shrunk_board_ticket_horizon_to_parent"
            )
            key_out = key_bth
        else:
            res_out, lvl_out, w_out, key_out = dict(res_l1), lvl_l1, w_l1, key_l1

        # 3m 诊断期限回退至 5m 并保留保守 SE 地板，再重评事前挂单/吃单模式
        if from_3m:
            for prefix in ("maker", "taker"):
                mu = float(res_out[f"{prefix}_expected_cost_bp"])
                parent_se = max(
                    float(res_l1[f"{prefix}_cost_se_bp"]),
                    float(res_l2[f"{prefix}_cost_se_bp"]),
                    float(res_l4[f"{prefix}_cost_se_bp"]),
                )
                eff_se = max(float(res_out[f"{prefix}_cost_se_bp"]), parent_se, self.diagnostic_3m_se_floor_bp)
                res_out[f"{prefix}_cost_se_bp"] = eff_se
                res_out[f"{prefix}_cost_ucb_bp"] = max(float(res_out[f"{prefix}_cost_ucb_bp"]), mu + self.ci_z * eff_se, mu)
                res_out[f"{prefix}_cost_lcb_bp"] = min(float(res_out[f"{prefix}_cost_lcb_bp"]), mu - self.ci_z * eff_se, mu)
            use_maker = (
                (res_out["maker_expected_cost_bp"] < res_out["taker_expected_cost_bp"])
                and (res_out["maker_cost_ucb_bp"] <= res_out["taker_cost_ucb_bp"])
                and (res_out.get("recommended_exit_mode") == "maker_then_sweep")
            )
            res_out["recommended_exit_mode"] = "maker_then_sweep" if use_maker else "taker_immediate"
            lvl_out = f"{lvl_out}_3m_to_5m"

        return drift_bin, res_out, lvl_out, float(w_out), eff_horizon, from_3m, key_out

    def _estimate_entry_cost_bp(
        self,
        *,
        market_code: str,
        kernel_board: str,
        pool_slice: str,
        slot_idx: int,
        side: str,
        order_rmb: float,
        pre_mid: float,
        spread_bp: float,
        l2_depth_rmb: float,
    ) -> tuple[float, str]:
        if self._entry_model is not None:
            ps = str(pool_slice).strip().upper()
            bin_idx = self._entry_model.slot_to_bin[
                min(max(int(slot_idx), 0), len(self._entry_model.slot_to_bin) - 1)
            ]
            if ps in NATIVE_POOL_SLICES:
                cand_pools: tuple[str, ...] = (ps,)
            elif ps == "CSI1800":
                cand_pools = ("CSI500", "CSI1000")
            elif ps == CUSTOM_BASKET_SLICE:
                cand_pools = NATIVE_POOL_SLICES
            else:
                raise ValueError(f"未知 pool_slice: {pool_slice!r}")
            best_imp = -1.0
            best_key = ""
            for cp in cand_pools:
                gk = map_slice_to_book_json_group(market_code, kernel_board, cp)
                imp = self._entry_model.interpolate_one_way_impact_bp(
                    group_key=gk,
                    side=side,
                    bin_idx=bin_idx,
                    order_rmb=order_rmb,
                    pre_mid=pre_mid,
                    spread_bp=spread_bp,
                    l2_depth_rmb=l2_depth_rmb,
                )
                if imp > best_imp:
                    best_imp = imp
                    best_key = gk
            return float(best_imp), best_key

        tick_floor_hs = 0.5 * self.tick_size_rmb / max(float(pre_mid), 0.1) * 1e4
        obs_hs = max(0.5 * max(float(spread_bp), 0.0), tick_floor_hs)
        if math.isfinite(l2_depth_rmb) and l2_depth_rmb > 0.0 and float(order_rmb) > 0.25 * float(l2_depth_rmb):
            return float(obs_hs * (float(order_rmb) / (0.25 * float(l2_depth_rmb)))), "spread_tick_floor_with_depth_cap"
        return float(obs_hs), "spread_tick_floor_with_depth_cap"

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
        s_norm = _SIDE_NORMALIZATION.get(str(side).strip().lower())
        if s_norm is None:
            raise ValueError(f"非法方向取值: {side!r}")
        m_code, k_board = _normalize_market_board(market, board)
        ticket_bucket = resolve_ticket_bucket_label(float(order_rmb))
        signed_exit_drift_bp = _exit_side_sign(s_norm) * float(checked["pred_drift_bp"])

        entry_cost_bp, entry_group_key = self._estimate_entry_cost_bp(
            market_code=m_code,
            kernel_board=k_board,
            pool_slice=pool_slice,
            slot_idx=int(slot_idx),
            side=s_norm,
            order_rmb=float(order_rmb),
            pre_mid=float(pre_mid),
            spread_bp=float(spread_bp),
            l2_depth_rmb=float(l2_depth_rmb),
        )
        drift_bin, cell, fb_level, shrink_w, eff_horizon, from_3m, cell_key = self._lookup_joint_cell(
            market_code=m_code,
            kernel_board=k_board,
            ticket_bucket=ticket_bucket,
            horizon=str(horizon),
            side=s_norm,
            signed_exit_drift_bp=signed_exit_drift_bp,
        )
        maker_exp = float(cell["maker_expected_cost_bp"])
        maker_lcb = float(cell["maker_cost_lcb_bp"])
        maker_ucb = float(cell["maker_cost_ucb_bp"])
        taker_exp = float(cell["taker_expected_cost_bp"])
        taker_lcb = float(cell["taker_cost_lcb_bp"])
        taker_ucb = float(cell["taker_cost_ucb_bp"])
        rec_mode = str(cell["recommended_exit_mode"])
        cell_fill_prob = float(cell["exit_maker_fill_prob"])
        nofill_adv = float(cell["nofill_adverse_drift_bp"])
        early_opp = float(cell["early_fill_opportunity_bp"])
        f5_rate = float(cell["f5_lock_rate"])

        if rec_mode == "maker_then_sweep":
            exit_exp, exit_lcb, exit_ucb = maker_exp, maker_lcb, maker_ucb
        else:
            exit_exp, exit_lcb, exit_ucb = taker_exp, taker_lcb, taker_ucb

        total_bp = entry_cost_bp + exit_exp + self.fee_bp
        total_ucb_bp = entry_cost_bp + exit_ucb + self.fee_bp
        return {
            "entry_cost_bp": float(entry_cost_bp),
            "entry_book_group_key": entry_group_key,
            "exit_expected_cost_bp": float(exit_exp),
            "exit_cost_lcb_bp": float(exit_lcb),
            "exit_cost_ucb_bp": float(exit_ucb),
            "exit_maker_fill_prob": cell_fill_prob if rec_mode == "maker_then_sweep" else 0.0,
            "nofill_adverse_drift_bp": nofill_adv,
            "early_fill_opportunity_bp": early_opp,
            "recommended_exit_mode": rec_mode,
            "total_roundtrip_cost_bp": float(total_bp),
            "total_roundtrip_cost_ucb_bp": float(total_ucb_bp),
            "lot_rejected": False,
            "ticket_bucket": ticket_bucket,
            "requested_horizon": str(horizon).strip(),
            "calibration_horizon_used": eff_horizon,
            "horizon_fallback_applied": bool(from_3m),
            "calibration_cell_key": cell_key,
            "drift_bin": drift_bin,
            "calibration_fallback_level": fb_level,
            "calibration_shrinkage_weight": float(shrink_w),
            "f5_lock_rate": f5_rate,
            "fee_bp": self.fee_bp,
            "maker_exit_expected_cost_bp": maker_exp,
            "taker_exit_expected_cost_bp": taker_exp,
        }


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
    out: dict[str, Any] = {
        "cost_est_bp": c_est,
        "cost_ucb_bp": c_ucb,
        "exec_mode": str(resp["recommended_exit_mode"]),
        "lot_rejected": bool(resp.get("lot_rejected", False)),
        "nofill_adverse_drift_bp": float(resp.get("nofill_adverse_drift_bp", 0.0)),
    }
    if "calibration_fallback_level" in resp:
        out["calibration_fallback_level"] = str(resp["calibration_fallback_level"])
    for opt_k in ("ticket_bucket", "calibration_horizon_used"):
        if opt_k in resp:
            out[opt_k] = str(resp[opt_k])
    if "horizon_fallback_applied" in resp:
        out["horizon_fallback_applied"] = bool(resp["horizon_fallback_applied"])
    return out


class TrackBConditionalCostAdapter:
    """包装任意轨 B AsymmetricExecCostModel 或标定表 JSON，透传 cond_state 并校验联合输出不变量。"""

    def __init__(
        self,
        track_b_model: CostModelInterface,
        *,
        calibration_meta: Mapping[str, Any] | None = None,
        book_group_count: int = 0,
    ) -> None:
        self._model = track_b_model
        self._calibration_meta = None if calibration_meta is None else dict(calibration_meta)
        self._group_count = int(book_group_count)

    @property
    def calibration_meta(self) -> dict[str, Any] | None:
        return None if self._calibration_meta is None else dict(self._calibration_meta)

    @property
    def group_count(self) -> int:
        return self._group_count

    @classmethod
    def from_calibration_json(
        cls,
        path: str | Path,
        *,
        book_json_path: str | Path | None = None,
        entry_cost_model: LegacyV2FlatTakerCostModel | None = None,
        fee_bp: float = FEE_BP,
        tick_size_rmb: float = 0.01,
        diagnostic_3m_se_floor_bp: float = DEFAULT_3M_SE_FLOOR_BP,
        enforce_warmup_firewall: bool = True,
        warmup_cutoff_date: str = WARMUP_CUTOFF_DATE,
    ) -> TrackBConditionalCostAdapter:
        """加载轨 B calibrate_w3_asymmetric_exec.py 产出的 conditional_exit_calibration.v1 标定表。"""
        cal_doc = json.loads(Path(path).read_text(encoding="utf-8"))
        eff_entry = entry_cost_model
        if eff_entry is None and book_json_path is not None:
            eff_entry = LegacyV2FlatTakerCostModel.from_book_json_path(
                book_json_path, fee_bp=fee_bp, tick_size_rmb=tick_size_rmb,
            )
        inner = _TrackBCalibrationJsonCostModel(
            cal_doc,
            entry_cost_model=eff_entry,
            fee_bp=fee_bp,
            tick_size_rmb=tick_size_rmb,
            diagnostic_3m_se_floor_bp=diagnostic_3m_se_floor_bp,
            enforce_warmup_firewall=enforce_warmup_firewall,
            warmup_cutoff_date=warmup_cutoff_date,
        )
        return cls(
            inner,
            calibration_meta=inner.calibration_meta,
            book_group_count=inner.group_count,
        )

    @classmethod
    def from_json(cls, path: str | Path, **kwargs: Any) -> TrackBConditionalCostAdapter:
        """from_calibration_json 的兼容别名。"""
        return cls.from_calibration_json(path, **kwargs)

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
        self._extra_sweep: dict[tuple[str, str], np.ndarray] = {}  # (group, side) -> 相对 half_spread 附加扫单冲击

        groups = book_doc.get("groups", {})
        if not groups:
            raise ValueError("book.json 缺少 groups 数据")
        for g_key, entry in groups.items():
            cols = list(entry["columns"])
            vals = np.asarray(entry["values"], dtype=np.float64)
            cmap = {c: i for i, c in enumerate(cols)}
            if "book.half_spread" in cmap and "book.valid" in cmap:
                bv = vals[:, cmap["book.valid"]]
                hs_raw = vals[:, cmap["book.half_spread"]]
                hs = np.divide(
                    hs_raw,
                    bv * self.scale,
                    out=np.full(self.n_bins, np.nan),
                    where=(bv > 0) & (hs_raw > 0),
                )
            else:
                hs = vals[:, cmap["book.half_spread_bp"]]
            hs_filled = self._ffill_bfill(hs, default=5.0)
            self._half_spread[g_key] = hs_filled
            for side in ("buy", "sell"):
                mat = np.full((self.n_bins, len(self.q_yuan)), np.nan, dtype=np.float64)
                for q_i, q_val in enumerate(self.q_yuan.tolist()):
                    if f"{side}.cost.{q_i}" in cmap and f"{side}.count.{q_i}" in cmap:
                        cnt = vals[:, cmap[f"{side}.count.{q_i}"]]
                        c_raw = vals[:, cmap[f"{side}.cost.{q_i}"]]
                        mat[:, q_i] = np.divide(
                            c_raw,
                            cnt * self.scale,
                            out=np.full(self.n_bins, np.nan),
                            where=(cnt > 0) & (c_raw > 0),
                        )
                    elif f"{side}.impact_bp.{int(q_val)}" in cmap:
                        mat[:, q_i] = vals[:, cmap[f"{side}.impact_bp.{int(q_val)}"]]
                extra = np.zeros_like(mat)
                # 保证沿票面档位非递减并分离附加扫单冲击（避免观测量半价差较高时抹平池间深度差）
                for b_i in range(self.n_bins):
                    row = mat[b_i]
                    hs_b = float(hs_filled[b_i])
                    fin = np.flatnonzero(np.isfinite(row))
                    if len(fin) == 0:
                        mat[b_i] = hs_b
                    else:
                        filled = np.interp(np.arange(len(row)), fin, row[fin])
                        mat[b_i] = np.maximum.accumulate(np.maximum(hs_b, filled))
                    extra[b_i] = np.maximum.accumulate(np.maximum(0.0, mat[b_i] - hs_b))
                self._impact[(g_key, side)] = mat
                self._extra_sweep[(g_key, side)] = extra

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
        l2_depth_rmb: float | None = None,
    ) -> float:
        """半价差（含 0.5-tick 地板与分组先验）叠加单调插值的附加十档扫单冲击。"""
        tick_floor_hs = 0.5 * self.tick_size_rmb / max(float(pre_mid), 0.1) * 1e4
        book_hs = float(self._half_spread[group_key][bin_idx])
        obs_hs = max(0.5 * max(float(spread_bp), 0.0), book_hs, tick_floor_hs)
        q_ext = np.concatenate(([0.0], self.q_yuan))
        extra_row = self._extra_sweep[(group_key, side)][bin_idx]
        extra_ext = np.concatenate(([0.0], extra_row))
        q_clamped = max(0.0, float(order_rmb))
        if q_clamped <= float(q_ext[-1]):
            extra_bp = float(np.interp(q_clamped, q_ext, extra_ext))
        else:
            slope = max(0.0, float(extra_ext[-1] - extra_ext[-2]) / float(q_ext[-1] - q_ext[-2]))
            extra_bp = float(extra_ext[-1] + slope * (q_clamped - float(q_ext[-1])))
        if l2_depth_rmb is not None and math.isfinite(l2_depth_rmb) and l2_depth_rmb > 0.0:
            safe_cap = 0.25 * float(l2_depth_rmb)
            if q_clamped > safe_cap:
                extra_bp *= q_clamped / safe_cap
        return float(obs_hs + extra_bp)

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


def _weighted_benchmark_drift_by_index(
    mask: np.ndarray,
    ord_arr: np.ndarray,
    bm_drift: np.ndarray,
    bm_id_arr: np.ndarray,
) -> dict[str, float]:
    out: dict[str, float] = {}
    if not np.any(mask):
        return out
    bm_sub = bm_id_arr[mask]
    ord_sub = ord_arr[mask]
    dr_sub = bm_drift[mask]
    for bm_key in sorted(set(bm_sub.tolist())):
        if bm_key == "UNMAPPED":
            continue
        sel = bm_sub == bm_key
        w_sum = float(np.sum(ord_sub[sel]))
        if w_sum > 0.0:
            out[str(bm_key)] = float(np.sum(ord_sub[sel] * dr_sub[sel]) / w_sum)
    return out


def _build_d1_side_metrics(
    mask: np.ndarray,
    *,
    ord_arr: np.ndarray,
    eff_gross: np.ndarray,
    eff_cost: np.ndarray,
    eff_net: np.ndarray,
    f5_mask: np.ndarray,
    f5_row_bp: np.ndarray,
    bm_drift: np.ndarray,
    bm_id_arr: np.ndarray,
    d_arr: np.ndarray | None,
) -> dict[str, Any]:
    cnt = int(np.sum(mask))
    if cnt == 0:
        return {
            "trade_count": 0,
            "notional_rmb": 0.0,
            "gross_pnl_bp": 0.0,
            "cost_bp": 0.0,
            "net_pnl_bp": 0.0,
            "gross_pnl_rmb": 0.0,
            "cost_rmb": 0.0,
            "net_pnl_rmb": 0.0,
            "f5_locked_count": 0,
            "f5_locked_notional_rmb": 0.0,
            "f5_pnl_rmb": 0.0,
            "f5_pnl_contrib_bp": 0.0,
            "f5_mean_pnl_bp": 0.0,
            "non_f5_net_pnl_rmb": 0.0,
            "non_f5_net_pnl_bp": 0.0,
            "window_matched_benchmark_drift_bp": 0.0,
            "window_benchmark_drift_by_index_bp": {},
            "active_days": 0,
        }

    notional = float(np.sum(ord_arr[mask]))
    gross_rmb = float(np.sum(ord_arr[mask] * eff_gross[mask] * 1e-4))
    cost_rmb = float(np.sum(ord_arr[mask] * eff_cost[mask] * 1e-4))
    net_rmb = float(np.sum(ord_arr[mask] * eff_net[mask] * 1e-4))
    inv_n = (1e4 / notional) if notional > 0.0 else 0.0

    m_f5 = mask & f5_mask
    m_non = mask & (~f5_mask)
    f5_cnt = int(np.sum(m_f5))
    f5_notional = float(np.sum(ord_arr[m_f5])) if f5_cnt > 0 else 0.0
    f5_pnl_rmb = float(np.sum(ord_arr[m_f5] * f5_row_bp[m_f5] * 1e-4)) if f5_cnt > 0 else 0.0
    non_f5_notional = float(np.sum(ord_arr[m_non])) if np.any(m_non) else 0.0
    non_f5_net_rmb = float(np.sum(ord_arr[m_non] * eff_net[m_non] * 1e-4)) if np.any(m_non) else 0.0
    bm_weighted = float(np.sum(ord_arr[mask] * bm_drift[mask]) / notional) if notional > 0.0 else 0.0
    bm_by_idx = _weighted_benchmark_drift_by_index(mask, ord_arr, bm_drift, bm_id_arr)
    active_days = int(len(set(d_arr[mask].tolist()))) if d_arr is not None else 0

    return {
        "trade_count": cnt,
        "notional_rmb": notional,
        "gross_pnl_bp": float(gross_rmb * inv_n),
        "cost_bp": float(cost_rmb * inv_n),
        "net_pnl_bp": float(net_rmb * inv_n),
        "gross_pnl_rmb": gross_rmb,
        "cost_rmb": cost_rmb,
        "net_pnl_rmb": net_rmb,
        "f5_locked_count": f5_cnt,
        "f5_locked_notional_rmb": f5_notional,
        "f5_pnl_rmb": f5_pnl_rmb,
        "f5_pnl_contrib_bp": float(f5_pnl_rmb * inv_n),
        "f5_mean_pnl_bp": float(f5_pnl_rmb / f5_notional * 1e4) if f5_notional > 0.0 else 0.0,
        "non_f5_net_pnl_rmb": non_f5_net_rmb,
        "non_f5_net_pnl_bp": float(non_f5_net_rmb / non_f5_notional * 1e4) if non_f5_notional > 0.0 else 0.0,
        "window_matched_benchmark_drift_bp": bm_weighted,
        "window_benchmark_drift_by_index_bp": bm_by_idx,
        "active_days": active_days,
    }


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
    gross_pnl_bp: np.ndarray | None = None,
    cost_bp: np.ndarray | None = None,
    net_pnl_bp: np.ndarray | None = None,
    is_f5_locked: Sequence[bool] | np.ndarray | None = None,
    f5_pnl_bp: np.ndarray | None = None,
    window_benchmark_drift_bp: np.ndarray | None = None,
    benchmark_id: Sequence[str] | np.ndarray | None = None,
    entered_mask: Sequence[bool] | np.ndarray | None = None,
) -> dict[str, dict[str, Any]]:
    """原生输出全部 7 大强制底仓切片及波次 2 D1 分侧/F5/宽基漂移拆账，绝不预过滤 CSI2000/NON_INDEX_LIQUID。"""
    ps_arr = np.asarray([str(x).strip().upper() for x in pool_slice], dtype=object)
    net_arr = np.asarray(net_edge_lcb_bp, dtype=np.float64)
    ord_arr = np.asarray(suggested_order_rmb, dtype=np.float64)
    s_norm_list: list[str] = []
    for raw_s in side:
        key_s = _SIDE_NORMALIZATION.get(str(raw_s).strip().lower())
        if key_s is None:
            raise ValueError(f"非法方向取值: {raw_s!r}")
        s_norm_list.append(key_s)
    s_arr = np.asarray(s_norm_list, dtype=object)
    reg_arr = np.asarray([str(x) for x in regime_source], dtype=object)
    cb_mask = np.asarray(custom_basket_mask, dtype=bool)
    n = len(ps_arr)
    if any(len(a) != n for a in (net_arr, ord_arr, s_arr, reg_arr, cb_mask)):
        raise ValueError("attribute_seven_universe_slices 输入数组长度不一致")

    for opt_name, opt_val in (
        ("csi1800_mask", csi1800_mask),
        ("dates", dates),
        ("gross_pnl_bp", gross_pnl_bp),
        ("cost_bp", cost_bp),
        ("net_pnl_bp", net_pnl_bp),
        ("is_f5_locked", is_f5_locked),
        ("f5_pnl_bp", f5_pnl_bp),
        ("window_benchmark_drift_bp", window_benchmark_drift_bp),
        ("benchmark_id", benchmark_id),
        ("entered_mask", entered_mask),
    ):
        if opt_val is not None and len(opt_val) != n:
            raise ValueError(f"attribute_seven_universe_slices 可选参数 {opt_name} 长度不匹配: {len(opt_val)} != {n}")

    if gross_pnl_bp is not None and cost_bp is not None:
        eff_gross = np.asarray(gross_pnl_bp, dtype=np.float64)
        eff_cost = np.asarray(cost_bp, dtype=np.float64)
        eff_net = np.asarray(net_pnl_bp, dtype=np.float64) if net_pnl_bp is not None else (eff_gross - eff_cost)
    elif cost_bp is not None:
        eff_cost = np.asarray(cost_bp, dtype=np.float64)
        eff_net = np.asarray(net_pnl_bp, dtype=np.float64) if net_pnl_bp is not None else net_arr
        eff_gross = eff_net + eff_cost
    elif gross_pnl_bp is not None:
        eff_gross = np.asarray(gross_pnl_bp, dtype=np.float64)
        eff_net = np.asarray(net_pnl_bp, dtype=np.float64) if net_pnl_bp is not None else net_arr
        eff_cost = eff_gross - eff_net
    else:
        eff_net = np.asarray(net_pnl_bp, dtype=np.float64) if net_pnl_bp is not None else net_arr
        eff_cost = np.zeros(n, dtype=np.float64)
        eff_gross = eff_net.copy()

    f5_mask = np.zeros(n, dtype=bool) if is_f5_locked is None else np.asarray(is_f5_locked, dtype=bool)
    f5_row_bp = np.where(
        f5_mask,
        np.asarray(f5_pnl_bp, dtype=np.float64) if f5_pnl_bp is not None else eff_net,
        0.0,
    )
    bm_drift = (
        np.zeros(n, dtype=np.float64)
        if window_benchmark_drift_bp is None
        else np.asarray(window_benchmark_drift_bp, dtype=np.float64)
    )
    if benchmark_id is not None:
        bm_id_arr = np.asarray([str(x) for x in benchmark_id], dtype=object)
    else:
        bm_id_arr = np.asarray([POOL_TO_BENCHMARK.get(str(p), "UNMAPPED") for p in ps_arr.tolist()], dtype=object)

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
    ent_arr = (
        np.asarray(entered_mask, dtype=bool)
        if entered_mask is not None
        else (np.isfinite(net_arr) & (net_arr > 0.0))
    )

    out: dict[str, dict[str, Any]] = {}
    for sl_name in MANDATORY_UNIVERSE_SLICES:
        m = slice_masks[sl_name]
        n_cand = int(np.sum(m))
        pos = m & ent_arr & (ord_arr > 0.0)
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
            slice_bm_drift = float(np.sum(ord_arr[pos] * bm_drift[pos]) / tot_notional) if tot_notional > 0.0 else 0.0
        else:
            tot_notional = 0.0
            expected_net_rmb = 0.0
            weighted_net_bp = 0.0
            n_buy = n_sell = n_grid = n_wake = active_days = 0
            slice_bm_drift = 0.0

        buy_metrics = _build_d1_side_metrics(
            pos & (s_arr == "buy"),
            ord_arr=ord_arr,
            eff_gross=eff_gross,
            eff_cost=eff_cost,
            eff_net=eff_net,
            f5_mask=f5_mask,
            f5_row_bp=f5_row_bp,
            bm_drift=bm_drift,
            bm_id_arr=bm_id_arr,
            d_arr=d_arr,
        )
        sell_metrics = _build_d1_side_metrics(
            pos & (s_arr == "sell"),
            ord_arr=ord_arr,
            eff_gross=eff_gross,
            eff_cost=eff_cost,
            eff_net=eff_net,
            f5_mask=f5_mask,
            f5_row_bp=f5_row_bp,
            bm_drift=bm_drift,
            bm_id_arr=bm_id_arr,
            d_arr=d_arr,
        )
        slice_bm_by_idx = _weighted_benchmark_drift_by_index(pos, ord_arr, bm_drift, bm_id_arr)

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
            "by_side": {
                "buy_first": buy_metrics,
                "sell_first": sell_metrics,
            },
            "d1_drift_f5_decomposition": {
                "common_upward_drift_net_bp": 0.5 * (buy_metrics["net_pnl_bp"] - sell_metrics["net_pnl_bp"]),
                "common_upward_drift_gross_bp": 0.5 * (buy_metrics["gross_pnl_bp"] - sell_metrics["gross_pnl_bp"]),
                "half_paired_net_bp": 0.5 * (buy_metrics["net_pnl_bp"] + sell_metrics["net_pnl_bp"]),
                "cost_asymmetry_bp": buy_metrics["cost_bp"] - sell_metrics["cost_bp"],
                "buy_first_f5_pnl_contrib_bp": buy_metrics["f5_pnl_contrib_bp"],
                "sell_first_f5_pnl_contrib_bp": sell_metrics["f5_pnl_contrib_bp"],
                "common_upward_drift_ex_f5_bp": 0.5 * (buy_metrics["non_f5_net_pnl_bp"] - sell_metrics["non_f5_net_pnl_bp"]),
                "window_matched_benchmark_drift_bp": slice_bm_drift,
                "window_benchmark_drift_by_index_bp": slice_bm_by_idx,
            },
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
