"""One-day logical plans, in-memory raw slices, and non-raw telemetry."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import threading
from typing import Callable, Iterator, Mapping, Sequence

import pandas as pd

from .io import (
    DorisQuerySpec,
    ParserBackend,
    PopenFactory,
    StreamMetrics,
    TABLE_COLUMNS,
    TableName,
    iter_table_by_code,
    make_query_spec,
    process_peak_rss_bytes,
    validate_codes,
    validate_date,
)
from .paths import DEFAULT_OUTPUT_ROOT
from .storage_policy import assert_allowed_derived_artifact


@dataclass(frozen=True)
class QueryPlan:
    date: str
    codes: tuple[str, ...] | None
    tables: tuple[TableName, ...] = tuple(TABLE_COLUMNS)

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

    @classmethod
    def create(
        cls,
        date: str,
        codes: Sequence[str] | None,
        *,
        tables: Sequence[TableName] | None = None,
    ) -> "QueryPlan":
        return cls(
            date=date,
            codes=None if codes is None else tuple(codes),
            tables=tuple(TABLE_COLUMNS) if tables is None else tuple(tables),
        )

    def specs(self) -> tuple[DorisQuerySpec, ...]:
        return tuple(
            make_query_spec(self.date, table, self.codes) for table in self.tables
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


@dataclass
class RawDaySlice:
    """Raw rows for one day, resident only in memory and partitioned by code."""

    plan: QueryPlan
    table_frames: dict[TableName, dict[str, pd.DataFrame]]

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
        return sum(len(frame) for frame in self.for_code(code))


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
    for spec in plan.specs():
        table_frames, telemetry = _load_table(
            spec,
            backend=backend,
            popen_factory=popen_factory,
            arrow_threads=arrow_threads,
            retries=retries,
            peak_rss_reader=peak_rss_reader,
            planned_tables=plan.tables,
        )
        tables[spec.table] = table_frames
        if telemetry_sink is not None:
            telemetry_sink(telemetry)
    return RawDaySlice(plan=plan, table_frames=tables)


def _load_table(
    spec: DorisQuerySpec,
    *,
    backend: ParserBackend,
    popen_factory: PopenFactory | None,
    arrow_threads: int | None,
    retries: int,
    peak_rss_reader: Callable[[], int],
    planned_tables: tuple[TableName, ...],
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
