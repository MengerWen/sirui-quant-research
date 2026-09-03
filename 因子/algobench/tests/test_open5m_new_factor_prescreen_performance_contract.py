from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG = (
    REPO_ROOT
    / "因子/algobench/configs/intraday_open5m_new_factor_prescreen_single_day_performance_v1.yaml"
)
SCRIPT = REPO_ROOT / "scripts/build_open5m_new_factor_prescreen_performance_result.py"
SPEC = importlib.util.spec_from_file_location("prescreen_performance", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


STAGES = (
    "l2_query_extract",
    "parse_normalize",
    "shared_lifecycle_prestate",
    "c1_order_fingerprint",
    "c3_cross_stock_scan",
    "c7_execution_geometry",
    "write_render_validate_hash",
)
CANDIDATES = ("C1.1", "C1.3", "C1.4", "C3.2", "C3.3", "C7.1")


def _run(root: str, wall: float) -> dict[str, object]:
    return {
        "schema_version": "new-factor-prescreen-actual-only-runner-v1",
        "status": "complete",
        "mode": "cold_e2e",
        "analysis_mode": "actual_only",
        "benchmark_date": "2026-04-01",
        "output_root": root,
        "fresh_output_root": True,
        "resume_used": False,
        "intermediate_cache_reused": False,
        "candidates": list(CANDIDATES),
        "randomization_replicates": 0,
        "total_wall_seconds": wall,
        "peak_rss_bytes": 1024,
        "l2_queries_per_table": {"order": 2, "trade": 2, "cancel": 1},
        "stages": [
            {
                "stage_id": stage,
                "status": "success",
                "wall_seconds": wall / len(STAGES),
                "cpu_seconds": 1.0,
                "peak_rss_bytes": 1024,
                "read_bytes": 1,
                "write_bytes": 1,
            }
            for stage in STAGES
        ],
        "correctness": {
            "candidate_inventory": True,
            "actual_inventory": True,
            "count_conservation": True,
            "one_observation_per_order": True,
            "machine_table_schema": True,
            "report_traceability": True,
            "artifact_hashes": True,
        },
        "artifacts": {name: "a" * 64 for name in MODULE.REQUIRED_ARTIFACTS},
    }


def test_performance_config_freezes_actual_only_workload_and_30_second_gate() -> None:
    contract = MODULE.load_performance_contract(CONFIG)

    assert contract.benchmark_date == "2026-04-01"
    assert contract.cold_end_to_end_wall_seconds == 30.0
    assert contract.max_cold_run_relative_difference == 0.05
    assert contract.fresh_output_root_required is True
    assert contract.resume_allowed is False
    assert contract.intermediate_cache_allowed is False
    assert contract.analysis_mode == "actual_only"
    assert contract.randomization_replicates == 0
    assert contract.required_stage_ids == STAGES
    assert contract.required_candidates == CANDIDATES


def test_performance_gate_treats_json_object_key_order_as_irrelevant() -> None:
    contract = MODULE.load_performance_contract(CONFIG)
    runs = [_run("/outputs/run-a", 28.0), _run("/outputs/run-b", 29.0)]
    for run in runs:
        run["correctness"] = dict(reversed(list(run["correctness"].items())))
        run["artifacts"] = dict(reversed(list(run["artifacts"].items())))

    result = MODULE.evaluate_performance_runs(contract=contract, runs=runs)

    assert result["gates"]["correctness"] is True
    assert result["gates"]["artifact_inventory"] is True
    assert result["gate_status"] == "pass"


@pytest.mark.parametrize(
    "mutate,failed_gate",
    [
        (lambda runs: runs[0]["stages"].pop(), "stage_inventory"),
        (lambda runs: runs[0].update(candidates=list(CANDIDATES[:-1])), "candidate_inventory"),
        (
            lambda runs: runs[0].update(randomization_replicates=1),
            "randomization_disabled",
        ),
        (lambda runs: runs[0].update(fresh_output_root=False), "fresh_outputs"),
        (lambda runs: runs[0].update(intermediate_cache_reused=True), "no_intermediate_cache"),
        (
            lambda runs: runs[0]["correctness"].update(count_conservation=False),
            "correctness",
        ),
        (lambda runs: runs[0].update(total_wall_seconds=30.001), "wall_time"),
        (lambda runs: runs[1].update(total_wall_seconds=29.6), "cold_run_variation"),
    ],
)
def test_performance_result_fails_closed_for_any_contract_drift(
    mutate,
    failed_gate: str,
) -> None:
    runs = [_run("/outputs/run-a", 28.0), _run("/outputs/run-b", 29.0)]
    mutate(runs)

    result = MODULE.evaluate_performance_runs(
        contract=MODULE.load_performance_contract(CONFIG),
        runs=runs,
    )
    assert result["gate_status"] == "fail"
    assert result["gates"][failed_gate] is False
    assert result["workflow_status"] == "performance_blocked"
    assert result["full_history_authorized"] is False


def test_single_day_pass_stops_at_human_approval_and_cannot_self_authorize() -> None:
    result = MODULE.evaluate_performance_runs(
        contract=MODULE.load_performance_contract(CONFIG),
        runs=[_run("/outputs/run-a", 28.0), _run("/outputs/run-b", 29.0)],
    )

    assert result["gate_status"] == "pass"
    assert result["workflow_status"] == "awaiting_human_approval"
    assert result["full_history_authorized"] is False
    with pytest.raises(PermissionError, match="explicit human approval"):
        MODULE.require_full_history_approval(result, human_approval=False)
    MODULE.require_full_history_approval(result, human_approval=True)
