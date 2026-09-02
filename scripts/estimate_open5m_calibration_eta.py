#!/usr/bin/env python3
"""Evaluate the single-day gate and mechanically extrapolate calibration ETA."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Mapping, Sequence


SINGLE_DAY_WALL_LIMIT_SECONDS = 60.0
DAILY_STAGE_FIELDS = (
    "metadata_load_seconds",
    "source_read_seconds",
    "event_replay_seconds",
    "scorer_seconds",
    "statistics_seconds",
    "serialize_seconds",
)


def evaluate_single_day_run(run: Mapping[str, object]) -> dict[str, object]:
    wall = float(run.get("business_command_wall_seconds", float("inf")))
    checks = {
        "business_exit_zero": run.get("business_exit_code") == 0,
        "launcher_exited": run.get("launcher_exited") is True,
        "business_process_exited": run.get("business_process_exited") is True,
        "result_exists": run.get("result_exists") is True,
        "guard_manifest_exists": run.get("guard_manifest_exists") is True,
        "guard_no_oom": run.get("guard_oom_kill") is False,
        "complete_full_universe": run.get("complete_full_universe") is True,
        "resume_not_used": run.get("resume_used") is False,
        "wall_limit": wall <= SINGLE_DAY_WALL_LIMIT_SECONDS,
    }
    return {
        "single_day_wall_limit_seconds": SINGLE_DAY_WALL_LIMIT_SECONDS,
        "business_command_wall_seconds": wall,
        "checks": checks,
        "passed": all(checks.values()),
    }


def estimate_eta(
    run: Mapping[str, object],
    *,
    expected_date_count: int,
    measured_merge_seconds: float,
    conservative_daily_seconds: float | None = None,
) -> dict[str, object]:
    if expected_date_count <= 0:
        raise ValueError("expected date count must be positive")
    if measured_merge_seconds < 0.0:
        raise ValueError("measured merge seconds must be non-negative")
    telemetry = run.get("stage_telemetry")
    if not isinstance(telemetry, Mapping):
        raise ValueError("stage_telemetry is required")
    measured: dict[str, float] = {}
    for field in DAILY_STAGE_FIELDS:
        if field not in telemetry:
            raise ValueError(f"missing stage telemetry: {field}")
        value = float(telemetry[field])
        if value < 0.0:
            raise ValueError(f"negative stage telemetry: {field}")
        measured[field] = value
    predicted = {field: value * expected_date_count for field, value in measured.items()}
    result: dict[str, object] = {
        "schema_version": "open5m-real-data-calibration-eta-v1",
        "evidence_level": "single_day_mechanical_extrapolation",
        "expected_date_count": expected_date_count,
        "eta_multiplier": 1.0,
        "measured_daily_stage_seconds": measured,
        "predicted_daily_stage_seconds": predicted,
        "measured_merge_seconds": float(measured_merge_seconds),
        "final_eta_seconds": float(sum(predicted.values()) + measured_merge_seconds),
        "single_day_gate": evaluate_single_day_run(run),
    }
    if conservative_daily_seconds is not None:
        if conservative_daily_seconds < 0.0:
            raise ValueError("conservative daily seconds must be non-negative")
        result["conservative_scenario"] = {
            "daily_seconds": float(conservative_daily_seconds),
            "final_eta_seconds": float(conservative_daily_seconds * expected_date_count + measured_merge_seconds),
            "changes_primary_eta": False,
        }
    return result


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-evidence", type=Path, required=True)
    parser.add_argument("--expected-date-count", type=int, required=True)
    parser.add_argument("--measured-merge-seconds", type=float, required=True)
    parser.add_argument("--conservative-daily-seconds", type=float)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    run = json.loads(args.run_evidence.read_text(encoding="utf-8"))
    result = estimate_eta(
        run,
        expected_date_count=args.expected_date_count,
        measured_merge_seconds=args.measured_merge_seconds,
        conservative_daily_seconds=args.conservative_daily_seconds,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

