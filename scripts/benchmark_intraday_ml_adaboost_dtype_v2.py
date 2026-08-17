#!/usr/bin/env python3
"""Verify one-time float32 AdaBoost input conversion on the largest real fold."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
from pathlib import Path
import resource
import sys
import time
from typing import Any

import numpy as np
from sklearn.ensemble import AdaBoostRegressor
from sklearn.tree import DecisionTreeRegressor
from threadpoolctl import threadpool_limits
import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.development import (
    DevelopmentDataset, _fold_payload, _parse_dates, render_predictive_candidates,
)
from algobench.ml.splits import inner_walk_forward


def _digest_array(digest: Any, value: np.ndarray) -> None:
    array = np.ascontiguousarray(value)
    digest.update(str(array.dtype).encode("ascii"))
    digest.update(np.asarray(array.shape, dtype=np.int64).tobytes())
    digest.update(memoryview(array).cast("B"))


def _model_digest(model: AdaBoostRegressor) -> str:
    digest = hashlib.sha256()
    _digest_array(digest, model.estimator_weights_)
    _digest_array(digest, model.estimator_errors_)
    for estimator in model.estimators_:
        tree = estimator.tree_
        for value in (
            tree.children_left, tree.children_right, tree.feature, tree.threshold,
            tree.value, tree.impurity, tree.n_node_samples,
            tree.weighted_n_node_samples,
        ):
            _digest_array(digest, np.asarray(value))
    return digest.hexdigest()


def _run(
    dataset_root_text: str, candidate_table_text: str, mode: str, rounds: int,
) -> dict[str, Any]:
    dataset_root = Path(dataset_root_text)
    manifest = json.loads(
        (dataset_root / "dataset/MANIFEST.json").read_text(encoding="utf-8")
    )
    fold = max(
        (_fold_payload(item) for item in inner_walk_forward(
            _parse_dates(manifest["development_dates"])
        )),
        key=lambda item: len(item["train_dates"]),
    )
    dataset = DevelopmentDataset(
        manifest,
        dataset_root / "dataset/features_same_day_robust_z_clip10",
        dataset_root / "dataset/labels_development",
        shared_weight_cache_root=dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=dataset_root / ".performance_cache/fits",
    )
    table = yaml.safe_load(Path(candidate_table_text).read_text(encoding="utf-8"))
    candidate = next(
        item for item in render_predictive_candidates(
            table, ("adaboost",),
            feature_hash=manifest["feature_inventory_logical_hash"],
        )
        if item.base_id == "AB03" and item.checkpoint == rounds
        and item.half_life == 120
    )
    x, y, weight, _row_dates = dataset.fit_data(fold["train_dates"], 120)
    conversion_started = time.perf_counter()
    features = (
        np.ascontiguousarray(x, dtype=np.float32)
        if mode == "preconverted_float32" else np.asarray(x, dtype=np.float64)
    )
    conversion_seconds = time.perf_counter() - conversion_started
    base = DecisionTreeRegressor(
        max_depth=int(candidate.hyperparameters["base_depth"]),
        min_weight_fraction_leaf=0.001, max_features=1.0,
        random_state=20260804,
    )
    model = AdaBoostRegressor(
        estimator=base, n_estimators=rounds,
        learning_rate=float(candidate.hyperparameters["learning_rate"]),
        loss="linear", random_state=20260804,
    )
    fit_started = time.perf_counter()
    with threadpool_limits(limits=1):
        model.fit(features, y, sample_weight=weight)
    fit_seconds = time.perf_counter() - fit_started
    prediction_digest = hashlib.sha256()
    predictions: list[np.ndarray] = []
    for value in fold["validation_dates"]:
        day = dataset.day(value)
        prediction = np.asarray(model.predict(day.features), dtype=np.float64)
        predictions.append(prediction)
        _digest_array(prediction_digest, prediction)
    return {
        "mode": mode, "rounds": rounds, "training_rows": int(x.shape[0]),
        "feature_count": int(x.shape[1]), "fit_input_dtype": str(features.dtype),
        "conversion_seconds": conversion_seconds, "fit_seconds": fit_seconds,
        "wall_seconds": conversion_seconds + fit_seconds,
        "reached_stage_count": len(model.estimators_),
        "model_sha256": _model_digest(model),
        "prediction_sha256": prediction_digest.hexdigest(),
        "predictions": predictions,
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=100)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.rounds != 100:
        raise RuntimeError("real dtype gate is frozen to registered AB03 checkpoint 100")
    modes = ("legacy_float64", "preconverted_float32")
    with ProcessPoolExecutor(max_workers=2) as executor:
        results = tuple(executor.map(
            _run,
            [str(args.dataset_root)] * 2,
            [str(args.candidate_table)] * 2,
            modes, [args.rounds] * 2,
        ))
    predictions = [item.pop("predictions") for item in results]
    bitwise = all(
        np.array_equal(left, right)
        for left, right in zip(predictions[0], predictions[1], strict=True)
    )
    model_bitwise = results[0]["model_sha256"] == results[1]["model_sha256"]
    prediction_bitwise = (
        results[0]["prediction_sha256"] == results[1]["prediction_sha256"]
        and bitwise
    )
    speedup = float(results[0]["wall_seconds"]) / float(results[1]["wall_seconds"])
    passed = model_bitwise and prediction_bitwise and all(
        item["training_rows"] == 777_192 and item["reached_stage_count"] == 100
        for item in results
    )
    payload = {
        "schema_version": "intraday_ml_adaboost_input_dtype_real_v1",
        "status": "pass" if passed else "fail",
        "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(
            args.dataset_root / "dataset/MANIFEST.json"
        ),
        "family": "adaboost", "base_id": "AB03", "checkpoint": 100,
        "training_rows": 777_192, "feature_count": 127,
        "model_structure_bitwise_equal": model_bitwise,
        "validation_predictions_bitwise_equal": prediction_bitwise,
        "legacy_over_preconverted_speedup": speedup,
        "runs": list(results),
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        "status": payload["status"], "speedup": speedup,
        "model_structure_bitwise_equal": model_bitwise,
        "validation_predictions_bitwise_equal": prediction_bitwise,
    }, sort_keys=True))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
