from concurrent.futures import ThreadPoolExecutor
import threading
import time

import pytest

from snapshot.day_pipeline import DayPipeline, SharedCompute, prefetch_days


@pytest.mark.parametrize('window',[3,4,6])
def test_bounded_day_pipeline_fills_around_a_leading_tail_and_delivers_in_order(window):
    import threading
    third=threading.Event()
    pipeline=DayPipeline(max_days=window)
    def worker(day,tail):
        tail()
        if day==1:
            assert third.wait(3)
        if day==window:
            third.set()
        return day*10
    results=list(pipeline.map(range(1,window+2),worker))
    assert [(row.item,row.value,row.error) for row in results]==[(n,n*10,None) for n in range(1,window+2)]
    assert pipeline.peak_days==window and pipeline.delivered==list(range(1,window+2))


def test_three_day_pipeline_stops_new_dates_after_a_worker_error():
    import threading
    failed=threading.Event()
    pipeline=DayPipeline(max_days=3)
    def worker(day,tail):
        tail()
        if day==1:
            assert failed.wait(3)
        elif day==2:
            failed.set()
            raise ValueError('source failure')
        return day
    results=list(pipeline.map([1,2,3,4,5],worker))
    assert any(isinstance(row.error,ValueError) for row in results)
    assert 4 not in pipeline.dispatched and 5 not in pipeline.dispatched


def test_prefetch_keeps_date_order_and_only_one_future_day():
    calls=[];ready=threading.Event()
    def load(day):
        calls.append(day)
        if day==2:ready.set()
        return {'day':day}
    stream=prefetch_days([1,2,3,4],load)
    assert next(stream)==(1,{'day':1})
    assert ready.wait(2) and calls==[1,2]
    assert list(stream)==[(2,{'day':2}),(3,{'day':3}),(4,{'day':4})]
    assert calls==[1,2,3,4]


def test_prefetch_close_does_not_load_another_date():
    calls=[]
    stream=prefetch_days([1,2,3],lambda day:calls.append(day) or day)
    assert next(stream)==(1,1)
    stream.close()
    assert calls in ([1],[1,2])


def test_shared_compute_enforces_one_cpu_and_memory_budget_for_all_borrowers():
    release=threading.Event()
    with ThreadPoolExecutor(max_workers=4) as pool:
        shared=SharedCompute(pool,workers=4,memory_bytes=10)
        with shared.borrow(max_workers=4) as first, shared.borrow(max_workers=4) as second:
            a=first.try_submit(7,release.wait)
            assert second.try_submit(4,lambda:None) is None
            b=second.try_submit(3,release.wait)
            assert first.try_submit(1,lambda:None) is None
            release.set();a.result(2);b.result(2)
        shared.submit(lambda:17).result(2)
        assert shared.snapshot()['peak_reserved_bytes']==10
        assert shared.snapshot()['active_tasks']==0


def test_large_task_limit_is_shared_and_keeps_a_slot_for_small_tasks():
    release = threading.Event()
    with ThreadPoolExecutor(max_workers=3) as pool:
        shared = SharedCompute(pool, workers=3, memory_bytes=20, large_task_bytes=5)
        with shared.borrow(max_workers=3) as first, shared.borrow(max_workers=3) as second:
            heavy = first.try_submit(7, release.wait)
            try:
                assert second.try_submit(6, lambda:None) is None
                assert not second.dispatch_class_available(6)
                assert second.try_submit(3, lambda:17).result(2) == 17
                assert shared.snapshot()['reserved_bytes'] <= 10
            finally:
                release.set()
            heavy.result(2)
        with shared.condition:
            assert shared.condition.wait_for(lambda:shared.active == 0, timeout=2)
        assert shared.dispatch_class_available(6)
        shared.try_submit(6, lambda:23).result(2)
    state = shared.snapshot()
    assert state['peak_large_tasks'] == 1 and state['active_large_tasks'] == 0
    assert state['reserved_bytes'] == 0


@pytest.mark.parametrize('outcome', ['submission_error', 'worker_error', 'cancelled'])
def test_large_task_permit_is_released_on_unsuccessful_execution(outcome):
    class RejectingExecutor:
        def submit(self, *args, **kwargs):
            raise RuntimeError('submission failed')

    if outcome == 'submission_error':
        shared = SharedCompute(RejectingExecutor(), workers=2, memory_bytes=20, large_task_bytes=5)
        with pytest.raises(RuntimeError, match='submission failed'):
            shared.try_submit(7, lambda:None)
    else:
        release = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            shared = SharedCompute(pool, workers=2, memory_bytes=20, large_task_bytes=5)
            if outcome == 'cancelled':
                small = shared.try_submit(1, release.wait)
                try:
                    queued = shared.try_submit(7, lambda:None)
                    assert queued.cancel()
                finally:
                    release.set()
                small.result(2)
            else:
                def fail():
                    raise RuntimeError('stock failed')
                with pytest.raises(RuntimeError, match='stock failed'):
                    shared.try_submit(7, fail).result(2)
    state = shared.snapshot()
    assert state['active_tasks'] == state['reserved_bytes'] == state['active_large_tasks'] == 0
    assert shared.dispatch_class_available(7)


def test_external_parser_or_audit_phase_reserves_global_cpu_slots():
    with ThreadPoolExecutor(max_workers=4) as pool:
        shared=SharedCompute(pool,workers=4,memory_bytes=10)
        release=threading.Event()
        with shared.external(3):
            future=shared.try_submit(1,release.wait)
            assert future is not None and shared.try_submit(1,lambda:None) is None
            release.set();future.result(2)
        assert shared.external_slots==0 and shared.active==0


def test_publication_waiting_for_an_audit_cannot_deadlock_with_another_day():
    with ThreadPoolExecutor(max_workers=4) as pool:
        shared=SharedCompute(pool,workers=4,memory_bytes=10)
        first=threading.Event();second_waiting=threading.Event()
        def publish(index):
            if index==2:
                assert first.wait(2)
                second_waiting.set()
            with shared.publication(1):
                if index==1:
                    first.set();assert second_waiting.wait(2)
                with shared.external(3):
                    return index
        with ThreadPoolExecutor(max_workers=2) as callers:
            a=callers.submit(publish,1);b=callers.submit(publish,2)
            assert (a.result(3),b.result(3))==(1,2)


def test_day_tail_overlaps_computation_but_delivers_in_canonical_order():
    next_started=threading.Event();finished=[]
    def worker(day,tail):
        if day==1:
            tail()
            assert next_started.wait(2)
            time.sleep(.02)
        else:
            next_started.set()
        finished.append(day)
        return day*2
    pipeline=DayPipeline(max_days=2)
    result=list(pipeline.map([1,2],worker))
    assert finished==[2,1]
    assert [(row.item,row.value) for row in result]==[(1,2),(2,4)]
    assert pipeline.peak_days==2 and pipeline.delivered==[1,2]


def test_d7_stops_new_dates_and_records_unsigned_inflight_work():
    next_started=threading.Event()
    def worker(day,tail):
        tail()
        if day==1:
            assert next_started.wait(2)
            raise ValueError('source contract mismatch')
        next_started.set()
        return day
    pipeline=DayPipeline(max_days=2)
    stream=pipeline.map([1,2,3],worker)
    first=next(stream)
    assert isinstance(first.error,ValueError)
    stream.close()
    assert pipeline.dispatched==[1,2]
    assert pipeline.unaccepted==[dict(item='1',status='failed_unsigned'),dict(item='2',status='computed_unsigned')]


def test_close_during_daily_signing_records_the_current_computed_day():
    pipeline=DayPipeline(max_days=1)
    stream=pipeline.map([1,2],lambda day,tail:day)
    assert next(stream).value==1
    stream.close()
    assert pipeline.delivered==[]
    assert pipeline.unaccepted==[dict(item='1',status='computed_unsigned')]


def test_unsigned_identity_is_a_date_instead_of_the_full_query_plan():
    from types import SimpleNamespace
    item=SimpleNamespace(date='2024-10-08',codes=['000001']*1000)
    pipeline=DayPipeline(max_days=1,item_identity=lambda plan:plan.date)
    stream=pipeline.map([item],lambda plan,tail:plan.date)
    assert next(stream).value==item.date
    stream.close()
    assert pipeline.unaccepted==[dict(item=item.date,status='computed_unsigned')]


def test_failure_before_tail_does_not_dispatch_another_date():
    def worker(day,tail):raise ValueError('bad input')
    pipeline=DayPipeline(max_days=2)
    results=list(pipeline.map([1,2],worker))
    assert len(results)==1 and pipeline.dispatched==[1]

