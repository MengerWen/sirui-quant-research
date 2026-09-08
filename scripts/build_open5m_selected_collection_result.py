#!/usr/bin/env python3
"""Validate the single-date collection scope and its complete process timing."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import run_open5m_selected_date_calibration as selected


def build_result(root: Path, guard_path: Path, revision: str) -> dict:
    load = selected._load_mapping
    identity = load(root / "run_identity.json", "run identity")
    summary = load(root / "run_summary.json", "summary")
    correctness = load(root / "business_correctness.json", "correctness")
    timing = load(root / "business_timing.json", "business timing")
    business = load(root / "result.json", "business result")
    _, guard = selected.result_builder.resolve_guard_report(guard_path)
    dates = selected.read_selected_dates(Path(identity["selected_dates_path"]),
        expected_sha256=identity["selected_dates_sha256"], expected_count=200)
    day = identity["collection_only_date"]
    selected.collection_dates(dates, day)
    failures = []
    expected = load(root / "daily_supports" / f"date={day}" / "input_receipt.json", "input receipt")
    expected["business_revision"] = revision
    required_identity = {key: expected[key] for key in (
        "business_revision", "date", "universe_hash", "input_fingerprint",
        "calculation_contract_hash", "config_hash", "statistics_schema_version")}
    if selected._validate_completed_day(output_root=root, day=day,
            expected_identity=required_identity, selected_dates_sha256=identity["selected_dates_sha256"]) is None:
        failures.append("published day verification failed")
    manifest = load(root / "daily_supports/manifest.json", "manifest")
    checks = {
        "scope": summary.get("calibration_scope") == "selected_date_collection_only",
        "date_coverage": summary.get("completed_dates") == [day] and manifest.get("dates") == [day]
            and identity.get("execution_dates") == [day] and manifest.get("selected_date_count") == 200,
        "fresh_collection": summary.get("reused_dates") == [] and not summary.get("retry_records"),
        "correctness": correctness.get("passed") is True and business.get("passed") is True,
        "revision": all(row.get("business_revision") == revision for row in (identity, summary, business))
            and guard.get("git_revision") == revision,
        "business_exit": timing.get("business_exit_code") == 0,
        "children_exited": timing.get("live_computation_processes_at_end") == [],
        "guard_exit": guard.get("exit_code") == 0 and guard.get("termination_reason") is None,
        "resources": guard.get("memory_max") == "100G" and guard.get("lock_name") == "heavy_task",
        "scratch": not summary.get("scratch_orphan_files"),
        "collection_outputs_only": not any((root / name).exists() for name in (
            "runtime_parameters.json", "calibration_bundle.json", "f40_stages.json")),
    }
    watchdog = guard.get("watchdog", {})
    checks["watchdog"] = (watchdog.get("enabled") is True and watchdog.get("triggered") is False
        and watchdog.get("timeout_seconds") == 600 and watchdog.get("check_interval_seconds") == 30)
    for scope in ("scope", "parent_slice"):
        events = guard.get(scope, {}).get("events_delta", {})
        checks[f"{scope}_oom"] = not any(events.get(name, 0) for name in ("oom", "oom_kill", "oom_group_kill"))
    failures.extend(name for name, passed in checks.items() if not passed)
    wall = float(timing["business_wall_seconds"])
    clock_wall = (timing["ended_monotonic_ns"] - timing["started_monotonic_ns"]) / 1_000_000_000
    if not math.isfinite(wall) or wall <= 0 or wall != clock_wall:
        failures.append("invalid complete business timing")
    performance_passed = not failures and wall <= 60.000
    return {
        "schema_version": "open5m-selected-collection-acceptance-v1",
        "business_revision": revision, "date": day,
        "business_correctness_passed": not failures,
        "performance_passed": performance_passed,
        "passed": not failures and performance_passed,
        "business_wall_seconds": wall, "wall_limit_seconds": 60.000,
        "checks": checks, "failures": failures,
        "guard_exit_code": guard.get("exit_code"), "guard_resource_usage": guard.get("resource_usage"),
        "guard_memory_peak_bytes": guard.get("scope_memory_peak_bytes"),
        "excluded_stages": summary["excluded_stages"],
        "formal_200_date_calibration_complete": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--guard-manifest", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    args = parser.parse_args(argv)
    result = build_result(args.output_root.resolve(), args.guard_manifest, args.expected_revision)
    selected.atomic_write_json(args.output_root / "collection_acceptance.json", result)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["passed"] else 2 if result["business_correctness_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
