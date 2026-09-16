from concurrent.futures import ThreadPoolExecutor
import threading
import time

import pandas as pd
import pytest

from snapshot.query_plan import QueryPlan, RawCodeFrames
from snapshot.scheduler import ConsumerOutput, DailyScheduler, ResourceQuota, SchedulerSettings


def settings(limits, budgets):
    return SchedulerSettings(quota=ResourceQuota(cpu_cores=16, memory_gib=64),
        extract_workers=1, compute_workers=16, compute_queue_depth=24,
        parser_threads_per_stream=1, materialized_day_limit=2,
        streaming_dispatch_after_extraction=True, streaming_memory_budget_bytes=100,
        streaming_memory_bytes_per_input_row=1, overlap_day_callbacks=True,
        compute_workers_by_date=limits, compute_memory_budget_by_date=budgets)


@pytest.mark.parametrize("heavy_limit", [4, 8])
def test_heavy_day_uses_fewer_workers_and_ordinary_days_restore_sixteen(heavy_limit):
    dates = ["2026-01-12", "2026-01-13", "2026-01-14"]
    limits = dict(zip(dates, [16, heavy_limit, 16]))
    barriers = {day: threading.Barrier(limit) for day, limit in limits.items()}
    lock = threading.Lock()
    active = {day: 0 for day in dates}
    peaks = dict(active)
    audited = {day: threading.Event() for day in dates}
    codes = [str(index).zfill(6) for index in range(32)]
    def loader(plan, **kwargs):
        for code in plan.codes:
            yield RawCodeFrames(date=plan.date, code=code, order=pd.DataFrame({"seq": [1]}),
                trade=pd.DataFrame(), cancel=pd.DataFrame())
    def consumer(item):
        if item.date != dates[0]:
            assert audited[dates[dates.index(item.date) - 1]].is_set()
        with lock:
            active[item.date] += 1
            peaks[item.date] = max(peaks[item.date], active[item.date])
        try:
            barriers[item.date].wait(5)
            return ConsumerOutput()
        finally:
            with lock:
                active[item.date] -= 1
    def audit(day, records):
        time.sleep(.05)
        audited[day.date].set()
    scheduler = DailyScheduler(settings(limits, {day: 100 for day in dates}),
        compute_executor_factory=ThreadPoolExecutor)
    scheduler.streaming_loader = loader
    scheduler.register("factor", consumer)
    result = scheduler.run([QueryPlan.create(day, codes, table_parallelism=3) for day in dates],
        on_day_complete=audit)
    assert [day.status for day in result.dates] == ["done"] * 3
    assert peaks == limits
    assert all(event.is_set() for event in audited.values())
    assert all(value == 0 for value in active.values())


def test_unscanned_date_is_rejected_before_loading():
    scheduler = DailyScheduler(settings({"2026-01-13": 4}, {"2026-01-13": 50}),
        compute_executor_factory=ThreadPoolExecutor)
    scheduler.streaming_loader = lambda *a, **k: pytest.fail("unscanned date must not load input")
    scheduler.register("factor", lambda item: ConsumerOutput())
    with pytest.raises(ValueError, match="every scheduled date"):
        scheduler.run([QueryPlan.create("2026-01-14", ["000001"], table_parallelism=3)])


def test_account_memory_headroom_limits_inflight_estimates():
    day = "2026-01-13"
    lock = threading.Lock()
    active = peak = 0
    def loader(plan, **kwargs):
        for code in plan.codes:
            yield RawCodeFrames(date=plan.date, code=code, order=pd.DataFrame({"seq": range(3)}),
                trade=pd.DataFrame(), cancel=pd.DataFrame())
    def consumer(item):
        nonlocal active, peak
        with lock:
            active += item.input_rows
            peak = max(peak, active)
        time.sleep(.01)
        with lock:
            active -= item.input_rows
        return ConsumerOutput()
    scheduler = DailyScheduler(settings({day: 4}, {day: 100}),
        compute_executor_factory=ThreadPoolExecutor, compute_memory_budget_reader=lambda: 5)
    scheduler.streaming_loader = loader
    scheduler.register("factor", consumer)
    result = scheduler.run([QueryPlan.create(day, ["000001", "000002", "000003"], table_parallelism=3)])
    assert result.dates[0].status == "done"
    assert peak <= 5


def test_insufficient_account_headroom_exits_without_submitting_stock():
    day = "2026-01-13"
    scheduler = DailyScheduler(settings({day: 4}, {day: 100}),
        compute_executor_factory=ThreadPoolExecutor, compute_memory_budget_reader=lambda: 0)
    scheduler.streaming_loader = lambda plan, **kwargs: iter([RawCodeFrames(date=day, code="000001",
        order=pd.DataFrame({"seq": [1]}), trade=pd.DataFrame(), cancel=pd.DataFrame())])
    scheduler.register("factor", lambda item: pytest.fail("unsafe stock must not be submitted"))
    with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(ValueError, match="headroom"):
        scheduler._consume_code_stream(QueryPlan.create(day, ["000001"], table_parallelism=3),
            compute_executor=pool, failure_path=None, progress_path=None)
