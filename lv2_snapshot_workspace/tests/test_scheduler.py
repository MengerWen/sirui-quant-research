from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import inspect
import json
import multiprocessing
from pathlib import Path
import threading
import time

import pandas as pd
import pytest

from snapshot import query_plan as query_plan_module
from snapshot import scheduler as scheduler_module
from snapshot.io import TABLE_COLUMNS
from snapshot.query_plan import QueryPlan, RawCodeFrames, RawDaySlice
from snapshot.scheduler import (
    CodeDayInput,
    ConsumerOutput,
    DailyScheduler,
    ResourceQuota,
    SchedulerSettings,
)


class _Consumer:
    def __init__(
        self,
        name: str,
        *,
        fail_code: str = "",
        profile_code: str = "",
        profile_date: str = "",
        profile_output: Path | None = None,
    ) -> None:
        self.name = name
        self.fail_code = fail_code
        self.profile_code = profile_code
        self.profile_date = profile_date
        self.profile_output = profile_output
        self.calls: list[tuple[str, str, int]] = []

    def __call__(self, item: CodeDayInput) -> ConsumerOutput:
        self.calls.append((item.date, item.code, item.input_rows))
        if item.code == self.fail_code:
            raise RuntimeError(f"synthetic {self.name} failure")
        return ConsumerOutput(
            artifact_paths=(f"/derived/{self.name}/{item.date}/{item.code}.parquet",),
            payload={"private_payload": item.code},
        )


def _append_progress_rows(
    path: str,
    worker: int,
    rows: int,
) -> None:
    from snapshot import scheduler as worker_scheduler

    target = Path(path)
    for row in range(rows):
        worker_scheduler._append_jsonl_payload(
            target,
            {"worker": worker, "row": row},
        )


def _settings(
    *,
    extract_workers: int = 2,
    compute_workers: int = 2,
    compute_queue_depth: int = 32,
    parser_threads_per_stream: int | None = None,
) -> SchedulerSettings:
    return SchedulerSettings(
        quota=ResourceQuota(cpu_cores=8, memory_gib=64),
        extract_workers=extract_workers,
        compute_workers=compute_workers,
        compute_queue_depth=compute_queue_depth,
        parser_threads_per_stream=parser_threads_per_stream,
    )


def _raw_day(
    plan: QueryPlan,
    *,
    codes: tuple[str, ...] | None = None,
    rows_per_table_code: int = 1,
) -> RawDaySlice:
    selected = tuple(codes if codes is not None else (plan.codes or ("000001",)))
    tables = {
        table: {
            code: pd.DataFrame(
                {
                    column: (
                        [code] * rows_per_table_code
                        if column == "code"
                        else range(rows_per_table_code)
                    )
                    for column in columns
                }
            )
            for code in selected
        }
        for table, columns in TABLE_COLUMNS.items()
    }
    return RawDaySlice(plan=plan, table_frames=tables)


def test_resource_quota_comes_only_from_environment_and_enforces_caps() -> None:
    settings = SchedulerSettings.from_env(
        environ={"SIRUI_CPU_QUOTA": "16", "SIRUI_MEM_QUOTA_GIB": "128"}
    )

    assert settings.extract_workers == 2
    assert settings.parser_threads_per_stream == 4
    assert settings.compute_workers == 16
    assert settings.compute_queue_depth == 18
    assert settings.materialized_day_limit == 2
    assert settings.worker_internal_threads == 1
    fixed = SchedulerSettings.from_env(
        extract_workers=4,
        compute_workers=8,
        parser_threads_per_stream=8,
        environ={"SIRUI_CPU_QUOTA": "16", "SIRUI_MEM_QUOTA_GIB": "128"},
    )
    assert fixed.extract_workers == 4
    assert fixed.compute_workers == 8
    assert fixed.compute_queue_depth == 10
    assert fixed.parser_threads_per_stream == 8
    assert fixed.materialized_day_limit == 2
    pure = SchedulerSettings.from_env(
        extract_workers=16,
        pure_extract=True,
        environ={"SIRUI_CPU_QUOTA": "16", "SIRUI_MEM_QUOTA_GIB": "128"},
    )
    assert pure.extract_workers == 16
    with pytest.raises(ValueError, match="hard limit 16"):
        SchedulerSettings.from_env(
            extract_workers=17,
            environ={"SIRUI_CPU_QUOTA": "16", "SIRUI_MEM_QUOTA_GIB": "128"},
        )
    with pytest.raises(ValueError, match="hard limit 16"):
        SchedulerSettings.from_env(
            extract_workers=17,
            pure_extract=True,
            environ={"SIRUI_CPU_QUOTA": "16", "SIRUI_MEM_QUOTA_GIB": "128"},
        )
    with pytest.raises(ValueError, match="exceeds the CPU quota 16"):
        SchedulerSettings.from_env(
            extract_workers=16,
            compute_workers=17,
            environ={"SIRUI_CPU_QUOTA": "16", "SIRUI_MEM_QUOTA_GIB": "128"},
        )
    with pytest.raises(ValueError, match="greater than or equal"):
        SchedulerSettings.from_env(
            compute_workers=8,
            compute_queue_depth=7,
            environ={"SIRUI_CPU_QUOTA": "16", "SIRUI_MEM_QUOTA_GIB": "128"},
        )
    with pytest.raises(ValueError, match="one-day estimate"):
        SchedulerSettings(
            quota=ResourceQuota(cpu_cores=16, memory_gib=16),
            extract_workers=16,
            estimated_day_gib=13,
        )
    with pytest.raises(ValueError, match="SIRUI_CPU_QUOTA"):
        ResourceQuota.from_env(
            {"SIRUI_CPU_QUOTA": "all", "SIRUI_MEM_QUOTA_GIB": "128"}
        )

    source = inspect.getsource(__import__("snapshot.scheduler", fromlist=["dummy"]))
    assert "os.cpu_count" not in source
    assert "psutil" not in source
    assert "nproc" not in source
    assert "ProcessPoolExecutor" in source


def test_scheduler_rejects_table_parser_parallelism_above_cpu_quota() -> None:
    scheduler = DailyScheduler(
        _settings(parser_threads_per_stream=4),
        loader=lambda plan, **_kwargs: _raw_day(plan),
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.register("budget", _Consumer("budget"))

    with pytest.raises(ValueError, match="stream query parallelism.*CPU quota"):
        scheduler.run(
            [
                QueryPlan.create(
                    "2024-01-02",
                    ["000001"],
                    table_parallelism=3,
                )
            ]
        )


def test_one_daily_load_feeds_multiple_consumers_and_queries_each_table_once(monkeypatch) -> None:
    query_calls: list[tuple[str, str, tuple[str, ...] | None, int]] = []

    def fake_iter(spec, **kwargs):
        query_calls.append(
            (spec.date, spec.table, spec.codes, kwargs["arrow_threads"])
        )
        for code in spec.codes or ():
            kwargs["metrics"].rows += 1
            frame = pd.DataFrame(
                {
                    column: [code if column == "code" else 1]
                    for column in TABLE_COLUMNS[spec.table]
                }
            )
            yield code, frame

    monkeypatch.setattr(query_plan_module, "iter_table_by_code", fake_iter)
    first = _Consumer("lowlat")
    second = _Consumer("algobench")
    scheduler = DailyScheduler(
        _settings(),
        loader=query_plan_module.load_raw_day,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.register("lowlat", first)
    scheduler.register("algobench", second)
    plans = [
        QueryPlan.create(day, ["000001", "000002"])
        for day in ("2024-01-02", "2024-01-03")
    ]

    result = scheduler.run(plans)

    assert sorted(query_calls) == sorted(
        (day, table, ("000001", "000002"), 4)
        for day in ("2024-01-02", "2024-01-03")
        for table in ("order", "trade", "cancel")
    )
    assert len(result.tasks) == 8
    assert {task.status for task in result.tasks} == {"done"}
    assert all(task.parent_prepare_and_submit is not None for task in result.tasks)
    assert all(task.queue_wait is not None for task in result.tasks)
    assert all(task.worker_execution is not None for task in result.tasks)
    assert all(task.parent_receive is not None for task in result.tasks)
    assert len(first.calls) == 4
    assert len(second.calls) == 4


def test_streaming_dispatches_buffered_work_while_the_input_iterator_waits():
    second_completed = threading.Event()
    closed = threading.Event()
    def loader(plan, **kwargs):
        try:
            for code, rows in [('000001',3),('000002',2),('000003',1)]:
                yield RawCodeFrames(date=plan.date, code=code,
                    order=pd.DataFrame({'seq':range(rows)}), trade=pd.DataFrame(), cancel=pd.DataFrame())
            assert second_completed.wait(2), 'ready work must continue while input waits'
        finally:
            closed.set()
    def consumer(item):
        if item.code == '000002':second_completed.set()
        return ConsumerOutput()
    scheduler = DailyScheduler(SchedulerSettings(quota=ResourceQuota(cpu_cores=4,memory_gib=64),
        compute_workers=1,compute_queue_depth=1,parser_threads_per_stream=1,streaming_priority_lookahead=3),
        streaming_loader=loader,compute_executor_factory=ThreadPoolExecutor)
    scheduler.register('test',consumer)
    result=scheduler.run([QueryPlan.create('2024-01-02',['000001','000002','000003'],table_parallelism=3)])
    assert closed.is_set() and second_completed.is_set()
    assert len(result.tasks)==3 and all(task.status=='done' for task in result.tasks)


def test_single_day_stream_overlaps_query_drain_and_compute() -> None:
    first_compute_started = threading.Event()
    overlap_observed = threading.Event()
    stream_calls: list[str] = []

    def frame(code: str) -> pd.DataFrame:
        return pd.DataFrame({"code": [code], "seq": [1]})

    def streaming_loader(plan, **kwargs):
        stream_calls.append(plan.date)
        assert kwargs["arrow_threads"] == 1
        yield RawCodeFrames(
            date=plan.date,
            code="000001",
            order=frame("000001"),
            trade=frame("000001"),
            cancel=frame("000001"),
        )
        if first_compute_started.wait(timeout=2.0):
            overlap_observed.set()
        yield RawCodeFrames(
            date=plan.date,
            code="000002",
            order=frame("000002"),
            trade=frame("000002"),
            cancel=frame("000002"),
        )

    class StreamingConsumer:
        def __call__(self, item: CodeDayInput) -> ConsumerOutput:
            if item.code == "000001":
                first_compute_started.set()
            return ConsumerOutput()

    scheduler = DailyScheduler(
        _settings(
            compute_workers=8,
            compute_queue_depth=10,
            parser_threads_per_stream=4,
        ),
        loader=query_plan_module.load_raw_day,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.streaming_loader = streaming_loader
    scheduler.register("streaming", StreamingConsumer())
    result = scheduler.run(
        [
            QueryPlan.create(
                "2024-01-02",
                ["000001", "000002"],
                table_parallelism=3,
                stream_query_shards_by_table={"order": 2},
                shared_stream_parser_budget=True,
            )
        ]
    )

    assert stream_calls == ["2024-01-02"]
    assert overlap_observed.is_set()
    assert result.dates[0].status == "done"
    assert [task.code for task in result.tasks] == ["000001", "000002"]
    assert result.submitted_stock_frames == 2
    assert result.completed_stock_frames_released == 2
    assert result.compute_payloads_in_flight == 0


def test_streaming_compute_uses_mixed_budget_until_extraction_finishes():
    source_done, mixed_started = threading.Event(), threading.Event()
    pure_barrier = threading.Barrier(4)
    lock = threading.Lock()
    active = started = peak = 0
    worker_limits = []
    codes = tuple(f"{i:06}" for i in range(1, 7))
    def loader(plan, **kwargs):
        for index, code in enumerate(codes):
            frame = pd.DataFrame(dict(code=[code], seq=[1]))
            yield RawCodeFrames(plan.date, code, frame, frame, frame)
            if index == 3:
                assert mixed_started.wait(3)
                with lock:
                    assert started == 2 and active == 2
        source_done.set()
    class Consumer:
        def __call__(self, item):
            nonlocal active, started, peak
            with lock:
                active += 1; started += 1; ordinal = started
                peak = max(peak, active)
                if started == 2: mixed_started.set()
                if not source_done.is_set(): assert active <= 2
            assert source_done.wait(3)
            if ordinal <= 4: pure_barrier.wait(timeout=3)
            with lock: active -= 1
            return ConsumerOutput()
    def executor(**kwargs):
        worker_limits.append(kwargs["max_workers"])
        return ThreadPoolExecutor(**kwargs)
    settings = SchedulerSettings(ResourceQuota(4, 64), extract_workers=1, compute_workers=2,
        compute_queue_depth=4, parser_threads_per_stream=2,
        streaming_compute_workers_after_extraction=4)
    scheduler = DailyScheduler(settings, compute_executor_factory=executor)
    scheduler.streaming_loader = loader
    scheduler.register("factor", Consumer())
    result = scheduler.run([QueryPlan.for_research("2026-04-22", codes, tables=("order", "trade", "cancel"))])
    assert worker_limits == [4] and peak == 4
    assert result.max_busy_workers_observed == 4
    assert sorted(row.code for row in result.tasks) == list(codes)
    assert result.compute_payloads_in_flight == 0


@pytest.mark.parametrize("after_extraction,queue_depth", [(1, 4), (5, 6), (4, 3)])
def test_streaming_compute_phase_capacity_respects_quota_and_queue(after_extraction, queue_depth):
    with pytest.raises(ValueError):
        SchedulerSettings(ResourceQuota(4, 64), compute_workers=2,
            compute_queue_depth=queue_depth,
            streaming_compute_workers_after_extraction=after_extraction)


@pytest.mark.parametrize("lookahead,after_extraction", [(3, False), (1, True)])
def test_single_day_stream_prioritizes_heavy_items_within_lookahead(lookahead, after_extraction) -> None:
    calls: list[str] = []

    def frame(code: str, rows: int) -> pd.DataFrame:
        return pd.DataFrame({"code": [code] * rows, "seq": range(rows)})

    def streaming_loader(plan, **_kwargs):
        for code, rows in (("000001", 1), ("000002", 5), ("000003", 2)):
            yield RawCodeFrames(
                date=plan.date,
                code=code,
                order=frame(code, rows),
                trade=frame(code, rows),
                cancel=frame(code, rows),
            )

    class RecordingConsumer:
        def __call__(self, item: CodeDayInput) -> ConsumerOutput:
            calls.append(item.code)
            return ConsumerOutput()

    settings = SchedulerSettings(
        quota=ResourceQuota(cpu_cores=8, memory_gib=64),
        extract_workers=2,
        compute_workers=1,
        compute_queue_depth=1,
        parser_threads_per_stream=1,
        streaming_priority_lookahead=lookahead,
        streaming_dispatch_after_extraction=after_extraction,
    )
    scheduler = DailyScheduler(
        settings,
        loader=query_plan_module.load_raw_day,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.streaming_loader = streaming_loader
    scheduler.register("streaming", RecordingConsumer())
    scheduler.run(
        [
            QueryPlan.create(
                "2024-01-02",
                ["000001", "000002", "000003"],
                table_parallelism=3,
            )
        ]
    )

    assert calls == ["000002", "000003", "000001"]


@pytest.mark.parametrize('early', [False, True])
def test_next_day_notification_can_precede_the_current_stock_backlog(early):
    from snapshot.day_pipeline import SharedCompute
    extracted, started, release, notified = (threading.Event() for _ in range(4))
    completed, notifications = [], []
    codes = ('000001', '000002', '000003')

    def streaming_loader(plan, **_kwargs):
        for code in codes:
            frame = pd.DataFrame({'code': [code], 'seq': [1]})
            yield RawCodeFrames(date=plan.date, code=code, order=frame, trade=frame, cancel=frame)
        extracted.set()

    def consume(item):
        started.set()
        assert release.wait(3)
        completed.append(item.code)
        return ConsumerOutput()

    settings = SchedulerSettings(ResourceQuota(4, 64), extract_workers=1, compute_workers=1,
        compute_queue_depth=1, parser_threads_per_stream=1, streaming_dispatch_after_extraction=True,
        streaming_next_day_after_extraction=early)
    with ThreadPoolExecutor(max_workers=1) as workers, ThreadPoolExecutor(max_workers=1) as driver:
        shared = SharedCompute(workers, workers=1, memory_bytes=1_000_000)

        def notify(day):
            assert extracted.is_set() and shared.external_slots == 0
            notifications.append((day, tuple(completed)))
            notified.set()

        scheduler = DailyScheduler(settings, loader=query_plan_module.load_raw_day,
            streaming_loader=streaming_loader, compute_executor_factory=shared.borrow,
            shared_compute=shared, streaming_tail=notify, stop_on_failed_streaming_date=True)
        scheduler.register('stock', consume)
        future = driver.submit(scheduler.run, [QueryPlan.create('2024-01-02', codes, table_parallelism=3)])
        try:
            assert started.wait(3), future.result(timeout=0) if future.done() else 'stock worker did not start'
            if early:
                assert notified.wait(3)
                assert not completed and not future.done()
            else:
                assert not notified.is_set()
        finally:
            release.set()
        result = future.result(timeout=3)
        assert len(notifications) == 1 and sorted(completed) == list(codes)
        assert all(row.status == 'done' for row in result.tasks)
        assert shared.snapshot()['active_tasks'] == 0
        assert shared.snapshot()['reserved_bytes'] == 0


def test_next_day_extraction_setting_requires_a_boolean():
    with pytest.raises(ValueError, match='streaming_next_day_after_extraction must be boolean'):
        SchedulerSettings(ResourceQuota(16, 64), streaming_next_day_after_extraction=1)


@pytest.mark.parametrize("observe", [False, True])
def test_multi_day_stream_reuses_compute_pool_and_commits_each_day(observe) -> None:
    stream_calls: list[str] = []
    executor_workers: list[int] = []
    committed: list[tuple[str, tuple[str, ...]]] = []
    completed = []
    side_jobs = []
    shared_executors = []
    extracted, completion_phases = set(), []

    def frame(code: str) -> pd.DataFrame:
        return pd.DataFrame({"code": [code], "seq": [1]})

    def streaming_loader(plan, **kwargs):
        stream_calls.append(plan.date)
        assert kwargs["arrow_threads"] == 1
        for code in ("000001", "000002"):
            yield RawCodeFrames(
                date=plan.date,
                code=code,
                order=frame(code),
                trade=frame(code),
                cancel=frame(code),
            )
        extracted.add(plan.date)

    def compute_executor_factory(*, max_workers: int):
        executor_workers.append(max_workers)
        pool = ThreadPoolExecutor(max_workers=max_workers)
        shared_executors.append(pool)
        return pool

    def receive(records, executor, *, extraction_finished):
        assert executor is shared_executors[0]
        assert extraction_finished == (records[0].date in extracted)
        completion_phases.append(extraction_finished)
        completed.extend((record.date, record.code, record.payload) for record in records)
        if extraction_finished:
            side_jobs.append(executor.submit(lambda: "published"))

    scheduler = DailyScheduler(
        _settings(
            compute_workers=2,
            compute_queue_depth=4,
            parser_threads_per_stream=4,
        ),
        loader=query_plan_module.load_raw_day,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=compute_executor_factory,
        completed_code_sink=receive if observe else None,
    )
    scheduler.streaming_loader = streaming_loader
    scheduler.register("streaming", _Consumer("streaming"))
    plans = [
        QueryPlan.create(
            day,
            ["000001", "000002"],
            table_parallelism=3,
            shared_stream_parser_budget=True,
        )
        for day in ("2024-01-02", "2024-01-03")
    ]

    result = scheduler.run(
        plans,
        on_day_complete=lambda date, records: committed.append(
            (date.date, tuple(record.code for record in records))
        ),
    )

    assert stream_calls == ["2024-01-02", "2024-01-03"]
    assert executor_workers == [2]
    assert [record.status for record in result.dates] == ["done", "done"]
    assert [record.date for record in result.tasks] == [
        "2024-01-02",
        "2024-01-02",
        "2024-01-03",
        "2024-01-03",
    ]
    assert committed == [
        ("2024-01-02", ("000001", "000002")),
        ("2024-01-03", ("000001", "000002")),
    ]
    assert result.max_materialized_days_observed == 1
    assert result.submitted_stock_frames == 4
    assert result.completed_stock_frames_released == 4
    assert result.compute_payloads_in_flight == 0
    assert all(record.payload is None for record in result.tasks)
    assert len(completed) == (4 if observe else 0)
    if observe:
        assert {(day, code) for day, code, _ in completed} == {
            (day, code) for day in ("2024-01-02", "2024-01-03") for code in ("000001", "000002")}
        assert all(payload["private_payload"] == code for _, code, payload in completed)
        assert any(completion_phases)
        assert [job.result() for job in side_jobs] == ["published"] * sum(completion_phases)


def test_streaming_memory_admission_overlaps_fitting_stocks_and_releases_failures():
    small_started = threading.Event()
    mutex = threading.Lock()
    active_rows = peak_rows = 0
    calls = []

    def loader(plan, **kwargs):
        for code, count in (("000001", 7), ("000002", 6), ("000003", 3), ("000004", 0)):
            yield RawCodeFrames(date=plan.date, code=code,
                order=pd.DataFrame({"seq": range(count)}), trade=pd.DataFrame(), cancel=pd.DataFrame())

    def consumer(item):
        nonlocal active_rows, peak_rows
        with mutex:
            calls.append(item.code)
            active_rows += item.input_rows
            peak_rows = max(peak_rows, active_rows)
        try:
            if item.code == "000001":
                assert small_started.wait(3), "fitting stock must overlap the heavy stock"
                raise RuntimeError("stock consumer failure")
            if item.code == "000003":
                small_started.set()
            return ConsumerOutput()
        finally:
            with mutex:
                active_rows -= item.input_rows

    settings = SchedulerSettings(quota=ResourceQuota(cpu_cores=4, memory_gib=64),
        compute_workers=3, compute_queue_depth=4, parser_threads_per_stream=1, streaming_priority_lookahead=3,
        streaming_memory_budget_bytes=10, streaming_memory_bytes_per_input_row=1)
    scheduler = DailyScheduler(settings, compute_executor_factory=ThreadPoolExecutor)
    scheduler.streaming_loader = loader
    scheduler.register("test", consumer)
    outcome = scheduler.run([QueryPlan.create("2024-01-02", ["000001", "000002", "000003", "000004"], table_parallelism=3)])
    assert calls == ["000001", "000003", "000002"]
    assert peak_rows <= 10 and active_rows == 0
    assert outcome.submitted_stock_frames == outcome.completed_stock_frames_released == 3
    assert outcome.compute_payloads_in_flight == 0
    assert len(outcome.tasks) == 4
    assert sum(record.status == "failed" for record in outcome.tasks) == 1


@pytest.mark.parametrize("budget,row_bytes", [(10, 0), (0, 1), (-1, 1), (10, .5), (60 * 1024**3, 1)])
def test_streaming_memory_admission_rejects_incomplete_or_excessive_settings(budget, row_bytes):
    with pytest.raises(ValueError):
        SchedulerSettings(quota=ResourceQuota(cpu_cores=16, memory_gib=64),
            streaming_memory_budget_bytes=budget, streaming_memory_bytes_per_input_row=row_bytes)


def test_streaming_memory_admission_rejects_oversized_stock_before_submission():
    settings = SchedulerSettings(quota=ResourceQuota(cpu_cores=4, memory_gib=64), compute_workers=1,
        streaming_memory_budget_bytes=10, streaming_memory_bytes_per_input_row=2)
    scheduler = DailyScheduler(settings, compute_executor_factory=ThreadPoolExecutor)
    def loader(plan, **kwargs):
        yield RawCodeFrames(date=plan.date, code="000001", order=pd.DataFrame({"seq": range(6)}),
            trade=pd.DataFrame(), cancel=pd.DataFrame())
    scheduler.streaming_loader = loader
    scheduler.register("test", _Consumer("test"))
    with ThreadPoolExecutor(max_workers=1) as executor, pytest.raises(ValueError, match="estimated compute bytes 12"):
        scheduler._consume_code_stream(QueryPlan.create("2024-01-02", ["000001"]),
            compute_executor=executor, failure_path=None, progress_path=None)


def test_streaming_custom_estimate_preserves_tail_reservation_before_submission():
    scheduler = DailyScheduler(SchedulerSettings(quota=ResourceQuota(4,64),compute_workers=1,
        streaming_memory_budget_bytes=10,streaming_memory_bytes_per_input_row=1),
        streaming_memory_estimator=lambda item:12)
    scheduler.streaming_loader=lambda plan,**kwargs:iter([RawCodeFrames(date=plan.date,code='000001',
        order=pd.DataFrame({'seq':[1]}),trade=pd.DataFrame(),cancel=pd.DataFrame())])
    scheduler.register('test',_Consumer('test'))
    with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(ValueError,match='compute bytes 12'):
        scheduler._consume_code_stream(QueryPlan.create('2024-01-02',['000001']),
            compute_executor=pool,failure_path=None,progress_path=None)


def test_streaming_input_adapter_cannot_replace_original_rows():
    scheduler=DailyScheduler(SchedulerSettings(quota=ResourceQuota(4,64),compute_workers=1),
        streaming_input_factory=lambda raw:CodeDayInput(date=raw.date,code=raw.code,
            order=raw.order.copy(),trade=raw.trade,cancel=raw.cancel))
    scheduler.streaming_loader=lambda plan,**kwargs:iter([RawCodeFrames(date=plan.date,code='000001',
        order=pd.DataFrame({'seq':[1]}),trade=pd.DataFrame(),cancel=pd.DataFrame())])
    scheduler.register('test',_Consumer('test'))
    with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(ValueError,match='original frames'):
        scheduler._consume_code_stream(QueryPlan.create('2024-01-02',['000001']),
            compute_executor=pool,failure_path=None,progress_path=None)


def test_streaming_parent_buffer_applies_backpressure_while_worker_is_busy():
    fifth, sixth=threading.Event(),threading.Event()
    def loader(plan,**kwargs):
        for i in range(1,9):
            if i==5:fifth.set()
            if i==6:sixth.set()
            yield RawCodeFrames(date=plan.date,code=f'{i:06}',order=pd.DataFrame({'seq':[1,2]}),
                trade=pd.DataFrame(),cancel=pd.DataFrame())
    def consume(item):
        if item.code=='000001':
            assert fifth.wait(3)
            assert not sixth.is_set()
        return ConsumerOutput()
    scheduler=DailyScheduler(SchedulerSettings(quota=ResourceQuota(4,64),compute_workers=1,
        compute_queue_depth=1),streaming_loader=loader,streaming_buffer_limit_bytes=64)
    scheduler.register('test',consume)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result=scheduler._consume_code_stream(QueryPlan.create('2024-01-02',[f'{i:06}' for i in range(1,9)]),
            compute_executor=pool,failure_path=None,progress_path=None)
    assert len(result.consume.records)==8
    assert result.consume.raw_day_parent_retained_bytes_peak<=64
    assert result.consume.raw_day_parent_retained_bytes_current==0


def test_streaming_memory_admission_rejects_materialized_plan():
    scheduler = DailyScheduler(SchedulerSettings(quota=ResourceQuota(cpu_cores=16, memory_gib=64),
        streaming_memory_budget_bytes=10, streaming_memory_bytes_per_input_row=1))
    scheduler.register("test", _Consumer("test"))
    with pytest.raises(ValueError, match="explicit three-table streaming plans"):
        scheduler.run([QueryPlan.create("2024-01-02", ["000001"])])


def test_streaming_memory_admission_reserves_capacity_for_waiting_heavy_stock():
    release = threading.Event()
    submitted = []
    class RecordingPool(ThreadPoolExecutor):
        def submit(self, fn, *args, **kwargs):
            submitted.append(args[0].code)
            return super().submit(fn, *args, **kwargs)

    def loader(plan, **kwargs):
        try:
            for code, count in (("000001", 3), ("000002", 3), ("000003", 3), ("000004", 7), ("000005", 1)):
                yield RawCodeFrames(date=plan.date, code=code, order=pd.DataFrame({"seq": range(count)}),
                    trade=pd.DataFrame(), cancel=pd.DataFrame())
            assert "000005" not in submitted, "backfill must allow capacity to drain for the heavy stock"
        finally:
            release.set()

    def consumer(item):
        if item.code in ("000001", "000002", "000003"):
            assert release.wait(3)
        return ConsumerOutput()

    scheduler = DailyScheduler(SchedulerSettings(quota=ResourceQuota(cpu_cores=4, memory_gib=64),
        compute_workers=4, compute_queue_depth=4, streaming_memory_budget_bytes=10,
        streaming_memory_bytes_per_input_row=1))
    scheduler.streaming_loader = loader
    scheduler.register("test", consumer)
    with RecordingPool(max_workers=4) as pool:
        result = scheduler._consume_code_stream(QueryPlan.create("2024-01-02", [f"00000{i}" for i in range(1,6)]),
            compute_executor=pool, failure_path=None, progress_path=None)
    assert submitted == [f"00000{i}" for i in range(1,6)]
    assert len(result.consume.records) == 5


def test_publication_workers_resolve_defaults_and_respect_resource_quota():
    defaults = SchedulerSettings(quota=ResourceQuota(cpu_cores=4, memory_gib=64), compute_workers=2)
    assert defaults.derived_publication_workers == 2
    explicit = SchedulerSettings(quota=ResourceQuota(cpu_cores=16, memory_gib=64), compute_workers=2,
        derived_publication_workers=8)
    assert explicit.derived_publication_workers == 8
    for cores, workers in ((4, 8), (32, 17)):
        with pytest.raises(ValueError, match="publication workers exceed"):
            SchedulerSettings(quota=ResourceQuota(cpu_cores=cores, memory_gib=64), compute_workers=2,
                derived_publication_workers=workers)


def test_heavy_codes_are_submitted_first_but_results_remain_code_sorted() -> None:
    plan = QueryPlan.create(
        "2024-01-02",
        ["000001", "000002", "000003", "000004"],
    )
    row_counts = {
        "000001": 1,
        "000002": 9,
        "000003": 9,
        "000004": 3,
    }
    tables = {}
    for table, columns in TABLE_COLUMNS.items():
        tables[table] = {}
        for code, count in row_counts.items():
            size = count if table == "order" else 0
            tables[table][code] = pd.DataFrame(
                {
                    column: (
                        [code] * size
                        if column == "code"
                        else range(size)
                    )
                    for column in columns
                }
            )
    raw = RawDaySlice(plan=plan, table_frames=tables)
    observed: list[str] = []

    class OrderedConsumer:
        def __call__(self, item: CodeDayInput) -> ConsumerOutput:
            observed.append(item.code)
            return ConsumerOutput()

    scheduler = DailyScheduler(
        _settings(compute_workers=1, compute_queue_depth=4),
        loader=lambda *_args, **_kwargs: raw,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.register("ordered", OrderedConsumer())

    result = scheduler.run([plan])

    assert observed == ["000002", "000003", "000004", "000001"]
    assert [task.code for task in result.tasks] == [
        "000001",
        "000002",
        "000003",
        "000004",
    ]
    assert result.max_materialized_days_observed == 1


def test_next_day_extract_overlaps_current_day_compute() -> None:
    second_day_loaded = threading.Event()
    overlap_observed = threading.Event()

    def loader(plan, **_kwargs):
        if plan.date == "2024-01-03":
            second_day_loaded.set()
        return _raw_day(plan)

    class OverlapConsumer:
        def __call__(self, item: CodeDayInput) -> ConsumerOutput:
            if item.date == "2024-01-02" and second_day_loaded.wait(timeout=1.0):
                overlap_observed.set()
            return ConsumerOutput()

    scheduler = DailyScheduler(
        _settings(compute_workers=1),
        loader=loader,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.register("overlap", OverlapConsumer())

    result = scheduler.run(
        [
            QueryPlan.create("2024-01-02", ["000001"]),
            QueryPlan.create("2024-01-03", ["000001"]),
        ]
    )

    assert overlap_observed.is_set()
    assert result.max_materialized_days_observed == 2


def test_day_callback_receives_payload_then_scheduler_releases_it() -> None:
    observed: list[tuple[str, tuple[str, ...]]] = []
    scheduler = DailyScheduler(
        _settings(compute_workers=1),
        loader=lambda plan, **_kwargs: _raw_day(plan),
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.register("callback", _Consumer("callback"))

    def on_day_complete(date_record, records):
        observed.append(
            (
                date_record.date,
                tuple(record.payload["private_payload"] for record in records),
            )
        )

    result = scheduler.run(
        [
            QueryPlan.create("2024-01-02", ["000001"]),
            QueryPlan.create("2024-01-03", ["000001"]),
        ],
        on_day_complete=on_day_complete,
    )

    assert observed == [
        ("2024-01-02", ("000001",)),
        ("2024-01-03", ("000001",)),
    ]
    assert all(task.payload is None for task in result.tasks)
    assert result.retained_task_payload_bytes == 0
    assert result.day_callback_seconds >= 0.0
    assert result.day_commit_seconds >= 0.0


def test_day_callback_failure_stops_before_later_day_and_resume_recomputes(
    tmp_path,
) -> None:
    committed = tmp_path / "committed"
    callback_dates: list[str] = []

    def callback(date_record, _records):
        callback_dates.append(date_record.date)
        if date_record.date == "2024-01-03":
            raise RuntimeError("synthetic day finalizer failure")
        committed.mkdir(exist_ok=True)
        (committed / date_record.date).write_text("committed", encoding="utf-8")

    scheduler = DailyScheduler(
        _settings(compute_workers=1),
        loader=lambda plan, **_kwargs: _raw_day(plan),
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.register("callback", _Consumer("callback"))
    plans = [
        QueryPlan.create(day, ["000001"])
        for day in ("2024-01-02", "2024-01-03", "2024-01-04")
    ]

    with pytest.raises(RuntimeError, match="synthetic day finalizer failure"):
        scheduler.run(plans, on_day_complete=callback)

    assert callback_dates == ["2024-01-02", "2024-01-03"]
    assert sorted(path.name for path in committed.iterdir()) == ["2024-01-02"]
    remaining = [
        plan for plan in plans if not (committed / plan.date).is_file()
    ]
    assert [plan.date for plan in remaining] == ["2024-01-03", "2024-01-04"]


def test_failures_and_empty_stock_days_are_isolated_and_manifest_has_no_payload(tmp_path) -> None:
    def loader(plan, **_kwargs):
        if plan.date == "2024-01-03":
            raise RuntimeError("synthetic extraction failure")
        return _raw_day(plan, codes=("000001",))

    good = _Consumer("good")
    flaky = _Consumer("flaky", fail_code="000001")
    dependent = _Consumer("label")
    scheduler = DailyScheduler(
        _settings(),
        loader=loader,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.register("good", good)
    scheduler.register("flaky", flaky)
    scheduler.register(
        "label",
        dependent,
        depends_on_success_of=("flaky",),
    )
    manifest = tmp_path / "scheduler_manifest.jsonl"

    result = scheduler.run(
        [
            QueryPlan.create("2024-01-02", ["000001", "000002"]),
            QueryPlan.create("2024-01-03", ["000001", "000002"]),
            QueryPlan.create("2024-01-04", ["000001", "000002"]),
        ],
        manifest_path=manifest,
    )

    assert [record.status for record in result.dates] == [
        "failed",
        "failed",
        "failed",
    ]
    by_key = {
        (task.date, task.code, task.consumer): task.status for task in result.tasks
    }
    assert by_key[("2024-01-02", "000001", "good")] == "done"
    assert by_key[("2024-01-02", "000001", "flaky")] == "failed"
    assert (
        by_key[("2024-01-02", "000001", "label")]
        == "skipped_dependency_failed"
    )
    assert by_key[("2024-01-02", "000002", "good")] == "skipped_no_data"
    assert ("2024-01-03", "000001", "good") not in by_key
    assert dependent.calls == []

    lines = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["retry_scope"].startswith("whole date/table")
    failure_path = tmp_path / "scheduler_manifest.failures.jsonl"
    assert result.failure_jsonl_path == str(failure_path)
    failures = [
        json.loads(line)
        for line in failure_path.read_text(encoding="utf-8").splitlines()
    ]
    assert len(failures) == 2
    assert {row["date"] for row in failures} == {
        "2024-01-02",
        "2024-01-04",
    }
    assert {row["consumer"] for row in failures} == {"flaky"}
    assert all(row["schema_version"] == "consumer-failure-event-v1" for row in failures)
    assert all(row["exception_type"] == "RuntimeError" for row in failures)
    assert all("synthetic flaky failure" in row["traceback"] for row in failures)
    assert lines[0]["failure_jsonl_path"] == str(failure_path)
    progress_path = tmp_path / "scheduler_manifest.progress.jsonl"
    assert result.progress_jsonl_path == str(progress_path)
    progress = [
        json.loads(line)
        for line in progress_path.read_text(encoding="utf-8").splitlines()
    ]
    assert lines[0]["progress_jsonl_path"] == str(progress_path)
    assert {
        "stock_task_start",
        "consumer_start",
        "consumer_complete",
        "consumer_failed",
        "consumer_skipped",
        "stock_task_complete",
    }.issubset({row["event_type"] for row in progress})
    assert all(
        {
            "schema_version",
            "timestamp",
            "event_type",
            "pid",
            "date",
            "code",
            "consumer",
            "input_rows",
            "elapsed_seconds",
            "status",
            "details",
        }.issubset(row)
        for row in progress
    )
    assert all(
        row["schema_version"] == "worker-progress-event-v1"
        for row in progress
    )
    assert all("payload" not in line for line in lines)
    assert "private_payload" not in manifest.read_text(encoding="utf-8")


def test_progress_jsonl_is_process_safe_without_nul_holes(tmp_path) -> None:
    path = tmp_path / "scheduler.progress.jsonl"
    workers = 6
    rows_per_worker = 40
    context = multiprocessing.get_context("spawn")

    processes = [
        context.Process(
            target=_append_progress_rows,
            args=(str(path), worker, rows_per_worker),
        )
        for worker in range(workers)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=30)
        assert process.exitcode == 0

    raw = path.read_bytes()
    assert b"\0" not in raw
    rows = [
        json.loads(line)
        for line in raw.decode("utf-8").splitlines()
        if line
    ]
    assert len(rows) == workers * rows_per_worker
    assert {
        (int(row["worker"]), int(row["row"])) for row in rows
    } == {
        (worker, row)
        for worker in range(workers)
        for row in range(rows_per_worker)
    }


def test_four_day_run_bounds_materialized_days_and_records_manifest(
    tmp_path,
) -> None:
    codes = tuple(f"{value:06d}" for value in range(1, 13))
    consumer = _Consumer("slow")

    def loader(plan, **_kwargs):
        time.sleep(0.01)
        return _raw_day(
            plan,
            rows_per_table_code=512,
        )

    original_call = consumer.__call__

    class SlowConsumer:
        def __call__(self, item: CodeDayInput) -> ConsumerOutput:
            time.sleep(0.02)
            return original_call(item)

    settings = _settings(
        extract_workers=4,
        compute_workers=8,
        parser_threads_per_stream=8,
    )
    scheduler = DailyScheduler(
        settings,
        loader=loader,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.register("slow", SlowConsumer())
    plans = [
        QueryPlan.create(day, codes)
        for day in ("2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05")
    ]
    manifest = tmp_path / "scheduler_manifest.jsonl"

    result = scheduler.run(plans, manifest_path=manifest)

    assert [record.status for record in result.dates] == ["done"] * 4
    assert len(result.tasks) == len(plans) * len(codes)
    assert result.max_materialized_days_observed <= 2
    assert result.max_compute_tasks_in_flight_observed == 12
    assert result.max_busy_workers_observed == 8
    header = json.loads(manifest.read_text(encoding="utf-8").splitlines()[0])
    assert header["extract_workers"] == 4
    assert header["compute_workers"] == 8
    assert header["parser_threads_per_stream"] == 8
    assert header["compute_queue_depth"] == 32
    assert header["materialized_day_limit"] == 2
    assert header["worker_internal_threads"] == 1
    assert header["max_materialized_days_observed"] <= 2
    assert header["max_compute_tasks_in_flight_observed"] == 12
    assert header["max_busy_workers_observed"] == 8
    assert header["raw_day_parent_retained_bytes_current"] == 0
    assert header["raw_day_parent_retained_bytes_peak"] > 0
    assert header["submitted_stock_frames"] == 48
    assert header["completed_stock_frames_released"] == 48
    assert header["compute_payloads_in_flight"] == 0
    assert header["compute_payloads_in_flight_peak"] == 12
    assert header["retained_accounting_seconds"] >= 0.0
    assert header["retained_accounting_measured_frame_count"] == 144
    assert header["scheduler_queue_fill_seconds"] >= 0.0
    assert header["scheduler_initial_queue_fill_seconds"] >= 0.0
    assert header["scheduler_queue_ramp_seconds"] >= 0.0


def test_progress_uses_hot_path_and_is_persisted_once_with_checkpoint(
    tmp_path,
) -> None:
    plan = QueryPlan.create("2024-01-02", ["000001", "000002"])
    scheduler = DailyScheduler(
        _settings(compute_workers=1, compute_queue_depth=2),
        loader=lambda plan, **_kwargs: _raw_day(plan),
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.register("progress", _Consumer("progress"))
    manifest = tmp_path / "persistent" / "scheduler.jsonl"
    persistent_progress = manifest.with_name("scheduler.progress.jsonl")
    hot_progress = tmp_path / "hot" / "scheduler.progress.jsonl"

    result = scheduler.run(
        [plan],
        manifest_path=manifest,
        progress_path=persistent_progress,
        progress_hot_path=hot_progress,
        progress_checkpoint_interval_seconds=0.0,
    )

    checkpoint = persistent_progress.with_suffix(".checkpoint.json")
    assert result.progress_jsonl_path == str(persistent_progress)
    assert result.progress_hot_jsonl_path == str(hot_progress)
    assert result.progress_checkpoint_path == str(checkpoint)
    persisted = persistent_progress.read_bytes()
    assert persisted
    assert not hot_progress.exists()
    checkpoint_payload = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert checkpoint_payload["schema_version"] == "worker-progress-checkpoint-v1"
    assert checkpoint_payload["final"] is True
    assert checkpoint_payload["source_size_bytes"] == len(persisted)
    assert checkpoint_payload["persisted_size_bytes"] == persistent_progress.stat().st_size


def test_materialization_permit_survives_loader_and_consumer_failures() -> None:
    def loader(plan, **_kwargs):
        if plan.date == "2024-01-03":
            raise RuntimeError("synthetic loader failure")
        return _raw_day(plan)

    scheduler = DailyScheduler(
        _settings(
            extract_workers=4,
            compute_workers=8,
            parser_threads_per_stream=8,
        ),
        loader=loader,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.register("flaky", _Consumer("flaky", fail_code="000001"))

    result = scheduler.run(
        [
            QueryPlan.create(day, ["000001"])
            for day in (
                "2024-01-02",
                "2024-01-03",
                "2024-01-04",
                "2024-01-05",
            )
        ]
    )

    assert [record.status for record in result.dates] == ["failed"] * 4
    assert [task.date for task in result.tasks] == [
        "2024-01-02",
        "2024-01-04",
        "2024-01-05",
    ]
    assert {task.status for task in result.tasks} == {"failed"}
    assert result.max_materialized_days_observed <= 2


def test_compute_executor_submit_error_releases_materialization_permit(
    monkeypatch,
) -> None:
    releases = 0
    original_release = scheduler_module._MaterializationTracker.release

    def counted_release(tracker) -> None:
        nonlocal releases
        releases += 1
        original_release(tracker)

    class RejectingExecutor(ThreadPoolExecutor):
        def submit(self, *_args, **_kwargs):
            raise RuntimeError("synthetic compute executor rejection")

    monkeypatch.setattr(
        scheduler_module._MaterializationTracker,
        "release",
        counted_release,
    )
    scheduler = DailyScheduler(
        _settings(
            extract_workers=4,
            compute_workers=8,
            parser_threads_per_stream=8,
        ),
        loader=lambda plan, **_kwargs: _raw_day(plan),
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=RejectingExecutor,
    )
    scheduler.register("consumer", _Consumer("consumer"))

    with pytest.raises(
        RuntimeError,
        match="synthetic compute executor rejection",
    ):
        scheduler.run([QueryPlan.create("2024-01-02", ["000001"])])

    assert releases == 1


def test_default_process_pool_executes_picklable_consumer(tmp_path) -> None:
    settings = SchedulerSettings(
        quota=ResourceQuota(cpu_cores=4, memory_gib=64),
        extract_workers=1,
        compute_workers=1,
    )
    scheduler = DailyScheduler(
        settings,
        loader=lambda plan, **_kwargs: _raw_day(plan),
    )
    profile_path = tmp_path / "profile.pstats"
    scheduler.register(
        "process_consumer",
        _Consumer(
            "process_consumer",
            profile_code="000001",
            profile_date="2024-01-02",
            profile_output=profile_path,
        ),
    )

    manifest = tmp_path / "scheduler.jsonl"
    result = scheduler.run(
        [QueryPlan.create("2024-01-02", ["000001"])],
        manifest_path=manifest,
    )

    assert len(result.tasks) == 1
    assert result.tasks[0].status == "done"
    assert result.tasks[0].payload == {"private_payload": "000001"}
    assert profile_path.is_file()
    assert profile_path.stat().st_size > 0
    progress = [
        json.loads(line)
        for line in (tmp_path / "scheduler.progress.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    profile_events = [
        row
        for row in progress
        if row["details"].get("phase") == "worker_profile"
    ]
    assert len(profile_events) == 1
    assert profile_events[0]["pid"] != 0
    assert profile_events[0]["details"]["profile_output"] == str(profile_path)


@pytest.mark.parametrize("tables", [("order", "trade", "cancel"), ("trade",)])
def test_code_range_plans_stream_with_the_full_parser_budget(tables) -> None:
    seen: list[tuple[str, int, int]] = []

    def frame(code: str) -> pd.DataFrame:
        return pd.DataFrame({"code": [code], "seq": [1]})

    def streaming_loader(plan, **kwargs):
        seen.append((plan.date, plan.table_parallelism, kwargs["arrow_threads"]))
        for code in plan.codes:
            yield RawCodeFrames(date=plan.date, code=code, order=frame(code), trade=frame(code), cancel=frame(code))

    scheduler = DailyScheduler(
        _settings(compute_workers=2, compute_queue_depth=4, parser_threads_per_stream=4),
        loader=query_plan_module.load_raw_day,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=lambda *, max_workers: ThreadPoolExecutor(max_workers=max_workers),
    )
    scheduler.streaming_loader = streaming_loader
    scheduler.register("streaming", _Consumer("streaming"))

    result = scheduler.run(
        [QueryPlan.for_research("2024-01-02", ["000001", "000002"], tables=tables,
                               code_range_page_size=1)]
    )

    assert seen == [("2024-01-02", 1, 4)]
    assert [record.status for record in result.dates] == ["done"]
    assert sorted(record.code for record in result.tasks) == ["000001", "000002"]


@pytest.mark.parametrize('failure', ['loader', 'consumer'])
def test_streaming_date_failure_stops_before_loading_later_date(failure) -> None:
    loaded = []
    committed = []
    pools = []

    def streaming_loader(plan, **kwargs):
        loaded.append(plan.date)
        if failure == 'loader' and plan.date == '2024-01-03':
            raise ValueError('synthetic ledger mismatch')
        frame = pd.DataFrame({'code': ['000001'], 'seq': [1]})
        yield RawCodeFrames(date=plan.date, code='000001', order=frame, trade=frame, cancel=frame)

    def consume(item):
        if failure == 'consumer' and item.date == '2024-01-03':
            raise ValueError('synthetic ledger mismatch')
        return ConsumerOutput()

    def executor(**kwargs):
        pools.append(kwargs)
        return ThreadPoolExecutor(**kwargs)

    scheduler = DailyScheduler(_settings(compute_workers=1, compute_queue_depth=1),
        streaming_loader=streaming_loader, compute_executor_factory=executor,
        stop_on_failed_streaming_date=True)
    scheduler.register('ledger', consume)
    plans = [QueryPlan.for_research(day, ['000001'], tables=('order', 'trade', 'cancel'))
             for day in ('2024-01-02', '2024-01-03', '2024-01-04')]
    with pytest.raises(RuntimeError, match='2024-01-03.*synthetic ledger mismatch'):
        scheduler.run(plans, on_day_complete=lambda date, records: committed.append(date.date))
    assert loaded == ['2024-01-02', '2024-01-03']
    assert committed == ['2024-01-02']
    assert len(pools) == 1


def test_streaming_overlap_shares_pool_memory_and_preserves_each_stock_result():
    plans=[QueryPlan.for_research(day,['000001','000002'],tables=('order','trade','cancel'))
           for day in ('2024-01-02','2024-01-03','2024-01-04')]
    settings=SchedulerSettings(quota=ResourceQuota(cpu_cores=4,memory_gib=64),extract_workers=1,
        parser_threads_per_stream=1,compute_workers=3,streaming_compute_workers_after_extraction=4,
        compute_queue_depth=4,materialized_day_limit=1,
        streaming_memory_budget_bytes=60,streaming_memory_bytes_per_input_row=1)
    def execute(overlap):
        events=[];accepted=[];pool_sizes=[]
        def load(plan,**kwargs):
            events.append(('load',plan.date,time.perf_counter()))
            for code in plan.codes:
                frame=pd.DataFrame({'code':[code], 'seq':[2**53+7]})
                yield RawCodeFrames(plan.date,code,frame,frame,frame)
        def consumer(item):
            time.sleep(.08 if item.code=='000001' else .01)
            events.append(('finish',item.date,time.perf_counter()))
            return ConsumerOutput(payload={'sum':int(item.order.seq.iloc[0])*3})
        def executor(**kwargs):pool_sizes.append(kwargs['max_workers']);return ThreadPoolExecutor(**kwargs)
        scheduler=DailyScheduler(settings,compute_executor_factory=executor,streaming_loader=load,
            overlap_days=overlap,stop_on_failed_streaming_date=True)
        scheduler.register('factors',consumer)
        def commit(record,rows):
            accepted.append((record.date,[(row.code,row.payload) for row in sorted(rows,key=lambda row:row.code)]))
        run=scheduler.run(plans,on_day_complete=commit)
        assert all(row.status=='done' for row in run.dates) and pool_sizes==[4]
        if overlap==2:
            obs=scheduler.day_pipeline_observation
            assert obs['peak_days']==2 and obs['compute']['peak_tasks']<=4
            assert obs['compute']['peak_reserved_bytes']<=60 and obs['compute']['reserved_bytes']==0
        return accepted,events
    serial,_=execute(1);overlap,events=execute(2)
    assert serial==overlap
    assert next(t for kind,day,t in events if kind=='load' and day=='2024-01-03') < max(
        t for kind,day,t in events if kind=='finish' and day=='2024-01-02')
