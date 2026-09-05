#!/usr/bin/env python3
"""用已发布日包测量精确合并，并输出可跨版本核对的支持集哈希。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import build_open5m_selected_date_calibration_result as builder


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--support-id", default="lambda42.best_R")
    parser.add_argument("--date-count", type=int, default=8)
    args = parser.parse_args()
    root = args.output_root.resolve()
    workspace = args.workspace.resolve()
    if workspace.exists():
        raise ValueError("benchmark workspace must not already exist")
    manifest = builder._load_mapping(root / "daily_supports/manifest.json", "manifest")
    if not 1 <= args.date_count <= len(manifest["files"]):
        raise ValueError("date-count is outside the published date range")
    rows = []
    for row in manifest["files"][:args.date_count]:
        path = builder._inside(root, Path(row["path"]))
        if builder.sha256_file(path) != row["sha256"]:
            raise ValueError(f"day pack hash mismatch: {row['date']}")
        rows.append({**row, "pack_path": path})
    started = time.perf_counter()
    stages = []

    def progress(stage: str, completed: int, total: int) -> None:
        record = {
            "stage": stage,
            "completed": completed,
            "total": total,
            "elapsed_seconds": time.perf_counter() - started,
        }
        stages.append(record)
        print(json.dumps(record, sort_keys=True), flush=True)

    run, coverage = builder._global_support(
        rows, args.support_id, merge_workspace=workspace, progress_callback=progress
    )
    merge_seconds = time.perf_counter() - started
    digest = builder.day_runner._support_array_sha256(run.values, run.weights)
    quantiles = builder.right_continuous_quantiles((run,), (0.01, 0.05, 0.1, 0.5, 0.999))
    del run
    builder.gc.collect()
    workspace.rmdir()
    print(json.dumps({
        "business_revision": builder.day_runner._git_revision(),
        "dates": [row["date"] for row in rows],
        "source_pack_sha256": [row["sha256"] for row in rows],
        "support_id": args.support_id,
        "merge_seconds": merge_seconds,
        "total_seconds": time.perf_counter() - started,
        "merged_support_sha256": digest,
        "coverage": coverage,
        "quantiles": quantiles,
        "stages": stages,
    }, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
