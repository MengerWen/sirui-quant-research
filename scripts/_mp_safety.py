"""多进程上下文安全护栏与可选受控进程池/共享内存辅助器。

默认拒绝裸 fork，仅在 Linux 单线程进程显式校验后允许 CoW fork；
可选提供 ManagedWorkerPool 与 ManagedSharedArrayPool，统一管控
进程×线程<=16、子进程单线程 BLAS/PyArrow、PR_SET_THP_DISABLE 与大载荷 IPC 告警。
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import ctypes
import inspect
import multiprocessing as mp
from multiprocessing import shared_memory
import os
from pathlib import Path
import sys
from typing import Any, Callable, Iterable
import warnings

DEFAULT_MAX_CORES = 16
DEFAULT_IPC_WARN_BYTES = 16 * 1024 * 1024
_PR_SET_THP_DISABLE = 41
_SHM_SUPPORTS_TRACK = "track" in inspect.signature(shared_memory.SharedMemory.__init__).parameters


def current_process_thread_count() -> int | None:
    """读取 /proc/self/status 中的 Threads 计数；非 Linux 或不可读时返回 None。"""
    status_path = Path("/proc/self/status")
    try:
        for line in status_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("Threads:"):
                return int(line.split(":", 1)[1].strip())
    except (OSError, ValueError):
        return None
    return None


def safe_mp_context(
    prefer: str = "forkserver",
    *,
    allow_single_thread_fork: bool = False,
) -> mp.context.BaseContext:
    """返回安全的多进程上下文；Windows 固定 spawn，Linux 仅在单线程校验通过时允许 fork。"""
    if os.name == "nt" or sys.platform == "win32":
        return mp.get_context("spawn")
    if allow_single_thread_fork:
        threads = current_process_thread_count()
        if threads != 1:
            raise RuntimeError(
                f"仅允许在单线程进程（Threads == 1）下使用 fork 上下文，当前 Threads={threads!r}；"
                "请改用 forkserver 或 spawn。"
            )
        return mp.get_context("fork")
    if prefer not in ("forkserver", "spawn"):
        raise ValueError(
            f"禁止未经单线程校验使用 {prefer!r} 上下文；请使用 forkserver / spawn，"
            "或确认单线程后显式传 allow_single_thread_fork=True。"
        )
    return mp.get_context(prefer)


def disable_process_thp() -> bool:
    """在 Linux 上为当前进程禁用透明大页（PR_SET_THP_DISABLE=41），缓解碎片整理抢锁。"""
    if not sys.platform.startswith("linux"):
        return False
    try:
        libc = ctypes.CDLL(None)
        rc = libc.prctl(_PR_SET_THP_DISABLE, 1, 0, 0, 0)
        return int(rc) == 0
    except Exception:
        return False


def configure_mp_worker_runtime(
    *,
    threads_per_worker: int = 1,
    max_cores: int = DEFAULT_MAX_CORES,
    disable_thp: bool = True,
    limit_pyarrow: bool = True,
) -> dict[str, Any]:
    """配置 Python 多进程 worker 内部线程预算、BLAS/PyArrow 限流与可选 THP 关闭。"""
    tpw = int(threads_per_worker)
    cap = int(max_cores)
    if tpw < 1 or cap < 1 or tpw > cap:
        raise ValueError(f"threads_per_worker ({tpw}) 须满足 1 <= tpw <= max_cores ({cap})")

    os.environ["OMP_NUM_THREADS"] = str(tpw)
    os.environ["OMP_WAIT_POLICY"] = "PASSIVE"
    for var in (
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
    ):
        os.environ[var] = "1"

    try:
        from threadpoolctl import threadpool_limits

        threadpool_limits(limits=1, user_api="blas")
    except Exception:
        pass

    pyarrow_limited = False
    if limit_pyarrow:
        try:
            import pyarrow as pa

            pa.set_cpu_count(1)
            pa.set_io_thread_count(2)
            pyarrow_limited = True
        except Exception:
            pyarrow_limited = False

    thp_disabled = disable_process_thp() if disable_thp else False
    return {
        "threads_per_worker": tpw,
        "omp_wait_policy": "PASSIVE",
        "blas_threads": 1,
        "pyarrow_limited": pyarrow_limited,
        "thp_disabled": thp_disabled,
    }


def open_readonly_shm(name: str) -> shared_memory.SharedMemory:
    """在 worker 中以不接管销毁生命周期的方式挂载父进程创建的 SharedMemory。"""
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


class ManagedSharedArrayPool:
    """父进程托管的共享内存数组池，支持分块写入并保证退出时 close + unlink。"""

    def __init__(self, *, copy_chunk_bytes: int = 64 * 1024 * 1024) -> None:
        self._copy_chunk_bytes = max(1024 * 1024, int(copy_chunk_bytes))
        self._shms: list[shared_memory.SharedMemory] = []
        self.specs: dict[str, tuple[str, tuple[int, ...], str]] = {}
        self.created_names: list[str] = []

    def put(self, key: str, arr: Any) -> tuple[str, tuple[int, ...], str]:
        import numpy as np

        src = np.asarray(arr)
        if src.dtype.hasobject:
            raise TypeError(f"SharedMemory 不支持 object dtype 数组: key={key!r}")
        shape = tuple(int(s) for s in src.shape)
        dt_str = src.dtype.str
        nbytes = int(src.nbytes)
        shm = shared_memory.SharedMemory(create=True, size=max(1, nbytes))
        self._shms.append(shm)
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

    def __enter__(self) -> ManagedSharedArrayPool:
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.close_and_unlink_all()


def _estimate_ipc_payload_bytes(obj: Any, *, _depth: int = 0) -> int:
    if isinstance(obj, (bytes, bytearray)):
        return len(obj)
    nbytes = getattr(obj, "nbytes", None)
    if isinstance(nbytes, int) and nbytes >= 0:
        return nbytes
    if _depth >= 3:
        return 0
    if isinstance(obj, (tuple, list)):
        return sum(_estimate_ipc_payload_bytes(x, _depth=_depth + 1) for x in obj)
    if isinstance(obj, dict):
        return sum(_estimate_ipc_payload_bytes(v, _depth=_depth + 1) for v in obj.values())
    return 0


def _managed_worker_init(
    threads_per_worker: int,
    max_cores: int,
    disable_thp: bool,
    limit_pyarrow: bool,
    user_init: Callable[..., Any] | None,
    user_initargs: tuple[Any, ...],
) -> None:
    configure_mp_worker_runtime(
        threads_per_worker=threads_per_worker,
        max_cores=max_cores,
        disable_thp=disable_thp,
        limit_pyarrow=limit_pyarrow,
    )
    if user_init is not None:
        user_init(*user_initargs)


class ManagedWorkerPool:
    """可选的受控多进程池：硬校验 workers×threads<=16、自动限流并预警大载荷 IPC。"""

    def __init__(
        self,
        *,
        workers: int,
        threads_per_worker: int = 1,
        max_cores: int = DEFAULT_MAX_CORES,
        prefer: str = "forkserver",
        allow_single_thread_fork: bool = False,
        disable_thp: bool = True,
        limit_pyarrow: bool = True,
        ipc_warn_bytes: int = DEFAULT_IPC_WARN_BYTES,
        initializer: Callable[..., Any] | None = None,
        initargs: tuple[Any, ...] = (),
    ) -> None:
        w = int(workers)
        tpw = int(threads_per_worker)
        cap = int(max_cores)
        if w < 1 or tpw < 1 or cap < 1:
            raise ValueError(f"workers ({w})、threads_per_worker ({tpw}) 与 max_cores ({cap}) 必须 >= 1")
        if w * tpw > cap:
            raise ValueError(f"请求总核数 {w}×{tpw}={w * tpw} 超过账户硬上限 {cap}")
        self.workers = w
        self.threads_per_worker = tpw
        self.max_cores = cap
        self.ipc_warn_bytes = int(ipc_warn_bytes)
        ctx = safe_mp_context(prefer=prefer, allow_single_thread_fork=allow_single_thread_fork)
        if getattr(ctx, "get_start_method", lambda: "")() == "forkserver" and hasattr(
            ctx, "set_forkserver_preload"
        ):
            ctx.set_forkserver_preload([])
        self.mp_context = ctx
        self._executor = ProcessPoolExecutor(
            max_workers=w,
            mp_context=ctx,
            initializer=_managed_worker_init,
            initargs=(tpw, cap, bool(disable_thp), bool(limit_pyarrow), initializer, tuple(initargs)),
        )

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        if self.ipc_warn_bytes > 0:
            est_bytes = _estimate_ipc_payload_bytes((args, kwargs))
            if est_bytes > self.ipc_warn_bytes:
                warnings.warn(
                    f"检测到单次进程池任务载荷约 {est_bytes / (1024.0 ** 2):.1f} MiB "
                    f"（超过阈值 {self.ipc_warn_bytes / (1024.0 ** 2):.1f} MiB）；"
                    "建议改用 ManagedSharedArrayPool 并仅传递标量索引以防 IPC 序列化膨胀。",
                    RuntimeWarning,
                    stacklevel=2,
                )
        return self._executor.submit(fn, *args, **kwargs)

    def map(self, fn: Callable[..., Any], *iterables: Iterable[Any], **kwargs: Any) -> Any:
        return self._executor.map(fn, *iterables, **kwargs)

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=cancel_futures)

    def __enter__(self) -> ManagedWorkerPool:
        self._executor.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool | None:
        return self._executor.__exit__(exc_type, exc_val, exc_tb)
