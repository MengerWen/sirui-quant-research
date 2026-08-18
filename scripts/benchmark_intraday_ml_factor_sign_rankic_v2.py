#!/usr/bin/env python3
"""Gate batched factor-sign RankIC on every frozen Development row."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.attribution import development_sign
from algobench.ml.development import DevelopmentDataset
from algobench.ml.metrics import (
    average_rank, daily_rankic, daily_rankic_columns_against_ranked_returns,
)


def _batched_day(pair: tuple[np.ndarray, np.ndarray]) -> np.ndarray:
    x, y = pair
    return daily_rankic_columns_against_ranked_returns(x, average_rank(y))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest_path = args.dataset_root / "dataset/MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    dataset = DevelopmentDataset(
        manifest,
        args.dataset_root / "dataset/features_same_day_robust_z_clip10",
        args.dataset_root / "dataset/labels_development",
    )
    prepared = []
    row_count = 0
    for value in manifest["development_dates"]:
        day = dataset.day(value)
        if not day.data_valid:
            continue
        mask = day.evaluation_mask
        x = day.features[mask]
        y = day.raw_return[mask]
        prepared.append((x, y))
        row_count += len(y)

    worker_grid = []
    optimized_by_workers = {}
    for workers in (1, 4, 8, 12):
        started = time.perf_counter()
        if workers == 1:
            values = [_batched_day(pair) for pair in prepared]
        else:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                values = list(executor.map(_batched_day, prepared))
        elapsed = time.perf_counter() - started
        optimized_by_workers[workers] = np.vstack(values)
        worker_grid.append({"workers": workers, "wall_seconds": elapsed})
    selected = min(worker_grid, key=lambda row: row["wall_seconds"])
    optimized = optimized_by_workers[int(selected["workers"])]
    optimized_seconds = float(selected["wall_seconds"])
    started = time.perf_counter()
    reference = np.asarray([
        [daily_rankic(x[:, column], y) for column in range(x.shape[1])]
        for x, y in prepared
    ])
    reference_seconds = time.perf_counter() - started
    maximum_difference = float(np.max(np.abs(reference - optimized)))
    reference_signs = [
        development_sign(float(value)) for value in reference.mean(axis=0)
    ]
    optimized_signs = [
        development_sign(float(value)) for value in optimized.mean(axis=0)
    ]
    passed = maximum_difference <= 1e-15 and reference_signs == optimized_signs
    payload = {
        "schema_version": "intraday_ml_real_factor_sign_rankic_gate_v2",
        "status": "pass" if passed else "fail",
        "synthetic_or_sampled_data_used": False,
        "all_rows_used": True,
        "development_date_count": len(prepared),
        "row_count": row_count,
        "feature_count": optimized.shape[1],
        "reference_seconds": reference_seconds,
        "optimized_seconds": optimized_seconds,
        "worker_grid": worker_grid,
        "selected_workers": int(selected["workers"]),
        "speedup": reference_seconds / optimized_seconds,
        "maximum_absolute_difference": maximum_difference,
        "factor_signs_equal": reference_signs == optimized_signs,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
