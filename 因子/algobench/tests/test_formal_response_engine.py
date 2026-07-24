from __future__ import annotations

from types import MappingProxyType

import numpy as np
import pandas as pd

from algobench.formal_engine import SharedArtifacts
from algobench.formal_pair_reducers import PairReducerSink, PairReductionPlan
from algobench.formal_response_engine import (
    CancelColumnarLookup,
    PairStockContext,
    StrengthColumn,
    build_pair_stock_context,
)
from algobench.formal_scorers import (
    _cancel_prestate_map,
    _lifecycle_by_order,
)


def _empty_artifacts() -> SharedArtifacts:
    lifecycle = pd.DataFrame(
        {
            "order_id": pd.Series([7, 3], dtype="int64"),
            "submit_seq": pd.Series([70, 30], dtype="int64"),
            "submit_ts": pd.to_datetime(
                ["2024-01-02 09:30:00.070", "2024-01-02 09:30:00.030"]
            ),
        }
    )
    event_prestate = pd.DataFrame(
        {
            "event_leg": ["cancel", "cancel"],
            "action_order_id": [7, 3],
            "seq": [71, 31],
            "qty_ahead_pre": [12.0, 8.0],
        }
    )
    order_prestate = pd.DataFrame(
        {"qty_ahead_pre": [8.0, 12.0]},
        index=pd.Index([3, 7], name="order_id"),
    )
    return SharedArtifacts(
        code="000001",
        date="2024-01-02",
        lifecycle=lifecycle,
        event_prestate=event_prestate,
        order_prestate=order_prestate,
        pair_candidates=None,
        market_impacts=pd.DataFrame(),
    )


def test_pair_context_uses_readonly_columnar_lookups_without_key_dicts():
    artifacts = _empty_artifacts()

    context = build_pair_stock_context(artifacts)

    assert isinstance(context, PairStockContext)
    assert isinstance(context.cancel_prestate, CancelColumnarLookup)
    assert context.lifecycle.key_values.tolist() == [3, 7]
    assert context.lifecycle.get(7).submit_seq == 70
    assert context.cancel_prestate.get((3, 31)).get("qty_ahead_pre") == 8.0
    assert context.order_prestate.get(7).get("qty_ahead_pre") == 12.0
    assert not context.lifecycle.key_values.flags.writeable
    assert not context.cancel_prestate.order_ids.flags.writeable
    assert isinstance(context.lifecycle.columns, MappingProxyType)
    assert isinstance(context.cancel_prestate.columns, MappingProxyType)
    assert context.retained_bytes() > 0


def test_scorer_and_reducer_reuse_the_same_context_identity():
    artifacts = _empty_artifacts()
    context = build_pair_stock_context(artifacts)
    shared = SharedArtifacts(
        **{
            **artifacts.__dict__,
            "pair_stock_context": context,
        }
    )
    sink = PairReducerSink(PairReductionPlan(signatures=()))

    sink.bind_context(shared)

    assert sink.pair_stock_context is context
    assert _lifecycle_by_order(shared) is context.lifecycle
    assert _cancel_prestate_map(shared) is context.cancel_prestate
    telemetry = sink.telemetry_details()
    assert telemetry["pair_stock_context_identity"] == id(context)
    assert telemetry["pair_stock_context_retained_bytes"] == (
        context.retained_bytes()
    )


def test_strength_storage_selection_uses_exact_float64_retained_bytes():
    sparse = StrengthColumn.from_values(
        np.asarray([0.0] * 99 + [1.0], dtype=np.float64)
    )
    dense = StrengthColumn.from_values(
        np.ones(100, dtype=np.float64)
    )

    assert sparse.mode == "sparse"
    assert dense.mode == "dense"
    assert sparse.to_dense().dtype == np.float64
    assert dense.to_dense().dtype == np.float64
    assert sparse.value(99) == 1.0
    assert sparse.value(0) == 0.0
    assert not sparse.sparse_positions.flags.writeable
    assert not sparse.sparse_values.flags.writeable
    assert not dense.dense.flags.writeable
