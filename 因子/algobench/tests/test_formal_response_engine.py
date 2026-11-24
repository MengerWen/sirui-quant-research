from __future__ import annotations

import math
from types import MappingProxyType, SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_engine import SharedArtifacts
from algobench.formal_impacts import (
    MARKET_IMPACT_COLUMNS,
    MARKET_IMPACT_SCHEMA_VERSION,
    MARKET_IMPACT_STRENGTH_COLUMNS,
)
from algobench.formal_pair_reducers import PairReducerSink, PairReductionPlan
from algobench.formal_primitives import sat, time_kernels
from algobench.formal_response_engine import (
    ArrayLocalBestPairReducer,
    CancelColumnarLookup,
    IntColumnarLookup,
    PairStockContext,
    ResponseBatchEvaluator,
    ResponseCandidateState,
    ResponseComputeGroup,
    ResponseActionProfileSignature,
    ResponseArrayLocalBestReducer,
    ResponseImpactBlockIndex,
    ResponseKernelSignature,
    ResponseLocalBestState,
    ResponseOutputSpec,
    ResponseReductionPlan,
    ResponseRuleSpec,
    ResponseScoreBatch,
    ScoredPairArrays,
    StrengthColumn,
    _adaptive_refined_mask_impl,
    _ordered_adaptive_pilot_mask_impl,
    _ordered_adaptive_pilot_mask_k_impl,
    _ordered_prior_local_best_scores_impl,
    _response_time_kernel_hybrid_exact,
    _response_time_kernel_hybrid_exact_array,
    _strongest_before_sorted_impl,
    _time_weighted_excluding_winners_impl,
    _time_weighted_range_winners_impl,
    build_pair_stock_context,
    compare_response_batches_exact,
    should_prune_response_output,
    upward_product_bound,
    upward_score_product_bound,
    update_best_response,
)


def test_integer_order_lookup_keeps_exact_large_keys_missing_and_shaped_queries():
    from dataclasses import replace
    keys = [2**63 - 1, 2**53 + 1, -(2**63), 9]
    lookup = IntColumnarLookup.from_frame(pd.DataFrame({"order_id": keys, "score": [1., 2., 3., 4.]}),
        key_column="order_id")
    queries = np.asarray([[2**53 + 1, 2**53, 9], [-(2**63), 2**63 - 1, 9]], dtype=np.int64)
    expected = np.asarray([[2, -1, 1], [0, 3, 1]], dtype=np.int64)
    np.testing.assert_array_equal(lookup.positions(queries), expected)
    np.testing.assert_array_equal(replace(lookup, key_index=None).positions(queries), expected)
    assert lookup.positions(np.empty((0, 2), np.int64)).shape == (0, 2)
    assert lookup.positions(np.asarray(9, np.int64)).shape == ()
    assert lookup.position(2**53 + 1) == 2 and lookup.position(2**53) is None
    assert not lookup.key_values.flags.writeable
    assert lookup.retained_bytes() >= replace(lookup, key_index=None).retained_bytes()


def test_integer_order_lookup_supports_empty_and_index_keyed_frames():
    empty = IntColumnarLookup.from_frame(pd.DataFrame({"score": pd.Series(dtype=float)}))
    np.testing.assert_array_equal(empty.positions(np.asarray([0, 2**63 - 1], np.int64)), [-1, -1])
    assert empty.positions(np.asarray(0, np.int64)).item() == -1
    indexed = IntColumnarLookup.from_frame(pd.DataFrame({"score": [1., 2.]}, index=[2**53 + 1, 7]))
    np.testing.assert_array_equal(indexed.positions(np.asarray([7, 2**53 + 1, 2**53], np.int64)), [0, 1, -1])
from algobench.formal_scorers import (
    _cancel_prestate_map,
    _lifecycle_by_order,
    _response_action_anchor,
)


def test_ordered_prior_local_best_kernel_matches_stream_visibility():
    actual = _ordered_prior_local_best_scores_impl(
        np.array([0, 0, 0, 1, 1, 2], dtype=np.int64),
        np.array([0.2, 0.5, 0.4, 0.1, 0.9, 0.3]),
        np.array([True, True, False, True, True, True]),
        np.array([0.3, 0.6, -math.inf]),
    )
    np.testing.assert_array_equal(
        actual,
        np.array([0.3, 0.3, -math.inf, 0.6, 0.6, -math.inf]),
    )


def test_ordered_adaptive_pilot_mask_selects_greatest_bound_per_anchor():
    actual = _ordered_adaptive_pilot_mask_impl(
        np.array([0, 0, 0, 1, 1, 2], dtype=np.int64),
        np.array([0.2, 0.5, 0.4, 0.1, 0.9, 0.3]),
        np.array([True, True, False, True, True, True]),
    )
    np.testing.assert_array_equal(
        actual,
        np.array([False, True, False, False, True, True]),
    )


def test_ordered_adaptive_pilot_mask_k_selects_top_bounds_per_anchor():
    actual = _ordered_adaptive_pilot_mask_k_impl(
        np.array([0, 0, 0, 1, 1, 2], dtype=np.int64),
        np.array([0.2, 0.5, 0.4, 0.1, 0.9, 0.3]),
        np.array([True, True, False, True, True, True]),
        2,
    )
    np.testing.assert_array_equal(
        actual,
        np.array([True, True, False, True, True, True]),
    )


def test_adaptive_refined_mask_keeps_ties_and_missing_anchors():
    actual = _adaptive_refined_mask_impl(
        np.array([0, 0, 1, -1], dtype=np.int64),
        np.array([0.2, 0.5, 0.6, 0.1]),
        np.array([True, True, True, True]),
        np.array([0.5, 0.7]),
    )
    np.testing.assert_array_equal(
        actual,
        np.array([False, True, False, True]),
    )


def test_time_weighted_range_kernel_uses_exact_latest_tie_breaks():
    weighted = np.zeros((2, 1, 8), dtype=np.float64)
    weighted[0, 0] = [0.0, 0.2, 0.5, 0.5, 0.1, 0.9, 0.9, 0.0]
    weighted[1, 0] = [0.1, 0.8, 0.8, 0.0, 0.4, 0.4, 0.3, 0.0]
    levels = np.full((2, 2, 1, 2), -1, dtype=np.int32)
    levels[0, 0, 0] = [3, 6]
    levels[0, 1, 0] = [2, 5]
    levels[1, 0, 0, 0] = 6
    levels[1, 1, 0, 0] = 2
    actual = _time_weighted_range_winners_impl(
        weighted,
        levels,
        np.array([0, 1, 0, 0, 3], dtype=np.int64),
        np.array([8, 6, 4, 8, 3], dtype=np.int64),
        np.array([0, 0, 0, 1, 0], dtype=np.int8),
        0,
        4,
        8,
    )
    assert actual.tolist() == [6, 5, 3, 2, -1]


def test_strongest_before_sorted_kernel_matches_strict_window_reference():
    event_times = np.array([10, 15, 20, 20, 24, 40], dtype=np.int64)
    strengths = np.array([0.1, 0.7, 0.2, 0.9, 0.4, 1.0])
    query_times = np.array(
        [21, 10, 25, np.iinfo(np.int64).min, 41, 16, 20],
        dtype=np.int64,
    )
    order = np.argsort(query_times, kind="mergesort")

    actual = _strongest_before_sorted_impl(
        event_times,
        strengths,
        query_times,
        order,
        10,
    )
    expected = np.zeros(len(query_times), dtype=np.float64)
    for position, query in enumerate(query_times):
        if query == np.iinfo(np.int64).min:
            continue
        eligible = (event_times < query) & (event_times >= query - 10)
        if np.any(eligible):
            expected[position] = float(np.max(strengths[eligible]))

    np.testing.assert_array_equal(actual, expected)


def test_time_weighted_excluding_kernel_uses_latest_allowed_exact_maximum():
    weighted = np.zeros((2, 1, 7), dtype=np.float64)
    weighted[0, 0] = [0.1, 0.9, 0.9, 0.8, 1.0, 0.7, 0.0]
    weighted[1, 0] = [0.0, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]
    trigger_offsets = np.array([0, 0, 1, 2, 2, 3, 4, 4], dtype=np.int64)
    trigger_ids = np.array([10, 20, 30, 40], dtype=np.int64)

    actual = _time_weighted_excluding_winners_impl(
        weighted,
        np.array([0, 0, 1, 6], dtype=np.int64),
        np.array([7, 6, 5, 7], dtype=np.int64),
        np.array([0, 1, 0, 0], dtype=np.int8),
        np.array([30, 99, 10, 99], dtype=np.int64),
        np.array([40, 99, 20, 99], dtype=np.int64),
        trigger_offsets,
        trigger_ids,
        0,
    )

    assert actual.tolist() == [2, 5, 4, -1]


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


def _response_boundary_artifacts() -> SharedArtifacts:
    artifacts = _empty_artifacts()
    action = pd.Timestamp("2024-01-02 09:30:02")
    shocks = (
        (1, pd.Timestamp("2024-01-02 09:29:59.999999999")),
        (10, action - pd.Timedelta(seconds=1, nanoseconds=1)),
        (20, action - pd.Timedelta(seconds=1)),
        (30, action - pd.Timedelta(milliseconds=500)),
        (40, action),
        (50, action),
        (60, action + pd.Timedelta(nanoseconds=1)),
    )
    rows = []
    for position, (shock_seq, shock_ts) in enumerate(shocks):
        common = {
            "schema_version": MARKET_IMPACT_SCHEMA_VERSION,
            "date": artifacts.date,
            "code": artifacts.code,
            "channel_no": 1,
            "shock_seq": shock_seq,
            "shock_ts": shock_ts,
            "shock_event_pos": position,
            "shock_etype": "order",
            "trigger_order_ids": (),
            **{
                column: 0.0
                for column in MARKET_IMPACT_STRENGTH_COLUMNS
            },
            "normal_trade_qty": 0.0,
            "visible_trade_depth": 0.0,
            "short_volatility": 0.0,
            "normal_volatility": 0.0,
        }
        for side in ("B", "S"):
            rows.append({**common, "response_side": side})
    return SharedArtifacts(
        **{
            **artifacts.__dict__,
            "market_impacts": pd.DataFrame(
                rows, columns=MARKET_IMPACT_COLUMNS
            ),
            "response_lookback_seconds": 1.0,
        }
    )


def test_order_context_projection_keeps_lookups_and_requires_complete_response_inputs(monkeypatch):
    from dataclasses import replace
    from algobench import formal_pair_reducers
    artifacts=_response_boundary_artifacts()
    full=build_pair_stock_context(artifacts)
    projected=build_pair_stock_context(artifacts,include_responses=False)
    assert full.response_complete and full.response.event_count>0
    assert not projected.response_complete and projected.response.event_count==0
    for name in ('lifecycle','order_prestate','cancel_prestate'):
        a,b=(getattr(context,name) for context in (full,projected))
        assert set(a.columns)==set(b.columns)
        for column in a.columns:
            np.testing.assert_array_equal(a.columns[column],b.columns[column])
    def unnecessary(*args,**kwargs):
        raise AssertionError('empty response plan created an evaluator')
    monkeypatch.setattr(formal_pair_reducers,'ResponseBatchEvaluator',unnecessary)
    sink=PairReducerSink(PairReductionPlan(signatures=()),response_execution_mode='optimized')
    sink.bind_context(replace(artifacts,pair_stock_context=projected))
    assert sink.pair_stock_context is projected and sink._response_evaluator is None
    plan=ResponseReductionPlan(outputs=(object(),))
    with pytest.raises(ValueError,match='complete impact context'):
        ResponseBatchEvaluator(context=projected,plan=plan)


def test_pair_context_uses_readonly_columnar_lookups_with_scalar_indexes():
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
    assert isinstance(context.lifecycle.position_by_key, MappingProxyType)
    assert isinstance(context.cancel_prestate.position_by_key, MappingProxyType)
    assert context.lifecycle.position(3) == 0
    assert context.lifecycle.position(7) == 1
    assert context.lifecycle.position(999) is None
    assert context.lifecycle.positions(
        np.asarray([7, 999, 3], dtype=np.int64)
    ).tolist() == [1, -1, 0]
    assert context.lifecycle.positions(
        np.asarray([[7, 7, 999], [3, 3, 7]], dtype=np.int64)
    ).tolist() == [[1, 1, -1], [0, 0, 1]]
    assert context.cancel_prestate.position((3, 31)) == 0
    assert context.cancel_prestate.position((7, 71)) == 1
    assert context.cancel_prestate.position((3, 999)) is None
    assert context.cancel_prestate.positions(
        np.asarray([[7, 7, 999], [3, 3, 7]], dtype=np.int64),
        np.asarray([[71, 71, 1], [31, 31, 71]], dtype=np.int64),
    ).tolist() == [[1, 1, -1], [0, 0, 1]]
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
    positions = np.asarray([0, 50, 98, 99], dtype=np.int64)
    assert np.array_equal(
        sparse.take(positions),
        np.asarray([0.0, 0.0, 0.0, 1.0]),
    )
    assert np.array_equal(
        dense.take(positions),
        np.ones(len(positions), dtype=np.float64),
    )


def test_response_chunk_scan_matches_scalar_formal_order_bitwise():
    base = _empty_artifacts()
    action = pd.Timestamp("2024-01-02 09:30:00.300000000")
    event_count = 256
    strength_column = MARKET_IMPACT_STRENGTH_COLUMNS[0]
    rows = []
    strengths = np.linspace(0.01, 0.5, event_count)
    strengths[200] = 1.0
    strengths[201] = 0.999
    for position in range(event_count):
        common = {
            "schema_version": MARKET_IMPACT_SCHEMA_VERSION,
            "date": base.date,
            "code": base.code,
            "channel_no": 1,
            "shock_seq": position + 1,
            "shock_ts": (
                pd.Timestamp("2024-01-02 09:30:00")
                + pd.Timedelta(milliseconds=position)
            ),
            "shock_event_pos": position,
            "shock_etype": "order",
            "trigger_order_ids": (
                (7,) if position >= 180 else ()
            ),
            **{
                column: (
                    float(strengths[position])
                    if column == strength_column
                    else 0.0
                )
                for column in MARKET_IMPACT_STRENGTH_COLUMNS
            },
            "normal_trade_qty": 0.0,
            "visible_trade_depth": 0.0,
            "short_volatility": 0.0,
            "normal_volatility": 0.0,
        }
        rows.append({**common, "response_side": "B"})
        rows.append(
            {
                **common,
                "response_side": "S",
                strength_column: 0.0,
            }
        )
    event_prestate = base.event_prestate.copy()
    event_prestate.loc[event_prestate["action_order_id"].eq(7), "seq"] = 300
    artifacts = SharedArtifacts(
        **{
            **base.__dict__,
            "event_prestate": event_prestate,
            "market_impacts": pd.DataFrame(
                rows,
                columns=MARKET_IMPACT_COLUMNS,
            ),
        }
    )
    context = build_pair_stock_context(artifacts)
    signature = ("exact-response-signature",)
    kernel = ResponseKernelSignature(
        theta_wall_seconds=2.063053908471218,
        theta_events=38195.35120753531,
        p=1.0,
    )
    rule = ResponseRuleSpec(
        strength_column=strength_column,
        action_mode="aggressive",
        response_kind="best_quote",
    )
    group = ResponseComputeGroup(
        base_logic="response_test",
        evaluator="market_impact_exact_v1",
        pair_score_signature=signature,
        kernel_signature=kernel,
        action_profile_signature=ResponseActionProfileSignature(
            semantics="test",
            c_price=1.0,
            c_quantity_reduction=1.0,
            c_queue_improvement=1.0,
        ),
        rule_specs=(rule,),
    )
    identity = ("response-test-output",)
    plan = ResponseReductionPlan(
        kernel_signatures=(kernel,),
        rule_specs=(rule,),
        compute_groups=(group,),
        outputs=(
            ResponseOutputSpec(
                output_identity=identity,
                base_logic="response_test",
                registered_logic="response_test",
                compute_group=group,
            ),
        ),
    )
    repeated_edge_count = 257
    single_edge_columns = {
        "cancel_order_id": np.asarray([7], dtype=np.int64),
        "cancel_seq": np.asarray([300], dtype=np.int64),
        "cancel_ts": np.asarray(
            [action.to_datetime64()],
            dtype="datetime64[ns]",
        ),
        "replacement_order_id": np.asarray([3], dtype=np.int64),
        "replacement_submit_seq": np.asarray([301], dtype=np.int64),
        "replacement_submit_ts": np.asarray(
            [
                (
                    action + pd.Timedelta(milliseconds=1)
                ).to_datetime64()
            ],
            dtype="datetime64[ns]",
        ),
        "directed_price_change_ticks": np.asarray(
            [1.0], dtype=np.float64
        ),
        "cancel_remaining_before": np.asarray(
            [10.0], dtype=np.float64
        ),
        "replacement_submit_qty": np.asarray(
            [8.0], dtype=np.float64
        ),
        "edge_score": np.asarray([0.8], dtype=np.float64),
        "abs_delta_t_seconds": np.asarray(
            [0.001], dtype=np.float64
        ),
        "side": np.asarray(["B"], dtype=object),
    }
    repeated_columns = {
        name: np.repeat(values, repeated_edge_count)
        for name, values in single_edge_columns.items()
    }
    repeated_actions = (
        action.to_datetime64()
        + np.arange(repeated_edge_count).astype("timedelta64[us]")
    ).astype("datetime64[ns]")
    repeated_columns["cancel_ts"] = repeated_actions
    repeated_columns["replacement_submit_ts"] = (
        repeated_actions + np.timedelta64(1, "ms")
    )
    repeated_columns["edge_score"] = np.linspace(
        0.8, 0.6, repeated_edge_count, dtype=np.float64
    )
    frame = ScoredPairArrays(
        columns=MappingProxyType(repeated_columns)
    )
    evaluator = ResponseBatchEvaluator(
        context=context,
        plan=plan,
        execution_mode="optimized",
    )
    actual = evaluator.evaluate(None, {signature: frame})[identity]
    adaptive = ResponseBatchEvaluator(
        context=context,
        plan=plan,
        execution_mode="optimized",
        enable_adaptive_prelookup=True,
    )
    adaptive_result = adaptive.evaluate(None, {signature: frame})[
        identity
    ]
    baseline = ResponseBatchEvaluator(
        context=context,
        plan=plan,
        execution_mode="optimized",
    )
    baseline._time_weighted_node_maxima = {}
    baseline._time_weighted_node_argmax = {}
    baseline._time_weighted_event_values = {}
    baseline._time_weighted_origins = {}
    baseline_result = baseline.evaluate(None, {signature: frame})[identity]
    compare_response_batches_exact(
        baseline_result,
        actual,
        code=context.code,
        date=context.date,
        output_identity=str(identity),
    )
    assert np.array_equal(
        adaptive.local_best_scores,
        evaluator.local_best_scores,
        equal_nan=True,
    )
    assert adaptive_result.source_edge_positions is not None
    assert len(adaptive_result.edge_score) <= repeated_edge_count
    np.testing.assert_array_equal(
        adaptive_result.cancel_order_id,
        frame.array("cancel_order_id")[
            adaptive_result.source_edge_positions
        ],
    )
    consistency = 0.8 * (1.0 - math.exp(-1.0))
    candidates = []
    for position in range(event_count):
        if position >= 180:
            continue
        time_score = time_kernels(
            rows[position * 2]["shock_ts"],
            action,
            position + 1,
            300,
            theta_wall_seconds=kernel.theta_wall_seconds,
            theta_events=kernel.theta_events,
            p=kernel.p,
        ).hybrid
        score = min(
            max(
                float(strengths[position])
                * time_score
                * float(consistency),
                0.0,
            ),
            1.0,
        )
        candidates.append((score, position + 1, "best_quote"))
    expected = max(candidates)

    assert float(actual.edge_score[0]).hex() == expected[0].hex()
    assert (
        actual.source_labels[int(actual.response_source_code[0])]
        == expected[2]
    )
    assert (
        evaluator.telemetry()["response_time_weighted_range_queries"]
        > 0
    )
    assert (
        evaluator.telemetry()["response_time_weighted_range_queries"]
        <= repeated_edge_count
    )
    assert evaluator.telemetry()["response_time_weighted_batch_queries"] == 1
    assert (
        evaluator.telemetry()["response_time_weighted_batch_edges"]
        == repeated_edge_count
    )
    assert (
        0
        < evaluator.telemetry()["response_time_weighted_unique_ranges"]
        <= repeated_edge_count
    )
    assert (
        evaluator.telemetry()["response_time_weighted_range_dedup_saved"]
        > 0
    )
    assert (
        0 <= evaluator.telemetry()["response_time_weighted_range_fallbacks"]
        <= repeated_edge_count
    )
    assert adaptive.telemetry()["response_adaptive_pilot_batches"] == 1
    assert adaptive.telemetry()["response_adaptive_pilot_edges"] == 4
    assert (
        adaptive.telemetry()["response_adaptive_ordered_pilot_batches"]
        + adaptive.telemetry()["response_adaptive_sort_fallback_batches"]
        == 1
    )
    assert (
        adaptive.telemetry()["response_adaptive_final_edges"]
        <= repeated_edge_count
    )
    assert (
        evaluator.telemetry()[
            "response_time_weighted_range_exclusion_retries"
        ]
        > 0
    )
    assert (
        evaluator.telemetry()["response_block_impacts_scanned"]
        <= repeated_edge_count
    )
    assert (
        evaluator.telemetry()["response_block_impacts_scanned"]
        < baseline.telemetry()["response_block_impacts_scanned"]
    )
    assert (
        evaluator.telemetry()[
            "response_time_weighted_bound_kernel_count"
        ]
        == 1
    )
    assert (
        evaluator.telemetry()["response_time_weighted_bound_bytes"] > 0
    )
    assert evaluator._time_weighted_node_argmax[kernel].dtype == np.int32
    assert not evaluator._time_weighted_node_argmax[kernel].flags.writeable
    assert (
        evaluator.telemetry()["response_time_weighted_range_positions"]
        > 0
    )
    assert (
        evaluator.telemetry()["response_block_impacts_scanned"]
        <= baseline.telemetry()["response_block_impacts_scanned"] // 4
    )

    duplicate_frame = ScoredPairArrays(
        columns=MappingProxyType(
            {
                name: np.repeat(values, repeated_edge_count)
                for name, values in single_edge_columns.items()
            }
        )
    )
    duplicate = ResponseBatchEvaluator(
        context=context,
        plan=plan,
        execution_mode="optimized",
    )
    duplicate_result = duplicate.evaluate(
        None, {signature: duplicate_frame}
    )[identity]
    duplicate_baseline = ResponseBatchEvaluator(
        context=context,
        plan=plan,
        execution_mode="optimized",
    )
    duplicate_baseline._time_weighted_node_maxima = {}
    duplicate_baseline._time_weighted_node_argmax = {}
    duplicate_baseline._time_weighted_event_values = {}
    duplicate_baseline._time_weighted_origins = {}
    compare_response_batches_exact(
        duplicate_baseline.evaluate(
            None, {signature: duplicate_frame}
        )[identity],
        duplicate_result,
        code=context.code,
        date=context.date,
        output_identity=str(identity),
    )
    assert (
        duplicate.telemetry()[
            "response_time_weighted_action_dedup_saved"
        ]
        >= repeated_edge_count - 1
    )
    assert (
        duplicate.telemetry()["response_time_weighted_action_runs"]
        < repeated_edge_count
    )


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
        if mode == "optimized":
            assert telemetry["response_block_index_enabled"] is False
            assert (
                telemetry["response_block_index_fallback_reason"]
                == "empty_response_context"
            )
        assert telemetry["response_lookback_seconds"] == 1.0
        assert telemetry["response_selected_impact_rows"] == 0
        assert telemetry["response_outside_lookback_rejected_count"] == 0
        assert telemetry["response_window_lower_bound_hits"] == 0

    with pytest.raises(ValueError, match="response execution mode"):
        ResponseBatchEvaluator(
            context=context,
            plan=ResponseReductionPlan(),
            execution_mode="shadow",
        )


def test_response_context_before_action_has_exact_one_second_boundaries():
    context = build_pair_stock_context(
        _response_boundary_artifacts()
    ).response
    action = pd.Timestamp("2024-01-02 09:30:02")

    selected = context.before_action(
        "B",
        action_seq=50,
        action_ts_ns=action.value,
        lookback_seconds=1.0,
        evidence_start_ts_ns=pd.Timestamp(
            "2024-01-02 09:30:00"
        ).value,
    )

    assert context.shock_sequences[list(selected)].tolist() == [20, 30, 40]


@pytest.mark.parametrize(
    ("cancel_seq", "replacement_seq", "expected_seq", "expected_ts"),
    (
        (50, 60, 50, "2024-01-02 09:30:02"),
        (60, 50, 50, "2024-01-02 09:30:02"),
    ),
)
def test_response_action_anchor_uses_first_cancel_or_replacement(
    cancel_seq, replacement_seq, expected_seq, expected_ts
):
    edge = SimpleNamespace(
        cancel_seq=cancel_seq,
        cancel_ts=pd.Timestamp("2024-01-02 09:30:02"),
        replacement_submit_seq=replacement_seq,
        replacement_submit_ts=pd.Timestamp("2024-01-02 09:30:02"),
    )

    assert _response_action_anchor(edge) == (
        expected_seq,
        pd.Timestamp(expected_ts),
    )


def test_response_context_rejects_nonmonotonic_shock_timestamps():
    artifacts = _response_boundary_artifacts()
    impacts = artifacts.market_impacts.copy()
    impacts.loc[
        impacts["shock_seq"].eq(30), "shock_ts"
    ] = pd.Timestamp("2024-01-02 09:30:00.500")

    with pytest.raises(ValueError, match="timestamps must already be ordered"):
        build_pair_stock_context(
            SharedArtifacts(
                **{
                    **artifacts.__dict__,
                    "market_impacts": impacts,
                }
            )
        )


@pytest.mark.parametrize(('column', 'value'), [('shock_seq', 2**54+1), ('normal_trade_qty', np.nan)])
def test_response_context_rejects_mismatched_numeric_metadata(column, value):
    artifacts = _response_boundary_artifacts()
    impacts = artifacts.market_impacts.copy()
    impacts.loc[impacts.index[1], column] = value
    with pytest.raises(ValueError, match=f'market impact B/S metadata differs for column {column}'):
        build_pair_stock_context(SharedArtifacts(**{**artifacts.__dict__, 'market_impacts': impacts}))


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


def test_response_local_best_batch_matches_scalar_updates_exactly():
    rng = np.random.default_rng(20260728)
    anchors = rng.integers(-1, 17, size=2_000, dtype=np.int64)
    scores = rng.choice(
        np.asarray([0.0, 0.2, 0.5, 0.9, np.nan]),
        size=len(anchors),
    )
    absolute_deltas = rng.choice(
        np.asarray([0.0, 0.1, 0.2, 1.0]),
        size=len(anchors),
    )
    sequences = rng.integers(1, 100, size=len(anchors), dtype=np.int64)
    order_ids = rng.integers(
        1, 1_000, size=len(anchors), dtype=np.int64
    )
    expected = ResponseLocalBestState.allocate(
        compute_group_count=1,
        cancel_anchor_count=17,
    )
    actual = ResponseLocalBestState.allocate(
        compute_group_count=1,
        cancel_anchor_count=17,
    )

    for start, end in ((0, 731), (731, len(anchors))):
        for position in range(start, end):
            if anchors[position] < 0 or not math.isfinite(
                float(scores[position])
            ):
                continue
            expected.update(
                compute_group_position=0,
                cancel_anchor_position=int(anchors[position]),
                score=float(scores[position]),
                abs_delta_t_seconds=float(absolute_deltas[position]),
                replacement_submit_seq=int(sequences[position]),
                replacement_order_id=int(order_ids[position]),
            )
        actual.update_batch(
            compute_group_position=0,
            cancel_anchor_positions=anchors[start:end],
            scores=scores[start:end],
            abs_delta_t_seconds=absolute_deltas[start:end],
            replacement_submit_sequences=sequences[start:end],
            replacement_order_ids=order_ids[start:end],
        )

    assert np.array_equal(actual.score, expected.score)
    assert np.array_equal(
        actual.abs_delta_t_seconds, expected.abs_delta_t_seconds
    )
    assert np.array_equal(
        actual.replacement_submit_seq,
        expected.replacement_submit_seq,
    )
    assert np.array_equal(
        actual.replacement_order_id, expected.replacement_order_id
    )


def test_response_local_best_ordered_fast_path_matches_scalar_updates_exactly():
    rng = np.random.default_rng(20260806)
    anchors = np.repeat(np.arange(31, dtype=np.int64), 257)
    scores = rng.choice(
        np.asarray([0.0, 0.2, 0.5, 0.9]), size=len(anchors)
    )
    absolute_deltas = rng.choice(
        np.asarray([0.0, 0.1, 0.2, 1.0]), size=len(anchors)
    )
    sequences = rng.integers(1, 100, size=len(anchors), dtype=np.int64)
    order_ids = rng.integers(1, 1_000, size=len(anchors), dtype=np.int64)
    expected = ResponseLocalBestState.allocate(
        compute_group_count=1,
        cancel_anchor_count=31,
    )
    actual = ResponseLocalBestState.allocate(
        compute_group_count=1,
        cancel_anchor_count=31,
    )

    for position in range(len(anchors)):
        expected.update(
            compute_group_position=0,
            cancel_anchor_position=int(anchors[position]),
            score=float(scores[position]),
            abs_delta_t_seconds=float(absolute_deltas[position]),
            replacement_submit_seq=int(sequences[position]),
            replacement_order_id=int(order_ids[position]),
        )
    actual.update_batch(
        compute_group_position=0,
        cancel_anchor_positions=anchors,
        scores=scores,
        abs_delta_t_seconds=absolute_deltas,
        replacement_submit_sequences=sequences,
        replacement_order_ids=order_ids,
    )

    assert np.array_equal(actual.score, expected.score)
    assert np.array_equal(
        actual.abs_delta_t_seconds, expected.abs_delta_t_seconds
    )
    assert np.array_equal(
        actual.replacement_submit_seq, expected.replacement_submit_seq
    )
    assert np.array_equal(
        actual.replacement_order_id, expected.replacement_order_id
    )


def test_response_action_profiles_match_scalar_edge_contract_exactly():
    context = build_pair_stock_context(_empty_artifacts())
    evaluator = object.__new__(ResponseBatchEvaluator)
    evaluator.context = context
    signature = ResponseActionProfileSignature(
        semantics="replacement_action_profile_v1",
        c_price=0.3,
        c_quantity_reduction=0.7,
        c_queue_improvement=0.4,
    )
    cancel_ids = np.asarray([7, 3, 999, 7, 3], dtype=np.int64)
    cancel_sequences = np.asarray(
        [71, 31, 1, 999, 31], dtype=np.int64
    )
    replacement_ids = np.asarray(
        [3, 7, 3, 7, 999], dtype=np.int64
    )
    directed = np.asarray(
        [1.0, -2.0, np.nan, np.inf, 0.0], dtype=np.float64
    )
    old_quantities = np.asarray(
        [10.0, 10.0, 0.0, np.nan, 5.0], dtype=np.float64
    )
    new_quantities = np.asarray(
        [8.0, 12.0, 1.0, 2.0, -1.0], dtype=np.float64
    )

    actual = evaluator._batch_action_profiles(
        signatures=(signature,),
        cancel_ids=cancel_ids,
        cancel_sequences=cancel_sequences,
        replacement_ids=replacement_ids,
        directed_changes=directed,
        cancel_remaining=old_quantities,
        replacement_quantities=new_quantities,
    )[signature]
    expected_aggressive = []
    expected_retreat = []
    expected_queue = []
    for position in range(len(cancel_ids)):
        directed_value = float(directed[position])
        aggressive = (
            sat(max(directed_value, 0.0), c=signature.c_price)
            if math.isfinite(directed_value)
            else 0.0
        )
        retreat_price = (
            sat(max(-directed_value, 0.0), c=signature.c_price)
            if math.isfinite(directed_value)
            else 0.0
        )
        old_quantity = float(old_quantities[position])
        new_quantity = float(new_quantities[position])
        quantity = (
            sat(
                max(old_quantity - new_quantity, 0.0) / old_quantity,
                c=signature.c_quantity_reduction,
            )
            if (
                math.isfinite(old_quantity)
                and old_quantity > 0.0
                and math.isfinite(new_quantity)
                and new_quantity >= 0.0
            )
            else 0.0
        )
        cancel = context.cancel_prestate.get(
            (int(cancel_ids[position]), int(cancel_sequences[position]))
        )
        replacement = context.order_prestate.get(
            int(replacement_ids[position])
        )
        old_ahead = None if cancel is None else cancel.get("qty_ahead_pre")
        new_ahead = (
            None
            if replacement is None
            else replacement.get("qty_ahead_pre")
        )
        queue_evidence = (
            max(float(old_ahead) - float(new_ahead), 0.0)
            / float(old_ahead)
            if (
                old_ahead is not None
                and new_ahead is not None
                and math.isfinite(float(old_ahead))
                and float(old_ahead) > 0.0
                and math.isfinite(float(new_ahead))
                and float(new_ahead) >= 0.0
            )
            else 0.0
        )
        expected_aggressive.append(aggressive)
        expected_retreat.append(max(retreat_price, quantity))
        expected_queue.append(
            sat(queue_evidence, c=signature.c_queue_improvement)
        )

    for actual_values, expected_values in zip(
        actual,
        (
            expected_aggressive,
            expected_retreat,
            expected_queue,
        ),
        strict=True,
    ):
        assert np.array_equal(
            actual_values,
            np.asarray(expected_values, dtype=np.float64),
        )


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


def test_block_index_is_low_memory_budgeted_and_has_no_topk_payload():
    event_count = 260
    timestamps = np.arange(
        event_count,
        dtype="timedelta64[ms]",
    ) + np.datetime64("2024-01-02T09:30:00", "ms")
    strengths = MappingProxyType(
        {
            column: StrengthColumn.from_values(
                np.zeros(event_count * 2, dtype=np.float64)
            )
            for column in MARKET_IMPACT_STRENGTH_COLUMNS
        }
    )

    index = ResponseImpactBlockIndex.build(
        shock_timestamps=timestamps,
        strengths=strengths,
        block_size=128,
        index_budget_bytes=64 * 1024 * 1024,
    )

    assert index.enabled
    assert index.block_count == 3
    assert index.node_count == 7
    assert index.node_argmax_source_position.size == 0
    assert index.actual_block_tree_bytes == index.retained_bytes()
    assert index.actual_block_tree_bytes <= (
        index.projected_block_tree_bytes
    )
    assert index.actual_block_tree_bytes <= index.index_budget_bytes
    assert index.projected_topk_tree_bytes_int32 > (
        index.projected_block_tree_bytes
    )
    assert index.projected_topk_tree_bytes_int64 > (
        index.projected_topk_tree_bytes_int32
    )
    assert index.covering_nodes(0, index.block_count)
    assert not index.node_max_strength.flags.writeable

    fallback = ResponseImpactBlockIndex.build(
        shock_timestamps=timestamps,
        strengths=strengths,
        block_size=128,
        index_budget_bytes=index.projected_block_tree_bytes - 1,
    )
    assert not fallback.enabled
    assert fallback.fallback_reason == "index_budget_fallback"
    assert fallback.node_max_strength.size == 0


def test_upward_product_bound_never_rounds_below_plain_product():
    values = (0.1, 0.2, 0.3)
    bound = upward_product_bound(*values)

    assert bound >= values[0] * values[1] * values[2]
    assert not should_prune_response_output(bound, bound)
    assert np.isnan(upward_product_bound(0.5, np.nan))


def test_upward_score_product_bound_does_not_clamp_intermediate_values():
    values = (1e20, 1e-20, 0.3)
    bound = upward_score_product_bound(*values)

    assert bound >= values[0] * values[1] * values[2]
    assert bound < 1.0
    assert np.isnan(upward_score_product_bound(1.0, np.nan))


def test_separable_p1_bound_covers_random_exact_nanosecond_kernels():
    rng = np.random.default_rng(20260727)
    kernel = ResponseKernelSignature(
        theta_wall_seconds=2.063053908471218,
        theta_events=38195.35120753531,
        p=1.0,
    )
    boundary_start = pd.Timestamp("2026-03-25 09:30:00").value
    boundary_end = pd.Timestamp("2026-03-25 09:33:00").value
    shock_offsets_ns = np.sort(
        rng.integers(0, 1_000_000_000, size=512, dtype=np.int64)
    )
    shock_timestamps = boundary_start + shock_offsets_ns
    shock_sequences = np.cumsum(
        rng.integers(1, 50, size=512, dtype=np.int64)
    )
    strengths = rng.random(512)
    timestamps_us = shock_timestamps // 1_000
    origin_us = int(timestamps_us[0])
    origin_seq = int(shock_sequences[0])
    shock_weight = np.exp(
        0.5
        * (
            (
                (timestamps_us - origin_us).astype(np.float64)
                * 1e-6
                / kernel.theta_wall_seconds
            )
            + (
                (shock_sequences - origin_seq).astype(np.float64)
                / kernel.theta_events
            )
        )
    )
    weighted = np.nextafter(strengths * shock_weight, math.inf)
    for _ in range(100):
        right = int(rng.integers(1, len(shock_timestamps) + 1))
        left = int(rng.integers(0, right))
        action_ts_ns = int(
            shock_timestamps[right - 1]
            + rng.integers(0, 1_000_000)
        )
        action_seq = int(
            shock_sequences[right - 1] + rng.integers(1, 100)
        )
        action_exponent = -0.5 * (
            (
                ((action_ts_ns // 1_000) - origin_us)
                * 1e-6
                / kernel.theta_wall_seconds
            )
            + ((action_seq - origin_seq) / kernel.theta_events)
        )
        action_exponent += (
            0.5e-6 / kernel.theta_wall_seconds
            + 0.5 / kernel.theta_events
            + 1e-12
        )
        bound = upward_score_product_bound(
            float(np.max(weighted[left:right])),
            math.nextafter(math.exp(action_exponent), math.inf),
        )
        exact = max(
            (
                float(strengths[position])
                * _response_time_kernel_hybrid_exact(
                    shock_ts_ns=int(shock_timestamps[position]),
                    action_ts_ns=action_ts_ns,
                    shock_seq=int(shock_sequences[position]),
                    action_seq=action_seq,
                    theta_wall_seconds=kernel.theta_wall_seconds,
                    theta_events=kernel.theta_events,
                    p=kernel.p,
                    boundary_start_ts_ns=boundary_start,
                    boundary_end_ts_ns=boundary_end,
                )
                for position in range(left, right)
            ),
            default=0.0,
        )
        assert bound >= exact


@pytest.mark.parametrize(
    ("shock", "action", "shock_seq", "action_seq", "p"),
    (
        (
            "2026-03-25 09:31:00.123",
            "2026-03-25 09:31:01.241",
            10,
            13,
            1.0,
        ),
        (
            "2026-03-25 09:31:01.241",
            "2026-03-25 09:31:00.123",
            13,
            10,
            1.0,
        ),
        (
            "2026-03-25 09:30:00.123456789",
            "2026-03-25 09:30:00.987654321",
            1_000,
            2_000,
            1.0,
        ),
        (
            "2026-03-25 09:30:00.000000000",
            "2026-03-25 09:30:00.000000999",
            10,
            10,
            1.0,
        ),
        (
            "2026-03-25 09:29:59.999999999",
            "2026-03-25 09:30:00.000000000",
            9,
            10,
            1.5,
        ),
        (
            "2026-03-25 10:29:59.999999999",
            "2026-03-25 10:30:00.000000000",
            20,
            21,
            2.0,
        ),
    ),
)
def test_response_fast_time_kernel_is_bitwise_formal_exact(
    shock: str,
    action: str,
    shock_seq: int,
    action_seq: int,
    p: float,
) -> None:
    shock_ts = pd.Timestamp(shock)
    action_ts = pd.Timestamp(action)
    boundary_start = pd.Timestamp("2026-03-25 09:30:00")
    boundary_end = pd.Timestamp("2026-03-25 10:30:00")
    expected = time_kernels(
        shock_ts,
        action_ts,
        shock_seq,
        action_seq,
        theta_wall_seconds=2.063053908471218,
        theta_events=38195.35120753531,
        p=p,
    ).hybrid
    actual = _response_time_kernel_hybrid_exact(
        shock_ts_ns=shock_ts.value,
        action_ts_ns=action_ts.value,
        shock_seq=shock_seq,
        action_seq=action_seq,
        theta_wall_seconds=2.063053908471218,
        theta_events=38195.35120753531,
        p=p,
        boundary_start_ts_ns=boundary_start.value,
        boundary_end_ts_ns=boundary_end.value,
    )
    batch_actual = _response_time_kernel_hybrid_exact_array(
        shock_timestamps_ns=np.asarray([shock_ts.value], dtype=np.int64),
        action_timestamps_ns=np.asarray([action_ts.value], dtype=np.int64),
        shock_sequences=np.asarray([shock_seq], dtype=np.int64),
        action_sequences=np.asarray([action_seq], dtype=np.int64),
        theta_wall_seconds=2.063053908471218,
        theta_events=38195.35120753531,
        p=p,
        boundary_start_ts_ns=boundary_start.value,
        boundary_end_ts_ns=boundary_end.value,
    )

    assert actual.hex() == expected.hex()
    assert float(batch_actual[0]).hex() == actual.hex()


@pytest.mark.parametrize("power", [0.5, 1.0, 2.0])
def test_response_exact_kernel_batch_matches_scalar_randomized(power):
    rng = np.random.default_rng(20260728)
    size = 500
    boundary_start = pd.Timestamp("2026-03-25 09:30:00").value
    boundary_end = pd.Timestamp("2026-03-25 10:30:00").value
    shocks = boundary_start + rng.integers(
        -1_000,
        3_600_000_001_000,
        size=size,
        dtype=np.int64,
    )
    actions = boundary_start + rng.integers(
        -1_000,
        3_600_000_001_000,
        size=size,
        dtype=np.int64,
    )
    shock_sequences = rng.integers(1, 1_000_000, size=size, dtype=np.int64)
    action_sequences = rng.integers(1, 1_000_000, size=size, dtype=np.int64)
    actual = _response_time_kernel_hybrid_exact_array(
        shock_timestamps_ns=shocks,
        action_timestamps_ns=actions,
        shock_sequences=shock_sequences,
        action_sequences=action_sequences,
        theta_wall_seconds=2.063053908471218,
        theta_events=38195.35120753531,
        p=power,
        boundary_start_ts_ns=boundary_start,
        boundary_end_ts_ns=boundary_end,
    )
    expected = np.asarray(
        [
            time_kernels(
                pd.Timestamp(int(shock)),
                pd.Timestamp(int(action)),
                int(shock_seq),
                int(action_seq),
                theta_wall_seconds=2.063053908471218,
                theta_events=38195.35120753531,
                p=power,
            ).hybrid
            for shock, action, shock_seq, action_seq in zip(
                shocks,
                actions,
                shock_sequences,
                action_sequences,
                strict=True,
            )
        ],
        dtype=np.float64,
    )

    assert np.array_equal(actual, expected)


def test_response_array_reducer_materializes_only_bounded_winners():
    context = build_pair_stock_context(_empty_artifacts())
    source = ScoredPairArrays(
        columns=MappingProxyType(
            {
                "cancel_order_id": np.asarray(
                    [7, 3], dtype=np.int64
                ),
                "cancel_seq": np.asarray([71, 31], dtype=np.int64),
                "replacement_order_id": np.asarray(
                    [8, 4], dtype=np.int64
                ),
                "replacement_submit_seq": np.asarray(
                    [72, 32], dtype=np.int64
                ),
                "abs_delta_t_seconds": np.asarray(
                    [0.2, 0.1], dtype=np.float64
                ),
                "sequence_mode": np.asarray(
                    ["cancel_first", "cancel_first"],
                    dtype=object,
                ),
                "edge_score": np.asarray(
                    [0.9, 0.8], dtype=np.float64
                ),
            }
        )
    )
    response = ResponseScoreBatch(
        cancel_order_id=source.array("cancel_order_id"),
        replacement_order_id=source.array("replacement_order_id"),
        edge_score=np.asarray([0.4, 0.5], dtype=np.float64),
        response_action_ts_ns=np.asarray([20, 10], dtype=np.int64),
        response_source_code=np.asarray([0, 0], dtype=np.int32),
        selected_mask=np.asarray([True, True], dtype=bool),
        source_labels=("own_bbo_aggressive",),
    )
    reducer = ResponseArrayLocalBestReducer()
    reducer.bind_context(context)

    reducer.consume_response(source, response)
    assert reducer.bounded_output_dataframe_build_count == 0
    result = reducer.finish(stats=None)

    assert reducer.bounded_output_dataframe_build_count == 1
    assert result["cancel_order_id"].tolist() == [3, 7]
    assert result["edge_score"].tolist() == [0.5, 0.4]
    assert result["response_source"].tolist() == [
        "own_bbo_aggressive",
        "own_bbo_aggressive",
    ]


def test_array_local_best_reducer_matches_exact_dataframe_reduction():
    from algobench.formal_pairing import reduce_local_best

    context = build_pair_stock_context(_empty_artifacts())
    columns = {
        "cancel_order_id": np.asarray(
            [7, 7, 7, 3], dtype=np.int64
        ),
        "cancel_seq": np.asarray(
            [71, 71, 71, 31], dtype=np.int64
        ),
        "replacement_order_id": np.asarray(
            [9, 8, 10, 4], dtype=np.int64
        ),
        "replacement_submit_seq": np.asarray(
            [80, 81, 82, 32], dtype=np.int64
        ),
        "abs_delta_t_seconds": np.asarray(
            [0.4, 0.2, 0.2, 0.1], dtype=np.float64
        ),
        "sequence_mode": np.asarray(
            ["cancel_first"] * 4, dtype=object
        ),
        "edge_score": np.asarray(
            [0.6, 0.6, 0.6, 0.7], dtype=np.float64
        ),
        "winner_marker": np.asarray(
            ["time", "id", "sequence", "other"], dtype=object
        ),
    }
    first = ScoredPairArrays(
        columns=MappingProxyType(
            {name: values[:2] for name, values in columns.items()}
        )
    )
    second = ScoredPairArrays(
        columns=MappingProxyType(
            {name: values[2:] for name, values in columns.items()}
        )
    )
    reducer = ArrayLocalBestPairReducer()
    reducer.bind_context(context)

    reducer.consume_arrays(first)
    reducer.consume_arrays(second)
    assert reducer.bounded_output_dataframe_build_count == 0
    actual = reducer.finish(stats=None)

    expected = None
    for batch in (
        pd.DataFrame(dict(first.columns)),
        pd.DataFrame(dict(second.columns)),
    ):
        expected = reduce_local_best(expected, batch)
    assert expected is not None
    pd.testing.assert_frame_equal(
        actual.reset_index(drop=True),
        expected.reset_index(drop=True),
        check_exact=True,
    )
    assert actual["winner_marker"].tolist() == ["other", "id"]
    assert reducer.bounded_output_dataframe_build_count == 1


def test_response_array_reducer_vectorizes_anchor_lookup_and_tie_breaks():
    context = build_pair_stock_context(_empty_artifacts())
    positions = context.cancel_prestate.positions(
        np.asarray([7, 3, 999], dtype=np.int64),
        np.asarray([71, 31, 1], dtype=np.int64),
    )
    assert positions.tolist() == [1, 0, -1]

    source = ScoredPairArrays(
        columns=MappingProxyType(
            {
                "cancel_order_id": np.asarray(
                    [7, 7, 7, 7, 3, 999], dtype=np.int64
                ),
                "cancel_seq": np.asarray(
                    [71, 71, 71, 71, 31, 1], dtype=np.int64
                ),
                "replacement_order_id": np.asarray(
                    [9, 10, 11, 8, 4, 1000], dtype=np.int64
                ),
                "replacement_submit_seq": np.asarray(
                    [80, 82, 81, 81, 32, 2], dtype=np.int64
                ),
                "abs_delta_t_seconds": np.asarray(
                    [0.4, 0.2, 0.2, 0.2, 0.1, 0.1],
                    dtype=np.float64,
                ),
                "sequence_mode": np.asarray(
                    ["cancel_first"] * 6, dtype=object
                ),
                "edge_score": np.asarray(
                    [0.9, 0.8, 0.7, 0.6, 0.5, 0.4],
                    dtype=np.float64,
                ),
                "winner_marker": np.asarray(
                    ["score", "time", "sequence", "id", "other", "missing"],
                    dtype=object,
                ),
            }
        )
    )
    response = ResponseScoreBatch(
        cancel_order_id=source.array("cancel_order_id"),
        replacement_order_id=source.array("replacement_order_id"),
        edge_score=np.asarray(
            [0.6, 0.6, 0.6, 0.6, 0.7, 0.9],
            dtype=np.float64,
        ),
        response_action_ts_ns=np.arange(6, dtype=np.int64),
        response_source_code=np.zeros(6, dtype=np.int32),
        selected_mask=np.ones(6, dtype=bool),
        source_labels=("own_bbo_aggressive",),
    )
    reducer = ResponseArrayLocalBestReducer()
    reducer.bind_context(context)

    reducer.consume_response(source, response)
    result = reducer.finish(stats=None)

    assert result["cancel_order_id"].tolist() == [3, 7]
    assert result["replacement_order_id"].tolist() == [4, 8]
    assert result["winner_marker"].tolist() == ["other", "id"]
    assert result["edge_score"].tolist() == [0.7, 0.6]
