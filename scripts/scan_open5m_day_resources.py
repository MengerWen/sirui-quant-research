#!/usr/bin/env python3
"""Prescan remaining formal dates using grouped L2 counts; never score factors."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))

from algobench.config import load_config
from algobench.formal_day_resources import (SCHEMA, choose_day_workers, HEAVY_SINGLE_STOCK_ROWS,
    HEAVY_TOP16_ROWS, HEAVY_STOCK_ROWS, HEAVY_STOCK_COUNT)
from algobench.formal_reference import load_formal_universe
from snapshot.io import make_query_spec, validate_date
from snapshot.resource_counts import count_rows_by_code


def read_published(path):
    try:
        return path.read_bytes()
    except OSError:
        key = "quota/wenjie/" + str(path.relative_to("/home/wenjie/hdd-store"))
        return subprocess.check_output(["mc", "cat", key])


def write_json(path, value):
    payload = json.dumps(value, ensure_ascii=False, indent=2).encode()
    with path.open("xb") as stream:
        stream.write(payload)
    return hashlib.sha256(payload).hexdigest()


def scan(args):
    identity_bytes = read_published(args.run_root / "run_identity.json")
    identity = json.loads(identity_bytes)
    after = validate_date(args.after)
    dates = [day for day in identity["dates"] if day > after]
    if not dates or identity["labels_built"]:
        raise ValueError("prescan requires remaining dates in a factor-only frozen run")
    os.environ["SIRUI_OUTPUT_ROOT"] = str(args.run_root.parent.parent)
    cfg = load_config(identity["resolved_base_config"]["path"])
    universe = load_formal_universe(cfg, dates)
    codes_by_date = {str(day): sorted(group["code"].astype(str)) for day, group in universe.groupby("date")}
    parent = Path("/sys/fs/cgroup/user.slice/user-1005.slice")
    parent_current = int(parent.joinpath("memory.current").read_text())
    parent_high = int(parent.joinpath("memory.high").read_text())
    reserve = args.parent_memory_reserve_gib * 1024**3
    envelope = min(args.compute_envelope_gib * 1024**3, parent_high - parent_current - reserve)
    if envelope <= 0:
        raise ValueError("account memory has insufficient headroom for the prescan policy")
    args.output_root.mkdir(parents=True, exist_ok=True)
    day_root = args.inventory_root if args.inventory_root is not None else args.output_root / "days"
    if args.inventory_root is None:
        day_root.mkdir(exist_ok=True)
    elif not day_root.is_dir():
        raise ValueError("reused aggregate inventory directory does not exist")
    started = time.monotonic()
    days = []
    for index, day in enumerate(dates, 1):
        codes = codes_by_date[day]
        path = day_root / (day + ".json")
        if path.exists():
            inventory = json.loads(path.read_bytes())
            if inventory["date"] != day or inventory["expected_codes"] != codes:
                raise ValueError("prescan checkpoint differs from the frozen universe")
        else:
            if args.inventory_root is not None:
                raise ValueError("reused aggregate inventory is incomplete")
            counts = {table: count_rows_by_code(make_query_spec(day, table, codes,
                data_time_upper_bound=day + " 09:35:00"), timeout_s=args.query_timeout)
                for table in ("order", "trade", "cancel")}
            inventory = {"date": day, "expected_codes": codes,
                "stock_rows": [{"code": code, **{table + "_rows": counts[table].get(code, 0)
                    for table in counts}, "input_rows": sum(counts[t].get(code, 0) for t in counts)}
                    for code in codes]}
            write_json(path, inventory)
        ordered = sorted(inventory["stock_rows"], key=lambda row: (-row["input_rows"], row["code"]))
        workers, estimate = choose_day_workers([row["input_rows"] for row in ordered],
            default_workers=16, memory_bytes=envelope, bytes_per_row=args.bytes_per_row,
            worker_overhead_bytes=args.worker_overhead_mib * 1024**2,
            known_heavy=day in args.known_heavy_date)
        record = {"date": day, "compute_workers": workers,
            "compute_memory_budget_bytes": envelope - workers * args.worker_overhead_mib * 1024**2,
            "estimated_compute_peak_bytes": estimate, "expected_stock_count": len(codes),
            "total_input_rows": sum(row["input_rows"] for row in ordered),
            "top16_input_rows": sum(row["input_rows"] for row in ordered[:16]),
            "max_stock_input_rows": ordered[0]["input_rows"], "top_stocks": ordered[:16],
            "known_pressure_date": day in args.known_heavy_date,
            "inventory_path": str(path),
            "inventory_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        days.append(record)
        progress = {"phase": "scanning", "completed": index, "total": len(dates),
            "last_date": day, "last_workers": workers, "wall_seconds": time.monotonic() - started}
        (args.output_root / "progress.json").write_text(json.dumps(progress))
        print(json.dumps(progress), flush=True)
    policy = {"schema_version": SCHEMA, "complete": True,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "run_identity_sha256": hashlib.sha256(identity_bytes).hexdigest(),
        "runtime_content_sha256": identity["runtime_content_sha256"],
        "original_business_revision": identity["business_revision"],
        "after_date": after, "default_compute_workers": 16,
        "bytes_per_input_row": args.bytes_per_row, "worker_overhead_bytes": args.worker_overhead_mib * 1024**2,
        "parent_memory_reserve_bytes": reserve, "compute_envelope_bytes": envelope,
        "heavy_date_thresholds": {"single_stock_input_rows": HEAVY_SINGLE_STOCK_ROWS,
            "top16_input_rows": HEAVY_TOP16_ROWS, "heavy_stock_input_rows": HEAVY_STOCK_ROWS,
            "heavy_stock_count": HEAVY_STOCK_COUNT},
        "parent_at_scan": {"memory.current": parent_current, "memory.high": parent_high},
        "data_time_upper_bound": "09:35:00", "includes_preopen_initialization": True,
        "raw_rows_transferred": False, "factor_calculation_started": False,
        "wall_seconds": time.monotonic() - started, "days": days}
    sha = write_json(args.output_root / "day_resource_policy.json", policy)
    (args.output_root / "progress.json").write_text(json.dumps({"phase": "complete", "completed": len(days), "total": len(days), "sha256": sha}))
    print(json.dumps({"phase": "complete", "date_count": len(days), "reduced_dates": sum(day["compute_workers"] < 16 for day in days), "policy_sha256": sha}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--after", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--inventory-root", type=Path,
        help="Reuse a complete aggregate-count inventory without repeating Doris queries")
    parser.add_argument("--compute-envelope-gib", type=int, default=56)
    parser.add_argument("--parent-memory-reserve-gib", type=int, default=28)
    parser.add_argument("--bytes-per-row", type=int, default=20000)
    parser.add_argument("--worker-overhead-mib", type=int, default=512)
    parser.add_argument("--known-heavy-date", action="append", default=[])
    parser.add_argument("--query-timeout", type=int, default=300)
    args = parser.parse_args()
    scan(args)


if __name__ == "__main__":
    main()
