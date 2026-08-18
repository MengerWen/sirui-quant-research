#!/usr/bin/env python3
"""Fail-closed validation for server-produced calibration and frozen resource plan."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.tree_models import GPU_BOOSTER_HOST_THREADS


GIB = 1024**3
REQUIRED_FAMILIES = {
    "raw_ridge", "raw_lasso", "raw_elastic_net", "adaptive_lasso",
    "sparse_group_lasso", "pcr_ridge", "weighted_pls", "regression_tree",
    "pspline_gam", "ae_ridge", "raw_plus_ae_ridge",
    "hist_gbrt", "lightgbm", "xgboost",
}
GPU_FAMILIES = {"ae_ridge", "raw_plus_ae_ridge", "lightgbm", "xgboost"}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_documents(
    calibration: dict, plan: dict, *, calibration_path: Path,
) -> None:
    """Fail closed unless both artifacts encode the measured V2 policy exactly."""

    if calibration.get("schema_version") != "intraday_ml_resource_calibration_v2":
        raise ValueError("resource calibration schema differs")
    checks = calibration.get("acceptance_checks", {})
    if (
        calibration.get("status") != "pass"
        or not checks
        or not all(checks.values())
        or calibration.get("resource_contract_verdict") != "advance_exact_contract"
    ):
        raise ValueError("resource calibration is not fully passing")
    if (
        plan.get("schema_version") != "intraday_ml_resource_plan_v2"
        or plan.get("freeze_status") != "frozen"
        or plan.get("resource_contract_verdict") != "advance_exact_contract"
    ):
        raise ValueError("resource plan identity/freeze differs")
    if plan.get("study_id") is not None or calibration.get("study_id") is not None:
        raise ValueError("pre-study resource artifacts must have null study identity")
    if calibration.get("synthetic_or_sampled_data_used") is not False:
        raise ValueError("resource calibration is not based on full frozen real data")
    if plan.get("calibration") != {
        "path": str(calibration_path), "sha256": _sha256(calibration_path),
    }:
        raise ValueError("resource plan calibration identity differs")
    dispatch_slots = int(calibration.get("selected_dispatch_slots", 0))
    measured_worker_counts = calibration.get("measured_worker_counts")
    if (
        not isinstance(measured_worker_counts, list)
        or measured_worker_counts != sorted(set(measured_worker_counts))
        or not measured_worker_counts
        or measured_worker_counts[0] != 1
        or dispatch_slots not in measured_worker_counts
        or dispatch_slots > 16
    ):
        raise ValueError("selected dispatch slots are not a measured calibration point")
    if plan.get("cpu") != {
        "scope_quota_cores": dispatch_slots, "dispatch_slots": dispatch_slots,
        "per_model_library_threads": 1,
        "gpu_booster_host_threads": GPU_BOOSTER_HOST_THREADS,
        "gpu_booster_cpu_tokens": GPU_BOOSTER_HOST_THREADS,
        "thread_counts_are_part_of_numerical_identity": True,
        "structural_diagnosis_cpu_workers": 8,
    }:
        raise ValueError("resource plan CPU limits differ")
    if plan.get("memory") != {
        "dispatch_budget_bytes": 72 * GIB, "pause_dispatch_bytes": 80 * GIB,
        "resume_dispatch_bytes": 72 * GIB, "hard_terminate_bytes": 96 * GIB,
        "guard_memory_max_bytes": 100 * GIB, "swap_max_bytes": 0,
    }:
        raise ValueError("resource plan memory limits differ")
    if plan.get("gpu") != {
        "workers": 1, "device": "cuda:0", "memory_budget_bytes": 40 * GIB,
        "exclusive_lock": "gpu0", "allowed_families": sorted(GPU_FAMILIES),
    }:
        raise ValueError("resource plan GPU limits differ")
    families = calibration.get("families")
    if not isinstance(families, dict) or set(families) != REQUIRED_FAMILIES:
        raise ValueError("resource calibration family inventory differs")
    expected_limits = {}
    for family, row in families.items():
        if not isinstance(row, dict):
            raise ValueError("resource calibration family row is malformed")
        gpu_tokens = int(row.get("gpu_tokens", -1))
        expected_gpu_tokens = int(family in GPU_FAMILIES)
        if (
            int(row.get("cpu_tokens", 0)) < 1
            or int(row.get("memory_token_bytes", 0)) < 64 * 1024**2
            or int(row.get("max_concurrency", 0)) < 1
            or float(row.get("measured_heaviest_unit_seconds", 0.0)) <= 0.0
            or gpu_tokens != expected_gpu_tokens
        ):
            raise ValueError(f"resource calibration policy is invalid: {family}")
        expected_limits[family] = {
            "cpu_tokens": int(row["cpu_tokens"]),
            "max_concurrency": int(row["max_concurrency"]),
            "memory_token_bytes": int(row["memory_token_bytes"]),
            "gpu_tokens": gpu_tokens,
        }
    if plan.get("family_limits") != expected_limits:
        raise ValueError("resource plan family limits differ")
    structural = calibration.get("structural_diagnosis")
    if (
        not isinstance(structural, dict)
        or int(structural.get("cpu_workers", 0)) != 8
        or int(structural.get("cpu_tokens", 0)) != 8
        or int(structural.get("gpu_tokens", -1)) != 1
        or int(structural.get("memory_token_bytes", 0)) < 64 * 1024**2
        or int(structural.get("max_concurrency", 0)) != 1
        or float(structural.get("measured_maximum_wall_seconds", 0.0)) <= 0.0
        or int(structural.get("measured_peak_rss_bytes", 0)) <= 0
    ):
        raise ValueError("structural diagnosis resource calibration differs")
    if plan.get("structural_diagnosis_limit") != {
        key: structural[key]
        for key in (
            "cpu_tokens", "gpu_tokens", "memory_token_bytes",
            "cpu_workers", "max_concurrency",
        )
    }:
        raise ValueError("structural diagnosis plan limit differs")
    if plan.get("scheduler") != {
        "backend": "process", "upward_adaptation": "forbidden_after_freeze",
        "safety_down_throttle": "allowed_and_logged",
    }:
        raise ValueError("resource scheduler contract differs")
    if "task ID, seed, input hash, result hash and result ordering" not in plan.get(
        "down_throttle_numeric_invariance", "",
    ):
        raise ValueError("down-throttle numerical invariance is absent")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calibration", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--expected-plan-sha256")
    args = parser.parse_args()
    calibration = json.loads(args.calibration.read_text(encoding="utf-8"))
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    validate_documents(calibration, plan, calibration_path=args.calibration)
    digest = _sha256(args.plan)
    if args.expected_plan_sha256 is not None and digest != args.expected_plan_sha256:
        raise ValueError("resource plan SHA-256 differs from freeze")
    print(json.dumps({"status": "pass", "resource_plan_sha256": digest}, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)
