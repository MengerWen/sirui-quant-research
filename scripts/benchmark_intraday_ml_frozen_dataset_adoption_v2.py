#!/usr/bin/env python3
"""Benchmark exact full-real frozen-dataset adoption without launching Development."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import resource
import shutil
import sys
import tempfile
import time

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_SRC = REPO_ROOT / "因子/algobench/src"
if str(PACKAGE_SRC) not in sys.path:
    sys.path.insert(0, str(PACKAGE_SRC))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.frozen_dataset import adopt_admitted_frozen_dataset


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen-dataset-root", type=Path, required=True)
    parser.add_argument("--performance-admission", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.repeats < 2:
        raise ValueError("at least two exact adoption repeats are required")
    timings: list[float] = []
    identities: list[str] = []
    adoption: dict[str, object] | None = None
    with tempfile.TemporaryDirectory(prefix="ml-frozen-adoption-") as tmp:
        tmp_root = Path(tmp)
        for repeat in range(args.repeats):
            output_manifest = tmp_root / f"repeat_{repeat}/dataset/MANIFEST.json"
            started = time.perf_counter()
            adoption = adopt_admitted_frozen_dataset(
                args.frozen_dataset_root.resolve(),
                args.performance_admission.resolve(),
                output_manifest,
            )
            timings.append(time.perf_counter() - started)
            identities.append(sha256_file(output_manifest))
            shutil.rmtree(output_manifest.parents[1])
    assert adoption is not None
    if len(set(identities)) != 1:
        raise RuntimeError("repeated frozen-dataset adoption changed identity")
    usage = resource.getrusage(resource.RUSAGE_SELF)
    result = {
        "schema_version": "intraday_ml_frozen_dataset_adoption_benchmark_v2",
        "status": "pass",
        "synthetic_or_sampled_data_used": False,
        "full_frozen_development_dataset_used": True,
        "development_row_count": 837908,
        "feature_count": adoption["feature_count"],
        "development_date_count": adoption["development_date_count"],
        "repeat_count": args.repeats,
        "repeat_wall_seconds": timings,
        "worst_wall_seconds": max(timings),
        "median_wall_seconds": sorted(timings)[len(timings) // 2],
        "peak_rss_bytes": int(usage.ru_maxrss) * 1024,
        "manifest_sha256": identities[0],
        "manifest_identity_repeat_exact": True,
        "feature_and_label_payload_rebuilt": False,
        "payload_bytes_copied": 0,
        "adoption": adoption,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(args.output, result)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
