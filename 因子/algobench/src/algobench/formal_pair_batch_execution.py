"""任务内单个重股票的两个额外 CPU 槽。"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from .formal_f40_execution import exclusive_file_lock


@dataclass(frozen=True)
class PairBatchExecution:
    workers: int = 1
    parallel_lock: str | None = None
    minimum_rows: int = 250_000

    def __post_init__(self):
        if type(self.workers) is not int or self.workers not in (1, 3):
            raise ValueError("pair batch workers must be one or three")
        if type(self.minimum_rows) is not int or self.minimum_rows < 1:
            raise ValueError("pair batch admission must have a positive row threshold")
        if self.workers > 1 and not self.parallel_lock:
            raise ValueError("parallel pair batches require one shared task-local CPU lock")


_ACTIVE = ContextVar("pair_batch_execution", default=None)


def current_pair_batch_execution():
    return _ACTIVE.get() or PairBatchExecution()


@contextmanager
def pair_batch_execution(settings):
    token = _ACTIVE.set(settings)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


@contextmanager
def parallel_batch_slot(settings, rows):
    if settings.workers == 1 or rows < settings.minimum_rows:
        yield False
    else:
        with exclusive_file_lock(settings.parallel_lock, blocking=False) as acquired:
            yield acquired
