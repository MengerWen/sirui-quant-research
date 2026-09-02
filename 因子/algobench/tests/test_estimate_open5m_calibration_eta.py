from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/estimate_open5m_calibration_eta.py"
STAGES = {
    "metadata_load_seconds": 1.0,
    "source_read_seconds": 2.0,
    "event_replay_seconds": 3.0,
    "scorer_seconds": 4.0,
    "statistics_seconds": 5.0,
    "serialize_seconds": 6.0,
}


def _load():
    spec = importlib.util.spec_from_file_location("calibration_eta", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _run(wall: float, **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "business_command_wall_seconds": wall,
        "business_exit_code": 0,
        "launcher_exited": True,
        "business_process_exited": True,
        "result_exists": True,
        "guard_manifest_exists": True,
        "guard_oom_kill": False,
        "complete_full_universe": True,
        "resume_used": False,
        "stage_telemetry": dict(STAGES),
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize(("wall", "passed"), [(60.0, True), (60.000001, False)])
def test_single_day_wall_gate_has_exact_fixed_boundary(wall: float, passed: bool) -> None:
    eta = _load()
    decision = eta.evaluate_single_day_run(_run(wall))
    assert decision["single_day_wall_limit_seconds"] == 60.0
    assert decision["passed"] is passed


@pytest.mark.parametrize(
    "overrides",
    [
        {"business_exit_code": 1},
        {"launcher_exited": False},
        {"business_process_exited": False},
        {"result_exists": False},
        {"guard_manifest_exists": False},
        {"guard_oom_kill": True},
    ],
)
def test_short_run_does_not_pass_when_execution_evidence_is_incomplete(
    overrides: dict[str, object],
) -> None:
    eta = _load()
    assert eta.evaluate_single_day_run(_run(1.0, **overrides))["passed"] is False


def test_mechanical_eta_uses_multiplier_one_and_keeps_conservative_case_separate() -> None:
    eta = _load()

    estimate = eta.estimate_eta(
        _run(21.0),
        expected_date_count=10,
        measured_merge_seconds=7.0,
        conservative_daily_seconds=30.0,
    )

    assert estimate["eta_multiplier"] == 1.0
    assert estimate["evidence_level"] == "single_day_mechanical_extrapolation"
    assert estimate["predicted_daily_stage_seconds"] == {
        key: value * 10 for key, value in STAGES.items()
    }
    assert estimate["final_eta_seconds"] == pytest.approx(217.0)
    assert estimate["conservative_scenario"]["final_eta_seconds"] == 307.0


def test_eta_rejects_missing_stage_telemetry() -> None:
    eta = _load()
    run = _run(20.0)
    del run["stage_telemetry"]["scorer_seconds"]
    with pytest.raises(ValueError, match="scorer_seconds"):
        eta.estimate_eta(run, expected_date_count=10, measured_merge_seconds=1.0)

