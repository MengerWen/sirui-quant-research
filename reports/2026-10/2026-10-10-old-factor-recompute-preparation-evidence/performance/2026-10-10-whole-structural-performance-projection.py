"""用已封存的两日计时和 R19 逐日分布重建结构定标外推。"""
from __future__ import annotations

import hashlib
import heapq
import json
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parent
NORMAL, PRESSURE = "2025-04-02", "2024-12-30"
DATE_COUNT = 601


def read(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8-sig"))


def project(rows, field, normal_seconds, pressure_seconds, concurrency=2):
    source = {row["date"]: row for row in rows}
    x0, x1 = (source[day][field] for day in (NORMAL, PRESSURE))
    durations = [normal_seconds + (pressure_seconds - normal_seconds) *
                 (row[field] - x0) / (x1 - x0) for row in rows]
    assert min(durations) > 0
    slots = [(0., i) for i in range(concurrency)]
    for seconds in durations:
        started, slot = heapq.heappop(slots)
        heapq.heappush(slots, (started + seconds, slot))
    finish = max(row[0] for row in slots)
    return {"historical_field": field, "historical_normal_seconds": x0,
            "historical_pressure_seconds": x1, "measured_normal_seconds": normal_seconds,
            "measured_pressure_seconds": pressure_seconds, "concurrency": concurrency,
            "mapped_mean_seconds": statistics.mean(durations), "mapped_min_seconds": min(durations),
            "mapped_max_seconds": max(durations), "two_slot_200_reference_wall_seconds": finish,
            "projected_601_hours": finish * DATE_COUNT / len(rows) / 3600}


def main():
    reference = read("r19-reference/per-date-timings.json")
    rows = reference["dates"]
    assert len(rows) == reference["date_count"] == 200
    assert [row["date"] for row in rows] == sorted({row["date"] for row in rows})
    pipeline = read("f40-pipeline/benchmark/result.json")
    collection = read("collection-overlap/collection/result.json")
    reductions = read("f40-reduction/benchmark/result.json")
    global_merge = read("global-merge/benchmark/result.json")
    assert all(result["passed"] is True for result in (pipeline, collection, reductions, global_merge))
    phase = {}
    timing_names = ["collection-overlap/collection/daily_evidence/date=" + day + "/collection_timing.json"
                    for day in (NORMAL, PRESSURE)]
    y0, y1 = (read(name)["collection_and_publication_wall_seconds"] for name in timing_names)
    phase["collection"] = project(rows, "collection_seconds", y0, y1)
    for stage, result in pipeline["measurements"]["workers12-components1-days2"]["stages"].items():
        a, b = (result["daily"][day]["wall_seconds"] for day in (NORMAL, PRESSURE))
        phase["f40_" + stage] = project(rows,
            "f40_match_seconds" if stage == "match_1" else "collection_seconds", a, b)
    # 两日完整归约的线性工作量转移不构成 601 日排序或峰值内存上界。
    phase["f40_exact_reductions"] = {
        "measured_two_date_seconds": sum(row["wall_seconds"] for row in reductions["stages"].values()),
        "projected_601_hours": sum(row["wall_seconds"] for row in reductions["stages"].values()) * DATE_COUNT / 2 / 3600,
        "model": "two-date complete reduction times 601/2"}
    merge_seconds = global_merge["measurements"]["single-pass"]["wall_seconds"]
    phase["five_global_supports"] = {"measured_two_date_seconds": merge_seconds,
        "projected_601_hours": merge_seconds * DATE_COUNT / 2 / 3600,
        "model": "two-date complete global merge times 601/2"}
    subtotal = sum(row["projected_601_hours"] for row in phase.values())
    plan_collection_mean = y0 + (y1-y0) * (155-94) / (2236-94)
    plan_collection = plan_collection_mean * DATE_COUNT / 2 / 3600
    inputs = ["r19-reference/per-date-timings.json", "f40-pipeline/benchmark/result.json",
              "collection-overlap/collection/result.json", "f40-reduction/benchmark/result.json",
              "global-merge/benchmark/result.json", *timing_names]
    output = {"schema_version": "whole_structural_calibration_performance_projection_v2",
        "authorized_date_count": DATE_COUNT,
        "authorized_dates_sha256": "1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1",
        "input_sha256": {name: hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in inputs},
        "model_source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "models": {"daily_mapping": "y=y_normal+(y_pressure-y_normal)*(x-x_normal)/(x_pressure-x_normal)",
                   "schedule": "chronological 200-day reference; assign each next duration to earliest of two slots; makespan*601/200",
                   "references": "collection from original daily summaries; matching from original cold receipts including reused immutable stages"},
        "r19_reference": {"collection_mean_seconds": statistics.mean(row["collection_seconds"] for row in rows),
                          "cold_matching_mean_seconds": statistics.mean(row["f40_match_seconds"] for row in rows),
                          "matching_source_counts": {kind: sum(row["f40_origin"] == kind for row in rows)
                               for kind in sorted({row["f40_origin"] for row in rows})}},
        "phases": phase, "measured_phase_subtotal_hours": subtotal,
        "plan_reference_optimistic": {"reference_normal_seconds": 94, "reference_pressure_seconds": 2236,
            "reference_mean_seconds": 155, "collection_capacity_only_hours": plan_collection,
            "phase_subtotal_hours": subtotal - phase["collection"]["projected_601_hours"] + plan_collection,
            "boundary": "ideal two-slot capacity; no chronological plan-reference vector available"},
        "unmeasured": ["601-date final runtime construction, v2 validation and publication",
                       "601-date sorting and peak memory", "newly estimated gates and their later-stage workloads"],
        "assumptions": ["two-date observed contention transfers to the historical duration distribution",
                        "serialized Doris SQL lock stays enabled; modeled tasks do not imply extra SQL concurrency",
                        "anchor, episode and cost use collection duration as a workload proxy",
                        "frozen R19 gates differ from the new 601-date estimates",
                        "linear cross-date reduction transfer is conditional and does not bound sorting growth",
                        "two-point timing transfer and selected 200-day distribution are not a confidence interval"],
        "gate": {"whole_calibration_limit_hours": 15, "passed": False,
                 "reason": "conditional modeled subtotal already exceeds 15 hours; unmeasured stages remain"},
        "new_runtime_parameters_published": False, "full_601_calibration_started": False}
    assert subtotal > 15
    target = ROOT / "whole-phase-projection.json"
    target.write_text(json.dumps(output, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"subtotal_hours": subtotal,
                      "plan_reference_optimistic_hours": output["plan_reference_optimistic"]["phase_subtotal_hours"]}))


if __name__ == "__main__":
    main()
