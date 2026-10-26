from copy import deepcopy
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_open5m_t1_subset_check as check
from algobench.formal_calibration_quantiles import WeightedSupportRun


def payload():
    run = WeightedSupportRun(np.array([.25, .75]), np.array([.5, .5]), 2)
    return dict(code="000001", date="2024-10-08", supports={name: deepcopy(run) for name in check.SUPPORTS},
        coverage={name: {"eligible": 2} for name in check.SUPPORTS}, grouped_supports={}, f40_source=None)


def reference(row):
    return dict(code=row["code"], date=row["date"], support_identities={name: {"current":
        check.z1.support_identity(run, row["coverage"][name])} for name, run in row["supports"].items()})


@pytest.mark.parametrize("fault", [None, "values", "weights", "count", "coverage", "extra", "f40", "stock"])
def test_two_group_stock_gate_binds_every_support_component_and_population(fault):
    row = payload()
    expected = deepcopy(reference(row))
    name = "f31.bottleneck_quality"
    if fault in ("values", "weights", "count"):
        run = row["supports"][name]
        row["supports"][name] = WeightedSupportRun(run.values + (.1 if fault == "values" else 0),
            run.weights * (.5 if fault == "weights" else 1), run.eligible_observations + (fault == "count"))
    elif fault == "coverage":
        row["coverage"][name]["eligible"] = 1
    elif fault == "extra":
        row["supports"]["p03.depletion"] = row["supports"][name]
    elif fault == "f40":
        row["f40_source"] = {"sha256": "a" * 64}
    elif fault == "stock":
        row["code"] = "000002"
    if fault:
        with pytest.raises(ValueError):
            check.compare_stock(row, expected)
    else:
        assert check.compare_stock(row, expected)["code"] == "000001"


def test_daily_anchor_checks_input_missingness_and_exact_reduction():
    current = payload()
    current.update(parameter_groups=list(check.T1_STRUCTURAL_GROUPS), rows={"order": 3},
        stock_day_count=2, evidence_stock_day_count=1, no_evidence_codes=["000002"], stock_metadata={"000001": "Main"})
    accepted = deepcopy(current)
    accepted["supports"]["p03.depletion"] = current["supports"]["lambda42.best_R"]
    check.compare_pack(current, accepted)
    for name, value in (("no_evidence_codes", []), ("rows", {"order": 4}), ("stock_metadata", {})):
        changed = deepcopy(current)
        changed[name] = value
        with pytest.raises(ValueError):
            check.compare_pack(changed, accepted)
