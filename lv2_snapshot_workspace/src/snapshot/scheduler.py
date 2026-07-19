"""Bounded whole-day extraction and multi-consumer in-memory computation."""

from __future__ import annotations

from concurrent.futures import (
    Executor,
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    as_completed,
)
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

import pandas as pd

from .io import process_peak_rss_bytes
from .query_plan import QueryPlan, RawDaySlice, TelemetrySink, load_raw_day
from .storage_policy import assert_allowed_derived_artifact


DEFAULT_CPU_QUOTA = 16
DEFAULT_MEM_QUOTA_GIB = 128
DEFAULT_EXTRACT_WORKERS = 16
DEFAULT_COMPUTE_WORKERS = 16
MAX_EXTRACT_WORKERS = 16
MAX_COMPUTE_EXTRACT_WORKERS = 16
MAX_PURE_EXTRACT_WORKERS = 16
MATERIALIZED_DAY_LIMIT = 1


@dataclass(frozen=True)
class ResourceQuota:
    cpu_cores: int = DEFAULT_CPU_QUOTA
    memory_gib: int = DEFAULT_MEM_QUOTA_GIB

    def __post_init__(self) -> None:
        if self.cpu_cores <= 0:
            raise ValueError("SIRUI_CPU_QUOTA must be positive")
        if self.memory_gib <= 0:
            raise ValueError("SIRUI_MEM_QUOTA_GIB must be positive")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "ResourceQuota":
        source = os.environ if environ is None else environ
        return cls(
            cpu_cores=_positive_int(
                source.get("SIRUI_CPU_QUOTA", str(DEFAULT_CPU_QUOTA)),
                "SIRUI_CPU_QUOTA",
            ),
            memory_gib=_positive_int(
                source.get("SIRUI_MEM_QUOTA_GIB", str(DEFAULT_MEM_QUOTA_GIB)),
                "SIRUI_MEM_QUOTA_GIB",
            ),
        )


@dataclass(frozen=True)
class SchedulerSettings:
    quota: ResourceQuota
    extract_workers: int = DEFAULT_EXTRACT_WORKERS
    compute_workers: int | None = DEFAULT_COMPUTE_WORKERS
    parser_threads_per_stream: int | None = None
    materialized_day_limit: int = MATERIALIZED_DAY_LIMIT
    pure_extract: bool = False
    estimated_day_gib: float = 12.5

    def __post_init__(self) -> None:
        extract_workers = _positive_int(self.extract_workers, "extract_workers")
        hard_max = min(MAX_EXTRACT_WORKERS, self.quota.cpu_cores)
        mode_max = (
            MAX_PURE_EXTRACT_WORKERS
            if self.pure_extract
            else MAX_COMPUTE_EXTRACT_WORKERS
        )
        if extract_workers > hard_max:
            raise ValueError(
                f"extract_workers={extract_workers} exceeds the hard limit {hard_max}"
            )
        if extract_workers > mode_max:
            mode = "pure extraction" if self.pure_extract else "extract+compute"
            raise ValueError(f"{mode} allows at most {mode_max} extraction workers")

        parser_threads = self.parser_threads_per_stream
        if parser_threads is None:
            parser_budget = max(
                extract_workers,
                min(8, self.quota.cpu_cores // 2),
            )
            parser_threads = max(1, parser_budget // extract_workers)
        parser_threads = _positive_int(
            parser_threads, "parser_threads_per_stream"
        )
        materialized_day_limit = _positive_int(
            self.materialized_day_limit,
            "materialized_day_limit",
        )
        if materialized_day_limit != MATERIALIZED_DAY_LIMIT:
            raise ValueError(
                "materialized_day_limit is fixed at 1 for bounded whole-day "
                "residency"
            )
        # Extraction is I/O-bound and overlaps the process pool.  The approved
        # worker limit caps each pool independently instead of reserving both
        # pools' nominal sizes from the CPU quota up front.
        compute_workers = (
            min(DEFAULT_COMPUTE_WORKERS, self.quota.cpu_cores)
            if self.compute_workers is None
            else _positive_int(self.compute_workers, "compute_workers")
        )
        if compute_workers > self.quota.cpu_cores:
            raise ValueError(
                f"compute_workers={compute_workers} exceeds the CPU quota "
                f"{self.quota.cpu_cores}"
        )
        if float(self.estimated_day_gib) <= 0:
            raise ValueError("estimated_day_gib must be positive")
        # Concurrency is an operator-approved setting; retain the hard check
        # that even one complete trading day fits inside the memory envelope.
        if float(self.estimated_day_gib) > self.quota.memory_gib * 0.8:
            raise ValueError("one-day estimate exceeds 80% of the memory quota")

        object.__setattr__(self, "extract_workers", extract_workers)
        object.__setattr__(self, "parser_threads_per_stream", parser_threads)
        object.__setattr__(self, "compute_workers", compute_workers)
        object.__setattr__(
            self,
            "materialized_day_limit",
            materialized_day_limit,
        )

    @classmethod
    def from_env(
        cls,
        *,
        extract_workers: int | None = DEFAULT_EXTRACT_WORKERS,
        compute_workers: int | None = DEFAULT_COMPUTE_WORKERS,
        parser_threads_per_stream: int | None = None,
        materialized_day_limit: int = MATERIALIZED_DAY_LIMIT,
        pure_extract: bool = False,
        environ: Mapping[str, str] | None = None,
    ) -> "SchedulerSettings":
        return cls(
            quota=ResourceQuota.from_env(environ),
            extract_workers=(
                DEFAULT_EXTRACT_WORKERS
                if extract_workers is None
                else extract_workers
            ),
            compute_workers=compute_workers,
            parser_threads_per_stream=parser_threads_per_stream,
            materialized_day_limit=materialized_day_limit,
            pure_extract=pure_extract,
        )


@dataclass(frozen=True)
class CodeDayInput:
    date: str
    code: str
    order: pd.DataFrame
    trade: pd.DataFrame
    cancel: pd.DataFrame

    @property
    def input_rows(self) -> int:
        return len(self.order) + len(self.trade) + len(self.cancel)


@dataclass(frozen=True)
class ConsumerOutput:
    artifact_paths: tuple[str, ...] = ()
    payload: Any = field(default=None, repr=False, compare=False)


class ConsumerHandler(Protocol):
    def __call__(self, item: CodeDayInput) -> ConsumerOutput: ...


@dataclass(frozen=True)
class RegisteredConsumer:
    name: str
    handler: ConsumerHandler

    def __post_init__(self) -> None:
        if not self.name or not self.name.replace("_", "").replace("-", "").isalnum():
            raise ValueError("consumer name must contain only letters, digits, '_' or '-'")


@dataclass(frozen=True)
class TaskRecord:
    consumer: str
    date: str
    code: str
    status: str
    input_rows: int
    elapsed_seconds: float
    peak_rss_bytes: int
    artifact_paths: tuple[str, ...]
    error: str = ""
    payload: Any = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class CodeTaskMetadata:
    date: str
    code: str
    input_rows: int


@dataclass(frozen=True)
class DateRecord:
    date: str
    status: str
    code_count: int
    elapsed_seconds: float
    error: str = ""


@dataclass(frozen=True)
class SchedulerRun:
    settings: SchedulerSettings
    dates: tuple[DateRecord, ...]
    tasks: tuple[TaskRecord, ...]
    max_materialized_days_observed: int = 0
    max_compute_tasks_in_flight_observed: int = 0

    def write_manifest(self, path: str | Path) -> Path:
        target = assert_allowed_derived_artifact(path, kind="manifest")
        target.parent.mkdir(parents=True, exist_ok=True)
        header = {
            "record_type": "run",
            "resource_quota": asdict(self.settings.quota),
            "extract_workers": self.settings.extract_workers,
            "compute_workers": self.settings.compute_workers,
            "parser_threads_per_stream": self.settings.parser_threads_per_stream,
            "materialized_day_limit": self.settings.materialized_day_limit,
            "max_materialized_days_observed": (
                self.max_materialized_days_observed
            ),
            "max_compute_tasks_in_flight_observed": (
                self.max_compute_tasks_in_flight_observed
            ),
            "retry_scope": "whole date/table; recompute only missing derived artifacts",
        }
        lines = [json.dumps(header, ensure_ascii=False, sort_keys=True)]
        lines.extend(
            json.dumps(
                {"record_type": "date", **asdict(record)},
                ensure_ascii=False,
                sort_keys=True,
            )
            for record in self.dates
        )
        for record in self.tasks:
            payload = asdict(record)
            payload.pop("payload", None)
            lines.append(
                json.dumps(
                    {"record_type": "task", **payload},
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return target


ExecutorFactory = Callable[..., Executor]
RawDayLoader = Callable[..., RawDaySlice]


class _MaterializationTracker:
    """Count leases for complete RawDaySlice objects deterministically."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._semaphore = threading.BoundedSemaphore(limit)
        self._lock = threading.Lock()
        self._active = 0
        self._maximum = 0

    @property
    def maximum(self) -> int:
        with self._lock:
            return self._maximum

    @property
    def active(self) -> int:
        with self._lock:
            return self._active

    def acquire(self) -> None:
        self._semaphore.acquire()
        with self._lock:
            self._active += 1
            self._maximum = max(self._maximum, self._active)
            if self._active > self.limit:
                raise RuntimeError("materialized-day admission limit exceeded")

    def release(self) -> None:
        with self._lock:
            if self._active <= 0:
                raise RuntimeError("materialized-day permit released twice")
            self._active -= 1
        self._semaphore.release()


@dataclass
class _MaterializedDay:
    raw: RawDaySlice | None
    extraction_seconds: float
    tracker: _MaterializationTracker = field(repr=False)

    def release(self) -> None:
        if self.raw is None:
            return
        self.raw = None
        self.tracker.release()


class DailyScheduler:
    """Drain bounded whole days, then dispatch code slices to all consumers."""

    def __init__(
        self,
        settings: SchedulerSettings,
        *,
        loader: RawDayLoader = load_raw_day,
        extraction_executor_factory: ExecutorFactory = ThreadPoolExecutor,
        compute_executor_factory: ExecutorFactory = ProcessPoolExecutor,
        telemetry_sink: TelemetrySink | None = None,
    ) -> None:
        self.settings = settings
        self.loader = loader
        self.extraction_executor_factory = extraction_executor_factory
        self.compute_executor_factory = compute_executor_factory
        self.telemetry_sink = telemetry_sink
        self._consumers: list[RegisteredConsumer] = []

    def register(self, name: str, handler: ConsumerHandler) -> None:
        if any(item.name == name for item in self._consumers):
            raise ValueError(f"duplicate consumer: {name}")
        self._consumers.append(RegisteredConsumer(name=name, handler=handler))

    def run(
        self,
        plans: Sequence[QueryPlan],
        *,
        manifest_path: str | Path | None = None,
    ) -> SchedulerRun:
        if not self._consumers:
            raise ValueError("at least one consumer must be registered")
        plan_list = list(plans)
        dates = [plan.date for plan in plan_list]
        if len(dates) != len(set(dates)):
            raise ValueError("scheduler accepts at most one logical plan per date")
        if not plan_list:
            result = SchedulerRun(self.settings, (), ())
            if manifest_path is not None:
                result.write_manifest(manifest_path)
            return result

        date_order = {plan.date: index for index, plan in enumerate(plan_list)}
        date_records: list[DateRecord] = []
        task_records: list[TaskRecord] = []
        tracker = _MaterializationTracker(
            self.settings.materialized_day_limit
        )
        max_compute_tasks_in_flight = 0
        plan_iter = iter(plan_list)
        with self.compute_executor_factory(
            max_workers=self.settings.compute_workers
        ) as compute_executor:
            with self.extraction_executor_factory(
                max_workers=self.settings.extract_workers
            ) as extraction_executor:
                pending: dict[Future[Any], QueryPlan] = {}
                plan = next(plan_iter)
                pending[
                    extraction_executor.submit(
                        self._load_one_day,
                        plan,
                        tracker,
                    )
                ] = plan

                while pending:
                    completed_future = next(as_completed(tuple(pending)))
                    plan = pending.pop(completed_future)
                    loaded_day: _MaterializedDay | None = None
                    try:
                        loaded_day = completed_future.result()
                    except Exception as exc:  # one bad date must not cancel others
                        date_records.append(
                            DateRecord(
                                date=plan.date,
                                status="failed",
                                code_count=0,
                                elapsed_seconds=0.0,
                                error=_safe_error(exc),
                            )
                        )
                    else:
                        raw = loaded_day.raw
                        if raw is None:
                            raise RuntimeError(
                                "materialized day was released before consumption"
                            )
                        try:
                            codes = (
                                plan.codes
                                if plan.codes is not None
                                else raw.codes
                            )
                            records, compute_peak = self._consume_day(
                                raw,
                                codes,
                                compute_executor=compute_executor,
                            )
                            max_compute_tasks_in_flight = max(
                                max_compute_tasks_in_flight,
                                compute_peak,
                            )
                            task_records.extend(records)
                            date_records.append(
                                DateRecord(
                                    date=plan.date,
                                    status="empty" if not codes else "done",
                                    code_count=len(codes),
                                    elapsed_seconds=(
                                        loaded_day.extraction_seconds
                                    ),
                                )
                            )
                        finally:
                            del raw
                            loaded_day.release()
                    try:
                        next_plan = next(plan_iter)
                    except StopIteration:
                        pass
                    else:
                        pending[
                            extraction_executor.submit(
                                self._load_one_day,
                                next_plan,
                                tracker,
                            )
                        ] = next_plan

        consumer_order = {
            item.name: index for index, item in enumerate(self._consumers)
        }
        date_records.sort(key=lambda item: date_order[item.date])
        task_records.sort(
            key=lambda item: (
                date_order[item.date],
                item.code,
                consumer_order[item.consumer],
            )
        )
        result = SchedulerRun(
            settings=self.settings,
            dates=tuple(date_records),
            tasks=tuple(task_records),
            max_materialized_days_observed=tracker.maximum,
            max_compute_tasks_in_flight_observed=(
                max_compute_tasks_in_flight
            ),
        )
        if tracker.active != 0:
            raise RuntimeError("materialized-day permit leaked after scheduler run")
        if manifest_path is not None:
            result.write_manifest(manifest_path)
        return result

    def _load_one_day(
        self,
        plan: QueryPlan,
        tracker: _MaterializationTracker,
    ) -> _MaterializedDay:
        tracker.acquire()
        started = time.perf_counter()
        try:
            raw = self.loader(
                plan,
                arrow_threads=self.settings.parser_threads_per_stream,
                telemetry_sink=self.telemetry_sink,
            )
        except BaseException:
            tracker.release()
            raise
        return _MaterializedDay(
            raw=raw,
            extraction_seconds=time.perf_counter() - started,
            tracker=tracker,
        )

    def _consume_day(
        self,
        raw: RawDaySlice,
        codes: Iterable[str],
        *,
        compute_executor: Executor,
    ) -> tuple[list[TaskRecord], int]:
        inputs = iter(_code_day_input(raw, code) for code in codes)
        outcomes: list[TaskRecord] = []
        pending: dict[Future[Any], CodeTaskMetadata] = {}
        max_pending = self.settings.compute_workers or 1
        max_observed = 0

        def fill_pending() -> None:
            nonlocal max_observed
            while len(pending) < max_pending:
                try:
                    item = next(inputs)
                except StopIteration:
                    return
                if item.input_rows == 0:
                    outcomes.extend(_no_data_records(item, self._consumers))
                    continue
                metadata = CodeTaskMetadata(
                    date=item.date,
                    code=item.code,
                    input_rows=item.input_rows,
                )
                future = compute_executor.submit(
                    _run_code_consumers,
                    item,
                    tuple(self._consumers),
                )
                pending[future] = metadata
                max_observed = max(max_observed, len(pending))

        fill_pending()
        while pending:
            completed_future = next(as_completed(tuple(pending)))
            metadata = pending.pop(completed_future)
            try:
                outcomes.extend(completed_future.result())
            except Exception as exc:
                outcomes.extend(
                    _worker_failure_records(
                        metadata,
                        self._consumers,
                        exc,
                    )
                )
            fill_pending()
        return outcomes, max_observed


def _code_day_input(raw: RawDaySlice, code: str) -> CodeDayInput:
    order, trade, cancel = raw.for_code(code)
    return CodeDayInput(
        date=raw.date,
        code=code,
        order=order,
        trade=trade,
        cancel=cancel,
    )


def _run_code_consumers(
    item: CodeDayInput,
    consumers: tuple[RegisteredConsumer, ...],
) -> list[TaskRecord]:
    records: list[TaskRecord] = []
    for consumer in consumers:
        started = time.perf_counter()
        try:
            output = consumer.handler(item)
            if not isinstance(output, ConsumerOutput):
                raise TypeError("consumer must return ConsumerOutput")
        except Exception as exc:  # one consumer/stock must not affect the rest
            records.append(
                TaskRecord(
                    consumer=consumer.name,
                    date=item.date,
                    code=item.code,
                    status="failed",
                    input_rows=item.input_rows,
                    elapsed_seconds=time.perf_counter() - started,
                    peak_rss_bytes=process_peak_rss_bytes(),
                    artifact_paths=(),
                    error=_safe_error(exc),
                )
            )
        else:
            records.append(
                TaskRecord(
                    consumer=consumer.name,
                    date=item.date,
                    code=item.code,
                    status="done",
                    input_rows=item.input_rows,
                    elapsed_seconds=time.perf_counter() - started,
                    peak_rss_bytes=process_peak_rss_bytes(),
                    artifact_paths=tuple(str(path) for path in output.artifact_paths),
                    payload=output.payload,
                )
            )
    return records


def _no_data_records(
    item: CodeDayInput,
    consumers: Sequence[RegisteredConsumer],
) -> list[TaskRecord]:
    return [
        TaskRecord(
            consumer=consumer.name,
            date=item.date,
            code=item.code,
            status="skipped_no_data",
            input_rows=0,
            elapsed_seconds=0.0,
            peak_rss_bytes=0,
            artifact_paths=(),
            error="no rows for the explicit stock-day scope",
        )
        for consumer in consumers
    ]


def _worker_failure_records(
    item: CodeTaskMetadata,
    consumers: Sequence[RegisteredConsumer],
    exc: BaseException,
) -> list[TaskRecord]:
    error = _safe_error(exc)
    return [
        TaskRecord(
            consumer=consumer.name,
            date=item.date,
            code=item.code,
            status="failed",
            input_rows=item.input_rows,
            elapsed_seconds=0.0,
            peak_rss_bytes=0,
            artifact_paths=(),
            error=error,
        )
        for consumer in consumers
    ]


def _positive_int(value: object, name: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if parsed <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return parsed


def _safe_error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:1000]
