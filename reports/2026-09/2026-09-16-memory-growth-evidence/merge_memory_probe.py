"""在隔离目录测量多日期日终合并的常驻内存，不计算因子。"""

import argparse
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
import numpy as np
import pandas as pd
import pyarrow as pa
from algobench.formal_day_buckets import merge_day_fragments
from algobench.formal_derived_fragments import write_derived_fragment
from algobench.formal_worker_memory import reclaim_worker_memory


def rss():
    return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")


def run(args):
    if args.root.exists():
        raise ValueError("诊断输出必须为新目录")
    args.root.mkdir(parents=True)
    rows = []
    started = time.monotonic()
    for index in range(args.days):
        day = (pd.Timestamp("2024-01-02") + pd.Timedelta(days=index)).date().isoformat()
        rng = np.random.default_rng(21)
        fragments = []
        for stock in range(args.stocks):
            code = f"{stock+1:06d}"
            table = pa.table({"date": [day] * args.rows, "code": [code] * args.rows,
                "episode_id": np.arange(args.rows, dtype=np.int64),
                "replacement_order_id": np.arange(args.rows, dtype=np.int64) + args.rows,
                "W": rng.random(args.rows), "episode_end_seq": np.arange(args.rows, dtype=np.int64),
                "replacement_submit_seq": np.arange(args.rows, dtype=np.int64) + 1,
                "source_order_id": np.arange(args.rows, dtype=np.int64)})
            fragments.append(write_derived_fragment(args.root / "scratch", run_id="memory-probe",
                kind="f40_matching_edges", date=day, code=code, table=table,
                schema_version="f40_matching_edges_v1", logical_fingerprint=f"{day}/{code}"))
        del table
        before = rss()
        committed = merge_day_fragments(fragments, output_root=args.root / "output",
            scratch_root=args.root / "scratch", date=day, bucket_count=64,
            publication_workers=8)
        assert committed.row_count == args.stocks * args.rows
        del fragments
        after = rss()
        reclaim = reclaim_worker_memory() if args.reclaim else None
        row = {"date": day, "rss_before": before, "rss_after": after, "rss_end": rss(),
               "arrow_live_bytes": pa.total_allocated_bytes(), "reclaim": reclaim}
        rows.append(row)
        print(json.dumps(row, sort_keys=True), flush=True)
        if row["rss_end"] > 2 * 1024**3:
            raise RuntimeError("隔离诊断达到 2 GiB 常驻内存停止线")
    growth = rows[-1]["rss_end"] - rows[2]["rss_end"]
    result = {"schema_version": "day-merge-memory-probe-v1", "rows": rows,
              "days": args.days, "reclaim_enabled": args.reclaim,
              "post_warmup_growth_bytes": growth, "growth_within_128_mib": growth <= 128 * 1024**2,
              "wall_seconds": time.monotonic()-started}
    (args.root / "result.json").write_text(json.dumps(result, sort_keys=True) + "\n")
    print(json.dumps({key:value for key,value in result.items() if key != "rows"},sort_keys=True), flush=True)
    return 0 if result["growth_within_128_mib"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--days", type=int, default=12)
    parser.add_argument("--stocks", type=int, default=64)
    parser.add_argument("--rows", type=int, default=12000)
    parser.add_argument("--reclaim", action="store_true")
    raise SystemExit(run(parser.parse_args()))
