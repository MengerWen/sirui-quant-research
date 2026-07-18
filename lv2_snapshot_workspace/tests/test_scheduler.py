from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import inspect
import json
import threading
import time

import pandas as pd
import pytest

from snapshot import query_plan as query_plan_module
from snapshot.io import TABLE_COLUMNS
from snapshot.query_plan import QueryPlan, RawDaySlice
from snapshot.scheduler import (
    CodeDayInput,
    ConsumerOutput,
    DailyScheduler,
    ResourceQuota,
    SchedulerSettings,
)


class _Consumer:
    def __init__(self, name: str, *, fail_code: str = "") -> None:
        self.name = name
        self.fail_code = fail_code
        self.calls: list[tuple[str, str, int]] = []

    def __call__(self, item: CodeDayInput) -> ConsumerOutput:
        self.calls.append((item.date, item.code, item.input_rows))
        if item.code == self.fail_code:
            raise RuntimeError(f"synthetic {self.name} failure")
        return ConsumerOutput(
            artifact_paths=(f"/derived/{self.name}/{item.date}/{item.code}.parquet",),
            payload={"private_payload": item.code},
        )


def _settings(*, extract_workers: int = 2) -> SchedulerSettings:
    return SchedulerSettings(
        quota=ResourceQuota(cpu_cores=8, memory_gib=64),
        extract_workers=extract_workers,
        compute_workers=2,
    )


def _raw_day(plan: QueryPlan, *, codes: tuple[str, ...] | None = None) -> RawDaySlice:
    selected = tuple(codes if codes is not None else (plan.codes or ("000001",)))
    tables = {
        table: {
            code: pd.DataFrame({column: [code if column == "code" else 1] for column in columns})
            for code in selected
        }
        for table, columns in TABLE_COLUMNS.items()
    }
    return RawDaySlice(plan=plan, table_frames=tables)


def test_resource_quota_comes_only_from_environment_and_enforces_caps() -> None:
    settings = SchedulerSettings.from_env(
        environ={"SIRUI_CPU_QUOTA": "16", "SIRUI_MEM_QUOTA_GIB": "128"}
    )

    assert settings.extract_workers == 16
    assert settings.parser_threads_per_stream == 1
    assert settings.compute_workers == 16
    fixed = SchedulerSettings.from_env(
        extract_workers=4,
        compute_workers=8,
        parser_threads_per_stream=8,
        environ={"SIRUI_CPU_QUOTA": "16", "SIRUI_MEM_QUOTA_GIB": "128"},
    )
    assert fixed.extract_workers == 4
    assert fixed.compute_workers == 8
    assert fixed.parser_threads_per_stream == 8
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
        (day, table, ("000001", "000002"), 2)
        for day in ("2024-01-02", "2024-01-03")
        for table in ("order", "trade", "cancel")
    )
    assert len(result.tasks) == 8
    assert {task.status for task in result.tasks} == {"done"}
    assert len(first.calls) == 4
    assert len(second.calls) == 4


def test_failures_and_empty_stock_days_are_isolated_and_manifest_has_no_payload(tmp_path) -> None:
    def loader(plan, **_kwargs):
        if plan.date == "2024-01-03":
            raise RuntimeError("synthetic extraction failure")
        return _raw_day(plan, codes=("000001",))

    good = _Consumer("good")
    flaky = _Consumer("flaky", fail_code="000001")
    scheduler = DailyScheduler(
        _settings(),
        loader=loader,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.register("good", good)
    scheduler.register("flaky", flaky)
    manifest = tmp_path / "scheduler_manifest.jsonl"

    result = scheduler.run(
        [
            QueryPlan.create("2024-01-02", ["000001", "000002"]),
            QueryPlan.create("2024-01-03", ["000001", "000002"]),
            QueryPlan.create("2024-01-04", ["000001", "000002"]),
        ],
        manifest_path=manifest,
    )

    assert [record.status for record in result.dates] == ["done", "failed", "done"]
    by_key = {
        (task.date, task.code, task.consumer): task.status for task in result.tasks
    }
    assert by_key[("2024-01-02", "000001", "good")] == "done"
    assert by_key[("2024-01-02", "000001", "flaky")] == "failed"
    assert by_key[("2024-01-02", "000002", "good")] == "skipped_no_data"
    assert ("2024-01-03", "000001", "good") not in by_key

    lines = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["retry_scope"].startswith("whole date/table")
    assert all("payload" not in line for line in lines)
    assert "private_payload" not in manifest.read_text(encoding="utf-8")


def test_in_flight_extraction_never_exceeds_date_concurrency() -> None:
    lock = threading.Lock()
    active = 0
    maximum = 0

    def loader(plan, **_kwargs):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        return _raw_day(plan)

    scheduler = DailyScheduler(
        _settings(extract_workers=2),
        loader=loader,
        extraction_executor_factory=ThreadPoolExecutor,
        compute_executor_factory=ThreadPoolExecutor,
    )
    scheduler.register("consumer", _Consumer("consumer"))

    scheduler.run(
        [QueryPlan.create(f"2024-01-{day:02d}", ["000001"]) for day in range(2, 8)]
    )

    assert maximum == 2


def test_default_process_pool_executes_picklable_consumer() -> None:
    settings = SchedulerSettings(
        quota=ResourceQuota(cpu_cores=4, memory_gib=64),
        extract_workers=1,
        compute_workers=1,
    )
    scheduler = DailyScheduler(
        settings,
        loader=lambda plan, **_kwargs: _raw_day(plan),
    )
    scheduler.register("process_consumer", _Consumer("process_consumer"))

    result = scheduler.run([QueryPlan.create("2024-01-02", ["000001"])])

    assert len(result.tasks) == 1
    assert result.tasks[0].status == "done"
    assert result.tasks[0].payload == {"private_payload": "000001"}
