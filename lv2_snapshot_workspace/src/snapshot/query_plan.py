"""One-day logical plans, in-memory raw slices, and non-raw telemetry."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from queue import Empty, Full, Queue
import threading
import time
from types import MappingProxyType
from typing import Callable, Iterator, Mapping, Sequence

import pandas as pd

from .io import (
    DorisQuerySpec,
    DataTimeInterval,
    ParserBackend,
    PopenFactory,
    StreamMetrics,
    TABLE_COLUMNS,
    TableName,
    data_time_intervals_fingerprint,
    iter_table_by_code,
    make_query_spec,
    process_peak_rss_bytes,
    validate_codes,
    validate_columns,
    validate_data_time_intervals,
    validate_data_time_upper_bound,
    validate_date,
)
from .paths import DEFAULT_OUTPUT_ROOT
from .storage_policy import assert_allowed_derived_artifact


@dataclass(frozen=True)
class QueryPlan:
    date: str
    codes: tuple[str, ...] | None
    tables: tuple[TableName, ...] = tuple(TABLE_COLUMNS)
    data_time_upper_bound: str | None = None
    data_time_intervals_by_table: Mapping[
        TableName, tuple[DataTimeInterval, ...]
    ] = field(default_factory=dict)
    columns_by_table: Mapping[TableName, tuple[str, ...]] = field(
        default_factory=dict
    )
    priority_codes: tuple[str, ...] = ()
    table_parallelism: int = 1
    order_by_code_only: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "date", validate_date(self.date))
        if self.codes is not None:
            object.__setattr__(self, "codes", validate_codes(self.codes))
        if not self.tables:
            raise ValueError("query plan tables must not be empty")
        invalid = sorted(set(self.tables).difference(TABLE_COLUMNS))
        if invalid:
            raise ValueError(f"unsupported query plan tables: {invalid}")
        object.__setattr__(
            self,
            "tables",
            tuple(dict.fromkeys(self.tables)),
        )
        upper_bound = validate_data_time_upper_bound(
            self.date, self.data_time_upper_bound
        )
        if upper_bound is not None and self.data_time_intervals_by_table:
            raise ValueError(
                "pass data_time_upper_bound or data_time_intervals_by_table, "
                "not both"
            )
        unknown_interval_tables = sorted(
            set(self.data_time_intervals_by_table).difference(self.tables)
        )
        if unknown_interval_tables:
            raise ValueError(
                "data_time intervals configured outside planned tables: "
                f"{unknown_interval_tables}"
            )
        intervals_by_table = {
            table: validate_data_time_intervals(
                self.date,
                self.data_time_intervals_by_table.get(table, ()),
            )
            for table in self.tables
            if table in self.data_time_intervals_by_table
        }
        object.__setattr__(self, "data_time_upper_bound", upper_bound)
        object.__setattr__(
            self,
            "data_time_intervals_by_table",
            MappingProxyType(intervals_by_table),
        )
        unknown_column_tables = sorted(
            set(self.columns_by_table).difference(self.tables)
        )
        if unknown_column_tables:
            raise ValueError(
                "columns configured outside planned tables: "
                f"{unknown_column_tables}"
            )
        columns_by_table = {
            table: validate_columns(
                table,
                self.columns_by_table[table],
            )
            for table in self.tables
            if table in self.columns_by_table
        }
        missing_code = sorted(
            table
            for table, columns in columns_by_table.items()
            if "code" not in columns
        )
        if missing_code:
            raise ValueError(
                "projected query columns must include code: "
                f"{missing_code}"
            )
        object.__setattr__(
            self,
            "columns_by_table",
            MappingProxyType(columns_by_table),
        )
        priority_codes = tuple(
            sorted(
                validate_codes(self.priority_codes)
                if self.priority_codes
                else ()
            )
        )
        if priority_codes and self.codes is None:
            raise ValueError("priority_codes require an explicit stock universe")
        if priority_codes and not set(priority_codes).issubset(self.codes or ()):
            raise ValueError("priority_codes must be a subset of codes")
        object.__setattr__(self, "priority_codes", priority_codes)
        if isinstance(self.table_parallelism, bool) or not isinstance(
            self.table_parallelism, int
        ):
            raise TypeError("table_parallelism must be an integer")
        if not 1 <= self.table_parallelism <= 3:
            raise ValueError("table_parallelism must be between 1 and 3")
        if not isinstance(self.order_by_code_only, bool):
            raise TypeError("order_by_code_only must be a boolean")

    @classmethod
    def create(
        cls,
        date: str,
        codes: Sequence[str] | None,
        *,
        tables: Sequence[TableName] | None = None,
        data_time_upper_bound: str | None = None,
        data_time_intervals_by_table: Mapping[
            TableName, Sequence[DataTimeInterval]
        ] | None = None,
        columns_by_table: Mapping[
            TableName, Sequence[str]
        ] | None = None,
        priority_codes: Sequence[str] = (),
        table_parallelism: int = 1,
        order_by_code_only: bool = False,
    ) -> "QueryPlan":
        return cls(
            date=date,
            codes=None if codes is None else tuple(codes),
            tables=tuple(TABLE_COLUMNS) if tables is None else tuple(tables),
            data_time_upper_bound=data_time_upper_bound,
            data_time_intervals_by_table=(
                {}
                if data_time_intervals_by_table is None
                else {
                    table: tuple(intervals)
                    for table, intervals in data_time_intervals_by_table.items()
                }
            ),
            columns_by_table=(
                {}
                if columns_by_table is None
                else {
                    table: tuple(columns)
                    for table, columns in columns_by_table.items()
                }
            ),
            priority_codes=tuple(priority_codes),
            table_parallelism=table_parallelism,
            order_by_code_only=order_by_code_only,
        )

    def specs(self) -> tuple[DorisQuerySpec, ...]:
        return tuple(
            make_query_spec(
                self.date,
                table,
                self.codes,
                columns=self.columns_by_table.get(table),
                priority_codes=self.priority_codes,
                data_time_upper_bound=self.data_time_upper_bound,
                data_time_intervals=self.data_time_intervals_by_table.get(
                    table, ()
                ),
                order_by_code_only=self.order_by_code_only,
            )
            for table in self.tables
        )


@dataclass(frozen=True)
class QueryTelemetry:
    date: str
    table: str
    code_count: int
    rows: int
    bytes_read: int
    first_row_seconds: float
    elapsed_seconds: float
    peak_rss_bytes: int
    planned_tables: tuple[str, ...] = ()
    data_time_upper_bound: str | None = None
    data_time_intervals: tuple[DataTimeInterval, ...] = ()
    data_time_intervals_fingerprint: str = ""
    query_pushdown_fallback: bool = False
    read_rows: int = 0
    retained_rows: int = 0
    discarded_rows: int = 0
    table_parallelism: int = 1


@dataclass(frozen=True)
class RawCodeFrames:
    """One ownership-transfer unit emitted while three daily queries drain."""

    date: str
    code: str
    order: pd.DataFrame
    trade: pd.DataFrame
    cancel: pd.DataFrame

    @property
    def input_rows(self) -> int:
        return len(self.order) + len(self.trade) + len(self.cancel)


@dataclass
class RawDaySlice:
    """Raw rows for one day, resident only in memory and partitioned by code."""

    plan: QueryPlan
    table_frames: dict[TableName, dict[str, pd.DataFrame]]
    _taken_codes: set[str] = field(default_factory=set, init=False, repr=False)
    _retained_bytes_by_code: dict[str, int] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )
    _parent_retained_bytes_current: int = field(
        default=0,
        init=False,
        repr=False,
    )
    _retained_accounting_seconds: float = field(
        default=0.0,
        init=False,
        repr=False,
    )
    _retained_accounting_measured_frame_count: int = field(
        default=0,
        init=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        started = time.perf_counter()
        retained_by_code: dict[str, int] = {
            str(code): 0 for code in (self.plan.codes or ())
        }
        measured_frames = 0
        for frames in self.table_frames.values():
            for code, frame in frames.items():
                if not isinstance(frame, pd.DataFrame):
                    raise TypeError("RawDaySlice table values must be DataFrames")
                retained_by_code[str(code)] = (
                    retained_by_code.get(str(code), 0)
                    + int(frame.memory_usage(index=True, deep=True).sum())
                )
                measured_frames += 1
        current = sum(retained_by_code.values())
        if current < 0:
            raise RuntimeError("raw parent retained bytes cannot be negative")
        self._retained_bytes_by_code = retained_by_code
        self._parent_retained_bytes_current = current
        self._retained_accounting_measured_frame_count = measured_frames
        self._retained_accounting_seconds = time.perf_counter() - started

    @property
    def date(self) -> str:
        return self.plan.date

    @property
    def codes(self) -> tuple[str, ...]:
        observed = set().union(*(frames.keys() for frames in self.table_frames.values()))
        if self.plan.codes is None:
            return tuple(sorted(observed))
        return tuple(code for code in self.plan.codes if code in observed)

    def for_code(
        self, code: str
    ) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        stock = validate_codes((code,))[0]
        return tuple(
            self.table_frames.get(table, {}).get(
                stock, pd.DataFrame(columns=TABLE_COLUMNS[table])
            )
            for table in TABLE_COLUMNS
        )  # type: ignore[return-value]

    def input_rows(self, code: str) -> int:
        stock = validate_codes((code,))[0]
        return sum(
            len(self.table_frames.get(table, {}).get(stock, ()))
            for table in TABLE_COLUMNS
        )

    def take_code(
        self, code: str
    ) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """Transfer one stock's frames out of the parent RawDaySlice."""

        stock = validate_codes((code,))[0]
        if stock in self._taken_codes:
            raise RuntimeError(f"raw stock frames already taken: {stock}")
        frames = tuple(
            self.table_frames.get(table, {}).pop(
                stock, pd.DataFrame(columns=TABLE_COLUMNS[table])
            )
            for table in TABLE_COLUMNS
        )
        released = self._retained_bytes_by_code.pop(stock, 0)
        if released < 0 or released > self._parent_retained_bytes_current:
            raise RuntimeError(
                f"invalid raw retained-byte release for {stock}: {released}"
            )
        self._parent_retained_bytes_current -= released
        self._taken_codes.add(stock)
        return frames  # type: ignore[return-value]

    def parent_retained_bytes(self) -> int:
        """Return cached parent ownership in O(1)."""

        return self._parent_retained_bytes_current

    def debug_recompute_parent_retained_bytes(self) -> int:
        """Fully rescan retained frames for tests and explicit diagnostics only."""

        return sum(
            int(frame.memory_usage(index=True, deep=True).sum())
            for frames in self.table_frames.values()
            for frame in frames.values()
        )

    @property
    def retained_accounting_seconds(self) -> float:
        return self._retained_accounting_seconds

    @property
    def retained_accounting_measured_frame_count(self) -> int:
        return self._retained_accounting_measured_frame_count


TelemetrySink = Callable[[QueryTelemetry], None]


def load_raw_day(
    plan: QueryPlan,
    *,
    backend: ParserBackend = "pyarrow",
    popen_factory: PopenFactory | None = None,
    arrow_threads: int | None = None,
    retries: int = 0,
    telemetry_sink: TelemetrySink | None = None,
    peak_rss_reader: Callable[[], int] = process_peak_rss_bytes,
) -> RawDaySlice:
    """Execute exactly one query per table; retries rerun the whole table."""

    if retries < 0:
        raise ValueError("retries must not be negative")
    tables: dict[TableName, dict[str, pd.DataFrame]] = {
        table: {} for table in TABLE_COLUMNS
    }
    specs = plan.specs()
    if plan.table_parallelism == 1 or len(specs) == 1:
        loaded = [
            _load_table(
                spec,
                backend=backend,
                popen_factory=popen_factory,
                arrow_threads=arrow_threads,
                retries=retries,
                peak_rss_reader=peak_rss_reader,
                planned_tables=plan.tables,
                table_parallelism=plan.table_parallelism,
            )
            for spec in specs
        ]
    else:
        loaded = _load_tables_parallel(
            specs,
            max_workers=min(plan.table_parallelism, len(specs)),
            backend=backend,
            popen_factory=popen_factory,
            arrow_threads=arrow_threads,
            retries=retries,
            peak_rss_reader=peak_rss_reader,
            planned_tables=plan.tables,
            table_parallelism=plan.table_parallelism,
        )
    for spec, (table_frames, telemetry) in zip(specs, loaded, strict=True):
        tables[spec.table] = table_frames
        if telemetry_sink is not None:
            telemetry_sink(telemetry)
    return RawDaySlice(plan=plan, table_frames=tables)


def iter_raw_day_by_code(
    plan: QueryPlan,
    *,
    backend: ParserBackend = "pyarrow",
    popen_factory: PopenFactory | None = None,
    arrow_threads: int | None = None,
    telemetry_sink: TelemetrySink | None = None,
    peak_rss_reader: Callable[[], int] = process_peak_rss_bytes,
) -> Iterator[RawCodeFrames]:
    """Drain the three ordered table queries and release complete codes early.

    The SQL contract is unchanged: exactly one query is opened for each L2
    table.  A stock is yielded only after every table has either supplied that
    code or advanced beyond it, so a missing table leg is known rather than
    guessed.  This lets a single-day scheduler overlap extraction with factor
    workers without retaining an unnecessary whole-day barrier.
    """

    if plan.codes is None:
        raise ValueError("streaming daily extraction requires explicit codes")
    if set(plan.tables) != set(TABLE_COLUMNS):
        raise ValueError(
            "streaming daily extraction requires order, trade, and cancel"
        )
    priority_set = set(plan.priority_codes)
    expected_codes = plan.priority_codes + tuple(
        sorted(code for code in plan.codes if code not in priority_set)
    )
    if len(expected_codes) != len(set(expected_codes)):
        raise ValueError("streaming daily extraction codes must be unique")

    specs = plan.specs()
    spec_by_table = {spec.table: spec for spec in specs}
    messages: Queue[tuple[str, TableName, object, object]] = Queue(
        maxsize=256
    )
    stop = threading.Event()

    def put_message(message: tuple[str, TableName, object, object]) -> None:
        while not stop.is_set():
            try:
                messages.put(message, timeout=0.1)
                return
            except Full:
                continue

    def produce(spec: DorisQuerySpec) -> None:
        metrics = StreamMetrics()
        frame_count = 0
        try:
            kwargs: dict[str, object] = {
                "backend": backend,
                "arrow_threads": arrow_threads,
                "metrics": metrics,
                "peak_rss_reader": peak_rss_reader,
            }
            if popen_factory is not None:
                kwargs["popen_factory"] = popen_factory
            for code, frame in iter_table_by_code(spec, **kwargs):
                if stop.is_set():
                    return
                frame_count += 1
                put_message(("frame", spec.table, code, frame))
            telemetry = QueryTelemetry(
                date=spec.date,
                table=spec.table,
                code_count=frame_count,
                rows=metrics.rows,
                bytes_read=metrics.bytes_read,
                first_row_seconds=metrics.first_row_seconds,
                elapsed_seconds=metrics.elapsed_seconds,
                peak_rss_bytes=metrics.peak_rss_bytes,
                planned_tables=plan.tables,
                data_time_upper_bound=spec.data_time_upper_bound,
                data_time_intervals=spec.data_time_intervals,
                data_time_intervals_fingerprint=(
                    data_time_intervals_fingerprint(
                        spec.data_time_intervals
                    )
                ),
                query_pushdown_fallback=False,
                read_rows=metrics.read_rows,
                retained_rows=metrics.retained_rows,
                discarded_rows=metrics.discarded_rows,
                table_parallelism=plan.table_parallelism,
            )
            put_message(("done", spec.table, telemetry, None))
        except BaseException as exc:  # noqa: BLE001 - relay exact query failure.
            put_message(("error", spec.table, exc, None))

    executor = ThreadPoolExecutor(
        max_workers=len(specs),
        thread_name_prefix="doris-table-stream",
    )
    futures = [executor.submit(produce, spec) for spec in specs]
    frames: dict[TableName, dict[str, pd.DataFrame]] = {
        table: {} for table in TABLE_COLUMNS
    }
    watermarks: dict[TableName, str | None] = {
        table: None for table in TABLE_COLUMNS
    }
    completed: set[TableName] = set()
    telemetry_by_table: dict[TableName, QueryTelemetry] = {}
    expected_set = set(expected_codes)
    expected_rank = {
        code: rank for rank, code in enumerate(expected_codes)
    }
    next_code = 0

    def ready(code: str) -> bool:
        return all(
            code in frames[table]
            or table in completed
            or (
                watermarks[table] is not None
                and expected_rank[str(watermarks[table])]
                > expected_rank[code]
            )
            for table in TABLE_COLUMNS
        )

    try:
        while next_code < len(expected_codes) or len(completed) < len(specs):
            while (
                next_code < len(expected_codes)
                and ready(expected_codes[next_code])
            ):
                code = expected_codes[next_code]
                next_code += 1
                selected = {
                    table: frames[table].pop(
                        code,
                        pd.DataFrame(columns=spec_by_table[table].columns),
                    )
                    for table in TABLE_COLUMNS
                }
                yield RawCodeFrames(
                    date=plan.date,
                    code=code,
                    order=selected["order"],
                    trade=selected["trade"],
                    cancel=selected["cancel"],
                )
            if next_code >= len(expected_codes) and len(completed) == len(specs):
                break
            try:
                kind, table, first, second = messages.get(timeout=0.2)
            except Empty:
                failed = [future.exception() for future in futures if future.done()]
                error = next((value for value in failed if value is not None), None)
                if error is not None:
                    raise error
                continue
            if kind == "error":
                assert isinstance(first, BaseException)
                raise first
            if kind == "done":
                completed.add(table)
                if not isinstance(first, QueryTelemetry):
                    raise RuntimeError(
                        f"invalid streaming telemetry for table {table}"
                    )
                telemetry_by_table[table] = first
                continue
            if kind != "frame":
                raise RuntimeError(f"unknown streaming query message: {kind}")
            code = str(first)
            if code not in expected_set:
                raise RuntimeError(
                    f"Doris returned code outside the query plan: {code}"
                )
            previous = watermarks[table]
            if (
                previous is not None
                and expected_rank[code] <= expected_rank[previous]
            ):
                raise RuntimeError(
                    f"streaming table {table} code order regressed: "
                    f"{code} after {previous}"
                )
            if code in frames[table]:
                raise RuntimeError(
                    f"streaming table {table} repeated code: {code}"
                )
            assert isinstance(second, pd.DataFrame)
            watermarks[table] = code
            frames[table][code] = second

        leftovers = {
            table: tuple(values)
            for table, values in frames.items()
            if values
        }
        if leftovers:
            raise RuntimeError(
                f"streaming daily extraction retained unexpected frames: {leftovers}"
            )
        if telemetry_sink is not None:
            for spec in specs:
                telemetry_sink(telemetry_by_table[spec.table])
    finally:
        stop.set()
        for future in futures:
            future.cancel()
        executor.shutdown(wait=True, cancel_futures=True)


def _load_tables_parallel(
    specs: tuple[DorisQuerySpec, ...],
    *,
    max_workers: int,
    backend: ParserBackend,
    popen_factory: PopenFactory | None,
    arrow_threads: int | None,
    retries: int,
    peak_rss_reader: Callable[[], int],
    planned_tables: tuple[TableName, ...],
    table_parallelism: int,
) -> list[tuple[dict[str, pd.DataFrame], QueryTelemetry]]:
    executor = ThreadPoolExecutor(
        max_workers=max_workers,
        thread_name_prefix="doris-table",
    )
    futures: dict[
        Future[tuple[dict[str, pd.DataFrame], QueryTelemetry]], int
    ] = {}
    try:
        for index, spec in enumerate(specs):
            futures[
                executor.submit(
                    _load_table,
                    spec,
                    backend=backend,
                    popen_factory=popen_factory,
                    arrow_threads=arrow_threads,
                    retries=retries,
                    peak_rss_reader=peak_rss_reader,
                    planned_tables=planned_tables,
                    table_parallelism=table_parallelism,
                )
            ] = index
        results: list[
            tuple[dict[str, pd.DataFrame], QueryTelemetry] | None
        ] = [None] * len(specs)
        for future in as_completed(futures):
            results[futures[future]] = future.result()
    except BaseException:
        for future in futures:
            future.cancel()
        executor.shutdown(wait=True, cancel_futures=True)
        raise
    executor.shutdown(wait=True)
    if any(result is None for result in results):
        raise RuntimeError("parallel Doris extraction lost a table result")
    return [result for result in results if result is not None]


def _load_table(
    spec: DorisQuerySpec,
    *,
    backend: ParserBackend,
    popen_factory: PopenFactory | None,
    arrow_threads: int | None,
    retries: int,
    peak_rss_reader: Callable[[], int],
    planned_tables: tuple[TableName, ...],
    table_parallelism: int = 1,
) -> tuple[dict[str, pd.DataFrame], QueryTelemetry]:
    last_error: BaseException | None = None
    for attempt in range(retries + 1):
        metrics = StreamMetrics()
        frames: dict[str, pd.DataFrame] = {}
        kwargs: dict[str, object] = {
            "backend": backend,
            "arrow_threads": arrow_threads,
            "metrics": metrics,
            "peak_rss_reader": peak_rss_reader,
        }
        if popen_factory is not None:
            kwargs["popen_factory"] = popen_factory
        try:
            for code, frame in iter_table_by_code(spec, **kwargs):
                frames[code] = frame
            return frames, QueryTelemetry(
                date=spec.date,
                table=spec.table,
                code_count=len(frames),
                rows=metrics.rows,
                bytes_read=metrics.bytes_read,
                first_row_seconds=metrics.first_row_seconds,
                elapsed_seconds=metrics.elapsed_seconds,
                peak_rss_bytes=metrics.peak_rss_bytes,
                planned_tables=planned_tables,
                data_time_upper_bound=spec.data_time_upper_bound,
                data_time_intervals=spec.data_time_intervals,
                data_time_intervals_fingerprint=(
                    data_time_intervals_fingerprint(spec.data_time_intervals)
                ),
                query_pushdown_fallback=False,
                read_rows=metrics.read_rows,
                retained_rows=metrics.retained_rows,
                discarded_rows=metrics.discarded_rows,
                table_parallelism=table_parallelism,
            )
        except BaseException as exc:  # noqa: BLE001 - retry must preserve scope.
            last_error = exc
            if attempt == retries:
                raise
    assert last_error is not None
    raise last_error


_TELEMETRY_LOCK = threading.Lock()


def append_query_telemetry(
    telemetry: QueryTelemetry,
    *,
    output_root: str | Path = DEFAULT_OUTPUT_ROOT,
) -> Path:
    """Append performance metadata only; raw rows are never serialised."""

    path = assert_allowed_derived_artifact(
        Path(output_root) / "performance" / "query_telemetry.jsonl",
        kind="telemetry",
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(asdict(telemetry), ensure_ascii=False, sort_keys=True)
    with _TELEMETRY_LOCK, path.open("a", encoding="utf-8") as stream:
        stream.write(line + "\n")
    return path
    data_time_intervals_fingerprint,
    validate_data_time_intervals,
