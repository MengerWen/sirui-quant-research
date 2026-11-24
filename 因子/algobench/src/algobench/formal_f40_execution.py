"""F40 task resources explicitly carried into stock workers."""

from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
from dataclasses import dataclass, field
import errno
import os
from pathlib import Path
import time


@dataclass(frozen=True)
class F40Execution:
    matching_lock: str | None = None
    matching_component_workers: int = 1
    candidate_spool_root: str | None = None
    candidate_memory_bytes: int = 16 * 1024**2
    cache_root: str | None = None
    reuse_roots: tuple[str, ...] = ()
    stock: str = ""
    reference_root: str | None = None
    cache_index_path: str | None = None
    business_revision: str | None = None
    cache_entries: dict[str, str] = field(default_factory=dict)
    matching_memo: object | None = None
    require_matching_cache: bool = False
    matching_cache_telemetry: dict | None = None
    matching_memory_bytes: int = 0
    matching_compute_ledger: object | None = None
    matching_max_side_workers: int = 1
    candidate_memory_reservation_bytes: int = 0
    grouped_cost: bool = False
    grouped_observation: bool = False
    certified_reverse: bool = False


_ACTIVE = ContextVar("f40_execution", default=None)


def current_f40_execution():
    settings = _ACTIVE.get() or F40Execution(
        matching_lock=os.environ.get("SIRUI_F40_MATCH_LOCK"),
        matching_component_workers=int(os.environ.get("SIRUI_F40_COMPONENT_WORKERS", "1")),
        candidate_memory_bytes=int(os.environ.get("SIRUI_F40_CANDIDATE_MEMORY_BYTES", str(16 * 1024**2))),
        matching_memory_bytes=int(os.environ.get("SIRUI_F40_MATCH_MEMORY_BYTES", "0")),
    )
    if settings.matching_component_workers < 1:
        raise ValueError("F40 component workers must be positive")
    if type(settings.matching_max_side_workers) is not int or settings.matching_max_side_workers not in (1,2):
        raise ValueError('F40 independent sides require one or two workers')
    if any(type(flag) is not bool for flag in (settings.grouped_cost, settings.grouped_observation, settings.certified_reverse)):
        raise ValueError("F40 execution selections must be booleans")
    reservation = settings.candidate_memory_reservation_bytes
    if type(reservation) is not int or not 0 <= reservation <= 4 * 1024**3:
        raise ValueError('F40 candidate replay reservation must be within four GiB')
    if (type(settings.candidate_memory_bytes) is not int
            or not 0 <= settings.candidate_memory_bytes <= max(1024**3, reservation)):
        raise ValueError('F40 candidate replay budget exceeds its worker reservation')
    if (type(settings.matching_memory_bytes) is not int or
            settings.matching_memory_bytes != 0 and not 1024**3 <= settings.matching_memory_bytes <= 64 * 1024**3):
        raise ValueError("F40 shared graph memory budget must be zero or within one to sixty-four GiB")
    return settings


@contextmanager
def f40_execution(settings):
    token = _ACTIVE.set(settings)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


@contextmanager
def exclusive_file_lock(path, *, blocking=True):
    """Keep locks on the task's local filesystem, for the lifetime of the holder."""
    with Path(path).open("a+b") as handle:
        if os.name == "posix":
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                if blocking:
                    raise
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
        else:
            import msvcrt
            if handle.seek(0, 2) == 0:
                handle.write(b"\0")
                handle.flush()
            while True:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    if not blocking:
                        yield False
                        return
                    time.sleep(.05)
            try:
                yield True
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def weighted_file_slots(path, *, required, capacity):
    """同一次准入取得全部名额；等待时不占有部分名额，进程退出即释放。"""
    if type(required) is not int or type(capacity) is not int or not 1 <= required <= capacity <= 64:
        raise ValueError(f"weighted file slots require 1..64 slots and a feasible request (required={required}, capacity={capacity})")
    path = Path(path)
    while True:
        with ExitStack() as reservation:
            acquired = 0
            with exclusive_file_lock(path.with_name(path.name + ".admission")):
                for index in range(capacity):
                    slot = path.with_name(path.name + f".slot-{index:02d}")
                    if reservation.enter_context(exclusive_file_lock(slot, blocking=False)):
                        acquired += 1
                    if acquired == required:
                        break
            if acquired == required:
                yield
                return
        time.sleep(.01)
