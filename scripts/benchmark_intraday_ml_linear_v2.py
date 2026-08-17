#!/usr/bin/env python3
"""Benchmark and verify sufficient-statistic linear paths on the largest real fold."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np
from sklearn.linear_model import enet_path
from threadpoolctl import threadpool_limits


REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_SRC = REPO_ROOT / "因子/algobench/src"
if str(PACKAGE_SRC) not in sys.path:
    sys.path.insert(0, str(PACKAGE_SRC))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.bootstrap import paired_one_se
from algobench.ml.contracts import ContractError
from algobench.ml.development import DevelopmentDataset, _fold_payload, _parse_dates
from algobench.ml.linear_models import (
    COEFFICIENT_ZERO_ATOL,
    ELASTIC_FRACTIONS,
    ELASTIC_L1_RATIOS,
    LASSO_FRACTIONS,
    RIDGE_LAMBDAS,
    CoordinateDescentPrecompute,
    fit_coordinate_descent_path_candidates,
    fit_weighted_ridge_path_from_statistics,
    prepare_weighted_sufficient_statistics,
    weighted_lambda_max_from_statistics,
)
from algobench.ml.metrics import daily_rankic
from algobench.ml.splits import inner_walk_forward
from algobench.ml.weights import HALF_LIVES


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def _timed(function):
    started = time.perf_counter()
    value = function()
    return value, time.perf_counter() - started


def _reference_path(
    x: np.ndarray,
    y: np.ndarray,
    weight: np.ndarray,
    *,
    alphas: tuple[float, ...],
    l1_ratio: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    x_mean = np.average(x, axis=0, weights=weight)
    y_mean = float(np.average(y, weights=weight))
    factor = np.sqrt(x.shape[0] * weight / weight.sum())
    transformed_x = np.asfortranarray((x - x_mean) * factor[:, None])
    transformed_y = (y - y_mean) * factor
    # sklearn's public precompute/Xy interface takes the unnormalised Gram and
    # cross product.  Its coordinate-descent kernel applies the 1/n objective
    # scaling internally together with alpha * n_samples.
    gram = transformed_x.T @ transformed_x
    xy = transformed_x.T @ transformed_y
    observed_alphas, coefficient, dual_gap, _ = enet_path(
        transformed_x,
        transformed_y,
        l1_ratio=l1_ratio,
        alphas=np.asarray(alphas, dtype=np.float64),
        precompute=gram,
        Xy=xy,
        copy_X=False,
        coef_init=None,
        tol=1.0e-8,
        max_iter=20_000_000,
        return_n_iter=True,
        check_input=False,
    )
    if not np.array_equal(observed_alphas, np.asarray(alphas, dtype=np.float64)):
        raise RuntimeError("reference path alpha order differs")
    intercept = y_mean - x_mean @ coefficient
    return coefficient, intercept, np.asarray(dual_gap)


def _daily_values(dataset: DevelopmentDataset, dates: list[str], coefficients, intercepts):
    values = [[] for _ in range(coefficients.shape[1])]
    for value in dates:
        day = dataset.day(value)
        if not day.data_valid:
            continue
        scores = day.features[day.evaluation_mask] @ coefficients + intercepts[None, :]
        observed = day.raw_return[day.evaluation_mask]
        for index in range(scores.shape[1]):
            try:
                values[index].append(daily_rankic(scores[:, index], observed))
            except ContractError as exc:
                if "constant candidate score" not in str(exc):
                    raise
                values[index].append(float("nan"))
    return tuple(tuple(item) for item in values)


def main() -> int:
    args = parse_args()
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
    phase_seconds: dict[str, float] = {}
    first_h = HALF_LIVES[0]
    (x, y, _, row_dates), assembly_seconds = _timed(
        lambda: dataset.fit_data(fold["train_dates"], first_h)
    )
    phase_seconds["assembly"] = assembly_seconds
    all_daily_new: dict[str, list[float]] = {}
    all_daily_reference: dict[str, list[float]] = {}
    comparisons: list[dict[str, object]] = []
    unit_seconds: dict[str, float] = {}
    with threadpool_limits(limits=1):
        for half_life in HALF_LIVES:
            current_x, current_y, weight, current_dates = dataset.fit_data(
                fold["train_dates"], half_life,
            )
            if current_x.shape != x.shape or current_y.shape != y.shape:
                raise RuntimeError("real max-fold arrays differ by half life")
            (stats, statistics_seconds) = _timed(
                lambda: prepare_weighted_sufficient_statistics(current_x, current_y, weight)
            )
            phase_seconds[f"statistics_H{half_life}"] = statistics_seconds
            ridge, ridge_seconds = _timed(
                lambda: fit_weighted_ridge_path_from_statistics(stats)
            )
            unit_seconds["raw_ridge"] = max(unit_seconds.get("raw_ridge", 0.0), ridge_seconds)
            path_specs = [("raw_lasso", 1.0, LASSO_FRACTIONS)] + [
                ("raw_elastic_net", ratio, ELASTIC_FRACTIONS)
                for ratio in ELASTIC_L1_RATIOS
            ]
            for family, ratio, fractions in path_specs:
                lambda_max = weighted_lambda_max_from_statistics(stats, l1_ratio=ratio)
                precomputed = CoordinateDescentPrecompute(lambda_max, stats)
                (new_result, solve_seconds) = _timed(
                    lambda family=family, ratio=ratio, fractions=fractions, precomputed=precomputed:
                    fit_coordinate_descent_path_candidates(
                        current_x,
                        current_y,
                        weight,
                        family=family,
                        fractions=fractions,
                        l1_ratio=ratio,
                        precomputed=precomputed,
                    )
                )
                if new_result.failures:
                    raise RuntimeError(new_result.failures[0].error)
                unit_seconds[family] = max(unit_seconds.get(family, 0.0), solve_seconds)
                alphas = tuple(lambda_max * fraction for fraction in fractions)
                (reference, reference_seconds) = _timed(
                    lambda alphas=alphas, ratio=ratio: _reference_path(
                        current_x, current_y, weight, alphas=alphas, l1_ratio=ratio,
                    )
                )
                reference_coefficient, reference_intercept, reference_gap = reference
                new_fits = [fit for _, fit in new_result.fits]
                new_coefficient = np.column_stack([fit.coefficient for fit in new_fits])
                new_intercept = np.asarray([fit.intercept for fit in new_fits])
                new_daily = _daily_values(
                    dataset, fold["validation_dates"], new_coefficient, new_intercept,
                )
                reference_daily = _daily_values(
                    dataset, fold["validation_dates"], reference_coefficient, reference_intercept,
                )
                for index, fraction in enumerate(fractions):
                    candidate_id = f"{family}:H{half_life}:rho{ratio}:fraction{fraction}"
                    if family != "raw_lasso" or fraction != 1.0:
                        all_daily_new[candidate_id] = list(new_daily[index])
                        all_daily_reference[candidate_id] = list(reference_daily[index])
                    coefficient_close = np.allclose(
                        new_coefficient[:, index], reference_coefficient[:, index],
                        atol=1.0e-10, rtol=1.0e-8,
                    )
                    support_equal = np.array_equal(
                        np.abs(new_coefficient[:, index]) > COEFFICIENT_ZERO_ATOL,
                        np.abs(reference_coefficient[:, index]) > COEFFICIENT_ZERO_ATOL,
                    )
                    prediction_close = all(
                        (np.isnan(left) and np.isnan(right))
                        or abs(left - right) <= 1.0e-12
                        for left, right in zip(new_daily[index], reference_daily[index], strict=True)
                    )
                    comparisons.append({
                        "candidate_id": candidate_id,
                        "coefficient_max_abs": float(np.max(np.abs(
                            new_coefficient[:, index] - reference_coefficient[:, index]
                        ))),
                        "coefficient_close": bool(coefficient_close),
                        "nonzero_support_equal": bool(support_equal),
                        "daily_rankic_close": bool(prediction_close),
                        "new_per_sample_dual_gap": new_fits[index].dual_gap,
                        "reference_per_sample_dual_gap": float(reference_gap[index]),
                        "new_nonzero_count": int(np.count_nonzero(new_coefficient[:, index])),
                        "reference_nonzero_count": int(np.count_nonzero(reference_coefficient[:, index])),
                        "new_finite_daily_count": int(np.isfinite(new_daily[index]).sum()),
                        "reference_finite_daily_count": int(np.isfinite(reference_daily[index]).sum()),
                    })
                phase_seconds[
                    f"reference_design_{family}_rho{ratio}_H{half_life}"
                ] = reference_seconds
            phase_seconds[f"ridge_H{half_life}"] = ridge_seconds
    eligible_new = {
        key for key, value in all_daily_new.items() if np.isfinite(value).all()
    }
    eligible_reference = {
        key for key, value in all_daily_reference.items() if np.isfinite(value).all()
    }
    candidate_order = [key for key in all_daily_new if key in eligible_new & eligible_reference]
    selected_new = None
    selected_reference = None
    if candidate_order:
        selected_new = paired_one_se(
            {key: all_daily_new[key] for key in candidate_order}, candidate_order,
        )["acceptance_set"][0]
        selected_reference = paired_one_se(
            {key: all_daily_reference[key] for key in candidate_order}, candidate_order,
        )["acceptance_set"][0]
    result = {
        "schema_version": "intraday_ml_real_linear_performance_v2",
        "status": "pass" if (
            all(item["coefficient_close"] for item in comparisons)
            and all(item["nonzero_support_equal"] for item in comparisons)
            and all(item["daily_rankic_close"] for item in comparisons)
            and eligible_new == eligible_reference
            and bool(candidate_order)
            and selected_new == selected_reference
        ) else "fail",
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "synthetic_or_sampled_data_used": False,
        "fold_id": fold["fold_id"],
        "training_date_count": len(fold["train_dates"]),
        "training_rows": int(x.shape[0]),
        "feature_count": int(x.shape[1]),
        "validation_date_count": len(fold["validation_dates"]),
        "half_lives": list(HALF_LIVES),
        "phase_seconds": phase_seconds,
        "heaviest_unit_seconds": unit_seconds,
        "selected_candidate_new": selected_new,
        "selected_candidate_reference": selected_reference,
        "eligible_candidate_ids_new": sorted(eligible_new),
        "eligible_candidate_ids_reference": sorted(eligible_reference),
        "comparisons": comparisons,
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "formal_development_started": False,
        "bridge_final_label_values_opened": False,
    }
    atomic_write_json(args.output, result)
    print(json.dumps({key: result[key] for key in (
        "status", "training_rows", "feature_count", "heaviest_unit_seconds",
        "selected_candidate_new", "selected_candidate_reference", "peak_rss_bytes",
    )}, sort_keys=True))
    return 0 if result["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
