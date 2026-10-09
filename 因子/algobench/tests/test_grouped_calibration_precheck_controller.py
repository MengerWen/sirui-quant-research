"""Full-run continuation must stop on failed guards or incomplete input receipts."""
from copy import deepcopy
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("precheck_controller", ROOT / "scripts/continue_grouped_calibration_precheck.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def guard():
    return dict(exit_code=0, sentinel_exit_code=0, git_revision="revision", memory_max="100G",
                watchdog={"triggered": False}, scope={"events_delta": {"oom": 0, "oom_kill": 0}},
                parent_slice={"events_delta": {"oom": 0, "oom_kill": 0}})


@pytest.mark.parametrize("field,value", [("exit_code", 1), ("sentinel_exit_code", 1),
                                          ("git_revision", "another"), ("memory_max", "120G"),
                                          ("killed_by_guard", True), ("termination_reason", "watchdog")])
def test_guard_requires_success_at_accepted_revision_and_resources(field, value):
    value_guard = guard()
    module.require_guard(value_guard, "revision")
    value_guard[field] = value
    with pytest.raises(ValueError):
        module.require_guard(value_guard, "revision")


@pytest.mark.parametrize("scope", ["scope", "parent_slice"])
def test_guard_rejects_observed_oom(scope):
    value = guard()
    value[scope]["events_delta"]["oom_kill"] = 1
    with pytest.raises(ValueError):
        module.require_guard(value, "revision")


def test_rq_requires_all_four_apis_at_exact_previous_date():
    dates = ["2024-01-02"]
    prior = "2023-12-29"
    queries = [dict(api=api, request_date=prior, returned_dates=[prior], date_verified=True)
               for api in ["get_factor_exposure", "get_descriptor_exposure", "get_specific_risk", "get_stock_beta"]]
    value = dict(status="complete", date_count=1, model="v2trd", industry_mapping="sws_2021", market="cn",
                 dates=[dict(date=dates[0], t1=prior, queries=queries)])
    module.require_rq(value, dates, {dates[0]: prior})
    wrong = deepcopy(value)
    wrong["dates"][0]["queries"][0]["returned_dates"] = [dates[0]]
    with pytest.raises(ValueError):
        module.require_rq(wrong, dates, {dates[0]: prior})
    wrong = deepcopy(value)
    wrong["dates"][0]["queries"].pop()
    with pytest.raises(ValueError):
        module.require_rq(wrong, dates, {dates[0]: prior})


def test_canary_and_incomplete_analysis_cannot_be_finalized():
    dates = ["2024-01-02", "2024-01-03"]
    checks = dict(l2_complete=True, timing_gate=True, counts_conserved=True, rq_dates_verified=True,
                  unique_keys=True, forbidden_fields_absent=True, required_dates=True, guard_success=False)
    value = dict(status="awaiting_acceptance", revision="revision", completed_dates=dates,
                 date_count=2, expected_date_count=2, checks=checks, tables=list(range(21)))
    module.require_full_result(value, dates, "revision")
    value["completed_dates"] = dates[:1]
    with pytest.raises(ValueError):
        module.require_full_result(value, dates, "revision")
    value["completed_dates"] = dates
    value["checks"]["counts_conserved"] = False
    with pytest.raises(ValueError):
        module.require_full_result(value, dates, "revision")
