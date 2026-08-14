from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts/validate_intraday_ml_resource_plan.py"
GIB = 1024**3


def _module():
    spec = importlib.util.spec_from_file_location("resource_plan_validator", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _documents(calibration_path: Path):
    calibration = {
        "schema_version": "intraday_ml_resource_calibration_v2",
        "status": "pass",
        "acceptance_checks": {"selected_cases_pass": True, "ae_gpu_route_rejected": True},
        "resource_contract_verdict": "advance_exact_contract",
        "study_id": None,
    }
    calibration_path.write_text(json.dumps(calibration), encoding="utf-8")
    plan = {
        "schema_version": "intraday_ml_resource_plan_v2",
        "study_id": None,
        "calibration": {
            "path": str(calibration_path),
            "sha256": hashlib.sha256(calibration_path.read_bytes()).hexdigest(),
        },
        "resource_contract_verdict": "advance_exact_contract",
        "cpu": {"scope_quota_cores": 14, "dispatch_slots": 12, "per_model_library_threads": 1},
        "memory": {
            "dispatch_budget_bytes": 72 * GIB, "pause_dispatch_bytes": 80 * GIB,
            "resume_dispatch_bytes": 72 * GIB, "hard_terminate_bytes": 96 * GIB,
            "guard_memory_max_bytes": 100 * GIB, "swap_max_bytes": 0,
        },
        "gpu": {
            "workers": 0, "device": "cpu", "memory_budget_bytes": 0,
            "exclusive_lock": "none", "allowed_families": [],
            "rejection_reason": "frozen_workload_prediction_tolerance_failure",
        },
        "family_limits": {
            "raw_linear_max_concurrency": 10,
            "random_forest_outer_max_concurrency": 12,
            "random_forest_n_jobs": 1,
            "pspline_gam_max_concurrency": 1,
            "ae_max_concurrency": 1,
            "boosting_global_dispatch_slots": 12,
            "lightgbm_max_concurrency": 4,
            "xgboost_max_concurrency": 4,
            "default_cpu_max_concurrency": 12,
        },
        "scheduler": {
            "backend": "process", "upward_adaptation": "forbidden_after_freeze",
            "safety_down_throttle": "allowed_and_logged",
        },
        "down_throttle_numeric_invariance": (
            "only wall time may change; task ID, seed, input hash, result hash and result ordering remain invariant"
        ),
        "freeze_status": "frozen",
    }
    return calibration, plan


def test_v2_plan_accepts_measured_cpu_only_family_policy(tmp_path: Path) -> None:
    module = _module()
    path = tmp_path / "RESOURCE_CALIBRATION_V2.json"
    calibration, plan = _documents(path)
    module.validate_documents(calibration, plan, calibration_path=path)


def test_v2_plan_rejects_reenabling_ae_gpu(tmp_path: Path) -> None:
    module = _module()
    path = tmp_path / "RESOURCE_CALIBRATION_V2.json"
    calibration, plan = _documents(path)
    plan["gpu"]["workers"] = 1
    with pytest.raises(ValueError, match="GPU limits"):
        module.validate_documents(calibration, plan, calibration_path=path)
