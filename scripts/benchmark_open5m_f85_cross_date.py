#!/usr/bin/env python3
"""在两个已验收日包上验证 f85 的跨日分组估计，不发布正式参数。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import time

from build_open5m_selected_date_calibration_result import (
    F85_SUPPORT, MIN_GROUP_STOCK_DAYS, _depth_statistics, _resolve_group_fallback,
    _reused_r19_groups, validate_daily_manifest)
from algobench.formal_calibration_scope import FULL_DATES_SHA256
from algobench.formal_f40_stages import file_sha256
from algobench.ml.artifacts import atomic_write_json


def run(args):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("f85 canary revision differs")
    reused, r19_source = _reused_r19_groups(args.r19_runtime)
    if set(reused) != {"z12_depth_scales", "lambda_RV"}:
        raise ValueError("f85 canary R19 reuse groups differ")
    dates = ("2025-04-02", "2024-12-30")
    rows = []
    for day, root in zip(dates, args.collection_root, strict=True):
        _, daily = validate_daily_manifest(root, expected_dates=(day,),
            expected_revision=args.source_revision, expected_dates_sha256=FULL_DATES_SHA256)
        rows.extend(daily)
    rows.sort(key=lambda row: row["date"])
    started = time.perf_counter()
    depth = _depth_statistics(rows, F85_SUPPORT, include_stock_scales=False)
    assignments, fallback_counts = {}, Counter()
    for key, metadata in sorted(depth["metadata_by_group"].items()):
        level, source_key, value = _resolve_group_fallback(metadata, depth)
        fallback_counts[level] += 1
        assignments[key] = {"theta_D_f85": value, "source_level": level, "source_key": source_key,
            "sample_quality": depth["group_quality"][level][source_key]}
    atomic_write_json(args.output, {"passed": True, "business_revision": revision,
        "source_revision": args.source_revision, "dates": [row["date"] for row in rows],
        "source_pack_sha256": {row["date"]: file_sha256(row["pack_path"]) for row in rows},
        "method_id": "positive_weighted_median_preregistered_fallback_v1",
        "minimum_group_stock_days": MIN_GROUP_STOCK_DAYS,
        "source": "601d_kernel_independent_estimate", "source_description": "601 日重估、与核尺度无关",
        "boundary": "two-date estimator canary; values do not represent the 601-date estimate",
        "assignments": assignments, "fallback_counts": dict(fallback_counts),
        "metadata_stock_count": len(depth["metadata_by_stock"]),
        "metadata_history_stock_count": len(depth["metadata_history"]),
        "r19_f85_reference": {"GEM": 5100, "MainBoard": 20000}, "r19_source": r19_source,
        "wall_seconds": time.perf_counter()-started, "formal_parameter_publication": False})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collection-root", type=Path, action="append", required=True)
    parser.add_argument("--r19-runtime", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if len(args.collection_root) != 2:
        parser.error("requires the two complete fixed-date inputs")
    if args.output.exists():
        parser.error("canary output already exists")
    run(args)
