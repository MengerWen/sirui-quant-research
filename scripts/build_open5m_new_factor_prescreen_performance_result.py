#!/usr/bin/env python3
"""Build the fail-closed two-run result for the P0 single-day performance gate."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Mapping, NamedTuple, Sequence

import yaml


SCHEMA_VERSION = "new-factor-actual-only-prescreen-performance-v1"
RESULT_SCHEMA_VERSION = "new-factor-actual-only-prescreen-performance-result-v1"
RUNNER_SCHEMA_VERSION = "new-factor-prescreen-actual-only-runner-v1"
REQUIRED_STAGE_IDS = (
    "l2_query_extract",
    "parse_normalize",
    "shared_lifecycle_prestate",
    "c1_order_fingerprint",
    "c3_cross_stock_scan",
    "c7_execution_geometry",
    "write_render_validate_hash",
)
REQUIRED_CANDIDATES = ("C1.1", "C1.3", "C1.4", "C3.2", "C3.3", "C7.1")
REQUIRED_ARTIFACTS = (
    "run_manifest.json",
    "quality.json",
    "candidate_summary.parquet",
    "shape_bins.parquet",
    "actual_summary.parquet",
    "daily_persistence.parquet",
    "top_modes.parquet",
    "PRESCREEN_RESULT.json",
    "mechanism_prescreen.html",
    "performance/stage_metrics.parquet",
    "evidence/SHA256SUMS",
)
CORRECTNESS_KEYS = (
    "candidate_inventory",
    "actual_inventory",
    "count_conservation",
    "one_observation_per_order",
    "machine_table_schema",
    "report_traceability",
    "artifact_hashes",
)


class PerformanceContract(NamedTuple):
    benchmark_date: str
    required_stage_ids: tuple[str, ...]
    required_candidates: tuple[str, ...]
    required_artifacts: tuple[str, ...]
    fresh_output_root_required: bool
    resume_allowed: bool
    intermediate_cache_allowed: bool
    analysis_mode: str
    randomization_replicates: int
    cold_end_to_end_wall_seconds: float
    max_cold_run_relative_difference: float
    peak_rss_bytes: int
    l2_queries_per_table: Mapping[str, int]
    source_path: Path


def _mapping(value: object, *, name: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a mapping")
    return {str(key): item for key, item in value.items()}


def load_performance_contract(path: str | Path) -> PerformanceContract:
    source = Path(path).expanduser().resolve()
    raw = _mapping(yaml.safe_load(source.read_text(encoding="utf-8")), name="contract")
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported new-factor prescreen performance schema")
    stages = tuple(str(value) for value in raw.get("required_stage_ids", ()))
    candidates = tuple(str(value) for value in raw.get("required_candidates", ()))
    artifacts = tuple(str(value) for value in raw.get("required_artifacts", ()))
    gates = _mapping(raw.get("gates"), name="gates")
    queries = _mapping(gates.get("l2_queries_per_table"), name="l2_queries_per_table")
    if (
        raw.get("benchmark_date") != "2026-04-01"
        or stages != REQUIRED_STAGE_IDS
        or candidates != REQUIRED_CANDIDATES
        or artifacts != REQUIRED_ARTIFACTS
        or raw.get("fresh_output_root_required") is not True
        or raw.get("resume_allowed") is not False
        or raw.get("intermediate_cache_allowed") is not False
        or raw.get("notebook_included") is not False
        or raw.get("analysis_mode") != "actual_only"
        or int(raw.get("randomization_replicates", -1)) != 0
        or queries != {"order": 2, "trade": 2, "cancel": 1}
    ):
        raise ValueError("single-day prescreen workload is not frozen")
    wall = float(gates.get("cold_end_to_end_wall_seconds", -1))
    variation = float(gates.get("max_cold_run_relative_difference", -1))
    peak = int(gates.get("peak_rss_bytes", -1))
    if wall != 30.0 or variation != 0.05 or peak != 100 * 1024**3:
        raise ValueError("single-day prescreen thresholds are not frozen")
    return PerformanceContract(
        benchmark_date="2026-04-01",
        required_stage_ids=stages,
        required_candidates=candidates,
        required_artifacts=artifacts,
        fresh_output_root_required=True,
        resume_allowed=False,
        intermediate_cache_allowed=False,
        analysis_mode="actual_only",
        randomization_replicates=0,
        cold_end_to_end_wall_seconds=wall,
        max_cold_run_relative_difference=variation,
        peak_rss_bytes=peak,
        l2_queries_per_table={"order": 2, "trade": 2, "cancel": 1},
        source_path=source,
    )


def _stage_ids(run: Mapping[str, object]) -> tuple[str, ...]:
    stages = run.get("stages")
    if not isinstance(stages, list):
        return ()
    return tuple(
        str(row.get("stage_id", ""))
        for row in stages
        if isinstance(row, Mapping)
    )


def _run_correct(run: Mapping[str, object]) -> bool:
    value = run.get("correctness")
    if not isinstance(value, Mapping):
        return False
    return set(value) == set(CORRECTNESS_KEYS) and all(
        value.get(key) is True for key in CORRECTNESS_KEYS
    )


def _artifact_complete(run: Mapping[str, object], contract: PerformanceContract) -> bool:
    value = run.get("artifacts")
    return bool(
        isinstance(value, Mapping)
        and set(value) == set(contract.required_artifacts)
        and all(
            isinstance(value.get(name), str) and len(str(value.get(name))) == 64
            for name in contract.required_artifacts
        )
    )


def evaluate_performance_runs(
    *,
    contract: PerformanceContract,
    runs: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    values = [dict(run) for run in runs]
    run_count_ok = len(values) in {2, 3}
    identity = run_count_ok and all(
        run.get("schema_version") == RUNNER_SCHEMA_VERSION
        and run.get("status") == "complete"
        and run.get("mode") == "cold_e2e"
        and run.get("analysis_mode") == contract.analysis_mode
        and run.get("benchmark_date") == contract.benchmark_date
        for run in values
    )
    stage_inventory = identity and all(
        _stage_ids(run) == contract.required_stage_ids
        and all(
            isinstance(stage, Mapping) and stage.get("status") == "success"
            for stage in run.get("stages", [])
        )
        for run in values
    )
    candidate_inventory = identity and all(
        tuple(str(value) for value in run.get("candidates", ()))
        == contract.required_candidates
        for run in values
    )
    randomization_disabled = identity and all(
        int(run.get("randomization_replicates", -1))
        == contract.randomization_replicates
        for run in values
    )
    roots = [str(run.get("output_root", "")) for run in values]
    fresh_outputs = identity and all(
        run.get("fresh_output_root") is True for run in values
    ) and len(set(roots)) == len(roots) and all(roots)
    no_intermediate_cache = identity and all(
        run.get("resume_used") is False
        and run.get("intermediate_cache_reused") is False
        for run in values
    )
    correctness = identity and all(_run_correct(run) for run in values)
    artifact_inventory = identity and all(
        _artifact_complete(run, contract) for run in values
    )
    wall_values = [float(run.get("total_wall_seconds", float("inf"))) for run in values]
    wall_time = identity and all(
        value <= contract.cold_end_to_end_wall_seconds for value in wall_values
    )
    peak_rss = identity and all(
        int(run.get("peak_rss_bytes", contract.peak_rss_bytes + 1))
        <= contract.peak_rss_bytes
        for run in values
    )
    query_contract = identity and all(
        run.get("l2_queries_per_table") == dict(contract.l2_queries_per_table)
        for run in values
    )
    if len(wall_values) == 2:
        relative_difference = abs(wall_values[1] - wall_values[0]) / min(wall_values)
        cold_run_variation = (
            relative_difference
            <= contract.max_cold_run_relative_difference + 1e-12
        )
    elif len(wall_values) == 3:
        pair_differences = [
            abs(wall_values[right] - wall_values[left])
            / min(wall_values[left], wall_values[right])
            for left, right in ((0, 1), (0, 2), (1, 2))
        ]
        relative_difference = min(pair_differences)
        cold_run_variation = (
            relative_difference
            <= contract.max_cold_run_relative_difference + 1e-12
        )
    else:
        relative_difference = float("inf")
        cold_run_variation = False
    gates = {
        "identity": bool(identity),
        "stage_inventory": bool(stage_inventory),
        "candidate_inventory": bool(candidate_inventory),
        "randomization_disabled": bool(randomization_disabled),
        "fresh_outputs": bool(fresh_outputs),
        "no_intermediate_cache": bool(no_intermediate_cache),
        "correctness": bool(correctness),
        "artifact_inventory": bool(artifact_inventory),
        "wall_time": bool(wall_time),
        "cold_run_variation": bool(cold_run_variation),
        "peak_rss": bool(peak_rss),
        "l2_query_uniqueness": bool(query_contract),
    }
    passed = all(gates.values())
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "benchmark_date": contract.benchmark_date,
        "gate_status": "pass" if passed else "fail",
        "workflow_status": (
            "awaiting_human_approval" if passed else "performance_blocked"
        ),
        "full_history_authorized": False,
        "gates": gates,
        "cold_run_wall_seconds": wall_values,
        "cold_run_relative_difference": relative_difference,
        "cold_run_output_roots": roots,
    }


def require_full_history_approval(
    performance_result: Mapping[str, object],
    *,
    human_approval: bool,
) -> None:
    if (
        performance_result.get("gate_status") != "pass"
        or performance_result.get("workflow_status") != "awaiting_human_approval"
    ):
        raise PermissionError("single-day performance gate has not passed")
    if human_approval is not True:
        raise PermissionError("full history requires explicit human approval")


def _atomic_json(path: Path, value: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--cold-run", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    runs = [
        _mapping(json.loads(path.read_text(encoding="utf-8")), name=str(path))
        for path in args.cold_run
    ]
    result = evaluate_performance_runs(
        contract=load_performance_contract(args.contract),
        runs=runs,
    )
    _atomic_json(args.output, result)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["gate_status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
