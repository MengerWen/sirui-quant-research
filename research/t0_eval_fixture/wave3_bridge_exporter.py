"""波次 3 轨 A 双市（XSHE/XSHG）正交新因子工厂、因果期限 Beta 与纯前向桥接导出器。

核心设计：
1. 严格遵守 P7 预热期标签硬防火墙：
   - `run_warmup_factor_screening_market` 仅加载并评估 `<= '2024-06-28'`（117 预热日），
     硬断言 `oof_label_days_touched == 0`，记录 `warmup_dates_sha256` 与 `max|corr| < 0.70` 正交矩阵；
   - `export_wave3_pure_causal_bridge_market` 物理零标签路径（零 Y 读取、零 LightGBM 拟合），
     仅物化 425 日（`<= '2025-09-30'`）纯前向因果 `X_t` 分片。
2. 零 SQL 盘活 `wangly` 独有 130 列沪市/深市扩展特征（80 个股 + 48 市场 + 2 行业），
   全部通过 `dev_catalog.materialize_truncated_parquet_slice` 与 `DevSealedCatalog.read_parquet` 隔离读取。
3. 新增四大正交机制族（12 个分钟级纯因果特征）与 `[T-20, T-1]` 宽基匹配期限 `beta_h`：
   - 族 1：跨股票行业/概念全谱 LOO 领滞溢出矩阵（覆盖中证 2000 中小盘补涨滞后）；
   - 族 2：跨连续截点大单/主动流累积持久度 vs 单次脉冲；
   - 族 3：冲击后盘口/量能回补弹性；
   - 族 4：大盘急跌/逼空与波动率状态交互项。
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import gc
from hashlib import sha256
import json
import math
import multiprocessing as mp
from multiprocessing import shared_memory
import os
from pathlib import Path
import shutil
import time
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    materialize_truncated_parquet_slice,
    scan_ast_raw_parquet_violations,
)
from .eval_kernel import compute_clean_label, eval_kernel_sha256
from .execution import END, START, dev
from .experiment import _open_native_collection
from .inputs import PILOT, ROOT, bars_for, calendar, daily_bytes, read_bytes, verify
from .stages234 import _load_pit_industries, _load_pit_pools, barra_residualize_day
from .terrain import CLOCK, POOLS, decode_l2
from .track_c_xshe import (
    CLOCK_NS,
    FUTURES_1M_DELIVERY_LAG_NS,
    GRID_18_INDICES,
    GRID_18_SLOT_KEYS,
    IDX_1301,
    IDX_1456,
    LIMIT_EPS,
    POOL_TO_IDX,
    _barra_residualize_day_matrix,
    _centered_rank_1d,
    _limit_blas_threads,
    _load_futures_intraday_1m,
    _log_stage_progress,
    _malloc_trim,
    _open_shm_untracked,
    _read_linux_vm_hwm_mb,
    _select_pilot_gate_days,
    assert_frozen_identities,
    compute_ex_ante_grid18_vol20_15m_prior,
    precompute_f5_cross_day_tables,
)
from .wave2_c_bridge_exporter import (
    BETA_20D_CLIP_HIGH,
    BETA_20D_CLIP_LOW,
    BETA_20D_FALLBACK,
    BETA_20D_MIN_OBS,
    BETA_20D_WINDOW,
    _maybe_constrain_worker_io,
    _mp_forkserver_ctx,
    _publish_staged_file,
    _write_json_atomic,
    compute_overnight_gap_barra_resid_day,
    compute_rolling_beta_20d_mkt,
    compute_xshe_mkt_daily_return,
    write_parquet_zstd,
)
from .wave3_factor_factory import (
    DEFAULT_CLONE_DROP_ABS_CORR,
    DEFAULT_FDR_Q_THRESHOLD,
    DEFAULT_HAZARD_MIN_AUC,
    DEFAULT_HAZARD_RESCUE_MIN_DELTA_AUC,
    DEFAULT_HAZARD_RESCUE_MIN_DELTA_LIFT,
    DEFAULT_HAZARD_RESCUE_MIN_AUC,
    DEFAULT_HAZARD_RESCUE_MIN_LIFT,
    DEFAULT_MAX_ABS_PAIRWISE_CORR,
    DEFAULT_MIN_ABS_T,
    DEFAULT_ORTH_CHECK_MIN_ABS_CORR,
    DEFAULT_RESID_FDR_Q_THRESHOLD,
    DEFAULT_RESID_MIN_ABS_T,
    EXPECTED_WARMUP_DAYS,
    FUTURES_LAG1_OFFSET_NS,
    OOF_FIRST_DATE,
    PANEL_V2_EARLIEST_CUTOFF_NS,
    SUPPORTED_MARKETS,
    Stage0MarketHalfSpreadTable,
    UNLOCK_NS_AUCTION_0925,
    UNLOCK_NS_OPEN5M_0935_PLUS5S,
    UNLOCK_NS_PREV_DAY,
    W3_COLUMN_UNLOCK_AUDIT_NOTES,
    WARMUP_CUTOFF_DATE,
    WAVE3_EVAL_HORIZONS,
    align_wave3_minute_features_to_decisions,
    apply_wave3_feature_availability_gate,
    assert_phase1_warmup_label_firewall,
    build_wave3_column_unlock_ns_map,
    column_unlock_ns_map,
    exit_minute_for_horizon_w3,
    fold_admission_fn,
    resolve_wave3_column_unlock_ns,
    screen_warmup_orthogonal_factors,
)

W3_BRIDGE_SUMMARY_SCHEMA = "t0fp.wave3.track_a_bridge_summary.v1"
W3_RAW130_SIDECAR_SUMMARY_SCHEMA = "t0fp.wave3.track_a_raw130_sidecar_summary.v1"
W3_COLUMN_UNLOCK_MANIFEST_SCHEMA = "t0fp.wave3.column_unlock_manifest.v1"
W3_D130_MANIFEST_SCHEMA = "t0fp.wave3.wangly_130col_dev_sealed_manifest.v1"

BETA_H_COLS: tuple[str, ...] = tuple(f"beta_h_{h}" for h in WAVE3_EVAL_HORIZONS)
BETA_H_SHRINK_K: dict[str, float] = {
    "3m": 20.0,
    "5m": 20.0,
    "15m": 10.0,
    "30m": 10.0,
    "60m": 5.0,
    "session_end": 5.0,
}

# 10 个按解锁时钟严密分级的 wangly 130 列经济族复合特征
# （凡族内含任意 09:30-09:35 观测或 09:35 确认状态变体者，一律保守锁定在 09:35:05 解锁，杜绝 09:31 与同秒 09:35 前视）
D130_COMPOSITE_BY_UNLOCK: tuple[tuple[str, int, tuple[str, ...]], ...] = (
    (
        "le_prev_day_0ns",
        UNLOCK_NS_PREV_DAY,
        (
            "w3_d130_activity_attention_grain_t1",
            "w3_d130_capacity_float_tick_t1",
            "w3_d130_prev_path_limit_vol_t1",
            "w3_d130_prev_closeauc_conc_t1",
        ),
    ),
    (
        "ge_09:35:05",
        UNLOCK_NS_OPEN5M_0935_PLUS5S,
        (
            "w3_d130_regime_reopen_age_t1",
            "w3_d130_auction_imb_rev_0925",
            "w3_d130_tplusone_gainmass_0935",
            "w3_d130_etf_lead_pressure_0935",
            "w3_d130_ind_liqcommon_0935",
            "w3_d130_mkt_stress_x_stock_vol_0935",
        ),
    ),
)

D130_COMPOSITE_COLS: tuple[str, ...] = tuple(
    col for _, _, cols in D130_COMPOSITE_BY_UNLOCK for col in cols
)
D130_COMPOSITE_UNLOCK_MAP: dict[str, int] = {
    col: clk for _, clk, cols in D130_COMPOSITE_BY_UNLOCK for col in cols
}
D130_COMPOSITE_FAMILY_MAP: dict[str, tuple[str, ...]] = {
    "w3_d130_activity_attention_grain_t1": ("FAM-ACTIVITY-ATTENTION-001", "FAM-ACTIVITY-GRAIN-001"),
    "w3_d130_capacity_float_tick_t1": ("FAM-ACTIVITY-CAPACITY-001", "FAM-FLOAT-SUPPLY-001", "FAM-TICK-DISCRETENESS-001"),
    "w3_d130_prev_path_limit_vol_t1": ("FAM-PREV-PATH-001", "FAM-PREV-LIMIT-001", "FAM-VOL-STATE-001"),
    "w3_d130_regime_reopen_age_t1": ("FAM-REGIME-LISTINGAGE-001", "FAM-REGIME-REOPEN-001", "FAM-EVENT-AGE-001"),
    "w3_d130_prev_closeauc_conc_t1": ("FAM-CLOSE-CONCENTRATION-001", "FAM-CLOSEAUC-RESID-002", "FAM-PREV-CLOSE-001"),
    "w3_d130_auction_imb_rev_0925": ("FAM-AUCTION-IMBALANCE-001", "FAM-AUCTION-REVISION-001"),
    "w3_d130_tplusone_gainmass_0935": ("FAM-TPLUSONE-GAINMASS-001",),
    "w3_d130_etf_lead_pressure_0935": ("FAM-ETF-LEAD-001", "FAM-ETF-PRESSURE-001"),
    "w3_d130_ind_liqcommon_0935": ("FAM-LIQCOMMON-INDUSTRY-002",),
    "w3_d130_mkt_stress_x_stock_vol_0935": (
        "FAM-BREADTH-CONSTRAINT-001",
        "FAM-BREADTH-ONESIDED-001",
        "FAM-BREADTH-SECTOR-001",
        "FAM-LIQUIDITY-COMMON-001",
        "FAM-MARKET-GAP-001",
        "FAM-STYLE-ROTATION-001",
        "FAM-FUT-CURVESTATE-001",
        "FAM-FUT-EXPIRYCLOCK-001",
        "FAM-FUT-OIMIGRATION-001",
        "FAM-FUTLEAD-DOMINANCE-001",
        "FAM-EVENT-CONGESTION-001",
    ),
}

W3_DAILY_PRIOR_FEATURE_COLUMNS: tuple[str, ...] = (
    "beta_20d_mkt",
    *BETA_H_COLS,
    "overnight_gap_barra_resid_bp",
    *D130_COMPOSITE_COLS,
)
W3_DAILY_PRIOR_ALL_COLUMNS: tuple[str, ...] = ("date", "code", *W3_DAILY_PRIOR_FEATURE_COLUMNS)

# 四大正交机制族（12 个分钟级特征）
W3_MINUTE_STOCK_FEATURE_COLUMNS: tuple[str, ...] = (
    # Family 1: cross_stock_sector_lead_lag_spillover_matrix_loo
    "w3_f1_ind_megacap_to_small_spillover_5m_loo_bp",
    "w3_f1_concept_corr_cluster_spillover_5m_loo_bp",
    "w3_f1_sector_smallcap_catchup_gap_15m_loo_bp",
    # Family 2: multi_cutoff_parent_order_persistence_vs_pulse
    "w3_f2_active_flow_persistence_15m_vs_pulse",
    "w3_f2_signed_run_consistency_5m_vs_1m_pulse",
    "w3_f2_cutoff_intensity_persistence_vs_pulse",
    # Family 3: post_shock_15s_60s_book_replenishment_resilience
    "w3_f3_shock_wick_replenishment_resilience_3m",
    "w3_f3_post_shock_vol_absorption_elasticity_5m",
    "w3_f3_volume_recovery_vs_price_decay_5m",
    # Family 4 (stock-only leg)
    "w3_f4_intraday_vol_regime_reversal_interaction",
)
W3_MINUTE_FUTURES_FEATURE_COLUMNS: tuple[str, ...] = (
    # Family 4 (futures-lagged +5s)
    "w3_f4_mkt_crash_beta_overshoot_5m_bp",
    "w3_f4_limit_squeeze_vol_hazard",
)
W3_MINUTE_ALL_FEATURE_COLUMNS: tuple[str, ...] = (
    W3_MINUTE_STOCK_FEATURE_COLUMNS + W3_MINUTE_FUTURES_FEATURE_COLUMNS
)
W3_MINUTE_TIME_COLUMNS: tuple[str, ...] = ("date", "code", "minute_idx", "bar_end_ns", "fut_avail_ns")
W3_MINUTE_ALL_COLUMNS: tuple[str, ...] = W3_MINUTE_TIME_COLUMNS + W3_MINUTE_ALL_FEATURE_COLUMNS

W3_FEATURE_FAMILY_MAP: dict[str, str] = {
    "w3_f1_ind_megacap_to_small_spillover_5m_loo_bp": "cross_stock_sector_lead_lag_spillover_matrix_loo",
    "w3_f1_concept_corr_cluster_spillover_5m_loo_bp": "cross_stock_sector_lead_lag_spillover_matrix_loo",
    "w3_f1_sector_smallcap_catchup_gap_15m_loo_bp": "cross_stock_sector_lead_lag_spillover_matrix_loo",
    "w3_f2_active_flow_persistence_15m_vs_pulse": "multi_cutoff_parent_order_persistence_vs_pulse",
    "w3_f2_signed_run_consistency_5m_vs_1m_pulse": "multi_cutoff_parent_order_persistence_vs_pulse",
    "w3_f2_cutoff_intensity_persistence_vs_pulse": "multi_cutoff_parent_order_persistence_vs_pulse",
    "w3_f3_shock_wick_replenishment_resilience_3m": "post_shock_15s_60s_book_replenishment_resilience",
    "w3_f3_post_shock_vol_absorption_elasticity_5m": "post_shock_15s_60s_book_replenishment_resilience",
    "w3_f3_volume_recovery_vs_price_decay_5m": "post_shock_15s_60s_book_replenishment_resilience",
    "w3_f4_mkt_crash_beta_overshoot_5m_bp": "market_crash_squeeze_vol_regime_interactions",
    "w3_f4_intraday_vol_regime_reversal_interaction": "market_crash_squeeze_vol_regime_interactions",
    "w3_f4_limit_squeeze_vol_hazard": "market_crash_squeeze_vol_regime_interactions",
    **{c: "wangly_130col_d24_composites" for c in D130_COMPOSITE_COLS},
}

W3_FEATURE_ROLE_MAP: dict[str, str] = {
    "w3_f4_limit_squeeze_vol_hazard": "hazard",
}

W3_DAILY_PRIORS_ARROW_SCHEMA = pa.schema([
    pa.field("date", pa.string()),
    pa.field("code", pa.string()),
    *[pa.field(col, pa.float32()) for col in W3_DAILY_PRIOR_FEATURE_COLUMNS],
])

W3_MINUTE_FEATURES_ARROW_SCHEMA = pa.schema([
    pa.field("date", pa.string()),
    pa.field("code", pa.string()),
    pa.field("minute_idx", pa.uint8()),
    pa.field("bar_end_ns", pa.int64()),
    pa.field("fut_avail_ns", pa.int64()),
    *[pa.field(col, pa.float32()) for col in W3_MINUTE_ALL_FEATURE_COLUMNS],
])

# 各分钟特征按滞后窗严格禁用的午休/开盘分钟集合
BLOCKED_3M = frozenset(range(0, 3)) | frozenset(range(120, 123))
BLOCKED_5M = frozenset(range(0, 5)) | frozenset(range(120, 125))
BLOCKED_15M = frozenset(range(0, 15)) | frozenset(range(120, 135))

# 88 截点 L2 分钟索引映射（用于 XSHE 截点强度持久度）
from .terrain import CUTOFF as _L2_CUTOFF_MIN  # noqa: E402
_L2_EXACT_MIN_POS = np.searchsorted(CLOCK, _L2_CUTOFF_MIN)
_L2_MIN_TO_IDX = np.searchsorted(_L2_CUTOFF_MIN, CLOCK, side="right") - 1

DEFAULT_W3_S3_MAX_BYTES = 350_000_000_000  # 70% of 500 GB quota
DEFAULT_W3_SPEED_GATE_CEILING_SECONDS = 1800.0
DEFAULT_W3_MEMORY_CEILING_GIB = 65.0

_CONCEPT_PEER_K = 15
_CONCEPT_MIN_CORR = 0.30
_CONCEPT_MIN_DAYS = 12


def lunch_safe_blocked_minutes(lag: int) -> frozenset[int]:
    """返回滞后 `lag` 分钟严格禁用索引集合（早盘 `0..lag-1` 与午后 `120..120+lag-1`）。"""
    lg = int(lag)
    if lg <= 0:
        return frozenset()
    return frozenset(range(0, min(lg, 120))) | frozenset(range(120, min(120 + lg, 240)))


def lunch_safe_return_bp(
    close_240: np.ndarray,
    c_ok_240: np.ndarray,
    lag: int,
    *,
    clip_bp: float = 3000.0,
) -> np.ndarray:
    """严格跨午休隔离的 `lag` 分钟收益率（bp）；禁区与缺失端点硬置 `np.nan`。"""
    c = np.asarray(close_240, dtype=np.float64)
    ok = np.asarray(c_ok_240, dtype=bool) & np.isfinite(c) & (c > 0.0)
    n_sub = c.shape[0]
    out = np.full((n_sub, 240), np.nan, dtype=np.float64)
    lg = int(lag)
    if lg <= 0 or lg >= 120:
        return out
    # 上午有效区间 [lg, 119]
    am_ok = ok[:, lg:120] & ok[:, 0 : 120 - lg]
    am_ret = np.where(am_ok, 1e4 * (c[:, lg:120] / np.maximum(c[:, 0 : 120 - lg], 1e-6) - 1.0), np.nan)
    out[:, lg:120] = np.clip(am_ret, -clip_bp, clip_bp)
    # 下午有效区间 [120 + lg, 239]（绝对不跨 11:30–13:00）
    pm_ok = ok[:, 120 + lg : 240] & ok[:, 120 : 240 - lg]
    pm_ret = np.where(pm_ok, 1e4 * (c[:, 120 + lg : 240] / np.maximum(c[:, 120 : 240 - lg], 1e-6) - 1.0), np.nan)
    out[:, 120 + lg : 240] = np.clip(pm_ret, -clip_bp, clip_bp)
    return out


def _sample_intraday_horizon_pairs_no_lunch(horizon_key: str) -> tuple[np.ndarray, np.ndarray]:
    """返回单日内严格不跨午休的 `(entry_min, exit_min)` 非重叠采样对。"""
    if horizon_key == "session_end":
        return np.array([4, 124], dtype=np.int32), np.array([118, IDX_1456], dtype=np.int32)
    step = {"3m": 3, "5m": 5, "15m": 15, "30m": 30, "60m": 60}[horizon_key]
    am_st = np.arange(0, 119 - step + 1, step, dtype=np.int32)
    pm_st = np.arange(120, IDX_1456 - step + 1, step, dtype=np.int32)
    st = np.concatenate([am_st, pm_st])
    return st, st + step


def compute_rolling_intraday_horizon_betas(
    *,
    close_1m: np.ndarray,         # (n_days, n_codes, 240)
    pool_idx: np.ndarray,         # (n_days, n_codes) int32 (0=300->IF, 1=500->IC, >=2->IM)
    fut_close_1m_bp: np.ndarray,  # (n_days, 3, 240) float64 — futures 1m cumulative return or 1m step ret_bp
    beta_20d_mkt: np.ndarray,     # (n_days, n_codes) float32/float64 (strictly <= T-1 prior anchor)
    window: int = BETA_20D_WINDOW,
    min_obs: int = 12,
    clip_low: float = BETA_20D_CLIP_LOW,
    clip_high: float = BETA_20D_CLIP_HIGH,
    var_floor: float = 1e-4,
) -> dict[str, np.ndarray]:
    """计算严格 `[T-20, T-1]` 日内同期限 `h` 收益相对宽基匹配期指的因果收缩 `beta_h`。

    输入 `fut_close_1m_bp` 为 `(n_days, 3, 240)` 的 1m 步长收益（bp），
    函数内部按 `(1 + r/1e4)` 在各交易节内无跨午休累乘还原相对价格指数计算精确 `h` 期限收益。
    绝不使用当日 `t` 任何数据，先验收缩锚为 `beta_20d_mkt[t, c]`。
    """
    n_days, n_codes, _ = close_1m.shape
    if pool_idx.shape != (n_days, n_codes) or fut_close_1m_bp.shape != (n_days, 3, 240):
        raise ValueError("compute_rolling_intraday_horizon_betas 输入形状不一致")
    anchor = np.clip(
        np.where(np.isfinite(beta_20d_mkt), np.asarray(beta_20d_mkt, dtype=np.float64), BETA_20D_FALLBACK),
        clip_low,
        clip_high,
    )

    # 在上午/下午各自区间独立复利构造期货相对价指数（严格零跨午休）
    f_step = np.clip(np.nan_to_num(np.asarray(fut_close_1m_bp, dtype=np.float64), nan=0.0), -1000.0, 1000.0)
    f_lvl = np.ones((n_days, 3, 240), dtype=np.float64)
    f_lvl[:, :, :120] = np.cumprod(1.0 + f_step[:, :, :120] * 1e-4, axis=2)
    f_lvl[:, :, 120:] = np.cumprod(1.0 + f_step[:, :, 120:] * 1e-4, axis=2)

    out: dict[str, np.ndarray] = {}
    for h_key in WAVE3_EVAL_HORIZONS:
        st_idx, en_idx = _sample_intraday_horizon_pairs_no_lunch(h_key)
        k_shrink = float(BETA_H_SHRINK_K[h_key])
        b_mat = anchor.astype(np.float32).copy()

        # 逐日计算充分统计量 (n_obs, sum_x, sum_y, sum_xx, sum_xy)
        d_n = np.zeros((n_days, n_codes), dtype=np.float64)
        d_sx = np.zeros((n_days, n_codes), dtype=np.float64)
        d_sy = np.zeros((n_days, n_codes), dtype=np.float64)
        d_sxx = np.zeros((n_days, n_codes), dtype=np.float64)
        d_sxy = np.zeros((n_days, n_codes), dtype=np.float64)

        for t_i in range(n_days):
            c_en = close_1m[t_i][:, en_idx].astype(np.float64)
            c_st = close_1m[t_i][:, st_idx].astype(np.float64)
            ok = np.isfinite(c_en) & (c_en > 0.0) & np.isfinite(c_st) & (c_st > 0.0)
            y_bp = np.where(ok, np.clip(1e4 * (c_en / np.maximum(c_st, 1e-6) - 1.0), -2000.0, 2000.0), 0.0)

            fx_all = 1e4 * (f_lvl[t_i][:, en_idx] / np.maximum(f_lvl[t_i][:, st_idx], 1e-9) - 1.0)
            fx_all = np.clip(np.nan_to_num(fx_all, nan=0.0), -2000.0, 2000.0)
            p_t = np.asarray(pool_idx[t_i], dtype=np.int32)
            sym_idx = np.where(p_t == 0, 0, np.where(p_t == 1, 1, 2))
            x_bp = fx_all[sym_idx]

            ok_f = ok.astype(np.float64)
            d_n[t_i] = np.sum(ok_f, axis=1)
            d_sx[t_i] = np.sum(np.where(ok, x_bp, 0.0), axis=1)
            d_sy[t_i] = np.sum(y_bp, axis=1)
            d_sxx[t_i] = np.sum(np.where(ok, x_bp * x_bp, 0.0), axis=1)
            d_sxy[t_i] = np.sum(np.where(ok, x_bp * y_bp, 0.0), axis=1)

        # 前缀和严格取 [max(0, t - window) : t] — 零当日 t 泄漏
        cs_n = np.vstack([np.zeros((1, n_codes)), np.cumsum(d_n, axis=0)])
        cs_sx = np.vstack([np.zeros((1, n_codes)), np.cumsum(d_sx, axis=0)])
        cs_sy = np.vstack([np.zeros((1, n_codes)), np.cumsum(d_sy, axis=0)])
        cs_sxx = np.vstack([np.zeros((1, n_codes)), np.cumsum(d_sxx, axis=0)])
        cs_sxy = np.vstack([np.zeros((1, n_codes)), np.cumsum(d_sxy, axis=0)])

        for t_i in range(1, n_days):
            lo = max(0, t_i - int(window))
            w_n = cs_n[t_i] - cs_n[lo]
            w_sx = cs_sx[t_i] - cs_sx[lo]
            w_sy = cs_sy[t_i] - cs_sy[lo]
            w_sxx = cs_sxx[t_i] - cs_sxx[lo]
            w_sxy = cs_sxy[t_i] - cs_sxy[lo]

            inv_n = np.where(w_n > 0.0, 1.0 / np.maximum(w_n, 1.0), 0.0)
            var_x = np.maximum(0.0, w_sxx - w_sx * w_sx * inv_n)
            cov_xy = w_sxy - w_sx * w_sy * inv_n

            good = (w_n >= float(min_obs)) & (var_x > float(var_floor) * np.maximum(w_n, 1.0))
            raw_b = np.where(good, cov_xy / np.where(good, var_x, 1.0), anchor[t_i])
            raw_b = np.clip(raw_b, clip_low, clip_high)
            shrunk = (w_n * raw_b + k_shrink * anchor[t_i]) / (w_n + k_shrink)
            b_mat[t_i] = np.where(good, np.clip(shrunk, clip_low, clip_high), anchor[t_i]).astype(np.float32)

        out[f"beta_h_{h_key}"] = b_mat
    return out


def compute_causal_concept_peer_weights_day(
    hist_resid_ret: np.ndarray,   # (W, n_codes) strictly [T-20, T-1] daily Barra-resid returns
    hist_valid: np.ndarray,       # (W, n_codes) bool
    ind_codes: np.ndarray,        # (n_codes,) int32
    lag_amount: np.ndarray,       # (n_codes,) float64
    codes: Sequence[str],         # sorted 6-digit codes
    *,
    top_k: int = _CONCEPT_PEER_K,
    min_corr: float = _CONCEPT_MIN_CORR,
    min_days: int = _CONCEPT_MIN_DAYS,
) -> tuple[np.ndarray, np.ndarray]:
    """基于严格 `[T-20, T-1]` 跨行业日度残差收益相关性构造确定性概念/主题联动同伴矩阵。

    屏蔽自身与同申万一级行业股票，仅保留 `corr >= min_corr` 且共同有效日数 `>= min_days` 的前 `top_k`
    跨行业高共振同伴（按 `(-corr, -lag_amount, code)` 确定性打破平局），权重归一为 1。
    """
    w_len, n_codes = hist_resid_ret.shape
    k_eff = min(int(top_k), max(0, n_codes - 1))
    peer_idx = np.full((n_codes, k_eff), -1, dtype=np.int32)
    peer_w = np.zeros((n_codes, k_eff), dtype=np.float32)
    if w_len < min_days or n_codes < 2 or k_eff == 0:
        return peer_idx, peer_w

    ok = np.asarray(hist_valid, dtype=bool) & np.isfinite(hist_resid_ret)
    r = np.where(ok, np.asarray(hist_resid_ret, dtype=np.float64), 0.0)
    cnt = np.sum(ok, axis=0)
    enough = cnt >= int(min_days)
    if int(np.sum(enough)) < 2:
        return peer_idx, peer_w

    # 标准化各股历史残差序列（未有效日置 0），BLAs 矩阵乘积 O(W * N^2) 毫秒级完成
    mean_r = np.sum(r, axis=0) / np.maximum(cnt, 1)
    rc = np.where(ok, r - mean_r[None, :], 0.0)
    norms = np.linalg.norm(rc, axis=0)
    good_col = enough & (norms > 1e-10)
    if int(np.sum(good_col)) < 2:
        return peer_idx, peer_w

    z = np.zeros_like(rc)
    z[:, good_col] = rc[:, good_col] / norms[None, good_col]
    corr_mat = z.T @ z
    ok_f = ok.astype(np.float64)
    joint_cnt = ok_f.T @ ok_f

    ind_arr = np.asarray(ind_codes, dtype=np.int32)
    same_ind = ind_arr[:, None] == ind_arr[None, :]
    # 计算有效共同观测子集（全无缺失股票直接走 BLAS，仅含停牌/缺值股票补做逐对共同日去均值归一）
    partial_idx = np.flatnonzero(good_col & (cnt < w_len))
    if len(partial_idx) > 0:
        for i_raw in partial_idx.tolist():
            both_mat = ok[:, i_raw : i_raw + 1] & ok  # (W, N)
            jc_row = joint_cnt[i_raw]
            mask_p = (~same_ind[i_raw]) & good_col & (jc_row >= float(min_days))
            if not np.any(mask_p):
                continue
            j_idx = np.flatnonzero(mask_p)
            b_j = both_mat[:, j_idx].astype(np.float64)
            n_j = np.maximum(jc_row[j_idx], 1.0)
            ri_vals = np.where(b_j > 0.0, r[:, i_raw : i_raw + 1], 0.0)
            rj_vals = np.where(b_j > 0.0, r[:, j_idx], 0.0)
            mi_j = np.sum(ri_vals, axis=0) / n_j
            mj_j = np.sum(rj_vals, axis=0) / n_j
            di_j = np.where(b_j > 0.0, ri_vals - mi_j[None, :], 0.0)
            dj_j = np.where(b_j > 0.0, rj_vals - mj_j[None, :], 0.0)
            den_j = np.sqrt(np.sum(di_j * di_j, axis=0) * np.sum(dj_j * dj_j, axis=0))
            c_exact = np.divide(np.sum(di_j * dj_j, axis=0), den_j, out=np.zeros(len(j_idx)), where=den_j > 1e-10)
            corr_mat[i_raw, j_idx] = c_exact
            corr_mat[j_idx, i_raw] = c_exact

    valid_pair = (
        (~same_ind)
        & (joint_cnt >= float(min_days))
        & (corr_mat >= float(min_corr))
        & good_col[:, None]
        & good_col[None, :]
    )
    corr_masked = np.where(valid_pair, corr_mat, -1.0)
    amt_arr = np.nan_to_num(np.asarray(lag_amount, dtype=np.float64), nan=0.0)

    # 先按 argpartition 取前 min(3*k_eff, n_codes) 候选再做确定性三元组排序
    cand_m = min(n_codes, max(k_eff * 3, 20))
    for i in range(n_codes):
        row = corr_masked[i]
        hits = np.flatnonzero(row >= float(min_corr))
        if len(hits) == 0:
            continue
        if len(hits) > cand_m:
            sub_ord = np.argpartition(row[hits], -cand_m)[-cand_m:]
            hits = hits[sub_ord]
        # 确定性平局序: (-corr, -lag_amount, code_index)
        ord_h = np.lexsort((hits, -amt_arr[hits], -row[hits]))
        chosen = hits[ord_h[:k_eff]]
        ws = row[chosen]
        w_sum = float(np.sum(ws))
        if w_sum > 0.0:
            peer_idx[i, : len(chosen)] = chosen.astype(np.int32)
            peer_w[i, : len(chosen)] = (ws / w_sum).astype(np.float32)

    return peer_idx, peer_w


def _compute_sector_megacap_spillover_5m_loo(
    *,
    minute_idx: int,
    r5_now: np.ndarray,
    c_ok_5m: np.ndarray,
    ind_codes: np.ndarray,
    lag_mcap: np.ndarray,
    lag_amount: np.ndarray,
    code_rank: np.ndarray,
    ind_members_map: Mapping[int, np.ndarray],
) -> tuple[np.ndarray, int]:
    """行业前 10% 大市值锚股 5m 领涨差 LOO（严格午休隔离 + 确定性平局 + 单锚自身置 NaN）。"""
    n = len(r5_now)
    out = np.full(n, np.nan, dtype=np.float64)
    if int(minute_idx) in BLOCKED_5M or n < 2:
        return out, 0

    ok = np.asarray(c_ok_5m, dtype=bool) & np.isfinite(r5_now)
    ok_idx = np.flatnonzero(ok)
    if len(ok_idx) < 2:
        return out, 0

    mc_ok = np.nan_to_num(lag_mcap[ok_idx], nan=-1.0)
    amt_ok = np.nan_to_num(lag_amount[ok_idx], nan=-1.0)
    order = np.lexsort((code_rank[ok_idx], -amt_ok, -mc_ok, ind_codes[ok_idx]))
    sorted_idx = ok_idx[order]
    sorted_ind = ind_codes[ok_idx][order]
    ch = np.flatnonzero(sorted_ind[1:] != sorted_ind[:-1]) + 1 if len(sorted_ind) > 1 else np.empty(0, dtype=np.intp)
    starts = np.r_[0, ch]
    stops = np.r_[ch, len(sorted_ind)]

    singleton_cnt = 0
    for st, sp in zip(starts.tolist(), stops.tolist()):
        nm = sp - st
        if nm < 2:
            continue
        ind_v = int(sorted_ind[st])
        k_top = min(nm - 1, max(1, int(math.ceil(0.10 * nm))))
        anchors = sorted_idx[st : st + k_top]
        a_sum = float(np.sum(r5_now[anchors]))
        a_mean = a_sum / float(k_top)

        mem = ind_members_map[ind_v]
        mem_act = mem[ok[mem]]
        if len(mem_act):
            out[mem_act] = a_mean - r5_now[mem_act]
        if k_top > 1:
            out[anchors] = (a_sum - r5_now[anchors]) / float(k_top - 1) - r5_now[anchors]
        else:
            out[anchors[0]] = np.nan
            singleton_cnt += 1
    return np.clip(out, -2500.0, 2500.0), singleton_cnt


def compute_day_w3_minute_features_arrays(
    *,
    day_str: str,
    codes: Sequence[str],
    close_1m: np.ndarray,              # (n_sub, 240)
    low_1m: np.ndarray,                # (n_sub, 240)
    high_1m: np.ndarray,               # (n_sub, 240)
    vol_1m: np.ndarray,                # (n_sub, 240)
    amt_1m: np.ndarray,                # (n_sub, 240)
    l1_open: np.ndarray,               # (n_sub,)
    l1_limit_up: np.ndarray,           # (n_sub,)
    l1_limit_down: np.ndarray,         # (n_sub,)
    lag_amount: np.ndarray,            # (n_sub,)
    lag_mcap: np.ndarray,              # (n_sub,)
    ind_codes: np.ndarray,             # (n_sub,) int32
    pool_idx: np.ndarray,              # (n_sub,) int32
    beta_h_5m: np.ndarray,             # (n_sub,) float32/float64 (<= T-1)
    fut_ret_5m_bp: np.ndarray,         # (3, 240) float64
    grid18_vol20_15m_bp: np.ndarray,   # (n_sub, 18) float32/float64
    concept_peer_idx: np.ndarray,      # (n_sub, K) int32 (-1 padded)
    concept_peer_weights: np.ndarray,  # (n_sub, K) float32
    l2_inc88: np.ndarray | None = None,  # optional (n_sub, 88, 4) int32 on XSHE
) -> tuple[pa.Table, dict[str, Any]]:
    """计算单日全市场股票 × 240 分钟波次 3 四大机制族（12 个纯因果特征）Arrow Table。

    硬断言：
    - `codes` 按字典序升序唯一；
    - 午休隔离：`120..122`(3m) / `120..124`(5m) / `120..134`(15m) 对应特征严格全为 `np.nan`；
    - 期指滞后：`fut_avail_ns == bar_end_ns + 5_000_000_000`。
    """
    dev(day_str)
    n_sub = len(codes)
    if n_sub == 0:
        raise ValueError(f"{day_str}: 当日股票列表为空")

    codes_arr = np.asarray([str(c).zfill(6) for c in codes], dtype=object)
    sort_c = np.argsort(codes_arr, kind="mergesort")
    if not np.array_equal(sort_c, np.arange(n_sub)):
        raise ValueError(f"{day_str}: codes 须预先按字典序升序排列以确保 concept_peer_idx 索引对齐")
    if n_sub > 1 and np.any(codes_arr[1:] == codes_arr[:-1]):
        raise ValueError(f"{day_str}: 检测到重复证券代码")

    c_day = np.asarray(close_1m, dtype=np.float64)
    l_day = np.asarray(low_1m, dtype=np.float64)
    h_day = np.asarray(high_1m, dtype=np.float64)
    v_day = np.maximum(np.nan_to_num(np.asarray(vol_1m, dtype=np.float64), nan=0.0), 0.0)
    a_day = np.maximum(np.nan_to_num(np.asarray(amt_1m, dtype=np.float64), nan=0.0), 0.0)
    op = np.asarray(l1_open, dtype=np.float64)
    lu = np.asarray(l1_limit_up, dtype=np.float64)
    ld = np.asarray(l1_limit_down, dtype=np.float64)
    lag_a = np.asarray(lag_amount, dtype=np.float64)
    lag_m = np.asarray(lag_mcap, dtype=np.float64)
    ind_c = np.asarray(ind_codes, dtype=np.int32)
    p_pool = np.asarray(pool_idx, dtype=np.int32)
    bh5 = np.clip(np.asarray(beta_h_5m, dtype=np.float64), BETA_20D_CLIP_LOW, BETA_20D_CLIP_HIGH)
    f5_day = np.asarray(fut_ret_5m_bp, dtype=np.float64)
    g18_vol = np.maximum(np.asarray(grid18_vol20_15m_bp, dtype=np.float64), 3.0)

    c_ok = np.isfinite(c_day) & (c_day > 0.0)
    has_lu = np.isfinite(lu) & (lu > 0.0)
    has_ld = np.isfinite(ld) & (ld > 0.0)
    safe_c = np.maximum(np.where(c_ok, c_day, 1.0), 1e-6)
    safe_op = np.maximum(np.where(np.isfinite(op) & (op > 0.0), op, 1.0), 1e-6)

    # 严格午休隔离收益率（1m, 3m, 5m, 15m）
    r1 = np.full((n_sub, 240), np.nan, dtype=np.float64)
    am_ok1 = c_ok[:, 1:120] & c_ok[:, 0:119]
    r1[:, 1:120] = np.clip(np.where(am_ok1, 1e4 * (safe_c[:, 1:120] / safe_c[:, 0:119] - 1.0), np.nan), -2000.0, 2000.0)
    pm_ok1 = c_ok[:, 121:240] & c_ok[:, 120:239]
    r1[:, 121:240] = np.clip(np.where(pm_ok1, 1e4 * (safe_c[:, 121:240] / safe_c[:, 120:239] - 1.0), np.nan), -2000.0, 2000.0)
    # 09:31 与 13:01 用开盘参考价（零跨午休）
    op_ok0 = c_ok[:, 0] & np.isfinite(op) & (op > 0.0)
    r1[:, 0] = np.clip(np.where(op_ok0, 1e4 * (safe_c[:, 0] / safe_op - 1.0), np.nan), -2000.0, 2000.0)

    r3 = lunch_safe_return_bp(c_day, c_ok, 3, clip_bp=2500.0)
    r5 = lunch_safe_return_bp(c_day, c_ok, 5, clip_bp=2500.0)
    r15 = lunch_safe_return_bp(c_day, c_ok, 15, clip_bp=3000.0)

    # 行业索引预计算
    uniq_ind, inv_ind = np.unique(ind_c, return_inverse=True)
    n_ind = len(uniq_ind)
    ind_members_map = {int(uniq_ind[gi]): np.flatnonzero(inv_ind == gi) for gi in range(n_ind)}
    code_rank = np.arange(n_sub, dtype=np.int32)

    # === 族 1: 跨股票行业/概念全谱 LOO 领滞溢出矩阵 ===
    f1_ind_mega = np.full((n_sub, 240), np.nan, dtype=np.float64)
    singleton_mega_cnt = 0
    for mi in range(240):
        if mi in BLOCKED_5M:
            continue
        ok_m = np.isfinite(r5[:, mi])
        ld_m, s_cnt = _compute_sector_megacap_spillover_5m_loo(
            minute_idx=mi,
            r5_now=r5[:, mi],
            c_ok_5m=ok_m,
            ind_codes=ind_c,
            lag_mcap=lag_m,
            lag_amount=lag_a,
            code_rank=code_rank,
            ind_members_map=ind_members_map,
        )
        f1_ind_mega[:, mi] = ld_m
        singleton_mega_cnt += s_cnt

    # 概念相关性集群 5m 溢出（严格 [T-20, T-1] 跨行业权重）
    f1_concept = np.full((n_sub, 240), np.nan, dtype=np.float64)
    p_idx = np.asarray(concept_peer_idx, dtype=np.int32)
    p_wt = np.asarray(concept_peer_weights, dtype=np.float64)
    if p_idx.shape[0] == n_sub and p_idx.shape[1] > 0:
        valid_p = p_idx >= 0
        safe_pi = np.where(valid_p, p_idx, 0)
        for mi in range(240):
            if mi in BLOCKED_5M:
                continue
            rm = r5[:, mi]
            peer_r = np.where(valid_p, np.nan_to_num(rm[safe_pi], nan=0.0), 0.0)
            peer_ok = valid_p & np.isfinite(rm[safe_pi])
            w_eff = np.where(peer_ok, p_wt, 0.0)
            w_sum = np.sum(w_eff, axis=1)
            has_peer = (w_sum > 1e-8) & np.isfinite(rm)
            peer_mean = np.divide(np.sum(w_eff * peer_r, axis=1), w_sum, out=np.zeros(n_sub), where=w_sum > 1e-8)
            f1_concept[:, mi] = np.where(has_peer, np.clip(peer_mean - rm, -2500.0, 2500.0), np.nan)

    # 行业大中盘对中证 2000/中小盘 15m 补涨滞后差
    f1_catchup = np.full((n_sub, 240), np.nan, dtype=np.float64)
    is_small = (p_pool >= 3).astype(np.float64)  # 2000/other 权重大，300/500/1000 亦保留连续信号
    small_scale = np.where(p_pool >= 3, 1.0, np.where(p_pool == 2, 0.5, 0.25))
    big_mask = (p_pool <= 1).astype(np.float64)
    ind_oh = np.zeros((n_ind, n_sub), dtype=np.float64)
    ind_oh[inv_ind, np.arange(n_sub)] = 1.0
    for mi in range(240):
        if mi in BLOCKED_15M:
            continue
        rm15 = r15[:, mi]
        ok15 = np.isfinite(rm15)
        r_clean = np.where(ok15, rm15, 0.0)
        # 优先取同行业非 2000 股（300/500）；若该行业无 300/500 有效股则退化为全行业 LOO
        w_big = ok15.astype(np.float64) * big_mask
        sum_big = ind_oh @ (r_clean * w_big)
        cnt_big = ind_oh @ w_big
        loo_big_num = sum_big[inv_ind] - r_clean * w_big
        loo_big_den = cnt_big[inv_ind] - w_big

        w_all = ok15.astype(np.float64)
        sum_all = ind_oh @ (r_clean * w_all)
        cnt_all = ind_oh @ w_all
        loo_all_num = sum_all[inv_ind] - r_clean * w_all
        loo_all_den = cnt_all[inv_ind] - w_all

        use_big = loo_big_den >= 1.0
        peer15 = np.where(
            use_big,
            loo_big_num / np.maximum(loo_big_den, 1.0),
            np.where(loo_all_den >= 1.0, loo_all_num / np.maximum(loo_all_den, 1.0), np.nan),
        )
        f1_catchup[:, mi] = np.where(
            ok15 & np.isfinite(peer15),
            np.clip((peer15 - rm15) * small_scale, -3000.0, 3000.0),
            np.nan,
        )
    _ = is_small

    # === 族 2: 跨连续截点大单/主动流累积持久度 vs 单次脉冲 ===
    # 用每分钟带符号成交额代理（严格因果，无跨午休窗口）
    bar_sign = np.where(np.isfinite(r1), np.sign(r1), 0.0)
    signed_amt = bar_sign * a_day
    # 15m 内连续 3 个 5m 子段主动流之和的持久度 vs 单次最大 5m 脉冲占比
    f2_flow_pers = np.full((n_sub, 240), np.nan, dtype=np.float64)
    f2_run_cons = np.full((n_sub, 240), np.nan, dtype=np.float64)
    f2_cutoff_pers = np.full((n_sub, 240), np.nan, dtype=np.float64)

    # 向量化计算节内 5m 滚和、1m 方向符号和与 15m 总量
    sa_am = np.cumsum(np.hstack([np.zeros((n_sub, 1)), signed_amt[:, :120]]), axis=1)
    aa_am = np.cumsum(np.hstack([np.zeros((n_sub, 1)), a_day[:, :120]]), axis=1)
    sg_am = np.cumsum(np.hstack([np.zeros((n_sub, 1)), bar_sign[:, :120]]), axis=1)
    sa_pm = np.cumsum(np.hstack([np.zeros((n_sub, 1)), signed_amt[:, 120:]]), axis=1)
    aa_pm = np.cumsum(np.hstack([np.zeros((n_sub, 1)), a_day[:, 120:]]), axis=1)
    sg_pm = np.cumsum(np.hstack([np.zeros((n_sub, 1)), bar_sign[:, 120:]]), axis=1)

    for base_off, sa_c, aa_c, sg_c in ((0, sa_am, aa_am, sg_am), (120, sa_pm, aa_pm, sg_pm)):
        # 5m signed run consistency vs 1m pulse: sum_5m(sign) / 5 - 0.5 * pulse_ratio
        for j in range(5, 120):
            mi = base_off + j
            s5 = sg_c[:, j + 1] - sg_c[:, j - 4]
            a5 = aa_c[:, j + 1] - aa_c[:, j - 4]
            a1 = a_day[:, mi]
            pulse = np.divide(a1, a5, out=np.zeros(n_sub), where=a5 > 0.0)
            ok_j = c_ok[:, mi] & (a5 > 0.0)
            sgn_f = np.sign(s5)
            f2_run_cons[:, mi] = np.where(
                ok_j,
                np.clip((s5 / 5.0) * (1.0 - np.clip(pulse, 0.0, 1.0)), -1.0, 1.0),
                np.nan,
            )
            _ = sgn_f

        # 15m 3 个连续 5m 子段主动流累积持久度 vs 单段脉冲
        for j in range(15, 120):
            mi = base_off + j
            b1 = sa_c[:, j + 1] - sa_c[:, j - 4]
            b2 = sa_c[:, j - 4] - sa_c[:, j - 9]
            b3 = sa_c[:, j - 9] - sa_c[:, j - 14]
            t1 = aa_c[:, j + 1] - aa_c[:, j - 4]
            t2 = aa_c[:, j - 4] - aa_c[:, j - 9]
            t3 = aa_c[:, j - 9] - aa_c[:, j - 14]
            tot_a = t1 + t2 + t3
            abs_sum = np.abs(b1) + np.abs(b2) + np.abs(b3)
            net_sum = b1 + b2 + b3
            # 同向一致性 × 净流占比（单次脉冲仅 1 段大时 abs(net)/abs_sum 高但 min_sign=0）
            same_dir = (np.sign(b1) == np.sign(b2)) & (np.sign(b2) == np.sign(b3)) & (b1 != 0.0)
            conc = np.divide(np.maximum(np.maximum(np.abs(b1), np.abs(b2)), np.abs(b3)), abs_sum, out=np.ones(n_sub), where=abs_sum > 0.0)
            pers = np.divide(net_sum, tot_a + 1.0)
            bonus = np.where(same_dir, 1.0, 0.35)
            ok_j = c_ok[:, mi] & (tot_a > 0.0)
            f2_flow_pers[:, mi] = np.where(
                ok_j,
                np.clip(pers * bonus * (1.5 - conc), -1.5, 1.5),
                np.nan,
            )

            # 截点强度持久度 vs 脉冲（无 L2 时用 3 段 5m 成交额占比平滑度；有 XSHE L2 88c 时用 3 连续截点 trade/order）
            if l2_inc88 is None:
                c_ok_t = (t1 > 0.0) & (t2 > 0.0) & (t3 > 0.0)
                t_max = np.maximum(np.maximum(t1, t2), t3)
                t_min = np.minimum(np.minimum(t1, t2), t3)
                cv_proxy = np.divide(t_min, t_max, out=np.zeros(n_sub), where=t_max > 0.0)
                f2_cutoff_pers[:, mi] = np.where(
                    c_ok[:, mi] & (tot_a > 0.0),
                    np.clip(np.sign(net_sum) * np.where(c_ok_t, cv_proxy, 0.0), -1.0, 1.0),
                    np.nan,
                )

    if l2_inc88 is not None and l2_inc88.shape == (n_sub, 88, 4):
        l2_f = np.asarray(l2_inc88, dtype=np.float64)
        l2_ord = np.maximum(l2_f[:, :, 0], 0.0)
        l2_trd = np.maximum(l2_f[:, :, 1], 0.0)
        l2_can = np.maximum(l2_f[:, :, 2], 0.0)
        trd_ratio_88 = np.divide(l2_trd - l2_can, l2_ord + 1.0)
        for mi in range(240):
            if mi in BLOCKED_15M:
                continue
            k_now = int(_L2_MIN_TO_IDX[mi])
            if k_now >= 2:
                x0 = trd_ratio_88[:, k_now]
                x1 = trd_ratio_88[:, k_now - 1]
                x2 = trd_ratio_88[:, k_now - 2]
                # 仅使用同半场截点（上午截点 <= 48, 下午截点 >= 49）
                same_sess = (k_now <= 48 and k_now - 2 >= 1) or (k_now >= 51)
                if same_sess:
                    s_sum = x0 + x1 + x2
                    s_abs = np.abs(x0) + np.abs(x1) + np.abs(x2)
                    s_max = np.maximum(np.maximum(np.abs(x0), np.abs(x1)), np.abs(x2))
                    conc = np.divide(s_max, s_abs, out=np.ones(n_sub), where=s_abs > 1e-9)
                    # 持续高强度而非单截点毛刺
                    f2_cutoff_pers[:, mi] = np.where(
                        c_ok[:, mi] & (s_abs > 1e-9),
                        np.clip(s_sum * (1.5 - conc), -2.0, 2.0),
                        np.nan,
                    )

    # === 族 3: 冲击后盘口/量能回补弹性 ===
    f3_wick = np.full((n_sub, 240), np.nan, dtype=np.float64)
    f3_vol_abs = np.full((n_sub, 240), np.nan, dtype=np.float64)
    f3_vol_rec = np.full((n_sub, 240), np.nan, dtype=np.float64)

    # 影线回补弹性（严格因果：相对 m-1 收盘及当根高低点）
    bar_range = np.maximum(h_day - l_day, 0.0)
    prev_c_same = np.full((n_sub, 240), np.nan, dtype=np.float64)
    prev_c_same[:, 1:120] = c_day[:, 0:119]
    prev_c_same[:, 121:240] = c_day[:, 120:239]
    prev_c_same[:, 0] = op
    # (close - low) - (high - close) 除以 range，带冲击方向（若前一分钟大幅下挫后下影回补则为正弹性）
    clv = np.divide((c_day - l_day) - (h_day - c_day), bar_range, out=np.zeros_like(bar_range), where=bar_range > 1e-6)
    stock_vol_1m = g18_vol[:, np.clip(np.searchsorted(GRID_18_INDICES, np.arange(240), side="right") - 1, 0, len(GRID_18_INDICES) - 1)] / math.sqrt(15.0)
    stock_vol_1m = np.maximum(stock_vol_1m, 1.0)
    for mi in range(240):
        if mi in BLOCKED_3M:
            continue
        shock_prev = r1[:, mi - 1]
        shock_mag = np.clip(np.abs(shock_prev) / stock_vol_1m[:, mi], 0.0, 5.0)
        # 冲击后紧接着 1m 的价格回弹方向：下砸后拉回(shock<0, clv>0) -> 正买盘回补弹性
        f3_wick[:, mi] = np.where(
            c_ok[:, mi] & np.isfinite(shock_prev),
            np.clip(clv[:, mi] * shock_mag, -5.0, 5.0),
            np.nan,
        )

    # 冲击后量能吸收弹性（5m 内每单位成交额的价格反转/吸收比）与量能恢复 vs 价格衰减
    for base_off, aa_c in ((0, aa_am), (120, aa_pm)):
        for j in range(5, 120):
            mi = base_off + j
            r_shock = r1[:, mi - 3]
            r_after = np.where(
                c_ok[:, mi] & c_ok[:, mi - 3],
                1e4 * (safe_c[:, mi] / np.maximum(safe_c[:, mi - 3], 1e-6) - 1.0),
                np.nan,
            )
            a_shock = a_day[:, mi - 3]
            a_after = aa_c[:, j + 1] - aa_c[:, j - 2]  # 3m after shock
            a_base = np.maximum(lag_a / 240.0, 1e4)
            shock_norm = np.abs(r_shock) / stock_vol_1m[:, mi]
            # 若冲击后 3m 反向回补（-sign(r_shock) * r_after > 0）并伴随量能恢复，弹性为正
            rev_bp = np.where(np.isfinite(r_shock) & np.isfinite(r_after), -np.sign(r_shock) * r_after, np.nan)
            a_ratio = np.divide(a_after / 3.0, a_shock + a_base * 0.25)
            f3_vol_abs[:, mi] = np.where(
                c_ok[:, mi] & np.isfinite(rev_bp) & np.isfinite(shock_norm),
                np.clip(np.tanh(rev_bp / (stock_vol_1m[:, mi] * 2.0)) * np.log1p(np.maximum(0.0, a_ratio)) * np.minimum(shock_norm, 3.0), -5.0, 5.0),
                np.nan,
            )
            # 量能恢复 vs 价格衰减（带冲击方向：-sign(r_shock) * (vol_recovery - price_decay)）
            p_decay = np.divide(np.abs(r_after), np.abs(r_shock) + stock_vol_1m[:, mi])
            f3_vol_rec[:, mi] = np.where(
                c_ok[:, mi] & np.isfinite(r_shock) & np.isfinite(r_after),
                np.clip(np.log1p(np.maximum(0.0, a_ratio)) - p_decay, -4.0, 4.0) * (-np.sign(r_shock)),
                np.nan,
            )

    # === 族 4: 大盘急跌/逼空与波动率状态交互项 ===
    # 期指 1m 物理送达缓冲 +5s：在 decision_at = CLOCK[mi] 行内仅对齐上一根已送达的期指 bar (mi - 1)，
    # 且严格跨午休隔离（mi <= 5 或 120 <= mi <= 125 置 NaN，既杜绝 +5s 前视又保证消费端直读 row[mi] 严格因果）
    f5_lag1 = np.full_like(f5_day, np.nan)
    f5_lag1[:, 6:120] = f5_day[:, 5:119]
    f5_lag1[:, 126:240] = f5_day[:, 125:239]
    matched_f5 = np.where(
        p_pool[:, None] == 0,
        f5_lag1[0][None, :],
        np.where(p_pool[:, None] == 1, f5_lag1[1][None, :], f5_lag1[2][None, :]),
    )
    # 4a) 大盘急跌/急涨时的 beta_h_5m 超调偏离（已内置期指 mi-1 送达滞后，avail_ns <= bar_end_ns）
    crash_stress = np.tanh(np.abs(matched_f5) / 30.0)
    raw_over = bh5[:, None] * matched_f5 - r5
    f4_crash_over = np.where(
        np.isfinite(r5) & np.isfinite(matched_f5) & c_ok,
        np.clip(raw_over * crash_stress, -2500.0, 2500.0),
        np.nan,
    )
    for bm in BLOCKED_5M:
        f4_crash_over[:, bm] = np.nan
    f4_crash_over[:, 5] = np.nan
    f4_crash_over[:, 125] = np.nan

    # 4b) 日内实时波动率状态（严格 <= m 节内已实现）× 15m 残差反转交互
    f4_vol_rev = np.full((n_sub, 240), np.nan, dtype=np.float64)
    r1_sq = np.where(np.isfinite(r1), r1 * r1, 0.0)
    r1_cnt = np.isfinite(r1).astype(np.float64)
    for base_off in (0, 120):
        cs_sq = np.cumsum(r1_sq[:, base_off : base_off + 120], axis=1)
        cs_cn = np.cumsum(r1_cnt[:, base_off : base_off + 120], axis=1)
        realized_v = np.sqrt(np.divide(cs_sq, cs_cn, out=np.zeros_like(cs_sq), where=cs_cn > 0.0))
        for j in range(15, 120):
            mi = base_off + j
            v_ratio = np.clip(realized_v[:, j] / stock_vol_1m[:, mi], 0.2, 5.0)
            f4_vol_rev[:, mi] = np.where(
                c_ok[:, mi] & np.isfinite(r15[:, mi]),
                np.clip((-r15[:, mi] / g18_vol[:, np.clip(np.searchsorted(GRID_18_INDICES, mi, side="right") - 1, 0, len(GRID_18_INDICES) - 1)]) * (v_ratio - 1.0), -10.0, 10.0),
                np.nan,
            )

    # 4c) 涨跌停逼空/闷杀与波动率状态 Hazard（已内置期指 mi-1 送达滞后）
    dist_up = np.clip(np.where(has_lu[:, None], 1e4 * (lu[:, None] / safe_c - 1.0), 2000.0), -50.0, 3500.0)
    dist_dn = np.clip(np.where(has_ld[:, None], 1e4 * (safe_c / np.maximum(ld[:, None], 1e-6) - 1.0), 2000.0), -50.0, 3500.0)
    near_lim = np.exp(-np.minimum(np.maximum(0.0, dist_up), np.maximum(0.0, dist_dn)) / 120.0)
    f4_squeeze_haz = np.where(
        np.isfinite(r5) & np.isfinite(matched_f5) & c_ok,
        np.clip(near_lim * np.maximum(0.0, np.abs(r5) / (stock_vol_1m * math.sqrt(5.0))) * (1.0 + crash_stress), 0.0, 20.0),
        np.nan,
    )
    for bm in BLOCKED_5M:
        f4_squeeze_haz[:, bm] = np.nan
    f4_squeeze_haz[:, 5] = np.nan
    f4_squeeze_haz[:, 125] = np.nan

    feature_mats: dict[str, np.ndarray] = {
        "w3_f1_ind_megacap_to_small_spillover_5m_loo_bp": f1_ind_mega.astype(np.float32),
        "w3_f1_concept_corr_cluster_spillover_5m_loo_bp": f1_concept.astype(np.float32),
        "w3_f1_sector_smallcap_catchup_gap_15m_loo_bp": f1_catchup.astype(np.float32),
        "w3_f2_active_flow_persistence_15m_vs_pulse": f2_flow_pers.astype(np.float32),
        "w3_f2_signed_run_consistency_5m_vs_1m_pulse": f2_run_cons.astype(np.float32),
        "w3_f2_cutoff_intensity_persistence_vs_pulse": f2_cutoff_pers.astype(np.float32),
        "w3_f3_shock_wick_replenishment_resilience_3m": f3_wick.astype(np.float32),
        "w3_f3_post_shock_vol_absorption_elasticity_5m": f3_vol_abs.astype(np.float32),
        "w3_f3_volume_recovery_vs_price_decay_5m": f3_vol_rec.astype(np.float32),
        "w3_f4_intraday_vol_regime_reversal_interaction": f4_vol_rev.astype(np.float32),
        "w3_f4_mkt_crash_beta_overshoot_5m_bp": f4_crash_over.astype(np.float32),
        "w3_f4_limit_squeeze_vol_hazard": f4_squeeze_haz.astype(np.float32),
    }

    # 硬断言午休跨窗隔离
    lunch_checks = {
        "w3_f3_shock_wick_replenishment_resilience_3m": (120, 123),
        "w3_f1_ind_megacap_to_small_spillover_5m_loo_bp": (120, 125),
        "w3_f1_concept_corr_cluster_spillover_5m_loo_bp": (120, 125),
        "w3_f2_signed_run_consistency_5m_vs_1m_pulse": (120, 125),
        "w3_f3_post_shock_vol_absorption_elasticity_5m": (120, 125),
        "w3_f3_volume_recovery_vs_price_decay_5m": (120, 125),
        "w3_f4_mkt_crash_beta_overshoot_5m_bp": (120, 125),
        "w3_f4_limit_squeeze_vol_hazard": (120, 125),
        "w3_f1_sector_smallcap_catchup_gap_15m_loo_bp": (120, 135),
        "w3_f2_active_flow_persistence_15m_vs_pulse": (120, 135),
        "w3_f2_cutoff_intensity_persistence_vs_pulse": (120, 135),
        "w3_f4_intraday_vol_regime_reversal_interaction": (120, 135),
    }
    lunch_non_null_total = 0
    for cname, (lo_m, hi_m) in lunch_checks.items():
        nn_l = int(np.sum(np.isfinite(feature_mats[cname][:, lo_m:hi_m])))
        lunch_non_null_total += nn_l
    if lunch_non_null_total != 0:
        raise RuntimeError(f"{day_str}: 波次 3 午休隔离硬断言失败 non_null={lunch_non_null_total}")

    n_rows = n_sub * 240
    arrays: list[pa.Array] = [
        pa.array([day_str] * n_rows, type=pa.string()),
        pa.array(np.repeat(codes_arr, 240), type=pa.string()),
        pa.array(np.tile(np.arange(240, dtype=np.uint8), n_sub), type=pa.uint8()),
        pa.array(np.tile(CLOCK_NS, n_sub), type=pa.int64()),
        pa.array(np.tile(CLOCK_NS + FUTURES_1M_DELIVERY_LAG_NS, n_sub), type=pa.int64()),
    ]
    col_stats: dict[str, dict[str, Any]] = {}
    for col_name in W3_MINUTE_ALL_FEATURE_COLUMNS:
        flat = feature_mats[col_name].reshape(-1)
        arrays.append(pa.array(flat, type=pa.float32()))
        fin = np.isfinite(flat)
        cnt = int(np.sum(fin))
        if cnt > 0:
            vals = flat[fin].astype(np.float64)
            col_stats[col_name] = {
                "non_null": cnt,
                "sum": float(np.sum(vals)),
                "sum_sq": float(np.sum(vals * vals)),
                "min": float(np.min(vals)),
                "max": float(np.max(vals)),
            }
        else:
            col_stats[col_name] = {"non_null": 0, "sum": 0.0, "sum_sq": 0.0, "min": None, "max": None}

    table = pa.Table.from_arrays(arrays, schema=W3_MINUTE_FEATURES_ARROW_SCHEMA)
    diag = {
        "date": day_str,
        "stocks": int(n_sub),
        "rows": int(n_rows),
        "singleton_megacap_nan_count": int(singleton_mega_cnt),
        "lunch_non_null_count": int(lunch_non_null_total),
        "col_stats": col_stats,
    }
    return table, diag


def build_w3_daily_priors_table(
    *,
    days: Sequence[str],
    all_codes: Sequence[str],
    day_active_code_indices: Sequence[np.ndarray],
    feature_matrices: Mapping[str, np.ndarray],
) -> tuple[pa.Table, dict[str, Any]]:
    """构造单文件 `daily_priors_w3_{xshe,xshg}.parquet`（含 `beta_20d_mkt`、6 期限 `beta_h_*`、跳空残差及 10 组 130 列复合先验）。"""
    missing = [c for c in W3_DAILY_PRIOR_FEATURE_COLUMNS if c not in feature_matrices]
    if missing:
        raise KeyError(f"w3 daily_priors 缺少必要列: {missing}")

    codes_arr = np.asarray([str(c).zfill(6) for c in all_codes], dtype=object)
    date_parts: list[np.ndarray] = []
    code_parts: list[np.ndarray] = []
    feat_parts: dict[str, list[np.ndarray]] = {c: [] for c in W3_DAILY_PRIOR_FEATURE_COLUMNS}

    for d_i, d_str in enumerate(days):
        dev(d_str)
        c_idx = np.asarray(day_active_code_indices[d_i], dtype=np.intp)
        if len(c_idx) == 0:
            continue
        sub_codes = codes_arr[c_idx]
        ord_c = np.argsort(sub_codes, kind="mergesort")
        c_idx = c_idx[ord_c]
        sub_codes = sub_codes[ord_c]
        date_parts.append(np.full(len(c_idx), d_str, dtype=object))
        code_parts.append(sub_codes)
        for col in W3_DAILY_PRIOR_FEATURE_COLUMNS:
            feat_parts[col].append(np.asarray(feature_matrices[col][d_i, c_idx], dtype=np.float32))

    if not date_parts:
        raise ValueError("w3 daily_priors 为空")

    all_dates_flat = np.concatenate(date_parts)
    all_codes_flat = np.concatenate(code_parts)
    n_rows = len(all_dates_flat)
    arrays: list[pa.Array] = [
        pa.array(all_dates_flat, type=pa.string()),
        pa.array(all_codes_flat, type=pa.string()),
    ]
    coverage: dict[str, dict[str, Any]] = {}
    beta_diag: dict[str, dict[str, Any]] = {}

    for col in W3_DAILY_PRIOR_FEATURE_COLUMNS:
        vec = np.concatenate(feat_parts[col]).astype(np.float32, copy=False)
        arrays.append(pa.array(vec, type=pa.float32()))
        fin = np.isfinite(vec)
        cnt = int(np.sum(fin))
        entry: dict[str, Any] = {
            "non_null_rows": cnt,
            "total_rows": int(n_rows),
            "coverage_rate": round(float(cnt) / float(n_rows), 6),
        }
        if cnt > 0:
            vals = vec[fin].astype(np.float64)
            entry.update(
                mean=round(float(np.mean(vals)), 6),
                std=round(float(np.std(vals)), 6),
                min=round(float(np.min(vals)), 6),
                max=round(float(np.max(vals)), 6),
            )
            if col == "beta_20d_mkt" or col in BETA_H_COLS:
                if cnt != n_rows:
                    raise RuntimeError(f"{col} 存在缺失值: {n_rows - cnt}")
                b_min, b_max = float(np.min(vals)), float(np.max(vals))
                if b_min < BETA_20D_CLIP_LOW - 1e-6 or b_max > BETA_20D_CLIP_HIGH + 1e-6:
                    raise RuntimeError(f"{col} 越界 [{b_min}, {b_max}]")
                beta_diag[col] = {
                    "min": round(b_min, 6),
                    "max": round(b_max, 6),
                    "mean": round(float(np.mean(vals)), 6),
                    "std": round(float(np.std(vals)), 6),
                    "bounds_verified": True,
                }
        coverage[col] = entry

    table = pa.Table.from_arrays(arrays, schema=W3_DAILY_PRIORS_ARROW_SCHEMA)
    return table, {
        "rows": int(n_rows),
        "column_coverage": coverage,
        "beta_diagnostics": beta_diag,
    }


def _read_verified_object_bytes(
    record: Mapping[str, Any],
    *,
    max_bytes: int = 256 * 1024**2,
) -> bytes:
    """仅 GET 读取已登记对象（上限 256 MiB，兼容 batch1a 年度宽表），先核 SHA256 再交给解码器。"""
    from algobench.artifact_io import ObjectPublication

    path = Path(record["path"])
    publisher = ObjectPublication.for_path(path)
    if publisher is None:
        raise ValueError("未登记的对象路径")
    reader = publisher._native_reader()
    key = reader.key(path)
    with reader.objects.request("GET", f"/{reader.bucket}/{key}") as response:
        n = int(response.headers["Content-Length"])
        if response.status != 200 or not 0 < n <= int(max_bytes):
            raise ValueError(f"对象长度或状态异常: status={response.status}, bytes={n}, max={max_bytes}")
        data = response.read(n + 1)
        if len(data) != n or record.get("bytes", n) != n:
            raise ValueError(f"对象读取长度不符: read={len(data)}, header={n}")
    return verify(data, record["sha256"])


def _resolve_manifest_backed_objects(
    source_entry: Mapping[str, Any],
    scope: str,
    inv_market: str,
    byte_reader: Callable[[dict[str, Any]], bytes],
) -> list[dict[str, Any]]:
    """解析 direct `objects` 或通过已验签 `manifest` 回溯 `wangly` 桶内 Parquet 分片。"""
    objs = list(source_entry.get("objects") or [])
    if objs:
        return objs
    man_rec = source_entry.get("manifest")
    if not man_rec:
        return []
    from szse344_d24_inventory import part_matches
    man_doc = json.loads(byte_reader(dict(man_rec)))
    return [
        r for r in man_doc.get("files", [])
        if part_matches(r["path"], scope, include_test=False, market=inv_market)
    ]


def materialize_wangly_130col_dev_sealed(
    market: str,
    out_dir: str | Path,
    *,
    max_date: str = DEV_MAX_DATE,
    byte_reader: Callable[[dict[str, Any]], bytes] | None = None,
) -> dict[str, Any]:
    """将 `wangly` 桶独有 130 列 SSE+/SZSE+ 源表按 `date <= '2025-09-30'` 物理截断落盘至热区。"""
    if market not in SUPPORTED_MARKETS:
        raise ValueError(f"不支持的市场: {market!r}")
    inv_market = "sse" if market == "XSHG" else "szse"
    reader = byte_reader if byte_reader is not None else _read_verified_object_bytes

    out_root = Path(out_dir).resolve() / inv_market
    out_root.mkdir(parents=True, exist_ok=True)
    manifest_path = out_root / "d130_manifest.json"

    if manifest_path.is_file():
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (
            existing.get("schema") == W3_D130_MANIFEST_SCHEMA
            and existing.get("market") == market
            and existing.get("max_date") == max_date
            and existing.get("variant_count") == 130
            and existing.get("alias_resolution_version") == 2
        ):
            ok_all = True
            for rec in existing.get("slices", {}).values():
                p = out_root / rec["relative_path"]
                if not p.is_file() or file_sha256(p) != rec["sha256"]:
                    ok_all = False
                    break
            if ok_all:
                return existing

    from szse344_d24_inventory import metadata, signed_sources
    inv = metadata()
    by_id = {r["variant_id"]: r for r in inv["candidates"]}
    srcs = signed_sources(inv, include_test=False, market=inv_market)

    wangly_vids = sorted(k for k, v in srcs.items() if v.get("owner") == "wangly")
    wenjie_vids = sorted(k for k, v in srcs.items() if v.get("owner") != "wangly")
    if len(wangly_vids) != 130:
        raise ValueError(f"{market} wangly 130 列盘点数量不符: {len(wangly_vids)}")

    # 按物理源路径去重截断（market/industry 严格取 shared_market_column，stock 取对应市场别名）
    source_files: dict[str, dict[str, Any]] = {}
    variant_map: dict[str, dict[str, Any]] = {}
    for vid in wangly_vids:
        meta_r = by_id[vid]
        scope = str(meta_r["scope"])
        if scope in ("market", "industry"):
            col_alias = str(meta_r["column"])
        else:
            col_alias = str(meta_r["aliases"].get(inv_market) or meta_r["column"])
        objs = _resolve_manifest_backed_objects(srcs[vid], scope, inv_market, reader)
        file_keys: list[str] = []
        for obj in objs:
            src_p = str(obj["path"])
            src_sha = str(obj["sha256"])
            if src_p not in source_files:
                source_files[src_p] = {
                    "source_path": src_p,
                    "source_sha256": src_sha,
                    "scope": scope,
                    "columns": [],
                    "variants": [],
                }
            if col_alias not in source_files[src_p]["columns"]:
                source_files[src_p]["columns"].append(col_alias)
            if vid not in source_files[src_p]["variants"]:
                source_files[src_p]["variants"].append(vid)
            file_keys.append(src_p)
        variant_map[vid] = {
            "family_id": str(meta_r["family_id"]),
            "scope": scope,
            "type": str(meta_r["type"]),
            "alias": col_alias,
            "fallback_col": str(meta_r["column"]),
            "source_paths": file_keys,
        }

    slices_meta: dict[str, Any] = {}
    path_to_slice_key: dict[str, str] = {}
    for idx, (src_p, info) in enumerate(sorted(source_files.items())):
        s_key = f"s{idx:02d}_{info['scope']}"
        rel_name = f"{s_key}_dev.parquet"
        dst_path = out_root / rel_name
        raw_buf = reader({"path": src_p, "sha256": info["source_sha256"]})
        meta = materialize_truncated_parquet_slice(
            raw_buf,
            source_sha256=info["source_sha256"],
            out_path=dst_path,
            date_col="date",
            max_date=max_date,
        )
        del raw_buf
        meta["relative_path"] = rel_name
        meta["scope"] = info["scope"]
        meta["columns"] = sorted(info["columns"])
        meta["variants"] = sorted(info["variants"])
        slices_meta[s_key] = meta
        path_to_slice_key[src_p] = s_key

    # 将 variant_map 的 source_paths 映射为 slice_keys（杜绝泄露任何绝对外部路径冗余）
    clean_vmap: dict[str, dict[str, Any]] = {}
    for vid, info in variant_map.items():
        clean_vmap[vid] = {
            "family_id": info["family_id"],
            "scope": info["scope"],
            "type": info["type"],
            "alias": info["alias"],
            "fallback_col": info["fallback_col"],
            "slice_keys": [path_to_slice_key[sp] for sp in info["source_paths"]],
        }

    doc = {
        "schema": W3_D130_MANIFEST_SCHEMA,
        "alias_resolution_version": 2,
        "market": market,
        "database_queries": 0,
        "max_date": max_date,
        "sealed_root": str(out_root),
        "variant_count": len(wangly_vids),
        "wenjie_unavailable_count": len(wenjie_vids),
        "slice_count": len(slices_meta),
        "slices": slices_meta,
        "variants": clean_vmap,
    }
    assert_zero_security_codes(doc)
    tmp = manifest_path.with_suffix(".json.tmp")
    tmp.write_bytes((json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    tmp.replace(manifest_path)
    return doc


def load_wangly_130col_priors(
    *,
    market: str,
    days: Sequence[str],
    all_codes: Sequence[str],
    ind_by_day: Mapping[str, Mapping[str, str]],
    ind_name_by_day: Mapping[str, Mapping[str, str]] | None = None,
    stock_vol_daily_bp: np.ndarray,  # (n_days, n_codes) <= T-1 baseline vol
    beta_20d_mat: np.ndarray,        # (n_days, n_codes) <= T-1 beta
    d130_manifest: Mapping[str, Any],
    catalog: DevSealedCatalog,
    return_stock_raw_variants: bool = False,
    active_mask_2d: np.ndarray | None = None,
    selected_stock_vids: set[str] | None = None,
    load_market_and_industry: bool = True,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray], dict[str, Any]]:
    """通过 `DevSealedCatalog` 读取已截断的 130 列扩展特征，按经济族与解锁时钟构造因果复合与单变体。

    传入 `active_mask_2d`（shape `(n_days, n_codes)`，如当日 `l1_volume > 0`）时，
    每日截面居中秩 `_centered_rank_1d` 严格限于当日活跃股票集合，保证 425 日侧车与 117 日预热期逐位一致。
    """
    n_days = len(days)
    n_codes = len(all_codes)
    if active_mask_2d is not None:
        act_2d = np.asarray(active_mask_2d, dtype=bool)
        if act_2d.shape != (n_days, n_codes):
            raise ValueError(f"active_mask_2d 形状 {act_2d.shape} != {(n_days, n_codes)}")
    else:
        act_2d = None

    day_to_i = {d: i for i, d in enumerate(days)}
    code_to_j = {str(c).zfill(6): j for j, c in enumerate(all_codes)}
    sealed_root = Path(d130_manifest["sealed_root"])
    slices = d130_manifest["slices"]
    vmap = d130_manifest["variants"]

    # 按 variant_id 跨年度（2024 + 2025）无损合并后再做族内均值与严格因果扩窗标准化
    vid_stock_mats: dict[str, np.ndarray] = {}
    vid_market_vecs: dict[str, np.ndarray] = {}
    vid_ind_maps: dict[str, dict[tuple[str, str], float]] = {}

    # 按 slice 聚合需要的 variant 列表
    slice_to_vids: dict[str, list[str]] = {}
    for vid, info in vmap.items():
        if not load_market_and_industry and info["scope"] != "stock":
            continue
        if selected_stock_vids is not None and info["scope"] == "stock" and vid not in selected_stock_vids:
            continue
        for sk in info["slice_keys"]:
            slice_to_vids.setdefault(sk, []).append(vid)

    for sk, srec in sorted(slices.items()):
        vids_here = slice_to_vids.get(sk, [])
        if not vids_here:
            continue
        p = sealed_root / srec["relative_path"]
        scope = str(srec["scope"])
        if scope == "stock" and selected_stock_vids is not None:
            needed_cols: set[str] = {"date", "code"}
            for vid in vids_here:
                vinfo = vmap[vid]
                for c_opt in (vinfo["alias"], vinfo.get("fallback_col", ""), vid):
                    if c_opt:
                        needed_cols.add(c_opt)
            avail_hint = set(srec.get("columns") or [])
            read_cols = sorted(needed_cols & (avail_hint | {"date", "code"})) if avail_hint else None
        else:
            read_cols = None
        tbl = catalog.read_parquet(
            {"path": str(p), "sha256": srec["sha256"], "bytes": srec["bytes"]},
            columns=read_cols,
            date_col="date",
        )
        df = tbl.to_pandas()
        del tbl
        if df.empty:
            continue
        df["_ds"] = df["date"].astype(str).str[:10]
        df = df.loc[df["_ds"].isin(day_to_i)]
        if df.empty:
            continue
        col_set = set(df.columns)

        if scope == "stock":
            d_idx_all = df["_ds"].map(day_to_i).to_numpy(np.int32)
            c_idx_all = df["code"].astype(str).str[:6].str.zfill(6).map(code_to_j)
            c_ok_mask = c_idx_all.notna().to_numpy()
            if not np.any(c_ok_mask):
                continue
            d_idx_s = d_idx_all[c_ok_mask]
            c_idx_s = c_idx_all.to_numpy()[c_ok_mask].astype(np.int32)
            if act_2d is not None:
                act_row = act_2d[d_idx_s, c_idx_s]
                if not np.any(act_row):
                    continue
                d_idx_s = d_idx_s[act_row]
                c_idx_s = c_idx_s[act_row]
                df_sub = df.loc[c_ok_mask].loc[act_row]
            else:
                df_sub = df.loc[c_ok_mask]
            uniq_di, di_inv = np.unique(d_idx_s, return_inverse=True)
            ord_di = np.argsort(di_inv, kind="stable")
            ch_di = np.flatnonzero(di_inv[ord_di][1:] != di_inv[ord_di][:-1]) + 1 if len(ord_di) > 1 else np.empty(0, dtype=np.intp)
            day_groups = [(int(uniq_di[g]), ord_di[st:sp]) for g, (st, sp) in enumerate(zip(np.r_[0, ch_di].tolist(), np.r_[ch_di, len(ord_di)].tolist()))]

            for vid in vids_here:
                vinfo = vmap[vid]
                if vinfo["type"] == "categorical":
                    continue
                col_name = next((c for c in (vinfo["alias"], vinfo.get("fallback_col", ""), vid) if c and c in col_set), None)
                if col_name is None:
                    continue
                vals = pd.to_numeric(df_sub[col_name], errors="coerce").to_numpy(np.float64)
                mat_rk = vid_stock_mats.get(vid)
                if mat_rk is None:
                    mat_rk = np.full((n_days, n_codes), np.nan, dtype=np.float32)
                    vid_stock_mats[vid] = mat_rk
                for di, loc_idx in day_groups:
                    rk = _centered_rank_1d(vals[loc_idx])
                    mat_rk[di, c_idx_s[loc_idx]] = rk.astype(np.float32)

        elif scope == "market":
            d_idx_m = df["_ds"].map(day_to_i).to_numpy(np.int32)
            for vid in vids_here:
                vinfo = vmap[vid]
                col_name = next((c for c in (vinfo.get("fallback_col", ""), vinfo["alias"], vid) if c and c in col_set), None)
                if col_name is None:
                    continue
                vals = pd.to_numeric(df[col_name], errors="coerce").to_numpy(np.float64)
                vec = vid_market_vecs.get(vid)
                if vec is None:
                    vec = np.full(n_days, np.nan, dtype=np.float64)
                    vid_market_vecs[vid] = vec
                fin_v = np.isfinite(vals)
                if np.any(fin_v):
                    vec[d_idx_m[fin_v]] = vals[fin_v]

        elif scope == "industry":
            for vid in vids_here:
                vinfo = vmap[vid]
                col_name = next((c for c in (vinfo.get("fallback_col", ""), vinfo["alias"], vid) if c and c in col_set), None)
                if col_name is None:
                    continue
                imap = vid_ind_maps.setdefault(vid, {})
                for ds, ind_s, v_raw in zip(
                    df["_ds"].tolist(),
                    df["industry"].astype(str).tolist(),
                    pd.to_numeric(df[col_name], errors="coerce").tolist(),
                ):
                    if v_raw is not None and math.isfinite(float(v_raw)):
                        imap[(ds, ind_s)] = float(v_raw)

    # 合并完成后的按 variant 汇总与因果历史扩窗标准化（杜绝 2024/2025 分片重置与覆写）
    fam_stock_ranks: dict[str, list[np.ndarray]] = {}
    fam_market_vecs: dict[str, list[np.ndarray]] = {}
    fam_ind_maps: dict[str, list[dict[tuple[str, str], float]]] = {}
    stock_raw_variants: dict[str, np.ndarray] = {}
    loaded_variants = 0

    for vid, mat_rk in sorted(vid_stock_mats.items()):
        if np.any(np.isfinite(mat_rk)):
            fam_stock_ranks.setdefault(vmap[vid]["family_id"], []).append(mat_rk)
            if return_stock_raw_variants:
                stock_raw_variants[vid] = mat_rk
            loaded_variants += 1

    for vid, vec in sorted(vid_market_vecs.items()):
        fin = np.isfinite(vec)
        if int(np.sum(fin)) >= 5:
            z_vec = np.full(n_days, np.nan, dtype=np.float64)
            cnt_r = 0.0
            mean_r = 0.0
            m2_r = 0.0
            for ti in range(n_days):
                if fin[ti]:
                    if cnt_r >= 5.0:
                        sd = math.sqrt(max(m2_r / cnt_r, 1e-12))
                        z_vec[ti] = max(-4.0, min(4.0, (vec[ti] - mean_r) / sd))
                    cnt_r += 1.0
                    delta = vec[ti] - mean_r
                    mean_r += delta / cnt_r
                    m2_r += delta * (vec[ti] - mean_r)
            fam_market_vecs.setdefault(vmap[vid]["family_id"], []).append(z_vec)
            loaded_variants += 1

    for vid, imap in sorted(vid_ind_maps.items()):
        if imap:
            fam_ind_maps.setdefault(vmap[vid]["family_id"], []).append(imap)
            loaded_variants += 1

    def _mean_matrices(mats: list[np.ndarray]) -> np.ndarray:
        if not mats:
            return np.full((n_days, n_codes), np.nan, dtype=np.float32)
        acc = np.zeros((n_days, n_codes), dtype=np.float64)
        cnt = np.zeros((n_days, n_codes), dtype=np.int32)
        for m in mats:
            fin = np.isfinite(m)
            acc += np.where(fin, m, 0.0)
            cnt += fin.astype(np.int32)
        return np.where(cnt > 0, acc / np.maximum(cnt, 1), np.nan).astype(np.float32)

    composites: dict[str, np.ndarray] = {}
    for comp_col, fams in D130_COMPOSITE_FAMILY_MAP.items():
        if comp_col == "w3_d130_ind_liqcommon_0935":
            ind_mat = np.full((n_days, n_codes), np.nan, dtype=np.float32)
            maps = fam_ind_maps.get("FAM-LIQCOMMON-INDUSTRY-002", [])
            # industry-2024/2025.parquet 主键为申万中文行业名；优先使用 ind_name_by_day 匹配，缺省退回 ind_by_day
            lookup_ind = ind_name_by_day if ind_name_by_day is not None else ind_by_day
            if maps:
                for di, d_str in enumerate(days):
                    d_imap = lookup_ind.get(d_str, {})
                    vals_d = np.full(n_codes, np.nan, dtype=np.float64)
                    for j, c in enumerate(all_codes):
                        ind_key = d_imap.get(str(c).zfill(6))
                        if not ind_key:
                            continue
                        vs = [mp_i[(d_str, ind_key)] for mp_i in maps if (d_str, ind_key) in mp_i]
                        if vs:
                            vals_d[j] = float(np.mean(vs))
                    ind_mat[di] = _centered_rank_1d(vals_d).astype(np.float32)
            composites[comp_col] = ind_mat
        elif comp_col == "w3_d130_mkt_stress_x_stock_vol_0935":
            m_vecs = [v for fid in fams for v in fam_market_vecs.get(fid, [])]
            if m_vecs:
                acc_v = np.zeros(n_days, dtype=np.float64)
                cnt_v = np.zeros(n_days, dtype=np.int32)
                for mv in m_vecs:
                    fin = np.isfinite(mv)
                    acc_v += np.where(fin, mv, 0.0)
                    cnt_v += fin.astype(np.int32)
                stress_d = np.where(cnt_v > 0, acc_v / np.maximum(cnt_v, 1), np.nan)
                # 与 <= T-1 个股波动率/Beta 交互（产生跨截面区分度）
                v_base = np.where(np.isfinite(stock_vol_daily_bp), stock_vol_daily_bp, 100.0)
                b_base = np.where(np.isfinite(beta_20d_mat), beta_20d_mat, 1.0)
                inter = np.full((n_days, n_codes), np.nan, dtype=np.float32)
                for di in range(n_days):
                    if math.isfinite(stress_d[di]):
                        v_rk = _centered_rank_1d(v_base[di] * b_base[di])
                        inter[di] = np.clip(stress_d[di] * v_rk, -4.0, 4.0).astype(np.float32)
                composites[comp_col] = inter
            else:
                composites[comp_col] = np.full((n_days, n_codes), np.nan, dtype=np.float32)
        else:
            mats = [m for fid in fams for m in fam_stock_ranks.get(fid, [])]
            composites[comp_col] = _mean_matrices(mats)

    diag = {
        "market": market,
        "manifest_variant_count": int(d130_manifest["variant_count"]),
        "loaded_continuous_variants": int(loaded_variants),
        "wenjie_unavailable_count": int(d130_manifest.get("wenjie_unavailable_count", 35)),
        "composite_coverage": {
            col: round(float(np.mean(np.isfinite(mat))), 6)
            for col, mat in composites.items()
        },
    }
    return composites, stock_raw_variants, diag


# =============================================================================
# 共享数据加载器（严格 DevSealedCatalog <= 2025-09-30，零 SQL）
# =============================================================================

_G_W3_INTRA: dict[str, Any] = {}


def _init_w3_intraday_worker(
    market: str,
    n_days: int,
    n_codes: int,
    all_codes: tuple[str, ...],
    l2_accepted: dict[str, Any] | None,
    shm_names: dict[str, str],
) -> None:
    _limit_blas_threads()
    _maybe_constrain_worker_io()
    from prepare_szse344_model_inputs import source

    providers = {name: source(name) for name in ("full", "prior")}
    code_to_j = {c: j for j, c in enumerate(all_codes)}
    rq_ids = [f"{c}.{market}" for c in all_codes]
    shms: dict[str, shared_memory.SharedMemory] = {}
    views: dict[str, np.ndarray] = {}
    for k, shape, dt in (
        ("close", (n_days, n_codes, 240), np.float32),
        ("low", (n_days, n_codes, 240), np.float32),
        ("high", (n_days, n_codes, 240), np.float32),
        ("vol", (n_days, n_codes, 240), np.float32),
        ("amt", (n_days, n_codes, 240), np.float32),
    ):
        s = _open_shm_untracked(shm_names[k])
        shms[k] = s
        views[k] = np.ndarray(shape, dtype=dt, buffer=s.buf)
    if "l2_88" in shm_names:
        s_l2 = _open_shm_untracked(shm_names["l2_88"])
        shms["l2_88"] = s_l2
        views["l2_88"] = np.ndarray((n_days, n_codes, 88, 4), dtype=np.int32, buffer=s_l2.buf)

    _G_W3_INTRA.clear()
    _G_W3_INTRA.update(
        market=market,
        providers=providers,
        code_to_j=code_to_j,
        rq_ids=rq_ids,
        l2_accepted=l2_accepted,
        shms=shms,
        views=views,
    )


def _w3_intraday_day_worker(task: tuple[int, str]) -> int:
    t_i, d = task
    dev(d)
    st = _G_W3_INTRA
    c_arr, l_arr, h_arr, v_arr, a_arr = bars_for(d, st["rq_ids"], st["providers"])
    views = st["views"]
    views["close"][t_i] = c_arr.astype(np.float32)
    views["low"][t_i] = l_arr.astype(np.float32)
    views["high"][t_i] = h_arr.astype(np.float32)
    views["vol"][t_i] = np.nan_to_num(v_arr, nan=0.0).astype(np.float32)
    views["amt"][t_i] = np.nan_to_num(a_arr, nan=0.0).astype(np.float32)

    if st["l2_accepted"] is not None and "l2_88" in views:
        import zstandard as zstd
        rec_l2 = st["l2_accepted"][d]
        raw_zst = daily_bytes(
            d,
            {"path": str(Path(rec_l2["root"]) / "daily" / f"{d}.jsonl.zst"), "sha256": rec_l2["result_sha256"]},
            suffix=".jsonl.zst",
        )
        with zstd.ZstdDecompressor().stream_reader(raw_zst) as stream:
            buf = stream.read(16 * 1024**2 + 1)
        if len(buf) > 16 * 1024**2:
            raise ValueError(f"{d} L2 计数文件超过 16MiB 上限")
        l2_keys, l2_diff, _ = decode_l2(buf, d)
        code_to_j = st["code_to_j"]
        dst_j = [code_to_j[c] for c in l2_keys if c in code_to_j]
        src_j = [i for i, c in enumerate(l2_keys) if c in code_to_j]
        if dst_j:
            views["l2_88"][t_i, dst_j] = l2_diff[src_j].astype(np.int32)
    _malloc_trim()
    return t_i


_G_W3_EXP: dict[str, Any] = {}


def _init_w3_export_worker(
    all_codes: tuple[str, ...],
    shm_specs: dict[str, tuple[str, tuple[int, ...], str]],
    stage_dir: str,
    final_mf_dir: str,
    use_s3_pub: bool,
) -> None:
    _limit_blas_threads()
    _maybe_constrain_worker_io()
    try:
        pa.set_cpu_count(1)
        pa.set_io_thread_count(2)
    except Exception:
        pass
    shms: dict[str, shared_memory.SharedMemory] = {}
    views: dict[str, np.ndarray] = {}
    for k, (s_name, shape, dt_str) in shm_specs.items():
        s = _open_shm_untracked(s_name)
        shms[k] = s
        views[k] = np.ndarray(shape, dtype=np.dtype(dt_str), buffer=s.buf)
    publisher = None
    if use_s3_pub:
        from algobench.artifact_io import ObjectPublication
        publisher = ObjectPublication.for_path(Path(final_mf_dir))
    _G_W3_EXP.clear()
    _G_W3_EXP.update(
        all_codes=all_codes,
        shms=shms,
        views=views,
        stage_dir=Path(stage_dir),
        final_mf_dir=Path(final_mf_dir),
        publisher=publisher,
    )


def _w3_export_day_worker(task: tuple[int, str, np.ndarray, np.ndarray, np.ndarray]) -> dict[str, Any]:
    d_i, d_str, c_sub, peer_idx_sub, peer_w_sub = task
    st = _G_W3_EXP
    v = st["views"]
    codes_sub = [st["all_codes"][int(j)] for j in c_sub.tolist()]
    l2_sub = v["l2_88"][d_i, c_sub] if "l2_88" in v else None

    table, diag = compute_day_w3_minute_features_arrays(
        day_str=d_str,
        codes=codes_sub,
        close_1m=v["close"][d_i, c_sub],
        low_1m=v["low"][d_i, c_sub],
        high_1m=v["high"][d_i, c_sub],
        vol_1m=v["vol"][d_i, c_sub],
        amt_1m=v["amt"][d_i, c_sub],
        l1_open=v["l1_open"][d_i, c_sub],
        l1_limit_up=v["l1_limit_up"][d_i, c_sub],
        l1_limit_down=v["l1_limit_down"][d_i, c_sub],
        lag_amount=v["lag_amount"][d_i, c_sub],
        lag_mcap=v["lag_mcap"][d_i, c_sub],
        ind_codes=v["ind_code_idx"][d_i, c_sub],
        pool_idx=v["pool_idx"][d_i, c_sub],
        beta_h_5m=v["beta_h_5m"][d_i, c_sub],
        fut_ret_5m_bp=v["fut_ret_5m_bp"][d_i],
        grid18_vol20_15m_bp=v["grid18_vol20_15m_bp"][d_i, c_sub],
        concept_peer_idx=peer_idx_sub,
        concept_peer_weights=peer_w_sub,
        l2_inc88=l2_sub,
    )
    stage_p = st["stage_dir"] / f"{d_str}.parquet"
    size_bytes, digest = write_parquet_zstd(table, stage_p, compression_level=3)
    dst_p = st["final_mf_dir"] / f"{d_str}.parquet"
    _publish_staged_file(stage_p, dst_p, publisher=st["publisher"])
    del table
    _malloc_trim()

    diag["bytes"] = size_bytes
    diag["sha256"] = digest
    diag["relative_path"] = f"{st['final_mf_dir'].name}/{d_str}.parquet"
    return diag


def _load_l1_market_history(
    market: str,
    days: tuple[str, ...],
    catalog: DevSealedCatalog,
) -> tuple[pd.DataFrame, list[str]]:
    from prepare_szse344_model_inputs import L1_MANIFEST_SHA, L1_ROOT

    mkt_l1 = "szse" if market == "XSHE" else "sse"
    code_re = r"^(?:00|30)\d{4}$" if market == "XSHE" else r"^(?:60\d|688)\d{3}$"
    l1_man = json.loads(read_bytes({"path": str(L1_ROOT / "manifest.json"), "sha256": L1_MANIFEST_SHA}))
    l1_cols = [
        "date", "code", "market", "prev_close", "open", "close", "high", "low",
        "limit_up", "limit_down", "volume", "total_turnover", "circulation_a",
    ]
    max_ym = max(days)[:7]
    l1_recs = [rec for rec in l1_man["files"] if "2023-11" <= rec["month"] <= max_ym]

    def _read_m(rec: dict[str, Any]) -> pd.DataFrame:
        df = catalog.read_parquet(rec, columns=l1_cols).to_pandas()
        df["date_s"] = df["date"].astype(str).str[:10]
        df["code"] = df["code"].astype(str).str.zfill(6)
        return df.loc[
            df["market"].eq(mkt_l1)
            & (df["date_s"] <= max(days))
            & df["code"].str.match(code_re)
        ]

    with ThreadPoolExecutor(max_workers=4) as p_l1:
        frames = list(p_l1.map(_read_m, l1_recs))
    l1_all = pd.concat(frames, ignore_index=True)
    hist_days = sorted(l1_all["date_s"].unique().tolist())
    return l1_all, hist_days


def _load_pit_industries_with_names(
    days: tuple[str, ...],
    ind_root: Path,
    ind_manifest_sha: str,
    *,
    catalog: DevSealedCatalog,
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    """同时加载事前申万一级行业代码 (`provider_industry_code`) 与中文行业名 (`industry_name`/`industry`)，单次读取零重复 I/O。"""
    man_raw = read_bytes({"path": str(ind_root / "TRANSFER_MANIFEST.json"), "sha256": ind_manifest_sha})
    files = {
        f["path"]: f
        for f in json.loads(man_raw)["files"]
        if f["path"].startswith("industry/") and f["path"].endswith(".parquet")
    }
    stamps = sorted(Path(p).stem for p in files if Path(p).stem <= END)
    day_to_stamp: dict[str, str] = {}
    for d in days:
        prev_stamps = [s for s in stamps if s < d]
        if not prev_stamps:
            raise ValueError(f"{d} 缺少事前行业快照")
        day_to_stamp[d] = prev_stamps[-1]
    code_by_stamp: dict[str, dict[str, str]] = {}
    name_by_stamp: dict[str, dict[str, str]] = {}
    for s in sorted(set(day_to_stamp.values())):
        rel = f"industry/{s}.parquet"
        rec = dict(files[rel], path=str(ind_root / rel))
        df = catalog.read_parquet(rec, columns=["code", "provider_industry_code", "industry"], partition_date=s).to_pandas()
        codes = df.code.astype(str).str.zfill(6).tolist()
        ind_codes = df.provider_industry_code.fillna("UNKNOWN").astype(str).tolist()
        ind_names = df.industry.fillna("").astype(str).tolist()
        code_by_stamp[s] = dict(zip(codes, ind_codes))
        name_by_stamp[s] = dict(zip(codes, ind_names))
    return (
        {d: code_by_stamp[day_to_stamp[d]] for d in days},
        {d: name_by_stamp[day_to_stamp[d]] for d in days},
    )


def _prepare_w3_market_state(
    market: str,
    days: tuple[str, ...],
    request: Mapping[str, Any],
    catalog: DevSealedCatalog,
    scratch: Path,
    *,
    return_raw_d130_stock: bool = False,
) -> dict[str, Any]:
    """统一加载单市 L1/行业/池/期货/130 列/分钟线与 L2，并计算严格 `<= T-1` 先验（零 Y 标签路径）。"""
    src_cfg = request["multi_sources"]
    n_days = len(days)

    with ThreadPoolExecutor(max_workers=4) as mp_pool:
        f_l1 = mp_pool.submit(_load_l1_market_history, market, days, catalog)
        f_ind = mp_pool.submit(
            _load_pit_industries_with_names, days, Path(src_cfg["industry_root"]), src_cfg["industry_manifest_sha"], catalog=catalog
        )
        f_pool = mp_pool.submit(
            _load_pit_pools, days, Path(src_cfg["components_root"]), src_cfg["components_sha"], src_cfg["prior_sets"], catalog=catalog
        )
        f_fut = mp_pool.submit(
            _load_futures_intraday_1m, days, Path(src_cfg["futures_root"]), src_cfg["futures_manifest_sha"], catalog=catalog
        )
        l1_all, hist_days = f_l1.result()
        ind_by_day, ind_name_by_day = f_ind.result()
        pool_by_day = f_pool.result()
        fut_ret_1m, _, fut_ret_5m, _, _, _ = f_fut.result()

    l1_dev_act = set(
        l1_all.loc[
            l1_all["date_s"].isin(set(days)) & (pd.to_numeric(l1_all["volume"], errors="coerce") > 0),
            "code",
        ].tolist()
    )
    all_codes = tuple(sorted(l1_dev_act))
    if not all_codes:
        raise RuntimeError(f"{market}: 活跃股票池为空")
    n_codes = len(all_codes)
    codes_sorted_arr = np.asarray(all_codes)
    is_alt_board = np.array(
        [c.startswith("30") if market == "XSHE" else c.startswith("688") for c in all_codes],
        dtype=bool,
    )

    hist_days_arr = np.asarray(hist_days)
    h_len = len(hist_days)
    h_map = {d: i for i, d in enumerate(hist_days)}
    l1_all = l1_all.loc[l1_all["code"].isin(set(all_codes))]
    h_mat = {
        k: np.full((h_len, n_codes), np.nan, dtype=np.float64)
        for k in ("prev_close", "open", "close", "high", "low", "limit_up", "limit_down", "volume", "total_turnover", "circulation_a")
    }
    d_pos = np.searchsorted(hist_days_arr, l1_all["date_s"].to_numpy())
    c_pos = np.searchsorted(codes_sorted_arr, l1_all["code"].to_numpy())
    for k in h_mat:
        h_mat[k][d_pos, c_pos] = pd.to_numeric(l1_all[k], errors="coerce").to_numpy(np.float64)
    del l1_all, d_pos, c_pos

    valid_trade_h = (
        np.isfinite(h_mat["volume"]) & (h_mat["volume"] > 0.0)
        & np.isfinite(h_mat["close"]) & (h_mat["close"] > 0.0)
        & np.isfinite(h_mat["prev_close"]) & (h_mat["prev_close"] > 0.0)
    )
    ret_dec_h = np.where(valid_trade_h, h_mat["close"] / np.maximum(h_mat["prev_close"], 1e-6) - 1.0, np.nan)
    to_h = np.where(np.isfinite(h_mat["total_turnover"]) & (h_mat["total_turnover"] >= 0.0), h_mat["total_turnover"], 0.0)
    mcap_h = np.where(
        np.isfinite(h_mat["circulation_a"]) & (h_mat["circulation_a"] > 0.0) & np.isfinite(h_mat["close"]) & (h_mat["close"] > 0.0),
        h_mat["circulation_a"] * h_mat["close"],
        to_h * 20.0,
    )
    prev_mcap_h = np.vstack([np.zeros((1, n_codes), dtype=np.float64), mcap_h[:-1]])
    mkt_ret_h = compute_xshe_mkt_daily_return(ret_dec_h, valid_trade_h, prev_mcap_h)

    dev_hi = [h_map[d] for d in days]
    beta_20d_mkt = compute_rolling_beta_20d_mkt(
        ret_dec_h, valid_trade_h, mkt_ret_h, dev_hi,
        window=BETA_20D_WINDOW, min_obs=BETA_20D_MIN_OBS,
        clip_low=BETA_20D_CLIP_LOW, clip_high=BETA_20D_CLIP_HIGH, fallback=BETA_20D_FALLBACK,
    )

    # 行业映射（<= T-1 PIT）
    ind_vocab_list = sorted({ind_by_day[d].get(c, "UNKNOWN") for d in days for c in all_codes})
    ind_to_id = {name: idx for idx, name in enumerate(ind_vocab_list)}
    ind_code_idx = np.empty((n_days, n_codes), dtype=np.int32)
    pool_idx = np.empty((n_days, n_codes), dtype=np.int32)
    for t_i, d in enumerate(days):
        imap = ind_by_day[d]
        pmap = pool_by_day[d]
        ind_code_idx[t_i] = [ind_to_id[imap.get(c, "UNKNOWN")] for c in all_codes]
        pool_idx[t_i] = [POOL_TO_IDX.get(pmap.get(c, "other"), POOL_TO_IDX["other"]) for c in all_codes]

    # 计算历史日度 Barra 残差收益，供 [T-20, T-1] 跨行业概念联动矩阵使用
    resid_ret_h = np.full((h_len, n_codes), np.nan, dtype=np.float32)
    log_m_h = np.log10(1.0 + np.maximum(prev_mcap_h, 0.0))
    for hi in range(h_len):
        hd = hist_days[hi]
        ok_hi = valid_trade_h[hi]
        if int(np.sum(ok_hi)) < 10:
            continue
        if hd in ind_by_day:
            imap = ind_by_day[hd]
            ind_hi = np.array([ind_to_id.get(imap.get(all_codes[j], "UNKNOWN"), 0) for j in np.flatnonzero(ok_hi)], dtype=np.int32)
        else:
            ind_hi = ind_code_idx[0, ok_hi]
        _, res = barra_residualize_day(ret_dec_h[hi, ok_hi] * 1e4, log_m_h[hi, ok_hi], ind_hi)
        resid_ret_h[hi, ok_hi] = np.clip(res, -2500.0, 2500.0).astype(np.float32)

    # 提取开发日日频切片与 <= T-1 基线日波动率
    l1_open = h_mat["open"][dev_hi]
    l1_prev_close = h_mat["prev_close"][dev_hi]
    l1_limit_up = h_mat["limit_up"][dev_hi]
    l1_limit_down = h_mat["limit_down"][dev_hi]
    l1_volume = np.where(np.isfinite(h_mat["volume"][dev_hi]), h_mat["volume"][dev_hi], 0.0)
    lag_amount = np.vstack([to_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
    lag_mcap = np.vstack([mcap_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])

    stock_vol_daily_bp = np.full((n_days, n_codes), 150.0, dtype=np.float32)
    for ti, hi in enumerate(dev_hi):
        lo = max(0, hi - 20)
        if hi - lo >= 5:
            w = ret_dec_h[lo:hi] * 1e4
            ok_w = np.isfinite(w)
            cnt_w = np.sum(ok_w, axis=0)
            m_w = np.sum(np.where(ok_w, w, 0.0), axis=0) / np.maximum(cnt_w, 1)
            v_w = np.sum(np.where(ok_w, (w - m_w[None, :]) ** 2, 0.0), axis=0) / np.maximum(cnt_w - 1, 1)
            stock_vol_daily_bp[ti] = np.where(cnt_w >= 5, np.clip(np.sqrt(v_w), 20.0, 800.0), 150.0).astype(np.float32)

    del h_mat, ret_dec_h, prev_mcap_h, to_h, mcap_h, log_m_h

    # 加载王ly 130 列 SSE+/SZSE+ 物理截断切片（<= 2025-09-30）
    d130_dir = Path(request["sealed_130col_dir"])
    d130_manifest = materialize_wangly_130col_dev_sealed(market, d130_dir, max_date=DEV_MAX_DATE)
    d130_composites, d130_raw_stock, d130_diag = load_wangly_130col_priors(
        market=market,
        days=days,
        all_codes=all_codes,
        ind_by_day=ind_by_day,
        ind_name_by_day=ind_name_by_day,
        stock_vol_daily_bp=stock_vol_daily_bp,
        beta_20d_mat=beta_20d_mkt,
        d130_manifest=d130_manifest,
        catalog=catalog,
        return_stock_raw_variants=return_raw_d130_stock,
        active_mask_2d=(l1_volume > 0.0),
    )

    # 加载 1m 分钟线与 XSHE 88 截点 L2（SharedMemory 零拷贝多进程）
    l2_accepted = None
    if market == "XSHE":
        l2_accepted = json.loads(
            read_bytes({"path": str(ROOT / "szse-full683-20261124/complete.json"), "sha256": request["l2_sha256"]})
        )["accepted"]

    core_shms: dict[str, shared_memory.SharedMemory] = {}

    def _make_shm(key: str, shape: tuple[int, ...], dt: Any, fill: float | int = 0) -> np.ndarray:
        nbytes = int(np.prod(shape)) * np.dtype(dt).itemsize
        s = shared_memory.SharedMemory(create=True, size=max(1, nbytes))
        core_shms[key] = s
        arr = np.ndarray(shape, dtype=dt, buffer=s.buf)
        arr.fill(fill)
        return arr

    close_1m = _make_shm("close", (n_days, n_codes, 240), np.float32, np.nan)
    low_1m = _make_shm("low", (n_days, n_codes, 240), np.float32, np.nan)
    high_1m = _make_shm("high", (n_days, n_codes, 240), np.float32, np.nan)
    vol_1m = _make_shm("vol", (n_days, n_codes, 240), np.float32, 0.0)
    amt_1m = _make_shm("amt", (n_days, n_codes, 240), np.float32, 0.0)
    l2_88 = _make_shm("l2_88", (n_days, n_codes, 88, 4), np.int32, 0) if market == "XSHE" else None

    shm_names_i = {k: core_shms[k].name for k in core_shms}
    intra_workers = min(14, max(1, n_days))
    if os.name == "posix" and intra_workers > 1:
        with ProcessPoolExecutor(
            max_workers=intra_workers,
            mp_context=_mp_forkserver_ctx(),
            initializer=_init_w3_intraday_worker,
            initargs=(market, n_days, n_codes, all_codes, l2_accepted, shm_names_i),
        ) as i_pool:
            list(i_pool.map(_w3_intraday_day_worker, enumerate(days)))
    else:
        _init_w3_intraday_worker(market, n_days, n_codes, all_codes, l2_accepted, shm_names_i)
        for task in enumerate(days):
            _w3_intraday_day_worker(task)

    # 严格 <= T-1 日内 6 期限因果 beta_h 与 grid18_vol20_15m_bp
    beta_h_map = compute_rolling_intraday_horizon_betas(
        close_1m=close_1m,
        pool_idx=pool_idx,
        fut_close_1m_bp=fut_ret_1m,
        beta_20d_mkt=beta_20d_mkt,
        window=BETA_20D_WINDOW,
    )
    grid18_vol = compute_ex_ante_grid18_vol20_15m_prior(
        close_1m, l1_open, l1_limit_up, l1_limit_down, lag_mcap, ind_code_idx
    )

    gap_barra_mat = np.full((n_days, n_codes), np.nan, dtype=np.float32)
    day_active_codes: list[np.ndarray] = []
    for di in range(n_days):
        act_j = np.flatnonzero(l1_volume[di] > 0.0).astype(np.int32)
        day_active_codes.append(act_j)
        if len(act_j):
            gap_barra_mat[di, act_j] = compute_overnight_gap_barra_resid_day(
                l1_open=l1_open[di, act_j],
                l1_prev_close=l1_prev_close[di, act_j],
                close_0931=close_1m[di, act_j, 0],
                lag_mcap=lag_mcap[di, act_j],
                ind_codes=ind_code_idx[di, act_j],
            )

    _ = scratch
    return {
        "market": market,
        "days": days,
        "all_codes": all_codes,
        "is_alt_board": is_alt_board,
        "dev_hi": dev_hi,
        "ind_code_idx": ind_code_idx,
        "pool_idx": pool_idx,
        "l1_open": l1_open,
        "l1_prev_close": l1_prev_close,
        "l1_limit_up": l1_limit_up,
        "l1_limit_down": l1_limit_down,
        "l1_volume": l1_volume,
        "lag_amount": lag_amount,
        "lag_mcap": lag_mcap,
        "beta_20d_mkt": beta_20d_mkt,
        "beta_h_map": beta_h_map,
        "gap_barra_mat": gap_barra_mat,
        "d130_composites": d130_composites,
        "d130_raw_stock": d130_raw_stock,
        "d130_diag": d130_diag,
        "fut_ret_1m": fut_ret_1m,
        "fut_ret_5m": fut_ret_5m,
        "grid18_vol": grid18_vol,
        "day_active_codes": day_active_codes,
        "resid_ret_h": resid_ret_h,
        "valid_trade_h": valid_trade_h,
        "close_1m": close_1m,
        "low_1m": low_1m,
        "high_1m": high_1m,
        "vol_1m": vol_1m,
        "amt_1m": amt_1m,
        "l2_88": l2_88,
        "core_shms": core_shms,
    }


def _close_shms(shms: dict[str, shared_memory.SharedMemory]) -> None:
    for s_obj in shms.values():
        try:
            s_obj.close()
        except Exception:
            pass
        try:
            s_obj.unlink()
        except Exception:
            pass
    shms.clear()


def _verify_exported_w3_bridge_dir(
    out_dir: Path,
    market: str,
    expected_days: Sequence[str],
    sample_minute_days: Sequence[str],
) -> dict[str, Any]:
    tag = market.lower()
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    dp_path = out_dir / f"daily_priors_w3_{tag}.parquet"
    dp_tbl = cat.read_parquet(dp_path, date_col="date")
    if dp_tbl.schema.names != list(W3_DAILY_PRIOR_ALL_COLUMNS):
        raise RuntimeError(f"{dp_path.name} 列名不匹配: {dp_tbl.schema.names}")
    for f in W3_DAILY_PRIORS_ARROW_SCHEMA:
        if dp_tbl.schema.field(f.name).type != f.type:
            raise RuntimeError(f"{dp_path.name} 列 {f.name} 类型不符")
    dp_dates = sorted(set(dp_tbl["date"].to_pylist()))
    if dp_dates != sorted(expected_days) or max(dp_dates) > DEV_MAX_DATE:
        raise RuntimeError(f"{dp_path.name} 日期范围不匹配")
    if dp_tbl.select(["date", "code"]).to_pandas().duplicated().any():
        raise RuntimeError(f"{dp_path.name} 主键重复")

    mf_dir = out_dir / f"minute_features_w3_{tag}"
    actual_files = sorted(p.name for p in mf_dir.glob("*.parquet"))
    expected_files = sorted(f"{d}.parquet" for d in expected_days)
    if actual_files != expected_files:
        raise RuntimeError(f"{mf_dir.name} 文件数不匹配: {len(actual_files)} != {len(expected_files)}")

    checked_rows = 0
    for d in sample_minute_days:
        p = mf_dir / f"{d}.parquet"
        tbl = cat.read_parquet(p, partition_date=d, date_col="date")
        if tbl.schema.names != list(W3_MINUTE_ALL_COLUMNS):
            raise RuntimeError(f"{p.name} 列名不匹配")
        m_idx = tbl["minute_idx"].to_numpy()
        b_ns = tbl["bar_end_ns"].to_numpy()
        f_ns = tbl["fut_avail_ns"].to_numpy()
        if int(m_idx.min()) != 0 or int(m_idx.max()) != 239:
            raise RuntimeError(f"{p.name} minute_idx 越界")
        if not np.all(f_ns - b_ns == FUTURES_1M_DELIVERY_LAG_NS):
            raise RuntimeError(f"{p.name} fut_avail_ns != bar_end_ns + 5s")
        lunch_m = (m_idx >= IDX_1301) & (m_idx <= IDX_1301 + 2)
        if np.any(np.isfinite(tbl["w3_f3_shock_wick_replenishment_resilience_3m"].to_numpy()[lunch_m])):
            raise RuntimeError(f"{p.name} 午休 13:01..13:03 泄漏")
        lunch_5 = (m_idx >= IDX_1301) & (m_idx <= IDX_1301 + 4)
        if np.any(np.isfinite(tbl["w3_f1_ind_megacap_to_small_spillover_5m_loo_bp"].to_numpy()[lunch_5])):
            raise RuntimeError(f"{p.name} 午休 13:01..13:05 泄漏")
        lunch_fut = (m_idx >= IDX_1301) & (m_idx <= IDX_1301 + 5)
        for f_col in ("w3_f4_mkt_crash_beta_overshoot_5m_bp", "w3_f4_limit_squeeze_vol_hazard"):
            if np.any(np.isfinite(tbl[f_col].to_numpy()[lunch_fut])):
                raise RuntimeError(f"{p.name} {f_col} 期指 +5s 缓冲午休 13:01..13:06 泄漏")
        lunch_15 = (m_idx >= IDX_1301) & (m_idx <= IDX_1301 + 14)
        if np.any(np.isfinite(tbl["w3_f2_active_flow_persistence_15m_vs_pulse"].to_numpy()[lunch_15])):
            raise RuntimeError(f"{p.name} 午休 13:01..13:15 泄漏")
        checked_rows += len(tbl)

    return {
        "daily_priors_rows_verified": int(len(dp_tbl)),
        "minute_files_present": len(actual_files),
        "minute_files_deep_verified": len(sample_minute_days),
        "minute_rows_deep_verified": int(checked_rows),
        "max_date_verified": max(dp_dates),
        "schema_and_types_matched": True,
        "lunch_isolation_verified": True,
        "primary_key_unique_verified": True,
    }


def run_warmup_factor_screening_market(
    *,
    market: str,
    request: Mapping[str, Any],
    out_dir: str | Path,
    scratch_root: str | Path | None = None,
    ledger_version: str = "v2",
) -> dict[str, Any]:
    """阶段 1 预热期 117 日（严格 `<= '2024-06-28'`）全 6 期限 P9 正交筛选与 A1 可得时钟门禁验证。"""
    if market not in SUPPORTED_MARKETS:
        raise ValueError(f"不支持的市场: {market!r}")
    _limit_blas_threads()
    t0 = time.perf_counter()

    book_path = Path(request["book_json_path"])
    assert_frozen_identities(book_path, enforce_book_sha=bool(request.get("enforce_frozen_book_sha", True)))
    catalog = DevSealedCatalog(max_date=DEV_MAX_DATE, manifest_path=Path(request["catalog_manifest_path"]))
    spread_table = Stage0MarketHalfSpreadTable.from_stage0_book_json(
        json.loads(book_path.read_text(encoding="utf-8")), market=market
    )

    factors_meta = _open_native_collection("XSHE", Path(scratch_root or "/tmp") / f"w3_meta_{market}")
    full_days = calendar(factors_meta.dates)
    warmup_days = tuple(d for d in full_days if d <= WARMUP_CUTOFF_DATE)
    fw_pre = assert_phase1_warmup_label_firewall(warmup_days, require_exact_117_days=True)
    _log_stage_progress(f"w3_warmup_start(market={market},days={len(warmup_days)})", t0)

    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    scratch = Path(scratch_root).resolve() if scratch_root is not None else (out_path / f"_scratch_warmup_{market.lower()}")
    scratch.mkdir(parents=True, exist_ok=True)

    st = _prepare_w3_market_state(
        market, warmup_days, request, catalog, scratch, return_raw_d130_stock=True
    )
    try:
        n_days = len(warmup_days)
        all_codes = st["all_codes"]
        n_codes = len(all_codes)
        is_alt = st["is_alt_board"]
        close_1m = st["close_1m"]
        low_1m = st["low_1m"]
        high_1m = st["high_1m"]
        vol_1m = st["vol_1m"]
        amt_1m = st["amt_1m"]
        l1_open = st["l1_open"]
        l1_lu = st["l1_limit_up"]
        l1_ld = st["l1_limit_down"]
        lag_a = st["lag_amount"]
        lag_m = st["lag_mcap"]
        ind_c_all = st["ind_code_idx"]
        pool_all = st["pool_idx"]
        bh5_all = st["beta_h_map"]["beta_h_5m"]
        fut5 = st["fut_ret_5m"]
        g18_vol = st["grid18_vol"]
        gap_mat = st["gap_barra_mat"]
        d130_comps = st["d130_composites"]
        d130_raw_stock = st["d130_raw_stock"]
        resid_ret_h = st["resid_ret_h"]
        valid_trade_h = st["valid_trade_h"]
        dev_hi = st["dev_hi"]
        l2_88 = st["l2_88"]

        # 构造严格限于 <= 2024-06-28 的无跨界 F5 终端估值表（用未复权 last_c 累乘，绝不重复除权）
        adj_w = np.ones((n_days, n_codes), dtype=np.float64)
        raw_c_last = np.where(np.isfinite(close_1m[:, :, -1]) & (close_1m[:, :, -1] > 0.0), close_1m[:, :, -1].astype(np.float64), l1_open.astype(np.float64))
        last_unadj_c = raw_c_last[0].copy()
        econ_c_w = np.empty((n_days, n_codes), dtype=np.float64)
        econ_c_w[0] = raw_c_last[0]
        for ti in range(1, n_days):
            rc = raw_c_last[ti]
            pc = st["l1_prev_close"][ti]
            obs = np.isfinite(rc) & (rc > 0.0)
            ok_r = obs & np.isfinite(last_unadj_c) & (last_unadj_c > 0.0) & np.isfinite(pc) & (pc > 0.0)
            ratio = np.where(ok_r, last_unadj_c / np.where(ok_r, pc, 1.0), 1.0)
            ratio = np.where(np.abs(ratio - 1.0) < 1e-6, 1.0, ratio)
            adj_w[ti] = np.where(ok_r, adj_w[ti - 1] * ratio, adj_w[ti - 1])
            econ_c_w[ti] = rc * adj_w[ti]
            last_unadj_c = np.where(obs, rc, last_unadj_c)
        _, _, _, _, _, _, term_mark_w, _, _ = precompute_f5_cross_day_tables(
            low_1m, high_1m, vol_1m, amt_1m, l1_ld, l1_lu, adj_w, econ_c_w
        )

        # 在 117 预热日 × 6 个代表性均匀日内截点 (覆盖早盘、盘中、午后与尾盘) 构造纯净残差标签与候选矩阵
        sample_slot_pos = (1, 3, 6, 9, 12, 16)  # 09:35, 09:45, 10:20, 11:05, 13:25, 14:45
        sample_mins = [GRID_18_INDICES[p] for p in sample_slot_pos]
        sample_slots = [GRID_18_SLOT_KEYS[p] for p in sample_slot_pos]

        # 收集每日有效行
        row_dates: list[str] = []
        row_slots: list[str] = []
        row_dec_ns: list[np.ndarray] = []
        row_half_sp: list[np.ndarray] = []
        row_liq: list[np.ndarray] = []
        row_ind: list[np.ndarray] = []
        row_mcap: list[np.ndarray] = []
        row_b_in: list[np.ndarray] = []
        row_a_in: list[np.ndarray] = []
        row_e_px: dict[str, list[np.ndarray]] = {h: [] for h in WAVE3_EVAL_HORIZONS}
        row_f5_lock_any: list[np.ndarray] = []
        row_term_mark: list[np.ndarray] = []
        row_base_feats: list[np.ndarray] = []
        cand_col_names = list(W3_MINUTE_ALL_FEATURE_COLUMNS) + list(D130_COMPOSITE_COLS)
        row_cands: dict[str, list[np.ndarray]] = {cn: [] for cn in cand_col_names}
        row_d130_raw: dict[str, list[np.ndarray]] = {vid: [] for vid in sorted(d130_raw_stock.keys())}

        for di, d_str in enumerate(warmup_days):
            c_sub = st["day_active_codes"][di]
            if len(c_sub) < 20:
                continue
            hi = dev_hi[di]
            lo_h = max(0, hi - 20)
            p_idx_d, p_w_d = compute_causal_concept_peer_weights_day(
                resid_ret_h[lo_h:hi][:, c_sub],
                valid_trade_h[lo_h:hi][:, c_sub],
                ind_c_all[di, c_sub],
                lag_a[di, c_sub],
                [all_codes[int(j)] for j in c_sub.tolist()],
            )
            mf_tbl, _ = compute_day_w3_minute_features_arrays(
                day_str=d_str,
                codes=[all_codes[int(j)] for j in c_sub.tolist()],
                close_1m=close_1m[di, c_sub],
                low_1m=low_1m[di, c_sub],
                high_1m=high_1m[di, c_sub],
                vol_1m=vol_1m[di, c_sub],
                amt_1m=amt_1m[di, c_sub],
                l1_open=l1_open[di, c_sub],
                l1_limit_up=l1_lu[di, c_sub],
                l1_limit_down=l1_ld[di, c_sub],
                lag_amount=lag_a[di, c_sub],
                lag_mcap=lag_m[di, c_sub],
                ind_codes=ind_c_all[di, c_sub],
                pool_idx=pool_all[di, c_sub],
                beta_h_5m=bh5_all[di, c_sub],
                fut_ret_5m_bp=fut5[di],
                grid18_vol20_15m_bp=g18_vol[di, c_sub],
                concept_peer_idx=p_idx_d,
                concept_peer_weights=p_w_d,
                l2_inc88=l2_88[di, c_sub] if l2_88 is not None else None,
            )
            n_s = len(c_sub)
            mf_mats = {
                cn: mf_tbl[cn].to_numpy().reshape(n_s, 240).astype(np.float64)
                for cn in W3_MINUTE_ALL_FEATURE_COLUMNS
            }
            del mf_tbl
            c_sub_close = close_1m[di, c_sub].astype(np.float64)
            c_sub_amt = amt_1m[di, c_sub].astype(np.float64)
            cum_amt = np.cumsum(c_sub_amt, axis=1)
            cum_vol = np.cumsum(vol_1m[di, c_sub].astype(np.float64), axis=1)
            cum_vwap = np.divide(cum_amt, cum_vol, out=np.maximum(c_sub_close, 1e-6), where=cum_vol > 0.0)
            alt_sub = is_alt[c_sub]
            pool_sub = pool_all[di, c_sub]
            lu_sub = l1_lu[di, c_sub]
            ld_sub = l1_ld[di, c_sub]
            op_sub = l1_open[di, c_sub]

            for mi, sl_name in zip(sample_mins, sample_slots):
                p_in = c_sub_close[:, mi]
                hs_vec = spread_table.lookup_minute_vec(alt_sub, pool_sub, mi)
                tick_floor = np.where(np.isfinite(p_in) & (p_in > 0.0), 50.0 / np.maximum(p_in, 1e-6), hs_vec)
                eff_hs = np.maximum(hs_vec, tick_floor)
                ok_in = (
                    np.isfinite(p_in) & (p_in > 0.0)
                    & np.isfinite(lu_sub) & np.isfinite(ld_sub) & (lu_sub > ld_sub)
                    & (p_in < lu_sub - LIMIT_EPS) & (p_in > ld_sub + LIMIT_EPS)
                )
                sel = np.flatnonzero(ok_in)
                if len(sel) < 20:
                    continue
                m_sel = len(sel)
                row_dates.extend([d_str] * m_sel)
                row_slots.extend([sl_name] * m_sel)
                row_dec_ns.append(np.full(m_sel, int(CLOCK_NS[mi]), dtype=np.int64))
                row_half_sp.append(eff_hs[sel])
                row_liq.append(np.maximum(lag_a[di, c_sub[sel]], 0.0))
                row_ind.append(ind_c_all[di, c_sub[sel]])
                row_mcap.append(np.log10(1.0 + np.maximum(lag_m[di, c_sub[sel]], 0.0)))
                hf = eff_hs[sel] * 1e-4
                row_b_in.append(p_in[sel] * (1.0 - hf))
                row_a_in.append(p_in[sel] * (1.0 + hf))
                row_term_mark.append(term_mark_w[di, c_sub[sel]] / np.maximum(adj_w[di, c_sub[sel]], 1e-9))

                lock_any = np.zeros(m_sel, dtype=bool)
                for h_k in WAVE3_EVAL_HORIZONS:
                    m_out = exit_minute_for_horizon_w3(mi, h_k)
                    p_out = c_sub_close[sel, m_out]
                    ok_out = np.isfinite(p_out) & (p_out > 0.0)
                    p_clean = np.where(ok_out, p_out, p_in[sel])
                    is_lk = (
                        (~ok_out)
                        | (p_clean >= lu_sub[sel] - LIMIT_EPS)
                        | (p_clean <= ld_sub[sel] + LIMIT_EPS)
                    )
                    if h_k == "15m":
                        lock_any = is_lk
                    row_e_px[h_k].append(np.where(ok_out, p_out, term_mark_w[di, c_sub[sel]] / np.maximum(adj_w[di, c_sub[sel]], 1e-9)))
                row_f5_lock_any.append(lock_any)

                # 既有基座正交投影组（r1, r3, r5, path_open, vwap_dev, gap_barra）
                p_prev1 = c_sub_close[sel, mi - 1] if mi > 0 else op_sub[sel]
                p_prev3 = c_sub_close[sel, mi - 3] if mi >= 3 else op_sub[sel]
                p_prev5 = c_sub_close[sel, mi - 5] if mi >= 5 else op_sub[sel]
                b_mat = np.column_stack([
                    np.nan_to_num(1e4 * (p_in[sel] / np.maximum(p_prev1, 1e-6) - 1.0), nan=0.0),
                    np.nan_to_num(1e4 * (p_in[sel] / np.maximum(p_prev3, 1e-6) - 1.0), nan=0.0),
                    np.nan_to_num(1e4 * (p_in[sel] / np.maximum(p_prev5, 1e-6) - 1.0), nan=0.0),
                    np.nan_to_num(1e4 * (p_in[sel] / np.maximum(op_sub[sel], 1e-6) - 1.0), nan=0.0),
                    np.nan_to_num(1e4 * (p_in[sel] / np.maximum(cum_vwap[sel, mi], 1e-6) - 1.0), nan=0.0),
                    np.nan_to_num(gap_mat[di, c_sub[sel]], nan=0.0),
                ])
                row_base_feats.append(np.clip(b_mat, -2500.0, 2500.0))

                for cn in W3_MINUTE_ALL_FEATURE_COLUMNS:
                    row_cands[cn].append(mf_mats[cn][sel, mi])
                for cn in D130_COMPOSITE_COLS:
                    row_cands[cn].append(d130_comps[cn][di, c_sub[sel]].astype(np.float64))
                for vid in row_d130_raw:
                    row_d130_raw[vid].append(d130_raw_stock[vid][di, c_sub[sel]].astype(np.float64))

        dates_arr = np.asarray(row_dates, dtype=object)
        slots_arr = np.asarray(row_slots, dtype=object)
        dec_ns_arr = np.concatenate(row_dec_ns)
        half_sp_arr = np.concatenate(row_half_sp)
        liq_arr = np.concatenate(row_liq)
        ind_arr = np.concatenate(row_ind)
        mcap_arr = np.concatenate(row_mcap)
        b_in_arr = np.concatenate(row_b_in)
        a_in_arr = np.concatenate(row_a_in)
        term_arr = np.concatenate(row_term_mark)
        lock_arr = np.concatenate(row_f5_lock_any)
        base_arr = np.vstack(row_base_feats)

        # P7 二次硬防火墙核验（标签计算前）
        fw = assert_phase1_warmup_label_firewall(dates_arr, require_exact_117_days=True)
        assert fw["warmup_dates_sha256"] == fw_pre["warmup_dates_sha256"]

        # 复用冻结 eval_kernel.compute_clean_label 构造全 6 期限纯净无摩擦残差标签（严格 through_date='2024-06-28'）
        clean_resid_by_h: dict[str, np.ndarray] = {}
        for h_k in WAVE3_EVAL_HORIZONS:
            e_px = np.concatenate(row_e_px[h_k])
            cl = compute_clean_label(
                dates=dates_arr,
                entry_bid1=b_in_arr,
                entry_ask1=a_in_arr,
                exit_bid1=e_px * (1.0 - half_sp_arr * 1e-4),
                exit_ask1=e_px * (1.0 + half_sp_arr * 1e-4),
                side="buy",
                slot_keys=slots_arr,
                industry_codes=ind_arr,
                log_mcap=mcap_arr,
                through_date=WARMUP_CUTOFF_DATE,
                terminal_mark_prices=term_arr,
            )
            clean_resid_by_h[h_k] = cl.residual_bp

        cand_map = {cn: np.concatenate(row_cands[cn]) for cn in cand_col_names}
        # 显式经 Opus A1 纯函数列级可得时钟门禁遮蔽全部 d130 与 raw130 列（09:35:05 前硬置 NaN）
        daily_raw_to_gate: dict[str, np.ndarray] = {cn: cand_map[cn] for cn in D130_COMPOSITE_COLS}
        raw_vid_fnames: dict[str, str] = {}
        for vid, parts in row_d130_raw.items():
            fname = f"w3_raw130_{vid.lower().replace('-', '_')}"
            raw_vid_fnames[vid] = fname
            daily_raw_to_gate[fname] = np.concatenate(parts)
        gated_daily_map, a1_gate_audit = apply_wave3_feature_availability_gate(
            daily_raw_to_gate,
            dec_ns_arr,
            decision_mode="grid",
            strict_unknown_columns=True,
        )
        for cn in D130_COMPOSITE_COLS:
            cand_map[cn] = gated_daily_map[cn]

        fam_map = dict(W3_FEATURE_FAMILY_MAP)
        role_map = dict(W3_FEATURE_ROLE_MAP)
        act_masks: dict[str, np.ndarray] = {}
        for cn in D130_COMPOSITE_COLS:
            act_masks[cn] = dec_ns_arr >= int(resolve_wave3_column_unlock_ns(cn, strict=True))
        for vid, fname in raw_vid_fnames.items():
            vec = gated_daily_map[fname]
            unlock_ns = int(resolve_wave3_column_unlock_ns(fname, strict=True))
            m_act = dec_ns_arr >= unlock_ns
            if np.any(m_act) and float(np.mean(np.isfinite(vec[m_act]))) >= 0.50:
                cand_map[fname] = vec
                act_masks[fname] = m_act
                fam_map[fname] = "wangly_130col_stock_variants"
                role_map[fname] = "alpha"

        ledger = screen_warmup_orthogonal_factors(
            market=market,
            dates=dates_arr,
            slot_keys=slots_arr,
            feature_available_at_ns=dec_ns_arr,
            decision_at_ns=dec_ns_arr,
            candidate_factors=cand_map,
            clean_residual_bp_by_horizon=clean_resid_by_h,
            arrival_half_spread_bp=half_sp_arr,
            prior_liquidity_rmb=liq_arr,
            base_factors=base_arr,
            f5_lock_flags=lock_arr,
            active_row_masks=act_masks,
            factor_family_map=fam_map,
            factor_role_map=role_map,
            fdr_q_threshold=DEFAULT_FDR_Q_THRESHOLD,
            min_abs_t=DEFAULT_MIN_ABS_T,
            max_abs_corr=DEFAULT_CLONE_DROP_ABS_CORR,
            orth_check_corr_low=DEFAULT_ORTH_CHECK_MIN_ABS_CORR,
            resid_min_abs_t=DEFAULT_RESID_MIN_ABS_T,
            resid_fdr_q_threshold=DEFAULT_RESID_FDR_Q_THRESHOLD,
            hazard_min_auc=DEFAULT_HAZARD_MIN_AUC,
            hazard_rescue_min_lift=DEFAULT_HAZARD_RESCUE_MIN_LIFT,
            hazard_rescue_min_auc=DEFAULT_HAZARD_RESCUE_MIN_AUC,
            hazard_rescue_min_delta_auc=DEFAULT_HAZARD_RESCUE_MIN_DELTA_AUC,
            hazard_rescue_min_delta_lift=DEFAULT_HAZARD_RESCUE_MIN_DELTA_LIFT,
            require_exact_117_days=True,
        )

        # 在 117 预热日内部子折上实测 fold_admission_fn 纯函数路径（截面中心化秩口径，phase1_warmup_only=True）
        subfold_audits: list[dict[str, Any]] = []
        sub_names = list(W3_MINUTE_ALL_FEATURE_COLUMNS) + list(D130_COMPOSITE_COLS)
        cand_mat_all = np.column_stack([cand_map[nm] for nm in sub_names])
        base_rk_all = np.full_like(base_arr, np.nan, dtype=np.float64)
        cand_rk_all = np.full_like(cand_mat_all, np.nan, dtype=np.float64)
        sec_keys_sub = np.array([f"{ds}|{sl}" for ds, sl in zip(dates_arr.tolist(), slots_arr.tolist())], dtype=object)
        _, sec_inv_sub = np.unique(sec_keys_sub, return_inverse=True)
        ord_sub = np.argsort(sec_inv_sub, kind="stable")
        ch_sub = np.flatnonzero(sec_inv_sub[ord_sub][1:] != sec_inv_sub[ord_sub][:-1]) + 1 if len(ord_sub) > 1 else np.empty(0, dtype=np.intp)
        for st_s, sp_s in zip(np.r_[0, ch_sub].tolist(), np.r_[ch_sub, len(ord_sub)].tolist()):
            idx_s = ord_sub[st_s:sp_s]
            for j_b in range(base_arr.shape[1]):
                base_rk_all[idx_s, j_b] = _centered_rank_1d(base_arr[idx_s, j_b])
            for j_c in range(cand_mat_all.shape[1]):
                cand_rk_all[idx_s, j_c] = _centered_rank_1d(cand_mat_all[idx_s, j_c])
        y_15m = clean_resid_by_h["15m"]
        cal_list = list(warmup_days)
        for first_sub_d in ("2024-04-01", "2024-05-06", "2024-06-03"):
            if first_sub_d not in cal_list:
                continue
            pos_k = cal_list.index(first_sub_d)
            if pos_k < 10:
                continue
            max_tr_d = cal_list[pos_k - 2]  # purge_days=1
            tr_sel = np.flatnonzero(dates_arr <= max_tr_d)
            if len(tr_sel) < 100:
                continue
            res_f = fold_admission_fn(
                first_day_k=first_sub_d,
                purge_days=1,
                dates=dates_arr[tr_sel],
                maturity_dates=dates_arr[tr_sel],
                base_ranks=base_rk_all[tr_sel],
                cand_ranks=cand_rk_all[tr_sel],
                cand_names=sub_names,
                y_target=y_15m[tr_sel],
                trading_calendar=cal_list,
                phase1_warmup_only=True,
                fdr_q_threshold=DEFAULT_FDR_Q_THRESHOLD,
                min_abs_t=DEFAULT_MIN_ABS_T,
                max_abs_pairwise_corr=DEFAULT_CLONE_DROP_ABS_CORR,
                orth_check_corr_low=DEFAULT_ORTH_CHECK_MIN_ABS_CORR,
                resid_min_abs_t=DEFAULT_RESID_MIN_ABS_T,
                resid_fdr_q_threshold=DEFAULT_RESID_FDR_Q_THRESHOLD,
            )
            subfold_audits.append({
                "first_day_k": res_f["first_day_k"],
                "purge_days": res_f["purge_days"],
                "effective_max_train_date": res_f["effective_max_train_date"],
                "observed_max_train_date": res_f["observed_max_train_date"],
                "n_matured_rows": res_f["n_matured_rows"],
                "admitted_count": len(res_f["admitted_names"]),
                "max_abs_pairwise_corr": res_f["max_abs_pairwise_corr"],
                "oof_label_days_touched": res_f["oof_label_days_touched"],
            })

        ledger["warmup_subfold_admission_selftest"] = subfold_audits
        ledger["availability_gate_audit"] = {
            "row_count": a1_gate_audit["row_count"],
            "decision_mode": a1_gate_audit["decision_mode"],
            "masked_columns_nonzero": {
                k: int(v) for k, v in a1_gate_audit["per_column_masked_count"].items() if int(v) > 0
            },
        }
        ledger["d130_source_diagnostics"] = st["d130_diag"]
        ledger["elapsed_seconds"] = round(time.perf_counter() - t0, 3)
        ledger["parent_vm_hwm_mb"] = _read_linux_vm_hwm_mb()
        ledger["honest_gaps"] = [
            "SSE340_340col_raw_collection_wenjie_only_deferred_to_step4",
            "barra_pit_17style_table_wenjie_only_used_pit_ind_logmcap_residualization_on_wangly",
            "concept_peers_constructed_causally_via_tminus20_tminus1_cross_industry_resid_corr",
        ]
        if market == "XSHG":
            ledger["honest_gaps"].append("xshg_88cutoff_l2_counts_unavailable_on_wangly_used_3x5m_turnover_persistence_proxy")
        assert_zero_security_codes(ledger)

        suffix = "_v2" if str(ledger_version) == "v2" else ""
        out_file = out_path / f"factor_screen_ledger_w3_{market.lower()}_warmup{suffix}.json"
        _write_json_atomic(out_file, ledger)
        _log_stage_progress(
            f"w3_warmup_{ledger_version}_done(market={market},n={ledger['n_candidates']},admitted={ledger['admitted_count']},"
            f"clones={len(ledger['rejected_clones'])},rescued_pairs={len(ledger['correlated_pair_metadata'])},max_corr={ledger['selected_max_abs_pairwise_corr']})",
            t0,
        )
        return ledger
    finally:
        _close_shms(st["core_shms"])
        shutil.rmtree(scratch, ignore_errors=True)


def export_wave3_pure_causal_bridge_market(
    *,
    market: str,
    request: Mapping[str, Any],
    out_dir: str | Path,
    mode: str = "full",
    scratch_root: str | Path | None = None,
    git_revision: str | None = None,
) -> dict[str, Any]:
    """仅物化纯前向因果特征 `X_t` 的双市桥接包（物理零 Y 标签读取/统计，`oof_label_days_touched == 0`）。"""
    if market not in SUPPORTED_MARKETS:
        raise ValueError(f"不支持的市场: {market!r}")
    if mode not in ("pilot_gate", "full"):
        raise ValueError(f"不支持的运行模式: {mode!r}")

    _limit_blas_threads()
    t0 = time.perf_counter()
    tag = market.lower()
    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    mf_out_dir = out_path / f"minute_features_w3_{tag}"
    mf_out_dir.mkdir(parents=True, exist_ok=True)

    book_path = Path(request["book_json_path"])
    identities = assert_frozen_identities(book_path, enforce_book_sha=bool(request.get("enforce_frozen_book_sha", True)))
    ast_v = scan_ast_raw_parquet_violations(Path(__file__).resolve().parent)
    if ast_v:
        raise RuntimeError(f"AST 裸读 Parquet 违规: {ast_v}")

    catalog = DevSealedCatalog(max_date=DEV_MAX_DATE, manifest_path=Path(request["catalog_manifest_path"]))
    factors_meta = _open_native_collection("XSHE", Path(scratch_root or "/tmp") / f"w3_exp_meta_{tag}")
    full_days = calendar(factors_meta.dates)
    days = _select_pilot_gate_days(full_days) if mode == "pilot_gate" else full_days
    for d in days:
        dev(d)
    if mode == "full" and (len(days) != 425 or max(days) != DEV_MAX_DATE):
        raise RuntimeError(f"{market} 正式导出日历异常: {len(days)}, max={max(days)}")

    scratch = Path(scratch_root).resolve() if scratch_root is not None else (out_path / f"_scratch_exp_{tag}")
    if scratch.exists():
        shutil.rmtree(scratch, ignore_errors=True)
    stage_pq = scratch / "staged_parquet"
    stage_pq.mkdir(parents=True, exist_ok=True)

    publisher = None
    if os.name == "posix":
        from algobench.artifact_io import ObjectPublication
        publisher = ObjectPublication.for_path(out_path)

    _log_stage_progress(f"w3_export_start(market={market},mode={mode},days={len(days)})", t0)
    st = _prepare_w3_market_state(market, days, request, catalog, scratch, return_raw_d130_stock=False)
    try:
        n_days = len(days)
        all_codes = st["all_codes"]
        n_codes = len(all_codes)

        # 1) 写出单文件 daily_priors_w3_{xshe,xshg}.parquet
        t_dp = time.perf_counter()
        dp_mats: dict[str, np.ndarray] = {
            "beta_20d_mkt": st["beta_20d_mkt"],
            **st["beta_h_map"],
            "overnight_gap_barra_resid_bp": st["gap_barra_mat"],
            **st["d130_composites"],
        }
        dp_tbl, dp_diag = build_w3_daily_priors_table(
            days=days,
            all_codes=all_codes,
            day_active_code_indices=st["day_active_codes"],
            feature_matrices=dp_mats,
        )
        dp_stage = stage_pq / f"daily_priors_w3_{tag}.parquet"
        dp_bytes, dp_sha = write_parquet_zstd(dp_tbl, dp_stage, compression_level=3)
        dp_dst = out_path / f"daily_priors_w3_{tag}.parquet"
        _publish_staged_file(dp_stage, dp_dst, publisher=publisher)
        del dp_tbl, dp_mats
        dp_s = time.perf_counter() - t_dp

        # 2) 逐日构造 [T-20, T-1] 概念同伴权重并多进程并发导出 minute_features_w3_{xshe,xshg}/<YYYY-MM-DD>.parquet
        t_mf = time.perf_counter()
        core_shms = st["core_shms"]

        def _share(key: str, arr: np.ndarray) -> tuple[str, tuple[int, ...], str]:
            src = np.ascontiguousarray(arr)
            s = shared_memory.SharedMemory(create=True, size=max(1, src.nbytes))
            core_shms[key] = s
            np.ndarray(src.shape, dtype=src.dtype, buffer=s.buf)[:] = src
            return s.name, src.shape, src.dtype.str

        shm_specs: dict[str, tuple[str, tuple[int, ...], str]] = {
            "close": (core_shms["close"].name, st["close_1m"].shape, st["close_1m"].dtype.str),
            "low": (core_shms["low"].name, st["low_1m"].shape, st["low_1m"].dtype.str),
            "high": (core_shms["high"].name, st["high_1m"].shape, st["high_1m"].dtype.str),
            "vol": (core_shms["vol"].name, st["vol_1m"].shape, st["vol_1m"].dtype.str),
            "amt": (core_shms["amt"].name, st["amt_1m"].shape, st["amt_1m"].dtype.str),
            "l1_open": _share("l1_open", st["l1_open"]),
            "l1_limit_up": _share("l1_limit_up", st["l1_limit_up"]),
            "l1_limit_down": _share("l1_limit_down", st["l1_limit_down"]),
            "lag_amount": _share("lag_amount", st["lag_amount"]),
            "lag_mcap": _share("lag_mcap", st["lag_mcap"]),
            "ind_code_idx": _share("ind_code_idx", st["ind_code_idx"]),
            "pool_idx": _share("pool_idx", st["pool_idx"]),
            "beta_h_5m": _share("beta_h_5m", st["beta_h_map"]["beta_h_5m"]),
            "fut_ret_5m_bp": _share("fut_ret_5m_bp", st["fut_ret_5m"]),
            "grid18_vol20_15m_bp": _share("grid18_vol20_15m_bp", st["grid18_vol"]),
        }
        if st["l2_88"] is not None:
            shm_specs["l2_88"] = (core_shms["l2_88"].name, st["l2_88"].shape, st["l2_88"].dtype.str)

        exp_tasks: list[tuple[int, str, np.ndarray, np.ndarray, np.ndarray]] = []
        for di, d_str in enumerate(days):
            c_sub = st["day_active_codes"][di]
            hi = st["dev_hi"][di]
            lo_h = max(0, hi - 20)
            p_idx_d, p_w_d = compute_causal_concept_peer_weights_day(
                st["resid_ret_h"][lo_h:hi][:, c_sub],
                st["valid_trade_h"][lo_h:hi][:, c_sub],
                st["ind_code_idx"][di, c_sub],
                st["lag_amount"][di, c_sub],
                [all_codes[int(j)] for j in c_sub.tolist()],
            )
            exp_tasks.append((di, d_str, c_sub, p_idx_d, p_w_d))

        exp_workers = min(12, max(1, n_days))
        if os.name == "posix" and exp_workers > 1:
            with ProcessPoolExecutor(
                max_workers=exp_workers,
                mp_context=_mp_forkserver_ctx(),
                initializer=_init_w3_export_worker,
                initargs=(all_codes, shm_specs, str(stage_pq), str(mf_out_dir), publisher is not None),
            ) as e_pool:
                day_diags = list(e_pool.map(_w3_export_day_worker, exp_tasks))
        else:
            _init_w3_export_worker(all_codes, shm_specs, str(stage_pq), str(mf_out_dir), publisher is not None)
            day_diags = [_w3_export_day_worker(t) for t in exp_tasks]
        mf_s = time.perf_counter() - t_mf
        _close_shms(core_shms)

        # 3) DevSealedCatalog 验真回读
        sample_days = sorted({days[0], days[-1], *(d for d in PILOT if d in set(days))})
        verify_diag = _verify_exported_w3_bridge_dir(out_path, market, days, sample_days)

        day_diags.sort(key=lambda r: r["date"])
        total_mf_rows = sum(int(d["rows"]) for d in day_diags)
        total_mf_bytes = sum(int(d["bytes"]) for d in day_diags)
        total_lunch_nn = sum(int(d["lunch_non_null_count"]) for d in day_diags)
        if total_lunch_nn != 0:
            raise RuntimeError(f"{market} 午休隔离总计非零: {total_lunch_nn}")

        mf_manifest_lines = "\n".join(
            f"{d['sha256']}  {d['bytes']}  {d['relative_path']}" for d in day_diags
        ).encode("utf-8")
        mf_manifest_sha = sha256(mf_manifest_lines).hexdigest()
        total_wall_s = time.perf_counter() - t0
        scale = 425.0 / float(max(1, n_days))
        projected_425d_s = total_wall_s * scale if mode == "pilot_gate" else total_wall_s
        projected_425d_bytes = int((dp_bytes + total_mf_bytes) * scale) if mode == "pilot_gate" else int(dp_bytes + total_mf_bytes)
        ceiling_s = float(request.get("speed_gate_ceiling_seconds", DEFAULT_W3_SPEED_GATE_CEILING_SECONDS))

        summary: dict[str, Any] = {
            "schema": W3_BRIDGE_SUMMARY_SCHEMA,
            "mode": mode,
            "market": market,
            "git_revision": git_revision or "unknown",
            "database_queries": 0,
            "export_touches_y_labels": False,
            "oof_label_days_touched": 0,
            "min_date": min(days),
            "max_date": max(days),
            "days_exported": int(n_days),
            "unique_stocks_union": int(n_codes),
            "frozen_identities": identities,
            "ast_raw_parquet_violations": 0,
            "lunch_non_null_count": int(total_lunch_nn),
            "d130_source_diagnostics": st["d130_diag"],
            "daily_priors": {
                "relative_path": f"daily_priors_w3_{tag}.parquet",
                "sha256": dp_sha,
                "bytes": int(dp_bytes),
                "rows": int(dp_diag["rows"]),
                "columns": list(W3_DAILY_PRIOR_ALL_COLUMNS),
                "beta_diagnostics": dp_diag["beta_diagnostics"],
                "column_coverage": dp_diag["column_coverage"],
            },
            "minute_features": {
                "relative_dir": f"minute_features_w3_{tag}",
                "file_count": len(day_diags),
                "total_rows": int(total_mf_rows),
                "total_bytes": int(total_mf_bytes),
                "minute_files_manifest_sha256": mf_manifest_sha,
                "columns": list(W3_MINUTE_ALL_COLUMNS),
                "files": [
                    {"relative_path": d["relative_path"], "sha256": d["sha256"], "bytes": d["bytes"]}
                    for d in day_diags
                ] if mode == "pilot_gate" else [],
            },
            "readback_verification": verify_diag,
            "runtime_profile": {
                "daily_priors_write_seconds": round(dp_s, 3),
                "minute_features_export_seconds": round(mf_s, 3),
                "total_wall_seconds": round(total_wall_s, 3),
                "projected_full_425d_seconds": round(projected_425d_s, 3),
                "projected_full_425d_bytes": projected_425d_bytes,
                "speed_gate_ceiling_seconds": ceiling_s,
                "memory_ceiling_gib": DEFAULT_W3_MEMORY_CEILING_GIB,
                "parent_vm_hwm_mb": _read_linux_vm_hwm_mb(),
            },
            "passed": bool(
                verify_diag["schema_and_types_matched"]
                and verify_diag["lunch_isolation_verified"]
                and verify_diag["primary_key_unique_verified"]
                and total_lunch_nn == 0
                and max(days) <= DEV_MAX_DATE
                and (projected_425d_s <= ceiling_s if mode == "pilot_gate" else n_days == 425)
            ),
        }
        assert_zero_security_codes(summary)
        summary_path = out_path / f"w3_bridge_summary_{tag}.json"
        _write_json_atomic(summary_path, summary, publisher=publisher, stage_dir=(scratch / "tmp_sum") if publisher else None)
        _log_stage_progress(
            f"w3_export_done(market={market},mode={mode},days={n_days},bytes={dp_bytes + total_mf_bytes},wall={total_wall_s:.1f}s)",
            t0,
        )
        return summary
    finally:
        _close_shms(st.get("core_shms", {}))
        gc.collect()
        shutil.rmtree(scratch, ignore_errors=True)


def publish_wave3_success_marker(
    out_dir: str | Path,
    *,
    receipt_dir: str | Path,
    summaries: Mapping[str, Mapping[str, Any]],
    scratch_dir: str | Path | None = None,
) -> dict[str, Any]:
    """在发布目录写出 `TRANSFER_MANIFEST.json`、`SHA256SUMS.txt`、`_SUCCESS`，并将小回执同步至 `receipt_dir`。"""
    out_path = Path(out_dir).resolve()
    rec_path = Path(receipt_dir).resolve()
    rec_path.mkdir(parents=True, exist_ok=True)
    publisher = None
    if os.name == "posix":
        from algobench.artifact_io import ObjectPublication
        publisher = ObjectPublication.for_path(out_path)

    manifest_entries: list[dict[str, Any]] = []
    for mk, sdoc in sorted(summaries.items()):
        dp = sdoc["daily_priors"]
        mf = sdoc["minute_features"]
        manifest_entries.append({
            "kind": "daily_priors",
            "market": mk,
            "relative_path": dp["relative_path"],
            "bytes": int(dp["bytes"]),
            "sha256": str(dp["sha256"]),
        })
        manifest_entries.append({
            "kind": "minute_features_dir_manifest",
            "market": mk,
            "relative_dir": mf["relative_dir"],
            "file_count": int(mf["file_count"]),
            "total_bytes": int(mf["total_bytes"]),
            "minute_files_manifest_sha256": str(mf["minute_files_manifest_sha256"]),
        })

    manifest_doc = {
        "schema": "t0fp.wave3.track_a_transfer_manifest.v1",
        "database_queries": 0,
        "max_date": DEV_MAX_DATE,
        "oof_label_days_touched": 0,
        "export_touches_y_labels": False,
        "entries": manifest_entries,
    }
    assert_zero_security_codes(manifest_doc)
    tmp_stage = Path(scratch_dir or out_path) / "_tmp_publish"
    _, man_sha = _write_json_atomic(out_path / "TRANSFER_MANIFEST.json", manifest_doc, publisher=publisher, stage_dir=tmp_stage)

    from datetime import datetime, timezone
    success_doc = {
        "schema_version": 1,
        "run_id": out_path.name,
        "manifest_sha256": man_sha,
        "markets": sorted(summaries.keys()),
        "max_date": DEV_MAX_DATE,
        "oof_label_days_touched": 0,
        "database_queries": 0,
        "published_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    assert_zero_security_codes(success_doc)
    _, succ_sha = _write_json_atomic(out_path / "_SUCCESS", success_doc, publisher=publisher, stage_dir=tmp_stage)

    pub_receipt = {
        "status": "published",
        "run_id": out_path.name,
        "manifest_sha256": man_sha,
        "success_sha256": succ_sha,
        "markets": sorted(summaries.keys()),
        "total_bytes": sum(int(s["daily_priors"]["bytes"]) + int(s["minute_features"]["total_bytes"]) for s in summaries.values()),
        "database_queries": 0,
        "oof_label_days_touched": 0,
    }
    assert_zero_security_codes(pub_receipt)
    _write_json_atomic(rec_path / "wangly_SUCCESS.json", success_doc)
    _write_json_atomic(rec_path / "wangly_publish_receipt.json", pub_receipt)
    _write_json_atomic(rec_path / "TRANSFER_MANIFEST.json", manifest_doc)
    if tmp_stage.exists():
        shutil.rmtree(tmp_stage, ignore_errors=True)
    return pub_receipt


# =============================================================================
# Opus A2: 入选 w3_raw130_var_* 425 日纯因果日频侧车导出与解锁时钟清单
# =============================================================================

def _raw130_col_to_variant_id(col_name: str) -> str:
    if not col_name.startswith("w3_raw130_"):
        raise ValueError(f"非 raw130 列名: {col_name!r}")
    return col_name[len("w3_raw130_"):].upper().replace("_", "-")


def build_w3_daily_raw130_table(
    *,
    days: Sequence[str],
    all_codes: Sequence[str],
    day_active_code_indices: Sequence[np.ndarray],
    raw130_matrices: Mapping[str, np.ndarray],
    selected_raw130_cols: Sequence[str],
) -> tuple[pa.Table, dict[str, Any]]:
    """构造单文件 `daily_raw130_w3_{xshe,xshg}.parquet`（纯因果 float32，主键顺序与 `daily_priors` 完全一致）。"""
    cols_sorted = sorted(set(str(c) for c in selected_raw130_cols))
    if not cols_sorted:
        raise ValueError("selected_raw130_cols 不能为空")
    for col in cols_sorted:
        if col not in raw130_matrices:
            raise KeyError(f"raw130_matrices 缺少入选列: {col!r}")
        resolve_wave3_column_unlock_ns(col, column_unlock_ns_map, strict=True)

    codes_arr = np.asarray([str(c).zfill(6) for c in all_codes], dtype=object)
    date_parts: list[np.ndarray] = []
    code_parts: list[np.ndarray] = []
    feat_parts: dict[str, list[np.ndarray]] = {c: [] for c in cols_sorted}

    for d_i, d_str in enumerate(days):
        dev(d_str)
        c_idx = np.asarray(day_active_code_indices[d_i], dtype=np.intp)
        if len(c_idx) == 0:
            continue
        sub_codes = codes_arr[c_idx]
        ord_c = np.argsort(sub_codes, kind="mergesort")
        c_idx = c_idx[ord_c]
        sub_codes = sub_codes[ord_c]
        date_parts.append(np.full(len(c_idx), d_str, dtype=object))
        code_parts.append(sub_codes)
        for col in cols_sorted:
            feat_parts[col].append(np.asarray(raw130_matrices[col][d_i, c_idx], dtype=np.float32))

    if not date_parts:
        raise ValueError("daily_raw130 表为空")

    all_dates_flat = np.concatenate(date_parts)
    all_codes_flat = np.concatenate(code_parts)
    n_rows = len(all_dates_flat)
    schema = pa.schema([
        pa.field("date", pa.string()),
        pa.field("code", pa.string()),
        *[pa.field(col, pa.float32()) for col in cols_sorted],
    ])
    arrays: list[pa.Array] = [
        pa.array(all_dates_flat, type=pa.string()),
        pa.array(all_codes_flat, type=pa.string()),
    ]
    coverage: dict[str, dict[str, Any]] = {}
    for col in cols_sorted:
        vec = np.concatenate(feat_parts[col]).astype(np.float32, copy=False)
        arrays.append(pa.array(vec, type=pa.float32()))
        fin = np.isfinite(vec)
        cnt = int(np.sum(fin))
        entry: dict[str, Any] = {
            "non_null_rows": cnt,
            "total_rows": int(n_rows),
            "coverage_rate": round(float(cnt) / float(n_rows), 6),
            "unlock_ns": int(resolve_wave3_column_unlock_ns(col, column_unlock_ns_map, strict=True)),
        }
        if cnt > 0:
            vals = vec[fin].astype(np.float64)
            entry.update(
                mean=round(float(np.mean(vals)), 6),
                std=round(float(np.std(vals)), 6),
                min=round(float(np.min(vals)), 6),
                max=round(float(np.max(vals)), 6),
            )
        coverage[col] = entry

    table = pa.Table.from_arrays(arrays, schema=schema)
    return table, {
        "rows": int(n_rows),
        "feature_columns": cols_sorted,
        "column_coverage": coverage,
    }


def _verify_exported_w3_raw130_sidecar(
    out_dir: Path,
    market: str,
    expected_days: Sequence[str],
    selected_raw130_cols: Sequence[str],
    *,
    v1_daily_priors_path: Path | None = None,
) -> dict[str, Any]:
    """经 `DevSealedCatalog` 回读核验 raw130 侧车 schema、类型、日期边界、主键唯一及与 v1 `daily_priors` 行级对齐。"""
    tag = market.lower()
    cols_sorted = sorted(set(str(c) for c in selected_raw130_cols))
    expected_cols = ["date", "code", *cols_sorted]
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    sidecar_path = out_dir / f"daily_raw130_w3_{tag}.parquet"
    tbl = cat.read_parquet(sidecar_path, date_col="date")
    if tbl.schema.names != expected_cols:
        raise RuntimeError(f"{sidecar_path.name} 列名不匹配: {tbl.schema.names} != {expected_cols}")
    for col in cols_sorted:
        if tbl.schema.field(col).type != pa.float32():
            raise RuntimeError(f"{sidecar_path.name} 列 {col} 类型非 float32")
    sc_dates = sorted(set(tbl["date"].to_pylist()))
    if sc_dates != sorted(expected_days) or max(sc_dates) > DEV_MAX_DATE:
        raise RuntimeError(f"{sidecar_path.name} 日期集合不匹配: n={len(sc_dates)}, max={max(sc_dates)}")

    sc_keys = tbl.select(["date", "code"]).to_pandas()
    if sc_keys.duplicated().any():
        raise RuntimeError(f"{sidecar_path.name} 存在重复主键 (date, code)")

    v1_parity_verified = False
    if v1_daily_priors_path is not None:
        v1_tbl = cat.read_parquet(v1_daily_priors_path, columns=["date", "code"], date_col="date")
        v1_keys = v1_tbl.to_pandas()
        if len(v1_keys) != len(sc_keys):
            raise RuntimeError(
                f"{sidecar_path.name} 与 v1 {v1_daily_priors_path.name} 行数不符: {len(sc_keys)} != {len(v1_keys)}"
            )
        if not (
            (sc_keys["date"].to_numpy() == v1_keys["date"].to_numpy()).all()
            and (sc_keys["code"].to_numpy() == v1_keys["code"].to_numpy()).all()
        ):
            raise RuntimeError(f"{sidecar_path.name} 与 v1 {v1_daily_priors_path.name} 的 (date, code) 主键顺序或集合不一致")
        v1_parity_verified = True

    return {
        "rows_verified": int(len(tbl)),
        "feature_column_count": len(cols_sorted),
        "days_verified": len(sc_dates),
        "max_date_verified": max(sc_dates),
        "schema_and_types_matched": True,
        "primary_key_unique_verified": True,
        "v1_daily_priors_key_parity_verified": v1_parity_verified,
    }


def export_wave3_raw130_sidecar_market(
    *,
    market: str,
    request: Mapping[str, Any],
    out_dir: str | Path,
    selected_raw130_cols: Sequence[str],
    mode: str = "full",
    scratch_root: str | Path | None = None,
    git_revision: str | None = None,
    v1_published_dir: str | Path | None = None,
) -> dict[str, Any]:
    """轻量导出单市入选 `w3_raw130_var_*` 的 425 日纯因果日频侧车（零分钟线、零 L2、零 Y 标签读取、零 SQL）。"""
    if market not in SUPPORTED_MARKETS:
        raise ValueError(f"不支持的市场: {market!r}")
    if mode not in ("pilot_gate", "full"):
        raise ValueError(f"不支持的运行模式: {mode!r}")

    _limit_blas_threads()
    t0 = time.perf_counter()
    tag = market.lower()
    cols_sorted = sorted(set(str(c) for c in selected_raw130_cols))
    if not cols_sorted:
        raise ValueError(f"{market}: selected_raw130_cols 不能为空")
    for col in cols_sorted:
        resolve_wave3_column_unlock_ns(col, column_unlock_ns_map, strict=True)

    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    book_path = Path(request["book_json_path"])
    identities = assert_frozen_identities(book_path, enforce_book_sha=bool(request.get("enforce_frozen_book_sha", True)))
    ast_v = scan_ast_raw_parquet_violations(Path(__file__).resolve().parent)
    if ast_v:
        raise RuntimeError(f"AST 裸读 Parquet 违规: {ast_v}")

    catalog = DevSealedCatalog(max_date=DEV_MAX_DATE, manifest_path=Path(request["catalog_manifest_path"]))
    factors_meta = _open_native_collection("XSHE", Path(scratch_root or "/tmp") / f"w3_raw130_meta_{tag}")
    full_days = calendar(factors_meta.dates)
    days = _select_pilot_gate_days(full_days) if mode == "pilot_gate" else full_days
    for d in days:
        dev(d)
    if mode == "full" and (len(days) != 425 or max(days) != DEV_MAX_DATE):
        raise RuntimeError(f"{market} raw130 侧车日历异常: {len(days)}, max={max(days)}")

    scratch = Path(scratch_root).resolve() if scratch_root is not None else (out_path / f"_scratch_raw130_{tag}")
    if scratch.exists():
        shutil.rmtree(scratch, ignore_errors=True)
    stage_pq = scratch / "staged_parquet"
    stage_pq.mkdir(parents=True, exist_ok=True)

    publisher = None
    if os.name == "posix":
        from algobench.artifact_io import ObjectPublication
        publisher = ObjectPublication.for_path(out_path)

    _log_stage_progress(f"w3_raw130_start(market={market},mode={mode},days={len(days)},cols={len(cols_sorted)})", t0)
    try:
        l1_all, _ = _load_l1_market_history(market, days, catalog)
        l1_dev_act = l1_all.loc[
            l1_all["date_s"].isin(set(days)) & (pd.to_numeric(l1_all["volume"], errors="coerce") > 0),
            ["date_s", "code"],
        ]
        all_codes = tuple(sorted(set(l1_dev_act["code"].tolist())))
        if not all_codes:
            raise RuntimeError(f"{market}: 活跃股票池为空")
        n_days = len(days)
        n_codes = len(all_codes)
        code_to_j = {c: j for j, c in enumerate(all_codes)}
        active_mask_2d = np.zeros((n_days, n_codes), dtype=bool)
        day_to_i = {d: i for i, d in enumerate(days)}
        d_pos_act = l1_dev_act["date_s"].map(day_to_i).to_numpy(np.int32)
        c_pos_act = l1_dev_act["code"].map(code_to_j).to_numpy(np.int32)
        active_mask_2d[d_pos_act, c_pos_act] = True
        day_active_codes = [np.flatnonzero(active_mask_2d[di]).astype(np.int32) for di in range(n_days)]
        del l1_all, l1_dev_act, d_pos_act, c_pos_act

        selected_vids = {_raw130_col_to_variant_id(c) for c in cols_sorted}
        d130_manifest = materialize_wangly_130col_dev_sealed(market, Path(request["sealed_130col_dir"]), max_date=DEV_MAX_DATE)
        _, raw_stock_by_vid, d130_diag = load_wangly_130col_priors(
            market=market,
            days=days,
            all_codes=all_codes,
            ind_by_day={},
            stock_vol_daily_bp=np.full((n_days, n_codes), 150.0, dtype=np.float32),
            beta_20d_mat=np.ones((n_days, n_codes), dtype=np.float32),
            d130_manifest=d130_manifest,
            catalog=catalog,
            return_stock_raw_variants=True,
            active_mask_2d=active_mask_2d,
            selected_stock_vids=selected_vids,
            load_market_and_industry=False,
        )
        raw130_mats: dict[str, np.ndarray] = {}
        missing_vids: list[str] = []
        for col in cols_sorted:
            vid = _raw130_col_to_variant_id(col)
            if vid not in raw_stock_by_vid:
                missing_vids.append(col)
            else:
                raw130_mats[col] = raw_stock_by_vid[vid]
        if missing_vids:
            raise RuntimeError(f"{market} raw130 侧车缺失入选变体: {missing_vids}")

        t_wr = time.perf_counter()
        tbl, tbl_diag = build_w3_daily_raw130_table(
            days=days,
            all_codes=all_codes,
            day_active_code_indices=day_active_codes,
            raw130_matrices=raw130_mats,
            selected_raw130_cols=cols_sorted,
        )
        stage_p = stage_pq / f"daily_raw130_w3_{tag}.parquet"
        pq_bytes, pq_sha = write_parquet_zstd(tbl, stage_p, compression_level=3)
        dst_p = out_path / f"daily_raw130_w3_{tag}.parquet"
        _publish_staged_file(stage_p, dst_p, publisher=publisher)
        del tbl, raw130_mats, raw_stock_by_vid
        wr_s = time.perf_counter() - t_wr

        v1_dp_path = None
        if mode == "full" and v1_published_dir is not None:
            cand_v1 = Path(v1_published_dir) / f"daily_priors_w3_{tag}.parquet"
            if cand_v1.is_file():
                v1_dp_path = cand_v1
            else:
                raise FileNotFoundError(f"未找到用于主键对齐核验的 v1 daily_priors: {cand_v1}")

        verify_diag = _verify_exported_w3_raw130_sidecar(
            out_path,
            market,
            days,
            cols_sorted,
            v1_daily_priors_path=v1_dp_path,
        )
        total_wall_s = time.perf_counter() - t0
        scale = 425.0 / float(max(1, n_days))
        projected_425d_s = total_wall_s * scale if mode == "pilot_gate" else total_wall_s
        projected_425d_bytes = int(pq_bytes * scale) if mode == "pilot_gate" else int(pq_bytes)
        ceiling_s = float(request.get("speed_gate_ceiling_seconds", DEFAULT_W3_SPEED_GATE_CEILING_SECONDS))

        summary: dict[str, Any] = {
            "schema": W3_RAW130_SIDECAR_SUMMARY_SCHEMA,
            "mode": mode,
            "market": market,
            "git_revision": git_revision or "unknown",
            "database_queries": 0,
            "export_touches_y_labels": False,
            "oof_label_days_touched": 0,
            "min_date": min(days),
            "max_date": max(days),
            "days_exported": int(n_days),
            "unique_stocks_union": int(n_codes),
            "frozen_identities": identities,
            "ast_raw_parquet_violations": 0,
            "d130_source_diagnostics": d130_diag,
            "daily_raw130": {
                "relative_path": f"daily_raw130_w3_{tag}.parquet",
                "sha256": pq_sha,
                "bytes": int(pq_bytes),
                "rows": int(tbl_diag["rows"]),
                "columns": ["date", "code", *cols_sorted],
                "feature_columns": cols_sorted,
                "column_coverage": tbl_diag["column_coverage"],
            },
            "readback_verification": verify_diag,
            "runtime_profile": {
                "write_seconds": round(wr_s, 3),
                "total_wall_seconds": round(total_wall_s, 3),
                "projected_full_425d_seconds": round(projected_425d_s, 3),
                "projected_full_425d_bytes": projected_425d_bytes,
                "speed_gate_ceiling_seconds": ceiling_s,
                "memory_ceiling_gib": DEFAULT_W3_MEMORY_CEILING_GIB,
                "parent_vm_hwm_mb": _read_linux_vm_hwm_mb(),
            },
            "passed": bool(
                verify_diag["schema_and_types_matched"]
                and verify_diag["primary_key_unique_verified"]
                and (verify_diag["v1_daily_priors_key_parity_verified"] if (mode == "full" and v1_dp_path is not None) else True)
                and max(days) <= DEV_MAX_DATE
                and (projected_425d_s <= ceiling_s if mode == "pilot_gate" else n_days == 425)
            ),
        }
        assert_zero_security_codes(summary)
        sum_path = out_path / f"w3_raw130_sidecar_summary_{tag}.json"
        _write_json_atomic(sum_path, summary, publisher=publisher, stage_dir=(scratch / "tmp_sum") if publisher else None)
        _log_stage_progress(
            f"w3_raw130_done(market={market},mode={mode},days={n_days},cols={len(cols_sorted)},bytes={pq_bytes},wall={total_wall_s:.1f}s)",
            t0,
        )
        return summary
    finally:
        gc.collect()
        shutil.rmtree(scratch, ignore_errors=True)


def write_wave3_column_unlock_manifest(
    *,
    out_dir: str | Path,
    receipt_dir: str | Path,
    ledgers_by_market: Mapping[str, Mapping[str, Any]],
    sidecar_summaries_by_market: Mapping[str, Mapping[str, Any]],
    git_revision: str,
    v1_published_dir: str | Path | None = None,
    scratch_dir: str | Path | None = None,
) -> dict[str, Any]:
    """核验双市 v2 台账入选列 100% 落位于 v1+v2 双桥接包，并写出 `column_unlock_manifest.json`（不写 `_SUCCESS`）。"""
    out_path = Path(out_dir).resolve()
    rec_path = Path(receipt_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    rec_path.mkdir(parents=True, exist_ok=True)

    publisher = None
    if os.name == "posix":
        from algobench.artifact_io import ObjectPublication
        publisher = ObjectPublication.for_path(out_path)
    tmp_stage = Path(scratch_dir or out_path) / "_tmp_unlock_manifest"

    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    v1_root = Path(v1_published_dir) if v1_published_dir is not None else None
    markets_info: dict[str, Any] = {}
    all_needed_daily_cols: set[str] = set(W3_DAILY_PRIOR_FEATURE_COLUMNS)

    for mk in sorted(ledgers_by_market.keys()):
        tag = mk.lower()
        led = ledgers_by_market[mk]
        s_sum = sidecar_summaries_by_market[mk]
        sidecar_cols = list(s_sum["daily_raw130"]["feature_columns"])
        all_needed_daily_cols.update(sidecar_cols)

        if v1_root is not None:
            v1_dp_p = v1_root / f"daily_priors_w3_{tag}.parquet"
            v1_dp_tbl = cat.read_parquet(v1_dp_p, date_col="date")
            v1_daily_cols = {c for c in v1_dp_tbl.schema.names if c not in ("date", "code")}
            del v1_dp_tbl
            v1_mf_dir = v1_root / f"minute_features_w3_{tag}"
            mf_sample = sorted(v1_mf_dir.glob("*.parquet"))
            if not mf_sample:
                raise RuntimeError(f"v1 分钟目录为空: {v1_mf_dir}")
            v1_mf_tbl = cat.read_parquet(mf_sample[0], partition_date=mf_sample[0].stem, date_col="date")
            v1_min_cols = {c for c in v1_mf_tbl.schema.names if c not in W3_MINUTE_TIME_COLUMNS}
            del v1_mf_tbl
        else:
            v1_daily_cols = set(W3_DAILY_PRIOR_FEATURE_COLUMNS)
            v1_min_cols = set(W3_MINUTE_ALL_FEATURE_COLUMNS)

        sidecar_set = set(sidecar_cols)
        admitted = list(led["admitted_factors"])
        missing = [c for c in admitted if c not in v1_daily_cols and c not in v1_min_cols and c not in sidecar_set]
        if missing:
            raise RuntimeError(f"{mk} 台账入选列未全部落盘于 v1+v2 双桥接包: missing={missing}")

        by_src = {
            "v1_minute_features": sorted(c for c in admitted if c in v1_min_cols),
            "v1_daily_priors": sorted(c for c in admitted if c in v1_daily_cols),
            "v2_daily_raw130_sidecar": sorted(c for c in admitted if c in sidecar_set),
        }
        markets_info[mk] = {
            "admitted_count": len(admitted),
            "coverage_ratio": 1.0,
            "admitted_by_source": by_src,
            "sidecar_parquet": {
                "relative_path": s_sum["daily_raw130"]["relative_path"],
                "sha256": s_sum["daily_raw130"]["sha256"],
                "bytes": int(s_sum["daily_raw130"]["bytes"]),
                "rows": int(s_sum["daily_raw130"]["rows"]),
                "feature_column_count": len(sidecar_cols),
            },
            "rejected_clone_count": len(led.get("rejected_clones", [])),
            "rejected_band_no_increment_count": len(led.get("rejected_band_no_increment", [])),
            "correlated_pair_count": len(led.get("correlated_pair_metadata", [])),
            "correlated_pair_metadata": led.get("correlated_pair_metadata", []),
            "p9_key_rescues": {
                "w3_f1_concept_corr_cluster_spillover_5m_loo_bp": "w3_f1_concept_corr_cluster_spillover_5m_loo_bp" in admitted,
                "w3_d130_tplusone_gainmass_0935": "w3_d130_tplusone_gainmass_0935" in admitted,
            },
        }
        # 将 v2 预热筛选账本一并纳入侧车目录，便于 wenjie 端独立复核
        _write_json_atomic(
            out_path / f"factor_screen_ledger_w3_{tag}_warmup_v2.json",
            led,
            publisher=publisher,
            stage_dir=tmp_stage if publisher else None,
        )

    unlock_map_all = build_wave3_column_unlock_ns_map()
    for col in sorted(all_needed_daily_cols):
        if col not in unlock_map_all:
            raise RuntimeError(f"列 {col!r} 缺失于 column_unlock_ns_map")

    manifest_doc: dict[str, Any] = {
        "schema": W3_COLUMN_UNLOCK_MANIFEST_SCHEMA,
        "git_revision": git_revision,
        "database_queries": 0,
        "export_touches_y_labels": False,
        "oof_label_days_touched": 0,
        "max_date": DEV_MAX_DATE,
        "warmup_cutoff_date": WARMUP_CUTOFF_DATE,
        "unlock_clock_tiers_ns": {
            "pure_t_minus_1": UNLOCK_NS_PREV_DAY,
            "auction_0925_complete": UNLOCK_NS_AUCTION_0925,
            "panel_v2_earliest_cutoff_0931": PANEL_V2_EARLIEST_CUTOFF_NS,
            "open5m_0935_plus_5s_delay": UNLOCK_NS_OPEN5M_0935_PLUS5S,
        },
        "minute_alignment_contract": {
            "grid_rule": "bar_end_ns == decision_at_ns",
            "wakeup_rule": "max(bar_end_ns <= decision_at_ns)",
            "futures_derived_columns": list(W3_MINUTE_FUTURES_FEATURE_COLUMNS),
            "futures_lag1_offset_ns": FUTURES_LAG1_OFFSET_NS,
            "futures_rule": "fut_avail_ns - 60_000_000_000 <= decision_at_ns",
        },
        "column_audit_notes": W3_COLUMN_UNLOCK_AUDIT_NOTES,
        "column_unlock_ns_map": unlock_map_all,
        "markets": markets_info,
    }
    assert_zero_security_codes(manifest_doc)
    _write_json_atomic(
        out_path / "column_unlock_manifest.json",
        manifest_doc,
        publisher=publisher,
        stage_dir=tmp_stage if publisher else None,
    )
    _write_json_atomic(rec_path / "column_unlock_manifest.json", manifest_doc)
    if tmp_stage.exists():
        shutil.rmtree(tmp_stage, ignore_errors=True)
    return manifest_doc
