"""Reproduce a failed gate from completed daily phases, without filling unmeasured costs."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(root, reference_path):
    model_path = Path(__file__).with_name("2026-10-10-performance-projection.py")
    spec = importlib.util.spec_from_file_location("performance_projection", model_path)
    model = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(model)
    inventory = read(root / "metadata/source_files.json")
    for name, item in inventory.items():
        path = root / name
        if path.stat().st_size != item["bytes"] or digest(path) != item["sha256"]:
            raise ValueError(f"transported evidence differs: {name}")
    reference = read(reference_path)
    rows = reference["dates"]
    if reference["date_count"] != 200 or len(rows) != 200:
        raise ValueError("R19 must contain all 200 dates")
    if [row["date"] for row in rows] != sorted({row["date"] for row in rows}):
        raise ValueError("R19 date order differs")
    stop = read(root / "gate_stop.json")
    if (stop["decision"] != "stop_failed_performance_gate" or stop["full_601_started"]
            or stop["formal_v2_published"] or stop["readiness_factor_computation_started"]):
        raise ValueError("recorded execution boundary differs")
    expected_cases = {"linux-test", "after", "f40"} | {
        f"compare-{mode}-{day}" for mode in ("before", "after")
        for day in (model.NORMAL, model.PRESSURE)}
    if set(stop["completed_cases"]) != expected_cases:
        raise ValueError("completed guard inventory differs")
    revision = stop["business_revision"]
    summary = read(root / "after/collection/run_summary.json")
    if (summary["business_revision"] != revision or summary["status"] != "complete"
            or summary["authorized_date_count"] != model.DATE_COUNT
            or summary["selected_dates_sha256"] != model.DATES_SHA256
            or set(summary["completed_dates"]) != {model.NORMAL, model.PRESSURE}
            or summary["retry_dates"] or summary["reused_dates"]):
        raise ValueError("complete fresh two-day inventory differs")
    guards = {}
    for case in stop["completed_cases"]:
        guard = read(root / case / "evidence/guard_manifest.actual.json")
        if guard["git_revision"] != revision or guard["exit_code"] != 0:
            raise ValueError(f"completed guard revision or exit differs: {case}")
        for owner in ("scope", "parent_slice"):
            if any(guard[owner]["events_delta"][key] != 0 for key in ("oom", "oom_kill")):
                raise ValueError(f"OOM in {case}: {owner}")
        guards[case] = {"peak_bytes": guard["scope_memory_peak_bytes"], "exit_code": 0,
                       "business_revision": revision, "oom_delta": 0, "oom_kill_delta": 0}
    comparisons = {}
    required = ("passed", "array_hashes_equal", "coverage_equal",
                "all_f40_source_identities_equal")
    disabled = ["lambda_RV.v32", "z12.ask_top5_depth", "z12.bid_top5_depth"]
    for day in (model.NORMAL, model.PRESSURE):
        for mode in ("before", "after"):
            result = read(root / mode / f"observation_comparison-{day}.json")
            if not all(result[key] for key in required):
                raise ValueError(f"observation exactness failed: {mode}/{day}")
            if mode == "after" and result["disabled_r19_only_supports"] != disabled:
                raise ValueError("disabled support inventory differs")
            if mode == "after" and not result["lambda42_positive_counts_equal"]:
                raise ValueError("per-stock lambda42 positive counts differ")
            comparisons[f"{mode}/{day}"] = result
    f40 = read(root / "f40/benchmark/result.json")
    if f40["business_revision"] != revision or not f40["passed"]:
        raise ValueError("F40 pipeline identity differs")
    stages = f40["measurements"]["workers12-components1-hybrid-cache"]["stages"]
    checks = f40["comparisons"]["workers12-components1-hybrid-cache"]
    for stage in ("episode", "anchor", "cost", "match_1"):
        for day in (model.NORMAL, model.PRESSURE):
            if not all(checks[stage][day].values()):
                raise ValueError(f"F40 support or audit differs: {stage}/{day}")
    daily = {day: read(root / "after/collection/daily_evidence" /
                      f"date={day}/collection_timing.json")["collection_and_publication_wall_seconds"]
             for day in (model.NORMAL, model.PRESSURE)}
    phases = {"collection": model.project(rows, "collection_seconds", daily[model.NORMAL],
                                           daily[model.PRESSURE], 2)}
    for stage, data in stages.items():
        field = "f40_match_seconds" if stage == "match_1" else "collection_seconds"
        phases[f"f40_{stage}"] = model.project(rows, field,
            data["daily"][model.NORMAL]["wall_seconds"],
            data["daily"][model.PRESSURE]["wall_seconds"], data["date_concurrency"])
    subtotal = sum(item["projected_601_hours"] for item in phases.values())
    if subtotal <= 15:
        raise ValueError("incomplete measurements cannot conclude failure below the limit")
    if abs(subtotal - stop["measured_daily_phase_projection_hours"]) > 1e-10:
        raise ValueError("recorded stop decision differs from the reconstructed model")
    capacity_path = root.parent / "exact-merge-b6a8292b-result.json"
    capacity = read(capacity_path)["groups"]["lambda40"]
    source_count = capacity["input_support_count"]
    return {"schema_version": "open5m-failed-performance-gate-v1", "business_revision": revision,
        "authorized_date_count": model.DATE_COUNT, "authorized_dates_sha256": model.DATES_SHA256,
        "phases": phases, "measured_daily_phase_subtotal_hours": subtotal,
        "unmeasured_reserve_hours": stop["unmeasured_reserve_hours"],
        "projection_lower_bound_with_reserve_hours": subtotal + stop["unmeasured_reserve_hours"],
        "boundary": "conditional model lower bound; not a complete runtime estimate or confidence bound",
        "unmeasured_at_this_revision": ["complete F40 cross-date reductions", "global support merge",
            "f85 cross-date estimate", "formal v2 construction, validation and publication",
            "workload changes under newly estimated F40 gates"],
        "guards": guards, "measured_peak_gib": max(item["peak_bytes"] for item in guards.values()) / 1024**3,
        "capacity": {"two_day_source_count": source_count,
            "conditional_601d_array_peak_gib": source_count * 601 / 2 * 48 / 1024**3,
            "runtime_reserve_gib": 16, "conditional_601d_total_gib": source_count * 601 / 2 * 48 / 1024**3 + 16,
            "boundary": "fixed two-day source counts transferred to 601 days; actual full inventory unmeasured"},
        "exactness": {"complete_observation_comparisons": comparisons,
            "f40_eight_stage_day_comparisons": checks},
        "input_sha256": {"r19_reference": digest(reference_path), "transport_inventory": digest(root / "metadata/source_files.json"),
            "capacity_evidence": digest(capacity_path), "projection_model": digest(model_path), "gate_reproducer": digest(Path(__file__))},
        "gate": {"passed": False, "reason": "completed daily phases alone exceed 15 hours"},
        "full_601_started": False, "formal_v2_published": False, "readiness_started": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run(args.root, args.reference)
    args.output.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                           encoding="utf-8", newline="\n")
    print(json.dumps({key: result[key] for key in ("gate", "measured_daily_phase_subtotal_hours",
                                                 "projection_lower_bound_with_reserve_hours", "measured_peak_gib")}))
