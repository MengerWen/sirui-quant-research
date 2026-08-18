#!/usr/bin/env python3
"""Gate canonical CUDA full-batch AE order on the largest frozen real fold."""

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
from algobench.ml.autoencoders import _fit_autoencoder_impl
from algobench.ml.bootstrap import paired_one_se
from algobench.ml.development import (
    DevelopmentDataset, _fold_payload, _parse_dates,
    render_predictive_candidates,
)
from algobench.ml.linear_models import fit_weighted_ridge_from_statistics
from algobench.ml.metrics import average_rank, daily_rankic_columns_against_ranked_returns
from algobench.ml.predictive_execution_v2 import _prepare_ae_cuda_statistics
from algobench.ml.splits import inner_walk_forward


SEED = 20260804
FAMILIES = ("ae_ridge", "raw_plus_ae_ridge")


def _state_hash(model: object) -> str:
    digest = hashlib.sha256()
    for name, tensor in model.state_dict().items():
        values = np.ascontiguousarray(tensor.detach().cpu().numpy())
        digest.update(name.encode("utf-8"))
        digest.update(values.dtype.str.encode("ascii"))
        digest.update(str(values.shape).encode("ascii"))
        digest.update(values.view(np.uint8))
    return digest.hexdigest()


def _fit_and_score(
    x: np.ndarray,
    y: np.ndarray,
    weight: np.ndarray,
    row_dates: np.ndarray,
    validation: list[tuple[np.ndarray, np.ndarray]],
    candidates: list[object],
    *,
    dimension: int,
    canonical: bool,
) -> dict[str, object]:
    import torch

    started = time.perf_counter()
    model, record = _fit_autoencoder_impl(
        x, row_dates, weight, latent_dimension=dimension, seed=SEED,
        monitor_early_stopping=True, device="cuda:0", batch_size=1048576,
        canonical_full_batch_order=canonical,
    )
    fit_seconds = time.perf_counter() - started
    model.eval()
    with torch.no_grad():
        latent_tensor = model.encoder(
            torch.from_numpy(np.asarray(x, dtype=np.float32)).to("cuda:0"),
        )
    statistics = _prepare_ae_cuda_statistics(
        x, latent_tensor, y, weight, device="cuda:0",
    )
    by_family: dict[str, list[object]] = {
        family: sorted(
            [item for item in candidates if item.family == family],
            key=lambda item: (item.order, item.candidate_id),
        )
        for family in FAMILIES
    }
    fits = {
        item.candidate_id: fit_weighted_ridge_from_statistics(
            statistics[item.family],
            normalized_lambda=float(item.hyperparameters["normalized_lambda"]),
        )
        for family in FAMILIES for item in by_family[family]
    }
    candidate_order = [
        item.candidate_id for family in FAMILIES for item in by_family[family]
    ]
    daily = {candidate_id: [] for candidate_id in candidate_order}
    prediction_parts: list[np.ndarray] = []
    with torch.no_grad():
        for day_x, day_y in validation:
            latent = model.encoder(
                torch.from_numpy(np.asarray(day_x, dtype=np.float32)).to("cuda:0"),
            ).cpu().numpy().astype(np.float64)
            score_parts = []
            for family in FAMILIES:
                features = (
                    latent if family == "ae_ridge"
                    else np.column_stack((day_x, latent))
                )
                group = by_family[family]
                coefficients = np.column_stack([
                    fits[item.candidate_id].coefficient for item in group
                ])
                intercepts = np.asarray([
                    fits[item.candidate_id].intercept for item in group
                ])
                score_parts.append(features @ coefficients + intercepts)
            scores = np.column_stack(score_parts)
            rankic = daily_rankic_columns_against_ranked_returns(
                scores, average_rank(day_y),
            )
            for index, candidate_id in enumerate(candidate_order):
                daily[candidate_id].append(float(rankic[index]))
            prediction_parts.append(scores)
    selected = {}
    for family in FAMILIES:
        family_order = [item.candidate_id for item in by_family[family]]
        acceptance = set(paired_one_se(
            {candidate_id: daily[candidate_id] for candidate_id in family_order},
            family_order,
        )["acceptance_set"])
        selected[family] = min(
            (item for item in by_family[family] if item.candidate_id in acceptance),
            key=lambda item: (item.order, item.candidate_id),
        ).candidate_id
    coefficients = np.concatenate([
        np.asarray(fits[candidate_id].coefficient, dtype=np.float64)
        for candidate_id in candidate_order
    ])
    predictions = np.vstack(prediction_parts)
    rankic_values = np.asarray([
        daily[candidate_id] for candidate_id in candidate_order
    ], dtype=np.float64)
    return {
        "canonical_full_batch_order": canonical,
        "fit_seconds": fit_seconds,
        "selected_epoch": int(record["selected_epoch"]),
        "model_state_sha256": _state_hash(model),
        "selected_candidate_ids": selected,
        "candidate_order": candidate_order,
        "coefficients": coefficients,
        "predictions": predictions,
        "daily_rankic": rankic_values,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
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
    x, y, weight, row_dates = dataset.fit_data(fold["train_dates"], 20)
    validation = []
    for value in fold["validation_dates"]:
        day = dataset.day(value)
        validation.append((
            np.ascontiguousarray(day.features[day.evaluation_mask]),
            np.ascontiguousarray(day.raw_return[day.evaluation_mask]),
        ))
    table = yaml.safe_load(args.candidate_table.read_text(encoding="utf-8"))
    rendered = render_predictive_candidates(
        table, FAMILIES,
        feature_hash=manifest["feature_inventory_logical_hash"],
    )
    comparisons = []
    all_pass = True
    for dimension in (5, 10, 20, 40):
        candidates = [
            item for item in rendered
            if item.half_life == 20
            and int(item.hyperparameters["dimension"]) == dimension
        ]
        reference = _fit_and_score(
            x, y, weight, row_dates, validation, candidates,
            dimension=dimension, canonical=False,
        )
        optimized = _fit_and_score(
            x, y, weight, row_dates, validation, candidates,
            dimension=dimension, canonical=True,
        )
        repeat = _fit_and_score(
            x, y, weight, row_dates, validation, candidates,
            dimension=dimension, canonical=True,
        )
        coefficient_close = bool(np.allclose(
            reference["coefficients"], optimized["coefficients"],
            rtol=1e-8, atol=1e-10,
        ))
        prediction_close = bool(np.allclose(
            reference["predictions"], optimized["predictions"],
            rtol=1e-8, atol=1e-10,
        ))
        rankic_close = bool(np.allclose(
            reference["daily_rankic"], optimized["daily_rankic"],
            rtol=0.0, atol=1e-15,
        ))
        repeatable = bool(
            optimized["model_state_sha256"] == repeat["model_state_sha256"]
            and np.array_equal(optimized["coefficients"], repeat["coefficients"])
            and np.array_equal(optimized["predictions"], repeat["predictions"])
            and np.array_equal(optimized["daily_rankic"], repeat["daily_rankic"])
        )
        selected_equal = bool(
            reference["selected_candidate_ids"]
            == optimized["selected_candidate_ids"]
        )
        passed = repeatable and selected_equal
        all_pass = all_pass and passed
        comparisons.append({
            "latent_dimension": dimension,
            "legacy_shuffled_fit_seconds": reference["fit_seconds"],
            "canonical_fit_seconds_worst_repeat": max(
                optimized["fit_seconds"], repeat["fit_seconds"],
            ),
            "speedup": reference["fit_seconds"] / max(
                optimized["fit_seconds"], repeat["fit_seconds"],
            ),
            "legacy_selected_epoch": reference["selected_epoch"],
            "canonical_selected_epoch": optimized["selected_epoch"],
            "legacy_selected_candidate_ids": reference["selected_candidate_ids"],
            "canonical_selected_candidate_ids": optimized["selected_candidate_ids"],
            "coefficient_close": coefficient_close,
            "coefficient_max_abs_difference": float(np.max(np.abs(
                reference["coefficients"] - optimized["coefficients"]
            ))),
            "prediction_close": prediction_close,
            "prediction_max_abs_difference": float(np.max(np.abs(
                reference["predictions"] - optimized["predictions"]
            ))),
            "daily_rankic_close": rankic_close,
            "daily_rankic_max_abs_difference": float(np.max(np.abs(
                reference["daily_rankic"] - optimized["daily_rankic"]
            ))),
            "selected_candidate_equal": selected_equal,
            "same_backend_canonical_repeat_bitwise": repeatable,
            "canonical_model_state_sha256": optimized["model_state_sha256"],
        })
    payload = {
        "schema_version": "intraday_ml_real_ae_full_batch_order_gate_v2",
        "status": "pass" if all_pass else "failed",
        "synthetic_or_sampled_data_used": False,
        "all_rows_used": True,
        "training_rows": int(x.shape[0]),
        "feature_count": int(x.shape[1]),
        "fold_id": fold["fold_id"],
        "half_life_H": 20,
        "backend": "cuda:0",
        "batch_size": 1048576,
        "mathematical_objective_changed": False,
        "precision_relaxation": False,
        "legacy_trajectory_numeric_closeness_gating": False,
        "legacy_trajectory_selected_candidate_equality_gating": True,
        "canonical_same_backend_bitwise_repeatability_gating": True,
        "comparisons": comparisons,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "candidate_table_sha256": sha256_file(args.candidate_table),
        "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0 if all_pass else 2


if __name__ == "__main__":
    raise SystemExit(main())
