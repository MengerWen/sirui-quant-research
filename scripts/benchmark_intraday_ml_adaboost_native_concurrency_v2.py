#!/usr/bin/env python3
"""Measure native AdaBoost aggregate throughput on the real largest fold."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
import resource
import sys
import time
from typing import Any

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "因子/algobench/src"
sys.path.insert(0, str(PACKAGE))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.development import DevelopmentDataset, _fold_payload, _parse_dates
from algobench.ml.splits import inner_walk_forward
from algobench.ml.tree_models import fit_adaboost


def _run(dataset_root_text: str, rounds: int) -> dict[str, Any]:
    dataset_root = Path(dataset_root_text)
    manifest = json.loads(
        (dataset_root / "dataset/MANIFEST.json").read_text(encoding="utf-8")
    )
    fold = max(
        (_fold_payload(item) for item in inner_walk_forward(
            _parse_dates(manifest["development_dates"])
        )), key=lambda item: len(item["train_dates"]),
    )
    dataset = DevelopmentDataset(
        manifest,
        dataset_root / "dataset/features_same_day_robust_z_clip10",
        dataset_root / "dataset/labels_development",
        shared_weight_cache_root=dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=dataset_root / ".performance_cache/fits",
    )
    started = time.perf_counter()
    x, y, weight, _ = dataset.fit_data(fold["train_dates"], 120)
    assembly_seconds = time.perf_counter() - started
    started = time.perf_counter()
    model = fit_adaboost(
        x, y, weight, base_depth=2, learning_rate=0.03,
        seed32=20260804, n_estimators=rounds, device="native_cpu",
    )
    fit_seconds = time.perf_counter() - started
    return {
        "training_rows": int(x.shape[0]), "feature_count": int(x.shape[1]),
        "assembly_seconds": assembly_seconds, "fit_seconds": fit_seconds,
        "total_seconds": assembly_seconds + fit_seconds,
        "reached_stage_count": len(model.estimators_),
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--native-library", type=Path, required=True)
    parser.add_argument("--worker-counts", type=int, nargs="+", default=(1, 4, 8, 12, 16))
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    counts = tuple(sorted(set(args.worker_counts)))
    if counts[0] != 1 or counts[-1] > 16 or args.rounds < 1:
        raise RuntimeError("native Ada concurrency grid is outside the approved host scope")
    os.environ["ALGOBENCH_ADABOOST_NATIVE_LIBRARY"] = str(
        args.native_library.resolve()
    )
    points = []
    baseline_rate = None
    for workers in counts:
        started = time.perf_counter()
        with ProcessPoolExecutor(max_workers=workers) as executor:
            runs = list(executor.map(
                _run, [str(args.dataset_root.resolve())] * workers,
                [args.rounds] * workers,
            ))
        wall_seconds = time.perf_counter() - started
        if any(
            item["training_rows"] != 777_192
            or item["reached_stage_count"] != args.rounds for item in runs
        ):
            raise RuntimeError("native Ada concurrency worker did not finish the full real unit")
        rate = workers * args.rounds / wall_seconds
        if baseline_rate is None:
            baseline_rate = rate
        points.append({
            "workers": workers, "rounds_per_worker": args.rounds,
            "wall_seconds": wall_seconds, "weak_trees_per_second": rate,
            "effective_concurrency": rate / baseline_rate,
            "aggregate_efficiency": rate / (baseline_rate * workers),
            "max_worker_total_seconds": max(item["total_seconds"] for item in runs),
            "max_worker_peak_rss_bytes": max(item["peak_rss_bytes"] for item in runs),
            "runs": runs,
        })
    best = max(points, key=lambda item: item["weak_trees_per_second"])
    payload = {
        "schema_version": "intraday_ml_adaboost_native_concurrency_real_v1",
        "status": "pass", "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(
            args.dataset_root / "dataset/MANIFEST.json"
        ),
        "training_rows": 777_192, "feature_count": 127,
        "backend": "native_cpu_presorted_exact_count",
        "native_library": {
            "path": str(args.native_library.resolve()),
            "sha256": sha256_file(args.native_library),
        },
        "worker_counts": list(counts), "rounds_per_worker": args.rounds,
        "points": points,
        "selected_dispatch_slots": int(best["workers"]),
        "selected_effective_concurrency": float(best["effective_concurrency"]),
        "selection_rule": "highest_measured_aggregate_weak_tree_throughput",
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        "status": "pass", "selected_dispatch_slots": best["workers"],
        "selected_effective_concurrency": best["effective_concurrency"],
        "points": [{key: item[key] for key in (
            "workers", "wall_seconds", "weak_trees_per_second",
            "effective_concurrency", "aggregate_efficiency",
        )} for item in points],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
