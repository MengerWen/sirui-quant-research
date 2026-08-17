#!/usr/bin/env python3
"""Execute the registered boosting coarse screen on the full largest real fold."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
import resource
import sys
import time
from typing import Any

import numpy as np
from threadpoolctl import threadpool_limits
import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.bootstrap import paired_one_se
from algobench.ml.development import (
    DevelopmentDataset, _base_row, _candidate_groups, _candidate_rankic,
    _fold_payload, _parse_dates, render_predictive_candidates,
)
from algobench.ml.metrics import daily_rankic
from algobench.ml.model_adapters import (
    BoosterPredictor, fit_checkpoint_group_result,
    is_registered_adaboost_checkpoint_unreachable,
)
from algobench.ml.splits import inner_walk_forward


FAMILIES = ("adaboost", "hist_gbrt", "lightgbm", "xgboost")


def _inputs(dataset_root: Path) -> tuple[dict[str, Any], dict[str, Any], DevelopmentDataset]:
    manifest = json.loads(
        (dataset_root / "dataset/MANIFEST.json").read_text(encoding="utf-8")
    )
    fold = max(
        (_fold_payload(item) for item in inner_walk_forward(
            _parse_dates(manifest["development_dates"])
        )),
        key=lambda item: len(item["train_dates"]),
    )
    dataset = DevelopmentDataset(
        manifest,
        dataset_root / "dataset/features_same_day_robust_z_clip10",
        dataset_root / "dataset/labels_development",
        shared_weight_cache_root=dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=dataset_root / ".performance_cache/fits",
    )
    return manifest, fold, dataset


def _fit_groups(
    dataset_root_text: str, candidate_table_text: str, family: str,
    grouped_candidate_ids: tuple[tuple[str, ...], ...], device: str,
) -> tuple[dict[str, Any], ...]:
    dataset_root = Path(dataset_root_text)
    manifest, fold, dataset = _inputs(dataset_root)
    table = yaml.safe_load(Path(candidate_table_text).read_text(encoding="utf-8"))
    candidate_map = {item.candidate_id: item for item in render_predictive_candidates(
        table, (family,), feature_hash=manifest["feature_inventory_logical_hash"],
    )}
    x, y, weight, row_dates = dataset.fit_data(fold["train_dates"], 120)
    validation_days = {
        value: dataset.day(value) for value in fold["validation_dates"]
    }
    xgboost_validation_matrices: dict[str, Any] = {}
    if family == "xgboost":
        import xgboost as xgb

        xgboost_validation_matrices = {
            value: xgb.DMatrix(day.features[day.prediction_mask], nthread=1)
            for value, day in validation_days.items()
        }
    booster_cache: dict[tuple[object, ...], object] = {}
    rows = []
    for candidate_ids in grouped_candidate_ids:
        candidates = tuple(candidate_map[item] for item in candidate_ids)
        started = time.perf_counter()
        with threadpool_limits(limits=1):
            result = fit_checkpoint_group_result(
                candidates, x, y, weight, row_dates=row_dates, seed=20260804,
                frozen_base_row=_base_row(table, candidates[0]),
                fit_context_id=f"coarse:{family}:{fold['fold_id']}:H120",
                ae_device="cpu", booster_device=device,
                ae_representation_cache={}, pca_representation_cache={},
                pspline_design_cache={}, sparse_precompute_cache={},
                booster_matrix_cache=booster_cache,
                pspline_gram_row_block_size=50_000,
            )
        fit_seconds = time.perf_counter() - started
        fatal = tuple(
            item for item in result.failures
            if not is_registered_adaboost_checkpoint_unreachable(item)
        )
        if fatal:
            raise RuntimeError("; ".join(
                f"{item.candidate_id}:{item.reason}:{item.error}"
                for item in fatal
            ))
        failed_candidate_ids = {
            item.candidate_id for item in result.failures
        }
        daily: dict[str, list[float]] = {}
        started = time.perf_counter()
        for candidate in candidates:
            if candidate.candidate_id in failed_candidate_ids:
                continue
            values = []
            predictor = result.predictors[candidate.candidate_id]
            for value in fold["validation_dates"]:
                day = validation_days[value]
                if isinstance(predictor, BoosterPredictor) and predictor.family == "xgboost":
                    predicted = predictor.model.predict(
                        xgboost_validation_matrices[value],
                        iteration_range=(0, predictor.checkpoint),
                    )
                    score = np.full(day.features.shape[0], np.nan, dtype=np.float64)
                    score[day.prediction_mask] = np.asarray(predicted, dtype=np.float64)
                    if day.data_valid:
                        rankic = daily_rankic(
                            score[day.evaluation_mask],
                            day.raw_return[day.evaluation_mask],
                        )
                    else:
                        rankic = np.nan
                else:
                    rankic, _score = _candidate_rankic(day, predictor)
                if day.data_valid:
                    values.append(rankic)
            daily[candidate.candidate_id] = values
        rows.append({
            "family": family, "base_id": candidates[0].base_id,
            "training_rows": int(x.shape[0]),
            "feature_count": int(x.shape[1]),
            "candidate_ids": list(candidate_ids), "daily_rankic": daily,
            "candidate_failures": [item.to_dict() for item in result.failures],
            "checkpoint_group_diagnostics": result.diagnostics.to_dict(),
            "fit_seconds": fit_seconds,
            "prediction_and_evaluation_seconds": time.perf_counter() - started,
            "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        })
    return tuple(rows)


def _fit_group(
    dataset_root_text: str, candidate_table_text: str, family: str,
    candidate_ids: tuple[str, ...], device: str,
) -> dict[str, Any]:
    return _fit_groups(
        dataset_root_text, candidate_table_text, family, (candidate_ids,), device,
    )[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--family", choices=FAMILIES, required=True)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cpu-workers", type=int, default=4)
    parser.add_argument(
        "--adaboost-device", choices=("cpu", "native_cpu"), default="cpu",
    )
    args = parser.parse_args()
    manifest, fold, _dataset = _inputs(args.dataset_root)
    table = yaml.safe_load(args.candidate_table.read_text(encoding="utf-8"))
    candidates = tuple(item for item in render_predictive_candidates(
        table, (args.family,), feature_hash=manifest["feature_inventory_logical_hash"],
    ) if item.half_life == 120)
    groups = _candidate_groups(candidates)
    group_ids = tuple(tuple(item.candidate_id for item in group) for group in groups)
    device = (
        "cuda" if args.family in {"lightgbm", "xgboost"}
        else args.adaboost_device if args.family == "adaboost" else "cpu"
    )
    started = time.perf_counter()
    if device in {"cpu", "native_cpu"}:
        workers = min(args.cpu_workers, len(group_ids))
        with ProcessPoolExecutor(max_workers=workers) as executor:
            rows = tuple(executor.map(
                _fit_group,
                [str(args.dataset_root)] * len(group_ids),
                [str(args.candidate_table)] * len(group_ids),
                [args.family] * len(group_ids), group_ids,
                [device] * len(group_ids),
            ))
    else:
        # One exclusive GPU token; the production task groups all base configs
        # so the adapter's matrix cache is reused inside that task.
        rows = _fit_groups(
            str(args.dataset_root), str(args.candidate_table), args.family,
            group_ids, device,
        )
    daily = {
        candidate_id: values
        for row in rows for candidate_id, values in row["daily_rankic"].items()
    }
    failures = [item for row in rows for item in row["candidate_failures"]]
    if any(
        item["training_rows"] != 777_192 or item["feature_count"] != 127
        for item in rows
    ):
        raise RuntimeError("coarse screen did not use the frozen largest fit fold")
    failed_ids = {str(item["candidate_id"]) for item in failures}
    order = tuple(
        item.candidate_id for item in sorted(candidates, key=lambda item: item.order)
        if item.candidate_id not in failed_ids
    )
    if not order:
        raise RuntimeError("coarse screen has no algorithmically reachable candidates")
    selector = paired_one_se(daily, order, multiplier=1.0)
    accepted = set(selector["acceptance_set"])
    ranking = sorted(
        order, key=lambda key: (-float(np.mean(daily[key])), order.index(key)),
    )
    candidate_map = {item.candidate_id: item for item in candidates}
    promoted_signatures = sorted({
        f"{candidate_map[item].base_id}|{candidate_map[item].checkpoint}"
        for item in accepted
    })
    seed = selector["seed"]
    backend_identity = None
    if device == "native_cpu":
        library = Path(os.environ.get("ALGOBENCH_ADABOOST_NATIVE_LIBRARY", ""))
        if not library.is_file():
            raise RuntimeError("native Ada coarse screen library identity is absent")
        backend_identity = {
            "library_path": str(library.resolve()),
            "library_sha256": sha256_file(library),
        }
    payload = {
        "schema_version": "intraday_ml_boosting_coarse_real_v2",
        "status": "pass", "synthetic_or_sampled_data_used": False,
        "family": args.family, "backend": device, "half_life_H": 120,
        "backend_identity": backend_identity,
        "fold_id": fold["fold_id"],
        "training_rows": int(rows[0]["training_rows"]),
        "feature_count": 127, "row_sampling": "forbidden_all_rows_used",
        "candidate_count": len(candidates), "base_config_count": len(groups),
        "daily_rankic": daily, "complete_ranking": ranking,
        "acceptance_set": list(selector["acceptance_set"]),
        "observed_best": selector["observed_best"],
        "promoted_signatures": promoted_signatures,
        "eliminated_candidate_ids": [item for item in ranking if item not in accepted],
        "algorithmically_unreachable_candidate_failures": failures,
        "selector": {
            "diagnostics": selector["diagnostics"],
            "indices_sha256": selector["indices_sha256"],
            "seed": {"payload": seed.payload, "seed64": seed.seed64, "seed32": seed.seed32},
        },
        "group_records": list(rows),
        "wall_seconds": time.perf_counter() - started,
        "dataset_manifest_sha256": sha256_file(
            args.dataset_root / "dataset/MANIFEST.json"
        ),
        "coarse_results_report_or_oof_eligible": False,
        "formal_development_started": False,
        "bridge_final_label_values_opened": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        "status": payload["status"], "family": args.family,
        "wall_seconds": payload["wall_seconds"],
        "observed_best": payload["observed_best"],
        "acceptance_set": payload["acceptance_set"],
        "promoted_signatures": promoted_signatures,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
