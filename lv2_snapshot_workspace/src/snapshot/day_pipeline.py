"""Bounded day overlap with one shared CPU and compute-memory admission ledger."""
from __future__ import annotations

from concurrent.futures import Executor, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
import threading
import time


class SharedCompute(Executor):
    """Borrow an executor without multiplying its CPU or input-memory budget."""
    def __init__(self, executor, *, workers, memory_bytes, resource_ledger=None,
                 large_task_bytes=0, large_task_limit=1):
        if type(workers) is not int or workers < 1 or type(memory_bytes) is not int or memory_bytes < 0:
            raise ValueError('shared compute requires positive workers and nonnegative memory')
        if (type(large_task_bytes) is not int or large_task_bytes < 0
                or type(large_task_limit) is not int or not 1 <= large_task_limit <= workers):
            raise ValueError('large task admission requires a nonnegative threshold and a valid slot limit')
        self.executor, self.workers, self.memory_bytes = executor, workers, memory_bytes
        self.large_task_bytes, self.large_task_limit = large_task_bytes, large_task_limit
        self.active_large_tasks = self.peak_large_tasks = 0
        self.resource_ledger = resource_ledger
        if resource_ledger is not None and (resource_ledger.workers, resource_ledger.memory_bytes) != (workers, memory_bytes):
            raise ValueError('shared compute and child ledger budgets differ')
        self.condition = threading.Condition(threading.RLock())
        self.extraction_lock = threading.Lock()
        self.publication_lock = threading.Lock()
        self.active = self.reserved_bytes = self.external_slots = self.waiting_slots = 0
        self.peak_tasks = self.peak_reserved_bytes = 0
        self.stopped = threading.Event()
        self.failure = None

    @property
    def dispatch_memory_bytes(self):
        """股票派发的固定字节上限；0表示没有额外上限。"""
        return self.memory_bytes

    def dispatch_class_available(self, size):
        """只查询任务分组许可；等待中的任务不预约worker或字节。"""
        with self.condition:
            return (not self.large_task_bytes or size < self.large_task_bytes
                or self.active_large_tasks < self.large_task_limit)

    def stop_dates(self, error):
        with self.condition:
            if self.failure is None:
                self.failure = str(error)
            self.stopped.set()
            self.condition.notify_all()

    def _reserve(self, size, *, wait):
        if size < 0 or self.memory_bytes and size > self.memory_bytes:
            raise ValueError('stock estimated memory exceeds the shared compute budget')
        with self.condition:
            lease = None
            while True:
                available = (self.active + self.external_slots + self.waiting_slots < self.workers
                    and (not self.memory_bytes or self.reserved_bytes + size <= self.memory_bytes)
                    and self.dispatch_class_available(size))
                if available and self.resource_ledger is not None:
                    lease = self.resource_ledger.acquire(1, size, label='stock')
                    available = lease is not None
                if available:
                    break
                if not wait:
                    return False
                self.condition.wait(.05)
            self.active += 1
            self.reserved_bytes += size
            if self.large_task_bytes and size >= self.large_task_bytes:
                self.active_large_tasks += 1
                self.peak_large_tasks = max(self.peak_large_tasks, self.active_large_tasks)
            self.peak_tasks = max(self.peak_tasks, self.active)
            self.peak_reserved_bytes = max(self.peak_reserved_bytes, self.reserved_bytes)
            return lease or True

    def _release(self, size, future=None, lease=None):
        with self.condition:
            if lease is not None:
                lease.release()
            self.active -= 1
            self.reserved_bytes -= size
            if self.large_task_bytes and size >= self.large_task_bytes:
                self.active_large_tasks -= 1
            if future is not None and not future.cancelled():
                error = future.exception()
                if error is not None:
                    self.stop_dates(error)
                else:
                    result = future.result()
                    failed = next((row for row in getattr(result, 'records', ())
                                   if row.status in ('failed', 'skipped_dependency_failed')), None)
                    if failed is not None:
                        self.stop_dates(failed.error)
            self.condition.notify_all()

    def _submit(self, fn, args, kwargs, size, wait):
        reserved = self._reserve(size, wait=wait)
        if not reserved:
            return None
        lease = reserved if self.resource_ledger is not None else None
        try:
            future = self.executor.submit(fn, *args, **kwargs)
        except BaseException:
            self._release(size, lease=lease)
            raise
        future.add_done_callback(lambda result:self._release(size, result, lease))
        return future

    def submit(self, fn, /, *args, **kwargs):
        return self._submit(fn, args, kwargs, 0, True)

    def try_submit(self, size, fn, /, *args, **kwargs):
        return self._submit(fn, args, kwargs, size, False)

    def wait_change(self):
        with self.condition:
            self.condition.wait(.01)

    @contextmanager
    def external(self, slots):
        """Reserve parser/audit work; waiting phases cannot be starved by new stocks."""
        if not 1 <= slots <= self.workers:
            raise ValueError('external phase exceeds the shared CPU budget')
        lease = None
        with self.condition:
            self.waiting_slots += slots
            try:
                while True:
                    available = self.active + self.external_slots + slots <= self.workers
                    if available and self.resource_ledger is not None:
                        lease = self.resource_ledger.acquire(slots, label='external')
                        available = lease is not None
                    if available:
                        break
                    self.condition.wait(.05)
                self.external_slots += slots
            finally:
                self.waiting_slots -= slots
        try:
            yield
        finally:
            with self.condition:
                if lease is not None:
                    lease.release()
                self.external_slots -= slots
                self.condition.notify_all()

    @contextmanager
    def extraction(self, slots):
        with self.extraction_lock, self.external(slots):
            yield

    @contextmanager
    def publication(self, slots):
        # A publication may wait for an audit needing all remaining slots.
        with self.publication_lock, self.external(slots):
            yield

    @contextmanager
    def borrow(self, *, max_workers):
        if max_workers > self.workers:
            raise ValueError('borrowed pool exceeds its shared worker count')
        yield self

    def snapshot(self):
        with self.condition:
            return dict(workers=self.workers, memory_budget_bytes=self.memory_bytes,
                dispatch_memory_budget_bytes=self.dispatch_memory_bytes,
                active_tasks=self.active, reserved_bytes=self.reserved_bytes,
                peak_tasks=self.peak_tasks, peak_reserved_bytes=self.peak_reserved_bytes,
                stopped=self.stopped.is_set(), failure=self.failure,
                **(dict(large_task_threshold_bytes=self.large_task_bytes,
                    large_task_limit=self.large_task_limit,active_large_tasks=self.active_large_tasks,
                    peak_large_tasks=self.peak_large_tasks) if self.large_task_bytes else {}),
                **({'child_ledger':self.resource_ledger.snapshot()} if self.resource_ledger is not None else {}))

    def shutdown(self, wait=True, *, cancel_futures=False):
        # Only the creator owns the underlying pool; daily borrowers do not close it.
        return None


@dataclass
class DayResult:
    item: object
    started: float
    value: object = None
    error: BaseException | None = None


class DayPipeline:
    """Start the next day at a tail signal; deliver completed days in canonical order."""
    def __init__(self, *, max_days=2, admission=None, item_identity=str):
        if max_days not in (1, 2, 3, 4, 6):
            raise ValueError('the day window must be one through four or six')
        self.max_days, self.admission = max_days, admission
        self.item_identity = item_identity
        self.stopped = threading.Event()
        self.peak_days = 0
        self.peak_active_days = 0
        self.dispatched, self.delivered, self.unaccepted = [], [], []
        self._condition = threading.Condition()

    def stop(self, error):
        self.stopped.set()
        if self.admission is not None:
            self.admission.stop_dates(error)
        with self._condition:
            self._condition.notify_all()

    def _stopped(self):
        return self.stopped.is_set() or self.admission is not None and self.admission.stopped.is_set()

    def map(self, items, worker):
        items = iter(items)
        pending = []
        delivering = None
        exhausted = False
        def run(item, tail):
            result = DayResult(item, time.perf_counter())
            def signal_tail():
                tail.set()
                with self._condition:
                    self._condition.notify_all()
            try:
                result.value = worker(item, signal_tail)
            except BaseException as error:
                result.error = error
                self.stop(error)
            finally:
                signal_tail()
            return result
        with ThreadPoolExecutor(max_workers=self.max_days, thread_name_prefix='day-pipeline') as pool:
            try:
                while pending or not exhausted:
                    active=sum(not future.done() for _,future,_ in pending)
                    if (not exhausted and not self._stopped() and len(pending) < self.max_days
                            and (not pending or pending[-1][2].is_set())):
                        try:
                            item = next(items)
                        except StopIteration:
                            exhausted = True
                        else:
                            tail = threading.Event()
                            future = pool.submit(copy_context().run, run, item, tail)
                            pending.append((item, future, tail))
                            self.dispatched.append(item)
                            self.peak_days = max(self.peak_days, len(pending))
                            self.peak_active_days = max(self.peak_active_days, active+1)
                            continue
                    if pending and pending[0][1].done():
                        item, future, _ = pending.pop(0)
                        result = future.result()
                        delivering = result
                        yield result
                        if result.error is None:
                            self.delivered.append(item)
                        else:
                            self.unaccepted.append(dict(item=self.item_identity(item), status='failed_unsigned'))
                        delivering = None
                        continue
                    if not pending and self._stopped():
                        break
                    with self._condition:
                        self._condition.wait(.01)
            finally:
                self.stopped.set()
                if delivering is not None:
                    self.unaccepted.append(dict(item=self.item_identity(delivering.item),
                        status='computed_unsigned' if delivering.error is None else 'failed_unsigned'))
                for item, future, _ in pending:
                    future.cancel()
                    try:
                        result = future.result()
                        state = 'computed_unsigned' if result.error is None else 'failed_unsigned'
                    except BaseException:
                        state = 'cancelled_unsigned'
                    self.unaccepted.append(dict(item=self.item_identity(item), status=state))


def prefetch_days(days, loader, *, enabled=True):
    """Retain only the caller's day and one next-day result, entirely in memory."""
    days = iter(days)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='day-prefetch') as pool:
        pending = None
        try:
            while True:
                try:
                    day = next(days)
                except StopIteration:
                    break
                value = pending.result() if pending is not None else loader(day)
                pending = None
                if not enabled:
                    yield day, value
                    continue
                try:
                    following = next(days)
                except StopIteration:
                    yield day, value
                    break
                pending = pool.submit(copy_context().run, loader, following)
                yield day, value
                # Chain the already submitted date back into the logical iterator.
                from itertools import chain
                days = chain((following,), days)
        finally:
            if pending is not None:
                pending.cancel()
