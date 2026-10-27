"""归还股票任务结束后分配器仍保留的空闲页。"""

import ctypes
import gc
import mmap
import os
from pathlib import Path
from time import perf_counter

_WORKER_DAYS = set()
_WORKER_STOCKS = 0


def begin_worker_stock(day):
    global _WORKER_STOCKS
    _WORKER_STOCKS += 1
    first = day not in _WORKER_DAYS
    _WORKER_DAYS.add(day)
    return dict(pid=os.getpid(), first_stock_for_worker=_WORKER_STOCKS == 1,
        first_stock_for_date=first, stock_ordinal=_WORKER_STOCKS,
        allocator_reclaim_attempted=False, allocator_reclaimed=False)


class SharedByteBudget:
    """同一 fork 工作池内的原子内存准入，只登记实际保留的字节。"""

    def __init__(self, maximum_bytes, context):
        if type(maximum_bytes) is not int or maximum_bytes <= 0:
            raise ValueError('shared byte budget requires a positive integer')
        self.maximum_bytes = maximum_bytes
        self.used = context.Value('Q', 0)
        self.peak = context.Value('Q', 0)

    def reserve(self, size):
        if type(size) is not int or size < 0:
            raise ValueError('shared byte reservation requires nonnegative bytes')
        with self.used.get_lock():
            if self.used.value + size > self.maximum_bytes:
                return False
            self.used.value += size
            self.peak.value = max(self.peak.value, self.used.value)
            return True

    def release(self, size):
        with self.used.get_lock():
            if size < 0 or size > self.used.value:
                raise ValueError('shared byte release exceeds committed bytes')
            self.used.value -= size


class AnonymousByteArena:
    """fork 工作进程共享的有界匿名内存；封口后只读，没有文件系统路径。"""

    def __init__(self, maximum_bytes, context):
        if type(maximum_bytes) is not int or not 0 < maximum_bytes <= 16*1024**3:
            raise ValueError('anonymous byte arena requires a positive limit within sixteen GiB')
        if not hasattr(os,'memfd_create') or context.get_start_method()!='fork':
            raise RuntimeError('anonymous byte arena requires Linux memfd and fork')
        self.maximum_bytes, self.sealed = maximum_bytes,False
        self.fd, self.buffer = None,None
        try:
            self.fd=os.memfd_create('sirui-public-input',os.MFD_CLOEXEC|os.MFD_ALLOW_SEALING)
            os.ftruncate(self.fd,maximum_bytes)
            self.buffer=mmap.mmap(self.fd,maximum_bytes,flags=mmap.MAP_SHARED,
                prot=mmap.PROT_READ|mmap.PROT_WRITE)
            self.position=context.Value('Q',0)
        except BaseException:
            self.close()
            raise

    def put(self, payload):
        if self.sealed:
            raise RuntimeError('anonymous byte arena is sealed')
        size=len(payload)
        if not size:
            raise ValueError('anonymous byte arena requires nonempty payloads')
        with self.position.get_lock():
            offset=(self.position.value+63)//64*64
            if offset+size>self.maximum_bytes:
                return None
            self.position.value=offset+size
        self.buffer[offset:offset+size]=payload
        return offset,size

    def seal(self):
        import fcntl
        self.buffer.close()
        fcntl.fcntl(self.fd,fcntl.F_ADD_SEALS,fcntl.F_SEAL_WRITE|fcntl.F_SEAL_GROW|
            fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_SEAL)
        self.buffer=mmap.mmap(self.fd,self.maximum_bytes,flags=mmap.MAP_SHARED,prot=mmap.PROT_READ)
        self.sealed=True

    def view(self, offset, size):
        if not self.sealed:
            raise RuntimeError('anonymous byte arena requires a sealed reader')
        if type(offset) is not int or type(size) is not int or offset<0 or size<=0 or offset+size>self.position.value:
            raise ValueError('anonymous byte arena view exceeds committed bytes')
        return memoryview(self.buffer)[offset:offset+size]

    def close(self):
        if self.buffer is not None and not self.buffer.closed:
            self.buffer.close()
        if self.fd is not None:
            os.close(self.fd)
            self.fd=None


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
