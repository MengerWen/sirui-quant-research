from copy import deepcopy
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_open5m_t1_structural_check as check
from algobench.formal_calibration_quantiles import WeightedSupportRun
from algobench.formal_pairing import PairCandidateBatchView


def payload():
    return dict(code="000001", date="2024-10-08", supports={
        "f16.price_priority_ticks": WeightedSupportRun(np.array([1.]), np.array([1.]), 1),
        "f31.bottleneck_quality": WeightedSupportRun(np.array([1.]), np.array([1.]), 1)},
        coverage={"f16.price_priority_ticks": {"eligible": 1}, "f31.bottleneck_quality": {"eligible": 1}},
        grouped_supports={}, rows={"order": 1, "trade": 2, "cancel": 3, "events": 6},
        metadata={"exchange": "XSHE"}, f40_source={"sha256": "a" * 64})


@pytest.mark.parametrize("positive", [0, 1])
def test_stock_support_contract_accepts_exact_values_and_facts(positive):
    old = payload()
    result = check.compare_stock(deepcopy(old), old, positive, old["f40_source"])
    assert result["changed_supports"] == []
    assert result["special_positive_gap_edges"] == positive


def test_t1_dependent_support_can_change_only_with_observed_positive_gap():
    old, new = payload(), payload()
    new["supports"]["f31.bottleneck_quality"] = WeightedSupportRun(np.array([2.]), np.array([1.]), 1)
    assert check.compare_stock(new, old, 1, old["f40_source"])["changed_supports"] == ["f31.bottleneck_quality"]
    with pytest.raises(ValueError, match="stock invariant"):
        check.compare_stock(new, old, 0, old["f40_source"])


@pytest.mark.parametrize("fault", ["value", "weight", "count", "missing", "fact", "input"])
def test_stock_invariants_reject_changes_even_when_positive_gap_exists(fault):
    old, new = payload(), payload()
    name = "f16.price_priority_ticks"
    if fault == "value":
        new["supports"][name] = WeightedSupportRun(np.array([2.]), np.array([1.]), 1)
    elif fault == "weight":
        new["supports"][name] = WeightedSupportRun(np.array([1.]), np.array([.5]), 1)
    elif fault == "count":
        new["supports"][name] = WeightedSupportRun(np.array([1.]), np.array([1.]), 2)
    elif fault == "missing":
        new["coverage"][name] = {"eligible": 0}
    elif fault == "fact":
        new["f40_source"] = {"sha256": "b" * 64}
    else:
        new["rows"]["order"] = 2
    with pytest.raises(ValueError):
        check.compare_stock(new, old, 1, old["f40_source"])


def test_positive_gap_counter_uses_special_lane_and_strict_positive_gap():
    view = PairCandidateBatchView.from_arrays(dict(
        price_gate_lane=np.array(["special_or_marketable"] * 3 + ["ordinary"]),
        special_marketability_tick_gap=np.array([2., 0., np.nan, 3.])), metadata={})
    counter = check.SpecialGapCounter()
    counter.consume_view(view)
    assert counter.rows == 4 and counter.positive == 1


def test_day_anchor_rejects_coverage_loss_and_stock_permutation():
    old = dict(rows={"order": 2}, stock_day_count=2, evidence_stock_day_count=2,
        no_evidence_codes=[], stock_metadata={"000001": {"board": "Main"}}, coverage={},
        parameter_groups=[], supports={}, grouped_supports={}, stock_supports={})
    check.compare_pack(old, deepcopy(old))
    new = deepcopy(old)
    new["no_evidence_codes"] = ["000001"]
    with pytest.raises(ValueError, match="day anchor"):
        check.compare_pack(old, new)
