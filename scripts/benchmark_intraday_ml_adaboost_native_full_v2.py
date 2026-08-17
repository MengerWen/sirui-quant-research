#!/usr/bin/env python3
"""Run the production native CPU AdaBoost path on the largest real fold."""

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


def _run(dataset, fold, candidate, rounds: int) -> dict[str, Any]:
    x, y, weight, _ = dataset.fit_data(fold["train_dates"], 120)
    started = time.perf_counter()
    model = fit_adaboost(
        x, y, weight, base_depth=int(candidate.hyperparameters["base_depth"]),
        learning_rate=float(candidate.hyperparameters["learning_rate"]),
        seed32=20260804, n_estimators=rounds, device="native_cpu",
    )
    fit_seconds = time.perf_counter() - started
    reached_stage_count = len(model.estimators_)
    if reached_stage_count <= 0:
        raise RuntimeError("native Ada full gate reached no prediction checkpoint")
    prediction_digest = hashlib.sha256()
    predictions = []
    daily_values = []
    prediction_started = time.perf_counter()
    for date in fold["validation_dates"]:
        day = dataset.day(date)
        prediction = np.asarray(
            model.predict_checkpoint(day.features, reached_stage_count),
            dtype=np.float64,
        )
        predictions.append(prediction)
        prediction_digest.update(memoryview(np.ascontiguousarray(prediction)).cast("B"))
        daily_values.append(daily_rankic(
            prediction[day.evaluation_mask], day.raw_return[day.evaluation_mask],
        ))
    return {
        "training_rows": int(x.shape[0]),
        "feature_count": int(x.shape[1]),
        "fit_seconds": fit_seconds,
        "prediction_and_evaluation_seconds": time.perf_counter() - prediction_started,
        "requested_stage_count": int(rounds),
        "reached_stage_count": reached_stage_count,
        "prediction_checkpoint": reached_stage_count,
        "termination_reason": str(model.termination_reason_),
        "model_sha256": _model_digest(model),
        "prediction_sha256": prediction_digest.hexdigest(),
        "daily_rankic": daily_values,
        "estimator_weights_sha256": hashlib.sha256(
            model.estimator_weights_.tobytes()
        ).hexdigest(),
        "estimator_errors_sha256": hashlib.sha256(
            model.estimator_errors_.tobytes()
        ).hexdigest(),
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
    parser.add_argument("--native-source", type=Path, required=True)
    parser.add_argument("--native-library", type=Path, required=True)
    parser.add_argument("--rounds", type=int, choices=(100, 300, 600), required=True)
    parser.add_argument("--repeat-count", type=int, choices=(1, 2, 3), default=2)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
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
        if item.base_id == "AB03" and item.checkpoint == args.rounds
        and item.half_life == 120
    )
    runs = [_run(dataset, fold, candidate, args.rounds) for _ in range(args.repeat_count)]
    if any(
        item["training_rows"] != 777_192 or item["feature_count"] != 127
        for item in runs
    ):
        raise RuntimeError("native Ada full gate did not use the frozen largest fold")
    predictions = [item.pop("predictions") for item in runs]
    repeat_bitwise = args.repeat_count >= 2 and all(
        runs[0]["model_sha256"] == runs[index]["model_sha256"]
        and runs[0]["prediction_sha256"] == runs[index]["prediction_sha256"]
        and runs[0]["daily_rankic"] == runs[index]["daily_rankic"]
        and runs[0]["requested_stage_count"] == runs[index]["requested_stage_count"]
        and runs[0]["reached_stage_count"] == runs[index]["reached_stage_count"]
        and runs[0]["prediction_checkpoint"] == runs[index]["prediction_checkpoint"]
        and runs[0]["termination_reason"] == runs[index]["termination_reason"]
        and all(np.array_equal(left, right) for left, right in zip(
            predictions[0], predictions[index], strict=True,
        ))
        for index in range(1, args.repeat_count)
    )
    reference = json.loads(args.cpu_reference.read_text(encoding="utf-8"))
    reference_run = next(
        item for item in reference["runs"] if item["mode"] == "legacy_float64"
    )
    payload = {
        "schema_version": "intraday_ml_adaboost_native_full_real_v1",
        "status": "pass" if args.repeat_count == 1 or repeat_bitwise else "fail",
        "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "training_rows": int(runs[0]["training_rows"]),
        "feature_count": int(runs[0]["feature_count"]),
        "family": "adaboost", "base_id": "AB03",
        "checkpoint": args.rounds, "backend": "native_cpu_presorted_exact_count",
        "cross_backend_equivalence_claimed": False,
        "same_backend_repeatability_bitwise": repeat_bitwise,
        "reference_cpu_fit_seconds_at_100": reference_run["fit_seconds"],
        "reference_cpu_prediction_sha256": reference_run["prediction_sha256"],
        "native_source_sha256": sha256_file(args.native_source),
        "native_library_sha256": sha256_file(args.native_library),
        "compiler": "g++ 15.2.0",
        "compiler_flags": "-O3 -std=c++20 -fPIC -shared -Wall -Wextra -Werror",
        "runs": runs, "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        "status": payload["status"], "rounds": args.rounds,
        "same_backend_repeatability_bitwise": repeat_bitwise,
        "fit_seconds": [item["fit_seconds"] for item in runs],
        "reached_stage_count": [item["reached_stage_count"] for item in runs],
        "termination_reason": [item["termination_reason"] for item in runs],
    }, sort_keys=True))
    return 0 if payload["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
