"""One-day logical plans, in-memory raw slices, and non-raw telemetry."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field, replace
from bisect import bisect_right
from itertools import accumulate
import json
import math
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
    load_table_code_range,
    make_query_spec,
    process_peak_rss_bytes,
    validate_codes,
    validate_columns,
    validate_data_time_intervals,
    validate_data_time_upper_bound,
    validate_date,
)
from .account_sql import account_sql_limit
from .page_density import PageDensityHistory, density_width
from .paths import DEFAULT_OUTPUT_ROOT
from .storage_policy import assert_allowed_derived_artifact

# A larger jump between consecutive universe codes starts a new page, so one
# range never spans unrelated security blocks such as funds, bonds or B shares.
CODE_RANGE_MAX_GAP = 1000


def _freeze_workload_hints(values,*,codes,adaptive,target):
    if values and (not adaptive or codes is None or not set(values).issubset(codes)
            or not math.isfinite(target) or target<=0
            or any(not math.isfinite(value) or value<0 for value in values.values())):
        raise ValueError('page workload hints require finite nonnegative values within an adaptive code universe')
    return MappingProxyType(dict(values)) if values else {}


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
    stream_query_shards_by_table: Mapping[TableName, int] = field(
        default_factory=dict
    )
    shared_stream_parser_budget: bool = False
    prestart_compute_pool: bool = False
    code_range_page_size: int | None = None
    adaptive_page_size: bool = False
    range_priority_codes: tuple[str, ...] = ()
    page_density_history_path: str | None = None
    workload_by_code: Mapping[str, float] = field(default_factory=dict)
    workload_target: float = 1.0
    workload_by_table: Mapping[TableName,Mapping[str,float]] = field(default_factory=dict)
    range_prefetch_pages: int = 2

    def __post_init__(self) -> None:
        if type(self.range_prefetch_pages) is not int or not 1<=self.range_prefetch_pages<=4:
            raise ValueError('range page prefetch must be within one to four pages')
        if not isinstance(self.adaptive_page_size, bool):
            raise TypeError("adaptive_page_size must be a boolean")
        if self.adaptive_page_size and self.code_range_page_size is None:
            raise ValueError("adaptive paging requires code-range pages")
        object.__setattr__(self, "date", validate_date(self.date))
        if self.codes is not None:
            object.__setattr__(self, "codes", validate_codes(self.codes))
        freeze=lambda values:_freeze_workload_hints(values,codes=self.codes,adaptive=self.adaptive_page_size,target=self.workload_target)
        object.__setattr__(self,'workload_by_code',freeze(self.workload_by_code))
        if self.workload_by_table:
            if not set(self.workload_by_table).issubset(self.tables):
                raise ValueError('table workload hints must belong to selected tables')
            object.__setattr__(self,'workload_by_table',MappingProxyType({table:freeze(values)
                for table,values in self.workload_by_table.items()}))
        priority = validate_codes(self.range_priority_codes) if self.range_priority_codes else ()
        if priority and (self.code_range_page_size is None or self.codes is None or not set(priority).issubset(self.codes)):
            raise ValueError("range priority requires bounded pages and codes in the explicit universe")
        object.__setattr__(self, "range_priority_codes", tuple(priority))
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
        unknown_shard_tables = sorted(
            set(self.stream_query_shards_by_table).difference(self.tables)
        )
        if unknown_shard_tables:
            raise ValueError(
                "stream query shards configured outside planned tables: "
                f"{unknown_shard_tables}"
            )
        stream_shards: dict[TableName, int] = {}
        for table, value in self.stream_query_shards_by_table.items():
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError("stream query shard counts must be integers")
            if not 1 <= value <= 4:
                raise ValueError(
                    "stream query shard counts must be between 1 and 4"
                )
            if value > 1 and self.codes is None:
                raise ValueError(
                    "stream query sharding requires an explicit stock universe"
                )
            stream_shards[table] = value
        object.__setattr__(
            self,
            "stream_query_shards_by_table",
            MappingProxyType(stream_shards),
        )
        if not isinstance(self.shared_stream_parser_budget, bool):
            raise TypeError("shared_stream_parser_budget must be a boolean")
        if not isinstance(self.prestart_compute_pool, bool):
            raise TypeError("prestart_compute_pool must be a boolean")
        if self.code_range_page_size is not None:
            if self.table_parallelism != 1:
                raise ValueError("code-range plans require table_parallelism=1")
            size = self.code_range_page_size
            if isinstance(size, bool) or not isinstance(size, int):
                raise TypeError("code_range_page_size must be an integer")
            if size < 1:
                raise ValueError("code_range_page_size must be positive")
            if self.codes is None:
                raise ValueError("code-range paging requires an explicit stock universe")
            if stream_shards or self.priority_codes or self.order_by_code_only:
                raise ValueError(
                    "code-range paging replaces stream shards, priority codes "
                    "and server-side ordering"
                )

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
        stream_query_shards_by_table: Mapping[TableName, int] | None = None,
        shared_stream_parser_budget: bool = False,
        prestart_compute_pool: bool = False,
        code_range_page_size: int | None = None,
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
            stream_query_shards_by_table=(
                {}
                if stream_query_shards_by_table is None
                else dict(stream_query_shards_by_table)
            ),
            shared_stream_parser_budget=shared_stream_parser_budget,
            prestart_compute_pool=prestart_compute_pool,
            code_range_page_size=code_range_page_size,
        )

    @classmethod
    def for_research(
        cls, date: str, codes: Sequence[str], *, tables: Sequence[TableName],
        columns_by_table: Mapping[TableName, Sequence[str]] | None = None,
        data_time_intervals_by_table: Mapping[TableName, Sequence[DataTimeInterval]] | None = None,
        data_time_upper_bound: str | None = None,
        code_range_page_size: int = 80,
        adaptive_page_size: bool = True,
        range_priority_codes: Sequence[str] = (),
        page_density_history_path: str | Path | None = None,
        workload_by_code: Mapping[str,float] | None = None,
        workload_target: float = 1.,
        workload_by_table: Mapping[TableName,Mapping[str,float]] | None = None,
    ) -> "QueryPlan":
        """后续研究任务入口：仅取需要的表，单查询范围分页。"""
        return cls(
            date, codes, tables=tuple(tables), columns_by_table=columns_by_table or {},
            data_time_intervals_by_table=data_time_intervals_by_table or {},
            data_time_upper_bound=data_time_upper_bound,
            code_range_page_size=code_range_page_size, table_parallelism=1,
            prestart_compute_pool=True, adaptive_page_size=adaptive_page_size,
            range_priority_codes=tuple(range_priority_codes),
            page_density_history_path=None if page_density_history_path is None else str(page_density_history_path),
            workload_by_code=workload_by_code or {},workload_target=workload_target,workload_by_table=workload_by_table or {},
        )

    def code_range_blocks(self) -> tuple[tuple[str, ...], ...]:
        """完整优先股票区间与其余区间互不重叠。"""
        priority = set(self.range_priority_codes)
        blocks, current = [], []
        for code in sorted(self.codes or ()):
            if code in priority:
                if current:
                    blocks.append(tuple(current))
                    current = []
            else:
                if current and int(code) - int(current[-1]) > CODE_RANGE_MAX_GAP:
                    blocks.append(tuple(current))
                    current = []
                current.append(code)
        if current:
            blocks.append(tuple(current))
        return tuple([(code,) for code in self.range_priority_codes] + blocks)

    def code_range_pages(self) -> tuple[tuple[str, ...], ...]:
        """Return the fixed-width starting layout; research reads adapt at runtime."""

        if self.code_range_page_size is None or self.codes is None:
            raise ValueError("plan does not page by code range")
        return tuple(block[start:start + self.code_range_page_size]
            for block in self.code_range_blocks() for start in range(0, len(block), self.code_range_page_size))

    def code_range_spec(
        self, table: TableName, page: Sequence[str]
    ) -> DorisQuerySpec:
        codes = tuple(page)
        return make_query_spec(
            self.date,
            table,
            codes,
            columns=self.columns_by_table.get(table),
            data_time_upper_bound=self.data_time_upper_bound,
            data_time_intervals=self.data_time_intervals_by_table.get(table, ()),
            code_range=(codes[0], codes[-1]),
        )

    def specs(self) -> tuple[DorisQuerySpec, ...]:
        if self.code_range_page_size is not None:
            raise ValueError("code-range plans issue one spec per page")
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

    def streaming_specs(
        self,
    ) -> tuple[tuple[TableName, int, DorisQuerySpec], ...]:
        """Return ordered-stream query shards with disjoint code ownership."""

        if self.codes is None:
            raise ValueError("stream query sharding requires explicit codes")
        if self.code_range_page_size is not None:
            raise ValueError("code-range plans issue one spec per page")
        priority_set = set(self.priority_codes)
        expected_codes = self.priority_codes + tuple(
            sorted(code for code in self.codes if code not in priority_set)
        )
        result: list[tuple[TableName, int, DorisQuerySpec]] = []
        for table in self.tables:
            shard_count = min(
                self.stream_query_shards_by_table.get(table, 1),
                len(expected_codes),
            )
            partitions = tuple(
                expected_codes[index::shard_count]
                for index in range(shard_count)
            )
            for shard_index, codes in enumerate(partitions):
                priority_codes = tuple(
                    code for code in codes if code in priority_set
                )
                result.append(
                    (
                        table,
                        shard_index,
                        make_query_spec(
                            self.date,
                            table,
                            codes,
                            columns=self.columns_by_table.get(table),
                            priority_codes=priority_codes,
                            data_time_upper_bound=self.data_time_upper_bound,
                            data_time_intervals=(
                                self.data_time_intervals_by_table.get(table, ())
                            ),
                            order_by_code_only=self.order_by_code_only,
                        ),
                    )
                )
        return tuple(result)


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
    query_count: int = 1
    parser_threads_per_query: int = 1
    drain_seconds: float = 0.0
    sql_lock_wait_seconds: float = 0.0
    trading_window_wait_seconds: float = 0.0
    sql_first_byte_seconds: float = 0.0
    transfer_after_first_byte_seconds: float = 0.0
    sql_timing_boundary: str = "unmeasured legacy path"
    parse_seconds: float = 0.0
    grouping_seconds: float = 0.0
    max_completed_query_rows: int = 0
    max_completed_query_bytes: int = 0
    initial_page_widths: tuple[int, ...] = ()
    density_seed_date: str | None = None


@dataclass(frozen=True)
class RawCodeFrames:
    """One ownership-transfer unit emitted while three daily queries drain."""

    date: str
    code: str
    order: pd.DataFrame
    trade: pd.DataFrame
    cancel: pd.DataFrame
    channel_closure_evidence: object | None = field(default=None, repr=False, compare=False)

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

    def _take_table_day(self,table,raw):
        """Transfer a measured single-table owner without rescanning its rows."""
        if (raw is self or raw.plan.date!=self.plan.date or raw.plan.codes!=self.plan.codes
                or raw.plan.tables!=(table,) or raw._taken_codes or self._taken_codes
                or self.table_frames.get(table) or any(frames for name,frames in raw.table_frames.items() if name!=table)):
            raise ValueError('table-day transfer requires independent untouched owners of the same stock universe')
        self.table_frames[table]=raw.table_frames.pop(table,{})
        for code,value in raw._retained_bytes_by_code.items():
            self._retained_bytes_by_code[code]=self._retained_bytes_by_code.get(code,0)+value
        self._parent_retained_bytes_current+=raw._parent_retained_bytes_current
        self._retained_accounting_measured_frame_count+=raw._retained_accounting_measured_frame_count
        self._retained_accounting_seconds+=raw._retained_accounting_seconds
        raw._retained_bytes_by_code={}
        raw._parent_retained_bytes_current=raw._retained_accounting_measured_frame_count=0
        raw._retained_accounting_seconds=0.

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
    if plan.workload_by_table:
        if retries:
            raise ValueError('code-range plans do not retry partial days')
        callback_lock=threading.Lock()
        observations=[]
        def collect(table):
            history=plan.page_density_history_path
            if history is not None:
                path=Path(history)
                history=str(path.with_name(path.stem+'-'+table+path.suffix))
            single=replace(plan,tables=(table,),table_parallelism=1,workload_by_table={},
                range_prefetch_pages=max(2,min(4,account_sql_limit())),
                workload_by_code=plan.workload_by_table.get(table,plan.workload_by_code),
                columns_by_table={key:value for key,value in plan.columns_by_table.items() if key==table},
                data_time_intervals_by_table={key:value for key,value in plan.data_time_intervals_by_table.items() if key==table},
                stream_query_shards_by_table={key:value for key,value in plan.stream_query_shards_by_table.items() if key==table},
                page_density_history_path=history)
            def record(value):
                with callback_lock:observations.append(value)
            raw=load_raw_day(single,backend=backend,popen_factory=popen_factory,
                arrow_threads=arrow_threads,telemetry_sink=record,peak_rss_reader=peak_rss_reader)
            return table,raw
        with ThreadPoolExecutor(max_workers=min(3,len(plan.tables)),thread_name_prefix='table-pages') as executor:
            loaded=list(executor.map(collect,plan.tables))
        combined=loaded[0][1]
        combined.plan=plan
        for table,raw in loaded[1:]:combined._take_table_day(table,raw)
        if telemetry_sink is not None:
            for value in sorted(observations,key=lambda row:plan.tables.index(row.table)):
                telemetry_sink(value)
        return combined
    if plan.code_range_page_size is not None:
        if retries:
            raise ValueError("code-range plans do not retry partial days")
        for raw in _iter_code_range_pages(
            plan,
            backend=backend,
            popen_factory=popen_factory,
            arrow_threads=arrow_threads,
            telemetry_sink=telemetry_sink,
            peak_rss_reader=peak_rss_reader,
        ):
            for table in TABLE_COLUMNS:
                frame = getattr(raw, table)
                if len(frame):
                    tables[table][raw.code] = frame
        return RawDaySlice(plan=plan, table_frames=tables)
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
    """Drain ordered table-query shards and release complete codes early.

    Shards own disjoint, interleaved code sets. A stock is yielded only after
    its owning shard for every table has supplied that code or advanced beyond
    it, so missing table legs remain explicit while large queries drain in
    parallel.
    """

    if plan.workload_by_table:
        raise ValueError('table-specific page workloads require the complete in-memory day loader')
    if plan.codes is None:
        raise ValueError("streaming daily extraction requires explicit codes")
    if plan.code_range_page_size is not None:
        yield from _iter_code_range_pages(
            plan,
            backend=backend,
            popen_factory=popen_factory,
            arrow_threads=arrow_threads,
            telemetry_sink=telemetry_sink,
            peak_rss_reader=peak_rss_reader,
        )
        return
    if set(plan.tables) != set(TABLE_COLUMNS):
        raise ValueError(
            "ordered streaming daily extraction requires order, trade, and cancel"
        )
    priority_set = set(plan.priority_codes)
    expected_codes = plan.priority_codes + tuple(
        sorted(code for code in plan.codes if code not in priority_set)
    )
    if len(expected_codes) != len(set(expected_codes)):
        raise ValueError("streaming daily extraction codes must be unique")

    stream_specs = plan.streaming_specs()
    source_specs = {
        (table, shard_index): spec
        for table, shard_index, spec in stream_specs
    }
    source_for_code = {
        table: {
            code: source
            for source, spec in source_specs.items()
            if source[0] == table
            for code in (spec.codes or ())
        }
        for table in TABLE_COLUMNS
    }
    messages: Queue[
        tuple[str, tuple[TableName, int], object, object]
    ] = Queue(
        maxsize=max(256, len(expected_codes) * len(stream_specs))
    )
    stop = threading.Event()

    def put_message(
        message: tuple[str, tuple[TableName, int], object, object]
    ) -> None:
        while not stop.is_set():
            try:
                messages.put(message, timeout=0.1)
                return
            except Full:
                continue

    def produce(source: tuple[TableName, int], spec: DorisQuerySpec) -> None:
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
                put_message(("frame", source, code, frame))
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
                parser_threads_per_query=int(arrow_threads or 1),
            )
            put_message(("done", source, telemetry, None))
        except BaseException as exc:  # noqa: BLE001 - relay exact query failure.
            put_message(("error", source, exc, None))

    executor = ThreadPoolExecutor(
        max_workers=len(stream_specs),
        thread_name_prefix="doris-table-stream",
    )
    futures = [
        executor.submit(produce, (table, shard_index), spec)
        for table, shard_index, spec in stream_specs
    ]
    frames: dict[tuple[TableName, int], dict[str, pd.DataFrame]] = {
        source: {} for source in source_specs
    }
    watermarks: dict[tuple[TableName, int], str | None] = {
        source: None for source in source_specs
    }
    completed: set[tuple[TableName, int]] = set()
    telemetry_by_source: dict[tuple[TableName, int], QueryTelemetry] = {}
    expected_set = set(expected_codes)
    expected_rank = {
        code: rank for rank, code in enumerate(expected_codes)
    }
    next_code = 0

    def ready(code: str) -> bool:
        return all(
            code in frames[source_for_code[table][code]]
            or source_for_code[table][code] in completed
            or (
                watermarks[source_for_code[table][code]] is not None
                and expected_rank[
                    str(watermarks[source_for_code[table][code]])
                ]
                > expected_rank[code]
            )
            for table in TABLE_COLUMNS
        )

    try:
        while (
            next_code < len(expected_codes)
            or len(completed) < len(stream_specs)
        ):
            while (
                next_code < len(expected_codes)
                and ready(expected_codes[next_code])
            ):
                code = expected_codes[next_code]
                next_code += 1
                selected = {
                    table: frames[source_for_code[table][code]].pop(
                        code,
                        pd.DataFrame(
                            columns=source_specs[
                                source_for_code[table][code]
                            ].columns
                        ),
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
            if (
                next_code >= len(expected_codes)
                and len(completed) == len(stream_specs)
            ):
                break
            try:
                kind, source, first, second = messages.get(timeout=0.2)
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
                completed.add(source)
                if not isinstance(first, QueryTelemetry):
                    raise RuntimeError(
                        f"invalid streaming telemetry for source {source}"
                    )
                telemetry_by_source[source] = first
                continue
            if kind != "frame":
                raise RuntimeError(f"unknown streaming query message: {kind}")
            code = str(first)
            if code not in expected_set:
                raise RuntimeError(
                    f"Doris returned code outside the query plan: {code}"
                )
            if code not in (source_specs[source].codes or ()):
                raise RuntimeError(
                    f"Doris returned code outside stream shard {source}: {code}"
                )
            previous = watermarks[source]
            if (
                previous is not None
                and expected_rank[code] <= expected_rank[previous]
            ):
                raise RuntimeError(
                    f"streaming source {source} code order regressed: "
                    f"{code} after {previous}"
                )
            if code in frames[source]:
                raise RuntimeError(
                    f"streaming source {source} repeated code: {code}"
                )
            assert isinstance(second, pd.DataFrame)
            watermarks[source] = code
            frames[source][code] = second

        leftovers = {
            str(source): tuple(values)
            for source, values in frames.items()
            if values
        }
        if leftovers:
            raise RuntimeError(
                f"streaming daily extraction retained unexpected frames: {leftovers}"
            )
        if telemetry_sink is not None:
            for table in plan.tables:
                shard_telemetry = [
                    telemetry_by_source[source]
                    for source in source_specs
                    if source[0] == table
                ]
                first = shard_telemetry[0]
                telemetry_sink(
                    QueryTelemetry(
                        date=first.date,
                        table=table,
                        code_count=sum(item.code_count for item in shard_telemetry),
                        rows=sum(item.rows for item in shard_telemetry),
                        bytes_read=sum(item.bytes_read for item in shard_telemetry),
                        first_row_seconds=min(
                            item.first_row_seconds for item in shard_telemetry
                        ),
                        elapsed_seconds=max(
                            item.elapsed_seconds for item in shard_telemetry
                        ),
                        peak_rss_bytes=max(
                            item.peak_rss_bytes for item in shard_telemetry
                        ),
                        planned_tables=first.planned_tables,
                        data_time_upper_bound=first.data_time_upper_bound,
                        data_time_intervals=first.data_time_intervals,
                        data_time_intervals_fingerprint=(
                            first.data_time_intervals_fingerprint
                        ),
                        query_pushdown_fallback=any(
                            item.query_pushdown_fallback
                            for item in shard_telemetry
                        ),
                        read_rows=sum(item.read_rows for item in shard_telemetry),
                        retained_rows=sum(
                            item.retained_rows for item in shard_telemetry
                        ),
                        discarded_rows=sum(
                            item.discarded_rows for item in shard_telemetry
                        ),
                        table_parallelism=first.table_parallelism,
                        query_count=len(shard_telemetry),
                        parser_threads_per_query=first.parser_threads_per_query,
                    )
                )
    finally:
        stop.set()
        for future in futures:
            future.cancel()
        executor.shutdown(wait=True, cancel_futures=True)


def _iter_code_range_pages(
    plan: QueryPlan,
    *,
    backend: ParserBackend,
    popen_factory: PopenFactory | None,
    arrow_threads: int | None,
    telemetry_sink: TelemetrySink | None,
    peak_rss_reader: Callable[[], int],
) -> Iterator[RawCodeFrames]:
    """Release stocks in code order with account-limited concurrent SQL.

    Two permits cover all consumed, queued and building pages. Each table
    keeps the same complete-page parsing and stable per-stock row order.
    """

    pages = plan.code_range_pages()
    tables = plan.tables
    loaded: Queue[tuple[str, object, object, object]] = Queue(maxsize=1)
    stop = threading.Event()
    admission = threading.Semaphore(plan.range_prefetch_pages)
    blocks = plan.code_range_blocks()
    workloads=[list(accumulate((plan.workload_by_code.get(code,0.) for code in block),initial=0.))
        for block in blocks] if plan.workload_by_code else None
    initial_widths = [int(plan.code_range_page_size or 80)] * len(blocks)
    seed_date = None
    history=None
    if blocks and plan.adaptive_page_size and plan.page_density_history_path is not None:
        shape=dict(blocks=blocks,tables=tables,columns=dict(plan.columns_by_table),
            upper=plan.data_time_upper_bound.replace(plan.date,'{date}') if plan.data_time_upper_bound else None,
            intervals={table:[{key:value.replace(plan.date,'{date}') if value else None
                for key,value in asdict(interval).items()} for interval in intervals]
                for table,intervals in plan.data_time_intervals_by_table.items()})
        history=PageDensityHistory(plan.page_density_history_path,shape)
        initial_widths,seed_date=history.starting_widths(blocks,initial_widths[0],plan.date)

    def put(item: tuple[str, object, object, object]) -> None:
        while not stop.is_set():
            try:
                loaded.put(item, timeout=0.1)
                return
            except Full:
                continue

    def load(spec: DorisQuerySpec) -> tuple[dict[str, pd.DataFrame], StreamMetrics]:
        metrics = StreamMetrics()
        kwargs: dict[str, object] = {
            "backend": backend,
            "arrow_threads": arrow_threads,
            "metrics": metrics,
            "peak_rss_reader": peak_rss_reader,
        }
        if popen_factory is not None:
            kwargs["popen_factory"] = popen_factory
        return load_table_code_range(spec, **kwargs), metrics

    def produce() -> None:
        limit = account_sql_limit()
        pool = ThreadPoolExecutor(max_workers=limit, thread_name_prefix="doris-range-sql")
        inflight = []
        widths = list(initial_widths)
        workload_scales=[1.]*len(blocks)
        densities=[[dict(codes=0,rows=0,bytes=0) for _ in tables] for _ in blocks]
        block_index, offset = 0, 0
        fixed = iter(pages)
        exhausted = False

        def next_page():
            nonlocal block_index, offset
            if not plan.adaptive_page_size:
                page = next(fixed, None)
                return (0, page) if page else None
            if block_index >= len(blocks):
                return None
            index = block_index
            block = blocks[index]
            stop=(max(offset+1,bisect_right(workloads[index],workloads[index][offset]+
                plan.workload_target/workload_scales[index])-1) if workloads is not None else offset+widths[index])
            page = tuple(block[offset:stop])
            offset += len(page)
            if offset >= len(block):
                block_index += 1
                offset = 0
            return index, page

        def checked_load(spec):
            if stop.is_set():
                raise RuntimeError("code-range input closed")
            return load(spec)

        try:
            while not exhausted or inflight:
                while not exhausted and len(inflight) < (plan.range_prefetch_pages if limit > 1 else 1):
                    if stop.is_set():
                        return
                    if not admission.acquire(timeout=.1 if not inflight else 0):
                        break
                    item = next_page()
                    if item is None:
                        admission.release()
                        exhausted = True
                        break
                    index, page = item
                    specs = [plan.code_range_spec(table, page) for table in tables]
                    futures = [pool.submit(checked_load, spec) for spec in specs]
                    inflight.append((index, page, specs, futures))
                if not inflight:
                    continue
                index, page, specs, futures = inflight[0]
                results = [future.result() for future in futures]
                inflight.pop(0)
                if stop.is_set():
                    return
                put(("page", page, specs, results))
                if plan.adaptive_page_size:
                    observations=[]
                    for table_index,(_,metrics) in enumerate(results):
                        item=dict(codes=len(page),rows=metrics.read_rows,bytes=metrics.bytes_read)
                        observations.append(item)
                        for key,value in item.items():
                            densities[index][table_index][key]+=value
                    widths[index]=density_width(len(blocks[index]),observations)
                    predicted=sum(plan.workload_by_code.get(code,0.) for code in page)
                    if workloads is not None and predicted>0:
                        observed_load=max(max(item['rows']/800_000,item['bytes']/(48<<20)) for item in observations)
                        workload_scales[index]=max(.05,.5*workload_scales[index]+.5*observed_load/predicted)
            if history is not None:
                history.record(plan.date,densities)
            put(("done", None, None, None))
        except BaseException as exc:  # noqa: BLE001 - relay exact query failure.
            for _, _, _, futures in inflight:
                for future in futures:
                    future.cancel()
            put(("error", exc, None, None))
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    worker = threading.Thread(
        target=produce, name="doris-code-range-pages", daemon=True
    )
    worker.start()
    per_table: dict[TableName, list[tuple[DorisQuerySpec, int, StreamMetrics]]] = {
        table: [] for table in tables
    }
    try:
        while True:
            try:
                kind, first, second, third = loaded.get(timeout=0.2)
            except Empty:
                if not worker.is_alive() and loaded.empty():
                    raise RuntimeError("code-range page loader stopped without a result")
                continue
            if kind == "error":
                assert isinstance(first, BaseException)
                raise first
            if kind == "done":
                break
            page = first
            frames_by_table: dict[TableName, tuple[DorisQuerySpec, dict[str, pd.DataFrame]]] = {}
            for table, spec, (frames, metrics) in zip(tables, second, third, strict=True):
                unexpected = sorted(set(frames).difference(page))
                if unexpected:
                    raise RuntimeError(
                        f"code-range page returned codes outside the page: {unexpected[:5]}"
                    )
                frames_by_table[table] = (spec, frames)
                per_table[table].append((spec, len(frames), metrics))
            for code in page:
                selected = {
                    table: frames.pop(code, pd.DataFrame(columns=spec.columns))
                    for table, (spec, frames) in frames_by_table.items()
                }
                yield RawCodeFrames(
                    date=plan.date,
                    code=code,
                    order=selected.get("order", pd.DataFrame(columns=TABLE_COLUMNS["order"])),
                    trade=selected.get("trade", pd.DataFrame(columns=TABLE_COLUMNS["trade"])),
                    cancel=selected.get("cancel", pd.DataFrame(columns=TABLE_COLUMNS["cancel"])),
                )
            admission.release()
        if telemetry_sink is not None:
            for table in plan.tables:
                records = per_table[table]
                spec = records[0][0]
                metrics_list = [metrics for _, _, metrics in records]
                telemetry_sink(
                    QueryTelemetry(
                        date=plan.date,
                        table=table,
                        code_count=sum(count for _, count, _ in records),
                        rows=sum(item.rows for item in metrics_list),
                        bytes_read=sum(item.bytes_read for item in metrics_list),
                        first_row_seconds=metrics_list[0].first_row_seconds,
                        elapsed_seconds=sum(
                            item.elapsed_seconds for item in metrics_list
                        ),
                        peak_rss_bytes=max(
                            item.peak_rss_bytes for item in metrics_list
                        ),
                        planned_tables=plan.tables,
                        data_time_upper_bound=spec.data_time_upper_bound,
                        data_time_intervals=spec.data_time_intervals,
                        data_time_intervals_fingerprint=(
                            data_time_intervals_fingerprint(
                                spec.data_time_intervals
                            )
                        ),
                        query_pushdown_fallback=False,
                        read_rows=sum(item.read_rows for item in metrics_list),
                        retained_rows=sum(
                            item.retained_rows for item in metrics_list
                        ),
                        discarded_rows=sum(
                            item.discarded_rows for item in metrics_list
                        ),
                        table_parallelism=plan.table_parallelism,
                        query_count=sum(item.query_count or 1 for item in metrics_list),
                        parser_threads_per_query=int(arrow_threads or 4),
                        drain_seconds=sum(item.drain_seconds for item in metrics_list),
                        sql_lock_wait_seconds=sum(item.sql_lock_wait_seconds for item in metrics_list),
                        trading_window_wait_seconds=sum(item.trading_window_wait_seconds for item in metrics_list),
                        sql_first_byte_seconds=sum(item.sql_first_byte_seconds for item in metrics_list),
                        transfer_after_first_byte_seconds=sum(item.transfer_after_first_byte_seconds for item in metrics_list),
                        sql_timing_boundary="client submission to first returned chunk; remaining transfer may overlap Doris execution",
                        parse_seconds=sum(item.parse_seconds for item in metrics_list),
                        grouping_seconds=sum(item.grouping_seconds for item in metrics_list),
                        max_completed_query_rows=max(item.max_completed_query_rows for item in metrics_list),
                        max_completed_query_bytes=max(item.max_completed_query_bytes for item in metrics_list),
                        initial_page_widths=tuple(initial_widths),
                        density_seed_date=seed_date,
                    )
                )
    finally:
        stop.set()
        worker.join()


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
                parser_threads_per_query=int(arrow_threads or 1),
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
