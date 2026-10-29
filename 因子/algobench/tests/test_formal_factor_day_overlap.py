from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from algobench.formal_factor_day_overlap import CanonicalFactorPipeline
from snapshot.day_pipeline import SharedCompute


def test_later_days_pass_long_tail_and_signing_without_reordering_or_unbounded_backlog():
    release = threading.Event()
    ready = [threading.Event() for _ in range(6)]
    pipeline = CanonicalFactorPipeline(max_days=2, unsigned_backlog=2)
    def work(day, tail):
        tail()
        if day == 0:
            assert release.wait(3)
        ready[day].set()
        return day * day
    stream = pipeline.map(range(6), work)
    with ThreadPoolExecutor(max_workers=1) as consumer:
        first = consumer.submit(next, stream)
        try:
            assert ready[3].wait(3), 'two ready days must not block a following source day behind the first tail'
            assert not ready[4].is_set(), 'durable unsigned backlog must remain bounded'
            assert not first.done()
        finally:
            release.set()
        assert first.result(timeout=3).value == 0
        # The generator is suspended here during the caller's canonical signing.
        assert not ready[4].is_set()
        result = list(stream)
    assert [row.item for row in result] == list(range(1, 6))
    assert [row.value for row in result] == [i*i for i in range(1, 6)]
    assert pipeline.delivered == list(range(6)) and not pipeline.unaccepted
    assert pipeline.peak_days == 2 and pipeline.peak_unsigned_days == 4


def test_source_collection_continues_during_canonical_signing():
    release = threading.Event()
    later = threading.Event()
    pipeline = CanonicalFactorPipeline()
    def work(day, tail):
        tail()
        if day == 1:
            assert release.wait(3)
        if day == 2:
            later.set()
        return day
    stream = pipeline.map(range(3), work)
    assert next(stream).item == 0
    release.set()
    assert later.wait(3)
    assert [row.item for row in stream] == [1, 2]


@pytest.mark.parametrize('unsigned_backlog', [2, 64])
def test_fatal_failure_stops_dispatch_and_preserves_unsigned_sources(unsigned_backlog):
    failed = threading.Event()
    pipeline = CanonicalFactorPipeline(unsigned_backlog=unsigned_backlog)
    def work(day, tail):
        if day == 0:
            tail()
            assert failed.wait(3)
            return day
        failed.set()
        raise ValueError('D9 scientific receipt differs')
    with pytest.raises(ValueError, match='D9'):
        list(pipeline.map(range(10), work))
    assert pipeline.dispatched == [0, 1]
    assert not pipeline.delivered
    assert {row['item'] for row in pipeline.unaccepted} == {'0', '1'}


def test_three_source_days_share_sixteen_compute_slots_and_one_memory_budget():
    release = threading.Event()
    saturated = threading.Event()
    lock = threading.Lock()
    running = 0
    with ThreadPoolExecutor(max_workers=16) as executor:
        shared = SharedCompute(executor, workers=16, memory_bytes=16 * 1024)
        pipeline = CanonicalFactorPipeline(max_days=3, admission=shared)
        def calculate(value):
            nonlocal running
            with lock:
                running += 1
                if running == 16:
                    saturated.set()
            assert release.wait(5)
            return value
        def work(day, tail):
            tail()
            tasks = []
            for number in range(6):
                while True:
                    task = shared.try_submit(1024, calculate, day * 10 + number)
                    if task is not None:
                        tasks.append(task)
                        break
                    shared.wait_change()
            return sum(task.result() for task in tasks)
        stream = pipeline.map(range(3), work)
        with ThreadPoolExecutor(max_workers=1) as consumer:
            first = consumer.submit(next, stream)
            try:
                assert saturated.wait(5)
                assert pipeline.peak_days == 3
                state = shared.snapshot()
                assert state['peak_tasks'] == state['active_tasks'] == 16
                assert state['peak_reserved_bytes'] == 16 * 1024
                assert not first.done()
            finally:
                release.set()
            results = [first.result(timeout=5), *list(stream)]
        assert [row.item for row in results] == [0, 1, 2]
        assert [row.value for row in results] == [15, 75, 135]
        assert shared.snapshot()['active_tasks'] == shared.snapshot()['reserved_bytes'] == 0
        assert not pipeline.unaccepted
