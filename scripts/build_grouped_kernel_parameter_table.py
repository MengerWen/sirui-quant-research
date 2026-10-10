#!/usr/bin/env python3
"""Build date shards without fitting models or recomputing frozen boundaries."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

import pandas as pd
from algobench.formal_calibration_scope import validate_date_inventory
from algobench.formal_grouped_kernel_parameters import (
    TABLE_SCHEMA, feature_columns, reconstruct_parameters, validate_full_inventory,
)
from algobench.grouped_kernel_calibration import file_sha256
from algobench.ml.artifacts import atomic_write_json


def run(args):
    started = time.monotonic()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("business revision mismatch")
    pack_path = args.pack.resolve()
    if file_sha256(pack_path) != args.expected_pack_sha256:
        raise ValueError("parameter pack hash mismatch")
    pack = json.loads(pack_path.read_text(encoding="utf-8"))
    if pack.get("schema_version") != "grouped_kernel_calibration_szse_v1" or pack.get("canary") is not False:
        raise ValueError("requires the sealed full calibration pack")
    for relative, expected in pack["files"].items():
        if file_sha256(pack_path.parent / relative) != expected:
            raise ValueError(f"pack component hash mismatch: {relative}")
    date_hash = file_sha256(args.dates_file)
    dates = args.dates_file.read_text(encoding="utf-8").splitlines()
    validate_date_inventory(len(dates), date_hash)
    if len(dates) != 601 or dates != sorted(set(dates)) or date_hash != pack["input"]["dates"]["sha256"]:
        raise ValueError("requires the pack's complete 601-date inventory")
    selected = sorted(args.only_dates or dates)
    if not set(selected).issubset(dates) or len(selected) != len(set(selected)):
        raise ValueError("invalid canary date inventory")
    if args.output_root.exists() and any(args.output_root.iterdir()):
        raise ValueError("output directory must be fresh")
    args.output_root.mkdir(parents=True, exist_ok=True)
    def progress(phase, **extra):
        elapsed = time.monotonic() - started
        atomic_write_json(args.progress_path, {"phase": phase, "elapsed_seconds": elapsed, **extra})
        if elapsed > args.max_seconds:
            raise TimeoutError("parameter table exceeded the authorized 30-minute duration")
    progress("verify_panel")
    if file_sha256(args.panel) != pack["panel_sha256"]:
        raise ValueError("precheck panel hash mismatch")
    progress("read_features")
    frame = pd.read_parquet(args.panel, columns=feature_columns(pack))
    frame = frame[pd.to_datetime(frame.date).dt.strftime("%Y-%m-%d").isin(selected)].reset_index(drop=True)
    cells = pd.read_parquet(pack_path.parent / "cells.parquet")
    progress("reconstruct", stock_days=len(frame))
    table, usage = reconstruct_parameters(frame, pack, cells)
    if args.only_dates is None:
        validate_full_inventory(table, usage, pack, dates)
    elif sorted(table.date.unique()) != selected:
        raise ValueError("canary date inventory differs")
    files = []
    for index, (day, part) in enumerate(table.groupby("date", sort=True)):
        name = f"date={day}.parquet"
        path = args.output_root / name
        temporary = path.with_suffix(".parquet.tmp")
        part.to_parquet(temporary, index=False, compression="zstd")
        os.replace(temporary, path)
        files.append({"date": day, "path": name, "rows": len(part), "bytes": path.stat().st_size,
                      "sha256": file_sha256(path)})
        progress("write_shards", completed_dates=index + 1, expected_dates=len(selected))
    manifest = {"schema_version": TABLE_SCHEMA, "status": "complete", "source": "grouped_kernel_scales_szse_v1",
                "canary": args.only_dates is not None, "business_revision": revision,
                "parameter_pack": str(pack_path), "parameter_pack_sha256": args.expected_pack_sha256,
                "panel": str(args.panel.resolve()), "panel_sha256": pack["panel_sha256"],
                "dates_sha256": date_hash, "dates": selected, "date_count": len(selected),
                "stock_days": len(table), "fallback_usage": usage, "theta_cell_equality": True,
                "fallback_usage_matches_pack": args.only_dates is None, "files": files,
                "elapsed_seconds": time.monotonic() - started}
    atomic_write_json(args.output_root / "manifest.json", manifest)
    progress("complete", stock_days=len(table), completed_dates=len(selected))
    print(json.dumps({k: manifest[k] for k in ("status", "date_count", "stock_days", "elapsed_seconds")}))
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--expected-pack-sha256", required=True)
    parser.add_argument("--panel", type=Path, required=True)
    parser.add_argument("--dates-file", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    parser.add_argument("--only-dates", nargs=2, help="Two-date canary before the full inventory")
    parser.add_argument("--max-seconds", type=int, default=1800)
    args = parser.parse_args(argv)
    if not 0 < args.max_seconds <= 1800:
        parser.error("duration must be at most 1800 seconds")
    return args


if __name__ == "__main__":
    raise SystemExit(run(parse_args()))
