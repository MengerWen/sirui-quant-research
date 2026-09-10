from types import SimpleNamespace
import copy
import numpy as np
import pytest
from algobench.formal_purpose_version_comparison import (
    build_purpose_version_evidence, empty_purpose_version_evidence, purpose_version_rows,
    PURPOSE_COMPARISON_NAMES,
)


def test_legacy_difference_preserves_mean_then_subtraction_and_coverage():
    aggregation = SimpleNamespace(count_base_mask=np.ones(2,bool), window_count=2,
        buy_side_mask=np.array([True,False]), sell_side_mask=np.array([False,True]))
    reference = {name:np.array([.2,.4]) for name in PURPOSE_COMPARISON_NAMES[:2]}
    positive, negative = np.array([1e-16,1.]),np.array([.5,.5])
    contributions = dict(p28_algo_refill_1000ms=positive,p29_algo_shock_withdrawal=negative,
        p13_taker_buy_pressure=np.array([.4,0.]),p14_taker_sell_pressure=np.array([0.,.2]))
    result = SimpleNamespace(values={name+"__side_"+side:.3 for name in PURPOSE_COMPARISON_NAMES for side in ("buy","sell")},
        telemetry={"activities":[]})
    recovery = SimpleNamespace(observed=np.array([True]),shock_event_positions=np.array([0]),
        depletion=np.array([1.]), added_depth=np.array([.5]),right_censored=np.array([False]))
    evidence=build_purpose_version_evidence(aggregation,reference,contributions,result,recovery,
        np.array([0,-1]),np.array([True,False]))
    rows=purpose_version_rows(evidence,date="2026-04-22",code="000001")
    value=next(row["value"] for row in rows if row["version"]=="reference" and row["side"]=="total" and row["factor_id"].startswith("p35"))
    assert value==positive.sum()/2-negative.sum()/2
    assert value!=(positive-negative).sum()/2
    coverage=next(row for row in evidence["recovery_coverage"] if row["side"]=="total")
    assert coverage["side_orders"]==2 and coverage["depth_observed_orders"]==1
    changed=copy.deepcopy(evidence)
    changed["values"][0]["value"]+=.01
    with pytest.raises(ValueError,match="content identity"):
        purpose_version_rows(changed,date="2026-04-22",code="000001")


def test_empty_order_axis_keeps_all_comparison_rows_unobserved():
    evidence=empty_purpose_version_evidence()
    rows=purpose_version_rows(evidence,date="2026-04-22",code="000001")
    assert len(rows)==20 and all(np.isnan(row["value"]) for row in rows)
    assert all(row["recovery_observed_orders"]==0 for row in evidence["recovery_coverage"])


def test_current_purpose_comparison_checks_every_projection_and_missing_mask():
    import pandas as pd
    from algobench.formal_purpose_version_comparison import verify_current_purpose_projections
    evidence=empty_purpose_version_evidence()
    registry=SimpleNamespace(purposes=PURPOSE_COMPARISON_NAMES,purpose_factor_ids=PURPOSE_COMPARISON_NAMES)
    columns=[name+f"__side_{side}__den_all_orders__win_0930_0935" for name in PURPOSE_COMPARISON_NAMES for side in ("buy","sell")]
    frame=pd.DataFrame([dict(date="2026-04-22",code="000001",**dict.fromkeys(columns,np.nan))])
    stock=dict(code="000001",all_order_denominator=0,purposes=dict(version_comparison=evidence))
    assert verify_current_purpose_projections(frame,[stock],registry)["compared_projections"]==8
    frame[columns[0]]=0.
    with pytest.raises(ValueError,match="current L5 panel"):
        verify_current_purpose_projections(frame,[stock],registry)
