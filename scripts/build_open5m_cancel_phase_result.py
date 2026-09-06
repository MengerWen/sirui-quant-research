#!/usr/bin/env python3
"""Validate business evidence independently of benchmark performance."""
import argparse
import json
from pathlib import Path
import math
import subprocess
import pandas as pd
from run_open5m_cancel_phase_panel import atomic_json, file_hash, validate_dates, validate_day, digest, cancel_phase_registry_hash


def build_result(run_root, *, mode, revision):
    root = Path(run_root).resolve()
    if mode not in ("single_day_benchmark", "h1_evaluation", "full_history_evaluation"):
        raise ValueError("unknown result mode")
    benchmark = mode == "single_day_benchmark"
    full_history = mode == "full_history_evaluation"
    run = json.loads((root / "panel/run_manifest.json").read_text())
    guard = json.loads((root / "guard_manifest.json").read_text())
    if run["status"] != "complete" or run["revision"] != revision or run["benchmark"] != benchmark:
        raise ValueError("run status/revision/mode mismatch")
    dates = validate_dates(run["dates"], benchmark=benchmark, full_history=full_history)
    validate_dates(run["h1_dates"], full_history=full_history)
    if run["dates_hash"] != digest(list(dates)) or run["h1_dates_hash"] != digest(run["h1_dates"]):
        raise ValueError("date hashes mismatch")
    if run["registry_hash"] != cancel_phase_registry_hash():
        raise ValueError("run registry mismatch")
    if guard.get("exit_code") != 0 or guard.get("killed_by_guard") or guard.get("guard_error") or guard.get("watchdog", {}).get("triggered"):
        raise ValueError("guard/watchdog failed")
    if guard.get("scope_empty_after_cleanup") is not True:
        unit = guard.get("scope_unit")
        if guard.get("scope_empty_after_cleanup") is False or not unit:
            raise ValueError("guard has not confirmed an empty scope")
        state = subprocess.run(["systemctl", "--user", "show", unit, "--property=ActiveState", "--value"], capture_output=True, text=True, check=True).stdout.strip()
        if state not in ("inactive", "failed"):
            raise ValueError(f"business scope is still active: {state}")
    for section in ("scope", "parent_slice"):
        events = guard[section]["events_delta"]
        if any(events.get(name, 0) for name in ("oom", "oom_kill", "oom_group_kill")):
            raise ValueError("OOM evidence is nonzero")
    wall = guard["resource_usage"]["wall_seconds"]
    limit = float(run.get("performance_limit_seconds", 60))
    if not math.isfinite(limit) or limit <= 0 or limit > 60:
        raise ValueError("invalid benchmark performance limit")
    internal = run["total_business_wall_seconds"]
    if not isinstance(wall, (float, int)) or not math.isfinite(wall) or wall <= 0 or internal <= 0 or internal > wall + 2:
        raise ValueError("invalid or inconsistent guard/business timing")
    scratch = Path(run["scratch_root"])
    if not scratch.is_dir() or any(scratch.iterdir()):
        raise ValueError("scratch has missing ownership or orphan files")
    shards = sorted((root / "panel/days").iterdir())
    if [p.name for p in shards] != list(dates):
        raise ValueError("day shard inventory mismatch")
    stock_counts, telemetry = {}, {}
    for shard in shards:
        manifest = validate_day(shard)
        identity = manifest["identity"]
        if identity["revision"] != revision or identity["config_hash"] != run["config_hash"]:
            raise ValueError("day/run revision or config mismatch")
        stock_counts[shard.name] = manifest["rows"]
        telemetry[shard.name] = json.loads((shard / "telemetry.json").read_text())
    if benchmark and run["reused_days"]:
        raise ValueError("benchmark must not reuse factor results")
    if not benchmark:
        evaluation = json.loads((root / "evaluation/evaluation_manifest.json").read_text())
        if evaluation["status"] != "complete" or evaluation["dates"] != list(dates) or evaluation["revision"] != revision:
            raise ValueError("H1 evaluation identity mismatch")
        if full_history:
            completion_guard = json.loads((root / "completion/guard_manifest.json").read_text())
            business = json.loads((root / "completion/business_result.json").read_text())
            if (business.get("status") != "complete" or business.get("day_count") != len(dates)
                    or business.get("evaluation_revision") != evaluation.get("evaluation_revision")):
                raise ValueError("completion business identity mismatch")
            if (completion_guard.get("exit_code") != 0 or completion_guard.get("guard_error")
                    or completion_guard.get("killed_by_guard")
                    or completion_guard.get("watchdog", {}).get("triggered")
                    or completion_guard.get("git_revision") != business.get("report_revision")):
                raise ValueError("completion guard/revision mismatch")
            if business.get("evaluation_reused"):
                producer_guard = json.loads((root / "completion/label_evaluation/guard_manifest.json").read_text())
                if (producer_guard.get("git_revision") != evaluation["evaluation_revision"]
                        or producer_guard.get("guard_error") or producer_guard.get("killed_by_guard")
                        or producer_guard.get("watchdog", {}).get("triggered")):
                    raise ValueError("evaluation producer evidence mismatch")
                for section in ("scope", "parent_slice"):
                    if any(producer_guard[section]["events_delta"].get(k, 0)
                           for k in ("oom", "oom_kill", "oom_group_kill")):
                        raise ValueError("evaluation producer OOM")
                reuse = json.loads((root / "completion/evaluation_reuse.json").read_text())
                if (reuse.get("status") != "verified" or reuse.get("input_days_verified") != len(dates)
                        or reuse.get("evaluation_revision") != evaluation["evaluation_revision"]
                        or reuse.get("implementation_changed") is not False):
                    raise ValueError("evaluation reuse evidence incomplete")
                for item in reuse["evaluation_files"]:
                    if file_hash(root / item["path"]) != item["sha256"]:
                        raise ValueError("reused evaluation file changed")
            for section in ("scope", "parent_slice"):
                if any(completion_guard[section]["events_delta"].get(k, 0)
                       for k in ("oom", "oom_kill", "oom_group_kill")):
                    raise ValueError("completion OOM")
            required_periods = {"2024-2026Q2", "2024", "2025", "2026H1"}
            if not required_periods.issubset(evaluation.get("periods", [])):
                raise ValueError("full-history summary periods missing")
            alignment = pd.read_parquet(root / "evaluation/label_alignment.parquet")
            if (len(alignment) != 601 or alignment["missing_keys"].sum()
                    or alignment["duplicate_keys"].sum()
                    or not alignment["factor_rows"].equals(alignment["label_rows"])):
                raise ValueError("label alignment incomplete")
        for name in ("daily_ic", "period_summary", "coverage", "stability", "correlation", "decile_spread", "decile_spread_summary"):
            frame = pd.read_parquet(root / "evaluation" / f"{name}.parquet")
            if frame.empty or not (root / "evaluation" / f"{name}.csv").is_file():
                raise ValueError("H1 evaluation table is incomplete")
        index = json.loads((root / "notebooks/NOTEBOOK_INDEX.json").read_text())
        if index["factor_count"] != 24 or index["registry_hash"] != run["registry_hash"] or len(list((root / "notebooks").glob("*.ipynb"))) != 24:
            raise ValueError("H1 notebook inventory mismatch")
        for entry in index["notebooks"]:
            if file_hash(root / "notebooks" / entry["relative_path"]) != entry["sha256"]:
                raise ValueError("notebook hash mismatch")
        if not list((root / "report").glob("????-??-??-*.md")):
            raise ValueError("H1 report is missing")
    result = {"schema_version": "cancel-phase-benchmark-result-v1" if benchmark else "cancel-phase-2026h1-result-v1",
              "status": "accepted" if (not benchmark or wall <= limit) else "performance_failed",
              "business_correctness": "passed", "business_revision": revision,
              "h1_executed": not benchmark, "wall_seconds": wall, "business_wall_seconds": internal,
              "wrapper_overhead_seconds": wall - internal, "performance_limit_seconds": limit if benchmark else None,
              "resource_usage": guard["resource_usage"], "dates": list(dates), "stock_counts": stock_counts,
              "registry_hash": run["registry_hash"], "config_hash": run["config_hash"], "telemetry": telemetry,
              "reused_days": run["reused_days"], "scratch_root": str(scratch), "run_root": str(root),
              "defaults": {"workers": run["workers"], "worker_internal_threads": 1,
                           "watchdog_timeout_seconds": 900, "memory_max": "100G", "queue_depth": run["workers"] * 2},
              "h1_requires_subsequent_explicit_approval": benchmark,
              "files": [{"path": str(p.relative_to(root)), "bytes": p.stat().st_size, "sha256": file_hash(p)}
                        for p in sorted(root.rglob("*")) if p.is_file() and p.name not in ("launcher.log", "formal.log", "launcher.pid", "CANCEL_PHASE_BENCHMARK_RESULT.json", "CANCEL_PHASE_2026H1_RESULT.json", "CANCEL_PHASE_2024_2026Q2_RESULT.json") and "evidence" not in p.parts]}
    if full_history:
        result.update(schema_version="cancel-phase-full-history-result-v1",
                      evaluation_revision=evaluation["evaluation_revision"],
                      report_revision=business["report_revision"],
                      stages_seconds=business["stages_seconds"],
                      label_evaluation_resource_usage=(producer_guard["resource_usage"]
                          if business.get("evaluation_reused") else completion_guard["resource_usage"]),
                      completion_resource_usage=completion_guard["resource_usage"],
                      mode=mode, sealed=False, sync_to_wenjie="not_requested")
    name = ("CANCEL_PHASE_BENCHMARK_RESULT.json" if benchmark else
            "CANCEL_PHASE_2024_2026Q2_RESULT.json" if full_history else "CANCEL_PHASE_2026H1_RESULT.json")
    atomic_json(root / name, result)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-root", required=True)
    p.add_argument("--mode", required=True, choices=["single_day_benchmark", "h1_evaluation", "full_history_evaluation"])
    p.add_argument("--revision", required=True)
    a = p.parse_args()
    result = build_result(a.run_root, mode=a.mode, revision=a.revision)
    print(json.dumps({"status": result["status"], "wall_seconds": result["wall_seconds"]}), flush=True)
