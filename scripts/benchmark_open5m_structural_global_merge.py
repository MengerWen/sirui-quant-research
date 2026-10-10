#!/usr/bin/env python3
"""在完整两日日包上测量新估全局支持的一次读取与精确合并。"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import subprocess
import time
import numpy as np

from benchmark_open5m_f40_components import DATES
from build_open5m_selected_date_calibration_result import (validate_daily_manifest,
    _global_support, _global_supports, _support_quality, R19_REUSED_SUPPORTS, _reused_r19_groups)
from algobench.formal_calibration_scope import FULL_DATES_SHA256
from algobench.formal_structural_calibration import SUPPORT_IDS, F40_STAGED_SUPPORT_IDS
from algobench.formal_calibration_quantiles import right_continuous_quantiles
from algobench.formal_f40_stages import file_sha256
from algobench.ml.artifacts import atomic_write_json


def run(args):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("merge benchmark revision differs")
    root = args.output_root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    groups, r19_source = _reused_r19_groups(args.r19_runtime)
    rows = []
    for day, source in zip(DATES, args.collection_root, strict=True):
        correctness = json.loads((source / "business_correctness.json").read_text())
        if correctness.get("passed") is not True or correctness.get("date") != day:
            raise ValueError("merge benchmark requires both passed day collections")
        _, day_rows = validate_daily_manifest(source, expected_dates=(day,),
            expected_revision=args.source_revision, expected_dates_sha256=FULL_DATES_SHA256)
        rows.extend(day_rows)
    rows.sort(key=lambda row: row["date"])
    names = tuple(name for name in SUPPORT_IDS if name not in R19_REUSED_SUPPORTS
                  and name not in F40_STAGED_SUPPORT_IDS)
    atomic_write_json(root / "identity.json", {"business_revision": revision,
        "source_revision": args.source_revision, "dates": [row["date"] for row in rows],
        "day_pack_sha256_by_date": {row["date"]: row["sha256"] for row in rows},
        "support_ids": names, "r19_source": r19_source, "source_array_admission_bytes": 16 * 1024**3,
        "boundary": "complete global support arrays, exact date weighting, quantiles, quality and publication"})
    baseline, measurements, comparisons = {}, {}, {}
    for mode in ("individual", "single-pass"):
        started = time.perf_counter()
        if mode == "individual":
            supports = ((name, *_global_support(rows, name)) for name in names)
        else:
            supports = _global_supports(rows, names)
        output = root / mode
        output.mkdir()
        for name, support, coverage in supports:
            quality = _support_quality(support, coverage)
            quantiles = right_continuous_quantiles([support], [.01, .05, .1, .5, .75, .9])
            path = output / (name + ".npz")
            np.savez(path, values=support.values, weights=support.weights)
            row = {"quality": quality, "quantiles": quantiles, "file_sha256": file_sha256(path)}
            if mode == "individual":
                baseline[name] = (support, row)
            else:
                old, old_row = baseline[name]
                if old_row != row or old.eligible_observations != support.eligible_observations:
                    raise ValueError("global merged quality, quantiles or counts differ")
                for field in ("values", "weights"):
                    if not np.array_equal(getattr(old, field).view(np.uint64), getattr(support, field).view(np.uint64)):
                        raise ValueError("global merged support arrays differ")
                comparisons[name] = {"passed": True, "arrays_bitwise_equal": True,
                                     "quality_counts_quantiles_equal": True}
            atomic_write_json(args.progress_path, {"mode": mode, "support": name, "updated_unix": time.time()})
        measurements[mode] = {"wall_seconds": time.perf_counter() - started,
                              "source_pack_reads": len(rows) * (len(names) if mode == "individual" else 1)}
    atomic_write_json(root / "result.json", {"passed": True, "business_revision": revision,
        "scope": "complete_global_support_merge_resource_benchmark", "measurements": measurements,
        "comparisons": comparisons, "new_runtime_parameters_published": False})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collection-root", type=Path, action="append", required=True)
    parser.add_argument("--r19-runtime", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    args = parser.parse_args()
    if len(args.collection_root) != 2:
        parser.error("requires the two complete fixed-date inputs")
    run(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
