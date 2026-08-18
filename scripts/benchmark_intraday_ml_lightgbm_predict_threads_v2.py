#!/usr/bin/env python3
"""Gate multi-thread LightGBM prediction on frozen real attribution inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np
import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.attribution import date_balanced_attribution_sample
from algobench.ml.development import (
    DevelopmentDataset, _base_row, render_predictive_candidates,
)
from algobench.ml.model_adapters import fit_checkpoint_group
from algobench.ml.tree_models import GPU_BOOSTER_HOST_THREADS


def _hash(values: np.ndarray) -> str:
    array = np.ascontiguousarray(values)
    digest = hashlib.sha256()
    digest.update(array.dtype.str.encode("ascii"))
    digest.update(str(array.shape).encode("ascii"))
    digest.update(array.view(np.uint8))
    return digest.hexdigest()


def _timed(function, values: np.ndarray) -> tuple[np.ndarray, float]:
    started = time.perf_counter()
    prediction = np.asarray(function(values), dtype=np.float64)
    return prediction, time.perf_counter() - started


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest_path = args.dataset_root / "dataset/MANIFEST.json"
    folds_path = args.dataset_root / "NESTED_FOLDS.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    folds = json.loads(folds_path.read_text(encoding="utf-8"))
    outer = max(folds["outer_folds"], key=lambda row: len(row["train_dates"]))
    dataset = DevelopmentDataset(
        manifest,
        args.dataset_root / "dataset/features_same_day_robust_z_clip10",
        args.dataset_root / "dataset/labels_development",
        shared_weight_cache_root=args.dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=args.dataset_root / ".performance_cache/fits",
    )
    table = yaml.safe_load(args.candidate_table.read_text(encoding="utf-8"))
    candidate = max(
        (
            item for item in render_predictive_candidates(
                table, ("lightgbm",),
                feature_hash=manifest["feature_inventory_logical_hash"],
            )
            if item.base_id == "L10" and item.half_life == 20
        ),
        key=lambda item: int(item.checkpoint or 0),
    )
    x_train, y_train, weight, row_dates = dataset.fit_data(
        outer["train_dates"], candidate.half_life,
    )
    fitted = fit_checkpoint_group(
        (candidate,), x_train, y_train, weight,
        row_dates=row_dates, seed=20260804,
        frozen_base_row=_base_row(table, candidate),
        fit_context_id="lightgbm_prediction_thread_gate",
        booster_matrix_cache={}, booster_device="cuda",
        inputs_prevalidated=True,
    )[candidate.candidate_id]
    rows = []
    validation_parts = []
    for value in outer["validation_dates"]:
        day = dataset.day(value)
        mask = day.evaluation_mask
        validation_parts.append(day.features[mask])
        rows.extend(zip(
            np.repeat(value, int(mask.sum())), day.codes[mask],
            day.features[mask], strict=True,
        ))
    keys = [(str(value), str(code)) for value, code, _ in rows]
    selected = date_balanced_attribution_sample(keys)
    sample = np.asarray([rows[index][2] for index in selected], dtype=np.float64)
    dates = np.asarray([rows[index][0] for index in selected], dtype=str)
    random = np.random.Generator(np.random.PCG64DXSM(20260804))
    interventions = []
    for _ in range(100):
        intervention = sample.copy()
        for value in np.unique(dates):
            indices = np.flatnonzero(dates == value)
            intervention[indices, 0] = intervention[
                random.permutation(indices), 0
            ]
        interventions.append(intervention)
    cases = (
        ("full_validation", np.ascontiguousarray(np.vstack(validation_parts))),
        ("formal_attribution_repeat_batch", np.ascontiguousarray(np.vstack(interventions))),
    )
    reference = lambda values: fitted.model.predict(
        values, num_iteration=fitted.checkpoint, num_threads=1,
    )
    threaded = lambda values: fitted.model.predict(
        values, num_iteration=fitted.checkpoint,
        num_threads=GPU_BOOSTER_HOST_THREADS,
    )
    records = {}
    passed = True
    for name, values in cases:
        reference_prediction, reference_seconds = _timed(reference, values)
        threaded_runs = [_timed(threaded, values) for _ in range(2)]
        equal = bool(np.array_equal(reference_prediction, threaded_runs[0][0]))
        repeat_equal = bool(np.array_equal(
            threaded_runs[0][0], threaded_runs[1][0],
        ))
        passed = passed and equal and repeat_equal
        records[name] = {
            "rows": len(values),
            "single_thread_seconds": reference_seconds,
            "threaded_seconds": [row[1] for row in threaded_runs],
            "speedup": reference_seconds / max(row[1] for row in threaded_runs),
            "single_thread_sha256": _hash(reference_prediction),
            "threaded_sha256": _hash(threaded_runs[0][0]),
            "bitwise_equal": equal,
            "threaded_repeat_bitwise_equal": repeat_equal,
            "maximum_absolute_difference": float(np.max(np.abs(
                reference_prediction - threaded_runs[0][0]
            ))),
        }
    payload = {
        "schema_version": "intraday_ml_real_lightgbm_predict_threads_gate_v2",
        "status": "pass" if passed else "fail",
        "synthetic_or_sampled_data_used": False,
        "all_training_rows_used": True,
        "training_rows": len(x_train), "feature_count": x_train.shape[1],
        "outer_fold_id": outer["fold_id"], "candidate_id": candidate.candidate_id,
        "checkpoint": fitted.checkpoint,
        "prediction_threads": GPU_BOOSTER_HOST_THREADS,
        "cases": records,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "fold_inventory_sha256": sha256_file(folds_path),
        "candidate_table_sha256": sha256_file(args.candidate_table),
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
