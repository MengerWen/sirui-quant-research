"""按已核验的 R19 逐日分布外推完整结构定标，含未测成本留量。"""
from __future__ import annotations

import argparse
import hashlib
import heapq
import json
from pathlib import Path
import statistics

NORMAL, PRESSURE = "2025-04-02", "2024-12-30"
DATE_COUNT = 601
DATES_SHA256 = "1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1"


def project(rows, field, normal, pressure, concurrency):
    source = {row["date"]: row for row in rows}
    x0, x1 = (source[day][field] for day in (NORMAL, PRESSURE))
    durations = [normal+(pressure-normal)*(row[field]-x0)/(x1-x0) for row in rows]
    if min(durations) <= 0:
        raise ValueError("two-point transfer produces a nonpositive daily duration")
    slots = [(0., i) for i in range(concurrency)]
    for seconds in durations:
        started, slot = heapq.heappop(slots)
        heapq.heappush(slots, (started+seconds, slot))
    return {"historical_field": field, "historical_normal_seconds": x0,
        "historical_pressure_seconds": x1, "normal_seconds": normal, "pressure_seconds": pressure,
        "concurrency": concurrency, "mapped_mean_seconds": statistics.mean(durations),
        "reference_200d_makespan_seconds": max(row[0] for row in slots),
        "projected_601_hours": max(row[0] for row in slots)*DATE_COUNT/len(rows)/3600}


def run(measurement_path, reference_path):
    measurement = json.loads(measurement_path.read_text(encoding="utf-8-sig"))
    reference = json.loads(reference_path.read_text(encoding="utf-8-sig"))
    rows = reference["dates"]
    if len(rows) != 200 or reference["date_count"] != 200:
        raise ValueError("R19 reference inventory differs")
    if len(rows) != 200 or [row["date"] for row in rows] != sorted({row["date"] for row in rows}):
        raise ValueError("R19 reference must contain all 200 chronological dates")
    if measurement["authorized_dates_sha256"] != DATES_SHA256 or measurement["authorized_date_count"] != DATE_COUNT:
        raise ValueError("projection date inventory differs from the authorized 601 days")
    phases = {}
    for name, timing in measurement["daily_phases"].items():
        phases[name] = project(rows, timing["historical_field"], timing["normal_seconds"],
            timing["pressure_seconds"], timing["concurrency"])
    for name, seconds in measurement["linear_phases_seconds"].items():
        if seconds <= 0:
            raise ValueError("complete two-date phase time must be positive")
        phases[name] = {"measured_two_date_seconds": seconds, "projected_601_hours": seconds*DATE_COUNT/2/3600,
            "model": "complete two-date workload times 601/2"}
    subtotal = sum(row["projected_601_hours"] for row in phases.values())
    reserve = float(measurement["unmeasured_reserve_hours"])
    if reserve < 2:
        raise ValueError("whole-calibration projection requires at least two hours of stated reserve")
    peak_estimate = measurement["largest_cross_date_source_count"]*DATE_COUNT/2*48/1024**3+16
    guards = measurement["guards"]
    required_checks = {"support_arrays", "coverage", "f40_facts", "f40_stock_audits",
        "lambda42_positive_counts", "r19_only_supports_disabled", "f85_cross_date_estimator"}
    if not guards or set(measurement["exactness_checks"]) != required_checks:
        raise ValueError("whole-calibration projection exactness or resource evidence is incomplete")
    checks = {"complete_two_date_canary": measurement["complete_two_date_canary_passed"],
        "all_exactness_checks": all(measurement["exactness_checks"].values()),
        "same_business_revision": all(row["business_revision"] == measurement["business_revision"] for row in guards),
        "all_guards_exit_zero": all(row["exit_code"] == 0 for row in guards),
        "no_oom": all(row["oom_delta"] == 0 and row["oom_kill_delta"] == 0 for row in guards),
        "measured_peak_within_90gib": max(row["peak_bytes"] for row in guards)/1024**3 <= 90,
        "estimated_reduction_peak_within_90gib": peak_estimate <= 90,
        "whole_projection_within_15h": subtotal+reserve <= 15}
    return {"business_revision": measurement["business_revision"], "authorized_date_count": DATE_COUNT,
        "authorized_dates_sha256": DATES_SHA256, "phases": phases,
        "measured_phase_subtotal_hours": subtotal, "unmeasured_reserve_hours": reserve,
        "whole_calibration_projection_hours": subtotal+reserve,
        "reduction_peak_estimate_gib": peak_estimate,
        "input_sha256": {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in (measurement_path, reference_path)},
        "projection_source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "assumptions": ["affine two-point timing transfer over the verified R19 daily vector",
            "chronological earliest-slot scheduling, then makespan times 601/200",
            "frozen R19 F40 gates may differ from the 601-date estimates",
            "linear reduction transfer is conditional and does not bound 601-way merge time",
            "two hours reserve covers unmeasured v2 publication and later-gate workload variation",
            "source-count memory capacity excludes deduplication; actual inventory is checked before reduction"],
        "gate": {"checks": checks, "passed": all(checks.values())}, "full_601_calibration_started": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--measurement", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("projection output already exists")
    result = run(args.measurement, args.reference)
    args.output.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2)+"\n", encoding="utf-8", newline="\n")
    print(json.dumps({"whole_hours": result["whole_calibration_projection_hours"], "gate": result["gate"]}))
