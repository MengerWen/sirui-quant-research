#!/usr/bin/env python3
"""Validate immutable server canaries and freeze calibration/resource plan artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping


GIB = 1024**3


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


def _guard(pointer: Path) -> tuple[Path, Mapping[str, Any]]:
    target = Path(pointer.read_text(encoding="utf-8").strip())
    return target, _load(target)


def _guard_check(pointer: Path) -> dict[str, Any]:
    path, guard = _guard(pointer)
    scope_events = dict(guard["scope"]["events_delta"])
    parent_events = dict(guard["parent_slice"]["events_delta"])
    event_keys = ("high", "max", "oom", "oom_kill")
    return {
        "path": str(path), "sha256": _sha256(path), "exit_code": guard["exit_code"],
        "scope_events": scope_events, "parent_events": parent_events,
        "memory_peak_bytes": guard["resource_usage"]["memory_peak_bytes"],
        "swap_peak_bytes": guard["resource_usage"]["swap_peak_bytes"],
        "average_effective_cores": guard["resource_usage"]["average_effective_cores"],
        "pass": (
            guard["exit_code"] == 0
            and all(int(scope_events.get(key, 0)) == 0 for key in event_keys)
            and all(int(parent_events.get(key, 0)) == 0 for key in event_keys)
            and int(guard["resource_usage"]["swap_peak_bytes"]) == 0
            and int(guard["resource_usage"]["memory_peak_bytes"]) <= 72 * GIB
        ),
    }


def _write_new(path: Path, payload: Mapping[str, Any]) -> None:
    if path.exists():
        raise RuntimeError(f"immutable resource artifact already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _grid_by_workers(canary: Mapping[str, Any]) -> dict[int, Mapping[str, Any]]:
    return {int(item["workers"]): item for item in canary["grid"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment-manifest", type=Path, required=True)
    parser.add_argument("--ae-comparison", type=Path, required=True)
    parser.add_argument("--ae-guard-pointer", type=Path, required=True)
    parser.add_argument("--xgboost-canary", type=Path, required=True)
    parser.add_argument("--xgboost-guard-pointer", type=Path, required=True)
    parser.add_argument("--pspline-canary", type=Path, required=True)
    parser.add_argument("--pspline-guard-pointer", type=Path, required=True)
    parser.add_argument("--mixed-canary", type=Path, required=True)
    parser.add_argument("--mixed-guard-pointer", type=Path, required=True)
    parser.add_argument("--pspline-full", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    environment = _load(args.environment_manifest)
    ae = _load(args.ae_comparison)
    xgboost = _load(args.xgboost_canary)
    pspline = _load(args.pspline_canary)
    mixed = _load(args.mixed_canary)
    pspline_full = _load(args.pspline_full)
    xgb_grid = _grid_by_workers(xgboost)
    pspline_grid = _grid_by_workers(pspline)
    guards = {
        "ae": _guard_check(args.ae_guard_pointer),
        "xgboost": _guard_check(args.xgboost_guard_pointer),
        "pspline": _guard_check(args.pspline_guard_pointer),
        "mixed": _guard_check(args.mixed_guard_pointer),
    }
    xgb_speedup = float(xgb_grid[1]["wall_seconds"]) / float(xgb_grid[12]["wall_seconds"])
    checks = {
        "environment_identity": (
            environment["cpu"]["effective_cpu_count"] == 16
            and environment["cgroup"]["effective_memory_high_bytes"] == 120 * GIB
            and environment["cgroup"]["effective_memory_max_bytes"] == 128 * GIB
            and environment["gpu"]["name"] == "NVIDIA RTX A6000"
        ),
        "ae_determinism": bool(ae["determinism_pass"]),
        "ae_speedup_at_least_4x": float(ae["gpu_speedup"]) >= 4.0,
        "ae_gpu_utilization_at_least_50_percent": float(ae["gpu_utilization_mean_percent"]) >= 50.0,
        "xgboost_parallel_hashes": bool(xgboost["all_parallel_results_match_serial"]),
        "xgboost_12_worker_speedup_at_least_8x": xgb_speedup >= 8.0,
        "xgboost_12_worker_effective_cores_at_least_9": float(xgb_grid[12]["average_effective_cores"]) >= 9.0,
        "pspline_parallel_hashes": bool(pspline["all_parallel_results_match_serial"]),
        "pspline_selected_concurrency_two": int(pspline["selected_workers_fastest_within_5_percent_lowest_resources"]) == 2,
        "pspline_full_peak_below_16_gib": int(pspline_full["peak_rss_kib"]) * 1024 < 16 * GIB,
        "mixed_hashes": bool(mixed["serial_parallel_hashes_equal"]),
        "all_guard_limits": all(item["pass"] for item in guards.values()),
    }
    calibration: dict[str, Any] = {
        "schema_version": "intraday_ml_resource_calibration_v1", "study_id": None,
        "measurement_host": environment["host"]["hostname"],
        "environment_manifest": {"path": str(args.environment_manifest), "sha256": _sha256(args.environment_manifest)},
        "source_artifacts": {
            name: {"path": str(path), "sha256": _sha256(path)}
            for name, path in {
                "ae_comparison": args.ae_comparison, "xgboost_canary": args.xgboost_canary,
                "pspline_canary": args.pspline_canary, "mixed_canary": args.mixed_canary,
                "pspline_full": args.pspline_full,
            }.items()
        },
        "ae": ae, "xgboost": xgboost, "pspline": pspline, "mixed": mixed,
        "guards": guards, "acceptance_checks": checks,
        "status": "pass" if all(checks.values()) else "failed",
        "restricted_label_roles_opened": [], "formal_research_run_started": False,
    }
    calibration_path = args.output_root / "RESOURCE_CALIBRATION.json"
    _write_new(calibration_path, calibration)
    if calibration["status"] != "pass":
        print(json.dumps({"status": "failed", "checks": checks}, sort_keys=True))
        return 2
    resource_plan: dict[str, Any] = {
        "schema_version": "intraday_ml_resource_plan_v1", "study_id": None,
        "calibration": {"path": str(calibration_path), "sha256": _sha256(calibration_path)},
        "cpu": {"scope_quota_cores": 14, "dispatch_slots": 12, "per_model_library_threads": 1},
        "memory": {"dispatch_budget_bytes": 72 * GIB, "pause_dispatch_bytes": 80 * GIB, "resume_dispatch_bytes": 72 * GIB, "hard_terminate_bytes": 96 * GIB, "swap_max_bytes": 0},
        "gpu": {"workers": 1, "device": "cuda:0", "memory_budget_bytes": 24 * GIB, "exclusive_lock": "gpu0", "allowed_families": ["ae_ridge", "raw_plus_ae_ridge"]},
        "family_limits": {"pspline_gam_max_concurrency": 2, "all_other_cpu_max_concurrency": 12},
        "scheduler": {"backend": "process", "upward_adaptation": "forbidden_after_freeze", "safety_down_throttle": "allowed_and_logged"},
        "down_throttle_numeric_invariance": "only wall time may change; task ID, seed, input hash, result hash and result ordering remain invariant",
        "freeze_status": "frozen",
    }
    plan_path = args.output_root / "RESOURCE_PLAN.json"
    _write_new(plan_path, resource_plan)
    print(json.dumps({
        "status": "pass", "resource_calibration": str(calibration_path),
        "resource_calibration_sha256": _sha256(calibration_path),
        "resource_plan": str(plan_path), "resource_plan_sha256": _sha256(plan_path),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
