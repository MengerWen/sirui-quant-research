"""波次 4 轨 2 卖侧专属与波动率体制新因子研发、117 日预热分层评测及 425 日纯因果侧车导出。

严格遵守波次 4 契约 v1.1（重点落实 Opus 盲审补丁 W4-P12）与冻结内核边界：
1. 10 项微观机制新因子（双市 XSHE + XSHG）：
   - 7 个分钟级因子（w4_s1..w4_s5, w4_s7, w4_s10）在完整 240 分钟流上严格因果计算；
     侧车按 `GRID_18_INDICES`（18 固定决策截点）无损 float32（byte-stream-split + zstd-9）落盘以守住 S3 < 70%；
   - 3 个日频因子（w4_s6, w4_s8, w4_s9）严格按 `unlock_clock_ns` 分级（0 / 09:30:00 / 09:35:05），
     复用 `apply_wave3_feature_availability_gate` 保证越锁即 `NaN` / fail-closed。
2. 117 日预热期评测硬锁 `<= '2024-06-28'`（`oof_label_days_touched == 0`），经 `DevSealedCatalog(max_date='2024-06-28')` 读取；
   打破买卖对称混评，分别独立统计 `buy_first`、`sell_first`、`D_-`（涨停锁死风险）、`D_+`（跌停锁死风险），
   按 `{XSHE, XSHG} x {5% ST, 10% 主板, 20% 创业板/科创板}` 分层输出，仅剔除 `|corr| >= 0.95` 真克隆，
   严禁硬淘汰其余非克隆候选，并记录 P9 正交残差 `t_resid/q_resid` 与 Hazard `d_auc/d_lift` 增量标签。
3. 425 日纯因果 `X_t` 侧车导出（`<= '2025-09-30'`）零 `Y` 标签读取，零裸读 Parquet，零 Doris SQL。
"""
from __future__ import annotations

import atexit
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timezone
import gc
from hashlib import sha256
import json
import math
import multiprocessing as mp
from multiprocessing import shared_memory
import os
from pathlib import Path
import re
import shutil
import sys
import time
from typing import Any, Mapping, Sequence

# 在导入 numpy / pyarrow / scipy 前默认封顶 C 运行时线程并关闭 OpenMP 忙等自旋
W4_PRE_IMPORT_THREAD_ENV: dict[str, str] = {
    "OMP_WAIT_POLICY": "PASSIVE",
    "GOMP_SPINCOUNT": "0",
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "VECLIB_MAXIMUM_THREADS": "1",
}
for _env_k, _env_v in W4_PRE_IMPORT_THREAD_ENV.items():
    os.environ.setdefault(_env_k, _env_v)

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from scipy.stats import rankdata

from .dev_catalog import (
    CatalogBoundaryError,
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    materialize_truncated_parquet_slice,
    scan_ast_raw_parquet_violations,
)
from .eval_kernel import (
    CausalLeakageError,
    HAC_DEFAULT_LAG,
    _as_int64_timestamps,
    compute_clean_label,
    eval_kernel_sha256,
)
from .execution import END, START, dev
from .experiment import _open_native_collection
from .factor_factory import (
    _binary_auc_1d,
    _build_orthogonal_basis,
    _daily_hac_stats_ex_ante,
    _orthogonalize_section,
    benjamini_hochberg_fdr,
)
from .inputs import PILOT, ROOT, calendar, daily_bytes, parquet as inputs_parquet, read_bytes, verify
from .stages234 import _load_pit_pools, barra_residualize_day
from .terrain import CLOCK
from .track_c_xshe import (
    CLOCK_LABELS,
    CLOCK_NS,
    FUTURES_1M_DELIVERY_LAG_NS,
    GRID_18_INDICES,
    GRID_18_LABELS,
    GRID_18_SLOT_KEYS,
    IDX_0935,
    IDX_1301,
    IDX_1456,
    LIMIT_EPS,
    POOL_TO_IDX,
    _centered_rank_1d,
    _limit_blas_threads,
    _load_futures_intraday_1m,
    _log_stage_progress,
    _malloc_trim,
    _open_shm_untracked,
    _read_linux_vm_hwm_mb,
    _select_pilot_gate_days,
    assert_frozen_identities,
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
    compute_rolling_beta_20d_mkt,
    compute_xshe_mkt_daily_return,
    write_parquet_zstd,
)
from .wave3_bridge_exporter import (
    BLOCKED_5M,
    BLOCKED_15M,
    D130_COMPOSITE_COLS,
    DEFAULT_W3_S3_MAX_BYTES,
    DEFAULT_W3_SPEED_GATE_CEILING_SECONDS,
    W3_D130_MANIFEST_SCHEMA,
    W3_MINUTE_ALL_FEATURE_COLUMNS,
    _close_shms,
    _load_pit_industries_with_names,
    _read_verified_object_bytes,
    _resolve_manifest_backed_objects,
    compute_causal_concept_peer_weights_day,
    load_wangly_130col_priors,
    lunch_safe_return_bp,
    materialize_wangly_130col_dev_sealed,
)
from .wave3_factor_factory import (
    DEFAULT_CLONE_DROP_ABS_CORR,
    DEFAULT_FDR_Q_THRESHOLD,
    DEFAULT_ORTH_CHECK_MIN_ABS_CORR,
    EXPECTED_WARMUP_DAYS,
    FUTURES_LAG1_OFFSET_NS,
    OOF_FIRST_DATE,
    PANEL_V2_EARLIEST_CUTOFF_NS,
    SUPPORTED_MARKETS,
    Stage0MarketHalfSpreadTable,
    UNLOCK_NS_AUCTION_0925,
    UNLOCK_NS_OPEN5M_0935_PLUS5S,
    UNLOCK_NS_PREV_DAY,
    WARMUP_CUTOFF_DATE,
    WAVE3_EVAL_HORIZONS,
    apply_wave3_feature_availability_gate,
    assert_phase1_warmup_label_firewall,
    column_unlock_ns_map,
    compute_pairwise_factor_corr_matrix,
    exit_minute_for_horizon_w3,
)

W4_WARMUP_LEDGER_SCHEMA = "t0fp.wave4.warmup_factor_screen_ledger.v1"
W4_COLUMN_UNLOCK_MANIFEST_SCHEMA = "t0fp.wave4.column_unlock_manifest.v1"
W4_SIDECAR_SUMMARY_SCHEMA = "t0fp.wave4.track2_sidecar_summary.v1"
W4_DEFAULT_S3_MAX_BYTES = DEFAULT_W3_S3_MAX_BYTES  # 350_000_000_000 (70% of 500 GB quota)
W4_DEFAULT_EXT4_MIN_FREE_GIB = 1.5
W4_DEFAULT_SPEED_GATE_CEILING_SECONDS = DEFAULT_W3_SPEED_GATE_CEILING_SECONDS
W4_DEFAULT_MEMORY_CEILING_GIB = 65.0
W4_MAX_ACCOUNT_CORES = 16
W4_MAX_EXPORT_WORKERS = 14
W4_TMP_MIN_HEADROOM_GIB = 16.0

# 236 根连续竞价 1 分钟 bar 结束点：0..119 (09:31..11:30, 120 根) + 120..235 (13:01..14:56, 116 根)
# 严格剔除午休 (11:31..13:00) 与收盘集合竞价 (236..239, >= 14:57)
CONT_AUCTION_236_INDICES: tuple[int, ...] = tuple(range(236))
CONT_AUCTION_236_LABELS: tuple[str, ...] = tuple(CLOCK_LABELS[i] for i in CONT_AUCTION_236_INDICES)
W4_CUTOFF_PRESETS: dict[str, tuple[int, ...]] = {
    "grid18": GRID_18_INDICES,
    "cont236": CONT_AUCTION_236_INDICES,
}
W4_CUTOFF_DISPLAY_NAMES: dict[str, str] = {
    "grid18": "GRID_18_INDICES",
    "cont236": "CONT_AUCTION_236_INDICES",
}
W4_LUNCH_EXCLUSIVE_START_NS = 41_400_000_000_000   # 11:30:00
W4_LUNCH_INCLUSIVE_END_NS = 46_800_000_000_000     # 13:00:00
W4_CLOSING_AUCTION_START_NS = 53_820_000_000_000   # 14:57:00


def resolve_w4_cutoffs(cutoffs: str) -> tuple[str, tuple[int, ...]]:
    """规范化并校验波次 4 侧车输出截点预设（支持 grid18 与 cont236）。"""
    mode = str(cutoffs).strip().lower()
    if mode not in W4_CUTOFF_PRESETS:
        raise ValueError(f"不支持的 cutoffs 预设: {cutoffs!r}，仅支持 {tuple(W4_CUTOFF_PRESETS)}")
    return mode, W4_CUTOFF_PRESETS[mode]


def validate_w4_core_budget(
    workers: int,
    threads_per_worker: int = 1,
    *,
    max_cores: int = W4_MAX_ACCOUNT_CORES,
) -> tuple[int, int]:
    """Fail-closed 校验 1 <= workers * threads_per_worker <= max_cores（默认硬锁 16 核）。"""
    if isinstance(workers, bool) or isinstance(threads_per_worker, bool):
        raise ValueError("workers 与 threads_per_worker 必须为整数，不能为布尔值")
    if not isinstance(workers, int) or not isinstance(threads_per_worker, int):
        raise ValueError("workers 与 threads_per_worker 必须为整数")
    w = int(workers)
    tpw = int(threads_per_worker)
    cap = int(max_cores)
    if cap < 1 or w < 1 or tpw < 1 or w * tpw > cap:
        raise ValueError(
            f"核心预算违约：要求 1 <= workers * threads_per_worker <= {cap}，"
            f"实得 workers={w}, threads_per_worker={tpw} (total={w * tpw})"
        )
    return w, tpw


def configure_w4_runtime_threads(
    *,
    workers: int = 1,
    threads_per_worker: int = 1,
    pyarrow_io_threads: int = 1,
    max_cores: int = W4_MAX_ACCOUNT_CORES,
) -> dict[str, Any]:
    """封顶 OpenMP/BLAS/PyArrow 线程数并关闭忙等自旋；在 _limit_blas_threads 之后收紧 PyArrow。"""
    w, tpw = validate_w4_core_budget(workers, threads_per_worker, max_cores=max_cores)
    if isinstance(pyarrow_io_threads, bool) or not isinstance(pyarrow_io_threads, int) or not (1 <= pyarrow_io_threads <= 2):
        raise ValueError(f"pyarrow_io_threads 必须为 1 或 2，收到 {pyarrow_io_threads!r}")
    _limit_blas_threads()
    applied_env = dict(W4_PRE_IMPORT_THREAD_ENV)
    applied_env["OMP_NUM_THREADS"] = str(tpw)
    for k, v in applied_env.items():
        os.environ[k] = v
    # _limit_blas_threads() 会把 PyArrow 设为 cpu=2/io=4，必须在之后显式收紧。
    pa.set_cpu_count(1)
    pa.set_io_thread_count(pyarrow_io_threads)
    return {
        "workers": w,
        "threads_per_worker": tpw,
        "pyarrow_cpu_count": int(pa.cpu_count()),
        "pyarrow_io_thread_count": int(pa.io_thread_count()),
        "env": applied_env,
    }


def get_safe_mp_context(
    platform_name: str | None = None,
    available_methods: Sequence[str] | None = None,
) -> mp.context.BaseContext:
    """返回禁用 POSIX fork 的安全多进程上下文（Linux 优先 forkserver 并清空 preload，其余用 spawn）。"""
    plat = (sys.platform if platform_name is None else str(platform_name)).lower()
    avail = (
        tuple(mp.get_all_start_methods())
        if available_methods is None
        else tuple(str(m) for m in available_methods)
    )
    if plat.startswith("linux"):
        if "forkserver" in avail:
            method = "forkserver"
        elif "spawn" in avail:
            method = "spawn"
        else:
            raise RuntimeError(f"Linux 下缺少安全多进程启动方式 (forkserver/spawn)，可用: {avail}")
    else:
        if "spawn" in avail:
            method = "spawn"
        else:
            raise RuntimeError(f"当前平台 {plat!r} 缺少 spawn 启动方式，可用: {avail}")
    if method not in ("forkserver", "spawn"):
        raise RuntimeError(f"禁止使用不安全多进程上下文 {method!r}，仅允许 ('forkserver', 'spawn')")
    ctx = mp.get_context(method)
    if ctx.get_start_method() == "forkserver" and hasattr(ctx, "set_forkserver_preload"):
        ctx.set_forkserver_preload([])
    return ctx


def _read_cgroup_memory_peak_bytes(
    *,
    proc_cgroup_path: Path = Path("/proc/self/cgroup"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
) -> int | None:
    candidates: list[Path] = []
    if proc_cgroup_path.is_file():
        try:
            text = proc_cgroup_path.read_text(encoding="utf-8", errors="ignore")
            for line in text.splitlines():
                parts = line.split(":", 2)
                if len(parts) != 3:
                    continue
                _, controllers, rel_path = parts
                rel = rel_path.strip().lstrip("/")
                if controllers == "":
                    candidates.append(cgroup_root / rel / "memory.peak" if rel else cgroup_root / "memory.peak")
                elif "memory" in controllers.split(","):
                    candidates.append(
                        (cgroup_root / "memory" / rel / "memory.max_usage_in_bytes")
                        if rel
                        else (cgroup_root / "memory" / "memory.max_usage_in_bytes")
                    )
        except Exception:
            pass
    candidates.append(cgroup_root / "memory.peak")
    for cand in candidates:
        if not cand.is_file():
            continue
        try:
            raw = cand.read_text(encoding="utf-8", errors="ignore").strip()
            val = int(raw)
            if val > 0:
                return val
        except Exception:
            continue
    return None


def _read_observed_peak_memory_gib(
    *,
    cgroup_peak_bytes: int | None = None,
    vm_hwm_mb: float | None = None,
    proc_cgroup_path: Path = Path("/proc/self/cgroup"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
) -> tuple[float | None, str]:
    cg_b = (
        int(cgroup_peak_bytes)
        if cgroup_peak_bytes is not None
        else _read_cgroup_memory_peak_bytes(proc_cgroup_path=proc_cgroup_path, cgroup_root=cgroup_root)
    )
    if cg_b is not None and cg_b > 0:
        return round(float(cg_b) / (1024.0 ** 3), 6), "cgroup_memory_peak"
    hwm_mb = vm_hwm_mb if vm_hwm_mb is not None else _read_linux_vm_hwm_mb()
    if hwm_mb is not None and math.isfinite(float(hwm_mb)) and float(hwm_mb) > 0.0:
        return round(float(hwm_mb) / 1024.0, 6), "proc_vm_hwm"
    if os.name == "nt":
        try:
            import psutil
            peak_wset = getattr(psutil.Process().memory_info(), "peak_wset", None)
            if peak_wset is not None and int(peak_wset) > 0:
                return round(float(peak_wset) / (1024.0 ** 3), 6), "windows_peak_wset"
        except Exception:
            pass
    return None, "unavailable"


def evaluate_w4_memory_gate(
    *,
    mode: str,
    n_days: int,
    full_days: int = 425,
    memory_ceiling_gib: float = W4_DEFAULT_MEMORY_CEILING_GIB,
    observed_peak_gib: float | None = None,
    peak_source: str | None = None,
    fixed_overhead_gib: float = 0.0,
    use_live_probe: bool = True,
    second_observed_peak_gib: float | None = None,
    second_n_days: int | None = None,
) -> dict[str, Any]:
    """按实测峰值（优先 cgroup memory.peak，回退 VmHWM）外推全期内存并执行上限 fail-closed 判定。

    支持可选两点实测斜率外推（second_observed_peak_gib + second_n_days），口径与
    `scripts/verify_guard_efficiency.py` 一致。
    """
    if n_days < 1 or full_days < 1:
        raise ValueError(f"n_days 与 full_days 必须 >= 1，收到 n_days={n_days}, full_days={full_days}")
    ceil_gib = float(memory_ceiling_gib)
    if not (math.isfinite(ceil_gib) and ceil_gib > 0.0):
        raise ValueError(f"memory_ceiling_gib 必须为正有限数，收到 {memory_ceiling_gib!r}")
    if (second_observed_peak_gib is None) != (second_n_days is None):
        raise ValueError("second_observed_peak_gib 与 second_n_days 必须同时提供或同时省略")
    if second_observed_peak_gib is not None and second_n_days is not None:
        if isinstance(second_n_days, bool) or int(second_n_days) < 1:
            raise ValueError(f"second_n_days 必须为 >= 1 的整数，收到 {second_n_days!r}")
        if int(second_n_days) == int(n_days):
            raise ValueError(f"second_n_days ({second_n_days}) 不能等于 n_days ({n_days})")
        sec_b = float(second_observed_peak_gib)
        if not (math.isfinite(sec_b) and sec_b >= 0.0):
            raise ValueError(f"second_observed_peak_gib 必须为非负有限数，收到 {second_observed_peak_gib!r}")
    obs = observed_peak_gib
    src = peak_source or ("injected" if obs is not None else "unavailable")
    if obs is None and use_live_probe:
        obs, src = _read_observed_peak_memory_gib()
    scale = (float(full_days) / float(n_days)) if mode == "pilot_gate" else 1.0
    if obs is None or not math.isfinite(float(obs)) or float(obs) < 0.0:
        return {
            "observed_peak_gib": None,
            "projected_full_memory_gib": None,
            "memory_ceiling_gib": ceil_gib,
            "peak_source": src,
            "memory_scale_factor": round(scale, 6),
            "extrapolation_method": "unavailable",
            "marginal_gib_per_day": None,
            "memory_gate_passed": False,
        }
    obs_f = float(obs)
    if mode == "pilot_gate" and second_observed_peak_gib is not None and second_n_days is not None:
        u1, b1 = float(second_n_days), float(second_observed_peak_gib)
        u2, b2 = float(n_days), obs_f
        slope = max(0.0, (b2 - b1) / (u2 - u1))
        u_hi, b_hi = (u2, b2) if u2 >= u1 else (u1, b1)
        scale = float(full_days) / u_hi
        projected = max(b1, b2, b_hi + slope * max(0.0, float(full_days) - u_hi))
        method = "two_point_empirical_slope"
        marginal: float | None = round(slope, 6)
    else:
        fixed = max(0.0, float(fixed_overhead_gib))
        projected = (fixed + max(0.0, obs_f - fixed) * scale) if scale > 1.0 else obs_f
        method = "single_point_linear"
        marginal = None
    return {
        "observed_peak_gib": round(obs_f, 6),
        "projected_full_memory_gib": round(projected, 6),
        "memory_ceiling_gib": ceil_gib,
        "peak_source": src,
        "memory_scale_factor": round(scale, 6),
        "extrapolation_method": method,
        "marginal_gib_per_day": marginal,
        "memory_gate_passed": bool(projected <= ceil_gib),
    }
W4_DEFAULT_WARMUP_SAMPLE_SLOTS: tuple[str, ...] = (
    "09:35", "09:45", "09:55", "10:20", "11:05", "13:25", "14:45",
)

# 7 个分钟级新因子（6 个纯个股 + 1 个期指滞后 +5s）
W4_MINUTE_STOCK_FEATURE_COLUMNS: tuple[str, ...] = (
    "w4_s1_price_vol_elasticity_5m",
    "w4_s2_signed_tick_vol_x_dist_limit_up",
    "w4_s3_turnover_20d_qtl_near_limit_up",
    "w4_s4_vol_weighted_upper_wick_close_loc",
    "w4_s5_intraday_high_retest_fail_count",
    "w4_s7_concept_and_market_limit_up_breadth_loo",
)
W4_MINUTE_FUTURES_FEATURE_COLUMNS: tuple[str, ...] = (
    "w4_s10_vol_of_vol_dispersion_x_tail_beta",
)
W4_MINUTE_ALL_FEATURE_COLUMNS: tuple[str, ...] = (
    W4_MINUTE_STOCK_FEATURE_COLUMNS + W4_MINUTE_FUTURES_FEATURE_COLUMNS
)

# 3 个日频新因子
W4_DAILY_FEATURE_COLUMNS: tuple[str, ...] = (
    "w4_s6_limit_streak_prev_limit_gap_state",
    "w4_s8_t1_gain_overhang_x_gap_exhaustion",
    "w4_s9_d130_large_order_net_buy_asymmetry",
)

W4_ALL_10_FACTOR_COLUMNS: tuple[str, ...] = (
    "w4_s1_price_vol_elasticity_5m",
    "w4_s2_signed_tick_vol_x_dist_limit_up",
    "w4_s3_turnover_20d_qtl_near_limit_up",
    "w4_s4_vol_weighted_upper_wick_close_loc",
    "w4_s5_intraday_high_retest_fail_count",
    "w4_s6_limit_streak_prev_limit_gap_state",
    "w4_s7_concept_and_market_limit_up_breadth_loo",
    "w4_s8_t1_gain_overhang_x_gap_exhaustion",
    "w4_s9_d130_large_order_net_buy_asymmetry",
    "w4_s10_vol_of_vol_dispersion_x_tail_beta",
)

W4_DAILY_COLUMN_UNLOCK_NS_MAP: dict[str, int] = {
    "w4_s6_limit_streak_prev_limit_gap_state": UNLOCK_NS_AUCTION_0925,         # 09:30:00
    "w4_s8_t1_gain_overhang_x_gap_exhaustion": UNLOCK_NS_OPEN5M_0935_PLUS5S,   # 09:35:05
    "w4_s9_d130_large_order_net_buy_asymmetry": UNLOCK_NS_PREV_DAY,            # 0 (pure T-1)
}

W4_FEATURE_METADATA: dict[str, dict[str, Any]] = {
    "w4_s1_price_vol_elasticity_5m": {
        "granularity": "minute_grid18_from_240m",
        "unlock_clock_ns": "minute_bar_end",
        "lunch_blocked_indices": [120, 121, 122, 123, 124],
        "futures_lag1_required": False,
        "mechanism": "price_volume_elasticity_near_limit_up_squeeze_vs_distribution",
    },
    "w4_s2_signed_tick_vol_x_dist_limit_up": {
        "granularity": "minute_grid18_from_240m",
        "unlock_clock_ns": "minute_bar_end",
        "lunch_blocked_indices": [120, 121, 122, 123, 124],
        "futures_lag1_required": False,
        "mechanism": "tick_rule_signed_volume_ratio_times_distance_to_limit_up",
    },
    "w4_s3_turnover_20d_qtl_near_limit_up": {
        "granularity": "minute_grid18_from_240m",
        "unlock_clock_ns": "minute_bar_end",
        "lunch_blocked_indices": [120, 121, 122, 123, 124],
        "futures_lag1_required": False,
        "mechanism": "prior_20d_same_5m_turnover_quantile_near_limit_up",
    },
    "w4_s4_vol_weighted_upper_wick_close_loc": {
        "granularity": "minute_grid18_from_240m",
        "unlock_clock_ns": "minute_bar_end",
        "lunch_blocked_indices": [120, 121, 122, 123, 124],
        "futures_lag1_required": False,
        "mechanism": "turnover_weighted_upper_wick_rejection_and_close_loc_decel",
    },
    "w4_s5_intraday_high_retest_fail_count": {
        "granularity": "minute_grid18_from_240m",
        "unlock_clock_ns": "minute_bar_end",
        "lunch_blocked_indices": [120, 121, 122, 123, 124],
        "futures_lag1_required": False,
        "mechanism": "causal_intraday_prior_high_retest_failure_count_and_vol_decay",
    },
    "w4_s6_limit_streak_prev_limit_gap_state": {
        "granularity": "daily_prior",
        "unlock_clock_ns": int(UNLOCK_NS_AUCTION_0925),
        "lunch_blocked_indices": [],
        "futures_lag1_required": False,
        "mechanism": "tminus1_limit_streak_sealed_vs_broken_times_open_gap_room_ratio",
    },
    "w4_s7_concept_and_market_limit_up_breadth_loo": {
        "granularity": "minute_grid18_from_240m",
        "unlock_clock_ns": "minute_bar_end",
        "lunch_blocked_indices": [],
        "futures_lag1_required": False,
        "mechanism": "same_cutoff_loo_industry_concept_market_near_limit_up_breadth",
    },
    "w4_s8_t1_gain_overhang_x_gap_exhaustion": {
        "granularity": "daily_prior",
        "unlock_clock_ns": int(UNLOCK_NS_OPEN5M_0935_PLUS5S),
        "lunch_blocked_indices": [],
        "futures_lag1_required": False,
        "mechanism": "d130_tplus1_gain_overhang_and_3d_gain_times_open5m_exhaustion",
    },
    "w4_s9_d130_large_order_net_buy_asymmetry": {
        "granularity": "daily_prior",
        "unlock_clock_ns": int(UNLOCK_NS_PREV_DAY),
        "lunch_blocked_indices": [],
        "futures_lag1_required": False,
        "mechanism": "pure_tminus1_d130_grain_minus_attention_closeauc_and_5d_skew",
    },
    "w4_s10_vol_of_vol_dispersion_x_tail_beta": {
        "granularity": "minute_grid18_from_240m",
        "unlock_clock_ns": "minute_bar_end_and_fut_avail_minus_60s",
        "lunch_blocked_indices": list(range(120, 136)),
        "futures_lag1_required": True,
        "mechanism": "intraday_vol_of_vol_vs_benchmark_futures_lag1_times_tail_beta_asym",
    },
}

W4_DAILY_TIME_COLUMNS: tuple[str, ...] = ("date", "code")
W4_DAILY_ALL_COLUMNS: tuple[str, ...] = W4_DAILY_TIME_COLUMNS + W4_DAILY_FEATURE_COLUMNS
W4_MINUTE_TIME_COLUMNS: tuple[str, ...] = ("date", "code", "minute_idx", "bar_end_ns", "fut_avail_ns")
W4_MINUTE_ALL_COLUMNS: tuple[str, ...] = W4_MINUTE_TIME_COLUMNS + W4_MINUTE_ALL_FEATURE_COLUMNS

W4_DAILY_PRIORS_ARROW_SCHEMA = pa.schema([
    pa.field("date", pa.string()),
    pa.field("code", pa.string()),
    *[pa.field(col, pa.float32()) for col in W4_DAILY_FEATURE_COLUMNS],
])

W4_MINUTE_FEATURES_ARROW_SCHEMA = pa.schema([
    pa.field("date", pa.string()),
    pa.field("code", pa.string()),
    pa.field("minute_idx", pa.uint8()),
    pa.field("bar_end_ns", pa.int64()),
    pa.field("fut_avail_ns", pa.int64()),
    *[pa.field(col, pa.float32()) for col in W4_MINUTE_ALL_FEATURE_COLUMNS],
])

W4_BOARD_STRATA: dict[str, tuple[str, ...]] = {
    "XSHE": ("5pct_st", "10pct_main", "20pct_chinext"),
    "XSHG": ("5pct_st", "10pct_main", "20pct_star"),
}

W4_D130_GRAIN_VIDS: tuple[str, ...] = (
    "VAR-ACTIVITY-GRAIN-001-01",
    "VAR-ACTIVITY-GRAIN-001-02",
    "VAR-ACTIVITY-GRAIN-001-03",
    "VAR-ACTIVITY-GRAIN-001-04",
)
W4_D130_ATTN_VIDS: tuple[str, ...] = (
    "VAR-ACTIVITY-ATTENTION-001-01",
    "VAR-ACTIVITY-ATTENTION-001-04",
)
W4_D130_CLOSEAUC_VIDS: tuple[str, ...] = (
    "VAR-CLOSEAUC-RESID-002-01",
    "VAR-CLOSEAUC-RESID-002-03",
)
W4_D130_GAINMASS_VIDS: tuple[str, ...] = (
    "VAR-TPLUSONE-GAINMASS-001-01",
    "VAR-TPLUSONE-GAINMASS-001-02",
    "VAR-TPLUSONE-GAINMASS-001-03",
    "VAR-TPLUSONE-GAINMASS-001-04",
    "VAR-TPLUSONE-GAINMASS-001-05",
)
W4_NEEDED_D130_STOCK_VIDS: frozenset[str] = frozenset(
    (*W4_D130_GRAIN_VIDS, *W4_D130_ATTN_VIDS, *W4_D130_CLOSEAUC_VIDS, *W4_D130_GAINMASS_VIDS)
)

_MINUTE_FIELDS_OHLCV = ("rq_code", "timestamp", "open", "close", "low", "high", "volume", "total_turnover")
_BLOCKED_16M = frozenset(range(0, 16)) | frozenset(range(120, 136))


def _is_w4_minute_col(col: str) -> bool:
    return col in W4_MINUTE_ALL_FEATURE_COLUMNS


def apply_wave4_feature_availability_gate(
    features: Mapping[str, Sequence[float] | np.ndarray],
    decision_at_ns: int | Sequence[int] | np.ndarray,
    *,
    unlock_ns_map: Mapping[str, int] | None = None,
    feature_available_at_ns: Mapping[str, int | Sequence[int] | np.ndarray] | None = None,
    minute_bar_end_ns: Sequence[int] | np.ndarray | None = None,
    minute_fut_avail_ns: Sequence[int] | np.ndarray | None = None,
    decision_mode: str = "grid",
    is_grid_row_mask: Sequence[bool] | np.ndarray | None = None,
    strict_unknown_columns: bool = True,
    assert_pre_masked: bool = False,
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """波次 4 纯函数列级可得时钟门禁（复用波次 3 `apply_wave3_feature_availability_gate`）。"""
    if decision_mode not in ("grid", "wakeup", "mixed"):
        raise ValueError(f"不支持的 decision_mode: {decision_mode!r}")

    dec_raw = _as_int64_timestamps(decision_at_ns, "decision_at_ns")
    in_len: int | None = None
    w4_min_cols: dict[str, np.ndarray] = {}
    delegate_cols: dict[str, np.ndarray] = {}
    for col, raw_vals in features.items():
        c_str = str(col)
        arr = np.array(raw_vals, dtype=np.float64, copy=True)
        if arr.ndim != 1:
            raise ValueError(f"特征列 {c_str!r} 必须为一维数组，收到 shape={arr.shape}")
        if in_len is None:
            in_len = len(arr)
        elif len(arr) != in_len:
            raise ValueError(f"特征列 {c_str!r} 长度 {len(arr)} != {in_len}")
        if _is_w4_minute_col(c_str):
            w4_min_cols[c_str] = arr
        else:
            delegate_cols[c_str] = arr

    n = int(dec_raw.shape[0]) if in_len is None else in_len
    if dec_raw.ndim != 1:
        raise ValueError("decision_at_ns 必须为一维或标量")
    if dec_raw.shape[0] == 1 and n > 1:
        dec_ns = np.full(n, int(dec_raw[0]), dtype=np.int64)
    elif dec_raw.shape[0] == n:
        dec_ns = dec_raw
    else:
        raise ValueError(f"decision_at_ns 长度 {dec_raw.shape[0]} 与特征行数 {n} 不一致")

    if decision_mode == "grid":
        grid_mask = np.ones(n, dtype=bool)
    elif decision_mode == "wakeup":
        grid_mask = np.zeros(n, dtype=bool)
    else:
        if is_grid_row_mask is None:
            raise ValueError("decision_mode='mixed' 时必须提供 is_grid_row_mask")
        grid_mask = np.asarray(is_grid_row_mask, dtype=bool)
        if grid_mask.shape != (n,):
            raise ValueError(f"is_grid_row_mask 形状 {grid_mask.shape} != {(n,)}")
    wake_mask = ~grid_mask

    per_col_unlock: dict[str, int | str] = {}
    per_col_masked: dict[str, int] = {}
    minute_align_verified = False
    futures_lag1_verified = False

    if w4_min_cols and n > 0:
        if minute_bar_end_ns is None:
            raise CausalLeakageError("存在波次 4 分钟特征列但缺少 minute_bar_end_ns")
        bar_ns = _as_int64_timestamps(minute_bar_end_ns, "minute_bar_end_ns")
        if bar_ns.shape != (n,):
            raise ValueError(f"minute_bar_end_ns 长度 {bar_ns.shape[0]} != {n}")
        bad_grid = np.flatnonzero(grid_mask & (bar_ns != dec_ns))
        if len(bad_grid):
            i = int(bad_grid[0])
            raise CausalLeakageError(
                f"波次 4 分钟特征网格错位 (row={i}: bar_end_ns={int(bar_ns[i])} != decision_at_ns={int(dec_ns[i])})"
            )
        bad_wake = np.flatnonzero(wake_mask & (bar_ns > dec_ns))
        if len(bad_wake):
            i = int(bad_wake[0])
            raise CausalLeakageError(
                f"波次 4 分钟特征唤醒前视 (row={i}: bar_end_ns={int(bar_ns[i])} > decision_at_ns={int(dec_ns[i])})"
            )
        minute_align_verified = True

    has_w4_fut = any(c in W4_MINUTE_FUTURES_FEATURE_COLUMNS for c in w4_min_cols)
    if has_w4_fut and n > 0:
        if minute_fut_avail_ns is None:
            raise CausalLeakageError("存在 w4_s10 期指派生特征列但缺少 minute_fut_avail_ns")
        fut_ns = _as_int64_timestamps(minute_fut_avail_ns, "minute_fut_avail_ns")
        if fut_ns.shape != (n,):
            raise ValueError(f"minute_fut_avail_ns 长度 {fut_ns.shape[0]} != {n}")
        eff_fut_avail = fut_ns - FUTURES_LAG1_OFFSET_NS
        bad_fut = np.flatnonzero(eff_fut_avail > dec_ns)
        if len(bad_fut):
            i = int(bad_fut[0])
            raise CausalLeakageError(
                f"w4_s10 期指 mi-1 可得时钟前视 (row={i}: fut_avail_ns-60s={int(eff_fut_avail[i])} > dec={int(dec_ns[i])})"
            )
        futures_lag1_verified = True

    for col, vals in w4_min_cols.items():
        if feature_available_at_ns is not None and col in feature_available_at_ns:
            col_avail = _as_int64_timestamps(feature_available_at_ns[col], f"feature_available_at_ns[{col}]")
            if col_avail.shape[0] == 1 and n > 1:
                col_avail = np.full(n, int(col_avail[0]), dtype=np.int64)
            elif col_avail.shape != (n,):
                raise ValueError(f"feature_available_at_ns[{col}] 长度 {col_avail.shape[0]} != {n}")
            bad_inj = np.flatnonzero(np.isfinite(vals) & (col_avail > dec_ns))
            if len(bad_inj):
                i = int(bad_inj[0])
                raise CausalLeakageError(
                    f"特征 {col!r} 检测到未来可用时戳 (row={i}: avail={int(col_avail[i])} > dec={int(dec_ns[i])})"
                )
        per_col_unlock[col] = (
            "minute_bar_end_and_fut_avail_minus_60s"
            if col in W4_MINUTE_FUTURES_FEATURE_COLUMNS
            else "minute_bar_end"
        )
        per_col_masked[col] = 0

    merged_unlock = {**column_unlock_ns_map, **W4_DAILY_COLUMN_UNLOCK_NS_MAP}
    if unlock_ns_map is not None:
        merged_unlock.update(unlock_ns_map)

    gated_out: dict[str, np.ndarray] = dict(w4_min_cols)
    if delegate_cols:
        del_avail = None
        if feature_available_at_ns is not None:
            del_avail = {k: v for k, v in feature_available_at_ns.items() if k in delegate_cols}
        del_gated, del_audit = apply_wave3_feature_availability_gate(
            delegate_cols,
            dec_ns,
            unlock_ns_map=merged_unlock,
            feature_available_at_ns=del_avail,
            minute_bar_end_ns=minute_bar_end_ns,
            minute_fut_avail_ns=minute_fut_avail_ns,
            decision_mode=decision_mode,
            is_grid_row_mask=is_grid_row_mask,
            strict_unknown_columns=strict_unknown_columns,
            assert_pre_masked=assert_pre_masked,
        )
        gated_out.update(del_gated)
        minute_align_verified = minute_align_verified or bool(del_audit["minute_alignment_verified"])
        futures_lag1_verified = futures_lag1_verified or bool(del_audit["futures_lag1_verified"])
        per_col_unlock.update(del_audit["per_column_unlock_ns"])
        per_col_masked.update(del_audit["per_column_masked_count"])

    audit = {
        "decision_mode": decision_mode,
        "row_count": n,
        "minute_alignment_verified": minute_align_verified,
        "futures_lag1_verified": futures_lag1_verified,
        "per_column_unlock_ns": per_col_unlock,
        "per_column_masked_count": per_col_masked,
    }
    return gated_out, audit


def build_wave4_column_unlock_manifest(
    *,
    git_revision: str,
    coverage_by_market: Mapping[str, Mapping[str, float]] | None = None,
    ledgers_by_market: Mapping[str, Mapping[str, Any]] | None = None,
    cutoffs: str = "grid18",
) -> dict[str, Any]:
    """构建零证券代码的权威 `wave4_column_unlock_manifest.json`。"""
    cutoff_mode, cutoff_indices = resolve_w4_cutoffs(cutoffs)
    cutoff_labels = GRID_18_LABELS if cutoff_mode == "grid18" else CONT_AUCTION_236_LABELS
    minute_granularity = "minute_cont236_from_240m" if cutoff_mode == "cont236" else "minute_grid18_from_240m"

    cols_doc: dict[str, dict[str, Any]] = {}
    for col in W4_ALL_10_FACTOR_COLUMNS:
        meta = dict(W4_FEATURE_METADATA[col])
        if col in W4_MINUTE_ALL_FEATURE_COLUMNS:
            meta["granularity"] = minute_granularity
        cov_entry: dict[str, float] = {}
        if coverage_by_market is not None:
            for mk, cmap in sorted(coverage_by_market.items()):
                if col in cmap:
                    cov_entry[mk] = round(float(cmap[col]), 6)
        meta["coverage_rate_by_market"] = cov_entry
        cols_doc[col] = meta

    markets_summary: dict[str, Any] = {}
    if ledgers_by_market is not None:
        for mk, led in sorted(ledgers_by_market.items()):
            markets_summary[mk] = {
                "warmup_days": int(led.get("warmup_days", 0)),
                "max_label_eval_date": str(led.get("max_label_eval_date", "")),
                "oof_label_days_touched": int(led.get("oof_label_days_touched", 0)),
                "retained_non_clone_count": len(led.get("retained_non_clone_factors", [])),
                "rejected_clone_count": len(led.get("rejected_clones", [])),
            }

    manifest = {
        "schema": W4_COLUMN_UNLOCK_MANIFEST_SCHEMA,
        "git_revision": git_revision,
        "database_queries": 0,
        "oof_label_days_touched": 0,
        "max_date": DEV_MAX_DATE,
        "warmup_cutoff_date": WARMUP_CUTOFF_DATE,
        "unlock_clock_tiers_ns": {
            "pure_t_minus_1": UNLOCK_NS_PREV_DAY,
            "auction_0925_complete": UNLOCK_NS_AUCTION_0925,
            "panel_v2_earliest_cutoff_0931": PANEL_V2_EARLIEST_CUTOFF_NS,
            "open5m_0935_plus_5s_delay": UNLOCK_NS_OPEN5M_0935_PLUS5S,
        },
        "minute_sidecar_grid": {
            "computed_on_full_240m_stream": True,
            "persisted_cutoffs": W4_CUTOFF_DISPLAY_NAMES[cutoff_mode],
            "persisted_cutoffs_mode": cutoff_mode,
            "persisted_cutoff_count": len(cutoff_indices),
            "persisted_cutoff_labels": list(cutoff_labels),
            "excluded_windows": ["11:31..13:00", ">=14:57"],
            "sort_order": ["code", "minute_idx"],
            "encoding": "float32_lossless_byte_stream_split_zstd9",
            "futures_lag1_offset_ns": FUTURES_LAG1_OFFSET_NS,
            "futures_rule": "fut_avail_ns - 60_000_000_000 <= decision_at_ns",
            "grid_rule": "bar_end_ns == decision_at_ns",
            "wakeup_rule": "max(bar_end_ns <= decision_at_ns)",
        },
        "daily_column_unlock_ns_map": {k: int(W4_DAILY_COLUMN_UNLOCK_NS_MAP[k]) for k in sorted(W4_DAILY_COLUMN_UNLOCK_NS_MAP)},
        "columns": cols_doc,
        "markets": markets_summary,
    }
    assert_zero_security_codes(manifest)
    return manifest


def bars_for_ohlcv(
    day: str,
    ids: Sequence[str],
    providers: Mapping[str, Any],
    read: Any = read_bytes,
) -> list[np.ndarray]:
    """复用 `inputs.daily_bytes` + `inputs.parquet`（零裸读）读取 1m OHLCV + 成交额。"""
    dev(day)
    full = providers["full"]
    coverage = inputs_parquet(
        daily_bytes(day, full.record(f"coverage/{day}.parquet"), read=read),
        ["date", "rq_code", "path", "rows", "run_id", "status"],
    ).to_pandas()
    if coverage.empty or not coverage.date.astype(str).eq(day).all():
        raise ValueError(f"{day}: coverage 为空或越界")
    if coverage.rq_code.duplicated().any() or len(ids) != len(set(ids)):
        raise ValueError("覆盖清单或参考表重复")

    location = {name: i for i, name in enumerate(ids)}
    arrays = [np.full((len(ids), 240), np.nan, dtype=np.float64) for _ in _MINUTE_FIELDS_OHLCV[2:]]
    origins = {source.root.name: source for source in providers.values()}
    need = coverage.loc[coverage.rq_code.isin(location)]
    for (run_id, relative), group in need.groupby(["run_id", "path"], dropna=False):
        if pd.isna(relative) or not relative:
            if not group.rows.eq(0).all():
                raise ValueError("正行数缺失路径")
            continue
        if run_id not in origins or not relative.startswith("stocks/"):
            raise ValueError("分钟分片来源未签收")
        record = origins[run_id].record(relative)
        raw_b = daily_bytes(day, record, read=read)
        table = inputs_parquet(raw_b, list(_MINUTE_FIELDS_OHLCV))
        if not len(table) or len(table) % 240:
            raise ValueError("分钟分片不完整")
        stamps = table["timestamp"].to_numpy().reshape(-1, 240)
        if not np.all(stamps == np.datetime64(day) + CLOCK.astype("timedelta64[m]")):
            raise ValueError("分钟时标不符")
        enc = table["rq_code"].combine_chunks().dictionary_encode()
        keys = enc.indices.to_numpy().reshape(-1, 240)
        if not np.all(keys == keys[:, :1]):
            raise ValueError("分钟证券键未按日排序")
        names = enc.dictionary.take(keys[:, 0]).to_pylist()
        if len(set(names)) != len(names):
            raise ValueError("重复分钟股票日")
        offsets = {name: i for i, name in enumerate(names)}
        vals = [table[k].to_numpy().reshape(-1, 240) for k in _MINUTE_FIELDS_OHLCV[2:]]
        dst: list[int] = []
        src: list[int] = []
        for row in group.itertuples(index=False):
            exists = row.rq_code in offsets
            if not (pd.isna(row.rows) and row.status == "prior") and row.rows != 240 * int(exists):
                raise ValueError("实收行数与清单不符")
            if exists:
                dst.append(location[row.rq_code])
                src.append(offsets[row.rq_code])
        for matrix, value in zip(arrays, vals, strict=True):
            matrix[dst] = value[src]
    return arrays


def _load_l1_market_history_w4(
    market: str,
    days: Sequence[str],
    catalog: DevSealedCatalog,
) -> tuple[pd.DataFrame, list[str]]:
    """通过传入的 `DevSealedCatalog` 读取含 `is_st`、`num_trades` 的 L1 日频历史。"""
    from prepare_szse344_model_inputs import L1_MANIFEST_SHA, L1_ROOT

    mkt_l1 = "szse" if market == "XSHE" else "sse"
    code_re = r"^(?:00|30)\d{4}$" if market == "XSHE" else r"^(?:60\d|688)\d{3}$"
    l1_man = json.loads(read_bytes({"path": str(L1_ROOT / "manifest.json"), "sha256": L1_MANIFEST_SHA}))
    l1_cols = [
        "date", "code", "market", "prev_close", "open", "close", "high", "low",
        "limit_up", "limit_down", "volume", "total_turnover", "circulation_a",
        "is_st", "num_trades",
    ]
    max_day = max(days)
    max_ym = max_day[:7]
    l1_recs = [rec for rec in l1_man["files"] if "2023-11" <= rec["month"] <= max_ym]

    def _read_m(rec: dict[str, Any]) -> pd.DataFrame:
        raw_b = read_bytes(rec)
        # 若该月为预热截断月（如 2024-06），按 catalog.max_date 执行物理受控行过滤
        if rec["month"] == catalog.max_date[:7] and catalog.max_date < f"{rec['month']}-30":
            tmp_tbl = inputs_parquet(raw_b, l1_cols, has_verified_partition_bound=False)
            tmp_df = tmp_tbl.to_pandas()
            tmp_df["date_s"] = tmp_df["date"].astype(str).str[:10]
            tmp_df = tmp_df.loc[tmp_df["date_s"] <= catalog.max_date]
            df = tmp_df
        else:
            df = catalog.read_parquet_bytes(raw_b, columns=l1_cols, has_verified_partition_bound=False).to_pandas()
            df["date_s"] = df["date"].astype(str).str[:10]
        df["code"] = df["code"].astype(str).str.zfill(6)
        return df.loc[
            df["market"].eq(mkt_l1)
            & (df["date_s"] <= max_day)
            & df["code"].str.match(code_re)
        ]

    with ThreadPoolExecutor(max_workers=4) as p_l1:
        frames = list(p_l1.map(_read_m, l1_recs))
    l1_all = pd.concat(frames, ignore_index=True)
    if str(l1_all["date_s"].max()) > catalog.max_date:
        raise CausalLeakageError(f"L1 越过目录边界: {l1_all['date_s'].max()} > {catalog.max_date}")
    hist_days = sorted(l1_all["date_s"].unique().tolist())
    return l1_all, hist_days


def _compute_tail_beta_asym_prior(
    ret_dec_h: np.ndarray,
    valid_trade_h: np.ndarray,
    mkt_ret_h: np.ndarray,
    dev_hi: Sequence[int],
    beta_20d_mkt: np.ndarray,
    *,
    window: int = BETA_20D_WINDOW,
    min_side_obs: int = 4,
    shrink_k: float = 5.0,
) -> np.ndarray:
    """严格 `[T-20, T-1]` 上行日与下行日收缩 Beta 差（零当日 `T` 泄漏）。"""
    n_days = len(dev_hi)
    n_codes = ret_dec_h.shape[1]
    out = np.zeros((n_days, n_codes), dtype=np.float32)

    for t_i, hi in enumerate(dev_hi):
        lo = max(0, int(hi) - int(window))
        if int(hi) - lo < min_side_obs * 2:
            continue
        r_w = ret_dec_h[lo:hi]
        v_w = valid_trade_h[lo:hi] & np.isfinite(r_w)
        m_w = mkt_ret_h[lo:hi]
        anchor = np.clip(
            np.where(np.isfinite(beta_20d_mkt[t_i]), beta_20d_mkt[t_i], BETA_20D_FALLBACK),
            BETA_20D_CLIP_LOW,
            BETA_20D_CLIP_HIGH,
        )

        def _side_beta(day_mask: np.ndarray) -> np.ndarray:
            idx = np.flatnonzero(day_mask & np.isfinite(m_w))
            if len(idx) < min_side_obs:
                return anchor.copy()
            xs = m_w[idx]
            ys = r_w[idx]
            ok = v_w[idx]
            ok_f = ok.astype(np.float64)
            n_o = np.sum(ok_f, axis=0)
            xm = np.where(ok, xs[:, None], 0.0)
            ym = np.where(ok, ys, 0.0)
            s_x = np.sum(xm, axis=0)
            s_y = np.sum(ym, axis=0)
            inv_n = np.where(n_o > 0.0, 1.0 / np.maximum(n_o, 1.0), 0.0)
            var_x = np.maximum(0.0, np.sum(xm * xm, axis=0) - s_x * s_x * inv_n)
            cov_xy = np.sum(xm * ym, axis=0) - s_x * s_y * inv_n
            good = (n_o >= float(min_side_obs)) & (var_x > 1e-8 * np.maximum(n_o, 1.0))
            raw_b = np.where(good, cov_xy / np.where(good, var_x, 1.0), anchor)
            raw_b = np.clip(raw_b, -1.0, 3.5)
            shrunk = (n_o * raw_b + shrink_k * anchor) / (n_o + shrink_k)
            return np.where(good, shrunk, anchor)

        b_up = _side_beta(m_w > 0.0)
        b_dn = _side_beta(m_w < 0.0)
        out[t_i] = np.clip(b_up - b_dn, -2.0, 2.0).astype(np.float32)
    return out


def compute_w4_daily_factors(
    *,
    hist_close: np.ndarray,          # (H, N)
    hist_high: np.ndarray,           # (H, N)
    hist_limit_up: np.ndarray,       # (H, N)
    hist_prev_close: np.ndarray,     # (H, N)
    hist_volume: np.ndarray,         # (H, N)
    hist_ret_dec: np.ndarray,        # (H, N)
    valid_trade_h: np.ndarray,       # (H, N) bool
    mkt_ret_h: np.ndarray,           # (H,)
    dev_hi: Sequence[int],
    l1_open: np.ndarray,             # (D, N)
    l1_prev_close: np.ndarray,       # (D, N)
    l1_limit_up: np.ndarray,         # (D, N)
    lag_amount: np.ndarray,          # (D, N)
    beta_20d_mkt: np.ndarray,        # (D, N)
    active_mask_2d: np.ndarray,      # (D, N) bool
    amt_open5m: np.ndarray,          # (D, N) sum of 09:31..09:35 turnover
    d130_raw_stock: Mapping[str, np.ndarray],
    d130_composites: Mapping[str, np.ndarray],
) -> tuple[dict[str, np.ndarray], np.ndarray]:
    """计算 3 个严格因果日频新因子 (`w4_s6`, `w4_s8`, `w4_s9`) 与 `tail_beta_asym`。

    所有滚动历史统计严格取 `[T-k, T-1]`（不含当日 `T` 收盘），保证 425 vs 117 截断逐位一致。
    """
    n_days = len(dev_hi)
    n_codes = hist_close.shape[1]
    h_len = hist_close.shape[0]

    # 1) w4_s6_limit_streak_prev_limit_gap_state (unlock 09:30:00)
    is_sealed_lu_h = (
        valid_trade_h
        & np.isfinite(hist_limit_up)
        & (hist_limit_up > 0.0)
        & (hist_close >= hist_limit_up - LIMIT_EPS)
    )
    touched_lu_h = (
        valid_trade_h
        & np.isfinite(hist_limit_up)
        & (hist_limit_up > 0.0)
        & np.isfinite(hist_high)
        & (hist_high >= hist_limit_up - LIMIT_EPS)
    )
    broken_lu_h = touched_lu_h & (~is_sealed_lu_h)

    w4_s6 = np.full((n_days, n_codes), np.nan, dtype=np.float32)
    w4_s8 = np.full((n_days, n_codes), np.nan, dtype=np.float32)
    w4_s9 = np.full((n_days, n_codes), np.nan, dtype=np.float32)

    def _avg_mats(vids: Sequence[str]) -> np.ndarray:
        mats = [d130_raw_stock[v] for v in vids if v in d130_raw_stock]
        if not mats:
            return np.full((n_days, n_codes), np.nan, dtype=np.float64)
        acc = np.zeros((n_days, n_codes), dtype=np.float64)
        cnt = np.zeros((n_days, n_codes), dtype=np.int32)
        for m in mats:
            fin = np.isfinite(m)
            acc += np.where(fin, m, 0.0)
            cnt += fin.astype(np.int32)
        return np.where(cnt > 0, acc / np.maximum(cnt, 1), np.nan)

    grain_mat = _avg_mats(W4_D130_GRAIN_VIDS)
    attn_mat = _avg_mats(W4_D130_ATTN_VIDS)
    closeauc_mat = _avg_mats(W4_D130_CLOSEAUC_VIDS)
    gainmass_comp = np.asarray(
        d130_composites.get("w3_d130_tplusone_gainmass_0935", np.full((n_days, n_codes), np.nan)),
        dtype=np.float64,
    )
    gainmass_raw = _avg_mats(W4_D130_GAINMASS_VIDS)
    closeauc_comp = np.asarray(
        d130_composites.get("w3_d130_prev_closeauc_conc_t1", np.full((n_days, n_codes), np.nan)),
        dtype=np.float64,
    )
    if not np.any(np.isfinite(closeauc_mat)):
        closeauc_mat = closeauc_comp

    for t_i, hi in enumerate(dev_hi):
        hi_i = int(hi)
        act = np.asarray(active_mask_2d[t_i], dtype=bool)
        if not np.any(act):
            continue

        # --- w4_s6: [T-5, T-1] 连板天数 + 前一日封/炸标记 × 当日开盘跳空占涨停空间比 ---
        streak = np.zeros(n_codes, dtype=np.float64)
        prev_state = np.zeros(n_codes, dtype=np.float64)
        if hi_i >= 1:
            alive = np.ones(n_codes, dtype=bool)
            for back in range(1, min(5, hi_i) + 1):
                row_idx = hi_i - back
                s_b = is_sealed_lu_h[row_idx]
                streak += (alive & s_b).astype(np.float64)
                alive = alive & s_b
            prev_state = np.where(
                is_sealed_lu_h[hi_i - 1],
                1.0,
                np.where(broken_lu_h[hi_i - 1], -1.0, 0.0),
            )
        op_t = np.asarray(l1_open[t_i], dtype=np.float64)
        pc_t = np.asarray(l1_prev_close[t_i], dtype=np.float64)
        lu_t = np.asarray(l1_limit_up[t_i], dtype=np.float64)
        ok_gap = act & np.isfinite(op_t) & (op_t > 0.0) & np.isfinite(pc_t) & (pc_t > 0.0)
        has_room = ok_gap & np.isfinite(lu_t) & (lu_t > pc_t + LIMIT_EPS)
        gap_room = np.where(
            has_room,
            np.clip((op_t - pc_t) / np.maximum(lu_t - pc_t, 1e-4), -1.5, 1.5),
            0.0,
        )
        s6_vec = np.clip((streak + 0.5 * prev_state) * (1.0 + gap_room) + 0.5 * gap_room, -15.0, 15.0)
        w4_s6[t_i, ok_gap] = s6_vec[ok_gap].astype(np.float32)

        # --- w4_s8: T+1 获利盘 + [T-3, T-1] 累计浮盈 × 开盘跳空/首 5m 换手透支（锁 09:35:05）---
        cum_gain_3d = np.zeros(n_codes, dtype=np.float64)
        if hi_i >= 1:
            lo3 = max(0, hi_i - 3)
            r3_w = np.where(valid_trade_h[lo3:hi_i] & np.isfinite(hist_ret_dec[lo3:hi_i]), hist_ret_dec[lo3:hi_i], 0.0)
            cum_gain_3d = np.clip(np.prod(1.0 + np.clip(r3_w, -0.35, 0.35), axis=0) - 1.0, -0.5, 1.5)
        gain_base = np.where(np.isfinite(gainmass_comp[t_i]), gainmass_comp[t_i], gainmass_raw[t_i])
        # 当日活跃截面内居中秩化累计 3d 浮盈并与 130 列 T+1 获利盘合成
        g3_rk = np.full(n_codes, np.nan, dtype=np.float64)
        g3_rk[act] = _centered_rank_1d(cum_gain_3d[act])
        overhang = np.where(
            np.isfinite(gain_base),
            0.65 * gain_base + 0.35 * np.nan_to_num(g3_rk, nan=0.0),
            np.nan_to_num(g3_rk, nan=0.0),
        )
        open_gap = np.where(ok_gap, np.clip(op_t / np.maximum(pc_t, 1e-6) - 1.0, -0.30, 0.30), 0.0)
        base_5m = np.maximum(np.nan_to_num(lag_amount[t_i], nan=0.0) * (5.0 / 240.0), 1e4)
        open5m_ratio = np.clip(np.nan_to_num(amt_open5m[t_i], nan=0.0) / base_5m, 0.0, 50.0)
        exhaustion = np.tanh(open_gap * 20.0) * np.log1p(open5m_ratio)
        s8_vec = np.clip(overhang * (1.0 + exhaustion), -8.0, 8.0)
        w4_s8[t_i, ok_gap] = s8_vec[ok_gap].astype(np.float32)

        # --- w4_s9: 纯 T-1 130 列大单粒度减散户关注度 + 收盘竞价净买 - [T-5, T-1] 偏度（锁 0）---
        skew_5d = np.zeros(n_codes, dtype=np.float64)
        if hi_i >= 3:
            lo5 = max(0, hi_i - 5)
            rw5 = hist_ret_dec[lo5:hi_i]
            ok5 = valid_trade_h[lo5:hi_i] & np.isfinite(rw5)
            cnt5 = np.sum(ok5, axis=0)
            m5 = np.sum(np.where(ok5, rw5, 0.0), axis=0) / np.maximum(cnt5, 1)
            d5 = np.where(ok5, rw5 - m5[None, :], 0.0)
            v5 = np.sum(d5 * d5, axis=0) / np.maximum(cnt5, 1)
            sd5 = np.sqrt(np.maximum(v5, 1e-12))
            m3_5 = np.sum(d5 * d5 * d5, axis=0) / np.maximum(cnt5, 1)
            skew_5d = np.where((cnt5 >= 3) & (v5 > 1e-10), np.clip(m3_5 / (sd5 ** 3), -4.0, 4.0), 0.0)
        g_t = grain_mat[t_i]
        a_t = attn_mat[t_i]
        c_t = closeauc_mat[t_i]
        has_d130 = np.isfinite(g_t) | np.isfinite(a_t) | np.isfinite(c_t)
        div_ga = np.where(
            np.isfinite(g_t) & np.isfinite(a_t),
            g_t - a_t,
            np.nan_to_num(g_t, nan=0.0) - np.nan_to_num(a_t, nan=0.0),
        )
        s9_vec = np.clip(div_ga + 0.5 * np.nan_to_num(c_t, nan=0.0) - 0.15 * skew_5d, -4.0, 4.0)
        ok_s9 = act & (has_d130 | (hi_i >= 3))
        w4_s9[t_i, ok_s9] = s9_vec[ok_s9].astype(np.float32)

    tail_beta_asym = _compute_tail_beta_asym_prior(
        hist_ret_dec, valid_trade_h, mkt_ret_h, dev_hi, beta_20d_mkt
    )
    return {
        "w4_s6_limit_streak_prev_limit_gap_state": w4_s6,
        "w4_s8_t1_gain_overhang_x_gap_exhaustion": w4_s8,
        "w4_s9_d130_large_order_net_buy_asymmetry": w4_s9,
    }, tail_beta_asym


def compute_rolling_5m_amt_matrix(amt_1m: np.ndarray) -> np.ndarray:
    """严格跨午休隔离的 5 分钟滚动成交额矩阵 `(n_sub, 240)`（`BLOCKED_5M` 置 `NaN`）。"""
    a = np.maximum(np.nan_to_num(np.asarray(amt_1m, dtype=np.float64), nan=0.0), 0.0)
    n_sub = a.shape[0]
    out = np.full((n_sub, 240), np.nan, dtype=np.float64)
    for base_off in (0, 120):
        cs = np.cumsum(np.hstack([np.zeros((n_sub, 1)), a[:, base_off : base_off + 120]]), axis=1)
        # mi = base_off + j, window [j-4 .. j] => cs[:, j+1] - cs[:, j-4]
        out[:, base_off + 5 : base_off + 120] = cs[:, 6:121] - cs[:, 1:116]
    return out


def compute_prior_20d_5m_turnover_quantiles_day(
    cur_amt_5m: np.ndarray,           # (n_sub, 240)
    hist_amt_5m_20d: np.ndarray | None,  # (W, n_sub, 240) strictly [T-20, T-1] or None
    lag_amount: np.ndarray,           # (n_sub,)
) -> np.ndarray:
    """计算每分钟 5m 成交额在个股严格 `[T-20, T-1]` 同时段分布中的经验分位数 `qtl in [0, 1]`。"""
    cur = np.asarray(cur_amt_5m, dtype=np.float64)
    n_sub = cur.shape[0]
    base_5m = np.maximum(np.nan_to_num(np.asarray(lag_amount, dtype=np.float64), nan=0.0) * (5.0 / 240.0), 1e4)
    # 有效历史 < 5 日时的平滑因果回退（绝不读未来）
    ratio_fb = np.divide(np.maximum(cur, 0.0) + 1.0, base_5m[:, None] + 1.0)
    fallback_q = 1.0 / (1.0 + np.exp(-np.clip(np.log(np.maximum(ratio_fb, 1e-6)), -8.0, 8.0)))
    if hist_amt_5m_20d is None or hist_amt_5m_20d.shape[0] == 0:
        return np.where(np.isfinite(cur), fallback_q, np.nan)

    hist = np.asarray(hist_amt_5m_20d, dtype=np.float64)
    if hist.ndim != 3 or hist.shape[1:] != cur.shape:
        raise ValueError(f"hist_amt_5m_20d 形状 {hist.shape} 与 cur_amt_5m {cur.shape} 不一致")
    fin_h = np.isfinite(hist)
    cnt_h = np.sum(fin_h, axis=0)
    le_cnt = np.sum(fin_h & (hist <= cur[None, :, :]), axis=0)
    emp_q = np.divide(le_cnt, np.maximum(cnt_h, 1), out=np.zeros((n_sub, 240)), where=cnt_h > 0)
    return np.where(
        np.isfinite(cur),
        np.where(cnt_h >= 5, emp_q, fallback_q),
        np.nan,
    )


def _compute_futures_vov_5m_15m_lag1(fut_ret_1m_bp: np.ndarray) -> np.ndarray:
    """对期指 `(3, 240)` 计算节内 5m 实现波动率的 15m vol-of-vol，并严格 lag-1 (`mi-1`) 对齐以满足 +5s 缓冲。"""
    f1 = np.asarray(fut_ret_1m_bp, dtype=np.float64)
    vov = np.full((3, 240), np.nan, dtype=np.float64)
    for base_off in (0, 120):
        seg = f1[:, base_off : base_off + 120]
        ok = np.isfinite(seg)
        sq = np.where(ok, seg * seg, 0.0)
        cs_sq = np.cumsum(np.hstack([np.zeros((3, 1)), sq]), axis=1)
        cs_cnt = np.cumsum(np.hstack([np.zeros((3, 1)), ok.astype(np.float64)]), axis=1)
        rv5 = np.full((3, 120), np.nan, dtype=np.float64)
        cnt5 = cs_cnt[:, 5:121] - cs_cnt[:, 0:116]
        rv5[:, 4:120] = np.where(
            cnt5 >= 2.0,
            np.sqrt(np.maximum(0.0, (cs_sq[:, 5:121] - cs_sq[:, 0:116]) / np.maximum(cnt5, 1.0))),
            np.nan,
        )
        for j in range(15, 120):
            win = rv5[:, j - 14 : j + 1]
            w_ok = np.isfinite(win)
            w_cnt = np.sum(w_ok, axis=1)
            w_m = np.sum(np.where(w_ok, win, 0.0), axis=1) / np.maximum(w_cnt, 1)
            w_var = np.sum(np.where(w_ok, (win - w_m[:, None]) ** 2, 0.0), axis=1) / np.maximum(w_cnt, 1)
            vov[:, base_off + j] = np.where(w_cnt >= 5, np.sqrt(np.maximum(w_var, 0.0)), np.nan)

    # lag-1 shift (+5s delivery buffer): row mi uses bar mi-1, blocked on <=15 and 120..135
    out = np.full((3, 240), np.nan, dtype=np.float64)
    out[:, 16:120] = vov[:, 15:119]
    out[:, 136:240] = vov[:, 135:239]
    return out


def compute_day_w4_minute_features_arrays(
    *,
    day_str: str,
    codes: Sequence[str],
    open_1m: np.ndarray | None,        # (n_sub, 240)
    close_1m: np.ndarray,              # (n_sub, 240)
    low_1m: np.ndarray,                # (n_sub, 240)
    high_1m: np.ndarray,               # (n_sub, 240)
    vol_1m: np.ndarray,                # (n_sub, 240)
    amt_1m: np.ndarray,                # (n_sub, 240)
    l1_open: np.ndarray,               # (n_sub,)
    l1_prev_close: np.ndarray,         # (n_sub,)
    l1_limit_up: np.ndarray,           # (n_sub,)
    l1_limit_down: np.ndarray,         # (n_sub,)
    lag_amount: np.ndarray,            # (n_sub,)
    ind_codes: np.ndarray,             # (n_sub,) int32
    pool_idx: np.ndarray,              # (n_sub,) int32
    tail_beta_asym: np.ndarray,        # (n_sub,) float32/float64 (<= T-1)
    fut_ret_1m_bp: np.ndarray,         # (3, 240) float64
    concept_peer_idx: np.ndarray,      # (n_sub, K) int32
    concept_peer_weights: np.ndarray,  # (n_sub, K) float32
    hist_amt_5m_20d: np.ndarray | None = None,  # (W, n_sub, 240) strictly [T-20, T-1]
    output_minute_indices: Sequence[int] | None = None,
) -> tuple[pa.Table, dict[str, Any]]:
    """在完整 240 分钟流上纯因果计算 7 个波次 4 分钟新因子，支持按指定截点（如 `GRID_18_INDICES`）切片输出。"""
    dev(day_str)
    n_sub = len(codes)
    if n_sub == 0:
        raise ValueError(f"{day_str}: 当日股票列表为空")

    codes_arr = np.asarray([str(c).zfill(6) for c in codes], dtype=object)
    sort_c = np.argsort(codes_arr, kind="mergesort")
    if not np.array_equal(sort_c, np.arange(n_sub)):
        raise ValueError(f"{day_str}: codes 须按字典序升序排列以确保 concept_peer_idx 对齐")
    if n_sub > 1 and np.any(codes_arr[1:] == codes_arr[:-1]):
        raise ValueError(f"{day_str}: 检测到重复证券代码")

    c_day = np.asarray(close_1m, dtype=np.float64)
    l_day = np.asarray(low_1m, dtype=np.float64)
    h_day = np.asarray(high_1m, dtype=np.float64)
    v_day = np.maximum(np.nan_to_num(np.asarray(vol_1m, dtype=np.float64), nan=0.0), 0.0)
    a_day = np.maximum(np.nan_to_num(np.asarray(amt_1m, dtype=np.float64), nan=0.0), 0.0)
    op_day = np.asarray(l1_open, dtype=np.float64)
    pc_day = np.asarray(l1_prev_close, dtype=np.float64)
    lu = np.asarray(l1_limit_up, dtype=np.float64)
    ld = np.asarray(l1_limit_down, dtype=np.float64)
    lag_a = np.maximum(np.nan_to_num(np.asarray(lag_amount, dtype=np.float64), nan=0.0), 0.0)
    ind_c = np.asarray(ind_codes, dtype=np.int32)
    p_pool = np.asarray(pool_idx, dtype=np.int32)
    t_beta = np.clip(np.nan_to_num(np.asarray(tail_beta_asym, dtype=np.float64), nan=0.0), -2.0, 2.0)

    if open_1m is None:
        o_day = np.empty_like(c_day)
        o_day[:, 0] = op_day
        o_day[:, 1:120] = c_day[:, 0:119]
        o_day[:, 120] = c_day[:, 119]
        o_day[:, 121:240] = c_day[:, 120:239]
    else:
        o_day = np.asarray(open_1m, dtype=np.float64)
        o_day = np.where(np.isfinite(o_day) & (o_day > 0.0), o_day, c_day)

    c_ok = np.isfinite(c_day) & (c_day > 0.0)
    safe_c = np.maximum(np.where(c_ok, c_day, 1.0), 1e-6)
    has_lu = np.isfinite(lu) & (lu > 0.0)
    safe_lu = np.maximum(np.where(has_lu, lu, safe_c[:, 0] * 1.1), 1e-6)
    _ = ld

    # 严格午休隔离 1m & 5m 收益（bp）
    r1 = np.full((n_sub, 240), np.nan, dtype=np.float64)
    am_ok1 = c_ok[:, 1:120] & c_ok[:, 0:119]
    r1[:, 1:120] = np.clip(np.where(am_ok1, 1e4 * (safe_c[:, 1:120] / safe_c[:, 0:119] - 1.0), np.nan), -2000.0, 2000.0)
    pm_ok1 = c_ok[:, 121:240] & c_ok[:, 120:239]
    r1[:, 121:240] = np.clip(np.where(pm_ok1, 1e4 * (safe_c[:, 121:240] / safe_c[:, 120:239] - 1.0), np.nan), -2000.0, 2000.0)
    op_ok0 = c_ok[:, 0] & np.isfinite(op_day) & (op_day > 0.0)
    r1[:, 0] = np.clip(np.where(op_ok0, 1e4 * (safe_c[:, 0] / np.maximum(op_day, 1e-6) - 1.0), np.nan), -2000.0, 2000.0)
    r5 = lunch_safe_return_bp(c_day, c_ok, 5, clip_bp=2500.0)

    amt_5m = compute_rolling_5m_amt_matrix(a_day)
    base_5m = np.maximum(lag_a * (5.0 / 240.0), 1e4)
    dist_lu_bp = np.where(has_lu[:, None], 1e4 * (safe_lu[:, None] / safe_c - 1.0), 2000.0)
    near_lu_w300 = np.exp(-np.clip(dist_lu_bp, 0.0, 2000.0) / 300.0)
    near_lu_w250 = np.exp(-np.clip(dist_lu_bp, 0.0, 2000.0) / 250.0)

    # 1) w4_s1_price_vol_elasticity_5m
    vol_denom = np.log1p(np.maximum(amt_5m, 0.0) / base_5m[:, None]) + 0.15
    s1 = np.where(
        c_ok & np.isfinite(r5) & np.isfinite(amt_5m),
        np.clip((r5 / vol_denom) * near_lu_w300, -1500.0, 1500.0),
        np.nan,
    )

    # 2) w4_s2_signed_tick_vol_x_dist_limit_up（严格同半场 tick-rule，午后独立重置）
    tick_sign = np.zeros((n_sub, 240), dtype=np.float64)
    for base_off in (0, 120):
        c_seg = c_day[:, base_off : base_off + 120]
        o_seg = o_day[:, base_off : base_off + 120]
        sgn_seg = np.zeros((n_sub, 120), dtype=np.float64)
        # 首个 bar 以 close vs open 判定初始符号
        d0 = c_seg[:, 0] - o_seg[:, 0]
        sgn_seg[:, 0] = np.where(np.isfinite(d0), np.sign(d0), 0.0)
        for j in range(1, 120):
            dc = c_seg[:, j] - c_seg[:, j - 1]
            cur_s = np.where(dc > 1e-9, 1.0, np.where(dc < -1e-9, -1.0, sgn_seg[:, j - 1]))
            sgn_seg[:, j] = np.where(np.isfinite(dc), cur_s, 0.0)
        tick_sign[:, base_off : base_off + 120] = sgn_seg

    sv_day = tick_sign * v_day
    dist_lu_ratio = np.where(has_lu[:, None], np.clip((safe_lu[:, None] - safe_c) / safe_lu[:, None], -0.05, 0.30) * 100.0, 10.0)
    s2 = np.full((n_sub, 240), np.nan, dtype=np.float64)
    for base_off in (0, 120):
        cs_sv = np.cumsum(np.hstack([np.zeros((n_sub, 1)), sv_day[:, base_off : base_off + 120]]), axis=1)
        cs_v = np.cumsum(np.hstack([np.zeros((n_sub, 1)), v_day[:, base_off : base_off + 120]]), axis=1)
        sv5 = cs_sv[:, 6:121] - cs_sv[:, 1:116]
        v5 = cs_v[:, 6:121] - cs_v[:, 1:116]
        signed_ratio = np.divide(sv5, v5 + 1.0)
        sl = slice(base_off + 5, base_off + 120)
        s2[:, sl] = np.where(c_ok[:, sl] & (v5 > 0.0), np.clip(signed_ratio * dist_lu_ratio[:, sl], -30.0, 30.0), np.nan)

    # 3) w4_s3_turnover_20d_qtl_near_limit_up
    qtl_20d = compute_prior_20d_5m_turnover_quantiles_day(amt_5m, hist_amt_5m_20d, lag_a)
    s3 = np.where(
        c_ok & np.isfinite(qtl_20d),
        np.clip(((qtl_20d - 0.5) * 2.0) * near_lu_w250, -1.0, 1.0),
        np.nan,
    )

    # 4) w4_s4_vol_weighted_upper_wick_close_loc
    bar_rng = np.maximum(h_day - l_day, 0.0)
    eps_rng = np.maximum(1e-6, 1e-4 * safe_c)
    upper_wick = np.clip((h_day - np.maximum(o_day, c_day)) / (bar_rng + eps_rng), 0.0, 1.0)
    close_loc = np.clip((c_day - l_day) / (bar_rng + eps_rng), 0.0, 1.0)
    uw_a = upper_wick * a_day
    cl_a = close_loc * a_day
    s4 = np.full((n_sub, 240), np.nan, dtype=np.float64)
    for base_off in (0, 120):
        cs_uw = np.cumsum(np.hstack([np.zeros((n_sub, 1)), uw_a[:, base_off : base_off + 120]]), axis=1)
        cs_cl = np.cumsum(np.hstack([np.zeros((n_sub, 1)), cl_a[:, base_off : base_off + 120]]), axis=1)
        cs_aa = np.cumsum(np.hstack([np.zeros((n_sub, 1)), a_day[:, base_off : base_off + 120]]), axis=1)
        a5_s = cs_aa[:, 6:121] - cs_aa[:, 1:116]
        vw_uw = np.divide(cs_uw[:, 6:121] - cs_uw[:, 1:116], a5_s, out=np.zeros_like(a5_s), where=a5_s > 0.0)
        vw_cl = np.divide(cs_cl[:, 6:121] - cs_cl[:, 1:116], a5_s, out=np.full_like(a5_s, 0.5), where=a5_s > 0.0)
        # 5m 收盘位置动量减速曲率：cl(t) - 2*cl(t-2) + cl(t-4)
        cl_seg = close_loc[:, base_off : base_off + 120]
        curv = cl_seg[:, 5:120] - 2.0 * cl_seg[:, 3:118] + cl_seg[:, 1:116]
        sl = slice(base_off + 5, base_off + 120)
        s4[:, sl] = np.where(c_ok[:, sl] & (a5_s > 0.0), np.clip(vw_uw + (1.0 - vw_cl) - 0.25 * curv, -2.0, 3.0), np.nan)

    # 5) w4_s5_intraday_high_retest_fail_count（严格因果日内前高 cummax(high)[:m-1]）
    h_clean = np.where(np.isfinite(h_day) & (h_day > 0.0), h_day, -1.0)
    run_hi = np.maximum.accumulate(h_clean, axis=1)
    prev_hi = np.full((n_sub, 240), np.nan, dtype=np.float64)
    prev_hi[:, 1:] = np.where(run_hi[:, :-1] > 0.0, run_hi[:, :-1], np.nan)
    # 冲高回落失败判定（不破前高且收于前高下方）
    is_fail = (
        c_ok
        & np.isfinite(prev_hi)
        & (h_day >= 0.9975 * prev_hi)
        & (c_day < 0.9990 * prev_hi)
    )
    cum_fail = np.cumsum(is_fail.astype(np.float64), axis=1)
    # 记录日内前高刷新时刻的成交额用于量能衰减比
    is_new_hi = np.zeros((n_sub, 240), dtype=bool)
    is_new_hi[:, 0] = h_clean[:, 0] > 0.0
    is_new_hi[:, 1:] = np.isfinite(prev_hi[:, 1:]) & (h_clean[:, 1:] > prev_hi[:, 1:])
    peak_amt = np.zeros((n_sub, 240), dtype=np.float64)
    cur_pa = np.zeros(n_sub, dtype=np.float64)
    for mi in range(240):
        nh = is_new_hi[:, mi]
        cur_pa = np.where(nh, a_day[:, mi], cur_pa)
        peak_amt[:, mi] = cur_pa
    vol_decay = (peak_amt - a_day) / (peak_amt + a_day + 1.0)
    s5 = np.where(c_ok, np.clip(np.log1p(cum_fail) * (1.0 + 0.5 * vol_decay), 0.0, 6.0), np.nan)
    for bm in BLOCKED_5M:
        s5[:, bm] = np.nan

    # 7) w4_s7_concept_and_market_limit_up_breadth_loo（同截点 bar_end <= dec，适配 5%/10%/20%）
    has_room = has_lu & np.isfinite(pc_day) & (pc_day > 0.0) & (lu > pc_day + LIMIT_EPS)
    lu_progress = np.where(
        has_room[:, None] & c_ok,
        (safe_c - pc_day[:, None]) / np.maximum((lu - pc_day)[:, None], 1e-4),
        np.nan,
    )
    near_lu_flag = np.where(np.isfinite(lu_progress), (lu_progress >= 0.80).astype(np.float64), 0.0)
    valid_flag = (c_ok & has_room[:, None]).astype(np.float64)

    uniq_ind, inv_ind = np.unique(ind_c, return_inverse=True)
    n_ind = len(uniq_ind)
    ind_oh = np.zeros((n_ind, n_sub), dtype=np.float64)
    ind_oh[inv_ind, np.arange(n_sub)] = 1.0
    ind_num = (ind_oh @ near_lu_flag)[inv_ind] - near_lu_flag
    ind_den = (ind_oh @ valid_flag)[inv_ind] - valid_flag
    b_ind = np.divide(ind_num, ind_den, out=np.zeros((n_sub, 240)), where=ind_den >= 1.0)

    mkt_num = np.sum(near_lu_flag, axis=0, keepdims=True) - near_lu_flag
    mkt_den = np.sum(valid_flag, axis=0, keepdims=True) - valid_flag
    b_mkt = np.divide(mkt_num, mkt_den, out=np.zeros((n_sub, 240)), where=mkt_den >= 1.0)

    p_idx = np.asarray(concept_peer_idx, dtype=np.int32)
    p_wt = np.asarray(concept_peer_weights, dtype=np.float64)
    b_cpt = b_mkt.copy()
    if p_idx.ndim == 2 and p_idx.shape[0] == n_sub and p_idx.shape[1] > 0:
        vp = p_idx >= 0
        sp = np.where(vp, p_idx, 0)
        for mi in range(240):
            fl_m = near_lu_flag[:, mi]
            ok_m = valid_flag[:, mi] > 0.5
            w_eff = np.where(vp & ok_m[sp], p_wt, 0.0)
            w_sum = np.sum(w_eff, axis=1)
            b_cpt[:, mi] = np.where(
                w_sum > 1e-8,
                np.divide(np.sum(w_eff * fl_m[sp], axis=1), w_sum, out=np.zeros(n_sub), where=w_sum > 1e-8),
                b_mkt[:, mi],
            )
    s7 = np.where(
        c_ok & has_room[:, None],
        np.clip(0.50 * b_ind + 0.30 * b_cpt + 0.20 * b_mkt, 0.0, 1.0),
        np.nan,
    )

    # 10) w4_s10_vol_of_vol_dispersion_x_tail_beta（期指 lag-1 满足 +5s 缓冲，午休 120..135 禁区全 NaN）
    fut_vov_lag1 = _compute_futures_vov_5m_15m_lag1(fut_ret_1m_bp)
    matched_fvov = np.where(
        p_pool[:, None] == 0,
        fut_vov_lag1[0][None, :],
        np.where(p_pool[:, None] == 1, fut_vov_lag1[1][None, :], fut_vov_lag1[2][None, :]),
    )
    stk_vov = np.full((n_sub, 240), np.nan, dtype=np.float64)
    for base_off in (0, 120):
        seg = r1[:, base_off : base_off + 120]
        ok = np.isfinite(seg)
        sq = np.where(ok, seg * seg, 0.0)
        cs_sq = np.cumsum(np.hstack([np.zeros((n_sub, 1)), sq]), axis=1)
        cs_cnt = np.cumsum(np.hstack([np.zeros((n_sub, 1)), ok.astype(np.float64)]), axis=1)
        rv5 = np.full((n_sub, 120), np.nan, dtype=np.float64)
        cnt5 = cs_cnt[:, 5:121] - cs_cnt[:, 0:116]
        rv5[:, 4:120] = np.where(
            cnt5 >= 2.0,
            np.sqrt(np.maximum(0.0, (cs_sq[:, 5:121] - cs_sq[:, 0:116]) / np.maximum(cnt5, 1.0))),
            np.nan,
        )
        for j in range(15, 120):
            win = rv5[:, j - 14 : j + 1]
            w_ok = np.isfinite(win)
            w_cnt = np.sum(w_ok, axis=1)
            w_m = np.sum(np.where(w_ok, win, 0.0), axis=1) / np.maximum(w_cnt, 1)
            w_var = np.sum(np.where(w_ok, (win - w_m[:, None]) ** 2, 0.0), axis=1) / np.maximum(w_cnt, 1)
            stk_vov[:, base_off + j] = np.where(w_cnt >= 5, np.sqrt(np.maximum(w_var, 0.0)), np.nan)

    s10 = np.where(
        c_ok & np.isfinite(stk_vov) & np.isfinite(matched_fvov),
        np.clip(np.log((stk_vov + 1.0) / (matched_fvov + 1.0)) * (1.0 + t_beta[:, None]), -10.0, 10.0),
        np.nan,
    )
    for bm in _BLOCKED_16M:
        s10[:, bm] = np.nan

    feature_mats: dict[str, np.ndarray] = {
        "w4_s1_price_vol_elasticity_5m": s1.astype(np.float32),
        "w4_s2_signed_tick_vol_x_dist_limit_up": s2.astype(np.float32),
        "w4_s3_turnover_20d_qtl_near_limit_up": s3.astype(np.float32),
        "w4_s4_vol_weighted_upper_wick_close_loc": s4.astype(np.float32),
        "w4_s5_intraday_high_retest_fail_count": s5.astype(np.float32),
        "w4_s7_concept_and_market_limit_up_breadth_loo": s7.astype(np.float32),
        "w4_s10_vol_of_vol_dispersion_x_tail_beta": s10.astype(np.float32),
    }

    # 硬断言午休隔离（在完整 240 分钟流上校验）
    lunch_checks = {
        "w4_s1_price_vol_elasticity_5m": (120, 125),
        "w4_s2_signed_tick_vol_x_dist_limit_up": (120, 125),
        "w4_s3_turnover_20d_qtl_near_limit_up": (120, 125),
        "w4_s4_vol_weighted_upper_wick_close_loc": (120, 125),
        "w4_s5_intraday_high_retest_fail_count": (120, 125),
        "w4_s10_vol_of_vol_dispersion_x_tail_beta": (120, 136),
    }
    lunch_nn = 0
    for cname, (lo_m, hi_m) in lunch_checks.items():
        lunch_nn += int(np.sum(np.isfinite(feature_mats[cname][:, lo_m:hi_m])))
    if lunch_nn != 0:
        raise RuntimeError(f"{day_str}: 波次 4 午休隔离硬断言失败 non_null={lunch_nn}")

    if output_minute_indices is None:
        out_idx = np.arange(240, dtype=np.int32)
    else:
        out_idx = np.asarray(output_minute_indices, dtype=np.int32)
        if out_idx.ndim != 1 or len(out_idx) == 0 or int(out_idx.min()) < 0 or int(out_idx.max()) > 239:
            raise ValueError(f"非法 output_minute_indices: {output_minute_indices}")
        if len(out_idx) > 1 and not bool(np.all(out_idx[1:] > out_idx[:-1])):
            raise ValueError("output_minute_indices 必须严格升序且无重复，以保证 (code, minute_idx) 排序")
    n_out_m = len(out_idx)
    n_rows = n_sub * n_out_m

    arrays: list[pa.Array] = [
        pa.array([day_str] * n_rows, type=pa.string()),
        pa.array(np.repeat(codes_arr, n_out_m), type=pa.string()),
        pa.array(np.tile(out_idx.astype(np.uint8), n_sub), type=pa.uint8()),
        pa.array(np.tile(CLOCK_NS[out_idx], n_sub), type=pa.int64()),
        pa.array(np.tile(CLOCK_NS[out_idx] + FUTURES_1M_DELIVERY_LAG_NS, n_sub), type=pa.int64()),
    ]
    col_stats: dict[str, dict[str, Any]] = {}
    for col_name in W4_MINUTE_ALL_FEATURE_COLUMNS:
        mat_sel = feature_mats[col_name][:, out_idx]
        flat = mat_sel.reshape(-1)
        arrays.append(pa.array(flat, type=pa.float32()))
        fin = np.isfinite(flat)
        cnt = int(np.sum(fin))
        col_stats[col_name] = {
            "non_null": cnt,
            "total": int(n_rows),
            "coverage_rate": round(float(cnt) / float(max(1, n_rows)), 6),
        }

    table = pa.Table.from_arrays(arrays, schema=W4_MINUTE_FEATURES_ARROW_SCHEMA)
    diag = {
        "date": day_str,
        "stocks": int(n_sub),
        "cutoffs": int(n_out_m),
        "rows": int(n_rows),
        "lunch_non_null_count": int(lunch_nn),
        "col_stats": col_stats,
    }
    return table, diag


def write_parquet_bss_zstd(
    table: pa.Table,
    out_path: Path,
    *,
    compression_level: int = 9,
    float_cols: Sequence[str] = W4_MINUTE_ALL_FEATURE_COLUMNS,
    dict_cols: Sequence[str] = W4_MINUTE_TIME_COLUMNS,
) -> tuple[int, str]:
    """无损 float32 `byte_stream_split` + 字典编码 + Zstd-9 原子落盘，显著压缩 S3 体积。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".parquet.tmp")
    pq.write_table(
        table,
        tmp,
        compression="zstd",
        compression_level=int(compression_level),
        use_byte_stream_split=[c for c in float_cols if c in table.schema.names],
        use_dictionary=[c for c in dict_cols if c in table.schema.names],
        write_statistics=True,
        row_group_size=max(1, len(table)),
    )
    os.replace(tmp, out_path)
    return int(out_path.stat().st_size), file_sha256(out_path)


def build_w4_daily_priors_table(
    *,
    days: Sequence[str],
    all_codes: Sequence[str],
    day_active_code_indices: Sequence[np.ndarray],
    feature_matrices: Mapping[str, np.ndarray],
) -> tuple[pa.Table, dict[str, Any]]:
    """构造单文件 `daily_priors_w4_{xshe,xshg}.parquet`（`w4_s6`, `w4_s8`, `w4_s9`）。"""
    missing = [c for c in W4_DAILY_FEATURE_COLUMNS if c not in feature_matrices]
    if missing:
        raise KeyError(f"w4 daily_priors 缺少必要列: {missing}")

    codes_arr = np.asarray([str(c).zfill(6) for c in all_codes], dtype=object)
    date_parts: list[np.ndarray] = []
    code_parts: list[np.ndarray] = []
    feat_parts: dict[str, list[np.ndarray]] = {c: [] for c in W4_DAILY_FEATURE_COLUMNS}
    for d_i, d_str in enumerate(days):
        dev(d_str)
        c_idx = np.asarray(day_active_code_indices[d_i], dtype=np.intp)
        if len(c_idx) == 0:
            continue
        sub_codes = codes_arr[c_idx]
        ord_c = np.argsort(sub_codes, kind="mergesort")
        c_idx = c_idx[ord_c]
        date_parts.append(np.full(len(c_idx), d_str, dtype=object))
        code_parts.append(codes_arr[c_idx])
        for col in W4_DAILY_FEATURE_COLUMNS:
            feat_parts[col].append(np.asarray(feature_matrices[col][d_i, c_idx], dtype=np.float32))
    if not date_parts:
        raise ValueError("w4 daily_priors 为空")

    d_flat = np.concatenate(date_parts)
    c_flat = np.concatenate(code_parts)
    n_rows = len(d_flat)
    arrays: list[pa.Array] = [
        pa.array(d_flat, type=pa.string()),
        pa.array(c_flat, type=pa.string()),
    ]
    cov: dict[str, dict[str, Any]] = {}
    for col in W4_DAILY_FEATURE_COLUMNS:
        vec = np.concatenate(feat_parts[col]).astype(np.float32, copy=False)
        arrays.append(pa.array(vec, type=pa.float32()))
        fin = np.isfinite(vec)
        cnt = int(np.sum(fin))
        entry: dict[str, Any] = {
            "non_null_rows": cnt,
            "total_rows": int(n_rows),
            "coverage_rate": round(float(cnt) / float(n_rows), 6),
            "unlock_clock_ns": int(W4_DAILY_COLUMN_UNLOCK_NS_MAP[col]),
        }
        if cnt > 0:
            vs = vec[fin].astype(np.float64)
            entry.update(
                mean=round(float(np.mean(vs)), 6),
                std=round(float(np.std(vs)), 6),
                min=round(float(np.min(vs)), 6),
                max=round(float(np.max(vs)), 6),
            )
        cov[col] = entry
    return pa.Table.from_arrays(arrays, schema=W4_DAILY_PRIORS_ARROW_SCHEMA), {
        "rows": int(n_rows),
        "column_coverage": cov,
    }


def _evaluate_binary_hazard_sections(
    score: np.ndarray,
    event_bool: np.ndarray,
    sections: Sequence[tuple[int, np.ndarray]],
    act_mask: np.ndarray | None = None,
) -> dict[str, Any]:
    """按截面计算二元锁死风险（`D_-` 或 `D_+`）定向 AUC、无符号 AUC 与最优十分位 Lift。"""
    auc_dir_sum = 0.0
    auc_cnt = 0
    lift_hi_sum = 0.0
    lift_lo_sum = 0.0
    lift_cnt = 0

    for _, idx in sections:
        m = len(idx)
        if m < 10:
            continue
        f_s = score[idx]
        ev_s = event_bool[idx]
        ok = np.isfinite(f_s)
        if act_mask is not None:
            ok = ok & act_mask[idx]
        n_v = int(ok.sum())
        if n_v < 10:
            continue
        f_v = f_s[ok]
        ev_v = ev_s[ok].astype(bool)
        br = float(np.mean(ev_v))
        if not (0.0 < br < 1.0) or float(np.std(f_v)) <= 1e-12:
            continue
        auc_v = _binary_auc_1d(f_v, ev_v)
        if math.isfinite(auc_v):
            auc_dir_sum += auc_v
            auc_cnt += 1
        k_t = max(1, n_v // 10)
        ord_f = np.argsort(f_v)
        lift_hi_sum += float(np.mean(ev_v[ord_f[-k_t:]])) / br
        lift_lo_sum += float(np.mean(ev_v[ord_f[:k_t]])) / br
        lift_cnt += 1

    if auc_cnt == 0:
        return {
            "n_sections": 0,
            "auc_signed": None,
            "auc_unsigned": None,
            "direction": 0,
            "top_decile_lift": None,
        }
    mean_signed = auc_dir_sum / float(auc_cnt)
    direction = 1 if mean_signed >= 0.5 else -1
    auc_u = mean_signed if direction > 0 else (1.0 - mean_signed)
    lift_best = (lift_hi_sum / float(lift_cnt)) if (lift_cnt > 0 and direction > 0) else (
        (lift_lo_sum / float(lift_cnt)) if lift_cnt > 0 else None
    )
    return {
        "n_sections": int(auc_cnt),
        "auc_signed": round(float(mean_signed), 6),
        "auc_unsigned": round(float(auc_u), 6),
        "direction": int(direction),
        "top_decile_lift": round(float(lift_best), 4) if lift_best is not None else None,
    }


def _evaluate_directional_alpha_by_horizon(
    cand_arr: np.ndarray,
    act_mask: np.ndarray | None,
    sections: Sequence[tuple[int, np.ndarray]],
    n_days: int,
    h_keys: Sequence[str],
    y_by_h: Mapping[str, np.ndarray],
    base_mat: np.ndarray | None,
    half_sp: np.ndarray,
    *,
    side: str,
    d_minus_15m: np.ndarray | None = None,
    hac_lag: int = HAC_DEFAULT_LAG,
    sec_q_cache: dict[tuple[int, bytes], np.ndarray | None] | None = None,
    sec_yr_cache: dict[tuple[int, bytes], list[np.ndarray | None]] | None = None,
    max_cache_entries: int = 4096,
) -> dict[str, Any]:
    """独立计算单侧（`buy_first` 或 `sell_first`）多期限 Rank IC、HAC t/p、Top10% 毛收益与 BESM。"""
    n_h = len(h_keys)
    day_raw = np.zeros((n_h, n_days), dtype=np.float64)
    day_orth = np.zeros((n_h, n_days), dtype=np.float64)
    day_top_bp = np.zeros((n_h, n_days), dtype=np.float64)
    day_top_sp = np.zeros((n_h, n_days), dtype=np.float64)
    day_cnt = np.zeros((n_h, n_days), dtype=np.int64)
    day_top_dm = np.zeros(n_days, dtype=np.float64)
    day_dm_cnt = np.zeros(n_days, dtype=np.int64)

    for sec_i, (d_idx, idx) in enumerate(sections):
        if len(idx) < 10:
            continue
        f_s = cand_arr[idx]
        ok = np.isfinite(f_s)
        if act_mask is not None:
            ok = ok & act_mask[idx]
        n_v = int(ok.sum())
        if n_v < 10:
            continue
        all_v = n_v == len(idx)
        f_v = f_s if all_v else f_s[ok]
        if float(np.std(f_v)) <= 1e-12:
            continue
        sig = b"ALL" if all_v else np.packbits(ok).tobytes()
        cache_key = (sec_i, sig)
        if base_mat is not None:
            if sec_q_cache is not None and cache_key in sec_q_cache:
                q_b = sec_q_cache[cache_key]
            else:
                b_sub = base_mat[idx] if all_v else base_mat[idx][ok]
                q_b = _build_orthogonal_basis(b_sub, n_v)
                if sec_q_cache is not None and len(sec_q_cache) < max_cache_entries:
                    sec_q_cache[cache_key] = q_b
            f_o = _orthogonalize_section(f_v, None, basis_q=q_b)
        else:
            f_o = f_v - float(np.mean(f_v))
        rf_raw = rankdata(f_v, method="average")
        rf_ort = rankdata(f_o, method="average")
        sr, so = float(np.std(rf_raw)), float(np.std(rf_ort))
        if sr <= 1e-12 or so <= 1e-12:
            continue
        zr = (rf_raw - float(np.mean(rf_raw))) / sr
        zo = (rf_ort - float(np.mean(rf_ort))) / so

        hs_v = half_sp[idx] if all_v else half_sp[idx][ok]
        k_t = max(1, n_v // 10)
        ord_o = np.argsort(f_o)
        hi_sel = ord_o[-k_t:]
        lo_sel = ord_o[:k_t]
        sp_m = float(0.5 * (np.mean(hs_v[hi_sel]) + np.mean(hs_v[lo_sel])))

        yr_list = sec_yr_cache.get(cache_key) if sec_yr_cache is not None else None
        if yr_list is None:
            yr_list = []
            for h in h_keys:
                yv_c = y_by_h[h][idx] if all_v else y_by_h[h][idx][ok]
                ry = rankdata(yv_c, method="average")
                sy = float(np.std(ry))
                yr_list.append((ry - float(np.mean(ry))) / sy if sy > 1e-12 else None)
            if sec_yr_cache is not None and len(sec_yr_cache) < max_cache_entries:
                sec_yr_cache[cache_key] = yr_list

        for hi, h in enumerate(h_keys):
            zy = yr_list[hi]
            if zy is None:
                continue
            yv = y_by_h[h][idx] if all_v else y_by_h[h][idx][ok]
            ric = float(np.dot(zr, zy) / n_v)
            oic = float(np.dot(zo, zy) / n_v)
            day_raw[hi, d_idx] += ric
            day_orth[hi, d_idx] += oic
            # y_by_h 已是对应 side 方向的收益（sell_first 目标中正值代表卖出盈利）
            day_top_bp[hi, d_idx] += float(np.mean(yv[hi_sel]))
            day_top_sp[hi, d_idx] += sp_m
            day_cnt[hi, d_idx] += 1
            if side == "sell" and h == "15m" and d_minus_15m is not None:
                dm_v = d_minus_15m[idx] if all_v else d_minus_15m[idx][ok]
                day_top_dm[d_idx] += float(np.mean(dm_v[hi_sel]))
                day_dm_cnt[d_idx] += 1

    by_h: dict[str, dict[str, Any]] = {}
    best_p = 1.0
    best_h = str(h_keys[0])
    best_t = 0.0
    best_ic = 0.0
    for hi, h in enumerate(h_keys):
        cnt_h = day_cnt[hi]
        act_d = cnt_h > 0
        if not np.any(act_d):
            by_h[str(h)] = {
                "n_days": 0, "raw_rank_ic_mean": 0.0, "orth_rank_ic_mean": 0.0,
                "orth_rank_ic_t": 0.0, "orth_rank_ic_p": 1.0,
                "top10pct_gross_bp": 0.0, "arrival_half_spread_bp": 0.0, "besm": None,
            }
            continue
        rm, _, _ = _daily_hac_stats_ex_ante(day_raw[hi][act_d] / cnt_h[act_d], lag=hac_lag)
        om, ot, op = _daily_hac_stats_ex_ante(day_orth[hi][act_d] / cnt_h[act_d], lag=hac_lag)
        g_bp = float(np.mean(day_top_bp[hi][act_d] / cnt_h[act_d]))
        # 按样本均值方向调整 top10% 毛收益符号展示
        dir_bp = g_bp if om >= 0.0 else -g_bp
        sp_avg = float(np.mean(day_top_sp[hi][act_d] / cnt_h[act_d]))
        by_h[str(h)] = {
            "n_days": int(np.sum(act_d)),
            "raw_rank_ic_mean": round(float(rm), 6),
            "orth_rank_ic_mean": round(float(om), 6),
            "orth_rank_ic_t": round(float(ot), 4),
            "orth_rank_ic_p": float(op),
            "top10pct_gross_bp": round(float(dir_bp), 4),
            "arrival_half_spread_bp": round(float(sp_avg), 4),
            "besm": round(float(dir_bp / sp_avg), 4) if sp_avg > 1e-9 else None,
        }
        if (op < best_p) or (op == best_p and abs(ot) > abs(best_t)):
            best_p = float(op)
            best_h = str(h)
            best_t = float(ot)
            best_ic = float(om)

    out: dict[str, Any] = {
        "peak_horizon": best_h,
        "peak_orth_rank_ic_mean": round(best_ic, 6),
        "peak_orth_rank_ic_t": round(best_t, 4),
        "peak_p_value": best_p,
        "by_horizon": by_h,
    }
    if side == "sell" and d_minus_15m is not None:
        act_dm = day_dm_cnt > 0
        out["top10pct_sell_d_minus_hit_rate"] = (
            round(float(np.mean(day_top_dm[act_dm] / day_dm_cnt[act_dm])), 6) if np.any(act_dm) else None
        )
    return out


def _eval_pair_residual(
    cand_arr: np.ndarray,
    near_arr: np.ndarray,
    c_act: np.ndarray | None,
    n_act: np.ndarray | None,
    sections: Sequence[tuple[int, np.ndarray]],
    n_days: int,
    y_15m: np.ndarray,
    base_mat: np.ndarray | None,
    hac_lag: int = HAC_DEFAULT_LAG,
    *,
    sec_q_cache: dict[tuple[int, bytes], np.ndarray | None] | None = None,
    sec_yr_cache: dict[tuple[int, bytes], np.ndarray | None] | None = None,
    sec_rx_cache: dict[int, tuple[float, np.ndarray | None, bytes, int]] | None = None,
    max_cache_entries: int = 4096,
) -> dict[str, Any]:
    day_ic = np.zeros(n_days, dtype=np.float64)
    day_cnt = np.zeros(n_days, dtype=np.int64)
    betas: list[float] = []
    for sec_i, (d_idx, idx) in enumerate(sections):
        if len(idx) < 10:
            continue
        if sec_rx_cache is not None and sec_i in sec_rx_cache:
            beta, rx_z, sig, nv = sec_rx_cache[sec_i]
            betas.append(beta)
            if rx_z is None:
                continue
            all_v = sig == b"ALL"
            ok: np.ndarray | None = None if all_v else np.unpackbits(np.frombuffer(sig, dtype=np.uint8), count=len(idx)).astype(bool)
        else:
            cs = cand_arr[idx]
            ns = near_arr[idx]
            ok = np.isfinite(cs) & np.isfinite(ns)
            if c_act is not None:
                ok = ok & c_act[idx]
            if n_act is not None:
                ok = ok & n_act[idx]
            nv = int(ok.sum())
            if nv < 10:
                continue
            all_v = nv == len(idx)
            fc = cs if all_v else cs[ok]
            fn = ns if all_v else ns[ok]
            xc = fc - float(np.mean(fc))
            xn = fn - float(np.mean(fn))
            den = float(np.dot(xn, xn))
            if den <= 1e-12:
                continue
            beta = float(np.dot(xc, xn) / den)
            xr = xc - beta * xn
            if float(np.std(xr)) <= 1e-12:
                continue
            betas.append(beta)
            sig = b"ALL" if all_v else np.packbits(ok).tobytes()
            cache_key = (sec_i, sig)
            if base_mat is not None:
                if sec_q_cache is not None and cache_key in sec_q_cache:
                    q_b = sec_q_cache[cache_key]
                else:
                    b_sub = base_mat[idx] if all_v else base_mat[idx][ok]
                    q_b = _build_orthogonal_basis(b_sub, nv)
                    if sec_q_cache is not None and len(sec_q_cache) < max_cache_entries:
                        sec_q_cache[cache_key] = q_b
                xo = _orthogonalize_section(xr, None, basis_q=q_b)
            else:
                xo = xr - float(np.mean(xr))
            rx = rankdata(xo, method="average")
            sx = float(np.std(rx))
            rx_z = (rx - float(np.mean(rx))) / sx if sx > 1e-12 else None
            if sec_rx_cache is not None and len(sec_rx_cache) < max_cache_entries:
                sec_rx_cache[sec_i] = (beta, rx_z, sig, nv)
            if rx_z is None:
                continue

        y_key = (sec_i, sig)
        if sec_yr_cache is not None and y_key in sec_yr_cache:
            ry_z = sec_yr_cache[y_key]
        else:
            yv = y_15m[idx] if ok is None else y_15m[idx][ok]
            ry = rankdata(yv, method="average")
            sy = float(np.std(ry))
            ry_z = (ry - float(np.mean(ry))) / sy if sy > 1e-12 else None
            if sec_yr_cache is not None and len(sec_yr_cache) < max_cache_entries:
                sec_yr_cache[y_key] = ry_z
        if ry_z is None:
            continue
        ric = float(np.dot(rx_z, ry_z) / nv)
        if math.isfinite(ric):
            day_ic[d_idx] += ric
            day_cnt[d_idx] += 1
    act = day_cnt > 0
    if not np.any(act):
        return {"beta_ols_mean": 0.0, "resid_t": 0.0, "resid_p": 1.0}
    _, t_v, p_v = _daily_hac_stats_ex_ante(day_ic[act] / day_cnt[act], lag=hac_lag)
    return {
        "beta_ols_mean": round(float(np.mean(betas)) if betas else 0.0, 4),
        "resid_t": round(float(t_v), 4),
        "resid_p": float(p_v),
    }


def screen_wave4_warmup_asymmetric_stratified(
    *,
    market: str,
    dates: Sequence[str] | np.ndarray,
    slot_keys: Sequence[str] | np.ndarray,
    decision_at_ns: int | Sequence[int] | np.ndarray,
    board_strata_labels: Sequence[str] | np.ndarray,
    candidate_factors: Mapping[str, Sequence[float] | np.ndarray],
    buy_residual_bp_by_horizon: Mapping[str, Sequence[float] | np.ndarray],
    sell_residual_bp_by_horizon: Mapping[str, Sequence[float] | np.ndarray],
    d_minus_limit_up_15m: Sequence[bool] | np.ndarray,
    d_plus_limit_down_15m: Sequence[bool] | np.ndarray,
    d_minus_limit_up_eod: Sequence[bool] | np.ndarray | None = None,
    d_plus_limit_down_eod: Sequence[bool] | np.ndarray | None = None,
    arrival_half_spread_bp: Sequence[float] | np.ndarray,
    base_factors: np.ndarray | None = None,
    active_row_masks: Mapping[str, Sequence[bool] | np.ndarray] | None = None,
    wave3_reference_factors: Mapping[str, Sequence[float] | np.ndarray] | None = None,
    clone_corr_threshold: float = DEFAULT_CLONE_DROP_ABS_CORR,
    orth_check_corr_low: float = DEFAULT_ORTH_CHECK_MIN_ABS_CORR,
    require_exact_117_days: bool = False,
    hac_lag: int = HAC_DEFAULT_LAG,
) -> dict[str, Any]:
    """落实 W4-P12：双侧独立 + D_-/D_+ 风险 + 板块分层 + 仅去 >=0.95 克隆（零硬淘汰非克隆候选）。"""
    if market not in SUPPORTED_MARKETS:
        raise ValueError(f"不支持的市场: {market!r}")
    if not candidate_factors:
        raise ValueError("candidate_factors 不能为空")

    d_arr = np.asarray([str(d)[:10] for d in np.asarray(dates).ravel().tolist()], dtype=object)
    n = len(d_arr)
    fw = assert_phase1_warmup_label_firewall(d_arr, require_exact_117_days=require_exact_117_days)
    s_arr = np.asarray(slot_keys, dtype=object)
    b_arr = np.asarray(board_strata_labels, dtype=object)
    hs_arr = np.asarray(arrival_half_spread_bp, dtype=np.float64)
    dm_15 = np.asarray(d_minus_limit_up_15m, dtype=bool)
    dp_15 = np.asarray(d_plus_limit_down_15m, dtype=bool)
    dm_eod = None if d_minus_limit_up_eod is None else np.asarray(d_minus_limit_up_eod, dtype=bool)
    dp_eod = None if d_plus_limit_down_eod is None else np.asarray(d_plus_limit_down_eod, dtype=bool)

    if any(a.shape != (n,) for a in (s_arr, b_arr, hs_arr, dm_15, dp_15)):
        raise ValueError("输入数组长度不一致")
    _ = _as_int64_timestamps(decision_at_ns, "decision_at_ns")

    h_keys = [str(h) for h in buy_residual_bp_by_horizon.keys()]
    buy_y = {h: np.asarray(buy_residual_bp_by_horizon[h], dtype=np.float64) for h in h_keys}
    sell_y = {h: np.asarray(sell_residual_bp_by_horizon[h], dtype=np.float64) for h in h_keys}
    for h in h_keys:
        if buy_y[h].shape != (n,) or sell_y[h].shape != (n,) or not np.isfinite(buy_y[h]).all() or not np.isfinite(sell_y[h]).all():
            raise ValueError(f"期限 {h!r} 买/卖先标签非法")

    base_mat = None if base_factors is None else np.asarray(base_factors, dtype=np.float64)
    if base_mat is not None and base_mat.ndim == 1:
        base_mat = base_mat[:, None]

    checked_days = sorted(set(d_arr.tolist()))
    day_to_i = {d: i for i, d in enumerate(checked_days)}
    n_days = len(checked_days)
    d_code = np.array([day_to_i[d] for d in d_arr.tolist()], dtype=np.int32)
    uniq_slots, s_inv = np.unique(s_arr, return_inverse=True)
    n_slots = max(1, len(uniq_slots))
    sec_key = d_code.astype(np.int64) * n_slots + s_inv.astype(np.int64)
    order = np.argsort(sec_key, kind="stable")
    sk_s = sec_key[order]
    ch = np.flatnonzero(sk_s[1:] != sk_s[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
    sections = [
        (int(sk_s[st] // n_slots), order[st:sp])
        for st, sp in zip(np.r_[0, ch].tolist(), np.r_[ch, n].tolist())
    ]

    cand_names = sorted(str(k) for k in candidate_factors.keys())
    cand_arrays = {nm: np.asarray(candidate_factors[nm], dtype=np.float64) for nm in cand_names}
    act_masks = (
        {nm: np.asarray(active_row_masks[nm], dtype=bool) for nm in cand_names if nm in active_row_masks}
        if active_row_masks is not None
        else {}
    )

    factors_out: dict[str, dict[str, Any]] = {}
    p_buy_list: list[float] = []
    p_sell_list: list[float] = []
    sec_q_cache: dict[tuple[int, bytes], np.ndarray | None] = {}
    sec_yr_buy_cache: dict[tuple[int, bytes], list[np.ndarray | None]] = {}
    sec_yr_sell_cache: dict[tuple[int, bytes], list[np.ndarray | None]] = {}

    for nm in cand_names:
        arr = cand_arrays[nm]
        am = act_masks.get(nm)
        denom = int(np.sum(am)) if am is not None else n
        cov = (float(np.sum(np.isfinite(arr) & (am if am is not None else True))) / float(max(1, denom)))
        buy_res = _evaluate_directional_alpha_by_horizon(
            arr, am, sections, n_days, h_keys, buy_y, base_mat, hs_arr, side="buy", hac_lag=hac_lag,
            sec_q_cache=sec_q_cache, sec_yr_cache=sec_yr_buy_cache,
        )
        sell_res = _evaluate_directional_alpha_by_horizon(
            arr, am, sections, n_days, h_keys, sell_y, base_mat, hs_arr, side="sell", d_minus_15m=dm_15, hac_lag=hac_lag,
            sec_q_cache=sec_q_cache, sec_yr_cache=sec_yr_sell_cache,
        )
        dm_res = _evaluate_binary_hazard_sections(arr, dm_15, sections, am)
        dp_res = _evaluate_binary_hazard_sections(arr, dp_15, sections, am)
        dm_eod_res = _evaluate_binary_hazard_sections(arr, dm_eod, sections, am) if dm_eod is not None else None
        dp_eod_res = _evaluate_binary_hazard_sections(arr, dp_eod, sections, am) if dp_eod is not None else None

        p_buy_list.append(float(buy_res["peak_p_value"]))
        p_sell_list.append(float(sell_res["peak_p_value"]))
        factors_out[nm] = {
            "factor_name": nm,
            "coverage_rate": round(cov, 6),
            "unlock_clock_ns": W4_FEATURE_METADATA.get(nm, {}).get("unlock_clock_ns", "unknown"),
            "buy_first": buy_res,
            "sell_first": sell_res,
            "d_minus_limit_up_hazard_15m": dm_res,
            "d_plus_limit_down_hazard_15m": dp_res,
            "d_minus_limit_up_hazard_eod": dm_eod_res,
            "d_plus_limit_down_hazard_eod": dp_eod_res,
        }

    q_buy = benjamini_hochberg_fdr(p_buy_list)
    q_sell = benjamini_hochberg_fdr(p_sell_list)
    for nm, qb, qs in zip(cand_names, q_buy.tolist(), q_sell.tolist()):
        factors_out[nm]["buy_first"]["fdr_q_value_peak"] = round(float(qb), 8)
        factors_out[nm]["sell_first"]["fdr_q_value_peak"] = round(float(qs), 8)

    # 板块分层评测：{5pct_st, 10pct_main, 20pct_chinext/star}
    board_strata_out: dict[str, Any] = {}
    strata_list = W4_BOARD_STRATA[market]
    for st_name in strata_list:
        st_mask = b_arr == st_name
        st_idx = np.flatnonzero(st_mask)
        if len(st_idx) == 0:
            board_strata_out[st_name] = {"n_rows": 0, "n_days": 0, "factors": {}}
            continue
        st_d = d_code[st_idx]
        st_sk = sec_key[st_idx]
        st_ord = np.argsort(st_sk, kind="stable")
        st_sk_s = st_sk[st_ord]
        st_ch = np.flatnonzero(st_sk_s[1:] != st_sk_s[:-1]) + 1 if len(st_ord) > 1 else np.empty(0, dtype=np.intp)
        st_sections = [
            (int(st_d[st_ord[s0]]), st_idx[st_ord[s0:s1]])
            for s0, s1 in zip(np.r_[0, st_ch].tolist(), np.r_[st_ch, len(st_ord)].tolist())
        ]
        st_factors: dict[str, Any] = {}
        h_eval_st = ("15m", "session_end") if ("15m" in buy_y and "session_end" in buy_y) else (h_keys[0],)
        st_q_cache: dict[tuple[int, bytes], np.ndarray | None] = {}
        st_yr_buy_cache: dict[tuple[int, bytes], list[np.ndarray | None]] = {}
        st_yr_sell_cache: dict[tuple[int, bytes], list[np.ndarray | None]] = {}
        for nm in cand_names:
            arr = cand_arrays[nm]
            am = act_masks.get(nm)
            st_buy = _evaluate_directional_alpha_by_horizon(
                arr, am, st_sections, n_days, h_eval_st, buy_y, base_mat, hs_arr, side="buy", hac_lag=hac_lag,
                sec_q_cache=st_q_cache, sec_yr_cache=st_yr_buy_cache,
            )
            st_sell = _evaluate_directional_alpha_by_horizon(
                arr, am, st_sections, n_days, h_eval_st, sell_y, base_mat, hs_arr, side="sell", d_minus_15m=dm_15, hac_lag=hac_lag,
                sec_q_cache=st_q_cache, sec_yr_cache=st_yr_sell_cache,
            )
            st_dm = _evaluate_binary_hazard_sections(arr, dm_15, st_sections, am)
            st_dp = _evaluate_binary_hazard_sections(arr, dp_15, st_sections, am)
            st_factors[nm] = {
                "buy_first_peak_h": st_buy["peak_horizon"],
                "buy_first_orth_ic": st_buy["peak_orth_rank_ic_mean"],
                "buy_first_orth_t": st_buy["peak_orth_rank_ic_t"],
                "sell_first_peak_h": st_sell["peak_horizon"],
                "sell_first_orth_ic": st_sell["peak_orth_rank_ic_mean"],
                "sell_first_orth_t": st_sell["peak_orth_rank_ic_t"],
                "sell_top10pct_d_minus_hit_rate": st_sell.get("top10pct_sell_d_minus_hit_rate"),
                "d_minus_auc_unsigned": st_dm["auc_unsigned"],
                "d_minus_top_decile_lift": st_dm["top_decile_lift"],
                "d_plus_auc_unsigned": st_dp["auc_unsigned"],
                "d_plus_top_decile_lift": st_dp["top_decile_lift"],
            }
        board_strata_out[st_name] = {
            "n_rows": int(len(st_idx)),
            "n_days": int(len(set(d_arr[st_idx].tolist()))),
            "d_minus_15m_event_rate": round(float(np.mean(dm_15[st_idx])), 6),
            "d_plus_15m_event_rate": round(float(np.mean(dp_15[st_idx])), 6),
            "factors": st_factors,
        }

    # 仅按 |corr| >= 0.95 去真克隆；严禁硬淘汰任何非克隆候选！
    corr_names, corr_mat = compute_pairwise_factor_corr_matrix(
        d_arr, s_arr, cand_arrays, active_row_masks=act_masks if act_masks else None
    )
    name_to_ci = {nm: i for i, nm in enumerate(corr_names)}

    def _strength_score(nm: str) -> tuple[float, float, str]:
        f = factors_out[nm]
        best_t = max(abs(float(f["buy_first"]["peak_orth_rank_ic_t"])), abs(float(f["sell_first"]["peak_orth_rank_ic_t"])))
        dm_a = float(f["d_minus_limit_up_hazard_15m"]["auc_unsigned"] or 0.5)
        dp_a = float(f["d_plus_limit_down_hazard_15m"]["auc_unsigned"] or 0.5)
        haz_sc = 10.0 * max(dm_a - 0.5, dp_a - 0.5, 0.0)
        return (-(best_t + haz_sc), -float(f["coverage_rate"]), nm)

    ordered_names = sorted(cand_names, key=_strength_score)
    retained: list[str] = []
    rejected_clones: list[dict[str, Any]] = []
    band_pairs_raw: list[dict[str, Any]] = []
    y15_key = "15m" if "15m" in buy_y else h_keys[0]
    y15_hi = h_keys.index(y15_key)
    y15_buy = buy_y[y15_key]
    y15_sell = sell_y[y15_key]
    pair_yr_buy_cache: dict[tuple[int, bytes], np.ndarray | None] = {
        k: v[y15_hi] for k, v in sec_yr_buy_cache.items()
    }
    pair_yr_sell_cache: dict[tuple[int, bytes], np.ndarray | None] = {
        k: v[y15_hi] for k, v in sec_yr_sell_cache.items()
    }

    for nm in ordered_names:
        ci = name_to_ci[nm]
        if not retained:
            retained.append(nm)
            continue
        near_nm = retained[0]
        near_c = float(corr_mat[ci, name_to_ci[near_nm]])
        for r_nm in retained[1:]:
            cv = float(corr_mat[ci, name_to_ci[r_nm]])
            if abs(cv) > abs(near_c):
                near_nm = r_nm
                near_c = cv
        if abs(near_c) >= float(clone_corr_threshold):
            rejected_clones.append({
                "factor_name": nm,
                "blocked_by": near_nm,
                "pairwise_corr": round(near_c, 6),
                "rejection_reason": "true_clone_ge_0.95",
            })
            continue

        retained.append(nm)
        if abs(near_c) >= float(orth_check_corr_low):
            pair_rx_cache: dict[int, tuple[float, np.ndarray | None, bytes, int]] = {}
            rb = _eval_pair_residual(
                cand_arrays[nm], cand_arrays[near_nm], act_masks.get(nm), act_masks.get(near_nm),
                sections, n_days, y15_buy, base_mat, hac_lag=hac_lag,
                sec_q_cache=sec_q_cache, sec_yr_cache=pair_yr_buy_cache, sec_rx_cache=pair_rx_cache,
            )
            rs = _eval_pair_residual(
                cand_arrays[nm], cand_arrays[near_nm], act_masks.get(nm), act_masks.get(near_nm),
                sections, n_days, y15_sell, base_mat, hac_lag=hac_lag,
                sec_q_cache=sec_q_cache, sec_yr_cache=pair_yr_sell_cache, sec_rx_cache=pair_rx_cache,
            )
            fc = factors_out[nm]
            fn = factors_out[near_nm]
            dm_c = fc["d_minus_limit_up_hazard_15m"]
            dm_n = fn["d_minus_limit_up_hazard_15m"]
            dp_c = fc["d_plus_limit_down_hazard_15m"]
            dp_n = fn["d_plus_limit_down_hazard_15m"]
            d_dm_auc = (float(dm_c["auc_unsigned"]) - float(dm_n["auc_unsigned"])) if (dm_c["auc_unsigned"] is not None and dm_n["auc_unsigned"] is not None) else None
            d_dm_lift = (float(dm_c["top_decile_lift"]) - float(dm_n["top_decile_lift"])) if (dm_c["top_decile_lift"] is not None and dm_n["top_decile_lift"] is not None) else None
            d_dp_auc = (float(dp_c["auc_unsigned"]) - float(dp_n["auc_unsigned"])) if (dp_c["auc_unsigned"] is not None and dp_n["auc_unsigned"] is not None) else None
            d_dp_lift = (float(dp_c["top_decile_lift"]) - float(dp_n["top_decile_lift"])) if (dp_c["top_decile_lift"] is not None and dp_n["top_decile_lift"] is not None) else None
            band_pairs_raw.append({
                "candidate_factor": nm,
                "nearest_retained_factor": near_nm,
                "pairwise_corr": round(near_c, 6),
                "ols_beta_mean_buy": rb["beta_ols_mean"],
                "t_resid_buy": rb["resid_t"],
                "p_resid_buy": rb["resid_p"],
                "t_resid_sell": rs["resid_t"],
                "p_resid_sell": rs["resid_p"],
                "d_auc_d_minus": round(d_dm_auc, 6) if d_dm_auc is not None else None,
                "d_lift_d_minus": round(d_dm_lift, 4) if d_dm_lift is not None else None,
                "d_auc_d_plus": round(d_dp_auc, 6) if d_dp_auc is not None else None,
                "d_lift_d_plus": round(d_dp_lift, 4) if d_dp_lift is not None else None,
                # 4 位小数避免触发 6 位证券代码正则误伤
                "suggested_spread_formula": f"{nm} - ({rb['beta_ols_mean']:.4f}) * {near_nm}",
            })

    if band_pairs_raw:
        qb_r = benjamini_hochberg_fdr([r["p_resid_buy"] for r in band_pairs_raw])
        qs_r = benjamini_hochberg_fdr([r["p_resid_sell"] for r in band_pairs_raw])
        for rec, qb_v, qs_v in zip(band_pairs_raw, qb_r.tolist(), qs_r.tolist()):
            rec["q_resid_buy"] = round(float(qb_v), 8)
            rec["q_resid_sell"] = round(float(qs_v), 8)

    retained_set = set(retained)
    for nm in cand_names:
        factors_out[nm]["retained_non_clone"] = nm in retained_set
        factors_out[nm]["dropped_as_clone"] = nm not in retained_set

    # 跨波次与 wave3 参考因子的最大绝对相关
    cross_w3_max: dict[str, dict[str, Any]] = {}
    if wave3_reference_factors:
        comb = {**cand_arrays, **{k: np.asarray(v, dtype=np.float64) for k, v in wave3_reference_factors.items()}}
        comb_names, comb_corr = compute_pairwise_factor_corr_matrix(d_arr, s_arr, comb)
        cn_idx = {nm: i for i, nm in enumerate(comb_names)}
        ref_keys = [k for k in wave3_reference_factors if k in cn_idx]
        for nm in cand_names:
            best_ref = ""
            best_cv = 0.0
            for rk in ref_keys:
                cv = float(comb_corr[cn_idx[nm], cn_idx[rk]])
                if abs(cv) > abs(best_cv):
                    best_cv = cv
                    best_ref = rk
            cross_w3_max[nm] = {
                "nearest_wave3_factor": best_ref,
                "pairwise_corr": round(best_cv, 6),
            }

    ret_idx = [name_to_ci[nm] for nm in retained]
    ret_corr_mat: dict[str, dict[str, float]] = {}
    max_obs_corr = 0.0
    for a_i, a_nm in enumerate(retained):
        rmap: dict[str, float] = {}
        for b_i, b_nm in enumerate(retained):
            v = 1.0 if a_i == b_i else float(corr_mat[ret_idx[a_i], ret_idx[b_i]])
            rmap[b_nm] = round(v, 6)
            if a_i != b_i:
                max_obs_corr = max(max_obs_corr, abs(v))
        ret_corr_mat[a_nm] = rmap

    if len(retained) >= 2 and max_obs_corr >= float(clone_corr_threshold):
        raise RuntimeError(f"去克隆后仍存在 >= {clone_corr_threshold} 的相关对: {max_obs_corr}")

    ledger = {
        "schema": W4_WARMUP_LEDGER_SCHEMA,
        "market": market,
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "warmup_firewall": fw,
        "max_label_eval_date": fw["max_label_eval_date"],
        "warmup_days": fw["warmup_days"],
        "oof_label_days_touched": 0,
        "warmup_dates_sha256": fw["warmup_dates_sha256"],
        "horizons": h_keys,
        "clone_only_policy": {
            "clone_drop_abs_corr": float(clone_corr_threshold),
            "orth_check_min_abs_corr": float(orth_check_corr_low),
            "hard_pruning_non_clones": False,
            "rationale": "117d_warmup_includes_2024_01_02_smallcap_liquidity_crisis_keep_all_non_clones_for_wave4_track1_fold_selection",
        },
        "n_candidates": len(cand_names),
        "retained_non_clone_factors": retained,
        "retained_non_clone_count": len(retained),
        "rejected_clones": rejected_clones,
        "correlated_pair_metadata": band_pairs_raw,
        "cross_wave3_max_abs_corr": cross_w3_max,
        "retained_max_abs_pairwise_corr": round(max_obs_corr, 6),
        "retained_pairwise_corr_matrix": ret_corr_mat,
        "board_strata": board_strata_out,
        "factors": factors_out,
    }
    assert_zero_security_codes(ledger)
    return ledger


# =============================================================================
# 共享加载器（预热期严格 <= 2024-06-28；425 日侧车严格 <= 2025-09-30，零 SQL）
# =============================================================================

_G_W4_INTRA: dict[str, Any] = {}
_W4_INTRA_ATEXIT_REGISTERED = False
_W4_EXP_ATEXIT_REGISTERED = False


def _cleanup_w4_worker_state(state: dict[str, Any]) -> None:
    """先清空视图与全局引用并触发回收，再关闭 SharedMemory 句柄。"""
    shms = state.pop("shms", None)
    views = state.pop("views", None)
    if isinstance(views, dict):
        views.clear()
    state.clear()
    del views
    gc.collect()
    if isinstance(shms, dict):
        for s_obj in list(shms.values()):
            try:
                s_obj.close()
            except Exception:
                pass
        shms.clear()


def _cleanup_w4_intraday_worker() -> None:
    _cleanup_w4_worker_state(_G_W4_INTRA)


def _cleanup_w4_export_worker() -> None:
    _cleanup_w4_worker_state(_G_W4_EXP)


def _release_parent_shms(
    core_shms: dict[str, shared_memory.SharedMemory],
    state_dict: dict[str, Any] | None = None,
) -> None:
    """释放父进程及同进程 worker 的全部 ndarray 视图后关闭并 unlink 全部 SharedMemory。"""
    _cleanup_w4_export_worker()
    _cleanup_w4_intraday_worker()
    if state_dict is not None:
        for view_key in ("open_1m", "close_1m", "low_1m", "high_1m", "vol_1m", "amt_1m"):
            state_dict.pop(view_key, None)
    gc.collect()
    for s_obj in list(core_shms.values()):
        try:
            s_obj.close()
        except Exception:
            pass
        try:
            s_obj.unlink()
        except Exception:
            pass
    core_shms.clear()


def _init_w4_intraday_worker(
    n_days: int,
    n_codes: int,
    all_codes: tuple[str, ...],
    market: str,
    shm_names: dict[str, str],
) -> None:
    global _W4_INTRA_ATEXIT_REGISTERED
    _cleanup_w4_intraday_worker()
    configure_w4_runtime_threads(workers=1, threads_per_worker=1, pyarrow_io_threads=1)
    _maybe_constrain_worker_io()
    from prepare_szse344_model_inputs import source

    providers = {name: source(name) for name in ("full", "prior")}
    rq_ids = [f"{c}.{market}" for c in all_codes]
    shms: dict[str, shared_memory.SharedMemory] = {}
    views: dict[str, np.ndarray] = {}
    try:
        for k, dt in (("open", np.float32), ("close", np.float32), ("low", np.float32), ("high", np.float32), ("vol", np.float32), ("amt", np.float32)):
            s = _open_shm_untracked(shm_names[k])
            shms[k] = s
            views[k] = np.ndarray((n_days, n_codes, 240), dtype=dt, buffer=s.buf)
    except Exception:
        views.clear()
        gc.collect()
        for s_obj in shms.values():
            try:
                s_obj.close()
            except Exception:
                pass
        shms.clear()
        raise
    _G_W4_INTRA.update(providers=providers, rq_ids=rq_ids, shms=shms, views=views)
    if not _W4_INTRA_ATEXIT_REGISTERED:
        atexit.register(_cleanup_w4_intraday_worker)
        _W4_INTRA_ATEXIT_REGISTERED = True


def _w4_intraday_day_worker(task: tuple[int, str]) -> int:
    t_i, d = task
    dev(d)
    st = _G_W4_INTRA
    o_a, c_a, l_a, h_a, v_a, a_a = bars_for_ohlcv(d, st["rq_ids"], st["providers"])
    views = st["views"]
    views["open"][t_i] = o_a.astype(np.float32)
    views["close"][t_i] = c_a.astype(np.float32)
    views["low"][t_i] = l_a.astype(np.float32)
    views["high"][t_i] = h_a.astype(np.float32)
    views["vol"][t_i] = np.nan_to_num(v_a, nan=0.0).astype(np.float32)
    views["amt"][t_i] = np.nan_to_num(a_a, nan=0.0).astype(np.float32)
    _malloc_trim()
    return t_i


def _build_truncated_futures_catalog(
    src_cfg: Mapping[str, Any],
    out_dir: Path,
    *,
    max_date: str,
) -> DevSealedCatalog:
    """在 `out_dir` 生成严格 `<= max_date` 的期指日线与覆盖切片，并返回同上界 `DevSealedCatalog`。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    man_p = out_dir / "catalog_manifest.json"
    fut_root = Path(src_cfg["futures_root"])
    fut_man_sha = str(src_cfg["futures_manifest_sha"])
    fut_man = json.loads(read_bytes({"path": str(fut_root / "TRANSFER_MANIFEST.json"), "sha256": fut_man_sha}))
    files_by_rel = {r["path"]: r for r in fut_man["files"]}
    slices: dict[str, Any] = {}
    for key, rel, dst_rel in (
        ("futures_daily", "daily.parquet", "futures/daily.parquet"),
        ("futures_coverage", "coverage.parquet", "futures/coverage.parquet"),
    ):
        rec = files_by_rel[rel]
        buf = read_bytes({"path": str(fut_root / rel), "sha256": rec["sha256"], "bytes": rec["bytes"]})
        meta = materialize_truncated_parquet_slice(
            buf, source_sha256=rec["sha256"], out_path=out_dir / dst_rel, date_col="date", max_date=max_date
        )
        del buf
        meta["relative_path"] = dst_rel
        slices[key] = meta
    doc = {
        "max_date": max_date,
        "database_queries": 0,
        "sealed_root": str(out_dir),
        "slices": slices,
    }
    assert_zero_security_codes(doc)
    _write_json_atomic(man_p, doc)
    return DevSealedCatalog(max_date=max_date, manifest_path=man_p)


def _shard_year_exceeds_max_date(path_str: str, max_date: str) -> bool:
    """若文件名包含明确年份标记（如 `-2025.parquet`）且大于 `max_date` 年份，则在拉取前跳过。"""
    m = re.search(r"(?:^|[-_])(20\d{2})(?:[-_.]|$)", Path(path_str).name)
    if not m:
        return False
    return int(m.group(1)) > int(str(max_date)[:4])


def _materialize_wangly_130col_bounded(
    market: str,
    out_dir: str | Path,
    *,
    max_date: str,
    selected_stock_vids: Sequence[str] | frozenset[str] = W4_NEEDED_D130_STOCK_VIDS,
    byte_reader: Any = None,
) -> dict[str, Any]:
    """按 `selected_stock_vids` 与 `max_date` 有界物化 130 列子集，在拉取前跳过超界年份分片。"""
    if market not in SUPPORTED_MARKETS:
        raise ValueError(f"不支持的市场: {market!r}")
    inv_market = "sse" if market == "XSHG" else "szse"
    reader = byte_reader if byte_reader is not None else _read_verified_object_bytes
    wanted_set = frozenset(str(v) for v in selected_stock_vids)
    if not wanted_set:
        raise ValueError("selected_stock_vids 不能为空")

    out_root = Path(out_dir).resolve() / inv_market
    out_root.mkdir(parents=True, exist_ok=True)
    manifest_path = out_root / "d130_manifest.json"

    if manifest_path.is_file():
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (
            existing.get("schema") == W3_D130_MANIFEST_SCHEMA
            and existing.get("market") == market
            and existing.get("max_date") == max_date
            and existing.get("variant_count") == len(wanted_set)
            and existing.get("alias_resolution_version") == 2
            and set(existing.get("variants", {}).keys()) == wanted_set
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

    target_vids = sorted(
        k for k, v in srcs.items() if v.get("owner") == "wangly" and k in wanted_set
    )
    missing_vids = sorted(wanted_set - set(target_vids))
    if missing_vids:
        raise ValueError(f"{market} 缺少预期的 130 列 wangly 变体: {missing_vids}")

    source_files: dict[str, dict[str, Any]] = {}
    variant_map: dict[str, dict[str, Any]] = {}
    for vid in target_vids:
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
            if _shard_year_exceeds_max_date(src_p, max_date):
                continue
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
        try:
            meta = materialize_truncated_parquet_slice(
                raw_buf,
                source_sha256=info["source_sha256"],
                out_path=dst_path,
                date_col="date",
                max_date=max_date,
            )
        except CatalogBoundaryError as exc:
            if "结果为空表" in str(exc):
                continue
            raise
        finally:
            del raw_buf
        meta["relative_path"] = rel_name
        meta["scope"] = info["scope"]
        meta["columns"] = sorted(info["columns"])
        meta["variants"] = sorted(info["variants"])
        slices_meta[s_key] = meta
        path_to_slice_key[src_p] = s_key

    clean_vmap: dict[str, dict[str, Any]] = {}
    for vid, info in variant_map.items():
        s_keys = [path_to_slice_key[sp] for sp in info["source_paths"] if sp in path_to_slice_key]
        if not s_keys:
            raise CatalogBoundaryError(f"{market} 变体 {vid} 在 <= {max_date} 范围无有效切片")
        clean_vmap[vid] = {
            "family_id": info["family_id"],
            "scope": info["scope"],
            "type": info["type"],
            "alias": info["alias"],
            "fallback_col": info["fallback_col"],
            "slice_keys": s_keys,
        }

    doc = {
        "schema": W3_D130_MANIFEST_SCHEMA,
        "alias_resolution_version": 2,
        "market": market,
        "database_queries": 0,
        "max_date": max_date,
        "sealed_root": str(out_root),
        "variant_count": len(target_vids),
        "slice_count": len(slices_meta),
        "slices": slices_meta,
        "variants": clean_vmap,
    }
    assert_zero_security_codes(doc)
    tmp = manifest_path.with_suffix(".json.tmp")
    tmp.write_bytes((json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    tmp.replace(manifest_path)
    return doc


def _prepare_w4_market_state(
    market: str,
    days: tuple[str, ...],
    request: Mapping[str, Any],
    *,
    max_date_bound: str,
    scratch: Path,
    need_hist_amt_days: int = 20,
) -> dict[str, Any]:
    """统一加载单市 L1/行业/池/期货/130 列/1m OHLCV（严格 `<= max_date_bound`，零 Y 标签）。"""
    src_cfg = request["multi_sources"]
    n_days = len(days)
    if max(days) > max_date_bound:
        raise CausalLeakageError(f"days 越过 max_date_bound: {max(days)} > {max_date_bound}")

    if max_date_bound == DEV_MAX_DATE and Path(request["catalog_manifest_path"]).is_file():
        catalog = DevSealedCatalog(max_date=DEV_MAX_DATE, manifest_path=Path(request["catalog_manifest_path"]))
    else:
        catalog = _build_truncated_futures_catalog(src_cfg, scratch / f"sealed_fut_{max_date_bound}", max_date=max_date_bound)

    with ThreadPoolExecutor(max_workers=4) as mp_pool:
        f_l1 = mp_pool.submit(_load_l1_market_history_w4, market, days, catalog)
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
        fut_ret_1m, _, _, _, _, _ = f_fut.result()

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
    codes_arr = np.asarray(all_codes)

    hist_days_arr = np.asarray(hist_days)
    h_len = len(hist_days)
    h_map = {d: i for i, d in enumerate(hist_days)}
    l1_all = l1_all.loc[l1_all["code"].isin(set(all_codes))]
    h_mat = {
        k: np.full((h_len, n_codes), np.nan, dtype=np.float64)
        for k in ("prev_close", "open", "close", "high", "low", "limit_up", "limit_down", "volume", "total_turnover", "circulation_a", "is_st")
    }
    d_pos = np.searchsorted(hist_days_arr, l1_all["date_s"].to_numpy())
    c_pos = np.searchsorted(codes_arr, l1_all["code"].to_numpy())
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

    # 严格 T-1 ST 状态（防当日状态变更前视）
    is_st_t1 = np.zeros((n_days, n_codes), dtype=bool)
    for ti, hi in enumerate(dev_hi):
        if hi >= 1:
            is_st_t1[ti] = h_mat["is_st"][hi - 1] == 1.0

    # 行业映射（<= T-1 PIT）
    ind_vocab = sorted({ind_by_day[d].get(c, "UNKNOWN") for d in days for c in all_codes})
    ind_to_id = {nm: idx for idx, nm in enumerate(ind_vocab)}
    ind_code_idx = np.empty((n_days, n_codes), dtype=np.int32)
    pool_idx = np.empty((n_days, n_codes), dtype=np.int32)
    for ti, d in enumerate(days):
        imap, pmap = ind_by_day[d], pool_by_day[d]
        ind_code_idx[ti] = [ind_to_id[imap.get(c, "UNKNOWN")] for c in all_codes]
        pool_idx[ti] = [POOL_TO_IDX.get(pmap.get(c, "other"), POOL_TO_IDX["other"]) for c in all_codes]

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

    l1_open = h_mat["open"][dev_hi]
    l1_prev_close = h_mat["prev_close"][dev_hi]
    l1_limit_up = h_mat["limit_up"][dev_hi]
    l1_limit_down = h_mat["limit_down"][dev_hi]
    l1_volume = np.where(np.isfinite(h_mat["volume"][dev_hi]), h_mat["volume"][dev_hi], 0.0)
    active_mask_2d = l1_volume > 0.0
    day_active_codes = [np.flatnonzero(active_mask_2d[di]).astype(np.int32) for di in range(n_days)]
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

    # 130 列仅按 max_date_bound 截断读取（预热期独立落于 scratch 子目录）
    d130_dir = (
        Path(request["sealed_130col_dir"])
        if max_date_bound == DEV_MAX_DATE
        else (scratch / f"sealed_130col_{max_date_bound}")
    )
    if max_date_bound < DEV_MAX_DATE:
        d130_manifest = _materialize_wangly_130col_bounded(
            market, d130_dir, max_date=max_date_bound, selected_stock_vids=W4_NEEDED_D130_STOCK_VIDS
        )
    else:
        d130_manifest = materialize_wangly_130col_dev_sealed(market, d130_dir, max_date=max_date_bound)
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
        return_stock_raw_variants=True,
        active_mask_2d=active_mask_2d,
        selected_stock_vids=set(W4_NEEDED_D130_STOCK_VIDS),
        load_market_and_industry=False,
    )

    # 并发加载 1m OHLCV（SharedMemory）
    core_shms: dict[str, shared_memory.SharedMemory] = {}

    def _make_shm(key: str, shape: tuple[int, ...], dt: Any, fill: float) -> np.ndarray:
        nbytes = int(np.prod(shape)) * np.dtype(dt).itemsize
        s = shared_memory.SharedMemory(create=True, size=max(1, nbytes))
        core_shms[key] = s
        arr = np.ndarray(shape, dtype=dt, buffer=s.buf)
        arr.fill(fill)
        return arr

    open_1m = _make_shm("open", (n_days, n_codes, 240), np.float32, np.nan)
    close_1m = _make_shm("close", (n_days, n_codes, 240), np.float32, np.nan)
    low_1m = _make_shm("low", (n_days, n_codes, 240), np.float32, np.nan)
    high_1m = _make_shm("high", (n_days, n_codes, 240), np.float32, np.nan)
    vol_1m = _make_shm("vol", (n_days, n_codes, 240), np.float32, 0.0)
    amt_1m = _make_shm("amt", (n_days, n_codes, 240), np.float32, 0.0)

    shm_names_i = {k: core_shms[k].name for k in core_shms}
    intra_workers = min(W4_MAX_EXPORT_WORKERS, max(1, n_days))
    validate_w4_core_budget(intra_workers, 1)
    if os.name == "posix" and intra_workers > 1:
        with ProcessPoolExecutor(
            max_workers=intra_workers,
            mp_context=get_safe_mp_context(),
            initializer=_init_w4_intraday_worker,
            initargs=(n_days, n_codes, all_codes, market, shm_names_i),
        ) as i_pool:
            list(i_pool.map(_w4_intraday_day_worker, enumerate(days)))
    else:
        try:
            _init_w4_intraday_worker(n_days, n_codes, all_codes, market, shm_names_i)
            for task in enumerate(days):
                _w4_intraday_day_worker(task)
        finally:
            _cleanup_w4_intraday_worker()

    # 09:31..09:35 首 5m 成交额（供 w4_s8，强制锁在 09:35:05）
    amt_open5m = np.sum(np.nan_to_num(amt_1m[:, :, :5].astype(np.float64), nan=0.0), axis=2)

    daily_w4, tail_beta_asym = compute_w4_daily_factors(
        hist_close=h_mat["close"],
        hist_high=h_mat["high"],
        hist_limit_up=h_mat["limit_up"],
        hist_prev_close=h_mat["prev_close"],
        hist_volume=h_mat["volume"],
        hist_ret_dec=ret_dec_h,
        valid_trade_h=valid_trade_h,
        mkt_ret_h=mkt_ret_h,
        dev_hi=dev_hi,
        l1_open=l1_open,
        l1_prev_close=l1_prev_close,
        l1_limit_up=l1_limit_up,
        lag_amount=lag_amount,
        beta_20d_mkt=beta_20d_mkt,
        active_mask_2d=active_mask_2d,
        amt_open5m=amt_open5m,
        d130_raw_stock=d130_raw_stock,
        d130_composites=d130_composites,
    )
    del h_mat, ret_dec_h, prev_mcap_h, to_h, mcap_h, log_m_h
    _ = need_hist_amt_days

    return {
        "market": market,
        "days": days,
        "all_codes": all_codes,
        "dev_hi": dev_hi,
        "is_st_t1": is_st_t1,
        "ind_code_idx": ind_code_idx,
        "pool_idx": pool_idx,
        "l1_open": l1_open,
        "l1_prev_close": l1_prev_close,
        "l1_limit_up": l1_limit_up,
        "l1_limit_down": l1_limit_down,
        "lag_amount": lag_amount,
        "lag_mcap": lag_mcap,
        "active_mask_2d": active_mask_2d,
        "day_active_codes": day_active_codes,
        "resid_ret_h": resid_ret_h,
        "valid_trade_h": valid_trade_h,
        "fut_ret_1m": fut_ret_1m,
        "daily_w4": daily_w4,
        "tail_beta_asym": tail_beta_asym,
        "d130_diag": d130_diag,
        "open_1m": open_1m,
        "close_1m": close_1m,
        "low_1m": low_1m,
        "high_1m": high_1m,
        "vol_1m": vol_1m,
        "amt_1m": amt_1m,
        "core_shms": core_shms,
    }


def _board_strata_for_codes(market: str, codes: Sequence[str], is_st_flags: np.ndarray) -> np.ndarray:
    out = np.empty(len(codes), dtype=object)
    for i, c in enumerate(codes):
        cs = str(c).zfill(6)
        st_b = bool(is_st_flags[i])
        if market == "XSHE":
            if cs.startswith("30"):
                out[i] = "20pct_chinext"
            else:
                out[i] = "5pct_st" if st_b else "10pct_main"
        else:
            if cs.startswith("688"):
                out[i] = "20pct_star"
            else:
                out[i] = "5pct_st" if st_b else "10pct_main"
    return out


def _verify_exported_w4_sidecar_dir(
    out_dir: Path,
    market: str,
    expected_days: Sequence[str],
    sample_days: Sequence[str],
    *,
    cutoffs: str = "grid18",
) -> dict[str, Any]:
    cutoff_mode, expected_indices = resolve_w4_cutoffs(cutoffs)
    tag = market.lower()
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    dp_path = out_dir / f"daily_priors_w4_{tag}.parquet"
    dp_tbl = cat.read_parquet(dp_path, date_col="date")
    if dp_tbl.schema.names != list(W4_DAILY_ALL_COLUMNS):
        raise RuntimeError(f"{dp_path.name} 列名不匹配: {dp_tbl.schema.names}")
    for f in W4_DAILY_PRIORS_ARROW_SCHEMA:
        if dp_tbl.schema.field(f.name).type != f.type:
            raise RuntimeError(f"{dp_path.name} 列 {f.name} 类型不符")
    dp_dates = sorted(set(dp_tbl["date"].to_pylist()))
    if dp_dates != sorted(expected_days) or max(dp_dates) > DEV_MAX_DATE:
        raise RuntimeError(f"{dp_path.name} 日期范围不匹配")
    if dp_tbl.select(["date", "code"]).to_pandas().duplicated().any():
        raise RuntimeError(f"{dp_path.name} 主键重复")

    mf_dir = out_dir / f"minute_features_w4_{tag}"
    actual_files = sorted(p.name for p in mf_dir.glob("*.parquet"))
    expected_files = sorted(f"{d}.parquet" for d in expected_days)
    if actual_files != expected_files:
        raise RuntimeError(f"{mf_dir.name} 文件数不匹配: {len(actual_files)} != {len(expected_files)}")

    expected_m_set = set(int(m) for m in expected_indices)
    cols_5m_lunch = (
        "w4_s1_price_vol_elasticity_5m",
        "w4_s2_signed_tick_vol_x_dist_limit_up",
        "w4_s3_turnover_20d_qtl_near_limit_up",
        "w4_s4_vol_weighted_upper_wick_close_loc",
        "w4_s5_intraday_high_retest_fail_count",
    )
    checked_rows = 0
    total_lunch_bars = 0
    total_closing_auction_bars = 0
    for d in sample_days:
        p = mf_dir / f"{d}.parquet"
        tbl = cat.read_parquet(p, partition_date=d, date_col="date")
        if tbl.schema.names != list(W4_MINUTE_ALL_COLUMNS):
            raise RuntimeError(f"{p.name} 列名不匹配: {tbl.schema.names}")
        for f in W4_MINUTE_FEATURES_ARROW_SCHEMA:
            if tbl.schema.field(f.name).type != f.type:
                raise RuntimeError(f"{p.name} 列 {f.name} 类型不符: {tbl.schema.field(f.name).type} != {f.type}")
        m_idx = tbl["minute_idx"].to_numpy()
        if set(int(x) for x in np.unique(m_idx)) != expected_m_set:
            raise RuntimeError(
                f"{p.name} minute_idx 截点集合不等于 {W4_CUTOFF_DISPLAY_NAMES[cutoff_mode]}"
            )
        b_ns = tbl["bar_end_ns"].to_numpy()
        f_ns = tbl["fut_avail_ns"].to_numpy()
        if not np.all(f_ns - b_ns == FUTURES_1M_DELIVERY_LAG_NS):
            raise RuntimeError(f"{p.name} fut_avail_ns != bar_end_ns + 5s")
        close_auc_n = int(np.count_nonzero(m_idx >= 236)) + int(np.count_nonzero(b_ns >= W4_CLOSING_AUCTION_START_NS))
        total_closing_auction_bars += close_auc_n
        if close_auc_n != 0:
            raise RuntimeError(f"{p.name} 检测到收盘集合竞价 bar (>= 14:57): count={close_auc_n}")
        lunch_bar_n = int(np.count_nonzero((b_ns > W4_LUNCH_EXCLUSIVE_START_NS) & (b_ns <= W4_LUNCH_INCLUSIVE_END_NS)))
        total_lunch_bars += lunch_bar_n
        if lunch_bar_n != 0:
            raise RuntimeError(f"{p.name} 检测到午休时段 bar (11:31..13:00): count={lunch_bar_n}")
        c_arr = np.asarray(tbl["code"].to_pylist(), dtype=object)
        if len(c_arr) > 1:
            c_prev, c_next = c_arr[:-1], c_arr[1:]
            if np.any(c_next < c_prev) or np.any((c_next == c_prev) & (m_idx[1:] <= m_idx[:-1])):
                raise RuntimeError(f"{p.name} 未按 (code, minute_idx) 严格升序排列")
        if len(tbl) != len(np.unique(c_arr)) * len(expected_indices):
            raise RuntimeError(
                f"{p.name} 行数 {len(tbl)} != 股票数 {len(np.unique(c_arr))} * 截点数 {len(expected_indices)}"
            )
        # 13:01..13:05 (idx=120..124) 隔离 5m 滚动特征，13:01..13:16 (idx=120..135) 隔离 w4_s10
        m_120_124 = (m_idx >= 120) & (m_idx <= 124)
        if np.any(m_120_124):
            for col_5 in cols_5m_lunch:
                if np.any(np.isfinite(tbl[col_5].to_numpy()[m_120_124])):
                    raise RuntimeError(f"{p.name} {col_5} 在 13:01..13:05 存在跨午休泄漏")
        m_120_135 = (m_idx >= 120) & (m_idx <= 135)
        if np.any(m_120_135):
            if np.any(np.isfinite(tbl["w4_s10_vol_of_vol_dispersion_x_tail_beta"].to_numpy()[m_120_135])):
                raise RuntimeError(f"{p.name} w4_s10 在 13:01..13:16 存在跨午休泄漏")
        if tbl.select(["date", "code", "minute_idx"]).to_pandas().duplicated().any():
            raise RuntimeError(f"{p.name} 存在重复主键 (date, code, minute_idx)")
        checked_rows += len(tbl)

    return {
        "daily_priors_rows_verified": int(len(dp_tbl)),
        "minute_files_present": len(actual_files),
        "minute_files_deep_verified": len(sample_days),
        "minute_rows_deep_verified": int(checked_rows),
        "max_date_verified": max(dp_dates),
        "cutoffs_mode": cutoff_mode,
        "cutoffs_verified": True,
        "grid18_cutoffs_verified": bool(cutoff_mode == "grid18"),
        "cont236_cutoffs_verified": bool(cutoff_mode == "cont236"),
        "bars_per_stock_day": len(expected_indices),
        "lunch_bar_count": int(total_lunch_bars),
        "closing_auction_bar_count": int(total_closing_auction_bars),
        "sort_order_verified": True,
        "schema_and_types_matched": True,
        "lunch_isolation_verified": True,
        "primary_key_unique_verified": True,
    }


def run_wave4_warmup_screening_market(
    *,
    market: str,
    request: Mapping[str, Any],
    out_dir: str | Path,
    scratch_root: str | Path | None = None,
) -> dict[str, Any]:
    """运行 117 日预热期（硬锁 `<= '2024-06-28'`）W4-P12 双侧独立 + 涨跌停风险 + 板块分层评测。"""
    if market not in SUPPORTED_MARKETS:
        raise ValueError(f"不支持的市场: {market!r}")
    configure_w4_runtime_threads(workers=1, threads_per_worker=1, pyarrow_io_threads=1)
    t0 = time.perf_counter()

    book_path = Path(request["book_json_path"])
    assert_frozen_identities(book_path, enforce_book_sha=bool(request.get("enforce_frozen_book_sha", True)))
    spread_table = Stage0MarketHalfSpreadTable.from_stage0_book_json(
        json.loads(book_path.read_text(encoding="utf-8")), market=market
    )
    factors_meta = _open_native_collection("XSHE", Path(scratch_root or "/tmp") / f"w4_meta_{market.lower()}")
    full_days = calendar(factors_meta.dates)
    warmup_days = tuple(d for d in full_days if d <= WARMUP_CUTOFF_DATE)
    fw_pre = assert_phase1_warmup_label_firewall(warmup_days, require_exact_117_days=True)
    _log_stage_progress(f"w4_warmup_start(market={market},days={len(warmup_days)})", t0)

    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    scratch = Path(scratch_root).resolve() if scratch_root is not None else (out_path / f"_scratch_w4_warmup_{market.lower()}")
    scratch.mkdir(parents=True, exist_ok=True)

    st = _prepare_w4_market_state(
        market, warmup_days, request, max_date_bound=WARMUP_CUTOFF_DATE, scratch=scratch
    )
    try:
        n_days = len(warmup_days)
        all_codes = st["all_codes"]
        n_codes = len(all_codes)
        is_alt = np.array([c.startswith("30") if market == "XSHE" else c.startswith("688") for c in all_codes], dtype=bool)
        open_1m = st["open_1m"]
        close_1m = st["close_1m"]
        low_1m = st["low_1m"]
        high_1m = st["high_1m"]
        vol_1m = st["vol_1m"]
        amt_1m = st["amt_1m"]
        l1_open = st["l1_open"]
        l1_pc = st["l1_prev_close"]
        l1_lu = st["l1_limit_up"]
        l1_ld = st["l1_limit_down"]
        lag_a = st["lag_amount"]
        lag_m = st["lag_mcap"]
        ind_c_all = st["ind_code_idx"]
        pool_all = st["pool_idx"]
        is_st_t1 = st["is_st_t1"]
        fut_1m = st["fut_ret_1m"]
        daily_w4 = st["daily_w4"]
        tail_beta_asym = st["tail_beta_asym"]
        resid_ret_h = st["resid_ret_h"]
        valid_trade_h = st["valid_trade_h"]
        dev_hi = st["dev_hi"]

        # 无跨界 F5 终端清算表（严格 <= 2024-06-28）
        adj_w = np.ones((n_days, n_codes), dtype=np.float64)
        raw_c_last = np.where(np.isfinite(close_1m[:, :, -1]) & (close_1m[:, :, -1] > 0.0), close_1m[:, :, -1].astype(np.float64), l1_open.astype(np.float64))
        last_u = raw_c_last[0].copy()
        econ_c_w = np.empty((n_days, n_codes), dtype=np.float64)
        econ_c_w[0] = raw_c_last[0]
        for ti in range(1, n_days):
            rc = raw_c_last[ti]
            pc = l1_pc[ti]
            obs = np.isfinite(rc) & (rc > 0.0)
            ok_r = obs & np.isfinite(last_u) & (last_u > 0.0) & np.isfinite(pc) & (pc > 0.0)
            ratio = np.where(ok_r, last_u / np.where(ok_r, pc, 1.0), 1.0)
            ratio = np.where(np.abs(ratio - 1.0) < 1e-6, 1.0, ratio)
            adj_w[ti] = np.where(ok_r, adj_w[ti - 1] * ratio, adj_w[ti - 1])
            econ_c_w[ti] = rc * adj_w[ti]
            last_u = np.where(obs, rc, last_u)
        (
            next_sell_day, _, next_sell_px,
            next_buy_day, _, next_buy_px,
            term_mark_w, _, _,
        ) = precompute_f5_cross_day_tables(low_1m, high_1m, vol_1m, amt_1m, l1_ld, l1_lu, adj_w, econ_c_w)

        sample_pos = tuple(GRID_18_LABELS.index(lbl) for lbl in W4_DEFAULT_WARMUP_SAMPLE_SLOTS)
        sample_mins = [GRID_18_INDICES[p] for p in sample_pos]
        sample_slots = [GRID_18_SLOT_KEYS[p] for p in sample_pos]

        # 滚动维护严格 [T-20, T-1] 的 5m 成交额环形缓冲区
        amt5_ring: list[np.ndarray] = []

        row_dates: list[str] = []
        row_slots: list[str] = []
        row_dec_ns: list[np.ndarray] = []
        row_strata: list[np.ndarray] = []
        row_half_sp: list[np.ndarray] = []
        row_ind: list[np.ndarray] = []
        row_mcap: list[np.ndarray] = []
        row_b_in: list[np.ndarray] = []
        row_a_in: list[np.ndarray] = []
        row_e_px: dict[str, list[np.ndarray]] = {h: [] for h in WAVE3_EVAL_HORIZONS}
        row_e_bid_ok: dict[str, list[np.ndarray]] = {h: [] for h in WAVE3_EVAL_HORIZONS}
        row_e_ask_ok: dict[str, list[np.ndarray]] = {h: [] for h in WAVE3_EVAL_HORIZONS}
        row_f5_long_px: list[np.ndarray] = []
        row_f5_long_mat: list[np.ndarray] = []
        row_f5_short_px: list[np.ndarray] = []
        row_f5_short_mat: list[np.ndarray] = []
        row_term_mark: list[np.ndarray] = []
        row_base: list[np.ndarray] = []
        row_cands: dict[str, list[np.ndarray]] = {cn: [] for cn in W4_ALL_10_FACTOR_COLUMNS}

        for di, d_str in enumerate(warmup_days):
            c_sub = st["day_active_codes"][di]
            if len(c_sub) < 20:
                continue
            hi = dev_hi[di]
            lo_h = max(0, hi - 20)
            sub_codes = [all_codes[int(j)] for j in c_sub.tolist()]
            p_idx_d, p_w_d = compute_causal_concept_peer_weights_day(
                resid_ret_h[lo_h:hi][:, c_sub],
                valid_trade_h[lo_h:hi][:, c_sub],
                ind_c_all[di, c_sub],
                lag_a[di, c_sub],
                sub_codes,
            )
            cur_amt5_full = compute_rolling_5m_amt_matrix(amt_1m[di])
            hist_sub = np.stack([buf[c_sub] for buf in amt5_ring], axis=0) if amt5_ring else None
            mf_tbl, _ = compute_day_w4_minute_features_arrays(
                day_str=d_str,
                codes=sub_codes,
                open_1m=open_1m[di, c_sub],
                close_1m=close_1m[di, c_sub],
                low_1m=low_1m[di, c_sub],
                high_1m=high_1m[di, c_sub],
                vol_1m=vol_1m[di, c_sub],
                amt_1m=amt_1m[di, c_sub],
                l1_open=l1_open[di, c_sub],
                l1_prev_close=l1_pc[di, c_sub],
                l1_limit_up=l1_lu[di, c_sub],
                l1_limit_down=l1_ld[di, c_sub],
                lag_amount=lag_a[di, c_sub],
                ind_codes=ind_c_all[di, c_sub],
                pool_idx=pool_all[di, c_sub],
                tail_beta_asym=tail_beta_asym[di, c_sub],
                fut_ret_1m_bp=fut_1m[di],
                concept_peer_idx=p_idx_d,
                concept_peer_weights=p_w_d,
                hist_amt_5m_20d=hist_sub,
                output_minute_indices=sample_mins,
            )
            # 先评估当日再把当日 5m 成交额推进历史环形窗（严禁当日入自身分位分布）
            amt5_ring.append(cur_amt5_full.astype(np.float32))
            if len(amt5_ring) > 20:
                amt5_ring.pop(0)

            n_s = len(c_sub)
            n_sm = len(sample_mins)
            mf_mats = {
                cn: mf_tbl[cn].to_numpy().reshape(n_s, n_sm).astype(np.float64)
                for cn in W4_MINUTE_ALL_FEATURE_COLUMNS
            }
            del mf_tbl
            c_sub_close = close_1m[di, c_sub].astype(np.float64)
            cum_amt = np.cumsum(amt_1m[di, c_sub].astype(np.float64), axis=1)
            cum_vol = np.cumsum(vol_1m[di, c_sub].astype(np.float64), axis=1)
            cum_vwap = np.divide(cum_amt, cum_vol, out=np.maximum(c_sub_close, 1e-6), where=cum_vol > 0.0)
            alt_sub = is_alt[c_sub]
            pool_sub = pool_all[di, c_sub]
            lu_sub = l1_lu[di, c_sub]
            ld_sub = l1_ld[di, c_sub]
            op_sub = l1_open[di, c_sub]
            strata_sub = _board_strata_for_codes(market, sub_codes, is_st_t1[di, c_sub])
            adj_sub = np.maximum(adj_w[di, c_sub], 1e-9)
            tm_sub = term_mark_w[di, c_sub] / adj_sub
            ns_d_sub = next_sell_day[di, c_sub]
            ns_px_sub = next_sell_px[di, c_sub] / adj_sub
            nb_d_sub = next_buy_day[di, c_sub]
            nb_px_sub = next_buy_px[di, c_sub] / adj_sub

            for sm_i, (mi, sl_name) in enumerate(zip(sample_mins, sample_slots)):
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
                row_strata.append(strata_sub[sel])
                row_half_sp.append(eff_hs[sel])
                row_ind.append(ind_c_all[di, c_sub[sel]])
                row_mcap.append(np.log10(1.0 + np.maximum(lag_m[di, c_sub[sel]], 0.0)))
                hf = eff_hs[sel] * 1e-4
                row_b_in.append(p_in[sel] * (1.0 - hf))
                row_a_in.append(p_in[sel] * (1.0 + hf))
                row_term_mark.append(tm_sub[sel])

                f5_l_px = np.where((ns_d_sub[sel] < n_days) & np.isfinite(ns_px_sub[sel]) & (ns_px_sub[sel] > 0.0), ns_px_sub[sel], tm_sub[sel])
                f5_l_mat = np.array([warmup_days[int(x)] if int(x) < n_days else "open" for x in ns_d_sub[sel].tolist()], dtype=object)
                f5_s_px = np.where((nb_d_sub[sel] < n_days) & np.isfinite(nb_px_sub[sel]) & (nb_px_sub[sel] > 0.0), nb_px_sub[sel], tm_sub[sel])
                f5_s_mat = np.array([warmup_days[int(x)] if int(x) < n_days else "open" for x in nb_d_sub[sel].tolist()], dtype=object)
                row_f5_long_px.append(f5_l_px)
                row_f5_long_mat.append(f5_l_mat)
                row_f5_short_px.append(f5_s_px)
                row_f5_short_mat.append(f5_s_mat)

                for h_k in WAVE3_EVAL_HORIZONS:
                    m_out = exit_minute_for_horizon_w3(mi, h_k)
                    p_out = c_sub_close[sel, m_out]
                    ok_out = np.isfinite(p_out) & (p_out > 0.0)
                    p_safe = np.where(ok_out, p_out, p_in[sel])
                    # 多头平仓需卖给 bid（遇跌停锁死 ~bid_ok）；空头平仓需买回 ask（遇涨停锁死 ~ask_ok）
                    bid_ok = ok_out & (p_safe > ld_sub[sel] + LIMIT_EPS)
                    ask_ok = ok_out & (p_safe < lu_sub[sel] - LIMIT_EPS)
                    row_e_px[h_k].append(np.where(ok_out, p_out, tm_sub[sel]))
                    row_e_bid_ok[h_k].append(bid_ok)
                    row_e_ask_ok[h_k].append(ask_ok)

                p_prev1 = c_sub_close[sel, mi - 1] if mi > 0 else op_sub[sel]
                p_prev3 = c_sub_close[sel, mi - 3] if mi >= 3 else op_sub[sel]
                p_prev5 = c_sub_close[sel, mi - 5] if mi >= 5 else op_sub[sel]
                gap_v = np.nan_to_num(1e4 * (op_sub[sel] / np.maximum(l1_pc[di, c_sub[sel]], 1e-6) - 1.0), nan=0.0)
                b_mat = np.column_stack([
                    np.nan_to_num(1e4 * (p_in[sel] / np.maximum(p_prev1, 1e-6) - 1.0), nan=0.0),
                    np.nan_to_num(1e4 * (p_in[sel] / np.maximum(p_prev3, 1e-6) - 1.0), nan=0.0),
                    np.nan_to_num(1e4 * (p_in[sel] / np.maximum(p_prev5, 1e-6) - 1.0), nan=0.0),
                    np.nan_to_num(1e4 * (p_in[sel] / np.maximum(op_sub[sel], 1e-6) - 1.0), nan=0.0),
                    np.nan_to_num(1e4 * (p_in[sel] / np.maximum(cum_vwap[sel, mi], 1e-6) - 1.0), nan=0.0),
                    gap_v,
                ])
                row_base.append(np.clip(b_mat, -2500.0, 2500.0))

                for cn in W4_MINUTE_ALL_FEATURE_COLUMNS:
                    row_cands[cn].append(mf_mats[cn][sel, sm_i])
                for cn in W4_DAILY_FEATURE_COLUMNS:
                    row_cands[cn].append(daily_w4[cn][di, c_sub[sel]].astype(np.float64))

        dates_arr = np.asarray(row_dates, dtype=object)
        slots_arr = np.asarray(row_slots, dtype=object)
        dec_ns_arr = np.concatenate(row_dec_ns)
        strata_arr = np.concatenate(row_strata)
        half_sp_arr = np.concatenate(row_half_sp)
        ind_arr = np.concatenate(row_ind)
        mcap_arr = np.concatenate(row_mcap)
        b_in_arr = np.concatenate(row_b_in)
        a_in_arr = np.concatenate(row_a_in)
        term_arr = np.concatenate(row_term_mark)
        f5_l_px_all = np.concatenate(row_f5_long_px)
        f5_l_mat_all = np.concatenate(row_f5_long_mat)
        f5_s_px_all = np.concatenate(row_f5_short_px)
        f5_s_mat_all = np.concatenate(row_f5_short_mat)
        base_arr = np.vstack(row_base)

        fw = assert_phase1_warmup_label_firewall(dates_arr, require_exact_117_days=True)
        assert fw["warmup_dates_sha256"] == fw_pre["warmup_dates_sha256"]

        buy_resid: dict[str, np.ndarray] = {}
        sell_resid: dict[str, np.ndarray] = {}
        for h_k in WAVE3_EVAL_HORIZONS:
            e_px = np.concatenate(row_e_px[h_k])
            b_ok = np.concatenate(row_e_bid_ok[h_k])
            a_ok = np.concatenate(row_e_ask_ok[h_k])
            cl_buy = compute_clean_label(
                dates=dates_arr,
                entry_bid1=b_in_arr,
                entry_ask1=a_in_arr,
                exit_bid1=e_px * (1.0 - half_sp_arr * 1e-4),
                exit_ask1=e_px * (1.0 + half_sp_arr * 1e-4),
                exit_bid_ok=b_ok,
                exit_ask_ok=a_ok,
                side="buy",
                slot_keys=slots_arr,
                industry_codes=ind_arr,
                log_mcap=mcap_arr,
                f5_settlement_prices=f5_l_px_all,
                f5_maturity_dates=f5_l_mat_all,
                through_date=WARMUP_CUTOFF_DATE,
                terminal_mark_prices=term_arr,
            )
            cl_sell = compute_clean_label(
                dates=dates_arr,
                entry_bid1=b_in_arr,
                entry_ask1=a_in_arr,
                exit_bid1=e_px * (1.0 - half_sp_arr * 1e-4),
                exit_ask1=e_px * (1.0 + half_sp_arr * 1e-4),
                exit_bid_ok=b_ok,
                exit_ask_ok=a_ok,
                side="sell",
                slot_keys=slots_arr,
                industry_codes=ind_arr,
                log_mcap=mcap_arr,
                f5_settlement_prices=f5_s_px_all,
                f5_maturity_dates=f5_s_mat_all,
                through_date=WARMUP_CUTOFF_DATE,
                terminal_mark_prices=term_arr,
            )
            buy_resid[h_k] = cl_buy.residual_bp
            sell_resid[h_k] = cl_sell.residual_bp

        dm_15m = ~np.concatenate(row_e_ask_ok["15m"])
        dp_15m = ~np.concatenate(row_e_bid_ok["15m"])
        dm_eod = ~np.concatenate(row_e_ask_ok["session_end"])
        dp_eod = ~np.concatenate(row_e_bid_ok["session_end"])

        raw_daily = {cn: np.concatenate(row_cands[cn]) for cn in W4_DAILY_FEATURE_COLUMNS}
        gated_daily, gate_audit = apply_wave4_feature_availability_gate(
            raw_daily, dec_ns_arr, decision_mode="grid", strict_unknown_columns=True
        )
        cand_map = {cn: np.concatenate(row_cands[cn]) for cn in W4_MINUTE_ALL_FEATURE_COLUMNS}
        cand_map.update(gated_daily)
        act_masks = {cn: dec_ns_arr >= int(W4_DAILY_COLUMN_UNLOCK_NS_MAP[cn]) for cn in W4_DAILY_FEATURE_COLUMNS}

        ledger = screen_wave4_warmup_asymmetric_stratified(
            market=market,
            dates=dates_arr,
            slot_keys=slots_arr,
            decision_at_ns=dec_ns_arr,
            board_strata_labels=strata_arr,
            candidate_factors=cand_map,
            buy_residual_bp_by_horizon=buy_resid,
            sell_residual_bp_by_horizon=sell_resid,
            d_minus_limit_up_15m=dm_15m,
            d_plus_limit_down_15m=dp_15m,
            d_minus_limit_up_eod=dm_eod,
            d_plus_limit_down_eod=dp_eod,
            arrival_half_spread_bp=half_sp_arr,
            base_factors=base_arr,
            active_row_masks=act_masks,
            require_exact_117_days=True,
        )
        ledger["availability_gate_audit"] = {
            "row_count": gate_audit["row_count"],
            "masked_columns_nonzero": {k: int(v) for k, v in gate_audit["per_column_masked_count"].items() if int(v) > 0},
        }
        ledger["d130_source_diagnostics"] = st["d130_diag"]
        ledger["elapsed_seconds"] = round(time.perf_counter() - t0, 3)
        ledger["parent_vm_hwm_mb"] = _read_linux_vm_hwm_mb()
        ledger["honest_gaps"] = [
            "w4_minute_sidecar_computed_on_full_240m_persisted_at_GRID_18_INDICES_lossless_f32_bss_zstd9_to_stay_under_s3_70pct_quota",
            "w4_warmup_uses_wangly_130col_and_l1_without_wenjie_only_sse340_or_barra_pit_17style",
            "w4_s2_uses_1m_tick_rule_proxy_not_l2_order_flow_because_wangly_lacks_3s_l10_full_market_stream",
            "w4_s7_concept_peers_constructed_causally_via_tminus20_tminus1_cross_industry_resid_corr",
        ]
        assert_zero_security_codes(ledger)
        out_file = out_path / f"factor_screen_ledger_w4_{market.lower()}_warmup.json"
        _write_json_atomic(out_file, ledger)
        _log_stage_progress(
            f"w4_warmup_done(market={market},n={ledger['n_candidates']},retained={ledger['retained_non_clone_count']},clones={len(ledger['rejected_clones'])},wall={ledger['elapsed_seconds']}s)",
            t0,
        )
        return ledger
    finally:
        _release_parent_shms(st.get("core_shms", {}), st)
        shutil.rmtree(scratch, ignore_errors=True)


_G_W4_EXP: dict[str, Any] = {}


def _init_w4_export_worker(
    all_codes: tuple[str, ...],
    shm_specs: dict[str, tuple[str, tuple[int, ...], str]],
    stage_dir: str,
    final_mf_dir: str,
    use_s3_pub: bool,
    output_minute_indices: tuple[int, ...] = GRID_18_INDICES,
) -> None:
    global _W4_EXP_ATEXIT_REGISTERED
    _cleanup_w4_export_worker()
    configure_w4_runtime_threads(workers=1, threads_per_worker=1, pyarrow_io_threads=1)
    _maybe_constrain_worker_io()
    shms: dict[str, shared_memory.SharedMemory] = {}
    views: dict[str, np.ndarray] = {}
    try:
        for k, (s_name, shape, dt_str) in shm_specs.items():
            s = _open_shm_untracked(s_name)
            shms[k] = s
            views[k] = np.ndarray(shape, dtype=np.dtype(dt_str), buffer=s.buf)
    except Exception:
        views.clear()
        gc.collect()
        for s_obj in shms.values():
            try:
                s_obj.close()
            except Exception:
                pass
        shms.clear()
        raise
    publisher = None
    if use_s3_pub:
        from algobench.artifact_io import ObjectPublication
        publisher = ObjectPublication.for_path(Path(final_mf_dir))
    _G_W4_EXP.update(
        all_codes=all_codes,
        shms=shms,
        views=views,
        stage_dir=Path(stage_dir),
        final_mf_dir=Path(final_mf_dir),
        publisher=publisher,
        output_minute_indices=tuple(int(i) for i in output_minute_indices),
    )
    if not _W4_EXP_ATEXIT_REGISTERED:
        atexit.register(_cleanup_w4_export_worker)
        _W4_EXP_ATEXIT_REGISTERED = True


def _w4_export_day_worker(task: tuple[Any, ...]) -> dict[str, Any]:
    if len(task) == 6:
        d_i, d_str, c_sub, peer_idx_sub, peer_w_sub, hist_amt5_sub = task
    elif len(task) == 5:
        d_i, d_str, c_sub, peer_idx_sub, peer_w_sub = task
        hist_amt5_sub = None
    else:
        raise ValueError(f"_w4_export_day_worker task 长度非法: {len(task)}")
    st = _G_W4_EXP
    v = st["views"]
    if hist_amt5_sub is None and int(d_i) > 0:
        lo_amt = max(0, int(d_i) - 20)
        hist_amt5_sub = np.stack(
            [compute_rolling_5m_amt_matrix(v["amt"][k, c_sub]).astype(np.float32) for k in range(lo_amt, int(d_i))],
            axis=0,
        )
    codes_sub = [st["all_codes"][int(j)] for j in c_sub.tolist()]
    tbl, diag = compute_day_w4_minute_features_arrays(
        day_str=d_str,
        codes=codes_sub,
        open_1m=v["open"][d_i, c_sub],
        close_1m=v["close"][d_i, c_sub],
        low_1m=v["low"][d_i, c_sub],
        high_1m=v["high"][d_i, c_sub],
        vol_1m=v["vol"][d_i, c_sub],
        amt_1m=v["amt"][d_i, c_sub],
        l1_open=v["l1_open"][d_i, c_sub],
        l1_prev_close=v["l1_prev_close"][d_i, c_sub],
        l1_limit_up=v["l1_limit_up"][d_i, c_sub],
        l1_limit_down=v["l1_limit_down"][d_i, c_sub],
        lag_amount=v["lag_amount"][d_i, c_sub],
        ind_codes=v["ind_code_idx"][d_i, c_sub],
        pool_idx=v["pool_idx"][d_i, c_sub],
        tail_beta_asym=v["tail_beta_asym"][d_i, c_sub],
        fut_ret_1m_bp=v["fut_ret_1m_bp"][d_i],
        concept_peer_idx=peer_idx_sub,
        concept_peer_weights=peer_w_sub,
        hist_amt_5m_20d=hist_amt5_sub,
        output_minute_indices=st.get("output_minute_indices", GRID_18_INDICES),
    )
    stage_p = st["stage_dir"] / f"{d_str}.parquet"
    sz, dig = write_parquet_bss_zstd(tbl, stage_p, compression_level=9)
    dst_p = st["final_mf_dir"] / f"{d_str}.parquet"
    _publish_staged_file(stage_p, dst_p, publisher=st["publisher"])
    del tbl
    _malloc_trim()
    diag["bytes"] = sz
    diag["sha256"] = dig
    diag["relative_path"] = f"{st['final_mf_dir'].name}/{d_str}.parquet"
    return diag


def export_w4_minute_sidecar_days(
    *,
    all_codes: tuple[str, ...],
    exp_tasks: Sequence[tuple[Any, ...]],
    stage_dir: str | Path,
    final_mf_dir: str | Path,
    core_shms: Mapping[str, shared_memory.SharedMemory] | None = None,
    core_array_specs: Mapping[str, tuple[tuple[int, ...], str]] | None = None,
    extra_arrays: Mapping[str, np.ndarray] | None = None,
    use_s3_pub: bool = False,
    export_workers: int = 1,
    created_shm_names_out: list[str] | None = None,
    output_minute_indices: Sequence[int] = GRID_18_INDICES,
) -> list[dict[str, Any]]:
    """通过安全非 fork 多进程池 + SharedMemory 并行导出日级侧车，并确保视图清空与 SHM 全释放。"""
    if isinstance(export_workers, bool) or not isinstance(export_workers, int) or not (1 <= export_workers <= W4_MAX_EXPORT_WORKERS):
        raise ValueError(f"export_workers 必须为 1..{W4_MAX_EXPORT_WORKERS} 的整数，收到 {export_workers!r}")
    validate_w4_core_budget(export_workers, 1)
    out_idx_tuple = tuple(int(i) for i in output_minute_indices)

    stage_p = Path(stage_dir)
    mf_p = Path(final_mf_dir)
    stage_p.mkdir(parents=True, exist_ok=True)
    mf_p.mkdir(parents=True, exist_ok=True)

    owned_shms: dict[str, shared_memory.SharedMemory] = {}
    shm_specs: dict[str, tuple[str, tuple[int, ...], str]] = {}
    try:
        if core_shms and core_array_specs:
            for k, (shape, dt_str) in core_array_specs.items():
                shm_specs[k] = (core_shms[k].name, shape, dt_str)
        for k, arr in (extra_arrays or {}).items():
            src = np.ascontiguousarray(arr)
            s = shared_memory.SharedMemory(create=True, size=max(1, src.nbytes))
            owned_shms[k] = s
            if created_shm_names_out is not None:
                created_shm_names_out.append(s.name)
            tmp_view = np.ndarray(src.shape, dtype=src.dtype, buffer=s.buf)
            tmp_view[:] = src
            del tmp_view
            shm_specs[k] = (s.name, src.shape, src.dtype.str)
            del src

        eff_workers = min(int(export_workers), max(1, len(exp_tasks)))
        if eff_workers > 1:
            with ProcessPoolExecutor(
                max_workers=eff_workers,
                mp_context=get_safe_mp_context(),
                initializer=_init_w4_export_worker,
                initargs=(all_codes, shm_specs, str(stage_p), str(mf_p), bool(use_s3_pub), out_idx_tuple),
            ) as e_pool:
                return list(e_pool.map(_w4_export_day_worker, exp_tasks))
        try:
            _init_w4_export_worker(all_codes, shm_specs, str(stage_p), str(mf_p), bool(use_s3_pub), out_idx_tuple)
            return [_w4_export_day_worker(t) for t in exp_tasks]
        finally:
            _cleanup_w4_export_worker()
    finally:
        _cleanup_w4_export_worker()
        gc.collect()
        for s_obj in list(owned_shms.values()):
            try:
                s_obj.close()
            except Exception:
                pass
            try:
                s_obj.unlink()
            except Exception:
                pass
        owned_shms.clear()


def _select_pilot_days_for_gate(full_days: Sequence[str], pilot_days_override: int | None) -> tuple[str, ...]:
    base = list(_select_pilot_gate_days(full_days))
    if pilot_days_override is None:
        return tuple(base)
    if isinstance(pilot_days_override, bool) or not isinstance(pilot_days_override, int):
        raise ValueError(f"pilot_days_override 必须为整数，收到 {pilot_days_override!r}")
    target = int(pilot_days_override)
    if target < 2 or target > len(full_days):
        raise ValueError(f"pilot_days_override 必须位于 2..{len(full_days)}，收到 {pilot_days_override!r}")
    if target == len(base):
        return tuple(base)
    if target < len(base):
        pos = np.linspace(0, len(base) - 1, num=target, dtype=int)
        picked_idx = sorted(set(int(x) for x in pos))
        chosen_set = set(picked_idx)
        for j in range(len(base)):
            if len(picked_idx) >= target:
                break
            if j not in chosen_set:
                picked_idx.append(j)
                chosen_set.add(j)
        picked_idx.sort()
        return tuple(base[j] for j in picked_idx)
    picked = set(base)
    remaining = [d for d in full_days if d not in picked]
    need = target - len(picked)
    pos = np.linspace(0, len(remaining) - 1, num=need, dtype=int)
    chosen_idx = sorted(set(int(x) for x in pos))
    chosen_set = set(chosen_idx)
    for j in range(len(remaining)):
        if len(chosen_idx) >= need:
            break
        if j not in chosen_set:
            chosen_idx.append(j)
            chosen_set.add(j)
    for j in chosen_idx:
        picked.add(remaining[j])
    return tuple(d for d in full_days if d in picked)


def export_wave4_pure_causal_sidecar_market(
    *,
    market: str,
    request: Mapping[str, Any],
    out_dir: str | Path,
    mode: str = "full",
    scratch_root: str | Path | None = None,
    git_revision: str | None = None,
    export_workers: int | None = None,
    cutoffs: str = "grid18",
    pilot_days_override: int | None = None,
    second_gate_memory_gib: float | None = None,
    second_gate_days: int | None = None,
) -> dict[str, Any]:
    """仅物化波次 4 纯前向因果 `X_t` 侧车（物理零 `Y` 标签读取，`<= '2025-09-30'`）。"""
    if market not in SUPPORTED_MARKETS:
        raise ValueError(f"不支持的市场: {market!r}")
    if mode not in ("pilot_gate", "full"):
        raise ValueError(f"不支持的模式: {mode!r}")
    cutoff_mode, cutoff_indices = resolve_w4_cutoffs(cutoffs)

    configure_w4_runtime_threads(workers=1, threads_per_worker=1, pyarrow_io_threads=1)
    t0 = time.perf_counter()
    tag = market.lower()
    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    mf_out_dir = out_path / f"minute_features_w4_{tag}"
    mf_out_dir.mkdir(parents=True, exist_ok=True)

    book_path = Path(request["book_json_path"])
    identities = assert_frozen_identities(book_path, enforce_book_sha=bool(request.get("enforce_frozen_book_sha", True)))
    ast_v = scan_ast_raw_parquet_violations(Path(__file__).resolve().parent)
    if ast_v:
        raise RuntimeError(f"AST 裸读 Parquet 违规: {ast_v}")

    factors_meta = _open_native_collection("XSHE", Path(scratch_root or "/tmp") / f"w4_exp_meta_{tag}")
    full_days = calendar(factors_meta.dates)
    days = _select_pilot_days_for_gate(full_days, pilot_days_override) if mode == "pilot_gate" else full_days
    for d in days:
        dev(d)
    if mode == "full" and (len(days) != 425 or max(days) != DEV_MAX_DATE):
        raise RuntimeError(f"{market} 正式导出日历异常: {len(days)}, max={max(days)}")

    raw_ew = export_workers if export_workers is not None else request.get("export_workers")
    if raw_ew is None:
        eff_export_workers = min(W4_MAX_EXPORT_WORKERS, max(1, len(days))) if os.name == "posix" else 1
    else:
        if isinstance(raw_ew, bool) or not isinstance(raw_ew, int) or not (1 <= raw_ew <= W4_MAX_EXPORT_WORKERS):
            raise ValueError(f"export_workers 必须为 1..{W4_MAX_EXPORT_WORKERS} 的整数，收到 {raw_ew!r}")
        validate_w4_core_budget(raw_ew, 1)
        eff_export_workers = int(raw_ew)

    scratch = Path(scratch_root).resolve() if scratch_root is not None else (out_path / f"_scratch_w4_exp_{tag}")
    if scratch.exists():
        shutil.rmtree(scratch, ignore_errors=True)
    stage_pq = scratch / "staged_parquet"
    stage_pq.mkdir(parents=True, exist_ok=True)

    publisher = None
    if os.name == "posix":
        from algobench.artifact_io import ObjectPublication
        publisher = ObjectPublication.for_path(out_path)

    _log_stage_progress(f"w4_export_start(market={market},mode={mode},days={len(days)},workers={eff_export_workers})", t0)
    st = _prepare_w4_market_state(market, days, request, max_date_bound=DEV_MAX_DATE, scratch=scratch)
    try:
        n_days = len(days)
        all_codes = st["all_codes"]
        n_codes = len(all_codes)

        # 1) 写出单文件 daily_priors_w4_{xshe,xshg}.parquet
        t_dp = time.perf_counter()
        dp_tbl, dp_diag = build_w4_daily_priors_table(
            days=days,
            all_codes=all_codes,
            day_active_code_indices=st["day_active_codes"],
            feature_matrices=st["daily_w4"],
        )
        dp_stage = stage_pq / f"daily_priors_w4_{tag}.parquet"
        dp_bytes, dp_sha = write_parquet_zstd(dp_tbl, dp_stage, compression_level=6)
        _publish_staged_file(dp_stage, out_path / f"daily_priors_w4_{tag}.parquet", publisher=publisher)
        del dp_tbl
        dp_s = time.perf_counter() - t_dp

        # 2) 按日并行导出无损 float32 BSS+Zstd9 分钟侧车（worker 内按因果 [T-20, T-1] 计算 5m 成交额分位）
        t_mf = time.perf_counter()
        core_shms = st["core_shms"]
        core_specs: dict[str, tuple[tuple[int, ...], str]] = {
            "open": (st["open_1m"].shape, st["open_1m"].dtype.str),
            "close": (st["close_1m"].shape, st["close_1m"].dtype.str),
            "low": (st["low_1m"].shape, st["low_1m"].dtype.str),
            "high": (st["high_1m"].shape, st["high_1m"].dtype.str),
            "vol": (st["vol_1m"].shape, st["vol_1m"].dtype.str),
            "amt": (st["amt_1m"].shape, st["amt_1m"].dtype.str),
        }
        extra_arrays: dict[str, np.ndarray] = {
            "l1_open": st["l1_open"],
            "l1_prev_close": st["l1_prev_close"],
            "l1_limit_up": st["l1_limit_up"],
            "l1_limit_down": st["l1_limit_down"],
            "lag_amount": st["lag_amount"],
            "ind_code_idx": st["ind_code_idx"],
            "pool_idx": st["pool_idx"],
            "tail_beta_asym": st["tail_beta_asym"],
            "fut_ret_1m_bp": st["fut_ret_1m"],
        }
        exp_tasks: list[tuple[int, str, np.ndarray, np.ndarray, np.ndarray]] = []
        for di, d_str in enumerate(days):
            c_sub = st["day_active_codes"][di]
            hi = st["dev_hi"][di]
            lo_h = max(0, hi - 20)
            sub_codes = [all_codes[int(j)] for j in c_sub.tolist()]
            p_idx_d, p_w_d = compute_causal_concept_peer_weights_day(
                st["resid_ret_h"][lo_h:hi][:, c_sub],
                st["valid_trade_h"][lo_h:hi][:, c_sub],
                st["ind_code_idx"][di, c_sub],
                st["lag_amount"][di, c_sub],
                sub_codes,
            )
            exp_tasks.append((di, d_str, c_sub, p_idx_d, p_w_d))

        day_diags = export_w4_minute_sidecar_days(
            all_codes=all_codes,
            exp_tasks=exp_tasks,
            stage_dir=stage_pq,
            final_mf_dir=mf_out_dir,
            core_shms=core_shms,
            core_array_specs=core_specs,
            extra_arrays=extra_arrays,
            use_s3_pub=(publisher is not None),
            export_workers=eff_export_workers,
            output_minute_indices=cutoff_indices,
        )
        mf_s = time.perf_counter() - t_mf
        _release_parent_shms(core_shms, st)

        sample_days = sorted({days[0], days[-1], *(d for d in PILOT if d in set(days))})
        verify_diag = _verify_exported_w4_sidecar_dir(
            out_path, market, days, sample_days, cutoffs=cutoff_mode
        )

        day_diags.sort(key=lambda r: r["date"])
        total_mf_rows = sum(int(d["rows"]) for d in day_diags)
        total_mf_bytes = sum(int(d["bytes"]) for d in day_diags)
        total_lunch_nn = sum(int(d["lunch_non_null_count"]) for d in day_diags)
        if total_lunch_nn != 0:
            raise RuntimeError(f"{market} 午休隔离非零: {total_lunch_nn}")

        # 汇总各列覆盖率
        cov_by_col: dict[str, float] = {
            c: float(dp_diag["column_coverage"][c]["coverage_rate"]) for c in W4_DAILY_FEATURE_COLUMNS
        }
        for c in W4_MINUTE_ALL_FEATURE_COLUMNS:
            nn_tot = sum(int(d["col_stats"][c]["non_null"]) for d in day_diags)
            cov_by_col[c] = round(float(nn_tot) / float(max(1, total_mf_rows)), 6)

        mf_manifest_sha = sha256(
            "\n".join(f"{d['sha256']}  {d['bytes']}  {d['relative_path']}" for d in day_diags).encode("utf-8")
        ).hexdigest()
        total_wall_s = time.perf_counter() - t0
        scale = 425.0 / float(max(1, n_days))
        projected_425d_s = total_wall_s * scale if mode == "pilot_gate" else total_wall_s
        projected_425d_bytes = int((dp_bytes + total_mf_bytes) * scale) if mode == "pilot_gate" else int(dp_bytes + total_mf_bytes)
        ceiling_s = float(request.get("speed_gate_ceiling_seconds", W4_DEFAULT_SPEED_GATE_CEILING_SECONDS))
        memory_ceiling_gib = float(request.get("memory_ceiling_gib", W4_DEFAULT_MEMORY_CEILING_GIB))
        mem_gate = evaluate_w4_memory_gate(
            mode=mode,
            n_days=n_days,
            full_days=425,
            memory_ceiling_gib=memory_ceiling_gib,
            second_observed_peak_gib=second_gate_memory_gib,
            second_n_days=second_gate_days,
        )

        cutoffs_ok = bool(verify_diag.get("cutoffs_verified", verify_diag.get("grid18_cutoffs_verified", False)))
        if cutoff_mode == "cont236":
            cutoffs_ok = bool(
                cutoffs_ok
                and verify_diag.get("cont236_cutoffs_verified", False)
                and verify_diag.get("lunch_bar_count") == 0
                and verify_diag.get("closing_auction_bar_count") == 0
                and verify_diag.get("sort_order_verified", False)
            )

        summary: dict[str, Any] = {
            "schema": W4_SIDECAR_SUMMARY_SCHEMA,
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
                "relative_path": f"daily_priors_w4_{tag}.parquet",
                "sha256": dp_sha,
                "bytes": int(dp_bytes),
                "rows": int(dp_diag["rows"]),
                "columns": list(W4_DAILY_ALL_COLUMNS),
                "column_coverage": dp_diag["column_coverage"],
            },
            "minute_features": {
                "relative_dir": f"minute_features_w4_{tag}",
                "file_count": len(day_diags),
                "cutoffs": W4_CUTOFF_DISPLAY_NAMES[cutoff_mode],
                "cutoffs_mode": cutoff_mode,
                "bars_per_stock_day": len(cutoff_indices),
                "sort_order": ["code", "minute_idx"],
                "lunch_bar_count": int(verify_diag.get("lunch_bar_count", 0)),
                "closing_auction_bar_count": int(verify_diag.get("closing_auction_bar_count", 0)),
                "encoding": "float32_lossless_byte_stream_split_zstd9",
                "total_rows": int(total_mf_rows),
                "total_bytes": int(total_mf_bytes),
                "minute_files_manifest_sha256": mf_manifest_sha,
                "columns": list(W4_MINUTE_ALL_COLUMNS),
            },
            "all_10_coverage_rate": cov_by_col,
            "readback_verification": verify_diag,
            "runtime_profile": {
                "daily_priors_write_seconds": round(dp_s, 3),
                "minute_features_export_seconds": round(mf_s, 3),
                "total_wall_seconds": round(total_wall_s, 3),
                "projected_full_425d_seconds": round(projected_425d_s, 3),
                "projected_full_425d_bytes": projected_425d_bytes,
                "speed_gate_ceiling_seconds": ceiling_s,
                "export_workers": int(eff_export_workers),
                "memory_ceiling_gib": mem_gate["memory_ceiling_gib"],
                "observed_peak_gib": mem_gate["observed_peak_gib"],
                "projected_full_memory_gib": mem_gate["projected_full_memory_gib"],
                "memory_peak_source": mem_gate["peak_source"],
                "memory_extrapolation_method": mem_gate.get("extrapolation_method"),
                "memory_marginal_gib_per_day": mem_gate.get("marginal_gib_per_day"),
                "memory_gate_passed": mem_gate["memory_gate_passed"],
                "parent_vm_hwm_mb": _read_linux_vm_hwm_mb(),
            },
            "passed": bool(
                verify_diag["schema_and_types_matched"]
                and cutoffs_ok
                and verify_diag["lunch_isolation_verified"]
                and verify_diag["primary_key_unique_verified"]
                and total_lunch_nn == 0
                and max(days) <= DEV_MAX_DATE
                and mem_gate["memory_gate_passed"]
                and (projected_425d_s <= ceiling_s if mode == "pilot_gate" else n_days == 425)
            ),
        }
        assert_zero_security_codes(summary)
        _write_json_atomic(
            out_path / f"w4_sidecar_summary_{tag}.json",
            summary,
            publisher=publisher,
            stage_dir=(scratch / "tmp_sum") if publisher else None,
        )
        _log_stage_progress(
            f"w4_export_done(market={market},mode={mode},days={n_days},bytes={dp_bytes + total_mf_bytes},wall={total_wall_s:.1f}s)",
            t0,
        )
        return summary
    finally:
        _release_parent_shms(st.get("core_shms", {}), st)
        shutil.rmtree(scratch, ignore_errors=True)
