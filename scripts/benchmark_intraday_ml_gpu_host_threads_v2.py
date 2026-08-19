#!/usr/bin/env python3
"""Real-largest-fold CUDA booster host-thread throughput/repeatability gate."""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.development import DevelopmentDataset, _fold_payload, _parse_dates
from algobench.ml.splits import inner_walk_forward
from algobench.ml.tree_models import (
    GPU_BOOSTER_HOST_THREADS,
    load_frozen_family_table, render_lightgbm_config, render_xgboost_config,
)


THREADS = (1, 2, 4, 8)
SEED = 20260804


def _hash(values: bytes | np.ndarray) -> str:
    digest = hashlib.sha256()
    if isinstance(values, bytes):
        digest.update(values)
    else:
        array = np.ascontiguousarray(values)
        digest.update(array.dtype.str.encode("ascii"))
        digest.update(str(array.shape).encode("ascii"))
        digest.update(array.view(np.uint8))
    return digest.hexdigest()


def _xgboost(
    x: np.ndarray, y: np.ndarray, weight: np.ndarray,
    validation: np.ndarray, base: dict[str, object], threads: int,
) -> dict[str, object]:
    import xgboost as xgb

    started = time.perf_counter()
    matrix = xgb.QuantileDMatrix(
        x, label=y, weight=weight, nthread=threads, max_bin=256,
    )
    validation_matrix = xgb.DMatrix(validation, nthread=threads)
    matrix_seconds = time.perf_counter() - started
    parameters = render_xgboost_config(
        base, seed=SEED, base_score=float(np.average(y, weights=weight)),
        device="cuda",
    )
    parameters["nthread"] = threads
    runs = []
    for repeat in (1, 2):
        started = time.perf_counter()
        model = xgb.train(
            parameters, matrix, num_boost_round=1000, verbose_eval=False,
        )
        fit_seconds = time.perf_counter() - started
        started = time.perf_counter()
        prediction = model.predict(validation_matrix)
        predict_seconds = time.perf_counter() - started
        runs.append({
            "repeat": repeat, "fit_seconds": fit_seconds,
            "predict_seconds": predict_seconds,
            "model_sha256": _hash(model.save_raw()),
            "prediction_sha256": _hash(prediction),
        })
        del model
        gc.collect()
    return {
        "matrix_build_seconds": matrix_seconds,
        "runs": runs,
        "same_thread_repeatability_bitwise": (
            runs[0]["model_sha256"] == runs[1]["model_sha256"]
            and runs[0]["prediction_sha256"] == runs[1]["prediction_sha256"]
        ),
        "worst_total_seconds": matrix_seconds + max(
            float(row["fit_seconds"]) + float(row["predict_seconds"])
            for row in runs
        ),
    }


def _lightgbm(
    x: np.ndarray, y: np.ndarray, weight: np.ndarray,
    validation: np.ndarray, base: dict[str, object], threads: int,
) -> dict[str, object]:
    import lightgbm as lgb

    parameters = render_lightgbm_config(
        base, seed=SEED, device_type="cuda",
    )
    parameters["num_threads"] = threads
    data_parameters = {
        "device_type": "cuda", "max_bin": 255,
        "data_random_seed": int(parameters["data_random_seed"]),
        "bin_construct_sample_cnt": int(x.shape[0]),
        "feature_pre_filter": False,
        # Dataset bin construction is a material part of the production
        # LightGBM unit.  Bind it to the thread-grid row instead of allowing
        # OMP_NUM_THREADS (frozen to one for all other libraries) to turn this
        # supposedly end-to-end gate into a single-thread binning benchmark.
        "num_threads": threads,
    }
    started = time.perf_counter()
    dataset = lgb.Dataset(
        x, label=y, weight=weight, free_raw_data=False,
        params=data_parameters,
    )
    dataset.construct()
    matrix_seconds = time.perf_counter() - started
    runs = []
    for repeat in (1, 2):
        started = time.perf_counter()
        model = lgb.train(parameters, dataset, num_boost_round=1000)
        fit_seconds = time.perf_counter() - started
        started = time.perf_counter()
        # Production predict_lightgbm() freezes this explicit value as well;
        # relying on OpenMP's process default here overstated prediction cost
        # and made the gate differ from the code path it admits.
        prediction = model.predict(
            validation, num_iteration=1000, num_threads=threads,
        )
        predict_seconds = time.perf_counter() - started
        runs.append({
            "repeat": repeat, "fit_seconds": fit_seconds,
            "predict_seconds": predict_seconds,
            "model_sha256": _hash(model.model_to_string().encode("utf-8")),
            "prediction_sha256": _hash(prediction),
        })
        del model
        gc.collect()
    return {
        "matrix_build_seconds": matrix_seconds,
        "runs": runs,
        "same_thread_repeatability_bitwise": (
            runs[0]["model_sha256"] == runs[1]["model_sha256"]
            and runs[0]["prediction_sha256"] == runs[1]["prediction_sha256"]
        ),
        "worst_total_seconds": matrix_seconds + max(
            float(row["fit_seconds"]) + float(row["predict_seconds"])
            for row in runs
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--family", choices=("xgboost", "lightgbm"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest_path = args.dataset_root / "dataset/MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    fold = max(
        (_fold_payload(item) for item in inner_walk_forward(
            _parse_dates(manifest["development_dates"])
        )),
        key=lambda item: len(item["train_dates"]),
    )
    dataset = DevelopmentDataset(
        manifest,
        args.dataset_root / "dataset/features_same_day_robust_z_clip10",
        args.dataset_root / "dataset/labels_development",
        shared_weight_cache_root=args.dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=args.dataset_root / ".performance_cache/fits",
    )
    x, y, weight, _ = dataset.fit_data(fold["train_dates"], 20)
    validation = np.vstack([
        dataset.day(value).features[dataset.day(value).prediction_mask]
        for value in fold["validation_dates"]
    ])
    table = load_frozen_family_table(
        ROOT / "因子/algobench/configs/intraday_ml_candidate_tables_v2.yaml",
        args.family,
    )
    # Full real coarse-screen timings, not grid order, identify the heaviest
    # registered 1,000-round bases used by the admission unit table.
    base_id = "X16" if args.family == "xgboost" else "L01"
    base = next(dict(row) for row in table["base_configs"] if row["id"] == base_id)
    function = _xgboost if args.family == "xgboost" else _lightgbm
    grid = []
    for threads in THREADS:
        result = function(x, y, weight, validation, base, threads)
        grid.append({"host_threads": threads, **result})
    repeatable = all(row["same_thread_repeatability_bitwise"] for row in grid)
    isolated_fastest = min(
        grid, key=lambda row: float(row["worst_total_seconds"])
    )
    selected = next(
        row for row in grid
        if int(row["host_threads"]) == GPU_BOOSTER_HOST_THREADS
    )
    payload = {
        "schema_version": "intraday_ml_real_gpu_host_thread_grid_v2",
        "status": "pass" if repeatable else "fail",
        "synthetic_or_sampled_data_used": False,
        "all_rows_used": True,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "fold_id": fold["fold_id"], "training_rows": int(x.shape[0]),
        "feature_count": int(x.shape[1]), "validation_rows": int(validation.shape[0]),
        "family": args.family, "backend": "cuda", "base_id": base_id,
        "checkpoint": 1000, "grid": grid,
        "selected_host_threads": int(selected["host_threads"]),
        "selected_worst_total_seconds": float(selected["worst_total_seconds"]),
        "isolated_fastest_host_threads": int(
            isolated_fastest["host_threads"]
        ),
        "isolated_fastest_worst_total_seconds": float(
            isolated_fastest["worst_total_seconds"]
        ),
        "selection_objective": (
            "frozen_whole_pipeline_cpu_gpu_overlap_not_isolated_unit_minimum"
        ),
        "same_backend_same_thread_seed_repeatability_bitwise": repeatable,
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "formal_development_started": False,
        "bridge_final_label_values_opened": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0 if repeatable else 2


if __name__ == "__main__":
    raise SystemExit(main())
