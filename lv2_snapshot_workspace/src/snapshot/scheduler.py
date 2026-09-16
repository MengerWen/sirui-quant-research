"""Bounded whole-day extraction and multi-consumer in-memory computation."""

from __future__ import annotations

from concurrent.futures import (
    Executor,
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    as_completed,
)
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
import heapq
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time
import traceback
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

import pandas as pd

from .io import process_peak_rss_bytes
from .query_plan import (
    QueryPlan,
    RawDaySlice,
    TelemetrySink,
    iter_raw_day_by_code,
    load_raw_day,
)
from .storage_policy import assert_allowed_derived_artifact


DEFAULT_CPU_QUOTA = 16
DEFAULT_MEM_QUOTA_GIB = 128
DEFAULT_EXTRACT_WORKERS = 2
DEFAULT_COMPUTE_WORKERS = 16
DEFAULT_COMPUTE_QUEUE_EXTRA = 2
DEFAULT_PARSER_THREADS_PER_STREAM = 4
DEFAULT_WORKER_INTERNAL_THREADS = 1
MAX_EXTRACT_WORKERS = 16
MAX_COMPUTE_EXTRACT_WORKERS = 16
MAX_PURE_EXTRACT_WORKERS = 16
MATERIALIZED_DAY_LIMIT = 2
_WORKER_THREAD_ENVIRONMENT = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "BLIS_NUM_THREADS",
)
WORKER_PROGRESS_HEARTBEAT_SECONDS = 40.0
_ACTIVE_WORKER_PROGRESS: ContextVar["_WorkerProgressReporter | None"] = (
    ContextVar("_ACTIVE_WORKER_PROGRESS", default=None)
)


def _compute_worker_ready() -> int:
    return os.getpid()


def _current_cgroup_memory_bytes() -> int:
    """Read this process scope's cgroup-v2 memory without host-wide guesses."""

    if sys.platform != "linux":
        return 0
    try:
        relative = next(
            line.split("::", 1)[1]
            for line in Path("/proc/self/cgroup").read_text(
                encoding="ascii"
            ).splitlines()
            if "::" in line
        )
        target = (
            Path("/sys/fs/cgroup")
            / relative.lstrip("/")
            / "memory.current"
        )
        return int(target.read_text(encoding="ascii")) if target.is_file() else 0
    except (OSError, StopIteration, ValueError):
        return 0


_PREFETCH_END = object()


class _PrefetchedCodeStream:
    """Bound one next-day stream while the current day is computing."""

    def __init__(self, factory: Callable[[], Iterable[Any]], *, queue_depth: int) -> None:
        self._factory = factory
        self._queue: queue.Queue[object] = queue.Queue(maxsize=queue_depth)
        self._stop = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._produce,
            name="snapshot-next-day-prefetch",
            daemon=True,
        )
        self._thread.start()

    def _put(self, item: object) -> bool:
        while not self._stop.is_set():
            try:
                self._queue.put(item, timeout=0.2)
                return True
            except queue.Full:
                continue
        return False

    def _produce(self) -> None:
        try:
            for item in self._factory():
                if not self._put(item):
                    return
        except BaseException as exc:
            self._error = exc
        finally:
            self._put(_PREFETCH_END)

    def __iter__(self) -> Iterable[Any]:
        while True:
            item = self._queue.get()
            if item is _PREFETCH_END:
                if self._error is not None:
                    raise self._error
                return
            yield item

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.0)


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
    compute_queue_depth: int | None = None
    parser_threads_per_stream: int | None = DEFAULT_PARSER_THREADS_PER_STREAM
    materialized_day_limit: int = MATERIALIZED_DAY_LIMIT
    worker_internal_threads: int = DEFAULT_WORKER_INTERNAL_THREADS
    pure_extract: bool = False
    estimated_day_gib: float = 12.5
    streaming_priority_lookahead: int = 1
    streaming_dispatch_after_extraction: bool = False
    streaming_memory_budget_bytes: int = 0
    streaming_memory_bytes_per_input_row: int = 0
    streaming_memory_high_bytes: int = 0
    streaming_memory_resume_bytes: int = 0
    streaming_prefetch_queue_depth: int = 0
    compute_ramp_initial_workers: int | None = None
    day_callback_cpu_tokens: int = 0
    overlap_day_callbacks: bool = False
    derived_publication_workers: int | None = None
    compute_workers_by_date: Mapping[str, int] = field(default_factory=dict)
    compute_memory_budget_by_date: Mapping[str, int] = field(default_factory=dict)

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

        parser_threads = (
            DEFAULT_PARSER_THREADS_PER_STREAM
            if self.parser_threads_per_stream is None
            else self.parser_threads_per_stream
        )
        parser_threads = _positive_int(
            parser_threads, "parser_threads_per_stream"
        )
        materialized_day_limit = _positive_int(
            self.materialized_day_limit,
            "materialized_day_limit",
        )
        if materialized_day_limit not in {1, MATERIALIZED_DAY_LIMIT}:
            raise ValueError(
                "materialized_day_limit must be 1 for a single-day canary or "
                "2 for double-buffered production"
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
        compute_queue_depth = (
            compute_workers + DEFAULT_COMPUTE_QUEUE_EXTRA
            if self.compute_queue_depth is None
            else _positive_int(
                self.compute_queue_depth,
                "compute_queue_depth",
            )
        )
        if compute_queue_depth < compute_workers:
            raise ValueError(
                "compute_queue_depth must be greater than or equal to "
                "compute_workers"
            )
        worker_internal_threads = _positive_int(
            self.worker_internal_threads,
            "worker_internal_threads",
        )
        if worker_internal_threads != DEFAULT_WORKER_INTERNAL_THREADS:
            raise ValueError("worker_internal_threads is fixed at 1")
        if float(self.estimated_day_gib) <= 0:
            raise ValueError("estimated_day_gib must be positive")
        streaming_priority_lookahead = _positive_int(
            self.streaming_priority_lookahead,
            "streaming_priority_lookahead",
        )
        if type(self.streaming_dispatch_after_extraction) is not bool:
            raise ValueError("streaming_dispatch_after_extraction must be boolean")
        # Concurrency is an operator-approved setting; retain the hard check
        # that even one complete trading day fits inside the memory envelope.
        if float(self.estimated_day_gib) > self.quota.memory_gib * 0.8:
            raise ValueError("one-day estimate exceeds 80% of the memory quota")
        budget = self.streaming_memory_budget_bytes
        row_bytes = self.streaming_memory_bytes_per_input_row
        if any(int(value) != value or value < 0 for value in (budget, row_bytes)):
            raise ValueError("streaming memory estimates must be non-negative integers")
        if bool(budget) != bool(row_bytes):
            raise ValueError("streaming memory budget and row estimate must be set together")
        if budget > self.quota.memory_gib * 0.8 * 1024**3:
            raise ValueError("streaming compute budget exceeds 80% of the memory quota")
        high_bytes = int(self.streaming_memory_high_bytes)
        resume_bytes = int(self.streaming_memory_resume_bytes)
        if bool(high_bytes) != bool(resume_bytes):
            raise ValueError("streaming memory high and resume thresholds must be set together")
        if high_bytes:
            quota_bytes = int(self.quota.memory_gib) * 1024**3
            if not 0 < resume_bytes < high_bytes < quota_bytes:
                raise ValueError(
                    "streaming memory thresholds must satisfy 0 < resume < high < quota"
                )
        prefetch_depth = int(self.streaming_prefetch_queue_depth)
        if prefetch_depth < 0:
            raise ValueError("streaming_prefetch_queue_depth must be non-negative")
        if prefetch_depth and materialized_day_limit != 2:
            raise ValueError("streaming prefetch requires materialized_day_limit=2")
        ramp_initial = (
            compute_workers
            if self.compute_ramp_initial_workers is None
            else _positive_int(
                self.compute_ramp_initial_workers,
                "compute_ramp_initial_workers",
            )
        )
        if ramp_initial > compute_workers:
            raise ValueError("compute ramp initial workers exceed compute workers")
        callback_tokens = int(self.day_callback_cpu_tokens)
        if callback_tokens < 0 or callback_tokens >= self.quota.cpu_cores:
            raise ValueError("day callback CPU tokens must be within the CPU quota")
        if (callback_tokens or self.overlap_day_callbacks) and materialized_day_limit != 2:
            raise ValueError("day callback overlap requires materialized_day_limit=2")
        publication_workers = (min(4, compute_workers) if self.derived_publication_workers is None
            else _positive_int(self.derived_publication_workers, "derived_publication_workers"))
        if publication_workers > min(16, self.quota.cpu_cores):
            raise ValueError("derived publication workers exceed the CPU quota or hard limit 16")
        object.__setattr__(self, "derived_publication_workers", publication_workers)

        object.__setattr__(self, "extract_workers", extract_workers)
        object.__setattr__(self, "parser_threads_per_stream", parser_threads)
        object.__setattr__(self, "compute_workers", compute_workers)
        object.__setattr__(
            self,
            "compute_queue_depth",
            compute_queue_depth,
        )
        object.__setattr__(
            self,
            "materialized_day_limit",
            materialized_day_limit,
        )
        object.__setattr__(
            self,
            "worker_internal_threads",
            worker_internal_threads,
        )
        object.__setattr__(
            self,
            "streaming_priority_lookahead",
            streaming_priority_lookahead,
        )
        object.__setattr__(self, "streaming_memory_high_bytes", high_bytes)
        object.__setattr__(self, "streaming_memory_resume_bytes", resume_bytes)
        object.__setattr__(self, "streaming_prefetch_queue_depth", prefetch_depth)
        object.__setattr__(self, "compute_ramp_initial_workers", ramp_initial)
        object.__setattr__(self, "day_callback_cpu_tokens", callback_tokens)
        from .io import validate_date
        daily_workers = dict(self.compute_workers_by_date)
        daily_budgets = dict(self.compute_memory_budget_by_date)
        if set(daily_workers) != set(daily_budgets):
            raise ValueError("daily worker limits and memory budgets must cover the same dates")
        for day, limit in daily_workers.items():
            validate_date(day)
            if type(limit) is not int or not 1 <= limit <= compute_workers:
                raise ValueError("daily compute worker limit exceeds the compute pool")
            budget = daily_budgets[day]
            if type(budget) is not int or not 0 < budget <= self.streaming_memory_budget_bytes:
                raise ValueError("daily compute memory budget exceeds the streaming budget")
        object.__setattr__(self, "compute_workers_by_date", dict(sorted(daily_workers.items())))
        object.__setattr__(self, "compute_memory_budget_by_date", dict(sorted(daily_budgets.items())))

    @classmethod
    def from_env(
        cls,
        *,
        extract_workers: int | None = DEFAULT_EXTRACT_WORKERS,
        compute_workers: int | None = DEFAULT_COMPUTE_WORKERS,
        compute_queue_depth: int | None = None,
        parser_threads_per_stream: int | None = DEFAULT_PARSER_THREADS_PER_STREAM,
        materialized_day_limit: int = MATERIALIZED_DAY_LIMIT,
        worker_internal_threads: int = DEFAULT_WORKER_INTERNAL_THREADS,
        pure_extract: bool = False,
        streaming_priority_lookahead: int = 1,
        streaming_dispatch_after_extraction: bool = False,
        streaming_memory_budget_bytes: int = 0,
        streaming_memory_bytes_per_input_row: int = 0,
        streaming_memory_high_bytes: int = 0,
        streaming_memory_resume_bytes: int = 0,
        streaming_prefetch_queue_depth: int = 0,
        compute_ramp_initial_workers: int | None = None,
        day_callback_cpu_tokens: int = 0,
        overlap_day_callbacks: bool = False,
        derived_publication_workers: int | None = None,
        compute_workers_by_date: Mapping[str, int] | None = None,
        compute_memory_budget_by_date: Mapping[str, int] | None = None,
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
            compute_queue_depth=compute_queue_depth,
            parser_threads_per_stream=parser_threads_per_stream,
            materialized_day_limit=materialized_day_limit,
            worker_internal_threads=worker_internal_threads,
            pure_extract=pure_extract,
            streaming_priority_lookahead=streaming_priority_lookahead,
            streaming_dispatch_after_extraction=streaming_dispatch_after_extraction,
            streaming_memory_budget_bytes=streaming_memory_budget_bytes,
            streaming_memory_bytes_per_input_row=streaming_memory_bytes_per_input_row,
            streaming_memory_high_bytes=streaming_memory_high_bytes,
            streaming_memory_resume_bytes=streaming_memory_resume_bytes,
            streaming_prefetch_queue_depth=streaming_prefetch_queue_depth,
            compute_ramp_initial_workers=compute_ramp_initial_workers,
            day_callback_cpu_tokens=day_callback_cpu_tokens,
            overlap_day_callbacks=overlap_day_callbacks,
            derived_publication_workers=derived_publication_workers,
            compute_workers_by_date=compute_workers_by_date or {},
            compute_memory_budget_by_date=compute_memory_budget_by_date or {},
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
    depends_on_success_of: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.name or not self.name.replace("_", "").replace("-", "").isalnum():
            raise ValueError("consumer name must contain only letters, digits, '_' or '-'")
        if self.name in self.depends_on_success_of:
            raise ValueError("consumer cannot depend on itself")


@dataclass(frozen=True)
class ConsumerFailureEvent:
    schema_version: str
    timestamp: str
    date: str
    code: str
    consumer: str
    pid: int
    exception_type: str
    exception_message: str
    traceback: str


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
    parent_prepare_and_submit: float | None = None
    queue_wait: float | None = None
    worker_execution: float | None = None
    parent_receive: float | None = None
    worker_started_at: float | None = None
    worker_finished_at: float | None = None
    error: str = ""
    payload: Any = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class CodeTaskMetadata:
    date: str
    code: str
    input_rows: int
    parent_prepare_and_submit: float


@dataclass(frozen=True)
class DateRecord:
    date: str
    status: str
    code_count: int
    elapsed_seconds: float
    compute_seconds: float = 0.0
    day_callback_seconds: float = 0.0
    day_commit_seconds: float = 0.0
    max_compute_tasks_in_flight_observed: int = 0
    max_busy_workers_observed: int = 0
    raw_day_parent_retained_bytes_current: int = 0
    raw_day_parent_retained_bytes_peak: int = 0
    submitted_stock_frames: int = 0
    completed_stock_frames_released: int = 0
    compute_payloads_in_flight: int = 0
    compute_payloads_in_flight_peak: int = 0
    retained_accounting_seconds: float = 0.0
    retained_accounting_measured_frame_count: int = 0
    scheduler_queue_fill_seconds: float = 0.0
    scheduler_initial_queue_fill_seconds: float = 0.0
    scheduler_queue_ramp_seconds: float = 0.0
    error: str = ""


@dataclass(frozen=True)
class SchedulerRun:
    settings: SchedulerSettings
    dates: tuple[DateRecord, ...]
    tasks: tuple[TaskRecord, ...]
    max_materialized_days_observed: int = 0
    max_compute_tasks_in_flight_observed: int = 0
    max_busy_workers_observed: int = 0
    raw_day_parent_retained_bytes_current: int = 0
    raw_day_parent_retained_bytes_peak: int = 0
    submitted_stock_frames: int = 0
    completed_stock_frames_released: int = 0
    compute_payloads_in_flight: int = 0
    compute_payloads_in_flight_peak: int = 0
    retained_task_payload_bytes: int = 0
    day_callback_seconds: float = 0.0
    day_commit_seconds: float = 0.0
    failure_jsonl_path: str = ""
    progress_jsonl_path: str = ""
    progress_hot_jsonl_path: str = ""
    progress_checkpoint_path: str = ""
    retained_accounting_seconds: float = 0.0
    retained_accounting_measured_frame_count: int = 0
    scheduler_queue_fill_seconds: float = 0.0
    scheduler_initial_queue_fill_seconds: float = 0.0
    scheduler_queue_ramp_seconds: float = 0.0

    def write_manifest(self, path: str | Path) -> Path:
        target = assert_allowed_derived_artifact(path, kind="manifest")
        target.parent.mkdir(parents=True, exist_ok=True)
        header = {
            "record_type": "run",
            "resource_quota": asdict(self.settings.quota),
            "extract_workers": self.settings.extract_workers,
            "compute_workers": self.settings.compute_workers,
            "compute_workers_by_date": dict(self.settings.compute_workers_by_date),
            "compute_memory_budget_by_date": dict(self.settings.compute_memory_budget_by_date),
            "compute_queue_depth": self.settings.compute_queue_depth,
            "parser_threads_per_stream": self.settings.parser_threads_per_stream,
            "materialized_day_limit": self.settings.materialized_day_limit,
            "worker_internal_threads": self.settings.worker_internal_threads,
            "streaming_priority_lookahead": (
                self.settings.streaming_priority_lookahead
            ),
            "streaming_dispatch_after_extraction": self.settings.streaming_dispatch_after_extraction,
            "streaming_memory_high_bytes": self.settings.streaming_memory_high_bytes,
            "streaming_memory_resume_bytes": self.settings.streaming_memory_resume_bytes,
            "streaming_prefetch_queue_depth": self.settings.streaming_prefetch_queue_depth,
            "compute_ramp_initial_workers": self.settings.compute_ramp_initial_workers,
            "day_callback_cpu_tokens": self.settings.day_callback_cpu_tokens,
            "overlap_day_callbacks": self.settings.overlap_day_callbacks,
            "max_materialized_days_observed": (
                self.max_materialized_days_observed
            ),
            "max_compute_tasks_in_flight_observed": (
                self.max_compute_tasks_in_flight_observed
            ),
            "max_busy_workers_observed": self.max_busy_workers_observed,
            "raw_day_parent_retained_bytes_current": (
                self.raw_day_parent_retained_bytes_current
            ),
            "raw_day_parent_retained_bytes_peak": (
                self.raw_day_parent_retained_bytes_peak
            ),
            "submitted_stock_frames": self.submitted_stock_frames,
            "completed_stock_frames_released": (
                self.completed_stock_frames_released
            ),
            "compute_payloads_in_flight": self.compute_payloads_in_flight,
            "compute_payloads_in_flight_peak": (
                self.compute_payloads_in_flight_peak
            ),
            "retained_task_payload_bytes": self.retained_task_payload_bytes,
            "day_callback_seconds": self.day_callback_seconds,
            "day_commit_seconds": self.day_commit_seconds,
            "failure_jsonl_path": self.failure_jsonl_path,
            "progress_jsonl_path": self.progress_jsonl_path,
            "progress_hot_jsonl_path": self.progress_hot_jsonl_path,
            "progress_checkpoint_path": self.progress_checkpoint_path,
            "retained_accounting_seconds": self.retained_accounting_seconds,
            "retained_accounting_measured_frame_count": (
                self.retained_accounting_measured_frame_count
            ),
            "scheduler_queue_fill_seconds": self.scheduler_queue_fill_seconds,
            "scheduler_initial_queue_fill_seconds": (
                self.scheduler_initial_queue_fill_seconds
            ),
            "scheduler_queue_ramp_seconds": self.scheduler_queue_ramp_seconds,
            "scheduler_phase_fields": [
                "parent_prepare_and_submit",
                "queue_wait",
                "worker_execution",
                "parent_receive",
            ],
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


@dataclass(frozen=True)
class _PreparedCodeDay:
    code: str
    input_rows: int


@dataclass(frozen=True)
class _ConsumeDayResult:
    records: tuple[TaskRecord, ...]
    max_compute_tasks_in_flight: int
    max_busy_workers: int
    raw_day_parent_retained_bytes_current: int
    raw_day_parent_retained_bytes_peak: int
    submitted_stock_frames: int
    completed_stock_frames_released: int
    compute_payloads_in_flight: int
    compute_payloads_in_flight_peak: int
    retained_accounting_seconds: float
    retained_accounting_measured_frame_count: int
    scheduler_queue_fill_seconds: float
    scheduler_initial_queue_fill_seconds: float
    scheduler_queue_ramp_seconds: float


@dataclass(frozen=True)
class _StreamingConsumeResult:
    consume: _ConsumeDayResult
    extraction_seconds: float
    compute_seconds: float


@dataclass(frozen=True)
class _WorkerOutcome:
    records: tuple[TaskRecord, ...]
    queue_wait: float
    worker_execution: float
    worker_started_at: float
    worker_finished_at: float


class _ProgressPersistence:
    """Keep high-frequency progress local and publish bounded durable evidence."""

    def __init__(
        self,
        *,
        source: Path,
        target: Path,
        interval_seconds: float,
    ) -> None:
        interval = float(interval_seconds)
        if interval < 0:
            raise ValueError(
                "progress_checkpoint_interval_seconds must be non-negative"
            )
        self.source = Path(source)
        self.target = Path(target)
        self.interval_seconds = interval
        self.checkpoint_path = self.target.with_suffix(".checkpoint.json")
        self._last_checkpoint = 0.0
        self._finalized = False

    def publish_checkpoint(self, *, force: bool = False) -> None:
        if self._finalized:
            return
        now = time.monotonic()
        if (
            not force
            and self._last_checkpoint > 0.0
            and now - self._last_checkpoint < self.interval_seconds
        ):
            return
        try:
            stat = self.source.stat()
        except OSError:
            return
        self._write_checkpoint(
            source_size_bytes=int(stat.st_size),
            final=False,
            persisted_size_bytes=(
                int(self.target.stat().st_size) if self.target.is_file() else 0
            ),
        )
        self._last_checkpoint = now

    def publish_final(self) -> None:
        if self._finalized:
            return
        self.target.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.target.with_name(
            f".{self.target.name}.{os.getpid()}.{time.time_ns()}.tmp"
        )
        source_size = 0
        with _exclusive_jsonl_lock(self.source):
            try:
                with self.source.open("rb") as source, temporary.open("xb") as sink:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        sink.write(chunk)
                        source_size += len(chunk)
                os.replace(temporary, self.target)
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
        persisted_size = int(self.target.stat().st_size)
        if source_size != persisted_size:
            raise RuntimeError(
                "persisted progress size differs from hot progress source"
            )
        self._write_checkpoint(
            source_size_bytes=source_size,
            final=True,
            persisted_size_bytes=persisted_size,
        )
        self.source.unlink(missing_ok=True)
        self.source.with_name(f".{self.source.name}.lock").unlink(missing_ok=True)
        self._finalized = True

    def _write_checkpoint(
        self,
        *,
        source_size_bytes: int,
        final: bool,
        persisted_size_bytes: int,
    ) -> None:
        payload = {
            "schema_version": "worker-progress-checkpoint-v1",
            "captured_at": datetime.now(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
            "source_path": str(self.source),
            "persistent_path": str(self.target),
            "source_size_bytes": int(source_size_bytes),
            "persisted_size_bytes": int(persisted_size_bytes),
            "final": bool(final),
        }
        self.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.checkpoint_path.with_name(
            f".{self.checkpoint_path.name}.{os.getpid()}.{time.time_ns()}.tmp"
        )
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, self.checkpoint_path)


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
        memory_reader: Callable[[], int] = _current_cgroup_memory_bytes,
        compute_memory_budget_reader: Callable[[], int] | None = None,
    ) -> None:
        self.settings = settings
        self.loader = loader
        self.streaming_loader = (
            iter_raw_day_by_code if loader is load_raw_day else None
        )
        self.extraction_executor_factory = extraction_executor_factory
        self.compute_executor_factory = compute_executor_factory
        self.telemetry_sink = telemetry_sink
        self.memory_reader = memory_reader
        self.compute_memory_budget_reader = compute_memory_budget_reader
        self._consumers: list[RegisteredConsumer] = []

    def register(
        self,
        name: str,
        handler: ConsumerHandler,
        *,
        depends_on_success_of: Sequence[str] = (),
    ) -> None:
        if any(item.name == name for item in self._consumers):
            raise ValueError(f"duplicate consumer: {name}")
        dependencies = tuple(str(value) for value in depends_on_success_of)
        if len(dependencies) != len(set(dependencies)):
            raise ValueError("consumer dependencies must be unique")
        registered_names = {item.name for item in self._consumers}
        unknown = sorted(set(dependencies).difference(registered_names))
        if unknown:
            raise ValueError(
                "consumer dependencies must be registered first: "
                + ", ".join(unknown)
            )
        self._consumers.append(
            RegisteredConsumer(
                name=name,
                handler=handler,
                depends_on_success_of=dependencies,
            )
        )

    def run(
        self,
        plans: Sequence[QueryPlan],
        *,
        manifest_path: str | Path | None = None,
        failure_path: str | Path | None = None,
        progress_path: str | Path | None = None,
        progress_hot_path: str | Path | None = None,
        progress_checkpoint_interval_seconds: float = 300.0,
        on_day_complete: (
            Callable[[DateRecord, Sequence[TaskRecord]], object] | None
        ) = None,
        retain_successful_payloads_on_failure: bool = False,
    ) -> SchedulerRun:
        if not self._consumers:
            raise ValueError("at least one consumer must be registered")
        plan_list = list(plans)
        dates = [plan.date for plan in plan_list]
        if len(dates) != len(set(dates)):
            raise ValueError("scheduler accepts at most one logical plan per date")
        failure_jsonl_path = _resolve_failure_jsonl_path(
            manifest_path=manifest_path,
            failure_path=failure_path,
        )
        progress_jsonl_path = _resolve_progress_jsonl_path(
            manifest_path=manifest_path,
            progress_path=progress_path,
        )
        worker_progress_path = (
            Path(progress_hot_path)
            if progress_hot_path is not None
            else progress_jsonl_path
        )
        progress_persistence = (
            _ProgressPersistence(
                source=worker_progress_path,
                target=progress_jsonl_path,
                interval_seconds=progress_checkpoint_interval_seconds,
            )
            if worker_progress_path is not None
            and progress_jsonl_path is not None
            and worker_progress_path.resolve() != progress_jsonl_path.resolve()
            else None
        )
        if failure_jsonl_path is not None:
            _prepare_append_only_jsonl(failure_jsonl_path)
        if worker_progress_path is not None:
            _prepare_append_only_jsonl(worker_progress_path)
        if not plan_list:
            result = SchedulerRun(
                self.settings,
                (),
                (),
                failure_jsonl_path=(
                    str(failure_jsonl_path)
                    if failure_jsonl_path is not None
                    else ""
                ),
                progress_jsonl_path=(
                    str(progress_jsonl_path)
                    if progress_jsonl_path is not None
                    else ""
                ),
                progress_hot_jsonl_path=(
                    str(worker_progress_path)
                    if worker_progress_path is not None
                    else ""
                ),
                progress_checkpoint_path=(
                    str(progress_persistence.checkpoint_path)
                    if progress_persistence is not None
                    else ""
                ),
            )
            if progress_persistence is not None:
                progress_persistence.publish_final()
            if manifest_path is not None:
                result.write_manifest(manifest_path)
            return result

        extraction_parser_budget = max(
            (
                max(
                    self.settings.parser_threads_per_stream,
                    sum(
                        plan.stream_query_shards_by_table.get(table, 1)
                        for table in plan.tables
                    ),
                )
                if plan.shared_stream_parser_budget
                else (
                    sum(
                        plan.stream_query_shards_by_table.get(table, 1)
                        for table in plan.tables
                    )
                    if plan.stream_query_shards_by_table
                    else plan.table_parallelism
                )
                * self.settings.parser_threads_per_stream
            )
            for plan in plan_list
        )
        if extraction_parser_budget > self.settings.quota.cpu_cores:
            raise ValueError(
                "stream query parallelism * parser_threads_per_stream exceeds "
                "the CPU quota: "
                f"{extraction_parser_budget} > "
                f"{self.settings.quota.cpu_cores}"
            )

        date_order = {plan.date: index for index, plan in enumerate(plan_list)}
        date_records: list[DateRecord] = []
        task_records: list[TaskRecord] = []
        tracker = _MaterializationTracker(
            self.settings.materialized_day_limit
        )
        max_compute_tasks_in_flight = 0
        max_busy_workers = 0
        raw_day_parent_retained_bytes_current = 0
        raw_day_parent_retained_bytes_peak = 0
        submitted_stock_frames = 0
        completed_stock_frames_released = 0
        compute_payloads_in_flight = 0
        compute_payloads_in_flight_peak = 0
        day_callback_seconds = 0.0
        day_commit_seconds = 0.0
        retained_accounting_seconds = 0.0
        retained_accounting_measured_frame_count = 0
        scheduler_queue_fill_seconds = 0.0
        scheduler_initial_queue_fill_seconds = 0.0
        scheduler_queue_ramp_seconds = 0.0
        _configure_worker_thread_environment(
            self.settings.worker_internal_threads
        )
        if (
            self.streaming_loader is not None
            and all(plan.codes is not None for plan in plan_list)
            and all(len(plan.tables) == 3 for plan in plan_list)
            and all(plan.table_parallelism == 3 for plan in plan_list)
        ):
            return self._run_streaming_plans(
                plan_list,
                manifest_path=manifest_path,
                failure_jsonl_path=failure_jsonl_path,
                progress_jsonl_path=progress_jsonl_path,
                worker_progress_path=worker_progress_path,
                progress_persistence=progress_persistence,
                on_day_complete=on_day_complete,
                retain_successful_payloads_on_failure=(
                    retain_successful_payloads_on_failure
                ),
            )
        if self.settings.streaming_memory_budget_bytes:
            raise ValueError("streaming memory admission requires explicit three-table streaming plans")
        with self.compute_executor_factory(
            max_workers=self.settings.compute_workers
        ) as compute_executor:
            with self.extraction_executor_factory(
                max_workers=self.settings.extract_workers
            ) as extraction_executor:
                outstanding_extractions: set[Future[Any]] = set()

                def submit_extraction(plan: QueryPlan) -> Future[Any]:
                    future = extraction_executor.submit(
                        self._load_one_day,
                        plan,
                        tracker,
                    )
                    outstanding_extractions.add(future)
                    return future

                current_future = submit_extraction(plan_list[0])
                try:
                    for index, plan in enumerate(plan_list):
                        loaded_day: _MaterializedDay | None = None
                        try:
                            loaded_day = current_future.result()
                        except Exception as exc:
                            # The loader releases its permit before raising.
                            outstanding_extractions.discard(current_future)
                            date_records.append(
                                DateRecord(
                                    date=plan.date,
                                    status="failed",
                                    code_count=0,
                                    elapsed_seconds=0.0,
                                    error=_safe_error(exc),
                                )
                            )
                        next_future = (
                            submit_extraction(plan_list[index + 1])
                            if index + 1 < len(plan_list)
                            else None
                        )
                        if loaded_day is not None:
                            raw = loaded_day.raw
                            if raw is None:
                                raise RuntimeError(
                                    "materialized day was released before consumption"
                                )
                            compute_started = time.perf_counter()
                            try:
                                codes = (
                                    plan.codes
                                    if plan.codes is not None
                                    else raw.codes
                                )
                                consume_result = self._consume_day(
                                    raw,
                                    codes,
                                    compute_executor=compute_executor,
                                    failure_path=failure_jsonl_path,
                                    progress_path=worker_progress_path,
                                    progress_persistence=progress_persistence,
                                )
                                records = list(consume_result.records)
                                compute_peak = (
                                    consume_result.max_compute_tasks_in_flight
                                )
                                busy_peak = consume_result.max_busy_workers
                                max_compute_tasks_in_flight = max(
                                    max_compute_tasks_in_flight,
                                    compute_peak,
                                )
                                max_busy_workers = max(
                                    max_busy_workers,
                                    busy_peak,
                                )
                                raw_day_parent_retained_bytes_current = (
                                    consume_result.raw_day_parent_retained_bytes_current
                                )
                                raw_day_parent_retained_bytes_peak = max(
                                    raw_day_parent_retained_bytes_peak,
                                    consume_result.raw_day_parent_retained_bytes_peak,
                                )
                                submitted_stock_frames += (
                                    consume_result.submitted_stock_frames
                                )
                                completed_stock_frames_released += (
                                    consume_result.completed_stock_frames_released
                                )
                                compute_payloads_in_flight = (
                                    consume_result.compute_payloads_in_flight
                                )
                                compute_payloads_in_flight_peak = max(
                                    compute_payloads_in_flight_peak,
                                    consume_result.compute_payloads_in_flight_peak,
                                )
                                retained_accounting_seconds += (
                                    consume_result.retained_accounting_seconds
                                )
                                retained_accounting_measured_frame_count += (
                                    consume_result.retained_accounting_measured_frame_count
                                )
                                scheduler_queue_fill_seconds += (
                                    consume_result.scheduler_queue_fill_seconds
                                )
                                scheduler_initial_queue_fill_seconds += (
                                    consume_result.scheduler_initial_queue_fill_seconds
                                )
                                scheduler_queue_ramp_seconds += (
                                    consume_result.scheduler_queue_ramp_seconds
                                )
                                failed_consumers = tuple(
                                    record
                                    for record in records
                                    if record.status == "failed"
                                )
                                blocked_consumers = tuple(
                                    record
                                    for record in records
                                    if record.status
                                    == "skipped_dependency_failed"
                                )
                                day_failed = bool(
                                    failed_consumers or blocked_consumers
                                )
                                date_record = DateRecord(
                                    date=plan.date,
                                    status=(
                                        "empty"
                                        if not codes
                                        else "failed"
                                        if day_failed
                                        else "done"
                                    ),
                                    code_count=len(codes),
                                    elapsed_seconds=(
                                        loaded_day.extraction_seconds
                                    ),
                                    compute_seconds=(
                                        time.perf_counter() - compute_started
                                    ),
                                    max_compute_tasks_in_flight_observed=(
                                        compute_peak
                                    ),
                                    max_busy_workers_observed=busy_peak,
                                    raw_day_parent_retained_bytes_current=(
                                        consume_result.raw_day_parent_retained_bytes_current
                                    ),
                                    raw_day_parent_retained_bytes_peak=(
                                        consume_result.raw_day_parent_retained_bytes_peak
                                    ),
                                    submitted_stock_frames=(
                                        consume_result.submitted_stock_frames
                                    ),
                                    completed_stock_frames_released=(
                                        consume_result.completed_stock_frames_released
                                    ),
                                    compute_payloads_in_flight=(
                                        consume_result.compute_payloads_in_flight
                                    ),
                                    compute_payloads_in_flight_peak=(
                                        consume_result.compute_payloads_in_flight_peak
                                    ),
                                    retained_accounting_seconds=(
                                        consume_result.retained_accounting_seconds
                                    ),
                                    retained_accounting_measured_frame_count=(
                                        consume_result.retained_accounting_measured_frame_count
                                    ),
                                    scheduler_queue_fill_seconds=(
                                        consume_result.scheduler_queue_fill_seconds
                                    ),
                                    scheduler_initial_queue_fill_seconds=(
                                        consume_result.scheduler_initial_queue_fill_seconds
                                    ),
                                    scheduler_queue_ramp_seconds=(
                                        consume_result.scheduler_queue_ramp_seconds
                                    ),
                                    error=(
                                        _day_failure_summary(
                                            failed_consumers,
                                            blocked_consumers,
                                        )
                                        if day_failed
                                        else ""
                                    ),
                                )
                                if (
                                    on_day_complete is not None
                                    and not day_failed
                                ):
                                    callback_started = time.perf_counter()
                                    on_day_complete(date_record, tuple(records))
                                    callback_elapsed = (
                                        time.perf_counter() - callback_started
                                    )
                                    day_callback_seconds += callback_elapsed
                                    day_commit_seconds += callback_elapsed
                                    date_record = replace(
                                        date_record,
                                        day_callback_seconds=callback_elapsed,
                                        day_commit_seconds=callback_elapsed,
                                    )
                                    records = [
                                        replace(record, payload=None)
                                        for record in records
                                    ]
                                elif (
                                    day_failed
                                    and not retain_successful_payloads_on_failure
                                ):
                                    records = [
                                        replace(record, payload=None)
                                        for record in records
                                    ]
                                task_records.extend(records)
                                date_records.append(date_record)
                            finally:
                                del raw
                                loaded_day.release()
                                outstanding_extractions.discard(current_future)
                        if next_future is not None:
                            current_future = next_future
                finally:
                    # A compute-side exception can leave the next day already
                    # materialized.  Drain and release that fixed prefetch.
                    for future in tuple(outstanding_extractions):
                        try:
                            materialized = future.result()
                        except BaseException:
                            continue
                        materialized.release()

        if progress_persistence is not None:
            progress_persistence.publish_final()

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
            max_busy_workers_observed=max_busy_workers,
            raw_day_parent_retained_bytes_current=(
                raw_day_parent_retained_bytes_current
            ),
            raw_day_parent_retained_bytes_peak=(
                raw_day_parent_retained_bytes_peak
            ),
            submitted_stock_frames=submitted_stock_frames,
            completed_stock_frames_released=completed_stock_frames_released,
            compute_payloads_in_flight=compute_payloads_in_flight,
            compute_payloads_in_flight_peak=compute_payloads_in_flight_peak,
            retained_task_payload_bytes=sum(
                _payload_retained_bytes(record.payload)
                for record in task_records
            ),
            day_callback_seconds=day_callback_seconds,
            day_commit_seconds=day_commit_seconds,
            failure_jsonl_path=(
                str(failure_jsonl_path)
                if failure_jsonl_path is not None
                else ""
            ),
            progress_jsonl_path=(
                str(progress_jsonl_path)
                if progress_jsonl_path is not None
                else ""
            ),
            progress_hot_jsonl_path=(
                str(worker_progress_path)
                if worker_progress_path is not None
                else ""
            ),
            progress_checkpoint_path=(
                str(progress_persistence.checkpoint_path)
                if progress_persistence is not None
                else ""
            ),
            retained_accounting_seconds=retained_accounting_seconds,
            retained_accounting_measured_frame_count=(
                retained_accounting_measured_frame_count
            ),
            scheduler_queue_fill_seconds=scheduler_queue_fill_seconds,
            scheduler_initial_queue_fill_seconds=(
                scheduler_initial_queue_fill_seconds
            ),
            scheduler_queue_ramp_seconds=scheduler_queue_ramp_seconds,
        )
        if tracker.active != 0:
            raise RuntimeError("materialized-day permit leaked after scheduler run")
        if manifest_path is not None:
            result.write_manifest(manifest_path)
        return result

    def _run_streaming_plans(
        self,
        plans: Sequence[QueryPlan],
        *,
        manifest_path: str | Path | None,
        failure_jsonl_path: Path | None,
        progress_jsonl_path: Path | None,
        worker_progress_path: Path | None,
        progress_persistence: "_ProgressPersistence | None",
        on_day_complete: (
            Callable[[DateRecord, Sequence[TaskRecord]], object] | None
        ),
        retain_successful_payloads_on_failure: bool,
    ) -> SchedulerRun:
        """Stream every day through one persistent bounded compute pool."""

        date_order = {plan.date: index for index, plan in enumerate(plans)}
        if self.settings.compute_workers_by_date and any(
                plan.date not in self.settings.compute_workers_by_date for plan in plans):
            raise ValueError("daily resource prescan does not cover every scheduled date")
        date_records: list[DateRecord] = []
        task_records: list[TaskRecord] = []
        max_compute_tasks_in_flight = 0
        max_busy_workers = 0
        raw_day_parent_retained_bytes_peak = 0
        submitted_stock_frames = 0
        completed_stock_frames_released = 0
        compute_payloads_in_flight_peak = 0
        callback_seconds = 0.0
        retained_accounting_seconds = 0.0
        retained_accounting_measured_frame_count = 0
        scheduler_queue_fill_seconds = 0.0
        scheduler_initial_queue_fill_seconds = 0.0
        scheduler_queue_ramp_seconds = 0.0
        max_materialized_days_observed = 1
        prefetched: _PrefetchedCodeStream | None = None
        pending_callback: tuple[
            Future[Any], int, int, int
        ] | None = None

        def finish_pending_callback() -> None:
            nonlocal callback_seconds
            nonlocal pending_callback
            if pending_callback is None:
                return
            future, date_index, task_start, task_end = pending_callback
            callback_elapsed = float(future.result())
            callback_seconds += callback_elapsed
            date_records[date_index] = replace(
                date_records[date_index],
                day_callback_seconds=callback_elapsed,
                day_commit_seconds=callback_elapsed,
            )
            task_records[task_start:task_end] = [
                replace(row, payload=None)
                for row in task_records[task_start:task_end]
            ]
            pending_callback = None

        def invoke_callback(
            date_record: DateRecord,
            records: tuple[TaskRecord, ...],
        ) -> float:
            callback_started = time.perf_counter()
            assert on_day_complete is not None
            on_day_complete(date_record, records)
            return time.perf_counter() - callback_started

        with (
            self.compute_executor_factory(
                max_workers=self.settings.compute_workers
            ) as compute_executor,
            ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="snapshot-day-commit",
            ) as callback_executor,
        ):
            if any(plan.prestart_compute_pool for plan in plans):
                warmups = [
                    compute_executor.submit(_compute_worker_ready)
                    for _ in range(self.settings.compute_workers)
                ]
                for future in warmups:
                    future.result()
            for plan_index, plan in enumerate(plans):
                day_workers = self.settings.compute_workers_by_date.get(plan.date, self.settings.compute_workers)
                previous_workers = (self.settings.compute_workers_by_date.get(
                    plans[plan_index - 1].date, self.settings.compute_workers) if plan_index else self.settings.compute_workers)
                # Heavy-day compute and adjacent-day audits use separate memory envelopes.
                if min(day_workers, previous_workers) < self.settings.compute_workers:
                    finish_pending_callback()
                started = time.perf_counter()
                records: list[TaskRecord] = []
                consume: _ConsumeDayResult | None = None
                extraction_seconds = 0.0
                compute_seconds = 0.0
                active_prefetch = prefetched
                prefetched = None

                def begin_next_prefetch() -> None:
                    nonlocal prefetched
                    nonlocal max_materialized_days_observed
                    depth = self.settings.streaming_prefetch_queue_depth
                    if not depth or plan_index + 1 >= len(plans):
                        return
                    next_plan = plans[plan_index + 1]
                    prefetched = _PrefetchedCodeStream(
                        lambda: self._open_code_stream(next_plan),
                        queue_depth=depth,
                    )
                    max_materialized_days_observed = 2

                try:
                    try:
                        streamed = self._consume_code_stream(
                            plan,
                            compute_executor=compute_executor,
                            failure_path=failure_jsonl_path,
                            progress_path=worker_progress_path,
                            progress_persistence=progress_persistence,
                            prefetched_stream=active_prefetch,
                            on_extraction_complete=begin_next_prefetch,
                            background_callback=(
                                lambda: (
                                    pending_callback[0]
                                    if pending_callback is not None
                                    else None
                                )
                            ),
                        )
                    finally:
                        if active_prefetch is not None:
                            active_prefetch.close()
                    consume = streamed.consume
                    extraction_seconds = streamed.extraction_seconds
                    compute_seconds = streamed.compute_seconds
                    records = list(consume.records)
                except Exception as exc:
                    date_record = DateRecord(
                        date=plan.date,
                        status="failed",
                        code_count=0,
                        elapsed_seconds=time.perf_counter() - started,
                        error=_safe_error(exc),
                    )
                else:
                    failed = tuple(
                        row for row in records if row.status == "failed"
                    )
                    blocked = tuple(
                        row
                        for row in records
                        if row.status == "skipped_dependency_failed"
                    )
                    day_failed = bool(failed or blocked)
                    date_record = DateRecord(
                        date=plan.date,
                        status=(
                            "empty"
                            if not plan.codes
                            else "failed"
                            if day_failed
                            else "done"
                        ),
                        code_count=len(plan.codes or ()),
                        elapsed_seconds=extraction_seconds,
                        compute_seconds=compute_seconds,
                        max_compute_tasks_in_flight_observed=(
                            consume.max_compute_tasks_in_flight
                        ),
                        max_busy_workers_observed=consume.max_busy_workers,
                        raw_day_parent_retained_bytes_current=(
                            consume.raw_day_parent_retained_bytes_current
                        ),
                        raw_day_parent_retained_bytes_peak=(
                            consume.raw_day_parent_retained_bytes_peak
                        ),
                        submitted_stock_frames=consume.submitted_stock_frames,
                        completed_stock_frames_released=(
                            consume.completed_stock_frames_released
                        ),
                        compute_payloads_in_flight=(
                            consume.compute_payloads_in_flight
                        ),
                        compute_payloads_in_flight_peak=(
                            consume.compute_payloads_in_flight_peak
                        ),
                        retained_accounting_seconds=(
                            consume.retained_accounting_seconds
                        ),
                        retained_accounting_measured_frame_count=(
                            consume.retained_accounting_measured_frame_count
                        ),
                        scheduler_queue_fill_seconds=(
                            consume.scheduler_queue_fill_seconds
                        ),
                        scheduler_initial_queue_fill_seconds=(
                            consume.scheduler_initial_queue_fill_seconds
                        ),
                        scheduler_queue_ramp_seconds=(
                            consume.scheduler_queue_ramp_seconds
                        ),
                        error=(
                            _day_failure_summary(failed, blocked)
                            if day_failed
                            else ""
                        ),
                    )
                    max_compute_tasks_in_flight = max(
                        max_compute_tasks_in_flight,
                        consume.max_compute_tasks_in_flight,
                    )
                    max_busy_workers = max(
                        max_busy_workers,
                        consume.max_busy_workers,
                    )
                    raw_day_parent_retained_bytes_peak = max(
                        raw_day_parent_retained_bytes_peak,
                        consume.raw_day_parent_retained_bytes_peak,
                    )
                    submitted_stock_frames += consume.submitted_stock_frames
                    completed_stock_frames_released += (
                        consume.completed_stock_frames_released
                    )
                    compute_payloads_in_flight_peak = max(
                        compute_payloads_in_flight_peak,
                        consume.compute_payloads_in_flight_peak,
                    )
                    retained_accounting_seconds += (
                        consume.retained_accounting_seconds
                    )
                    retained_accounting_measured_frame_count += (
                        consume.retained_accounting_measured_frame_count
                    )
                    scheduler_queue_fill_seconds += (
                        consume.scheduler_queue_fill_seconds
                    )
                    scheduler_initial_queue_fill_seconds += (
                        consume.scheduler_initial_queue_fill_seconds
                    )
                    scheduler_queue_ramp_seconds += (
                        consume.scheduler_queue_ramp_seconds
                    )
                    if (
                        day_failed
                        and not retain_successful_payloads_on_failure
                    ):
                        records = [
                            replace(row, payload=None) for row in records
                        ]
                task_records.extend(records)
                date_records.append(date_record)
                if on_day_complete is not None and date_record.status in {"done", "empty"}:
                    if self.settings.overlap_day_callbacks or self.settings.day_callback_cpu_tokens:
                        finish_pending_callback()
                        task_start = len(task_records) - len(records)
                        pending_callback = (
                            callback_executor.submit(
                                invoke_callback,
                                date_record,
                                tuple(records),
                            ),
                            len(date_records) - 1,
                            task_start,
                            len(task_records),
                        )
                    else:
                        callback_elapsed = invoke_callback(
                            date_record,
                            tuple(records),
                        )
                        callback_seconds += callback_elapsed
                        date_records[-1] = replace(
                            date_record,
                            day_callback_seconds=callback_elapsed,
                            day_commit_seconds=callback_elapsed,
                        )
                        if records:
                            task_records[-len(records):] = [
                                replace(row, payload=None) for row in records
                            ]

            finish_pending_callback()
            if prefetched is not None:
                prefetched.close()

        if progress_persistence is not None:
            progress_persistence.publish_final()
        consumer_order = {
            item.name: index for index, item in enumerate(self._consumers)
        }
        date_records.sort(key=lambda item: date_order[item.date])
        task_records.sort(
            key=lambda row: (
                date_order[row.date],
                row.code,
                consumer_order[row.consumer],
            )
        )
        result = SchedulerRun(
            settings=self.settings,
            dates=tuple(date_records),
            tasks=tuple(task_records),
            max_materialized_days_observed=max_materialized_days_observed,
            max_compute_tasks_in_flight_observed=max_compute_tasks_in_flight,
            max_busy_workers_observed=max_busy_workers,
            raw_day_parent_retained_bytes_current=0,
            raw_day_parent_retained_bytes_peak=(
                raw_day_parent_retained_bytes_peak
            ),
            submitted_stock_frames=submitted_stock_frames,
            completed_stock_frames_released=completed_stock_frames_released,
            compute_payloads_in_flight=0,
            compute_payloads_in_flight_peak=compute_payloads_in_flight_peak,
            retained_task_payload_bytes=sum(
                _payload_retained_bytes(row.payload) for row in task_records
            ),
            day_callback_seconds=callback_seconds,
            day_commit_seconds=callback_seconds,
            failure_jsonl_path=(
                str(failure_jsonl_path)
                if failure_jsonl_path is not None
                else ""
            ),
            progress_jsonl_path=(
                str(progress_jsonl_path)
                if progress_jsonl_path is not None
                else ""
            ),
            progress_hot_jsonl_path=(
                str(worker_progress_path)
                if worker_progress_path is not None
                else ""
            ),
            progress_checkpoint_path=(
                str(progress_persistence.checkpoint_path)
                if progress_persistence is not None
                else ""
            ),
            retained_accounting_seconds=retained_accounting_seconds,
            retained_accounting_measured_frame_count=(
                retained_accounting_measured_frame_count
            ),
            scheduler_queue_fill_seconds=scheduler_queue_fill_seconds,
            scheduler_initial_queue_fill_seconds=(
                scheduler_initial_queue_fill_seconds
            ),
            scheduler_queue_ramp_seconds=scheduler_queue_ramp_seconds,
        )
        if manifest_path is not None:
            result.write_manifest(manifest_path)
        return result

    def _open_code_stream(self, plan: QueryPlan) -> Iterable[Any]:
        if self.streaming_loader is None:
            raise RuntimeError("streaming daily loader is not configured")
        stream_query_count = sum(
            plan.stream_query_shards_by_table.get(table, 1)
            for table in plan.tables
        )
        parser_threads = self.settings.parser_threads_per_stream
        if plan.shared_stream_parser_budget:
            parser_threads = max(1, parser_threads // stream_query_count)
        return self.streaming_loader(
            plan,
            arrow_threads=parser_threads,
            telemetry_sink=self.telemetry_sink,
        )

    def _consume_code_stream(
        self,
        plan: QueryPlan,
        *,
        compute_executor: Executor,
        failure_path: Path | None,
        progress_path: Path | None,
        progress_persistence: "_ProgressPersistence | None" = None,
        prefetched_stream: Iterable[Any] | None = None,
        on_extraction_complete: Callable[[], None] | None = None,
        background_callback: Callable[[], Future[Any] | None] | None = None,
    ) -> _StreamingConsumeResult:
        if self.streaming_loader is None:
            raise RuntimeError("streaming daily loader is not configured")
        outcomes: list[TaskRecord] = []
        pending: dict[Future[Any], CodeTaskMetadata] = {}
        buffered: list[
            tuple[int, str, int, int, CodeDayInput]
        ] = []
        worker_intervals: list[tuple[float, float]] = []
        max_pending = self.settings.compute_queue_depth
        max_observed = 0
        submitted = 0
        completed = 0
        payload_peak = 0
        retained_current = 0
        retained_peak = 0
        retained_seconds = 0.0
        retained_frames = 0
        queue_fill_seconds = 0.0
        initial_fill_seconds = 0.0
        queue_ramp_seconds = 0.0
        ordinal = 0
        stream_started = time.perf_counter()
        first_compute_started: float | None = None
        ramp_started = stream_started
        memory_throttled = False

        def dispatch_limit() -> int:
            nonlocal memory_throttled
            callback = background_callback() if background_callback else None
            if callback is not None and callback.done():
                callback.result()
            limit = min(
                max_pending,
                self.settings.compute_workers,
                self.settings.compute_workers_by_date.get(plan.date, self.settings.compute_workers),
                self.settings.compute_ramp_initial_workers + completed,
            )
            if callback is not None and not callback.done():
                limit = min(
                    limit,
                    max(
                        1,
                        self.settings.quota.cpu_cores
                        - self.settings.day_callback_cpu_tokens,
                    ),
                )
            high = self.settings.streaming_memory_high_bytes
            if high:
                observed = self.memory_reader()
                if observed >= high:
                    memory_throttled = True
                elif (
                    memory_throttled
                    and observed <= self.settings.streaming_memory_resume_bytes
                ):
                    memory_throttled = False
                if memory_throttled:
                    return 0
            return limit

        def finish_future(future: Future[Any]) -> None:
            nonlocal completed
            metadata = pending.pop(future)
            completed += 1
            try:
                worker_outcome = future.result()
            except Exception as exc:
                outcomes.extend(
                    _worker_failure_records(
                        metadata,
                        self._consumers,
                        exc,
                        failure_path=failure_path,
                        progress_path=progress_path,
                    )
                )
                return
            received_at = time.time()
            worker_intervals.append(
                (
                    worker_outcome.worker_started_at,
                    worker_outcome.worker_finished_at,
                )
            )
            outcomes.extend(
                replace(
                    record,
                    parent_prepare_and_submit=(
                        metadata.parent_prepare_and_submit
                    ),
                    queue_wait=worker_outcome.queue_wait,
                    worker_execution=worker_outcome.worker_execution,
                    parent_receive=max(
                        0.0,
                        received_at - worker_outcome.worker_finished_at,
                    ),
                    worker_started_at=worker_outcome.worker_started_at,
                    worker_finished_at=worker_outcome.worker_finished_at,
                )
                for record in worker_outcome.records
            )

        def harvest_ready() -> None:
            for future in tuple(pending):
                if future.done():
                    finish_future(future)

        def fill_pending() -> None:
            nonlocal first_compute_started
            nonlocal initial_fill_seconds
            nonlocal max_observed
            nonlocal queue_fill_seconds
            nonlocal queue_ramp_seconds
            nonlocal retained_current
            nonlocal submitted
            nonlocal payload_peak
            fill_started = time.perf_counter()
            capacity = dispatch_limit()
            while buffered and len(pending) < capacity:
                held = []
                selected = None
                static_budget = self.settings.compute_memory_budget_by_date.get(
                    plan.date, self.settings.streaming_memory_budget_bytes)
                budget = static_budget
                if self.compute_memory_budget_reader is not None:
                    budget = min(budget, max(0, int(self.compute_memory_budget_reader())))
                row_bytes = self.settings.streaming_memory_bytes_per_input_row
                reserved = sum(item.input_rows for item in pending.values()) * row_bytes
                largest_pending = max((item.input_rows for item in pending.values()), default=0) * row_bytes
                backfill_ceiling = min(budget, budget - buffered[0][-1].input_rows * row_bytes + largest_pending)
                # Reserve queued as well as running work. A smaller ready stock
                # can backfill only if releasing the largest pending reservation
                # would still admit the head stock; light arrivals cannot keep
                # the head waiting behind a perpetually full memory budget.
                while buffered:
                    entry = heapq.heappop(buffered)
                    estimate = entry[-1].input_rows * row_bytes
                    if static_budget and estimate > static_budget:
                        raise ValueError(
                            f"stock {entry[-1].code} estimated compute bytes {estimate} "
                            f"exceed streaming memory budget {static_budget}"
                        )
                    if not static_budget or estimate == 0 or (reserved + estimate <= budget
                        and (not held or reserved + estimate <= backfill_ceiling)):
                        selected = entry
                        break
                    held.append(entry)
                for entry in held:
                    heapq.heappush(buffered, entry)
                if selected is None:
                    if not pending and static_budget and held:
                        raise ValueError("account memory headroom cannot admit one pending stock safely")
                    break
                _, _, _, retained, item = selected
                retained_current -= retained
                if item.input_rows == 0:
                    outcomes.extend(
                        _no_data_records(
                            item,
                            self._consumers,
                            parent_prepare_and_submit=0.0,
                        )
                    )
                    continue
                submit_started = time.perf_counter()
                if first_compute_started is None:
                    first_compute_started = submit_started
                submitted_at = time.time()
                future = compute_executor.submit(
                    _run_code_consumers,
                    item,
                    tuple(self._consumers),
                    submitted_at,
                    failure_path,
                    progress_path,
                )
                parent_seconds = time.perf_counter() - submit_started
                pending[future] = CodeTaskMetadata(
                    date=item.date,
                    code=item.code,
                    input_rows=item.input_rows,
                    parent_prepare_and_submit=parent_seconds,
                )
                submitted += 1
                max_observed = max(max_observed, len(pending))
                payload_peak = max(payload_peak, len(pending))
                if (
                    queue_ramp_seconds == 0.0
                    and len(pending) >= self.settings.compute_workers
                ):
                    queue_ramp_seconds = time.perf_counter() - ramp_started
                    initial_fill_seconds = queue_ramp_seconds
            queue_fill_seconds += time.perf_counter() - fill_started

        try:
            stream = (
                prefetched_stream
                if prefetched_stream is not None
                else self._open_code_stream(plan)
            )
            for raw in stream:
                measure_started = time.perf_counter()
                retained = sum(
                    len(frame) * (8 * len(frame.columns) + 8)
                    for frame in (raw.order, raw.trade, raw.cancel)
                )
                retained_seconds += time.perf_counter() - measure_started
                retained_frames += 3
                item = CodeDayInput(
                    date=raw.date,
                    code=raw.code,
                    order=raw.order,
                    trade=raw.trade,
                    cancel=raw.cancel,
                )
                ordinal += 1
                heapq.heappush(
                    buffered,
                    (-item.input_rows, item.code, ordinal, retained, item),
                )
                retained_current += retained
                retained_peak = max(retained_peak, retained_current)
                harvest_ready()
                if (not self.settings.streaming_dispatch_after_extraction
                        and ordinal >= self.settings.streaming_priority_lookahead):
                    fill_pending()
                if progress_persistence is not None:
                    progress_persistence.publish_checkpoint()
            extraction_seconds = time.perf_counter() - stream_started
            if on_extraction_complete is not None:
                on_extraction_complete()
            while buffered or pending:
                harvest_ready()
                fill_pending()
                if pending:
                    finish_future(next(as_completed(tuple(pending))))
                elif buffered:
                    time.sleep(0.1)
                if progress_persistence is not None:
                    progress_persistence.publish_checkpoint()
        except BaseException:
            for future in pending:
                future.cancel()
            raise

        if submitted != completed:
            raise RuntimeError("streamed compute ownership was not fully released")
        if retained_current != 0:
            raise RuntimeError(
                "streamed raw parent bytes were not fully released: "
                f"{retained_current}"
            )
        compute_seconds = (
            0.0
            if first_compute_started is None
            else time.perf_counter() - first_compute_started
        )
        return _StreamingConsumeResult(
            consume=_ConsumeDayResult(
                records=tuple(outcomes),
                max_compute_tasks_in_flight=max_observed,
                max_busy_workers=_max_interval_overlap(worker_intervals),
                raw_day_parent_retained_bytes_current=retained_current,
                raw_day_parent_retained_bytes_peak=retained_peak,
                submitted_stock_frames=submitted,
                completed_stock_frames_released=completed,
                compute_payloads_in_flight=len(pending),
                compute_payloads_in_flight_peak=payload_peak,
                retained_accounting_seconds=retained_seconds,
                retained_accounting_measured_frame_count=retained_frames,
                scheduler_queue_fill_seconds=queue_fill_seconds,
                scheduler_initial_queue_fill_seconds=initial_fill_seconds,
                scheduler_queue_ramp_seconds=queue_ramp_seconds,
            ),
            extraction_seconds=extraction_seconds,
            compute_seconds=compute_seconds,
        )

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
        failure_path: Path | None,
        progress_path: Path | None,
        progress_persistence: "_ProgressPersistence | None" = None,
    ) -> _ConsumeDayResult:
        prepared = [
            _PreparedCodeDay(
                code=str(code),
                input_rows=raw.input_rows(str(code)),
            )
            for code in codes
        ]
        prepared.sort(key=lambda value: (-value.input_rows, value.code))
        inputs = iter(prepared)
        outcomes: list[TaskRecord] = []
        pending: dict[Future[Any], CodeTaskMetadata] = {}
        worker_intervals: list[tuple[float, float]] = []
        max_pending = self.settings.compute_queue_depth
        max_observed = 0
        parent_retained_peak = raw.parent_retained_bytes()
        parent_retained_current = parent_retained_peak
        submitted_stock_frames = 0
        completed_stock_frames_released = 0
        compute_payloads_in_flight_peak = 0
        queue_fill_seconds = 0.0
        initial_queue_fill_seconds = 0.0
        queue_ramp_seconds: float | None = None
        first_fill = True
        ramp_started = time.perf_counter()

        def fill_pending() -> None:
            nonlocal compute_payloads_in_flight_peak
            nonlocal max_observed
            nonlocal parent_retained_current
            nonlocal submitted_stock_frames
            nonlocal queue_fill_seconds
            nonlocal initial_queue_fill_seconds
            nonlocal queue_ramp_seconds
            nonlocal first_fill
            fill_started = time.perf_counter()
            while len(pending) < max_pending:
                try:
                    prepared_item = next(inputs)
                except StopIteration:
                    elapsed = time.perf_counter() - fill_started
                    queue_fill_seconds += elapsed
                    if first_fill:
                        initial_queue_fill_seconds = elapsed
                        first_fill = False
                    if queue_ramp_seconds is None:
                        queue_ramp_seconds = time.perf_counter() - ramp_started
                    return
                slice_started = time.perf_counter()
                item = _code_day_input(raw, prepared_item.code)
                parent_slice_seconds = time.perf_counter() - slice_started
                if item.input_rows != prepared_item.input_rows:
                    raise RuntimeError(
                        "raw stock frame row count changed before ownership "
                        f"transfer: {prepared_item.code}"
                    )
                parent_retained_current = raw.parent_retained_bytes()
                if item.input_rows == 0:
                    outcomes.extend(
                        _no_data_records(
                            item,
                            self._consumers,
                            parent_prepare_and_submit=parent_slice_seconds,
                        )
                    )
                    del item
                    continue
                submit_started = time.perf_counter()
                submitted_at = time.time()
                future = compute_executor.submit(
                    _run_code_consumers,
                    item,
                    tuple(self._consumers),
                    submitted_at,
                    failure_path,
                    progress_path,
                )
                parent_prepare_and_submit = (
                    parent_slice_seconds
                    + time.perf_counter()
                    - submit_started
                )
                metadata = CodeTaskMetadata(
                    date=item.date,
                    code=item.code,
                    input_rows=item.input_rows,
                    parent_prepare_and_submit=parent_prepare_and_submit,
                )
                pending[future] = metadata
                submitted_stock_frames += 1
                max_observed = max(max_observed, len(pending))
                compute_payloads_in_flight_peak = max(
                    compute_payloads_in_flight_peak,
                    len(pending),
                )
                del item
                if (
                    queue_ramp_seconds is None
                    and len(pending) >= self.settings.compute_workers
                ):
                    queue_ramp_seconds = time.perf_counter() - ramp_started
            elapsed = time.perf_counter() - fill_started
            queue_fill_seconds += elapsed
            if first_fill:
                initial_queue_fill_seconds = elapsed
                first_fill = False

        fill_pending()
        while pending:
            completed_future = next(as_completed(tuple(pending)))
            metadata = pending.pop(completed_future)
            completed_stock_frames_released += 1
            try:
                worker_outcome = completed_future.result()
            except Exception as exc:
                outcomes.extend(
                    _worker_failure_records(
                        metadata,
                        self._consumers,
                        exc,
                        failure_path=failure_path,
                        progress_path=progress_path,
                    )
                )
            else:
                received_at = time.time()
                parent_receive = max(
                    0.0,
                    received_at - worker_outcome.worker_finished_at,
                )
                worker_intervals.append(
                    (
                        worker_outcome.worker_started_at,
                        worker_outcome.worker_finished_at,
                    )
                )
                outcomes.extend(
                    replace(
                        record,
                        parent_prepare_and_submit=(
                            metadata.parent_prepare_and_submit
                        ),
                        queue_wait=worker_outcome.queue_wait,
                        worker_execution=worker_outcome.worker_execution,
                        parent_receive=parent_receive,
                        worker_started_at=worker_outcome.worker_started_at,
                        worker_finished_at=worker_outcome.worker_finished_at,
                    )
                    for record in worker_outcome.records
                )
            fill_pending()
            if progress_persistence is not None:
                progress_persistence.publish_checkpoint()
        if submitted_stock_frames != completed_stock_frames_released:
            raise RuntimeError("compute stock frame ownership was not fully released")
        parent_retained_current = raw.parent_retained_bytes()
        if parent_retained_current != 0:
            raise RuntimeError(
                "raw parent retained bytes were not fully released: "
                f"{parent_retained_current}"
            )
        return _ConsumeDayResult(
            records=tuple(outcomes),
            max_compute_tasks_in_flight=max_observed,
            max_busy_workers=_max_interval_overlap(worker_intervals),
            raw_day_parent_retained_bytes_current=parent_retained_current,
            raw_day_parent_retained_bytes_peak=parent_retained_peak,
            submitted_stock_frames=submitted_stock_frames,
            completed_stock_frames_released=completed_stock_frames_released,
            compute_payloads_in_flight=len(pending),
            compute_payloads_in_flight_peak=compute_payloads_in_flight_peak,
            retained_accounting_seconds=raw.retained_accounting_seconds,
            retained_accounting_measured_frame_count=(
                raw.retained_accounting_measured_frame_count
            ),
            scheduler_queue_fill_seconds=queue_fill_seconds,
            scheduler_initial_queue_fill_seconds=initial_queue_fill_seconds,
            scheduler_queue_ramp_seconds=float(queue_ramp_seconds or 0.0),
        )


def _payload_retained_bytes(value: object, _seen: set[int] | None = None) -> int:
    """Best-effort retained-size telemetry without serializing task payloads."""

    if value is None:
        return 0
    seen = _seen if _seen is not None else set()
    identity = id(value)
    if identity in seen:
        return 0
    seen.add(identity)
    if isinstance(value, pd.DataFrame):
        return int(value.memory_usage(index=True, deep=True).sum())
    if isinstance(value, pd.Series):
        return int(value.memory_usage(index=True, deep=True))
    nbytes = getattr(value, "nbytes", None)
    if isinstance(nbytes, int):
        return max(0, nbytes)
    if isinstance(value, Mapping):
        return int(sys.getsizeof(value)) + sum(
            _payload_retained_bytes(key, seen)
            + _payload_retained_bytes(item, seen)
            for key, item in value.items()
        )
    if isinstance(value, (tuple, list, set, frozenset)):
        return int(sys.getsizeof(value)) + sum(
            _payload_retained_bytes(item, seen) for item in value
        )
    return int(sys.getsizeof(value))


def _code_day_input(raw: RawDaySlice, code: str) -> CodeDayInput:
    order, trade, cancel = raw.take_code(code)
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
    submitted_at: float,
    failure_path: Path | None,
    progress_path: Path | None,
) -> _WorkerOutcome:
    worker_started_at = time.time()
    records: list[TaskRecord] = []
    statuses: dict[str, str] = {}
    _append_worker_progress(
        progress_path,
        event_type="stock_task_start",
        item=item,
        consumer="",
        elapsed_seconds=0.0,
        status="running",
    )
    for consumer in consumers:
        failed_dependencies = tuple(
            dependency
            for dependency in consumer.depends_on_success_of
            if statuses.get(dependency) != "done"
        )
        if failed_dependencies:
            records.append(
                TaskRecord(
                    consumer=consumer.name,
                    date=item.date,
                    code=item.code,
                    status="skipped_dependency_failed",
                    input_rows=item.input_rows,
                    elapsed_seconds=0.0,
                    peak_rss_bytes=process_peak_rss_bytes(),
                    artifact_paths=(),
                    error=(
                        "dependency consumer did not succeed: "
                        + ", ".join(failed_dependencies)
                    ),
                )
            )
            statuses[consumer.name] = "skipped_dependency_failed"
            _append_worker_progress(
                progress_path,
                event_type="consumer_skipped",
                item=item,
                consumer=consumer.name,
                elapsed_seconds=0.0,
                status="skipped_dependency_failed",
                details={"failed_dependencies": list(failed_dependencies)},
            )
            continue
        started = time.perf_counter()
        reporter = _WorkerProgressReporter(
            path=progress_path,
            item=item,
            consumer=consumer.name,
            started_at=started,
        )
        reporter.start()
        token = _ACTIVE_WORKER_PROGRESS.set(reporter)
        reporter.emit(
            event_type="consumer_start",
            elapsed_seconds=0.0,
            status="running",
        )
        try:
            output = _call_consumer_with_optional_profile(consumer, item)
            if not isinstance(output, ConsumerOutput):
                raise TypeError("consumer must return ConsumerOutput")
        except Exception as exc:  # one consumer/stock must not affect the rest
            _persist_consumer_failure(
                item=item,
                consumer=consumer.name,
                exc=exc,
                failure_path=failure_path,
            )
            reporter.emit(
                event_type="consumer_failed",
                elapsed_seconds=time.perf_counter() - started,
                status="failed",
                exception_type=type(exc).__name__,
                exception_message=str(exc),
            )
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
            statuses[consumer.name] = "failed"
        else:
            reporter.emit(
                event_type="consumer_complete",
                elapsed_seconds=time.perf_counter() - started,
                status="done",
                details=reporter.current_details(),
            )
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
            statuses[consumer.name] = "done"
        finally:
            _ACTIVE_WORKER_PROGRESS.reset(token)
            reporter.stop()
    worker_finished_at = time.time()
    _append_worker_progress(
        progress_path,
        event_type="stock_task_complete",
        item=item,
        consumer="",
        elapsed_seconds=max(0.0, worker_finished_at - worker_started_at),
        status=(
            "failed"
            if any(value == "failed" for value in statuses.values())
            else "done"
        ),
        details={"consumer_statuses": statuses},
    )
    return _WorkerOutcome(
        records=tuple(records),
        queue_wait=max(0.0, worker_started_at - submitted_at),
        worker_execution=max(0.0, worker_finished_at - worker_started_at),
        worker_started_at=worker_started_at,
        worker_finished_at=worker_finished_at,
    )


def _no_data_records(
    item: CodeDayInput,
    consumers: Sequence[RegisteredConsumer],
    *,
    parent_prepare_and_submit: float | None = None,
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
            parent_prepare_and_submit=parent_prepare_and_submit,
            error="no rows for the explicit stock-day scope",
        )
        for consumer in consumers
    ]


def _worker_failure_records(
    item: CodeTaskMetadata,
    consumers: Sequence[RegisteredConsumer],
    exc: BaseException,
    *,
    failure_path: Path | None,
    progress_path: Path | None,
) -> list[TaskRecord]:
    error = _safe_error(exc)
    for consumer in consumers:
        _persist_consumer_failure(
            item=item,
            consumer=consumer.name,
            exc=exc,
            failure_path=failure_path,
        )
        _append_worker_progress(
            progress_path,
            event_type="consumer_failed",
            item=item,
            consumer=consumer.name,
            elapsed_seconds=0.0,
            status="failed",
            exception_type=type(exc).__name__,
            exception_message=str(exc),
        )
    _append_worker_progress(
        progress_path,
        event_type="stock_task_complete",
        item=item,
        consumer="",
        elapsed_seconds=0.0,
        status="failed",
        exception_type=type(exc).__name__,
        exception_message=str(exc),
    )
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
            parent_prepare_and_submit=item.parent_prepare_and_submit,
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


def _configure_worker_thread_environment(worker_internal_threads: int) -> None:
    value = str(worker_internal_threads)
    for name in _WORKER_THREAD_ENVIRONMENT:
        os.environ[name] = value


def _max_interval_overlap(intervals: Sequence[tuple[float, float]]) -> int:
    points: list[tuple[float, int]] = []
    for started_at, finished_at in intervals:
        points.append((started_at, 1))
        points.append((finished_at, -1))
    # Finish events sort before start events at the same timestamp.
    points.sort(key=lambda value: (value[0], value[1]))
    active = 0
    maximum = 0
    for _, delta in points:
        active += delta
        maximum = max(maximum, active)
    return maximum


def _safe_error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:1000]


def _resolve_failure_jsonl_path(
    *,
    manifest_path: str | Path | None,
    failure_path: str | Path | None,
) -> Path | None:
    if failure_path is not None:
        return Path(failure_path)
    configured = os.environ.get("SIRUI_FAILURE_JSONL", "").strip()
    if configured:
        return Path(configured)
    if manifest_path is None:
        return None
    manifest = Path(manifest_path)
    return manifest.with_name(f"{manifest.stem}.failures.jsonl")


def _resolve_progress_jsonl_path(
    *,
    manifest_path: str | Path | None,
    progress_path: str | Path | None,
) -> Path | None:
    if progress_path is not None:
        return Path(progress_path)
    configured = os.environ.get("SIRUI_PROGRESS_JSONL", "").strip()
    if configured:
        return Path(configured)
    if manifest_path is None:
        return None
    manifest = Path(manifest_path)
    return manifest.with_name(f"{manifest.stem}.progress.jsonl")


def _prepare_append_only_jsonl(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    descriptor = os.open(path, flags, 0o600)
    os.close(descriptor)


def _persist_consumer_failure(
    *,
    item: CodeDayInput | CodeTaskMetadata,
    consumer: str,
    exc: BaseException,
    failure_path: Path | None,
) -> None:
    traceback_text = "".join(
        traceback.format_exception(type(exc), exc, exc.__traceback__)
    )
    event = ConsumerFailureEvent(
        schema_version="consumer-failure-event-v1",
        timestamp=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        date=str(item.date),
        code=str(item.code),
        consumer=str(consumer),
        pid=os.getpid(),
        exception_type=type(exc).__name__,
        exception_message=str(exc),
        traceback=traceback_text,
    )
    summary = " ".join(
        str(exc).replace("\r", " ").replace("\n", " ").split()
    )
    print(
        "[scheduler][consumer_failed] "
        f"date={event.date} code={event.code} consumer={event.consumer} "
        f"pid={event.pid} exception={event.exception_type}: {summary[:500]}",
        file=sys.stderr,
        flush=True,
    )
    if failure_path is None:
        return
    encoded = (
        json.dumps(asdict(event), ensure_ascii=False, sort_keys=True) + "\n"
    ).encode("utf-8")
    _append_jsonl_bytes(
        failure_path,
        encoded,
        error_message=(
            "consumer failure JSONL append did not write a complete line"
        ),
    )


def update_worker_progress(
    *,
    event_type: str = "response_progress",
    immediate: bool = False,
    **details: object,
) -> None:
    """Update the active child-worker heartbeat without routing via the parent."""

    reporter = _ACTIVE_WORKER_PROGRESS.get()
    if reporter is None:
        return
    reporter.update(
        event_type=event_type,
        immediate=immediate,
        details=details,
    )


class _WorkerProgressReporter:
    def __init__(
        self,
        *,
        path: Path | None,
        item: CodeDayInput,
        consumer: str,
        started_at: float,
    ) -> None:
        self.path = path
        self.item = item
        self.consumer = consumer
        self.started_at = started_at
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._state: dict[str, object] = {
            "event_type": "consumer_progress",
            "details": {},
        }
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self.path is None:
            return
        self._thread = threading.Thread(
            target=self._heartbeat_loop,
            name=f"progress-{self.consumer}-{self.item.code}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    def update(
        self,
        *,
        event_type: str,
        immediate: bool,
        details: Mapping[str, object],
    ) -> None:
        with self._lock:
            self._state = {
                "event_type": str(event_type),
                "details": dict(details),
            }
        if immediate:
            self.emit(
                event_type=event_type,
                elapsed_seconds=time.perf_counter() - self.started_at,
                status="running",
                details=details,
            )

    def emit(
        self,
        *,
        event_type: str,
        elapsed_seconds: float,
        status: str,
        exception_type: str = "",
        exception_message: str = "",
        details: Mapping[str, object] | None = None,
    ) -> None:
        _append_worker_progress(
            self.path,
            event_type=event_type,
            item=self.item,
            consumer=self.consumer,
            elapsed_seconds=elapsed_seconds,
            status=status,
            exception_type=exception_type,
            exception_message=exception_message,
            details=details,
        )

    def current_details(self) -> dict[str, object]:
        """Snapshot the latest heartbeat payload for the completion event."""

        with self._lock:
            details = dict(self._state.get("details", {}))
        return {"last_progress": details} if details else {}

    def _heartbeat_loop(self) -> None:
        while not self._stop.wait(WORKER_PROGRESS_HEARTBEAT_SECONDS):
            with self._lock:
                state = dict(self._state)
            self.emit(
                event_type=str(state["event_type"]),
                elapsed_seconds=time.perf_counter() - self.started_at,
                status="running",
                details=state.get("details", {}),
            )


def _append_worker_progress(
    path: Path | None,
    *,
    event_type: str,
    item: CodeDayInput | CodeTaskMetadata,
    consumer: str,
    elapsed_seconds: float,
    status: str,
    exception_type: str = "",
    exception_message: str = "",
    details: Mapping[str, object] | None = None,
) -> None:
    if path is None:
        return
    payload = {
        "schema_version": "worker-progress-event-v1",
        "timestamp": datetime.now(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z"),
        "event_type": str(event_type),
        "pid": os.getpid(),
        "date": str(item.date),
        "code": str(item.code),
        "consumer": str(consumer),
        "input_rows": int(item.input_rows),
        "elapsed_seconds": float(elapsed_seconds),
        "status": str(status),
        "exception_type": str(exception_type),
        "exception_message": str(exception_message),
        "details": dict(details or {}),
    }
    _append_jsonl_payload(path, payload)


def _append_jsonl_payload(path: Path, payload: Mapping[str, object]) -> None:
    encoded = (
        json.dumps(dict(payload), ensure_ascii=False, sort_keys=True) + "\n"
    ).encode("utf-8")
    _append_jsonl_bytes(
        path,
        encoded,
        error_message="JSONL append did not write a complete line",
    )


def _append_jsonl_bytes(
    path: Path,
    encoded: bytes,
    *,
    error_message: str,
) -> None:
    # O_APPEND is not reliably atomic for concurrent writers on every shared
    # filesystem used by production. Serialize seek+write through a sibling
    # lock file so completed JSONL never contains overlap gaps or NUL holes.
    with _exclusive_jsonl_lock(path):
        flags = os.O_WRONLY | os.O_CREAT
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        descriptor = os.open(path, flags, 0o600)
        try:
            os.lseek(descriptor, 0, os.SEEK_END)
            remaining = memoryview(encoded)
            while remaining:
                written = os.write(descriptor, remaining)
                if written <= 0:
                    raise OSError(error_message)
                remaining = remaining[written:]
        finally:
            os.close(descriptor)


@contextmanager
def _exclusive_jsonl_lock(path: Path) -> Iterable[None]:
    lock_path = path.with_name(f".{path.name}.lock")
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    descriptor = os.open(lock_path, flags, 0o600)
    windows_lock = False
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"\0")
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
            windows_lock = True
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        if os.name == "nt":
            if windows_lock:
                import msvcrt

                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _call_consumer_with_optional_profile(
    consumer: RegisteredConsumer,
    item: CodeDayInput,
) -> ConsumerOutput:
    profile_code = str(getattr(consumer.handler, "profile_code", "")).strip()
    profile_date = str(getattr(consumer.handler, "profile_date", "")).strip()
    profile_output = getattr(consumer.handler, "profile_output", None)
    configured = (bool(profile_code), bool(profile_date), profile_output is not None)
    if any(configured) and not all(configured):
        raise ValueError(
            "worker profiler requires profile_code, profile_date, and profile_output"
        )
    if not all(configured) or (
        str(item.code) != profile_code or str(item.date) != profile_date
    ):
        return consumer.handler(item)

    import cProfile

    output_root = Path(profile_output)
    if output_root.suffix == ".pstats":
        target = output_root
    else:
        safe_consumer = consumer.name.replace("-", "_")
        target = output_root / (
            f"profile_{item.date}_{item.code}_{safe_consumer}_{os.getpid()}.pstats"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"worker profile output already exists: {target}")
    update_worker_progress(
        event_type="consumer_progress",
        immediate=True,
        phase="worker_profile",
        profile_output=str(target),
    )
    profiler = cProfile.Profile()
    try:
        return profiler.runcall(consumer.handler, item)
    finally:
        profiler.dump_stats(str(target))


def _day_failure_summary(
    failed: Sequence[TaskRecord],
    blocked: Sequence[TaskRecord],
) -> str:
    failed_names = sorted(
        {f"{record.code}:{record.consumer}" for record in failed}
    )
    blocked_names = sorted(
        {f"{record.code}:{record.consumer}" for record in blocked}
    )
    parts = []
    if failed_names:
        parts.append("failed=" + ",".join(failed_names))
    if blocked_names:
        parts.append("dependency_blocked=" + ",".join(blocked_names))
    return "; ".join(parts)[:1000]
