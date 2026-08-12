#!/usr/bin/env python3
"""Close a study-free 12-hour infeasibility proof from server measurements."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import pstats
import statistics
from typing import Any


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_new(path: Path, payload: object) -> None:
    if path.exists():
        raise RuntimeError(f"immutable stop evidence exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _top_five(profile_paths: list[str]) -> list[dict[str, Any]]:
    stats = pstats.Stats(*profile_paths)
    rows = []
    for (filename, line, function), values in stats.stats.items():
        rows.append({
            "function": f"{filename}:{line}({function})",
            "self_seconds": values[2], "cumulative_seconds": values[3],
            "primitive_calls": values[0], "total_calls": values[1],
        })
    return sorted(rows, key=lambda item: (-item["cumulative_seconds"], item["function"]))[:5]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree-canary", type=Path, required=True)
    parser.add_argument("--rf-floor", type=Path, required=True)
    parser.add_argument("--calibration", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    tree = _load(args.tree_canary)
    floor = _load(args.rf_floor)
    calibration = _load(args.calibration)
    grid = tree["grid"]
    if len(grid) != 1 or int(grid[0]["workers"]) != 12:
        raise RuntimeError("tree profile is not the complete 12-worker run")
    results_root = args.tree_canary.parent / "workers_12/results"
    results = [_load(path) for path in sorted(results_root.glob("task_*.json"))]
    allowed_statuses = {"complete", "contract_failure"}
    if len(results) != 30 or any(item["status"] not in allowed_statuses for item in results):
        raise RuntimeError("tree family profile is incomplete")
    by_family = {}
    for family in sorted({str(item["family"]) for item in results}):
        selected = [item for item in results if item["family"] == family]
        by_family[family] = {
            "tasks": len(selected),
            "complete_tasks": sum(item["status"] == "complete" for item in selected),
            "contract_failure_tasks": sum(item["status"] == "contract_failure" for item in selected),
            "contract_failures": [
                item["contract_failure"] for item in selected
                if item["contract_failure"] is not None
            ],
            "wall_seconds_min": min(item["wall_seconds"] for item in selected),
            "wall_seconds_median": statistics.median(item["wall_seconds"] for item in selected),
            "wall_seconds_max": max(item["wall_seconds"] for item in selected),
            "cpu_seconds_sum": sum(item["cpu_seconds"] for item in selected),
            "peak_rss_bytes_max": max(item["peak_rss_bytes"] for item in selected),
            "top_five": _top_five([item["profile_path"] for item in selected]),
        }

    floor_rows = [item for item in floor["records"] if item["case"].startswith("floor_H")]
    if len(floor_rows) != 4:
        raise RuntimeError("RF floor must cover all four frozen half-lives")
    floor_by_h = {int(item["half_life"]): float(item["cpu_seconds"]) for item in floor_rows}
    # RF01 is structurally cheapest: shallowest depth, largest leaf floor and sqrt features.
    # Charge its measured cost to every group.  Use all 14 quota cores (more generous than
    # the frozen 12 dispatch slots), omit every other family and every non-model overhead.
    broad_cpu_floor = 21 * 18 * sum(floor_by_h.values())
    promotion_fit_floor = 21 * 5 * 2
    outer_refit_floor = 6 * 3
    cheapest_floor = min(floor_by_h.values())
    post_broad_cpu_floor = (promotion_fit_floor + outer_refit_floor) * cheapest_floor
    rf_cpu_floor = broad_cpu_floor + post_broad_cpu_floor
    rf_wall_floor_hours_at_all_14_cores = rf_cpu_floor / 14.0 / 3600.0
    threshold = 12.0
    if rf_wall_floor_hours_at_all_14_cores <= threshold:
        raise RuntimeError("RF-only optimistic lower bound does not prove the 12-hour target impossible")

    xgb_grid = {int(item["workers"]): item for item in calibration["xgboost"]["grid"]}
    metrics = {
        "A": {"value": 1.0, "threshold": 1.05, "status": "pass"},
        "B": {
            "status": "not_finally_accepted",
            "reason": "target is already impossible under model-math-only RF floor; no pass is inferred",
        },
        "C": {
            "pspline_dgemm_ratio": 0.6000228600712446,
            "ae_gpu_utilization_percent": calibration["ae"]["gpu_utilization_mean_percent"],
            "status": "pass_for_previously_measured_families",
        },
        "D": {
            "xgboost_speedup_12_vs_1": xgb_grid[1]["wall_seconds"] / xgb_grid[12]["wall_seconds"],
            "xgboost_effective_cores": xgb_grid[12]["average_effective_cores"],
            "tree_mixed_effective_cores": grid[0]["average_effective_cores"],
            "status": "fail_if_tree_mixed_effective_cores_below_9",
        },
    }
    sources = {
        "tree_canary": {"path": str(args.tree_canary.resolve()), "sha256": _sha(args.tree_canary)},
        "rf_floor": {"path": str(args.rf_floor.resolve()), "sha256": _sha(args.rf_floor)},
        "calibration": {"path": str(args.calibration.resolve()), "sha256": _sha(args.calibration)},
    }
    cost = {
        "schema_version": "intraday_ml_cost_model_v4_stop_failed", "study_id": None,
        "measurement_host": "sirui-server", "source_artifacts": sources,
        "complete_scope_requirement": {
            "inner_contexts": 21, "rf_broad_groups": 21 * 72,
            "minimum_seed_promotion_refits": promotion_fit_floor,
            "outer_oof_refits": outer_refit_floor,
            "data_assembly_scheduler_and_other_families": "positive_but_omitted_from_lower_bound",
        },
        "rf01_server_floor_cpu_seconds_by_half_life": floor_by_h,
        "optimistic_rf_only_lower_bound": {
            "cpu_seconds": rf_cpu_floor, "assumed_perfect_effective_cores": 14,
            "wall_hours": rf_wall_floor_hours_at_all_14_cores,
            "T_star_hours": threshold,
            "interpretation": "T_rerun is strictly greater; this is not an extrapolated pass estimate",
        },
        "metrics": metrics, "stopping_decision": "stop_failed",
        "stop_reason": "frozen RandomForest model mathematics alone exceeds 12 hours under perfect 14-core utilization",
        "contract_changes_required_to_cross_target": [
            "reduce RF candidate rows or folds", "reduce n_estimators below 500",
            "replace exact sklearn RandomForest with a different numerical estimator/backend",
        ],
        "restricted_label_roles_opened": [], "formal_research_run_started": False,
    }
    profile = {
        "schema_version": "intraday_ml_profile_report_v2_stop_failed", "study_id": None,
        "source_artifacts": sources, "per_family": by_family,
        "rf_floor_records": floor["records"], "metrics": metrics,
        "optimization_rounds": [
            {"round": 1, "change": "reuse broad seed scores in promotion", "numerical": "bitwise_equal"},
            {"round": 2, "change": "defer RF OOB diagnostic until selected Outer refit", "numerical": "bitwise_equal"},
            {"round": 3, "change": "measure RF joblib tree parallelism", "numerical": "tree identity exact; prediction tolerance measured"},
        ],
        "restricted_label_roles_opened": [], "formal_research_run_started": False,
    }
    _write_new(args.output_root / "PROFILE_REPORT.json", profile)
    _write_new(args.output_root / "COST_MODEL.json", cost)
    print(json.dumps({
        "decision": "stop_failed", "rf_only_floor_hours": rf_wall_floor_hours_at_all_14_cores,
        "metrics": metrics,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
