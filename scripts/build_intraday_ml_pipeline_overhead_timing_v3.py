#!/usr/bin/env python3
"""Build the exact 17-stage non-model-fit timing from frozen-real evidence."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Mapping

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.development_dag import DEVELOPMENT_STAGE_SPECS


AFFINE_FAMILIES = (
    "raw_ridge", "raw_lasso", "raw_elastic_net", "adaptive_lasso",
    "sparse_group_lasso", "pcr_ridge", "weighted_pls",
)
GROUP_EVIDENCE_FAMILIES = (
    "regression_tree", "pspline_gam", "ae_ridge", "raw_plus_ae_ridge",
    "hist_gbrt", "lightgbm", "xgboost",
)
LOFO_FAMILIES = ("raw_ridge", "raw_elastic_net")
GPU_ATTRIBUTION_FAMILIES = {
    "ae_ridge", "raw_plus_ae_ridge", "lightgbm", "xgboost",
}


def _read(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise RuntimeError(f"JSON root is not a mapping: {path}")
    return value


def _source(path: Path) -> dict[str, str]:
    return {"path": str(path.resolve()), "sha256": sha256_file(path)}


def _real_pass(path: Path) -> Mapping[str, Any]:
    value = _read(path)
    real_only = value.get("synthetic_or_sampled_data_used") is False or (
        value.get("synthetic_data_used") is False
        and value.get("performance_only_row_sampling_used") is False
        and value.get("all_training_rows_used") is True
    )
    if (
        value.get("status") != "pass"
        or not real_only
    ):
        raise RuntimeError(f"source is not a frozen-real pass: {path}")
    return value


def _row_count_by_date(manifest: Mapping[str, Any]) -> dict[str, int]:
    development = set(str(value) for value in manifest["development_dates"])
    rows = {
        str(item["date"]): int(item["rows"])
        for item in manifest["transformed_feature_shards"]
        if str(item["date"]) in development
    }
    if set(rows) != development:
        raise RuntimeError("development row-count coverage differs")
    return rows


def _fit_row_count_by_date(manifest: Mapping[str, Any]) -> dict[str, int]:
    """Count the exact data-valid/evaluation rows used by fit_data."""

    development = set(str(value) for value in manifest["development_dates"])
    features = {
        str(item["date"]): Path(str(item["path"]))
        for item in manifest["transformed_feature_shards"]
        if str(item["date"]) in development
    }
    labels = {
        str(item["date"]): Path(str(item["path"]))
        for item in manifest["development_label_shards"]
        if str(item["date"]) in development
    }
    if set(features) != development or set(labels) != development:
        raise RuntimeError("fit row-count shard coverage differs")
    result: dict[str, int] = {}
    for day in sorted(development):
        x = pd.read_parquet(features[day], columns=[
            "all_alpha_features_missing", "feature_cross_section_valid",
        ])
        y = pd.read_parquet(labels[day], columns=[
            "raw_return", "label_valid", "target_cross_section_valid",
        ])
        eligible = (
            ~x["all_alpha_features_missing"].to_numpy(dtype=bool)
            & y["label_valid"].to_numpy(dtype=bool)
            & np.isfinite(y["raw_return"].to_numpy(dtype=np.float64))
        )
        prediction_rows = int((~x["all_alpha_features_missing"]).sum())
        valid = (
            bool(x["feature_cross_section_valid"].all())
            and bool(y["target_cross_section_valid"].all())
            and int(eligible.sum()) >= max(1000, int(np.ceil(0.5 * prediction_rows)))
        )
        result[day] = int(eligible.sum()) if valid else 0
    return result


def _attribution_projection(
    *, folds: Mapping[str, Any], fit_row_count: Mapping[str, int],
    group: Mapping[str, Mapping[str, Any]],
    lofo: Mapping[str, Mapping[str, Any]],
) -> tuple[float, dict[str, Any]]:
    outers = tuple(folds["outer_folds"])
    largest = max(outers, key=lambda item: len(item["train_dates"]))
    measured_train_rows = sum(
        fit_row_count[str(day)] for day in largest["train_dates"]
    )
    measured_sample_rows = 128 * len(largest["validation_dates"])
    if measured_train_rows != 800_171 or measured_sample_rows != 1_536:
        raise RuntimeError("largest outer-fold attribution scale differs")

    family_group_source = {family: "affine" for family in AFFINE_FAMILIES}
    family_group_source.update({family: family for family in GROUP_EVIDENCE_FAMILIES})
    family_rows: dict[str, Any] = {}
    lane_seconds = {"cpu": 0.0, "gpu": 0.0}
    for family, source_name in family_group_source.items():
        measured = group[source_name]
        if (
            measured.get("formal_group_inventory_measured") is not True
            or int(measured.get("attribution_sample_rows", 0)) != measured_sample_rows
            or int(measured.get("training_rows", 0)) != measured_train_rows
        ):
            raise RuntimeError(f"formal group evidence differs: {family}")
        measured_seconds = float(measured["formal_group_seconds"]) + float(
            measured.get("shap_seconds", 0.0)
        )
        projected_group = 0.0
        fold_rows = []
        for outer in outers:
            sample_rows = 128 * len(outer["validation_dates"])
            seconds = measured_seconds * sample_rows / measured_sample_rows
            projected_group += seconds
            fold_rows.append({
                "fold_id": str(outer["fold_id"]),
                "sample_rows": sample_rows,
                "projected_group_and_shap_seconds": seconds,
            })
        projected_lofo = 0.0
        if family in LOFO_FAMILIES:
            measured_lofo = lofo[family]
            if (
                measured_lofo.get("formal_lofo_measured") is not True
                or int(measured_lofo.get("training_rows", 0)) != measured_train_rows
                or int(measured_lofo.get("formal_lofo_group_count", 0)) < 1
            ):
                raise RuntimeError(f"formal LOFO evidence differs: {family}")
            base = float(measured_lofo["formal_lofo_seconds"])
            for index, outer in enumerate(outers):
                train_rows = sum(
                    fit_row_count[str(day)] for day in outer["train_dates"]
                )
                seconds = base * train_rows / measured_train_rows
                projected_lofo += seconds
                fold_rows[index]["training_rows"] = train_rows
                fold_rows[index]["projected_lofo_seconds"] = seconds
        total = projected_group + projected_lofo
        lane = "gpu" if family in GPU_ATTRIBUTION_FAMILIES else "cpu"
        lane_seconds[lane] += total
        family_rows[family] = {
            "lane": lane,
            "measured_group_and_shap_seconds_largest_outer": measured_seconds,
            "projected_six_outer_group_and_shap_seconds": projected_group,
            "projected_six_outer_lofo_seconds": projected_lofo,
            "projected_total_seconds": total,
            "formal_group_logical_hash": measured.get(
                "formal_group_logical_hash"
            ),
            "fold_projection": fold_rows,
        }

    # run_attribution_work_manifest partitions immutable units into one CPU
    # process lane and one exclusive-GPU process lane.  The two futures run at
    # the same time and are merged back in frozen unit order.  Their sum is
    # useful total-work sensitivity, but wall-clock admission must use the
    # slower lane.  Charging the sum here double-counted 1,280 seconds of real
    # CPU work after the overlap implementation was activated.
    serial = lane_seconds["cpu"] + lane_seconds["gpu"]
    overlapped = max(lane_seconds.values())
    return overlapped, {
        "family_projection": family_rows,
        "cpu_lane_seconds": lane_seconds["cpu"],
        "gpu_lane_seconds": lane_seconds["gpu"],
        "serial_sensitivity_seconds": serial,
        "unit_scheduler": "deterministic_cpu_and_single_gpu_process_lanes",
        "merge_order": "original_frozen_unit_order",
        "cpu_gpu_overlap_credited": True,
        "gating_seconds": overlapped,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--dataset-adoption", type=Path, required=True)
    parser.add_argument("--portfolio", type=Path, required=True)
    parser.add_argument("--factor-sign", type=Path, required=True)
    parser.add_argument("--pbo-tail", type=Path, required=True)
    parser.add_argument("--artifact-verification", type=Path, required=True)
    parser.add_argument("--affine-group", type=Path, required=True)
    for family in GROUP_EVIDENCE_FAMILIES:
        parser.add_argument(f"--{family.replace('_', '-')}-group", type=Path, required=True)
    for family in LOFO_FAMILIES:
        parser.add_argument(f"--{family.replace('_', '-')}-lofo", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    manifest_path = args.dataset_root / "dataset/MANIFEST.json"
    folds_path = args.dataset_root / "NESTED_FOLDS.json"
    manifest = _read(manifest_path)
    folds = _read(folds_path)
    dataset_hash = sha256_file(manifest_path)
    rows = _row_count_by_date(manifest)
    fit_rows = _fit_row_count_by_date(manifest)
    if len(manifest["development_dates"]) != 292 or sum(rows.values()) != 837_908:
        raise RuntimeError("frozen Development data coverage differs")

    source_paths = {
        "control": args.control, "dataset_adoption": args.dataset_adoption,
        "portfolio": args.portfolio, "factor_sign": args.factor_sign,
        "pbo_tail": args.pbo_tail,
        "artifact_verification": args.artifact_verification,
        "affine_group": args.affine_group,
        **{
            f"{family}_group": getattr(args, f"{family}_group")
            for family in GROUP_EVIDENCE_FAMILIES
        },
        **{
            f"{family}_lofo": getattr(args, f"{family}_lofo")
            for family in LOFO_FAMILIES
        },
    }
    evidence = {name: _real_pass(path) for name, path in source_paths.items()}
    for name, value in evidence.items():
        bound = value.get("dataset_manifest_sha256")
        if bound is not None and bound != dataset_hash:
            raise RuntimeError(f"dataset identity differs: {name}")

    group = {"affine": evidence["affine_group"]}
    group.update({
        family: evidence[f"{family}_group"]
        for family in GROUP_EVIDENCE_FAMILIES
    })
    lofo = {family: evidence[f"{family}_lofo"] for family in LOFO_FAMILIES}
    attribution_seconds, attribution_detail = _attribution_projection(
        folds=folds, fit_row_count=fit_rows, group=group, lofo=lofo,
    )

    control = evidence["control"]
    model_graph = control["model_stage_nonfit_graph_seconds"]
    verification = evidence["artifact_verification"]
    stage_seconds = {
        "source_preflight": float(control["source_preflight_seconds"]),
        "dataset_build": float(evidence["dataset_adoption"]["worst_wall_seconds"]),
        "protocol_core": float(control["protocol_core_seconds"]),
        **{stage: float(model_graph[stage]) for stage in (
            "raw_linear", "structural_predictive", "nonlinear",
            "advanced_sparse", "autoencoder",
        )},
        # Replaced by the separately bound full-real repeat timing in admission.
        "structural_diagnosis": 0.0,
        "combinations_portfolios": float(evidence["portfolio"]["portfolio_stage_seconds"]),
        "attribution_inputs": float(evidence["factor_sign"]["optimized_seconds"]),
        "attribution": attribution_seconds,
        "pbo_inputs": float(evidence["pbo_tail"]["pbo_inputs_stage_seconds"]),
        "pbo": float(evidence["pbo_tail"]["pbo_stage_seconds"]),
        "development_review": float(verification["one_initial_hash_seconds"]),
        "development_result_build": float(
            verification["three_repeated_hash_seconds_warm_cache"]
        ),
        "development_validate": float(verification["two_stat_verification_seconds"]),
    }
    stages = tuple(item.stage for item in DEVELOPMENT_STAGE_SPECS)
    if tuple(stage_seconds) != stages:
        raise RuntimeError("17-stage overhead order/coverage differs")
    payload = {
        "schema_version": "intraday_ml_real_pipeline_overhead_timing_v3",
        "status": "pass",
        "synthetic_or_sampled_data_used": False,
        "all_rows_used": True,
        "development_date_count": 292,
        "development_row_count": 837_908,
        "feature_count": 127,
        "dataset_manifest_sha256": dataset_hash,
        "fold_inventory_sha256": sha256_file(folds_path),
        "covered_development_stages": list(stages),
        "stage_nonfit_overhead_seconds": stage_seconds,
        "attribution_projection": attribution_detail,
        "model_fit_prediction_evaluation_double_counted": False,
        "fixed_reserve_seconds": 0.0,
        "source_artifacts": {
            name: _source(path) for name, path in sorted(source_paths.items())
        },
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        "status": "pass", "output": str(args.output.resolve()),
        "attribution_seconds": attribution_seconds,
        "nonfit_seconds_sum": sum(stage_seconds.values()),
        "sha256": sha256_file(args.output),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
