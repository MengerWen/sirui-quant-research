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
