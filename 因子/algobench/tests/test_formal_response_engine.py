from __future__ import annotations

from types import MappingProxyType

import numpy as np
import pandas as pd
import pytest

from algobench.formal_engine import SharedArtifacts
from algobench.formal_pair_reducers import PairReducerSink, PairReductionPlan
from algobench.formal_response_engine import (
    CancelColumnarLookup,
    PairStockContext,
    ResponseBatchEvaluator,
    ResponseCandidateState,
    ResponseLocalBestState,
    ResponseReductionPlan,
    ResponseScoreBatch,
    StrengthColumn,
    build_pair_stock_context,
    compare_response_batches_exact,
    should_prune_response_output,
    update_best_response,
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


def test_response_modes_and_telemetry_are_explicit():
    context = build_pair_stock_context(_empty_artifacts())

    for mode in ("legacy", "fused_scan", "optimized"):
        evaluator = ResponseBatchEvaluator(
            context=context,
            plan=ResponseReductionPlan(),
            execution_mode=mode,
        )
        telemetry = evaluator.telemetry()
        assert telemetry["response_execution_mode"] == mode
        assert telemetry["response_code"] == "000001"
        assert telemetry["response_date"] == "2024-01-02"
        assert (
            telemetry["response_edges_zero_action_skipped"]
            == telemetry["response_edge_output_upper_bound_pruned"]
            == 0
        )

    with pytest.raises(ValueError, match="response execution mode"):
        ResponseBatchEvaluator(
            context=context,
            plan=ResponseReductionPlan(),
            execution_mode="shadow",
        )


def test_response_best_states_are_bounded_and_preserve_ties_across_updates():
    candidates = ResponseCandidateState.allocate(
        compute_group_count=2,
        edge_count=3,
    )
    update_best_response(
        candidates,
        compute_group_position=0,
        edge_position=1,
        score=0.5,
        shock_seq=10,
        response_kind_code=1,
    )
    update_best_response(
        candidates,
        compute_group_position=0,
        edge_position=1,
        score=0.5,
        shock_seq=10,
        response_kind_code=0,
    )
    assert candidates.capacity == 6
    assert candidates.response_kind_code[0, 1] == 1
    update_best_response(
        candidates,
        compute_group_position=0,
        edge_position=1,
        score=0.5,
        shock_seq=10,
        response_kind_code=2,
    )
    assert candidates.response_kind_code[0, 1] == 2

    local = ResponseLocalBestState.allocate(
        compute_group_count=1,
        cancel_anchor_count=2,
    )
    local.update(
        compute_group_position=0,
        cancel_anchor_position=1,
        score=0.4,
        abs_delta_t_seconds=2.0,
        replacement_submit_seq=20,
        replacement_order_id=200,
    )
    first_identity = id(local.score)
    local.update(
        compute_group_position=0,
        cancel_anchor_position=1,
        score=0.4,
        abs_delta_t_seconds=1.0,
        replacement_submit_seq=30,
        replacement_order_id=300,
    )
    assert id(local.score) == first_identity
    assert local.abs_delta_t_seconds[0, 1] == 1.0
    assert not should_prune_response_output(0.5, 0.5)
    assert should_prune_response_output(0.5000000000000001, 0.5)


def test_response_batch_comparator_fails_closed_with_context():
    expected = ResponseScoreBatch(
        cancel_order_id=np.asarray([1], dtype=np.int64),
        replacement_order_id=np.asarray([2], dtype=np.int64),
        edge_score=np.asarray([0.5], dtype=np.float64),
        response_action_ts_ns=np.asarray([10], dtype=np.int64),
        response_source_code=np.asarray([0], dtype=np.int32),
        selected_mask=np.asarray([True], dtype=bool),
        source_labels=("source",),
    )
    actual = ResponseScoreBatch(
        cancel_order_id=expected.cancel_order_id.copy(),
        replacement_order_id=expected.replacement_order_id.copy(),
        edge_score=np.asarray([0.25], dtype=np.float64),
        response_action_ts_ns=expected.response_action_ts_ns.copy(),
        response_source_code=expected.response_source_code.copy(),
        selected_mask=expected.selected_mask.copy(),
        source_labels=expected.source_labels,
    )

    with pytest.raises(
        ValueError,
        match=(
            "code=000001 date=2024-01-02 .*edge=1:2 "
            "fields=\\('edge_score',\\)"
        ),
    ):
        compare_response_batches_exact(
            expected,
            actual,
            code="000001",
            date="2024-01-02",
            output_identity="f42",
        )
