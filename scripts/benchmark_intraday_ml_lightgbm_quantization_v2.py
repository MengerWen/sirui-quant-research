#!/usr/bin/env python3
"""Real-fold LightGBM full-precision versus deterministic CUDA gate."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import sys
import time

import numpy as np
import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.bootstrap import derive_seed, paired_one_se
from algobench.ml.development import (
    DevelopmentDataset, _base_row, _fold_payload, _parse_dates,
    render_predictive_candidates,
)
from algobench.ml.metrics import daily_rankic
from algobench.ml.splits import inner_walk_forward
from algobench.ml.tree_models import predict_lightgbm, render_lightgbm_config


THREAD_ENV_KEYS = (
    "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS", "BLIS_NUM_THREADS",
)


def _thread_contract() -> dict[str, str]:
    values = {key: os.environ.get(key, "") for key in THREAD_ENV_KEYS}
    drift = {key: value for key, value in values.items() if value != "1"}
    if drift:
        raise RuntimeError(f"single-thread numerical identity is not active: {drift}")
    return values


def _selector_payload(value: dict[str, object]) -> dict[str, object]:
    seed = value["seed"]
    return {
        "observed_best": value["observed_best"],
        "acceptance_set": list(value["acceptance_set"]),
        "diagnostics": value["diagnostics"],
        "seed": {
            "payload": seed.payload, "seed64": seed.seed64, "seed32": seed.seed32,
        },
        "indices_sha256": value["indices_sha256"],
    }


def _ranking(daily: dict[str, list[float]], order: tuple[str, ...]) -> list[str]:
    order_index = {candidate_id: index for index, candidate_id in enumerate(order)}
    return sorted(daily, key=lambda key: (-float(np.mean(daily[key])), order_index[key]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    thread_contract = _thread_contract()
    import lightgbm as lgb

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
    x, y, weight, _ = dataset.fit_data(fold["train_dates"], 120)
    table = yaml.safe_load(args.candidate_table.read_text(encoding="utf-8"))
    candidates = tuple(item for item in sorted(render_predictive_candidates(
        table, ("lightgbm",), feature_hash=manifest["feature_inventory_logical_hash"],
    ), key=lambda item: item.order) if item.half_life == 120)
    order = tuple(item.candidate_id for item in candidates)
    groups: dict[str, list[object]] = {}
    for candidate in candidates:
        groups.setdefault(candidate.base_id, []).append(candidate)

    data_seed = derive_seed(
        "lightgbm_data", fold=fold["fold_id"], candidate="shared_fold_h120",
        replicate=20260804, master_seed=20260804,
    ).seed32
    started = time.perf_counter()
    shared_dataset = lgb.Dataset(
        x, label=y, weight=weight, free_raw_data=False,
        params={
            "device_type": "cuda", "max_bin": 255,
            "data_random_seed": data_seed, "feature_pre_filter": False,
        },
    )
    shared_dataset.construct()
    dataset_seconds = time.perf_counter() - started

    daily_by_mode: dict[str, dict[str, list[float]]] = {}
    mode_records: dict[str, list[dict[str, object]]] = {}
    for mode in ("full_precision", "quantized_256_deterministic"):
        daily: dict[str, list[float]] = {}
        records: list[dict[str, object]] = []
        for base_id, group in groups.items():
            base = _base_row(table, group[0])
            parameters = render_lightgbm_config(
                base, seed=20260804, device_type="cuda",
            )
            parameters["data_random_seed"] = data_seed
            if mode == "quantized_256_deterministic":
                parameters.update({
                    "use_quantized_grad": True,
                    "num_grad_quant_bins": 256,
                    "stochastic_rounding": False,
                    "quant_train_renew_leaf": False,
                })
            started = time.perf_counter()
            model = lgb.train(parameters, shared_dataset, num_boost_round=1000)
            fit_seconds = time.perf_counter() - started
            started = time.perf_counter()
            for candidate in group:
                values = []
                for date_value in fold["validation_dates"]:
                    day = dataset.day(date_value)
                    score = predict_lightgbm(
                        model, day.features, checkpoint=int(candidate.checkpoint),
                    )
                    if day.data_valid:
                        values.append(daily_rankic(
                            score[day.evaluation_mask], day.raw_return[day.evaluation_mask],
                        ))
                daily[candidate.candidate_id] = values
            predict_seconds = time.perf_counter() - started
            records.append({
                "base_id": base_id,
                "fit_seconds": fit_seconds,
                "validation_prediction_and_evaluation_seconds": predict_seconds,
                "model_sha256": hashlib.sha256(
                    model.model_to_string(num_iteration=1000).encode("utf-8")
                ).hexdigest(),
            })
            del model
        daily_by_mode[mode] = daily
        mode_records[mode] = records

    selectors = {
        mode: _selector_payload(paired_one_se(daily, order))
        for mode, daily in daily_by_mode.items()
    }
    rankings = {mode: _ranking(daily, order) for mode, daily in daily_by_mode.items()}
    full = selectors["full_precision"]
    quantized = selectors["quantized_256_deterministic"]
    exact_ranking = rankings["full_precision"] == rankings["quantized_256_deterministic"]
    exact_acceptance = full["acceptance_set"] == quantized["acceptance_set"]
    exact_observed_best = full["observed_best"] == quantized["observed_best"]
    exact_selected = full["acceptance_set"][0] == quantized["acceptance_set"][0]
    payload = {
        "schema_version": "intraday_ml_lightgbm_quantization_real_gate_v2",
        "status": "complete",
        "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "fold_id": fold["fold_id"],
        "half_life_H": 120,
        "training_rows": int(x.shape[0]),
        "feature_count": int(x.shape[1]),
        "candidate_count": len(candidates),
        "base_config_count": len(groups),
        "shared_dataset_seconds": dataset_seconds,
        "shared_data_random_seed": data_seed,
        "thread_identity_contract": thread_contract,
        "quantized_parameters": {
            "use_quantized_grad": True,
            "num_grad_quant_bins": 256,
            "stochastic_rounding": False,
            "quant_train_renew_leaf": False,
        },
        "mode_records": mode_records,
        "daily_rankic": daily_by_mode,
        "rankings": rankings,
        "selectors": selectors,
        "comparison": {
            "complete_ranking_exact": exact_ranking,
            "acceptance_set_exact": exact_acceptance,
            "observed_best_exact": exact_observed_best,
            "selected_candidate_exact": exact_selected,
            "equivalence_required": False,
            "cross_algorithm_equivalence_claimed": False,
            "formal_algorithm": "full_precision",
            "quantized_gradient_rejected": True,
            "difference_evidence_retained": True,
        },
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "formal_development_started": False,
        "bridge_final_label_values_opened": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        key: payload[key] for key in (
            "status", "training_rows", "candidate_count", "base_config_count",
            "shared_dataset_seconds", "comparison", "selectors", "peak_rss_bytes",
        )
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
