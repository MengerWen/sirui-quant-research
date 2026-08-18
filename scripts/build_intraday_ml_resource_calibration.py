#!/usr/bin/env python3
"""Build the V2 real-data resource calibration and frozen resource plan."""

from __future__ import annotations

import argparse
from datetime import date
import hashlib
import json
import math
import os
from pathlib import Path
import sys
from typing import Any, Mapping

import pyarrow.parquet as pq


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.splits import inner_walk_forward
from algobench.ml.tree_models import GPU_BOOSTER_HOST_THREADS


MIB64 = 64 * 1024**2
GIB = 1024**3
CPU_FAMILIES = {
    "raw_ridge", "raw_lasso", "raw_elastic_net", "adaptive_lasso",
    "sparse_group_lasso", "pcr_ridge", "weighted_pls", "regression_tree",
    "pspline_gam", "hist_gbrt",
}
GPU_FAMILIES = {"ae_ridge", "raw_plus_ae_ridge", "lightgbm", "xgboost"}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise RuntimeError(f"JSON root is not a mapping: {path}")
    return value


def _training_rows(row: Mapping[str, Any]) -> int:
    if "training_rows" in row:
        return int(row["training_rows"])
    runs = row.get("runs")
    return int(runs[0]["training_rows"]) if isinstance(runs, list) and runs else 0


def _real(
    path: Path, *, expected_rows: int, dataset_manifest_sha256: str,
    largest_fold_id: str,
) -> Mapping[str, Any]:
    row = dict(_load(path))
    reported_rows = _training_rows(row)
    if reported_rows == 0 and row.get("schema_version") == (
        "intraday_ml_boosting_coarse_real_v2"
    ):
        if (
            row.get("dataset_manifest_sha256") != dataset_manifest_sha256
            or row.get("fold_id") != largest_fold_id
            or row.get("row_sampling") != "forbidden_all_rows_used"
        ):
            raise RuntimeError(f"coarse full-fold row provenance differs: {path}")
        # The v2 coarse benchmark originally counted only obsolete .npy shard
        # names after fitting the verified parquet-backed full fold.  Preserve
        # the immutable artifact and resolve that metadata-only zero from its
        # bound manifest/fold inventory; never infer rows from elapsed work.
        row["reported_training_rows"] = 0
        row["training_rows"] = expected_rows
        row["training_rows_resolution"] = (
            "bound_dataset_manifest_and_largest_fold_inventory"
        )
    if (
        row.get("status") != "pass"
        or row.get("synthetic_or_sampled_data_used") is not False
        or _training_rows(row) != expected_rows
    ):
        raise RuntimeError(f"artifact is not a passing full real-fold measurement: {path}")
    return row


def _ceil_memory(peak_bytes: int) -> int:
    return max(MIB64, int(math.ceil((1.25 * peak_bytes) / MIB64) * MIB64))


def _phase_total(row: Mapping[str, Any]) -> float:
    phases = row.get("phase_seconds")
    if not isinstance(phases, Mapping) or not phases:
        raise RuntimeError("unit-cost artifact has no phase timings")
    return sum(float(value) for value in phases.values())


def _booster_seconds(row: Mapping[str, Any]) -> float:
    selected = _selected_booster_measurement(row)
    runs = selected.get("runs")
    if not isinstance(runs, list) or not runs:
        raise RuntimeError("booster unit-cost artifact has no repetitions")
    return float(selected["matrix_build_seconds"]) + max(
        float(item["fit_seconds"]) + float(item["predict_seconds"]) for item in runs
    )


def _selected_booster_measurement(
    row: Mapping[str, Any],
) -> Mapping[str, Any]:
    if row.get("schema_version") != "intraday_ml_real_gpu_host_thread_grid_v2":
        return row
    grid = row.get("grid")
    selected_threads = int(row.get("selected_host_threads", 0))
    matches = [
        item for item in grid if int(item.get("host_threads", 0)) == selected_threads
    ] if isinstance(grid, list) else []
    if (
        selected_threads != GPU_BOOSTER_HOST_THREADS or len(matches) != 1
        or row.get("same_backend_same_thread_seed_repeatability_bitwise")
        is not True
        or matches[0].get("same_thread_repeatability_bitwise") is not True
    ):
        raise RuntimeError("GPU booster selected host-thread evidence differs")
    return matches[0]


def _ae_seconds(row: Mapping[str, Any]) -> float:
    runs = row.get("runs")
    if not isinstance(runs, list) or not runs:
        raise RuntimeError("autoencoder unit-cost artifact has no repetitions")
    return max(float(item["wall_seconds"]) for item in runs)


def _boosting_coarse_seconds(row: Mapping[str, Any]) -> tuple[float, int]:
    groups = row.get("group_records")
    if not isinstance(groups, list) or not groups:
        raise RuntimeError("boosting coarse artifact has no fit-group records")
    return (
        max(
            float(item["fit_seconds"])
            + float(item["prediction_and_evaluation_seconds"])
            for item in groups
        ),
        max(int(item["peak_rss_bytes"]) for item in groups),
    )


def _source(path: Path) -> dict[str, str]:
    return {"path": str(path.resolve()), "sha256": _sha256(path)}


def _write_new(path: Path, payload: Mapping[str, Any]) -> None:
    if path.exists():
        raise RuntimeError(f"immutable resource artifact already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--linear", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--fold-inventory", type=Path, required=True)
    for name in (
        "adaptive-lasso", "sparse-group-lasso", "pcr-ridge", "weighted-pls",
        "regression-tree", "pspline-gam", "hist-gbrt",
        "lightgbm", "xgboost", "lightgbm-coarse", "xgboost-coarse",
        "lightgbm-binary-cache",
        "autoencoder-k5", "autoencoder-k10", "autoencoder-k20",
        "autoencoder-k40", "concurrency",
        "overlap", "structural-diagnosis",
    ):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()

    paths = {
        key.replace("_", "-"): value for key, value in vars(args).items()
        if isinstance(value, Path) and key not in {
            "output_root", "dataset_manifest", "fold_inventory",
        }
    }
    dataset_manifest = _load(args.dataset_manifest)
    fold_inventory = _load(args.fold_inventory)
    telemetry = dataset_manifest.get("target_transform_telemetry", {})
    telemetry_path = Path(str(telemetry.get("path", "")))
    if (
        not telemetry_path.is_file()
        or _sha256(telemetry_path) != telemetry.get("sha256")
    ):
        raise RuntimeError("target-transform telemetry identity differs")
    finite_rows_by_date = {
        str(item["date"]): int(item["finite_count"])
        for item in pq.read_table(
            telemetry_path, columns=["date", "finite_count"],
        ).to_pylist()
    }
    full_inner_folds = inner_walk_forward(tuple(
        date.fromisoformat(str(value))
        for value in dataset_manifest["development_dates"]
    ))
    largest_fold = max(
        full_inner_folds,
        key=lambda item: sum(
            finite_rows_by_date[value.isoformat()] for value in item.train_dates
        ),
    )
    largest_rows = sum(
        finite_rows_by_date[value.isoformat()] for value in largest_fold.train_dates
    )
    if largest_rows != 777_192:
        raise RuntimeError("largest real fold no longer resolves to 777,192 rows")
    dataset_sha = _sha256(args.dataset_manifest)
    structural_path = paths.pop("structural-diagnosis")
    documents = {
        name: _real(
            path, expected_rows=largest_rows,
            dataset_manifest_sha256=dataset_sha,
            largest_fold_id=str(largest_fold.fold_id),
        )
        for name, path in paths.items()
    }
    concurrency = documents["concurrency"]
    overlap = documents["overlap"]
    structural = _load(structural_path)
    structural_runs = structural.get("runs")
    if (
        structural.get("schema_version")
        != "intraday_ml_real_structural_diagnosis_timing_v2"
        or structural.get("status") != "pass"
        or structural.get("synthetic_or_sampled_data_used") is not False
        or structural.get("all_rows_used") is not True
        or structural.get("dataset_manifest_sha256") != dataset_sha
        or structural.get("same_backend_repeatability_bitwise") is not True
        or not isinstance(structural_runs, list)
        or len(structural_runs) != 2
        or {int(item.get("cpu_workers", 0)) for item in structural_runs} != {8}
        or any(int(item.get("row_count", 0)) != 834_669 for item in structural_runs)
        or int(structural.get("maximum_peak_rss_bytes", 0)) <= 0
    ):
        raise RuntimeError("structural diagnosis real resource evidence differs")
    selected_slots = int(concurrency["selected_dispatch_slots"])
    selected_effective = float(concurrency["selected_effective_concurrency"])
    measured_worker_counts = [
        int(value) for value in concurrency.get("worker_counts", ())
    ]
    if (
        concurrency.get("status") != "pass"
        or not measured_worker_counts
        or measured_worker_counts != sorted(set(measured_worker_counts))
        or measured_worker_counts[0] != 1
        or selected_slots not in measured_worker_counts
        or selected_slots > 16
        or selected_effective <= 0.0
        or float(overlap.get("overlap_efficiency", 0.0)) <= 1.0
    ):
        raise RuntimeError("real CPU concurrency/overlap calibration did not pass")

    unit: dict[str, tuple[float, int, str]] = {}
    linear = documents["linear"]
    max_statistics = max(
        float(value) for key, value in linear["phase_seconds"].items()
        if str(key).startswith("statistics_H")
    )
    for family, seconds in linear["heaviest_unit_seconds"].items():
        unit[str(family)] = (
            max_statistics + float(seconds), int(linear["peak_rss_bytes"]), "linear",
        )
    for family, argument in (
        ("adaptive_lasso", "adaptive-lasso"),
        ("sparse_group_lasso", "sparse-group-lasso"),
        ("pcr_ridge", "pcr-ridge"),
        ("weighted_pls", "weighted-pls"),
        ("regression_tree", "regression-tree"),
        ("hist_gbrt", "hist-gbrt"),
    ):
        row = documents[argument]
        unit[family] = (_phase_total(row), int(row["peak_rss_bytes"]), argument)
    pspline = documents["pspline-gam"]
    unit["pspline_gam"] = (
        _phase_total(pspline), int(pspline["peak_rss_bytes"]), "pspline-gam",
    )
    for family in ("lightgbm", "xgboost"):
        row = documents[family]
        unit[family] = (_booster_seconds(row), int(row["peak_rss_bytes"]), family)
    ae_by_dimension = {
        dimension: documents[f"autoencoder-k{dimension}"]
        for dimension in (5, 10, 20, 40)
    }
    lightgbm_binary = documents["lightgbm-binary-cache"]
    if (
        lightgbm_binary.get("cross_seed_tree_structure_and_prediction_bitwise")
        is not True
        or lightgbm_binary.get("binary_reload_model_and_prediction_bitwise")
        is not True
        or lightgbm_binary.get("all_fit_rows_binned") is not True
        or float(lightgbm_binary.get("cache_load_seconds", 0.0)) <= 0.0
    ):
        raise RuntimeError("LightGBM real binary-cache gate did not pass")
    if any(
        any(int(run.get("latent_dimension", 0)) != dimension for run in row["runs"])
        for dimension, row in ae_by_dimension.items()
    ):
        raise RuntimeError("autoencoder real gates do not cover exact frozen dimensions")
    ae_seconds_by_dimension = {
        dimension: _ae_seconds(row) for dimension, row in ae_by_dimension.items()
    }
    slowest_ae_dimension = max(ae_seconds_by_dimension, key=ae_seconds_by_dimension.get)
    ae = ae_by_dimension[slowest_ae_dimension]
    ae_peak = max(
        int(item["peak_rss_bytes"])
        for row in ae_by_dimension.values() for item in row["runs"]
    )
    for family in ("ae_ridge", "raw_plus_ae_ridge"):
        unit[family] = (
            ae_seconds_by_dimension[slowest_ae_dimension], ae_peak,
            f"autoencoder-k{slowest_ae_dimension}",
        )
    if set(unit) != CPU_FAMILIES | GPU_FAMILIES:
        raise RuntimeError(
            f"unit-cost family inventory differs: "
            f"{sorted(set(unit) ^ (CPU_FAMILIES | GPU_FAMILIES))}"
        )

    families = {}
    for family, (seconds, peak, source_name) in sorted(unit.items()):
        memory_token = _ceil_memory(peak)
        memory_limit = max(1, (72 * GIB) // memory_token)
        gpu_tokens = int(family in GPU_FAMILIES)
        measured_family_slots = selected_slots
        measured_family_effective = selected_effective
        families[family] = {
            "cpu_tokens": (
                GPU_BOOSTER_HOST_THREADS
                if family in {"lightgbm", "xgboost"} else 1
            ),
            "gpu_tokens": gpu_tokens,
            "memory_token_bytes": memory_token,
            "max_concurrency": (
                1 if gpu_tokens else min(measured_family_slots, memory_limit)
            ),
            "measured_effective_concurrency": measured_family_effective,
            "measured_heaviest_unit_seconds": seconds,
            "measured_peak_rss_bytes": peak,
            "memory_token_rule": "ceil_64MiB_of_1.25_times_measured_peak",
            "source_artifact": _source(paths[source_name]),
        }
        if family in {"lightgbm", "xgboost"}:
            repeat = documents[family]
            coarse_name = f"{family}-coarse"
            coarse = documents[coarse_name]
            groups = coarse.get("group_records")
            if (
                not isinstance(groups, list)
                or len(groups) != 16
                or int(coarse.get("candidate_count", 0)) != 48
            ):
                raise RuntimeError(
                    f"{family} shared-group calibration inventory differs"
                )
            matrix_seconds = float(
                _selected_booster_measurement(repeat)["matrix_build_seconds"]
            )
            group_seconds = float(coarse["wall_seconds"])
            incremental = (group_seconds - matrix_seconds) / len(groups)
            if matrix_seconds <= 0 or incremental <= 0:
                raise RuntimeError(
                    f"{family} shared-group calibration timings are invalid"
                )
            families[family].update({
                "shared_matrix_seconds": matrix_seconds,
                "shared_incremental_seconds_per_base": incremental,
                "shared_group_base_count": len(groups),
                "shared_group_measured_seconds": group_seconds,
                "shared_group_source_artifact": _source(paths[coarse_name]),
            })
            if family == "lightgbm":
                families[family].update({
                    "shared_binary_load_seconds": float(
                        lightgbm_binary["cache_load_seconds"]
                    ),
                    "shared_binary_build_seconds": float(
                        lightgbm_binary["cache_build_seconds"]
                    ),
                    "shared_binary_cache_source_artifact": _source(
                        paths["lightgbm-binary-cache"]
                    ),
                    "shared_binary_reuse_scope": (
                        "exact_fold_across_half_lives_and_seeds"
                    ),
                })
        if family in {"ae_ridge", "raw_plus_ae_ridge"}:
            families[family].update({
                "measured_seconds_by_latent_dimension": {
                    str(dimension): seconds
                    for dimension, seconds in sorted(ae_seconds_by_dimension.items())
                },
                "conservative_slowest_latent_dimension": slowest_ae_dimension,
                "latent_dimension_source_artifacts": {
                    str(dimension): _source(paths[f"autoencoder-k{dimension}"])
                    for dimension in sorted(ae_by_dimension)
                },
                "latent_dimension_scaling_rule": (
                    "none; every fit charged at slowest measured real-fold dimension"
                ),
            })

    checks = {
        "all_14_required_families_measured": len(families) == 14,
        "largest_real_fold_all_rows": all(
            _training_rows(row) == 777_192 for row in documents.values()
        ),
        "synthetic_or_sampled_data_absent": all(
            row.get("synthetic_or_sampled_data_used") is False
            for row in documents.values()
        ),
        "cpu_worker_grid_complete": (
            measured_worker_counts[0] == 1
            and selected_slots in measured_worker_counts
            and len(measured_worker_counts) >= 3
        ),
        "cpu_gpu_overlap_pass": overlap.get("status") == "pass",
        "memory_tokens_measured": all(
            row["memory_token_bytes"] >= MIB64 for row in families.values()
        ),
        "gpu_tokens_exact": all(
            row["gpu_tokens"] == int(family in GPU_FAMILIES)
            for family, row in families.items()
        ),
        "structural_diagnosis_resources_measured": (
            int(structural_runs[0]["cpu_workers"]) == 8
            and float(structural["maximum_wall_seconds"]) > 0.0
            and int(structural["maximum_peak_rss_bytes"]) > 0
        ),
    }
    structural_resources = {
        "cpu_tokens": 8,
        "gpu_tokens": 1,
        "memory_token_bytes": _ceil_memory(
            int(structural["maximum_peak_rss_bytes"])
        ),
        "cpu_workers": 8,
        "max_concurrency": 1,
        "measured_maximum_wall_seconds": float(
            structural["maximum_wall_seconds"]
        ),
        "measured_peak_rss_bytes": int(
            structural["maximum_peak_rss_bytes"]
        ),
        "source_artifact": _source(structural_path),
    }
    calibration = {
        "schema_version": "intraday_ml_resource_calibration_v2",
        "status": "pass" if all(checks.values()) else "failed",
        "study_id": None,
        "synthetic_or_sampled_data_used": False,
        "training_rows": 777_192,
        "feature_count": 127,
        "frozen_real_data": {
            "dataset_manifest": _source(args.dataset_manifest),
            "fold_inventory": _source(args.fold_inventory),
            "largest_fold_id": str(largest_fold.fold_id),
            "largest_fold_training_rows": largest_rows,
        },
        "selected_dispatch_slots": selected_slots,
        "selected_effective_concurrency": selected_effective,
        "measured_worker_counts": measured_worker_counts,
        "families": families,
        "structural_diagnosis": structural_resources,
        "excluded_families": {
            "random_forest": "excluded_by_user_approved_contract",
            "adaboost": "excluded_by_user_approved_contract",
        },
        "concurrency": _source(paths["concurrency"]),
        "cpu_gpu_overlap": _source(paths["overlap"]),
        "acceptance_checks": checks,
        "resource_contract_verdict": (
            "advance_exact_contract" if all(checks.values()) else "repair_and_recheck"
        ),
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    calibration_path = args.output_root / "RESOURCE_CALIBRATION.json"
    _write_new(calibration_path, calibration)
    if calibration["status"] != "pass":
        print(json.dumps({"status": "failed", "checks": checks}, sort_keys=True))
        return 2

    limits = {
        family: {
            "cpu_tokens": int(row["cpu_tokens"]),
            "max_concurrency": int(row["max_concurrency"]),
            "memory_token_bytes": int(row["memory_token_bytes"]),
            "gpu_tokens": int(row["gpu_tokens"]),
        }
        for family, row in families.items()
    }
    plan = {
        "schema_version": "intraday_ml_resource_plan_v2",
        "study_id": None,
        "calibration": {
            "path": str(calibration_path), "sha256": _sha256(calibration_path),
        },
        "cpu": {
            "scope_quota_cores": selected_slots,
            "dispatch_slots": selected_slots,
            "per_model_library_threads": 1,
            "gpu_booster_host_threads": GPU_BOOSTER_HOST_THREADS,
            "gpu_booster_cpu_tokens": GPU_BOOSTER_HOST_THREADS,
            "thread_counts_are_part_of_numerical_identity": True,
            "structural_diagnosis_cpu_workers": 8,
        },
        "memory": {
            "dispatch_budget_bytes": 72 * GIB, "pause_dispatch_bytes": 80 * GIB,
            "resume_dispatch_bytes": 72 * GIB, "hard_terminate_bytes": 96 * GIB,
            "guard_memory_max_bytes": 100 * GIB, "swap_max_bytes": 0,
        },
        "gpu": {
            "workers": 1, "device": "cuda:0", "memory_budget_bytes": 40 * GIB,
            "exclusive_lock": "gpu0", "allowed_families": sorted(GPU_FAMILIES),
        },
        "family_limits": limits,
        "structural_diagnosis_limit": {
            key: structural_resources[key]
            for key in (
                "cpu_tokens", "gpu_tokens", "memory_token_bytes",
                "cpu_workers", "max_concurrency",
            )
        },
        "scheduler": {
            "backend": "process", "upward_adaptation": "forbidden_after_freeze",
            "safety_down_throttle": "allowed_and_logged",
        },
        "down_throttle_numeric_invariance": (
            "only wall time may change; task ID, seed, input hash, result hash and result ordering remain invariant"
        ),
        "resource_contract_verdict": "advance_exact_contract",
        "freeze_status": "frozen",
    }
    plan_path = args.output_root / "RESOURCE_PLAN.json"
    _write_new(plan_path, plan)
    print(json.dumps({
        "status": "pass",
        "resource_calibration": str(calibration_path),
        "resource_calibration_sha256": _sha256(calibration_path),
        "resource_plan": str(plan_path),
        "resource_plan_sha256": _sha256(plan_path),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
