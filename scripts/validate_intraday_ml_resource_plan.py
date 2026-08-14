#!/usr/bin/env python3
"""Fail-closed validation for server-produced calibration and frozen resource plan."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys


GIB = 1024**3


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
    if plan.get("calibration") != {
        "path": str(calibration_path), "sha256": _sha256(calibration_path),
    }:
        raise ValueError("resource plan calibration identity differs")
    if plan.get("cpu") != {
        "scope_quota_cores": 14, "dispatch_slots": 12,
        "per_model_library_threads": 1,
    }:
        raise ValueError("resource plan CPU limits differ")
    if plan.get("memory") != {
        "dispatch_budget_bytes": 72 * GIB, "pause_dispatch_bytes": 80 * GIB,
        "resume_dispatch_bytes": 72 * GIB, "hard_terminate_bytes": 96 * GIB,
        "guard_memory_max_bytes": 100 * GIB, "swap_max_bytes": 0,
    }:
        raise ValueError("resource plan memory limits differ")
    if plan.get("gpu") != {
        "workers": 0, "device": "cpu", "memory_budget_bytes": 0,
        "exclusive_lock": "none", "allowed_families": [],
        "rejection_reason": "frozen_workload_prediction_tolerance_failure",
    }:
        raise ValueError("resource plan GPU limits differ")
    if plan.get("family_limits") != {
        "raw_linear_max_concurrency": 10,
        "random_forest_outer_max_concurrency": 12,
        "random_forest_n_jobs": 1,
        "pspline_gam_max_concurrency": 1,
        "ae_max_concurrency": 1,
        "boosting_global_dispatch_slots": 12,
        "lightgbm_max_concurrency": 4,
        "xgboost_max_concurrency": 4,
        "default_cpu_max_concurrency": 12,
    }:
        raise ValueError("resource plan family limits differ")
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
