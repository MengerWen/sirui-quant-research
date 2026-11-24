"""账户限流的有界页读取；原始行只在公司服务器内存中处理。"""
from __future__ import annotations

from dataclasses import replace
import io
import math
import subprocess
import threading
import time

import pandas as pd

from . import io as gateway
from .account_sql import query_slot
from .page_processing import (_group_arrow_page, arrow_column_types, group_code_page,
                              process_code_range_payload, stock_page_to_pandas)
from sirui_trading_window import ActiveTimer, seconds_until_allowed

MAX_PAGE_BYTES = 64 << 20
MAX_PAGE_ROWS = 1_000_000
QUERY_TIMEOUT_SECONDS = 120.0


def seconds_until_page_allowed(query_timeout_seconds, now=None):
    return seconds_until_allowed(now or gateway._beijing_now(), query_budget_seconds=query_timeout_seconds)


class PageBudgetExceeded(gateway.DorisQueryError):
    """当前SQL页需拆成互不重叠的股票范围或时间区间。"""


class _BudgetRaw(gateway._CountingRaw):
    def __init__(self, raw, *, started, max_bytes, max_rows, count_lines=True):
        super().__init__(raw, started=started)
        self.max_bytes, self.max_rows = max_bytes, max_rows
        self.lines = 0
        self.last_byte = b""
        self.started = started
        self.last_byte_seconds = 0.
        self.count_lines = count_lines

    @property
    def rows(self):
        return self.lines + int(bool(self.bytes_read) and self.last_byte != b"\n") if self.count_lines else 0

    def readinto(self, buffer):
        # Limit over-read when the Arrow reader requests an entire parser block.
        view = memoryview(buffer)[:min(len(buffer), 1 << 20, self.max_bytes - self.bytes_read + 1)]
        count = super().readinto(view)
        if count:
            self.last_byte_seconds = time.perf_counter()-self.started
            if self.count_lines:
                data = bytes(view[:count])
                self.lines += data.count(b"\n")
                self.last_byte = data[-1:]
        if self.bytes_read > self.max_bytes or self.rows > self.max_rows:
            raise PageBudgetExceeded("Doris page exceeded row or byte budget")
        return count


def _read_one(
    spec, *, backend, login_path, database, popen_factory, arrow_threads,
    parser_block_size, metrics, peak_rss_reader, page_parser, max_bytes, max_rows,
    query_timeout_seconds, arrow_frames=False,
):
    query_started = time.perf_counter()
    parts, data = [], b""
    arrow_ipc = getattr(popen_factory, "arrow_ipc", False) is True
    if arrow_ipc and (backend != "pyarrow" or page_parser != "buffered"):
        raise ValueError("prepared Arrow transport requires the buffered Arrow parser")
    slot_started = time.perf_counter()
    with query_slot():
        metrics.sql_lock_wait_seconds += time.perf_counter()-slot_started
        window_started = time.perf_counter()
        while (remaining := seconds_until_page_allowed(query_timeout_seconds)) > 0:
            time.sleep(min(60.0, remaining))
        metrics.trading_window_wait_seconds += time.perf_counter()-window_started
        started = time.perf_counter()
        process = popen_factory(gateway._mysql_command(login_path=login_path, database=database),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
            **({"arrow_max_rows": max_rows} if arrow_ipc else {}))
        if any(pipe is None for pipe in (process.stdin, process.stdout, process.stderr)):
            gateway._terminate_process(process)
            raise gateway.DorisQueryError("mysql subprocess did not expose all required pipes")
        stderr = gateway._StderrDrain(process.stderr)
        stderr.start()
        pipe = io.BufferedReader(process.stdout, buffer_size=1 << 20)
        raw = _BudgetRaw(pipe, started=started, max_bytes=max_bytes, max_rows=max_rows, count_lines=not arrow_ipc)
        expired = threading.Event()

        def abort():
            expired.set()
            if gateway._process_running(process):
                process.kill()

        timer = ActiveTimer(query_timeout_seconds, abort)
        timer.daemon = True
        timer.start()
        completed = False
        try:
            process.stdin.write((gateway.build_select_sql(spec) + "\n").encode("utf-8"))
            process.stdin.close()
            submitted_at = time.perf_counter()
            if arrow_ipc:
                data = io.BufferedReader(raw, buffer_size=1 << 20).read(max_bytes + 1)
            elif page_parser == "buffered" and backend == "pyarrow":
                from .native_page_groups import page_group_build, read_pipe_page
                native = page_group_build() if isinstance(process.stdout, io.FileIO) else None
                if native is None:
                    data = io.BufferedReader(raw, buffer_size=1 << 20).read(max_bytes + 1)
                else:
                    data = read_pipe_page(native[0], process.stdout.fileno(), max_bytes, max_rows, raw)
            else:
                frames = (
                    gateway._iter_pyarrow_frames(raw, spec.columns, arrow_threads=arrow_threads,
                                                block_size=parser_block_size)
                    if backend == "pyarrow" else gateway._iter_pandas_frames(raw, spec.columns)
                )
                parts = [frame for frame in frames if not frame.empty]
            completed = True
        finally:
            timer.cancel()
            if not completed and gateway._process_running(process):
                gateway._terminate_process(process)
            pipe.close()
            returncode = gateway._wait_process(process)
            stderr.join()
            metrics.query_count += 1
            metrics.bytes_read += raw.bytes_read
            metrics.read_rows += raw.rows
            if completed and returncode == 0 and not arrow_ipc:
                metrics.max_completed_query_bytes = max(metrics.max_completed_query_bytes, raw.bytes_read)
                metrics.max_completed_query_rows = max(metrics.max_completed_query_rows, raw.rows)
            if metrics.query_count == 1:
                metrics.first_row_seconds = raw.first_byte_seconds
            metrics.drain_seconds += time.perf_counter() - started
            if raw.bytes_read:
                metrics.sql_first_byte_seconds += max(0., raw.first_byte_seconds-(submitted_at-started))
                metrics.transfer_after_first_byte_seconds += max(0., raw.last_byte_seconds-raw.first_byte_seconds)
            if expired.is_set():
                raise gateway.DorisQueryError("Doris page exceeded query time budget")
            if completed and returncode:
                raise gateway.DorisQueryError(gateway._safe_diagnostic(stderr.text()))
    if arrow_ipc:
        import pyarrow as pa

        parse_started = time.perf_counter()
        buffer = pa.BufferReader(data)
        with pa.ipc.open_stream(buffer) as reader:
            if reader.schema != pa.schema(list(arrow_column_types(spec.columns).items())):
                raise gateway.DorisQueryError("prepared Doris Arrow column types differ from the requested projection")
            table = reader.read_all()
        if buffer.tell() != len(data):
            raise gateway.DorisQueryError("prepared Doris Arrow page contains unexpected trailing bytes")
        metrics.read_rows += len(table)
        if len(table) > max_rows:
            raise PageBudgetExceeded("Doris page exceeded row budget")
        metrics.max_completed_query_rows = max(metrics.max_completed_query_rows, len(table))
        metrics.max_completed_query_bytes = max(metrics.max_completed_query_bytes, raw.bytes_read)
        metrics.parse_seconds += time.perf_counter() - parse_started
        grouping_started = time.perf_counter()
        if arrow_frames:
            frames, retained = _group_arrow_page(table, spec.codes)
        else:
            frames, retained = group_code_page(table.to_pandas(split_blocks=True), spec.codes)
        metrics.grouping_seconds += time.perf_counter() - grouping_started
    elif page_parser == "buffered" and backend == "pyarrow":
        result = process_code_range_payload(
            data, spec, parser="buffered", threads=int(arrow_threads or 1),
            max_bytes=max_bytes, max_rows=max_rows, block_size=parser_block_size,
            arrow_frames=arrow_frames,
        )
        metrics.parse_seconds += result.parse_seconds
        metrics.grouping_seconds += result.grouping_seconds
        frames, retained = result.frames, result.retained_rows
    elif parts:
        page = parts[0] if len(parts) == 1 else pd.concat(parts, ignore_index=True)
        grouping_started = time.perf_counter()
        frames, retained = group_code_page(page, spec.codes)
        metrics.grouping_seconds += time.perf_counter() - grouping_started
    else:
        frames, retained = {}, 0
    metrics.retained_rows += retained
    metrics.rows = metrics.retained_rows
    metrics.discarded_rows = metrics.read_rows - metrics.retained_rows
    metrics.elapsed_seconds += time.perf_counter() - query_started
    metrics.peak_rss_bytes = max(metrics.peak_rss_bytes, int(peak_rss_reader()))
    return frames


def load_bounded_code_range(
    spec, *, backend="pyarrow", login_path=gateway.DB_LOGIN_PATH, database=gateway.DB_NAME,
    popen_factory=subprocess.Popen, arrow_threads=None, parser_block_size=4 << 20,
    metrics=None, peak_rss_reader=None, page_parser="buffered",
    max_bytes=MAX_PAGE_BYTES, max_rows=MAX_PAGE_ROWS, query_timeout_seconds=QUERY_TIMEOUT_SECONDS,
    arrow_frames=False,
):
    """超预算页先按股票池二分，单股再按原时间范围分片，完整合并成功页。"""
    if spec.code_range is None or spec.codes is None or "code" not in spec.columns:
        raise ValueError("bounded reader requires a code-range spec with explicit codes")
    if backend not in {"pyarrow", "pandas"} or page_parser not in {"incremental", "buffered"}:
        raise ValueError("unsupported parser backend or page parser")
    if arrow_frames and (backend != "pyarrow" or page_parser != "buffered"):
        raise ValueError("Arrow stock pages require the buffered Arrow parser")
    if arrow_threads is not None and (isinstance(arrow_threads, bool) or not isinstance(arrow_threads, int)
                                     or not 1 <= arrow_threads <= 16):
        raise ValueError("arrow_threads must be an integer within 1..16")
    if min(max_bytes, max_rows, parser_block_size, query_timeout_seconds) <= 0:
        raise ValueError("page budgets must be positive")
    if (not isinstance(max_bytes, int) or not isinstance(max_rows, int)
            or not math.isfinite(query_timeout_seconds) or max_bytes > MAX_PAGE_BYTES
            or max_rows > MAX_PAGE_ROWS or query_timeout_seconds > QUERY_TIMEOUT_SECONDS):
        raise ValueError("budgets cannot exceed shared page policy")
    arrow_threads = 4 if arrow_threads is None else arrow_threads
    current = metrics if metrics is not None else gateway.StreamMetrics()
    for name in vars(gateway.StreamMetrics()):
        setattr(current, name, 0)
    kwargs = dict(backend=backend, login_path=login_path, database=database,
                  popen_factory=popen_factory, arrow_threads=arrow_threads,
                  parser_block_size=parser_block_size, metrics=current,
                  peak_rss_reader=peak_rss_reader or gateway.process_peak_rss_bytes,
                  page_parser=page_parser, max_bytes=max_bytes, max_rows=max_rows,
                  query_timeout_seconds=query_timeout_seconds)
    if arrow_frames:
        kwargs["arrow_frames"] = True
    started = time.perf_counter()

    def load(page):
        try:
            return _read_one(page, **kwargs)
        except PageBudgetExceeded:
            if len(page.codes) == 1:
                intervals=page.data_time_intervals
                if not intervals:
                    raise PageBudgetExceeded(
                        f"single-stock page {page.codes[0]} exceeds budget; use shorter explicit data_time intervals"
                    ) from None
                if len(intervals)>1:
                    middle=len(intervals)//2;parts=(intervals[:middle],intervals[middle:])
                else:
                    interval=intervals[0];end=pd.Timestamp(interval.end_exclusive)
                    if interval.start_inclusive is None:
                        midnight = pd.Timestamp(page.date)
                        auction = midnight + pd.Timedelta(hours=9, minutes=15)
                        # Anchor the estimate to the morning auction for an L2 day.
                        # The left query keeps its unbounded prefix, including early rows.
                        floor = auction if (end - auction).total_seconds() >= 2 else midnight
                        seconds = int((end - floor).total_seconds())
                        if seconds < 2:
                            raise PageBudgetExceeded('unbounded single-stock time prefix exceeds page budget') from None
                        split = floor + pd.Timedelta(seconds=seconds // 2)
                    else:
                        start=pd.Timestamp(interval.start_inclusive);seconds=int((end-start).total_seconds())
                        if seconds<2:
                            raise PageBudgetExceeded('single-stock one-second interval exceeds page budget') from None
                        split=start+pd.Timedelta(seconds=seconds//2)
                    boundary=split.strftime('%Y-%m-%d %H:%M:%S')
                    parts=((gateway.DataTimeInterval(interval.start_inclusive,boundary),),
                           (gateway.DataTimeInterval(boundary,interval.end_exclusive),))
                frames={}
                for intervals in parts:
                    child=replace(page,data_time_upper_bound=None,data_time_intervals=intervals)
                    for code,frame in load(child).items():
                        if code not in frames:
                            frames[code] = frame
                        elif arrow_frames and not isinstance(frames[code], pd.DataFrame) and not isinstance(frame, pd.DataFrame):
                            import pyarrow as pa

                            frames[code] = pa.concat_tables([frames[code], frame])
                        else:
                            parts_to_merge = [frames[code], frame]
                            frames[code] = pd.concat(
                                [part if isinstance(part, pd.DataFrame) else stock_page_to_pandas(part)
                                 for part in parts_to_merge], ignore_index=True)
                return frames
            codes = tuple(sorted(page.codes))
            midpoint = len(codes) // 2
            frames = {}
            for subset in (codes[:midpoint], codes[midpoint:]):
                child = replace(page, codes=subset, code_range=(subset[0], subset[-1]),
                                data_time_intervals=() if page.data_time_upper_bound is not None else page.data_time_intervals)
                frames.update(load(child))
            return frames

    try:
        return load(spec)
    finally:
        current.elapsed_seconds = time.perf_counter() - started
        current.discarded_rows = current.read_rows - current.retained_rows
        current.peak_rss_bytes = max(current.peak_rss_bytes, int(kwargs["peak_rss_reader"]()))
