#!/usr/bin/env python3
"""Gate exact-fold LightGBM binary reuse on the real largest fold."""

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
from algobench.ml.bootstrap import derive_seed
from algobench.ml.contracts import logical_hash
from algobench.ml.development import (
    DevelopmentDataset, _base_row, _fold_payload, _parse_dates,
    render_predictive_candidates,
)
from algobench.ml.model_adapters import _lightgbm_cached_dataset
from algobench.ml.splits import inner_walk_forward
from algobench.ml.tree_models import (
    GPU_BOOSTER_HOST_THREADS, fit_lightgbm, predict_lightgbm,
)


def _hash_model(model) -> str:
    return hashlib.sha256(
        model.model_to_string(num_iteration=1000).encode("utf-8")
    ).hexdigest()


def _hash_tree_structure(model) -> str:
    return hashlib.sha256(json.dumps(
        model.dump_model()["tree_info"], sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()


def _prediction_hash(dataset, dates, model) -> str:
    values = np.concatenate([
        predict_lightgbm(model, dataset.day(value).features, checkpoint=1000)
        for value in dates
    ])
    return hashlib.sha256(np.ascontiguousarray(values).view(np.uint8)).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
    parser.add_argument("--cache-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    import lightgbm as lgb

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
    table = yaml.safe_load(args.candidate_table.read_text(encoding="utf-8"))
    candidates = render_predictive_candidates(
        table, ("lightgbm",),
        feature_hash=manifest["feature_inventory_logical_hash"],
    )
    candidate = max(
        (item for item in candidates if item.checkpoint == 1000),
        key=lambda item: (
            int(item.hyperparameters["num_leaves"]),
            int(item.hyperparameters["max_depth"]), item.order,
        ),
    )
    base = _base_row(table, candidate)
    matrix_context_id = logical_hash({
        "train_dates": list(fold["train_dates"]),
        "validation_dates": list(fold["validation_dates"]),
    })
    fixed_data_seed = derive_seed(
        "lightgbm_data", fold=matrix_context_id,
        candidate="shared_all_rows_all_seeds", replicate=20260804,
        master_seed=20260804,
    ).seed32
    legacy_promotion_data_seed = derive_seed(
        "lightgbm_data", fold=matrix_context_id,
        candidate="shared_all_half_lives", replicate=20260817,
        master_seed=20260817,
    ).seed32
    params = {
        "device_type": "cuda", "max_bin": 255,
        "data_random_seed": legacy_promotion_data_seed,
        "bin_construct_sample_cnt": int(x.shape[0]),
        "feature_pre_filter": False,
        "num_threads": GPU_BOOSTER_HOST_THREADS,
    }
    started = time.perf_counter()
    independent = lgb.Dataset(
        x, label=y, weight=weight, free_raw_data=False, params=params,
    )
    independent.construct()
    independent_build_seconds = time.perf_counter() - started

    started = time.perf_counter()
    cached_first = _lightgbm_cached_dataset(
        x, y, weight, cache_root=args.cache_root,
        matrix_context_id=matrix_context_id, device="cuda",
        data_random_seed=fixed_data_seed,
    )
    cache_build_seconds = time.perf_counter() - started
    binary = next(args.cache_root.glob("*.bin"))
    started = time.perf_counter()
    cached_reload = _lightgbm_cached_dataset(
        x, y, weight, cache_root=args.cache_root,
        matrix_context_id=matrix_context_id, device="cuda",
        data_random_seed=fixed_data_seed,
    )
    cache_load_seconds = time.perf_counter() - started

    records = []
    for mode, matrix in (
        ("independent_promotion_data_seed", independent),
        ("fixed_seed_memory_dataset", cached_first),
        ("fixed_seed_binary_reload", cached_reload),
    ):
        started = time.perf_counter()
        model = fit_lightgbm(
            x, y, weight, base_config=base, seed=20260817, rounds=1000,
            device_type="cuda", dataset=matrix,
            data_random_seed=(
                legacy_promotion_data_seed
                if mode == "independent_promotion_data_seed"
                else fixed_data_seed
            ),
        )
        fit_seconds = time.perf_counter() - started
        started = time.perf_counter()
        prediction_sha256 = _prediction_hash(
            dataset, fold["validation_dates"], model,
        )
        records.append({
            "mode": mode, "fit_seconds": fit_seconds,
            "predict_seconds": time.perf_counter() - started,
            "model_sha256": _hash_model(model),
            "tree_structure_sha256": _hash_tree_structure(model),
            "prediction_sha256": prediction_sha256,
        })
    cross_seed_exact = (
        records[0]["tree_structure_sha256"]
        == records[1]["tree_structure_sha256"]
        and records[0]["prediction_sha256"] == records[1]["prediction_sha256"]
    )
    reload_exact = (
        records[1]["model_sha256"] == records[2]["model_sha256"]
        and records[1]["prediction_sha256"] == records[2]["prediction_sha256"]
    )
    exact = cross_seed_exact and reload_exact
    payload = {
        "schema_version": "intraday_ml_lightgbm_binary_cache_real_gate_v2",
        "status": "pass" if exact else "fail",
        "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "fold_id": fold["fold_id"], "training_rows": int(x.shape[0]),
        "feature_count": int(x.shape[1]), "half_life": 20,
        "candidate_id": candidate.candidate_id,
        "model_seed": 20260817,
        "host_threads": GPU_BOOSTER_HOST_THREADS,
        "fixed_data_random_seed": fixed_data_seed,
        "legacy_promotion_data_random_seed": legacy_promotion_data_seed,
        "all_fit_rows_binned": True,
        "cross_seed_tree_structure_and_prediction_bitwise": cross_seed_exact,
        "cross_seed_model_string_equality_required": False,
        "cross_seed_model_string_difference_reason": (
            "the serialized model header records the deliberately changed data_random_seed"
        ),
        "binary_reload_model_and_prediction_bitwise": reload_exact,
        "independent_build_seconds": independent_build_seconds,
        "cache_build_seconds": cache_build_seconds,
        "cache_load_seconds": cache_load_seconds,
        "binary_bytes": binary.stat().st_size,
        "records": records,
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "formal_development_started": False,
        "bridge_final_label_values_opened": False,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0 if exact else 2


if __name__ == "__main__":
    raise SystemExit(main())
