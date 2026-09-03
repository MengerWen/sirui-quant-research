#!/usr/bin/env python3
"""Mechanically extrapolate the approved-period runtime from a passing day."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import time
from typing import Mapping, Sequence

import pyarrow as pa
import pyarrow.ipc as pa_ipc


PERIOD_START = "2024-01-02"
PERIOD_END = "2026-06-30"
SAFETY_MULTIPLIER = 1.0


def _canonical_hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def load_trading_dates(path: Path) -> tuple[str, ...]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value, Mapping):
        value = value.get("dates")
    if not isinstance(value, list):
        raise ValueError("trading calendar artifact must contain a dates list")
    dates = tuple(str(day) for day in value if PERIOD_START <= str(day) <= PERIOD_END)
    if not dates or dates != tuple(sorted(set(dates))):
        raise ValueError("trading dates must be unique, sorted, and cover the requested range")
    return dates


def measure_pack_merge(pack_path: Path) -> tuple[float, int]:
    started = time.perf_counter()
    size = pack_path.stat().st_size
    with pack_path.open("rb") as handle:
        arrow_file = handle.read(6) == b"ARROW1"
    if arrow_file:
        visited = 0
        with pa.memory_map(str(pack_path), "r") as source:
            reader = pa_ipc.open_file(source)
            for position in range(reader.num_record_batches):
                batch = reader.get_batch(position)
                visited += len(batch.column(0)) + len(batch.column(1))
        if visited == 0:
            raise ValueError("day pack has no support arrays")
    else:
        raw = pack_path.read_bytes()
        payload = json.loads(raw)
        supports = payload.get("supports")
        if not isinstance(supports, Mapping):
            raise ValueError("day pack has no support mapping")
        json.dumps(supports, sort_keys=True, separators=(",", ":"))
    elapsed = time.perf_counter() - started
    return elapsed, size


def estimate_eta(
    run_summary: Mapping[str, object],
    *,
    trading_dates: Sequence[str],
    calendar_hash: str,
    measured_merge_seconds: float,
    measured_pack_bytes: int,
) -> dict[str, object]:
    dates = tuple(trading_dates)
    if not dates:
        raise ValueError("trading dates must not be empty")
    if measured_merge_seconds < 0.0 or measured_pack_bytes <= 0:
        raise ValueError("merge measurement and pack bytes must be positive")
    wall = float(run_summary["business_command_wall_seconds"])
    if run_summary.get("single_day_wall_pass") is not True or wall > 60.0:
        raise ValueError("ETA requires a passing single-day wall gate")
    telemetry = run_summary.get("stage_telemetry")
    if not isinstance(telemetry, Mapping) or not telemetry:
        raise ValueError("stage telemetry is required")
    stages = {str(key): float(value) for key, value in telemetry.items()}
    if any(value < 0.0 for value in stages.values()):
        raise ValueError("stage telemetry must be non-negative")
    count = len(dates)
    projected_pack_bytes = measured_pack_bytes * count
    projected_merge = measured_merge_seconds * projected_pack_bytes / measured_pack_bytes
    daily_projection = wall * count
    return {
        "schema_version": "open5m-structural-calibration-eta-v2",
        "evidence_level": "single_day_mechanical_extrapolation",
        "period": {"start": PERIOD_START, "end": PERIOD_END},
        "trading_dates": list(dates),
        "trading_day_count": count,
        "trading_calendar_sha256": calendar_hash,
        "safety_multiplier": SAFETY_MULTIPLIER,
        "passing_single_day_wall_seconds": wall,
        "measured_daily_stage_seconds": stages,
        "projected_daily_stage_seconds": {
            key: value * count for key, value in stages.items()
        },
        "per_day_projection_seconds": daily_projection,
        "merge_measurement": {
            "one_pack_seconds": measured_merge_seconds,
            "one_pack_bytes": measured_pack_bytes,
            "projected_pack_bytes": projected_pack_bytes,
            "projected_seconds": projected_merge,
            "method": "linear_by_actual_pack_bytes",
        },
        "projected_total_seconds": (daily_projection + projected_merge) * SAFETY_MULTIPLIER,
        "is_schedule_commitment": False,
    }


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-summary", type=Path, required=True)
    parser.add_argument("--trading-calendar", type=Path, required=True)
    parser.add_argument("--day-pack", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    run = json.loads(args.run_summary.read_text(encoding="utf-8"))
    dates = load_trading_dates(args.trading_calendar)
    merge_seconds, pack_bytes = measure_pack_merge(args.day_pack)
    result = estimate_eta(
        run,
        trading_dates=dates,
        calendar_hash=hashlib.sha256(args.trading_calendar.read_bytes()).hexdigest(),
        measured_merge_seconds=merge_seconds,
        measured_pack_bytes=pack_bytes,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
