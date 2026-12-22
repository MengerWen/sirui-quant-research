"""深市 XSHE 波次 1 全开发期双臂实证（Arm 1A 09:35 零前视基线 vs Arm 1B 全天 16 截点 + 异常唤醒）。

严格遵守已冻结的物理二极管 `dev_catalog.py`、评价内核 `eval_kernel.py` 与规格校验器 `wave_spec_schema.py`：
1. 启动前强校验冻结文件 SHA-256、AST 零裸读 Parquet 门禁与 `wave1_xshe_spec.json` (`inherited_trial_count == 3`)；
2. 因果时钟与送达契约：
   - 深市 `IF/IC/IM` 期指 1m 统一施加 `FUTURES_1M_DELIVERY_LAG_NS = 5s`（`HH:MM:00` 决策仅读 `<= HH:(MM-1)` 期指 bar，
     `09:31:00` 期指领滞严格置 `0.0`，因果包中 `available_at_ns = CLOCK_NS[m] + 5s`）；
   - 深市股票 `rq1m` 按规格卡显式声明为 `E_clock_proxy`（代理本机直连深交所 L2 逐笔实时聚合 1m OHLCV）；
   - `< 09:35` 早盘先验物理置 `0.0`；在 3 个分层代表日 (`PILOT`) 跨时段 (`09:31/09:35/10:35/13:50`) 上通过
     `eval_kernel.assert_causal_invariance`（未来截断差 == 0、未来扰动差 == 0、1-tick 投毒负控必捕获）；
3. 标签与折边界严格因果隔离：
   - Arm 1B 固定 16 网格行 (`grid_00..grid_15`) 与异时刻唤醒行 (`wake_00..wake_15`) 分桶隔离调用冻结 `compute_clean_label`；
   - 每个月度预测折 `first_day` 对 `dates < first_day` 中含跨折未成熟 F5 样本 (`maturity == "open"` 或 `>= first_day`)
     的边界训练日，仅用已成熟子集重算横截面 OLS 残差与 20 日波动率覆盖该折 LightGBM 训练与在线 PAVA 校准输入；
4. 向量化与批处理工程实现：
   - Arm 1B 每日单遍扫描 `(n_sub, 240)`、单日预解一次 Barra 投影矩阵、先算 `sel_mask` 再仅对命中点提取 42 维特征；
   - LightGBM 每折对 `dates < first_day` 仅构建 1 次 `base_ds.construct()`，10 目标经 `base_ds.subset().construct()`
     + `set_label()` 零重分箱复用，并按总线程预算 (`num_threads=16, force_col_wise=True`) 折级并发执行；
   - `pilot_gate` 与 `full` 统一启用预 fork 多进程池 + `SharedMemory` 零字符串 Pickle 分桶计算纯净标签，
     预计算 `same_day_f5_min` O(1) 同日顺延查表、批量 3m 流动性中位数、连续日切片 RankIC 与并行双锚评估；
5. 全时段事前盘口半价差按 Stage0 425 日 `book.json` 分板块×指数池×截点实测半价差对齐，
   调用冻结 `eval_kernel` 产出 `N=308` 成熟 OOF 日双锚点报告、配对 HAC(lag=5) 归因并更新 `trial_ledger.json` (`3 -> 4`)。
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from contextlib import nullcontext
import ctypes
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
import signal
import sys
import time
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from algobench.ml.baseline_fill_rules import DAY, MINUTE, SECOND

from . import dev_catalog, wave_spec_schema
from .dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
)
from .eval_kernel import (
    AnchorEvalResult,
    BookDepthTable,
    CleanLabelResult,
    DualAnchorReport,
    SignalEvent,
    TrialLedger,
    _barra_residualize_section,
    assert_causal_invariance,
    compare_dual_anchor_reports,
    compute_clean_label,
    eval_kernel_sha256,
    evaluate_dual_anchor,
    infer_board,
    paired_daily_hac,
    summarize_daily_series,
)
from .execution import END, FEE_BP, dev
from .experiment import _open_native_collection
from .gates import OOF, _predict, folds
from .inputs import PILOT, ROOT, bars_for, calendar, daily_bytes, read_bytes
from .stages234 import (
    LABEL_CLIP_BP,
    _load_pit_industries,
    _load_pit_pools,
    barra_residualize_day,
    pava_nondecreasing,
)
from .terrain import CLOCK, CUTOFF, POOLS, decode_l2, labels
from .transform import Recipe
from .wave_spec_schema import WaveSpec, load_and_validate_wave_spec

FROZEN_EVAL_KERNEL_SHA256 = "ac457a4700eab1fbaf5daa6baf1d1fb83addd5a6591162ba82d938439751cb29"
FROZEN_DEV_CATALOG_SHA256 = "a98f634ab1449a8e4e185d0d2b67e40e85229e21d5177f053a64e668e4885d4b"
FROZEN_WAVE_SPEC_SCHEMA_SHA256 = "2854ef3003805583a4e0591ed68fc2f24931d93b3a9368eedf09df9c45468673"
FROZEN_STAGE0_BOOK_SHA256 = "de830979fc4de7cbc0f0aca21ed5be1f1572a8b37e95f26b6cc93056e6540682"

XSHE_BOARDS = ("00", "300")
SIDES = ("buy", "sell")

# 米筐 IF/IC/IM 股指期货 1m 分钟线与沪市统一施加 +5s 送达缓冲（HH:MM:00 仅可读 <= HH:(MM-1) 期指 bar）
FUTURES_1M_DELIVERY_LAG_NS = 5 * SECOND

CLOCK_LABELS = tuple(labels(CLOCK))
CLOCK_NS = np.asarray(CLOCK, dtype=np.int64) * MINUTE
LABEL_TO_MIN_IDX = {lbl: idx for idx, lbl in enumerate(CLOCK_LABELS)}

# 1440 分钟整数查表，用于快速把 timestamp 映射至 0..239 交易分钟索引（-1 表示非连续交易分钟）
_HM_MIN_TO_IDX = np.full(1440, -1, dtype=np.int16)
for _m_i, _clk_min in enumerate(CLOCK.tolist()):
    _HM_MIN_TO_IDX[int(_clk_min)] = _m_i

CUTOFF_LABELS = tuple(labels(CUTOFF))
CUTOFF_NS = np.asarray(CUTOFF, dtype=np.int64) * MINUTE
CUTOFF_DURATION_MIN = np.maximum(1.0, np.diff(CUTOFF, prepend=CUTOFF[0]).astype(np.float64))
CUTOFF_DURATION_MIN[CUTOFF == 780] = 1.0
_CUTOFF_PREV_MINS = np.zeros(len(CUTOFF), dtype=np.float64)
for _k in range(len(CUTOFF)):
    _CUTOFF_PREV_MINS[_k] = float(np.sum(CUTOFF_DURATION_MIN[1:_k])) if _k >= 2 else 5.0

# 分钟索引 m (0..239) 对应的严格 <= CLOCK[m] 的最新 L2 截点索引 (0..87)
MINUTE_TO_L2_IDX = np.searchsorted(CUTOFF, CLOCK, side="right") - 1

POOL_TO_IDX = {p: i for i, p in enumerate(POOLS)}

GRID_16_LABELS = (
    "09:31", "09:35", "09:40", "09:45", "09:55",
    "10:05", "10:20", "10:35", "10:50", "11:05", "11:20",
    "13:05", "13:25", "13:50", "14:15", "14:35",
)
GRID_16_INDICES = tuple(LABEL_TO_MIN_IDX[c] for c in GRID_16_LABELS)
GRID_16_SET = frozenset(GRID_16_INDICES)

GRID_16_SLOT_KEYS = tuple(f"grid_{i:02d}" for i in range(len(GRID_16_LABELS)))
WAKE_16_SLOT_KEYS = tuple(f"wake_{i:02d}" for i in range(len(GRID_16_LABELS)))
BUCKET_SLOT_KEYS = GRID_16_SLOT_KEYS + WAKE_16_SLOT_KEYS
_BUCKET_SLOT_KEYS_ARR = np.asarray(BUCKET_SLOT_KEYS, dtype=object)
_MIN_TO_GRID_POS = np.clip(
    np.searchsorted(GRID_16_INDICES, np.arange(240), side="right") - 1,
    0,
    len(GRID_16_LABELS) - 1,
).astype(np.int16)

IDX_0931 = LABEL_TO_MIN_IDX["09:31"]  # 0
IDX_0935 = LABEL_TO_MIN_IDX["09:35"]  # 4
IDX_1120 = LABEL_TO_MIN_IDX["11:20"]  # 109
IDX_1129 = LABEL_TO_MIN_IDX["11:29"]  # 118
IDX_1301 = LABEL_TO_MIN_IDX["13:01"]  # 120
IDX_1435 = LABEL_TO_MIN_IDX["14:35"]  # 214
IDX_1456 = LABEL_TO_MIN_IDX["14:56"]  # 235
IDX_1457 = LABEL_TO_MIN_IDX["14:57"]  # 236

# 允许决策分钟：上午 09:31..11:20 (0..109) ∪ 下午 13:01..14:35 (120..214)
ALLOWED_ARM1B_MINUTES = np.asarray(
    (*range(IDX_0931, IDX_1120 + 1), *range(IDX_1301, IDX_1435 + 1)),
    dtype=np.int32,
)
_ALLOWED_IS_GRID = np.asarray([int(m) in GRID_16_SET for m in ALLOWED_ARM1B_MINUTES.tolist()], dtype=bool)
_ALLOWED_L2_IDX = MINUTE_TO_L2_IDX[ALLOWED_ARM1B_MINUTES].astype(np.intp)
_ALLOWED_SIN = np.sin(2.0 * math.pi * ALLOWED_ARM1B_MINUTES.astype(np.float64) / 240.0)
_ALLOWED_COS = np.cos(2.0 * math.pi * ALLOWED_ARM1B_MINUTES.astype(np.float64) / 240.0)

# 对齐双臂的 5 个持有期：Arm 1A 的 "11:29" 与 Arm 1B 的 "session_end"（上午至11:29、下午至14:56）严格一一配对
HORIZON_KEYS = ("15m", "30m", "60m", "session_end", "14:56")
ARM1A_HORIZON_DISPLAY = {
    "15m": "15m",
    "30m": "30m",
    "60m": "60m",
    "session_end": "11:29",
    "14:56": "14:56",
}
ARM1B_HORIZON_DISPLAY = {
    "15m": "15m",
    "30m": "30m",
    "60m": "60m",
    "session_end": "half_day_11:29_or_14:56",
    "14:56": "close_14:56",
}
PRIMARY_LEDGER_HORIZON = "session_end"
DEFAULT_SPEED_GATE_CEILING_SECONDS = 1200.0

ARM1A_AUX_FEATURES = (
    "ret_1m_0935_bp",
    "ret_3m_0935_bp",
    "ret_from_open_0935_bp",
    "overnight_gap_bp",
    "hl_range_0931_0935_bp",
    "vwap_dev_0931_0935_bp",
    "open5m_to_vs_prior20d",
    "open5m_to_vs_lag_amt",
    "dist_up_0935_bp",
    "dist_dn_0935_bp",
    "l2_0935_cancel_to_order_cum",
    "l2_0935_trade_to_order_cum",
    "l2_0935_fast1s_to_cancel_cum",
    "l2_0935_last1m_cancel_accel",
    "l2_0935_last1m_fast1s_accel",
    "l2_0930_auction_order_share",
    "fut_if_0935_lead_bp",
    "fut_ic_0935_lead_bp",
    "fut_im_0935_lead_bp",
    "fut_matched_0935_lead_bp",
    "prev_1d_ret_bp",
    "prev_5d_ret_bp",
    "prev_5d_vol_bp",
    "prev_intraday_bp",
    "log_circ_mcap",
    "sector_peer_ret_0935_bp",
    "idio_ret_0935_bp",
    "prior_half_spread_0935_bp",
)

# 前 21 项与 wave1_xshe_spec.json features_added 逐字对齐，后接 L2 增量/撤单加速度与异构交互项
ARM1B_FEATURES = (
    "ret_1m_lag0",
    "ret_3m_lag0",
    "ret_5m_lag0",
    "ret_15m_lag0",
    "ret_from_open",
    "ret_overnight_auction",
    "hl_range_1m",
    "vwap_dev_1m",
    "turnover_ratio_prior20d_slot",
    "dist_to_limit_up_bp",
    "dist_to_limit_down_bp",
    "fut_if_lead_1m",
    "fut_ic_lead_1m",
    "fut_im_lead_1m",
    "fut_lead_5m_beta_adj",
    "sector_peer_ret_1m",
    "sector_peer_ret_5m",
    "board_is_chinext300",
    "slot_sin_time",
    "slot_cos_time",
    "morning_szse344_prior_score_decayed",
    "l2_cancel_to_order_inc",
    "l2_trade_to_order_inc",
    "l2_fast_cancel_1s_to_cancel_inc",
    "l2_fast_cancel_1s_to_order_inc",
    "l2_cancel_to_order_cum",
    "l2_cancel_rate_accel",
    "l2_fast_cancel_1s_accel",
    "l2_order_intensity_vs_lag_amt",
    "turnover_z_prior20d_slot",
    "is_anomaly_wakeup",
    "cum_turnover_vs_lag_amt",
    "intraday_realized_vol_bp",
    "idio_ret_1m_bp",
    "idio_ret_5m_bp",
    "prev_1d_ret_bp",
    "prev_5d_ret_bp",
    "prev_5d_vol_bp",
    "log_circ_mcap",
    "limit_squeeze_interaction",
    "panic_dump_interaction",
    "prior_half_spread_bp",
)

WAKEUP_Z_THRESHOLD = 2.5
WAKEUP_ABS_RET_BP_THRESHOLD = 80.0
MORNING_PRIOR_DECAY_TAU_MIN = 60.0
LIMIT_EPS = 1e-4
SAME_DAY_F5_NONE = np.uint8(255)


def clock_and_delivery_contract_doc() -> dict[str, Any]:
    """统一时钟与外部数据送达契约声明（写入全部输出回执）。"""
    return {
        "stock_rq1m_clock_basis": "E_clock_proxy",
        "stock_rq1m_proxy_note": (
            "股票rq1m按规格卡声明为E_clock_proxy（代理本机直连深交所L2逐笔实时聚合1m OHLCV，"
            "极端行情重日与真实R-clock存在物理延迟差异）"
        ),
        "futures_1m_delivery_lag_ns": int(FUTURES_1M_DELIVERY_LAG_NS),
        "futures_1m_delivery_rule": (
            "available_at_ns = CLOCK_NS[m] + 5s; HH:MM:00决策仅读<=HH:(MM-1)期指bar; "
            "09:31:00期指领滞特征严格置0.0"
        ),
        "morning_prior_lt_0935_zeroed": True,
        "clean_label_bucket_isolation": "grid_00..grid_15与wake_00..wake_15分桶隔离调用compute_clean_label",
        "cross_fold_f5_boundary_recomputation": (
            "每折first_day对dates<first_day含跨折未成熟F5样本的边界日仅用已成熟子集重算OLS残差与20日波动率"
        ),
    }


def _disable_thp_for_process() -> None:
    """仅对当前进程及子进程关闭 Linux 透明大页 (PR_SET_THP_DISABLE=41)，避免长运行宿主机内存碎片下的同步大页整理卡顿。"""
    if os.name != "posix":
        return
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        libc.prctl.restype = ctypes.c_int
        libc.prctl(41, 1, 0, 0, 0)
    except Exception:
        pass


def _limit_blas_threads() -> None:
    """将 BLAS 后端线程数钳制为 1、限制 PyArrow 线程池并对本进程关闭 THP，杜绝 16 核 cgroup 下的核争用与同步大页整理停顿。"""
    _disable_thp_for_process()
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["MKL_NUM_THREADS"] = "1"
    os.environ["NUMEXPR_NUM_THREADS"] = "1"
    try:
        from threadpoolctl import threadpool_limits
        threadpool_limits(limits=1, user_api="blas")
    except Exception:
        pass
    try:
        import pyarrow as pa
        pa.set_cpu_count(2)
        pa.set_io_thread_count(4)
    except Exception:
        pass


def _single_thread_blas_ctx():
    try:
        from threadpoolctl import threadpool_limits
        return threadpool_limits(limits=1, user_api="blas")
    except Exception:
        return nullcontext()


_LIBC_MALLOC_TRIM: Any = None
if os.name == "posix":
    try:
        _libc = ctypes.CDLL("libc.so.6")
        _libc.malloc_trim.argtypes = [ctypes.c_size_t]
        _libc.malloc_trim.restype = ctypes.c_int
        _LIBC_MALLOC_TRIM = _libc.malloc_trim
    except Exception:
        _LIBC_MALLOC_TRIM = None


def _malloc_trim() -> None:
    """在 Linux glibc 下调用 `malloc_trim(0)` 立即将已释放堆页归还内核，压低 cgroup `memory.current/peak`。"""
    if _LIBC_MALLOC_TRIM is not None:
        try:
            _LIBC_MALLOC_TRIM(0)
        except Exception:
            pass


_SHM_SUPPORTS_TRACK = sys.version_info >= (3, 13)


def _open_shm_untracked(name: str) -> shared_memory.SharedMemory:
    """子进程挂载父进程已托管的 SharedMemory，在 Python 3.13+ 上传 `track=False` 避免冗余 resource_tracker 管道注册与假泄露告警。"""
    if _SHM_SUPPORTS_TRACK:
        return shared_memory.SharedMemory(name=name, track=False)
    return shared_memory.SharedMemory(name=name)


def _prefork_warmup_worker(_idx: int) -> int:
    time.sleep(0.05)
    return os.getpid()


def _prefork_pool_workers(pool: ProcessPoolExecutor, n_workers: int) -> int:
    """在父进程分配任何大张量前强制预 fork 满全部工兵进程，杜绝懒 fork 继承大张量触发 COW 内存放大。"""
    seen_pids: set[int] = set()
    for _ in range(3):
        futs = [pool.submit(_prefork_warmup_worker, i) for i in range(n_workers)]
        for fut in futs:
            seen_pids.add(int(fut.result()))
        if len(seen_pids) >= n_workers:
            break
    return len(seen_pids)


def _folds_from_sorted_day_idx(day_idx: np.ndarray, days_tuple: Sequence[str]) -> list[list[tuple[str, slice]]]:
    """基于已排序整数 `day_idx` 在 O(N) 整数比较下构建月度折块，替代对千万行 `<U10` 字符串数组反复执行 `np.unique`。"""
    n = len(day_idx)
    if n == 0:
        return []
    d_arr = np.asarray(day_idx, dtype=np.int32)
    if n > 1 and not bool(np.all(d_arr[:-1] <= d_arr[1:])):
        raise ValueError("_folds_from_sorted_day_idx: day_idx 必须单调非递减")
    changes = np.flatnonzero(d_arr[1:] != d_arr[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
    starts = np.r_[0, changes]
    stops = np.r_[changes, n]
    blocks: dict[str, list[tuple[str, slice]]] = {}
    for st, sp in zip(starts.tolist(), stops.tolist()):
        d_str = str(days_tuple[int(d_arr[st])])
        blocks.setdefault(d_str[:7], []).append((d_str, slice(st, sp)))
    return list(blocks.values())


def assert_dates_monotonic_nondecreasing(dates: Sequence[str] | np.ndarray, *, caller: str = "") -> None:
    """入口硬断言 `dates` 按 ISO 字符串单调非递减排序。"""
    arr = np.asarray(dates)
    if arr.ndim != 1:
        raise ValueError(f"{caller}: dates 必须为一维数组")
    if len(arr) > 1 and not bool(np.all(arr[:-1] <= arr[1:])):
        prefix = f"{caller}: " if caller else ""
        raise ValueError(f"{prefix}dates 必须按交易日单调非递减排序")


def assert_frozen_identities(
    book_json_path: str | Path | None = None,
    *,
    enforce_book_sha: bool = True,
) -> dict[str, str]:
    """运行时强断言冻结内核、物理二极管、规格校验器及 Stage0 book.json 的 SHA-256 未被篡改。"""
    k_sha = eval_kernel_sha256()
    if k_sha != FROZEN_EVAL_KERNEL_SHA256:
        raise RuntimeError(
            f"eval_kernel.py SHA-256 违约: 实测 {k_sha} != 冻结值 {FROZEN_EVAL_KERNEL_SHA256}"
        )
    c_sha = file_sha256(Path(dev_catalog.__file__).resolve())
    if c_sha != FROZEN_DEV_CATALOG_SHA256:
        raise RuntimeError(
            f"dev_catalog.py SHA-256 违约: 实测 {c_sha} != 冻结值 {FROZEN_DEV_CATALOG_SHA256}"
        )
    w_sha = file_sha256(Path(wave_spec_schema.__file__).resolve())
    if w_sha != FROZEN_WAVE_SPEC_SCHEMA_SHA256:
        raise RuntimeError(
            f"wave_spec_schema.py SHA-256 违约: 实测 {w_sha} != 冻结值 {FROZEN_WAVE_SPEC_SCHEMA_SHA256}"
        )

    pkg_root = Path(__file__).resolve().parent
    ast_violations = scan_ast_raw_parquet_violations(pkg_root)
    if ast_violations:
        raise RuntimeError(f"检测到绕过 DevSealedCatalog 的裸 Parquet 调用: {ast_violations}")

    out = {
        "eval_kernel_sha256": k_sha,
        "dev_catalog_sha256": c_sha,
        "wave_spec_schema_sha256": w_sha,
    }
    if book_json_path is not None:
        b_sha = file_sha256(Path(book_json_path))
        if enforce_book_sha and b_sha != FROZEN_STAGE0_BOOK_SHA256:
            raise RuntimeError(
                f"Stage0 book.json SHA-256 违约: 实测 {b_sha} != 冻结值 {FROZEN_STAGE0_BOOK_SHA256}"
            )
        out["book_json_sha256"] = b_sha
    return out


class Stage0HalfSpreadTable:
    """Stage0 425 日 book.json 分板块 (`00`/`300`) × 指数池 (`300`/`500`/`1000`/`2000`/`other`) × 截点实测半价差只读查询表。"""

    def __init__(self, cutoffs_ns: Sequence[int], spread_bp: np.ndarray) -> None:
        self.cutoffs_ns = np.asarray(cutoffs_ns, dtype=np.int64)
        if self.cutoffs_ns.ndim != 1 or len(self.cutoffs_ns) == 0 or np.any(np.diff(self.cutoffs_ns) <= 0):
            raise ValueError("cutoffs_ns 必须严格递增且非空")
        arr = np.asarray(spread_bp, dtype=np.float64)
        if arr.shape != (2, len(POOLS), len(self.cutoffs_ns)):
            raise ValueError(f"半价差矩阵形状不符: {arr.shape}")
        if not np.isfinite(arr).all() or np.any(arr <= 0.0):
            raise ValueError("实测半价差必须全部有限且严格为正，严禁零价差低估成本")
        self.spread_bp = arr
        pos_240 = np.searchsorted(self.cutoffs_ns, CLOCK_NS, side="left")
        self._pos_240 = np.clip(pos_240, 0, len(self.cutoffs_ns) - 1)
        self.minute_spread_bp = self.spread_bp[:, :, self._pos_240]  # shape: (2, 5, 240)

    @classmethod
    def from_stage0_book_json(cls, book_doc: Mapping[str, Any]) -> Stage0HalfSpreadTable:
        cutoffs_str = book_doc["cutoffs"]
        cutoffs_ns = [BookDepthTable._hhmm_to_ns(c) for c in cutoffs_str]
        n_bins = len(cutoffs_ns)
        scale = float(book_doc.get("scale", 1_000_000))
        pool_key_map = {
            "300": "csi300",
            "500": "csi500",
            "1000": "csi1000",
            "2000": "csi2000",
            "other": "other",
        }
        board_key_map = {0: ("00", "XSHE.main"), 1: ("300", "XSHE.chinext")}
        spread_bp = np.full((2, len(POOLS), n_bins), np.nan, dtype=np.float64)

        groups = book_doc.get("groups", {})
        for b_idx, (_, g_pref) in board_key_map.items():
            for p_idx, p_name in enumerate(POOLS):
                g_name = f"{g_pref}.{pool_key_map[p_name]}"
                if g_name not in groups:
                    raise ValueError(f"Stage0 book.json 缺少深市分组 {g_name}")
                g_entry = groups[g_name]
                cols = list(g_entry["columns"])
                vals = np.asarray(g_entry["values"], dtype=np.float64)
                col_map = {c: i for i, c in enumerate(cols)}
                if "book.half_spread_bp" in col_map:
                    raw_hs = vals[:, col_map["book.half_spread_bp"]].copy()
                else:
                    v_cnt = vals[:, col_map["book.valid"]]
                    hs_sum = vals[:, col_map["book.half_spread"]]
                    raw_hs = np.divide(
                        hs_sum,
                        v_cnt * scale,
                        out=np.full(n_bins, np.nan),
                        where=v_cnt > 0,
                    )
                pos_valid = np.flatnonzero(np.isfinite(raw_hs) & (raw_hs > 0.0))
                if not len(pos_valid):
                    raise ValueError(f"分组 {g_name} 无任何有效正半价差观测")
                filled = np.interp(np.arange(n_bins), pos_valid, raw_hs[pos_valid])
                spread_bp[b_idx, p_idx, :] = filled

        return cls(cutoffs_ns, spread_bp)

    def lookup_bp(self, board: str, pool: str, clock_ns: int) -> float:
        b_idx = 1 if infer_board("", explicit_board=board) == "300" else 0
        p_idx = POOL_TO_IDX.get(pool, POOL_TO_IDX["other"])
        t_mod = int(clock_ns % DAY)
        pos = int(np.searchsorted(self.cutoffs_ns, t_mod, side="left"))
        pos = min(max(pos, 0), len(self.cutoffs_ns) - 1)
        return float(self.spread_bp[b_idx, p_idx, pos])

    def lookup_minute_vec(
        self,
        is_chinext: np.ndarray,
        pool_idx: np.ndarray,
        minute_idx: np.ndarray | int,
    ) -> np.ndarray:
        b_idx = np.asarray(is_chinext, dtype=np.intp)
        p_idx = np.asarray(pool_idx, dtype=np.intp)
        m_idx = np.asarray(minute_idx, dtype=np.intp)
        return self.minute_spread_bp[b_idx, p_idx, m_idx]


def exit_minute_for_horizon(entry_min_idx: int, horizon_key: str) -> int:
    """将建仓决策分钟索引 `m_in` 映射至同一交易日合规连续竞价退出决策分钟索引 `m_out` (`<= 14:56`)。"""
    if not (0 <= entry_min_idx <= IDX_1435) or entry_min_idx == 119:
        raise ValueError(f"建仓分钟索引超出允许区间: {entry_min_idx}")
    if horizon_key == "15m":
        raw_out = min(entry_min_idx + 15, IDX_1456)
    elif horizon_key == "30m":
        raw_out = min(entry_min_idx + 30, IDX_1456)
    elif horizon_key == "60m":
        raw_out = min(entry_min_idx + 60, IDX_1456)
    elif horizon_key == "session_end":
        raw_out = IDX_1129 if entry_min_idx <= 116 else IDX_1456
    elif horizon_key == "14:56":
        raw_out = IDX_1456
    else:
        raise ValueError(f"未知持有期标识: {horizon_key!r}")

    if raw_out == 119:
        raw_out = IDX_1129 if entry_min_idx + 1 < IDX_1129 else IDX_1301
    if raw_out <= entry_min_idx + 1:
        raise ValueError(f"退出时点未严格晚于建仓执行窗终点: entry={entry_min_idx}, exit={raw_out}")
    return int(raw_out)


_EXIT_MINUTE_LUT: dict[str, np.ndarray] = {}
for _hk in HORIZON_KEYS:
    _lut = np.full(240, -1, dtype=np.int32)
    for _m in ALLOWED_ARM1B_MINUTES.tolist():
        _lut[_m] = exit_minute_for_horizon(_m, _hk)
    _EXIT_MINUTE_LUT[_hk] = _lut


def nearest_grid_slot_key(minute_idx: int) -> str:
    """将任意日内触发分钟映射至 `<= decision_at` 的最近 16 截点标签。"""
    pos = int(np.searchsorted(GRID_16_INDICES, minute_idx, side="right")) - 1
    pos = max(0, min(pos, len(GRID_16_LABELS) - 1))
    return GRID_16_LABELS[pos]


def causal_bucket_slot_key(minute_idx: int, is_wakeup: bool) -> str:
    """将日内触发分钟映射至严格隔离的因果分桶键：
    - 固定 16 网格行 -> `'grid_00'..'grid_15'`
    - 异时刻唤醒行 -> `'wake_00'..'wake_15'`（严格向前取 `<= decision_at` 的最近截点桶号）
    """
    pos = int(np.searchsorted(GRID_16_INDICES, minute_idx, side="right")) - 1
    pos = max(0, min(pos, len(GRID_16_LABELS) - 1))
    return WAKE_16_SLOT_KEYS[pos] if is_wakeup else GRID_16_SLOT_KEYS[pos]


def _clean_label_slot_worker(payload: dict[str, Any]) -> tuple[np.ndarray, CleanLabelResult]:
    idx = payload.pop("_row_indices")
    with _single_thread_blas_ctx():
        res = compute_clean_label(**payload)
    return idx, res


def _compute_clean_label_bucket_exact(
    *,
    day_idx: np.ndarray,
    ind_id: np.ndarray,
    log_mcap: np.ndarray,
    entry_bid1: np.ndarray,
    entry_ask1: np.ndarray,
    exit_bid1: np.ndarray,
    exit_ask1: np.ndarray,
    exit_bid_ok: np.ndarray,
    exit_ask_ok: np.ndarray,
    side: str,
    f5_px: np.ndarray,
    f5_dcode: np.ndarray,
    term_px: np.ndarray,
    days_tuple: tuple[str, ...],
    through_date: str = END,
    lookback_days: int = 20,
    initial_vol_bp: float = 100.0,
    vol_floor_bp: float = 1.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, str]:
    """单分桶向量化无损加速算子（调用冻结 `eval_kernel._barra_residualize_section`，与冻结 `compute_clean_label` 逐位 0-ULP 等价）。

    - 对无跨日未成熟 F5 的过往交易日直接复用首次截面残差与 `ddof=1` 标准差，消除 20 日回看中 20× 重复 SVD；
    - 对存在跨日未成熟 F5 (`mat_code < 0` 或 `mat_code >= d_cur`) 的 `(d_prev, d_cur)` 对仍按冻结内核在已成熟子集上重算残差与波动率。
    """
    if side not in SIDES:
        raise ValueError(f"side 必须为 'buy' 或 'sell': {side!r}")
    dev(through_date)
    n = len(day_idx)
    if n == 0:
        raise ValueError("训练标签输入不能为空")

    b_in = np.asarray(entry_bid1, dtype=np.float64)
    a_in = np.asarray(entry_ask1, dtype=np.float64)
    b_out = np.asarray(exit_bid1, dtype=np.float64)
    a_out = np.asarray(exit_ask1, dtype=np.float64)
    if not (np.isfinite(b_in).all() and np.isfinite(a_in).all() and (b_in > 0.0).all() and (a_in >= b_in).all()):
        raise ValueError("训练样本池入场必须具备合法事前双边报价 (0 < bid1 <= ask1)")

    entry_mid = 0.5 * (b_in + a_in)
    b_ok = np.asarray(exit_bid_ok, dtype=bool) & np.isfinite(b_out) & (b_out > 0.0)
    a_ok = np.asarray(exit_ask_ok, dtype=bool) & np.isfinite(a_out) & (a_out > 0.0)
    both_ok = b_ok & a_ok & (a_out >= b_out)
    need_bid = side == "buy"
    own_side_ok = b_ok if need_bid else a_ok

    d_i32 = np.asarray(day_idx, dtype=np.int32)
    f5_p = np.asarray(f5_px, dtype=np.float64)
    f5_dc = np.asarray(f5_dcode, dtype=np.int16)
    t_p = np.asarray(term_px, dtype=np.float64)

    f5_deferred = (~both_ok) & (~own_side_ok)
    exit_px = np.empty(n, dtype=np.float64)
    mat_code = d_i32.astype(np.int16)

    if np.any(both_ok):
        exit_px[both_ok] = 0.5 * (b_out[both_ok] + a_out[both_ok])
    only_own = (~both_ok) & own_side_ok
    if np.any(only_own):
        exit_px[only_own] = b_out[only_own] if need_bid else a_out[only_own]

    if np.any(f5_deferred):
        def_idx = np.flatnonzero(f5_deferred)
        fp_d = f5_p[def_idx]
        tp_d = t_p[def_idx]
        dc_d = f5_dc[def_idx]
        cur_d = d_i32[def_idx]
        has_f5 = np.isfinite(fp_d) & (fp_d > 0.0)
        has_term = (~has_f5) & np.isfinite(tp_d) & (tp_d > 0.0)
        if not bool(np.all(has_f5 | has_term)):
            raise ValueError("退出锁死样本未提供有效 F5 顺延价或终端估值价")
        if np.any(has_f5):
            ok_dc = dc_d[has_f5]
            ok_cur = cur_d[has_f5]
            if np.any((ok_dc >= 0) & (ok_dc < ok_cur)):
                raise ValueError("F5 顺延成熟日早于建仓日")
            idx_f5 = def_idx[has_f5]
            exit_px[idx_f5] = fp_d[has_f5]
            mat_code[idx_f5] = ok_dc
        if np.any(has_term):
            idx_tm = def_idx[has_term]
            exit_px[idx_tm] = tp_d[has_term]
            mat_code[idx_tm] = np.int16(-1)

    ret = (exit_px / entry_mid - 1.0) if need_bid else (entry_mid / exit_px - 1.0)
    gross_clean_bp = ret * 1e4
    if not np.isfinite(gross_clean_bp).all():
        raise ValueError("纯净标签存在非有限值 (NaN/Inf)，违反零幸存者偏差契约")

    # 按单调 day_idx 建立连续切片（若输入未排序则稳定排序回退）
    is_sorted = (n <= 1) or bool(np.all(d_i32[:-1] <= d_i32[1:]))
    if is_sorted:
        changes = np.flatnonzero(d_i32[1:] != d_i32[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
        starts = np.r_[0, changes]
        stops = np.r_[changes, n]
        uniq_dc = d_i32[starts]
        sec_idx_list: list[slice | np.ndarray] = [slice(int(st), int(sp)) for st, sp in zip(starts.tolist(), stops.tolist())]
    else:
        ord_d = np.argsort(d_i32, kind="stable")
        ds = d_i32[ord_d]
        changes = np.flatnonzero(ds[1:] != ds[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
        starts = np.r_[0, changes]
        stops = np.r_[changes, n]
        uniq_dc = ds[starts]
        sec_idx_list = [ord_d[int(st):int(sp)] for st, sp in zip(starts.tolist(), stops.tolist())]

    mcap_arr = np.asarray(log_mcap, dtype=np.float64)
    ind_arr = np.asarray(ind_id, dtype=np.int32)
    n_u = len(uniq_dc)
    residual_bp = np.empty(n, dtype=np.float64)
    day_full_vol = np.full(n_u, np.nan, dtype=np.float64)
    day_len = np.empty(n_u, dtype=np.int32)
    day_has_open = np.zeros(n_u, dtype=bool)
    day_max_mat = np.full(n_u, -1, dtype=np.int32)

    for u in range(n_u):
        idx = sec_idx_list[u]
        res_u = _barra_residualize_section(gross_clean_bp[idx], mcap_arr[idx], ind_arr[idx])
        residual_bp[idx] = res_u
        cnt_u = len(res_u)
        day_len[u] = cnt_u
        if cnt_u >= 2:
            day_full_vol[u] = float(np.std(res_u, ddof=1))
        mc_u = mat_code[idx]
        if np.any(mc_u < 0):
            day_has_open[u] = True
        if cnt_u > 0:
            day_max_mat[u] = int(np.max(mc_u))

    hist20d_vol = np.empty(n, dtype=np.float64)
    for pos_d in range(n_u):
        d_cur_code = int(uniq_dc[pos_d])
        prior_vols: list[float] = []
        for prev_pos in range(pos_d - 1, -1, -1):
            if (not day_has_open[prev_pos]) and (day_max_mat[prev_pos] < d_cur_code):
                if day_len[prev_pos] >= 2:
                    prior_vols.append(float(day_full_vol[prev_pos]))
                    if len(prior_vols) >= lookback_days:
                        break
            else:
                p_idx = sec_idx_list[prev_pos]
                mc_p = mat_code[p_idx]
                ok_m = (mc_p >= 0) & (mc_p < d_cur_code)
                if int(np.sum(ok_m)) >= 2:
                    if isinstance(p_idx, slice):
                        g_m = gross_clean_bp[p_idx][ok_m]
                        mc_m = mcap_arr[p_idx][ok_m]
                        in_m = ind_arr[p_idx][ok_m]
                    else:
                        m_idx = p_idx[ok_m]
                        g_m = gross_clean_bp[m_idx]
                        mc_m = mcap_arr[m_idx]
                        in_m = ind_arr[m_idx]
                    mat_resid = _barra_residualize_section(g_m, mc_m, in_m)
                    prior_vols.append(float(np.std(mat_resid, ddof=1)))
                    if len(prior_vols) >= lookback_days:
                        break
        vol_est = max(vol_floor_bp, float(np.mean(prior_vols))) if prior_vols else float(initial_vol_bp)
        hist20d_vol[sec_idx_list[pos_d]] = vol_est

    standardized = residual_bp / hist20d_vol
    if not (np.isfinite(residual_bp).all() and np.isfinite(standardized).all()):
        raise ValueError("标准化纯净标签出现 NaN/Inf")

    return (
        gross_clean_bp,
        residual_bp,
        hist20d_vol,
        standardized,
        mat_code,
        f5_deferred,
        eval_kernel_sha256(),
    )


def _clean_label_shm_bucket_worker(task: tuple[Any, ...]) -> tuple[str, str, int, str]:
    """基于 SharedMemory 的零字符串 Pickle 分桶工兵：本地切片后执行无损等价内核残差与 20 日波动率标准化，并按需与 `eval_kernel.compute_clean_label` 逐位复核。"""
    (
        h_key,
        side,
        bucket_id,
        n_rows,
        row_start,
        row_stop,
        days_tuple,
        through_date,
        in_shm_names,
        out_shm_names,
        verify_against_kernel,
    ) = task

    shms: list[shared_memory.SharedMemory] = []

    def _open(name: str, shape: tuple[int, ...], dtype: Any) -> np.ndarray:
        s = _open_shm_untracked(name)
        shms.append(s)
        return np.ndarray(shape, dtype=dtype, buffer=s.buf)

    try:
        order = _open(in_shm_names["order"], (n_rows,), np.int32)
        rows = order[row_start:row_stop]
        m = len(rows)

        day_idx = _open(in_shm_names["day_idx"], (n_rows,), np.int32)[rows]
        ind_id = _open(in_shm_names["ind_id"], (n_rows,), np.int32)[rows]
        log_mcap = _open(in_shm_names["log_mcap"], (n_rows,), np.float64)[rows]
        pre_bid1 = _open(in_shm_names["pre_bid1"], (n_rows,), np.float64)[rows]
        pre_ask1 = _open(in_shm_names["pre_ask1"], (n_rows,), np.float64)[rows]
        exit_bid1 = _open(in_shm_names["exit_bid1"], (n_rows,), np.float64)[rows]
        exit_ask1 = _open(in_shm_names["exit_ask1"], (n_rows,), np.float64)[rows]
        exit_bid_ok = _open(in_shm_names["exit_bid_ok"], (n_rows,), np.bool_)[rows]
        exit_ask_ok = _open(in_shm_names["exit_ask_ok"], (n_rows,), np.bool_)[rows]
        f5_px = _open(in_shm_names["f5_px"], (n_rows,), np.float64)[rows]
        f5_dcode = _open(in_shm_names["f5_dcode"], (n_rows,), np.int16)[rows]
        term_px = _open(in_shm_names["term_px"], (n_rows,), np.float64)[rows]

        with _single_thread_blas_ctx():
            gross, resid, vol20, std_lbl, mat_codes, f5_def, k_sha = _compute_clean_label_bucket_exact(
                day_idx=day_idx,
                ind_id=ind_id,
                log_mcap=log_mcap,
                entry_bid1=pre_bid1,
                entry_ask1=pre_ask1,
                exit_bid1=exit_bid1,
                exit_ask1=exit_ask1,
                exit_bid_ok=exit_bid_ok,
                exit_ask_ok=exit_ask_ok,
                side=side,
                f5_px=f5_px,
                f5_dcode=f5_dcode,
                term_px=term_px,
                days_tuple=days_tuple,
                through_date=through_date,
            )
            if verify_against_kernel:
                days_arr = np.asarray(days_tuple, dtype=object)
                b_dates = days_arr[day_idx]
                b_f5_mat = np.where(f5_dcode >= 0, days_arr[np.maximum(f5_dcode, 0)], "open")
                ref = compute_clean_label(
                    dates=b_dates,
                    entry_bid1=pre_bid1,
                    entry_ask1=pre_ask1,
                    exit_bid1=exit_bid1,
                    exit_ask1=exit_ask1,
                    exit_bid_ok=exit_bid_ok,
                    exit_ask_ok=exit_ask_ok,
                    side=side,
                    slot_keys=None,
                    industry_codes=ind_id,
                    log_mcap=log_mcap,
                    adj_ratio=np.ones(m, dtype=np.float64),
                    f5_settlement_prices=f5_px,
                    f5_maturity_dates=b_f5_mat,
                    terminal_mark_prices=term_px,
                    through_date=through_date,
                )
                day_to_code = {d: i for i, d in enumerate(days_tuple)}
                ref_mc = np.array(
                    [-1 if m_str == "open" else day_to_code[m_str] for m_str in ref.maturity_dates.tolist()],
                    dtype=np.int16,
                )
                if not (
                    np.array_equal(gross, ref.gross_clean_bp)
                    and np.array_equal(resid, ref.residual_bp)
                    and np.array_equal(vol20, ref.hist20d_slot_vol_bp)
                    and np.array_equal(std_lbl, ref.standardized_label)
                    and np.array_equal(mat_codes, ref_mc)
                    and np.array_equal(f5_def, ref.f5_deferred)
                ):
                    raise RuntimeError(
                        f"分桶 ({h_key}, {side}, bucket={bucket_id}) 无损加速算子与冻结 compute_clean_label 存在逐位差异"
                    )

        out_gross = _open(out_shm_names["gross"], (n_rows,), np.float64)
        out_resid = _open(out_shm_names["resid"], (n_rows,), np.float64)
        out_vol20 = _open(out_shm_names["vol20"], (n_rows,), np.float64)
        out_std = _open(out_shm_names["std"], (n_rows,), np.float64)
        out_mat_code = _open(out_shm_names["mat_code"], (n_rows,), np.int16)
        out_f5_def = _open(out_shm_names["f5_def"], (n_rows,), np.bool_)

        out_gross[rows] = gross
        out_resid[rows] = resid
        out_vol20[rows] = vol20
        out_std[rows] = std_lbl
        out_mat_code[rows] = mat_codes
        out_f5_def[rows] = f5_def
        return h_key, side, bucket_id, k_sha
    finally:
        for s in shms:
            try:
                s.close()
            except Exception:
                pass


def compute_clean_label_by_slot(
    *,
    dates: np.ndarray,
    entry_bid1: np.ndarray,
    entry_ask1: np.ndarray,
    exit_bid1: np.ndarray,
    exit_ask1: np.ndarray,
    exit_bid_ok: np.ndarray,
    exit_ask_ok: np.ndarray,
    side: str,
    slot_keys: np.ndarray,
    industry_codes: np.ndarray,
    log_mcap: np.ndarray,
    adj_ratio: np.ndarray,
    f5_settlement_prices: np.ndarray,
    f5_maturity_dates: np.ndarray,
    terminal_mark_prices: np.ndarray,
    through_date: str = END,
    executor: ProcessPoolExecutor | None = None,
) -> CleanLabelResult:
    """按 `slot_key` 分桶隔离并行调用冻结 `eval_kernel.compute_clean_label`。

    每个分桶传 `slot_keys=None` 省去内核内部槽位字符串重复扫描，与整表分桶调用逐位 100% 等价。
    """
    n = len(dates)
    uniq_slots = sorted(set(slot_keys.tolist()))
    if len(uniq_slots) <= 1:
        res = compute_clean_label(
            dates=dates,
            entry_bid1=entry_bid1,
            entry_ask1=entry_ask1,
            exit_bid1=exit_bid1,
            exit_ask1=exit_ask1,
            exit_bid_ok=exit_bid_ok,
            exit_ask_ok=exit_ask_ok,
            side=side,
            slot_keys=None,
            industry_codes=industry_codes,
            log_mcap=log_mcap,
            adj_ratio=adj_ratio,
            f5_settlement_prices=f5_settlement_prices,
            f5_maturity_dates=f5_maturity_dates,
            terminal_mark_prices=terminal_mark_prices,
            through_date=through_date,
        )
        return CleanLabelResult(
            dates=res.dates,
            slot_keys=np.asarray(slot_keys, dtype=str),
            side=res.side,
            gross_clean_bp=res.gross_clean_bp,
            residual_bp=res.residual_bp,
            hist20d_slot_vol_bp=res.hist20d_slot_vol_bp,
            standardized_label=res.standardized_label,
            maturity_dates=res.maturity_dates,
            f5_deferred=res.f5_deferred,
            kernel_sha256=res.kernel_sha256,
        )

    tasks: list[dict[str, Any]] = []
    for s_key in uniq_slots:
        idx = np.flatnonzero(slot_keys == s_key)
        tasks.append({
            "_row_indices": idx,
            "dates": dates[idx],
            "entry_bid1": entry_bid1[idx],
            "entry_ask1": entry_ask1[idx],
            "exit_bid1": exit_bid1[idx],
            "exit_ask1": exit_ask1[idx],
            "exit_bid_ok": exit_bid_ok[idx],
            "exit_ask_ok": exit_ask_ok[idx],
            "side": side,
            "slot_keys": None,
            "industry_codes": industry_codes[idx],
            "log_mcap": log_mcap[idx],
            "adj_ratio": adj_ratio[idx],
            "f5_settlement_prices": f5_settlement_prices[idx],
            "f5_maturity_dates": f5_maturity_dates[idx],
            "terminal_mark_prices": terminal_mark_prices[idx],
            "through_date": through_date,
        })

    gross = np.empty(n, dtype=np.float64)
    resid = np.empty(n, dtype=np.float64)
    vol20 = np.empty(n, dtype=np.float64)
    std_lbl = np.empty(n, dtype=np.float64)
    mat_d = np.empty(n, dtype=object)
    f5_def = np.zeros(n, dtype=bool)
    k_sha = eval_kernel_sha256()

    iterator = executor.map(_clean_label_slot_worker, tasks) if executor is not None else map(_clean_label_slot_worker, tasks)
    for idx, part in iterator:
        gross[idx] = part.gross_clean_bp
        resid[idx] = part.residual_bp
        vol20[idx] = part.hist20d_slot_vol_bp
        std_lbl[idx] = part.standardized_label
        mat_d[idx] = part.maturity_dates
        f5_def[idx] = part.f5_deferred
        k_sha = part.kernel_sha256

    return CleanLabelResult(
        dates=np.asarray(dates, dtype=str),
        slot_keys=np.asarray(slot_keys, dtype=str),
        side=side,
        gross_clean_bp=gross,
        residual_bp=resid,
        hist20d_slot_vol_bp=vol20,
        standardized_label=std_lbl,
        maturity_dates=mat_d.astype(str),
        f5_deferred=f5_def,
        kernel_sha256=k_sha,
    )


@dataclass
class _CompactCleanLabel:
    """内部紧凑纯净标签容器：用 `int16 mat_code`（2B）替代 `<U10` 成熟日字符串（40B，省 20× 内存），
    并允许在边界覆写预缓存与 SHM 拷贝后逐项释放重缓冲，保持与 `CleanLabelResult` 0-ULP 逐位等价。
    """

    dates: np.ndarray
    slot_keys: np.ndarray
    side: str
    residual_bp: np.ndarray
    hist20d_slot_vol_bp: np.ndarray | None
    standardized_label: np.ndarray | None
    gross_clean_bp: np.ndarray | None
    mat_code: np.ndarray | None
    f5_deferred: np.ndarray | None
    days_tuple: tuple[str, ...]
    kernel_sha256: str

    @property
    def maturity_dates(self) -> np.ndarray:
        if self.mat_code is None:
            raise RuntimeError("mat_code 已在预缓存后释放，请经 CleanLabelFoldIndex.matured_train_overrides 访问")
        days_arr = np.asarray(self.days_tuple, dtype="<U10")
        return np.where(self.mat_code >= 0, days_arr[np.maximum(self.mat_code, 0)], "open")


def _compute_board_clean_labels_shm(
    *,
    day_idx: np.ndarray,
    ind_id: np.ndarray,
    log_mcap: np.ndarray,
    bucket_id: np.ndarray,
    days_tuple: tuple[str, ...],
    ind_vocab_tuple: tuple[str, ...],
    entry_cache: Mapping[str, np.ndarray],
    qf_by_h: Mapping[str, Mapping[str, np.ndarray]] | None,
    through_date: str,
    dates_shared: np.ndarray,
    slot_keys_shared: np.ndarray,
    executor: ProcessPoolExecutor | None,
    m_out_by_h: Mapping[str, np.ndarray] | None = None,
    compact: bool = False,
    resolve_horizon_fn: Callable[[str], dict[str, np.ndarray]] | None = None,
) -> dict[str, CleanLabelResult | _CompactCleanLabel]:
    """用 SharedMemory + 预 fork 多进程池批量计算单板 10 目标 (`5 horizons × 2 sides`) 的分桶隔离纯净标签。

    - 每个 `(horizon, side, bucket_id)` 仅传轻量索引元组，彻底消除千万行字符串 Pickle IPC；
    - 先算 `14:56` 基准，对 `session_end / 60m / 30m / 15m` 中与 `14:56` 具有逐行相同 `m_out == IDX_1456` 的孤立桶无损复用，
      保持与全量重复调用 `compute_clean_label` 逐位 100% 等价；
    - 当 `compact=True` 且提供 `resolve_horizon_fn` 时，按波次按需解析退出向量并在波次结束后立刻释放，
      同时用 `int16 mat_code` 替代 `<U10` 成熟日字符串，彻底压低 18M 行单板峰值内存。
    """
    n_rows = len(day_idx)
    if qf_by_h is None and resolve_horizon_fn is None:
        raise ValueError("_compute_board_clean_labels_shm 必须提供 qf_by_h 或 resolve_horizon_fn")

    def _get_qf(h_k: str) -> Mapping[str, np.ndarray]:
        if qf_by_h is not None:
            return qf_by_h[h_k]
        assert resolve_horizon_fn is not None
        return resolve_horizon_fn(h_k)

    if executor is None:
        days_arr = np.asarray(days_tuple, dtype=object)
        adj_ones = np.ones(n_rows, dtype=np.float64)
        out_local: dict[str, CleanLabelResult | _CompactCleanLabel] = {}
        day_to_code = {d: i for i, d in enumerate(days_tuple)}
        for h_key in HORIZON_KEYS:
            qf = _get_qf(h_key)
            for s in SIDES:
                is_buy = s == "buy"
                dcode = qf["f5_buy_day_code"] if is_buy else qf["f5_sell_day_code"]
                f5_mat = np.where(dcode >= 0, days_arr[np.maximum(dcode, 0)], "open")
                res = compute_clean_label_by_slot(
                    dates=dates_shared,
                    entry_bid1=entry_cache["pre_bid1"],
                    entry_ask1=entry_cache["pre_ask1"],
                    exit_bid1=qf["exit_bid1"],
                    exit_ask1=qf["exit_ask1"],
                    exit_bid_ok=qf["exit_bid_ok"],
                    exit_ask_ok=qf["exit_ask_ok"],
                    side=s,
                    slot_keys=slot_keys_shared,
                    industry_codes=ind_id,
                    log_mcap=log_mcap,
                    adj_ratio=adj_ones,
                    f5_settlement_prices=(qf["f5_buy_px"] if is_buy else qf["f5_sell_px"]),
                    f5_maturity_dates=f5_mat,
                    terminal_mark_prices=entry_cache["terminal_mark_px"],
                    through_date=through_date,
                    executor=None,
                )
                if compact:
                    mc = np.array(
                        [-1 if m_str == "open" else day_to_code[m_str] for m_str in res.maturity_dates.tolist()],
                        dtype=np.int16,
                    )
                    out_local[f"{h_key}__{s}"] = _CompactCleanLabel(
                        dates=dates_shared,
                        slot_keys=slot_keys_shared,
                        side=s,
                        residual_bp=res.residual_bp,
                        hist20d_slot_vol_bp=res.hist20d_slot_vol_bp,
                        standardized_label=res.standardized_label,
                        gross_clean_bp=res.gross_clean_bp,
                        mat_code=mc,
                        f5_deferred=res.f5_deferred,
                        days_tuple=days_tuple,
                        kernel_sha256=res.kernel_sha256,
                    )
                else:
                    out_local[f"{h_key}__{s}"] = CleanLabelResult(
                        dates=dates_shared,
                        slot_keys=slot_keys_shared,
                        side=s,
                        gross_clean_bp=res.gross_clean_bp,
                        residual_bp=res.residual_bp,
                        hist20d_slot_vol_bp=res.hist20d_slot_vol_bp,
                        standardized_label=res.standardized_label,
                        maturity_dates=res.maturity_dates,
                        f5_deferred=res.f5_deferred,
                        kernel_sha256=res.kernel_sha256,
                    )
        return out_local

    # 按 bucket_id 稳定排序一次，使每个分桶对应 order[start:stop] 连续下标段
    order = np.argsort(bucket_id, kind="stable").astype(np.int32)
    sorted_b = bucket_id[order]
    uniq_b, b_starts, b_counts = np.unique(sorted_b, return_index=True, return_counts=True)
    bucket_ranges = [
        (int(b_val), int(st), int(st + cnt), int(cnt))
        for b_val, st, cnt in zip(uniq_b.tolist(), b_starts.tolist(), b_counts.tolist())
    ]

    all_shms: list[shared_memory.SharedMemory] = []

    def _alloc_shm(arr: np.ndarray) -> tuple[shared_memory.SharedMemory, np.ndarray]:
        src = np.ascontiguousarray(arr)
        shm = shared_memory.SharedMemory(create=True, size=max(1, src.nbytes))
        all_shms.append(shm)
        view = np.ndarray(src.shape, dtype=src.dtype, buffer=shm.buf)
        view[:] = src
        return shm, view

    results: dict[str, CleanLabelResult | _CompactCleanLabel] = {}
    days_str_arr = np.asarray(days_tuple, dtype="<U10")
    h_exec_order = ("14:56", "session_end", "60m", "30m", "15m")

    try:
        shm_order, _ = _alloc_shm(order)
        shm_day, _ = _alloc_shm(day_idx.astype(np.int32, copy=False))
        shm_ind, _ = _alloc_shm(ind_id.astype(np.int32, copy=False))
        shm_mcap, _ = _alloc_shm(log_mcap.astype(np.float64, copy=False))
        shm_pb, _ = _alloc_shm(entry_cache["pre_bid1"].astype(np.float64, copy=False))
        shm_pa, _ = _alloc_shm(entry_cache["pre_ask1"].astype(np.float64, copy=False))
        shm_term, _ = _alloc_shm(entry_cache["terminal_mark_px"].astype(np.float64, copy=False))

        # 桶数极少（如 Arm 1A 单桶 `grid_01`）时，一次性并发派发全部 5 持有期 × 2 侧 = 10 任务
        if len(bucket_ranges) <= 2 and n_rows <= 1_500_000:
            w_shms: list[shared_memory.SharedMemory] = []

            def _w_alloc(arr: np.ndarray) -> tuple[shared_memory.SharedMemory, np.ndarray]:
                src = np.ascontiguousarray(arr)
                shm = shared_memory.SharedMemory(create=True, size=max(1, src.nbytes))
                w_shms.append(shm)
                view = np.ndarray(src.shape, dtype=src.dtype, buffer=shm.buf)
                view[:] = src
                return shm, view

            def _w_empty(dtype: Any) -> tuple[shared_memory.SharedMemory, np.ndarray]:
                nbytes = n_rows * np.dtype(dtype).itemsize
                shm = shared_memory.SharedMemory(create=True, size=max(1, nbytes))
                w_shms.append(shm)
                view = np.ndarray((n_rows,), dtype=dtype, buffer=shm.buf)
                return shm, view

            try:
                target_views: dict[tuple[str, str], dict[str, np.ndarray]] = {}
                tasks: list[tuple[int, tuple[Any, ...]]] = []
                for h_key in h_exec_order:
                    qf = _get_qf(h_key)
                    shm_eb, _ = _w_alloc(qf["exit_bid1"].astype(np.float64, copy=False))
                    shm_ea, _ = _w_alloc(qf["exit_ask1"].astype(np.float64, copy=False))
                    shm_eb_ok, _ = _w_alloc(qf["exit_bid_ok"].astype(np.bool_, copy=False))
                    shm_ea_ok, _ = _w_alloc(qf["exit_ask_ok"].astype(np.bool_, copy=False))
                    for s in SIDES:
                        is_buy = s == "buy"
                        shm_f5_px, _ = _w_alloc((qf["f5_buy_px"] if is_buy else qf["f5_sell_px"]).astype(np.float64, copy=False))
                        shm_f5_dc, _ = _w_alloc((qf["f5_buy_day_code"] if is_buy else qf["f5_sell_day_code"]).astype(np.int16, copy=False))
                        s_gross, v_gross = _w_empty(np.float64)
                        s_resid, v_resid = _w_empty(np.float64)
                        s_vol20, v_vol20 = _w_empty(np.float64)
                        s_std, v_std = _w_empty(np.float64)
                        s_matc, v_matc = _w_empty(np.int16)
                        s_f5d, v_f5d = _w_empty(np.bool_)
                        target_views[(h_key, s)] = {
                            "gross": v_gross,
                            "resid": v_resid,
                            "vol20": v_vol20,
                            "std": v_std,
                            "mat_code": v_matc,
                            "f5_def": v_f5d,
                        }
                        in_names = {
                            "order": shm_order.name,
                            "day_idx": shm_day.name,
                            "ind_id": shm_ind.name,
                            "log_mcap": shm_mcap.name,
                            "pre_bid1": shm_pb.name,
                            "pre_ask1": shm_pa.name,
                            "exit_bid1": shm_eb.name,
                            "exit_ask1": shm_ea.name,
                            "exit_bid_ok": shm_eb_ok.name,
                            "exit_ask_ok": shm_ea_ok.name,
                            "f5_px": shm_f5_px.name,
                            "f5_dcode": shm_f5_dc.name,
                            "term_px": shm_term.name,
                        }
                        out_names = {
                            "gross": s_gross.name,
                            "resid": s_resid.name,
                            "vol20": s_vol20.name,
                            "std": s_std.name,
                            "mat_code": s_matc.name,
                            "f5_def": s_f5d.name,
                        }
                        for b_idx_pos, (b_val, st, sp, cnt) in enumerate(bucket_ranges):
                            verify_k = (h_key == PRIMARY_LEDGER_HORIZON and s == "buy" and b_idx_pos == 0)
                            tasks.append((
                                cnt * (12 if verify_k else 1),
                                (
                                    h_key,
                                    s,
                                    b_val,
                                    n_rows,
                                    st,
                                    sp,
                                    days_tuple,
                                    through_date,
                                    in_names,
                                    out_names,
                                    verify_k,
                                ),
                            ))
                tasks.sort(key=lambda item: -item[0])
                k_sha = eval_kernel_sha256()
                futs = [executor.submit(_clean_label_shm_bucket_worker, t_payload) for _, t_payload in tasks]
                for fut in as_completed(futs):
                    _, _, _, k_sha = fut.result()
                for h_key in HORIZON_KEYS:
                    for s in SIDES:
                        sv = target_views[(h_key, s)]
                        mc = sv["mat_code"].copy()
                        if compact:
                            results[f"{h_key}__{s}"] = _CompactCleanLabel(
                                dates=dates_shared,
                                slot_keys=slot_keys_shared,
                                side=s,
                                residual_bp=sv["resid"].copy(),
                                hist20d_slot_vol_bp=sv["vol20"].copy(),
                                standardized_label=sv["std"].copy(),
                                gross_clean_bp=sv["gross"].copy(),
                                mat_code=mc,
                                f5_deferred=sv["f5_def"].copy(),
                                days_tuple=days_tuple,
                                kernel_sha256=k_sha,
                            )
                        else:
                            mat_str = np.where(mc >= 0, days_str_arr[np.maximum(mc, 0)], "open")
                            results[f"{h_key}__{s}"] = CleanLabelResult(
                                dates=dates_shared,
                                slot_keys=slot_keys_shared,
                                side=s,
                                gross_clean_bp=sv["gross"].copy(),
                                residual_bp=sv["resid"].copy(),
                                hist20d_slot_vol_bp=sv["vol20"].copy(),
                                standardized_label=sv["std"].copy(),
                                maturity_dates=mat_str,
                                f5_deferred=sv["f5_def"].copy(),
                                kernel_sha256=k_sha,
                            )
            finally:
                for s_obj in w_shms:
                    try:
                        s_obj.close()
                    except Exception:
                        pass
                    try:
                        s_obj.unlink()
                    except Exception:
                        pass
            return results

        # 大样本多桶板（如 Arm 1B 31 桶）：按波次解析退出向量并立即释放，对 m_out 全等于 14:56 的桶无损拷贝复用
        ref_1456_mat_codes: dict[str, np.ndarray] = {}
        horizon_waves: list[tuple[str, ...]] = (
            [("14:56",), ("session_end", "60m", "30m", "15m")]
            if n_rows <= 1_500_000
            else [("14:56",), ("session_end",), ("60m",), ("30m",), ("15m",)]
        )
        for wave_hs in horizon_waves:
            h_shms: list[shared_memory.SharedMemory] = []

            def _h_alloc(arr: np.ndarray) -> tuple[shared_memory.SharedMemory, np.ndarray]:
                src = np.ascontiguousarray(arr)
                shm = shared_memory.SharedMemory(create=True, size=max(1, src.nbytes))
                h_shms.append(shm)
                view = np.ndarray(src.shape, dtype=src.dtype, buffer=shm.buf)
                view[:] = src
                return shm, view

            def _h_empty(dtype: Any) -> tuple[shared_memory.SharedMemory, np.ndarray]:
                nbytes = n_rows * np.dtype(dtype).itemsize
                shm = shared_memory.SharedMemory(create=True, size=max(1, nbytes))
                h_shms.append(shm)
                view = np.ndarray((n_rows,), dtype=dtype, buffer=shm.buf)
                return shm, view

            try:
                wave_views: dict[tuple[str, str], dict[str, np.ndarray]] = {}
                wave_reuse: dict[str, list[tuple[int, int]]] = {}
                tasks = []

                wave_qfs: dict[str, Mapping[str, np.ndarray]] = {}
                if qf_by_h is not None:
                    for h_key in wave_hs:
                        wave_qfs[h_key] = qf_by_h[h_key]
                elif len(wave_hs) > 1:
                    assert resolve_horizon_fn is not None
                    with ThreadPoolExecutor(max_workers=len(wave_hs)) as r_pool:
                        wave_qfs = dict(zip(wave_hs, r_pool.map(resolve_horizon_fn, wave_hs)))
                else:
                    assert resolve_horizon_fn is not None
                    wave_qfs[wave_hs[0]] = resolve_horizon_fn(wave_hs[0])

                for h_key in wave_hs:
                    qf = wave_qfs.pop(h_key)
                    compute_buckets: list[tuple[int, int, int, int]] = []
                    reuse_1456_ranges: list[tuple[int, int]] = []
                    m_out_h = None if m_out_by_h is None else m_out_by_h.get(h_key)
                    can_reuse_1456 = h_key != "14:56" and m_out_h is not None and bool(ref_1456_mat_codes)
                    for b_val, st, sp, cnt in bucket_ranges:
                        if can_reuse_1456 and bool(np.all(m_out_h[order[st:sp]] == IDX_1456)):
                            reuse_1456_ranges.append((st, sp))
                        else:
                            compute_buckets.append((b_val, st, sp, cnt))
                    wave_reuse[h_key] = reuse_1456_ranges

                    shm_eb, _ = _h_alloc(qf["exit_bid1"].astype(np.float64, copy=False))
                    shm_ea, _ = _h_alloc(qf["exit_ask1"].astype(np.float64, copy=False))
                    shm_eb_ok, _ = _h_alloc(qf["exit_bid_ok"].astype(np.bool_, copy=False))
                    shm_ea_ok, _ = _h_alloc(qf["exit_ask_ok"].astype(np.bool_, copy=False))

                    for s in SIDES:
                        is_buy = s == "buy"
                        shm_f5_px, _ = _h_alloc((qf["f5_buy_px"] if is_buy else qf["f5_sell_px"]).astype(np.float64, copy=False))
                        shm_f5_dc, _ = _h_alloc((qf["f5_buy_day_code"] if is_buy else qf["f5_sell_day_code"]).astype(np.int16, copy=False))

                        s_gross, v_gross = _h_empty(np.float64)
                        s_resid, v_resid = _h_empty(np.float64)
                        s_vol20, v_vol20 = _h_empty(np.float64)
                        s_std, v_std = _h_empty(np.float64)
                        s_matc, v_matc = _h_empty(np.int16)
                        s_f5d, v_f5d = _h_empty(np.bool_)

                        wave_views[(h_key, s)] = {
                            "gross": v_gross,
                            "resid": v_resid,
                            "vol20": v_vol20,
                            "std": v_std,
                            "mat_code": v_matc,
                            "f5_def": v_f5d,
                        }

                        in_names = {
                            "order": shm_order.name,
                            "day_idx": shm_day.name,
                            "ind_id": shm_ind.name,
                            "log_mcap": shm_mcap.name,
                            "pre_bid1": shm_pb.name,
                            "pre_ask1": shm_pa.name,
                            "exit_bid1": shm_eb.name,
                            "exit_ask1": shm_ea.name,
                            "exit_bid_ok": shm_eb_ok.name,
                            "exit_ask_ok": shm_ea_ok.name,
                            "f5_px": shm_f5_px.name,
                            "f5_dcode": shm_f5_dc.name,
                            "term_px": shm_term.name,
                        }
                        out_names = {
                            "gross": s_gross.name,
                            "resid": s_resid.name,
                            "vol20": s_vol20.name,
                            "std": s_std.name,
                            "mat_code": s_matc.name,
                            "f5_def": s_f5d.name,
                        }
                        first_grid_b = next((b_val for b_val, _, _, _ in compute_buckets if b_val < 16), None)
                        for b_val, st, sp, cnt in compute_buckets:
                            verify_k = (h_key == PRIMARY_LEDGER_HORIZON and s == "buy" and b_val == first_grid_b)
                            tasks.append((
                                cnt * (12 if verify_k else 1),
                                (
                                    h_key,
                                    s,
                                    b_val,
                                    n_rows,
                                    st,
                                    sp,
                                    days_tuple,
                                    through_date,
                                    in_names,
                                    out_names,
                                    verify_k,
                                ),
                            ))
                    del qf

                tasks.sort(key=lambda item: -item[0])
                k_sha = eval_kernel_sha256()
                futs = [executor.submit(_clean_label_shm_bucket_worker, t_payload) for _, t_payload in tasks]

                # 主进程趁子进程并发计算非重叠桶时，直接回填与 14:56 逐位恒等的孤立桶
                for h_key in wave_hs:
                    reuse_1456_ranges = wave_reuse[h_key]
                    if reuse_1456_ranges:
                        reuse_rows = np.concatenate([order[st:sp] for st, sp in reuse_1456_ranges])
                        for s in SIDES:
                            ref_res = results[f"14:56__{s}"]
                            sv = wave_views[(h_key, s)]
                            assert ref_res.gross_clean_bp is not None and ref_res.hist20d_slot_vol_bp is not None and ref_res.standardized_label is not None and ref_res.f5_deferred is not None
                            sv["gross"][reuse_rows] = ref_res.gross_clean_bp[reuse_rows]
                            sv["resid"][reuse_rows] = ref_res.residual_bp[reuse_rows]
                            sv["vol20"][reuse_rows] = ref_res.hist20d_slot_vol_bp[reuse_rows]
                            sv["std"][reuse_rows] = ref_res.standardized_label[reuse_rows]
                            sv["mat_code"][reuse_rows] = ref_1456_mat_codes[s][reuse_rows]
                            sv["f5_def"][reuse_rows] = ref_res.f5_deferred[reuse_rows]

                for fut in as_completed(futs):
                    _, _, _, k_sha = fut.result()

                for h_key in wave_hs:
                    for s in SIDES:
                        sv = wave_views[(h_key, s)]
                        mc = sv["mat_code"].copy()
                        if h_key == "14:56":
                            ref_1456_mat_codes[s] = mc
                        if compact:
                            results[f"{h_key}__{s}"] = _CompactCleanLabel(
                                dates=dates_shared,
                                slot_keys=slot_keys_shared,
                                side=s,
                                residual_bp=sv["resid"].copy(),
                                hist20d_slot_vol_bp=sv["vol20"].copy(),
                                standardized_label=sv["std"].copy(),
                                gross_clean_bp=sv["gross"].copy(),
                                mat_code=mc,
                                f5_deferred=sv["f5_def"].copy(),
                                days_tuple=days_tuple,
                                kernel_sha256=k_sha,
                            )
                        else:
                            mat_str = np.where(mc >= 0, days_str_arr[np.maximum(mc, 0)], "open")
                            results[f"{h_key}__{s}"] = CleanLabelResult(
                                dates=dates_shared,
                                slot_keys=slot_keys_shared,
                                side=s,
                                gross_clean_bp=sv["gross"].copy(),
                                residual_bp=sv["resid"].copy(),
                                hist20d_slot_vol_bp=sv["vol20"].copy(),
                                standardized_label=sv["std"].copy(),
                                maturity_dates=mat_str,
                                f5_deferred=sv["f5_def"].copy(),
                                kernel_sha256=k_sha,
                            )
            finally:
                for s_obj in h_shms:
                    try:
                        s_obj.close()
                    except Exception:
                        pass
                    try:
                        s_obj.unlink()
                    except Exception:
                        pass
    finally:
        for s_obj in all_shms:
            try:
                s_obj.close()
            except Exception:
                pass
            try:
                s_obj.unlink()
            except Exception:
                pass

    return {f"{h_key}__{s}": results[f"{h_key}__{s}"] for h_key in HORIZON_KEYS for s in SIDES}


@dataclass(frozen=True)
class BoardSectionLayout:
    """单板跨目标共享的纯整数 `(date, slot)` 截面索引，消除 10 目标重复字符串 `np.unique` 与全表扫描。"""

    n: int
    uniq_days: np.ndarray
    uniq_slots: np.ndarray
    d_inv: np.ndarray
    s_inv: np.ndarray
    day_starts: np.ndarray
    slot_days: dict[int, list[int]]
    slot_day_pos: dict[tuple[int, int], int]
    sec_rows: dict[tuple[int, int], slice | np.ndarray]


def build_board_section_layout(
    day_idx: np.ndarray,
    bucket_id: np.ndarray,
    days_tuple: Sequence[str],
    slot_vocab: Sequence[str],
) -> BoardSectionLayout:
    """用纯整数 `day_idx`（单调非递减）与 `bucket_id` 一次性预建单板截面索引。"""
    d_arr = np.asarray(day_idx, dtype=np.int32)
    b_arr = np.asarray(bucket_id, dtype=np.int32)
    n = len(d_arr)
    if n == 0:
        raise ValueError("build_board_section_layout 输入不能为空")
    if n > 1 and not bool(np.all(d_arr[:-1] <= d_arr[1:])):
        raise ValueError("build_board_section_layout: day_idx 必须单调非递减")

    d_change = np.flatnonzero(d_arr[1:] != d_arr[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
    day_starts = np.r_[0, d_change].astype(np.int64)
    day_counts = np.diff(np.r_[day_starts, n])
    uniq_d_codes = d_arr[day_starts]
    uniq_days = np.asarray([days_tuple[i] for i in uniq_d_codes.tolist()], dtype="<U10")
    d_inv = np.repeat(np.arange(len(uniq_d_codes), dtype=np.int32), day_counts)

    uniq_b_codes, s_inv_raw = np.unique(b_arr, return_inverse=True)
    uniq_slots = np.asarray([slot_vocab[b] for b in uniq_b_codes.tolist()], dtype=object)
    s_inv = s_inv_raw.astype(np.int32)
    n_s = max(1, len(uniq_slots))

    sec_key = d_inv.astype(np.int64) * n_s + s_inv.astype(np.int64)
    change_pos = np.flatnonzero(sec_key[1:] != sec_key[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
    starts = np.r_[0, change_pos]
    stops = np.r_[change_pos, n]
    run_keys = sec_key[starts]
    is_contiguous = len(run_keys) == len(np.unique(run_keys))

    slot_days: dict[int, list[int]] = {si: [] for si in range(len(uniq_slots))}
    slot_day_pos: dict[tuple[int, int], int] = {}
    sec_rows: dict[tuple[int, int], slice | np.ndarray] = {}

    if is_contiguous:
        for st, sp, rk in zip(starts.tolist(), stops.tolist(), run_keys.tolist()):
            di = int(rk // n_s)
            si = int(rk % n_s)
            sec_rows[(si, di)] = slice(st, sp)
            slot_day_pos[(si, di)] = len(slot_days[si])
            slot_days[si].append(di)
    else:
        order = np.argsort(sec_key, kind="stable")
        sk_s = sec_key[order]
        cp = np.flatnonzero(sk_s[1:] != sk_s[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
        sts = np.r_[0, cp]
        sps = np.r_[cp, n]
        for st, sp in zip(sts.tolist(), sps.tolist()):
            rk = int(sk_s[st])
            di = int(rk // n_s)
            si = int(rk % n_s)
            sec_rows[(si, di)] = order[st:sp]
            slot_day_pos[(si, di)] = len(slot_days[si])
            slot_days[si].append(di)

    return BoardSectionLayout(
        n=n,
        uniq_days=uniq_days,
        uniq_slots=uniq_slots,
        d_inv=d_inv,
        s_inv=s_inv,
        day_starts=day_starts,
        slot_days=slot_days,
        slot_day_pos=slot_day_pos,
        sec_rows=sec_rows,
    )


class CleanLabelFoldIndex:
    """跨折 F5 边界日重算索引（不修改冻结 `eval_kernel.py`）：

    在任意预测折 `first_day`，找出 `dates < first_day` 中含跨折未成熟样本
    (`maturity_dates == "open"` 或 `maturity_dates >= first_day`) 的边界 `(date, slot_key)` 截面，
    仅用 `dates < first_day` 且 `maturity_dates < first_day` 的已成熟子集重算横截面 OLS 残差
    （调用冻结 `_barra_residualize_section`）与事前 20 日时段波动率，覆盖该折训练与在线 PAVA 输入。
    无跨折未成熟 F5 的历史日期与预计算 `CleanLabelResult` 逐位恒等。
    """

    def __init__(
        self,
        lbl: CleanLabelResult,
        log_mcap: np.ndarray | None = None,
        industry_codes: np.ndarray | None = None,
        *,
        lookback_days: int = 20,
        initial_vol_bp: float = 100.0,
        vol_floor_bp: float = 1.0,
        layout: BoardSectionLayout | None = None,
    ) -> None:
        self.lbl = lbl
        self.n = len(lbl.dates)
        self.log_mcap = None if log_mcap is None else np.asarray(log_mcap, dtype=np.float64)
        self.ind_codes = None if industry_codes is None else np.asarray(industry_codes)
        self.lookback_days = int(lookback_days)
        self.initial_vol_bp = float(initial_vol_bp)
        self.vol_floor_bp = float(vol_floor_bp)

        if layout is not None:
            if layout.n != self.n:
                raise ValueError(f"BoardSectionLayout 长度不一致: {layout.n} != {self.n}")
            self.uniq_days = layout.uniq_days
            self.uniq_slots = layout.uniq_slots
            self._d_inv = layout.d_inv
            self._s_inv = layout.s_inv
            self._day_starts = layout.day_starts
            self._slot_days = layout.slot_days
            self._slot_day_pos = layout.slot_day_pos
            self._sec_rows = layout.sec_rows
        else:
            assert_dates_monotonic_nondecreasing(lbl.dates, caller="CleanLabelFoldIndex")
            uniq_days, day_starts, d_inv = np.unique(lbl.dates, return_index=True, return_inverse=True)
            uniq_slots, s_inv = np.unique(lbl.slot_keys, return_inverse=True)
            self.uniq_days = uniq_days
            self.uniq_slots = uniq_slots
            self._d_inv = d_inv.astype(np.int32)
            self._s_inv = s_inv.astype(np.int32)
            self._day_starts = day_starts.astype(np.int64)
            n_s = max(1, len(uniq_slots))
            sec_key = self._d_inv.astype(np.int64) * n_s + self._s_inv.astype(np.int64)
            change_pos = np.flatnonzero(sec_key[1:] != sec_key[:-1]) + 1 if self.n > 1 else np.empty(0, dtype=np.intp)
            starts = np.r_[0, change_pos]
            stops = np.r_[change_pos, self.n]
            run_keys = sec_key[starts]
            is_contiguous = len(run_keys) == len(np.unique(run_keys))
            self._slot_days = {si: [] for si in range(len(uniq_slots))}
            self._slot_day_pos = {}
            self._sec_rows = {}
            if is_contiguous:
                for st, sp, rk in zip(starts.tolist(), stops.tolist(), run_keys.tolist()):
                    di = int(rk // n_s)
                    si = int(rk % n_s)
                    self._sec_rows[(si, di)] = slice(st, sp)
                    self._slot_day_pos[(si, di)] = len(self._slot_days[si])
                    self._slot_days[si].append(di)
            else:
                order = np.argsort(sec_key, kind="stable")
                sk_s = sec_key[order]
                cp = np.flatnonzero(sk_s[1:] != sk_s[:-1]) + 1 if self.n > 1 else np.empty(0, dtype=np.intp)
                sts = np.r_[0, cp]
                sps = np.r_[cp, self.n]
                for st, sp in zip(sts.tolist(), sps.tolist()):
                    rk = int(sk_s[st])
                    di = int(rk // n_s)
                    si = int(rk % n_s)
                    self._sec_rows[(si, di)] = order[st:sp]
                    self._slot_day_pos[(si, di)] = len(self._slot_days[si])
                    self._slot_days[si].append(di)

        # 仅扫描 F5 顺延稀疏子集（通常 < 0.5% 行）建立跨折成熟度索引，支持 _CompactCleanLabel 零字符串直读
        assert lbl.f5_deferred is not None
        f5_idx = np.flatnonzero(lbl.f5_deferred)
        self._f5_idx = f5_idx.astype(np.int32)
        if len(f5_idx):
            if isinstance(lbl, _CompactCleanLabel):
                assert lbl.mat_code is not None
                f5_mc = lbl.mat_code[f5_idx]
                f5_is_open = f5_mc < 0
                f5_closed = (
                    np.asarray(lbl.days_tuple, dtype=str)[f5_mc[~f5_is_open]]
                    if np.any(~f5_is_open)
                    else np.empty(0, dtype=str)
                )
            else:
                f5_mats = lbl.maturity_dates[f5_idx]
                f5_is_open = f5_mats == "open"
                f5_closed = f5_mats[~f5_is_open].astype(str)
            extra_mats = np.unique(f5_closed) if len(f5_closed) else np.empty(0, dtype=str)
            all_date_vocab = np.unique(np.concatenate((self.uniq_days.astype(str), extra_mats)))
        else:
            f5_is_open = np.empty(0, dtype=bool)
            f5_closed = np.empty(0, dtype=str)
            all_date_vocab = self.uniq_days.astype(str)

        self._all_date_vocab = all_date_vocab
        self._open_code = int(len(all_date_vocab)) + 1
        day_to_vocab = np.searchsorted(all_date_vocab, self.uniq_days.astype(str)).astype(np.int32)
        self._day_vocab_codes = day_to_vocab

        mat_vocab = day_to_vocab[self._d_inv].copy()
        self._sec_max_mat_code: dict[tuple[int, int], int] = {}
        self._cross_day_sections: list[tuple[int, int, int]] = []
        if len(f5_idx):
            f5_codes = np.empty(len(f5_idx), dtype=np.int32)
            if np.any(f5_is_open):
                f5_codes[f5_is_open] = self._open_code
            if np.any(~f5_is_open):
                f5_codes[~f5_is_open] = np.searchsorted(all_date_vocab, f5_closed).astype(np.int32)
            mat_vocab[f5_idx] = f5_codes

            sec_max_f5: dict[tuple[int, int], int] = {}
            for si_v, di_v, mc_v in zip(
                self._s_inv[f5_idx].tolist(),
                self._d_inv[f5_idx].tolist(),
                f5_codes.tolist(),
            ):
                k = (si_v, di_v)
                prev_v = sec_max_f5.get(k)
                if prev_v is None or mc_v > prev_v:
                    sec_max_f5[k] = mc_v
            for (si_v, di_v), max_mc in sec_max_f5.items():
                if max_mc > int(day_to_vocab[di_v]):
                    self._sec_max_mat_code[(si_v, di_v)] = max_mc
                    self._cross_day_sections.append((si_v, di_v, max_mc))

        self._mat_vocab = mat_vocab
        self._fold_cache: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        self._override_cache: dict[str, tuple[int, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}

    def precache_and_release_source_arrays(self, fold_first_days: Sequence[str]) -> None:
        """对全部预测折首日预计算并缓存稀疏边界覆写后，立刻释放 `gross_clean_bp` / `mat_vocab` / `mat_code` 等重缓冲。"""
        for fd in fold_first_days:
            self.matured_train_overrides(fd)
        self._mat_vocab = None
        self._f5_idx = None
        self.log_mcap = None
        self.ind_codes = None
        self._d_inv = None
        self._s_inv = None
        self._sec_rows = None
        if isinstance(self.lbl, _CompactCleanLabel):
            self.lbl.gross_clean_bp = None
            self.lbl.mat_code = None
            self.lbl.f5_deferred = None

    def _rows_as_array(self, ref: slice | np.ndarray) -> np.ndarray:
        if isinstance(ref, slice):
            return np.arange(ref.start, ref.stop, dtype=np.intp)
        return ref

    def matured_train_overrides(
        self,
        first_day: str,
    ) -> tuple[int, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """返回紧凑折边界增量 `(pre_end, excluded_ids, ov_rows, ov_resid_bp, ov_std_label)`：
        - `pre_end`: `dates < first_day` 的连续前缀长度；
        - `excluded_ids`: `0..pre_end-1` 中未成熟 (`maturity == 'open'` 或 `>= first_day`) 的稀疏排除下标；
        - `ov_rows, ov_resid_bp, ov_std_label`: 仅在受跨折未成熟 F5 污染的边界截面上重算的 OLS 残差与标准化标签覆盖值。
        """
        cached = self._override_cache.get(first_day)
        if cached is not None:
            return cached

        d_pos = int(np.searchsorted(self.uniq_days, first_day, side="left"))
        pre_end = int(self._day_starts[d_pos]) if d_pos < len(self._day_starts) else self.n
        if pre_end == 0:
            empty_i = np.empty(0, dtype=np.int32)
            empty_f = np.empty(0, dtype=np.float64)
            out = (0, empty_i, empty_i, empty_f, empty_f)
            self._override_cache[first_day] = out
            return out

        first_vcode = int(np.searchsorted(self._all_date_vocab, str(first_day), side="left"))
        if len(self._f5_idx):
            f5_pre = self._f5_idx[self._f5_idx < pre_end]
            excluded_ids = f5_pre[self._mat_vocab[f5_pre] >= first_vcode].astype(np.int32)
        else:
            excluded_ids = np.empty(0, dtype=np.int32)

        boundary = [
            (si, di)
            for si, di, max_mc in self._cross_day_sections
            if int(self._day_vocab_codes[di]) < first_vcode and max_mc >= first_vcode
        ]
        if not boundary:
            empty_i = np.empty(0, dtype=np.int32)
            empty_f = np.empty(0, dtype=np.float64)
            out = (pre_end, excluded_ids, empty_i, empty_f, empty_f)
            self._override_cache[first_day] = out
            return out

        gross_all = self.lbl.gross_clean_bp
        mcap_all = self.log_mcap
        ind_all = self.ind_codes

        ov_row_parts: list[np.ndarray] = []
        ov_res_parts: list[np.ndarray] = []
        ov_std_parts: list[np.ndarray] = []

        for si, di in boundary:
            d_vcode = int(self._day_vocab_codes[di])
            sec_rows = self._rows_as_array(self._sec_rows[(si, di)])
            m_rows = sec_rows[self._mat_vocab[sec_rows] < first_vcode]
            if len(m_rows) == 0:
                continue

            re_resid = _barra_residualize_section(
                gross_all[m_rows],
                None if mcap_all is None else mcap_all[m_rows],
                None if ind_all is None else ind_all[m_rows],
            )

            # 同步重算该边界截面的事前 20 日波动率（严格仅用 d_prev < d_cur < first_day 且 maturity < d_cur 子集）
            pos_d = self._slot_day_pos[(si, di)]
            s_days = self._slot_days[si]
            prior_vols: list[float] = []
            for d_prev_i in reversed(s_days[:pos_d]):
                p_ref = self._sec_rows[(si, d_prev_i)]
                p_max_c = self._sec_max_mat_code.get((si, d_prev_i), int(self._day_vocab_codes[d_prev_i]))
                if p_max_c < d_vcode:
                    p_res = self.lbl.residual_bp[p_ref]
                    if len(p_res) >= 2:
                        prior_vols.append(float(np.std(p_res, ddof=1)))
                        if len(prior_vols) >= self.lookback_days:
                            break
                else:
                    p_rows = self._rows_as_array(p_ref)
                    p_mat = p_rows[self._mat_vocab[p_rows] < d_vcode]
                    if len(p_mat) >= 2:
                        mat_r = _barra_residualize_section(
                            gross_all[p_mat],
                            None if mcap_all is None else mcap_all[p_mat],
                            None if ind_all is None else ind_all[p_mat],
                        )
                        prior_vols.append(float(np.std(mat_r, ddof=1)))
                        if len(prior_vols) >= self.lookback_days:
                            break
            vol_est = (
                max(self.vol_floor_bp, float(np.mean(prior_vols)))
                if prior_vols
                else self.initial_vol_bp
            )
            ov_row_parts.append(m_rows.astype(np.int32))
            ov_res_parts.append(re_resid)
            ov_std_parts.append(re_resid / vol_est)

        if ov_row_parts:
            ov_rows = np.concatenate(ov_row_parts)
            ov_res = np.concatenate(ov_res_parts)
            ov_std = np.concatenate(ov_std_parts)
        else:
            ov_rows = np.empty(0, dtype=np.int32)
            ov_res = np.empty(0, dtype=np.float64)
            ov_std = np.empty(0, dtype=np.float64)

        out = (pre_end, excluded_ids, ov_rows, ov_res, ov_std)
        self._override_cache[first_day] = out
        return out

    def matured_train_view(self, first_day: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """返回预测折 `first_day` 的 `(tr_ids, fold_residual_bp_on_tr, fold_std_label_on_tr)`。

        严格满足：`tr_ids` 仅含 `dates < first_day` 且 `maturity < first_day` 行，
        且所有含跨折未成熟样本的边界截面均仅用已成熟子集重算 OLS 残差与 20 日波动率。
        """
        cached = self._fold_cache.get(first_day)
        if cached is not None:
            return cached

        pre_end, excluded_ids, ov_rows, ov_res, ov_std = self.matured_train_overrides(first_day)
        if pre_end == 0:
            empty_i = np.empty(0, dtype=np.intp)
            empty_f = np.empty(0, dtype=np.float64)
            out = (empty_i, empty_f, empty_f)
            self._fold_cache[first_day] = out
            return out

        if len(excluded_ids) == 0:
            tr_ids = np.arange(pre_end, dtype=np.intp)
            if len(ov_rows) == 0:
                out = (
                    tr_ids,
                    self.lbl.residual_bp[:pre_end],
                    self.lbl.standardized_label[:pre_end],
                )
            else:
                res_v = self.lbl.residual_bp[:pre_end].copy()
                std_v = self.lbl.standardized_label[:pre_end].copy()
                res_v[ov_rows] = ov_res
                std_v[ov_rows] = ov_std
                out = (tr_ids, res_v, std_v)
        else:
            keep = np.ones(pre_end, dtype=bool)
            keep[excluded_ids] = False
            tr_ids = np.flatnonzero(keep)
            if len(ov_rows) == 0:
                out = (
                    tr_ids,
                    self.lbl.residual_bp[tr_ids],
                    self.lbl.standardized_label[tr_ids],
                )
            else:
                res_v = self.lbl.residual_bp[:pre_end].copy()
                std_v = self.lbl.standardized_label[:pre_end].copy()
                res_v[ov_rows] = ov_res
                std_v[ov_rows] = ov_std
                out = (tr_ids, res_v[tr_ids], std_v[tr_ids])

        self._fold_cache[first_day] = out
        return out


def build_causal_quote_pair(
    ref_px: np.ndarray,
    vol_at_ref: np.ndarray,
    low_at_ref: np.ndarray,
    high_at_ref: np.ndarray,
    lim_dn: np.ndarray,
    lim_up: np.ndarray,
    half_spread_bp: np.ndarray,
    halted: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """由 `<= decision_at` 分钟参考价与 Stage0 425 日 `book.json` 半价差还原事前双边一档报价及可成交标记。

    严格识别停牌、一字涨停 (`ask1=0, bid_ok=True, ask_ok=False`) 与一字跌停 (`bid1=0, bid_ok=False, ask_ok=True`)，
    正常双边盘口精确保持 `0.5*(ask1 - bid1)/mid * 1e4 == half_spread_bp`（零低估盘口成本）。
    """
    n = len(ref_px)
    bid1 = np.zeros(n, dtype=np.float64)
    ask1 = np.zeros(n, dtype=np.float64)
    bid_ok = np.zeros(n, dtype=bool)
    ask_ok = np.zeros(n, dtype=bool)

    valid_base = (
        (~halted)
        & np.isfinite(ref_px)
        & (ref_px > 0.0)
        & np.isfinite(lim_dn)
        & np.isfinite(lim_up)
        & (lim_dn > 0.0)
        & (lim_up > lim_dn)
    )
    is_lim_up = valid_base & (ref_px >= lim_up - LIMIT_EPS) & ((vol_at_ref <= 0.0) | (low_at_ref >= lim_up - LIMIT_EPS))
    is_lim_dn = valid_base & (~is_lim_up) & (ref_px <= lim_dn + LIMIT_EPS) & ((vol_at_ref <= 0.0) | (high_at_ref <= lim_dn + LIMIT_EPS))
    normal = valid_base & (~is_lim_up) & (~is_lim_dn)

    if is_lim_up.any():
        bid1[is_lim_up] = lim_up[is_lim_up]
        ask1[is_lim_up] = 0.0
        bid_ok[is_lim_up] = True
        ask_ok[is_lim_up] = False

    if is_lim_dn.any():
        bid1[is_lim_dn] = 0.0
        ask1[is_lim_dn] = lim_dn[is_lim_dn]
        bid_ok[is_lim_dn] = False
        ask_ok[is_lim_dn] = True

    if normal.any():
        h_frac = half_spread_bp[normal] * 1e-4
        p_norm = ref_px[normal]
        ld_n = lim_dn[normal]
        lu_n = lim_up[normal]
        lo_mid = ld_n / np.maximum(1.0 - h_frac, 1e-6)
        hi_mid = lu_n / (1.0 + h_frac)
        can_shift = hi_mid > lo_mid
        mid_eff = np.where(can_shift, np.clip(p_norm, lo_mid, hi_mid), p_norm)
        b_n = np.maximum(ld_n, mid_eff * (1.0 - h_frac))
        a_n = np.minimum(lu_n, mid_eff * (1.0 + h_frac))
        a_n = np.maximum(a_n, b_n)
        bid1[normal] = b_n
        ask1[normal] = a_n
        bid_ok[normal] = True
        ask_ok[normal] = True

    return bid1, ask1, bid_ok, ask_ok


def calibrate_online_pava_and_net_edge(
    dates: np.ndarray,
    maturity: np.ndarray | None,
    raw_pred_bp: np.ndarray,
    clean_residual_bp: np.ndarray,
    prior_half_spread_bp: np.ndarray,
    *,
    n_bins: int = 100,
    min_history_rows: int = 200,
    fold_index: CleanLabelFoldIndex | None = None,
    clean_label: CleanLabelResult | None = None,
    log_mcap: np.ndarray | None = None,
    industry_codes: np.ndarray | None = None,
    blocks: Sequence[Sequence[tuple[str, slice]]] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """严格逐点因果在线 PAVA 保序校准：
    1) 入口硬断言 `dates` 单调非递减；
    2) 仅使用 `< first_day` 且已成熟 (`maturity < first_day`) 的历史折外预测与经跨折 F5 边界重算的纯净残差
       拟合分位边界 `edges` 与保序收益曲线 `curve`；
    3) 在预测折内对每条样本逐点独立查表（绝不读取当日未来截点或未触发样本的分位数，100% 满足未来截断不变性）；
    4) 扣除严格事前已知的 `FEE_BP (6.8bp) + prior_half_spread_bp`，输出预期净边际 `net_edge_bp`。
    """
    if blocks is None:
        assert_dates_monotonic_nondecreasing(dates, caller="calibrate_online_pava_and_net_edge")
    if fold_index is None and clean_label is not None:
        fold_index = CleanLabelFoldIndex(clean_label, log_mcap=log_mcap, industry_codes=industry_codes)

    n = len(dates)
    pava_alpha_bp = np.full(n, np.nan, dtype=np.float64)
    all_blocks = blocks if blocks is not None else folds(dates)

    for block in all_blocks:
        first_day = block[0][0]
        if first_day < OOF:
            continue
        va = slice(block[0][1].start, block[-1][1].stop)
        s_va = raw_pred_bp[va]

        if fold_index is not None:
            pre_end, excl_ids, ov_rows, ov_res, _ = fold_index.matured_train_overrides(first_day)
            if pre_end == 0:
                s_h = np.empty(0, dtype=np.float64)
                y_h = np.empty(0, dtype=np.float64)
            else:
                s_pre = raw_pred_bp[:pre_end]
                ok_pre = np.isfinite(s_pre)
                if len(excl_ids):
                    ok_pre = ok_pre.copy()
                    ok_pre[excl_ids] = False
                if len(ov_rows):
                    y_pre = clean_residual_bp[:pre_end].copy()
                    y_pre[ov_rows] = ov_res
                    s_h = s_pre[ok_pre]
                    y_h = y_pre[ok_pre]
                    del y_pre
                else:
                    s_h = s_pre[ok_pre]
                    y_h = clean_residual_bp[:pre_end][ok_pre]
        else:
            if maturity is None:
                raise ValueError("未提供 fold_index 时必须传入 maturity 数组")
            pre_end = int(np.searchsorted(dates, first_day, side="left"))
            hist = np.flatnonzero(
                (maturity[:pre_end] != "open")
                & (maturity[:pre_end] < first_day)
                & np.isfinite(raw_pred_bp[:pre_end])
            )
            s_h = raw_pred_bp[hist]
            y_h = clean_residual_bp[hist]

        if len(s_h) < min_history_rows:
            pava_alpha_bp[va] = s_va
            continue

        quantiles = np.linspace(0.0, 1.0, n_bins + 1)[1:-1]
        edges = np.quantile(s_h, quantiles)
        b_h = np.searchsorted(edges, s_h, side="right")

        cnts = np.bincount(b_h, minlength=n_bins).astype(np.float64)
        sums = np.bincount(b_h, weights=y_h, minlength=n_bins)
        global_mean = float(np.mean(y_h))
        means = np.where(cnts > 0, sums / np.maximum(cnts, 1.0), global_mean)
        non_empty = np.flatnonzero(cnts > 0)
        if 0 < len(non_empty) < n_bins:
            means = np.interp(
                np.arange(n_bins, dtype=np.float64),
                non_empty.astype(np.float64),
                means[non_empty],
            )
        curve = pava_nondecreasing(means, np.maximum(cnts, 1e-3))

        b_va = np.clip(np.searchsorted(edges, np.nan_to_num(s_va, nan=-1e9), side="right"), 0, n_bins - 1)
        pava_alpha_bp[va] = curve[b_va] + 1e-4 * np.clip(np.nan_to_num(s_va, nan=0.0), -500.0, 500.0)

    net_edge_bp = pava_alpha_bp - (FEE_BP + prior_half_spread_bp)
    return pava_alpha_bp, net_edge_bp


def _train_one_fold_targets(
    x_pre: np.ndarray,
    x_va: np.ndarray,
    first_day: str,
    fold_target_specs: Sequence[tuple[str, np.ndarray, np.ndarray, np.ndarray]],
    params: dict[str, Any],
    num_boost_round: int,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    """单折核心训练算子：对严格事前 `x_pre (dates < first_day)` 仅执行 1 次 `base_ds.construct()`，
    按相同已成熟行集合 `tr_ids` 分组后通过 `base_ds.subset().construct()` + `set_label(y_tr)` 零重分箱复用。
    """
    import lightgbm as lgb

    pre_len = len(x_pre)
    min_leaf = max(20, int(params.get("min_data_in_leaf", 20)))
    is_oof_fold = first_day >= OOF

    valid_specs = []
    for key, tr_ids, y_tr, va_vol in fold_target_specs:
        if len(tr_ids) < min_leaf:
            if is_oof_fold:
                raise ValueError(f"目标 {key} 在 OOF 折 {first_day} 缺少足够已成熟训练样本 ({len(tr_ids)})")
            continue
        valid_specs.append((key, tr_ids, y_tr, va_vol))

    fold_preds: dict[str, np.ndarray] = {}
    fold_gains: dict[str, np.ndarray] = {}
    if not valid_specs:
        return fold_preds, fold_gains

    # 按相同的 tr_ids 掩码分组，消除 buy/sell 交错导致的重复 subset() 重建
    grouped: list[tuple[np.ndarray, list[tuple[str, np.ndarray, np.ndarray]]]] = []
    for key, tr_ids, y_tr, va_vol in valid_specs:
        placed = False
        for g_ids, g_items in grouped:
            if len(g_ids) == len(tr_ids) and (len(tr_ids) == pre_len or np.array_equal(g_ids, tr_ids)):
                g_items.append((key, y_tr, va_vol))
                placed = True
                break
        if not placed:
            grouped.append((tr_ids, [(key, y_tr, va_vol)]))

    # 严格仅使用 dates < first_day 事前样本构建一次分箱直方图基础 Dataset（零 >= first_day 泄漏）
    base_ds = lgb.Dataset(x_pre, params=params, free_raw_data=False).construct()
    try:
        for tr_ids, g_items in grouped:
            if len(tr_ids) == pre_len:
                ds = base_ds
                sub_ds = None
            else:
                sub_ds = base_ds.subset(tr_ids.astype(np.int32, copy=False), params=params).construct()
                ds = sub_ds
            try:
                for key, y_tr, va_vol in g_items:
                    ds.set_label(y_tr)
                    booster = lgb.train(params, ds, num_boost_round=num_boost_round)
                    pred_std = _predict(booster, x_va)
                    fold_preds[key] = pred_std * va_vol
                    if is_oof_fold:
                        fold_gains[key] = booster.feature_importance("gain").astype(np.float64)
            finally:
                if sub_ds is not None:
                    del sub_ds
    finally:
        del base_ds

    return fold_preds, fold_gains


def _fold_lgb_shm_worker(
    task: tuple[Any, ...],
) -> tuple[str, int, int, dict[str, np.ndarray], dict[str, np.ndarray]]:
    """折级并行 LightGBM 工兵：经 SharedMemory 零拷贝读取 `x_mat` 与标准化标签矩阵，
    按相同 `excluded_ids` 分组且逐目标流式物化单份 `y_tr`（杜绝 `np.arange` 与多目标并发拷贝内存放大）。
    """
    import lightgbm as lgb

    (
        board_tag,
        shm_x_name,
        x_shape,
        x_dtype_str,
        shm_y_name,
        shm_vol_name,
        n_targets,
        n_rows,
        pre_end,
        va_start,
        va_stop,
        first_day,
        compact_target_specs,
        params,
        num_boost_round,
    ) = task
    shm_x = _open_shm_untracked(shm_x_name)
    shm_y = _open_shm_untracked(shm_y_name)
    shm_vol = _open_shm_untracked(shm_vol_name)
    try:
        x_full = np.ndarray(x_shape, dtype=np.dtype(x_dtype_str), buffer=shm_x.buf)
        y_base = np.ndarray((n_targets, n_rows), dtype=np.float64, buffer=shm_y.buf)
        vol_base = np.ndarray((n_targets, n_rows), dtype=np.float64, buffer=shm_vol.buf)

        x_pre = x_full[:pre_end]
        x_va = x_full[va_start:va_stop]

        min_leaf = max(20, int(params.get("min_data_in_leaf", 20)))
        is_oof_fold = first_day >= OOF
        fold_preds: dict[str, np.ndarray] = {}
        fold_gains: dict[str, np.ndarray] = {}

        # 按相同的稀疏 excluded_ids 分组，避免为全部目标提前构造 `np.arange(pre_end)` 或多份 `y_tr`
        grouped: list[tuple[np.ndarray, list[tuple[int, str, np.ndarray, np.ndarray]]]] = []
        for t_i, key, excluded_ids, ov_rows, ov_std in compact_target_specs:
            n_mat = pre_end - len(excluded_ids)
            if n_mat < min_leaf:
                if is_oof_fold:
                    raise ValueError(f"目标 {key} 在 OOF 折 {first_day} 缺少足够已成熟训练样本 ({n_mat})")
                continue
            placed = False
            for g_excl, g_items in grouped:
                if len(g_excl) == len(excluded_ids) and (len(excluded_ids) == 0 or np.array_equal(g_excl, excluded_ids)):
                    g_items.append((t_i, key, ov_rows, ov_std))
                    placed = True
                    break
            if not placed:
                grouped.append((excluded_ids, [(t_i, key, ov_rows, ov_std)]))

        if not grouped:
            return board_tag, va_start, va_stop, fold_preds, fold_gains

        base_ds = lgb.Dataset(x_pre, params=params, free_raw_data=False).construct()
        try:
            for excl_ids, g_items in grouped:
                if len(excl_ids) == 0:
                    ds = base_ds
                    sub_ds = None
                    tr_ids_i32 = None
                else:
                    keep = np.ones(pre_end, dtype=bool)
                    keep[excl_ids] = False
                    tr_ids_i32 = np.flatnonzero(keep).astype(np.int32)
                    del keep
                    sub_ds = base_ds.subset(tr_ids_i32, params=params).construct()
                    ds = sub_ds
                try:
                    for t_i, key, ov_rows, ov_std in g_items:
                        if len(ov_rows):
                            y_pre = y_base[t_i, :pre_end].copy()
                            y_pre[ov_rows] = ov_std
                            y_sel = y_pre if tr_ids_i32 is None else y_pre[tr_ids_i32]
                            del y_pre
                        else:
                            y_sel = y_base[t_i, :pre_end] if tr_ids_i32 is None else y_base[t_i, :pre_end][tr_ids_i32]
                        y_tr = np.clip(y_sel, -LABEL_CLIP_BP, LABEL_CLIP_BP)
                        del y_sel
                        ds.set_label(y_tr)
                        del y_tr
                        booster = lgb.train(params, ds, num_boost_round=num_boost_round)
                        pred_std = _predict(booster, x_va)
                        fold_preds[key] = pred_std * vol_base[t_i, va_start:va_stop]
                        if is_oof_fold:
                            fold_gains[key] = booster.feature_importance("gain").astype(np.float64)
                        del booster
                finally:
                    if sub_ds is not None:
                        del sub_ds
                    if tr_ids_i32 is not None:
                        del tr_ids_i32
        finally:
            del base_ds
            gc.collect()
            _malloc_trim()

        return board_tag, va_start, va_stop, fold_preds, fold_gains
    finally:
        for s_obj in (shm_x, shm_y, shm_vol):
            try:
                s_obj.close()
            except Exception:
                pass


def fit_multi_board_monthly_expanding_oof(
    board_jobs: Mapping[str, Mapping[str, Any]],
    lgb_params: Mapping[str, Any],
    num_boost_round: int,
    *,
    min_warmup_blocks: int = 1,
    executor: ProcessPoolExecutor | None = None,
    free_inputs_after_shm: bool = False,
) -> tuple[dict[str, dict[str, np.ndarray]], dict[str, dict[str, np.ndarray]]]:
    """跨板/单板统一调度月度扩展折外 LightGBM 训练：
    - 小规模场景 (`<= 3M` 行，如 16 日 pilot) 按 `16×1t` 全核单波并行；
    - 大规模场景 (`> 3M` 行，如 425 日全期单板 18M 行) 自动切换为 `8×2t`（满载 16 核同时将并发 Dataset 峰值内存减半），
      并在 `free_inputs_after_shm=True` 时于 SHM 拷贝后立即释放父进程中的 `x_mat`/`std`/`vol20` 消除双份驻留。
    """
    params = dict(lgb_params)
    params.setdefault("force_col_wise", True)
    total_threads = int(params.get("num_threads", 16))

    preds_by_board: dict[str, dict[str, np.ndarray]] = {}
    gains_by_board: dict[str, dict[str, np.ndarray]] = {}

    if executor is None or os.name != "posix" or total_threads < 4:
        for b_str, job in board_jobs.items():
            p_b, g_b = fit_monthly_expanding_oof(
                job["dates"],
                job["x_mat"],
                job["targets"],
                params,
                num_boost_round,
                min_warmup_blocks=min_warmup_blocks,
                log_mcap=job.get("log_mcap"),
                industry_codes=job.get("industry_codes"),
                fold_indices=job.get("fold_indices"),
                executor=executor,
            )
            preds_by_board[b_str] = p_b
            gains_by_board[b_str] = g_b
        return preds_by_board, gains_by_board

    shms: list[shared_memory.SharedMemory] = []
    board_meta: dict[str, tuple[np.ndarray, list[str]]] = {}
    raw_fold_items: list[tuple[int, str, str, int, int, int, str, tuple[int, int], str, str, str, int, int, list[tuple[Any, ...]]]] = []
    total_rows_all = 0

    try:
        for b_str, job in board_jobs.items():
            dates = job["dates"]
            assert_dates_monotonic_nondecreasing(dates, caller=f"fit_multi_board_monthly_expanding_oof[{b_str}]")
            x_mat = job["x_mat"]
            targets = job["targets"]
            n_rows, n_cols = x_mat.shape
            total_rows_all += n_rows
            target_keys = list(targets.keys())
            n_targets = len(target_keys)
            preds_by_board[b_str] = {k: np.full(n_rows, np.nan, dtype=np.float64) for k in target_keys}
            gains_by_board[b_str] = {k: np.zeros(n_cols, dtype=np.float64) for k in target_keys}
            board_meta[b_str] = (dates, target_keys)

            blocks = job["blocks"] if "blocks" in job else folds(dates)
            active_blocks = blocks[min_warmup_blocks:]
            if not active_blocks:
                continue

            fold_indices = job.get("fold_indices")
            f_idx_map = {
                key: (
                    fold_indices[key]
                    if fold_indices is not None and key in fold_indices
                    else CleanLabelFoldIndex(
                        targets[key],
                        log_mcap=job.get("log_mcap"),
                        industry_codes=job.get("industry_codes"),
                    )
                )
                for key in target_keys
            }

            x_contig = np.ascontiguousarray(x_mat)
            x_shape = x_contig.shape
            x_dtype_str = str(x_contig.dtype)
            shm_x = shared_memory.SharedMemory(create=True, size=max(1, x_contig.nbytes))
            shms.append(shm_x)
            np.ndarray(x_shape, dtype=x_contig.dtype, buffer=shm_x.buf)[:] = x_contig
            del x_contig, x_mat
            if free_inputs_after_shm and isinstance(job, dict):
                job.pop("x_mat", None)

            y_nbytes = max(1, n_targets * n_rows * 8)
            shm_y = shared_memory.SharedMemory(create=True, size=y_nbytes)
            shms.append(shm_y)
            y_view = np.ndarray((n_targets, n_rows), dtype=np.float64, buffer=shm_y.buf)

            shm_vol = shared_memory.SharedMemory(create=True, size=y_nbytes)
            shms.append(shm_vol)
            vol_view = np.ndarray((n_targets, n_rows), dtype=np.float64, buffer=shm_vol.buf)

            for t_i, key in enumerate(target_keys):
                lbl = targets[key]
                assert lbl.standardized_label is not None and lbl.hist20d_slot_vol_bp is not None
                y_view[t_i] = lbl.standardized_label
                vol_view[t_i] = lbl.hist20d_slot_vol_bp
                if free_inputs_after_shm and isinstance(lbl, _CompactCleanLabel):
                    lbl.standardized_label = None
                    lbl.hist20d_slot_vol_bp = None

            if free_inputs_after_shm:
                gc.collect()
                _malloc_trim()

            def _prep_block_overrides(block: Sequence[tuple[str, slice]]) -> tuple[int, str, str, int, int, int, str, tuple[int, int], str, str, str, int, int, list[tuple[Any, ...]]]:
                first_day = block[0][0]
                va_start = int(block[0][1].start)
                va_stop = int(block[-1][1].stop)
                compact_specs = []
                pre_end: int | None = None
                for t_i, key in enumerate(target_keys):
                    pe_k, excl_ids, ov_rows, _, ov_std = f_idx_map[key].matured_train_overrides(first_day)
                    if pre_end is None:
                        pre_end = pe_k
                    elif pe_k != pre_end:
                        raise RuntimeError(f"目标 {key} 折边界长度不一致: {pe_k} != {pre_end}")
                    compact_specs.append((t_i, key, excl_ids, ov_rows, ov_std))
                assert pre_end is not None
                return (
                    pre_end,
                    b_str,
                    first_day,
                    pre_end,
                    va_start,
                    va_stop,
                    shm_x.name,
                    x_shape,
                    x_dtype_str,
                    shm_y.name,
                    shm_vol.name,
                    n_targets,
                    n_rows,
                    compact_specs,
                )

            with ThreadPoolExecutor(max_workers=min(8, len(active_blocks))) as ov_pool:
                raw_fold_items.extend(ov_pool.map(_prep_block_overrides, active_blocks))

        if not raw_fold_items:
            return preds_by_board, gains_by_board

        raw_fold_items.sort(key=lambda it: -it[0])
        total_folds = len(raw_fold_items)
        # 大样本单板 (> 2M 行，如 425 日 18M 行 17 折) 采用 8×2t（满载 16 核且不拆折重复构箱，并发内存减半）
        high_mem_mode = total_rows_all > 2_000_000 and total_threads >= 8
        target_workers = min(8, total_threads // 2) if high_mem_mode else min(16, total_threads)
        fine_split = (not high_mem_mode) and (total_folds < target_workers)
        need_quad_split = fine_split and (2 * total_folds < target_workers)
        split_top_k = 0 if high_mem_mode else (total_folds if fine_split else min(8, total_folds // 4))

        task_specs: list[tuple[int, tuple[Any, ...]]] = []
        for rank_i, item in enumerate(raw_fold_items):
            (
                _,
                b_str,
                first_day,
                pre_end,
                va_start,
                va_stop,
                sx_name,
                sx_shape,
                sx_dtype,
                sy_name,
                sv_name,
                n_targets,
                n_rows,
                compact_specs,
            ) = item
            if rank_i < split_top_k and len(compact_specs) >= 4:
                buy_specs = [sp for sp in compact_specs if sp[1].endswith("__buy")]
                sell_specs = [sp for sp in compact_specs if sp[1].endswith("__sell")]
                if buy_specs and sell_specs and len(buy_specs) + len(sell_specs) == len(compact_specs):
                    if need_quad_split and rank_i < max(2, total_folds // 2) and len(buy_specs) >= 4 and len(sell_specs) >= 4:
                        mb = len(buy_specs) // 2
                        ms = len(sell_specs) // 2
                        groups_to_run = (buy_specs[:mb], buy_specs[mb:], sell_specs[:ms], sell_specs[ms:])
                    else:
                        groups_to_run = (buy_specs, sell_specs)
                else:
                    mid_i = len(compact_specs) // 2
                    groups_to_run = (compact_specs[:mid_i], compact_specs[mid_i:])
            else:
                groups_to_run = (compact_specs,)

            for grp in groups_to_run:
                task_specs.append((
                    pre_end * len(grp),
                    (
                        b_str,
                        sx_name,
                        sx_shape,
                        sx_dtype,
                        sy_name,
                        sv_name,
                        n_targets,
                        n_rows,
                        pre_end,
                        va_start,
                        va_stop,
                        first_day,
                        grp,
                    ),
                ))

        task_specs.sort(key=lambda it: -it[0])
        n_par = min(target_workers, len(task_specs))
        per_worker_threads = max(1, total_threads // n_par)
        worker_params = dict(params, num_threads=per_worker_threads, force_col_wise=True)

        fold_payloads = [(*base_t, worker_params, num_boost_round) for _, base_t in task_specs]

        in_flight = set()
        it = iter(fold_payloads)
        for _ in range(min(n_par, len(fold_payloads))):
            in_flight.add(executor.submit(_fold_lgb_shm_worker, next(it)))

        while in_flight:
            done_fut = next(as_completed(in_flight))
            in_flight.remove(done_fut)
            b_tag, va_start, va_stop, f_preds, f_gains = done_fut.result()
            for key, arr in f_preds.items():
                preds_by_board[b_tag][key][va_start:va_stop] = arr
            for key, g_vec in f_gains.items():
                gains_by_board[b_tag][key] += g_vec
            try:
                in_flight.add(executor.submit(_fold_lgb_shm_worker, next(it)))
            except StopIteration:
                pass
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

    for b_str, (dates, target_keys) in board_meta.items():
        oof_mask = dates >= OOF
        for key in target_keys:
            if oof_mask.any() and not np.isfinite(preds_by_board[b_str][key][oof_mask]).all():
                raise ValueError(f"板块 {b_str} 目标 {key} 折外预测未完整覆盖全部 OOF 样本")

    return preds_by_board, gains_by_board


def fit_monthly_expanding_oof(
    dates: np.ndarray,
    x_mat: np.ndarray,
    targets: Mapping[str, CleanLabelResult],
    lgb_params: Mapping[str, Any],
    num_boost_round: int,
    *,
    min_warmup_blocks: int = 1,
    log_mcap: np.ndarray | None = None,
    industry_codes: np.ndarray | None = None,
    fold_indices: Mapping[str, CleanLabelFoldIndex] | None = None,
    executor: ProcessPoolExecutor | None = None,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    """按月滚动扩展窗口训练多目标 LightGBM 模型（仅用 `dates < first_day` 且 `maturity < first_day` 已成熟样本）。

    1) 入口硬断言 `dates` 单调非递减；
    2) 每折调用 `CleanLabelFoldIndex` 对跨折未成熟 F5 边界日重算 OLS 残差与 20 日波动率；
    3) 每折对严格事前切片 `x_mat[:pre_end]` 仅构建 1 次 `base_ds.construct()`，10 目标通过 `base_ds.subset().construct()`
       + `set_label()` 零重分箱复用；
    4) 多折场景在预 fork 进程池 + `SharedMemory` 下按总线程预算 (`n_parallel_folds * per_worker_threads == num_threads`)
       采用最大折优先（LPT）并发训练，保持 `force_col_wise=True`。
    """
    assert_dates_monotonic_nondecreasing(dates, caller="fit_monthly_expanding_oof")
    n_rows, n_cols = x_mat.shape
    blocks = folds(dates)
    target_keys = list(targets.keys())
    n_targets = len(target_keys)
    preds_bp = {k: np.full(n_rows, np.nan, dtype=np.float64) for k in target_keys}
    gains = {k: np.zeros(n_cols, dtype=np.float64) for k in target_keys}

    params = dict(lgb_params)
    params.setdefault("force_col_wise", True)
    total_threads = int(params.get("num_threads", 16))

    f_idx_map: dict[str, CleanLabelFoldIndex] = {}
    for key in target_keys:
        if fold_indices is not None and key in fold_indices:
            f_idx_map[key] = fold_indices[key]
        else:
            f_idx_map[key] = CleanLabelFoldIndex(targets[key], log_mcap=log_mcap, industry_codes=industry_codes)

    active_blocks = blocks[min_warmup_blocks:]
    if not active_blocks:
        return preds_bp, gains

    use_parallel_folds = (
        executor is not None
        and os.name == "posix"
        and total_threads >= 4
        and len(active_blocks) >= 2
        and n_rows >= 5_000
    )

    if not use_parallel_folds:
        for block in active_blocks:
            first_day = block[0][0]
            pre_end = int(np.searchsorted(dates, first_day, side="left"))
            va_start = int(block[0][1].start)
            va_stop = int(block[-1][1].stop)
            specs: list[tuple[str, np.ndarray, np.ndarray, np.ndarray]] = []
            for key in target_keys:
                lbl = targets[key]
                tr_ids, _, fold_std_tr = f_idx_map[key].matured_train_view(first_day)
                y_tr = np.clip(fold_std_tr, -LABEL_CLIP_BP, LABEL_CLIP_BP)
                specs.append((key, tr_ids, y_tr, lbl.hist20d_slot_vol_bp[va_start:va_stop]))
            f_preds, f_gains = _train_one_fold_targets(
                x_mat[:pre_end],
                x_mat[va_start:va_stop],
                first_day,
                specs,
                params,
                num_boost_round,
            )
            for key, arr in f_preds.items():
                preds_bp[key][va_start:va_stop] = arr
            for key, g_vec in f_gains.items():
                gains[key] += g_vec
    else:
        p_all, g_all = fit_multi_board_monthly_expanding_oof(
            {
                "_single": {
                    "dates": dates,
                    "x_mat": x_mat,
                    "targets": targets,
                    "log_mcap": log_mcap,
                    "industry_codes": industry_codes,
                    "fold_indices": f_idx_map,
                }
            },
            params,
            num_boost_round,
            min_warmup_blocks=min_warmup_blocks,
            executor=executor,
        )
        return p_all["_single"], g_all["_single"]

    oof_mask = dates >= OOF
    for key, arr in preds_bp.items():
        if oof_mask.any() and not np.isfinite(arr[oof_mask]).all():
            raise ValueError(f"目标 {key} 折外预测未完整覆盖全部 OOF 样本")

    return preds_bp, gains


def build_day_slices(dates: np.ndarray, target_dates: Sequence[str]) -> dict[str, slice] | None:
    """当 `dates` 单调非递减时，用 O(M log N) `searchsorted` 预构建每个目标交易日的连续切片。"""
    if len(dates) > 1 and not bool(np.all(dates[:-1] <= dates[1:])):
        return None
    lefts = np.searchsorted(dates, target_dates, side="left")
    rights = np.searchsorted(dates, target_dates, side="right")
    return {
        d: slice(int(lo), int(hi))
        for d, lo, hi in zip(target_dates, lefts.tolist(), rights.tolist())
    }


def compute_oof_daily_rank_ic_hac(
    dates: np.ndarray,
    oof_dates: Sequence[str],
    scores: np.ndarray,
    realized_bp: np.ndarray,
    *,
    day_slices: Mapping[str, slice] | None = None,
) -> dict[str, Any]:
    """按 OOF 交易日聚合全截面 Spearman RankIC 并计算 Newey-West HAC(lag=5) 统计量（优先使用预构建连续日切片）。"""
    slices = day_slices if day_slices is not None else build_day_slices(dates, oof_dates)
    day_to_ic: dict[str, float] = {}
    for d in oof_dates:
        if slices is not None:
            sl = slices.get(d)
            if sl is None or (sl.stop - sl.start) < 5:
                day_to_ic[d] = 0.0
                continue
            s = scores[sl]
            y = realized_bp[sl]
        else:
            idx = np.flatnonzero(dates == d)
            if len(idx) < 5:
                day_to_ic[d] = 0.0
                continue
            s = scores[idx]
            y = realized_bp[idx]
        ok = np.isfinite(s) & np.isfinite(y)
        if int(ok.sum()) < 5:
            day_to_ic[d] = 0.0
            continue
        s_ok = s[ok]
        y_ok = y[ok]
        if np.ptp(s_ok) == 0.0 or np.ptp(y_ok) == 0.0:
            day_to_ic[d] = 0.0
            continue
        rs = rankdata(s_ok, method="average")
        ry = rankdata(y_ok, method="average")
        c = float(np.corrcoef(rs, ry)[0, 1])
        day_to_ic[d] = c if math.isfinite(c) else 0.0

    ic_series = np.array([day_to_ic[d] for d in oof_dates], dtype=np.float64)
    st = summarize_daily_series(oof_dates, ic_series)
    return {
        "n_days": st["n_days"],
        "lag": st["lag"],
        "mean_ic": st["mean_bp"],
        "se_ic": st["se_bp"],
        "t_stat": st["t_stat"],
        "ci95_low_ic": st["ci95_low_bp"],
        "ci95_high_ic": st["ci95_high_bp"],
        "annualized_ic_ir": st["annualized_sharpe"],
        "positive_days_rate": st["win_days_rate"],
    }


def extract_arm1a_day_features_from_causal_bundle(
    market_bundle: Mapping[str, np.ndarray],
    decision_at_ns: int,
) -> np.ndarray:
    """严格从 `available_at_ns <= decision_at_ns` 的市场数据包构造单日 Arm 1A (`09:35`) 特征矩阵。

    因期指 1m 行带 `+5s` 送达缓冲 (`available_at_ns = CLOCK_NS[m] + 5s`)，
    在 `09:35:00` 仅读取 `<= 09:34` 期指 bar（`09:35` 期指 bar 被物理截断）。
    """
    avail_ns = np.asarray(market_bundle["available_at_ns"], dtype=np.int64)
    row_kind = np.asarray(market_bundle["row_kind"], dtype=np.int32)
    stock_idx = np.asarray(market_bundle["stock_idx"], dtype=np.int32)
    sub_idx = np.asarray(market_bundle["sub_idx"], dtype=np.int32)
    v0 = np.asarray(market_bundle["v0"], dtype=np.float64)
    v1 = np.asarray(market_bundle["v1"], dtype=np.float64)
    v2 = np.asarray(market_bundle["v2"], dtype=np.float64)
    v3 = np.asarray(market_bundle["v3"], dtype=np.float64)
    v4 = np.asarray(market_bundle["v4"], dtype=np.float64)

    keep = avail_ns <= int(decision_at_ns)
    avail_k = row_kind[keep]
    s_k = stock_idx[keep]
    m_k = sub_idx[keep]
    v0_k, v1_k, v2_k, v3_k, v4_k = v0[keep], v1[keep], v2[keep], v3[keep], v4[keep]

    t1_mask = avail_k == 0
    n_stocks = int(np.max(s_k[t1_mask])) + 1 if np.any(t1_mask) else 0
    if n_stocks == 0:
        raise ValueError("缺少事前 T-1 基础证券池记录")

    l1_open = np.zeros(n_stocks, dtype=np.float64)
    l1_prev_c = np.zeros(n_stocks, dtype=np.float64)
    lim_up = np.zeros(n_stocks, dtype=np.float64)
    lim_dn = np.zeros(n_stocks, dtype=np.float64)
    prior_sp = np.zeros(n_stocks, dtype=np.float64)
    lag_amt = np.zeros(n_stocks, dtype=np.float64)
    lag_mcap = np.zeros(n_stocks, dtype=np.float64)
    p20_open5m = np.zeros(n_stocks, dtype=np.float64)
    ind_id = np.zeros(n_stocks, dtype=np.int32)
    pool_id = np.full(n_stocks, POOL_TO_IDX["other"], dtype=np.int32)
    prev_1d = np.zeros(n_stocks, dtype=np.float64)
    prev_5d = np.zeros(n_stocks, dtype=np.float64)
    prev_5d_vol = np.zeros(n_stocks, dtype=np.float64)
    prev_intra = np.zeros(n_stocks, dtype=np.float64)

    for sub_code in (0, 1, 2):
        sel = t1_mask & (m_k == sub_code)
        si = s_k[sel]
        if sub_code == 0:
            l1_open[si] = v0_k[sel]
            l1_prev_c[si] = v1_k[sel]
            lim_up[si] = v2_k[sel]
            lim_dn[si] = v3_k[sel]
            prior_sp[si] = v4_k[sel]
        elif sub_code == 1:
            lag_amt[si] = v0_k[sel]
            lag_mcap[si] = v1_k[sel]
            p20_open5m[si] = v2_k[sel]
            ind_id[si] = np.round(v3_k[sel]).astype(np.int32)
            pool_id[si] = np.round(v4_k[sel]).astype(np.int32)
        else:
            prev_1d[si] = v0_k[sel]
            prev_5d[si] = v1_k[sel]
            prev_5d_vol[si] = v2_k[sel]
            prev_intra[si] = v3_k[sel]

    c_mat = np.full((n_stocks, 5), np.nan, dtype=np.float64)
    l_mat = np.full((n_stocks, 5), np.nan, dtype=np.float64)
    h_mat = np.full((n_stocks, 5), np.nan, dtype=np.float64)
    vol_mat = np.zeros((n_stocks, 5), dtype=np.float64)
    amt_mat = np.zeros((n_stocks, 5), dtype=np.float64)
    bar_sel = (avail_k == 1) & (m_k >= 0) & (m_k < 5)
    if np.any(bar_sel):
        bs, bm = s_k[bar_sel], m_k[bar_sel]
        c_mat[bs, bm] = v0_k[bar_sel]
        l_mat[bs, bm] = v1_k[bar_sel]
        h_mat[bs, bm] = v2_k[bar_sel]
        vol_mat[bs, bm] = v3_k[bar_sel]
        amt_mat[bs, bm] = v4_k[bar_sel]

    l2_mat = np.zeros((n_stocks, 6, 4), dtype=np.float64)
    l2_sel = (avail_k == 2) & (m_k >= 0) & (m_k < 6)
    if np.any(l2_sel):
        ls, lm = s_k[l2_sel], m_k[l2_sel]
        l2_mat[ls, lm, 0] = v0_k[l2_sel]
        l2_mat[ls, lm, 1] = v1_k[l2_sel]
        l2_mat[ls, lm, 2] = v2_k[l2_sel]
        l2_mat[ls, lm, 3] = v3_k[l2_sel]

    # 解包 <= decision_at 的最新已送达股指期货 1m bar (09:35:00 对应 09:34 bar, avail=09:34:05)
    fut_open_ret = np.zeros(3, dtype=np.float64)
    fut_settle_ret = np.zeros(3, dtype=np.float64)
    fut_sel = avail_k == 3
    if np.any(fut_sel):
        f_m = m_k[fut_sel]
        latest_m = int(np.max(f_m))
        lat_sel = fut_sel & (m_k == latest_m)
        for sym_i, r_op, r_st in zip(s_k[lat_sel], v0_k[lat_sel], v1_k[lat_sel]):
            if 0 <= sym_i < 3:
                fut_open_ret[sym_i] = r_op
                fut_settle_ret[sym_i] = r_st

    sz344 = np.zeros((n_stocks, 344), dtype=np.float64)
    sz_sel = avail_k == 4
    if np.any(sz_sel):
        sz_s = s_k[sz_sel]
        sz_c0 = m_k[sz_sel]
        for offset, vec in enumerate((v0_k[sz_sel], v1_k[sz_sel], v2_k[sz_sel], v3_k[sz_sel])):
            col_id = sz_c0 + offset
            ok_c = col_id < 344
            sz344[sz_s[ok_c], col_id[ok_c]] = vec[ok_c]

    aux = _compute_arm1a_aux_matrix(
        c_open5=c_mat,
        l_open5=l_mat,
        h_open5=h_mat,
        vol_open5=vol_mat,
        amt_open5=amt_mat,
        l2_open6=l2_mat,
        l1_open=l1_open,
        l1_prev_c=l1_prev_c,
        lim_up=lim_up,
        lim_dn=lim_dn,
        lag_amt=lag_amt,
        lag_mcap=lag_mcap,
        p20_open5m=p20_open5m,
        prev_1d=prev_1d,
        prev_5d=prev_5d,
        prev_5d_vol=prev_5d_vol,
        prev_intra=prev_intra,
        ind_codes=ind_id,
        pool_idx=pool_id,
        fut_open_ret_0935=fut_open_ret,
        fut_settle_ret_0935=fut_settle_ret,
        prior_half_spread_0935=prior_sp,
    )
    return np.hstack((np.nan_to_num(sz344, nan=0.0, posinf=0.0, neginf=0.0), aux))


def _compute_arm1a_aux_matrix(
    *,
    c_open5: np.ndarray,
    l_open5: np.ndarray,
    h_open5: np.ndarray,
    vol_open5: np.ndarray,
    amt_open5: np.ndarray,
    l2_open6: np.ndarray,
    l1_open: np.ndarray,
    l1_prev_c: np.ndarray,
    lim_up: np.ndarray,
    lim_dn: np.ndarray,
    lag_amt: np.ndarray,
    lag_mcap: np.ndarray,
    p20_open5m: np.ndarray,
    prev_1d: np.ndarray,
    prev_5d: np.ndarray,
    prev_5d_vol: np.ndarray,
    prev_intra: np.ndarray,
    ind_codes: np.ndarray,
    pool_idx: np.ndarray,
    fut_open_ret_0935: np.ndarray,
    fut_settle_ret_0935: np.ndarray,
    prior_half_spread_0935: np.ndarray,
) -> np.ndarray:
    """向量化计算 Arm 1A 的 28 维 `<= 09:35:00` 干净多源特征（彻底杜绝 `windows.parquet` `[09:35, 09:36)` 泄漏）。"""
    n = len(l1_open)
    out = np.zeros((n, len(ARM1A_AUX_FEATURES)), dtype=np.float64)

    c_935_raw = np.where(np.isfinite(c_open5[:, 4]) & (c_open5[:, 4] > 0), c_open5[:, 4], l1_open)
    safe_p = np.maximum(np.where(np.isfinite(c_935_raw) & (c_935_raw > 0), c_935_raw, 1e-6), 1e-6)
    c_934 = np.where(np.isfinite(c_open5[:, 3]) & (c_open5[:, 3] > 0), c_open5[:, 3], safe_p)
    c_932 = np.where(np.isfinite(c_open5[:, 1]) & (c_open5[:, 1] > 0), c_open5[:, 1], np.where(np.isfinite(l1_open) & (l1_open > 0), l1_open, safe_p))
    safe_op = np.maximum(np.where(np.isfinite(l1_open) & (l1_open > 0), l1_open, safe_p), 1e-6)
    safe_pc = np.maximum(np.where(np.isfinite(l1_prev_c) & (l1_prev_c > 0), l1_prev_c, safe_op), 1e-6)

    out[:, 0] = np.clip(1e4 * (safe_p / np.maximum(c_934, 1e-6) - 1.0), -1500.0, 1500.0)
    out[:, 1] = np.clip(1e4 * (safe_p / np.maximum(c_932, 1e-6) - 1.0), -2000.0, 2000.0)
    out[:, 2] = np.clip(1e4 * (safe_p / safe_op - 1.0), -2500.0, 2500.0)
    out[:, 3] = np.clip(1e4 * (safe_op / safe_pc - 1.0), -2500.0, 2500.0)

    hi5 = np.max(np.where(np.isfinite(h_open5) & (h_open5 > 0), h_open5, safe_p[:, None]), axis=1)
    lo5 = np.min(np.where(np.isfinite(l_open5) & (l_open5 > 0), l_open5, safe_p[:, None]), axis=1)
    out[:, 4] = np.clip(1e4 * np.maximum(0.0, hi5 - lo5) / safe_p, 0.0, 3000.0)

    vol5 = np.sum(np.maximum(np.nan_to_num(vol_open5, nan=0.0), 0.0), axis=1)
    amt5 = np.sum(np.maximum(np.nan_to_num(amt_open5, nan=0.0), 0.0), axis=1)
    vwap5 = np.divide(amt5, vol5, out=safe_p.copy(), where=vol5 > 0.0)
    out[:, 5] = np.clip(1e4 * (vwap5 / safe_p - 1.0), -1000.0, 1000.0)
    out[:, 6] = np.log1p(np.maximum(0.0, amt5 / (np.maximum(p20_open5m, 0.0) + 1.0)))
    out[:, 7] = np.log1p(np.maximum(0.0, amt5 / (np.maximum(lag_amt, 0.0) / 48.0 + 1.0)))

    has_lu = np.isfinite(lim_up) & (lim_up > 0)
    has_ld = np.isfinite(lim_dn) & (lim_dn > 0)
    out[:, 8] = np.clip(np.where(has_lu, 1e4 * (lim_up / safe_p - 1.0), 2000.0), -50.0, 3000.0)
    out[:, 9] = np.clip(np.where(has_ld, 1e4 * (safe_p / np.maximum(lim_dn, 1e-6) - 1.0), 2000.0), -50.0, 3000.0)

    ord_cum = np.sum(l2_open6[:, :, 0], axis=1)
    trd_cum = np.sum(l2_open6[:, :, 1], axis=1)
    can_cum = np.sum(l2_open6[:, :, 2], axis=1)
    c1s_cum = np.sum(l2_open6[:, :, 3], axis=1)
    out[:, 10] = can_cum / (ord_cum + 1.0)
    out[:, 11] = trd_cum / (ord_cum + 1.0)
    out[:, 12] = c1s_cum / (can_cum + 1.0)
    can_prev4 = np.mean(l2_open6[:, 1:5, 2], axis=1)
    c1s_prev4 = np.mean(l2_open6[:, 1:5, 3], axis=1)
    out[:, 13] = np.clip(l2_open6[:, 5, 2] / (can_prev4 + 1.0) - 1.0, -5.0, 20.0)
    out[:, 14] = np.clip(l2_open6[:, 5, 3] / (c1s_prev4 + 0.1) - 1.0, -5.0, 20.0)
    out[:, 15] = l2_open6[:, 0, 0] / (ord_cum + 1.0)

    out[:, 16] = np.clip(float(fut_open_ret_0935[0]) - out[:, 2], -2500.0, 2500.0)
    out[:, 17] = np.clip(float(fut_open_ret_0935[1]) - out[:, 2], -2500.0, 2500.0)
    out[:, 18] = np.clip(float(fut_open_ret_0935[2]) - out[:, 2], -2500.0, 2500.0)
    matched_settle = np.where(
        pool_idx == 0,
        float(fut_settle_ret_0935[0]),
        np.where(pool_idx == 1, float(fut_settle_ret_0935[1]), float(fut_settle_ret_0935[2])),
    )
    tot_from_pc_bp = 1e4 * (safe_p / safe_pc - 1.0)
    out[:, 19] = np.clip(matched_settle - tot_from_pc_bp, -2500.0, 2500.0)

    out[:, 20] = np.clip(np.nan_to_num(prev_1d, nan=0.0), -2500.0, 2500.0)
    out[:, 21] = np.clip(np.nan_to_num(prev_5d, nan=0.0), -5000.0, 5000.0)
    out[:, 22] = np.clip(np.nan_to_num(prev_5d_vol, nan=0.0), 0.0, 2500.0)
    out[:, 23] = np.clip(np.nan_to_num(prev_intra, nan=0.0), -2500.0, 2500.0)
    log_mcap = np.log10(1.0 + np.maximum(np.nan_to_num(lag_mcap, nan=0.0), 0.0))
    out[:, 24] = log_mcap

    peer_ret, idio_ret = barra_residualize_day(out[:, 2], log_mcap, ind_codes)
    out[:, 25] = np.clip(peer_ret, -2500.0, 2500.0)
    out[:, 26] = np.clip(idio_ret, -2500.0, 2500.0)
    out[:, 27] = np.clip(prior_half_spread_0935, 0.0, 100.0)
    return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)


def extract_arm1b_slot_features_from_causal_bundle(
    market_bundle: Mapping[str, np.ndarray],
    decision_at_ns: int,
) -> np.ndarray:
    """严格从 `available_at_ns <= decision_at_ns` 的市场数据包构造单截点 Arm 1B 42 维全天异构特征矩阵。

    因果保护：
    1) 当 `decision_at_ns < 09:35:00`（如 `09:31..09:34`）时，`09:35` SZSE344 早盘先验被物理截断置 `0.0`；
    2) 期指 1m 行带 `+5s` 送达缓冲 (`available_at_ns = CLOCK_NS[m] + 5s`)，故 `HH:MM:00` 决策仅可读
       `<= HH:(MM-1)` 期指 bar，`09:31:00` 无已送达期指 bar，全部 4 项期指领滞特征严格置 `0.0`。
    """
    avail_ns = np.asarray(market_bundle["available_at_ns"], dtype=np.int64)
    row_kind = np.asarray(market_bundle["row_kind"], dtype=np.int32)
    stock_idx = np.asarray(market_bundle["stock_idx"], dtype=np.int32)
    sub_idx = np.asarray(market_bundle["sub_idx"], dtype=np.int32)
    v0 = np.asarray(market_bundle["v0"], dtype=np.float64)
    v1 = np.asarray(market_bundle["v1"], dtype=np.float64)
    v2 = np.asarray(market_bundle["v2"], dtype=np.float64)
    v3 = np.asarray(market_bundle["v3"], dtype=np.float64)
    v4 = np.asarray(market_bundle["v4"], dtype=np.float64)

    keep = avail_ns <= int(decision_at_ns)
    avail_k = row_kind[keep]
    s_k = stock_idx[keep]
    m_k = sub_idx[keep]
    v0_k, v1_k, v2_k, v3_k, v4_k = v0[keep], v1[keep], v2[keep], v3[keep], v4[keep]

    t1_mask = avail_k == 0
    n_stocks = int(np.max(s_k[t1_mask])) + 1 if np.any(t1_mask) else 0
    if n_stocks == 0:
        raise ValueError("缺少事前 T-1 基础证券池记录")

    pos_m = int(np.searchsorted(CLOCK_NS, int(decision_at_ns), side="right")) - 1
    if pos_m < 0:
        raise ValueError("decision_at_ns 早于 09:31 首个分钟截点")
    m_in = min(pos_m, 239)

    l1_open = np.zeros(n_stocks, dtype=np.float64)
    l1_prev_c = np.zeros(n_stocks, dtype=np.float64)
    lim_up = np.zeros(n_stocks, dtype=np.float64)
    lim_dn = np.zeros(n_stocks, dtype=np.float64)
    is_chinext = np.zeros(n_stocks, dtype=np.float64)
    lag_amt = np.zeros(n_stocks, dtype=np.float64)
    lag_mcap = np.zeros(n_stocks, dtype=np.float64)
    ind_id = np.zeros(n_stocks, dtype=np.int32)
    pool_id = np.full(n_stocks, POOL_TO_IDX["other"], dtype=np.int32)
    prev_1d = np.zeros(n_stocks, dtype=np.float64)
    prev_5d = np.zeros(n_stocks, dtype=np.float64)
    prev_5d_vol = np.zeros(n_stocks, dtype=np.float64)
    prior_sp_slot = np.zeros(n_stocks, dtype=np.float64)
    mu20_slot = np.zeros(n_stocks, dtype=np.float64)
    sd20_slot = np.zeros(n_stocks, dtype=np.float64)

    for sub_code in (0, 1, 2, 10 + m_in):
        sel = t1_mask & (m_k == sub_code)
        if not np.any(sel):
            continue
        si = s_k[sel]
        if sub_code == 0:
            l1_open[si] = v0_k[sel]
            l1_prev_c[si] = v1_k[sel]
            lim_up[si] = v2_k[sel]
            lim_dn[si] = v3_k[sel]
            is_chinext[si] = v4_k[sel]
        elif sub_code == 1:
            lag_amt[si] = v0_k[sel]
            lag_mcap[si] = v1_k[sel]
            ind_id[si] = np.round(v3_k[sel]).astype(np.int32)
            pool_id[si] = np.round(v4_k[sel]).astype(np.int32)
        elif sub_code == 2:
            prev_1d[si] = v0_k[sel]
            prev_5d[si] = v1_k[sel]
            prev_5d_vol[si] = v2_k[sel]
        else:
            mu20_slot[si] = v0_k[sel]
            sd20_slot[si] = v1_k[sel]
            prior_sp_slot[si] = v2_k[sel]

    c_mat = np.full((n_stocks, m_in + 1), np.nan, dtype=np.float64)
    l_mat = np.full((n_stocks, m_in + 1), np.nan, dtype=np.float64)
    h_mat = np.full((n_stocks, m_in + 1), np.nan, dtype=np.float64)
    vol_mat = np.zeros((n_stocks, m_in + 1), dtype=np.float64)
    amt_mat = np.zeros((n_stocks, m_in + 1), dtype=np.float64)
    bar_sel = (avail_k == 1) & (m_k >= 0) & (m_k <= m_in)
    if np.any(bar_sel):
        bs, bm = s_k[bar_sel], m_k[bar_sel]
        c_mat[bs, bm] = v0_k[bar_sel]
        l_mat[bs, bm] = v1_k[bar_sel]
        h_mat[bs, bm] = v2_k[bar_sel]
        vol_mat[bs, bm] = v3_k[bar_sel]
        amt_mat[bs, bm] = v4_k[bar_sel]

    k_l2 = int(MINUTE_TO_L2_IDX[m_in])
    l2_mat = np.zeros((n_stocks, k_l2 + 1, 4), dtype=np.float64)
    l2_sel = (avail_k == 2) & (m_k >= 0) & (m_k <= k_l2)
    if np.any(l2_sel):
        ls, lm = s_k[l2_sel], m_k[l2_sel]
        l2_mat[ls, lm, 0] = v0_k[l2_sel]
        l2_mat[ls, lm, 1] = v1_k[l2_sel]
        l2_mat[ls, lm, 2] = v2_k[l2_sel]
        l2_mat[ls, lm, 3] = v3_k[l2_sel]

    # 期指行按 available_at_ns <= decision_at_ns 仅取最新已送达 bar（09:31:00 无可用 bar -> has_fut=False）
    fut_ret_1m = np.zeros(3, dtype=np.float64)
    fut_ret_5m = np.zeros(3, dtype=np.float64)
    fut_sel = avail_k == 3
    has_fut = bool(np.any(fut_sel))
    if has_fut:
        latest_fm = int(np.max(m_k[fut_sel]))
        lat_sel = fut_sel & (m_k == latest_fm)
        for sym_i, r1, r5 in zip(s_k[lat_sel], v2_k[lat_sel], v3_k[lat_sel]):
            if 0 <= sym_i < 3:
                fut_ret_1m[sym_i] = r1
                fut_ret_5m[sym_i] = r5

    morning_prior = np.zeros(n_stocks, dtype=np.float64)
    pr_sel = avail_k == 5
    if np.any(pr_sel):
        morning_prior[s_k[pr_sel]] = v0_k[pr_sel]

    return _compute_arm1b_slot_matrix(
        m_in=m_in,
        c_prefix=c_mat,
        l_t=l_mat[:, m_in],
        h_t=h_mat[:, m_in],
        vol_t=vol_mat[:, m_in],
        amt_prefix=amt_mat,
        l2_prefix=l2_mat,
        l1_open=l1_open,
        l1_prev_c=l1_prev_c,
        lim_up=lim_up,
        lim_dn=lim_dn,
        lag_amt=lag_amt,
        lag_mcap=lag_mcap,
        prev_1d=prev_1d,
        prev_5d=prev_5d,
        prev_5d_vol=prev_5d_vol,
        ind_codes=ind_id,
        pool_idx=pool_id,
        is_chinext=is_chinext,
        mu20_slot=mu20_slot,
        sd20_slot=sd20_slot,
        fut_ret_1m=fut_ret_1m,
        fut_ret_5m=fut_ret_5m,
        morning_prior_0935=morning_prior,
        prior_half_spread_slot=prior_sp_slot,
        has_fut=has_fut,
    )


def _compute_arm1b_slot_matrix(
    *,
    m_in: int,
    c_prefix: np.ndarray,
    l_t: np.ndarray,
    h_t: np.ndarray,
    vol_t: np.ndarray,
    amt_prefix: np.ndarray,
    l2_prefix: np.ndarray,
    l1_open: np.ndarray,
    l1_prev_c: np.ndarray,
    lim_up: np.ndarray,
    lim_dn: np.ndarray,
    lag_amt: np.ndarray,
    lag_mcap: np.ndarray,
    prev_1d: np.ndarray,
    prev_5d: np.ndarray,
    prev_5d_vol: np.ndarray,
    ind_codes: np.ndarray,
    pool_idx: np.ndarray,
    is_chinext: np.ndarray,
    mu20_slot: np.ndarray,
    sd20_slot: np.ndarray,
    fut_ret_1m: np.ndarray,
    fut_ret_5m: np.ndarray,
    morning_prior_0935: np.ndarray,
    prior_half_spread_slot: np.ndarray,
    has_fut: bool | None = None,
) -> np.ndarray:
    """向量化计算单时点 `m_in` 上全股票截面的 42 维 Arm 1B 因果特征。

    当 `m_in == 0` (`09:31:00`) 或 `has_fut is False` 时，4 项期指领滞特征 (`cols 11..14`) 严格置 `0.0`。
    """
    n = len(l1_open)
    out = np.zeros((n, len(ARM1B_FEATURES)), dtype=np.float64)

    p_now = np.where(np.isfinite(c_prefix[:, m_in]) & (c_prefix[:, m_in] > 0), c_prefix[:, m_in], l1_open)
    safe_p = np.maximum(np.where(np.isfinite(p_now) & (p_now > 0), p_now, 1e-6), 1e-6)
    safe_op = np.maximum(np.where(np.isfinite(l1_open) & (l1_open > 0), l1_open, safe_p), 1e-6)
    safe_pc = np.maximum(np.where(np.isfinite(l1_prev_c) & (l1_prev_c > 0), l1_prev_c, safe_op), 1e-6)

    def _ref_lag(lag: int) -> np.ndarray:
        if m_in >= lag:
            cand = c_prefix[:, m_in - lag]
            return np.maximum(np.where(np.isfinite(cand) & (cand > 0), cand, safe_op), 1e-6)
        return safe_op

    r1 = np.clip(1e4 * (safe_p / _ref_lag(1) - 1.0), -2000.0, 2000.0)
    r3 = np.clip(1e4 * (safe_p / _ref_lag(3) - 1.0), -2500.0, 2500.0)
    r5 = np.clip(1e4 * (safe_p / _ref_lag(5) - 1.0), -3000.0, 3000.0)
    r15 = np.clip(1e4 * (safe_p / _ref_lag(15) - 1.0), -3500.0, 3500.0)
    r_open = np.clip(1e4 * (safe_p / safe_op - 1.0), -3500.0, 3500.0)
    r_gap = np.clip(1e4 * (safe_op / safe_pc - 1.0), -2500.0, 2500.0)

    out[:, 0] = r1
    out[:, 1] = r3
    out[:, 2] = r5
    out[:, 3] = r15
    out[:, 4] = r_open
    out[:, 5] = r_gap

    traded_now = np.isfinite(vol_t) & (vol_t > 0.0)
    hl_bp = np.where(
        traded_now & np.isfinite(h_t) & np.isfinite(l_t) & (h_t >= l_t),
        1e4 * (h_t - l_t) / safe_p,
        0.0,
    )
    amt_t = np.maximum(np.nan_to_num(amt_prefix[:, m_in], nan=0.0), 0.0)
    vwap_t = np.divide(amt_t, np.maximum(vol_t, 0.0), out=safe_p.copy(), where=traded_now)
    vwap_dev = np.where(traded_now, 1e4 * (vwap_t / safe_p - 1.0), 0.0)
    to_ratio = amt_t / (np.maximum(mu20_slot, 0.0) + 1.0)
    to_z = np.where(
        sd20_slot > 1.0,
        (amt_t - np.maximum(mu20_slot, 0.0)) / np.where(sd20_slot > 1.0, sd20_slot, 1.0),
        0.0,
    )

    out[:, 6] = np.clip(hl_bp, 0.0, 2500.0)
    out[:, 7] = np.clip(vwap_dev, -1000.0, 1000.0)
    out[:, 8] = np.clip(np.log1p(np.maximum(0.0, to_ratio)), 0.0, 10.0)

    has_lu = np.isfinite(lim_up) & (lim_up > 0)
    has_ld = np.isfinite(lim_dn) & (lim_dn > 0)
    dist_up = np.clip(np.where(has_lu, 1e4 * (lim_up / safe_p - 1.0), 2000.0), -50.0, 3500.0)
    dist_dn = np.clip(np.where(has_ld, 1e4 * (safe_p / np.maximum(lim_dn, 1e-6) - 1.0), 2000.0), -50.0, 3500.0)
    out[:, 9] = dist_up
    out[:, 10] = dist_dn

    eff_has_fut = (m_in > 0) if has_fut is None else bool(has_fut)
    if eff_has_fut and m_in > 0:
        out[:, 11] = np.clip(float(fut_ret_1m[0]) - r1, -2000.0, 2000.0)
        out[:, 12] = np.clip(float(fut_ret_1m[1]) - r1, -2000.0, 2000.0)
        out[:, 13] = np.clip(float(fut_ret_1m[2]) - r1, -2000.0, 2000.0)
        matched_fut5 = np.where(
            pool_idx == 0,
            float(fut_ret_5m[0]),
            np.where(pool_idx == 1, float(fut_ret_5m[1]), float(fut_ret_5m[2])),
        )
        out[:, 14] = np.clip(matched_fut5 - r5, -3000.0, 3000.0)
    else:
        out[:, 11:15] = 0.0

    log_mcap = np.log10(1.0 + np.maximum(np.nan_to_num(lag_mcap, nan=0.0), 0.0))
    peer_1m, idio_1m = barra_residualize_day(r1, log_mcap, ind_codes)
    peer_5m, idio_5m = barra_residualize_day(r5, log_mcap, ind_codes)
    out[:, 15] = np.clip(peer_1m, -2000.0, 2000.0)
    out[:, 16] = np.clip(peer_5m, -3000.0, 3000.0)

    out[:, 17] = is_chinext
    angle = 2.0 * math.pi * float(m_in) / 240.0
    out[:, 18] = math.sin(angle)
    out[:, 19] = math.cos(angle)

    if m_in < IDX_0935:
        out[:, 20] = 0.0
    else:
        decay = math.exp(-float(m_in - IDX_0935) / MORNING_PRIOR_DECAY_TAU_MIN)
        out[:, 20] = np.nan_to_num(morning_prior_0935, nan=0.0) * decay

    k_l2 = l2_prefix.shape[1] - 1
    dt_cur = float(CUTOFF_DURATION_MIN[k_l2])
    inc_ord = l2_prefix[:, k_l2, 0]
    inc_trd = l2_prefix[:, k_l2, 1]
    inc_can = l2_prefix[:, k_l2, 2]
    inc_c1s = l2_prefix[:, k_l2, 3]
    cum_ord = np.sum(l2_prefix[:, :, 0], axis=1)
    cum_can = np.sum(l2_prefix[:, :, 2], axis=1)

    out[:, 21] = inc_can / (inc_ord + 1.0)
    out[:, 22] = inc_trd / (inc_ord + 1.0)
    out[:, 23] = inc_c1s / (inc_can + 1.0)
    out[:, 24] = inc_c1s / (inc_ord + 1.0)
    out[:, 25] = cum_can / (cum_ord + 1.0)

    if k_l2 >= 2:
        prev_mins = float(np.sum(CUTOFF_DURATION_MIN[1:k_l2]))
        prev_can_rate = np.sum(l2_prefix[:, 1:k_l2, 2], axis=1) / max(prev_mins, 1.0)
        prev_c1s_rate = np.sum(l2_prefix[:, 1:k_l2, 3], axis=1) / max(prev_mins, 1.0)
    else:
        prev_can_rate = l2_prefix[:, 0, 2] / 5.0
        prev_c1s_rate = l2_prefix[:, 0, 3] / 5.0
    can_accel = np.clip((inc_can / dt_cur) / (prev_can_rate + 1.0) - 1.0, -5.0, 25.0)
    c1s_accel = np.clip((inc_c1s / dt_cur) / (prev_c1s_rate + 0.1) - 1.0, -5.0, 25.0)
    out[:, 26] = can_accel
    out[:, 27] = c1s_accel
    out[:, 28] = np.log1p(np.maximum(0.0, (inc_ord / dt_cur) / (np.maximum(lag_amt, 0.0) / 1e7 + 0.1)))

    out[:, 29] = np.clip(to_z, -5.0, 25.0)
    is_wakeup = ((m_in not in GRID_16_SET) & traded_now & ((to_z > WAKEUP_Z_THRESHOLD) | (np.abs(r1) > WAKEUP_ABS_RET_BP_THRESHOLD))).astype(np.float64)
    out[:, 30] = is_wakeup
    cum_amt = np.sum(np.maximum(np.nan_to_num(amt_prefix, nan=0.0), 0.0), axis=1)
    out[:, 31] = np.clip(cum_amt / (np.maximum(lag_amt, 0.0) + 1.0), 0.0, 10.0)

    if m_in >= 2:
        w_start = max(0, m_in - 4)
        sub_c = np.where(np.isfinite(c_prefix[:, w_start:m_in + 1]) & (c_prefix[:, w_start:m_in + 1] > 0), c_prefix[:, w_start:m_in + 1], safe_op[:, None])
        if w_start == 0:
            prev_sub = np.column_stack((safe_op, sub_c[:, :-1]))
        else:
            prev_sub = np.where(np.isfinite(c_prefix[:, w_start - 1:m_in]) & (c_prefix[:, w_start - 1:m_in] > 0), c_prefix[:, w_start - 1:m_in], safe_op[:, None])
        r_win = 1e4 * (sub_c / np.maximum(prev_sub, 1e-6) - 1.0)
        rvol = np.std(r_win, axis=1)
    else:
        rvol = np.abs(r1)
    out[:, 32] = np.clip(rvol, 0.0, 2000.0)

    out[:, 33] = np.clip(idio_1m, -2000.0, 2000.0)
    out[:, 34] = np.clip(idio_5m, -3000.0, 3000.0)
    out[:, 35] = np.clip(np.nan_to_num(prev_1d, nan=0.0), -2500.0, 2500.0)
    out[:, 36] = np.clip(np.nan_to_num(prev_5d, nan=0.0), -5000.0, 5000.0)
    out[:, 37] = np.clip(np.nan_to_num(prev_5d_vol, nan=0.0), 0.0, 2500.0)
    out[:, 38] = log_mcap
    out[:, 39] = np.clip(np.exp(-np.maximum(0.0, dist_up) / 200.0) * can_accel, -25.0, 25.0)
    out[:, 40] = np.clip(np.minimum(0.0, r1) * out[:, 8], -5000.0, 0.0)
    out[:, 41] = np.clip(prior_half_spread_slot, 0.0, 100.0)
    return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)


def _barra_residualize_day_matrix(
    y_mat: np.ndarray,
    log_mcap: np.ndarray,
    ind_codes: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """单日一次 Barra 投影矩阵化：对 `(n_stocks, T)` 多分钟矩阵一次性求留一法行业均值与特异残差。

    同一交易日设计矩阵 `D`（常数 + 标准化对数流通市值 + 事前申万行业哑变量）恒定，
    仅执行 1 次 SVD 构造伪逆投影矩阵 `P`，消除全天 205 分钟重复 SVD，与逐分钟 `barra_residualize_day` 数值等价。
    """
    n, n_cols = y_mat.shape
    y = np.where(np.isfinite(y_mat), y_mat, 0.0)
    s = np.where(
        np.isfinite(log_mcap),
        log_mcap,
        np.nanmedian(log_mcap) if np.isfinite(log_mcap).any() else 0.0,
    )
    s_std = float(np.std(s))
    s_z = (s - float(np.mean(s))) / s_std if s_std > 1e-9 else np.zeros(n, dtype=np.float64)

    uniq, inv, counts = np.unique(ind_codes, return_inverse=True, return_counts=True)
    n_ind = len(uniq)
    # 留一法行业均值：用 one-hot (n_ind, n) @ (n, T) 单次 BLAS dgemm 算齐全部 T 分钟
    ind_one_hot = np.zeros((n_ind, n), dtype=np.float64)
    ind_one_hot[inv, np.arange(n)] = 1.0
    ind_sums = ind_one_hot @ y  # (n_ind, T)
    mkt_mean = np.mean(y, axis=0, keepdims=True) if n else np.zeros((1, n_cols), dtype=np.float64)
    loo_num = ind_sums[inv] - y
    loo_den = (counts[inv] - 1)[:, None]
    peer = np.where(loo_den > 0, loo_num / np.maximum(loo_den, 1), mkt_mean)

    valid_inds = [k for k, cnt in enumerate(counts) if cnt >= 3]
    if len(valid_inds) > 1 and n > len(valid_inds) + 4:
        ref_k = max(valid_inds, key=lambda k: counts[k])
        dummy_ks = [k for k in valid_inds if k != ref_k]
        design = np.empty((n, 2 + len(dummy_ks)), dtype=np.float64)
        design[:, 0] = 1.0
        design[:, 1] = s_z
        for col_i, k in enumerate(dummy_ks, start=2):
            design[:, col_i] = (inv == k).astype(np.float64)
    else:
        design = np.column_stack((np.ones(n, dtype=np.float64), s_z))

    u_mat, s_sv, vt_mat = np.linalg.svd(design, full_matrices=False)
    cutoff = 1e-8 * float(s_sv[0]) if len(s_sv) else 0.0
    s_inv = np.where(s_sv > cutoff, 1.0 / np.where(s_sv > cutoff, s_sv, 1.0), 0.0)
    proj = (vt_mat.T * s_inv) @ u_mat.T  # (K, n)
    resid = y - design @ (proj @ y)
    return peer, resid


def extract_arm1b_day_candidates_fast(
    tensors: LoadedXsheMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    day_i: int,
    morning_prior_day: np.ndarray,
) -> dict[str, dict[str, np.ndarray]]:
    """B1 单日单遍矩阵化 Arm 1B 候选与 42 维特征提取器：
    1) 废除 00/300 外层重复日内扫描，每日仅扫 1 遍 `(n_sub, 240)` 张量；
    2) 单日预解 1 次 Barra 投影矩阵，一次性算出全天 205 允许分钟的 `peer_1m, idio_1m, peer_5m, idio_5m`；
    3) 一次性算完 `amt_1m`/`l2_inc` 前缀和与 `sel_mask = elig & (is_grid | is_wakeup)`，仅对命中点提取 42 维特征并按板切分；
    4) 严格遵守 R1-3 期指 `+5s` 送达缓冲：`m_in == 0 (09:31)` 4 项期指领滞特征严格置 `0.0`，`m_in >= 1` 仅读 `m_in - 1` 期指 bar。
    """
    d_str = tensors.days[day_i]
    c_sub, _ = tensors.szse344_by_day[d_str]
    empty_board = {
        "code_j": np.empty(0, dtype=np.int32),
        "m_in": np.empty(0, dtype=np.int32),
        "is_wake": np.empty(0, dtype=bool),
        "x_f32": np.empty((0, len(ARM1B_FEATURES)), dtype=np.float32),
    }
    if not len(c_sub):
        return {"00": dict(empty_board), "300": dict(empty_board)}

    n_sub = len(c_sub)
    is_cx = tensors.is_chinext[c_sub]
    p_pool = tensors.pool_idx[day_i, c_sub]
    l1_op = tensors.l1_open[day_i, c_sub]
    l1_pc = tensors.l1_prev_close[day_i, c_sub]
    lu = tensors.l1_limit_up[day_i, c_sub]
    ld = tensors.l1_limit_down[day_i, c_sub]
    l1_vol = tensors.l1_volume[day_i, c_sub]
    lag_a = tensors.lag_amount[day_i, c_sub]
    lag_m = tensors.lag_mcap[day_i, c_sub]
    p1 = tensors.prev_1d_ret_bp[day_i, c_sub]
    p5 = tensors.prev_5d_ret_bp[day_i, c_sub]
    p5v = tensors.prev_5d_vol_bp[day_i, c_sub]
    ind_c = tensors.ind_code_idx[day_i, c_sub]
    pr_0935 = np.nan_to_num(morning_prior_day[c_sub], nan=0.0)

    c_day = tensors.close_1m[day_i, c_sub].astype(np.float64)
    l_day = tensors.low_1m[day_i, c_sub].astype(np.float64)
    h_day = tensors.high_1m[day_i, c_sub].astype(np.float64)
    v_day = tensors.vol_1m[day_i, c_sub].astype(np.float64)
    a_day = np.maximum(np.nan_to_num(tensors.amt_1m[day_i, c_sub].astype(np.float64), nan=0.0), 0.0)
    l2_day = tensors.l2_inc[day_i, c_sub].astype(np.float64)
    mu20_day = tensors.mu20_amt_1m[day_i, c_sub].astype(np.float64)
    sd20_day = tensors.sd20_amt_1m[day_i, c_sub].astype(np.float64)

    # 全天 240 分钟价格基准矩阵
    c_ok = np.isfinite(c_day) & (c_day > 0.0)
    p_now = np.where(c_ok, c_day, l1_op[:, None])
    safe_p = np.maximum(np.where(np.isfinite(p_now) & (p_now > 0.0), p_now, 1e-6), 1e-6)
    has_op = np.isfinite(l1_op) & (l1_op > 0.0)
    safe_op = np.maximum(np.where(has_op[:, None], l1_op[:, None], safe_p), 1e-6)
    has_pc = np.isfinite(l1_pc) & (l1_pc > 0.0)
    safe_pc = np.maximum(np.where(has_pc[:, None], l1_pc[:, None], safe_op), 1e-6)

    def _lag_ref(lag: int) -> np.ndarray:
        ref = safe_op.copy()
        cand = c_day[:, :-lag]
        ok_c = c_ok[:, :-lag]
        ref[:, lag:] = np.maximum(np.where(ok_c, cand, safe_op[:, lag:]), 1e-6)
        return ref

    raw_r1_240 = 1e4 * (safe_p / _lag_ref(1) - 1.0)
    r1_240 = np.clip(raw_r1_240, -2000.0, 2000.0)
    r5_240 = np.clip(1e4 * (safe_p / _lag_ref(5) - 1.0), -3000.0, 3000.0)

    # 切至 205 允许分钟做单日一次 Barra 投影 (n_sub, 205)
    m_all = ALLOWED_ARM1B_MINUTES
    r1_allow = r1_240[:, m_all]
    r5_allow = r5_240[:, m_all]
    log_mcap = np.log10(1.0 + np.maximum(np.nan_to_num(lag_m, nan=0.0), 0.0))

    # 一次性计算 1m 与 5m 合并投影（拼成 (n_sub, 410) 只做 1 次 SVD！）
    y_both = np.hstack((r1_allow, r5_allow))
    peer_both, idio_both = _barra_residualize_day_matrix(y_both, log_mcap, ind_c)
    n_allow = len(m_all)
    peer_1m_allow = np.clip(peer_both[:, :n_allow], -2000.0, 2000.0)
    peer_5m_allow = np.clip(peer_both[:, n_allow:], -3000.0, 3000.0)
    idio_1m_allow = np.clip(idio_both[:, :n_allow], -2000.0, 2000.0)
    idio_5m_allow = np.clip(idio_both[:, n_allow:], -3000.0, 3000.0)

    # 先算全天 (n_sub, 205) 可交易资格与异常唤醒布尔掩码
    p_allow = c_day[:, m_all]
    v_allow = v_day[:, m_all]
    l_allow = l_day[:, m_all]
    h_allow = h_day[:, m_all]
    a_allow = a_day[:, m_all]
    mu_allow = mu20_day[:, m_all]
    sd_allow = sd20_day[:, m_all]

    ld_col = ld[:, None]
    lu_col = lu[:, None]
    halted_allow = (l1_vol[:, None] <= 0.0) | (~np.isfinite(p_allow)) | (p_allow <= 0.0)
    valid_base = (
        (~halted_allow)
        & np.isfinite(p_allow)
        & (p_allow > 0.0)
        & np.isfinite(ld_col)
        & np.isfinite(lu_col)
        & (ld_col > 0.0)
        & (lu_col > ld_col)
    )
    is_lim_up = valid_base & (p_allow >= lu_col - LIMIT_EPS) & ((v_allow <= 0.0) | (l_allow >= lu_col - LIMIT_EPS))
    is_lim_dn = valid_base & (~is_lim_up) & (p_allow <= ld_col + LIMIT_EPS) & ((v_allow <= 0.0) | (h_allow <= ld_col + LIMIT_EPS))
    elig_allow = valid_base & (~is_lim_up) & (~is_lim_dn)

    traded_allow = np.isfinite(v_allow) & (v_allow > 0.0)
    to_z_allow = np.where(
        sd_allow > 1.0,
        (a_allow - np.maximum(mu_allow, 0.0)) / np.where(sd_allow > 1.0, sd_allow, 1.0),
        0.0,
    )
    is_wake_allow = (
        (~_ALLOWED_IS_GRID[None, :])
        & traded_allow
        & ((to_z_allow > WAKEUP_Z_THRESHOLD) | (np.abs(r1_allow) > WAKEUP_ABS_RET_BP_THRESHOLD))
    )
    sel_allow = elig_allow & (_ALLOWED_IS_GRID[None, :] | is_wake_allow)

    # 转置取 nonzero，严格保证行序为 (m_in 升序, stock_pos 升序)
    a_pos, s_pos = np.nonzero(sel_allow.T)
    if not len(a_pos):
        return {"00": dict(empty_board), "300": dict(empty_board)}

    n_hits = len(a_pos)
    m_hit = m_all[a_pos]
    is_wake_hit = is_wake_allow[s_pos, a_pos]

    # 预计算前缀和：成交额 (n_sub, 240) 与 L2 累计 (n_sub, 88, 4)
    cum_amt_240 = np.cumsum(a_day, axis=1)
    cum_l2_ord = np.cumsum(l2_day[:, :, 0], axis=1)
    cum_l2_can = np.cumsum(l2_day[:, :, 2], axis=1)
    cum_l2_c1s = np.cumsum(l2_day[:, :, 3], axis=1)

    # 仅对命中点组装 42 维特征矩阵
    feat = np.zeros((n_hits, len(ARM1B_FEATURES)), dtype=np.float64)

    sp_h = safe_p[s_pos, m_hit]
    sop_h = safe_op[s_pos, m_hit]
    spc_h = safe_pc[s_pos, m_hit]
    r1_h = r1_allow[s_pos, a_pos]
    r5_h = r5_allow[s_pos, a_pos]

    # 滞后 3m 与 15m 仅对命中点查表计算
    m_lag3 = np.maximum(0, m_hit - 3)
    c_l3 = c_day[s_pos, m_lag3]
    ref3_h = np.where((m_hit >= 3) & np.isfinite(c_l3) & (c_l3 > 0.0), c_l3, sop_h)
    r3_h = np.clip(1e4 * (sp_h / np.maximum(ref3_h, 1e-6) - 1.0), -2500.0, 2500.0)

    m_lag15 = np.maximum(0, m_hit - 15)
    c_l15 = c_day[s_pos, m_lag15]
    ref15_h = np.where((m_hit >= 15) & np.isfinite(c_l15) & (c_l15 > 0.0), c_l15, sop_h)
    r15_h = np.clip(1e4 * (sp_h / np.maximum(ref15_h, 1e-6) - 1.0), -3500.0, 3500.0)

    feat[:, 0] = r1_h
    feat[:, 1] = r3_h
    feat[:, 2] = r5_h
    feat[:, 3] = r15_h
    feat[:, 4] = np.clip(1e4 * (sp_h / sop_h - 1.0), -3500.0, 3500.0)
    feat[:, 5] = np.clip(1e4 * (sop_h / spc_h - 1.0), -2500.0, 2500.0)

    trd_h = traded_allow[s_pos, a_pos]
    h_h = h_allow[s_pos, a_pos]
    l_h = l_allow[s_pos, a_pos]
    v_h = v_allow[s_pos, a_pos]
    a_h = a_allow[s_pos, a_pos]
    mu_h = mu_allow[s_pos, a_pos]

    hl_h = np.where(trd_h & np.isfinite(h_h) & np.isfinite(l_h) & (h_h >= l_h), 1e4 * (h_h - l_h) / sp_h, 0.0)
    vwap_h = np.divide(a_h, np.maximum(v_h, 0.0), out=sp_h.copy(), where=trd_h)
    vdev_h = np.where(trd_h, 1e4 * (vwap_h / sp_h - 1.0), 0.0)
    to_ratio_h = a_h / (np.maximum(mu_h, 0.0) + 1.0)
    feat[:, 6] = np.clip(hl_h, 0.0, 2500.0)
    feat[:, 7] = np.clip(vdev_h, -1000.0, 1000.0)
    feat[:, 8] = np.clip(np.log1p(np.maximum(0.0, to_ratio_h)), 0.0, 10.0)

    lu_h = lu[s_pos]
    ld_h = ld[s_pos]
    has_lu_h = np.isfinite(lu_h) & (lu_h > 0.0)
    has_ld_h = np.isfinite(ld_h) & (ld_h > 0.0)
    dist_up_h = np.clip(np.where(has_lu_h, 1e4 * (lu_h / sp_h - 1.0), 2000.0), -50.0, 3500.0)
    dist_dn_h = np.clip(np.where(has_ld_h, 1e4 * (sp_h / np.maximum(ld_h, 1e-6) - 1.0), 2000.0), -50.0, 3500.0)
    feat[:, 9] = dist_up_h
    feat[:, 10] = dist_dn_h

    # R1-3 期指 +5s 送达缓冲：m_hit == 0 (09:31:00) 严格置 0.0，m_hit >= 1 读 m_hit - 1 期指 bar
    has_fut_h = m_hit > 0
    if np.any(has_fut_h):
        fm = np.maximum(0, m_hit - 1)
        f1_day = tensors.fut_ret_1m_bp[day_i]  # (3, 240)
        f5_day = tensors.fut_ret_5m_bp[day_i]  # (3, 240)
        p_h = p_pool[s_pos]
        f1_0 = np.clip(f1_day[0, fm] - r1_h, -2000.0, 2000.0)
        f1_1 = np.clip(f1_day[1, fm] - r1_h, -2000.0, 2000.0)
        f1_2 = np.clip(f1_day[2, fm] - r1_h, -2000.0, 2000.0)
        matched_f5 = np.where(p_h == 0, f5_day[0, fm], np.where(p_h == 1, f5_day[1, fm], f5_day[2, fm]))
        f5_lead = np.clip(matched_f5 - r5_h, -3000.0, 3000.0)
        feat[:, 11] = np.where(has_fut_h, f1_0, 0.0)
        feat[:, 12] = np.where(has_fut_h, f1_1, 0.0)
        feat[:, 13] = np.where(has_fut_h, f1_2, 0.0)
        feat[:, 14] = np.where(has_fut_h, f5_lead, 0.0)

    feat[:, 15] = peer_1m_allow[s_pos, a_pos]
    feat[:, 16] = peer_5m_allow[s_pos, a_pos]
    feat[:, 17] = is_cx[s_pos].astype(np.float64)
    feat[:, 18] = _ALLOWED_SIN[a_pos]
    feat[:, 19] = _ALLOWED_COS[a_pos]

    # < 09:35 早盘先验严格置 0.0
    ge_935 = m_hit >= IDX_0935
    decay_h = np.where(ge_935, np.exp(-np.maximum(0.0, (m_hit - IDX_0935).astype(np.float64)) / MORNING_PRIOR_DECAY_TAU_MIN), 0.0)
    feat[:, 20] = pr_0935[s_pos] * decay_h

    # szse-full683 L2 增量与撤单加速度
    k_h = _ALLOWED_L2_IDX[a_pos]
    dt_h = CUTOFF_DURATION_MIN[k_h]
    inc_ord_h = l2_day[s_pos, k_h, 0]
    inc_trd_h = l2_day[s_pos, k_h, 1]
    inc_can_h = l2_day[s_pos, k_h, 2]
    inc_c1s_h = l2_day[s_pos, k_h, 3]
    cum_ord_h = cum_l2_ord[s_pos, k_h]
    cum_can_h = cum_l2_can[s_pos, k_h]

    feat[:, 21] = inc_can_h / (inc_ord_h + 1.0)
    feat[:, 22] = inc_trd_h / (inc_ord_h + 1.0)
    feat[:, 23] = inc_c1s_h / (inc_can_h + 1.0)
    feat[:, 24] = inc_c1s_h / (inc_ord_h + 1.0)
    feat[:, 25] = cum_can_h / (cum_ord_h + 1.0)

    km1 = np.maximum(0, k_h - 1)
    prev_mins_h = np.maximum(_CUTOFF_PREV_MINS[k_h], 1.0)
    ge_k2 = k_h >= 2
    prev_can_rate_h = np.where(
        ge_k2,
        (cum_l2_can[s_pos, km1] - l2_day[s_pos, 0, 2]) / prev_mins_h,
        l2_day[s_pos, 0, 2] / 5.0,
    )
    prev_c1s_rate_h = np.where(
        ge_k2,
        (cum_l2_c1s[s_pos, km1] - l2_day[s_pos, 0, 3]) / prev_mins_h,
        l2_day[s_pos, 0, 3] / 5.0,
    )
    can_accel_h = np.clip((inc_can_h / dt_h) / (prev_can_rate_h + 1.0) - 1.0, -5.0, 25.0)
    c1s_accel_h = np.clip((inc_c1s_h / dt_h) / (prev_c1s_rate_h + 0.1) - 1.0, -5.0, 25.0)
    feat[:, 26] = can_accel_h
    feat[:, 27] = c1s_accel_h
    lag_a_h = lag_a[s_pos]
    feat[:, 28] = np.log1p(np.maximum(0.0, (inc_ord_h / dt_h) / (np.maximum(lag_a_h, 0.0) / 1e7 + 0.1)))

    feat[:, 29] = np.clip(to_z_allow[s_pos, a_pos], -5.0, 25.0)
    feat[:, 30] = is_wake_hit.astype(np.float64)
    feat[:, 31] = np.clip(cum_amt_240[s_pos, m_hit] / (np.maximum(lag_a_h, 0.0) + 1.0), 0.0, 10.0)

    # 5 分钟滚动已实现波动率：仅对命中点精确计算
    rvol_h = np.abs(r1_h)
    ge4 = m_hit >= 4
    if np.any(ge4):
        sg4 = s_pos[ge4]
        mg4 = m_hit[ge4]
        win5 = raw_r1_240[sg4[:, None], mg4[:, None] + np.arange(-4, 1, dtype=np.int32)[None, :]]
        rvol_h[ge4] = np.std(win5, axis=1)
    eq3 = m_hit == 3
    if np.any(eq3):
        rvol_h[eq3] = np.std(raw_r1_240[s_pos[eq3], :4], axis=1)
    eq2 = m_hit == 2
    if np.any(eq2):
        rvol_h[eq2] = np.std(raw_r1_240[s_pos[eq2], :3], axis=1)
    feat[:, 32] = np.clip(rvol_h, 0.0, 2000.0)

    feat[:, 33] = idio_1m_allow[s_pos, a_pos]
    feat[:, 34] = idio_5m_allow[s_pos, a_pos]
    feat[:, 35] = np.clip(np.nan_to_num(p1[s_pos], nan=0.0), -2500.0, 2500.0)
    feat[:, 36] = np.clip(np.nan_to_num(p5[s_pos], nan=0.0), -5000.0, 5000.0)
    feat[:, 37] = np.clip(np.nan_to_num(p5v[s_pos], nan=0.0), 0.0, 2500.0)
    feat[:, 38] = log_mcap[s_pos]
    feat[:, 39] = np.clip(np.exp(-np.maximum(0.0, dist_up_h) / 200.0) * can_accel_h, -25.0, 25.0)
    feat[:, 40] = np.clip(np.minimum(0.0, r1_h) * feat[:, 8], -5000.0, 0.0)
    feat[:, 41] = np.clip(spread_table.lookup_minute_vec(is_cx[s_pos], p_pool[s_pos], m_hit), 0.0, 100.0)

    feat_f32 = np.nan_to_num(feat, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
    codes_hit = c_sub[s_pos]
    cx_hit = is_cx[s_pos]

    out: dict[str, dict[str, np.ndarray]] = {}
    for b_str, b_sel in (("00", ~cx_hit), ("300", cx_hit)):
        if np.any(b_sel):
            out[b_str] = {
                "code_j": codes_hit[b_sel].astype(np.int32, copy=False),
                "m_in": m_hit[b_sel].astype(np.int32, copy=False),
                "is_wake": is_wake_hit[b_sel].astype(bool, copy=False),
                "x_f32": feat_f32[b_sel],
            }
        else:
            out[b_str] = dict(empty_board)
    return out


@dataclass
class LoadedXsheMarketTensors:
    days: tuple[str, ...]
    oof_days: tuple[str, ...]
    codes: tuple[str, ...]
    is_chinext: np.ndarray              # (n_codes,) bool
    close_1m: np.ndarray                # (n_days, n_codes, 240) float32
    low_1m: np.ndarray                  # (n_days, n_codes, 240) float32
    high_1m: np.ndarray                 # (n_days, n_codes, 240) float32
    vol_1m: np.ndarray                  # (n_days, n_codes, 240) float32
    amt_1m: np.ndarray                  # (n_days, n_codes, 240) float32
    l2_inc: np.ndarray                  # (n_days, n_codes, 88, 4) int32
    szse344_by_day: dict[str, tuple[np.ndarray, np.ndarray]]  # day -> (code_idx_int32, raw_f32[:, 344])
    l1_open: np.ndarray                 # (n_days, n_codes) float64
    l1_prev_close: np.ndarray           # (n_days, n_codes) float64
    l1_limit_up: np.ndarray             # (n_days, n_codes) float64
    l1_limit_down: np.ndarray           # (n_days, n_codes) float64
    l1_volume: np.ndarray               # (n_days, n_codes) float64
    adj: np.ndarray                     # (n_days, n_codes) float64
    econ_close: np.ndarray              # (n_days, n_codes) float64
    lag_amount: np.ndarray              # (n_days, n_codes) float64
    lag_mcap: np.ndarray                # (n_days, n_codes) float64
    prev_1d_ret_bp: np.ndarray          # (n_days, n_codes) float64
    prev_5d_ret_bp: np.ndarray          # (n_days, n_codes) float64
    prev_5d_vol_bp: np.ndarray          # (n_days, n_codes) float64
    prev_intraday_bp: np.ndarray        # (n_days, n_codes) float64
    ind_code_idx: np.ndarray            # (n_days, n_codes) int32
    ind_vocab: tuple[str, ...]
    pool_idx: np.ndarray                # (n_days, n_codes) int32
    fut_ret_1m_bp: np.ndarray           # (n_days, 3, 240) float64 (bar m, available at CLOCK_NS[m] + 5s)
    fut_ret_5m_bp: np.ndarray           # (n_days, 3, 240) float64 (bar m, available at CLOCK_NS[m] + 5s)
    fut_open_ret_0935_bp: np.ndarray    # (n_days, 3) float64 (bar 09:34, available at 09:34:05 <= 09:35:00)
    fut_settle_ret_0935_bp: np.ndarray  # (n_days, 3) float64 (bar 09:34, available at 09:34:05 <= 09:35:00)
    mu20_amt_1m: np.ndarray             # (n_days, n_codes, 240) float32
    sd20_amt_1m: np.ndarray             # (n_days, n_codes, 240) float32
    next_f5_sell_day: np.ndarray        # (n_days, n_codes) int32 (long exit needs sell)
    next_f5_sell_clk_ns: np.ndarray     # (n_days, n_codes) int64
    next_f5_sell_vwap_adj: np.ndarray   # (n_days, n_codes) float64
    next_f5_buy_day: np.ndarray         # (n_days, n_codes) int32 (short exit needs buy)
    next_f5_buy_clk_ns: np.ndarray      # (n_days, n_codes) int64
    next_f5_buy_vwap_adj: np.ndarray    # (n_days, n_codes) float64
    terminal_mark_adj: np.ndarray       # (n_days, n_codes) float64
    same_day_f5_sell_min: np.ndarray | None = None  # (n_days, n_codes, 240) uint8 (255 = none)
    same_day_f5_buy_min: np.ndarray | None = None   # (n_days, n_codes, 240) uint8 (255 = none)


def compute_sliding_prior20d_1m_stats(amt_1m: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """沿日期轴计算严格事前过去 20 个交易日同一 1 分钟槽位的成交额均值与样本标准差（零当日泄漏，按股分块并发）。"""
    n_days, n_codes, n_mins = amt_1m.shape
    mu_out = np.zeros((n_days, n_codes, n_mins), dtype=np.float32)
    sd_out = np.zeros((n_days, n_codes, n_mins), dtype=np.float32)

    def _run_chunk(c_start: int, c_stop: int) -> None:
        m_c = c_stop - c_start
        ring = np.zeros((20, m_c, n_mins), dtype=np.float64)
        ring_valid = np.zeros((20, m_c, n_mins), dtype=np.int32)
        sum_x = np.zeros((m_c, n_mins), dtype=np.float64)
        sum_x2 = np.zeros((m_c, n_mins), dtype=np.float64)
        cnt = np.zeros((m_c, n_mins), dtype=np.int32)

        for d_i in range(n_days):
            has_2 = cnt >= 2
            has_1 = cnt >= 1
            mean_cur = np.divide(sum_x, np.maximum(cnt, 1), out=np.zeros_like(sum_x), where=has_1)
            var_num = np.maximum(0.0, sum_x2 - (sum_x * sum_x) / np.maximum(cnt, 1))
            var_cur = np.divide(var_num, np.maximum(cnt - 1, 1), out=np.zeros_like(sum_x), where=has_2)
            mu_out[d_i, c_start:c_stop] = mean_cur.astype(np.float32)
            sd_out[d_i, c_start:c_stop] = np.where(cnt >= 5, np.sqrt(var_cur), 0.0).astype(np.float32)

            slot = d_i % 20
            if d_i >= 20:
                old_x = ring[slot]
                old_v = ring_valid[slot]
                sum_x -= old_x
                sum_x2 -= old_x * old_x
                cnt -= old_v

            cur_raw = amt_1m[d_i, c_start:c_stop].astype(np.float64)
            cur_ok = np.isfinite(cur_raw) & (cur_raw >= 0.0)
            cur_clean = np.where(cur_ok, cur_raw, 0.0)
            ring[slot] = cur_clean
            ring_valid[slot] = cur_ok.astype(np.int32)
            sum_x += cur_clean
            sum_x2 += cur_clean * cur_clean
            cnt += ring_valid[slot]

    if n_codes >= 256 and n_days >= 10:
        n_chunks = min(8, max(1, n_codes // 128))
        edges = np.linspace(0, n_codes, n_chunks + 1, dtype=np.intp).tolist()
        with ThreadPoolExecutor(max_workers=n_chunks) as pool:
            futs = [pool.submit(_run_chunk, edges[i], edges[i + 1]) for i in range(n_chunks) if edges[i + 1] > edges[i]]
            for fut in futs:
                fut.result()
    else:
        _run_chunk(0, n_codes)

    return mu_out, sd_out


def precompute_f5_cross_day_tables(
    low_1m: np.ndarray,
    high_1m: np.ndarray,
    vol_1m: np.ndarray,
    amt_1m: np.ndarray,
    lim_dn: np.ndarray,
    lim_up: np.ndarray,
    adj: np.ndarray,
    econ_close: np.ndarray,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
]:
    """预计算：
    1) 后续交易日 `t' > t` 的最早可卖出平多 / 最早可买入平空 F5 清算点；
    2) 沿分钟轴 `m = 236..0` 逆向递推的同日后缀最早可卖/可买分钟表 `same_day_f5_{sell,buy}_min[d, c, m]` (`uint8`, `255` 表示当日后续无解)，
       供 `resolve_exit_and_f5_vectors` O(1) 向量化查表。
    """
    n_days, n_codes, _ = vol_1m.shape
    cont_slice = slice(0, IDX_1457 + 1)  # 09:31..14:57 连续竞价

    day_first_sell_clk = np.full((n_days, n_codes), -1, dtype=np.int64)
    day_first_sell_px_adj = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    day_first_buy_clk = np.full((n_days, n_codes), -1, dtype=np.int64)
    day_first_buy_px_adj = np.full((n_days, n_codes), np.nan, dtype=np.float64)

    same_day_sell_min = np.full((n_days, n_codes, 240), SAME_DAY_F5_NONE, dtype=np.uint8)
    same_day_buy_min = np.full((n_days, n_codes, 240), SAME_DAY_F5_NONE, dtype=np.uint8)

    def _compute_day_f5(t: int) -> None:
        v_d = vol_1m[t, :, cont_slice].astype(np.float64)
        a_d = amt_1m[t, :, cont_slice].astype(np.float64)
        h_d = high_1m[t, :, cont_slice].astype(np.float64)
        l_d = low_1m[t, :, cont_slice].astype(np.float64)
        ld_t = lim_dn[t][:, None]
        lu_t = lim_up[t][:, None]
        adj_t = adj[t]

        can_sell_same = (v_d > 0.0) & np.isfinite(h_d) & np.isfinite(ld_t) & (h_d > ld_t + LIMIT_EPS)
        can_buy_same = (v_d > 0.0) & np.isfinite(l_d) & np.isfinite(lu_t) & (l_d < lu_t - LIMIT_EPS)
        cur_sm = np.full(n_codes, SAME_DAY_F5_NONE, dtype=np.uint8)
        cur_bm = np.full(n_codes, SAME_DAY_F5_NONE, dtype=np.uint8)
        for m in range(IDX_1457, -1, -1):
            m_u8 = np.uint8(m)
            cur_sm = np.where(can_sell_same[:, m], m_u8, cur_sm)
            cur_bm = np.where(can_buy_same[:, m], m_u8, cur_bm)
            same_day_sell_min[t, :, m] = cur_sm
            same_day_buy_min[t, :, m] = cur_bm

        traded = (
            np.isfinite(v_d)
            & (v_d > 0.0)
            & np.isfinite(a_d)
            & (a_d > 0.0)
            & np.isfinite(adj_t)[:, None]
            & (adj_t[:, None] > 0.0)
        )
        can_sell = traded & np.isfinite(ld_t) & (h_d > ld_t + LIMIT_EPS)
        can_buy = traded & np.isfinite(lu_t) & (l_d < lu_t - LIMIT_EPS)

        has_s = can_sell.any(axis=1)
        if has_s.any():
            m_s = np.argmax(can_sell[has_s], axis=1)
            rows_s = np.flatnonzero(has_s)
            vwap_s = a_d[rows_s, m_s] / v_d[rows_s, m_s]
            day_first_sell_clk[t, rows_s] = CLOCK_NS[m_s]
            day_first_sell_px_adj[t, rows_s] = vwap_s * adj_t[rows_s]

        has_b = can_buy.any(axis=1)
        if has_b.any():
            m_b = np.argmax(can_buy[has_b], axis=1)
            rows_b = np.flatnonzero(has_b)
            vwap_b = a_d[rows_b, m_b] / v_d[rows_b, m_b]
            day_first_buy_clk[t, rows_b] = CLOCK_NS[m_b]
            day_first_buy_px_adj[t, rows_b] = vwap_b * adj_t[rows_b]

    if n_days >= 8 and n_codes >= 128:
        with ThreadPoolExecutor(max_workers=min(12, n_days)) as pool:
            list(pool.map(_compute_day_f5, range(n_days)))
    else:
        for t in range(n_days):
            _compute_day_f5(t)

    next_sell_day = np.full((n_days, n_codes), n_days, dtype=np.int32)
    next_sell_clk = np.full((n_days, n_codes), CLOCK_NS[IDX_1457], dtype=np.int64)
    next_sell_px = np.full((n_days, n_codes), np.nan, dtype=np.float64)

    next_buy_day = np.full((n_days, n_codes), n_days, dtype=np.int32)
    next_buy_clk = np.full((n_days, n_codes), CLOCK_NS[IDX_1457], dtype=np.int64)
    next_buy_px = np.full((n_days, n_codes), np.nan, dtype=np.float64)

    term_mark_adj = np.full((n_days, n_codes), np.nan, dtype=np.float64)

    cur_sd = np.full(n_codes, n_days, dtype=np.int32)
    cur_sc = np.full(n_codes, CLOCK_NS[IDX_1457], dtype=np.int64)
    cur_sp = np.full(n_codes, np.nan, dtype=np.float64)

    cur_bd = np.full(n_codes, n_days, dtype=np.int32)
    cur_bc = np.full(n_codes, CLOCK_NS[IDX_1457], dtype=np.int64)
    cur_bp = np.full(n_codes, np.nan, dtype=np.float64)

    running_mark = np.full(n_codes, np.nan, dtype=np.float64)

    for t in range(n_days - 1, -1, -1):
        ok_m = (~np.isfinite(running_mark)) & np.isfinite(econ_close[t]) & (econ_close[t] > 0.0)
        running_mark = np.where(ok_m, econ_close[t], running_mark)
        term_mark_adj[t] = running_mark

        next_sell_day[t] = cur_sd
        next_sell_clk[t] = cur_sc
        next_sell_px[t] = cur_sp

        next_buy_day[t] = cur_bd
        next_buy_clk[t] = cur_bc
        next_buy_px[t] = cur_bp

        ok_s = day_first_sell_clk[t] >= 0
        cur_sd = np.where(ok_s, t, cur_sd)
        cur_sc = np.where(ok_s, day_first_sell_clk[t], cur_sc)
        cur_sp = np.where(ok_s, day_first_sell_px_adj[t], cur_sp)

        ok_b = day_first_buy_clk[t] >= 0
        cur_bd = np.where(ok_b, t, cur_bd)
        cur_bc = np.where(ok_b, day_first_buy_clk[t], cur_bc)
        cur_bp = np.where(ok_b, day_first_buy_px_adj[t], cur_bp)

    return (
        next_sell_day,
        next_sell_clk,
        next_sell_px,
        next_buy_day,
        next_buy_clk,
        next_buy_px,
        term_mark_adj,
        same_day_sell_min,
        same_day_buy_min,
    )


def resolve_entry_vectors(
    tensors: LoadedXsheMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    m_in_arr: np.ndarray,
) -> dict[str, np.ndarray]:
    """每板仅提取 1 次入场事前盘口、下一 1m VWAP 与公共参考向量，供 5 个持有期共享复用。"""
    n = len(day_idx)
    p_in = tensors.close_1m[day_idx, code_idx, m_in_arr].astype(np.float64)
    v_in_ref = tensors.vol_1m[day_idx, code_idx, m_in_arr].astype(np.float64)
    l_in_ref = tensors.low_1m[day_idx, code_idx, m_in_arr].astype(np.float64)
    h_in_ref = tensors.high_1m[day_idx, code_idx, m_in_arr].astype(np.float64)

    lim_dn = tensors.l1_limit_down[day_idx, code_idx]
    lim_up = tensors.l1_limit_up[day_idx, code_idx]
    adj_cur = np.where(
        np.isfinite(tensors.adj[day_idx, code_idx]) & (tensors.adj[day_idx, code_idx] > 0.0),
        tensors.adj[day_idx, code_idx],
        1.0,
    )
    halted = (tensors.l1_volume[day_idx, code_idx] <= 0.0) | (~np.isfinite(p_in)) | (p_in <= 0.0)

    is_cx = tensors.is_chinext[code_idx]
    p_pool = tensors.pool_idx[day_idx, code_idx]
    hs_in = spread_table.lookup_minute_vec(is_cx, p_pool, m_in_arr)
    pre_bid1, pre_ask1, pre_bid_ok, pre_ask_ok = build_causal_quote_pair(
        p_in, v_in_ref, l_in_ref, h_in_ref, lim_dn, lim_up, hs_in, halted
    )

    m_in_exec = m_in_arr + 1
    v_in_1m = np.maximum(np.nan_to_num(tensors.vol_1m[day_idx, code_idx, m_in_exec].astype(np.float64), nan=0.0), 0.0)
    a_in_1m = np.maximum(np.nan_to_num(tensors.amt_1m[day_idx, code_idx, m_in_exec].astype(np.float64), nan=0.0), 0.0)
    l_in_1m = tensors.low_1m[day_idx, code_idx, m_in_exec].astype(np.float64)
    h_in_1m = tensors.high_1m[day_idx, code_idx, m_in_exec].astype(np.float64)
    vwap_in_1m = np.divide(a_in_1m, v_in_1m, out=np.zeros(n, dtype=np.float64), where=v_in_1m > 0.0)
    lock_in_buy = (v_in_1m > 0.0) & np.isfinite(lim_up) & (l_in_1m >= lim_up - LIMIT_EPS)
    lock_in_sell = (v_in_1m > 0.0) & np.isfinite(lim_dn) & (h_in_1m <= lim_dn + LIMIT_EPS)

    term_px = np.where(
        np.isfinite(tensors.terminal_mark_adj[day_idx, code_idx]) & (tensors.terminal_mark_adj[day_idx, code_idx] > 0.0),
        tensors.terminal_mark_adj[day_idx, code_idx] / adj_cur,
        0.5 * (np.maximum(pre_bid1, 1e-6) + np.maximum(pre_ask1, 1e-6)),
    )

    return {
        "halted": halted,
        "pre_bid1": pre_bid1,
        "pre_ask1": pre_ask1,
        "pre_two_sided_ok": pre_bid_ok & pre_ask_ok,
        "prior_half_spread_bp": hs_in,
        "entry_1m_vwap": vwap_in_1m,
        "entry_1m_volume": v_in_1m,
        "entry_1m_locked_buy": lock_in_buy,
        "entry_1m_locked_sell": lock_in_sell,
        "terminal_mark_px": term_px,
        "_lim_dn": lim_dn,
        "_lim_up": lim_up,
        "_adj_cur": adj_cur,
        "_is_cx": is_cx,
        "_p_pool": p_pool,
    }


def resolve_exit_and_f5_vectors(
    tensors: LoadedXsheMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    m_in_arr: np.ndarray,
    m_out_arr: np.ndarray,
    *,
    entry_cache: Mapping[str, np.ndarray] | None = None,
    include_date_strings: bool = False,
) -> dict[str, np.ndarray]:
    """对一组候选样本 `(day_idx, code_idx, m_in, m_out)` 批量向量化计算双锚退出盘口、下一 1m VWAP 及 O(1) F5 顺延清算点。"""
    n = len(day_idx)
    ec = entry_cache if entry_cache is not None else resolve_entry_vectors(
        tensors, spread_table, day_idx, code_idx, m_in_arr
    )

    lim_dn = ec["_lim_dn"]
    lim_up = ec["_lim_up"]
    adj_cur = ec["_adj_cur"]
    halted = ec["halted"]
    is_cx = ec["_is_cx"]
    p_pool = ec["_p_pool"]
    term_px = ec["terminal_mark_px"]

    p_out = tensors.close_1m[day_idx, code_idx, m_out_arr].astype(np.float64)
    v_out_ref = tensors.vol_1m[day_idx, code_idx, m_out_arr].astype(np.float64)
    l_out_ref = tensors.low_1m[day_idx, code_idx, m_out_arr].astype(np.float64)
    h_out_ref = tensors.high_1m[day_idx, code_idx, m_out_arr].astype(np.float64)
    hs_out = spread_table.lookup_minute_vec(is_cx, p_pool, m_out_arr)
    exit_bid1, exit_ask1, exit_bid_ok, exit_ask_ok = build_causal_quote_pair(
        p_out, v_out_ref, l_out_ref, h_out_ref, lim_dn, lim_up, hs_out, halted
    )

    m_out_exec = m_out_arr + 1
    v_out_1m = np.maximum(np.nan_to_num(tensors.vol_1m[day_idx, code_idx, m_out_exec].astype(np.float64), nan=0.0), 0.0)
    a_out_1m = np.maximum(np.nan_to_num(tensors.amt_1m[day_idx, code_idx, m_out_exec].astype(np.float64), nan=0.0), 0.0)
    l_out_1m = tensors.low_1m[day_idx, code_idx, m_out_exec].astype(np.float64)
    h_out_1m = tensors.high_1m[day_idx, code_idx, m_out_exec].astype(np.float64)
    vwap_out_1m = np.divide(a_out_1m, v_out_1m, out=np.zeros(n, dtype=np.float64), where=v_out_1m > 0.0)
    lock_out_buy_pos = (v_out_1m <= 0.0) | (np.isfinite(lim_dn) & (h_out_1m <= lim_dn + LIMIT_EPS))
    lock_out_sell_pos = (v_out_1m <= 0.0) | (np.isfinite(lim_up) & (l_out_1m >= lim_up - LIMIT_EPS))

    n_days = len(tensors.days)
    f5_buy_px = term_px.copy()
    f5_buy_day_code = np.full(n, -1, dtype=np.int16)
    f5_buy_clk = np.full(n, CLOCK_NS[IDX_1457], dtype=np.int64)

    f5_sell_px = term_px.copy()
    f5_sell_day_code = np.full(n, -1, dtype=np.int16)
    f5_sell_clk = np.full(n, CLOCK_NS[IDX_1457], dtype=np.int64)

    same_s_tbl = tensors.same_day_f5_sell_min
    same_b_tbl = tensors.same_day_f5_buy_min

    def _resolve_f5_side(
        need_idx: np.ndarray,
        same_tbl: np.ndarray | None,
        next_day_tbl: np.ndarray,
        next_clk_tbl: np.ndarray,
        next_px_tbl: np.ndarray,
        out_px: np.ndarray,
        out_dc: np.ndarray,
        out_clk: np.ndarray,
        is_buy_pos: bool,
    ) -> None:
        if not len(need_idx):
            return
        d_n = day_idx[need_idx]
        c_n = code_idx[need_idx]
        m_start = m_out_exec[need_idx] + 1
        in_rng = m_start <= IDX_1457

        if same_tbl is not None:
            m_cl = np.minimum(m_start, IDX_1457)
            hit_m = np.where(in_rng, same_tbl[d_n, c_n, m_cl], SAME_DAY_F5_NONE)
            found_same = hit_m <= IDX_1457
            if np.any(found_same):
                idx_s = need_idx[found_same]
                ds = d_n[found_same]
                cs = c_n[found_same]
                ms = hit_m[found_same].astype(np.intp)
                out_px[idx_s] = tensors.amt_1m[ds, cs, ms].astype(np.float64) / tensors.vol_1m[ds, cs, ms].astype(np.float64)
                out_dc[idx_s] = ds.astype(np.int16)
                out_clk[idx_s] = CLOCK_NS[ms]

            need_cross = ~found_same
            if np.any(need_cross):
                idx_c = need_idx[need_cross]
                dc = d_n[need_cross]
                cc = c_n[need_cross]
                nd = next_day_tbl[dc, cc]
                v_nd = next_px_tbl[dc, cc]
                ok_nd = (nd < n_days) & np.isfinite(v_nd)
                if np.any(ok_nd):
                    idx_ok = idx_c[ok_nd]
                    out_px[idx_ok] = v_nd[ok_nd] / adj_cur[idx_ok]
                    out_dc[idx_ok] = nd[ok_nd].astype(np.int16)
                    out_clk[idx_ok] = next_clk_tbl[dc[ok_nd], cc[ok_nd]]
        else:
            # 兼容外部未预建 same_day_f5 表的合成测试张量
            for idx in need_idx:
                d_i = int(day_idx[idx])
                c_i = int(code_idx[idx])
                ms0 = int(m_out_exec[idx]) + 1
                found_same = False
                if ms0 <= IDX_1457:
                    v_rem = tensors.vol_1m[d_i, c_i, ms0:IDX_1457 + 1]
                    if is_buy_pos:
                        ok_rem = (v_rem > 0.0) & (tensors.high_1m[d_i, c_i, ms0:IDX_1457 + 1] > lim_dn[idx] + LIMIT_EPS)
                    else:
                        ok_rem = (v_rem > 0.0) & (tensors.low_1m[d_i, c_i, ms0:IDX_1457 + 1] < lim_up[idx] - LIMIT_EPS)
                    if ok_rem.any():
                        m_hit = ms0 + int(np.argmax(ok_rem))
                        out_px[idx] = float(tensors.amt_1m[d_i, c_i, m_hit]) / float(tensors.vol_1m[d_i, c_i, m_hit])
                        out_dc[idx] = d_i
                        out_clk[idx] = int(CLOCK_NS[m_hit])
                        found_same = True
                if not found_same:
                    nd = int(next_day_tbl[d_i, c_i])
                    if nd < n_days and np.isfinite(next_px_tbl[d_i, c_i]):
                        out_px[idx] = float(next_px_tbl[d_i, c_i]) / float(adj_cur[idx])
                        out_dc[idx] = nd
                        out_clk[idx] = int(next_clk_tbl[d_i, c_i])

    _resolve_f5_side(
        np.flatnonzero((~exit_bid_ok) | lock_out_buy_pos),
        same_s_tbl,
        tensors.next_f5_sell_day,
        tensors.next_f5_sell_clk_ns,
        tensors.next_f5_sell_vwap_adj,
        f5_buy_px,
        f5_buy_day_code,
        f5_buy_clk,
        is_buy_pos=True,
    )
    _resolve_f5_side(
        np.flatnonzero((~exit_ask_ok) | lock_out_sell_pos),
        same_b_tbl,
        tensors.next_f5_buy_day,
        tensors.next_f5_buy_clk_ns,
        tensors.next_f5_buy_vwap_adj,
        f5_sell_px,
        f5_sell_day_code,
        f5_sell_clk,
        is_buy_pos=False,
    )

    out: dict[str, np.ndarray] = {
        "halted": ec["halted"],
        "pre_bid1": ec["pre_bid1"],
        "pre_ask1": ec["pre_ask1"],
        "pre_two_sided_ok": ec["pre_two_sided_ok"],
        "prior_half_spread_bp": ec["prior_half_spread_bp"],
        "entry_1m_vwap": ec["entry_1m_vwap"],
        "entry_1m_volume": ec["entry_1m_volume"],
        "entry_1m_locked_buy": ec["entry_1m_locked_buy"],
        "entry_1m_locked_sell": ec["entry_1m_locked_sell"],
        "exit_bid1": exit_bid1,
        "exit_ask1": exit_ask1,
        "exit_bid_ok": exit_bid_ok,
        "exit_ask_ok": exit_ask_ok,
        "exit_1m_vwap": vwap_out_1m,
        "exit_1m_volume": v_out_1m,
        "exit_1m_locked_buy_pos": lock_out_buy_pos,
        "exit_1m_locked_sell_pos": lock_out_sell_pos,
        "f5_buy_px": f5_buy_px,
        "f5_buy_day_code": f5_buy_day_code,
        "f5_buy_clk": f5_buy_clk,
        "f5_sell_px": f5_sell_px,
        "f5_sell_day_code": f5_sell_day_code,
        "f5_sell_clk": f5_sell_clk,
        "terminal_mark_px": term_px,
    }
    if include_date_strings:
        days_arr = np.asarray(tensors.days, dtype=object)
        out["f5_buy_date"] = np.where(f5_buy_day_code >= 0, days_arr[np.maximum(f5_buy_day_code, 0)], "open")
        out["f5_sell_date"] = np.where(f5_sell_day_code >= 0, days_arr[np.maximum(f5_sell_day_code, 0)], "open")
    return out


def compute_prior_20d_3m_turnover_median_for_events(
    amt_1m: np.ndarray,
    lag_amount: np.ndarray,
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    m_in_arr: np.ndarray,
) -> np.ndarray:
    """对唯一 `(d, c, m)` 批量构造 `(K, 20)` 事前 3 分钟成交额矩阵并用 `np.nanmedian(..., axis=1)` 计算中位数（零当期前视）。"""
    n = len(day_idx)
    if n == 0:
        return np.zeros(0, dtype=np.float64)

    d_i64 = np.asarray(day_idx, dtype=np.int64)
    c_i64 = np.asarray(code_idx, dtype=np.int64)
    m_i64 = np.asarray(m_in_arr, dtype=np.int64)
    keys = (d_i64 << 24) | (c_i64 << 8) | m_i64
    uniq_keys, inv = np.unique(keys, return_inverse=True)

    k_tot = len(uniq_keys)
    ud = (uniq_keys >> 24).astype(np.intp)
    uc = ((uniq_keys >> 8) & 0xFFFF).astype(np.intp)
    um = (uniq_keys & 0xFF).astype(np.intp)

    med_uniq = np.zeros(k_tot, dtype=np.float64)
    d0_mask = ud == 0
    if np.any(d0_mask):
        med_uniq[d0_mask] = np.maximum(0.0, lag_amount[0, uc[d0_mask]]) * (3.0 / 240.0)

    pos_idx = np.flatnonzero(~d0_mask)
    if len(pos_idx):
        offs = np.arange(1, 21, dtype=np.intp)[None, :]
        chunk = 100_000
        for start in range(0, len(pos_idx), chunk):
            sub_p = pos_idx[start:start + chunk]
            d_sub = ud[sub_p]
            c_sub = uc[sub_p]
            ms_sub = np.minimum(um[sub_p] + 1, 237)
            d_grid = d_sub[:, None] - offs
            valid_d = d_grid >= 0
            d_clip = np.maximum(d_grid, 0)
            c_col = c_sub[:, None]
            ms_col = ms_sub[:, None]
            s0 = np.maximum(np.nan_to_num(amt_1m[d_clip, c_col, ms_col].astype(np.float64), nan=0.0), 0.0)
            s1 = np.maximum(np.nan_to_num(amt_1m[d_clip, c_col, ms_col + 1].astype(np.float64), nan=0.0), 0.0)
            s2 = np.maximum(np.nan_to_num(amt_1m[d_clip, c_col, ms_col + 2].astype(np.float64), nan=0.0), 0.0)
            h3 = s0 + s1 + s2
            h3_pos = np.where(valid_d & (h3 > 0.0), h3, np.nan)
            has_any = np.any(np.isfinite(h3_pos), axis=1)
            out_chunk = np.zeros(len(sub_p), dtype=np.float64)
            if np.any(has_any):
                out_chunk[has_any] = np.nanmedian(h3_pos[has_any], axis=1)
            med_uniq[sub_p] = out_chunk

    return med_uniq[inv]


def build_day_causal_market_bundle(
    tensors: LoadedXsheMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    day_i: int,
    *,
    morning_prior_by_code: np.ndarray | None = None,
) -> tuple[dict[str, np.ndarray], np.ndarray]:
    """向量化组装单日全市场多源因果长表字典（精确整数纳秒 `available_at_ns`），供 `assert_causal_invariance` 实测检验。

    关键时戳契约：
    - 股票 `rq1m` 分钟线 (`row_kind == 1`): `available_at_ns = CLOCK_NS[m]` (`E_clock_proxy`)；
    - L2 逐笔计数 (`row_kind == 2`): `available_at_ns = CUTOFF_NS[k]`；
    - 期指 1m (`row_kind == 3`): `available_at_ns = CLOCK_NS[m] + FUTURES_1M_DELIVERY_LAG_NS (+5s)`；
    - 09:35 SZSE344 原始特征/早盘先验 (`row_kind == 4/5`): `available_at_ns = CLOCK_NS[IDX_0935]` (`09:35:00`)。
    """
    d_str = tensors.days[day_i]
    code_sub, sz_raw = tensors.szse344_by_day[d_str]
    n_sub = len(code_sub)
    is_cx = tensors.is_chinext[code_sub]
    p_pool = tensors.pool_idx[day_i, code_sub]
    local_s = np.arange(n_sub, dtype=np.int32)
    z_vec = np.zeros(n_sub, dtype=np.float64)
    t_pre_open = 9 * 3600 * SECOND

    avail_parts: list[np.ndarray] = []
    kind_parts: list[np.ndarray] = []
    s_parts: list[np.ndarray] = []
    m_parts: list[np.ndarray] = []
    v0_parts: list[np.ndarray] = []
    v1_parts: list[np.ndarray] = []
    v2_parts: list[np.ndarray] = []
    v3_parts: list[np.ndarray] = []
    v4_parts: list[np.ndarray] = []

    def _add_block(av: np.ndarray, kd: int, si: np.ndarray, mi: np.ndarray, a0, a1, a2, a3, a4) -> None:
        k_len = len(si)
        avail_parts.append(np.asarray(av, dtype=np.int64))
        kind_parts.append(np.full(k_len, kd, dtype=np.int32))
        s_parts.append(np.asarray(si, dtype=np.int32))
        m_parts.append(np.asarray(mi, dtype=np.int32))
        v0_parts.append(np.asarray(a0, dtype=np.float64))
        v1_parts.append(np.asarray(a1, dtype=np.float64))
        v2_parts.append(np.asarray(a2, dtype=np.float64))
        v3_parts.append(np.asarray(a3, dtype=np.float64))
        v4_parts.append(np.asarray(a4, dtype=np.float64))

    hs_0935 = spread_table.lookup_minute_vec(is_cx, p_pool, IDX_0935)
    _add_block(
        np.full(n_sub, int(CLOCK_NS[0] - MINUTE), dtype=np.int64),
        0,
        local_s,
        np.zeros(n_sub, dtype=np.int32),
        tensors.l1_open[day_i, code_sub],
        tensors.l1_prev_close[day_i, code_sub],
        tensors.l1_limit_up[day_i, code_sub],
        tensors.l1_limit_down[day_i, code_sub],
        hs_0935 if morning_prior_by_code is None else is_cx.astype(np.float64),
    )

    if day_i == 0:
        p20_open5m = np.maximum(0.0, tensors.lag_amount[0, code_sub]) * (5.0 / 240.0)
    else:
        lo_d = max(0, day_i - 20)
        p20_open5m = np.mean(
            np.sum(np.maximum(np.nan_to_num(tensors.amt_1m[lo_d:day_i][:, code_sub, :5], nan=0.0), 0.0), axis=2),
            axis=0,
        )
    _add_block(
        np.full(n_sub, t_pre_open, dtype=np.int64),
        0,
        local_s,
        np.ones(n_sub, dtype=np.int32),
        tensors.lag_amount[day_i, code_sub],
        tensors.lag_mcap[day_i, code_sub],
        p20_open5m,
        tensors.ind_code_idx[day_i, code_sub].astype(np.float64),
        p_pool.astype(np.float64),
    )
    _add_block(
        np.full(n_sub, t_pre_open, dtype=np.int64),
        0,
        local_s,
        np.full(n_sub, 2, dtype=np.int32),
        tensors.prev_1d_ret_bp[day_i, code_sub],
        tensors.prev_5d_ret_bp[day_i, code_sub],
        tensors.prev_5d_vol_bp[day_i, code_sub],
        tensors.prev_intraday_bp[day_i, code_sub],
        z_vec,
    )

    # 向量化组装全天 240 分钟网格块 (n_sub * 240)
    s_grid_240 = np.tile(local_s, 240)
    m_grid_240 = np.repeat(np.arange(240, dtype=np.int32), n_sub)
    if morning_prior_by_code is not None:
        mu_m = tensors.mu20_amt_1m[day_i, code_sub].T.reshape(-1)
        sd_m = tensors.sd20_amt_1m[day_i, code_sub].T.reshape(-1)
        sp_m = spread_table.minute_spread_bp[is_cx.astype(np.intp), p_pool.astype(np.intp), :].T.reshape(-1)
        z_240 = np.zeros(n_sub * 240, dtype=np.float64)
        _add_block(
            np.full(n_sub * 240, t_pre_open, dtype=np.int64),
            0,
            s_grid_240,
            m_grid_240 + 10,
            mu_m,
            sd_m,
            sp_m,
            z_240,
            z_240,
        )

    # 全天 240 根股票 rq1m 分钟线 (E_clock_proxy: available_at_ns == CLOCK_NS[m])
    _add_block(
        np.repeat(CLOCK_NS, n_sub),
        1,
        s_grid_240,
        m_grid_240,
        tensors.close_1m[day_i, code_sub].T.reshape(-1),
        tensors.low_1m[day_i, code_sub].T.reshape(-1),
        tensors.high_1m[day_i, code_sub].T.reshape(-1),
        tensors.vol_1m[day_i, code_sub].T.reshape(-1),
        tensors.amt_1m[day_i, code_sub].T.reshape(-1),
    )

    # 全天 88 个 szse-full683 L2 计数截点 (available_at_ns == CUTOFF_NS[k])
    l2_d = tensors.l2_inc[day_i, code_sub]  # (n_sub, 88, 4)
    _add_block(
        np.repeat(CUTOFF_NS, n_sub),
        2,
        np.tile(local_s, 88),
        np.repeat(np.arange(88, dtype=np.int32), n_sub),
        l2_d[:, :, 0].T.reshape(-1),
        l2_d[:, :, 1].T.reshape(-1),
        l2_d[:, :, 2].T.reshape(-1),
        l2_d[:, :, 3].T.reshape(-1),
        np.zeros(n_sub * 88, dtype=np.float64),
    )

    # R1-3 全天 240 根 IF/IC/IM 期指 1m 分钟线，统一施加 +5s 送达缓冲 (CLOCK_NS[m] + 5s)
    f1_d = tensors.fut_ret_1m_bp[day_i].T.copy()  # (240, 3)
    f5_d = tensors.fut_ret_5m_bp[day_i].T.copy()  # (240, 3)
    f_v0 = f1_d.copy()
    f_v1 = f5_d.copy()
    # 09:34 bar (IDX_0935 - 1, avail=09:34:05 <= 09:35:00) 携带 Arm 1A 09:35 决策所用的期指开盘/前结涨幅
    f_v0[IDX_0935 - 1] = tensors.fut_open_ret_0935_bp[day_i]
    f_v1[IDX_0935 - 1] = tensors.fut_settle_ret_0935_bp[day_i]
    _add_block(
        np.repeat(CLOCK_NS + FUTURES_1M_DELIVERY_LAG_NS, 3),
        3,
        np.tile(np.arange(3, dtype=np.int32), 240),
        np.repeat(np.arange(240, dtype=np.int32), 3),
        f_v0.reshape(-1),
        f_v1.reshape(-1),
        f1_d.reshape(-1),
        f5_d.reshape(-1),
        np.zeros(720, dtype=np.float64),
    )

    if morning_prior_by_code is None:
        t_0935 = int(CLOCK_NS[IDX_0935])
        raw64 = np.nan_to_num(sz_raw.astype(np.float64), nan=0.0)  # (n_sub, 344)
        raw_blk = raw64.reshape(n_sub, 86, 4)
        _add_block(
            np.full(n_sub * 86, t_0935, dtype=np.int64),
            4,
            np.tile(local_s, 86),
            np.repeat(np.arange(0, 344, 4, dtype=np.int32), n_sub),
            raw_blk[:, :, 0].T.reshape(-1),
            raw_blk[:, :, 1].T.reshape(-1),
            raw_blk[:, :, 2].T.reshape(-1),
            raw_blk[:, :, 3].T.reshape(-1),
            np.zeros(n_sub * 86, dtype=np.float64),
        )
    else:
        _add_block(
            np.full(n_sub, int(CLOCK_NS[IDX_0935]), dtype=np.int64),
            5,
            local_s,
            np.zeros(n_sub, dtype=np.int32),
            morning_prior_by_code[code_sub],
            z_vec,
            z_vec,
            z_vec,
            z_vec,
        )

    bundle = {
        "available_at_ns": np.concatenate(avail_parts),
        "row_kind": np.concatenate(kind_parts),
        "stock_idx": np.concatenate(s_parts),
        "sub_idx": np.concatenate(m_parts),
        "v0": np.concatenate(v0_parts),
        "v1": np.concatenate(v1_parts),
        "v2": np.concatenate(v2_parts),
        "v3": np.concatenate(v3_parts),
        "v4": np.concatenate(v4_parts),
    }
    return bundle, code_sub


def run_three_day_causal_invariance_suite(
    tensors: LoadedXsheMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    pilot_days: Sequence[str] = PILOT,
) -> dict[str, Any]:
    """在 3 个代表日 (`2024-06-03`, `2024-08-15`, `2024-10-08`) 跨时段 (`09:31/09:35/10:35/13:50`)
    上并行对 Arm 1A 与 Arm 1B 执行完整因果不变性及 1-tick 投毒负控自检。
    """
    day_to_i = {d: i for i, d in enumerate(tensors.days)}
    rng = np.random.default_rng(20261222)
    w_1a = rng.standard_normal(344 + len(ARM1A_AUX_FEATURES)) / math.sqrt(344 + len(ARM1A_AUX_FEATURES))
    w_1a[344 + 16:344 + 20] = 0.5
    w_1b = rng.standard_normal(len(ARM1B_FEATURES)) / math.sqrt(len(ARM1B_FEATURES))
    w_1b[11:15] = 0.5
    w_1b[20] = 0.75
    synth_prior = np.linspace(-25.0, 25.0, len(tensors.codes), dtype=np.float64)

    def _check_one_day(d: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        if d not in day_to_i:
            raise ValueError(f"代表日 {d} 不在已加载日历中")
        d_i = day_to_i[d]

        bundle_1a, _ = build_day_causal_market_bundle(tensors, spread_table, d_i, morning_prior_by_code=None)

        def _pred_1a(data: Mapping[str, np.ndarray], cut_ns: int) -> np.ndarray:
            feat = extract_arm1a_day_features_from_causal_bundle(data, cut_ns)
            return feat @ w_1a

        rec_1a = assert_causal_invariance(
            _pred_1a,
            bundle_1a,
            int(CLOCK_NS[IDX_0935]),
            time_col="available_at_ns",
            value_cols=("v0", "v1", "v2", "v3", "v4"),
        )

        bundle_1b, _ = build_day_causal_market_bundle(
            tensors,
            spread_table,
            d_i,
            morning_prior_by_code=synth_prior,
        )

        def _pred_1b(data: Mapping[str, np.ndarray], cut_ns: int) -> np.ndarray:
            feat = extract_arm1b_slot_features_from_causal_bundle(data, cut_ns)
            return feat @ w_1b

        day_1b_checks: dict[str, Any] = {}
        for cut_lbl in ("09:31", "09:35", "10:35", "13:50"):
            cut_ns = int(CLOCK_NS[LABEL_TO_MIN_IDX[cut_lbl]])
            day_1b_checks[cut_lbl] = assert_causal_invariance(
                _pred_1b,
                bundle_1b,
                cut_ns,
                time_col="available_at_ns",
                value_cols=("v0", "v1", "v2", "v3", "v4"),
            )
        return d, rec_1a, day_1b_checks

    arm1a_receipts: dict[str, Any] = {}
    arm1b_receipts: dict[str, Any] = {}
    if len(pilot_days) > 1:
        with ThreadPoolExecutor(max_workers=min(3, len(pilot_days))) as pool:
            day_results = list(pool.map(_check_one_day, pilot_days))
    else:
        day_results = [_check_one_day(d) for d in pilot_days]

    for d, rec_1a, day_1b_checks in day_results:
        arm1a_receipts[d] = rec_1a
        arm1b_receipts[d] = day_1b_checks

    proof = {
        "schema": "t0fp.wave1_xshe.causal_invariance_proof.v1",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "max_date": max(pilot_days),
        "representative_days": list(pilot_days),
        "clock_and_delivery_contract": clock_and_delivery_contract_doc(),
        "arm1a_0935_checks": arm1a_receipts,
        "arm1b_multiclock_checks": arm1b_receipts,
        "all_passed": True,
    }
    assert_zero_security_codes(proof)
    return proof


def _select_pilot_gate_days(full_days: Sequence[str]) -> tuple[str, ...]:
    """选取覆盖 3 个前置预热月 (2024-04..2024-06) + 3 个分层代表日 PILOT 的 16 个真实交易日做速度门与因果门禁。"""
    picked: set[str] = set(PILOT) | {"2024-07-01", "2024-07-15"}
    for ym in ("2024-04", "2024-05", "2024-06"):
        m_days = [d for d in full_days if d.startswith(ym)]
        step = max(1, len(m_days) // 4)
        picked.update(m_days[::step][:4])
    return tuple(d for d in full_days if d in picked)


def load_xshe_signed_market_tensors(
    request: Mapping[str, Any],
    scratch_dir: Path,
    *,
    catalog: DevSealedCatalog,
    pilot_only: bool = False,
) -> tuple[LoadedXsheMarketTensors, dict[str, float]]:
    """全程零 SQL (`database_queries == 0`) 经 `DevSealedCatalog` 并发读取深市开发期多源签名输入。"""
    from prepare_szse344_model_inputs import L1_MANIFEST_SHA, L1_ROOT, source

    t_start = time.perf_counter()
    recipe = Recipe("XSHE")
    factors = _open_native_collection("XSHE", scratch_dir / "raw")
    full_days = calendar(factors.dates)
    days = _select_pilot_gate_days(full_days) if pilot_only else full_days
    for d in days:
        dev(d)
    oof_days = tuple(d for d in days if d >= OOF)

    with ThreadPoolExecutor(max_workers=12) as pool:
        raw_dfs = list(pool.map(factors.read_day, days))

    all_codes = tuple(sorted({str(c).zfill(6) for df in raw_dfs for c in df.code.tolist()}))
    if any(not c.startswith(("00", "30")) for c in all_codes):
        raise ValueError("深市 XSHE 股票池检测到非 00/300 代码")
    n_days, n_codes = len(days), len(all_codes)
    code_to_j = {c: j for j, c in enumerate(all_codes)}
    codes_sorted_arr = np.asarray(all_codes)
    is_chinext = np.array([c.startswith("30") for c in all_codes], dtype=bool)

    szse344_by_day: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for d, df in zip(days, raw_dfs):
        c_idx = np.array([code_to_j[str(c).zfill(6)] for c in df.code.tolist()], dtype=np.int32)
        x_f32 = df[recipe.raw].to_numpy(dtype=np.float32)
        szse344_by_day[d] = (c_idx, x_f32)
    del raw_dfs

    # 1..3) B6: L1 月表、PIT 申万行业、PIT 指数池与 IF/IC/IM 期指 4 路并发读取
    src_cfg = request["multi_sources"]

    def _load_l1_bundle() -> tuple[
        np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray,
        np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray,
    ]:
        l1_man = json.loads(read_bytes({"path": str(L1_ROOT / "manifest.json"), "sha256": L1_MANIFEST_SHA}))
        l1_cols = [
            "date", "code", "market", "prev_close", "open", "close", "high", "low",
            "limit_up", "limit_down", "volume", "total_turnover", "circulation_a",
        ]
        l1_recs = [rec for rec in l1_man["files"] if "2023-11" <= rec["month"] <= END[:7]]

        def _read_l1_month(rec: dict[str, Any]) -> pd.DataFrame:
            df = catalog.read_parquet(rec, columns=l1_cols).to_pandas()
            df["date_s"] = df["date"].astype(str).str[:10]
            df["code"] = df["code"].astype(str).str.zfill(6)
            return df.loc[df["market"].eq("szse") & (df["date_s"] <= END) & df["code"].isin(code_to_j)]

        with ThreadPoolExecutor(max_workers=8) as pool:
            l1_frames = list(pool.map(_read_l1_month, l1_recs))
        l1_all = pd.concat(l1_frames, ignore_index=True)
        del l1_frames

        hist_days = sorted(l1_all["date_s"].unique())
        hist_days_arr = np.asarray(hist_days)
        h_len = len(hist_days)
        h_map = {d: i for i, d in enumerate(hist_days)}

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

        ret1_h = np.where(
            np.isfinite(h_mat["close"]) & (h_mat["close"] > 0) & np.isfinite(h_mat["prev_close"]) & (h_mat["prev_close"] > 0),
            1e4 * (h_mat["close"] / np.maximum(h_mat["prev_close"], 1e-6) - 1.0),
            0.0,
        )
        intra_h = np.where(
            np.isfinite(h_mat["close"]) & (h_mat["close"] > 0) & np.isfinite(h_mat["open"]) & (h_mat["open"] > 0),
            1e4 * (h_mat["close"] / np.maximum(h_mat["open"], 1e-6) - 1.0),
            0.0,
        )
        to_h = np.where(np.isfinite(h_mat["total_turnover"]) & (h_mat["total_turnover"] >= 0), h_mat["total_turnover"], 0.0)
        mcap_h = np.where(
            np.isfinite(h_mat["circulation_a"]) & (h_mat["circulation_a"] > 0) & np.isfinite(h_mat["close"]) & (h_mat["close"] > 0),
            h_mat["circulation_a"] * h_mat["close"],
            to_h * 20.0,
        )

        dev_hi = [h_map[d] for d in days]
        base_sc = np.where(np.isfinite(adj_h[dev_hi[0]]) & (adj_h[dev_hi[0]] > 0), adj_h[dev_hi[0]], 1.0)
        adj_v = adj_h[dev_hi] / base_sc[None, :]
        econ_c_v = econ_c_h[dev_hi] / base_sc[None, :]
        l1_open_v = h_mat["open"][dev_hi]
        l1_prev_c_v = h_mat["prev_close"][dev_hi]
        l1_lu_v = h_mat["limit_up"][dev_hi]
        l1_ld_v = h_mat["limit_down"][dev_hi]
        l1_vol_v = np.where(np.isfinite(h_mat["volume"][dev_hi]), h_mat["volume"][dev_hi], 0.0)
        lag_amt_v = np.vstack([to_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
        lag_mcap_v = np.vstack([mcap_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
        prev_1d_v = np.vstack([ret1_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
        prev_intra_v = np.vstack([intra_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
        prev_5d_v = np.empty((n_days, n_codes), dtype=np.float64)
        prev_5d_vol_v = np.empty((n_days, n_codes), dtype=np.float64)
        for t_i, hi in enumerate(dev_hi):
            w5 = ret1_h[max(0, hi - 5):hi]
            prev_5d_v[t_i] = w5.sum(axis=0) if len(w5) else 0.0
            prev_5d_vol_v[t_i] = w5.std(axis=0) if len(w5) > 1 else 0.0
        return (
            adj_v, econ_c_v, l1_open_v, l1_prev_c_v, l1_lu_v, l1_ld_v, l1_vol_v,
            lag_amt_v, lag_mcap_v, prev_1d_v, prev_intra_v, prev_5d_v, prev_5d_vol_v,
        )

    with ThreadPoolExecutor(max_workers=4) as meta_pool:
        f_l1 = meta_pool.submit(_load_l1_bundle)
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
        (
            adj, econ_close, l1_open, l1_prev_close, l1_limit_up, l1_limit_down, l1_volume,
            lag_amount, lag_mcap, prev_1d, prev_intra, prev_5d, prev_5d_vol,
        ) = f_l1.result()
        ind_by_day = f_ind.result()
        pool_by_day = f_pool.result()
        fut_ret_1m, fut_ret_5m, fut_open_935, fut_settle_935 = f_fut.result()

    ind_vocab_list = sorted({ind_by_day[d].get(c, "UNKNOWN") for d in days for c in all_codes})
    ind_to_id = {name: idx for idx, name in enumerate(ind_vocab_list)}
    ind_code_idx = np.empty((n_days, n_codes), dtype=np.int32)
    pool_idx = np.empty((n_days, n_codes), dtype=np.int32)
    for t_i, d in enumerate(days):
        imap = ind_by_day[d]
        pmap = pool_by_day[d]
        ind_code_idx[t_i] = [ind_to_id[imap.get(c, "UNKNOWN")] for c in all_codes]
        pool_idx[t_i] = [POOL_TO_IDX.get(pmap.get(c, "other"), POOL_TO_IDX["other"]) for c in all_codes]

    # 4) B6: rq1m 股票 240 分钟线 + szse-full683 88 截点逐笔计数（16 线程并发）
    t_meta_done = time.perf_counter()
    providers = {name: source(name) for name in ("full", "prior")}
    l2_accepted = json.loads(
        read_bytes({"path": str(ROOT / "szse-full683-20261124/complete.json"), "sha256": request["l2_sha256"]})
    )["accepted"]
    rq_ids = [f"{c}.XSHE" for c in all_codes]

    close_1m = np.full((n_days, n_codes, 240), np.nan, dtype=np.float32)
    low_1m = np.full((n_days, n_codes, 240), np.nan, dtype=np.float32)
    high_1m = np.full((n_days, n_codes, 240), np.nan, dtype=np.float32)
    vol_1m = np.zeros((n_days, n_codes, 240), dtype=np.float32)
    amt_1m = np.zeros((n_days, n_codes, 240), dtype=np.float32)
    l2_inc = np.zeros((n_days, n_codes, 88, 4), dtype=np.int32)

    def _load_intraday_day(t_and_d: tuple[int, str]) -> None:
        import zstandard as zstd

        t_i, d = t_and_d
        dev(d)
        c_arr, l_arr, h_arr, v_arr, a_arr = bars_for(d, rq_ids, providers)
        close_1m[t_i] = c_arr.astype(np.float32)
        low_1m[t_i] = l_arr.astype(np.float32)
        high_1m[t_i] = h_arr.astype(np.float32)
        vol_1m[t_i] = np.nan_to_num(v_arr, nan=0.0).astype(np.float32)
        amt_1m[t_i] = np.nan_to_num(a_arr, nan=0.0).astype(np.float32)

        rec_l2 = l2_accepted[d]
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
        dst_j = [code_to_j[c] for c in l2_keys if c in code_to_j]
        src_j = [i for i, c in enumerate(l2_keys) if c in code_to_j]
        if dst_j:
            l2_inc[t_i, dst_j] = l2_diff[src_j].astype(np.int32)

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(_load_intraday_day, enumerate(days)))
    t_intraday_done = time.perf_counter()

    with ThreadPoolExecutor(max_workers=2) as prep_pool:
        f_stats = prep_pool.submit(compute_sliding_prior20d_1m_stats, amt_1m)
        f_f5 = prep_pool.submit(
            precompute_f5_cross_day_tables,
            low_1m, high_1m, vol_1m, amt_1m, l1_limit_down, l1_limit_up, adj, econ_close,
        )
        mu20, sd20 = f_stats.result()
        (
            next_s_day,
            next_s_clk,
            next_s_px,
            next_b_day,
            next_b_clk,
            next_b_px,
            term_mark,
            same_s_min,
            same_b_min,
        ) = f_f5.result()
    io_timings = {
        "fixed_meta_and_factors_seconds": t_meta_done - t_start,
        "intraday_bars_and_l2_seconds": t_intraday_done - t_meta_done,
        "post_tensor_prep_seconds": time.perf_counter() - t_intraday_done,
    }

    return (
        LoadedXsheMarketTensors(
            days=days,
            oof_days=oof_days,
            codes=all_codes,
            is_chinext=is_chinext,
            close_1m=close_1m,
            low_1m=low_1m,
            high_1m=high_1m,
            vol_1m=vol_1m,
            amt_1m=amt_1m,
            l2_inc=l2_inc,
            szse344_by_day=szse344_by_day,
            l1_open=l1_open,
            l1_prev_close=l1_prev_close,
            l1_limit_up=l1_limit_up,
            l1_limit_down=l1_limit_down,
            l1_volume=l1_volume,
            adj=adj,
            econ_close=econ_close,
            lag_amount=lag_amount,
            lag_mcap=lag_mcap,
            prev_1d_ret_bp=prev_1d,
            prev_5d_ret_bp=prev_5d,
            prev_5d_vol_bp=prev_5d_vol,
            prev_intraday_bp=prev_intra,
            ind_code_idx=ind_code_idx,
            ind_vocab=tuple(ind_vocab_list),
            pool_idx=pool_idx,
            fut_ret_1m_bp=fut_ret_1m,
            fut_ret_5m_bp=fut_ret_5m,
            fut_open_ret_0935_bp=fut_open_935,
            fut_settle_ret_0935_bp=fut_settle_935,
            mu20_amt_1m=mu20,
            sd20_amt_1m=sd20,
            next_f5_sell_day=next_s_day,
            next_f5_sell_clk_ns=next_s_clk,
            next_f5_sell_vwap_adj=next_s_px,
            next_f5_buy_day=next_b_day,
            next_f5_buy_clk_ns=next_b_clk,
            next_f5_buy_vwap_adj=next_b_px,
            terminal_mark_adj=term_mark,
            same_day_f5_sell_min=same_s_min,
            same_day_f5_buy_min=same_b_min,
        ),
        io_timings,
    )


def _load_futures_intraday_1m(
    days: tuple[str, ...],
    fut_root: Path,
    fut_manifest_sha: str,
    *,
    catalog: DevSealedCatalog,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """B6 + R1-3：经 `DevSealedCatalog` 按唯一 `price_path` 全局去重单次并发读取 IF/IC/IM 全天 240 分钟收益率。

    - `ret_1m[t_i, s_i, m]` 与 `ret_5m[t_i, s_i, m]` 存储 bar `m` 自身收益（真实可用时戳为 `CLOCK_NS[m] + 5s`）；
    - `open_ret_935[t_i, s_i]` 与 `settle_ret_935[t_i, s_i]` 严格取 bar `09:34` (`IDX_0935 - 1`，`09:34:05 <= 09:35:00`)，
      严禁在 `09:35:00` 零延迟读取 `09:35` 标签期指 bar。
    """
    d_df = catalog.read_sealed_slice(
        "futures_daily",
        columns=["rq_code", "date", "close", "settlement", "open_interest"],
    ).to_pandas()
    d_df["date_s"] = d_df["date"].astype(str).str[:10]
    d_df["symbol"] = d_df["rq_code"].astype(str).str.extract(r"^([A-Z]+)")[0]
    d_df = d_df.loc[d_df["symbol"].isin(["IF", "IC", "IM"])].sort_values(["rq_code", "date_s"])
    d_df["prev_settle"] = d_df.groupby("rq_code")["settlement"].shift(1)
    d_df["prev_oi"] = d_df.groupby("rq_code")["open_interest"].shift(1).fillna(-1.0)

    prev_settle_map = {
        (r.date_s, r.rq_code): float(r.prev_settle)
        for r in d_df.itertuples(index=False)
        if np.isfinite(r.prev_settle) and r.prev_settle > 0
    }
    prev_oi_map = {
        (r.date_s, r.rq_code): float(r.prev_oi)
        for r in d_df.itertuples(index=False)
    }

    cov = catalog.read_sealed_slice(
        "futures_coverage",
        columns=["date", "symbol", "rank", "rq_code", "price_path"],
    ).to_pandas()
    cov["date_s"] = cov["date"].astype(str).str[:10]
    day_to_i = {d: i for i, d in enumerate(days)}
    cov = cov.loc[cov["date_s"].isin(day_to_i) & cov["symbol"].isin(["IF", "IC", "IM"])].copy()
    cov["prev_oi"] = [prev_oi_map.get((r.date_s, r.rq_code), -1.0) for r in cov.itertuples(index=False)]
    cov = cov.sort_values(["date_s", "symbol", "prev_oi", "rank"], ascending=[True, True, False, True])
    chosen = cov.groupby(["date_s", "symbol"], as_index=False).first()

    man_raw = read_bytes({"path": str(fut_root / "TRANSFER_MANIFEST.json"), "sha256": fut_manifest_sha})
    files = {f["path"]: f for f in json.loads(man_raw)["files"]}

    # B6: 按唯一 price_path 全局去重，每个 Parquet 文件仅从对象存储下载解码 1 次
    sym_to_i = {"IF": 0, "IC": 1, "IM": 2}
    by_path_specs: dict[str, list[tuple[int, str, int, str]]] = {}
    for r in chosen.itertuples(index=False):
        dev(r.date_s)
        by_path_specs.setdefault(r.price_path, []).append(
            (day_to_i[r.date_s], r.date_s, sym_to_i[r.symbol], r.rq_code)
        )

    n_days = len(days)
    ret_1m = np.zeros((n_days, 3, 240), dtype=np.float64)
    ret_5m = np.zeros((n_days, 3, 240), dtype=np.float64)
    open_ret_935 = np.zeros((n_days, 3), dtype=np.float64)
    settle_ret_935 = np.zeros((n_days, 3), dtype=np.float64)

    def _read_one_fut_path(path_and_items: tuple[str, list[tuple[int, str, int, str]]]) -> None:
        rel_p, items = path_and_items
        uniq_dates = {d for _, d, _, _ in items}
        part_d = next(iter(uniq_dates)) if len(uniq_dates) == 1 else None
        rec = dict(files[rel_p], path=str(fut_root / rel_p))
        m_df = catalog.read_parquet(
            rec,
            columns=["rq_code", "timestamp", "open", "close"],
            partition_date=part_d,
        ).to_pandas()
        if m_df.empty:
            return
        ts = pd.to_datetime(m_df["timestamp"])
        hm_min = ts.dt.hour.to_numpy(np.int32) * 60 + ts.dt.minute.to_numpy(np.int32)
        m_idx_all = _HM_MIN_TO_IDX[hm_min]
        keep_m = m_idx_all >= 0
        if not np.any(keep_m):
            return

        m_sub = m_df.loc[keep_m].copy()
        m_sub["_m_pos"] = m_idx_all[keep_m]
        multi_day = len(uniq_dates) > 1
        if multi_day:
            m_sub["_date_s"] = ts.loc[keep_m].dt.strftime("%Y-%m-%d").to_numpy()

        for t_i, d, s_i, rq_c in items:
            if multi_day:
                sub = m_sub.loc[(m_sub["rq_code"] == rq_c) & (m_sub["_date_s"] == d)]
            else:
                sub = m_sub.loc[m_sub["rq_code"] == rq_c]
            if sub.empty:
                continue
            m_pos = sub["_m_pos"].to_numpy(np.intp)
            c_vec = np.full(240, np.nan, dtype=np.float64)
            o_vec = np.full(240, np.nan, dtype=np.float64)
            c_vec[m_pos] = pd.to_numeric(sub["close"], errors="coerce").to_numpy(np.float64)
            o_vec[m_pos] = pd.to_numeric(sub["open"], errors="coerce").to_numpy(np.float64)
            ref_settle = prev_settle_map.get((d, rq_c), float(o_vec[0]) if np.isfinite(o_vec[0]) else np.nan)
            if not (np.isfinite(ref_settle) and ref_settle > 0):
                continue
            last_p = ref_settle
            for m in range(240):
                if np.isfinite(c_vec[m]) and c_vec[m] > 0:
                    last_p = c_vec[m]
                else:
                    c_vec[m] = last_p
            op_day = float(o_vec[0]) if np.isfinite(o_vec[0]) and o_vec[0] > 0 else ref_settle
            prev_1 = np.r_[op_day, c_vec[:-1]]
            ret_1m[t_i, s_i] = 1e4 * (c_vec / np.maximum(prev_1, 1e-6) - 1.0)
            prev_5 = np.r_[np.full(5, op_day), c_vec[:-5]]
            ret_5m[t_i, s_i] = 1e4 * (c_vec / np.maximum(prev_5, 1e-6) - 1.0)
            # R1-3: 09:35:00 决策时仅 09:34 bar (avail=09:34:05) 已送达
            c_934 = c_vec[IDX_0935 - 1]
            open_ret_935[t_i, s_i] = 1e4 * (c_934 / max(op_day, 1e-6) - 1.0)
            settle_ret_935[t_i, s_i] = 1e4 * (c_934 / max(ref_settle, 1e-6) - 1.0)

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(_read_one_fut_path, by_path_specs.items()))

    return ret_1m, ret_5m, open_ret_935, settle_ret_935


def _build_events_for_horizon(
    *,
    tensors: LoadedXsheMarketTensors,
    oof_set: set[str],
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    m_in_arr: np.ndarray,
    m_out_arr: np.ndarray,
    qf: Mapping[str, np.ndarray],
    net_edge_buy: np.ndarray,
    net_edge_sell: np.ndarray,
    is_wakeup_arr: np.ndarray | None = None,
) -> tuple[list[SignalEvent], set[tuple[str, str, int, str]]]:
    """将满足因果 PAVA 预期净边际 > 0 的折外样本封装为冻结内核 `SignalEvent` 列表并同步返回唤醒事件键集。"""
    days_arr = tensors.days
    codes_arr = tensors.codes
    oof_day_flags = np.array([d in oof_set for d in days_arr], dtype=bool)
    oof_row_mask = oof_day_flags[day_idx]

    trig_buy = np.flatnonzero(oof_row_mask & np.isfinite(net_edge_buy) & (net_edge_buy > 0.0))
    trig_sell = np.flatnonzero(oof_row_mask & np.isfinite(net_edge_sell) & (net_edge_sell > 0.0))

    union_rows = np.unique(np.r_[trig_buy, trig_sell])
    liq_map: dict[int, float] = {}
    if len(union_rows):
        liq_vals = compute_prior_20d_3m_turnover_median_for_events(
            tensors.amt_1m,
            tensors.lag_amount,
            day_idx[union_rows],
            code_idx[union_rows],
            m_in_arr[union_rows],
        )
        liq_map = {int(r_i): float(val) for r_i, val in zip(union_rows, liq_vals)}

    events: list[SignalEvent] = []
    wakeup_keys: set[tuple[str, str, int, str]] = set()
    has_f5_dc = "f5_buy_day_code" in qf
    for side, trig_rows, score_arr in (
        ("buy", trig_buy, net_edge_buy),
        ("sell", trig_sell, net_edge_sell),
    ):
        is_buy = side == "buy"
        f5_px_arr = qf["f5_buy_px"] if is_buy else qf["f5_sell_px"]
        f5_clk_arr = qf["f5_buy_clk"] if is_buy else qf["f5_sell_clk"]
        f5_dc_arr = (qf["f5_buy_day_code"] if is_buy else qf["f5_sell_day_code"]) if has_f5_dc else None
        f5_dstr_arr = None if has_f5_dc else (qf["f5_buy_date"] if is_buy else qf["f5_sell_date"])
        lock_in_arr = qf["entry_1m_locked_buy"] if is_buy else qf["entry_1m_locked_sell"]
        lock_out_arr = qf["exit_1m_locked_buy_pos"] if is_buy else qf["exit_1m_locked_sell_pos"]

        for r_i in trig_rows.tolist():
            d_i = int(day_idx[r_i])
            c_i = int(code_idx[r_i])
            m_in = int(m_in_arr[r_i])
            m_out = int(m_out_arr[r_i])
            dec_ns = int(CLOCK_NS[m_in])
            exec_end_ns = int(CLOCK_NS[m_in + 1])
            exit_ns = int(CLOCK_NS[m_out])
            b_str = "300" if tensors.is_chinext[c_i] else "00"
            d_str = days_arr[d_i]
            c_str = codes_arr[c_i]

            if f5_dc_arr is not None:
                dc_val = int(f5_dc_arr[r_i])
                f5_d_str = days_arr[dc_val] if dc_val >= 0 else "open"
            else:
                f5_d_str = str(f5_dstr_arr[r_i])

            if is_wakeup_arr is not None and bool(is_wakeup_arr[r_i]):
                wakeup_keys.add((d_str, c_str, dec_ns, side))

            events.append(
                SignalEvent(
                    date=d_str,
                    code=c_str,
                    side=side,
                    score=float(score_arr[r_i]),
                    max_feature_available_at_ns=dec_ns,
                    decision_at_ns=dec_ns,
                    exec_window_start_ns=dec_ns + 1,
                    exec_window_end_ns=exec_end_ns,
                    exit_decision_at_ns=exit_ns,
                    pre_bid1=float(qf["pre_bid1"][r_i]),
                    pre_ask1=float(qf["pre_ask1"][r_i]),
                    prior_20d_3m_turnover_median_rmb=liq_map[r_i],
                    pre_halted=bool(qf["halted"][r_i]),
                    board=b_str,
                    entry_1m_vwap=float(qf["entry_1m_vwap"][r_i]),
                    entry_1m_volume=float(qf["entry_1m_volume"][r_i]),
                    entry_1m_locked=bool(lock_in_arr[r_i]),
                    exit_1m_vwap=float(qf["exit_1m_vwap"][r_i]),
                    exit_1m_volume=float(qf["exit_1m_volume"][r_i]),
                    exit_1m_locked=bool(lock_out_arr[r_i]),
                    exit_bid1=float(qf["exit_bid1"][r_i]),
                    exit_ask1=float(qf["exit_ask1"][r_i]),
                    exit_halted=bool(qf["halted"][r_i]),
                    adj_ratio=1.0,
                    f5_exit_price=float(f5_px_arr[r_i]),
                    f5_exit_date=f5_d_str,
                    f5_exit_clock_ns=int(f5_clk_arr[r_i]),
                    delisted=False,
                    terminal_mark_price=float(qf["terminal_mark_px"][r_i]),
                )
            )
    return events, wakeup_keys


def _evaluate_arm_bundle(
    events: Sequence[SignalEvent],
    *,
    oof_dates: Sequence[str],
    book_depth: BookDepthTable,
    through_date: str,
    include_session_slices: bool = False,
    wakeup_event_keys: set[tuple[str, str, int, str]] | None = None,
) -> tuple[dict[str, Any], dict[str, DualAnchorReport]]:
    """对单持有期触发事件集执行双仓位模式 (`stage2_unit` + `stage3_100k_compromise`) 及分板×分侧×分时段完整评估。"""
    raw_reports: dict[str, DualAnchorReport] = {}
    out: dict[str, Any] = {}

    for mode in ("stage2_unit", "stage3_100k_compromise"):
        rep = evaluate_dual_anchor(
            events,
            oof_dates=oof_dates,
            book_depth=book_depth,
            position_mode=mode,
            through_date=through_date,
        )
        raw_reports[mode] = rep
        out[mode] = rep.to_dict()

    for b in XSHE_BOARDS:
        b_ev = [e for e in events if infer_board(e.code, e.board) == b]
        for mode in ("stage2_unit", "stage3_100k_compromise"):
            raw_reports[f"board_{b}_{mode}"] = evaluate_dual_anchor(
                b_ev, oof_dates=oof_dates, book_depth=book_depth, position_mode=mode, through_date=through_date
            )

    for s in SIDES:
        s_ev = [e for e in events if e.side == s]
        for mode in ("stage2_unit", "stage3_100k_compromise"):
            raw_reports[f"side_{s}_{mode}"] = evaluate_dual_anchor(
                s_ev, oof_dates=oof_dates, book_depth=book_depth, position_mode=mode, through_date=through_date
            )

    cells_out: dict[str, Any] = {}
    for b in XSHE_BOARDS:
        for s in SIDES:
            cell_key = f"{b}_{s}"
            sub_ev = [e for e in events if infer_board(e.code, e.board) == b and e.side == s]
            r_u = evaluate_dual_anchor(
                sub_ev, oof_dates=oof_dates, book_depth=book_depth, position_mode="stage2_unit", through_date=through_date
            )
            r_c = evaluate_dual_anchor(
                sub_ev, oof_dates=oof_dates, book_depth=book_depth, position_mode="stage3_100k_compromise", through_date=through_date
            )
            raw_reports[f"cell_{cell_key}_stage2_unit"] = r_u
            raw_reports[f"cell_{cell_key}_stage3_100k_compromise"] = r_c
            cells_out[cell_key] = {
                "stage2_unit": r_u.to_dict(),
                "stage3_100k_compromise": r_c.to_dict(),
            }
    out["board_x_side_cells"] = cells_out

    if include_session_slices:
        t_0945 = int(CLOCK_NS[LABEL_TO_MIN_IDX["09:45"]])
        t_1130 = int(CLOCK_NS[LABEL_TO_MIN_IDX["11:30"]])
        w_keys = wakeup_event_keys or set()
        slice_defs = {
            "am_open_0931_0945": [e for e in events if e.decision_at_ns <= t_0945],
            "am_mid_0955_1120": [e for e in events if t_0945 < e.decision_at_ns < t_1130],
            "pm_1305_1435": [e for e in events if e.decision_at_ns >= int(CLOCK_NS[IDX_1301])],
            "grid_16_only": [e for e in events if (e.date, e.code, int(e.decision_at_ns), e.side) not in w_keys],
            "wakeup_only": [e for e in events if (e.date, e.code, int(e.decision_at_ns), e.side) in w_keys],
        }
        slices_out: dict[str, Any] = {}
        for sl_name, sl_ev in slice_defs.items():
            ru = evaluate_dual_anchor(
                sl_ev, oof_dates=oof_dates, book_depth=book_depth, position_mode="stage2_unit", through_date=through_date
            )
            rc = evaluate_dual_anchor(
                sl_ev, oof_dates=oof_dates, book_depth=book_depth, position_mode="stage3_100k_compromise", through_date=through_date
            )
            raw_reports[f"slice_{sl_name}_stage2_unit"] = ru
            raw_reports[f"slice_{sl_name}_stage3_100k_compromise"] = rc
            slices_out[sl_name] = {
                "stage2_unit": ru.to_dict(),
                "stage3_100k_compromise": rc.to_dict(),
            }
        out["session_and_trigger_slices"] = slices_out

    return out, raw_reports


_EVENT_ARRAY_SPECS: tuple[tuple[str, Any], ...] = (
    ("day_i", np.int32),
    ("code_j", np.int32),
    ("is_buy", np.bool_),
    ("is_chinext", np.bool_),
    ("is_wake", np.bool_),
    ("score", np.float64),
    ("m_in", np.int16),
    ("m_out", np.int16),
    ("pre_bid1", np.float64),
    ("pre_ask1", np.float64),
    ("liq", np.float64),
    ("halted", np.bool_),
    ("entry_vwap", np.float64),
    ("entry_vol", np.float64),
    ("entry_lock", np.bool_),
    ("exit_vwap", np.float64),
    ("exit_vol", np.float64),
    ("exit_lock", np.bool_),
    ("exit_bid1", np.float64),
    ("exit_ask1", np.float64),
    ("f5_px", np.float64),
    ("f5_dc", np.int16),
    ("f5_clk", np.int64),
    ("term_px", np.float64),
)


def _pack_events_arrays_for_block(
    *,
    tensors: LoadedXsheMarketTensors,
    oof_set: set[str],
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    m_in_arr: np.ndarray,
    m_out_arr: np.ndarray,
    qf: Mapping[str, np.ndarray],
    net_edge_buy: np.ndarray,
    net_edge_sell: np.ndarray,
    is_wakeup_arr: np.ndarray | None = None,
    precomputed_liq: np.ndarray | None = None,
) -> dict[str, np.ndarray]:
    """零 Python 对象装箱：将满足 `net_edge > 0` 的折外事件直接打包为紧凑 NumPy 列数组（供 SharedMemory 零 Pickle 并行评估）。"""
    oof_day_flags = np.array([d in oof_set for d in tensors.days], dtype=bool)
    oof_row_mask = oof_day_flags[day_idx]

    trig_buy = np.flatnonzero(oof_row_mask & np.isfinite(net_edge_buy) & (net_edge_buy > 0.0))
    trig_sell = np.flatnonzero(oof_row_mask & np.isfinite(net_edge_sell) & (net_edge_sell > 0.0))
    n_b, n_s = len(trig_buy), len(trig_sell)
    n_tot = n_b + n_s
    if n_tot == 0:
        return {name: np.empty(0, dtype=dt) for name, dt in _EVENT_ARRAY_SPECS}

    rows = np.concatenate((trig_buy, trig_sell))
    is_buy = np.zeros(n_tot, dtype=np.bool_)
    is_buy[:n_b] = True

    if precomputed_liq is not None:
        liq = precomputed_liq[rows]
    else:
        union_rows, inv_u = np.unique(rows, return_inverse=True)
        liq_u = compute_prior_20d_3m_turnover_median_for_events(
            tensors.amt_1m,
            tensors.lag_amount,
            day_idx[union_rows],
            code_idx[union_rows],
            m_in_arr[union_rows],
        )
        liq = liq_u[inv_u]

    d_ev = day_idx[rows].astype(np.int32, copy=False)
    c_ev = code_idx[rows].astype(np.int32, copy=False)
    is_cx = tensors.is_chinext[c_ev].astype(np.bool_, copy=False)
    is_wk = (
        np.zeros(n_tot, dtype=np.bool_)
        if is_wakeup_arr is None
        else is_wakeup_arr[rows].astype(np.bool_, copy=False)
    )
    score = np.concatenate((net_edge_buy[trig_buy], net_edge_sell[trig_sell])).astype(np.float64, copy=False)

    entry_lock = np.concatenate((qf["entry_1m_locked_buy"][trig_buy], qf["entry_1m_locked_sell"][trig_sell])).astype(np.bool_, copy=False)
    exit_lock = np.concatenate((qf["exit_1m_locked_buy_pos"][trig_buy], qf["exit_1m_locked_sell_pos"][trig_sell])).astype(np.bool_, copy=False)
    f5_px = np.concatenate((qf["f5_buy_px"][trig_buy], qf["f5_sell_px"][trig_sell])).astype(np.float64, copy=False)
    f5_clk = np.concatenate((qf["f5_buy_clk"][trig_buy], qf["f5_sell_clk"][trig_sell])).astype(np.int64, copy=False)
    if "f5_buy_day_code" in qf:
        f5_dc = np.concatenate((qf["f5_buy_day_code"][trig_buy], qf["f5_sell_day_code"][trig_sell])).astype(np.int16, copy=False)
    else:
        day_to_i = {d: i for i, d in enumerate(tensors.days)}
        fb_d = qf["f5_buy_date"][trig_buy].tolist()
        fs_d = qf["f5_sell_date"][trig_sell].tolist()
        f5_dc = np.array([-1 if x == "open" else day_to_i[str(x)] for x in (fb_d + fs_d)], dtype=np.int16)

    return {
        "day_i": d_ev,
        "code_j": c_ev,
        "is_buy": is_buy,
        "is_chinext": is_cx,
        "is_wake": is_wk,
        "score": score,
        "m_in": m_in_arr[rows].astype(np.int16, copy=False),
        "m_out": m_out_arr[rows].astype(np.int16, copy=False),
        "pre_bid1": qf["pre_bid1"][rows].astype(np.float64, copy=False),
        "pre_ask1": qf["pre_ask1"][rows].astype(np.float64, copy=False),
        "liq": liq.astype(np.float64, copy=False),
        "halted": qf["halted"][rows].astype(np.bool_, copy=False),
        "entry_vwap": qf["entry_1m_vwap"][rows].astype(np.float64, copy=False),
        "entry_vol": qf["entry_1m_volume"][rows].astype(np.float64, copy=False),
        "entry_lock": entry_lock,
        "exit_vwap": qf["exit_1m_vwap"][rows].astype(np.float64, copy=False),
        "exit_vol": qf["exit_1m_volume"][rows].astype(np.float64, copy=False),
        "exit_lock": exit_lock,
        "exit_bid1": qf["exit_bid1"][rows].astype(np.float64, copy=False),
        "exit_ask1": qf["exit_ask1"][rows].astype(np.float64, copy=False),
        "f5_px": f5_px,
        "f5_dc": f5_dc,
        "f5_clk": f5_clk,
        "term_px": qf["terminal_mark_px"][rows].astype(np.float64, copy=False),
    }


def _concat_event_array_dicts(parts: Sequence[Mapping[str, np.ndarray]]) -> dict[str, np.ndarray]:
    non_empty = [p for p in parts if len(p["day_i"]) > 0]
    if not non_empty:
        return {name: np.empty(0, dtype=dt) for name, dt in _EVENT_ARRAY_SPECS}
    if len(non_empty) == 1:
        return {name: non_empty[0][name] for name, _ in _EVENT_ARRAY_SPECS}
    return {
        name: np.concatenate([p[name] for p in non_empty])
        for name, _ in _EVENT_ARRAY_SPECS
    }


def _slice_mask_for_tag(cols: Mapping[str, np.ndarray], tag: str) -> np.ndarray | None:
    if tag == "all":
        return None
    if tag == "board_00":
        return ~cols["is_chinext"]
    if tag == "board_300":
        return cols["is_chinext"]
    if tag == "side_buy":
        return cols["is_buy"]
    if tag == "side_sell":
        return ~cols["is_buy"]
    if tag == "cell_00_buy":
        return (~cols["is_chinext"]) & cols["is_buy"]
    if tag == "cell_00_sell":
        return (~cols["is_chinext"]) & (~cols["is_buy"])
    if tag == "cell_300_buy":
        return cols["is_chinext"] & cols["is_buy"]
    if tag == "cell_300_sell":
        return cols["is_chinext"] & (~cols["is_buy"])
    if tag == "slice_am_open_0931_0945":
        return cols["m_in"] <= LABEL_TO_MIN_IDX["09:45"]
    if tag == "slice_am_mid_0955_1120":
        m_in = cols["m_in"]
        return (m_in > LABEL_TO_MIN_IDX["09:45"]) & (m_in < LABEL_TO_MIN_IDX["11:30"])
    if tag == "slice_pm_1305_1435":
        return cols["m_in"] >= IDX_1301
    if tag == "slice_grid_16_only":
        return ~cols["is_wake"]
    if tag == "slice_wakeup_only":
        return cols["is_wake"]
    raise ValueError(f"未知双锚切片标签: {tag!r}")


def _materialize_signal_events_from_arrays(
    cols: Mapping[str, np.ndarray],
    days_tuple: tuple[str, ...],
    codes_tuple: tuple[str, ...],
    mask: np.ndarray | None = None,
) -> list[SignalEvent]:
    """向量化切片后直接经 `.tolist()` + `zip()` 快速物化 `SignalEvent` 列表（零 NumPy 标量拆箱开销）。"""
    if mask is None:
        n = len(cols["day_i"])
        if n == 0:
            return []
        sel = None
    else:
        sel = np.flatnonzero(mask)
        if len(sel) == 0:
            return []

    def _get(name: str) -> list[Any]:
        arr = cols[name]
        return arr.tolist() if sel is None else arr[sel].tolist()

    clk_list = CLOCK_NS.tolist()
    day_i_l = _get("day_i")
    code_j_l = _get("code_j")
    is_buy_l = _get("is_buy")
    is_cx_l = _get("is_chinext")
    score_l = _get("score")
    m_in_l = _get("m_in")
    m_out_l = _get("m_out")
    pb_l = _get("pre_bid1")
    pa_l = _get("pre_ask1")
    liq_l = _get("liq")
    halt_l = _get("halted")
    evwap_l = _get("entry_vwap")
    evol_l = _get("entry_vol")
    elock_l = _get("entry_lock")
    xvwap_l = _get("exit_vwap")
    xvol_l = _get("exit_vol")
    xlock_l = _get("exit_lock")
    xb_l = _get("exit_bid1")
    xa_l = _get("exit_ask1")
    f5px_l = _get("f5_px")
    f5dc_l = _get("f5_dc")
    f5clk_l = _get("f5_clk")
    tpx_l = _get("term_px")

    ev_cls = SignalEvent
    return [
        ev_cls(
            date=days_tuple[di],
            code=codes_tuple[cj],
            side="buy" if ib else "sell",
            score=sc,
            max_feature_available_at_ns=clk_list[mi],
            decision_at_ns=clk_list[mi],
            exec_window_start_ns=clk_list[mi] + 1,
            exec_window_end_ns=clk_list[mi + 1],
            exit_decision_at_ns=clk_list[mo],
            pre_bid1=pb,
            pre_ask1=pa,
            prior_20d_3m_turnover_median_rmb=lq,
            pre_halted=hl,
            board="300" if icx else "00",
            entry_1m_vwap=evw,
            entry_1m_volume=evo,
            entry_1m_locked=elk,
            exit_1m_vwap=xvw,
            exit_1m_volume=xvo,
            exit_1m_locked=xlk,
            exit_bid1=xb,
            exit_ask1=xa,
            exit_halted=hl,
            adj_ratio=1.0,
            f5_exit_price=fpx,
            f5_exit_date=days_tuple[fdc] if fdc >= 0 else "open",
            f5_exit_clock_ns=fclk,
            delisted=False,
            terminal_mark_price=tpx,
        )
        for (
            di, cj, ib, icx, sc, mi, mo, pb, pa, lq, hl,
            evw, evo, elk, xvw, xvo, xlk, xb, xa, fpx, fdc, fclk, tpx,
        ) in zip(
            day_i_l, code_j_l, is_buy_l, is_cx_l, score_l, m_in_l, m_out_l,
            pb_l, pa_l, liq_l, halt_l, evwap_l, evol_l, elock_l,
            xvwap_l, xvol_l, xlock_l, xb_l, xa_l, f5px_l, f5dc_l, f5clk_l, tpx_l,
        )
    ]


def _pack_event_columns_into_single_shm(
    cols: Mapping[str, np.ndarray],
) -> tuple[shared_memory.SharedMemory, dict[str, int]]:
    """将单个持有期的全部 24 列平坦数组按 8 字节对齐打包入单个 SharedMemory 缓冲区，消除逐列 shm_open/mmap 系统调用。"""
    n_ev = int(len(cols["day_i"]))
    offsets: dict[str, int] = {}
    cursor = 0
    for name, dt in _EVENT_ARRAY_SPECS:
        cursor = (cursor + 7) & ~7
        offsets[name] = cursor
        cursor += n_ev * np.dtype(dt).itemsize
    shm = shared_memory.SharedMemory(create=True, size=max(1, cursor))
    for name, dt in _EVENT_ARRAY_SPECS:
        src = np.ascontiguousarray(cols[name], dtype=dt)
        view = np.ndarray((n_ev,), dtype=dt, buffer=shm.buf, offset=offsets[name])
        view[:] = src
    return shm, offsets


def _eval_shm_slice_worker(
    task: tuple[
        str,
        str,
        tuple[str, ...],
        int,
        str,
        dict[str, int],
        tuple[str, ...],
        tuple[str, ...],
        tuple[str, ...],
        BookDepthTable,
        str,
    ],
) -> tuple[str, str, list[tuple[str, DualAnchorReport]]]:
    """零 Pickle 事件工兵：仅 1 次 `SharedMemory` 映射读取单持有期全部列、过滤切片并调用冻结 `evaluate_dual_anchor`。"""
    h_key, tag, modes, n_ev, shm_name, col_offsets, days_tuple, codes_tuple, oof_dates, book_depth, through_date = task
    if n_ev == 0:
        with _single_thread_blas_ctx():
            reps = [
                (
                    mode,
                    evaluate_dual_anchor(
                        [],
                        oof_dates=oof_dates,
                        book_depth=book_depth,
                        position_mode=mode,
                        through_date=through_date,
                    ),
                )
                for mode in modes
            ]
        return h_key, tag, reps

    shm = _open_shm_untracked(shm_name)
    try:
        cols = {
            name: np.ndarray((n_ev,), dtype=dt, buffer=shm.buf, offset=col_offsets[name])
            for name, dt in _EVENT_ARRAY_SPECS
        }
        mask = _slice_mask_for_tag(cols, tag)
        ev_list = _materialize_signal_events_from_arrays(cols, days_tuple, codes_tuple, mask)
    finally:
        try:
            shm.close()
        except Exception:
            pass

    with _single_thread_blas_ctx():
        reps = [
            (
                mode,
                evaluate_dual_anchor(
                    ev_list,
                    oof_dates=oof_dates,
                    book_depth=book_depth,
                    position_mode=mode,
                    through_date=through_date,
                ),
            )
            for mode in modes
        ]
    del ev_list
    _malloc_trim()
    return h_key, tag, reps


def _combine_disjoint_stage3_anchor(a: AnchorEvalResult, b: AnchorEvalResult) -> AnchorEvalResult:
    """将两个 `(code, side)` 锁与 T+1 额度完全互斥的 `stage3_100k_compromise` 锚点结果精确线性叠加（用于 `board`/`side` 汇总）。"""
    assert a.account_daily_pnl_bp is not None and b.account_daily_pnl_bp is not None
    oof_dates = a.oof_dates
    acct_arr = np.asarray(a.account_daily_pnl_bp, dtype=np.float64) + np.asarray(b.account_daily_pnl_bp, dtype=np.float64)
    acct_hac = summarize_daily_series(oof_dates, acct_arr)
    months = sorted({d[:7] for d in oof_dates})
    m_arr = np.array([d[:7] for d in oof_dates], dtype=object)
    by_m = {m: float(acct_arr[m_arr == m].mean()) for m in months}
    worst_3m = dict(sorted(by_m.items(), key=lambda kv: (kv[1], kv[0]))[:3])
    return AnchorEvalResult(
        anchor_name=a.anchor_name,
        position_mode=a.position_mode,
        oof_dates=oof_dates,
        daily_net_bp=tuple(0.0 for _ in oof_dates),
        daily_hac=acct_hac,
        total_triggers=a.total_triggers + b.total_triggers,
        filled_trades=a.filled_trades + b.filled_trades,
        active_days=int(np.sum(acct_arr != 0.0)),
        blocked_overlap_count=a.blocked_overlap_count + b.blocked_overlap_count,
        blocked_entry_lock_count=a.blocked_entry_lock_count + b.blocked_entry_lock_count,
        blocked_no_volume_count=a.blocked_no_volume_count + b.blocked_no_volume_count,
        skipped_below_20k_count=a.skipped_below_20k_count + b.skipped_below_20k_count,
        f5_deferred_count=a.f5_deferred_count + b.f5_deferred_count,
        by_side={},
        by_board={},
        worst_3_months=worst_3m,
        principal_rmb=a.principal_rmb,
        total_notional_rmb=(a.total_notional_rmb or 0.0) + (b.total_notional_rmb or 0.0),
        total_pnl_rmb=(a.total_pnl_rmb or 0.0) + (b.total_pnl_rmb or 0.0),
        avg_daily_turnover_pct=(a.avg_daily_turnover_pct or 0.0) + (b.avg_daily_turnover_pct or 0.0),
        account_daily_pnl_bp=tuple(float(x) for x in acct_arr),
        account_daily_hac=acct_hac,
    )


def _combine_disjoint_stage3_reports(r_a: DualAnchorReport, r_b: DualAnchorReport) -> DualAnchorReport:
    """精确合并两个互斥 `(board, side)` 单元格的 `stage3_100k_compromise` 双锚报告（`account_daily_pnl_bp` 精确可加）。"""
    if r_a.position_mode != "stage3_100k_compromise" or r_b.position_mode != "stage3_100k_compromise":
        raise ValueError("仅支持合并 stage3_100k_compromise 互斥报告")
    return DualAnchorReport(
        position_mode="stage3_100k_compromise",
        oof_dates=r_a.oof_dates,
        neutral_vwap=_combine_disjoint_stage3_anchor(r_a.neutral_vwap, r_b.neutral_vwap),
        pessimistic_touch=_combine_disjoint_stage3_anchor(r_a.pessimistic_touch, r_b.pessimistic_touch),
        kernel_sha256=r_a.kernel_sha256,
        database_queries=0,
    )


def _evaluate_horizons_shm_parallel(
    event_arrays_by_h: Mapping[str, Mapping[str, np.ndarray]],
    *,
    days_tuple: tuple[str, ...],
    codes_tuple: tuple[str, ...],
    oof_dates: tuple[str, ...],
    book_depth: BookDepthTable,
    through_date: str,
    include_session_slices: bool = False,
    executor: ProcessPoolExecutor | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, DualAnchorReport]]]:
    """经单缓冲 SharedMemory 零 Pickle 并行评估 5 个持有期的全部双锚切片：
    - `board_00/300` 与 `side_buy/sell` 的 `stage3_100k_compromise` 经互斥单元格精确叠加（零重复扫描）；
    - 按在途事件数上限调度，满载 16 核同时严格压低峰值内存杜绝大样本 OOM。
    """
    slice_names = ("am_open_0931_0945", "am_mid_0955_1120", "pm_1305_1435", "grid_16_only", "wakeup_only")
    base_tags = (
        "all",
        "board_00",
        "board_300",
        "side_buy",
        "side_sell",
        "cell_00_buy",
        "cell_00_sell",
        "cell_300_buy",
        "cell_300_sell",
    )
    all_tags = base_tags + (tuple(f"slice_{s}" for s in slice_names) if include_session_slices else ())
    stage2_only_tags = frozenset({"board_00", "board_300", "side_buy", "side_sell"})
    split_mode_tags = frozenset({"all", "slice_grid_16_only", "slice_wakeup_only"})

    raw_by_h: dict[str, dict[str, DualAnchorReport]] = {h: {} for h in HORIZON_KEYS}

    if executor is None or os.name != "posix":
        for h_key in HORIZON_KEYS:
            cols = event_arrays_by_h[h_key]
            for tag in all_tags:
                mask = _slice_mask_for_tag(cols, tag)
                ev_list = _materialize_signal_events_from_arrays(cols, days_tuple, codes_tuple, mask)
                modes_to_run = ("stage2_unit",) if tag in stage2_only_tags else ("stage2_unit", "stage3_100k_compromise")
                for mode in modes_to_run:
                    rep = evaluate_dual_anchor(
                        ev_list,
                        oof_dates=oof_dates,
                        book_depth=book_depth,
                        position_mode=mode,
                        through_date=through_date,
                    )
                    raw_key = mode if tag == "all" else f"{tag}_{mode}"
                    raw_by_h[h_key][raw_key] = rep
    else:
        all_shms: list[shared_memory.SharedMemory] = []
        try:
            # (weight, est_ev_cnt, payload)
            tasks: list[tuple[int, int, tuple[Any, ...]]] = []
            for h_key in HORIZON_KEYS:
                cols = event_arrays_by_h[h_key]
                n_ev = int(len(cols["day_i"]))
                shm_name = ""
                col_offsets: dict[str, int] = {}
                if n_ev > 0:
                    shm_obj, col_offsets = _pack_event_columns_into_single_shm(cols)
                    all_shms.append(shm_obj)
                    shm_name = shm_obj.name

                for tag in all_tags:
                    if n_ev == 0:
                        est_cnt = 0
                    elif tag == "all":
                        est_cnt = n_ev
                    else:
                        m = _slice_mask_for_tag(cols, tag)
                        est_cnt = int(np.sum(m)) if m is not None else n_ev

                    if tag in stage2_only_tags:
                        tasks.append((
                            est_cnt,
                            est_cnt,
                            (h_key, tag, ("stage2_unit",), n_ev, shm_name, col_offsets, days_tuple, codes_tuple, oof_dates, book_depth, through_date),
                        ))
                    elif tag in split_mode_tags and est_cnt >= 150_000:
                        for mode in ("stage2_unit", "stage3_100k_compromise"):
                            tasks.append((
                                est_cnt,
                                est_cnt,
                                (h_key, tag, (mode,), n_ev, shm_name, col_offsets, days_tuple, codes_tuple, oof_dates, book_depth, through_date),
                            ))
                    else:
                        tasks.append((
                            est_cnt * 2,
                            est_cnt,
                            (
                                h_key,
                                tag,
                                ("stage2_unit", "stage3_100k_compromise"),
                                n_ev,
                                shm_name,
                                col_offsets,
                                days_tuple,
                                codes_tuple,
                                oof_dates,
                                book_depth,
                                through_date,
                            ),
                        ))

            tasks.sort(key=lambda it: -it[0])
            max_workers_cap = min(16, os.cpu_count() or 16)
            max_in_flight_events = 16_000_000
            pending = list(tasks)
            in_flight_map: dict[Any, int] = {}
            in_flight_events = 0

            def _dispatch() -> None:
                nonlocal in_flight_events
                idx_p = 0
                while idx_p < len(pending) and len(in_flight_map) < max_workers_cap:
                    _, ev_cnt, payload = pending[idx_p]
                    if (not in_flight_map) or (in_flight_events + ev_cnt <= max_in_flight_events):
                        pending.pop(idx_p)
                        fut = executor.submit(_eval_shm_slice_worker, payload)
                        in_flight_map[fut] = ev_cnt
                        in_flight_events += ev_cnt
                    else:
                        idx_p += 1

            _dispatch()
            while in_flight_map:
                done_fut = next(as_completed(in_flight_map))
                in_flight_events -= in_flight_map.pop(done_fut)
                h_key, tag, reps = done_fut.result()
                for mode, rep in reps:
                    raw_key = mode if tag == "all" else f"{tag}_{mode}"
                    raw_by_h[h_key][raw_key] = rep
                _dispatch()
        finally:
            for s in all_shms:
                try:
                    s.close()
                except Exception:
                    pass
                try:
                    s.unlink()
                except Exception:
                    pass

    # 精确叠加 4 个互斥单元格的 stage3_100k_compromise 报告得到 board_00/300 与 side_buy/sell
    for h_key in HORIZON_KEYS:
        rr = raw_by_h[h_key]
        rr["board_00_stage3_100k_compromise"] = _combine_disjoint_stage3_reports(
            rr["cell_00_buy_stage3_100k_compromise"],
            rr["cell_00_sell_stage3_100k_compromise"],
        )
        rr["board_300_stage3_100k_compromise"] = _combine_disjoint_stage3_reports(
            rr["cell_300_buy_stage3_100k_compromise"],
            rr["cell_300_sell_stage3_100k_compromise"],
        )
        rr["side_buy_stage3_100k_compromise"] = _combine_disjoint_stage3_reports(
            rr["cell_00_buy_stage3_100k_compromise"],
            rr["cell_300_buy_stage3_100k_compromise"],
        )
        rr["side_sell_stage3_100k_compromise"] = _combine_disjoint_stage3_reports(
            rr["cell_00_sell_stage3_100k_compromise"],
            rr["cell_300_sell_stage3_100k_compromise"],
        )

    docs_by_h: dict[str, dict[str, Any]] = {}
    for h_key in HORIZON_KEYS:
        rr = raw_by_h[h_key]
        h_doc: dict[str, Any] = {
            "stage2_unit": rr["stage2_unit"].to_dict(),
            "stage3_100k_compromise": rr["stage3_100k_compromise"].to_dict(),
            "board_x_side_cells": {
                f"{b}_{s}": {
                    "stage2_unit": rr[f"cell_{b}_{s}_stage2_unit"].to_dict(),
                    "stage3_100k_compromise": rr[f"cell_{b}_{s}_stage3_100k_compromise"].to_dict(),
                }
                for b in XSHE_BOARDS
                for s in SIDES
            },
        }
        if include_session_slices:
            h_doc["session_and_trigger_slices"] = {
                sl_name: {
                    "stage2_unit": rr[f"slice_{sl_name}_stage2_unit"].to_dict(),
                    "stage3_100k_compromise": rr[f"slice_{sl_name}_stage3_100k_compromise"].to_dict(),
                }
                for sl_name in slice_names
            }
        docs_by_h[h_key] = h_doc

    return docs_by_h, raw_by_h


def run_arm1a_clean_0935_baseline(
    tensors: LoadedXsheMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    book_depth: BookDepthTable,
    lgb_params: Mapping[str, Any],
    lgb_rounds: int,
    *,
    min_warmup_blocks: int = 1,
    executor: ProcessPoolExecutor | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, DualAnchorReport]], dict[tuple[str, str], np.ndarray]]:
    """运行对照臂 Arm 1A（深市 09:35 单截点零前视干净基线）：
    返回 `(arm1a_json_doc, raw_reports_by_horizon, oof_prior_matrix_by_horizon_side)`。
    """
    through_date = max(tensors.days)
    oof_dates = tensors.oof_days
    oof_set = set(oof_dates)
    n_days, n_codes = len(tensors.days), len(tensors.codes)

    def _extract_arm1a_day(d_i: int) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
        d_str = tensors.days[d_i]
        c_sub, sz_raw = tensors.szse344_by_day[d_str]
        is_cx = tensors.is_chinext[c_sub]
        p_pool = tensors.pool_idx[d_i, c_sub]
        hs_935 = spread_table.lookup_minute_vec(is_cx, p_pool, IDX_0935)

        if d_i == 0:
            p20_5m = np.maximum(0.0, tensors.lag_amount[0, c_sub]) * (5.0 / 240.0)
        else:
            lo_d = max(0, d_i - 20)
            p20_5m = np.mean(
                np.sum(np.maximum(np.nan_to_num(tensors.amt_1m[lo_d:d_i][:, c_sub, :5], nan=0.0), 0.0), axis=2),
                axis=0,
            )

        p_in = tensors.close_1m[d_i, c_sub, IDX_0935].astype(np.float64)
        v_in = tensors.vol_1m[d_i, c_sub, IDX_0935].astype(np.float64)
        l_in = tensors.low_1m[d_i, c_sub, IDX_0935].astype(np.float64)
        h_in = tensors.high_1m[d_i, c_sub, IDX_0935].astype(np.float64)
        halted = (tensors.l1_volume[d_i, c_sub] <= 0.0) | (~np.isfinite(p_in)) | (p_in <= 0.0)
        _, _, b_ok, a_ok = build_causal_quote_pair(
            p_in,
            v_in,
            l_in,
            h_in,
            tensors.l1_limit_down[d_i, c_sub],
            tensors.l1_limit_up[d_i, c_sub],
            hs_935,
            halted,
        )
        elig = b_ok & a_ok
        if not np.any(elig):
            return None

        aux = _compute_arm1a_aux_matrix(
            c_open5=tensors.close_1m[d_i, c_sub, :5].astype(np.float64),
            l_open5=tensors.low_1m[d_i, c_sub, :5].astype(np.float64),
            h_open5=tensors.high_1m[d_i, c_sub, :5].astype(np.float64),
            vol_open5=tensors.vol_1m[d_i, c_sub, :5].astype(np.float64),
            amt_open5=tensors.amt_1m[d_i, c_sub, :5].astype(np.float64),
            l2_open6=tensors.l2_inc[d_i, c_sub, :6, :].astype(np.float64),
            l1_open=tensors.l1_open[d_i, c_sub],
            l1_prev_c=tensors.l1_prev_close[d_i, c_sub],
            lim_up=tensors.l1_limit_up[d_i, c_sub],
            lim_dn=tensors.l1_limit_down[d_i, c_sub],
            lag_amt=tensors.lag_amount[d_i, c_sub],
            lag_mcap=tensors.lag_mcap[d_i, c_sub],
            p20_open5m=p20_5m,
            prev_1d=tensors.prev_1d_ret_bp[d_i, c_sub],
            prev_5d=tensors.prev_5d_ret_bp[d_i, c_sub],
            prev_5d_vol=tensors.prev_5d_vol_bp[d_i, c_sub],
            prev_intra=tensors.prev_intraday_bp[d_i, c_sub],
            ind_codes=tensors.ind_code_idx[d_i, c_sub],
            pool_idx=p_pool,
            fut_open_ret_0935=tensors.fut_open_ret_0935_bp[d_i],
            fut_settle_ret_0935=tensors.fut_settle_ret_0935_bp[d_i],
            prior_half_spread_0935=hs_935,
        )
        c_keep = c_sub[elig]
        x_day = np.hstack((
            np.nan_to_num(sz_raw[elig], nan=0.0, posinf=0.0, neginf=0.0),
            aux[elig].astype(np.float32),
        ))
        return np.full(len(c_keep), d_i, dtype=np.int32), c_keep, x_day

    if n_days >= 8:
        with ThreadPoolExecutor(max_workers=min(12, n_days)) as pool:
            day_outs = list(pool.map(_extract_arm1a_day, range(n_days)))
    else:
        day_outs = [_extract_arm1a_day(d_i) for d_i in range(n_days)]

    day_i_list = [o[0] for o in day_outs if o is not None]
    code_j_list = [o[1] for o in day_outs if o is not None]
    x_parts = [o[2] for o in day_outs if o is not None]
    del day_outs

    all_day_i = np.concatenate(day_i_list)
    all_code_j = np.concatenate(code_j_list)
    all_x = np.vstack(x_parts)
    del day_i_list, code_j_list, x_parts

    n_total = len(all_day_i)
    days_str_arr = np.asarray(tensors.days, dtype="<U10")
    all_dates = days_str_arr[all_day_i]
    all_m_in = np.full(n_total, IDX_0935, dtype=np.int32)
    all_ind_id = tensors.ind_code_idx[all_day_i, all_code_j]
    all_log_mcap = np.log10(1.0 + np.maximum(tensors.lag_mcap[all_day_i, all_code_j], 0.0))
    all_is_cx = tensors.is_chinext[all_code_j]

    # B4: 入场向量仅提取 1 次，5 个持有期共享复用
    entry_cache = resolve_entry_vectors(tensors, spread_table, all_day_i, all_code_j, all_m_in)
    qf_by_h: dict[str, dict[str, np.ndarray]] = {}
    for h_key in HORIZON_KEYS:
        m_out_val = exit_minute_for_horizon(IDX_0935, h_key)
        m_out_arr = np.full(n_total, m_out_val, dtype=np.int32)
        qf_by_h[h_key] = resolve_exit_and_f5_vectors(
            tensors,
            spread_table,
            all_day_i,
            all_code_j,
            all_m_in,
            m_out_arr,
            entry_cache=entry_cache,
        )

    net_edge_by_h_side = {
        (h_key, s): np.full(n_total, np.nan, dtype=np.float64)
        for h_key in HORIZON_KEYS
        for s in SIDES
    }
    raw_pred_by_h_side = {
        (h_key, s): np.full(n_total, np.nan, dtype=np.float64)
        for h_key in HORIZON_KEYS
        for s in SIDES
    }

    board_rows_map = {"00": np.flatnonzero(~all_is_cx), "300": np.flatnonzero(all_is_cx)}
    board_jobs_1a: dict[str, dict[str, Any]] = {}
    board_aux_1a: dict[str, dict[str, Any]] = {}

    for b_str in XSHE_BOARDS:
        b_rows = board_rows_map[b_str]
        if not len(b_rows):
            continue
        b_day_i = all_day_i[b_rows]
        b_dates = all_dates[b_rows]
        b_slot_keys = np.full(len(b_rows), GRID_16_SLOT_KEYS[1], dtype=object)
        b_bucket_id = np.ones(len(b_rows), dtype=np.int16)
        b_ind_id = all_ind_id[b_rows]
        b_log_mcap = all_log_mcap[b_rows]

        b_entry_cache = {k: v[b_rows] for k, v in entry_cache.items() if not k.startswith("_")}
        b_qf_by_h = {
            h_key: {
                k: v[b_rows]
                for k, v in qf_by_h[h_key].items()
                if k in ("exit_bid1", "exit_ask1", "exit_bid_ok", "exit_ask_ok", "f5_buy_px", "f5_sell_px", "f5_buy_day_code", "f5_sell_day_code")
            }
            for h_key in HORIZON_KEYS
        }
        targets_b = _compute_board_clean_labels_shm(
            day_idx=b_day_i,
            ind_id=b_ind_id,
            log_mcap=b_log_mcap,
            bucket_id=b_bucket_id,
            days_tuple=tensors.days,
            ind_vocab_tuple=tensors.ind_vocab,
            entry_cache=b_entry_cache,
            qf_by_h=b_qf_by_h,
            through_date=through_date,
            dates_shared=b_dates,
            slot_keys_shared=b_slot_keys,
            executor=executor,
        )

        b_layout = build_board_section_layout(b_day_i, b_bucket_id, tensors.days, BUCKET_SLOT_KEYS)
        fold_idx_b = {
            t_name: CleanLabelFoldIndex(lbl, log_mcap=b_log_mcap, industry_codes=b_ind_id, layout=b_layout)
            for t_name, lbl in targets_b.items()
        }
        board_jobs_1a[b_str] = {
            "dates": b_dates,
            "x_mat": all_x[b_rows],
            "targets": targets_b,
            "log_mcap": b_log_mcap,
            "industry_codes": b_ind_id,
            "fold_indices": fold_idx_b,
        }
        board_aux_1a[b_str] = {
            "rows": b_rows,
            "dates": b_dates,
            "targets": targets_b,
            "fold_indices": fold_idx_b,
            "hs_prior": entry_cache["prior_half_spread_bp"][b_rows],
            "day_slices": build_day_slices(b_dates, oof_dates),
        }

    # 跨板 (00 + 300) 统一 LPT 16×1t 并发训练 Arm 1A
    preds_by_board_1a, _ = fit_multi_board_monthly_expanding_oof(
        board_jobs_1a,
        lgb_params,
        lgb_rounds,
        min_warmup_blocks=min_warmup_blocks,
        executor=executor,
    )
    del board_jobs_1a, all_x

    # 10 线程并发执行两板在线因果 PAVA 校准与折外 RankIC
    ic_by_h: dict[str, dict[str, Any]] = {h: {} for h in HORIZON_KEYS}
    pava_jobs_1a = [
        (b_str, h_key, s)
        for b_str in board_aux_1a
        for h_key in HORIZON_KEYS
        for s in SIDES
    ]

    def _pava_and_ic_1a(item: tuple[str, str, str]) -> tuple[str, str, str, np.ndarray, np.ndarray, dict[str, Any]]:
        b_str, h_key, s = item
        aux_b = board_aux_1a[b_str]
        t_name = f"{h_key}__{s}"
        lbl = aux_b["targets"][t_name]
        raw_s = preds_by_board_1a[b_str][t_name]
        _, net_e = calibrate_online_pava_and_net_edge(
            aux_b["dates"],
            lbl.maturity_dates,
            raw_s,
            lbl.residual_bp,
            aux_b["hs_prior"],
            fold_index=aux_b["fold_indices"][t_name],
        )
        ic_st = compute_oof_daily_rank_ic_hac(
            aux_b["dates"],
            oof_dates,
            raw_s,
            lbl.residual_bp,
            day_slices=aux_b["day_slices"],
        )
        return b_str, h_key, s, raw_s, net_e, ic_st

    with ThreadPoolExecutor(max_workers=min(10, max(1, len(pava_jobs_1a)))) as pava_pool:
        for b_str, h_key, s, raw_s, net_e, ic_st in pava_pool.map(_pava_and_ic_1a, pava_jobs_1a):
            b_rows = board_aux_1a[b_str]["rows"]
            raw_pred_by_h_side[(h_key, s)][b_rows] = raw_s
            net_edge_by_h_side[(h_key, s)][b_rows] = net_e
            ic_by_h[h_key][f"{b_str}_{s}"] = ic_st
    del board_aux_1a, preds_by_board_1a

    prior_matrices: dict[tuple[str, str], np.ndarray] = {}
    for key, vec in raw_pred_by_h_side.items():
        mat = np.zeros((n_days, n_codes), dtype=np.float64)
        valid_v = np.isfinite(vec)
        mat[all_day_i[valid_v], all_code_j[valid_v]] = vec[valid_v]
        prior_matrices[key] = mat

    def _pack_1a_h(h_key: str) -> tuple[str, dict[str, np.ndarray]]:
        m_out_val = exit_minute_for_horizon(IDX_0935, h_key)
        arrs = _pack_events_arrays_for_block(
            tensors=tensors,
            oof_set=oof_set,
            day_idx=all_day_i,
            code_idx=all_code_j,
            m_in_arr=all_m_in,
            m_out_arr=np.full(n_total, m_out_val, dtype=np.int32),
            qf=qf_by_h[h_key],
            net_edge_buy=net_edge_by_h_side[(h_key, "buy")],
            net_edge_sell=net_edge_by_h_side[(h_key, "sell")],
        )
        return h_key, arrs

    with ThreadPoolExecutor(max_workers=len(HORIZON_KEYS)) as pack_pool:
        event_arrays_by_h_1a = dict(pack_pool.map(_pack_1a_h, HORIZON_KEYS))

    horizons_doc, raw_reports_by_h = _evaluate_horizons_shm_parallel(
        event_arrays_by_h_1a,
        days_tuple=tensors.days,
        codes_tuple=tensors.codes,
        oof_dates=oof_dates,
        book_depth=book_depth,
        through_date=through_date,
        include_session_slices=False,
        executor=executor,
    )
    for h_key in HORIZON_KEYS:
        horizons_doc[h_key]["horizon_label"] = ARM1A_HORIZON_DISPLAY[h_key]
        horizons_doc[h_key]["oof_cross_sectional_rank_ic"] = ic_by_h[h_key]

    doc = {
        "schema": "t0fp.wave1_xshe.arm1a_baseline.v1",
        "arm_id": "arm1a_xshe_0935_clean_baseline",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "market": "XSHE",
        "boards": list(XSHE_BOARDS),
        "max_date": through_date,
        "dev_days": n_days,
        "oof_days": len(oof_dates),
        "oof_start_date": oof_dates[0],
        "oof_end_date": oof_dates[-1],
        "decision_cutoff": "09:35",
        "candidate_rows_dev": int(n_total),
        "candidate_rows_oof": int(np.sum(all_dates >= OOF)),
        "clock_and_delivery_contract": clock_and_delivery_contract_doc(),
        "lookahead_elimination_contract": {
            "windows_parquet_0935_0936_features_used": False,
            "windows_parquet_0935_0936_quotes_used": False,
            "bar_0936_post_decision_neutral_vwap_only": True,
            "max_feature_available_at_le_09_35_00": True,
            "futures_1m_bar_at_09_35_00": "09:34 (avail=09:34:05)",
            "stock_rq1m_clock_basis": "E_clock_proxy",
            "pre_decision_spread_source": "stage0_425d_book_json_board_x_pool_x_cutoff",
        },
        "feature_summary": {
            "unrotated_szse344_count": 344,
            "causal_aux_feature_count": len(ARM1A_AUX_FEATURES),
            "total_feature_count": 344 + len(ARM1A_AUX_FEATURES),
            "causal_aux_feature_names": list(ARM1A_AUX_FEATURES),
        },
        "horizons": horizons_doc,
    }
    assert_zero_security_codes(doc)
    return doc, raw_reports_by_h, prior_matrices


def _read_linux_vm_hwm_mb() -> float | None:
    """读取当前进程在 Linux `/proc/self/status` 中的 VmHWM 峰值常驻内存（MiB），非 Linux 返回 None。"""
    status_p = Path("/proc/self/status")
    if not status_p.is_file():
        return None
    try:
        for line in status_p.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmHWM:"):
                parts = line.split()
                if len(parts) >= 2:
                    return round(float(parts[1]) / 1024.0, 2)
    except Exception:
        return None
    return None


def _release_heavy_tensors_post_extract(tensors: LoadedXsheMarketTensors) -> None:
    """Arm 1B 特征提取结束后释放仅用于特征构造的 3D/4D 张量与 szse344 原始矩阵。"""
    tensors.mu20_amt_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.sd20_amt_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.l2_inc = np.empty((0, 0, 0, 0), dtype=np.int32)
    tensors.szse344_by_day.clear()
    gc.collect()
    _malloc_trim()


def _release_remaining_tensors_pre_eval(tensors: LoadedXsheMarketTensors) -> None:
    """事件打包完成后、双锚评估启动前释放全部日内行情与 F5 查表大张量，保留 `days`/`oof_days`/`codes`。"""
    tensors.close_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.low_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.high_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.vol_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.amt_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.same_day_f5_sell_min = None
    tensors.same_day_f5_buy_min = None
    gc.collect()
    _malloc_trim()


def run_arm1b_fullday_multiclock_wakeup(
    tensors: LoadedXsheMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    book_depth: BookDepthTable,
    arm1a_priors: Mapping[tuple[str, str], np.ndarray],
    lgb_params: Mapping[str, Any],
    lgb_rounds: int,
    *,
    min_warmup_blocks: int = 2,
    clean_label_executor: ProcessPoolExecutor | None = None,
    board_by_board: bool | None = None,
    release_tensors: bool = False,
) -> tuple[dict[str, Any], dict[str, dict[str, DualAnchorReport]]]:
    """运行实验臂 Arm 1B（深市全天 16 截点 + 单股事前异常唤醒多源异构模型）。

    - B1 16 线程单遍矩阵化提取两板特征，R1-2 按 `grid_00..15` 与 `wake_00..15` 分桶隔离；
    - 全期大样本 (`> 3M` 行) 按板串行流式完成 `clean_label -> 边界预缓存与源缓冲释放 -> 8×2t LightGBM -> PAVA -> 仅对触发 OOF 解析并打包事件`，
      彻底消除双板 SHM 同驻、`<U10` 字符串矩阵与全量 `qf_oof_by_h` 缓存导致的峰值内存膨胀。
    """
    through_date = max(tensors.days)
    oof_dates = tensors.oof_days
    oof_set = set(oof_dates)
    n_days = len(tensors.days)

    morning_prior_net = 0.5 * (
        arm1a_priors[(PRIMARY_LEDGER_HORIZON, "buy")] - arm1a_priors[(PRIMARY_LEDGER_HORIZON, "sell")]
    )

    # B1: 12 线程并发按交易日单遍扫描 (n_sub, 240)，结束后立即 malloc_trim 归还线程临时 arena
    def _extract_day_1b(d_i: int) -> tuple[int, dict[str, dict[str, np.ndarray]]]:
        return d_i, extract_arm1b_day_candidates_fast(tensors, spread_table, d_i, morning_prior_net[d_i])

    if n_days >= 8:
        with ThreadPoolExecutor(max_workers=min(12, n_days)) as pool:
            day_results_1b = list(pool.map(_extract_day_1b, range(n_days)))
    else:
        day_results_1b = [_extract_day_1b(d_i) for d_i in range(n_days)]

    board_parts: dict[str, dict[str, list[np.ndarray]]] = {
        b: {"day_i": [], "code_j": [], "m_in": [], "is_wake": [], "x_f32": []}
        for b in XSHE_BOARDS
    }
    for d_i, day_out in day_results_1b:
        for b_str in XSHE_BOARDS:
            part = day_out[b_str]
            n_k = len(part["code_j"])
            if n_k:
                bp = board_parts[b_str]
                bp["day_i"].append(np.full(n_k, d_i, dtype=np.int32))
                bp["code_j"].append(part["code_j"])
                bp["m_in"].append(part["m_in"])
                bp["is_wake"].append(part["is_wake"])
                bp["x_f32"].append(part["x_f32"])
    del day_results_1b

    if release_tensors:
        _release_heavy_tensors_post_extract(tensors)

    row_stats = {
        "00": {"dev_grid_16": 0, "dev_wakeup": 0, "oof_grid_16": 0, "oof_wakeup": 0},
        "300": {"dev_grid_16": 0, "dev_wakeup": 0, "oof_grid_16": 0, "oof_wakeup": 0},
    }
    days_str_arr = np.asarray(tensors.days, dtype="<U10")
    total_1b_rows = sum(sum(len(a) for a in board_parts[b]["day_i"]) for b in XSHE_BOARDS)
    use_board_by_board = (total_1b_rows > 3_000_000) if board_by_board is None else bool(board_by_board)

    gain_share_primary: dict[str, dict[str, float]] = {}
    ic_by_h: dict[str, dict[str, Any]] = {h: {} for h in HORIZON_KEYS}
    event_parts_by_h: dict[str, list[dict[str, np.ndarray]]] = {h: [] for h in HORIZON_KEYS}

    def _prepare_board(b_str: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        bp = board_parts.pop(b_str)
        if not bp["day_i"]:
            return None
        b_day_i = np.concatenate(bp["day_i"])
        b_code_j = np.concatenate(bp["code_j"])
        b_m_in = np.concatenate(bp["m_in"])
        b_is_wake = np.concatenate(bp["is_wake"])
        b_x = np.vstack(bp["x_f32"])
        del bp

        b_dates = days_str_arr[b_day_i]
        b_oof_mask = b_dates >= OOF
        b_oof_idx = np.flatnonzero(b_oof_mask)
        row_stats[b_str]["dev_grid_16"] = int(np.sum(~b_is_wake))
        row_stats[b_str]["dev_wakeup"] = int(np.sum(b_is_wake))
        row_stats[b_str]["oof_grid_16"] = int(np.sum((~b_is_wake) & b_oof_mask))
        row_stats[b_str]["oof_wakeup"] = int(np.sum(b_is_wake & b_oof_mask))

        # R1-2: 固定 16 网格 ('grid_00'..'grid_15') 与异时刻唤醒 ('wake_00'..'wake_15') 严格分桶隔离
        b_bucket_id = _MIN_TO_GRID_POS[b_m_in] + np.where(b_is_wake, np.int16(16), np.int16(0))
        b_slot_keys = _BUCKET_SLOT_KEYS_ARR[b_bucket_id]
        b_ind_id = tensors.ind_code_idx[b_day_i, b_code_j]
        b_log_mcap = np.log10(1.0 + np.maximum(tensors.lag_mcap[b_day_i, b_code_j], 0.0))

        # B4 + 紧凑流式清洗：入场向量提取 1 次，退出向量按波次按需解析并在单波次结束后立即释放（零全量 qf 驻留）
        entry_cache = resolve_entry_vectors(tensors, spread_table, b_day_i, b_code_j, b_m_in)
        hs_prior = entry_cache["prior_half_spread_bp"]
        m_out_by_h = {h_key: _EXIT_MINUTE_LUT[h_key][b_m_in] for h_key in HORIZON_KEYS}

        def _resolve_h_on_demand(h_key: str) -> dict[str, np.ndarray]:
            return resolve_exit_and_f5_vectors(
                tensors,
                spread_table,
                b_day_i,
                b_code_j,
                b_m_in,
                m_out_by_h[h_key],
                entry_cache=entry_cache,
            )

        targets_b = _compute_board_clean_labels_shm(
            day_idx=b_day_i,
            ind_id=b_ind_id,
            log_mcap=b_log_mcap,
            bucket_id=b_bucket_id,
            days_tuple=tensors.days,
            ind_vocab_tuple=tensors.ind_vocab,
            entry_cache=entry_cache,
            qf_by_h=None,
            through_date=through_date,
            dates_shared=b_dates,
            slot_keys_shared=b_slot_keys,
            executor=clean_label_executor,
            m_out_by_h=m_out_by_h,
            compact=True,
            resolve_horizon_fn=_resolve_h_on_demand,
        )
        del m_out_by_h, entry_cache, b_slot_keys

        # R1-1: 基于整数 day_idx O(N) 构建月度折块，10 线程并发预缓存边界覆写后立刻释放重缓冲
        b_layout = build_board_section_layout(b_day_i, b_bucket_id, tensors.days, BUCKET_SLOT_KEYS)
        b_blocks = _folds_from_sorted_day_idx(b_day_i, tensors.days)
        all_fold_first_days = [blk[0][0] for blk in b_blocks]

        def _build_and_precache_idx(item: tuple[str, CleanLabelResult | _CompactCleanLabel]) -> tuple[str, CleanLabelFoldIndex]:
            t_name, lbl = item
            f_idx = CleanLabelFoldIndex(lbl, log_mcap=b_log_mcap, industry_codes=b_ind_id, layout=b_layout)
            f_idx.precache_and_release_source_arrays(all_fold_first_days)
            return t_name, f_idx

        with ThreadPoolExecutor(max_workers=min(10, max(1, len(targets_b)))) as idx_pool:
            fold_idx_b = dict(idx_pool.map(_build_and_precache_idx, targets_b.items()))

        day_i_oof = b_day_i[b_oof_idx].copy()
        code_j_oof = b_code_j[b_oof_idx].copy()
        m_in_oof = b_m_in[b_oof_idx].copy()
        is_wake_oof = b_is_wake[b_oof_idx].copy()
        day_slices_b = {d: sl for blk in b_blocks for d, sl in blk if d in oof_set}
        del b_layout, b_log_mcap, b_ind_id, b_bucket_id, b_day_i, b_code_j, b_m_in, b_is_wake, b_oof_mask
        _malloc_trim()

        job_b: dict[str, Any] = {
            "dates": b_dates,
            "blocks": b_blocks,
            "x_mat": b_x,
            "targets": targets_b,
            "fold_indices": fold_idx_b,
        }
        state_b: dict[str, Any] = {
            "dates": b_dates,
            "blocks": b_blocks,
            "oof_idx": b_oof_idx,
            "day_i_oof": day_i_oof,
            "code_j_oof": code_j_oof,
            "m_in_oof": m_in_oof,
            "is_wake_oof": is_wake_oof,
            "hs_prior": hs_prior,
            "targets": targets_b,
            "fold_indices": fold_idx_b,
            "day_slices": day_slices_b,
        }
        return job_b, state_b

    def _finalize_board(
        b_str: str,
        st: dict[str, Any],
        preds_b: dict[str, np.ndarray],
        gains_b: dict[str, np.ndarray],
    ) -> None:
        for s in SIDES:
            g_vec = gains_b[f"{PRIMARY_LEDGER_HORIZON}__{s}"]
            g_tot = float(np.sum(g_vec))
            gain_share_primary[f"{b_str}_{s}"] = {
                fname: float(val / g_tot) if g_tot > 0 else 0.0
                for fname, val in zip(ARM1B_FEATURES, g_vec)
            }

        pava_jobs = [(h_key, s) for h_key in HORIZON_KEYS for s in SIDES]
        net_edge_oof_b: dict[tuple[str, str], np.ndarray] = {}

        def _pava_and_ic_one(item: tuple[str, str]) -> tuple[str, str, np.ndarray, dict[str, Any]]:
            h_key, s = item
            t_name = f"{h_key}__{s}"
            lbl = st["targets"][t_name]
            raw_s = preds_b[t_name]
            _, net_e = calibrate_online_pava_and_net_edge(
                st["dates"],
                None,
                raw_s,
                lbl.residual_bp,
                st["hs_prior"],
                fold_index=st["fold_indices"][t_name],
                blocks=st["blocks"],
            )
            ic_st = compute_oof_daily_rank_ic_hac(
                st["dates"],
                oof_dates,
                raw_s,
                lbl.residual_bp,
                day_slices=st["day_slices"],
            )
            return h_key, s, net_e[st["oof_idx"]], ic_st

        with ThreadPoolExecutor(max_workers=min(10, len(pava_jobs))) as pava_pool:
            for h_key, s, net_e_oof, ic_st in pava_pool.map(_pava_and_ic_one, pava_jobs):
                net_edge_oof_b[(h_key, s)] = net_e_oof
                ic_by_h[h_key][f"{b_str}_{s}"] = ic_st

        st.pop("targets", None)
        st.pop("fold_indices", None)
        st.pop("hs_prior", None)
        st.pop("dates", None)
        st.pop("day_slices", None)
        preds_b.clear()

        # 仅对 PAVA 净边际 > 0 的折外触发并集解析盘口、F5 与 20 日 3m 流动性中位数（省去 80% 无关行内存）
        n_oof_b = len(st["day_i_oof"])
        any_trig = np.zeros(n_oof_b, dtype=bool)
        for h_key in HORIZON_KEYS:
            for s in SIDES:
                ne = net_edge_oof_b[(h_key, s)]
                any_trig |= np.isfinite(ne) & (ne > 0.0)
        trig_rel = np.flatnonzero(any_trig)

        if not len(trig_rel):
            empty_cols = {name: np.empty(0, dtype=dt) for name, dt in _EVENT_ARRAY_SPECS}
            for h_key in HORIZON_KEYS:
                event_parts_by_h[h_key].append(empty_cols)
            st.clear()
            gc.collect()
            return

        d_trig = st["day_i_oof"][trig_rel]
        c_trig = st["code_j_oof"][trig_rel]
        m_trig = st["m_in_oof"][trig_rel]
        w_trig = st["is_wake_oof"][trig_rel]
        st.clear()

        entry_trig = resolve_entry_vectors(tensors, spread_table, d_trig, c_trig, m_trig)
        liq_trig = compute_prior_20d_3m_turnover_median_for_events(
            tensors.amt_1m, tensors.lag_amount, d_trig, c_trig, m_trig
        )

        def _pack_h_trig(h_key: str) -> tuple[str, dict[str, np.ndarray]]:
            m_out_t = _EXIT_MINUTE_LUT[h_key][m_trig]
            qf_t = resolve_exit_and_f5_vectors(
                tensors, spread_table, d_trig, c_trig, m_trig, m_out_t, entry_cache=entry_trig
            )
            arrs = _pack_events_arrays_for_block(
                tensors=tensors,
                oof_set=oof_set,
                day_idx=d_trig,
                code_idx=c_trig,
                m_in_arr=m_trig,
                m_out_arr=m_out_t,
                qf=qf_t,
                net_edge_buy=net_edge_oof_b[(h_key, "buy")][trig_rel],
                net_edge_sell=net_edge_oof_b[(h_key, "sell")][trig_rel],
                is_wakeup_arr=w_trig,
                precomputed_liq=liq_trig,
            )
            return h_key, arrs

        with ThreadPoolExecutor(max_workers=len(HORIZON_KEYS)) as pack_pool:
            for h_key, arrs in pack_pool.map(_pack_h_trig, HORIZON_KEYS):
                event_parts_by_h[h_key].append(arrs)

        del entry_trig, liq_trig, d_trig, c_trig, m_trig, w_trig, net_edge_oof_b
        if use_board_by_board:
            gc.collect()
        _malloc_trim()

    if use_board_by_board:
        for b_str in XSHE_BOARDS:
            prep = _prepare_board(b_str)
            if prep is None:
                continue
            job_b, state_b = prep
            preds_map, gains_map = fit_multi_board_monthly_expanding_oof(
                {b_str: job_b},
                lgb_params,
                lgb_rounds,
                min_warmup_blocks=min_warmup_blocks,
                executor=clean_label_executor,
                free_inputs_after_shm=True,
            )
            del job_b
            _finalize_board(b_str, state_b, preds_map.pop(b_str), gains_map.pop(b_str))
            del preds_map, gains_map
            gc.collect()
            _malloc_trim()
    else:
        board_jobs_1b: dict[str, dict[str, Any]] = {}
        board_state_1b: dict[str, dict[str, Any]] = {}
        for b_str in XSHE_BOARDS:
            prep = _prepare_board(b_str)
            if prep is None:
                continue
            board_jobs_1b[b_str], board_state_1b[b_str] = prep

        preds_by_board_1b, gains_by_board_1b = fit_multi_board_monthly_expanding_oof(
            board_jobs_1b,
            lgb_params,
            lgb_rounds,
            min_warmup_blocks=min_warmup_blocks,
            executor=clean_label_executor,
            free_inputs_after_shm=True,
        )
        del board_jobs_1b

        # 小样本双板同时收尾：并发执行两板 PAVA/RankIC 与事件打包，最后严格按 ("00", "300") 保序拼接
        per_board_packed: dict[str, dict[str, dict[str, np.ndarray]]] = {}

        def _finalize_joint_one(b_str: str) -> None:
            st = board_state_1b[b_str]
            preds_b = preds_by_board_1b[b_str]
            gains_b = gains_by_board_1b[b_str]
            for s in SIDES:
                g_vec = gains_b[f"{PRIMARY_LEDGER_HORIZON}__{s}"]
                g_tot = float(np.sum(g_vec))
                gain_share_primary[f"{b_str}_{s}"] = {
                    fname: float(val / g_tot) if g_tot > 0 else 0.0
                    for fname, val in zip(ARM1B_FEATURES, g_vec)
                }
            pava_jobs = [(h_key, s) for h_key in HORIZON_KEYS for s in SIDES]
            net_edge_oof_b: dict[tuple[str, str], np.ndarray] = {}

            def _pava_one(item: tuple[str, str]) -> tuple[str, str, np.ndarray, dict[str, Any]]:
                h_key, s = item
                t_name = f"{h_key}__{s}"
                lbl = st["targets"][t_name]
                raw_s = preds_b[t_name]
                _, net_e = calibrate_online_pava_and_net_edge(
                    st["dates"], None, raw_s, lbl.residual_bp, st["hs_prior"],
                    fold_index=st["fold_indices"][t_name], blocks=st["blocks"],
                )
                ic_st = compute_oof_daily_rank_ic_hac(
                    st["dates"], oof_dates, raw_s, lbl.residual_bp, day_slices=st["day_slices"],
                )
                return h_key, s, net_e[st["oof_idx"]], ic_st

            with ThreadPoolExecutor(max_workers=8) as p_pool:
                for h_key, s, net_e_oof, ic_st in p_pool.map(_pava_one, pava_jobs):
                    net_edge_oof_b[(h_key, s)] = net_e_oof
                    ic_by_h[h_key][f"{b_str}_{s}"] = ic_st

            n_oof_b = len(st["day_i_oof"])
            any_trig = np.zeros(n_oof_b, dtype=bool)
            for h_key in HORIZON_KEYS:
                for s in SIDES:
                    ne = net_edge_oof_b[(h_key, s)]
                    any_trig |= np.isfinite(ne) & (ne > 0.0)
            trig_rel = np.flatnonzero(any_trig)
            if not len(trig_rel):
                per_board_packed[b_str] = {
                    h_key: {name: np.empty(0, dtype=dt) for name, dt in _EVENT_ARRAY_SPECS}
                    for h_key in HORIZON_KEYS
                }
                return

            d_trig = st["day_i_oof"][trig_rel]
            c_trig = st["code_j_oof"][trig_rel]
            m_trig = st["m_in_oof"][trig_rel]
            w_trig = st["is_wake_oof"][trig_rel]
            entry_trig = resolve_entry_vectors(tensors, spread_table, d_trig, c_trig, m_trig)
            liq_trig = compute_prior_20d_3m_turnover_median_for_events(
                tensors.amt_1m, tensors.lag_amount, d_trig, c_trig, m_trig
            )

            def _pack_one(h_key: str) -> tuple[str, dict[str, np.ndarray]]:
                m_out_t = _EXIT_MINUTE_LUT[h_key][m_trig]
                qf_t = resolve_exit_and_f5_vectors(
                    tensors, spread_table, d_trig, c_trig, m_trig, m_out_t, entry_cache=entry_trig
                )
                return h_key, _pack_events_arrays_for_block(
                    tensors=tensors, oof_set=oof_set, day_idx=d_trig, code_idx=c_trig,
                    m_in_arr=m_trig, m_out_arr=m_out_t, qf=qf_t,
                    net_edge_buy=net_edge_oof_b[(h_key, "buy")][trig_rel],
                    net_edge_sell=net_edge_oof_b[(h_key, "sell")][trig_rel],
                    is_wakeup_arr=w_trig, precomputed_liq=liq_trig,
                )

            with ThreadPoolExecutor(max_workers=len(HORIZON_KEYS)) as pk_pool:
                per_board_packed[b_str] = dict(pk_pool.map(_pack_one, HORIZON_KEYS))

        active_boards = [b for b in XSHE_BOARDS if b in board_state_1b]
        with ThreadPoolExecutor(max_workers=max(1, len(active_boards))) as fin_pool:
            list(fin_pool.map(_finalize_joint_one, active_boards))
        for b_str in active_boards:
            for h_key in HORIZON_KEYS:
                event_parts_by_h[h_key].append(per_board_packed[b_str][h_key])
        del per_board_packed, board_state_1b, preds_by_board_1b, gains_by_board_1b
        _malloc_trim()

    event_arrays_by_h = {h_key: _concat_event_array_dicts(event_parts_by_h[h_key]) for h_key in HORIZON_KEYS}
    del event_parts_by_h

    if release_tensors:
        _release_remaining_tensors_pre_eval(tensors)

    # B5: 16 核内存有界 SharedMemory 零 Pickle 并行执行 5 个持有期全部分片双锚点评估
    horizons_doc, raw_reports_by_h = _evaluate_horizons_shm_parallel(
        event_arrays_by_h,
        days_tuple=tensors.days,
        codes_tuple=tensors.codes,
        oof_dates=oof_dates,
        book_depth=book_depth,
        through_date=through_date,
        include_session_slices=True,
        executor=clean_label_executor,
    )
    del event_arrays_by_h
    gc.collect()
    for h_key in HORIZON_KEYS:
        horizons_doc[h_key]["horizon_label"] = ARM1B_HORIZON_DISPLAY[h_key]
        horizons_doc[h_key]["oof_cross_sectional_rank_ic"] = ic_by_h[h_key]

    doc = {
        "schema": "t0fp.wave1_xshe.arm1b_fullday.v1",
        "arm_id": "arm1b_xshe_fullday_16cutoffs_plus_wakeup",
        "wave_id": "wave1_xshe_fullday_v1",
        "hypothesis_family": "fullday_multiclock_wakeup_cross_asset",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "market": "XSHE",
        "boards": list(XSHE_BOARDS),
        "max_date": through_date,
        "dev_days": n_days,
        "oof_days": len(oof_dates),
        "oof_start_date": oof_dates[0],
        "oof_end_date": oof_dates[-1],
        "clock_and_delivery_contract": clock_and_delivery_contract_doc(),
        "decision_grid_and_wakeup_summary": {
            "grid_cutoffs": list(GRID_16_LABELS),
            "grid_bucket_keys": list(GRID_16_SLOT_KEYS),
            "wakeup_bucket_keys": list(WAKE_16_SLOT_KEYS),
            "wakeup_z_threshold": WAKEUP_Z_THRESHOLD,
            "wakeup_abs_ret_bp_threshold": WAKEUP_ABS_RET_BP_THRESHOLD,
            "morning_prior_decay_tau_minutes": MORNING_PRIOR_DECAY_TAU_MIN,
            "candidate_rows_by_board": row_stats,
        },
        "feature_summary": {
            "feature_count": len(ARM1B_FEATURES),
            "feature_names": list(ARM1B_FEATURES),
            "primary_horizon_gain_importance": gain_share_primary,
        },
        "horizons": horizons_doc,
    }
    assert_zero_security_codes(doc)
    return doc, raw_reports_by_h


def build_paired_delta_and_attribution(
    arm1a_raw: Mapping[str, Mapping[str, DualAnchorReport]],
    arm1b_raw: Mapping[str, Mapping[str, DualAnchorReport]],
    arm1b_doc: Mapping[str, Any],
) -> dict[str, Any]:
    """调用冻结 `eval_kernel.compare_dual_anchor_reports` 计算 Arm 1B 相对 Arm 1A 的按日聚类配对 HAC(lag=5) 净增益与多维归因。"""
    if PRIMARY_LEDGER_HORIZON != "session_end":
        raise RuntimeError(f"深市主台账持有期必须冻结为 'session_end'，当前为 {PRIMARY_LEDGER_HORIZON!r}")

    by_horizon: dict[str, Any] = {}

    for h_key in HORIZON_KEYS:
        r1a = arm1a_raw[h_key]
        r1b = arm1b_raw[h_key]

        comp_unit = compare_dual_anchor_reports(r1a["stage2_unit"], r1b["stage2_unit"])
        comp_100k = compare_dual_anchor_reports(r1a["stage3_100k_compromise"], r1b["stage3_100k_compromise"])
        comp_100k["trade_weighted_daily_net_bp_delta"] = {
            "neutral_vwap": paired_daily_hac(
                r1a["stage3_100k_compromise"].oof_dates,
                r1a["stage3_100k_compromise"].neutral_vwap.daily_net_bp,
                r1b["stage3_100k_compromise"].neutral_vwap.daily_net_bp,
            ),
            "pessimistic_touch": paired_daily_hac(
                r1a["stage3_100k_compromise"].oof_dates,
                r1a["stage3_100k_compromise"].pessimistic_touch.daily_net_bp,
                r1b["stage3_100k_compromise"].pessimistic_touch.daily_net_bp,
            ),
        }

        by_board = {
            b: {
                mode: compare_dual_anchor_reports(r1a[f"board_{b}_{mode}"], r1b[f"board_{b}_{mode}"])
                for mode in ("stage2_unit", "stage3_100k_compromise")
            }
            for b in XSHE_BOARDS
        }
        by_side = {
            s: {
                mode: compare_dual_anchor_reports(r1a[f"side_{s}_{mode}"], r1b[f"side_{s}_{mode}"])
                for mode in ("stage2_unit", "stage3_100k_compromise")
            }
            for s in SIDES
        }
        by_cell = {
            f"{b}_{s}": {
                mode: compare_dual_anchor_reports(r1a[f"cell_{b}_{s}_{mode}"], r1b[f"cell_{b}_{s}_{mode}"])
                for mode in ("stage2_unit", "stage3_100k_compromise")
            }
            for b in XSHE_BOARDS
            for s in SIDES
        }
        wakeup_vs_grid_only = {
            mode: compare_dual_anchor_reports(r1b[f"slice_grid_16_only_{mode}"], r1b[mode])
            for mode in ("stage2_unit", "stage3_100k_compromise")
        }

        by_horizon[h_key] = {
            "arm1a_horizon_label": ARM1A_HORIZON_DISPLAY[h_key],
            "arm1b_horizon_label": ARM1B_HORIZON_DISPLAY[h_key],
            "stage2_unit": comp_unit,
            "stage3_100k_compromise": comp_100k,
            "by_board": by_board,
            "by_side": by_side,
            "by_board_x_side": by_cell,
            "wakeup_incremental_over_grid16": wakeup_vs_grid_only,
            "arm1b_intraday_session_slices": arm1b_doc["horizons"][h_key]["session_and_trigger_slices"],
        }

    primary_oof_days = arm1a_raw[PRIMARY_LEDGER_HORIZON]["stage2_unit"].oof_dates
    doc = {
        "schema": "t0fp.wave1_xshe.paired_delta_attribution.v1",
        "wave_id": "wave1_xshe_fullday_v1",
        "hypothesis_family": "fullday_multiclock_wakeup_cross_asset",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "market": "XSHE",
        "max_date": max(primary_oof_days),
        "oof_days": len(primary_oof_days),
        "clock_and_delivery_contract": clock_and_delivery_contract_doc(),
        "primary_horizon_for_ledger": PRIMARY_LEDGER_HORIZON,
        "primary_position_mode_for_ledger": "stage2_unit",
        "primary_stage2_unit_delta": by_horizon[PRIMARY_LEDGER_HORIZON]["stage2_unit"],
        "primary_stage3_100k_compromise_delta": by_horizon[PRIMARY_LEDGER_HORIZON]["stage3_100k_compromise"],
        "by_horizon": by_horizon,
    }
    assert_zero_security_codes(doc)
    return doc


def execute_wave1_xshe_pipeline(
    *,
    request: Mapping[str, Any],
    out_dir: Path,
    mode: str = "full",
) -> dict[str, Any]:
    """执行深市 XSHE 波次 1 速度门预检 (`mode='pilot_gate'`) 或全开发期实证 (`mode='full'`)。"""
    t0 = time.perf_counter()
    _limit_blas_threads()
    if PRIMARY_LEDGER_HORIZON != "session_end":
        raise RuntimeError(f"深市主台账持有期必须固定为 'session_end'，当前为 {PRIMARY_LEDGER_HORIZON!r}")

    book_path = Path(request["book_json_path"])
    spec_path = Path(request["wave_spec_path"])
    catalog_manifest_path = Path(request["catalog_manifest_path"])
    base_ledger_path = Path(request["base_trial_ledger_path"])

    identities = assert_frozen_identities(
        book_path,
        enforce_book_sha=bool(request.get("enforce_frozen_book_sha", True)),
    )

    # 1) 启动前校验台账熔断状态与 wave1_xshe_spec.json（严禁 unlink 任何已有台账）
    out_dir.mkdir(parents=True, exist_ok=True)
    if mode == "full":
        working_ledger_path = out_dir / "trial_ledger.json"
        if working_ledger_path.exists():
            raise FileExistsError(f"目标输出目录已存在台账 {working_ledger_path}，禁止覆盖或 unlink")
        shutil.copyfile(base_ledger_path, working_ledger_path)
        ledger = TrialLedger(working_ledger_path, market="XSHE")
    else:
        # pilot_gate 仅以只读方式核验基准台账，不复制也不删除台账
        ledger = TrialLedger(base_ledger_path, market="XSHE")

    if ledger.trial_count != 3:
        raise ValueError(f"启动前深市 trial_ledger.json trial_count 必须为 3，当前为 {ledger.trial_count}")

    spec: WaveSpec = load_and_validate_wave_spec(
        spec_path,
        min_expected_trials=ledger.trial_count,
        tripped_families=ledger.tripped_families,
    )
    if list(spec.features_added) != list(ARM1B_FEATURES[: len(spec.features_added)]):
        raise ValueError("Arm 1B 特征表与 wave1_xshe_spec.json features_added 未逐项对齐")

    book_doc = json.loads(book_path.read_text(encoding="utf-8"))
    book_depth = BookDepthTable.from_stage0_book_json(book_doc)
    spread_table = Stage0HalfSpreadTable.from_stage0_book_json(book_doc)
    catalog = DevSealedCatalog(max_date=DEV_MAX_DATE, manifest_path=catalog_manifest_path)

    # 注册 SIGTERM 优雅退出处理，确保收尾 finally 中的 SharedMemory close/unlink 必执行
    prev_sigterm = None
    if hasattr(signal, "SIGTERM"):
        def _on_sigterm(_signum: int, _frame: Any) -> None:
            raise SystemExit(143)
        try:
            prev_sigterm = signal.signal(signal.SIGTERM, _on_sigterm)
        except Exception:
            prev_sigterm = None

    # B3: 在分配任何大张量及调用 LightGBM/OpenMP 前创建多进程池并强制预 fork 满全部 16 工兵（杜绝懒 fork COW 继承大张量）
    n_pool_workers = min(16, os.cpu_count() or 4)
    clean_pool = (
        ProcessPoolExecutor(
            max_workers=n_pool_workers,
            mp_context=mp.get_context("fork"),
            initializer=_limit_blas_threads,
        )
        if os.name == "posix"
        else None
    )
    if clean_pool is not None:
        _prefork_pool_workers(clean_pool, n_pool_workers)

    try:
        t_io_start = time.perf_counter()
        tensors, io_breakdown = load_xshe_signed_market_tensors(
            request,
            out_dir / "_scratch",
            catalog=catalog,
            pilot_only=(mode == "pilot_gate"),
        )
        io_seconds = time.perf_counter() - t_io_start

        # 2) 在 3 个分层代表日跨时段运行 assert_causal_invariance 未来截断差 == 0 与 1-tick 投毒负控自检
        t_causal_start = time.perf_counter()
        causal_proof = run_three_day_causal_invariance_suite(tensors, spread_table, pilot_days=PILOT)
        causal_proof["frozen_identities"] = identities
        causal_proof["wave_spec_validation"] = {
            "wave_id": spec.wave_id,
            "hypothesis_family": spec.hypothesis_family,
            "market": spec.market,
            "boards": list(spec.boards),
            "inherited_trial_count": spec.inherited_trial_count,
            "passed": True,
        }
        assert_zero_security_codes(causal_proof)
        causal_seconds = time.perf_counter() - t_causal_start

        base_params = dict(request["parameters"])
        base_params["num_threads"] = int(base_params.get("num_threads", 16))
        base_params["force_col_wise"] = True
        arm1a_rounds = int(request.get("arm1a_rounds", request.get("rounds", 110)))
        arm1b_params = dict(
            base_params,
            learning_rate=float(request.get("arm1b_learning_rate", base_params.get("learning_rate", 0.08))),
            feature_fraction=float(request.get("arm1b_feature_fraction", base_params.get("feature_fraction", 0.85))),
            min_data_in_leaf=int(request.get("arm1b_min_data_in_leaf", 500)),
            num_threads=int(base_params["num_threads"]),
            force_col_wise=True,
        )
        arm1b_rounds = int(request.get("arm1b_rounds", 90))

        t_1a_start = time.perf_counter()
        arm1a_doc, arm1a_raw, arm1a_priors = run_arm1a_clean_0935_baseline(
            tensors,
            spread_table,
            book_depth,
            base_params,
            arm1a_rounds,
            min_warmup_blocks=1,
            executor=clean_pool,
        )
        arm1a_doc["frozen_identities"] = identities
        arm1a_seconds = time.perf_counter() - t_1a_start

        # Arm 1B 仅使用 szse344_by_day 中的证券下标，立刻释放 344 维原始 float32 矩阵 (-1.7 GB)
        for d_k in list(tensors.szse344_by_day.keys()):
            c_idx_k, _ = tensors.szse344_by_day[d_k]
            tensors.szse344_by_day[d_k] = (c_idx_k, np.empty((0, 0), dtype=np.float32))
        gc.collect()
        _malloc_trim()

        t_1b_start = time.perf_counter()
        arm1b_doc, arm1b_raw = run_arm1b_fullday_multiclock_wakeup(
            tensors,
            spread_table,
            book_depth,
            arm1a_priors,
            arm1b_params,
            arm1b_rounds,
            min_warmup_blocks=2,
            clean_label_executor=clean_pool,
            release_tensors=True,
        )
        arm1b_doc["frozen_identities"] = identities
        arm1b_seconds = time.perf_counter() - t_1b_start
        del arm1a_priors
        gc.collect()
    finally:
        if clean_pool is not None:
            clean_pool.shutdown(wait=True)
        if prev_sigterm is not None and hasattr(signal, "SIGTERM"):
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except Exception:
                pass
        shutil.rmtree(out_dir / "_scratch", ignore_errors=True)

    parent_vm_hwm_mb = _read_linux_vm_hwm_mb()
    if mode == "pilot_gate":
        scale_days = 425.0 / max(1, len(tensors.days))
        proj_io_s = (
            io_breakdown["fixed_meta_and_factors_seconds"] * 1.5
            + (io_breakdown["intraday_bars_and_l2_seconds"] + io_breakdown["post_tensor_prep_seconds"]) * scale_days
        )
        proj_compute_s = (arm1a_seconds + arm1b_seconds) * scale_days
        proj_seconds = proj_io_s + causal_seconds + proj_compute_s
        req_ceiling = float(request.get("speed_gate_ceiling_seconds", DEFAULT_SPEED_GATE_CEILING_SECONDS))
        ceiling = min(req_ceiling, DEFAULT_SPEED_GATE_CEILING_SECONDS)
        gate_doc = {
            "schema": "t0fp.wave1_xshe.speed_gate.v1",
            "mode": "pilot_gate",
            "kernel_sha256": eval_kernel_sha256(),
            "database_queries": 0,
            "sampled_dev_days": len(tensors.days),
            "sampled_oof_days": len(tensors.oof_days),
            "io_seconds": round(io_seconds, 3),
            "io_breakdown": {k: round(v, 3) for k, v in io_breakdown.items()},
            "causal_invariance_3day_seconds": round(causal_seconds, 3),
            "arm1a_sample_seconds": round(arm1a_seconds, 3),
            "arm1b_sample_seconds": round(arm1b_seconds, 3),
            "elapsed_wall_seconds": round(time.perf_counter() - t0, 3),
            "projected_full_425d_seconds": round(proj_seconds, 3),
            "speed_gate_ceiling_seconds": ceiling,
            "parent_vm_hwm_mb": parent_vm_hwm_mb,
            "pool_workers": n_pool_workers if os.name == "posix" else 1,
            "clock_and_delivery_contract": clock_and_delivery_contract_doc(),
            "causal_invariance_passed": True,
            "passed": bool(proj_seconds <= ceiling),
        }
        assert_zero_security_codes(gate_doc)
        _write_pretty_json(out_dir / "speed_gate_pilot.json", gate_doc)
        _write_pretty_json(out_dir / "causal_invariance_proof.json", causal_proof)
        if not gate_doc["passed"]:
            raise RuntimeError(
                f"波次 1 工程速度门未通过: 外推全期 {proj_seconds:.1f}s > 上限 {ceiling:.1f}s"
            )
        return {k: v for k, v in gate_doc.items() if k != "mode"}

    if len(tensors.days) != 425 or len(tensors.oof_days) != 308 or max(tensors.days) != DEV_MAX_DATE:
        raise RuntimeError(
            f"正式运行日历分母不符: dev_days={len(tensors.days)}, oof_days={len(tensors.oof_days)}, max={max(tensors.days)}"
        )

    paired_doc = build_paired_delta_and_attribution(arm1a_raw, arm1b_raw, arm1b_doc)
    paired_doc["frozen_identities"] = identities
    paired_doc["runtime_profile"] = {
        "io_seconds": round(io_seconds, 3),
        "causal_invariance_seconds": round(causal_seconds, 3),
        "arm1a_seconds": round(arm1a_seconds, 3),
        "arm1b_seconds": round(arm1b_seconds, 3),
        "total_wall_seconds": round(time.perf_counter() - t0, 3),
        "parent_vm_hwm_mb": parent_vm_hwm_mb,
    }
    assert_zero_security_codes(paired_doc)

    # 3) 更新 trial_ledger.json (3 -> 4)，主台账固定 horizon='session_end'、position_mode='stage2_unit'
    prim_delta = paired_doc["primary_stage2_unit_delta"]
    ledger.record_wave(
        wave_id=spec.wave_id or "wave1_xshe_fullday_v1",
        hypothesis_family=spec.hypothesis_family,
        neutral_hac=prim_delta["neutral_vwap_delta"],
        pessimistic_hac=prim_delta["pessimistic_touch_delta"],
    )
    if ledger.trial_count != 4:
        raise RuntimeError(f"trial_ledger 更新后 trial_count 应为 4，实际为 {ledger.trial_count}")

    _write_pretty_json(out_dir / "causal_invariance_proof.json", causal_proof)
    _write_pretty_json(out_dir / "arm1a_baseline.json", arm1a_doc)
    _write_pretty_json(out_dir / "arm1b_fullday.json", arm1b_doc)
    _write_pretty_json(out_dir / "paired_delta_attribution.json", paired_doc)

    for fname in (
        "causal_invariance_proof.json",
        "arm1a_baseline.json",
        "arm1b_fullday.json",
        "paired_delta_attribution.json",
        "trial_ledger.json",
    ):
        loaded = json.loads((out_dir / fname).read_text(encoding="utf-8"))
        assert_zero_security_codes(loaded)

    return {
        "passed": True,
        "database_queries": 0,
        "max_date": DEV_MAX_DATE,
        "oof_days": 308,
        "primary_ledger_horizon": PRIMARY_LEDGER_HORIZON,
        "trial_count": ledger.trial_count,
        "wall_seconds": round(time.perf_counter() - t0, 3),
    }


def _write_pretty_json(path: Path, payload: Mapping[str, Any]) -> None:
    assert_zero_security_codes(payload)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)
    if sha256(path.read_bytes()).hexdigest() != sha256(raw).hexdigest():
        raise RuntimeError(f"{path} 落盘回读 SHA-256 校验不一致")
