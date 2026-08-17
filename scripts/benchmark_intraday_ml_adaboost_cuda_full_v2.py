#!/usr/bin/env python3
"""Run the production CUDA AdaBoost path twice on the largest real fold."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import resource
import sys
import time
from typing import Any

import numpy as np
import torch
import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.development import (
    DevelopmentDataset, _fold_payload, _parse_dates, render_predictive_candidates,
)
from algobench.ml.metrics import daily_rankic
from algobench.ml.splits import inner_walk_forward
from algobench.ml.tree_models import fit_adaboost


def _digest_array(digest: Any, value: np.ndarray) -> None:
    array = np.ascontiguousarray(value)
    digest.update(str(array.dtype).encode("ascii"))
    digest.update(np.asarray(array.shape, dtype=np.int64).tobytes())
    digest.update(memoryview(array).cast("B"))


def _model_digest(model: Any) -> str:
    digest = hashlib.sha256()
    _digest_array(digest, model.estimator_weights_)
    _digest_array(digest, model.estimator_errors_)
    digest.update(json.dumps(
        [[dict(node) for node in tree.nodes] for tree in model.estimators_],
        sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8"))
    return digest.hexdigest()


def _run(
    dataset: DevelopmentDataset, fold: dict[str, Any], candidate: Any,
) -> dict[str, Any]:
    x, y, weight, _ = dataset.fit_data(fold["train_dates"], 120)
    torch.cuda.reset_peak_memory_stats()
    started = time.perf_counter()
    model = fit_adaboost(
        x, y, weight, base_depth=int(candidate.hyperparameters["base_depth"]),
        learning_rate=float(candidate.hyperparameters["learning_rate"]),
        seed32=20260804, n_estimators=100, device="cuda",
    )
    fit_seconds = time.perf_counter() - started
    prediction_digest = hashlib.sha256()
    daily_values = []
    predictions = []
    prediction_started = time.perf_counter()
    for value in fold["validation_dates"]:
        day = dataset.day(value)
        prediction = np.asarray(
            model.predict_checkpoint(day.features, 100), dtype=np.float64,
        )
        predictions.append(prediction)
        prediction_digest.update(memoryview(
            np.ascontiguousarray(prediction)
        ).cast("B"))
        daily_values.append(daily_rankic(
            prediction[day.evaluation_mask],
            day.raw_return[day.evaluation_mask],
        ))
    prediction_seconds = time.perf_counter() - prediction_started
    return {
        "fit_seconds": fit_seconds,
        "prediction_and_evaluation_seconds": prediction_seconds,
        "reached_stage_count": len(model.estimators_),
        "model_sha256": _model_digest(model),
        "prediction_sha256": prediction_digest.hexdigest(),
        "daily_rankic": daily_values,
        "estimator_weights_sha256": hashlib.sha256(
            model.estimator_weights_.tobytes()
        ).hexdigest(),
        "estimator_errors_sha256": hashlib.sha256(
            model.estimator_errors_.tobytes()
        ).hexdigest(),
        "cuda_peak_memory_bytes": int(torch.cuda.max_memory_allocated()),
        "host_peak_rss_bytes": int(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
        ),
        "predictions": predictions,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
    parser.add_argument("--cpu-reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is unavailable")
    manifest_path = args.dataset_root / "dataset/MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    fold = max(
        (_fold_payload(item) for item in inner_walk_forward(
            _parse_dates(manifest["development_dates"])
        )), key=lambda item: len(item["train_dates"]),
    )
    dataset = DevelopmentDataset(
        manifest,
        args.dataset_root / "dataset/features_same_day_robust_z_clip10",
        args.dataset_root / "dataset/labels_development",
        shared_weight_cache_root=args.dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=args.dataset_root / ".performance_cache/fits",
    )
    table = yaml.safe_load(args.candidate_table.read_text(encoding="utf-8"))
    candidate = next(
        item for item in render_predictive_candidates(
            table, ("adaboost",),
            feature_hash=manifest["feature_inventory_logical_hash"],
        )
        if item.base_id == "AB03" and item.checkpoint == 100
        and item.half_life == 120
    )
    runs = [_run(dataset, fold, candidate) for _ in range(2)]
    predictions = [item.pop("predictions") for item in runs]
    prediction_repeat = all(
        np.array_equal(left, right)
        for left, right in zip(predictions[0], predictions[1], strict=True)
    )
    repeat_bitwise = (
        runs[0]["model_sha256"] == runs[1]["model_sha256"]
        and runs[0]["prediction_sha256"] == runs[1]["prediction_sha256"]
        and prediction_repeat
        and runs[0]["daily_rankic"] == runs[1]["daily_rankic"]
    )
    reference = json.loads(args.cpu_reference.read_text(encoding="utf-8"))
    reference_run = next(
        item for item in reference["runs"] if item["mode"] == "legacy_float64"
    )
    payload = {
        "schema_version": "intraday_ml_adaboost_cuda_full_real_v1",
        "status": "pass" if repeat_bitwise else "fail",
        "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "cpu_reference": {
            "path": str(args.cpu_reference.resolve()),
            "sha256": sha256_file(args.cpu_reference),
            "fit_seconds": reference_run["fit_seconds"],
            "prediction_sha256": reference_run["prediction_sha256"],
        },
        "training_rows": 777_192, "feature_count": 127,
        "family": "adaboost", "base_id": "AB03", "checkpoint": 100,
        "backend": "cuda",
        "cross_backend_equivalence_claimed": False,
        "same_gpu_repeatability_bitwise": repeat_bitwise,
        "same_backend_repeatability_bitwise": repeat_bitwise,
        "cpu_over_cuda_fit_speedup": float(reference_run["fit_seconds"]) / max(
            float(item["fit_seconds"]) for item in runs
        ),
        "cpu_prediction_bitwise_equal": (
            reference_run["prediction_sha256"] == runs[0]["prediction_sha256"]
        ),
        "runs": runs,
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        "status": payload["status"],
        "same_gpu_repeatability_bitwise": repeat_bitwise,
        "cpu_over_cuda_fit_speedup": payload["cpu_over_cuda_fit_speedup"],
        "cpu_prediction_bitwise_equal": payload["cpu_prediction_bitwise_equal"],
        "fit_seconds": [item["fit_seconds"] for item in runs],
    }, sort_keys=True))
    return 0 if repeat_bitwise else 2


if __name__ == "__main__":
    raise SystemExit(main())
