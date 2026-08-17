#!/usr/bin/env python3
"""Real-largest-fold P-spline sufficient-statistic speed/equivalence gate."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np
from threadpoolctl import threadpool_limits


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.bootstrap import paired_one_se
from algobench.ml.development import DevelopmentDataset, _fold_payload, _parse_dates
from algobench.ml.gam import (
    PSPLINE_LINEAR_SYSTEM_RELATIVE_JITTER, PSplineFit, build_pspline_design,
    fit_pspline_gam_backfit, prepare_pspline_backfit_statistics,
)
from algobench.ml.metrics import daily_rankic
from algobench.ml.splits import inner_walk_forward


LAMBDAS = (100.0, 10.0, 1.0, 0.1)


def _reference(prepared, smoothness_lambda: float) -> PSplineFit:
    penalty = np.zeros_like(prepared.gram)
    offset = 0
    for block in prepared.penalties:
        width = block.shape[0]
        penalty[offset:offset + width, offset:offset + width] = block
        offset += width
    system = prepared.gram + prepared.total_weight * smoothness_lambda * penalty
    scale = float(np.trace(system) / system.shape[0])
    stabilized = system + PSPLINE_LINEAR_SYSTEM_RELATIVE_JITTER * scale * np.eye(system.shape[0])
    coefficient = np.linalg.solve(stabilized, prepared.rhs)
    edf = float(np.trace(np.linalg.solve(stabilized, prepared.gram)))
    return PSplineFit(
        prepared.design.transformers, prepared.basis_means,
        tuple(np.split(coefficient, np.cumsum(prepared.design.block_widths)[:-1])),
        prepared.y_mean, edf,
    )


def _rankics(dataset, dates, fit):
    values = []
    predictions = []
    for value in dates:
        day = dataset.day(value)
        score = fit.predict(day.features)
        predictions.append(score)
        if day.data_valid:
            values.append(daily_rankic(
                score[day.evaluation_mask], day.raw_return[day.evaluation_mask],
            ))
    return tuple(values), np.concatenate(predictions)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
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
    x, y, weight, _ = dataset.fit_data(fold["train_dates"], 20)
    phase = {}
    with threadpool_limits(limits=1):
        started = time.perf_counter()
        design = build_pspline_design(x, interior_knots=8)
        phase["design"] = time.perf_counter() - started
        started = time.perf_counter()
        prepared = prepare_pspline_backfit_statistics(
            design, y, weight, row_block_size=50_000,
        )
        phase["statistics_and_path_decomposition"] = time.perf_counter() - started
        started = time.perf_counter()
        optimized = {
            value: fit_pspline_gam_backfit(prepared, smoothness_lambda=value)
            for value in LAMBDAS
        }
        phase["four_lambda_path"] = time.perf_counter() - started
        started = time.perf_counter()
        references = {value: _reference(prepared, value) for value in LAMBDAS}
        phase["four_lambda_direct_reference"] = time.perf_counter() - started
    comparisons = []
    optimized_daily = {}
    reference_daily = {}
    for value in LAMBDAS:
        new = optimized[value]
        reference = references[value]
        new_coefficient = np.concatenate(new.coefficients)
        reference_coefficient = np.concatenate(reference.coefficients)
        new_rankic, new_prediction = _rankics(dataset, fold["validation_dates"], new)
        old_rankic, old_prediction = _rankics(dataset, fold["validation_dates"], reference)
        key = f"lambda={value}"
        optimized_daily[key] = new_rankic
        reference_daily[key] = old_rankic
        comparisons.append({
            "lambda": value,
            "coefficient_max_abs": float(np.max(np.abs(new_coefficient - reference_coefficient))),
            "coefficient_close": bool(np.allclose(new_coefficient, reference_coefficient, atol=1e-8, rtol=1e-7)),
            "prediction_max_abs": float(np.max(np.abs(new_prediction - old_prediction))),
            "prediction_close": bool(np.allclose(new_prediction, old_prediction, atol=1e-10, rtol=1e-8)),
            "daily_rankic_max_abs": float(np.max(np.abs(np.asarray(new_rankic) - old_rankic))),
            "daily_rankic_close": bool(np.allclose(new_rankic, old_rankic, atol=1e-12, rtol=0)),
            "edf_abs_difference": abs(new.effective_degrees_of_freedom - reference.effective_degrees_of_freedom),
        })
    order = list(optimized_daily)
    selected_new = paired_one_se(optimized_daily, order)["acceptance_set"][0]
    selected_reference = paired_one_se(reference_daily, order)["acceptance_set"][0]
    passed = all(
        item["coefficient_close"] and item["prediction_close"]
        and item["daily_rankic_close"] and item["edf_abs_difference"] <= 1e-8
        for item in comparisons
    ) and selected_new == selected_reference
    payload = {
        "schema_version": "intraday_ml_real_pspline_gate_v2",
        "status": "pass" if passed else "fail",
        "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "fold_id": fold["fold_id"],
        "training_rows": int(x.shape[0]),
        "feature_count": int(x.shape[1]),
        "interior_knots": 8,
        "basis_width": int(design.raw_design.shape[1]),
        "phase_seconds": phase,
        "selected_candidate_optimized": selected_new,
        "selected_candidate_reference": selected_reference,
        "comparisons": comparisons,
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "formal_development_started": False,
        "bridge_final_label_values_opened": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
