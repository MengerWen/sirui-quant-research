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


def reclaim_worker_memory():
    started = perf_counter()
    before = _resident_bytes()
    collected = gc.collect()
    _release_arrow()
    trimmed = _trim_allocator()
    return dict(resident_before_bytes=before, resident_after_bytes=_resident_bytes(),
        collected_objects=collected, malloc_trim_result=trimmed,
        reclaim_seconds=perf_counter()-started)
