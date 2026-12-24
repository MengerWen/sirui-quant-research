"""波次 3 轨 C 核心建模引擎：物理分家（Grid18 vs ConfirmedWakeup）+ 原生 NaN 保留 + P9 按簇整组准入 + LightGBM。

核心不变量：
1. 阶段 1 标签防火墙（P7）：max(label_eval_dates) <= "2024-06-28"，oof_label_days_touched == 0；
2. 物理分家：18 个整点网格行（Grid18Model，可使用 l2_pre60s_* + l2_pre60s_valid_mask + 快照 + 桥接列）与
   盘中十档确认唤醒行（ConfirmedWakeupModel，物理剔除全部 l2_pre60s_* 列，废弃无方向裸成交额唤醒）完全独立；
3. 严苛因果标准化与缺失语义保留：绝不用同截点或当日截面统计量标准化异步唤醒行，
   fit 严格使用 nanmedian/nanstd 忽略 NaN，transform 默认保留 np.nan 交由 LightGBM 原生缺失分支处理；
4. P9 去克隆与按簇整组准入：族内仅剔除 |corr| >= 0.94 的真克隆体，废除易双杀相关好因子的单列排列 MSE，
   改用相关性连通簇/机制族整组前向时间序列验证集增量与最差子期尾部稳健性准入；
   一切逻辑严锁 day_idx < first_day_k - purge_days 且 maturity_day_idx < first_day_k - purge_days；
5. 插件列可得时钟硬闸：*_0935、w3_d130_regime_reopen_age_t1 与 *raw130* 要求 decision_at_ns >= 34_505_000_000_000，
   分钟桥接特征硬断言 bar_end_ns <= decision_at_ns 且 fut_avail_ns - 60_000_000_000 <= decision_at_ns；
6. 仅物理切片已准入列 Z[:, admitted_col_indices] 送入 LightGBM，杜绝未准入列深度 1 孤立树；
7. 未建模行业/风格日内漂移方差显式计入 resid_edge_lcb_bp 残差不确定性扣减。
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
import ctypes
from dataclasses import dataclass, field
import gc
from hashlib import sha256
import inspect
import json
import math
import multiprocessing as mp
from multiprocessing import shared_memory
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture import dev_catalog, wave_spec_schema
from research.t0_eval_fixture.dev_catalog import (
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
    validate_iso_date,
)
from research.t0_eval_fixture.eval_kernel import CausalLeakageError, eval_kernel_sha256
from research.t0_track_b.dual_market_eval_v2 import (
    EXPECTED_BOOK_SHA256,
    EXPECTED_V2_DEV_CATALOG_SHA256,
    EXPECTED_V2_KERNEL_SHA256,
    EXPECTED_V2_WAVE_SPEC_SHA256,
)
from research.t0_track_b.panel_v2_schema import (
    AUCTION_TWO_SEG_COLS,
    BASE_SNAPSHOT_V2_COLS,
    CUTOFF_L2_FEATURE_COLS,
    ETF_159_LEAD_COLS,
)
from research.t0_wave2.dual_base_synthesis_v1 import (
    LCB_95_Z,
    TRACK_C_BRIDGE_CANDIDATE_COLS,
    UNLOCK_092503_NS,
    UNLOCK_093100_NS,
    UNLOCK_093500_NS,
    compute_u2_wakeup_side_mask,
    fit_pava_block_hac_lcb,
)

WAVE3_CONTRACT_SCHEMA = "t0fp.wave3.four_track_contracts.v1.2"
SUPPORTED_WAVE3_CONTRACT_SCHEMAS = frozenset({
    "t0fp.wave3.four_track_contracts.v1.1",
    "t0fp.wave3.four_track_contracts.v1.2",
})
WARMUP_CUTOFF_DATE = "2024-06-28"
DEFAULT_PURGE_DAYS = 1
DEFAULT_MAX_INTRA_CORR = 0.94
DEFAULT_MAX_FAMILY_CORR = DEFAULT_MAX_INTRA_CORR
DEFAULT_CLUSTER_CORR_THRESHOLD = 0.65
DEFAULT_FAMILY_CLUSTER_CORR_THRESHOLD = 0.45
DEFAULT_LGBM_FEATURE_FRACTION = 0.75
DEFAULT_LGBM_LAMBDA_L2 = 10.0
DEFAULT_LGBM_NUM_BOOST_ROUND = 400
DEFAULT_LGBM_EARLY_STOPPING_ROUNDS = 40
DEFAULT_LGBM_VAL_FRAC = 0.20
MAX_ACCOUNT_CORES = 16
DEFAULT_WORKERS = 4
DEFAULT_THREADS_PER_WORKER = 4
DEFAULT_ENSEMBLE_SPECS: tuple[tuple[int, int, int], ...] = (
    (0, 15, 4),
    (101, 31, 5),
    (202, 23, 5),
)
AUTHORITATIVE_TRACK_A_GIT_REVISION = "cdc960a7877ad310eae67ffb7864aed736edb98f"
UNLOCK_093000_NS = 34_200_000_000_000
VALID_REGIME_SCOPES = frozenset({"both", "grid18_only", "wakeup_only"})
CUTOFF_L2_PREFIX = "l2_pre60s_"
L2_PRE60S_VALID_MASK_COL = "l2_pre60s_valid_mask"
UNLOCK_093505_NS = 34_505_000_000_000  # 09:35:05，在 09:35:00 基础上留足 +5s 交付安全裕度
FUTURES_BAR_LAG_STEP_NS = 60_000_000_000  # 第 mi 行期指项使用 mi-1 根 bar，其真实可得时刻为 fut_avail_ns - 60s

W3_DAILY_PREV_DAY_COLS: tuple[str, ...] = (
    "w3_d130_activity_attention_grain_t1",
    "w3_d130_capacity_float_tick_t1",
    "w3_d130_prev_path_limit_vol_t1",
    "w3_d130_prev_closeauc_conc_t1",
)
W3_DAILY_093505_LOCKED_COLS: frozenset[str] = frozenset({
    "w3_d130_regime_reopen_age_t1",
    "w3_d130_auction_imb_rev_0925",
    "w3_d130_tplusone_gainmass_0935",
    "w3_d130_etf_lead_pressure_0935",
    "w3_d130_ind_liqcommon_0935",
    "w3_d130_mkt_stress_x_stock_vol_0935",
})
W3_MINUTE_PLUGIN_FAMILY_MAP: dict[str, str] = {
    "w3_f1_ind_megacap_to_small_spillover_5m_loo_bp": "cross_stock_sector_lead_lag_spillover_matrix_loo",
    "w3_f1_concept_corr_cluster_spillover_5m_loo_bp": "cross_stock_sector_lead_lag_spillover_matrix_loo",
    "w3_f1_sector_smallcap_catchup_gap_15m_loo_bp": "cross_stock_sector_lead_lag_spillover_matrix_loo",
    "w3_f2_active_flow_persistence_15m_vs_pulse": "multi_cutoff_parent_order_persistence_vs_pulse",
    "w3_f2_signed_run_consistency_5m_vs_1m_pulse": "multi_cutoff_parent_order_persistence_vs_pulse",
    "w3_f2_cutoff_intensity_persistence_vs_pulse": "multi_cutoff_parent_order_persistence_vs_pulse",
    "w3_f3_shock_wick_replenishment_resilience_3m": "post_shock_15s_60s_book_replenishment_resilience",
    "w3_f3_post_shock_vol_absorption_elasticity_5m": "post_shock_15s_60s_book_replenishment_resilience",
    "w3_f3_volume_recovery_vs_price_decay_5m": "post_shock_15s_60s_book_replenishment_resilience",
    "w3_f4_intraday_vol_regime_reversal_interaction": "market_crash_squeeze_vol_regime_interactions",
    "w3_f4_mkt_crash_beta_overshoot_5m_bp": "market_crash_squeeze_vol_regime_interactions",
    "w3_f4_limit_squeeze_vol_hazard": "market_crash_squeeze_vol_regime_interactions",
}
W3_MINUTE_PLUGIN_COLS: tuple[str, ...] = tuple(W3_MINUTE_PLUGIN_FAMILY_MAP.keys())


def validate_core_budget(
    workers: int,
    threads_per_worker: int,
    *,
    max_cores: int = MAX_ACCOUNT_CORES,
) -> tuple[int, int]:
    """Fail-closed 校验 1 <= workers * threads_per_worker <= max_cores（默认硬锁 16 核）。"""
    if isinstance(workers, bool) or isinstance(threads_per_worker, bool):
        raise ValueError("workers 与 threads_per_worker 必须为整数，不能为布尔值")
    w = int(workers)
    tpw = int(threads_per_worker)
    cap = int(max_cores)
    if cap < 1:
        raise ValueError(f"max_cores 必须 >= 1，收到 {max_cores!r}")
    if w < 1 or tpw < 1 or w * tpw > cap:
        raise ValueError(
            f"核心预算违约：要求 1 <= workers * threads_per_worker <= {cap}，"
            f"实得 workers={w}, threads_per_worker={tpw} (total={w * tpw})"
        )
    return w, tpw


def _disable_thp_for_process() -> None:
    """仅对当前进程树禁用 Linux THP，规避 NumPy 2.x >=2MiB MADV_HUGEPAGE 撞上宿主机同步压缩。"""
    if os.name != "posix" or not sys.platform.startswith("linux"):
        return
    try:
        ctypes.CDLL("libc.so.6").prctl(41, 1, 0, 0, 0)  # PR_SET_THP_DISABLE
    except Exception:
        pass


def _malloc_trim_os() -> None:
    """在 Linux glibc 上显式归还已释放堆页至操作系统，抑制长期运行 RSS 虚高与 THP 碎片。"""
    if os.name != "posix" or not sys.platform.startswith("linux"):
        return
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def configure_worker_thread_env(
    threads_per_worker: int,
    *,
    max_cores: int = MAX_ACCOUNT_CORES,
) -> dict[str, str]:
    """为主进程或 worker 进程显式配置 OpenMP/BLAS/PyArrow 线程环境变量并禁用进程级 THP。"""
    _disable_thp_for_process()
    _, tpw = validate_core_budget(1, threads_per_worker, max_cores=max_cores)
    applied = {
        "OMP_NUM_THREADS": str(tpw),
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "VECLIB_MAXIMUM_THREADS": "1",
        "OMP_WAIT_POLICY": "PASSIVE",
        "GOMP_SPINCOUNT": "0",
    }
    for k, v in applied.items():
        os.environ[k] = v
    try:
        from threadpoolctl import threadpool_limits

        threadpool_limits(limits=1, user_api="blas")
        threadpool_limits(limits=tpw, user_api="openmp")
    except Exception:
        pass
    try:
        import pyarrow as _pa

        _pa.set_cpu_count(1)
        _pa.set_io_thread_count(2)
    except Exception:
        pass
    return applied


def resolve_fold_mp_start_method(
    platform_name: str | None = None,
    available_methods: Sequence[str] | None = None,
) -> str:
    """选择禁止 POSIX 'fork' 的折级多进程启动方式（Linux 优先 forkserver，其他/回退 spawn）。"""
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
    if method == "fork":
        raise RuntimeError("严禁使用 POSIX 'fork' 上下文以防 PyArrow/OpenMP 死锁")
    return method


def get_safe_fold_mp_context(platform_name: str | None = None) -> mp.context.BaseContext:
    """返回经硬断言禁止 'fork' 的安全 multiprocessing 上下文。"""
    method = resolve_fold_mp_start_method(platform_name=platform_name)
    ctx = mp.get_context(method)
    actual = ctx.get_start_method()
    if actual not in ("forkserver", "spawn"):
        raise RuntimeError(f"非法多进程上下文 {actual!r}，仅允许 ('forkserver', 'spawn')")
    if actual == "forkserver" and hasattr(ctx, "set_forkserver_preload"):
        try:
            ctx.set_forkserver_preload([])
        except Exception:
            pass
    return ctx


_SHM_SUPPORTS_TRACK = "track" in inspect.signature(shared_memory.SharedMemory.__init__).parameters


def _open_shm_readonly(name: str) -> shared_memory.SharedMemory:
    """在 worker 中以不接管生命周期的方式挂载父进程创建的 SharedMemory。"""
    if _SHM_SUPPORTS_TRACK:
        return shared_memory.SharedMemory(name=name, track=False)
    shm = shared_memory.SharedMemory(name=name)
    if os.name == "posix":
        try:
            from multiprocessing import resource_tracker

            resource_tracker.unregister(shm._name, "shared_memory")  # type: ignore[attr-defined]
        except Exception:
            pass
    return shm


class _SharedArrayPool:
    """父进程托管的零拷贝只读 SharedMemory 池，确保正常与异常路径均严格 close + unlink。"""

    def __init__(self, *, copy_chunk_bytes: int = 16 * 1024 * 1024) -> None:
        self._copy_chunk_bytes = max(1024 * 1024, int(copy_chunk_bytes))
        self._shms: list[shared_memory.SharedMemory] = []
        self._shms_by_key: dict[str, shared_memory.SharedMemory] = {}
        self.specs: dict[str, tuple[str, tuple[int, ...], str]] = {}
        self.created_names: list[str] = []

    def get_shm(self, key: str) -> shared_memory.SharedMemory | None:
        return self._shms_by_key.get(str(key))

    def allocate_empty(
        self,
        key: str,
        shape: tuple[int, ...],
        dtype: Any,
    ) -> tuple[shared_memory.SharedMemory, tuple[str, tuple[int, ...], str]]:
        dt = np.dtype(dtype)
        if dt.hasobject:
            raise TypeError(f"SharedMemory 不支持 object dtype 数组: key={key!r}")
        shp = tuple(int(s) for s in shape)
        n_elem = 1
        for dim in shp:
            n_elem *= dim
        nbytes = int(n_elem * dt.itemsize)
        shm = shared_memory.SharedMemory(create=True, size=max(1, nbytes))
        self._shms.append(shm)
        self._shms_by_key[str(key)] = shm
        self.created_names.append(shm.name)
        spec = (shm.name, shp, dt.str)
        self.specs[key] = spec
        return shm, spec

    def put(self, key: str, arr: np.ndarray) -> tuple[str, tuple[int, ...], str]:
        src = np.asarray(arr)
        if src.dtype.hasobject:
            raise TypeError(f"SharedMemory 不支持 object dtype 数组: key={key!r}")
        shape = tuple(int(s) for s in src.shape)
        dt_str = src.dtype.str
        nbytes = int(src.nbytes)
        shm = shared_memory.SharedMemory(create=True, size=max(1, nbytes))
        self._shms.append(shm)
        self._shms_by_key[str(key)] = shm
        self.created_names.append(shm.name)
        if nbytes > 0:
            view = np.ndarray(shape, dtype=src.dtype, buffer=shm.buf)
            try:
                if src.ndim >= 1 and shape[0] > 0:
                    row_bytes = max(1, nbytes // shape[0])
                    step = max(1, self._copy_chunk_bytes // row_bytes)
                    if step >= shape[0]:
                        view[...] = src
                    else:
                        for start in range(0, shape[0], step):
                            end = min(shape[0], start + step)
                            view[start:end] = src[start:end]
                else:
                    view[...] = src
            finally:
                del view
        spec = (shm.name, shape, dt_str)
        self.specs[key] = spec
        return spec

    def close_and_unlink_all(self) -> None:
        for shm in self._shms:
            try:
                shm.close()
            except Exception:
                pass
            try:
                shm.unlink()
            except FileNotFoundError:
                pass
            except Exception:
                pass
        self._shms.clear()
        self._shms_by_key.clear()

    def __enter__(self) -> _SharedArrayPool:
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.close_and_unlink_all()


def default_unlock_clock_ns(col: str) -> int:
    """按列名硬编码可得时钟下界；*_0935、w3_d130_regime_reopen_age_t1 及 *raw130* 一律锁死 09:35:05。"""
    name = str(col).strip()
    if name in W3_DAILY_093505_LOCKED_COLS or name.endswith("_0935") or ("raw130" in name.lower()):
        return UNLOCK_093505_NS
    return 0


def resolve_scale_adaptive_lgb_reg(
    n_samples: int,
    *,
    base_min_data_in_leaf: int = 25,
    base_lambda_l2: float = DEFAULT_LGBM_LAMBDA_L2,
) -> tuple[int, float, int]:
    """按训练样本量自适应定标 (min_data_in_leaf, lambda_l2, max_bin)。

    - n_samples >= 100_000: min_data_in_leaf in [500, 5000] (~0.1% * n),
      lambda_l2 in [100.0, 1000.0] (~0.2 * min_data_in_leaf);
    - n_samples < 100_000: 平滑小样本回退，兼容微型单测;
    - max_bin: n_samples >= 2000 恢复标准 255，微型样本保持 63。
    """
    n = int(n_samples)
    if n >= 100_000:
        eff_min_leaf = max(500, min(5000, int(0.001 * n)))
        eff_lambda_l2 = max(100.0, min(1000.0, 0.2 * float(eff_min_leaf)))
    else:
        eff_min_leaf = min(int(base_min_data_in_leaf), max(5, n // 20))
        eff_lambda_l2 = float(base_lambda_l2)
    eff_max_bin = 255 if n >= 2000 else 63
    return int(eff_min_leaf), float(eff_lambda_l2), int(eff_max_bin)


def load_authoritative_unlock_manifest(
    manifest_path: str | Path,
    *,
    expected_git_revision: str = AUTHORITATIVE_TRACK_A_GIT_REVISION,
    overrides: Mapping[str, int] | None = None,
) -> tuple[dict[str, int], dict[str, Any]]:
    """读取轨 A column_unlock_manifest.json 作为权威列级解锁时钟（含 Opus 接缝 2 约定）。"""
    p = Path(manifest_path)
    doc = json.loads(p.read_text(encoding="utf-8"))
    actual_rev = str(doc.get("git_revision", "")).strip()
    if expected_git_revision and actual_rev != expected_git_revision:
        raise ValueError(
            f"column_unlock_manifest.json git_revision 不符: {actual_rev!r} != {expected_git_revision!r}"
        )
    raw_map = doc.get("column_unlock_ns_map")
    if not isinstance(raw_map, Mapping) or not raw_map:
        raise ValueError("column_unlock_manifest.json 缺少非空 column_unlock_ns_map")
    unlock_map: dict[str, int] = {str(k).strip(): int(v) for k, v in raw_map.items()}
    # 校验原清单 09:35:05 关键锁与三档计数
    if unlock_map.get("w3_d130_auction_imb_rev_0925") != UNLOCK_093505_NS:
        raise ValueError(
            "column_unlock_manifest.json 中 w3_d130_auction_imb_rev_0925 必须锁死在 09:35:05"
        )
    raw_counts = {
        "unlock_prev_day": sum(1 for v in unlock_map.values() if v == 0),
        "unlock_09_30_00": sum(1 for v in unlock_map.values() if v == UNLOCK_093000_NS),
        "unlock_09_35_05": sum(1 for v in unlock_map.values() if v == UNLOCK_093505_NS),
    }
    if raw_counts["unlock_prev_day"] < 55 or raw_counts["unlock_09_30_00"] < 11 or raw_counts["unlock_09_35_05"] != 25:
        raise ValueError(f"column_unlock_manifest.json 解锁档位计数异常: {raw_counts}")

    # Opus 接缝约定 2：将 overnight_gap_barra_resid_bp 设为 09:30:00 (34_200_000_000_000 ns)
    unlock_map["overnight_gap_barra_resid_bp"] = UNLOCK_093000_NS
    if overrides:
        for k, v in overrides.items():
            unlock_map[str(k).strip()] = int(v)
    if unlock_map.get("w3_d130_auction_imb_rev_0925") != UNLOCK_093505_NS:
        raise ValueError("overrides 不得放宽 w3_d130_auction_imb_rev_0925 的 09:35:05 锁定")

    meta = {
        "manifest_sha256": file_sha256(p),
        "git_revision": actual_rev,
        "column_count": len(unlock_map),
        "raw_manifest_tier_counts": raw_counts,
        "effective_tier_counts": {
            "unlock_prev_day": sum(1 for v in unlock_map.values() if v == 0),
            "unlock_09_30_00": sum(1 for v in unlock_map.values() if v == UNLOCK_093000_NS),
            "unlock_09_35_05": sum(1 for v in unlock_map.values() if v == UNLOCK_093505_NS),
        },
        "overnight_gap_override_ns": UNLOCK_093000_NS,
    }
    assert_zero_security_codes(meta)
    return unlock_map, meta


def assert_minute_bridge_clock_gate(
    *,
    decision_at_ns: np.ndarray,
    bar_end_ns: np.ndarray,
    fut_avail_ns: np.ndarray | None = None,
    futures_lag_step_ns: int = FUTURES_BAR_LAG_STEP_NS,
) -> dict[str, Any]:
    """分钟桥接特征可得时钟硬闸：bar_end_ns <= decision_at_ns 且 fut_avail_ns - 60s <= decision_at_ns。"""
    dec = np.asarray(decision_at_ns, dtype=np.int64)
    bar_end = np.asarray(bar_end_ns, dtype=np.int64)
    if dec.ndim != 1 or bar_end.ndim != 1 or len(dec) != len(bar_end):
        raise ValueError("decision_at_ns 与 bar_end_ns 必须为等长一维整数数组")
    n = len(dec)
    if n == 0:
        return {
            "checked_rows": 0,
            "max_bar_end_minus_dec_ns": 0,
            "futures_checked": fut_avail_ns is not None,
            "max_fut_eff_avail_minus_dec_ns": None,
            "passed": True,
        }

    bar_diff = bar_end - dec
    bad_bar = np.flatnonzero(bar_diff > 0)
    if len(bad_bar):
        i = int(bad_bar[0])
        raise CausalLeakageError(
            f"分钟特征时钟硬闸拦截：row={i} bar_end_ns={int(bar_end[i])} > decision_at_ns={int(dec[i])}"
        )

    max_fut_diff: int | None = None
    if fut_avail_ns is not None:
        fut = np.asarray(fut_avail_ns, dtype=np.int64)
        if fut.ndim != 1 or len(fut) != n:
            raise ValueError("fut_avail_ns 必须与 decision_at_ns 等长")
        eff_fut = fut - int(futures_lag_step_ns)
        fut_diff = eff_fut - dec
        bad_fut = np.flatnonzero(fut_diff > 0)
        if len(bad_fut):
            i = int(bad_fut[0])
            raise CausalLeakageError(
                f"期指分钟特征时钟硬闸拦截：row={i} fut_avail_ns-60s={int(eff_fut[i])} > decision_at_ns={int(dec[i])}"
            )
        max_fut_diff = int(np.max(fut_diff))

    return {
        "checked_rows": int(n),
        "max_bar_end_minus_dec_ns": int(np.max(bar_diff)),
        "futures_checked": fut_avail_ns is not None,
        "max_fut_eff_avail_minus_dec_ns": max_fut_diff,
        "passed": True,
    }


def assert_phase1_warmup_label_firewall(
    label_dates: Sequence[str] | np.ndarray,
    *,
    cutoff_date: str = WARMUP_CUTOFF_DATE,
) -> dict[str, Any]:
    """阶段 1 预热期标签硬防火墙（P7）：硬断言所有标签评估日期 <= 2024-06-28。"""
    cutoff = validate_iso_date(str(cutoff_date))
    raw_list = [str(d).strip()[:10] for d in label_dates]
    if not raw_list:
        raise ValueError("label_dates 不能为空")
    uniq = sorted({validate_iso_date(d) for d in raw_list})
    max_d = uniq[-1]
    if max_d > cutoff:
        raise CausalLeakageError(
            f"阶段 1 预热期标签防火墙拦截：max_label_date={max_d} > {cutoff}，严禁触碰 OOF 标签"
        )
    digest = sha256("\n".join(uniq).encode("utf-8")).hexdigest()
    return {
        "warmup_cutoff_date": cutoff,
        "first_label_date": uniq[0],
        "max_label_date": max_d,
        "n_unique_label_days": len(uniq),
        "oof_label_days_touched": 0,
        "warmup_dates_sha256": digest,
    }


def verify_wave3_frozen_contracts(
    contracts_json_path: str | Path,
    book_json_path: str | Path,
    *,
    extra_ast_scan_paths: Sequence[str | Path] = (),
) -> tuple[dict[str, Any], dict[str, Any]]:
    """核验波次 3 四轨总契约 v1.1、四个冻结文件 SHA-256 及全包 AST 零裸读 Parquet。"""
    k_sha = eval_kernel_sha256()
    if k_sha != EXPECTED_V2_KERNEL_SHA256:
        raise RuntimeError(f"eval_kernel.py SHA-256 漂移: {k_sha} != {EXPECTED_V2_KERNEL_SHA256}")
    c_sha = file_sha256(Path(dev_catalog.__file__).resolve())
    if c_sha != EXPECTED_V2_DEV_CATALOG_SHA256:
        raise RuntimeError(f"dev_catalog.py SHA-256 漂移: {c_sha} != {EXPECTED_V2_DEV_CATALOG_SHA256}")
    w_sha = file_sha256(Path(wave_spec_schema.__file__).resolve())
    if w_sha != EXPECTED_V2_WAVE_SPEC_SHA256:
        raise RuntimeError(f"wave_spec_schema.py SHA-256 漂移: {w_sha} != {EXPECTED_V2_WAVE_SPEC_SHA256}")

    book_p = Path(book_json_path).resolve()
    b_sha = file_sha256(book_p)
    if b_sha != EXPECTED_BOOK_SHA256:
        raise RuntimeError(f"book.json SHA-256 漂移: {b_sha} != {EXPECTED_BOOK_SHA256}")

    contract_p = Path(contracts_json_path).resolve()
    contract_doc = json.loads(contract_p.read_text(encoding="utf-8"))
    actual_schema = str(contract_doc.get("schema", ""))
    if actual_schema not in SUPPORTED_WAVE3_CONTRACT_SCHEMAS:
        raise ValueError(
            f"波次 3 契约 schema 不符: {actual_schema!r} not in {sorted(SUPPORTED_WAVE3_CONTRACT_SCHEMAS)!r}"
        )
    fi = contract_doc.get("frozen_invariants", {})
    if fi.get("frozen_eval_kernel_sha256") != EXPECTED_V2_KERNEL_SHA256:
        raise ValueError("波次 3 契约 frozen_eval_kernel_sha256 与冻结内核不一致")
    if fi.get("frozen_dev_catalog_sha256") != EXPECTED_V2_DEV_CATALOG_SHA256:
        raise ValueError("波次 3 契约 frozen_dev_catalog_sha256 与冻结二极管不一致")
    if fi.get("frozen_wave_spec_schema_sha256") != EXPECTED_V2_WAVE_SPEC_SHA256:
        raise ValueError("波次 3 契约 frozen_wave_spec_schema_sha256 与冻结规格检查器不一致")
    if fi.get("warmup_cutoff_date") != WARMUP_CUTOFF_DATE:
        raise ValueError("波次 3 契约 warmup_cutoff_date 不符")

    # AST 零裸读 Parquet 扫描（覆盖冻结夹具、轨 B、波次 2、波次 3 轨 C 及额外脚本）
    w3_dir = Path(__file__).resolve().parent
    research_dir = w3_dir.parent
    scan_targets = [
        research_dir / "t0_eval_fixture",
        research_dir / "t0_track_b",
        research_dir / "t0_wave2",
        w3_dir,
        *(Path(p) for p in extra_ast_scan_paths),
    ]
    violations: list[dict[str, Any]] = []
    for target in scan_targets:
        t_res = Path(target).resolve()
        if t_res.is_file():
            violations.extend(
                scan_source_for_raw_parquet_violations(
                    t_res.read_text(encoding="utf-8"),
                    rel_path=t_res.name,
                )
            )
        elif t_res.is_dir():
            violations.extend(scan_ast_raw_parquet_violations(t_res))
    if violations:
        raise RuntimeError(f"检测到绕过 DevSealedCatalog 的裸 Parquet 调用: {violations}")

    summary = {
        "schema": actual_schema,
        "contracts_json_sha256": file_sha256(contract_p),
        "frozen_eval_kernel_sha256": k_sha,
        "frozen_dev_catalog_sha256": c_sha,
        "frozen_wave_spec_schema_sha256": w_sha,
        "frozen_book_json_sha256": b_sha,
        "warmup_cutoff_date": WARMUP_CUTOFF_DATE,
        "ast_raw_parquet_violations": 0,
        "verified": True,
    }
    assert_zero_security_codes(summary)
    return contract_doc, summary


# =============================================================================
# 一、动态特征插件注册表（PanelRow v2 + 波次 2/3 轨 A 桥接列 + 物理体制隔离）
# =============================================================================

@dataclass(frozen=True)
class FeatureSpec:
    name: str
    family: str
    regime_scope: str = "both"  # "both" | "grid18_only" | "wakeup_only"
    unlock_clock_ns: int = 0
    is_cutoff_l2: bool = False
    source_tag: str = "panel_v2"

    def __post_init__(self) -> None:
        if self.regime_scope not in VALID_REGIME_SCOPES:
            raise ValueError(f"非法 regime_scope: {self.regime_scope!r}")
        if self.name.startswith(CUTOFF_L2_PREFIX):
            if not self.is_cutoff_l2 or self.regime_scope != "grid18_only":
                raise ValueError(
                    f"l2_pre60s_* 列 {self.name!r} 必须强制标为 is_cutoff_l2=True 且 regime_scope='grid18_only'"
                )


class FeaturePluginRegistry:
    """动态特征插件注册表，强制约束 Grid18 与 ConfirmedWakeup 物理列隔离。"""

    def __init__(self) -> None:
        self._specs: dict[str, FeatureSpec] = {}
        self._authoritative_unlock_map: dict[str, int] | None = None
        self._strict_authoritative_unlock: bool = False

    def set_authoritative_unlock_map(
        self,
        unlock_map: Mapping[str, int],
        *,
        strict: bool = True,
    ) -> None:
        """注入轨 A 权威列级解锁时钟映射（覆盖泛 *raw130* 默认后缀，strict=True 遇未登记列即报错）。"""
        cleaned = {str(k).strip(): int(v) for k, v in unlock_map.items()}
        self._authoritative_unlock_map = cleaned
        self._strict_authoritative_unlock = bool(strict)
        for col, spec in list(self._specs.items()):
            if col in cleaned:
                self._specs[col] = FeatureSpec(
                    name=spec.name,
                    family=spec.family,
                    regime_scope=spec.regime_scope,
                    unlock_clock_ns=cleaned[col],
                    is_cutoff_l2=spec.is_cutoff_l2,
                    source_tag=spec.source_tag,
                )

    def register_plugin_column(
        self,
        name: str,
        *,
        family: str,
        regime_scope: str = "both",
        unlock_clock_ns: int = 0,
        is_cutoff_l2: bool = False,
        source_tag: str = "plugin",
        overwrite: bool = False,
    ) -> FeatureSpec:
        col = str(name).strip()
        if not col:
            raise ValueError("特征列名不能为空")
        eff_l2 = bool(is_cutoff_l2 or col.startswith(CUTOFF_L2_PREFIX))
        eff_scope = "grid18_only" if eff_l2 else str(regime_scope)
        if self._authoritative_unlock_map is not None and col in self._authoritative_unlock_map:
            eff_unlock = int(self._authoritative_unlock_map[col])
        else:
            # 未受权威清单覆盖的动态插件列受 fail-closed 默认解锁时钟约束
            eff_unlock = max(int(unlock_clock_ns), default_unlock_clock_ns(col))
        spec = FeatureSpec(
            name=col,
            family=str(family),
            regime_scope=eff_scope,
            unlock_clock_ns=eff_unlock,
            is_cutoff_l2=eff_l2,
            source_tag=str(source_tag),
        )
        if col in self._specs and not overwrite:
            if self._specs[col] == spec:
                return self._specs[col]
            raise ValueError(f"重复注册特征列 {col!r}（且规格冲突）")
        self._specs[col] = spec
        return spec

    def register_plugin_columns(
        self,
        columns: Sequence[str],
        *,
        family: str,
        regime_scope: str = "both",
        unlock_clock_ns: int = 0,
        is_cutoff_l2: bool = False,
        source_tag: str = "plugin",
        overwrite: bool = False,
    ) -> list[FeatureSpec]:
        return [
            self.register_plugin_column(
                c,
                family=family,
                regime_scope=regime_scope,
                unlock_clock_ns=unlock_clock_ns,
                is_cutoff_l2=is_cutoff_l2,
                source_tag=source_tag,
                overwrite=overwrite,
            )
            for c in columns
        ]

    def get(self, name: str) -> FeatureSpec | None:
        return self._specs.get(name)

    def all_names(self) -> tuple[str, ...]:
        return tuple(self._specs.keys())

    def family_of(self, name: str) -> str:
        spec = self._specs.get(name)
        if spec is not None:
            return spec.family
        if name.startswith(CUTOFF_L2_PREFIX):
            return "cutoff_l2"
        return "plugin_misc"

    def unlock_clock_of(self, name: str) -> int:
        if self._authoritative_unlock_map is not None:
            if name in self._authoritative_unlock_map:
                return int(self._authoritative_unlock_map[name])
            spec = self._specs.get(name)
            if spec is not None:
                return int(spec.unlock_clock_ns)
            if self._strict_authoritative_unlock:
                raise CausalLeakageError(f"strict 权威解锁时钟模式拒绝未登记列: {name!r}")
        spec = self._specs.get(name)
        reg_clk = spec.unlock_clock_ns if spec is not None else 0
        return max(int(reg_clk), default_unlock_clock_ns(name))

    def apply_unlock_clock_gate(
        self,
        X: np.ndarray,
        feature_names: Sequence[str],
        *,
        decision_at_ns: np.ndarray,
        copy: bool = True,
    ) -> tuple[np.ndarray, dict[str, int]]:
        """按每列 unlock_clock_ns 执行硬闸：凡 decision_at_ns < unlock_ns 的单元格一律置为 np.nan。"""
        base_dt = np.float32 if np.asarray(X).dtype == np.float32 else np.float64
        X_arr = np.array(X, dtype=base_dt, copy=True) if copy else np.asarray(X, dtype=base_dt)
        if X_arr.ndim != 2:
            raise ValueError(f"X 必须为二维矩阵，当前 ndim={X_arr.ndim}")
        names = [str(c) for c in feature_names]
        if X_arr.shape[1] != len(names):
            raise ValueError(f"特征列数不匹配: {X_arr.shape[1]} != {len(names)}")
        dec = np.asarray(decision_at_ns, dtype=np.int64)
        if dec.ndim != 1 or len(dec) != X_arr.shape[0]:
            raise ValueError("decision_at_ns 必须与 X 行数一致的一维整数数组")

        masked_counts: dict[str, int] = {}
        for j, col in enumerate(names):
            u_ns = self.unlock_clock_of(col)
            if u_ns <= 0:
                continue
            lock_mask = dec < u_ns
            n_lock = int(np.count_nonzero(lock_mask))
            if n_lock > 0:
                X_arr[lock_mask, j] = np.nan
                masked_counts[col] = n_lock
        return X_arr, masked_counts

    def select_columns_for_regime(
        self,
        available_cols: Sequence[str],
        regime: str,
    ) -> list[str]:
        """按运行体制物理筛选特征列；confirmed_wakeup 硬剔除一切 l2_pre60s_* 与 grid18_only 列。"""
        if regime not in ("grid18", "confirmed_wakeup"):
            raise ValueError(f"未知体制: {regime!r}")
        out: list[str] = []
        seen: set[str] = set()
        for c in available_cols:
            if c in seen:
                continue
            seen.add(c)
            is_l2_pref = c.startswith(CUTOFF_L2_PREFIX)
            spec = self._specs.get(c)
            if regime == "confirmed_wakeup":
                if is_l2_pref:
                    continue
                if spec is not None and (spec.is_cutoff_l2 or spec.regime_scope == "grid18_only"):
                    continue
                out.append(c)
            else:
                if spec is not None and spec.regime_scope == "wakeup_only":
                    continue
                out.append(c)
        if regime == "confirmed_wakeup":
            leaked = [c for c in out if c.startswith(CUTOFF_L2_PREFIX)]
            if leaked:
                raise RuntimeError(f"ConfirmedWakeup 列隔离违约：残留 l2_pre60s_* 列 {leaked}")
        return out


def _classify_base_snap_family(col: str) -> str:
    if col.startswith(("snap_l1_", "snap_l3_", "snap_l5_", "snap_l10_")):
        return "l10_imbalance"
    if col.startswith(("snap_book_slope_", "snap_total_qty_overhang")):
        return "book_slope_depth"
    if col.startswith(("snap_microprice_", "snap_spread_")):
        return "spread_micro"
    if col.startswith("snap_flow_signed_"):
        return "order_flow"
    if col.startswith("dist_to_limit_"):
        return "limit_distance"
    return "intraday_returns"


def _classify_bridge_family_and_unlock(col: str) -> tuple[str, int]:
    if col == "overnight_gap_barra_resid_bp":
        return "bridge_daily_gap", UNLOCK_093100_NS
    if col in ("g2_28col_auction_imbalance_orth_prior", "g2_28col_auction_revision_2seg_prior"):
        return "bridge_daily_auction", UNLOCK_092503_NS
    if col in (
        "g2_28col_tplusone_gainmass_overhang",
        "szse344_dir_taker_sweep_minus_maker_prior",
        "szse344_dir_cancel_phase_impact_prior",
        "surprise_szse344_vs_trait20d",
        "morning_szse344_prior_score_raw",
        "morning_szse344_prior_score_decayed",
    ):
        return "bridge_daily_0935", UNLOCK_093500_NS
    if col in ("trait20d_szse344_quantile_mean", "g2_28col_prev_closeauc_resid_prior"):
        return "bridge_daily_prevday", 0
    if col == "fut_ic_im_beta_matched_lead_3m_plus5s_bp":
        return "bridge_futures_lead", 0
    return "bridge_minute_stock", 0


def build_default_feature_registry() -> FeaturePluginRegistry:
    """构建预注册 PanelRow v2 全列 + Wave 2/3 桥接列及 L2 valid_mask 的默认注册表。"""
    reg = FeaturePluginRegistry()
    for c in BASE_SNAPSHOT_V2_COLS:
        reg.register_plugin_column(c, family=_classify_base_snap_family(c), regime_scope="both", source_tag="panel_v2")
    for c in AUCTION_TWO_SEG_COLS:
        reg.register_plugin_column(c, family="auction_two_seg", regime_scope="both", source_tag="panel_v2")
    for c in ETF_159_LEAD_COLS:
        reg.register_plugin_column(c, family="etf_lead", regime_scope="both", source_tag="panel_v2")
    for c in CUTOFF_L2_FEATURE_COLS:
        reg.register_plugin_column(
            c,
            family="cutoff_l2",
            regime_scope="grid18_only",
            is_cutoff_l2=True,
            source_tag="cutoff_l2",
        )
    reg.register_plugin_column(
        L2_PRE60S_VALID_MASK_COL,
        family="cutoff_l2_valid_mask",
        regime_scope="grid18_only",
        is_cutoff_l2=True,
        source_tag="cutoff_l2",
    )
    for c in TRACK_C_BRIDGE_CANDIDATE_COLS:
        fam, ulk = _classify_bridge_family_and_unlock(c)
        reg.register_plugin_column(c, family=fam, regime_scope="both", unlock_clock_ns=ulk, source_tag="wave2_bridge")
    for c in W3_DAILY_PREV_DAY_COLS:
        reg.register_plugin_column(c, family="w3_d130_prev_day", regime_scope="both", unlock_clock_ns=0, source_tag="wave3_track_a")
    for c in sorted(W3_DAILY_093505_LOCKED_COLS):
        reg.register_plugin_column(
            c,
            family="w3_d130_0935",
            regime_scope="both",
            unlock_clock_ns=UNLOCK_093505_NS,
            source_tag="wave3_track_a",
        )
    for c in W3_MINUTE_PLUGIN_COLS:
        reg.register_plugin_column(
            c,
            family=W3_MINUTE_PLUGIN_FAMILY_MAP[c],
            regime_scope="both",
            unlock_clock_ns=0,
            source_tag="wave3_track_a",
        )
    return reg


def join_and_gate_panel_features(
    *,
    X_base: np.ndarray,
    base_feature_names: Sequence[str],
    decision_at_ns: np.ndarray,
    registry: FeaturePluginRegistry | None = None,
    daily_prior_X: np.ndarray | None = None,
    daily_prior_names: Sequence[str] = (),
    minute_X: np.ndarray | None = None,
    minute_names: Sequence[str] = (),
    bar_end_ns: np.ndarray | None = None,
    fut_avail_ns: np.ndarray | None = None,
) -> tuple[np.ndarray, list[str], dict[str, Any]]:
    """拼接基础面板、日频先验与分钟桥接特征，并强制通过 unlock_ns 与分钟/期指可得时钟硬闸。"""
    reg = registry if registry is not None else build_default_feature_registry()
    dec = np.asarray(decision_at_ns, dtype=np.int64)
    Xb = np.asarray(X_base, dtype=np.float64)
    if Xb.ndim != 2:
        raise ValueError(f"X_base 必须为二维矩阵，当前 ndim={Xb.ndim}")
    n = Xb.shape[0]
    b_names = [str(c) for c in base_feature_names]
    if Xb.shape[1] != len(b_names):
        raise ValueError("base_feature_names 与 X_base 列数不一致")
    if dec.ndim != 1 or len(dec) != n:
        raise ValueError("decision_at_ns 必须与 X_base 行数一致")

    blocks: list[np.ndarray] = [Xb]
    all_names: list[str] = list(b_names)

    if daily_prior_X is not None:
        Xd = np.asarray(daily_prior_X, dtype=np.float64)
        d_names = [str(c) for c in daily_prior_names]
        if Xd.ndim != 2 or Xd.shape[0] != n or Xd.shape[1] != len(d_names):
            raise ValueError("daily_prior_X / daily_prior_names 维度与 X_base 不匹配")
        blocks.append(Xd)
        all_names.extend(d_names)

    minute_clock_audit: dict[str, Any] | None = None
    if minute_X is not None or bar_end_ns is not None or fut_avail_ns is not None:
        if minute_X is not None and bar_end_ns is None:
            raise CausalLeakageError("拼接分钟桥接特征时必须提供 bar_end_ns 以校验可得时钟硬闸")
        if bar_end_ns is not None:
            minute_clock_audit = assert_minute_bridge_clock_gate(
                decision_at_ns=dec,
                bar_end_ns=bar_end_ns,
                fut_avail_ns=fut_avail_ns,
            )
    if minute_X is not None:
        Xm = np.asarray(minute_X, dtype=np.float64)
        m_names = [str(c) for c in minute_names]
        if Xm.ndim != 2 or Xm.shape[0] != n or Xm.shape[1] != len(m_names):
            raise ValueError("minute_X / minute_names 维度与 X_base 不匹配")
        blocks.append(Xm)
        all_names.extend(m_names)

    if len(set(all_names)) != len(all_names):
        raise ValueError("拼接面板特征存在重复列名")

    X_cat = blocks[0] if len(blocks) == 1 else np.hstack(blocks)
    X_gated, masked_counts = reg.apply_unlock_clock_gate(X_cat, all_names, decision_at_ns=dec, copy=True)
    return X_gated, all_names, {
        "n_rows": int(n),
        "n_cols": len(all_names),
        "unlock_gate_masked_counts": masked_counts,
        "minute_clock_audit": minute_clock_audit,
    }


# =============================================================================
# 二、盘口确认唤醒过滤（废弃无方向裸成交额唤醒）
# =============================================================================

def filter_confirmed_wakeups(
    *,
    trigger_kind: np.ndarray,
    base_valid_mask: np.ndarray,
    spread_bp: np.ndarray,
    max_spread_cap: np.ndarray,
    snap_l10_imb: np.ndarray,
    snap_flow_signed_15s: np.ndarray,
    snap_book_slope_buy: np.ndarray,
    snap_book_slope_sell: np.ndarray,
    dist_to_limit_up_bp: np.ndarray,
    dist_to_limit_down_bp: np.ndarray,
    ex_ante_entry_sweep_buy_bp: np.ndarray,
    ex_ante_entry_sweep_sell_bp: np.ndarray,
    prior_liq_rmb: np.ndarray | None = None,
    min_prior_liq_rmb: float = 40_000.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, int]]:
    """复用波次 2 双门禁过滤唤醒行：仅放行十档失衡+15s净流同向且深度有界的确认唤醒。

    默认 min_prior_liq_rmb = 40,000 RMB（对应 20k 分档拆单的 2x 事前流动性门槛），
    杜绝无依据的 200k 高门槛误杀中证 2000 流动股。
    """
    is_grid = np.asarray(trigger_kind) == 0
    allow_buy, allow_sell, stats = compute_u2_wakeup_side_mask(
        is_grid=is_grid,
        base_valid_mask=base_valid_mask,
        spread_bp=spread_bp,
        max_spread_cap=max_spread_cap,
        snap_l10_imb=snap_l10_imb,
        snap_flow_signed_15s=snap_flow_signed_15s,
        snap_book_slope_buy=snap_book_slope_buy,
        snap_book_slope_sell=snap_book_slope_sell,
        dist_to_limit_up_bp=dist_to_limit_up_bp,
        dist_to_limit_down_bp=dist_to_limit_down_bp,
        ex_ante_entry_sweep_buy_bp=ex_ante_entry_sweep_buy_bp,
        ex_ante_entry_sweep_sell_bp=ex_ante_entry_sweep_sell_bp,
        prior_liq_rmb=prior_liq_rmb,
        min_prior_liq_rmb=float(min_prior_liq_rmb),
    )
    is_wake = ~is_grid
    confirmed_mask = is_wake & (allow_buy | allow_sell)
    raw_wake_cnt = int(np.sum(is_wake))
    confirmed_cnt = int(np.sum(confirmed_mask))
    out_stats = {
        **stats,
        "raw_wakeup_rows": raw_wake_cnt,
        "confirmed_wakeup_rows": confirmed_cnt,
        "dropped_unconfirmed_wakeup_count": raw_wake_cnt - confirmed_cnt,
    }
    return confirmed_mask, allow_buy, allow_sell, out_stats


# =============================================================================
# 三、严苛因果标准化器（零同截点/当日截面统计量泄漏）
# =============================================================================

class CausalRollingStandardizer:
    """严格基于 < first_day_k - purge_days 已成熟历史拟合的逐列 (nanmedian, nanstd) 标准化器。

    - fit() 忽略 NaN，严格按有限观测计算 nanmedian / nanstd（防止缺失率压低标准差估计）；
    - transform() 默认保留 np.nan（preserve_nan=True），将真实缺失（如 2024-09-27 L2 空槽或未解锁列）
      原样传给 LightGBM 原生缺失分支，严禁用 0.0 中位数伪装成中性盘口。
    - 仅使用拟合好的标量 (med_j, sd_j) 对每一行独立变换，杜绝异步唤醒行横向/前视泄漏。
    """

    def __init__(self, *, clip_z: float = 5.0, preserve_nan: bool = True) -> None:
        self.clip_z = float(clip_z)
        self.preserve_nan = bool(preserve_nan)
        self.feature_names: tuple[str, ...] = ()
        self.med: np.ndarray = np.zeros(0, dtype=np.float64)
        self.sd: np.ndarray = np.ones(0, dtype=np.float64)
        self.fitted_cutoff_day_idx: int | None = None
        self.fitted_n_rows: int = 0

    def fit(
        self,
        X: np.ndarray,
        feature_names: Sequence[str],
        *,
        day_idx: np.ndarray,
        maturity_day_idx: np.ndarray,
        first_day_k: int,
        purge_days: int = DEFAULT_PURGE_DAYS,
    ) -> CausalRollingStandardizer:
        X_arr = np.asarray(X)
        if X_arr.ndim != 2:
            raise ValueError(f"X 必须为二维矩阵，当前 ndim={X_arr.ndim}")
        names = tuple(str(c) for c in feature_names)
        if X_arr.shape[1] != len(names):
            raise ValueError(f"特征列数不匹配: {X_arr.shape[1]} != {len(names)}")
        d_arr = np.asarray(day_idx, dtype=np.int64)
        m_arr = np.asarray(maturity_day_idx, dtype=np.int64)
        if len(d_arr) != X_arr.shape[0] or len(m_arr) != X_arr.shape[0]:
            raise ValueError("day_idx / maturity_day_idx 与 X 行数不一致")
        if purge_days < 0:
            raise ValueError("purge_days 不能为负")
        strict_limit = int(first_day_k) - int(purge_days)
        if len(d_arr) == 0:
            raise CausalLeakageError("CausalRollingStandardizer.fit 传入空成熟训练集")
        if np.any(d_arr >= strict_limit):
            raise CausalLeakageError(
                f"标准化器泄漏：检测到训练行 day_idx={int(d_arr.max())} >= first_day_k - purge ({strict_limit})"
            )
        if np.any(m_arr >= strict_limit):
            raise CausalLeakageError(
                f"标准化器泄漏：检测到未成熟训练行 maturity_day_idx={int(m_arr.max())} >= first_day_k - purge ({strict_limit})"
            )

        p = len(names)
        med = np.zeros(p, dtype=np.float64)
        sd = np.ones(p, dtype=np.float64)
        n_rows = X_arr.shape[0]
        if n_rows > 0 and p > 0:
            work_dt = np.float32 if X_arr.dtype == np.float32 else np.float64
            elem_b = np.dtype(work_dt).itemsize
            max_block_bytes = 16 * 1024 * 1024
            blk_cols = max(1, min(16, max_block_bytes // max(1, n_rows * elem_b)))
            row_chunk = 32_768
            for c0 in range(0, p, blk_cols):
                c1 = min(p, c0 + blk_cols)
                w = c1 - c0
                blk = np.array(X_arr[:, c0:c1], dtype=work_dt, copy=True, order="C")
                cnt = np.zeros(w, dtype=np.int64)
                s1 = np.zeros(w, dtype=np.float64)
                for r0 in range(0, n_rows, row_chunk):
                    r1 = min(n_rows, r0 + row_chunk)
                    sub = blk[r0:r1]
                    inf_m = np.isinf(sub)
                    if np.any(inf_m):
                        sub[inf_m] = np.nan
                    fin = np.isfinite(sub)
                    cnt += np.sum(fin, axis=0)
                    s1 += np.sum(np.where(fin, sub, 0.0), axis=0, dtype=np.float64)
                has_fin = cnt > 0
                if not np.any(has_fin):
                    del blk
                    continue
                mean_v = np.divide(s1, np.maximum(cnt, 1))
                ss = np.zeros(w, dtype=np.float64)
                for r0 in range(0, n_rows, row_chunk):
                    r1 = min(n_rows, r0 + row_chunk)
                    sub = blk[r0:r1]
                    fin = np.isfinite(sub)
                    diff = np.asarray(sub, dtype=np.float64) - mean_v[None, :]
                    diff[~fin] = 0.0
                    ss += np.sum(diff * diff, axis=0)
                sv_arr = np.sqrt(np.divide(ss, np.maximum(cnt, 1)))
                if np.all(has_fin):
                    mv_arr = np.atleast_1d(np.nanmedian(blk, axis=0, overwrite_input=True)).astype(np.float64)
                    for k in range(w):
                        mv = float(mv_arr[k])
                        sv = float(sv_arr[k])
                        med[c0 + k] = mv if math.isfinite(mv) else 0.0
                        sd[c0 + k] = sv if (math.isfinite(sv) and sv > 1e-8) else 1.0
                else:
                    valid_k = np.flatnonzero(has_fin)
                    mv_sub = np.atleast_1d(
                        np.nanmedian(blk[:, valid_k], axis=0, overwrite_input=True)
                    ).astype(np.float64)
                    for idx_k, mv_raw in zip(valid_k.tolist(), mv_sub.tolist()):
                        mv = float(mv_raw)
                        sv = float(sv_arr[idx_k])
                        med[c0 + idx_k] = mv if math.isfinite(mv) else 0.0
                        sd[c0 + idx_k] = sv if (math.isfinite(sv) and sv > 1e-8) else 1.0
                del blk

        self.feature_names = names
        self.med = med
        self.sd = sd
        self.fitted_cutoff_day_idx = strict_limit
        self.fitted_n_rows = n_rows
        return self

    def transform(
        self,
        X: np.ndarray,
        feature_names: Sequence[str] | None = None,
        *,
        inplace: bool = False,
    ) -> np.ndarray:
        if not self.feature_names:
            raise RuntimeError("CausalRollingStandardizer 尚未 fit")
        X_raw = np.asarray(X)
        if X_raw.ndim != 2:
            raise ValueError(f"X 必须为二维矩阵，当前 ndim={X_raw.ndim}")
        needs_reindex = False
        X_arr = X_raw
        if feature_names is not None and tuple(feature_names) != self.feature_names:
            name_to_pos = {n: i for i, n in enumerate(feature_names)}
            missing = [n for n in self.feature_names if n not in name_to_pos]
            if missing:
                raise KeyError(f"transform 缺少已拟合列: {missing}")
            X_arr = X_raw[:, [name_to_pos[n] for n in self.feature_names]]
            needs_reindex = True
        elif X_raw.shape[1] != len(self.feature_names):
            raise ValueError(f"transform 列数不匹配: {X_raw.shape[1]} != {len(self.feature_names)}")

        n, p = X_arr.shape
        out_dt = np.float32 if X_raw.dtype == np.float32 else np.float64
        can_inplace = bool(
            inplace
            and not needs_reindex
            and X_raw.flags.writeable
            and X_raw.dtype == out_dt
        )
        out = X_raw if can_inplace else np.empty((n, p), dtype=out_dt)
        if n == 0 or p == 0:
            return out
        lo_c = out_dt(-self.clip_z)
        hi_c = out_dt(self.clip_z)
        med_arr = self.med.astype(out_dt, copy=False)
        inv_sd_arr = (1.0 / self.sd).astype(out_dt, copy=False)
        fill_val = np.nan if self.preserve_nan else out_dt(0.0)
        chunk = 32_768
        for start in range(0, n, chunk):
            end = min(n, start + chunk)
            if can_inplace:
                blk = out[start:end]
                fin = np.isfinite(blk)
                np.subtract(blk, med_arr[None, :], out=blk)
                np.multiply(blk, inv_sd_arr[None, :], out=blk)
                np.clip(blk, lo_c, hi_c, out=blk)
                if not np.all(fin):
                    blk[~fin] = fill_val
            else:
                blk = np.asarray(X_arr[start:end], dtype=out_dt)
                fin = np.isfinite(blk)
                res = (blk - med_arr[None, :]) * inv_sd_arr[None, :]
                np.clip(res, lo_c, hi_c, out=res)
                if not np.all(fin):
                    res[~fin] = fill_val
                out[start:end] = res
        return out

    def fit_transform(
        self,
        X: np.ndarray,
        feature_names: Sequence[str],
        *,
        day_idx: np.ndarray,
        maturity_day_idx: np.ndarray,
        first_day_k: int,
        purge_days: int = DEFAULT_PURGE_DAYS,
    ) -> np.ndarray:
        self.fit(
            X,
            feature_names,
            day_idx=day_idx,
            maturity_day_idx=maturity_day_idx,
            first_day_k=first_day_k,
            purge_days=purge_days,
        )
        return self.transform(X, feature_names)


# =============================================================================
# 四、P9 折内 |corr|<0.94 去真克隆 + 相关性连通簇/机制族整组前向验证与尾部稳健准入
# =============================================================================

def _safe_abs_corr_1d(x: np.ndarray, y: np.ndarray, *, min_overlap: int = 10) -> float:
    ok = np.isfinite(x) & np.isfinite(y)
    if int(np.count_nonzero(ok)) < int(min_overlap):
        return 0.0
    xv = x[ok]
    yv = y[ok]
    xc = xv - float(np.mean(xv))
    yc = yv - float(np.mean(yv))
    nx = float(np.linalg.norm(xc))
    ny = float(np.linalg.norm(yc))
    if nx <= 1e-12 or ny <= 1e-12:
        return 0.0
    return abs(float(np.dot(xc, yc) / (nx * ny)))


def _pairwise_abs_corr_matrix(
    Z: np.ndarray,
    *,
    min_overlap: int = 10,
    chunk_rows: int = 16_384,
) -> np.ndarray:
    """向量化掩码 BLAS 矩阵乘计算全部列对在共同有限行上的精确 |corr| 矩阵（0 列对双循环）。"""
    Z_arr = np.asarray(Z)
    if Z_arr.ndim != 2:
        raise ValueError(f"Z 必须为二维矩阵，当前 ndim={Z_arr.ndim}")
    n, p = Z_arr.shape
    corr = np.zeros((p, p), dtype=np.float64)
    if p == 0 or n < int(min_overlap):
        return corr

    step = max(1024, int(chunk_rows))
    col_sum = np.zeros(p, dtype=np.float64)
    col_cnt = np.zeros(p, dtype=np.float64)
    any_nonfin = False
    for start in range(0, n, step):
        blk = Z_arr[start:min(n, start + step)]
        fin = np.isfinite(blk)
        if np.all(fin):
            col_cnt += float(blk.shape[0])
            col_sum += np.sum(blk, axis=0, dtype=np.float64)
        else:
            any_nonfin = True
            col_cnt += np.sum(fin, axis=0)
            tmp = np.array(blk, dtype=np.float64, copy=True)
            tmp[~fin] = 0.0
            col_sum += np.sum(tmp, axis=0)
    col_mean = np.divide(col_sum, np.maximum(col_cnt, 1.0))

    if not any_nonfin:
        S_ab = np.zeros((p, p), dtype=np.float64)
        for start in range(0, n, step):
            X0 = np.array(Z_arr[start:min(n, start + step)], dtype=np.float64, copy=True)
            X0 -= col_mean[None, :]
            S_ab += X0.T @ X0
        ss = np.maximum(np.diag(S_ab), 0.0)
        valid = (ss[:, None] > 1e-24) & (ss[None, :] > 1e-24)
        denom = np.sqrt(np.where(valid, ss[:, None] * ss[None, :], 1.0))
        corr = np.where(valid, np.abs(S_ab) / denom, 0.0)
        corr = 0.5 * (corr + corr.T)
        np.clip(corr, 0.0, 1.0, out=corr)
        np.fill_diagonal(corr, 1.0)
        return corr

    N_ab = np.zeros((p, p), dtype=np.float64)
    S_a = np.zeros((p, p), dtype=np.float64)
    S2_a = np.zeros((p, p), dtype=np.float64)
    S_ab = np.zeros((p, p), dtype=np.float64)
    for start in range(0, n, step):
        blk_raw = Z_arr[start:min(n, start + step)]
        fin = np.isfinite(blk_raw)
        if np.all(fin):
            X0 = np.array(blk_raw, dtype=np.float64, copy=True)
            X0 -= col_mean[None, :]
            N_ab += float(X0.shape[0])
            S_a += np.sum(X0, axis=0)[:, None]
            S2_a += np.sum(X0 * X0, axis=0)[:, None]
            S_ab += X0.T @ X0
        else:
            X0 = np.array(blk_raw, dtype=np.float64, copy=True)
            np.subtract(X0, col_mean[None, :], out=X0, where=fin)
            X0[~fin] = 0.0
            M = fin.astype(np.float64)
            N_ab += M.T @ M
            S_a += X0.T @ M
            S_ab += X0.T @ X0
            np.square(X0, out=X0)
            S2_a += X0.T @ M

    N_safe = np.maximum(N_ab, 1.0)
    cov_num = S_ab - (S_a * S_a.T) / N_safe
    ss_a = np.maximum(S2_a - (S_a * S_a) / N_safe, 0.0)
    ss_b = ss_a.T
    valid = (N_ab >= float(min_overlap)) & (ss_a > 1e-24) & (ss_b > 1e-24)
    denom = np.sqrt(np.where(valid, ss_a * ss_b, 1.0))
    corr = np.where(valid, np.abs(cov_num) / denom, 0.0)
    corr = 0.5 * (corr + corr.T)
    np.clip(corr, 0.0, 1.0, out=corr)
    np.fill_diagonal(corr, 1.0)
    return corr


def _make_lgb_params(
    *,
    num_threads: int = 1,
    seed: int = 42,
    n_samples: int = 1000,
    num_leaves: int = 15,
    max_depth: int = 4,
    learning_rate: float = 0.05,
    min_data_in_leaf: int = 30,
    feature_fraction: float = DEFAULT_LGBM_FEATURE_FRACTION,
    lambda_l2: float = DEFAULT_LGBM_LAMBDA_L2,
    objective: str = "regression",
    huber_alpha: float | None = None,
    max_bin_override: int | None = None,
) -> dict[str, Any]:
    _, eff_threads = validate_core_budget(1, num_threads)
    eff_min_leaf, eff_lambda_l2, eff_max_bin = resolve_scale_adaptive_lgb_reg(
        int(n_samples),
        base_min_data_in_leaf=int(min_data_in_leaf),
        base_lambda_l2=float(lambda_l2),
    )
    eff_obj = str(objective).strip().lower()
    params: dict[str, Any] = {
        "objective": eff_obj,
        "metric": ("huber" if eff_obj == "huber" else "l2"),
        "boosting_type": "gbdt",
        "num_leaves": int(num_leaves),
        "max_depth": int(max_depth),
        "min_data_in_leaf": eff_min_leaf,
        "learning_rate": float(learning_rate),
        "feature_fraction": float(feature_fraction),
        "bagging_fraction": 0.90,
        "bagging_freq": 1,
        "lambda_l2": eff_lambda_l2,
        "use_missing": True,
        "zero_as_missing": False,
        "max_bin": (int(max_bin_override) if max_bin_override is not None else eff_max_bin),
        "force_col_wise": True,
        "deterministic": True,
        "verbose": -1,
        "num_threads": eff_threads,
        "seed": int(seed),
    }
    if eff_obj == "huber" and huber_alpha is not None:
        params["alpha"] = float(max(1.0, huber_alpha))
    return params


def _split_mature_core_val(
    d_arr: np.ndarray,
    m_arr: np.ndarray,
    *,
    strict_limit: int,
    purge_days: int,
    val_frac: float = DEFAULT_LGBM_VAL_FRAC,
    min_core_rows: int = 20,
    min_val_rows: int = 10,
) -> tuple[np.ndarray, np.ndarray, int, int, int]:
    """在严格成熟历史内切分时间有序且带 >= purge_days 隔离带的 (D_core, D_val)。

    若成熟交易日 >= 20 且无法切出合法 D_core/D_val，直接抛 RuntimeError，严禁静默回退样本内。
    """
    uniq_days = sorted({int(x) for x in d_arr.tolist()})
    n_u_days = len(uniq_days)
    if n_u_days < 4:
        return (
            np.zeros(len(d_arr), dtype=bool),
            np.zeros(len(d_arr), dtype=bool),
            int(strict_limit),
            int(strict_limit),
            n_u_days,
        )
    n_val_days = max(1, int(round(n_u_days * float(val_frac))))
    if n_u_days >= 20:
        n_val_days = max(4, n_val_days)
    split_pos = max(1, n_u_days - n_val_days)
    val_first_day = uniq_days[split_pos]
    val_mask = (d_arr >= val_first_day) & (d_arr < strict_limit) & (m_arr < strict_limit)
    core_limit = val_first_day - int(purge_days)
    core_mask = (d_arr < core_limit) & (m_arr < core_limit)
    if n_u_days >= 20 and (int(np.count_nonzero(core_mask)) < min_core_rows or int(np.count_nonzero(val_mask)) < min_val_rows):
        raise RuntimeError(
            f"成熟日 {n_u_days} >= 20 但无法切出合法 D_core/D_val: "
            f"core={int(np.count_nonzero(core_mask))}, val={int(np.count_nonzero(val_mask))}, "
            f"val_first_day={val_first_day}, core_limit={core_limit}"
        )
    return core_mask, val_mask, int(core_limit), int(val_first_day), n_u_days


def _resolve_intra_corr_threshold(
    max_intra_corr: float | None,
    max_family_corr: float | None,
) -> float:
    if max_intra_corr is not None and max_family_corr is not None:
        if abs(float(max_intra_corr) - float(max_family_corr)) > 1e-12:
            raise ValueError(
                f"max_intra_corr ({max_intra_corr}) 与兼容别名 max_family_corr ({max_family_corr}) 取值冲突"
            )
    raw = max_intra_corr if max_intra_corr is not None else (
        max_family_corr if max_family_corr is not None else DEFAULT_MAX_INTRA_CORR
    )
    thr = float(raw)
    if not (0.0 < thr <= 1.0):
        raise ValueError(f"max_intra_corr 必须位于 (0, 1]，实得 {thr!r}")
    return thr


def _build_val_subperiods(
    d_val: np.ndarray,
    y_val: np.ndarray,
) -> tuple[list[tuple[str, np.ndarray]], np.ndarray | None]:
    """在 D_val 上按时间顺序构造连续子期与高波动尾部三分位（crash-tercile）掩码。"""
    uniq_d = sorted({int(x) for x in d_val.tolist()})
    n_d = len(uniq_d)
    subperiods: list[tuple[str, np.ndarray]] = []
    if n_d >= 6:
        k_blk = min(4, max(2, n_d // 5))
        chunks = np.array_split(np.asarray(uniq_d, dtype=np.int64), k_blk)
        for bi, ch in enumerate(chunks):
            bm = np.isin(d_val, ch)
            if int(np.count_nonzero(bm)) >= 5:
                subperiods.append((f"block_{bi}", bm))
    elif n_d >= 2:
        for di in uniq_d:
            bm = d_val == di
            if int(np.count_nonzero(bm)) >= 5:
                subperiods.append((f"day_{di}", bm))
    if not subperiods and len(y_val) >= 5:
        subperiods.append(("all_val", np.ones(len(y_val), dtype=bool)))

    crash_mask: np.ndarray | None = None
    if n_d >= 3:
        day_disp = [(di, float(np.mean(np.abs(y_val[d_val == di])))) for di in uniq_d]
        vals = np.asarray([v for _, v in day_disp], dtype=np.float64)
        thr = float(np.quantile(vals, 2.0 / 3.0))
        crash_days = [di for di, v in day_disp if v >= thr - 1e-12]
        cm = np.isin(d_val, crash_days)
        if int(np.count_nonzero(cm)) >= 5:
            crash_mask = cm
    return subperiods, crash_mask


def _build_correlation_clusters(
    Z_core: np.ndarray,
    col_indices: Sequence[int],
    col_names: Sequence[str],
    registry: FeaturePluginRegistry,
    *,
    cluster_corr_threshold: float,
    family_cluster_corr_threshold: float,
    max_intra_corr: float,
    corr_mat: np.ndarray | None = None,
) -> list[list[int]]:
    """按成对 |corr| 连通分量与同机制族中高度相关边构建特征簇（返回 dedup 内部位置下标）。"""
    m = len(col_indices)
    parent = list(range(m))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    eff_c_thr = min(float(cluster_corr_threshold), float(max_intra_corr))
    eff_fc_thr = min(float(family_cluster_corr_threshold), float(max_intra_corr))
    fams = [registry.family_of(nm) for nm in col_names]

    if corr_mat is not None:
        for i in range(m):
            ci = col_indices[i]
            for j in range(i + 1, m):
                cc = float(corr_mat[ci, col_indices[j]])
                if cc >= eff_c_thr or (fams[i] == fams[j] and cc >= eff_fc_thr):
                    _union(i, j)
    else:
        for i in range(m):
            xi = Z_core[:, col_indices[i]]
            for j in range(i + 1, m):
                cc = _safe_abs_corr_1d(xi, Z_core[:, col_indices[j]])
                if cc >= eff_c_thr or (fams[i] == fams[j] and cc >= eff_fc_thr):
                    _union(i, j)

    groups: dict[int, list[int]] = {}
    for i in range(m):
        groups.setdefault(_find(i), []).append(i)
    return [sorted(members) for _, members in sorted(groups.items())]


def _paired_mse_gain_se_z(
    sq_wo: np.ndarray,
    sq_full: np.ndarray,
    d_arr: np.ndarray,
) -> tuple[float, float, float]:
    """计算留一簇前向验证配对 MSE 增益、保守标准误（取行与按日聚类较大值）与单侧 DM z 统计量。"""
    diff = np.asarray(sq_wo, dtype=np.float64) - np.asarray(sq_full, dtype=np.float64)
    n = len(diff)
    if n == 0:
        return 0.0, 0.0, 0.0
    gain = float(np.mean(diff))
    se_row = float(np.std(diff, ddof=1) / math.sqrt(n)) if n > 1 else 0.0
    u_d = np.unique(d_arr)
    if len(u_d) >= 5:
        day_means = np.asarray([float(np.mean(diff[d_arr == dv])) for dv in u_d], dtype=np.float64)
        se_day = float(np.std(day_means, ddof=1) / math.sqrt(len(u_d)))
    else:
        se_day = 0.0
    se = max(se_row, se_day)
    if se > 1e-12:
        z = gain / se
    elif gain > 0.0:
        z = math.inf
    elif gain < 0.0:
        z = -math.inf
    else:
        z = 0.0
    return gain, se, float(z)


def _extract_masked_submatrix(
    X_src: np.ndarray,
    row_idx: np.ndarray,
    col_idx: Sequence[int],
    col_names: Sequence[str],
    *,
    regime_name: str,
    registry: FeaturePluginRegistry,
    decision_at_ns: np.ndarray | None = None,
    l2_pre60s_valid_mask: np.ndarray | None = None,
    chunk_rows: int = 32_768,
) -> np.ndarray:
    """从只读大矩阵按行/列单次拷贝出连续可写子矩阵，并就地施加 L2 有效掩码与 unlock_ns 硬闸。"""
    in_dt = np.float32 if X_src.dtype == np.float32 else np.float64
    r_idx = np.asarray(row_idx, dtype=np.int64)
    n_rows = int(len(r_idx))
    n_cols = int(len(col_idx))
    out = np.empty((n_rows, n_cols), dtype=in_dt)
    if n_rows == 0 or n_cols == 0:
        return out

    real_pos = [j for j, c in enumerate(col_idx) if int(c) >= 0]
    real_cols = np.asarray([int(col_idx[j]) for j in real_pos], dtype=np.int64)
    real_pos_arr = np.asarray(real_pos, dtype=np.int64)
    sent_pos = [j for j, c in enumerate(col_idx) if int(c) < 0]

    use_l2_vm = l2_pre60s_valid_mask is not None and regime_name == "grid18"
    mask_f: np.ndarray | None = None
    l2_data_pos: list[int] = []
    vm_col_pos: list[int] = []
    if use_l2_vm:
        mask_raw = np.asarray(l2_pre60s_valid_mask)
        if mask_raw.ndim != 1 or len(mask_raw) != n_rows:
            raise ValueError("l2_pre60s_valid_mask 必须与 row_idx 行数一致")
        mask_f = (np.nan_to_num(mask_raw.astype(np.float64), nan=0.0) != 0.0).astype(in_dt)
        for j, nm in enumerate(col_names):
            if nm == L2_PRE60S_VALID_MASK_COL:
                vm_col_pos.append(j)
            elif nm.startswith(CUTOFF_L2_PREFIX):
                l2_data_pos.append(j)

    dec_arr: np.ndarray | None = None
    unlock_pairs: list[tuple[int, int]] = []
    if decision_at_ns is not None:
        dec_arr = np.asarray(decision_at_ns, dtype=np.int64)
        if dec_arr.ndim != 1 or len(dec_arr) != n_rows:
            raise ValueError("decision_at_ns 必须与 row_idx 行数一致的一维整数数组")
        for j, nm in enumerate(col_names):
            u_ns = int(registry.unlock_clock_of(nm))
            if u_ns > 0:
                unlock_pairs.append((j, u_ns))

    step = max(16_384, int(chunk_rows))
    all_real = len(real_cols) == n_cols
    for s in range(0, n_rows, step):
        e = min(n_rows, s + step)
        r_part = r_idx[s:e]
        blk = out[s:e]
        if len(real_cols) > 0:
            sub = X_src[r_part]
            if all_real:
                blk[...] = sub[:, real_cols]
            else:
                blk[:, real_pos_arr] = sub[:, real_cols]
            del sub
        if mask_f is not None:
            m_chunk = mask_f[s:e]
            for j_s in sent_pos:
                blk[:, j_s] = m_chunk
            for j_vm in vm_col_pos:
                blk[:, j_vm] = m_chunk
            if l2_data_pos:
                inv_m = m_chunk == 0.0
                if np.any(inv_m):
                    for j_l2 in l2_data_pos:
                        blk[inv_m, j_l2] = np.nan
        if dec_arr is not None and unlock_pairs:
            d_chunk = dec_arr[s:e]
            for j_u, u_ns in unlock_pairs:
                lk = d_chunk < u_ns
                if np.any(lk):
                    blk[lk, j_u] = np.nan
    return out


def _compute_chunked_cov_std_and_unlock_counts(
    X_src: np.ndarray,
    row_idx: np.ndarray,
    col_idx: Sequence[int],
    col_names: Sequence[str],
    all_names_prep: Sequence[str],
    *,
    regime_name: str,
    registry: FeaturePluginRegistry,
    decision_at_ns: np.ndarray | None = None,
    l2_pre60s_valid_mask: np.ndarray | None = None,
    chunk_rows: int = 32_768,
) -> tuple[np.ndarray, np.ndarray, dict[str, int]]:
    """分块单遍（Chan 并行方差，原地运算控单块 <32MB 避开 THP 压缩）计算覆盖率、标准差与 unlock 计数。"""
    masked_counts: dict[str, int] = {}
    if decision_at_ns is not None:
        dec_full = np.asarray(decision_at_ns, dtype=np.int64)
        for nm in all_names_prep:
            u_ns = int(registry.unlock_clock_of(nm))
            if u_ns > 0:
                cnt_lk = int(np.count_nonzero(dec_full < u_ns))
                if cnt_lk > 0:
                    masked_counts[nm] = cnt_lk

    r_idx = np.asarray(row_idx, dtype=np.int64)
    n_rows = int(len(r_idx))
    p = int(len(col_idx))
    if n_rows == 0 or p == 0:
        return np.zeros(p, dtype=np.float64), np.zeros(p, dtype=np.float64), masked_counts

    cnt = np.zeros(p, dtype=np.int64)
    mean = np.zeros(p, dtype=np.float64)
    m2 = np.zeros(p, dtype=np.float64)
    step = max(16_384, int(chunk_rows))
    for s in range(0, n_rows, step):
        e = min(n_rows, s + step)
        dec_c = None if decision_at_ns is None else decision_at_ns[s:e]
        vm_c = None if l2_pre60s_valid_mask is None else l2_pre60s_valid_mask[s:e]
        blk = _extract_masked_submatrix(
            X_src,
            r_idx[s:e],
            col_idx,
            col_names,
            regime_name=regime_name,
            registry=registry,
            decision_at_ns=dec_c,
            l2_pre60s_valid_mask=vm_c,
            chunk_rows=step,
        )
        b64 = blk.astype(np.float64, copy=False)
        del blk
        fin_b = np.isfinite(b64)
        cnt_b = np.sum(fin_b, axis=0, dtype=np.int64)
        if not np.any(cnt_b > 0):
            continue
        sum_b = np.sum(np.where(fin_b, b64, 0.0), axis=0, dtype=np.float64)
        mean_b = np.divide(sum_b, np.maximum(cnt_b, 1))
        np.subtract(b64, mean_b[None, :], out=b64)
        b64[~fin_b] = 0.0
        np.square(b64, out=b64)
        m2_b = np.sum(b64, axis=0, dtype=np.float64)
        del b64, fin_b

        new_cnt = cnt + cnt_b
        safe_new = np.maximum(new_cnt, 1).astype(np.float64)
        delta = mean_b - mean
        has_b = cnt_b > 0
        ratio_b = np.where(has_b, cnt_b.astype(np.float64) / safe_new, 0.0)
        mean = np.where(has_b, mean + delta * ratio_b, mean)
        m2 = np.where(
            has_b,
            m2 + m2_b + (delta * delta) * cnt.astype(np.float64) * ratio_b,
            m2,
        )
        cnt = new_cnt

    fin_frac = cnt.astype(np.float64) / float(n_rows)
    col_std = np.where(
        cnt > 0,
        np.sqrt(np.maximum(m2 / np.maximum(cnt, 1).astype(np.float64), 0.0)),
        0.0,
    )
    return fin_frac, col_std, masked_counts


def admit_features_mature_fold(
    *,
    X: np.ndarray | None,
    y: np.ndarray,
    feature_names: Sequence[str],
    day_idx: np.ndarray,
    maturity_day_idx: np.ndarray,
    first_day_k: int,
    registry: FeaturePluginRegistry,
    purge_days: int = DEFAULT_PURGE_DAYS,
    max_intra_corr: float | None = None,
    max_family_corr: float | None = None,
    cluster_corr_threshold: float = DEFAULT_CLUSTER_CORR_THRESHOLD,
    family_cluster_corr_threshold: float = DEFAULT_FAMILY_CLUSTER_CORR_THRESHOLD,
    feature_fraction: float = DEFAULT_LGBM_FEATURE_FRACTION,
    lambda_l2: float = DEFAULT_LGBM_LAMBDA_L2,
    min_val_gain: float = 0.0,
    min_val_dm_z: float = 1.0,
    min_cluster_core_gain_share: float = 0.002,
    tail_overall_noise_tol_rel: float = 0.005,
    tail_min_rel_gain: float = 0.005,
    val_frac: float = 0.25,
    num_boost_round: int = 60,
    num_threads: int = 1,
    loco_num_threads: int | None = None,
    seed: int = 20261223,
    min_coverage: float = 0.05,
    loco_max_core_rows: int | None = None,
    loco_max_val_rows: int | None = None,
    row_extractor: Callable[[np.ndarray, Sequence[int]], np.ndarray] | None = None,
    precomputed_cov_std: tuple[np.ndarray, np.ndarray] | None = None,
) -> tuple[list[int], list[str], dict[str, Any]]:
    """P9：在严格 < first_day_k - purge_days 成熟历史上完成：
    (1) 时间序列内部切分 D_core / D_val（含 purge 隔离），fit 忽略 NaN 且保留原生 NaN；
    (2) D_core 快速 LightGBM gain + 单变量相关性排序，族内仅剔除 |corr| >= max_intra_corr（默认 0.94）真克隆体；
    (3) 废除单列打乱 MSE 筛除，按相关性连通簇/机制族整组执行前向时间序列验证集留一簇增量检验
        与最差验证子期 / 高波动尾部三分位（crash-tercile）稳健性检查，整簇保留或剔除。
    """
    import lightgbm as lgb

    eff_max_corr = _resolve_intra_corr_threshold(max_intra_corr, max_family_corr)
    eff_loco_threads = (
        int(num_threads)
        if loco_num_threads is None
        else validate_core_budget(1, loco_num_threads)[1]
    )
    names = [str(c) for c in feature_names]
    p = len(names)
    use_extractor = row_extractor is not None and precomputed_cov_std is not None
    if (row_extractor is None) != (precomputed_cov_std is None):
        raise ValueError("row_extractor 与 precomputed_cov_std 必须同时提供或同时省略")
    y_arr = np.asarray(y, dtype=np.float64)
    d_arr = np.asarray(day_idx, dtype=np.int64)
    m_arr = np.asarray(maturity_day_idx, dtype=np.int64)

    strict_limit = int(first_day_k) - int(purge_days)
    if np.any(d_arr >= strict_limit) or np.any(m_arr >= strict_limit):
        raise CausalLeakageError(
            f"折内准入泄漏：传入样本越过 first_day_k - purge_days ({strict_limit})"
        )
    if len(d_arr) != len(y_arr) or len(m_arr) != len(y_arr):
        raise ValueError("admit_features_mature_fold 输入维度不匹配")

    fin_y = np.isfinite(y_arr)
    if use_extractor:
        if not np.all(fin_y):
            raise ValueError("precomputed_cov_std 仅支持已过滤非有限 y 的输入")
        fin_frac_pre, col_std_pre = precomputed_cov_std  # type: ignore[misc]
        if len(fin_frac_pre) != p or len(col_std_pre) != p:
            raise ValueError("precomputed_cov_std 维度与 feature_names 不匹配")
        X_arr = None
    else:
        if X is None:
            raise ValueError("未提供 row_extractor 时必须传入 X")
        X_arr = np.asarray(X)
        if X_arr.shape != (len(y_arr), p):
            raise ValueError("admit_features_mature_fold 输入维度不匹配")
        if not np.all(fin_y):
            X_arr, y_arr, d_arr, m_arr = X_arr[fin_y], y_arr[fin_y], d_arr[fin_y], m_arr[fin_y]

    n_tot = len(y_arr)
    if n_tot < 40 or p == 0:
        if use_extractor:
            keep_idx = [j for j in range(p) if n_tot > 0 and float(fin_frac_pre[j]) >= min_coverage]
        else:
            keep_idx = [j for j in range(p) if n_tot > 0 and float(np.mean(np.isfinite(X_arr[:, j]))) >= min_coverage]  # type: ignore[index]
        return keep_idx, [names[j] for j in keep_idx], {
            "admission_method": "cluster_group_forward_val_and_tail_v3",
            "single_column_permutation_abolished": True,
            "max_intra_corr_threshold": float(eff_max_corr),
            "strict_limit_day_idx": strict_limit,
            "n_mature_rows": int(n_tot),
            "fallback_small_sample": True,
            "dedup_dropped_count": 0,
            "dedup_dropped": [],
            "val_gain_dropped_count": 0,
            "val_gain_dropped": [],
            "cluster_audits": [],
            "admitted_cols": [names[j] for j in keep_idx],
            "max_within_family_abs_corr": 0.0,
        }

    # 覆盖率与非退化常数过滤（优先使用分块单遍预计算统计量，避免 99 次跨列全矩阵扫描）
    active_cols: list[int] = []
    cov_dropped: list[str] = []
    if use_extractor:
        for j in range(p):
            if float(fin_frac_pre[j]) < min_coverage or float(col_std_pre[j]) <= 1e-10:
                cov_dropped.append(names[j])
            else:
                active_cols.append(j)
    else:
        for j in range(p):
            col = np.asarray(X_arr[:, j], dtype=np.float64)  # type: ignore[index]
            fin = np.isfinite(col)
            if float(np.mean(fin)) < min_coverage or float(np.std(col[fin])) <= 1e-10:
                cov_dropped.append(names[j])
            else:
                active_cols.append(j)
    if not active_cols:
        return [], [], {
            "admission_method": "cluster_group_forward_val_and_tail_v3",
            "single_column_permutation_abolished": True,
            "max_intra_corr_threshold": float(eff_max_corr),
            "strict_limit_day_idx": strict_limit,
            "n_mature_rows": int(n_tot),
            "cov_dropped": cov_dropped,
            "dedup_dropped_count": 0,
            "dedup_dropped": [],
            "val_gain_dropped_count": 0,
            "val_gain_dropped": [],
            "cluster_audits": [],
            "admitted_cols": [],
            "max_within_family_abs_corr": 0.0,
        }

    # 时间序列内部切分（严格保证 core 成熟日 < val_first_day - purge_days）
    uniq_days = sorted({int(x) for x in d_arr.tolist()})
    n_u_days = len(uniq_days)
    if n_u_days < 4:
        cut_pos = max(1, int(n_tot * (1.0 - val_frac)))
        core_mask = np.zeros(n_tot, dtype=bool)
        core_mask[:cut_pos] = True
        val_mask = ~core_mask
        core_limit = strict_limit
    else:
        n_val_days = max(1, int(round(n_u_days * float(val_frac))))
        split_pos = max(1, n_u_days - n_val_days)
        val_first_day = uniq_days[split_pos]
        val_mask = d_arr >= val_first_day
        core_limit = val_first_day - int(purge_days)
        core_mask = (d_arr < core_limit) & (m_arr < core_limit)
        if int(core_mask.sum()) < 20:
            core_mask = (d_arr < val_first_day) & (m_arr < val_first_day)
            core_limit = val_first_day

    if int(core_mask.sum()) < 20 or int(val_mask.sum()) < 10:
        return active_cols, [names[j] for j in active_cols], {
            "admission_method": "cluster_group_forward_val_and_tail_v3",
            "single_column_permutation_abolished": True,
            "max_intra_corr_threshold": float(eff_max_corr),
            "strict_limit_day_idx": strict_limit,
            "n_mature_rows": int(n_tot),
            "fallback_insufficient_val_split": True,
            "cov_dropped": cov_dropped,
            "dedup_dropped_count": 0,
            "dedup_dropped": [],
            "val_gain_dropped_count": 0,
            "val_gain_dropped": [],
            "cluster_audits": [],
            "admitted_cols": [names[j] for j in active_cols],
            "max_within_family_abs_corr": 0.0,
        }

    # 仅在显式配置 loco_max_* 且样本量超阈值时，于切片 X_arr 之前做按日等比例确定性子采样，
    # 避免在 425 日全量面板上拷贝 20M×99 矩阵；最终 3 成员集成与 D_val PAVA 仍用 100% 全量成熟行。
    core_idx = np.flatnonzero(core_mask)
    val_idx = np.flatnonzero(val_mask)
    n_core_orig = int(len(core_idx))
    n_val_orig = int(len(val_idx))
    rng_sub = np.random.default_rng(int(seed) + 997)
    if loco_max_core_rows is not None and len(core_idx) > int(loco_max_core_rows):
        sel_c = _deterministic_day_stratified_indices(d_arr[core_idx], int(loco_max_core_rows), rng_sub)
        core_idx = core_idx[sel_c]
    if loco_max_val_rows is not None and len(val_idx) > int(loco_max_val_rows):
        sel_v = _deterministic_day_stratified_indices(d_arr[val_idx], int(loco_max_val_rows), rng_sub)
        val_idx = val_idx[sel_v]

    # 在 core 子样本上独立拟合标准化器（严格保留 NaN 语义）
    act_names = [names[j] for j in active_cols]
    if use_extractor:
        X_core_act = row_extractor(core_idx, active_cols)  # type: ignore[misc]
        X_val_act = row_extractor(val_idx, active_cols)  # type: ignore[misc]
    else:
        X_core_act = X_arr[core_idx][:, active_cols]  # type: ignore[index]
        X_val_act = X_arr[val_idx][:, active_cols]  # type: ignore[index]
    d_core = d_arr[core_idx]
    m_core = m_arr[core_idx]
    y_core = y_arr[core_idx]
    d_val = d_arr[val_idx]
    y_val = y_arr[val_idx]

    std_core = CausalRollingStandardizer(preserve_nan=True).fit(
        X_core_act,
        act_names,
        day_idx=d_core,
        maturity_day_idx=m_core,
        first_day_k=core_limit,
        purge_days=0,
    )
    Z_core = std_core.transform(X_core_act, act_names, inplace=use_extractor)
    Z_val = std_core.transform(X_val_act, act_names, inplace=use_extractor)
    del X_core_act, X_val_act

    # 快速浅层 LightGBM 排序分（LOCO 筛选专用 max_bin=63 与 eff_loco_threads 消除小矩阵 OpenMP 抖动）
    p_screen = _make_lgb_params(
        num_threads=eff_loco_threads,
        seed=seed,
        n_samples=len(y_core),
        num_leaves=15,
        max_depth=4,
        learning_rate=0.06,
        min_data_in_leaf=20,
        feature_fraction=feature_fraction,
        lambda_l2=lambda_l2,
        max_bin_override=63,
    )
    ds_scr = lgb.Dataset(Z_core.astype(np.float32, copy=False), label=y_core, free_raw_data=True)
    bst_scr = lgb.train(p_screen, ds_scr, num_boost_round=min(40, int(num_boost_round)))
    gain_imp = np.asarray(bst_scr.feature_importance(importance_type="gain"), dtype=np.float64)
    gain_norm = gain_imp / max(float(np.max(gain_imp)), 1e-12)
    if len(y_core) <= 150_000:
        Z_corr_ref = Z_core
        y_corr_ref = y_core
    else:
        idx_c150 = np.linspace(0, len(y_core) - 1, num=150_000, dtype=np.int64)
        Z_corr_ref = Z_core[idx_c150]
        y_corr_ref = y_core[idx_c150]
    corr_mat = _pairwise_abs_corr_matrix(Z_corr_ref)
    uni_corr = np.array([_safe_abs_corr_1d(Z_corr_ref[:, k], y_corr_ref) for k in range(len(active_cols))], dtype=np.float64)
    rank_score = gain_norm + 0.15 * uni_corr

    # P9 ①：族内仅剔除真克隆体 |corr| >= max_intra_corr（默认 0.94）
    by_family: dict[str, list[int]] = {}
    for local_k, col_name in enumerate(act_names):
        fam = registry.family_of(col_name)
        by_family.setdefault(fam, []).append(local_k)

    dedup_kept_local: list[int] = []
    dedup_dropped: list[dict[str, Any]] = []
    max_fam_corr_seen = 0.0

    for fam in sorted(by_family):
        members = sorted(by_family[fam], key=lambda k: (-float(rank_score[k]), act_names[k]))
        kept_in_fam: list[int] = []
        for cand_k in members:
            max_c = 0.0
            drop_by = ""
            for ref_k in kept_in_fam:
                cc = float(corr_mat[cand_k, ref_k])
                if cc > max_c:
                    max_c = cc
                    drop_by = act_names[ref_k]
            if kept_in_fam and max_c >= eff_max_corr:
                dedup_dropped.append({
                    "feature": act_names[cand_k],
                    "family": fam,
                    "dropped_by": drop_by,
                    "abs_corr": float(max_c),
                })
            else:
                if kept_in_fam:
                    max_fam_corr_seen = max(max_fam_corr_seen, max_c)
                kept_in_fam.append(cand_k)
        dedup_kept_local.extend(kept_in_fam)

    dedup_kept_local.sort()
    dedup_names = [act_names[k] for k in dedup_kept_local]

    # P9 ②：构建相关性连通簇/机制族分组，执行前向验证集留一簇整体增量与尾部稳健性准入
    clusters = _build_correlation_clusters(
        Z_corr_ref,
        dedup_kept_local,
        dedup_names,
        registry,
        cluster_corr_threshold=cluster_corr_threshold,
        family_cluster_corr_threshold=family_cluster_corr_threshold,
        max_intra_corr=eff_max_corr,
        corr_mat=corr_mat,
    )
    subperiods, crash_mask = _build_val_subperiods(d_val, y_val)

    def _eval_val_metrics(pred: np.ndarray) -> tuple[float, float, float, dict[str, float]]:
        sq = (y_val - pred) ** 2
        overall_mse = float(np.mean(sq))
        sp_mses: dict[str, float] = {}
        for sp_name, sp_m in subperiods:
            sp_mses[sp_name] = float(np.mean(sq[sp_m]))
        worst_sp_mse = max(sp_mses.values()) if sp_mses else overall_mse
        crash_mse = float(np.mean(sq[crash_mask])) if crash_mask is not None else worst_sp_mse
        return overall_mse, worst_sp_mse, crash_mse, sp_mses

    Z_core_d = Z_core[:, dedup_kept_local].astype(np.float32, copy=False)
    Z_val_d = Z_val[:, dedup_kept_local].astype(np.float32, copy=False)
    n_val_round = min(50, int(num_boost_round))
    # LOCO 留一簇消融固定 feature_fraction=1.0、bagging_fraction=1.0 与筛选专用 max_bin=63；
    # 排序筛选阶段（p_screen）与最终专模训练（RegimeLGBMModel.fit）保留 feature_fraction=0.75 与 max_bin=255。
    p_val = _make_lgb_params(
        num_threads=eff_loco_threads,
        seed=seed + 17,
        n_samples=len(y_core),
        num_leaves=15,
        max_depth=4,
        learning_rate=0.05,
        min_data_in_leaf=20,
        feature_fraction=1.0,
        lambda_l2=lambda_l2,
        max_bin_override=63,
    )
    p_val["bagging_fraction"] = 1.0
    ds_val_fit = lgb.Dataset(Z_core_d, label=y_core, free_raw_data=True)
    bst_full = lgb.train(p_val, ds_val_fit, num_boost_round=n_val_round)
    pred_full = bst_full.predict(Z_val_d, num_threads=eff_loco_threads).astype(np.float64)
    sq_full = (y_val - pred_full) ** 2
    mse_full, worst_sp_full, crash_full, sp_mses_full = _eval_val_metrics(pred_full)
    core_mean = float(np.mean(y_core))
    pred_const = np.full(len(y_val), core_mean, dtype=np.float64)
    mse_const, worst_sp_const, crash_const, _ = _eval_val_metrics(pred_const)
    gain_full = np.asarray(bst_full.feature_importance(importance_type="gain"), dtype=np.float64)
    total_gain_full = float(np.sum(gain_full))

    admitted_local_pos: list[int] = []
    val_dropped: list[dict[str, Any]] = []
    cluster_audits: list[dict[str, Any]] = []
    n_d = len(dedup_kept_local)

    for c_id, member_pos in enumerate(clusters):
        member_set = set(member_pos)
        member_names = [dedup_names[pos] for pos in member_pos]
        member_families = sorted({registry.family_of(nm) for nm in member_names})
        cluster_gain_imp = float(sum(gain_full[pos] for pos in member_pos))
        cluster_gain_share = (cluster_gain_imp / total_gain_full) if total_gain_full > 1e-12 else 0.0

        if cluster_gain_imp <= 0.0 or cluster_gain_share < float(min_cluster_core_gain_share):
            overall_gain = 0.0
            overall_se = 0.0
            overall_dm_z = 0.0
            worst_sp_gain = 0.0
            crash_gain = 0.0
            tail_dm_z = 0.0
            admitted_flag = False
            reason = (
                "zero_split_gain_in_full_model"
                if cluster_gain_imp <= 0.0
                else "negligible_core_split_gain_share"
            )
        else:
            keep_wo = [pos for pos in range(n_d) if pos not in member_set]
            if not keep_wo:
                pred_wo = pred_const
            else:
                ds_wo = lgb.Dataset(Z_core_d[:, keep_wo], label=y_core, free_raw_data=True)
                bst_wo = lgb.train(p_val, ds_wo, num_boost_round=n_val_round)
                pred_wo = bst_wo.predict(Z_val_d[:, keep_wo], num_threads=eff_loco_threads).astype(np.float64)
            sq_wo = (y_val - pred_wo) ** 2
            mse_wo, worst_sp_wo, crash_wo, sp_mses_wo = _eval_val_metrics(pred_wo)
            overall_gain, overall_se, overall_dm_z = _paired_mse_gain_se_z(sq_wo, sq_full, d_val)
            worst_sp_gain = worst_sp_wo - worst_sp_full
            crash_gain = crash_wo - crash_full

            if sp_mses_wo:
                worst_sp_name = max(sp_mses_wo, key=lambda k_sp: sp_mses_wo[k_sp])
                worst_sp_mask = dict(subperiods)[worst_sp_name]
                _w_g, _w_se, worst_sp_dm_z = _paired_mse_gain_se_z(sq_wo[worst_sp_mask], sq_full[worst_sp_mask], d_val[worst_sp_mask])
            else:
                worst_sp_dm_z = overall_dm_z

            if crash_mask is not None:
                _c_g, _c_se, crash_dm_z = _paired_mse_gain_se_z(sq_wo[crash_mask], sq_full[crash_mask], d_val[crash_mask])
            else:
                crash_dm_z = worst_sp_dm_z

            if crash_gain >= worst_sp_gain:
                tail_gain, tail_dm_z = crash_gain, crash_dm_z
            else:
                tail_gain, tail_dm_z = worst_sp_gain, worst_sp_dm_z

            tail_base = max(worst_sp_wo, crash_wo, 1e-12)
            overall_tol = max(0.0, float(tail_overall_noise_tol_rel) * max(mse_full, 1e-12))
            tail_min_abs = max(float(min_val_gain), float(tail_min_rel_gain) * tail_base)

            if overall_gain > float(min_val_gain) and overall_dm_z >= float(min_val_dm_z):
                admitted_flag = True
                reason = "overall_forward_val_mse_gain"
            elif overall_gain >= -overall_tol and tail_gain > tail_min_abs and tail_dm_z >= float(min_val_dm_z):
                admitted_flag = True
                reason = "worst_subperiod_tail_robustness"
            else:
                admitted_flag = False
                reason = "no_overall_or_tail_val_gain"

        cluster_audits.append({
            "cluster_id": int(c_id),
            "features": member_names,
            "families": member_families,
            "size": len(member_names),
            "core_split_gain_sum": cluster_gain_imp,
            "core_split_gain_share": float(cluster_gain_share),
            "overall_val_mse_gain": float(overall_gain),
            "overall_val_mse_se": float(overall_se),
            "overall_val_dm_z": float(overall_dm_z),
            "worst_subperiod_mse_gain": float(worst_sp_gain),
            "crash_tercile_mse_gain": float(crash_gain),
            "tail_val_dm_z": float(tail_dm_z),
            "admitted": admitted_flag,
            "reason": reason,
        })
        if admitted_flag:
            admitted_local_pos.extend(dedup_kept_local[pos] for pos in member_pos)
        else:
            for nm in member_names:
                val_dropped.append({
                    "feature": nm,
                    "cluster_id": int(c_id),
                    "overall_val_mse_gain": float(overall_gain),
                    "worst_subperiod_mse_gain": float(worst_sp_gain),
                    "crash_tercile_mse_gain": float(crash_gain),
                    "reason": reason,
                })

    # 若总体模型优于常数基线但单簇增量被跨簇共享稀释为空集，保留整体增量最高的一整簇
    if not admitted_local_pos and mse_full < mse_const and clusters:
        best_c = max(range(len(clusters)), key=lambda idx_c: cluster_audits[idx_c]["overall_val_mse_gain"])
        admitted_local_pos = [dedup_kept_local[pos] for pos in clusters[best_c]]
        cluster_audits[best_c]["admitted"] = True
        cluster_audits[best_c]["reason"] = "fallback_best_cluster_above_const"
        dropped_names = set(cluster_audits[best_c]["features"])
        val_dropped = [d for d in val_dropped if d["feature"] not in dropped_names]

    admitted_local_pos.sort()
    admitted_orig_indices = [active_cols[k] for k in admitted_local_pos]
    admitted_names = [names[j] for j in admitted_orig_indices]

    # 复核最终准入集合同族最大 |corr| 严格 < eff_max_corr
    final_max_fam_corr = 0.0
    for i_a in range(len(admitted_local_pos)):
        fa = registry.family_of(admitted_names[i_a])
        for i_b in range(i_a + 1, len(admitted_local_pos)):
            if registry.family_of(admitted_names[i_b]) != fa:
                continue
            cc = float(corr_mat[admitted_local_pos[i_a], admitted_local_pos[i_b]])
            final_max_fam_corr = max(final_max_fam_corr, cc)
    if final_max_fam_corr >= eff_max_corr:
        raise RuntimeError(
            f"族内去克隆不变量违约: final_max_fam_corr={final_max_fam_corr:.4f} >= {eff_max_corr}"
        )

    audit = {
        "admission_method": "cluster_group_forward_val_and_tail_v3",
        "single_column_permutation_abolished": True,
        "max_intra_corr_threshold": float(eff_max_corr),
        "cluster_corr_threshold": float(cluster_corr_threshold),
        "family_cluster_corr_threshold": float(family_cluster_corr_threshold),
        "feature_fraction": float(feature_fraction),
        "lambda_l2": float(lambda_l2),
        "min_val_dm_z": float(min_val_dm_z),
        "min_cluster_core_gain_share": float(min_cluster_core_gain_share),
        "strict_limit_day_idx": strict_limit,
        "n_mature_rows": int(n_tot),
        "n_core_rows": n_core_orig,
        "n_val_rows": n_val_orig,
        "n_core_rows_screened": int(len(y_core)),
        "n_val_rows_screened": int(len(y_val)),
        "n_clusters": len(clusters),
        "n_val_subperiods": len(subperiods),
        "val_mse_const": float(mse_const),
        "val_mse_dedup_lgbm": float(mse_full),
        "val_worst_subperiod_mse_const": float(worst_sp_const),
        "val_worst_subperiod_mse_full": float(worst_sp_full),
        "val_crash_tercile_mse_const": float(crash_const),
        "val_crash_tercile_mse_full": float(crash_full),
        "val_subperiod_mses_full": sp_mses_full,
        "cov_dropped": cov_dropped,
        "dedup_dropped_count": len(dedup_dropped),
        "dedup_dropped": dedup_dropped,
        "val_gain_dropped_count": len(val_dropped),
        "val_gain_dropped": val_dropped,
        "cluster_audits": cluster_audits,
        "admitted_count": len(admitted_names),
        "admitted_cols": admitted_names,
        "max_within_family_abs_corr": float(final_max_fam_corr),
        "max_within_family_abs_corr_before_val_filter": float(max_fam_corr_seen),
    }
    return admitted_orig_indices, admitted_names, audit


def _deterministic_day_stratified_indices(
    day_idx: np.ndarray,
    max_rows: int,
    rng: np.random.Generator,
) -> np.ndarray:
    """按交易日等比例确定性子采样（仅用于加速千万行簇 LOCO 筛选，保留全时间覆盖）。"""
    n = len(day_idx)
    if n <= max_rows:
        return np.arange(n, dtype=np.int64)
    u_days, counts = np.unique(day_idx, return_counts=True)
    frac = float(max_rows) / float(n)
    picked: list[np.ndarray] = []
    for dv, cnt in zip(u_days.tolist(), counts.tolist()):
        k_d = max(1, min(int(cnt), int(round(float(cnt) * frac))))
        d_rows = np.flatnonzero(day_idx == dv)
        if len(d_rows) <= k_d:
            picked.append(d_rows)
        else:
            picked.append(np.sort(rng.choice(d_rows, size=k_d, replace=False)))
    out = np.sort(np.concatenate(picked))
    if len(out) > max_rows:
        out = np.sort(rng.choice(out, size=max_rows, replace=False))
    return out


# =============================================================================
# 五、未建模行业/风格残差不确定性估算
# =============================================================================

def estimate_unmodeled_industry_style_se_bp(
    *,
    resid_bp: np.ndarray,
    day_idx: np.ndarray,
    industry_id: np.ndarray | None = None,
    min_obs_per_day_ind: int = 3,
) -> float:
    """估算未建模行业/风格日内漂移在残差边际上的不确定性标准误 (bp)。

    当提供 industry_id 时，计算每日各行业组均值相对于全市场日均的超额漂移 RMS；
    若缺失 industry_id，则按日内残差均值离散度与截面波动率下界做保守估计。
    """
    r = np.asarray(resid_bp, dtype=np.float64)
    d = np.asarray(day_idx, dtype=np.int64)
    fin = np.isfinite(r)
    if int(np.sum(fin)) < 20:
        return 0.0
    r_f = r[fin]
    d_f = d[fin]
    if industry_id is not None:
        ind = np.asarray(industry_id)[fin]
        u_days = np.unique(d_f)
        excess_sq: list[float] = []
        for dv in u_days.tolist():
            dm = d_f == dv
            rd = r_f[dm]
            if len(rd) < min_obs_per_day_ind:
                continue
            d_mean = float(np.mean(rd))
            id_d = ind[dm]
            for iv in np.unique(id_d).tolist():
                im = id_d == iv
                if int(np.sum(im)) >= min_obs_per_day_ind:
                    diff = float(np.mean(rd[im])) - d_mean
                    excess_sq.append(diff * diff)
        if excess_sq:
            return float(math.sqrt(float(np.mean(excess_sq))) / math.sqrt(float(max(1, len(u_days)))))
    # 无行业分组时按日均值波动除以 sqrt(n_days) 估算标准误
    u_days, inv = np.unique(d_f, return_inverse=True)
    if len(u_days) >= 3:
        cnt = np.bincount(inv).astype(np.float64)
        sm = np.bincount(inv, weights=r_f)
        day_means = sm / np.maximum(cnt, 1.0)
        return float(np.std(day_means, ddof=1) / math.sqrt(float(len(u_days))))
    return 0.0


# =============================================================================
# 六、物理分家专模（Grid18Model / ConfirmedWakeupModel）与 Ridge 基线
# =============================================================================

@dataclass
class RegimeModelState:
    regime_name: str
    standardizer: CausalRollingStandardizer
    admitted_cols: tuple[str, ...]
    admitted_col_indices: tuple[int, ...]
    booster: Any
    pava_model: Any
    unmodeled_ind_style_se_bp: float
    residual_se_bp: float
    fold_audit: dict[str, Any] = field(default_factory=dict)
    boosters: tuple[Any, ...] = ()
    best_iterations: tuple[int, ...] = ()
    val_resid_std_bp: float = 0.0


class RegimeLGBMModel:
    """单体制 LightGBM 非线性合成专模（严格因果标准化 + 物理列切片 + D_val 折外早停与 PAVA 校准）。"""

    regime_name: str = "grid18"

    def __init__(
        self,
        *,
        registry: FeaturePluginRegistry | None = None,
        purge_days: int = DEFAULT_PURGE_DAYS,
        max_intra_corr: float | None = None,
        max_family_corr: float | None = None,
        cluster_corr_threshold: float = DEFAULT_CLUSTER_CORR_THRESHOLD,
        family_cluster_corr_threshold: float = DEFAULT_FAMILY_CLUSTER_CORR_THRESHOLD,
        num_boost_round: int = DEFAULT_LGBM_NUM_BOOST_ROUND,
        early_stopping_rounds: int = DEFAULT_LGBM_EARLY_STOPPING_ROUNDS,
        val_frac: float = DEFAULT_LGBM_VAL_FRAC,
        use_huber_loss: bool = True,
        ensemble_specs: Sequence[tuple[int, int, int]] | None = None,
        num_leaves: int = 15,
        max_depth: int = 4,
        learning_rate: float = 0.05,
        min_data_in_leaf: int = 25,
        feature_fraction: float = DEFAULT_LGBM_FEATURE_FRACTION,
        lambda_l2: float = DEFAULT_LGBM_LAMBDA_L2,
        num_threads: int = 1,
        seed: int = 20261223,
        lcb_z: float = LCB_95_Z,
        pava_min_history: int = 200,
        loco_max_core_rows: int | None = None,
        loco_max_val_rows: int | None = None,
    ) -> None:
        eff_max_corr = _resolve_intra_corr_threshold(max_intra_corr, max_family_corr)
        self.registry = registry if registry is not None else build_default_feature_registry()
        self.purge_days = int(purge_days)
        self.max_intra_corr = float(eff_max_corr)
        self.max_family_corr = float(eff_max_corr)
        self.cluster_corr_threshold = float(cluster_corr_threshold)
        self.family_cluster_corr_threshold = float(family_cluster_corr_threshold)
        self.num_boost_round = int(num_boost_round)
        self.early_stopping_rounds = max(1, int(early_stopping_rounds))
        self.val_frac = float(val_frac)
        self.use_huber_loss = bool(use_huber_loss)
        self.num_leaves = int(num_leaves)
        self.max_depth = int(max_depth)
        if ensemble_specs is not None:
            self.ensemble_specs: tuple[tuple[int, int, int], ...] = tuple(
                (int(ds), int(nl), int(md)) for ds, nl, md in ensemble_specs
            )
        else:
            self.ensemble_specs = (
                (0, self.num_leaves, self.max_depth),
                (101, max(31, self.num_leaves), max(5, self.max_depth)),
                (202, max(23, self.num_leaves), max(5, self.max_depth)),
            )
        self.learning_rate = float(learning_rate)
        self.min_data_in_leaf = int(min_data_in_leaf)
        self.feature_fraction = float(feature_fraction)
        self.lambda_l2 = float(lambda_l2)
        _, eff_tpw = validate_core_budget(1, num_threads)
        self.num_threads = eff_tpw
        self.seed = int(seed)
        self.lcb_z = float(lcb_z)
        self.pava_min_history = int(pava_min_history)
        self.loco_max_core_rows = loco_max_core_rows
        self.loco_max_val_rows = loco_max_val_rows
        self.state: RegimeModelState | None = None

    def _prepare_regime_inputs(
        self,
        X: np.ndarray,
        feature_names: Sequence[str],
        *,
        decision_at_ns: np.ndarray | None = None,
        l2_pre60s_valid_mask: np.ndarray | None = None,
    ) -> tuple[np.ndarray, list[str], dict[str, int], bool]:
        """在进入列筛选/标准化前统一注入 Grid18 l2_pre60s_valid_mask 并执行 unlock_ns 硬闸（按需写时拷贝）。"""
        X_in = np.asarray(X)
        in_dt = np.float32 if X_in.dtype == np.float32 else np.float64
        X_cur = X_in if X_in.dtype == in_dt else X_in.astype(in_dt, copy=False)
        copied = False
        names_cur = [str(c) for c in feature_names]
        if X_cur.ndim != 2 or X_cur.shape[1] != len(names_cur):
            raise ValueError("X 与 feature_names 维度不匹配")

        has_valid_mask = L2_PRE60S_VALID_MASK_COL in names_cur
        if l2_pre60s_valid_mask is not None and self.regime_name == "grid18":
            mask_raw = np.asarray(l2_pre60s_valid_mask)
            if mask_raw.ndim != 1 or len(mask_raw) != X_cur.shape[0]:
                raise ValueError("l2_pre60s_valid_mask 必须与 X 行数一致")
            mask_f = (np.nan_to_num(mask_raw.astype(np.float64), nan=0.0) != 0.0).astype(in_dt)
            inv_mask = mask_f == 0.0
            if np.any(inv_mask):
                l2_cols = [
                    j for j, nm in enumerate(names_cur)
                    if nm.startswith(CUTOFF_L2_PREFIX) and nm != L2_PRE60S_VALID_MASK_COL
                ]
                if l2_cols:
                    if not copied:
                        X_cur = np.array(X_cur, dtype=in_dt, copy=True)
                        copied = True
                    for j in l2_cols:
                        X_cur[inv_mask, j] = np.nan
            if L2_PRE60S_VALID_MASK_COL in names_cur:
                vm_j = names_cur.index(L2_PRE60S_VALID_MASK_COL)
                if not np.array_equal(X_cur[:, vm_j], mask_f):
                    if not copied:
                        X_cur = np.array(X_cur, dtype=in_dt, copy=True)
                        copied = True
                    X_cur[:, vm_j] = mask_f
            else:
                X_cur = np.column_stack([X_cur, mask_f])
                names_cur.append(L2_PRE60S_VALID_MASK_COL)
                copied = True
            has_valid_mask = True

        masked_counts: dict[str, int] = {}
        if decision_at_ns is not None:
            dec = np.asarray(decision_at_ns, dtype=np.int64)
            if dec.ndim != 1 or len(dec) != X_cur.shape[0]:
                raise ValueError("decision_at_ns 必须与 X 行数一致的一维整数数组")
            locked_cols: list[tuple[int, str, np.ndarray]] = []
            for j, col in enumerate(names_cur):
                u_ns = self.registry.unlock_clock_of(col)
                if u_ns <= 0:
                    continue
                lock_mask = dec < u_ns
                if np.any(lock_mask):
                    locked_cols.append((j, col, lock_mask))
            if locked_cols:
                if not copied:
                    X_cur = np.array(X_cur, dtype=in_dt, copy=True)
                    copied = True
                for j, col, lock_mask in locked_cols:
                    X_cur[lock_mask, j] = np.nan
                    masked_counts[col] = int(np.count_nonzero(lock_mask))
        return X_cur, names_cur, masked_counts, has_valid_mask

    def _validate_regime_rows(self, trigger_kind: np.ndarray, *, context: str) -> None:
        tk = np.asarray(trigger_kind)
        if self.regime_name == "grid18" and np.any(tk != 0):
            raise ValueError(f"Grid18Model({context}) 拒绝非整点网格唤醒行 (trigger_kind != 0)")
        if self.regime_name == "confirmed_wakeup" and np.any(tk == 0):
            raise ValueError(f"ConfirmedWakeupModel({context}) 拒绝整点网格行 (trigger_kind == 0)")

    def _resolve_regime_columns(
        self,
        feature_names: Sequence[str],
        force_features: Sequence[str] | None,
    ) -> tuple[list[int], list[str]]:
        if force_features is not None:
            for c in force_features:
                if self.regime_name == "confirmed_wakeup" and (
                    c.startswith(CUTOFF_L2_PREFIX)
                    or (self.registry.get(c) is not None and self.registry.get(c).is_cutoff_l2)  # type: ignore[union-attr]
                ):
                    raise ValueError(f"ConfirmedWakeupModel 严禁传入截点 L2 列: {c!r}")
            name_to_idx = {c: i for i, c in enumerate(feature_names)}
            allowed = list(force_features)
            return [name_to_idx[c] for c in allowed], allowed
        allowed = self.registry.select_columns_for_regime(feature_names, self.regime_name)
        name_to_idx = {c: i for i, c in enumerate(feature_names)}
        return [name_to_idx[c] for c in allowed], allowed

    def fit(
        self,
        X: np.ndarray,
        y_bp: np.ndarray,
        feature_names: Sequence[str],
        *,
        trigger_kind: np.ndarray,
        day_idx: np.ndarray,
        maturity_day_idx: np.ndarray,
        first_day_k: int,
        decision_at_ns: np.ndarray | None = None,
        l2_pre60s_valid_mask: np.ndarray | None = None,
        industry_id: np.ndarray | None = None,
        skip_admission: bool = False,
        force_features: Sequence[str] | None = None,
        row_indices: np.ndarray | None = None,
        loco_num_threads: int | None = None,
    ) -> RegimeModelState:
        import lightgbm as lgb

        self._validate_regime_rows(trigger_kind, context="fit")
        strict_limit = int(first_day_k) - self.purge_days
        d_arr = np.asarray(day_idx, dtype=np.int64)
        m_arr = np.asarray(maturity_day_idx, dtype=np.int64)
        y_arr = np.asarray(y_bp, dtype=np.float64)
        if np.any(d_arr >= strict_limit) or np.any(m_arr >= strict_limit):
            raise CausalLeakageError(
                f"{self.regime_name}.fit 泄漏：样本越过 first_day_k - purge_days ({strict_limit})"
            )

        use_row_idx = row_indices is not None
        r_idx_arr: np.ndarray | None = None
        X_reg: np.ndarray | None = None
        if use_row_idx:
            X_src = np.asarray(X)
            r_idx_arr = np.asarray(row_indices, dtype=np.int64)
            if X_src.ndim != 2 or X_src.shape[1] != len(feature_names):
                raise ValueError("X 与 feature_names 维度不匹配")
            if r_idx_arr.ndim != 1 or len(r_idx_arr) != len(y_arr):
                raise ValueError("row_indices 必须与 y_bp 行数一致")
            names_prep = [str(c) for c in feature_names]
            has_valid_mask = L2_PRE60S_VALID_MASK_COL in names_prep
            name_to_orig_col: dict[str, int] = {nm: j for j, nm in enumerate(names_prep)}
            if l2_pre60s_valid_mask is not None and self.regime_name == "grid18":
                if not has_valid_mask:
                    names_prep.append(L2_PRE60S_VALID_MASK_COL)
                    name_to_orig_col[L2_PRE60S_VALID_MASK_COL] = -1
                has_valid_mask = True
            reg_col_names = (
                list(force_features)
                if force_features is not None
                else self.registry.select_columns_for_regime(names_prep, self.regime_name)
            )
            if force_features is not None:
                for c in force_features:
                    if self.regime_name == "confirmed_wakeup" and (
                        c.startswith(CUTOFF_L2_PREFIX)
                        or (self.registry.get(c) is not None and self.registry.get(c).is_cutoff_l2)  # type: ignore[union-attr]
                    ):
                        raise ValueError(f"ConfirmedWakeupModel 严禁传入截点 L2 列: {c!r}")
            reg_col_idx = [name_to_orig_col[c] for c in reg_col_names]
            if not reg_col_names:
                raise ValueError(f"{self.regime_name} 物理列筛选后无可用特征")

            fin_y = np.isfinite(y_arr)
            if np.all(fin_y):
                r_fin, y_fin, d_fin, m_fin = r_idx_arr, y_arr, d_arr, m_arr
                dec_fin = None if decision_at_ns is None else np.asarray(decision_at_ns, dtype=np.int64)
                vm_fin = None if l2_pre60s_valid_mask is None else np.asarray(l2_pre60s_valid_mask)
            else:
                r_fin, y_fin, d_fin, m_fin = r_idx_arr[fin_y], y_arr[fin_y], d_arr[fin_y], m_arr[fin_y]
                dec_fin = None if decision_at_ns is None else np.asarray(decision_at_ns, dtype=np.int64)[fin_y]
                vm_fin = None if l2_pre60s_valid_mask is None else np.asarray(l2_pre60s_valid_mask)[fin_y]

            fin_frac_pre, col_std_pre, unlock_masked_counts = _compute_chunked_cov_std_and_unlock_counts(
                X_src,
                r_fin,
                reg_col_idx,
                reg_col_names,
                names_prep,
                regime_name=self.regime_name,
                registry=self.registry,
                decision_at_ns=dec_fin,
                l2_pre60s_valid_mask=vm_fin,
            )
            if not np.all(fin_y) and decision_at_ns is not None:
                dec_full_tmp = np.asarray(decision_at_ns, dtype=np.int64)
                unlock_masked_counts = {}
                for nm in names_prep:
                    u_ns = int(self.registry.unlock_clock_of(nm))
                    if u_ns > 0:
                        cnt_lk = int(np.count_nonzero(dec_full_tmp < u_ns))
                        if cnt_lk > 0:
                            unlock_masked_counts[nm] = cnt_lk

            def _extract_fin(sub_pos: np.ndarray, local_cols: Sequence[int]) -> np.ndarray:
                sel_c = [reg_col_idx[k] for k in local_cols]
                sel_n = [reg_col_names[k] for k in local_cols]
                return _extract_masked_submatrix(
                    X_src,
                    r_fin[sub_pos],
                    sel_c,
                    sel_n,
                    regime_name=self.regime_name,
                    registry=self.registry,
                    decision_at_ns=(None if dec_fin is None else dec_fin[sub_pos]),
                    l2_pre60s_valid_mask=(None if vm_fin is None else vm_fin[sub_pos]),
                )

            if skip_admission:
                adm_local_idx = list(range(len(reg_col_names)))
                adm_cols = list(reg_col_names)
                adm_audit = {
                    "skipped_admission": True,
                    "admission_method": "skipped",
                    "single_column_permutation_abolished": True,
                    "max_intra_corr_threshold": float(self.max_intra_corr),
                    "admitted_cols": adm_cols,
                    "strict_limit_day_idx": strict_limit,
                }
            else:
                adm_local_idx, adm_cols, adm_audit = admit_features_mature_fold(
                    X=None,
                    y=y_fin,
                    feature_names=reg_col_names,
                    day_idx=d_fin,
                    maturity_day_idx=m_fin,
                    first_day_k=first_day_k,
                    registry=self.registry,
                    purge_days=self.purge_days,
                    max_intra_corr=self.max_intra_corr,
                    cluster_corr_threshold=self.cluster_corr_threshold,
                    family_cluster_corr_threshold=self.family_cluster_corr_threshold,
                    feature_fraction=self.feature_fraction,
                    lambda_l2=self.lambda_l2,
                    num_boost_round=min(60, self.num_boost_round),
                    num_threads=self.num_threads,
                    loco_num_threads=loco_num_threads,
                    seed=self.seed,
                    loco_max_core_rows=self.loco_max_core_rows,
                    loco_max_val_rows=self.loco_max_val_rows,
                    row_extractor=_extract_fin,
                    precomputed_cov_std=(fin_frac_pre, col_std_pre),
                )
        else:
            X_prep, names_prep, unlock_masked_counts, has_valid_mask = self._prepare_regime_inputs(
                X, feature_names,
                decision_at_ns=decision_at_ns,
                l2_pre60s_valid_mask=l2_pre60s_valid_mask,
            )
            reg_col_idx, reg_col_names = self._resolve_regime_columns(names_prep, force_features)
            if not reg_col_names:
                raise ValueError(f"{self.regime_name} 物理列筛选后无可用特征")

            # 物理切片：确认唤醒模型在此之后根本看不到 l2_pre60s_* 任何字节
            X_reg = X_prep[:, reg_col_idx]
            del X_prep

            if skip_admission:
                adm_local_idx = list(range(len(reg_col_names)))
                adm_cols = list(reg_col_names)
                adm_audit = {
                    "skipped_admission": True,
                    "admission_method": "skipped",
                    "single_column_permutation_abolished": True,
                    "max_intra_corr_threshold": float(self.max_intra_corr),
                    "admitted_cols": adm_cols,
                    "strict_limit_day_idx": strict_limit,
                }
            else:
                adm_local_idx, adm_cols, adm_audit = admit_features_mature_fold(
                    X=X_reg,
                    y=y_arr,
                    feature_names=reg_col_names,
                    day_idx=d_arr,
                    maturity_day_idx=m_arr,
                    first_day_k=first_day_k,
                    registry=self.registry,
                    purge_days=self.purge_days,
                    max_intra_corr=self.max_intra_corr,
                    cluster_corr_threshold=self.cluster_corr_threshold,
                    family_cluster_corr_threshold=self.family_cluster_corr_threshold,
                    feature_fraction=self.feature_fraction,
                    lambda_l2=self.lambda_l2,
                    num_boost_round=min(60, self.num_boost_round),
                    num_threads=self.num_threads,
                    loco_num_threads=loco_num_threads,
                    seed=self.seed,
                    loco_max_core_rows=self.loco_max_core_rows,
                    loco_max_val_rows=self.loco_max_val_rows,
                )

        if not adm_cols:
            if use_row_idx:
                X_col0 = _extract_masked_submatrix(
                    X_src,
                    r_idx_arr,  # type: ignore[arg-type]
                    reg_col_idx[:1],
                    reg_col_names[:1],
                    regime_name=self.regime_name,
                    registry=self.registry,
                    decision_at_ns=decision_at_ns,
                    l2_pre60s_valid_mask=l2_pre60s_valid_mask,
                )
            else:
                X_col0 = X_reg[:, :1]  # type: ignore[index]
            self.state = RegimeModelState(
                regime_name=self.regime_name,
                standardizer=CausalRollingStandardizer(preserve_nan=True).fit(
                    X_col0, reg_col_names[:1],
                    day_idx=d_arr, maturity_day_idx=m_arr,
                    first_day_k=first_day_k, purge_days=self.purge_days,
                ),
                admitted_cols=(),
                admitted_col_indices=(),
                booster=None,
                pava_model=None,
                unmodeled_ind_style_se_bp=estimate_unmodeled_industry_style_se_bp(
                    resid_bp=y_arr, day_idx=d_arr, industry_id=industry_id,
                ),
                residual_se_bp=float(np.std(y_arr, ddof=1)) if len(y_arr) > 1 else 0.0,
                fold_audit={
                    "skipped": True,
                    "skip_reason": "empty_admitted_features",
                    "admitted_count": 0,
                    "admission": adm_audit,
                    "booster_num_feature": 0,
                    "empty_admitted_fallback": True,
                    "pava_calibration_source": "skipped_empty_admitted",
                    "pava_uses_insample_tr_pred": False,
                    "preserve_nan": True,
                    "max_intra_corr": float(self.max_intra_corr),
                    "feature_fraction": float(self.feature_fraction),
                    "lambda_l2": float(self.lambda_l2),
                    "unlock_gate_masked_counts": unlock_masked_counts,
                    "has_l2_pre60s_valid_mask": bool(has_valid_mask and self.regime_name == "grid18"),
                },
            )
            return self.state

        adm_orig_indices = tuple(reg_col_idx[k] for k in adm_local_idx)
        X_adm: np.ndarray | None = None
        if not use_row_idx:
            # 物理切片：仅用已准入列在带 purge 隔离的 D_core / D_val 上训练 3 成员集成并做真折外 PAVA 校准
            X_adm = X_reg[:, adm_local_idx]  # type: ignore[index]
            del X_reg

        core_mask, val_mask, core_limit, val_first_day, n_u_days = _split_mature_core_val(
            d_arr,
            m_arr,
            strict_limit=strict_limit,
            purge_days=self.purge_days,
            val_frac=self.val_frac,
        )
        has_val_split = int(np.count_nonzero(core_mask)) >= 20 and int(np.count_nonzero(val_mask)) >= 10
        if n_u_days >= 20 and not has_val_split:
            raise RuntimeError(
                f"{self.regime_name}.fit 成熟日 {n_u_days} >= 20 严禁回退样本内 PAVA"
            )

        obj_name = "huber" if self.use_huber_loss else "regression"
        if has_val_split:
            if use_row_idx:
                dec_core = None if decision_at_ns is None else np.asarray(decision_at_ns, dtype=np.int64)[core_mask]
                dec_val = None if decision_at_ns is None else np.asarray(decision_at_ns, dtype=np.int64)[val_mask]
                vm_core = None if l2_pre60s_valid_mask is None else np.asarray(l2_pre60s_valid_mask)[core_mask]
                vm_val = None if l2_pre60s_valid_mask is None else np.asarray(l2_pre60s_valid_mask)[val_mask]
                X_core = _extract_masked_submatrix(
                    X_src,
                    r_idx_arr[core_mask],  # type: ignore[index]
                    adm_orig_indices,
                    adm_cols,
                    regime_name=self.regime_name,
                    registry=self.registry,
                    decision_at_ns=dec_core,
                    l2_pre60s_valid_mask=vm_core,
                )
                X_val = _extract_masked_submatrix(
                    X_src,
                    r_idx_arr[val_mask],  # type: ignore[index]
                    adm_orig_indices,
                    adm_cols,
                    regime_name=self.regime_name,
                    registry=self.registry,
                    decision_at_ns=dec_val,
                    l2_pre60s_valid_mask=vm_val,
                )
            else:
                X_core = X_adm[core_mask]  # type: ignore[index]
                X_val = X_adm[val_mask]  # type: ignore[index]
                del X_adm
            y_core = y_arr[core_mask]
            d_core = d_arr[core_mask]
            m_core = m_arr[core_mask]
            y_val = y_arr[val_mask]
            d_val = d_arr[val_mask]
            n_val_u = max(1, len(np.unique(d_val)))
            ind_val = None if industry_id is None else np.asarray(industry_id)[val_mask]

            std = CausalRollingStandardizer(preserve_nan=True).fit(
                X_core,
                adm_cols,
                day_idx=d_core,
                maturity_day_idx=m_core,
                first_day_k=core_limit,
                purge_days=0,
            )
            Z_core = std.transform(X_core, adm_cols, inplace=True).astype(np.float32, copy=False)
            Z_val = std.transform(X_val, adm_cols, inplace=True).astype(np.float32, copy=False)
            del X_core, X_val

            core_med = float(np.median(y_core))
            huber_alpha = (
                max(15.0, float(np.quantile(np.abs(y_core - core_med), 0.95)))
                if self.use_huber_loss
                else 0.0
            )
            eff_min_leaf, eff_lambda_l2, eff_max_bin = resolve_scale_adaptive_lgb_reg(
                len(y_core),
                base_min_data_in_leaf=self.min_data_in_leaf,
                base_lambda_l2=self.lambda_l2,
            )
            ds_core = lgb.Dataset(Z_core, label=y_core, feature_name=adm_cols, free_raw_data=False)
            ds_val = lgb.Dataset(Z_val, label=y_val, reference=ds_core, free_raw_data=False)

            boosters_list: list[Any] = []
            best_iters_list: list[int] = []
            val_preds_acc = np.zeros(len(y_val), dtype=np.float64)
            for seed_off, n_leaves_m, max_depth_m in self.ensemble_specs:
                params_m = _make_lgb_params(
                    num_threads=self.num_threads,
                    seed=self.seed + int(seed_off),
                    n_samples=len(y_core),
                    num_leaves=int(n_leaves_m),
                    max_depth=int(max_depth_m),
                    learning_rate=self.learning_rate,
                    min_data_in_leaf=self.min_data_in_leaf,
                    feature_fraction=self.feature_fraction,
                    lambda_l2=self.lambda_l2,
                    objective=obj_name,
                    huber_alpha=(huber_alpha if self.use_huber_loss else None),
                )
                bst_m = lgb.train(
                    params_m,
                    ds_core,
                    num_boost_round=self.num_boost_round,
                    valid_sets=[ds_val],
                    callbacks=[lgb.early_stopping(stopping_rounds=self.early_stopping_rounds, verbose=False)],
                )
                if int(bst_m.num_feature()) != len(adm_cols):
                    raise RuntimeError(
                        f"{self.regime_name} LightGBM 输入列数违约: {bst_m.num_feature()} != {len(adm_cols)}"
                    )
                bi = int(bst_m.best_iteration) if (bst_m.best_iteration and int(bst_m.best_iteration) > 0) else self.num_boost_round
                boosters_list.append(bst_m)
                best_iters_list.append(bi)
                val_preds_acc += bst_m.predict(Z_val, num_iteration=bi, num_threads=self.num_threads).astype(np.float64)

            val_pred = val_preds_acc / float(len(boosters_list))
            del ds_core, ds_val, Z_core, Z_val
            val_resid = y_val - val_pred
            val_resid_std_bp = float(np.std(val_resid, ddof=1)) if len(val_resid) > 2 else 0.0
            ind_style_se = estimate_unmodeled_industry_style_se_bp(
                resid_bp=val_resid, day_idx=d_val, industry_id=ind_val,
            )
            resid_se = (
                val_resid_std_bp / math.sqrt(float(n_val_u))
                if len(val_resid) > 2
                else 0.0
            )
            pava_model = None
            if len(y_val) >= self.pava_min_history:
                eff_n_bins = min(60, max(10, len(y_val) // 100))
                pava_model = fit_pava_block_hac_lcb(
                    hist_scores=val_pred,
                    hist_y_std=y_val,
                    hist_day_idx=d_val,
                    n_bins=eff_n_bins,
                    min_history=self.pava_min_history,
                    min_block_days=(5 if n_val_u >= 10 else 3),
                )
            pava_cal_src = "purged_out_of_core_d_val"
            n_core_rows = int(len(y_core))
            n_val_rows = int(len(y_val))
        else:
            # 仅限 <20 个成熟日的极小单测回退：绝不用训练集 tr_pred 拟合 PAVA
            if use_row_idx:
                X_adm = _extract_masked_submatrix(
                    X_src,
                    r_idx_arr,  # type: ignore[arg-type]
                    adm_orig_indices,
                    adm_cols,
                    regime_name=self.regime_name,
                    registry=self.registry,
                    decision_at_ns=decision_at_ns,
                    l2_pre60s_valid_mask=l2_pre60s_valid_mask,
                )
            std = CausalRollingStandardizer(preserve_nan=True).fit(
                X_adm,  # type: ignore[arg-type]
                adm_cols,
                day_idx=d_arr,
                maturity_day_idx=m_arr,
                first_day_k=first_day_k,
                purge_days=self.purge_days,
            )
            Z_adm = std.transform(X_adm, adm_cols, inplace=True).astype(np.float32, copy=False)  # type: ignore[arg-type]
            del X_adm
            med_all = float(np.median(y_arr))
            huber_alpha = (
                max(15.0, float(np.quantile(np.abs(y_arr - med_all), 0.95)))
                if self.use_huber_loss
                else 0.0
            )
            eff_min_leaf, eff_lambda_l2, eff_max_bin = resolve_scale_adaptive_lgb_reg(
                len(y_arr),
                base_min_data_in_leaf=self.min_data_in_leaf,
                base_lambda_l2=self.lambda_l2,
            )
            ds = lgb.Dataset(Z_adm, label=y_arr, feature_name=adm_cols, free_raw_data=False)
            boosters_list = []
            best_iters_list = []
            for seed_off, n_leaves_m, max_depth_m in self.ensemble_specs:
                params_m = _make_lgb_params(
                    num_threads=self.num_threads,
                    seed=self.seed + int(seed_off),
                    n_samples=len(y_arr),
                    num_leaves=int(n_leaves_m),
                    max_depth=int(max_depth_m),
                    learning_rate=self.learning_rate,
                    min_data_in_leaf=self.min_data_in_leaf,
                    feature_fraction=self.feature_fraction,
                    lambda_l2=self.lambda_l2,
                    objective=obj_name,
                    huber_alpha=(huber_alpha if self.use_huber_loss else None),
                )
                bst_m = lgb.train(params_m, ds, num_boost_round=self.num_boost_round)
                if int(bst_m.num_feature()) != len(adm_cols):
                    raise RuntimeError(
                        f"{self.regime_name} LightGBM 输入列数违约: {bst_m.num_feature()} != {len(adm_cols)}"
                    )
                boosters_list.append(bst_m)
                best_iters_list.append(int(self.num_boost_round))
            del ds, Z_adm
            ind_style_se = estimate_unmodeled_industry_style_se_bp(
                resid_bp=y_arr, day_idx=d_arr, industry_id=industry_id,
            )
            resid_se = float(np.std(y_arr, ddof=1) / math.sqrt(max(1.0, float(n_u_days)))) if len(y_arr) > 2 else 0.0
            pava_model = None
            val_resid_std_bp = float(np.std(y_arr, ddof=1)) if len(y_arr) > 2 else 0.0
            pava_cal_src = "small_sample_fallback_no_val_split"
            n_core_rows = int(len(y_arr))
            n_val_rows = 0
            n_val_u = 0

        self.state = RegimeModelState(
            regime_name=self.regime_name,
            standardizer=std,
            admitted_cols=tuple(adm_cols),
            admitted_col_indices=adm_orig_indices,
            booster=boosters_list[0],
            pava_model=pava_model,
            unmodeled_ind_style_se_bp=float(ind_style_se),
            residual_se_bp=float(resid_se),
            boosters=tuple(boosters_list),
            best_iterations=tuple(best_iters_list),
            val_resid_std_bp=val_resid_std_bp,
            fold_audit={
                "regime_name": self.regime_name,
                "strict_limit_day_idx": strict_limit,
                "core_limit_day_idx": int(core_limit),
                "val_first_day_idx": int(val_first_day),
                "n_train_rows": int(len(y_arr)),
                "n_core_rows": n_core_rows,
                "n_val_rows": n_val_rows,
                "n_val_days": int(n_val_u),
                "n_mature_days": int(n_u_days),
                "regime_candidate_cols": reg_col_names,
                "admitted_cols": adm_cols,
                "dropped_cutoff_l2_count": int(
                    sum(1 for c in names_prep if c.startswith(CUTOFF_L2_PREFIX))
                ) if self.regime_name == "confirmed_wakeup" else 0,
                "booster_num_feature": int(boosters_list[0].num_feature()),
                "preserve_nan": True,
                "max_intra_corr": float(self.max_intra_corr),
                "feature_fraction": float(self.feature_fraction),
                "lambda_l2": float(self.lambda_l2),
                "effective_min_data_in_leaf": int(eff_min_leaf),
                "effective_lambda_l2": float(eff_lambda_l2),
                "effective_max_bin": int(eff_max_bin),
                "objective": obj_name,
                "huber_alpha_core_bp": float(huber_alpha),
                "ensemble_size": len(boosters_list),
                "ensemble_best_iterations": list(best_iters_list),
                "pava_calibration_source": pava_cal_src,
                "pava_uses_insample_tr_pred": False,
                "unlock_gate_masked_counts": unlock_masked_counts,
                "has_l2_pre60s_valid_mask": bool(has_valid_mask and self.regime_name == "grid18"),
                "unmodeled_ind_style_se_bp": float(ind_style_se),
                "residual_se_bp": float(resid_se),
                "admission": adm_audit,
            },
        )
        return self.state

    def predict(
        self,
        X: np.ndarray,
        feature_names: Sequence[str],
        *,
        trigger_kind: np.ndarray,
        side: np.ndarray | None = None,
        decision_at_ns: np.ndarray | None = None,
        l2_pre60s_valid_mask: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """输出 (resid_edge_bp, resid_edge_lcb_bp)。

        若传入 side ('buy' / 'sell')，输出方向化预测（sell 取反号）；
        未传入 side 时默认按 buy 方向（+pred）输出。
        """
        if self.state is None:
            raise RuntimeError(f"{self.regime_name} 尚未 fit")
        self._validate_regime_rows(trigger_kind, context="predict")
        n = np.asarray(X).shape[0]
        if n == 0:
            return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64)

        X_prep, names_prep, _masked, _has_vm = self._prepare_regime_inputs(
            X, feature_names,
            decision_at_ns=decision_at_ns,
            l2_pre60s_valid_mask=l2_pre60s_valid_mask,
        )

        if self.state.booster is None or not self.state.admitted_cols:
            raw_pred = np.zeros(n, dtype=np.float64)
            pava_se = np.full(n, self.state.residual_se_bp, dtype=np.float64)
        else:
            name_to_idx = {c: i for i, c in enumerate(names_prep)}
            missing = [c for c in self.state.admitted_cols if c not in name_to_idx]
            if missing:
                raise KeyError(f"{self.regime_name}.predict 缺少已准入列: {missing}")
            # 确认唤醒模型绝不访问任何 l2_pre60s_* 列
            if self.regime_name == "confirmed_wakeup":
                bad = [c for c in self.state.admitted_cols if c.startswith(CUTOFF_L2_PREFIX)]
                if bad:
                    raise RuntimeError(f"ConfirmedWakeupModel.predict 违约访问 L2 列: {bad}")
            X_adm = X_prep[:, [name_to_idx[c] for c in self.state.admitted_cols]]
            Z_adm = self.state.standardizer.transform(X_adm, self.state.admitted_cols).astype(np.float32, copy=False)
            if self.state.boosters:
                raw_pred = np.mean(
                    [
                        bst.predict(Z_adm, num_iteration=int(bi), num_threads=self.num_threads).astype(np.float64)
                        for bst, bi in zip(self.state.boosters, self.state.best_iterations)
                    ],
                    axis=0,
                )
            else:
                raw_pred = self.state.booster.predict(Z_adm, num_threads=self.num_threads).astype(np.float64)
            if self.state.pava_model is not None and not self.state.pava_model.is_fallback:
                # 严格映射至 D_val 真折外 PAVA 台阶均值与 HAC SE（样本不足块退回 0 均值高 SE）
                blk_edges = self.state.pava_model.block_upper_edges
                if len(blk_edges) == 1:
                    b_id = np.zeros(n, dtype=np.int32)
                else:
                    b_id = np.clip(np.searchsorted(blk_edges[:-1], raw_pred, side="right"), 0, len(blk_edges) - 1)
                blk_se = self.state.pava_model.block_se_hac[b_id]
                blk_mu = self.state.pava_model.block_mu[b_id]
                blk_cnt = self.state.pava_model.block_counts[b_id]
                fin_blk = np.isfinite(blk_se)
                # 防止小样本块因 HAC 负自相关方差低估虚报 LCB
                iid_floor = float(self.state.val_resid_std_bp) / np.sqrt(np.maximum(blk_cnt.astype(np.float64), 1.0))
                eff_blk_se = np.maximum(blk_se, iid_floor)
                raw_pred = np.where(fin_blk, blk_mu, 0.0)
                pava_se = np.where(fin_blk, eff_blk_se, max(float(self.state.residual_se_bp), 100.0))
            else:
                pava_se = np.full(n, self.state.residual_se_bp, dtype=np.float64)

        if side is not None:
            s_arr = np.asarray(side, dtype=object)
            sgn = np.where(s_arr == "sell", -1.0, 1.0)
            signed_pred = raw_pred * sgn
        else:
            signed_pred = raw_pred

        # 残差不确定性合成：PAVA/模型估计 SE 与未建模行业/风格日内漂移 SE 正交叠加
        total_se = np.sqrt(pava_se ** 2 + float(self.state.unmodeled_ind_style_se_bp) ** 2)
        resid_lcb = signed_pred - self.lcb_z * total_se
        return signed_pred, resid_lcb

    def predict_both_sides(
        self,
        X: np.ndarray,
        feature_names: Sequence[str],
        *,
        trigger_kind: np.ndarray,
        decision_at_ns: np.ndarray | None = None,
        l2_pre60s_valid_mask: np.ndarray | None = None,
        row_indices: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """单次提取与推理同时输出 buy/sell 两侧 (pb, pbl, ps, psl)，与两次 predict() 零误差等价。"""
        if self.state is None:
            raise RuntimeError(f"{self.regime_name} 尚未 fit")
        self._validate_regime_rows(trigger_kind, context="predict")
        n = int(len(row_indices)) if row_indices is not None else int(np.asarray(X).shape[0])
        if n == 0:
            z0 = np.zeros(0, dtype=np.float64)
            return z0, z0, z0, z0

        if self.state.booster is None or not self.state.admitted_cols:
            raw_pred = np.zeros(n, dtype=np.float64)
            pava_se = np.full(n, self.state.residual_se_bp, dtype=np.float64)
        else:
            if self.regime_name == "confirmed_wakeup":
                bad = [c for c in self.state.admitted_cols if c.startswith(CUTOFF_L2_PREFIX)]
                if bad:
                    raise RuntimeError(f"ConfirmedWakeupModel.predict 违约访问 L2 列: {bad}")
            if row_indices is not None:
                X_src = np.asarray(X)
                names_prep = [str(c) for c in feature_names]
                name_to_idx = {c: i for i, c in enumerate(names_prep)}
                if l2_pre60s_valid_mask is not None and self.regime_name == "grid18" and L2_PRE60S_VALID_MASK_COL not in name_to_idx:
                    names_prep.append(L2_PRE60S_VALID_MASK_COL)
                    name_to_idx[L2_PRE60S_VALID_MASK_COL] = -1
                missing = [c for c in self.state.admitted_cols if c not in name_to_idx]
                if missing:
                    raise KeyError(f"{self.regime_name}.predict 缺少已准入列: {missing}")
                adm_idx = [name_to_idx[c] for c in self.state.admitted_cols]
                X_adm = _extract_masked_submatrix(
                    X_src,
                    row_indices,
                    adm_idx,
                    self.state.admitted_cols,
                    regime_name=self.regime_name,
                    registry=self.registry,
                    decision_at_ns=decision_at_ns,
                    l2_pre60s_valid_mask=l2_pre60s_valid_mask,
                )
            else:
                X_prep, names_prep, _masked, _has_vm = self._prepare_regime_inputs(
                    X, feature_names,
                    decision_at_ns=decision_at_ns,
                    l2_pre60s_valid_mask=l2_pre60s_valid_mask,
                )
                name_to_idx = {c: i for i, c in enumerate(names_prep)}
                missing = [c for c in self.state.admitted_cols if c not in name_to_idx]
                if missing:
                    raise KeyError(f"{self.regime_name}.predict 缺少已准入列: {missing}")
                X_adm = X_prep[:, [name_to_idx[c] for c in self.state.admitted_cols]]
                del X_prep

            Z_adm = self.state.standardizer.transform(X_adm, self.state.admitted_cols, inplace=True).astype(np.float32, copy=False)
            del X_adm
            if self.state.boosters:
                raw_pred = np.mean(
                    [
                        bst.predict(Z_adm, num_iteration=int(bi), num_threads=self.num_threads).astype(np.float64)
                        for bst, bi in zip(self.state.boosters, self.state.best_iterations)
                    ],
                    axis=0,
                )
            else:
                raw_pred = self.state.booster.predict(Z_adm, num_threads=self.num_threads).astype(np.float64)
            del Z_adm
            if self.state.pava_model is not None and not self.state.pava_model.is_fallback:
                blk_edges = self.state.pava_model.block_upper_edges
                if len(blk_edges) == 1:
                    b_id = np.zeros(n, dtype=np.int32)
                else:
                    b_id = np.clip(np.searchsorted(blk_edges[:-1], raw_pred, side="right"), 0, len(blk_edges) - 1)
                blk_se = self.state.pava_model.block_se_hac[b_id]
                blk_mu = self.state.pava_model.block_mu[b_id]
                blk_cnt = self.state.pava_model.block_counts[b_id]
                fin_blk = np.isfinite(blk_se)
                iid_floor = float(self.state.val_resid_std_bp) / np.sqrt(np.maximum(blk_cnt.astype(np.float64), 1.0))
                eff_blk_se = np.maximum(blk_se, iid_floor)
                raw_pred = np.where(fin_blk, blk_mu, 0.0)
                pava_se = np.where(fin_blk, eff_blk_se, max(float(self.state.residual_se_bp), 100.0))
            else:
                pava_se = np.full(n, self.state.residual_se_bp, dtype=np.float64)

        total_se = np.sqrt(pava_se ** 2 + float(self.state.unmodeled_ind_style_se_bp) ** 2)
        margin = self.lcb_z * total_se
        pb = raw_pred
        pbl = pb - margin
        ps = -raw_pred
        psl = ps - margin
        return pb, pbl, ps, psl


class Grid18Model(RegimeLGBMModel):
    """整点 18 网格专模（可使用 l2_pre60s_* + 十档快照 + 桥接特征）。"""

    regime_name = "grid18"


class ConfirmedWakeupModel(RegimeLGBMModel):
    """盘中十档确认唤醒专模（物理剔除全部 l2_pre60s_* 列）。"""

    regime_name = "confirmed_wakeup"


class RidgeBaselineModel:
    """同折成熟历史闭式 Ridge 线性基线，供非线性 LightGBM 严格同台对照。"""

    def __init__(self, *, alpha: float = 10.0, purge_days: int = DEFAULT_PURGE_DAYS) -> None:
        self.alpha = float(alpha)
        self.purge_days = int(purge_days)
        self.standardizer = CausalRollingStandardizer(preserve_nan=False)
        self.weights: np.ndarray = np.zeros(0, dtype=np.float64)
        self.intercept: float = 0.0
        self.feature_names: tuple[str, ...] = ()

    def fit(
        self,
        X: np.ndarray,
        y: np.ndarray,
        feature_names: Sequence[str],
        *,
        day_idx: np.ndarray,
        maturity_day_idx: np.ndarray,
        first_day_k: int,
    ) -> RidgeBaselineModel:
        Z = self.standardizer.fit_transform(
            X, feature_names,
            day_idx=day_idx, maturity_day_idx=maturity_day_idx,
            first_day_k=first_day_k, purge_days=self.purge_days,
        )
        y_arr = np.asarray(y, dtype=np.float64)
        self.intercept = float(np.mean(y_arr))
        yc = y_arr - self.intercept
        p = Z.shape[1]
        gram = Z.T @ Z
        gram[np.diag_indices(p)] += self.alpha
        rhs = Z.T @ yc
        try:
            self.weights = np.linalg.solve(gram, rhs)
        except np.linalg.LinAlgError:
            self.weights, *_ = np.linalg.lstsq(gram, rhs, rcond=1e-8)
        self.feature_names = tuple(feature_names)
        return self

    def predict(self, X: np.ndarray, feature_names: Sequence[str] | None = None) -> np.ndarray:
        Z = self.standardizer.transform(X, feature_names or self.feature_names)
        return Z @ self.weights + self.intercept


# =============================================================================
# 七、双体制分家滚动管道 SplitRegimeSynthPipeline（forkserver/spawn + 零拷贝 SharedMemory）
# =============================================================================

_FOLD_WORKER_CFG: dict[str, Any] = {}


def _init_fold_worker(threads_per_worker: int, cfg: dict[str, Any]) -> None:
    """初始化折级并行 worker 线程预算与静态配置（禁用 POSIX fork）。"""
    configure_worker_thread_env(threads_per_worker)
    if sys.platform == "win32":
        try:
            import lightgbm as _lgb_worker_preload  # noqa: F401
        except ImportError:
            pass
    _FOLD_WORKER_CFG.clear()
    _FOLD_WORKER_CFG.update(cfg)


def _run_fold_regime_task(
    task: tuple[Any, ...],
) -> tuple[int, str, np.ndarray, np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    """子进程挂载只读 SharedMemory 并凭轻量标量元组在本地重建索引切片（零 IPC 索引膨胀）。"""
    f_i, reg_tag, fd, fd_next, strict_limit, task_seed, shm_specs = task
    cfg = _FOLD_WORKER_CFG
    opened_shms: list[shared_memory.SharedMemory] = []
    views: dict[str, np.ndarray] = {}
    try:
        for key, (s_name, shape, dt_str) in shm_specs.items():
            dt = np.dtype(dt_str)
            if 0 in shape:
                views[key] = np.empty(shape, dtype=dt)
                continue
            shm = _open_shm_readonly(s_name)
            opened_shms.append(shm)
            arr = np.ndarray(shape, dtype=dt, buffer=shm.buf)
            arr.flags.writeable = False
            views[key] = arr

        reg_cls = Grid18Model if reg_tag == "grid18" else ConfirmedWakeupModel
        model = reg_cls(
            registry=cfg["registry"],
            purge_days=cfg["purge_days"],
            max_intra_corr=cfg["max_intra_corr"],
            cluster_corr_threshold=cfg["cluster_corr_threshold"],
            family_cluster_corr_threshold=cfg["family_cluster_corr_threshold"],
            feature_fraction=cfg["feature_fraction"],
            lambda_l2=cfg["lambda_l2"],
            num_boost_round=cfg["num_boost_round"],
            early_stopping_rounds=cfg["early_stopping_rounds"],
            val_frac=cfg["val_frac"],
            use_huber_loss=cfg["use_huber_loss"],
            ensemble_specs=cfg["ensemble_specs"],
            pava_min_history=cfg["pava_min_history"],
            loco_max_core_rows=cfg["loco_max_core_rows"],
            loco_max_val_rows=cfg["loco_max_val_rows"],
            num_threads=cfg["threads_per_worker"],
            seed=int(task_seed),
        )
        fnames = cfg["feature_names"]
        X_view = views["X"]
        if X_view.ndim == 2 and X_view.shape[1] > len(fnames):
            X_view = X_view[:, : len(fnames)]
        y_view = views["y"]
        d_view = views["d"]
        m_view = views["m"]
        tk_view = views["tk"]
        reg_mask = (tk_view == 0) if reg_tag == "grid18" else ((tk_view != 0) & views["cw"])
        tr_idx = np.flatnonzero((d_view < int(strict_limit)) & (m_view < int(strict_limit)) & reg_mask)
        te_idx = np.flatnonzero((d_view >= int(fd)) & (d_view < int(fd_next)) & reg_mask)
        if "row_map" in views:
            rm = views["row_map"]
            tr_x_idx = rm[tr_idx]
            te_x_idx = rm[te_idx]
        else:
            tr_x_idx = tr_idx
            te_x_idx = te_idx
        ind_tr = None if "ind" not in views else views["ind"][tr_idx]
        dec_tr = None if "dec" not in views else views["dec"][tr_idx]
        dec_te = None if "dec" not in views else views["dec"][te_idx]
        vm_tr = None if "vm" not in views else views["vm"][tr_idx]
        vm_te = None if "vm" not in views else views["vm"][te_idx]
        st = model.fit(
            X_view, y_view[tr_idx], fnames,
            trigger_kind=tk_view[tr_idx],
            day_idx=d_view[tr_idx],
            maturity_day_idx=m_view[tr_idx],
            first_day_k=int(fd),
            decision_at_ns=dec_tr,
            l2_pre60s_valid_mask=vm_tr,
            industry_id=ind_tr,
            row_indices=tr_x_idx,
            loco_num_threads=cfg["loco_num_threads"],
        )
        pb, pbl, ps, psl = model.predict_both_sides(
            X_view, fnames,
            trigger_kind=tk_view[te_idx],
            decision_at_ns=dec_te,
            l2_pre60s_valid_mask=vm_te,
            row_indices=te_x_idx,
        )
        audit = dict(st.fold_audit)
        audit["worker_shm_readonly_enforced"] = bool(not X_view.flags.writeable)
        audit["loco_num_threads"] = int(cfg["loco_num_threads"])
        audit["zero_ipc_index_rebuild"] = True
        del model, st, X_view, y_view, d_view, m_view, tk_view, reg_mask, tr_idx, te_idx, tr_x_idx, te_x_idx, ind_tr, dec_tr, dec_te, vm_tr, vm_te
        return (int(f_i), str(reg_tag), pb, pbl, ps, psl, audit)
    finally:
        views.clear()
        for shm in opened_shms:
            try:
                shm.close()
            except Exception:
                pass
        gc.collect()
        _malloc_trim_os()


class SplitRegimeSynthPipeline:
    """将整点网格行与盘中确认唤醒行完全物理分家后按扩展折滚动训练与预测（支持安全多进程 SharedMemory）。"""

    def __init__(
        self,
        *,
        registry: FeaturePluginRegistry | None = None,
        purge_days: int = DEFAULT_PURGE_DAYS,
        max_intra_corr: float | None = None,
        max_family_corr: float | None = None,
        cluster_corr_threshold: float = DEFAULT_CLUSTER_CORR_THRESHOLD,
        family_cluster_corr_threshold: float = DEFAULT_FAMILY_CLUSTER_CORR_THRESHOLD,
        feature_fraction: float = DEFAULT_LGBM_FEATURE_FRACTION,
        lambda_l2: float = DEFAULT_LGBM_LAMBDA_L2,
        phase1_warmup_only: bool = True,
        warmup_cutoff_date: str = WARMUP_CUTOFF_DATE,
        num_boost_round: int = DEFAULT_LGBM_NUM_BOOST_ROUND,
        early_stopping_rounds: int = DEFAULT_LGBM_EARLY_STOPPING_ROUNDS,
        val_frac: float = DEFAULT_LGBM_VAL_FRAC,
        use_huber_loss: bool = True,
        ensemble_specs: Sequence[tuple[int, int, int]] | None = None,
        pava_min_history: int = 200,
        loco_max_core_rows: int | None = None,
        loco_max_val_rows: int | None = None,
        workers: int = 1,
        threads_per_worker: int | None = None,
        num_threads: int = 1,
        seed: int = 20261223,
    ) -> None:
        if threads_per_worker is not None:
            if int(num_threads) != 1 and int(num_threads) != int(threads_per_worker):
                raise ValueError(
                    f"threads_per_worker ({threads_per_worker}) 与 num_threads ({num_threads}) 取值冲突"
                )
            eff_tpw = int(threads_per_worker)
        else:
            eff_tpw = int(num_threads)
        eff_workers, eff_tpw = validate_core_budget(workers, eff_tpw)

        eff_max_corr = _resolve_intra_corr_threshold(max_intra_corr, max_family_corr)
        self.registry = registry if registry is not None else build_default_feature_registry()
        self.purge_days = int(purge_days)
        self.max_intra_corr = float(eff_max_corr)
        self.max_family_corr = float(eff_max_corr)
        self.cluster_corr_threshold = float(cluster_corr_threshold)
        self.family_cluster_corr_threshold = float(family_cluster_corr_threshold)
        self.feature_fraction = float(feature_fraction)
        self.lambda_l2 = float(lambda_l2)
        self.phase1_warmup_only = bool(phase1_warmup_only)
        self.warmup_cutoff_date = str(warmup_cutoff_date)
        self.num_boost_round = int(num_boost_round)
        self.early_stopping_rounds = int(early_stopping_rounds)
        self.val_frac = float(val_frac)
        self.use_huber_loss = bool(use_huber_loss)
        self.ensemble_specs = ensemble_specs
        self.pava_min_history = int(pava_min_history)
        self.loco_max_core_rows = loco_max_core_rows
        self.loco_max_val_rows = loco_max_val_rows
        self.workers = eff_workers
        self.threads_per_worker = eff_tpw
        self.loco_num_threads = self.threads_per_worker
        self.num_threads = eff_tpw
        self.seed = int(seed)

    def _worker_cfg(self, feature_names: Sequence[str]) -> dict[str, Any]:
        return {
            "feature_names": tuple(str(c) for c in feature_names),
            "registry": self.registry,
            "purge_days": self.purge_days,
            "max_intra_corr": self.max_intra_corr,
            "cluster_corr_threshold": self.cluster_corr_threshold,
            "family_cluster_corr_threshold": self.family_cluster_corr_threshold,
            "feature_fraction": self.feature_fraction,
            "lambda_l2": self.lambda_l2,
            "num_boost_round": self.num_boost_round,
            "early_stopping_rounds": self.early_stopping_rounds,
            "val_frac": self.val_frac,
            "use_huber_loss": self.use_huber_loss,
            "ensemble_specs": self.ensemble_specs,
            "pava_min_history": self.pava_min_history,
            "loco_max_core_rows": self.loco_max_core_rows,
            "loco_max_val_rows": self.loco_max_val_rows,
            "threads_per_worker": self.threads_per_worker,
            "loco_num_threads": self.loco_num_threads,
        }

    def fit_predict_expanding_folds(
        self,
        *,
        X: np.ndarray,
        y_resid_bp: np.ndarray,
        feature_names: Sequence[str],
        dates: Sequence[str] | np.ndarray,
        day_idx: np.ndarray,
        maturity_day_idx: np.ndarray,
        trigger_kind: np.ndarray,
        confirmed_wakeup_mask: np.ndarray,
        fold_first_day_indices: Sequence[int],
        decision_at_ns: np.ndarray | None = None,
        l2_pre60s_valid_mask: np.ndarray | None = None,
        industry_id: np.ndarray | None = None,
        x_shm_spec: tuple[str, tuple[int, ...], str] | None = None,
        x_row_map: np.ndarray | None = None,
        _shm_names_sink: list[str] | None = None,
    ) -> dict[str, Any]:
        """按扩展折预测双体制 resid_edge_bp 与 resid_edge_lcb_bp（确定性种子、重轻交错调度与零冗余拷贝）。"""
        d_strs = [str(d)[:10] for d in dates]
        firewall_audit: dict[str, Any] | None = None
        if self.phase1_warmup_only:
            firewall_audit = assert_phase1_warmup_label_firewall(d_strs, cutoff_date=self.warmup_cutoff_date)

        n = len(d_strs)
        X_arr = np.asarray(X)
        row_map_arr: np.ndarray | None = None
        if x_row_map is not None:
            row_map_arr = np.asarray(x_row_map, dtype=np.int64)
            if row_map_arr.ndim != 1 or len(row_map_arr) != n:
                raise ValueError("x_row_map 必须为与 dates 等长的一维整数索引")
        y_arr = np.asarray(y_resid_bp, dtype=np.float64)
        d_arr = np.asarray(day_idx, dtype=np.int64)
        m_arr = np.asarray(maturity_day_idx, dtype=np.int64)
        tk = np.asarray(trigger_kind)
        cw = np.asarray(confirmed_wakeup_mask, dtype=bool)
        is_grid = tk == 0
        is_conf_wake = (~is_grid) & cw
        dropped_unconf_wake = int(np.sum((~is_grid) & (~cw)))

        pred_buy = np.full(n, np.nan, dtype=np.float64)
        pred_buy_lcb = np.full(n, np.nan, dtype=np.float64)
        pred_sell = np.full(n, np.nan, dtype=np.float64)
        pred_sell_lcb = np.full(n, np.nan, dtype=np.float64)
        regime_label = np.full(n, "dropped_unconfirmed_wakeup", dtype=object)
        regime_label[is_grid] = "grid18"
        regime_label[is_conf_wake] = "confirmed_wakeup"
        evaluated_mask = np.zeros(n, dtype=bool)

        sorted_fds = sorted({int(fd) for fd in fold_first_day_indices})
        fold_audits: list[dict[str, Any]] = []
        exec_tasks: list[tuple[int, str, int, int, int, int, int]] = []
        te_idx_by_key: dict[tuple[int, str], np.ndarray] = {}
        reg_order_map = {"grid18": 0, "confirmed_wakeup": 1}

        for f_i, fd in enumerate(sorted_fds):
            fd_next = sorted_fds[f_i + 1] if (f_i + 1) < len(sorted_fds) else (int(d_arr.max()) + 1 if n > 0 else fd + 1)
            strict_limit = fd - self.purge_days
            tr_base = (d_arr < strict_limit) & (m_arr < strict_limit)
            te_base = (d_arr >= fd) & (d_arr < fd_next)
            f_rec: dict[str, Any] = {
                "fold_idx": f_i,
                "first_day_idx": fd,
                "strict_limit_day_idx": strict_limit,
                "next_fold_day_idx": fd_next,
            }
            for reg_mask, reg_tag in (
                (is_grid, "grid18"),
                (is_conf_wake, "confirmed_wakeup"),
            ):
                n_tr = int(np.count_nonzero(tr_base & reg_mask))
                te_idx = np.flatnonzero(te_base & reg_mask)
                if len(te_idx) == 0:
                    f_rec[reg_tag] = {
                        "skipped": True,
                        "reason": "no_test_rows",
                        "pava_calibration_source": "skipped_no_fit",
                        "pava_uses_insample_tr_pred": False,
                    }
                    continue
                if n_tr < 30:
                    f_rec[reg_tag] = {
                        "skipped": True,
                        "reason": "insufficient_mature_train",
                        "n_train": n_tr,
                        "pava_calibration_source": "skipped_no_fit",
                        "pava_uses_insample_tr_pred": False,
                    }
                    continue
                te_idx_by_key[(f_i, reg_tag)] = te_idx
                exec_tasks.append((f_i, reg_tag, fd, fd_next, strict_limit, self.seed + f_i * 13, n_tr))
            fold_audits.append(f_rec)

        configure_worker_thread_env(self.threads_per_worker)
        results_map: dict[tuple[int, str], tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]] = {}
        mp_method_used: str | None = None
        shm_names_created: list[str] = []

        if self.workers > 1 and (len(exec_tasks) > 1 or (x_shm_spec is not None and len(exec_tasks) >= 1)):
            # 严禁 POSIX fork：Linux 优先 forkserver，其他/回退 spawn，并经 SharedMemory 零拷贝共享只读大面板
            ctx = get_safe_fold_mp_context()
            mp_method_used = ctx.get_start_method()
            dec_arr = None if decision_at_ns is None else np.asarray(decision_at_ns, dtype=np.int64)
            vm_arr = None if l2_pre60s_valid_mask is None else np.asarray(l2_pre60s_valid_mask)
            ind_arr: np.ndarray | None = None
            if industry_id is not None:
                raw_ind = np.asarray(industry_id)
                if raw_ind.dtype.hasobject:
                    _, ind_arr = np.unique(raw_ind.astype(str), return_inverse=True)
                    ind_arr = ind_arr.astype(np.int64, copy=False)
                else:
                    ind_arr = raw_ind

            # 重轻交错调度：最长 grid18 折 t=0 首发保 makespan，同时与轻量 confirmed_wakeup 折配对压低并发内存峰值
            heavy = sorted([t for t in exec_tasks if t[1] == "grid18"], key=lambda t: (-t[6], t[0]))
            light = sorted([t for t in exec_tasks if t[1] != "grid18"], key=lambda t: (-t[6], t[0]))
            sched_tasks: list[tuple[int, str, int, int, int, int, int]] = []
            for idx_i in range(max(len(heavy), len(light))):
                if idx_i < len(heavy):
                    sched_tasks.append(heavy[idx_i])
                if idx_i < len(light):
                    sched_tasks.append(light[idx_i])

            worker_cfg = self._worker_cfg(feature_names)
            t_pool0 = time.monotonic()
            with _SharedArrayPool() as shm_pool:
                if x_shm_spec is None:
                    shm_pool.put("X", X_arr)
                shm_pool.put("y", y_arr)
                shm_pool.put("d", d_arr)
                shm_pool.put("m", m_arr)
                shm_pool.put("tk", tk)
                shm_pool.put("cw", cw)
                if row_map_arr is not None:
                    shm_pool.put("row_map", row_map_arr)
                if dec_arr is not None:
                    shm_pool.put("dec", dec_arr)
                if vm_arr is not None:
                    shm_pool.put("vm", vm_arr)
                if ind_arr is not None:
                    shm_pool.put("ind", ind_arr)
                shm_names_created = list(shm_pool.created_names)
                if _shm_names_sink is not None:
                    _shm_names_sink.extend(shm_names_created)

                specs_copy = dict(shm_pool.specs)
                if x_shm_spec is not None:
                    specs_copy["X"] = x_shm_spec
                pool_size = min(self.workers, len(sched_tasks))
                n_total_tasks = len(sched_tasks)
                with ProcessPoolExecutor(
                    max_workers=pool_size,
                    mp_context=ctx,
                    initializer=_init_fold_worker,
                    initargs=(self.threads_per_worker, worker_cfg),
                ) as pool:
                    futs = [
                        pool.submit(_run_fold_regime_task, (f_i, reg_tag, fd, fd_next, s_lim, t_seed, specs_copy))
                        for (f_i, reg_tag, fd, fd_next, s_lim, t_seed, _n_tr) in sched_tasks
                    ]
                    done_cnt = 0
                    for fut in as_completed(futs):
                        f_i, reg_tag, pb, pbl, ps, psl, audit = fut.result()
                        results_map[(f_i, reg_tag)] = (te_idx_by_key[(f_i, reg_tag)], pb, pbl, ps, psl, audit)
                        done_cnt += 1
                        if n_total_tasks >= 6 and (
                            reg_tag == "grid18" or done_cnt % 4 == 0 or done_cnt == n_total_tasks
                        ):
                            print(
                                f"[fold_pool] done {done_cnt}/{n_total_tasks} "
                                f"fold={f_i} regime={reg_tag} n_train={audit.get('n_train_rows')} "
                                f"elapsed={time.monotonic() - t_pool0:.1f}s",
                                flush=True,
                            )
        elif exec_tasks:
            shm_x_local: shared_memory.SharedMemory | None = None
            x_raw: np.ndarray | None = None
            X_exec = X_arr
            if x_shm_spec is not None and X_arr.shape[0] == 0:
                shm_x_local = _open_shm_readonly(x_shm_spec[0])
                x_raw = np.ndarray(x_shm_spec[1], dtype=np.dtype(x_shm_spec[2]), buffer=shm_x_local.buf)
                x_raw.flags.writeable = False
                X_exec = x_raw[:, : len(feature_names)] if (x_raw.ndim == 2 and x_raw.shape[1] > len(feature_names)) else x_raw
            elif X_exec.ndim == 2 and X_exec.shape[1] > len(feature_names):
                X_exec = X_exec[:, : len(feature_names)]
            try:
                ind_base = None if industry_id is None else np.asarray(industry_id)
                dec_base = None if decision_at_ns is None else np.asarray(decision_at_ns, dtype=np.int64)
                vm_base = None if l2_pre60s_valid_mask is None else np.asarray(l2_pre60s_valid_mask)
                for f_i, reg_tag, fd, _fd_next, s_lim, task_seed, _n_tr in exec_tasks:
                    reg_mask = is_grid if reg_tag == "grid18" else is_conf_wake
                    tr_idx = np.flatnonzero((d_arr < s_lim) & (m_arr < s_lim) & reg_mask)
                    te_idx = te_idx_by_key[(f_i, reg_tag)]
                    tr_x_idx = tr_idx if row_map_arr is None else row_map_arr[tr_idx]
                    te_x_idx = te_idx if row_map_arr is None else row_map_arr[te_idx]
                    reg_cls = Grid18Model if reg_tag == "grid18" else ConfirmedWakeupModel
                    model = reg_cls(
                        registry=self.registry,
                        purge_days=self.purge_days,
                        max_intra_corr=self.max_intra_corr,
                        cluster_corr_threshold=self.cluster_corr_threshold,
                        family_cluster_corr_threshold=self.family_cluster_corr_threshold,
                        feature_fraction=self.feature_fraction,
                        lambda_l2=self.lambda_l2,
                        num_boost_round=self.num_boost_round,
                        early_stopping_rounds=self.early_stopping_rounds,
                        val_frac=self.val_frac,
                        use_huber_loss=self.use_huber_loss,
                        ensemble_specs=self.ensemble_specs,
                        pava_min_history=self.pava_min_history,
                        loco_max_core_rows=self.loco_max_core_rows,
                        loco_max_val_rows=self.loco_max_val_rows,
                        num_threads=self.threads_per_worker,
                        seed=task_seed,
                    )
                    ind_tr = None if ind_base is None else ind_base[tr_idx]
                    dec_tr = None if dec_base is None else dec_base[tr_idx]
                    dec_te = None if dec_base is None else dec_base[te_idx]
                    vm_tr = None if vm_base is None else vm_base[tr_idx]
                    vm_te = None if vm_base is None else vm_base[te_idx]
                    st = model.fit(
                        X_exec, y_arr[tr_idx], feature_names,
                        trigger_kind=tk[tr_idx],
                        day_idx=d_arr[tr_idx],
                        maturity_day_idx=m_arr[tr_idx],
                        first_day_k=fd,
                        decision_at_ns=dec_tr,
                        l2_pre60s_valid_mask=vm_tr,
                        industry_id=ind_tr,
                        row_indices=tr_x_idx,
                        loco_num_threads=self.loco_num_threads,
                    )
                    pb, pbl, ps, psl = model.predict_both_sides(
                        X_exec, feature_names,
                        trigger_kind=tk[te_idx],
                        decision_at_ns=dec_te,
                        l2_pre60s_valid_mask=vm_te,
                        row_indices=te_x_idx,
                    )
                    audit = dict(st.fold_audit)
                    audit["loco_num_threads"] = int(self.loco_num_threads)
                    results_map[(f_i, reg_tag)] = (te_idx, pb, pbl, ps, psl, audit)
            finally:
                X_exec = np.empty((0, 0), dtype=np.float32)
                x_raw = None
                if shm_x_local is not None:
                    try:
                        shm_x_local.close()
                    except Exception:
                        pass

        # 严格按 (fold_idx, regime) 升序确定性归并（与并发调度完成先后完全解耦）
        for (f_i, reg_tag) in sorted(results_map, key=lambda key: (key[0], reg_order_map[key[1]])):
            te_idx, pb, pbl, ps, psl, audit = results_map[(f_i, reg_tag)]
            pred_buy[te_idx] = pb
            pred_buy_lcb[te_idx] = pbl
            pred_sell[te_idx] = ps
            pred_sell_lcb[te_idx] = psl
            evaluated_mask[te_idx] = True
            fold_audits[f_i][reg_tag] = audit

        return {
            "firewall_audit": firewall_audit,
            "dropped_unconfirmed_wakeup_count": dropped_unconf_wake,
            "regime_label": regime_label,
            "evaluated_mask": evaluated_mask,
            "resid_edge_buy_bp": pred_buy,
            "resid_edge_buy_lcb_bp": pred_buy_lcb,
            "resid_edge_sell_bp": pred_sell,
            "resid_edge_sell_lcb_bp": pred_sell_lcb,
            "fold_audits": fold_audits,
            "parallel_audit": {
                "workers": self.workers,
                "threads_per_worker": self.threads_per_worker,
                "loco_num_threads": self.loco_num_threads,
                "total_cores": self.workers * self.threads_per_worker,
                "mp_start_method": mp_method_used,
                "n_exec_tasks": len(exec_tasks),
                "shm_segments_created": shm_names_created,
                "external_x_shm_reused": bool(x_shm_spec is not None),
                "schedule_policy": "interleaved_heavy_light",
                "shm_cleaned_up": True,
            },
        }
