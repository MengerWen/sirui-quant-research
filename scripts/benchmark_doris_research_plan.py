#!/usr/bin/env python3
"""验证固定页与密度自适应页的完整代码覆盖、原始行及事件输出。"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
import numpy as np
import pandas as pd
from snapshot.events import build_event_stream
from snapshot.io import DataTimeInterval
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
from benchmark_doris_page_processing import CLUSTERS, require_compute_window


def bag_digest(frame):
    digest = hashlib.sha256()
    digest.update(repr([(c, str(t)) for c, t in frame.dtypes.items()]).encode())
    digest.update(np.sort(pd.util.hash_pandas_object(frame, index=False).to_numpy()).tobytes())
    return digest.hexdigest()


def save(path, result):
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--date", default="2026-06-30")
    parser.add_argument("--codes", nargs="+")
    parser.add_argument("--modes", nargs="+", choices=("fixed80", "adaptive"))
    parser.add_argument("--science-output", type=Path)
    parser.add_argument("--test-step-delay-seconds", type=float, default=0.0)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = {"code_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
              "started_utc": datetime.now(timezone.utc).isoformat(), "status": "running", "samples": [],
              "comparison": "one paired traversal per cluster, alternating mode order; cache not cleared"}
    deadline = time.monotonic() + 720
    day = args.date
    try:
        for index, (cluster, start) in enumerate(([("selected", 0)] if args.codes else CLUSTERS)):
            codes = tuple(sorted(args.codes)) if args.codes else tuple(f"{c:06d}" for c in range(start, start + 256))
            kwargs = dict(tables=("order", "trade", "cancel"),
                          data_time_intervals_by_table={t: (DataTimeInterval(f"{day} 09:30:00", f"{day} 09:35:00"),)
                                                       for t in ("order", "trade", "cancel")})
            expected_raw = expected_events = None
            for mode in (args.modes or (("fixed80", "adaptive") if index % 2 == 0 else ("adaptive", "fixed80"))):
                require_compute_window(deadline)
                plan = (QueryPlan.for_research(day, codes, **kwargs) if mode == "adaptive"
                        else QueryPlan.create(day, codes, code_range_page_size=80, **kwargs))
                query_stats, raw_hashes, event_hashes, seen = [], {}, {}, []
                rows = 0
                tick, cpu = time.perf_counter(), time.process_time()
                for item in iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=query_stats.append):
                    require_compute_window(deadline)
                    seen.append(item.code)
                    legs = (item.order, item.trade, item.cancel)
                    raw_hashes[item.code] = [bag_digest(frame) for frame in legs]
                    event_hashes[item.code] = bag_digest(build_event_stream(*legs))
                    rows += item.input_rows
                    if args.test_step_delay_seconds:
                        time.sleep(args.test_step_delay_seconds)
                wall, cpu_seconds = time.perf_counter() - tick, time.process_time() - cpu
                assert seen == list(codes)
                if expected_raw is None:
                    expected_raw, expected_events = raw_hashes, event_hashes
                else:
                    assert raw_hashes == expected_raw and event_hashes == expected_events
                sample = {"cluster": cluster, "mode": mode, "wall_seconds": wall,
                          "cpu_seconds": cpu_seconds, "stock_codes": len(seen), "raw_rows": rows,
                          "query_count": sum(t.query_count for t in query_stats),
                          "query_telemetry": [asdict(t) for t in query_stats],
                          "raw_multiset_digest": hashlib.sha256(json.dumps(raw_hashes, sort_keys=True).encode()).hexdigest(),
                          "events_multiset_digest": hashlib.sha256(json.dumps(event_hashes, sort_keys=True).encode()).hexdigest()}
                report["samples"].append(sample)
                if args.science_output:
                    save(args.science_output, {"date": day, "codes": seen, "raw": raw_hashes, "events": event_hashes})
                save(args.output, report)
                print(json.dumps({k: sample[k] for k in ("cluster", "mode", "wall_seconds", "query_count", "raw_rows")}), flush=True)
        report["status"] = "passed"
    except BaseException as error:
        report["status"] = "failed"
        report["error"] = repr(error)
        raise
    finally:
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        save(args.output, report)


if __name__ == "__main__":
    main()
