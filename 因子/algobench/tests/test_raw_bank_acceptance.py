from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from build_open5m_raw_bank_acceptance import guard_acceptance


def sample():
    return (dict(passed=True, business_revision="rev", full_factor_bank_benchmark=True,
                 runner_body_300s_pass=True),
        dict(exit_code=0, sentinel_exit_code=0, git_revision="rev", memory_max="100G", lock_name="heavy_task",
             resource_usage=dict(wall_seconds=299., memory_peak_bytes=10*1024**3)))


def test_process_startup_is_included_in_performance_gate():
    result, guard = sample()
    assert guard_acceptance(result, guard)["performance_passed"]
    guard["resource_usage"]["wall_seconds"] = 301.
    status = guard_acceptance(result, guard)
    assert status["business_correctness_passed"] and not status["performance_passed"]


@pytest.mark.parametrize("field,value", [("labels_built",True), ("diagnostic_stock","000001"),
    ("f40_reuse_roots",["source"]), ("reused_dates",["2024-01-02"]), ("runner_body_300s_pass",False)])
def test_only_complete_cold_factor_business_can_pass(field, value):
    result, guard = sample()
    result[field] = value
    assert not guard_acceptance(result, guard)["performance_passed"]


def test_failed_guard_or_missing_peak_cannot_pass_correctness():
    result, guard = sample()
    guard["scope"] = {"events_delta": {"oom_kill":1}}
    assert not guard_acceptance(result, guard)["business_correctness_passed"]
    guard.pop("scope")
    guard["resource_usage"].pop("memory_peak_bytes")
    assert not guard_acceptance(result, guard)["business_correctness_passed"]
