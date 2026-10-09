#!/usr/bin/env python3
"""在 wenjie 上用有界真实 SQL 页比较本地解析、分组及事件规范化。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gc
import hashlib
import io
import json
import multiprocessing as mp
from pathlib import Path
import subprocess
import sys
import threading
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
import pandas as pd
import pyarrow as pa
from snapshot import io as gateway
from snapshot.events import build_event_stream
from snapshot.page_processing import process_code_range_payload

TABLES = tuple(gateway.TABLE_COLUMNS)
CLUSTERS = (("szse_main", 1), ("szse_growth", 300001), ("sse", 600000))
VARIANTS = (("baseline", 1), ("incremental_hash", 1),
            ("buffered_hash", 1), ("buffered_hash", 2),
            ("buffered_hash", 4), ("buffered_hash", 8))


class MemoryProcess:
    def __init__(self, data):
        self.stdin, self.stdout, self.stderr = io.BytesIO(), io.BytesIO(data), io.BytesIO()

    def poll(self):
        return 0

    def wait(self):
        return 0


def baseline(data, spec):
    reader = getattr(gateway, "_load_table_code_range_sorted", gateway.load_table_code_range)
    return reader(
        spec, popen_factory=lambda *a, **k: MemoryProcess(data), arrow_threads=1
    )


def fingerprint(frame):
    digest = hashlib.sha256()
    digest.update(repr([(col, str(dtype)) for col, dtype in frame.dtypes.items()]).encode())
    digest.update(pd.util.hash_pandas_object(frame, index=True).values.tobytes())
    return digest.hexdigest()


def normalize(frames, codes):
    started = time.perf_counter()
    digests, rows = {}, 0
    for code in codes:
        legs = [frames[table].get(code, pd.DataFrame(columns=gateway.TABLE_COLUMNS[table]))
                for table in TABLES]
        events = build_event_stream(*legs)
        digests[code] = fingerprint(events)
        rows += len(events)
    return digests, rows, time.perf_counter() - started


def replay_worker(connection, variant, payloads, specs, expected, expected_events, repeats):
    """fork 继承内存输入；各方案在独立进程内测量，不写原始行。"""
    name, threads = variant
    try:
        import resource
        samples = []
        for repeat in range(repeats):
            gc.collect()
            frames, metrics = {}, {}
            cpu = time.process_time()
            started = time.perf_counter()
            for table in TABLES:
                tick = time.perf_counter()
                if name == "baseline":
                    frames[table] = baseline(payloads[table], specs[table])
                    details = {}
                else:
                    result = process_code_range_payload(
                        payloads[table], specs[table],
                        parser="incremental" if name == "incremental_hash" else "buffered",
                        threads=threads, block_size=(32 if name == "incremental_hash" else 4) << 20,
                    )
                    frames[table] = result.frames
                    details = {"parse_seconds": result.parse_seconds,
                               "grouping_seconds": result.grouping_seconds}
                metrics[table] = dict(details, wall_seconds=time.perf_counter() - tick)
            page_seconds = time.perf_counter() - started
            page_cpu = time.process_time() - cpu
            for table in TABLES:
                assert frames[table].keys() == expected[table].keys()
                for code, frame in frames[table].items():
                    pd.testing.assert_frame_equal(frame, expected[table][code], check_exact=True)
            events, event_rows, normalization = normalize(frames, specs["order"].codes)
            assert events == expected_events
            samples.append({"repeat": repeat, "tables": metrics, "page_seconds": page_seconds,
                            "page_cpu_seconds": page_cpu, "normalization_seconds": normalization,
                            "event_rows": event_rows,
                            "worker_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024})
            del frames
        connection.send({"variant": name, "threads": threads, "samples": samples,
                         "raw_frames_exact": True, "canonical_events_exact": True})
    except BaseException:
        connection.send({"error": traceback.format_exc(), "variant": name, "threads": threads})
    finally:
        connection.close()


def require_compute_window(deadline):
    now = datetime.now(gateway.BEIJING)
    if gateway.seconds_until_doris_allowed(now) or (now.hour == 8 and now.minute >= 47):
        raise RuntimeError("insufficient time before the Beijing quiet window")
    if time.monotonic() >= deadline:
        raise TimeoutError("benchmark wall budget exhausted")


def capture(spec, tag, max_bytes, max_rows, timeout):
    sql = f"/* {tag} */ " + gateway.build_select_sql(spec)
    process = subprocess.Popen(
        gateway._mysql_command(login_path=gateway.DB_LOGIN_PATH, database=gateway.DB_NAME) + ["--comments"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
    )
    started, first = time.perf_counter(), None
    timed_out = threading.Event()
    stderr = gateway._StderrDrain(process.stderr)
    stderr.start()

    def abort():
        timed_out.set()
        if process.poll() is None:
            process.kill()

    timer = threading.Timer(timeout, abort)
    timer.start()
    chunks, size, rows = [], 0, 0
    try:
        process.stdin.write((sql + "\n").encode())
        process.stdin.close()
        for chunk in iter(lambda: process.stdout.read(1 << 20), b""):
            if first is None:
                first = time.perf_counter() - started
            size += len(chunk)
            rows += chunk.count(b"\n")
            if size > max_bytes or rows > max_rows:
                raise gateway.DorisQueryError("SQL page exceeded benchmark budget")
            chunks.append(chunk)
        returncode = process.wait()
        stderr.join()
        if timed_out.is_set():
            raise TimeoutError("SQL page exceeded time budget")
        if returncode:
            raise gateway.DorisQueryError(gateway._safe_diagnostic(stderr.text()))
        payload = b"".join(chunks)
        rows += int(bool(payload) and not payload.endswith(b"\n"))
        if rows > max_rows:
            raise gateway.DorisQueryError("SQL page exceeded row budget")
        return payload, {"sql": sql, "bytes": size, "rows": rows,
                         "first_byte_seconds": first, "query_seconds": time.perf_counter() - started,
                         "sha256": hashlib.sha256(payload).hexdigest()}
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()
        stderr.join()


def save(path, result):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--codes-per-page", type=int, default=80)
    parser.add_argument("--dates", nargs="+", default=["2024-12-30", "2026-06-30"])
    parser.add_argument("--wall-seconds", type=int, default=1200)
    args = parser.parse_args()
    if not 1 <= args.codes_per_page <= 80 or not 1 <= args.repeats <= 3:
        parser.error("page codes must be 1..80 and repeats 1..3")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    result = {"code_sha": revision, "started_utc": datetime.now(timezone.utc).isoformat(),
              "python": sys.version, "pandas": pd.__version__, "pyarrow": pa.__version__,
              "mode": "single live capture per table; isolated in-memory client replay",
              "budgets": {"max_bytes": 64 << 20, "max_rows": 1_000_000, "query_seconds": 120,
                          "wall_seconds": args.wall_seconds}, "cases": [], "status": "running"}
    deadline = time.monotonic() + args.wall_seconds
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ctx = mp.get_context("fork")
    try:
        for date in args.dates:
            for cluster, first_code in CLUSTERS:
                require_compute_window(deadline)
                codes = tuple(f"{code:06d}" for code in range(first_code, first_code + args.codes_per_page))
                specs = {table: gateway.make_query_spec(
                    date, table, codes, code_range=(codes[0], codes[-1]),
                    data_time_intervals=(gateway.DataTimeInterval(
                        f"{date} 09:30:00", f"{date} 09:35:00"),)
                ) for table in TABLES}
                case = {"date": date, "cluster": cluster, "code_range": [codes[0], codes[-1]],
                        "queries": {}, "variants": []}
                result["cases"].append(case)
                payloads = {}
                for table in TABLES:
                    require_compute_window(deadline)
                    tag = f"sirui-page-bench-{run_id}-{date}-{cluster}-{table}"
                    payloads[table], case["queries"][table] = capture(
                        specs[table], tag, 64 << 20, 1_000_000, min(120, deadline - time.monotonic())
                    )
                    save(args.output, result)
                    print(json.dumps({"captured": tag, **{k: v for k, v in case["queries"][table].items()
                                                          if k in {"rows", "bytes", "query_seconds"}}}), flush=True)
                expected = {table: baseline(payloads[table], specs[table]) for table in TABLES}
                expected_events, count, _ = normalize(expected, codes)
                case["canonical_event_rows"] = count
                # Alternate the client order across cases; query/caching time is measured separately.
                variants = VARIANTS if len(result["cases"]) % 2 else tuple(reversed(VARIANTS))
                for variant in variants:
                    require_compute_window(deadline)
                    parent, child = ctx.Pipe(duplex=False)
                    worker = ctx.Process(target=replay_worker, args=(
                        child, variant, payloads, specs, expected, expected_events, args.repeats))
                    worker.start()
                    child.close()
                    if not parent.poll(min(180, deadline - time.monotonic())):
                        worker.kill()
                        worker.join()
                        raise TimeoutError("client replay exceeded phase budget")
                    measurement = parent.recv()
                    worker.join(timeout=10)
                    if worker.is_alive():
                        worker.kill()
                        worker.join()
                    if "error" in measurement or worker.exitcode:
                        raise RuntimeError(measurement)
                    case["variants"].append(measurement)
                    save(args.output, result)
                    print(json.dumps({"replayed": [date, cluster, *variant]}), flush=True)
                del payloads, expected, expected_events
                gc.collect()
        result["status"] = "passed"
    except BaseException:
        result["status"] = "failed"
        result["error"] = traceback.format_exc()
        raise
    finally:
        result["finished_utc"] = datetime.now(timezone.utc).isoformat()
        save(args.output, result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
