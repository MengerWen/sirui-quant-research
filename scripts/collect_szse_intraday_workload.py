"""Use the project's shared Doris gateway with the native SZSE workload counter."""
from __future__ import annotations

import argparse
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
import ctypes as c
import hashlib
import json
from pathlib import Path
import subprocess
import time

import _bootstrap
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from snapshot.query_plan import QueryPlan, iter_raw_day_by_code

TABLES = ("order", "trade", "cancel")
IDENTITY = ("code", "data_time", "channel_no", "seq")
FIELDS = dict(order=(*IDENTITY, "order_id", "side"), trade=IDENTITY, cancel=(*IDENTITY, "order_id"))
CUTOFFS = sorted(set(range(570, 601)) | set(range(605, 691, 5)) |
                 set(range(780, 881, 5)) | set(range(882, 898)) | {881, 900})
METRICS = (*TABLES, "cancel_submit_1s")
PHASES = ("before_open", "lunch", "closing")
INITIAL_STOCKS_PER_PAGE = 8
MAX_CODE_GAP = 8


class Columns(c.Structure):
    _fields_ = [("rows", c.c_size_t), ("timestamps", c.c_void_p), ("channels", c.c_void_p),
                ("sequences", c.c_void_p), ("orders", c.c_void_p), ("sides", c.c_void_p)]


def array(column):
    values = column.chunk(0) if column.num_chunks == 1 else column.combine_chunks()
    return values.to_numpy(zero_copy_only=True)


def clock(minute):
    hour, minute = divmod(minute, 60)
    return f"{hour:02}:{minute:02}"


def native_counter(library):
    count = c.CDLL(str(library)).szse_intraday_counts
    count.argtypes = [c.POINTER(Columns), c.c_int64, c.c_void_p, c.c_size_t,
                      c.c_void_p, c.c_void_p, c.c_void_p]
    count.restype = c.c_int
    return count


def collect_stock(stock, midnight, count, cutoffs):
    if stock.input_rows == 0:
        return dict(code=stock.code, status="missing_all_tables")

    buffers = []
    tables = (Columns * len(TABLES))()
    for index, kind in enumerate(TABLES):
        frame = getattr(stock, kind)
        if not len(frame):
            continue
        source_columns = ["data_time", "channel_no", "seq"]
        if kind != "trade":
            source_columns.append("order_id")
        columns = [array(frame[name]) for name in source_columns]
        if kind == "order":
            labels = frame["side"]
            codes = pc.index_in(labels, value_set=pa.array(["B", "S"]))
            codes = pc.if_else(pc.is_null(labels), 2, pc.fill_null(codes, -1))
            if pc.any(pc.equal(codes, -1)).as_py():
                raise ValueError(f"{stock.code}: unsupported SZSE order side")
            if codes.num_chunks != 1:
                codes = codes.combine_chunks()
            elif isinstance(codes, pa.ChunkedArray):
                codes = codes.chunk(0)
            columns.append(np.array([1, 2, 0], dtype=np.uint8)[codes.to_numpy(zero_copy_only=True)])
        addresses = [column.ctypes.data for column in columns]
        tables[index] = Columns(len(frame), *addresses)
        buffers.extend(columns)

    counts = np.empty((len(cutoffs), len(METRICS)), dtype=np.uint64)
    phases = np.empty((len(PHASES), len(TABLES)), dtype=np.uint64)
    diagnostics = np.empty(2, dtype=np.uint64)
    started = time.perf_counter()
    status = count(tables, midnight, cutoffs.ctypes.data, len(cutoffs),
                   counts.ctypes.data, phases.ctypes.data, diagnostics.ctypes.data)
    native_seconds = time.perf_counter() - started
    if status:
        reason = {1: "invalid time or cutoff", 2: "conflicting sequence",
                  3: "ambiguous origin order", 4: "native resource failure"}[status]
        raise ValueError(f"{stock.date} {stock.code}: {reason}")
    return dict(code=stock.code, status="observed", input_rows=stock.input_rows,
                duplicates=int(diagnostics[0]), unknown_cancel_origin=int(diagnostics[1]),
                table_rows={name: tables[index].rows for index, name in enumerate(TABLES)},
                counts=counts.tolist(), phases=phases.tolist(), native_seconds=native_seconds)


def collect_day(day, codes, count, cutoffs):
    midnight = int(np.datetime64(day, "ns").view("int64"))
    plan = QueryPlan.for_research(day, codes, tables=TABLES, columns_by_table=FIELDS,
                                  data_time_upper_bound=f"{day} 15:00:15",
                                  code_range_page_size=INITIAL_STOCKS_PER_PAGE,
                                  code_range_max_gap=MAX_CODE_GAP,
                                  workload_by_code=dict.fromkeys(codes, 1 / INITIAL_STOCKS_PER_PAGE))
    telemetry = Counter()
    largest_rows = largest_bytes = 0

    def record(row):
        nonlocal largest_rows, largest_bytes
        telemetry.update({key: getattr(row, key) for key in (
            "query_count", "read_rows", "bytes_read", "retained_rows", "discarded_rows",
            "drain_seconds", "parse_seconds", "grouping_seconds", "sql_lock_wait_seconds",
            "sql_first_byte_seconds", "transfer_after_first_byte_seconds", "trading_window_wait_seconds",
        )})
        largest_rows = max(largest_rows, row.max_completed_query_rows)
        largest_bytes = max(largest_bytes, row.max_completed_query_bytes)

    started, cpu_started = time.perf_counter(), time.process_time()
    stock_seconds = 0.
    results = []
    for stock in iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=record, arrow_frames=True):
        before = time.perf_counter()
        results.append(collect_stock(stock, midnight, count, cutoffs))
        stock_seconds += time.perf_counter() - before
    if {row["code"] for row in results} != set(codes) or len(results) != len(codes):
        raise ValueError(f"requested and observed code coverage differ for {day}")
    return dict(date=day, stocks=results,
                queries=dict(telemetry, max_completed_query_rows=largest_rows,
                             max_completed_query_bytes=largest_bytes),
                collection_seconds=time.perf_counter()-started,
                cpu_seconds=time.process_time()-cpu_started, stock_seconds=stock_seconds)


def collect_days(picks, count, cutoffs, workers):
    dates = iter(picks.items())
    if workers == 1:
        for day, codes in dates:
            yield collect_day(day, codes, count, cutoffs)
        return
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="szse-preflight-day") as pool:
        pending = deque(pool.submit(collect_day, day, codes, count, cutoffs)
                        for day, codes in islice(dates, workers))
        try:
            while pending:
                result = pending.popleft().result()
                next_day = next(dates, None)
                if next_day is not None:
                    pending.append(pool.submit(collect_day, *next_day, count, cutoffs))
                yield result
        finally:
            for future in pending:
                future.cancel()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--picks", type=Path, required=True,
                        help="JSON object mapping YYYY-MM-DD to unique six-digit security codes")
    parser.add_argument("--day-workers", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    picks = json.loads(args.picks.read_bytes())
    if not isinstance(picks, dict) or not picks:
        parser.error("a nonempty date-to-code mapping is required")
    for codes in picks.values():
        if not isinstance(codes, list) or not codes or len(set(codes)) != len(codes):
            parser.error("each date must provide a nonempty list of unique codes")
    cutoffs = np.asarray(CUTOFFS, dtype=np.intc)
    library = args.library.resolve(strict=True)
    count = native_counter(library)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=_bootstrap.CHECKOUT_ROOT, text=True).strip()
    print(json.dumps(dict(revision=revision, cutoffs=[clock(value) for value in CUTOFFS],
                          library_sha256=hashlib.sha256(library.read_bytes()).hexdigest(),
                          metrics=METRICS, phases=PHASES, day_workers=args.day_workers)), flush=True)
    for result in collect_days(picks, count, cutoffs, args.day_workers):
        print(json.dumps(result, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
