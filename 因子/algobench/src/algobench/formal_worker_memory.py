"""归还股票任务结束后分配器仍保留的空闲页。"""

import ctypes
import gc
import os
from pathlib import Path
from time import perf_counter


def _resident_bytes():
    try:
        return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, AttributeError, ValueError):
        return None


def _release_arrow():
    import pyarrow as pa
    pa.default_memory_pool().release_unused()


def _trim_allocator():
    # 与既有开发面板的回收方式一致；非 glibc 平台保留原分配器行为。
    if os.name != "posix":
        return 0
    try:
        trim = ctypes.CDLL(None).malloc_trim
    except (AttributeError, OSError):
        return 0
    trim.argtypes = [ctypes.c_size_t]
    trim.restype = ctypes.c_int
    return int(trim(0))


def freeze_shared_runtime():
    """派发业务数据前冻结常驻对象；后续股票对象仍由正常 GC 管理。"""
    started = perf_counter()
    gc.collect()
    gc.freeze()
    return dict(frozen_core_objects=gc.get_freeze_count(), core_freeze_seconds=perf_counter()-started)


def reclaim_worker_memory(*, minimum_resident_bytes=0):
    if minimum_resident_bytes < 0:
        raise ValueError("worker reclaim threshold must be nonnegative")
    started = perf_counter()
    before = _resident_bytes()
    if before is not None and before < minimum_resident_bytes:
        return dict(resident_before_bytes=before, resident_after_bytes=before,
            collected_objects=0, malloc_trim_result=0, reclaimed=False,
            reclaim_seconds=perf_counter()-started)
    collected = gc.collect()
    _release_arrow()
    trimmed = _trim_allocator()
    return dict(resident_before_bytes=before, resident_after_bytes=_resident_bytes(),
        collected_objects=collected, malloc_trim_result=trimmed, reclaimed=True,
        reclaim_seconds=perf_counter()-started)
