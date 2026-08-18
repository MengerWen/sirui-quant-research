from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts/validate_intraday_ml_resource_plan.py"
GIB = 1024**3
REQUIRED_FAMILIES = (
    "raw_ridge", "raw_lasso", "raw_elastic_net", "adaptive_lasso",
    "sparse_group_lasso", "pcr_ridge", "weighted_pls", "regression_tree",
    "pspline_gam", "ae_ridge", "raw_plus_ae_ridge",
    "hist_gbrt", "lightgbm", "xgboost",
)
GPU_FAMILIES = {"ae_ridge", "raw_plus_ae_ridge", "lightgbm", "xgboost"}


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
        "synthetic_or_sampled_data_used": False,
        "selected_dispatch_slots": 8,
        "measured_worker_counts": [1, 4, 8, 12],
        "families": {
            family: {
                "cpu_tokens": 8 if family in {"lightgbm", "xgboost"} else 1,
                "memory_token_bytes": 512 * 1024**2,
                "gpu_tokens": int(family in GPU_FAMILIES),
                "max_concurrency": 1 if family in GPU_FAMILIES else 8,
                "measured_heaviest_unit_seconds": 1.0,
            }
            for family in REQUIRED_FAMILIES
        },
        "structural_diagnosis": {
            "cpu_tokens": 8, "gpu_tokens": 1,
            "memory_token_bytes": 8 * GIB, "cpu_workers": 8,
            "max_concurrency": 1, "measured_maximum_wall_seconds": 160.0,
            "measured_peak_rss_bytes": 5 * GIB,
        },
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
        "cpu": {
            "scope_quota_cores": 14, "dispatch_slots": 8,
            "per_model_library_threads": 1,
            "gpu_booster_host_threads": 8,
            "gpu_booster_cpu_tokens": 8,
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
        "family_limits": {
            family: {
                "cpu_tokens": 8 if family in {"lightgbm", "xgboost"} else 1,
                "max_concurrency": 1 if family in GPU_FAMILIES else 8,
                "memory_token_bytes": 512 * 1024**2,
                "gpu_tokens": int(family in GPU_FAMILIES),
            }
            for family in REQUIRED_FAMILIES
        },
        "structural_diagnosis_limit": {
            "cpu_tokens": 8, "gpu_tokens": 1,
            "memory_token_bytes": 8 * GIB, "cpu_workers": 8,
            "max_concurrency": 1,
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


def test_v2_plan_accepts_measured_cpu_and_gpu_family_policy(tmp_path: Path) -> None:
    module = _module()
    path = tmp_path / "RESOURCE_CALIBRATION_V2.json"
    calibration, plan = _documents(path)
    module.validate_documents(calibration, plan, calibration_path=path)


def test_v2_plan_rejects_disabling_the_frozen_gpu_lane(tmp_path: Path) -> None:
    module = _module()
    path = tmp_path / "RESOURCE_CALIBRATION_V2.json"
    calibration, plan = _documents(path)
    plan["gpu"]["workers"] = 0
    with pytest.raises(ValueError, match="GPU limits"):
        module.validate_documents(calibration, plan, calibration_path=path)


def test_v2_plan_rejects_unmeasured_dispatch_slots(tmp_path: Path) -> None:
    module = _module()
    path = tmp_path / "RESOURCE_CALIBRATION_V2.json"
    calibration, plan = _documents(path)
    calibration["selected_dispatch_slots"] = 10
    with pytest.raises(ValueError, match="measured calibration point"):
        module.validate_documents(calibration, plan, calibration_path=path)
