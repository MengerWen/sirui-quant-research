from types import SimpleNamespace
import numpy as np
import pandas as pd
import pytest
from algobench.formal_context_version_comparison import (
    build_context_version_evidence, context_version_rows, verify_current_context_projections,
)
from algobench.formal_aggregation import AggregationContext, reduce_count_directional_matrix
from test_formal_contexts import _order_inputs
from test_formal_contexts_v2 import calculate


def test_context_versions_preserve_formal_projection_and_coverage():
    lifecycle,prestate,events,_=_order_inputs()
    lifecycle=lifecycle.assign(amount_eligible_pre=True,qty_eligible_pre=True,observable_for_lifecycle=True,
        amount_reference_price_tick_pre=lifecycle.submit_price_tick)
    aggregation=AggregationContext.from_lifecycle(lifecycle)
    contexts=calculate(lifecycle,prestate,events)
    mechanisms=SimpleNamespace(order_ids=aggregation.order_id,union=np.array([.3,.7]),observable=np.array([True,False]))
    evidence=build_context_version_evidence(contexts,mechanisms,aggregation,"registry")
    rows=context_version_rows(evidence,date="2026-04-01",code="000001")
    assert len(rows)==28
    assert all(row["joint_observed_orders"]==0 for row in rows if row["side"]=="sell")
    contribution=np.where(contexts.coverage & mechanisms.observable[:,None],contexts.values*mechanisms.union[:,None],0.)
    projected=reduce_count_directional_matrix(aggregation,contribution,minimum=-1.)
    registry=SimpleNamespace(contexts=contexts.ids,context_factor_ids=contexts.ids,registry_hash="registry")
    values={f'{name}__side_{side}__den_all_orders__win_0930_0935':getattr(projected,side)[i]
        for i,name in enumerate(contexts.ids) for side in ("buy","sell")}
    frame=pd.DataFrame([dict(date="2026-04-01",code="000001",**values)])
    stock=dict(code="000001",all_order_denominator=aggregation.window_count,context_version_comparison=evidence)
    assert verify_current_context_projections(frame,[stock],registry)["compared_projections"]==14
    frame[next(name for name in values if name.startswith("x04"))]=.9
    with pytest.raises(ValueError,match="current L3 panel"):
        verify_current_context_projections(frame,[stock],registry)


def test_large_context_projection_matches_joint_bank_reduction_order():
    from algobench.formal_contexts import ContextMatrixResult, ORDER_CONTEXT_IDS, SIGNED_ORDER_CONTEXT_IDS
    from algobench.formal_context_version_comparison import CONTEXT_COMPARISON_TOKENS
    lifecycle,_,_,_ = _order_inputs()
    lifecycle = pd.concat([lifecycle]*5000, ignore_index=True)
    lifecycle["order_id"] = np.arange(len(lifecycle))
    lifecycle = lifecycle.assign(amount_eligible_pre=True, qty_eligible_pre=True, observable_for_lifecycle=True,
        amount_reference_price_tick_pre=lifecycle.submit_price_tick)
    aggregation = AggregationContext.from_lifecycle(lifecycle)
    random = np.random.default_rng(195)
    values = random.uniform(-1.,1.,(len(lifecycle),len(ORDER_CONTEXT_IDS)))
    for i,name in enumerate(ORDER_CONTEXT_IDS):
        if name not in SIGNED_ORDER_CONTEXT_IDS:
            values[:,i] = np.abs(values[:,i])
    coverage = random.random(values.shape) > .1
    indices = [i for i,name in enumerate(ORDER_CONTEXT_IDS) if name.partition("_")[0] in CONTEXT_COMPARISON_TOKENS]
    reference = ContextMatrixResult(aggregation.order_id, tuple(ORDER_CONTEXT_IDS[i] for i in indices),
        np.abs(values[:,indices]), coverage[:,indices], {})
    contexts = ContextMatrixResult(aggregation.order_id, ORDER_CONTEXT_IDS, values, coverage, {}, reference_contexts=reference)
    mechanisms = SimpleNamespace(order_ids=aggregation.order_id, union=random.random(len(lifecycle)),
        observable=random.random(len(lifecycle)) > .1)
    evidence = build_context_version_evidence(contexts,mechanisms,aggregation,"registry")
    contributions = np.where(coverage & mechanisms.observable[:,None], mechanisms.union[:,None]*values,0.)
    joint = np.column_stack((random.random((len(lifecycle),65)), contributions, random.random((len(lifecycle),5))))
    expected = reduce_count_directional_matrix(aggregation,joint,minimum=-1.)
    for row in context_version_rows(evidence,date="2026-01-13",code="002195"):
        if row["version"] == "current":
            index = ORDER_CONTEXT_IDS.index(row["context_id"])
            assert row["value"] == getattr(expected,row["side"])[65+index]
