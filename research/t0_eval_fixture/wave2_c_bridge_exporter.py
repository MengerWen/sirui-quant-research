"""波次 2 轨道 C 深市（XSHE）净化特征跨机桥接导出器。

严格遵循跨机桥接契约 `wave2_track_c_bridge_contract.json` 与冻结物理二极管：
1. 严禁修改冻结文件 `eval_kernel.py`、`dev_catalog.py`、`wave_spec_schema.py`、`book.json`，
   启动前强校验全部冻结 SHA-256 与 AST 零裸读 Parquet 门禁，全程 `database_queries == 0`；
2. 全面落实里程碑盲审微观瑕疵修复（C1 唯一龙头自身置 NaN；C2 确定性三元组打破涨幅并列 +
   13:01..13:03 跨午休窗置 NaN）与精细因果解锁（U5-③）：
   - `daily_priors.parquet`（单文件，13 列，覆盖 425 个开发日 `<= 2025-09-30`）；
   - `minute_features/<YYYY-MM-DD>.parquet`（425 个开发日分片，13 列，float32 Zstd 压缩）；
   - `bridge_summary.json`（严格零证券代码汇总回执，强制通过 `assert_zero_security_codes`）。
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import gc
from hashlib import sha256
import json
import math
import multiprocessing as mp
from multiprocessing import shared_memory
import os
from pathlib import Path
import shutil
import subprocess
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
    scan_ast_raw_parquet_violations,
)
from .eval_kernel import eval_kernel_sha256
from .execution import END, dev
from .experiment import _open_native_collection
from .gates import OOF, _predict
from .inputs import PILOT, ROOT, bars_for, calendar, daily_bytes, read_bytes
from .stages234 import _load_pit_industries, _load_pit_pools, barra_residualize_day
from .terrain import CLOCK, decode_l2
from .track_c_xshe import (
    BUCKET_SLOT_KEYS,
    CLOCK_NS,
    FROZEN_DEV_CATALOG_SHA256,
    FROZEN_EVAL_KERNEL_SHA256,
    FROZEN_STAGE0_BOOK_SHA256,
    FROZEN_WAVE_SPEC_SCHEMA_SHA256,
    FUTURES_1M_DELIVERY_LAG_NS,
    GRID_18_SLOT_KEYS,
    IDX_0935,
    IDX_1301,
    LIMIT_EPS,
    POOL_TO_IDX,
    PRIMARY_HORIZON,
    SECTOR_LEADER_BLOCKED_MINUTES,
    SIDES,
    STD_LABEL_CLIP,
    CleanLabelFoldIndex,
    Stage0HalfSpreadTable,
    _MIN_TO_GRID_POS,
    _barra_residualize_day_matrix,
    _centered_rank_1d,
    _compute_board_clean_labels_shm,
    _compute_morning_0935_aux_matrix,
    _folds_from_sorted_day_idx,
    _limit_blas_threads,
    _load_futures_intraday_1m,
    _log_stage_progress,
    _malloc_trim,
    _open_shm_untracked,
    _read_linux_vm_hwm_mb,
    _select_pilot_gate_days,
    _single_thread_blas_ctx,
    apply_tick_half_spread_floor,
    assert_frozen_identities,
    build_board_section_layout,
    build_causal_quote_pair,
    compute_ex_ante_grid18_vol20_15m_prior,
    compute_sector_top10pct_leader_lead_3m_loo,
    compute_sliding_prior20d_amihud_15m,
    exit_minute_for_horizon,
    load_g2_28col_composites,
    materialize_g2_28col_dev_sealed_slices,
    precompute_f5_cross_day_tables,
    resolve_entry_vectors,
    resolve_exit_and_f5_vectors,
)
from .transform import Recipe

BRIDGE_CONTRACT_SCHEMA = "t0fp.wave2.track_c_bridge_contract.v1"
BRIDGE_SUMMARY_SCHEMA = "t0fp.wave2.track_c_bridge_summary.v1"
DEFAULT_BRIDGE_SPEED_GATE_CEILING_SECONDS = 600.0
DEFAULT_BRIDGE_MEMORY_CEILING_GIB = 65.0

BETA_20D_WINDOW = 20
BETA_20D_MIN_OBS = 10
BETA_20D_CLIP_LOW = 0.2
BETA_20D_CLIP_HIGH = 2.5
BETA_20D_FALLBACK = 1.0
BETA_20D_VAR_FLOOR = 1e-10

# 跨开盘前与跨 11:30-13:00 午休窗的 3m 禁用分钟索引集合
LUNCH_AND_OPEN_3M_BLOCKED_MINUTES = SECTOR_LEADER_BLOCKED_MINUTES  # {0, 1, 2, 120, 121, 122}

DAILY_PRIOR_FEATURE_COLUMNS = (
    # le_prev_day_0ns
    "trait20d_szse344_quantile_mean",
    "g2_28col_prev_closeauc_resid_prior",
    "beta_20d_mkt",
    # ge_092503 (33903000000000 ns)
    "g2_28col_auction_imbalance_orth_prior",
    "g2_28col_auction_revision_2seg_prior",
    # ge_093100 (34260000000000 ns)
    "overnight_gap_barra_resid_bp",
    # ge_093500 (34500000000000 ns)
    "g2_28col_tplusone_gainmass_overhang",
    "szse344_dir_taker_sweep_minus_maker_prior",
    "szse344_dir_cancel_phase_impact_prior",
    "surprise_szse344_vs_trait20d",
    "morning_szse344_prior_score_raw",
)
DAILY_PRIOR_ALL_COLUMNS = ("date", "code", *DAILY_PRIOR_FEATURE_COLUMNS)

MINUTE_TIME_COLUMNS = ("date", "code", "minute_idx", "bar_end_ns", "fut_avail_ns")
MINUTE_STOCK_FEATURE_COLUMNS = (
    "post_open_path_barra_resid_bp",
    "gap_vs_intraday_reversal_rank_interaction",
    "sector_top10pct_leader_ex_ante_lead_3m_loo_bp",
    "sector_limit_up_contagion_loo_ratio",
    "intraday_vwap_cum_dev_vol_units",
    "amihud_illiquidity_shock_20d_signed",
    "hazard_limit_chase_velocity_5m",
)
MINUTE_FUTURES_FEATURE_COLUMNS = (
    "fut_ic_im_beta_matched_lead_3m_plus5s_bp",
)
MINUTE_ALL_FEATURE_COLUMNS = MINUTE_STOCK_FEATURE_COLUMNS + MINUTE_FUTURES_FEATURE_COLUMNS
MINUTE_ALL_COLUMNS = MINUTE_TIME_COLUMNS + MINUTE_ALL_FEATURE_COLUMNS

DAILY_PRIORS_ARROW_SCHEMA = pa.schema([
    pa.field("date", pa.string()),
    pa.field("code", pa.string()),
    *[pa.field(col, pa.float32()) for col in DAILY_PRIOR_FEATURE_COLUMNS],
])

MINUTE_FEATURES_ARROW_SCHEMA = pa.schema([
    pa.field("date", pa.string()),
    pa.field("code", pa.string()),
    pa.field("minute_idx", pa.uint8()),
    pa.field("bar_end_ns", pa.int64()),
    pa.field("fut_avail_ns", pa.int64()),
    *[pa.field(col, pa.float32()) for col in MINUTE_ALL_FEATURE_COLUMNS],
])


def load_and_validate_bridge_contract(contract_path: str | Path) -> dict[str, Any]:
    """加载并核验跨机桥接契约与本导出器列定义完全一致。"""
    doc = json.loads(Path(contract_path).read_text(encoding="utf-8"))
    if doc.get("schema") != BRIDGE_CONTRACT_SCHEMA:
        raise ValueError(f"桥接契约 schema 不符: {doc.get('schema')!r}")
    if doc.get("max_date") != DEV_MAX_DATE:
        raise ValueError(f"桥接契约 max_date 必须为 {DEV_MAX_DATE}: {doc.get('max_date')!r}")
    if doc.get("frozen_eval_kernel_sha256") != FROZEN_EVAL_KERNEL_SHA256:
        raise ValueError("桥接契约 eval_kernel SHA-256 不匹配")
    if doc.get("frozen_dev_catalog_sha256") != FROZEN_DEV_CATALOG_SHA256:
        raise ValueError("桥接契约 dev_catalog SHA-256 不匹配")

    dp_cols_by_clk = doc["daily_priors_table"]["columns_by_unlock_clock_ns"]
    contract_dp_cols: list[str] = []
    for cols in dp_cols_by_clk.values():
        contract_dp_cols.extend(cols)
    if tuple(contract_dp_cols) != DAILY_PRIOR_FEATURE_COLUMNS:
        raise ValueError(
            f"daily_priors 特征列与契约不一致: {contract_dp_cols} != {list(DAILY_PRIOR_FEATURE_COLUMNS)}"
        )

    mt = doc["minute_features_table"]
    if tuple(mt["stock_bar_columns_float32"]) != MINUTE_STOCK_FEATURE_COLUMNS:
        raise ValueError("minute_features 个股特征列与契约不一致")
    if tuple(mt["futures_lagged_columns_float32"]) != MINUTE_FUTURES_FEATURE_COLUMNS:
        raise ValueError("minute_features 期指特征列与契约不一致")
    return doc


def compute_xshe_mkt_daily_return(
    ret_mat: np.ndarray,
    valid_mat: np.ndarray,
    prev_mcap_mat: np.ndarray,
) -> np.ndarray:
    """计算严格事前前一日流通市值加权深市市场日收益（无未来权重泄漏）。

    `prev_mcap_mat[t]` 为交易日 `t` 开盘前已知的 `t-1` 收盘流通市值；
    当日若权重和 <= 0 则退化为有效股等权日收益。
    """
    ret = np.asarray(ret_mat, dtype=np.float64)
    val = np.asarray(valid_mat, dtype=bool) & np.isfinite(ret)
    w_raw = np.asarray(prev_mcap_mat, dtype=np.float64)
    w_ok = val & np.isfinite(w_raw) & (w_raw > 0.0)
    w = np.where(w_ok, w_raw, 0.0)

    n_days = ret.shape[0]
    mkt = np.full(n_days, np.nan, dtype=np.float64)
    w_sum = np.sum(w, axis=1)
    r_w_sum = np.sum(np.where(w_ok, w * ret, 0.0), axis=1)
    has_w = w_sum > 0.0
    mkt[has_w] = r_w_sum[has_w] / w_sum[has_w]

    # 若首日无前一日市值权，则使用当日有效股等权日收益
    no_w = ~has_w
    if np.any(no_w):
        cnt = np.sum(val[no_w], axis=1)
        r_sum = np.sum(np.where(val[no_w], ret[no_w], 0.0), axis=1)
        has_c = cnt > 0
        sub_mkt = np.full(int(np.sum(no_w)), np.nan, dtype=np.float64)
        sub_mkt[has_c] = r_sum[has_c] / cnt[has_c]
        mkt[no_w] = sub_mkt
    return mkt


def compute_rolling_beta_20d_mkt(
    ret_mat: np.ndarray,
    valid_mat: np.ndarray,
    mkt_ret: np.ndarray,
    target_day_indices: Sequence[int],
    *,
    window: int = BETA_20D_WINDOW,
    min_obs: int = BETA_20D_MIN_OBS,
    clip_low: float = BETA_20D_CLIP_LOW,
    clip_high: float = BETA_20D_CLIP_HIGH,
    fallback: float = BETA_20D_FALLBACK,
    var_floor: float = BETA_20D_VAR_FLOOR,
) -> np.ndarray:
    """计算供 U4 对冲使用的严格 `[T-window, T-1]` 过去 20 日个股市场滚动 OLS Beta。

    - 严格仅使用历史切片 `[max(0, hi - window) : hi]`，绝对不包含当日 `hi` 任何信息；
    - 停牌或无效交易日（`~valid_mat` 或非有限值）不计入有效观测，避免把零收益误当低 Beta；
    - 满 `min_obs` (默认 10) 日有效观测且对应市场收益方差 > `var_floor` 时输出
      `clip(Cov(r_i, r_m) / Var(r_m), clip_low, clip_high)`（默认 `[0.2, 2.5]`），否则严格回退 `1.0`。
    """
    ret = np.asarray(ret_mat, dtype=np.float64)
    val = np.asarray(valid_mat, dtype=bool)
    mkt = np.asarray(mkt_ret, dtype=np.float64)
    if ret.ndim != 2 or val.shape != ret.shape or mkt.shape != (ret.shape[0],):
        raise ValueError("compute_rolling_beta_20d_mkt 输入数组形状不一致")

    n_out = len(target_day_indices)
    n_codes = ret.shape[1]
    out = np.full((n_out, n_codes), float(fallback), dtype=np.float32)

    for out_i, hi_raw in enumerate(target_day_indices):
        hi = int(hi_raw)
        if hi <= 0:
            continue
        lo = max(0, hi - int(window))
        if hi - lo < int(min_obs):
            continue
        r_w = ret[lo:hi]
        m_w = mkt[lo:hi]
        ok = val[lo:hi] & np.isfinite(r_w) & np.isfinite(m_w)[:, None]
        cnt = np.sum(ok, axis=0)
        denom = np.maximum(cnt, 1).astype(np.float64)

        r_clean = np.where(ok, r_w, 0.0)
        m_clean = np.where(ok, m_w[:, None], 0.0)
        mean_r = np.sum(r_clean, axis=0) / denom
        mean_m = np.sum(m_clean, axis=0) / denom

        dr = np.where(ok, r_w - mean_r[None, :], 0.0)
        dm = np.where(ok, m_w[:, None] - mean_m[None, :], 0.0)
        cov = np.sum(dr * dm, axis=0)
        var_m = np.sum(dm * dm, axis=0)

        good = (cnt >= int(min_obs)) & (var_m > float(var_floor))
        raw_beta = np.divide(cov, np.where(good, var_m, 1.0))
        clipped = np.clip(raw_beta, float(clip_low), float(clip_high))
        out[out_i] = np.where(good, clipped, float(fallback)).astype(np.float32)

    return out


def compute_trait20d_and_surprise_from_daily_q(
    daily_q: np.ndarray,
    *,
    window: int = 20,
) -> tuple[np.ndarray, np.ndarray]:
    """严格 `[T-20, T-1]` 环形缓冲计算 `trait20d` 与当日 `surprise`（零当日混入）。"""
    q = np.asarray(daily_q, dtype=np.float64)
    n_days, n_codes = q.shape
    trait20d = np.full((n_days, n_codes), np.nan, dtype=np.float32)
    ring_q = np.zeros((window, n_codes), dtype=np.float64)
    ring_v = np.zeros((window, n_codes), dtype=np.int32)
    sum_q = np.zeros(n_codes, dtype=np.float64)
    cnt_q = np.zeros(n_codes, dtype=np.int32)

    for d_i in range(n_days):
        has_obs = cnt_q >= 1
        trait20d[d_i] = np.where(has_obs, sum_q / np.maximum(cnt_q, 1), np.nan).astype(np.float32)
        slot = d_i % window
        if d_i >= window:
            sum_q -= ring_q[slot]
            cnt_q -= ring_v[slot]
        cur = q[d_i]
        fin = np.isfinite(cur)
        ring_q[slot] = np.where(fin, cur, 0.0)
        ring_v[slot] = fin.astype(np.int32)
        sum_q += ring_q[slot]
        cnt_q += ring_v[slot]

    surprise = np.where(
        np.isfinite(q) & np.isfinite(trait20d),
        q - trait20d.astype(np.float64),
        np.where(np.isfinite(q), q, np.nan),
    ).astype(np.float32)
    return trait20d, surprise


def compute_overnight_gap_barra_resid_day(
    *,
    l1_open: np.ndarray,
    l1_prev_close: np.ndarray,
    close_0931: np.ndarray,
    lag_mcap: np.ndarray,
    ind_codes: np.ndarray,
) -> np.ndarray:
    """计算 `ge_093100` 解锁的隔夜跳空 Barra 残差（严格仅在 09:31 有效开盘股截面上拟合）。"""
    op = np.asarray(l1_open, dtype=np.float64)
    pc = np.asarray(l1_prev_close, dtype=np.float64)
    c0 = np.asarray(close_0931, dtype=np.float64)
    mcap = np.asarray(lag_mcap, dtype=np.float64)
    ind = np.asarray(ind_codes, dtype=np.int32)

    valid_931 = (
        np.isfinite(op) & (op > 0.0)
        & np.isfinite(pc) & (pc > 0.0)
        & np.isfinite(c0) & (c0 > 0.0)
    )
    out = np.full(len(op), np.nan, dtype=np.float32)
    if int(np.sum(valid_931)) >= 5:
        r_gap = np.clip(1e4 * (op[valid_931] / pc[valid_931] - 1.0), -2500.0, 2500.0)
        log_m = np.log10(1.0 + np.maximum(np.nan_to_num(mcap[valid_931], nan=0.0), 0.0))
        _, resid = barra_residualize_day(r_gap, log_m, ind[valid_931])
        out[valid_931] = np.clip(resid, -2500.0, 2500.0).astype(np.float32)
    return out


def compute_day_minute_features_arrays(
    *,
    day_str: str,
    codes: Sequence[str],
    close_1m: np.ndarray,             # (n_sub, 240)
    vol_1m: np.ndarray,               # (n_sub, 240)
    amt_1m: np.ndarray,               # (n_sub, 240)
    l1_open: np.ndarray,              # (n_sub,)
    l1_prev_close: np.ndarray,        # (n_sub,)
    l1_limit_up: np.ndarray,          # (n_sub,)
    l1_limit_down: np.ndarray,        # (n_sub,)
    lag_amount: np.ndarray,           # (n_sub,)
    lag_mcap: np.ndarray,             # (n_sub,)
    ind_codes: np.ndarray,            # (n_sub,) int32
    pool_idx: np.ndarray,             # (n_sub,) int32
    ex_ante_fut_beta: np.ndarray,     # (n_sub,) float64/float32
    fut_ret_3m_bp: np.ndarray,        # (3, 240) float64
    base20_amihud_15m: np.ndarray,    # (n_sub, 240) float32/float64
    grid18_vol20_15m_bp: np.ndarray,  # (n_sub, 18) float32/float64
    gap_barra_day: np.ndarray | None = None,
) -> tuple[pa.Table, dict[str, Any]]:
    """计算单日全部深市股票 × 240 分钟（`0..239`）的净化特征 Arrow Table 与审计统计。

    严格落实：
    - 瑕疵 C1：`k_top == 1` 时唯一龙头股自身 `sector_top10pct_leader_ex_ante_lead_3m_loo_bp` 硬置 `np.nan`；
    - 瑕疵 C2：龙头选股按 `(-cum_prev, -lag_amount, code)` 确定性打破平局；`minute_idx in {0, 1, 2, 120, 121, 122}`
      一律硬置 `np.nan`（杜绝跨 11:30-13:00 午休回看）；
    - 期指特征：`fut_avail_ns = bar_end_ns + 5s`，`minute_idx in {0, 1, 2, 120, 121, 122}` 硬置 `np.nan`；
    - 冲板速度 `hazard_limit_chase_velocity_5m` 采用带符号无损编码：`r5 > 0` 为正冲涨停速度，
      `r5 < 0` 为负砸跌停速度，`r5 == 0` 为 `0.0`。
    """
    dev(day_str)
    n_sub = len(codes)
    if n_sub == 0:
        raise ValueError(f"{day_str}: 当日深市证券列表为空")

    # 保证输出按 code 字典序升序、minute_idx 升序排列，确保主键 ["code", "minute_idx"] 严格有序唯一
    codes_arr = np.asarray([str(c).zfill(6) for c in codes], dtype=object)
    sort_code = np.argsort(codes_arr, kind="mergesort")
    if not np.array_equal(sort_code, np.arange(n_sub)):
        codes_arr = codes_arr[sort_code]
        close_1m = close_1m[sort_code]
        vol_1m = vol_1m[sort_code]
        amt_1m = amt_1m[sort_code]
        l1_open = l1_open[sort_code]
        l1_prev_close = l1_prev_close[sort_code]
        l1_limit_up = l1_limit_up[sort_code]
        l1_limit_down = l1_limit_down[sort_code]
        lag_amount = lag_amount[sort_code]
        lag_mcap = lag_mcap[sort_code]
        ind_codes = ind_codes[sort_code]
        pool_idx = pool_idx[sort_code]
        ex_ante_fut_beta = ex_ante_fut_beta[sort_code]
        base20_amihud_15m = base20_amihud_15m[sort_code]
        grid18_vol20_15m_bp = grid18_vol20_15m_bp[sort_code]
        if gap_barra_day is not None:
            gap_barra_day = gap_barra_day[sort_code]
    if n_sub > 1 and np.any(codes_arr[1:] == codes_arr[:-1]):
        raise ValueError(f"{day_str}: 检测到重复证券代码")

    c_day = np.asarray(close_1m, dtype=np.float64)
    v_day = np.maximum(np.nan_to_num(np.asarray(vol_1m, dtype=np.float64), nan=0.0), 0.0)
    a_day = np.maximum(np.nan_to_num(np.asarray(amt_1m, dtype=np.float64), nan=0.0), 0.0)
    op = np.asarray(l1_open, dtype=np.float64)
    pc = np.asarray(l1_prev_close, dtype=np.float64)
    lu = np.asarray(l1_limit_up, dtype=np.float64)
    ld = np.asarray(l1_limit_down, dtype=np.float64)
    lag_a = np.asarray(lag_amount, dtype=np.float64)
    lag_m = np.asarray(lag_mcap, dtype=np.float64)
    ind_c = np.asarray(ind_codes, dtype=np.int32)
    p_pool = np.asarray(pool_idx, dtype=np.int32)
    f_beta = np.asarray(ex_ante_fut_beta, dtype=np.float64)
    f3_day = np.asarray(fut_ret_3m_bp, dtype=np.float64)
    ami_base = np.maximum(np.asarray(base20_amihud_15m, dtype=np.float64), 0.0)
    g18_vol = np.asarray(grid18_vol20_15m_bp, dtype=np.float64)

    c_ok = np.isfinite(c_day) & (c_day > 0.0)
    has_op = np.isfinite(op) & (op > 0.0)
    has_pc = np.isfinite(pc) & (pc > 0.0)
    has_lu = np.isfinite(lu) & (lu > 0.0)
    has_ld = np.isfinite(ld) & (ld > 0.0)

    p_now = np.where(c_ok, c_day, op[:, None])
    safe_p = np.maximum(np.where(np.isfinite(p_now) & (p_now > 0.0), p_now, 1e-6), 1e-6)
    safe_op = np.maximum(np.where(has_op[:, None], op[:, None], safe_p), 1e-6)
    safe_pc = np.maximum(np.where(has_pc[:, None], pc[:, None], safe_op), 1e-6)

    def _lag_ref(lag: int) -> np.ndarray:
        ref = safe_op.copy()
        cand = c_day[:, :-lag]
        ok_c = c_ok[:, :-lag]
        ref[:, lag:] = np.maximum(np.where(ok_c, cand, safe_op[:, lag:]), 1e-6)
        return ref

    r3_240 = np.clip(1e4 * (safe_p / _lag_ref(3) - 1.0), -2500.0, 2500.0)
    r5_240 = np.clip(1e4 * (safe_p / _lag_ref(5) - 1.0), -3000.0, 3000.0)
    r15_240 = np.clip(1e4 * (safe_p / _lag_ref(15) - 1.0), -3500.0, 3500.0)
    r_open_240 = np.clip(1e4 * (safe_p / safe_op - 1.0), -3500.0, 3500.0)

    log_mcap = np.log10(1.0 + np.maximum(np.nan_to_num(lag_m, nan=0.0), 0.0))

    # 1) post_open_path_barra_resid_bp (240 列单日一次 SVD 投影，无跨分钟交叉)
    _, path_resid_raw = _barra_residualize_day_matrix(r_open_240, log_mcap, ind_c)
    path_barra_240 = np.where(c_ok, np.clip(path_resid_raw, -3500.0, 3500.0), np.nan)

    # 2) gap_vs_intraday_reversal_rank_interaction
    if gap_barra_day is None:
        gap_barra_vec = compute_overnight_gap_barra_resid_day(
            l1_open=op, l1_prev_close=pc, close_0931=c_day[:, 0], lag_mcap=lag_m, ind_codes=ind_c,
        ).astype(np.float64)
    else:
        gap_barra_vec = np.asarray(gap_barra_day, dtype=np.float64)
    gap_rank = _centered_rank_1d(gap_barra_vec)

    path_rank_240 = np.full((n_sub, 240), np.nan, dtype=np.float64)
    for mi in range(240):
        act_m = c_ok[:, mi]
        if int(np.sum(act_m)) >= 2:
            path_rank_240[act_m, mi] = _centered_rank_1d(path_barra_240[act_m, mi])
    gap_rev_inter_240 = np.where(
        np.isfinite(gap_rank)[:, None] & np.isfinite(path_rank_240),
        gap_rank[:, None] * (-path_rank_240),
        np.nan,
    )

    # 3) sector_top10pct_leader_ex_ante_lead_3m_loo_bp (瑕疵 C1 & C2 已修复)
    uniq_ind, inv_ind = np.unique(ind_c, return_inverse=True)
    n_ind = len(uniq_ind)
    ind_members_map = {int(uniq_ind[g_i]): np.flatnonzero(inv_ind == g_i) for g_i in range(n_ind)}
    code_rank = np.arange(n_sub, dtype=np.int32)  # codes_arr 已按字典序严格升序

    leader_lead_240 = np.full((n_sub, 240), np.nan, dtype=np.float64)
    singleton_leader_nan_count = 0
    for mi in range(240):
        if mi in LUNCH_AND_OPEN_3M_BLOCKED_MINUTES:
            continue
        cum_prev = 1e4 * (safe_p[:, mi - 3] / safe_pc[:, mi - 3] - 1.0)
        ld_mi, s_cnt = compute_sector_top10pct_leader_lead_3m_loo(
            minute_idx=mi,
            cum_prev=cum_prev,
            r3_now=r3_240[:, mi],
            valid_prev_and_now=c_ok[:, mi - 3] & c_ok[:, mi],
            valid_now=c_ok[:, mi],
            ind_codes=ind_c,
            prior_amount=lag_a,
            code_rank=code_rank,
            ind_members_map=ind_members_map,
        )
        leader_lead_240[:, mi] = ld_mi
        singleton_leader_nan_count += s_cnt

    # 4) sector_limit_up_contagion_loo_ratio
    ind_oh = np.zeros((n_ind, n_sub), dtype=np.float64)
    ind_oh[inv_ind, np.arange(n_sub)] = 1.0
    act_f = c_ok.astype(np.float64)
    is_at_lu = (c_ok & has_lu[:, None] & (c_day >= lu[:, None] - LIMIT_EPS)).astype(np.float64)
    ind_lu_sums = ind_oh @ is_at_lu
    ind_act_sums = ind_oh @ act_f
    loo_lu_num = ind_lu_sums[inv_ind] - is_at_lu
    loo_lu_den = ind_act_sums[inv_ind] - act_f
    contagion_240 = np.where(
        c_ok,
        np.where(loo_lu_den > 0.0, loo_lu_num / np.maximum(loo_lu_den, 1.0), 0.0),
        np.nan,
    )

    # 5) intraday_vwap_cum_dev_vol_units
    cum_amt_240 = np.cumsum(a_day, axis=1)
    cum_vol_240 = np.cumsum(v_day, axis=1)
    cum_vwap_240 = np.divide(cum_amt_240, cum_vol_240, out=safe_p.copy(), where=cum_vol_240 > 0.0)
    stock_vol_240 = np.maximum(g18_vol[:, _MIN_TO_GRID_POS], 3.0)
    vwap_dev_240 = np.where(
        c_ok,
        np.clip(1e4 * (safe_p / np.maximum(cum_vwap_240, 1e-6) - 1.0) / stock_vol_240, -10.0, 10.0),
        np.nan,
    )

    # 6) amihud_illiquidity_shock_20d_signed
    amt15_240 = cum_amt_240.copy()
    amt15_240[:, 15:] = cum_amt_240[:, 15:] - cum_amt_240[:, :-15]
    ami_cur = np.abs(r15_240) / (amt15_240 + 1e4)
    ami_ratio = np.divide(ami_cur, ami_base, out=np.zeros_like(ami_cur), where=ami_base > 1e-12)
    amihud_shock_240 = np.where(
        c_ok,
        np.clip(np.sign(r15_240) * np.log1p(np.maximum(0.0, ami_ratio)), -10.0, 10.0),
        np.nan,
    )

    # 7) hazard_limit_chase_velocity_5m（带符号无损编码买卖双侧冲板速度）
    dist_up_240 = np.clip(np.where(has_lu[:, None], 1e4 * (lu[:, None] / safe_p - 1.0), 2000.0), -50.0, 3500.0)
    dist_dn_240 = np.clip(
        np.where(has_ld[:, None], 1e4 * (safe_p / np.maximum(ld[:, None], 1e-6) - 1.0), 2000.0), -50.0, 3500.0
    )
    up_vel = np.clip(np.maximum(0.0, r5_240) / np.maximum(dist_up_240 + 10.0, 10.0), 0.0, 20.0)
    dn_vel = np.clip(np.maximum(0.0, -r5_240) / np.maximum(dist_dn_240 + 10.0, 10.0), 0.0, 20.0)
    chase_vel_240 = np.where(c_ok, np.where(r5_240 > 0.0, up_vel, np.where(r5_240 < 0.0, -dn_vel, 0.0)), np.nan)

    # 8) fut_ic_im_beta_matched_lead_3m_plus5s_bp（第 m 行物理送达时刻 fut_avail_ns = bar_end_ns + 5s）
    matched_f3_240 = np.where(
        p_pool[:, None] == 0,
        f3_day[0][None, :],
        np.where(p_pool[:, None] == 1, f3_day[1][None, :], f3_day[2][None, :]),
    )
    fut_lead_240 = np.where(c_ok, np.clip(f_beta[:, None] * matched_f3_240 - r3_240, -2500.0, 2500.0), np.nan)
    for blocked_m in LUNCH_AND_OPEN_3M_BLOCKED_MINUTES:
        fut_lead_240[:, blocked_m] = np.nan

    # 运行时硬断言午休 13:01..13:03 隔离
    lunch_cols = (IDX_1301, IDX_1301 + 1, IDX_1301 + 2)
    lunch_leader_non_null = int(np.sum(np.isfinite(leader_lead_240[:, lunch_cols])))
    lunch_fut_non_null = int(np.sum(np.isfinite(fut_lead_240[:, lunch_cols])))
    if lunch_leader_non_null != 0 or lunch_fut_non_null != 0:
        raise RuntimeError(
            f"{day_str}: 午休隔离断言失败 leader={lunch_leader_non_null}, fut={lunch_fut_non_null}"
        )

    n_rows = n_sub * 240
    date_col = pa.array([day_str] * n_rows, type=pa.string())
    code_col = pa.array(np.repeat(codes_arr, 240), type=pa.string())
    min_idx_col = pa.array(np.tile(np.arange(240, dtype=np.uint8), n_sub), type=pa.uint8())
    bar_end_col = pa.array(np.tile(CLOCK_NS, n_sub), type=pa.int64())
    fut_avail_col = pa.array(np.tile(CLOCK_NS + FUTURES_1M_DELIVERY_LAG_NS, n_sub), type=pa.int64())

    feature_mats: dict[str, np.ndarray] = {
        "post_open_path_barra_resid_bp": path_barra_240.astype(np.float32),
        "gap_vs_intraday_reversal_rank_interaction": gap_rev_inter_240.astype(np.float32),
        "sector_top10pct_leader_ex_ante_lead_3m_loo_bp": leader_lead_240.astype(np.float32),
        "sector_limit_up_contagion_loo_ratio": contagion_240.astype(np.float32),
        "intraday_vwap_cum_dev_vol_units": vwap_dev_240.astype(np.float32),
        "amihud_illiquidity_shock_20d_signed": amihud_shock_240.astype(np.float32),
        "hazard_limit_chase_velocity_5m": chase_vel_240.astype(np.float32),
        "fut_ic_im_beta_matched_lead_3m_plus5s_bp": fut_lead_240.astype(np.float32),
    }

    arrays: list[pa.Array] = [date_col, code_col, min_idx_col, bar_end_col, fut_avail_col]
    col_stats: dict[str, dict[str, float | int | None]] = {}
    for col_name in MINUTE_ALL_FEATURE_COLUMNS:
        mat_f32 = feature_mats[col_name]
        flat = mat_f32.reshape(-1)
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

    table = pa.Table.from_arrays(arrays, schema=MINUTE_FEATURES_ARROW_SCHEMA)
    diag = {
        "date": day_str,
        "stocks": int(n_sub),
        "rows": int(n_rows),
        "singleton_leader_nan_count": int(singleton_leader_nan_count),
        "lunch_120_122_non_null_count": int(lunch_leader_non_null + lunch_fut_non_null),
        "col_stats": col_stats,
    }
    return table, diag


def build_daily_priors_table(
    *,
    days: Sequence[str],
    all_codes: Sequence[str],
    day_active_code_indices: Sequence[np.ndarray],
    feature_matrices: Mapping[str, np.ndarray],
) -> tuple[pa.Table, dict[str, Any]]:
    """构造单文件 `daily_priors.parquet`（13 列，按 `(date, code)` 升序，float32）。"""
    missing = [c for c in DAILY_PRIOR_FEATURE_COLUMNS if c not in feature_matrices]
    if missing:
        raise KeyError(f"daily_priors 缺少必要特征矩阵: {missing}")

    codes_arr = np.asarray([str(c).zfill(6) for c in all_codes], dtype=object)
    date_parts: list[np.ndarray] = []
    code_parts: list[np.ndarray] = []
    feat_parts: dict[str, list[np.ndarray]] = {c: [] for c in DAILY_PRIOR_FEATURE_COLUMNS}

    for d_i, d_str in enumerate(days):
        dev(d_str)
        c_idx = np.asarray(day_active_code_indices[d_i], dtype=np.intp)
        if len(c_idx) == 0:
            continue
        sub_codes = codes_arr[c_idx]
        ord_c = np.argsort(sub_codes, kind="mergesort")
        c_idx = c_idx[ord_c]
        sub_codes = sub_codes[ord_c]
        if len(sub_codes) > 1 and np.any(sub_codes[1:] == sub_codes[:-1]):
            raise ValueError(f"daily_priors 日期 {d_str} 存在重复证券代码")
        date_parts.append(np.full(len(c_idx), d_str, dtype=object))
        code_parts.append(sub_codes)
        for col in DAILY_PRIOR_FEATURE_COLUMNS:
            feat_parts[col].append(np.asarray(feature_matrices[col][d_i, c_idx], dtype=np.float32))

    if not date_parts:
        raise ValueError("daily_priors 导出结果为空")

    all_dates_flat = np.concatenate(date_parts)
    all_codes_flat = np.concatenate(code_parts)
    n_rows = len(all_dates_flat)
    arrays: list[pa.Array] = [
        pa.array(all_dates_flat, type=pa.string()),
        pa.array(all_codes_flat, type=pa.string()),
    ]
    coverage: dict[str, dict[str, Any]] = {}
    beta_diag: dict[str, Any] = {}

    for col in DAILY_PRIOR_FEATURE_COLUMNS:
        vec = np.concatenate(feat_parts[col]).astype(np.float32, copy=False)
        arrays.append(pa.array(vec, type=pa.float32()))
        fin = np.isfinite(vec)
        cnt = int(np.sum(fin))
        cov_entry: dict[str, Any] = {
            "non_null_rows": cnt,
            "total_rows": int(n_rows),
            "coverage_rate": round(float(cnt) / float(n_rows), 6),
        }
        if cnt > 0:
            vals = vec[fin].astype(np.float64)
            cov_entry.update(
                mean=round(float(np.mean(vals)), 6),
                std=round(float(np.std(vals)), 6),
                min=round(float(np.min(vals)), 6),
                max=round(float(np.max(vals)), 6),
            )
            if col == "beta_20d_mkt":
                if cnt != n_rows:
                    raise RuntimeError(f"beta_20d_mkt 存在缺失值: {n_rows - cnt}")
                b_min = float(np.min(vals))
                b_max = float(np.max(vals))
                if b_min < BETA_20D_CLIP_LOW - 1e-6 or b_max > BETA_20D_CLIP_HIGH + 1e-6:
                    raise RuntimeError(f"beta_20d_mkt 越界 [{b_min}, {b_max}]")
                fb_rate = float(np.mean(np.isclose(vals, BETA_20D_FALLBACK, atol=1e-6)))
                beta_diag = {
                    "min": round(b_min, 6),
                    "max": round(b_max, 6),
                    "mean": round(float(np.mean(vals)), 6),
                    "exact_fallback_1_rate": round(fb_rate, 6),
                    "bounds_verified": True,
                }
        coverage[col] = cov_entry

    table = pa.Table.from_arrays(arrays, schema=DAILY_PRIORS_ARROW_SCHEMA)
    return table, {
        "rows": int(n_rows),
        "column_coverage": coverage,
        "beta_20d_mkt_diagnostics": beta_diag,
    }


def write_parquet_zstd(
    table: pa.Table,
    out_path: Path,
    *,
    compression_level: int = 1,
) -> tuple[int, str]:
    """原子写出 Zstd 压缩 Parquet（强制 `write_statistics=True`），返回 `(bytes, sha256)`。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f".{out_path.name}.tmp.{os.getpid()}")
    try:
        pq.write_table(
            table,
            tmp_path,
            compression="zstd",
            compression_level=compression_level,
            write_statistics=True,
            use_dictionary=True,
        )
        os.replace(tmp_path, out_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    size = int(out_path.stat().st_size)
    digest = file_sha256(out_path)
    return size, digest


def _publish_staged_file(local_src: Path, dst_path: Path, *, publisher: Any | None) -> None:
    """将本地暂存文件发布至最终目录（本地直接移动，S3 挂载走原生 ObjectPublication）。"""
    if publisher is None:
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(local_src, dst_path)
        return
    size = local_src.stat().st_size
    if local_src.suffix == ".parquet" and size <= 16 * 1024**2:
        publisher._native_reader().upload_parquet_file(local_src, dst_path)
    else:
        publisher.upload(local_src, dst_path)
    local_src.unlink(missing_ok=True)


def verify_exported_bridge_dir(
    out_dir: str | Path,
    contract: Mapping[str, Any],
    *,
    catalog: DevSealedCatalog | None = None,
    expected_days: Sequence[str],
    sample_minute_days: Sequence[str] | None = None,
) -> dict[str, Any]:
    """经冻结 `DevSealedCatalog(max_date='2025-09-30')` 验真回读导出产物并核对 Schema、类型、主键与午休隔离。"""
    root = Path(out_dir)
    cat = catalog or DevSealedCatalog(max_date=DEV_MAX_DATE)

    dp_path = root / contract["daily_priors_table"]["relative_path"]
    dp_tbl = cat.read_parquet(dp_path, date_col="date")
    if dp_tbl.schema.names != list(DAILY_PRIOR_ALL_COLUMNS):
        raise RuntimeError(f"daily_priors 列名不匹配: {dp_tbl.schema.names}")
    for field in DAILY_PRIORS_ARROW_SCHEMA:
        actual_type = dp_tbl.schema.field(field.name).type
        if actual_type != field.type:
            raise RuntimeError(f"daily_priors 列 {field.name} 类型不符: {actual_type} != {field.type}")

    dp_dates = sorted(set(dp_tbl["date"].to_pylist()))
    if dp_dates != sorted(expected_days):
        raise RuntimeError(f"daily_priors 日期集合不匹配: got {len(dp_dates)}, expected {len(expected_days)}")
    if max(dp_dates) > DEV_MAX_DATE:
        raise RuntimeError(f"daily_priors 最大日期越界: {max(dp_dates)}")
    dp_df_key = dp_tbl.select(["date", "code"]).to_pandas()
    if dp_df_key.duplicated().any():
        raise RuntimeError("daily_priors 主键 (date, code) 存在重复")

    mf_dir = root / contract["minute_features_table"]["relative_dir"]
    actual_mf_files = sorted(p.name for p in mf_dir.glob("*.parquet"))
    expected_mf_files = sorted(f"{d}.parquet" for d in expected_days)
    if actual_mf_files != expected_mf_files:
        raise RuntimeError(
            f"minute_features 文件集合不匹配: got {len(actual_mf_files)}, expected {len(expected_mf_files)}"
        )

    days_to_read = list(sample_minute_days) if sample_minute_days is not None else sorted(expected_days)
    checked_minute_rows = 0
    for d in days_to_read:
        p = mf_dir / f"{d}.parquet"
        tbl = cat.read_parquet(p, partition_date=d, date_col="date")
        if tbl.schema.names != list(MINUTE_ALL_COLUMNS):
            raise RuntimeError(f"{p.name} 列名不匹配: {tbl.schema.names}")
        for field in MINUTE_FEATURES_ARROW_SCHEMA:
            actual_type = tbl.schema.field(field.name).type
            if actual_type != field.type:
                raise RuntimeError(f"{p.name} 列 {field.name} 类型不符: {actual_type} != {field.type}")
        m_idx = tbl["minute_idx"].to_numpy()
        b_ns = tbl["bar_end_ns"].to_numpy()
        f_ns = tbl["fut_avail_ns"].to_numpy()
        if int(m_idx.min()) != 0 or int(m_idx.max()) != 239:
            raise RuntimeError(f"{p.name} minute_idx 范围异常")
        if not np.all(f_ns - b_ns == FUTURES_1M_DELIVERY_LAG_NS):
            raise RuntimeError(f"{p.name} fut_avail_ns != bar_end_ns + 5s")
        if not np.all(b_ns == CLOCK_NS[m_idx]):
            raise RuntimeError(f"{p.name} bar_end_ns 与 terrain.CLOCK 不一致")
        lunch_mask = (m_idx >= IDX_1301) & (m_idx <= IDX_1301 + 2)
        ld_vals = tbl["sector_top10pct_leader_ex_ante_lead_3m_loo_bp"].to_numpy()[lunch_mask]
        ft_vals = tbl["fut_ic_im_beta_matched_lead_3m_plus5s_bp"].to_numpy()[lunch_mask]
        if np.any(np.isfinite(ld_vals)) or np.any(np.isfinite(ft_vals)):
            raise RuntimeError(f"{p.name} 午休 13:01..13:03 存在非 NaN 值")
        checked_minute_rows += len(tbl)

    return {
        "daily_priors_rows_verified": int(len(dp_tbl)),
        "minute_files_present": len(actual_mf_files),
        "minute_files_deep_verified": len(days_to_read),
        "minute_rows_deep_verified": int(checked_minute_rows),
        "max_date_verified": max(dp_dates),
        "schema_and_types_matched": True,
        "lunch_isolation_verified": True,
        "primary_key_unique_verified": True,
    }


# =============================================================================
# 多进程高速零 SQL 加载、4×4 并行早盘先验训练与 12 核分钟特征流式导出
# =============================================================================

_G_SZ_STATE: dict[str, Any] = {}


def _mp_forkserver_ctx():
    """返回独立的 `forkserver` 多进程上下文，彻底杜绝多线程/pyarrow C++ 线程池后的 POSIX fork 死锁。"""
    return mp.get_context("forkserver")


def _maybe_constrain_worker_io() -> None:
    if os.name == "posix" and os.environ.get("SIRUI_BRIDGE_CONSTRAIN_IO") == "XSHE":
        from .__main__ import constrain_io
        constrain_io("XSHE")


def _init_szse344_worker(raw_hot_base: str, recipe_exchange: str) -> None:
    _limit_blas_threads()
    _maybe_constrain_worker_io()
    pid_hot = Path(raw_hot_base) / f"w_{os.getpid()}"
    factors = _open_native_collection(recipe_exchange, pid_hot)
    recipe = Recipe(recipe_exchange)
    raw_names = recipe.raw
    enc_names = recipe.names

    def _find_raw_pair(substr: str) -> tuple[int, int] | None:
        b_i = next((i for i, c in enumerate(raw_names) if substr in c and "side_buy" in c), None)
        s_i = next((i for i, c in enumerate(raw_names) if substr in c and "side_sell" in c), None)
        return (b_i, s_i) if (b_i is not None and s_i is not None) else None

    taker_pairs: list[tuple[int, int, float]] = []
    for sub, sgn in (
        ("f133_directional_taker_net", 1.0),
        ("f108_taker_multilevel_sweep", 1.0),
        ("f106_taker_aggressive", 1.0),
        ("f107_taker_depth_consuming", 1.0),
        ("f131_maker_minus_taker", -1.0),
    ):
        pair = _find_raw_pair(sub)
        if pair is not None:
            taker_pairs.append((pair[0], pair[1], sgn))
    f110 = next((i for i, c in enumerate(raw_names) if "f110_taker_buy_pressure" in c), None)
    f111 = next((i for i, c in enumerate(raw_names) if "f111_taker_sell_pressure" in c), None)
    if f110 is not None and f111 is not None:
        taker_pairs.append((f110, f111, 1.0))

    cph_enc_pairs: list[tuple[int, int, float]] = []
    for num in range(1, 8):
        b_e = next((i for i, c in enumerate(enc_names) if c == f"cph{num}_buy_Level"), None)
        s_e = next((i for i, c in enumerate(enc_names) if c == f"cph{num}_sell_Level"), None)
        if b_e is not None and s_e is not None:
            cph_enc_pairs.append((b_e, s_e, 1.0))
    fc_b = next((i for i, c in enumerate(enc_names) if c == "fast_cancel_buy_Level"), None)
    fc_s = next((i for i, c in enumerate(enc_names) if c == "fast_cancel_sell_Level"), None)
    if fc_b is not None and fc_s is not None:
        cph_enc_pairs.append((fc_b, fc_s, 1.0))

    cancel_raw_pairs: list[tuple[int, int, float]] = []
    for sub, sgn in (("f121_cancel_impact_signed_250ms", 1.0), ("f132_refill_minus_withdrawal", 1.0)):
        pair = _find_raw_pair(sub)
        if pair is not None:
            cancel_raw_pairs.append((pair[0], pair[1], sgn))

    _G_SZ_STATE.clear()
    _G_SZ_STATE.update(
        factors=factors,
        recipe=recipe,
        taker_pairs=taker_pairs,
        cph_enc_pairs=cph_enc_pairs,
        cancel_raw_pairs=cancel_raw_pairs,
        f54_pair=(int(recipe.f[54][0]), int(recipe.f[54][1])),
        pid_hot=pid_hot,
    )


def _szse344_day_worker(task: tuple[int, str, str]) -> tuple[int, str, list[str], np.ndarray, np.ndarray, np.ndarray, str]:
    d_i, d_str, npy_dir = task
    factors = _G_SZ_STATE["factors"]
    recipe = _G_SZ_STATE["recipe"]
    df = factors.read_day(d_str)
    codes = [str(c).zfill(6) for c in df.code.tolist()]
    raw64 = df[recipe.raw].to_numpy(dtype=np.float64)
    del df

    enc64, _ = recipe.encode(raw64)
    m = len(codes)
    acc_t = np.zeros(m, dtype=np.float64)
    cnt_t = np.zeros(m, dtype=np.int32)
    for bi, si, sgn in _G_SZ_STATE["taker_pairs"]:
        rk = _centered_rank_1d(sgn * (raw64[:, bi] - raw64[:, si]))
        fin = np.isfinite(rk)
        acc_t[fin] += rk[fin]
        cnt_t[fin] += 1
    t_comp = np.where(cnt_t > 0, acc_t / np.maximum(cnt_t, 1), np.nan)

    acc_c = np.zeros(m, dtype=np.float64)
    cnt_c = np.zeros(m, dtype=np.int32)
    for bi, si, sgn in _G_SZ_STATE["cph_enc_pairs"]:
        rk = _centered_rank_1d(sgn * (enc64[:, bi] - enc64[:, si]))
        fin = np.isfinite(rk)
        acc_c[fin] += rk[fin]
        cnt_c[fin] += 1
    for bi, si, sgn in _G_SZ_STATE["cancel_raw_pairs"]:
        rk = _centered_rank_1d(sgn * (raw64[:, bi] - raw64[:, si]))
        fin = np.isfinite(rk)
        acc_c[fin] += rk[fin]
        cnt_c[fin] += 1
    c_comp = np.where(cnt_c > 0, acc_c / np.maximum(cnt_c, 1), np.nan)

    f54_p = _G_SZ_STATE["f54_pair"]
    f54_rk = _centered_rank_1d(raw64[:, f54_p[0]] - raw64[:, f54_p[1]])
    q_acc = np.zeros(m, dtype=np.float64)
    q_cnt = np.zeros(m, dtype=np.int32)
    for vec in (t_comp, c_comp, f54_rk):
        fin = np.isfinite(vec)
        q_acc[fin] += vec[fin]
        q_cnt[fin] += 1
    q_day = _centered_rank_1d(np.where(q_cnt > 0, q_acc / np.maximum(q_cnt, 1), np.nan))

    npy_path = str(Path(npy_dir) / f"{d_str}.npy")
    np.save(npy_path, raw64.astype(np.float32))
    del raw64, enc64
    _malloc_trim()
    return (
        d_i,
        d_str,
        codes,
        t_comp.astype(np.float32),
        c_comp.astype(np.float32),
        q_day.astype(np.float32),
        npy_path,
    )


_G_INTRA_STATE: dict[str, Any] = {}


def _init_intraday_worker(
    n_days: int,
    n_codes: int,
    all_codes: tuple[str, ...],
    l2_accepted: dict[str, Any],
    shm_names: dict[str, str],
) -> None:
    _limit_blas_threads()
    _maybe_constrain_worker_io()
    from prepare_szse344_model_inputs import source

    providers = {name: source(name) for name in ("full", "prior")}
    code_to_j = {c: j for j, c in enumerate(all_codes)}
    rq_ids = [f"{c}.XSHE" for c in all_codes]
    shms: dict[str, shared_memory.SharedMemory] = {}
    views: dict[str, np.ndarray] = {}
    for k, shape, dt in (
        ("close", (n_days, n_codes, 240), np.float32),
        ("low", (n_days, n_codes, 240), np.float32),
        ("high", (n_days, n_codes, 240), np.float32),
        ("vol", (n_days, n_codes, 240), np.float32),
        ("amt", (n_days, n_codes, 240), np.float32),
        ("l2_6", (n_days, n_codes, 6, 4), np.int32),
    ):
        s = _open_shm_untracked(shm_names[k])
        shms[k] = s
        views[k] = np.ndarray(shape, dtype=dt, buffer=s.buf)

    _G_INTRA_STATE.clear()
    _G_INTRA_STATE.update(
        providers=providers,
        code_to_j=code_to_j,
        rq_ids=rq_ids,
        l2_accepted=l2_accepted,
        shms=shms,
        views=views,
    )


def _intraday_day_worker(task: tuple[int, str]) -> int:
    import zstandard as zstd

    t_i, d = task
    dev(d)
    st = _G_INTRA_STATE
    c_arr, l_arr, h_arr, v_arr, a_arr = bars_for(d, st["rq_ids"], st["providers"])
    views = st["views"]
    views["close"][t_i] = c_arr.astype(np.float32)
    views["low"][t_i] = l_arr.astype(np.float32)
    views["high"][t_i] = h_arr.astype(np.float32)
    views["vol"][t_i] = np.nan_to_num(v_arr, nan=0.0).astype(np.float32)
    views["amt"][t_i] = np.nan_to_num(a_arr, nan=0.0).astype(np.float32)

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
        views["l2_6"][t_i, dst_j] = l2_diff[src_j, :6, :].astype(np.int32)
    _malloc_trim()
    return t_i


def _morning_prior_side_worker(task: tuple[Any, ...]) -> tuple[str, str, np.ndarray, np.ndarray]:
    """独立进程运行单个 `(board, side)` 全部滚动月折严格折外 09:35 LightGBM 训练与预测。"""
    import lightgbm as lgb

    _limit_blas_threads()
    _maybe_constrain_worker_io()
    (
        board_str,
        side,
        x_shm_name,
        x_shape,
        y_std_all,
        vol20_all,
        fold_specs,
        lgb_params,
        lgb_rounds,
    ) = task
    shm = _open_shm_untracked(x_shm_name)
    try:
        bx = np.ndarray(x_shape, dtype=np.float32, buffer=shm.buf)
        n_rows = x_shape[0]
        preds = np.full(n_rows, np.nan, dtype=np.float64)
        pred_mask = np.zeros(n_rows, dtype=bool)
        params = dict(lgb_params, force_col_wise=True)

        with _single_thread_blas_ctx():
            for pe, excl, ov_r, ov_std, va_s, va_e in fold_specs:
                if pe < max(20, int(params.get("min_data_in_leaf", 20))):
                    continue
                p_fold = dict(params, min_data_in_leaf=min(int(params.get("min_data_in_leaf", 300)), max(20, pe // 15)))
                y_pre = y_std_all[:pe].copy()
                if len(ov_r):
                    y_pre[ov_r] = ov_std
                if len(excl):
                    keep = np.ones(pe, dtype=bool)
                    keep[excl] = False
                    tr_i = np.flatnonzero(keep).astype(np.int32)
                    ds = lgb.Dataset(
                        bx[tr_i],
                        label=np.clip(y_pre[tr_i], -STD_LABEL_CLIP, STD_LABEL_CLIP),
                        params=p_fold,
                        free_raw_data=True,
                    ).construct()
                else:
                    ds = lgb.Dataset(
                        bx[:pe],
                        label=np.clip(y_pre, -STD_LABEL_CLIP, STD_LABEL_CLIP),
                        params=p_fold,
                        free_raw_data=True,
                    ).construct()
                booster = lgb.train(p_fold, ds, num_boost_round=lgb_rounds)
                preds[va_s:va_e] = _predict(booster, bx[va_s:va_e]) * vol20_all[va_s:va_e]
                pred_mask[va_s:va_e] = True
                del ds, booster
        return board_str, side, preds, pred_mask
    finally:
        shm.close()
        _malloc_trim()


def compute_morning_0935_prior_scores_bridge(
    *,
    days: tuple[str, ...],
    codes: tuple[str, ...],
    is_chinext: np.ndarray,
    close_1m: np.ndarray,
    low_1m: np.ndarray,
    high_1m: np.ndarray,
    vol_1m: np.ndarray,
    amt_1m: np.ndarray,
    l2_inc6: np.ndarray,
    szse344_day_codes: Sequence[np.ndarray],
    szse344_npy_paths: Sequence[str],
    l1_open: np.ndarray,
    l1_prev_close: np.ndarray,
    l1_limit_up: np.ndarray,
    l1_limit_down: np.ndarray,
    l1_volume: np.ndarray,
    adj: np.ndarray,
    lag_amount: np.ndarray,
    lag_mcap: np.ndarray,
    prev_1d_ret_bp: np.ndarray,
    prev_5d_ret_bp: np.ndarray,
    prev_5d_vol_bp: np.ndarray,
    prev_intraday_bp: np.ndarray,
    ind_code_idx: np.ndarray,
    pool_idx: np.ndarray,
    fut_open_ret_0935_bp: np.ndarray,
    fut_settle_ret_0935_bp: np.ndarray,
    next_f5_sell_day: np.ndarray,
    next_f5_sell_clk_ns: np.ndarray,
    next_f5_sell_vwap_adj: np.ndarray,
    next_f5_buy_day: np.ndarray,
    next_f5_buy_clk_ns: np.ndarray,
    next_f5_buy_vwap_adj: np.ndarray,
    terminal_mark_adj: np.ndarray,
    same_day_f5_sell_min: np.ndarray,
    same_day_f5_buy_min: np.ndarray,
    spread_table: Stage0HalfSpreadTable,
    lgb_params: Mapping[str, Any],
    lgb_rounds: int,
    executor: ProcessPoolExecutor | None = None,
) -> np.ndarray:
    """生成严格折外 `09:35` 早盘先验原始净分 `morning_szse344_prior_score_raw` `(n_days, n_codes)` float32。

    首月无历史折及停牌/封板未入选行保持 `np.nan`；在 POSIX 下以 4 进程 × 4 线程（共 16 核）
    并行运行 `(00/300 × buy/sell)` 四路折外训练。
    """
    n_days, n_codes = len(days), len(codes)
    through_date = max(days)

    @dataclass
    class _MinimalTensorProxy:
        days: tuple[str, ...]
        codes: tuple[str, ...]
        is_chinext: np.ndarray
        close_1m: np.ndarray
        low_1m: np.ndarray
        high_1m: np.ndarray
        vol_1m: np.ndarray
        amt_1m: np.ndarray
        l1_limit_up: np.ndarray
        l1_limit_down: np.ndarray
        l1_volume: np.ndarray
        adj: np.ndarray
        pool_idx: np.ndarray
        next_f5_sell_day: np.ndarray
        next_f5_sell_clk_ns: np.ndarray
        next_f5_sell_vwap_adj: np.ndarray
        next_f5_buy_day: np.ndarray
        next_f5_buy_clk_ns: np.ndarray
        next_f5_buy_vwap_adj: np.ndarray
        terminal_mark_adj: np.ndarray
        same_day_f5_sell_min: np.ndarray
        same_day_f5_buy_min: np.ndarray

    proxy = _MinimalTensorProxy(
        days=days, codes=codes, is_chinext=is_chinext,
        close_1m=close_1m, low_1m=low_1m, high_1m=high_1m, vol_1m=vol_1m, amt_1m=amt_1m,
        l1_limit_up=l1_limit_up, l1_limit_down=l1_limit_down, l1_volume=l1_volume,
        adj=adj, pool_idx=pool_idx,
        next_f5_sell_day=next_f5_sell_day, next_f5_sell_clk_ns=next_f5_sell_clk_ns,
        next_f5_sell_vwap_adj=next_f5_sell_vwap_adj, next_f5_buy_day=next_f5_buy_day,
        next_f5_buy_clk_ns=next_f5_buy_clk_ns, next_f5_buy_vwap_adj=next_f5_buy_vwap_adj,
        terminal_mark_adj=terminal_mark_adj, same_day_f5_sell_min=same_day_f5_sell_min,
        same_day_f5_buy_min=same_day_f5_buy_min,
    )

    def _extract_day(d_i: int):
        c_sub = szse344_day_codes[d_i]
        if not len(c_sub):
            return None
        sz_raw = np.load(szse344_npy_paths[d_i])
        is_cx = is_chinext[c_sub]
        p_pool = pool_idx[d_i, c_sub]
        p_in = close_1m[d_i, c_sub, IDX_0935].astype(np.float64)
        hs_935 = apply_tick_half_spread_floor(spread_table.lookup_minute_vec(is_cx, p_pool, IDX_0935), p_in)
        if d_i == 0:
            p20_5m = np.maximum(0.0, lag_amount[0, c_sub]) * (5.0 / 240.0)
        else:
            lo_d = max(0, d_i - 20)
            p20_5m = np.mean(
                np.sum(np.maximum(np.nan_to_num(amt_1m[lo_d:d_i][:, c_sub, :5], nan=0.0), 0.0), axis=2),
                axis=0,
            )
        halted = (l1_volume[d_i, c_sub] <= 0.0) | (~np.isfinite(p_in)) | (p_in <= 0.0)
        _, _, b_ok, a_ok = build_causal_quote_pair(
            p_in,
            vol_1m[d_i, c_sub, IDX_0935].astype(np.float64),
            low_1m[d_i, c_sub, IDX_0935].astype(np.float64),
            high_1m[d_i, c_sub, IDX_0935].astype(np.float64),
            l1_limit_down[d_i, c_sub],
            l1_limit_up[d_i, c_sub],
            hs_935,
            halted,
        )
        elig = b_ok & a_ok
        if not np.any(elig):
            return None
        aux = _compute_morning_0935_aux_matrix(
            c_open5=close_1m[d_i, c_sub, :5].astype(np.float64),
            l_open5=low_1m[d_i, c_sub, :5].astype(np.float64),
            h_open5=high_1m[d_i, c_sub, :5].astype(np.float64),
            vol_open5=vol_1m[d_i, c_sub, :5].astype(np.float64),
            amt_open5=amt_1m[d_i, c_sub, :5].astype(np.float64),
            l2_open6=l2_inc6[d_i, c_sub, :6, :].astype(np.float64),
            l1_open=l1_open[d_i, c_sub],
            l1_prev_c=l1_prev_close[d_i, c_sub],
            lim_up=l1_limit_up[d_i, c_sub],
            lim_dn=l1_limit_down[d_i, c_sub],
            lag_amt=lag_amount[d_i, c_sub],
            lag_mcap=lag_mcap[d_i, c_sub],
            p20_open5m=p20_5m,
            prev_1d=prev_1d_ret_bp[d_i, c_sub],
            prev_5d=prev_5d_ret_bp[d_i, c_sub],
            prev_5d_vol=prev_5d_vol_bp[d_i, c_sub],
            prev_intra=prev_intraday_bp[d_i, c_sub],
            ind_codes=ind_code_idx[d_i, c_sub],
            pool_idx=p_pool,
            fut_open_ret_0935=fut_open_ret_0935_bp[d_i],
            fut_settle_ret_0935=fut_settle_ret_0935_bp[d_i],
            prior_half_spread_0935=hs_935,
        )
        c_keep = c_sub[elig]
        x_day = np.hstack((np.nan_to_num(sz_raw[elig], nan=0.0, posinf=0.0, neginf=0.0), aux[elig].astype(np.float32)))
        return np.full(len(c_keep), d_i, dtype=np.int32), c_keep, x_day

    if n_days >= 8:
        with ThreadPoolExecutor(max_workers=min(12, n_days)) as pool:
            outs = list(pool.map(_extract_day, range(n_days)))
    else:
        outs = [_extract_day(d_i) for d_i in range(n_days)]
    valid_outs = [o for o in outs if o is not None]
    if not valid_outs:
        return np.full((n_days, n_codes), np.nan, dtype=np.float32)

    all_day_i = np.concatenate([o[0] for o in valid_outs])
    all_code_j = np.concatenate([o[1] for o in valid_outs])
    all_x = np.vstack([o[2] for o in valid_outs])
    del outs, valid_outs

    n_tot = len(all_day_i)
    days_arr = np.asarray(days, dtype="<U10")
    all_dates = days_arr[all_day_i]
    all_m_in = np.full(n_tot, IDX_0935, dtype=np.int32)
    all_ind = ind_code_idx[all_day_i, all_code_j]
    all_mcap = np.log10(1.0 + np.maximum(lag_mcap[all_day_i, all_code_j], 0.0))
    all_cx = is_chinext[all_code_j]

    ec = resolve_entry_vectors(proxy, spread_table, all_day_i, all_code_j, all_m_in)  # type: ignore[arg-type]
    m_out_15 = np.full(n_tot, exit_minute_for_horizon(IDX_0935, PRIMARY_HORIZON), dtype=np.int32)
    qf_15 = resolve_exit_and_f5_vectors(proxy, spread_table, all_day_i, all_code_j, all_m_in, m_out_15, entry_cache=ec)  # type: ignore[arg-type]

    prior_net = np.full((n_days, n_codes), np.nan, dtype=np.float32)
    board_meta: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    shms: list[shared_memory.SharedMemory] = []
    tasks: list[tuple[Any, ...]] = []

    use_parallel_4x4 = os.name == "posix" and executor is not None
    per_worker_threads = 4 if use_parallel_4x4 else min(16, int(lgb_params.get("num_threads", 16)))
    params_w = dict(lgb_params, force_col_wise=True, num_threads=per_worker_threads)

    try:
        for board_str, b_sel in (("00", ~all_cx), ("300", all_cx)):
            b_rows = np.flatnonzero(b_sel)
            if len(b_rows) < 100:
                continue
            bd_i = all_day_i[b_rows]
            bc_j = all_code_j[b_rows]
            bd = all_dates[b_rows]
            bx = np.ascontiguousarray(all_x[b_rows], dtype=np.float32)
            bind = all_ind[b_rows]
            bmcap = all_mcap[b_rows]
            b_ec = {k: v[b_rows] for k, v in ec.items() if not k.startswith("_")}
            b_qf = {PRIMARY_HORIZON: {k: v[b_rows] for k, v in qf_15.items()}}
            b_slot = np.full(len(b_rows), GRID_18_SLOT_KEYS[1], dtype=object)
            b_buck = np.ones(len(b_rows), dtype=np.int16)

            t_map = _compute_board_clean_labels_shm(
                day_idx=bd_i, ind_id=bind, log_mcap=bmcap, bucket_id=b_buck,
                days_tuple=days, entry_cache=b_ec, through_date=through_date,
                dates_shared=bd, slot_keys_shared=b_slot, executor=executor,
                horizons=(PRIMARY_HORIZON,), qf_by_h=b_qf,
            )
            layout = build_board_section_layout(bd_i, b_buck, days, BUCKET_SLOT_KEYS)
            blocks = _folds_from_sorted_day_idx(bd_i, days)
            f_idx = {k: CleanLabelFoldIndex(lbl, log_mcap=bmcap, industry_codes=bind, layout=layout) for k, lbl in t_map.items()}
            board_meta[board_str] = (bd_i, bc_j)

            shm_x = shared_memory.SharedMemory(create=True, size=max(1, bx.nbytes))
            shms.append(shm_x)
            np.ndarray(bx.shape, dtype=np.float32, buffer=shm_x.buf)[:] = bx
            del bx

            for s in SIDES:
                tk = f"{PRIMARY_HORIZON}__{s}"
                lbl = t_map[tk]
                fold_specs = []
                for blk in blocks[1:]:
                    fd = blk[0][0]
                    va_s, va_e = int(blk[0][1].start), int(blk[-1][1].stop)
                    pe, excl, ov_r, _, ov_std = f_idx[tk].matured_train_overrides(fd)
                    fold_specs.append((int(pe), excl, ov_r, ov_std, va_s, va_e))
                tasks.append((
                    board_str, s, shm_x.name, (len(b_rows), all_x.shape[1]),
                    lbl.standardized_label.copy(), lbl.hist20d_slot_vol_bp.copy(),
                    fold_specs, params_w, int(lgb_rounds),
                ))

        del all_x, ec, qf_15
        gc.collect()

        results_by_board: dict[str, dict[str, tuple[np.ndarray, np.ndarray]]] = {}
        if use_parallel_4x4 and len(tasks) > 1:
            assert executor is not None
            futs = [executor.submit(_morning_prior_side_worker, t) for t in tasks]
            for fut in as_completed(futs):
                b_str, s, preds, pmask = fut.result()
                results_by_board.setdefault(b_str, {})[s] = (preds, pmask)
        else:
            for t in tasks:
                b_str, s, preds, pmask = _morning_prior_side_worker(t)
                results_by_board.setdefault(b_str, {})[s] = (preds, pmask)

        for b_str, (bd_i, bc_j) in board_meta.items():
            s_map = results_by_board.get(b_str, {})
            if "buy" in s_map and "sell" in s_map:
                pb, mb = s_map["buy"]
                ps, ms = s_map["sell"]
                ok = mb & ms & np.isfinite(pb) & np.isfinite(ps)
                if np.any(ok):
                    prior_net[bd_i[ok], bc_j[ok]] = (0.5 * (pb[ok] - ps[ok])).astype(np.float32)
    finally:
        for s_obj in shms:
            try:
                s_obj.close()
            except Exception:
                pass
            try:
                s_obj.unlink()
            except Exception:
                pass
    return prior_net


_G_EXP_STATE: dict[str, Any] = {}


def _init_export_minute_worker(
    n_days: int,
    n_codes: int,
    all_codes: tuple[str, ...],
    shm_specs: dict[str, tuple[str, tuple[int, ...], str]],
    stage_dir: str,
    final_mf_dir: str,
    use_s3_pub: bool,
) -> None:
    _limit_blas_threads()
    _maybe_constrain_worker_io()
    try:
        import pyarrow as _pa
        _pa.set_cpu_count(1)
        _pa.set_io_thread_count(2)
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

    _G_EXP_STATE.clear()
    _G_EXP_STATE.update(
        all_codes=all_codes,
        shms=shms,
        views=views,
        stage_dir=Path(stage_dir),
        final_mf_dir=Path(final_mf_dir),
        publisher=publisher,
    )


def _export_minute_day_worker(task: tuple[int, str, np.ndarray]) -> dict[str, Any]:
    d_i, d_str, c_sub = task
    st = _G_EXP_STATE
    v = st["views"]
    codes_sub = [st["all_codes"][int(j)] for j in c_sub.tolist()]

    table, diag = compute_day_minute_features_arrays(
        day_str=d_str,
        codes=codes_sub,
        close_1m=v["close"][d_i, c_sub],
        vol_1m=v["vol"][d_i, c_sub],
        amt_1m=v["amt"][d_i, c_sub],
        l1_open=v["l1_open"][d_i, c_sub],
        l1_prev_close=v["l1_prev_close"][d_i, c_sub],
        l1_limit_up=v["l1_limit_up"][d_i, c_sub],
        l1_limit_down=v["l1_limit_down"][d_i, c_sub],
        lag_amount=v["lag_amount"][d_i, c_sub],
        lag_mcap=v["lag_mcap"][d_i, c_sub],
        ind_codes=v["ind_code_idx"][d_i, c_sub],
        pool_idx=v["pool_idx"][d_i, c_sub],
        ex_ante_fut_beta=v["ex_ante_fut_beta"][d_i, c_sub],
        fut_ret_3m_bp=v["fut_ret_3m_bp"][d_i],
        base20_amihud_15m=v["base20_amihud_15m"][d_i, c_sub],
        grid18_vol20_15m_bp=v["grid18_vol20_15m_bp"][d_i, c_sub],
        gap_barra_day=v["gap_barra"][d_i, c_sub],
    )

    stage_p = st["stage_dir"] / f"{d_str}.parquet"
    size_bytes, digest = write_parquet_zstd(table, stage_p, compression_level=1)
    dst_p = st["final_mf_dir"] / f"{d_str}.parquet"
    _publish_staged_file(stage_p, dst_p, publisher=st["publisher"])
    del table
    _malloc_trim()

    diag["bytes"] = size_bytes
    diag["sha256"] = digest
    diag["relative_path"] = f"minute_features/{d_str}.parquet"
    return diag


def _write_json_atomic(path: Path, payload: Mapping[str, Any], *, publisher: Any | None = None, stage_dir: Path | None = None) -> tuple[int, str]:
    assert_zero_security_codes(payload)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    digest = sha256(raw).hexdigest()
    if publisher is not None and stage_dir is not None:
        stage_dir.mkdir(parents=True, exist_ok=True)
        local_tmp = stage_dir / path.name
        local_tmp.write_bytes(raw)
        publisher.upload(local_tmp, path)
        local_tmp.unlink(missing_ok=True)
        return len(raw), digest
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_bytes(raw)
    os.replace(tmp, path)
    return len(raw), digest


def execute_wave2_c_bridge_export(
    *,
    request: Mapping[str, Any],
    contract_path: str | Path,
    out_dir: str | Path,
    mode: str = "full",
    scratch_root: str | Path | None = None,
    git_revision: str | None = None,
) -> dict[str, Any]:
    """端到端零 SQL 导出波次 2 轨道 C 净化特征底座（支持 `pilot_gate` 16 日速度门与 `full` 425 日全期导出）。"""
    if mode not in ("pilot_gate", "full"):
        raise ValueError(f"不支持的运行模式: {mode!r}")

    _limit_blas_threads()
    t0 = time.perf_counter()
    contract = load_and_validate_bridge_contract(contract_path)
    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    mf_out_dir = out_path / contract["minute_features_table"]["relative_dir"]
    mf_out_dir.mkdir(parents=True, exist_ok=True)

    # 1) 硬验冻结文件 SHA-256 与 AST 零裸读 Parquet 门禁
    book_path = Path(request["book_json_path"])
    enforce_book_sha = bool(request.get("enforce_frozen_book_sha", True))
    identities = assert_frozen_identities(book_path, enforce_book_sha=enforce_book_sha)
    pkg_root = Path(__file__).resolve().parent
    ast_violations = scan_ast_raw_parquet_violations(pkg_root)
    if ast_violations:
        raise RuntimeError(f"AST 裸读 Parquet 违规: {ast_violations}")

    catalog = DevSealedCatalog(
        max_date=DEV_MAX_DATE,
        manifest_path=Path(request["catalog_manifest_path"]),
    )
    spread_table = Stage0HalfSpreadTable.from_stage0_book_json(
        json.loads(book_path.read_text(encoding="utf-8"))
    )

    from prepare_szse344_model_inputs import L1_MANIFEST_SHA, L1_ROOT

    scratch = Path(scratch_root).resolve() if scratch_root is not None else (out_path / "_scratch_bridge")
    if scratch.exists():
        shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True, exist_ok=True)
    raw_hot_base = scratch / "sz344_hot"
    sz_npy_dir = scratch / "sz344_npy"
    stage_parquet_dir = scratch / "staged_parquet"
    raw_hot_base.mkdir(parents=True, exist_ok=True)
    sz_npy_dir.mkdir(parents=True, exist_ok=True)
    stage_parquet_dir.mkdir(parents=True, exist_ok=True)

    publisher = None
    if os.name == "posix":
        from algobench.artifact_io import ObjectPublication
        publisher = ObjectPublication.for_path(out_path)

    g2_manifest = materialize_g2_28col_dev_sealed_slices(
        Path(request["g2_report_json_path"]),
        Path(request["sealed_g2_dir"]),
        max_date=DEV_MAX_DATE,
    )

    # 先快速读取开发日历（只打开集合元数据，不读逐日数据）
    factors_meta = _open_native_collection("XSHE", raw_hot_base / "meta_only")
    full_days = calendar(factors_meta.dates)
    days = _select_pilot_gate_days(full_days) if mode == "pilot_gate" else full_days
    for d in days:
        dev(d)
    oof_days = tuple(d for d in days if d >= OOF)
    n_days = len(days)
    if mode == "full" and (n_days != 425 or max(days) != DEV_MAX_DATE):
        raise RuntimeError(f"正式导出日历异常: n_days={n_days}, max_date={max(days)}")

    _log_stage_progress(f"bridge_start(mode={mode},days={n_days})", t0)

    # 2) 并发重叠加载：12 进程绕过 GIL 读 425 日 SZSE344 + 4 线程读 L1/ind/pool/fut
    src_cfg = request["multi_sources"]

    def _load_l1_raw() -> tuple[pd.DataFrame, list[str]]:
        l1_man = json.loads(read_bytes({"path": str(L1_ROOT / "manifest.json"), "sha256": L1_MANIFEST_SHA}))
        l1_cols = [
            "date", "code", "market", "prev_close", "open", "close", "high", "low",
            "limit_up", "limit_down", "volume", "total_turnover", "circulation_a",
        ]
        l1_recs = [rec for rec in l1_man["files"] if "2023-11" <= rec["month"] <= END[:7]]

        def _read_m(rec: dict[str, Any]) -> pd.DataFrame:
            df = catalog.read_parquet(rec, columns=l1_cols).to_pandas()
            df["date_s"] = df["date"].astype(str).str[:10]
            df["code"] = df["code"].astype(str).str.zfill(6)
            return df.loc[
                df["market"].eq("szse")
                & (df["date_s"] <= END)
                & df["code"].str.match(r"^(?:00|30)\d{4}$")
            ]

        with ThreadPoolExecutor(max_workers=4) as p_l1:
            frames = list(p_l1.map(_read_m, l1_recs))
        l1_all = pd.concat(frames, ignore_index=True)
        hist_days = sorted(l1_all["date_s"].unique().tolist())
        return l1_all, hist_days

    t_io_start = time.perf_counter()
    sz_workers = min(12, max(1, n_days))
    sz_results: list[tuple[int, str, list[str], np.ndarray, np.ndarray, np.ndarray, str]] = []

    try:
        # 先独立拉起 forkserver 进程池提交 SZSE344 任务，再并行读取 L1/ind/pool/fut，物理杜绝 fork-after-threads 死锁
        sz_pool_cm = (
            ProcessPoolExecutor(
                max_workers=sz_workers,
                mp_context=_mp_forkserver_ctx(),
                initializer=_init_szse344_worker,
                initargs=(str(raw_hot_base), "XSHE"),
            )
            if (os.name == "posix" and sz_workers > 1)
            else None
        )
        sz_tasks = [(i, d, str(sz_npy_dir)) for i, d in enumerate(days)]
        if sz_pool_cm is not None:
            with sz_pool_cm as sz_pool:
                sz_futs = [sz_pool.submit(_szse344_day_worker, t) for t in sz_tasks]
                with ThreadPoolExecutor(max_workers=4) as meta_pool:
                    f_l1 = meta_pool.submit(_load_l1_raw)
                    f_ind = meta_pool.submit(
                        _load_pit_industries,
                        days, Path(src_cfg["industry_root"]), src_cfg["industry_manifest_sha"], catalog=catalog,
                    )
                    f_pool = meta_pool.submit(
                        _load_pit_pools,
                        days, Path(src_cfg["components_root"]), src_cfg["components_sha"], src_cfg["prior_sets"], catalog=catalog,
                    )
                    f_fut = meta_pool.submit(
                        _load_futures_intraday_1m,
                        days, Path(src_cfg["futures_root"]), src_cfg["futures_manifest_sha"], catalog=catalog,
                    )
                    l1_all, hist_days = f_l1.result()
                    ind_by_day = f_ind.result()
                    pool_by_day = f_pool.result()
                    _, fut_ret_3m, _, fut_open_935, fut_settle_935, fut_daily_ret_bp = f_fut.result()
                    _log_stage_progress(f"meta_l1_ind_pool_fut_done(days={n_days})", t0)
                sz_results = [fut.result() for fut in sz_futs]
        else:
            with ThreadPoolExecutor(max_workers=4) as meta_pool:
                f_l1 = meta_pool.submit(_load_l1_raw)
                f_ind = meta_pool.submit(
                    _load_pit_industries,
                    days, Path(src_cfg["industry_root"]), src_cfg["industry_manifest_sha"], catalog=catalog,
                )
                f_pool = meta_pool.submit(
                    _load_pit_pools,
                    days, Path(src_cfg["components_root"]), src_cfg["components_sha"], src_cfg["prior_sets"], catalog=catalog,
                )
                f_fut = meta_pool.submit(
                    _load_futures_intraday_1m,
                    days, Path(src_cfg["futures_root"]), src_cfg["futures_manifest_sha"], catalog=catalog,
                )
                _init_szse344_worker(str(raw_hot_base), "XSHE")
                sz_results = [_szse344_day_worker(t) for t in sz_tasks]
                l1_all, hist_days = f_l1.result()
                ind_by_day = f_ind.result()
                pool_by_day = f_pool.result()
                _, fut_ret_3m, _, fut_open_935, fut_settle_935, fut_daily_ret_bp = f_fut.result()

        # 清理 SZSE344 原始热缓存（npy 已落盘）
        shutil.rmtree(raw_hot_base, ignore_errors=True)
        t_sz_meta_done = time.perf_counter()
        _log_stage_progress(f"sz344_and_meta_done(days={n_days})", t0)

        # 汇总深市全部代码（szse344 与 L1 当日活跃股并集，确保 0 漏覆盖）
        sz_code_set = {c for _, _, c_list, _, _, _, _ in sz_results for c in c_list}
        l1_dev_act = set(
            l1_all.loc[l1_all["date_s"].isin(set(days)) & (pd.to_numeric(l1_all["volume"], errors="coerce") > 0), "code"].tolist()
        )
        all_codes = tuple(sorted(sz_code_set | l1_dev_act))
        if any(not c.startswith(("00", "30")) for c in all_codes):
            raise ValueError("深市 XSHE 股票池包含非 00/300 代码")
        n_codes = len(all_codes)
        code_to_j = {c: j for j, c in enumerate(all_codes)}
        codes_sorted_arr = np.asarray(all_codes)
        is_chinext = np.array([c.startswith("30") for c in all_codes], dtype=bool)

        # G2 28 列复合先验加载（读取已物理截断只读切片）
        t_g2_start = time.perf_counter()
        g2_comps = load_g2_28col_composites(days, code_to_j, g2_manifest, catalog=catalog)
        t_g2_done = time.perf_counter()

        # 组装 SZSE344 分侧矩阵与严格 <= T-1 trait20d / surprise
        szse344_dir_taker = np.full((n_days, n_codes), np.nan, dtype=np.float32)
        szse344_dir_cph = np.full((n_days, n_codes), np.nan, dtype=np.float32)
        daily_q = np.full((n_days, n_codes), np.nan, dtype=np.float32)
        szse344_day_codes: list[np.ndarray] = [np.empty(0, dtype=np.int32)] * n_days
        szse344_npy_paths: list[str] = [""] * n_days

        for d_i, _, c_list, t_comp, c_comp, q_day, npy_p in sz_results:
            c_idx = np.array([code_to_j[c] for c in c_list], dtype=np.int32)
            szse344_day_codes[d_i] = c_idx
            szse344_npy_paths[d_i] = npy_p
            szse344_dir_taker[d_i, c_idx] = t_comp
            szse344_dir_cph[d_i, c_idx] = c_comp
            daily_q[d_i, c_idx] = q_day
        sz_results.clear()

        szse344_trait20d, szse344_surprise = compute_trait20d_and_surprise_from_daily_q(daily_q, window=20)
        del daily_q

        # 从 l1_all 构造历史日频矩阵、复权、lag 特征及 beta_20d_mkt / ex_ante_fut_beta
        hist_days_arr = np.asarray(hist_days)
        h_len = len(hist_days)
        h_map = {d: i for i, d in enumerate(hist_days)}
        l1_all = l1_all.loc[l1_all["code"].isin(code_to_j)]
        h_mat = {
            k: np.full((h_len, n_codes), np.nan, dtype=np.float64)
            for k in ("prev_close", "open", "close", "high", "low", "limit_up", "limit_down", "volume", "total_turnover", "circulation_a")
        }
        d_pos = np.searchsorted(hist_days_arr, l1_all["date_s"].to_numpy())
        c_pos = np.searchsorted(codes_sorted_arr, l1_all["code"].to_numpy())
        for k in h_mat:
            h_mat[k][d_pos, c_pos] = pd.to_numeric(l1_all[k], errors="coerce").to_numpy(np.float64)
        del l1_all, d_pos, c_pos

        adj_h = np.full((h_len, n_codes), np.nan, dtype=np.float64)
        econ_c_h = np.full((h_len, n_codes), np.nan, dtype=np.float64)
        cur_adj = np.ones(n_codes, dtype=np.float64)
        last_c = np.full(n_codes, np.nan, dtype=np.float64)
        for t in range(h_len):
            rc, rp = h_mat["close"][t], h_mat["prev_close"][t]
            obs = np.isfinite(rc) & (rc > 0.0)
            has_r = obs & np.isfinite(last_c) & (last_c > 0.0) & np.isfinite(rp) & (rp > 0.0)
            ratio = np.where(has_r, last_c / np.where(has_r, rp, 1.0), 1.0)
            ratio = np.where(np.abs(ratio - 1.0) < 1e-6, 1.0, ratio)
            cur_adj = np.where(has_r, cur_adj * ratio, cur_adj)
            adj_h[t] = np.where(obs, cur_adj, np.nan)
            econ_c_h[t] = np.where(obs, rc * cur_adj, np.nan)
            last_c = np.where(obs, rc, last_c)

        # 严格有效交易日收益率（停牌/零成交日标 NaN，供 beta_20d_mkt 严格剔除停牌失真）
        valid_trade_h = (
            np.isfinite(h_mat["volume"]) & (h_mat["volume"] > 0.0)
            & np.isfinite(h_mat["close"]) & (h_mat["close"] > 0.0)
            & np.isfinite(h_mat["prev_close"]) & (h_mat["prev_close"] > 0.0)
        )
        ret_dec_h = np.where(
            valid_trade_h,
            h_mat["close"] / np.maximum(h_mat["prev_close"], 1e-6) - 1.0,
            np.nan,
        )
        ret1_bp_h = np.where(
            np.isfinite(h_mat["close"]) & (h_mat["close"] > 0.0) & np.isfinite(h_mat["prev_close"]) & (h_mat["prev_close"] > 0.0),
            1e4 * (h_mat["close"] / np.maximum(h_mat["prev_close"], 1e-6) - 1.0),
            0.0,
        )
        intra_bp_h = np.where(
            np.isfinite(h_mat["close"]) & (h_mat["close"] > 0.0) & np.isfinite(h_mat["open"]) & (h_mat["open"] > 0.0),
            1e4 * (h_mat["close"] / np.maximum(h_mat["open"], 1e-6) - 1.0),
            0.0,
        )
        to_h = np.where(np.isfinite(h_mat["total_turnover"]) & (h_mat["total_turnover"] >= 0.0), h_mat["total_turnover"], 0.0)
        mcap_h = np.where(
            np.isfinite(h_mat["circulation_a"]) & (h_mat["circulation_a"] > 0.0) & np.isfinite(h_mat["close"]) & (h_mat["close"] > 0.0),
            h_mat["circulation_a"] * h_mat["close"],
            to_h * 20.0,
        )
        prev_mcap_h = np.vstack([np.zeros((1, n_codes), dtype=np.float64), mcap_h[:-1]])
        xshe_mkt_ret_h = compute_xshe_mkt_daily_return(ret_dec_h, valid_trade_h, prev_mcap_h)

        dev_hi = [h_map[d] for d in days]
        beta_20d_mkt = compute_rolling_beta_20d_mkt(
            ret_dec_h, valid_trade_h, xshe_mkt_ret_h, dev_hi,
            window=BETA_20D_WINDOW, min_obs=BETA_20D_MIN_OBS,
            clip_low=BETA_20D_CLIP_LOW, clip_high=BETA_20D_CLIP_HIGH, fallback=BETA_20D_FALLBACK,
        )

        base_sc = np.where(np.isfinite(adj_h[dev_hi[0]]) & (adj_h[dev_hi[0]] > 0.0), adj_h[dev_hi[0]], 1.0)
        adj = adj_h[dev_hi] / base_sc[None, :]
        econ_close = econ_c_h[dev_hi] / base_sc[None, :]
        l1_open = h_mat["open"][dev_hi]
        l1_prev_close = h_mat["prev_close"][dev_hi]
        l1_limit_up = h_mat["limit_up"][dev_hi]
        l1_limit_down = h_mat["limit_down"][dev_hi]
        l1_volume = np.where(np.isfinite(h_mat["volume"][dev_hi]), h_mat["volume"][dev_hi], 0.0)
        lag_amount = np.vstack([to_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
        lag_mcap = np.vstack([mcap_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
        prev_1d = np.vstack([ret1_bp_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
        prev_intra = np.vstack([intra_bp_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
        prev_5d = np.empty((n_days, n_codes), dtype=np.float64)
        prev_5d_vol = np.empty((n_days, n_codes), dtype=np.float64)
        for t_i, hi in enumerate(dev_hi):
            w5 = ret1_bp_h[max(0, hi - 5):hi]
            prev_5d[t_i] = w5.sum(axis=0) if len(w5) else 0.0
            prev_5d_vol[t_i] = w5.std(axis=0) if len(w5) > 1 else 0.0
        del h_mat, adj_h, econ_c_h, ret_dec_h, valid_trade_h, prev_mcap_h, to_h, mcap_h

        ind_vocab_list = sorted({ind_by_day[d].get(c, "UNKNOWN") for d in days for c in all_codes})
        ind_to_id = {name: idx for idx, name in enumerate(ind_vocab_list)}
        ind_code_idx = np.empty((n_days, n_codes), dtype=np.int32)
        pool_idx = np.empty((n_days, n_codes), dtype=np.int32)
        for t_i, d in enumerate(days):
            imap = ind_by_day[d]
            pmap = pool_by_day[d]
            ind_code_idx[t_i] = [ind_to_id[imap.get(c, "UNKNOWN")] for c in all_codes]
            pool_idx[t_i] = [POOL_TO_IDX.get(pmap.get(c, "other"), POOL_TO_IDX["other"]) for c in all_codes]

        # 严格 <= T-1 个股相对匹配股指期货 Beta（与 track_c_xshe 口径一致）
        fut_h_mat = np.zeros((len(hist_days), 3), dtype=np.float64)
        for hi, hd in enumerate(hist_days):
            fut_h_mat[hi, 0] = fut_daily_ret_bp["IF"].get(hd, 0.0)
            fut_h_mat[hi, 1] = fut_daily_ret_bp["IC"].get(hd, 0.0)
            fut_h_mat[hi, 2] = fut_daily_ret_bp["IM"].get(hd, 0.0)
        ex_ante_fut_beta = np.ones((n_days, n_codes), dtype=np.float32)
        for t_i, hi in enumerate(dev_hi):
            lo = max(0, hi - 20)
            if hi - lo < 5:
                continue
            r_stk = ret1_bp_h[lo:hi]
            r_stk_c = r_stk - np.mean(r_stk, axis=0, keepdims=True)
            p_t = pool_idx[t_i]
            beta_row = np.ones(n_codes, dtype=np.float64)
            for sym_i, mask_p in ((0, p_t == 0), (1, p_t == 1), (2, p_t >= 2)):
                if not np.any(mask_p):
                    continue
                r_f = fut_h_mat[lo:hi, sym_i]
                r_fc = r_f - float(np.mean(r_f))
                var_f = float(np.dot(r_fc, r_fc))
                if var_f > 1e-3:
                    cov_sf = r_fc @ r_stk_c[:, mask_p]
                    raw_b = cov_sf / var_f
                    w_n = float(hi - lo)
                    beta_row[mask_p] = np.clip((w_n * raw_b + 5.0 * 1.0) / (w_n + 5.0), 0.3, 2.0)
            ex_ante_fut_beta[t_i] = beta_row.astype(np.float32)
        del ret1_bp_h, intra_bp_h

        # 3) 14 进程并行加载 425 日分钟线 + 前 6 截点 L2（直写 SharedMemory，绕过 GIL 零拷贝）
        t_intra_start = time.perf_counter()
        l2_accepted = json.loads(
            read_bytes({"path": str(ROOT / "szse-full683-20261124/complete.json"), "sha256": request["l2_sha256"]})
        )["accepted"]

        core_shms: dict[str, shared_memory.SharedMemory] = {}
        try:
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
            l2_inc6 = _make_shm("l2_6", (n_days, n_codes, 6, 4), np.int32, 0)

            shm_names_intra = {k: core_shms[k].name for k in ("close", "low", "high", "vol", "amt", "l2_6")}
            intra_workers = min(14, max(1, n_days))
            if os.name == "posix" and intra_workers > 1:
                with ProcessPoolExecutor(
                    max_workers=intra_workers,
                    mp_context=_mp_forkserver_ctx(),
                    initializer=_init_intraday_worker,
                    initargs=(n_days, n_codes, all_codes, l2_accepted, shm_names_intra),
                ) as i_pool:
                    list(i_pool.map(_intraday_day_worker, enumerate(days)))
            else:
                _init_intraday_worker(n_days, n_codes, all_codes, l2_accepted, shm_names_intra)
                for task in enumerate(days):
                    _intraday_day_worker(task)

            t_intra_done = time.perf_counter()
            _log_stage_progress(f"intraday_bars_l2_done(days={n_days})", t0)

            # 4) 并发计算严格 <= T-1 事前张量 (base20_amihud, grid18_vol20, F5表) + 每日 09:31 跳空 Barra 残差
            t_prep_start = time.perf_counter()
            with ThreadPoolExecutor(max_workers=4) as prep_pool:
                f_ami = prep_pool.submit(compute_sliding_prior20d_amihud_15m, close_1m, amt_1m, l1_open)
                f_vol = prep_pool.submit(
                    compute_ex_ante_grid18_vol20_15m_prior,
                    close_1m, l1_open, l1_limit_up, l1_limit_down, lag_mcap, ind_code_idx,
                )
                f_f5 = prep_pool.submit(
                    precompute_f5_cross_day_tables,
                    low_1m, high_1m, vol_1m, amt_1m, l1_limit_down, l1_limit_up, adj, econ_close,
                )
                base20_ami = f_ami.result()
                grid18_vol = f_vol.result()
                (
                    next_s_day, next_s_clk, next_s_px,
                    next_b_day, next_b_clk, next_b_px,
                    term_mark, same_s_min, same_b_min,
                ) = f_f5.result()

            # 每日导出股票集合：szse344 ∪ L1 活跃股（去重升序）
            day_active_codes: list[np.ndarray] = []
            gap_barra_mat = np.full((n_days, n_codes), np.nan, dtype=np.float32)
            for d_i in range(n_days):
                l1_act_j = np.flatnonzero(l1_volume[d_i] > 0.0).astype(np.int32)
                merged = np.union1d(szse344_day_codes[d_i], l1_act_j).astype(np.int32)
                day_active_codes.append(merged)
                if len(merged):
                    gap_barra_mat[d_i, merged] = compute_overnight_gap_barra_resid_day(
                        l1_open=l1_open[d_i, merged],
                        l1_prev_close=l1_prev_close[d_i, merged],
                        close_0931=close_1m[d_i, merged, 0],
                        lag_mcap=lag_mcap[d_i, merged],
                        ind_codes=ind_code_idx[d_i, merged],
                    )
            t_prep_done = time.perf_counter()

            # 5) 4×4 并行计算严格折外 morning_szse344_prior_score_raw
            t_prior_start = time.perf_counter()
            prior_pool_exec: ProcessPoolExecutor | None = None
            try:
                if os.name == "posix":
                    prior_pool_exec = ProcessPoolExecutor(max_workers=4, mp_context=_mp_forkserver_ctx())
                morning_prior_raw = compute_morning_0935_prior_scores_bridge(
                    days=days, codes=all_codes, is_chinext=is_chinext,
                    close_1m=close_1m, low_1m=low_1m, high_1m=high_1m, vol_1m=vol_1m, amt_1m=amt_1m,
                    l2_inc6=l2_inc6, szse344_day_codes=szse344_day_codes, szse344_npy_paths=szse344_npy_paths,
                    l1_open=l1_open, l1_prev_close=l1_prev_close, l1_limit_up=l1_limit_up, l1_limit_down=l1_limit_down,
                    l1_volume=l1_volume, adj=adj, lag_amount=lag_amount, lag_mcap=lag_mcap,
                    prev_1d_ret_bp=prev_1d, prev_5d_ret_bp=prev_5d, prev_5d_vol_bp=prev_5d_vol,
                    prev_intraday_bp=prev_intra, ind_code_idx=ind_code_idx, pool_idx=pool_idx,
                    fut_open_ret_0935_bp=fut_open_935, fut_settle_ret_0935_bp=fut_settle_935,
                    next_f5_sell_day=next_s_day, next_f5_sell_clk_ns=next_s_clk, next_f5_sell_vwap_adj=next_s_px,
                    next_f5_buy_day=next_b_day, next_f5_buy_clk_ns=next_b_clk, next_f5_buy_vwap_adj=next_b_px,
                    terminal_mark_adj=term_mark, same_day_f5_sell_min=same_s_min, same_day_f5_buy_min=same_b_min,
                    spread_table=spread_table, lgb_params=request["parameters"],
                    lgb_rounds=int(request.get("prior_rounds", 50)), executor=prior_pool_exec,
                )
            finally:
                if prior_pool_exec is not None:
                    prior_pool_exec.shutdown(wait=True)

            # 立刻释放不再需要的 SZSE344 npy、F5 表与 low/high/l2_inc6 内存
            shutil.rmtree(sz_npy_dir, ignore_errors=True)
            del next_s_day, next_s_clk, next_s_px, next_b_day, next_b_clk, next_b_px, term_mark, same_s_min, same_b_min
            del prev_1d, prev_5d, prev_5d_vol, prev_intra, adj, econ_close
            for drop_k in ("low", "high", "l2_6"):
                s_drop = core_shms.pop(drop_k)
                s_drop.close()
                s_drop.unlink()
            del low_1m, high_1m, l2_inc6
            gc.collect()
            _malloc_trim()
            t_prior_done = time.perf_counter()
            _log_stage_progress(f"morning_prior_done(days={n_days})", t0)

            # 6) 构造并写出单文件 daily_priors.parquet
            t_dp_start = time.perf_counter()
            daily_feature_mats: dict[str, np.ndarray] = {
                "trait20d_szse344_quantile_mean": szse344_trait20d,
                "g2_28col_prev_closeauc_resid_prior": g2_comps["prev_closeauc_resid"],
                "beta_20d_mkt": beta_20d_mkt,
                "g2_28col_auction_imbalance_orth_prior": g2_comps["auction_imbalance"],
                "g2_28col_auction_revision_2seg_prior": g2_comps["auction_revision"],
                "overnight_gap_barra_resid_bp": gap_barra_mat,
                "g2_28col_tplusone_gainmass_overhang": g2_comps["tplusone_gainmass"],
                "szse344_dir_taker_sweep_minus_maker_prior": szse344_dir_taker,
                "szse344_dir_cancel_phase_impact_prior": szse344_dir_cph,
                "surprise_szse344_vs_trait20d": szse344_surprise,
                "morning_szse344_prior_score_raw": morning_prior_raw,
            }
            dp_table, dp_diag = build_daily_priors_table(
                days=days,
                all_codes=all_codes,
                day_active_code_indices=day_active_codes,
                feature_matrices=daily_feature_mats,
            )
            dp_stage_path = stage_parquet_dir / "daily_priors.parquet"
            dp_bytes, dp_sha = write_parquet_zstd(dp_table, dp_stage_path, compression_level=1)
            dp_dst_path = out_path / contract["daily_priors_table"]["relative_path"]
            _publish_staged_file(dp_stage_path, dp_dst_path, publisher=publisher)
            del dp_table, daily_feature_mats, g2_comps, szse344_trait20d, szse344_dir_taker, szse344_dir_cph, szse344_surprise, morning_prior_raw
            gc.collect()
            t_dp_done = time.perf_counter()
            _log_stage_progress(f"daily_priors_exported(bytes={dp_bytes})", t0)

            # 7) 12 进程并发计算与写出 425 个 minute_features/<YYYY-MM-DD>.parquet
            t_mf_start = time.perf_counter()

            def _share_arr(key: str, arr: np.ndarray) -> tuple[str, tuple[int, ...], str]:
                src = np.ascontiguousarray(arr)
                s = shared_memory.SharedMemory(create=True, size=max(1, src.nbytes))
                core_shms[key] = s
                np.ndarray(src.shape, dtype=src.dtype, buffer=s.buf)[:] = src
                return s.name, src.shape, src.dtype.str

            shm_specs_exp: dict[str, tuple[str, tuple[int, ...], str]] = {
                "close": (core_shms["close"].name, close_1m.shape, close_1m.dtype.str),
                "vol": (core_shms["vol"].name, vol_1m.shape, vol_1m.dtype.str),
                "amt": (core_shms["amt"].name, amt_1m.shape, amt_1m.dtype.str),
                "l1_open": _share_arr("l1_open", l1_open),
                "l1_prev_close": _share_arr("l1_prev_close", l1_prev_close),
                "l1_limit_up": _share_arr("l1_limit_up", l1_limit_up),
                "l1_limit_down": _share_arr("l1_limit_down", l1_limit_down),
                "lag_amount": _share_arr("lag_amount", lag_amount),
                "lag_mcap": _share_arr("lag_mcap", lag_mcap),
                "ind_code_idx": _share_arr("ind_code_idx", ind_code_idx),
                "pool_idx": _share_arr("pool_idx", pool_idx),
                "ex_ante_fut_beta": _share_arr("ex_ante_fut_beta", ex_ante_fut_beta),
                "fut_ret_3m_bp": _share_arr("fut_ret_3m_bp", fut_ret_3m),
                "base20_amihud_15m": _share_arr("base20_amihud_15m", base20_ami),
                "grid18_vol20_15m_bp": _share_arr("grid18_vol20_15m_bp", grid18_vol),
                "gap_barra": _share_arr("gap_barra", gap_barra_mat),
            }
            del base20_ami, grid18_vol, gap_barra_mat, l1_open, l1_prev_close, l1_limit_up, l1_limit_down
            del lag_amount, lag_mcap, ind_code_idx, pool_idx, ex_ante_fut_beta, fut_ret_3m
            gc.collect()

            exp_tasks = [(i, days[i], day_active_codes[i]) for i in range(n_days)]
            exp_workers = min(12, max(1, n_days))
            if os.name == "posix" and exp_workers > 1:
                with ProcessPoolExecutor(
                    max_workers=exp_workers,
                    mp_context=_mp_forkserver_ctx(),
                    initializer=_init_export_minute_worker,
                    initargs=(n_days, n_codes, all_codes, shm_specs_exp, str(stage_parquet_dir), str(mf_out_dir), publisher is not None),
                ) as e_pool:
                    day_diags = list(e_pool.map(_export_minute_day_worker, exp_tasks))
            else:
                _init_export_minute_worker(
                    n_days, n_codes, all_codes, shm_specs_exp, str(stage_parquet_dir), str(mf_out_dir), publisher is not None
                )
                day_diags = [_export_minute_day_worker(t) for t in exp_tasks]

            t_mf_done = time.perf_counter()
            _log_stage_progress(f"minute_features_exported(files={len(day_diags)})", t0)
        finally:
            for s_obj in core_shms.values():
                try:
                    s_obj.close()
                except Exception:
                    pass
                try:
                    s_obj.unlink()
                except Exception:
                    pass

        # 8) 经冻结 DevSealedCatalog 验真回读（全量验 daily_priors + 抽样含首尾及 3 个 PILOT 日深验 minute_features）
        t_verify_start = time.perf_counter()
        sample_days = sorted({days[0], days[-1], *(d for d in PILOT if d in set(days))})
        verify_diag = verify_exported_bridge_dir(
            out_path,
            contract,
            catalog=DevSealedCatalog(max_date=DEV_MAX_DATE),
            expected_days=days,
            sample_minute_days=sample_days,
        )
        t_verify_done = time.perf_counter()

        # 9) 聚合 425 日分钟级统计并生成严格零证券代码 bridge_summary.json
        day_diags.sort(key=lambda item: item["date"])
        total_mf_rows = sum(int(d["rows"]) for d in day_diags)
        total_mf_bytes = sum(int(d["bytes"]) for d in day_diags)
        total_singleton_nan = sum(int(d["singleton_leader_nan_count"]) for d in day_diags)
        total_lunch_non_null = sum(int(d["lunch_120_122_non_null_count"]) for d in day_diags)
        if total_lunch_non_null != 0:
            raise RuntimeError(f"午休隔离总计异常: {total_lunch_non_null}")

        mf_manifest_lines = "\n".join(
            f"{d['sha256']}  {d['bytes']}  {d['relative_path']}" for d in day_diags
        ).encode("utf-8")
        mf_manifest_sha = sha256(mf_manifest_lines).hexdigest()

        mf_col_coverage: dict[str, dict[str, Any]] = {}
        for col in MINUTE_ALL_FEATURE_COLUMNS:
            nn = sum(int(d["col_stats"][col]["non_null"]) for d in day_diags)
            s1 = sum(float(d["col_stats"][col]["sum"]) for d in day_diags)
            s2 = sum(float(d["col_stats"][col]["sum_sq"]) for d in day_diags)
            mins = [d["col_stats"][col]["min"] for d in day_diags if d["col_stats"][col]["min"] is not None]
            maxs = [d["col_stats"][col]["max"] for d in day_diags if d["col_stats"][col]["max"] is not None]
            entry: dict[str, Any] = {
                "non_null_rows": int(nn),
                "total_rows": int(total_mf_rows),
                "coverage_rate": round(float(nn) / float(max(1, total_mf_rows)), 6),
            }
            if nn > 0:
                mean_v = s1 / float(nn)
                var_v = max(0.0, s2 / float(nn) - mean_v * mean_v)
                entry.update(
                    mean=round(mean_v, 6),
                    std=round(math.sqrt(var_v), 6),
                    min=round(float(min(mins)), 6),
                    max=round(float(max(maxs)), 6),
                )
            mf_col_coverage[col] = entry

        sz_meta_s = t_sz_meta_done - t_io_start
        g2_s = t_g2_done - t_g2_start
        intra_s = t_intra_done - t_intra_start
        prep_s = t_prep_done - t_prep_start
        prior_s = t_prior_done - t_prior_start
        dp_s = t_dp_done - t_dp_start
        mf_s = t_mf_done - t_mf_start
        verify_s = t_verify_done - t_verify_start
        total_wall_s = time.perf_counter() - t0
        parent_hwm_mb = _read_linux_vm_hwm_mb()

        if git_revision is None:
            try:
                git_revision = subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=str(pkg_root), text=True
                ).strip()
            except Exception:
                git_revision = "unknown"

        scale_days = 425.0 / float(max(1, n_days))
        # 保守外推：仅将已全量读取 2024+2025 年表的 g2_s 按固定项计，其余全阶段线性按 425/n_days 放大
        projected_425d_s = (
            g2_s * 1.25
            + (sz_meta_s + intra_s + prep_s + prior_s + dp_s + mf_s) * scale_days
            + verify_s * 1.5
        )
        ceiling_s = float(request.get("bridge_speed_gate_ceiling_seconds", DEFAULT_BRIDGE_SPEED_GATE_CEILING_SECONDS))
        passed_gate = bool(
            verify_diag["schema_and_types_matched"]
            and verify_diag["lunch_isolation_verified"]
            and verify_diag["primary_key_unique_verified"]
            and total_lunch_non_null == 0
            and max(days) <= DEV_MAX_DATE
            and (projected_425d_s <= ceiling_s if mode == "pilot_gate" else n_days == 425)
        )

        summary: dict[str, Any] = {
            "schema": BRIDGE_SUMMARY_SCHEMA,
            "contract_schema": BRIDGE_CONTRACT_SCHEMA,
            "mode": mode,
            "git_revision": git_revision,
            "database_queries": 0,
            "market": "XSHE",
            "boards": ["00", "300"],
            "min_date": min(days),
            "max_date": max(days),
            "days_exported": int(n_days),
            "oof_days_exported": int(len(oof_days)),
            "unique_stocks_union": int(n_codes),
            "frozen_identities": identities,
            "ast_raw_parquet_violations": 0,
            "audit_fixes_verified": {
                "fix_c1_singleton_leader_nan": True,
                "singleton_leader_nan_count": int(total_singleton_nan),
                "fix_c2_lunch_isolation_1301_1303_nan": True,
                "lunch_120_122_non_null_count": int(total_lunch_non_null),
                "fix_c2_deterministic_tiebreak": "(-cum_prev, -prior_amount, code)",
                "beta_20d_mkt_diagnostics": dp_diag["beta_20d_mkt_diagnostics"],
                "hazard_limit_chase_velocity_5m_sign_convention": (
                    "signed lossless: +clip(r5/(dist_up+10),0,20) if r5>0 else -clip(-r5/(dist_dn+10),0,20) if r5<0 else 0.0"
                ),
                "unlock_clocks_ns": {
                    "prev_day": 0,
                    "open_auction_09:25:03": 33903000000000,
                    "first_bar_09:31:00": 34260000000000,
                    "open5m_09:35:00": 34500000000000,
                },
            },
            "daily_priors": {
                "relative_path": contract["daily_priors_table"]["relative_path"],
                "sha256": dp_sha,
                "bytes": int(dp_bytes),
                "rows": int(dp_diag["rows"]),
                "columns": list(DAILY_PRIOR_ALL_COLUMNS),
                "schema_fields": [{"column": f.name, "dtype": str(f.type)} for f in DAILY_PRIORS_ARROW_SCHEMA],
                "column_coverage": dp_diag["column_coverage"],
            },
            "minute_features": {
                "relative_dir": contract["minute_features_table"]["relative_dir"],
                "file_count": len(day_diags),
                "total_rows": int(total_mf_rows),
                "total_bytes": int(total_mf_bytes),
                "minute_files_manifest_sha256": mf_manifest_sha,
                "columns": list(MINUTE_ALL_COLUMNS),
                "schema_fields": [{"column": f.name, "dtype": str(f.type)} for f in MINUTE_FEATURES_ARROW_SCHEMA],
                "column_coverage": mf_col_coverage,
            },
            "readback_verification": verify_diag,
            "runtime_profile": {
                "szse344_and_meta_seconds": round(sz_meta_s, 3),
                "g2_load_seconds": round(g2_s, 3),
                "intraday_bars_and_l2_seconds": round(intra_s, 3),
                "prior_tensor_prep_seconds": round(prep_s, 3),
                "morning_0935_prior_seconds": round(prior_s, 3),
                "daily_priors_write_seconds": round(dp_s, 3),
                "minute_features_export_seconds": round(mf_s, 3),
                "readback_verify_seconds": round(verify_s, 3),
                "total_wall_seconds": round(total_wall_s, 3),
                "parent_vm_hwm_mb": parent_hwm_mb,
                "projected_full_425d_seconds": round(projected_425d_s, 3) if mode == "pilot_gate" else round(total_wall_s, 3),
                "speed_gate_ceiling_seconds": ceiling_s,
                "memory_ceiling_gib": DEFAULT_BRIDGE_MEMORY_CEILING_GIB,
            },
            "passed": passed_gate,
        }
        assert_zero_security_codes(summary)
        summary_bytes, summary_sha = _write_json_atomic(
            out_path / "bridge_summary.json",
            summary,
            publisher=publisher,
            stage_dir=(scratch / "tmp_summary") if publisher is not None else None,
        )
        summary["summary_bytes"] = summary_bytes
        summary["summary_sha256"] = summary_sha
        return summary
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
