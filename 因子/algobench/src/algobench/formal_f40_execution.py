"""F40 task resources explicitly carried into stock workers."""

from contextlib import contextmanager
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


_ACTIVE = ContextVar("f40_execution", default=None)


def current_f40_execution():
    settings = _ACTIVE.get() or F40Execution(
        matching_lock=os.environ.get("SIRUI_F40_MATCH_LOCK"),
        matching_component_workers=int(os.environ.get("SIRUI_F40_COMPONENT_WORKERS", "1")),
    )
    if settings.matching_component_workers < 1:
        raise ValueError("F40 component workers must be positive")
    if type(settings.candidate_memory_bytes) is not int or not 0 <= settings.candidate_memory_bytes <= 1024**3:
        raise ValueError("F40 candidate memory budget must be an integer within one GiB")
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
