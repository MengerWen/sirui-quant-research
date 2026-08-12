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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calibration", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--expected-plan-sha256")
    args = parser.parse_args()
    calibration = json.loads(args.calibration.read_text(encoding="utf-8"))
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    if calibration.get("schema_version") != "intraday_ml_resource_calibration_v1":
        raise ValueError("resource calibration schema differs")
    if calibration.get("status") != "pass" or not all(calibration.get("acceptance_checks", {}).values()):
        raise ValueError("resource calibration is not fully passing")
    if plan.get("schema_version") != "intraday_ml_resource_plan_v1" or plan.get("freeze_status") != "frozen":
        raise ValueError("resource plan identity/freeze differs")
    if plan.get("study_id") is not None or calibration.get("study_id") is not None:
        raise ValueError("pre-study resource artifacts must have null study identity")
    if plan.get("calibration") != {"path": str(args.calibration), "sha256": _sha256(args.calibration)}:
        raise ValueError("resource plan calibration identity differs")
    if plan.get("cpu") != {"scope_quota_cores": 14, "dispatch_slots": 12, "per_model_library_threads": 1}:
        raise ValueError("resource plan CPU limits differ")
    if plan.get("memory") != {
        "dispatch_budget_bytes": 72 * GIB, "pause_dispatch_bytes": 80 * GIB,
        "resume_dispatch_bytes": 72 * GIB, "hard_terminate_bytes": 96 * GIB,
        "swap_max_bytes": 0,
    }:
        raise ValueError("resource plan memory limits differ")
    gpu = plan.get("gpu", {})
    if (
        gpu.get("workers") != 1 or gpu.get("device") != "cuda:0"
        or gpu.get("memory_budget_bytes") != 24 * GIB or gpu.get("exclusive_lock") != "gpu0"
        or gpu.get("allowed_families") != ["ae_ridge", "raw_plus_ae_ridge"]
    ):
        raise ValueError("resource plan GPU limits differ")
    if plan.get("family_limits") != {
        "pspline_gam_max_concurrency": 2, "all_other_cpu_max_concurrency": 12,
    }:
        raise ValueError("resource plan family limits differ")
    if plan.get("scheduler") != {
        "backend": "process", "upward_adaptation": "forbidden_after_freeze",
        "safety_down_throttle": "allowed_and_logged",
    }:
        raise ValueError("resource scheduler contract differs")
    if "task ID, seed, input hash, result hash and result ordering" not in plan.get("down_throttle_numeric_invariance", ""):
        raise ValueError("down-throttle numerical invariance is absent")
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
