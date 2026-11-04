"""并发更新单批内的独立赢家状态，批次之间保留规范顺序。"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from types import MethodType
import time

from algobench.formal_pair_native import submit_pair_task
from algobench.formal_response_engine import ArrayLocalBestPairReducer, ResponseArrayLocalBestReducer


@dataclass
class _Job:
    reducer: object
    signature: object
    spec: object
    rows: int
    future: object


def _timed_call(function, args, kwargs):
    started = time.perf_counter()
    try:
        result = function(*args, **kwargs)
        return time.perf_counter() - started, result, None
    except BaseException as error:
        return time.perf_counter() - started, None, error


class ParallelReducers:
    """每个reducer只拥有自己的状态；原评分、选行和tie函数保持不变。"""

    def __init__(self, sink, workers, *, ledger):
        if type(workers) is not int or not 2 <= workers <= 15 or sink.plan.bbo_specs:
            raise ValueError('非BBO赢家并发需要2至15个worker及空BBO规格')
        if ledger is None:
            raise ValueError('非BBO赢家并发必须使用原父资源账本')
        self.sink, self.workers = sink, workers
        self.lease = ledger.acquire(workers, workers * 256 * 1024**2, label='non-bbo-reducers')
        if self.lease is None:
            raise MemoryError('非BBO赢家并发超出原父CPU或内存预算')
        self.lease.__enter__()
        self.pool = None
        self.originals, self.jobs = [], []
        self.closed = False
        self.batches = self.calls = 0
        self.wait_seconds = self.worker_seconds = 0.
        self.previous_consume = sink.consume_view
        try:
            self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='non-bbo-reducer')
            seen = set()
            for signature, reducer in sink.locals.items():
                if type(reducer) is ArrayLocalBestPairReducer:
                    self._bind(reducer, 'consume_arrays', signature, None, seen)
            for spec, reducer in sink.transform_reducers.items():
                if type(reducer) is ArrayLocalBestPairReducer:
                    self._bind(reducer, 'consume_arrays', spec.signature, spec, seen)
                elif type(reducer) is ResponseArrayLocalBestReducer:
                    self._bind(reducer, 'consume_response', spec.signature, spec, seen)
            def consume(bound_sink, view):
                return self.consume(view)
            sink.consume_view = MethodType(consume, sink)
        except BaseException:
            self.close()
            raise

    def _bind(self, reducer, method, signature, spec, seen):
        if id(reducer) in seen:
            raise ValueError('非BBO并发要求每个输出独占一个reducer实例')
        seen.add(id(reducer))
        function = getattr(reducer, method)
        previous = reducer.__dict__.get(method)
        self.originals.append((reducer, method, previous))
        def enqueue(*args, **kwargs):
            if self.closed:
                raise RuntimeError('非BBO赢家池已关闭')
            # 同一个状态的重复调用也先完成前项，避免改变源顺序。
            if any(job.reducer is reducer for job in self.jobs):
                self.drain()
            future = submit_pair_task(self.pool, _timed_call, function, args, kwargs)
            self.jobs.append(_Job(reducer, signature, spec, args[0].num_rows, future))
            self.calls += 1
        setattr(reducer, method, enqueue)

    def drain(self):
        started = time.perf_counter()
        jobs, self.jobs = self.jobs, []
        first_error = None
        for job in jobs:
            elapsed, _, error = job.future.result()
            self.worker_seconds += elapsed
            metrics = self.sink._signature_metrics[job.signature]
            if job.spec is None:
                metrics['local_best_seconds'] += elapsed
                if error is not None and first_error is None:
                    first_error = error
            else:
                metrics['transform_seconds'] += elapsed
                self.sink._transform_metrics[job.spec]['seconds'] += elapsed
                from algobench.formal_pair_reducers import _is_response_logic
                if _is_response_logic(job.spec.base_logic):
                    metrics['response_seconds'] += elapsed
                if error is not None:
                    self.sink._transform_errors[job.spec] = error
                    transform_metrics = self.sink._transform_metrics[job.spec]
                    transform_metrics['errors'] += 1
                    transform_metrics['calls'] -= 1
                    transform_metrics['edges'] -= job.rows
        waited = time.perf_counter() - started
        self.wait_seconds += waited
        if self.sink._telemetry_enabled:
            self.sink._phase_seconds['pair_score_reduce'] += waited
        if first_error is not None:
            raise first_error

    def consume(self, view):
        if self.closed:
            raise RuntimeError('非BBO赢家池已关闭')
        try:
            result = self.previous_consume(view)
        finally:
            self.drain()
        self.batches += 1
        return result

    def summary(self):
        return dict(workers=self.workers, batches=self.batches, calls=self.calls,
            wait_seconds=self.wait_seconds, worker_wall_seconds_sum=self.worker_seconds,
            additional_reserved_bytes=self.workers * 256 * 1024**2,
            canonical_batch_barrier=True)

    def close(self):
        if self.closed:
            return
        try:
            self.drain()
        finally:
            if self.pool is not None:
                self.pool.shutdown(wait=True, cancel_futures=True)
            for reducer, method, previous in self.originals:
                if previous is None:
                    delattr(reducer, method)
                else:
                    setattr(reducer, method, previous)
            self.sink.consume_view = self.previous_consume
            self.closed = True
            self.lease.__exit__(None, None, None)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
