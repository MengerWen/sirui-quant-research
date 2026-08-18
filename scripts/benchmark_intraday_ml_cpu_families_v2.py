#!/usr/bin/env python3
"""Measure the heaviest real-largest-fold unit for one CPU model family."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np
from threadpoolctl import threadpool_limits
import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.development import (
    DevelopmentDataset, _base_row, _fold_payload,
    _parse_dates, render_predictive_candidates,
)
from algobench.ml.metrics import daily_rankic
from algobench.ml.model_adapters import fit_checkpoint_group_result
from algobench.ml.predictive_tasks_v2 import group_predictive_candidates_v2
from algobench.ml.representations import fit_pcr_ridge_path, fit_weighted_pls_path
from algobench.ml.sparse_execution import execute_sparse_candidates
from algobench.ml.splits import inner_walk_forward


FAMILIES = (
    "adaptive_lasso", "sparse_group_lasso", "pcr_ridge", "weighted_pls",
    "regression_tree", "hist_gbrt",
)


def _complexity(item):
    hp = item.hyperparameters
    if item.family == "adaptive_lasso":
        return (float(hp["gamma"]), -float(hp["lambda_max_fraction"]), -item.half_life)
    if item.family == "sparse_group_lasso":
        return (float(hp["l1_mix"]), -float(hp["lambda_max_fraction"]), -item.half_life)
    if item.family == "pcr_ridge":
        return (int(hp["dimension"]), -float(hp["normalized_lambda"]), -item.half_life)
    if item.family == "weighted_pls":
        return (int(hp["dimension"]), -item.half_life)
    if item.family == "regression_tree":
        return (int(hp["max_depth"]), -float(hp["min_weight_fraction_leaf"]), -item.half_life)
    return (
        int(item.checkpoint or 0),
        int(hp.get("max_leaf_nodes") or 2 ** int(hp.get("max_depth") or 1)),
        int(hp.get("max_depth") or 0), -item.half_life,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--family", choices=FAMILIES, required=True)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest_path = args.dataset_root / "dataset/MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    fold = max(
        (_fold_payload(item) for item in inner_walk_forward(_parse_dates(manifest["development_dates"]))),
        key=lambda item: len(item["train_dates"]),
    )
    dataset = DevelopmentDataset(
        manifest,
        args.dataset_root / "dataset/features_same_day_robust_z_clip10",
        args.dataset_root / "dataset/labels_development",
        shared_weight_cache_root=args.dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=args.dataset_root / ".performance_cache/fits",
    )
    started = time.perf_counter()
    table = yaml.safe_load(args.candidate_table.read_text(encoding="utf-8"))
    candidates = render_predictive_candidates(
        table, (args.family,), feature_hash=manifest["feature_inventory_logical_hash"],
    )
    heaviest = max(candidates, key=_complexity)
    x, y, weight, row_dates = dataset.fit_data(
        fold["train_dates"], heaviest.half_life,
    )
    assembly = time.perf_counter() - started
    group = next(
        group for group in group_predictive_candidates_v2(candidates)
        if heaviest in group
    )
    # Measure the exact production cache-sharing unit, not one artificially
    # isolated candidate.  Sparse/PCR/PLS tasks solve a full shared path.
    group = tuple(group)
    started = time.perf_counter()
    with threadpool_limits(limits=1):
        if args.family in {"adaptive_lasso", "sparse_group_lasso"}:
            sparse = execute_sparse_candidates(
                f"performance:{fold['fold_id']}:H{heaviest.half_life}",
                group, x, y, {heaviest.half_life: weight},
                groups=tuple(
                    np.asarray(item, dtype=np.int64)
                    for item in np.array_split(np.arange(x.shape[1]), [47, 51, 79, 91])
                ),
                attempt_lambda_warm_start=True,
            )
            failed = tuple(item for item in sparse.outcomes if not item.succeeded)
            if failed:
                raise RuntimeError(f"sparse production path failed: {failed[0].error}")
            predictors = {
                item.candidate_id: item.predictor for item in sparse.outcomes
            }
            failures = ()
        elif args.family == "pcr_ridge":
            path = fit_pcr_ridge_path(
                x, y, weight,
                dimensions=tuple(
                    int(item.hyperparameters["dimension"]) for item in group
                ),
                normalized_lambdas=tuple(
                    float(item.hyperparameters["normalized_lambda"]) for item in group
                ),
            )
            predictors = {
                item.candidate_id: path[
                    int(item.hyperparameters["dimension"]),
                    float(item.hyperparameters["normalized_lambda"]),
                ]
                for item in group
            }
            failures = ()
        elif args.family == "weighted_pls":
            path = fit_weighted_pls_path(
                x, y, weight,
                dimensions=tuple(
                    int(item.hyperparameters["dimension"]) for item in group
                ),
            )
            predictors = {
                item.candidate_id: path[
                    int(item.hyperparameters["dimension"])
                ]
                for item in group
            }
            failures = ()
        else:
            result = fit_checkpoint_group_result(
                group, x, y, weight, row_dates=row_dates,
                seed=20260804, frozen_base_row=_base_row(table, heaviest),
                fit_context_id=f"performance:{fold['fold_id']}",
                ae_device="cpu", booster_device="cpu",
                ae_representation_cache={}, pca_representation_cache={},
                pspline_design_cache={}, sparse_precompute_cache={},
                pspline_gram_row_block_size=50_000,
            )
            predictors = result.predictors
            failures = result.failures
    fit_seconds = time.perf_counter() - started
    if failures or heaviest.candidate_id not in predictors:
        raise RuntimeError(
            "; ".join(item.error for item in failures) or "heaviest predictor missing"
        )
    predictor = predictors[heaviest.candidate_id]
    rankics = []
    started = time.perf_counter()
    for value in fold["validation_dates"]:
        day = dataset.day(value)
        score = predictor.predict(day.features)
        if day.data_valid:
            rankics.append(daily_rankic(
                score[day.evaluation_mask], day.raw_return[day.evaluation_mask],
            ))
    predict_seconds = time.perf_counter() - started
    payload = {
        "schema_version": "intraday_ml_real_cpu_family_unit_cost_v2",
        "status": "pass",
        "family": args.family,
        "backend": "cpu",
        "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "fold_id": fold["fold_id"],
        "training_rows": int(x.shape[0]),
        "feature_count": int(x.shape[1]),
        "candidate_id": heaviest.candidate_id,
        "base_id": heaviest.base_id,
        "half_life_H": heaviest.half_life,
        "checkpoint_group_candidate_count": len(group),
        "phase_seconds": {
            "assembly": assembly, "fit": fit_seconds, "validation_prediction_and_evaluation": predict_seconds,
        },
        "mean_daily_rankic": float(np.mean(rankics)),
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "formal_development_started": False,
        "bridge_final_label_values_opened": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
