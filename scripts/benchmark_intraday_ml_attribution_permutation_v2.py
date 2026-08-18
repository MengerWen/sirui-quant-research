#!/usr/bin/env python3
"""Benchmark exact formal attribution permutation on the largest real outer fold."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import gc
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits
import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import logical_hash
from algobench.ml.attribution import (
    TREE_SHAP_FEATURE_PERTURBATION,
    _mean_daily_rankic,
    _mean_daily_rankic_lofo,
    _ensemble_additive_component_scores,
    _ensemble_affine_coefficient,
    _subset_sufficient_statistics,
    date_balanced_attribution_sample,
    tree_shap_importance,
    within_date_permutation, within_date_permutation_reuse,
)
from algobench.ml.development import (
    DevelopmentDataset, _base_row, render_predictive_candidates,
)
from algobench.ml.model_adapters import fit_checkpoint_group
from algobench.ml.linear_models import (
    fit_coordinate_descent_path, fit_weighted_ridge_from_statistics,
    prepare_coordinate_descent, prepare_weighted_sufficient_statistics,
)
from algobench.ml.structural import (
    equal_date_structural_weights, weighted_correlation_clusters,
)


def _formal_metadata_groups(
    feature_metadata: list[dict[str, object]],
) -> dict[str, list[int]]:
    groups: dict[str, list[int]] = {}
    for index, row in enumerate(feature_metadata):
        for field in (
            "kind", "logical_factor_id", "source_scorer",
            "source_specification_id",
        ):
            value = row.get(field)
            if value is not None:
                groups.setdefault(f"{field}:{value}", []).append(index)
        if row.get("kind") == "algorithm_purpose":
            logical = str(row.get("logical_factor_id", ""))
            purpose = (
                logical.split("_", 1)[1].split("_", 1)[0]
                if "_" in logical else logical
            )
            groups.setdefault(f"purpose_family:{purpose}", []).append(index)
    return groups


def _numeric_frame_equal(left: pd.DataFrame, right: pd.DataFrame) -> bool:
    identity = ["group_id", "column_count", "repeats"]
    values = [
        "delta_mean_daily_rankic", "delta_p025", "delta_p975",
        "sign_stability",
    ]
    return left[identity].equals(right[identity]) and bool(np.allclose(
        left[values].to_numpy(), right[values].to_numpy(),
        rtol=0.0, atol=1e-15,
    ))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
    parser.add_argument(
        "--family", choices=(
            "raw_ridge", "raw_lasso", "raw_elastic_net",
            "adaptive_lasso", "sparse_group_lasso", "pcr_ridge",
            "weighted_pls", "regression_tree", "pspline_gam",
            "ae_ridge", "raw_plus_ae_ridge", "hist_gbrt",
            "lightgbm", "xgboost",
        ),
        required=True,
    )
    parser.add_argument("--include-formal-group-inventory", action="store_true")
    parser.add_argument("--include-formal-lofo", action="store_true")
    parser.add_argument(
        "--formal-lofo-only", action="store_true",
        help=(
            "Measure only the formal LOFO unit; skip the separately gated "
            "3,811-call legacy permutation reference."
        ),
    )
    parser.add_argument(
        "--skip-permutation-equivalence", action="store_true",
        help="Skip the separately gated legacy permutation reference.",
    )
    parser.add_argument(
        "--correlation-clusters", type=Path,
        help="Frozen TRAIN_ONLY_CORRELATION_CLUSTERS.json from structural diagnosis.",
    )
    parser.add_argument(
        "--base-id",
        help=(
            "Optional registered base ID for a frozen promoted-set cost gate; "
            "the default remains the conservative family-heavy base."
        ),
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--include-shap", action="store_true")
    parser.add_argument("--cpu-prediction-workers", type=int, default=1)
    parser.add_argument("--compare-serial-prediction-workers", action="store_true")
    parser.add_argument(
        "--parallel-lofo-seeds", action="store_true",
        help="Fit the three formal booster seeds concurrently within one GPU task.",
    )
    parser.add_argument(
        "--parallel-ensemble-predictions", action="store_true",
        help="Predict the formal GPU ensemble members concurrently.",
    )
    parser.add_argument(
        "--formal-ensemble", action="store_true",
        help="Measure the exact three-seed attribution ensemble prediction path.",
    )
    parser.add_argument(
        "--shap-feature-perturbation",
        choices=("interventional", "tree_path_dependent"),
        default=TREE_SHAP_FEATURE_PERTURBATION,
    )
    args = parser.parse_args()
    skip_permutation_equivalence = (
        args.formal_lofo_only or args.skip_permutation_equivalence
    )
    if args.formal_lofo_only and (
        not args.include_formal_lofo or args.correlation_clusters is None
    ):
        raise RuntimeError(
            "formal LOFO-only measurement requires LOFO and frozen clusters"
        )
    if args.skip_permutation_equivalence and not (
        args.include_formal_lofo or args.include_formal_group_inventory
    ):
        raise RuntimeError("skipped permutation gate has no formal work to measure")

    manifest_path = args.dataset_root / "dataset/MANIFEST.json"
    folds_path = args.dataset_root / "NESTED_FOLDS.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    folds = json.loads(folds_path.read_text(encoding="utf-8"))
    outer = max(
        folds["outer_folds"], key=lambda row: len(row["train_dates"]),
    )
    dataset = DevelopmentDataset(
        manifest,
        args.dataset_root / "dataset/features_same_day_robust_z_clip10",
        args.dataset_root / "dataset/labels_development",
        shared_weight_cache_root=args.dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=args.dataset_root / ".performance_cache/fits",
    )
    table = yaml.safe_load(args.candidate_table.read_text(encoding="utf-8"))
    candidates = tuple(
        item for item in render_predictive_candidates(
            table, (args.family,),
            feature_hash=manifest["feature_inventory_logical_hash"],
        )
        if item.half_life == 20
    )
    # L01 is the slowest LightGBM coarse fit but is constant on the frozen
    # outer-06 attribution sample, so it cannot become an OOF champion or
    # trigger LOFO. L10 is the next-slowest registered full-fold base.
    heaviest_gpu_base = args.base_id or {
        "xgboost": "X16", "lightgbm": "L10",
    }.get(args.family)
    candidate = max(
        (
            item for item in candidates
            if heaviest_gpu_base is None or item.base_id == heaviest_gpu_base
        ),
        key=lambda item: (
            -1 if item.checkpoint is None else int(item.checkpoint), item.order
        ),
    )
    x_train, y_train, weight, row_dates = dataset.fit_data(
        outer["train_dates"], candidate.half_life,
    )
    fit_started = time.perf_counter()
    formal_seeds = (
        (20260804, 20260817, 20260831)
        if args.formal_ensemble else (20260804,)
    )
    models = []
    shared_booster_cache: dict[tuple[object, ...], object] = {}
    for seed in formal_seeds:
        models.append(fit_checkpoint_group(
            (candidate,), x_train, y_train, weight, row_dates=row_dates,
            seed=seed, frozen_base_row=_base_row(table, candidate),
            fit_context_id=f"attribution_permutation_gate:{args.family}",
            booster_matrix_cache=shared_booster_cache,
            booster_matrix_cache_root=(
                args.dataset_root / ".performance_cache/booster_matrices"
            ),
            ae_device=(
                "cuda:0" if args.family in {
                    "ae_ridge", "raw_plus_ae_ridge",
                } else "cpu"
            ),
            booster_device=(
                "cuda" if args.family in {"lightgbm", "xgboost"} else "cpu"
            ),
            inputs_prevalidated=True,
        )[candidate.candidate_id])
    model = models[0]
    fit_seconds = time.perf_counter() - fit_started

    rows = []
    for value in outer["validation_dates"]:
        day = dataset.day(value)
        mask = day.evaluation_mask
        rows.extend(zip(
            np.repeat(value, int(mask.sum())), day.codes[mask],
            day.features[mask], day.raw_return[mask], strict=True,
        ))
    keys = [(str(value), str(code)) for value, code, _, _ in rows]
    selected = date_balanced_attribution_sample(keys)
    x = np.asarray([rows[index][2] for index in selected], dtype=np.float64)
    y = np.asarray([rows[index][3] for index in selected], dtype=np.float64)
    dates = np.asarray([rows[index][0] for index in selected], dtype=str)
    groups = {
        name: [index] for index, name in enumerate(manifest["feature_ids"])
    }
    ensemble_executor = (
        ThreadPoolExecutor(max_workers=len(models))
        if args.parallel_ensemble_predictions and len(models) > 1 else None
    )

    def predict_with_workers(values, workers):
        if args.family == "hist_gbrt":
            with threadpool_limits(limits=workers, user_api="openmp"):
                return np.mean(
                    [item.predict(values) for item in models], axis=0,
                )
        predictions = (
            list(ensemble_executor.map(lambda item: item.predict(values), models))
            if ensemble_executor is not None
            else [item.predict(values) for item in models]
        )
        return np.mean(predictions, axis=0)

    predict = lambda values: predict_with_workers(
        values, args.cpu_prediction_workers,
    )
    reference_seconds = 0.0
    optimized_seconds = 0.0
    coefficient = None
    additive_component_scores = None
    equivalent: bool | None = None
    if not skip_permutation_equivalence:
        reference_started = time.perf_counter()
        reference = within_date_permutation(
            predict, x, y, dates, groups, repeats=30,
            prediction_batch_repeats=1,
        )
        reference_seconds = time.perf_counter() - reference_started
        coefficient = _ensemble_affine_coefficient(
            models, feature_count=x.shape[1],
        )
        additive_component_scores = _ensemble_additive_component_scores(
            models, x,
        )
        optimized_started = time.perf_counter()
        optimized = within_date_permutation(
            predict, x, y, dates, groups, repeats=30,
            affine_coefficient=coefficient,
            additive_component_scores=additive_component_scores,
            prediction_batch_repeats=30,
        )
        optimized_seconds = time.perf_counter() - optimized_started
        equivalent = _numeric_frame_equal(reference, optimized)
    formal_group_seconds = 0.0
    formal_group_label_count = 0
    formal_group_canonical_count = 0
    formal_group_prediction_calls = 0
    formal_group_logical_hash = None
    serial_worker_equivalence = None
    serial_worker_seconds = 0.0
    clusters: dict[str, list[int]] = {}
    correlation_clusters_sha256 = None
    if args.include_formal_group_inventory or args.include_formal_lofo:
        if args.correlation_clusters is not None:
            frozen_clusters = json.loads(
                args.correlation_clusters.read_text(encoding="utf-8")
            )
            if frozen_clusters.get("schema_version") != (
                "intraday_ml_train_only_correlation_clusters_v1"
            ):
                raise RuntimeError("frozen correlation-cluster schema differs")
            raw_clusters = frozen_clusters.get("folds", {}).get(outer["fold_id"])
            if not isinstance(raw_clusters, dict) or not raw_clusters:
                raise RuntimeError("largest outer-fold clusters are absent")
            clusters = {
                str(name): [int(value) for value in values]
                for name, values in raw_clusters.items()
            }
            correlation_clusters_sha256 = sha256_file(
                args.correlation_clusters
            )
        else:
            date_values, date_codes = np.unique(
                np.asarray(row_dates, dtype=str), return_inverse=True,
            )
            if len(date_values) != len(outer["train_dates"]):
                raise RuntimeError("formal attribution training-date coverage differs")
            clusters = weighted_correlation_clusters(
                x_train, equal_date_structural_weights(date_codes),
            )
    if args.include_formal_group_inventory:
        if coefficient is None:
            coefficient = _ensemble_affine_coefficient(
                models, feature_count=x.shape[1],
            )
        if additive_component_scores is None:
            additive_component_scores = _ensemble_additive_component_scores(
                models, x,
            )
        layer_groups = {
            "L1": list(range(0, 47)), "L2": list(range(47, 51)),
            "L3": list(range(51, 79)), "L4": list(range(79, 91)),
            "L5": list(range(91, 127)),
        }
        additional = {
            **_formal_metadata_groups(manifest["feature_metadata"]),
            **{
                f"cluster:{name}": list(values)
                for name, values in clusters.items() if len(values) >= 2
            },
        }
        calls = 0

        def counted_predict(values):
            nonlocal calls
            calls += 1
            return predict(values)

        formal_started = time.perf_counter()
        formal = within_date_permutation_reuse(
            counted_predict, x, y, dates,
            requests={
                "single_factor": (groups, 30),
                "layer": (layer_groups, 100),
                "metadata_or_train_only_cluster": (additional, 100),
            },
            affine_coefficient=coefficient,
            additive_component_scores=additive_component_scores,
            prediction_workers=1,
        )
        formal_group_seconds = time.perf_counter() - formal_started
        formal_group_prediction_calls = calls
        formal_group_logical_hash = logical_hash({
            name: frame.to_dict(orient="records")
            for name, frame in formal.items()
        })
        if (
            args.compare_serial_prediction_workers
            and args.cpu_prediction_workers != 1
        ):
            serial_started = time.perf_counter()
            serial = within_date_permutation_reuse(
                lambda values: predict_with_workers(values, 1), x, y, dates,
                requests={
                    "single_factor": (groups, 30),
                    "layer": (layer_groups, 100),
                    "metadata_or_train_only_cluster": (additional, 100),
                },
                affine_coefficient=coefficient,
                additive_component_scores=additive_component_scores,
                prediction_workers=1,
            )
            serial_worker_seconds = time.perf_counter() - serial_started
            serial_worker_equivalence = all(
                _numeric_frame_equal(formal[name], serial[name])
                for name in formal
            )
        formal_group_label_count = sum(len(frame) for frame in formal.values())
        formal_group_canonical_count = len({
            tuple(sorted(int(value) for value in columns))
            for request in (groups, layer_groups, additional)
            for columns in request.values()
        })
    lofo_seconds = 0.0
    lofo_group_seconds: dict[str, float] = {}
    lofo_deltas: dict[str, float] = {}
    lofo_group_count = 0
    lofo_fit_count = 0
    lofo_rankic_finite = True
    lofo_constant_prediction_days = 0
    if args.include_formal_lofo:
        layer_lofo = {
            "layer:L1": list(range(0, 47)),
            "layer:L2": list(range(47, 51)),
            "layer:L3": list(range(51, 79)),
            "layer:L4": list(range(79, 91)),
            "layer:L5": list(range(91, 127)),
        }
        if args.family == "raw_ridge":
            lofo_groups = {
                **{
                    f"factor:{name}": [index]
                    for index, name in enumerate(manifest["feature_ids"])
                },
                **layer_lofo,
                **{
                    f"cluster:{name}": list(values)
                    for name, values in clusters.items() if len(values) >= 2
                },
            }
        elif args.family == "raw_elastic_net":
            lofo_groups = layer_lofo
        elif args.family in {"lightgbm", "xgboost"}:
            lofo_groups = {
                **layer_lofo,
                **{
                    f"cluster:{name}": list(values)
                    for name, values in clusters.items() if len(values) >= 2
                },
            }
        else:
            raise RuntimeError("formal LOFO benchmark family is unsupported")
        full_statistics = (
            prepare_weighted_sufficient_statistics(x_train, y_train, weight)
            if args.family in {"raw_ridge", "raw_elastic_net"}
            else None
        )
        baseline_rankic = _mean_daily_rankic(
            np.asarray(predict(x)), y, dates,
        )
        lofo_started = time.perf_counter()
        for group_id, columns in lofo_groups.items():
            group_started = time.perf_counter()
            keep = np.setdiff1d(
                np.arange(x_train.shape[1]),
                np.asarray(columns, dtype=np.int64),
            )
            reduced_x = None
            predictors = []
            cache: dict[tuple[object, ...], object] = {}
            if full_statistics is not None:
                subset = _subset_sufficient_statistics(full_statistics, keep)
                if args.family == "raw_ridge":
                    predictors.append(fit_weighted_ridge_from_statistics(
                        subset,
                        normalized_lambda=float(
                            candidate.hyperparameters["normalized_lambda"]
                        ),
                    ))
                else:
                    ratio = float(candidate.hyperparameters["l1_ratio"])
                    fraction = float(
                        candidate.hyperparameters["lambda_max_fraction"]
                    )
                    prepared = prepare_coordinate_descent(
                        np.empty((0, len(keep))), np.empty(0), np.empty(0),
                        l1_ratio=ratio, statistics=subset,
                    )
                    placeholder = np.broadcast_to(
                        np.zeros((1, len(keep)), dtype=np.float64),
                        (subset.row_count, len(keep)),
                    )
                    predictors.append(fit_coordinate_descent_path(
                        placeholder, y_train, weight,
                        family="raw_elastic_net", fractions=(fraction,),
                        l1_ratio=ratio, precomputed=prepared,
                    )[0])
                lofo_fit_count += 1
            else:
                reduced_x = np.ascontiguousarray(x_train[:, keep])
                def fit_seed(seed: int):
                    fitted_group = fit_checkpoint_group(
                        (candidate,), reduced_x, y_train, weight,
                        row_dates=row_dates, seed=seed,
                        frozen_base_row=_base_row(table, candidate),
                        fit_context_id=(
                            f"attribution_lofo_gate:{args.family}:{group_id}"
                        ),
                        booster_matrix_cache=(
                            {} if args.parallel_lofo_seeds else cache
                        ),
                        booster_device="cuda", inputs_prevalidated=True,
                    )
                    return fitted_group[candidate.candidate_id]

                seeds = (20260804, 20260817, 20260831)
                if args.parallel_lofo_seeds:
                    with ThreadPoolExecutor(max_workers=3) as executor:
                        predictors.extend(executor.map(fit_seed, seeds))
                else:
                    predictors.extend(fit_seed(seed) for seed in seeds)
                lofo_fit_count += len(seeds)
            score = np.mean(
                [fitted.predict(x[:, keep]) for fitted in predictors], axis=0,
            )
            lofo_mean, constant_days = _mean_daily_rankic_lofo(
                score, y, dates,
            )
            lofo_constant_prediction_days += constant_days
            delta = baseline_rankic - lofo_mean
            lofo_deltas[str(group_id)] = float(delta)
            lofo_rankic_finite = lofo_rankic_finite and bool(np.isfinite(delta))
            lofo_group_seconds[group_id] = time.perf_counter() - group_started
            del score, predictors, cache
            if reduced_x is not None:
                del reduced_x
            gc.collect()
        lofo_seconds = time.perf_counter() - lofo_started
        lofo_group_count = len(lofo_groups)
    shap_seconds = 0.0
    shap_values = None
    if args.include_shap:
        if args.family == "raw_ridge":
            raise RuntimeError("SHAP gate requires a tree family")
        shap_started = time.perf_counter()
        shap_rows = [tree_shap_importance(
            item, x, manifest["feature_ids"],
            keys=[keys[index] for index in selected],
            feature_perturbation=args.shap_feature_perturbation,
        ) for item in models]
        shap_values = {
            name: float(np.mean([row[name] for row in shap_rows]))
            for name in manifest["feature_ids"]
        }
        shap_seconds = time.perf_counter() - shap_started
    if ensemble_executor is not None:
        ensemble_executor.shutdown(wait=True)
    payload = {
        "schema_version": "intraday_ml_real_attribution_permutation_gate_v2",
        "status": (
            "pass" if (
                equivalent is not False
                and lofo_rankic_finite
                and serial_worker_equivalence is not False
            ) else "failed"
        ),
        "synthetic_data_used": False,
        "synthetic_or_sampled_data_used": False,
        "performance_only_row_sampling_used": False,
        "formal_attribution_date_balanced_sample_contract_used": True,
        "all_training_rows_used": True,
        "training_rows": len(x_train), "feature_count": x_train.shape[1],
        "outer_fold_id": outer["fold_id"],
        "train_date_count": len(outer["train_dates"]),
        "validation_date_count": len(outer["validation_dates"]),
        "attribution_sample_rows": len(x),
        "family": args.family, "candidate_id": candidate.candidate_id,
        "formal_seed_count": len(formal_seeds),
        "formal_ensemble_prediction_workers": (
            len(models) if args.parallel_ensemble_predictions else 1
        ),
        "formal_seed_values": list(formal_seeds),
        "candidate_order": candidate.order,
        "half_life_H": candidate.half_life,
        "fit_seconds": fit_seconds,
        "permutation_equivalence_measured": not skip_permutation_equivalence,
        "reference_prediction_calls": 0 if skip_permutation_equivalence else 1 + 127 * 30,
        "optimized_prediction_calls": (
            0 if skip_permutation_equivalence else (
                1 if coefficient is not None else 1 + 127
            )
        ),
        "reference_seconds": reference_seconds,
        "optimized_seconds": optimized_seconds,
        "speedup": (
            None if skip_permutation_equivalence
            else reference_seconds / optimized_seconds
        ),
        "formal_group_inventory_measured": args.include_formal_group_inventory,
        "formal_group_seconds": formal_group_seconds,
        "formal_group_output_label_count": formal_group_label_count,
        "formal_group_canonical_intervention_count": formal_group_canonical_count,
        "formal_group_prediction_calls": formal_group_prediction_calls,
        "formal_group_prediction_workers": args.cpu_prediction_workers,
        "formal_group_logical_hash": formal_group_logical_hash,
        "serial_prediction_workers_compared": (
            args.compare_serial_prediction_workers
            and args.cpu_prediction_workers != 1
        ),
        "serial_prediction_workers_seconds": serial_worker_seconds,
        "serial_parallel_prediction_statistics_equal_atol_1e_15": (
            serial_worker_equivalence
        ),
        "formal_lofo_measured": args.include_formal_lofo,
        "formal_lofo_seconds": lofo_seconds,
        "formal_lofo_delta_logical_hash": (
            logical_hash(lofo_deltas) if lofo_deltas else None
        ),
        "formal_lofo_seed_fit_workers": (
            3 if args.parallel_lofo_seeds and args.family in {"lightgbm", "xgboost"}
            else 1
        ),
        "formal_lofo_group_seconds": lofo_group_seconds,
        "formal_lofo_group_count": lofo_group_count,
        "formal_lofo_fit_count": lofo_fit_count,
        "formal_lofo_rankic_finite": lofo_rankic_finite,
        "formal_lofo_constant_prediction_day_count": (
            lofo_constant_prediction_days
        ),
        "correlation_clusters_sha256": correlation_clusters_sha256,
        "shap_required": args.include_shap,
        "shap_feature_perturbation": args.shap_feature_perturbation,
        "shap_seconds": shap_seconds,
        "shap_feature_count": 0 if shap_values is None else len(shap_values),
        "coefficient_fast_path": coefficient is not None,
        "additive_component_fast_path": additive_component_scores is not None,
        "permutation_statistics_equal_atol_1e_15": equivalent,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "fold_inventory_sha256": sha256_file(folds_path),
        "candidate_table_sha256": sha256_file(args.candidate_table),
        "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0 if payload["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
