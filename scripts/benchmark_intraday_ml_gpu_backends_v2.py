#!/usr/bin/env python3
"""Real-largest-fold speed and repeatability gate for GPU boosters."""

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
from algobench.ml.development import (
    DevelopmentDataset, _base_row, _fold_payload, _parse_dates,
    render_predictive_candidates,
)
from algobench.ml.splits import inner_walk_forward
from algobench.ml.tree_models import (
    fit_lightgbm, fit_xgboost, predict_lightgbm, predict_xgboost,
    render_lightgbm_config,
)


def _hash_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _prediction_probe(dataset, validation_dates, model, family: str) -> np.ndarray:
    values = []
    for date_value in validation_dates:
        day = dataset.day(date_value)
        prediction = (
            predict_xgboost(model, day.features, checkpoint=1000)
            if family == "xgboost"
            else predict_lightgbm(model, day.features, checkpoint=1000)
        )
        values.append(prediction)
    return np.concatenate(values)


def _heaviest(candidates, family: str):
    rows = [item for item in candidates if item.family == family and item.checkpoint == 1000]
    if family == "xgboost":
        return max(rows, key=lambda item: (
            int(item.hyperparameters["max_depth"]),
            float(item.hyperparameters["min_child_weight"]),
            item.order,
        ))
    return max(rows, key=lambda item: (
        int(item.hyperparameters["num_leaves"]),
        int(item.hyperparameters["max_depth"]),
        item.order,
    ))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--family", choices=("xgboost", "lightgbm"), required=True)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    manifest_path = args.dataset_root / "dataset/MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    folds = tuple(
        _fold_payload(item)
        for item in inner_walk_forward(_parse_dates(manifest["development_dates"]))
    )
    fold = max(folds, key=lambda item: len(item["train_dates"]))
    dataset = DevelopmentDataset(
        manifest,
        args.dataset_root / "dataset/features_same_day_robust_z_clip10",
        args.dataset_root / "dataset/labels_development",
        shared_weight_cache_root=args.dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=args.dataset_root / ".performance_cache/fits",
    )
    x, y, weight, _ = dataset.fit_data(fold["train_dates"], 20)
    table = yaml.safe_load(args.candidate_table.read_text(encoding="utf-8"))
    candidates = render_predictive_candidates(
        table, (args.family,), feature_hash=manifest["feature_inventory_logical_hash"],
    )
    candidate = _heaviest(candidates, args.family)
    base = _base_row(table, candidate)

    matrix_seconds = 0.0
    shared_matrix = None
    started = time.perf_counter()
    if args.family == "xgboost":
        import xgboost as xgb

        shared_matrix = xgb.QuantileDMatrix(
            x, label=y, weight=weight, nthread=1, max_bin=256,
        )
    else:
        import lightgbm as lgb

        parameters = render_lightgbm_config(
            base, seed=20260804, device_type="cuda",
        )
        shared_matrix = lgb.Dataset(
            x, label=y, weight=weight, free_raw_data=False,
            params={
                "device_type": "cuda",
                "max_bin": int(parameters["max_bin"]),
                "data_random_seed": int(parameters["data_random_seed"]),
                "bin_construct_sample_cnt": int(x.shape[0]),
                "feature_pre_filter": False,
            },
        )
        shared_matrix.construct()
    matrix_seconds = time.perf_counter() - started

    records = []
    for repeat in range(2):
        started = time.perf_counter()
        if args.family == "xgboost":
            model = fit_xgboost(
                x, y, weight, base_config=base, seed=20260804, rounds=1000,
                device="cuda", matrix=shared_matrix,
            )
            model_bytes = bytes(model.save_raw())
        else:
            model = fit_lightgbm(
                x, y, weight, base_config=base, seed=20260804, rounds=1000,
                device_type="cuda", dataset=shared_matrix,
            )
            model_bytes = model.model_to_string(num_iteration=1000).encode("utf-8")
        fit_seconds = time.perf_counter() - started
        started = time.perf_counter()
        probe = _prediction_probe(dataset, fold["validation_dates"], model, args.family)
        predict_seconds = time.perf_counter() - started
        records.append({
            "repeat": repeat + 1,
            "fit_seconds": fit_seconds,
            "predict_seconds": predict_seconds,
            "model_sha256": _hash_bytes(model_bytes),
            "prediction_sha256": _hash_bytes(np.ascontiguousarray(probe).view(np.uint8)),
        })
        del model, probe

    exact = (
        records[0]["model_sha256"] == records[1]["model_sha256"]
        and records[0]["prediction_sha256"] == records[1]["prediction_sha256"]
    )
    payload = {
        "schema_version": "intraday_ml_real_gpu_booster_gate_v2",
        "status": "pass" if exact else "fail",
        "family": args.family,
        "backend": "cuda",
        "same_backend_repeatability_bitwise": exact,
        "cross_backend_equivalence_claimed": False,
        "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "fold_id": fold["fold_id"],
        "training_rows": int(x.shape[0]),
        "feature_count": int(x.shape[1]),
        "validation_dates": len(fold["validation_dates"]),
        "candidate_id": candidate.candidate_id,
        "base_id": candidate.base_id,
        "checkpoint": candidate.checkpoint,
        "matrix_build_seconds": matrix_seconds,
        "shared_matrix_reuse_count": 2,
        "runs": records,
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "formal_development_started": False,
        "bridge_final_label_values_opened": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0 if exact else 2


if __name__ == "__main__":
    raise SystemExit(main())
