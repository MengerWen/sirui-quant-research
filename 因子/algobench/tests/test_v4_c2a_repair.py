"""F3 regression contracts; all data is synthetic/control metadata only."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "native" / "v4_c2a"
SPEC = importlib.util.spec_from_file_location("v4_c2a_summary", ROOT / "summarize_native.py")
summary = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(summary)


def test_p1b_rejects_old_gate_false_positive():
    stat = {"n": 288, "mean": 1., "hac95": [-.05, 2.05], "hac_t": 1.9, "mbb95": [.01, 1.99]}
    # The old implementation passed this even though Newey-West CI crossed zero.
    assert stat["n"] == 288 and stat["mean"] > 0 and stat["mbb95"][0] > 0
    assert not summary.p1b_pass(stat, 4)
    stat.update(hac95=[.05, 1.95], hac_t=2.1)
    assert summary.p1b_pass(stat, 3)
    assert not summary.p1b_pass(stat, 2)
    stat.update(hac95=[0., 2.], hac_t=1.959963984540054)
    assert not summary.p1b_pass(stat, 4)
    stat.update(hac95=[None, None], hac_t=None)
    assert not summary.p1b_pass(stat, 4)


def test_screen_never_releases_formal_decision():
    gates = [{"pass": True}]
    decision = {"P1B_372_NATIVE": "PASS", "joint_mode": "t1"}
    with pytest.raises(AssertionError):
        summary.enforce_stage("screen_1_2", "gate", gates, decision)
    result = summary.enforce_stage("screen_1_2", "final", gates, decision)
    assert result == {"P1B_372_NATIVE": "SCREEN_ONLY_NOT_FORMAL", "joint_mode": "none"}
    assert gates == [{"pass": False, "diagnostic_pass": True}]
    assert summary.enforce_stage("final_25", "gate", [], decision) == decision


def test_repair_config_explicit_hac_and_target_specific_features():
    cfg = json.loads((ROOT / "trial-design.json").read_text(encoding="utf-8"))
    assert cfg["p1b_gate"]["hac95_lower_gt"] == 0
    assert cfg["completed_trial_count"] == 0
    policy = cfg["feature_policy"]
    assert policy["11:00_T1"] == ["return_excess_kurtosis"]
    assert policy["14:27_T1"] == ["close_vs_vwap", "return_excess_kurtosis"]
    assert policy["E3_extra"] == ["early4_return"]
    assert {"early4_rebound", "amihud_median"}.issubset(policy["excluded"])
    for key in ("T2_T3_T1", "11:00_T1", "14:27_T1", "E3_extra"):
        assert not set(policy["excluded"]) & set(policy[key])

def test_every_mapped_target_factor_has_signed_v4b_evidence():
    cfg = json.loads((ROOT / "trial-design.json").read_text(encoding="utf-8"))
    policy = cfg["feature_policy"]
    evidence = {(r["target"], r["feature"]): r for r in policy["audit_records"]}
    by_target = {
        "ret_0935_T2close": policy["T2_T3_T1"],
        "ret_0935_T3close": policy["T2_T3_T1"],
        "ret_0935_1100": policy["11:00_T1"] + policy["E3_extra"],
        "ret_0935_1427": policy["14:27_T1"] + policy["E3_extra"],
    }
    for target, factors in by_target.items():
        for feature in factors:
            record = evidence[target, feature]
            assert record["passes_gate"] and record["signed_specific_ls_bp"] > 0
