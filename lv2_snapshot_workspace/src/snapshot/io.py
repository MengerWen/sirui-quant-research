"""The repository's only production gateway for raw Apache Doris rows.

Callers provide a structured :class:`DorisQuerySpec`; arbitrary SQL text is
never accepted. The mysql subprocess is drained at full speed, rows are split
at ``code`` boundaries, and this module exposes no disk writer.

Doris is shared with the company's live strategies, which use it between
08:50 and 09:35 Beijing time; every query waits until that window has passed.
Code-range specs page through one contiguous slice of the stock universe
without IN lists or server-side sorting; stock filtering and grouping happen
locally.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date as date_type, datetime, time as clock_time, timedelta, timezone
import hashlib
import io
import json
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterator, Literal, Sequence

import numpy as np
import pandas as pd

from .paths import DB_LOGIN_PATH, DB_NAME
from sirui_trading_window import BEIJING, QUIET_WINDOW as DORIS_QUIET_WINDOW, seconds_until_allowed


TableName = Literal["order", "trade", "cancel"]
ParserBackend = Literal["pyarrow", "pandas"]

TABLE_COLUMNS: dict[TableName, tuple[str, ...]] = {
    "order": (
        "seq",
        "channel_no",
        "code",
        "qty",
        "price",
        "data_time",
        "received_time",
        "side",
        "order_id",
        "ord_type",
    ),
    "trade": (
        "seq",
        "channel_no",
        "code",
        "qty",
        "price",
        "data_time",
        "received_time",
        "side",
        "bid_id",
        "ask_id",
    ),
    "cancel": (
        "seq",
        "channel_no",
        "code",
        "qty",
        "data_time",
        "received_time",
        "side",
        "order_id",
    ),
}

_SAFE_OPTION_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_CODE_RE = re.compile(r"^[0-9]{6}$")
_EXACT_DATE_RE = re.compile(r"\bdate\s*=\s*'(\d{4}-\d{2}-\d{2})'", re.IGNORECASE)
_FORBIDDEN_DATE_RE = re.compile(
    r"\bdate\s*(?:<|>|BETWEEN\b|IN\s*\()", re.IGNORECASE
)
_FORBIDDEN_SQL_RE = re.compile(r"\b(?:JOIN|UNION)\b|--|/\*", re.IGNORECASE)
_STRING_COLUMNS = {"code", "side", "ord_type"}
_TIMESTAMP_COLUMNS = {"data_time", "received_time"}
_STDERR_LIMIT = 64 * 1024


PopenFactory = Callable[..., Any]
PeakRssReader = Callable[[], int]


class DorisQueryError(RuntimeError):
    """Raised when the MySQL-protocol client cannot complete a Doris query."""


def _beijing_now() -> datetime:
    return datetime.now(BEIJING)


def seconds_until_doris_allowed(now: datetime | None = None) -> float:
    """Return how long a new query must wait for the 08:50-09:35 window to end."""

    return seconds_until_allowed(now or _beijing_now())


def wait_for_doris_window(
    *,
    sleep: Callable[[float], None] | None = None,
) -> float:
    """Block until queries are allowed; return the seconds spent waiting."""

    sleep = sleep or time.sleep
    waited = 0.0
    announced = False
    while (remaining := seconds_until_doris_allowed()) > 0:
        if not announced:
            print(
                "Doris queries paused until 09:35 Beijing time "
                f"({remaining:.0f}s)",
                file=sys.stderr,
                flush=True,
            )
            announced = True
        step = min(remaining, 60.0)
        sleep(step)
        waited += step
    return waited


@dataclass
class StreamMetrics:
    rows: int = 0
    read_rows: int = 0
    retained_rows: int = 0
    discarded_rows: int = 0
    bytes_read: int = 0
    first_row_seconds: float = 0.0
    elapsed_seconds: float = 0.0
    peak_rss_bytes: int = 0
    query_count: int = 0
    drain_seconds: float = 0.0
    sql_lock_wait_seconds: float = 0.0
    trading_window_wait_seconds: float = 0.0
    sql_first_byte_seconds: float = 0.0
    transfer_after_first_byte_seconds: float = 0.0
    parse_seconds: float = 0.0
    grouping_seconds: float = 0.0
    max_completed_query_rows: int = 0
    max_completed_query_bytes: int = 0


def validate_date(value: str) -> str:
    text = str(value)
    if len(text) != 10:
        raise ValueError(f"date must be YYYY-MM-DD, got {value!r}")
    try:
        parsed = date_type.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"date must be a real YYYY-MM-DD date, got {value!r}") from exc
    if parsed.isoformat() != text:
        raise ValueError(f"date must be canonical YYYY-MM-DD, got {value!r}")
    return text


def validate_data_time_upper_bound(date: str, value: str | None) -> str | None:
    """Validate an optional same-day, second-resolution exclusive bound."""

    day = validate_date(date)
    if value is None:
        return None
    text = str(value)
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError as exc:
        raise ValueError(
            "data_time_upper_bound must be YYYY-MM-DD HH:MM:SS"
        ) from exc
    if parsed.strftime("%Y-%m-%d %H:%M:%S") != text:
        raise ValueError("data_time_upper_bound must be canonical to seconds")
    if parsed.date().isoformat() != day:
        raise ValueError("data_time_upper_bound must fall on the query date")
    return text


@dataclass(frozen=True, order=True)
class DataTimeInterval:
    """One allow-listed, second-resolution half-open Doris time interval."""

    start_inclusive: str | None
    end_exclusive: str


def validate_data_time_intervals(
    date: str,
    values: Sequence[DataTimeInterval],
) -> tuple[DataTimeInterval, ...]:
    """Validate sorted, non-overlapping, same-day structured intervals."""

    day = validate_date(date)
    if isinstance(values, (str, bytes)):
        raise TypeError("data_time_intervals must contain DataTimeInterval values")
    intervals = tuple(values)
    previous_end: str | None = None
    for index, interval in enumerate(intervals):
        if not isinstance(interval, DataTimeInterval):
            raise TypeError(
                "data_time_intervals must contain DataTimeInterval values"
            )
        start = (
            None
            if interval.start_inclusive is None
            else validate_data_time_upper_bound(day, interval.start_inclusive)
        )
        end = validate_data_time_upper_bound(day, interval.end_exclusive)
        assert end is not None
        if start is not None and start >= end:
            raise ValueError(
                "data_time interval start_inclusive must precede end_exclusive"
            )
        if start is None and index != 0:
            raise ValueError(
                "only the first data_time interval may have an open start"
            )
        if previous_end is not None and (
            start is None or start < previous_end
        ):
            raise ValueError(
                "data_time intervals must be sorted and non-overlapping"
            )
        previous_end = end
    return intervals


def data_time_intervals_fingerprint(
    intervals: Sequence[DataTimeInterval],
) -> str:
    normalized = [
        {
            "start_inclusive": interval.start_inclusive,
            "end_exclusive": interval.end_exclusive,
        }
        for interval in intervals
    ]
    return hashlib.sha256(
        json.dumps(
            normalized,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def validate_code(value: str) -> str:
    text = str(value)
    if not _CODE_RE.fullmatch(text):
        raise ValueError(f"code must contain exactly six digits, got {value!r}")
    return text


def validate_codes(values: Sequence[str]) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise TypeError("codes must be a sequence of six-digit strings")
    codes = tuple(dict.fromkeys(validate_code(value) for value in values))
    if not codes:
        raise ValueError("explicit universe must contain at least one stock code")
    return codes


def validate_table(value: str) -> TableName:
    if value not in TABLE_COLUMNS:
        raise ValueError(f"table must be one of {sorted(TABLE_COLUMNS)}, got {value!r}")
    return value  # type: ignore[return-value]


def validate_columns(table: TableName, values: Sequence[str]) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise TypeError("columns must be a sequence of allow-listed names")
    columns = tuple(str(value) for value in values)
    if not columns:
        raise ValueError("at least one explicit column is required")
    if len(set(columns)) != len(columns):
        raise ValueError("columns must not contain duplicates")
    invalid = [column for column in columns if column not in TABLE_COLUMNS[table]]
    if invalid:
        raise ValueError(f"columns outside the {table} allow-list: {invalid}")
    return columns


@dataclass(frozen=True)
class DorisQuerySpec:
    """One table and exactly one day; ``codes=None`` means the full market.

    With ``code_range=(first, last)`` the SQL selects that inclusive code range
    without sorting, and ``codes`` lists the stocks kept locally.
    """

    date: str
    table: TableName
    codes: tuple[str, ...] | None
    columns: tuple[str, ...]
    priority_codes: tuple[str, ...] = ()
    data_time_upper_bound: str | None = None
    data_time_intervals: tuple[DataTimeInterval, ...] = ()
    order_by_code_only: bool = False
    code_range: tuple[str, str] | None = None

    def __post_init__(self) -> None:
        table = validate_table(self.table)
        object.__setattr__(self, "date", validate_date(self.date))
        object.__setattr__(self, "table", table)
        if self.codes is not None:
            object.__setattr__(self, "codes", validate_codes(self.codes))
        object.__setattr__(self, "columns", validate_columns(table, self.columns))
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
        upper_bound = validate_data_time_upper_bound(
            self.date, self.data_time_upper_bound
        )
        if upper_bound is not None and self.data_time_intervals:
            raise ValueError(
                "pass data_time_upper_bound or data_time_intervals, not both"
            )
        intervals = (
            (DataTimeInterval(None, upper_bound),)
            if upper_bound is not None
            else validate_data_time_intervals(
                self.date, self.data_time_intervals
            )
        )
        object.__setattr__(self, "data_time_upper_bound", upper_bound)
        object.__setattr__(self, "data_time_intervals", intervals)
        if not isinstance(self.order_by_code_only, bool):
            raise TypeError("order_by_code_only must be a boolean")
        if self.code_range is not None:
            if isinstance(self.code_range, (str, bytes)) or len(self.code_range) != 2:
                raise TypeError("code_range must be a (first, last) pair")
            first, last = (validate_code(value) for value in self.code_range)
            if first > last:
                raise ValueError("code_range must be ascending")
            if self.codes is None:
                raise ValueError("code_range requires the explicit stocks kept locally")
            if priority_codes:
                raise ValueError("code_range queries do not support priority_codes")
            outside = [code for code in self.codes if not first <= code <= last]
            if outside:
                raise ValueError(f"codes outside code_range: {outside[:5]}")
            object.__setattr__(self, "code_range", (first, last))


def make_query_spec(
    date: str,
    table: TableName,
    codes: Sequence[str] | None,
    *,
    columns: Sequence[str] | None = None,
    priority_codes: Sequence[str] = (),
    data_time_upper_bound: str | None = None,
    data_time_intervals: Sequence[DataTimeInterval] = (),
    order_by_code_only: bool = False,
    code_range: tuple[str, str] | None = None,
) -> DorisQuerySpec:
    table_name = validate_table(table)
    return DorisQuerySpec(
        date=date,
        table=table_name,
        codes=None if codes is None else tuple(codes),
        columns=tuple(TABLE_COLUMNS[table_name] if columns is None else columns),
        priority_codes=tuple(priority_codes),
        data_time_upper_bound=data_time_upper_bound,
        data_time_intervals=tuple(data_time_intervals),
        order_by_code_only=order_by_code_only,
        code_range=None if code_range is None else tuple(code_range),
    )


def build_select_sql(spec: DorisQuerySpec) -> str:
    """Build the only supported raw-row query shape."""

    if not isinstance(spec, DorisQuerySpec):
        raise TypeError("build_select_sql requires a DorisQuerySpec")
    from .native_query_sql import query_library, render
    library = query_library()
    if library is not None:
        return render(library, spec)
    return _reference_select_sql(spec)


def _reference_select_sql(spec: DorisQuerySpec) -> str:
    table_sql = "`order`" if spec.table == "order" else spec.table
    clauses = [f"date = '{spec.date}'"]
    if spec.data_time_intervals:
        clauses.append(_data_time_predicate(spec.data_time_intervals))
    if spec.code_range is not None:
        first, last = spec.code_range
        clauses.append(f"code >= '{first}' AND code <= '{last}'")
        sql = (
            f"SELECT {', '.join(spec.columns)}\n"
            f"FROM {table_sql}\n"
            f"WHERE {' AND '.join(clauses)};"
        )
        _validate_generated_select(spec, sql)
        return sql
    if spec.codes is not None:
        if len(spec.codes) == 1:
            clauses.append(f"code = '{spec.codes[0]}'")
        else:
            quoted = ", ".join(f"'{code}'" for code in spec.codes)
            clauses.append(f"code IN ({quoted})")
    order_by = (
        "code" if spec.order_by_code_only else "code, channel_no, seq"
    )
    if spec.priority_codes:
        quoted_priority = ", ".join(
            f"'{code}'" for code in spec.priority_codes
        )
        order_by = (
            f"CASE WHEN code IN ({quoted_priority}) THEN 0 ELSE 1 END, "
            "code, channel_no, seq"
        )
    sql = (
        f"SELECT {', '.join(spec.columns)}\n"
        f"FROM {table_sql}\n"
        f"WHERE {' AND '.join(clauses)}\n"
        f"ORDER BY {order_by};"
    )
    _validate_generated_select(spec, sql)
    return sql


def _validate_generated_select(spec: DorisQuerySpec, sql: str) -> None:
    statement = sql.strip()
    if not statement.startswith("SELECT ") or statement.count(";") != 1:
        raise ValueError("Doris gateway must generate exactly one SELECT statement")
    if "SELECT *" in statement.upper() or _FORBIDDEN_SQL_RE.search(statement):
        raise ValueError("Doris gateway generated a forbidden SQL construct")
    dates = _EXACT_DATE_RE.findall(statement)
    if dates != [spec.date] or _FORBIDDEN_DATE_RE.search(statement):
        raise ValueError("Doris gateway requires exactly one exact date predicate")
    expected_predicate = (
        _data_time_predicate(spec.data_time_intervals)
        if spec.data_time_intervals
        else ""
    )
    where_clause = statement.split("\nWHERE ", 1)[1].split(
        "\nORDER BY ", 1
    )[0]
    if bool(expected_predicate) != ("data_time" in where_clause):
        raise ValueError("Doris gateway generated an unexpected data_time predicate")
    if expected_predicate and where_clause.count(expected_predicate) != 1:
        raise ValueError("Doris gateway generated an unexpected data_time predicate")
    if spec.table == "order" and "FROM `order`" not in statement:
        raise ValueError("the reserved order table must be backticked")
    if spec.codes is None and re.search(r"\bcode\s*(?:=|IN\s*\()", statement, re.IGNORECASE):
        raise ValueError("full-market queries must not invent a code predicate")
    if spec.code_range is not None and re.search(
        r"\bIN\s*\(|\bORDER\s+BY\b", statement, re.IGNORECASE
    ):
        raise ValueError("code-range queries must not use IN lists or server-side sorting")


def _data_time_predicate(
    intervals: Sequence[DataTimeInterval],
) -> str:
    clauses = []
    for interval in intervals:
        if interval.start_inclusive is None:
            clauses.append(f"data_time < '{interval.end_exclusive}'")
        else:
            clauses.append(
                "("
                f"data_time >= '{interval.start_inclusive}' AND "
                f"data_time < '{interval.end_exclusive}'"
                ")"
            )
    return "(" + " OR ".join(clauses) + ")"


def _validate_client_option(name: str, value: str) -> str:
    text = str(value)
    if not _SAFE_OPTION_RE.fullmatch(text):
        raise ValueError(f"{name} contains unsupported characters")
    return text


def _mysql_command(*, login_path: str, database: str) -> list[str]:
    profile = _validate_client_option("login path", login_path)
    schema = _validate_client_option("database", database)
    # --raw is safe only because TABLE_COLUMNS contains numbers, timestamps,
    # six-digit codes, and enum-like side/type fields. If a free-text column is
    # ever allow-listed, remove --raw and implement MySQL escape decoding first.
    return [
        "mysql",
        f"--login-path={profile}",
        f"--database={schema}",
        "--batch",
        "--raw",
        "--quick",
        "--skip-column-names",
        "--default-character-set=utf8mb4",
    ]


def _safe_diagnostic(stderr: str | None) -> str:
    text = (stderr or "Doris query failed").strip()
    text = re.sub(r"--(?:login-path|database)=\S+", "[redacted option]", text)
    return text[:1000]


class _CountingRaw(io.RawIOBase):
    def __init__(self, raw: Any, *, started: float) -> None:
        self.raw = raw
        self.started = started
        self.bytes_read = 0
        self.first_byte_seconds = 0.0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: bytearray) -> int:
        if hasattr(self.raw, "readinto"):
            read = (self.raw.readinto1 if not self.bytes_read and hasattr(self.raw, 'readinto1')
                    else self.raw.readinto)
            count = read(buffer)
        else:
            chunk = self.raw.read(len(buffer))
            count = len(chunk)
            buffer[:count] = chunk
        count = int(count or 0)
        if count:
            if self.bytes_read == 0:
                self.first_byte_seconds = time.perf_counter() - self.started
            self.bytes_read += count
        return count


class _StderrDrain:
    def __init__(self, stream: Any) -> None:
        self.stream = stream
        self.chunks: list[bytes] = []
        self.kept = 0
        self.thread = threading.Thread(target=self._run, name="doris-stderr-drain", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def join(self) -> None:
        self.thread.join(timeout=5.0)

    def text(self) -> str:
        return b"".join(self.chunks).decode("utf-8", errors="replace")

    def _run(self) -> None:
        while True:
            chunk = self.stream.read(64 * 1024)
            if not chunk:
                return
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8", errors="replace")
            remaining = _STDERR_LIMIT - self.kept
            if remaining > 0:
                kept = bytes(chunk[:remaining])
                self.chunks.append(kept)
                self.kept += len(kept)


def iter_table_by_code(
    spec: DorisQuerySpec,
    *,
    backend: ParserBackend = "pyarrow",
    login_path: str = DB_LOGIN_PATH,
    database: str = DB_NAME,
    popen_factory: PopenFactory = subprocess.Popen,
    arrow_threads: int | None = None,
    parser_block_size: int = 32 << 20,
    metrics: StreamMetrics | None = None,
    peak_rss_reader: PeakRssReader | None = None,
) -> Iterator[tuple[str, pd.DataFrame]]:
    """Drain one table/day query and yield contiguous per-code frames."""

    if "code" not in spec.columns:
        raise ValueError("iter_table_by_code requires the code column")
    if spec.code_range is not None:
        raise ValueError("code-range specs are unordered; use load_table_code_range")
    if backend not in {"pyarrow", "pandas"}:
        raise ValueError("backend must be 'pyarrow' or 'pandas'")
    if arrow_threads is not None and int(arrow_threads) <= 0:
        raise ValueError("arrow_threads must be positive")
    if int(parser_block_size) <= 0:
        raise ValueError("parser_block_size must be positive")

    wait_for_doris_window()
    current_metrics = metrics if metrics is not None else StreamMetrics()
    current_metrics.rows = 0
    current_metrics.read_rows = 0
    current_metrics.retained_rows = 0
    current_metrics.discarded_rows = 0
    current_metrics.bytes_read = 0
    current_metrics.first_row_seconds = 0.0
    current_metrics.elapsed_seconds = 0.0
    started = time.perf_counter()
    sql = build_select_sql(spec)
    process = popen_factory(
        _mysql_command(login_path=login_path, database=database),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    if process.stdin is None or process.stdout is None or process.stderr is None:
        _terminate_process(process)
        raise DorisQueryError("mysql subprocess did not expose all required pipes")

    stderr_drain = _StderrDrain(process.stderr)
    stderr_drain.start()
    # Fill parser requests in the native buffer; pipe short reads otherwise
    # re-enter Python for every small OS chunk across concurrent query streams.
    counting = _CountingRaw(io.BufferedReader(process.stdout, buffer_size=1 << 20), started=started)
    completed = False
    try:
        process.stdin.write((sql + "\n").encode("utf-8"))
        process.stdin.close()
        frames = (
            _iter_pyarrow_frames(
                counting,
                spec.columns,
                arrow_threads=arrow_threads,
                block_size=int(parser_block_size),
            )
            if backend == "pyarrow"
            else _iter_pandas_frames(counting, spec.columns)
        )
        priority_set = set(spec.priority_codes)
        expected_code_order = (
            spec.priority_codes
            + tuple(
                sorted(
                    code
                    for code in (spec.codes or ())
                    if code not in priority_set
                )
            )
            if spec.codes is not None
            else None
        )
        for code, frame in _split_frames_by_code(
            frames,
            expected_code_order=expected_code_order,
        ):
            current_metrics.rows += len(frame)
            current_metrics.read_rows += len(frame)
            current_metrics.retained_rows += len(frame)
            yield code, frame
        completed = True
    finally:
        if not completed and _process_running(process):
            _terminate_process(process)
        try:
            process.stdout.close()
        except Exception:  # noqa: BLE001 - cleanup must not mask the query result.
            pass
        returncode = _wait_process(process)
        stderr_drain.join()
        current_metrics.bytes_read = counting.bytes_read
        current_metrics.first_row_seconds = counting.first_byte_seconds
        current_metrics.elapsed_seconds = time.perf_counter() - started
        current_metrics.peak_rss_bytes = int((peak_rss_reader or process_peak_rss_bytes)())
        if completed and returncode != 0:
            raise DorisQueryError(_safe_diagnostic(stderr_drain.text()))


def _load_table_code_range_sorted(
    spec: DorisQuerySpec,
    *,
    backend: ParserBackend = "pyarrow",
    login_path: str = DB_LOGIN_PATH,
    database: str = DB_NAME,
    popen_factory: PopenFactory = subprocess.Popen,
    arrow_threads: int | None = None,
    parser_block_size: int = 32 << 20,
    metrics: StreamMetrics | None = None,
    peak_rss_reader: PeakRssReader | None = None,
) -> dict[str, pd.DataFrame]:
    """Drain one code-range page and return its stocks' frames in code order.

    A page is bounded by ``spec.codes``, so it is parsed whole, filtered to
    those stocks and stably grouped by code here instead of in Doris.
    """

    if spec.code_range is None or spec.codes is None:
        raise ValueError("load_table_code_range requires a code-range spec")
    if "code" not in spec.columns:
        raise ValueError("load_table_code_range requires the code column")
    if backend not in {"pyarrow", "pandas"}:
        raise ValueError("backend must be 'pyarrow' or 'pandas'")
    if arrow_threads is not None and int(arrow_threads) <= 0:
        raise ValueError("arrow_threads must be positive")
    if int(parser_block_size) <= 0:
        raise ValueError("parser_block_size must be positive")

    wait_for_doris_window()
    current_metrics = metrics if metrics is not None else StreamMetrics()
    current_metrics.rows = 0
    current_metrics.read_rows = 0
    current_metrics.retained_rows = 0
    current_metrics.discarded_rows = 0
    current_metrics.bytes_read = 0
    current_metrics.first_row_seconds = 0.0
    current_metrics.elapsed_seconds = 0.0
    started = time.perf_counter()
    sql = build_select_sql(spec)
    process = popen_factory(
        _mysql_command(login_path=login_path, database=database),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    if process.stdin is None or process.stdout is None or process.stderr is None:
        _terminate_process(process)
        raise DorisQueryError("mysql subprocess did not expose all required pipes")

    stderr_drain = _StderrDrain(process.stderr)
    stderr_drain.start()
    counting = _CountingRaw(io.BufferedReader(process.stdout, buffer_size=1 << 20), started=started)
    completed = False
    parts: list[pd.DataFrame] = []
    try:
        process.stdin.write((sql + "\n").encode("utf-8"))
        process.stdin.close()
        frames = (
            _iter_pyarrow_frames(
                counting,
                spec.columns,
                arrow_threads=arrow_threads,
                block_size=int(parser_block_size),
            )
            if backend == "pyarrow"
            else _iter_pandas_frames(counting, spec.columns)
        )
        parts = [frame for frame in frames if not frame.empty]
        completed = True
    finally:
        if not completed and _process_running(process):
            _terminate_process(process)
        try:
            process.stdout.close()
        except Exception:  # noqa: BLE001 - cleanup must not mask the query result.
            pass
        returncode = _wait_process(process)
        stderr_drain.join()
        current_metrics.bytes_read = counting.bytes_read
        current_metrics.first_row_seconds = counting.first_byte_seconds
        current_metrics.elapsed_seconds = time.perf_counter() - started
        current_metrics.peak_rss_bytes = int((peak_rss_reader or process_peak_rss_bytes)())
        if completed and returncode != 0:
            raise DorisQueryError(_safe_diagnostic(stderr_drain.text()))
    if not parts:
        return {}
    # Bounded by the page's stock list, never by the whole day.
    page = parts[0] if len(parts) == 1 else pd.concat(parts, ignore_index=True)
    codes = page["code"].astype("string")
    if codes.isna().any():
        raise DorisQueryError("Doris returned NULL in the code column")
    codes = codes.str.zfill(6)
    keep = codes.isin(spec.codes).to_numpy(dtype=bool)
    retained = int(keep.sum())
    current_metrics.read_rows = len(page)
    current_metrics.retained_rows = retained
    current_metrics.discarded_rows = len(page) - retained
    current_metrics.rows = retained
    if not retained:
        return {}
    page = page.loc[keep].reset_index(drop=True)
    order = np.argsort(codes[keep].to_numpy(dtype=object), kind="stable")
    page = page.take(order)
    return dict(
        _split_frames_by_code(
            iter((page,)),
            expected_code_order=tuple(sorted(spec.codes)),
        )
    )


def load_table_code_range(spec: DorisQuerySpec, **kwargs: Any) -> dict[str, pd.DataFrame]:
    """读取有界页，4 线程 Arrow 整页解析，保留逐股输入行序。"""
    from .bounded_page_io import load_bounded_code_range

    return load_bounded_code_range(spec, **kwargs)


def _iter_pyarrow_frames(
    raw: _CountingRaw,
    columns: Sequence[str],
    *,
    arrow_threads: int | None,
    block_size: int,
) -> Iterator[pd.DataFrame]:
    import pyarrow as pa
    import pyarrow.csv as pacsv

    if arrow_threads is not None:
        pa.set_cpu_count(int(arrow_threads))
    column_types: dict[str, Any] = {}
    for column in columns:
        if column in _STRING_COLUMNS:
            column_types[column] = pa.string()
        elif column in _TIMESTAMP_COLUMNS:
            column_types[column] = pa.timestamp("ns")
        elif column == "price":
            column_types[column] = pa.float64()
        elif column == "channel_no":
            column_types[column] = pa.int32()
        else:
            column_types[column] = pa.int64()
    source = pa.PythonFile(raw, mode="r")
    try:
        reader = pacsv.open_csv(
            source,
            read_options=pacsv.ReadOptions(
                column_names=list(columns),
                block_size=block_size,
                use_threads=True,
            ),
            parse_options=pacsv.ParseOptions(delimiter="\t"),
            convert_options=pacsv.ConvertOptions(
                column_types=column_types,
                null_values=[r"\N"],
                strings_can_be_null=True,
            ),
        )
    except pa.ArrowInvalid:
        if raw.bytes_read == 0:
            return
        raise
    for batch in reader:
        if batch.num_rows:
            yield batch.to_pandas(split_blocks=True)


def _iter_pandas_frames(raw: _CountingRaw, columns: Sequence[str]) -> Iterator[pd.DataFrame]:
    buffered = io.BufferedReader(raw, buffer_size=8 << 20)
    dtype = {column: "string" for column in columns if column in _STRING_COLUMNS}
    parse_dates = [column for column in columns if column in _TIMESTAMP_COLUMNS]
    try:
        chunks = pd.read_csv(
            buffered,
            sep="\t",
            names=list(columns),
            header=None,
            chunksize=1_000_000,
            dtype=dtype,
            parse_dates=parse_dates,
            na_values=[r"\N"],
            keep_default_na=True,
            low_memory=False,
        )
        yield from chunks
    except pd.errors.EmptyDataError:
        return


def _split_frames_by_code(
    frames: Iterator[pd.DataFrame],
    *,
    expected_code_order: Sequence[str] | None = None,
) -> Iterator[tuple[str, pd.DataFrame]]:
    current_code: str | None = None
    current_parts: list[pd.DataFrame] = []
    last_code: str | None = None
    expected_rank = (
        {
            code: rank
            for rank, code in enumerate(expected_code_order)
        }
        if expected_code_order is not None
        else None
    )
    for frame in frames:
        if frame.empty:
            continue
        normalised_codes = frame["code"].astype("string")
        if normalised_codes.isna().any():
            raise DorisQueryError("Doris returned NULL in the code column")
        frame["code"] = normalised_codes
        code_values = normalised_codes.to_numpy(copy=False)
        boundaries = np.flatnonzero(code_values[1:] != code_values[:-1]) + 1
        starts = np.concatenate(([0], boundaries))
        ends = np.concatenate((boundaries, [len(frame)]))
        for start, end in zip(starts, ends, strict=True):
            raw_code = str(code_values[int(start)])
            code_text = validate_code(raw_code.zfill(6))
            if expected_rank is not None and code_text not in expected_rank:
                raise DorisQueryError(
                    f"Doris returned code outside the query spec: {code_text}"
                )
            regressed = last_code is not None and (
                code_text < last_code
                if expected_rank is None
                else expected_rank[code_text] < expected_rank[last_code]
            )
            if regressed:
                raise DorisQueryError("Doris rows are not ordered by code")
            last_code = code_text
            group = frame.iloc[int(start):int(end)].reset_index(drop=True)
            if raw_code != code_text:
                group = group.copy()
                group["code"] = code_text
            if current_code is None:
                current_code = code_text
            if code_text != current_code:
                yield current_code, _combine_code_parts(current_parts)
                current_code = code_text
                current_parts = []
            current_parts.append(group)
    if current_code is not None:
        yield current_code, _combine_code_parts(current_parts)


def _combine_code_parts(parts: list[pd.DataFrame]) -> pd.DataFrame:
    if len(parts) == 1:
        return parts[0]
    # This concat is bounded to one stock crossing parser blocks; an all-day
    # concat is deliberately impossible in this module.
    return pd.concat(parts, ignore_index=True)


def read_table_for_code(
    date: str,
    table: TableName,
    code: str,
    **kwargs: Any,
) -> pd.DataFrame:
    """Compatibility/debug API that materialises only one stock."""

    spec = make_query_spec(date, table, (code,))
    frames = [frame for _, frame in iter_table_by_code(spec, **kwargs)]
    if not frames:
        return pd.DataFrame(columns=spec.columns)
    if len(frames) != 1:
        raise DorisQueryError("single-stock query returned more than one code")
    return frames[0]


def read_day_code(
    date: str,
    code: str,
    **kwargs: Any,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Single-stock debug API; batch paths must use a date-level QueryPlan."""

    return tuple(
        read_table_for_code(date, table, code, **kwargs) for table in TABLE_COLUMNS
    )  # type: ignore[return-value]


def _process_running(process: Any) -> bool:
    poll = getattr(process, "poll", None)
    return bool(callable(poll) and poll() is None)


def _terminate_process(process: Any) -> None:
    try:
        process.terminate()
    except Exception:  # noqa: BLE001
        return
    try:
        process.wait(timeout=5)
    except Exception:  # noqa: BLE001
        try:
            process.kill()
        except Exception:  # noqa: BLE001
            pass


def _wait_process(process: Any) -> int:
    try:
        return int(process.wait())
    except Exception as exc:  # noqa: BLE001
        raise DorisQueryError("failed to reap mysql subprocess") from exc


def process_peak_rss_bytes() -> int:
    """Read this process' peak RSS; never inspect whole-machine resources."""

    try:
        import resource
        value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except (ImportError, AttributeError):
        return 0
    return value if sys.platform == "darwin" else value * 1024


def validate_explicit_dates(values: Sequence[str]) -> list[str]:
    """Validate caller-supplied dates without discovering dates from Doris."""

    return list(dict.fromkeys(validate_date(value) for value in values))
