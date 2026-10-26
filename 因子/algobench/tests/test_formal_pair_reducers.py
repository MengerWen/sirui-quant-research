from __future__ import annotations

from dataclasses import replace
import json

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal
import pytest

from algobench.formal_engine import ScoreParameters, SharedArtifacts
from algobench.formal_pair_reducers import (
    BurstReductionSpec,
    GroupReductionSpec,
    PairReducerSink,
    PairReductionPlan,
    PairScoreSignature,
    _bounded_merge_offsets_impl,
    _bounded_split_offsets_impl,
    _bounded_state_update_impl,
)
from algobench.formal_pairing import (
    PAIR_CANDIDATE_BASE_COLUMNS,
    PairCandidateBatchConfig,
    PairCandidateBatchView,
    build_pair_candidate_store,
    iter_scored_pair_frames,
    reduce_local_best,
    score_candidate_components,
)
from algobench.formal_scorers import (
    _best_group_prefixes_impl,
    _best_group_prefixes_numba,
    _bounded_grouped_pair_edges,
    _burst_evidence,
    _reallocation_group_score_arrays,
)
from algobench.formal_scoring_workspace import ScoringWorkspace


DAY = "2024-01-02"
PARAMS = ScoreParameters(
    theta_wall_seconds=1.0,
    theta_events=20.0,
    theta_qty=2.0,
    theta_price=2.0,
    p=1.0,
    w_t=1.0,
    w_q=1.0,
    w_p=1.0,
    theta_chain_length=2.0,
    group_max_orders=3,
    sequence="seq_both",
    matching="match_local_best",
)


def _ts(milliseconds: int) -> pd.Timestamp:
    return pd.Timestamp(DAY) + pd.Timedelta(
        hours=9, minutes=30, milliseconds=milliseconds
    )


def _order(
    order_id: int,
    submit_seq: int,
    submit_ms: int,
    *,
    cancels=(),
) -> dict[str, object]:
    return {
        "date": DAY,
        "code": "000001",
        "channel_no": 2014,
        "order_id": order_id,
        "submit_seq": submit_seq,
        "submit_ts": _ts(submit_ms),
        "side": "B",
        "ord_type": "L",
        "submit_price_tick": (100.0 + order_id) * 100.0,
        "submit_qty": 100.0,
        "pre_best_bid_tick": 9900.0,
        "pre_best_ask_tick": 100000.0,
        "effective_price_tick_pre": (100.0 + order_id) * 100.0,
        "trade_events": [],
        "cancel_events": list(cancels),
    }


def _cancel(seq: int, milliseconds: int) -> dict[str, object]:
    return {
        "seq": seq,
        "ts": _ts(milliseconds),
        "qty": 100.0,
        "remaining_before": 100.0,
        "remaining_after": 0.0,
    }


def test_bounded_group_offset_kernels_keep_first_unique_keys_per_group():
    split_offsets = _bounded_split_offsets_impl(
        np.array([1, 1, 1, 1, 2, 2, 2], dtype=np.int64),
        np.array([10, 10, 10, 10, 20, 20, 20], dtype=np.int64),
        np.array([100, 100, 101, 102, 200, 201, 200], dtype=np.int64),
        2,
    )
    assert split_offsets.tolist() == [0, 2, 4, 5]

    merge_offsets = _bounded_merge_offsets_impl(
        np.array([100, 100, 100, 100, 200, 200, 200], dtype=np.int64),
        np.array([1, 1, 1, 2, 3, 3, 4], dtype=np.int64),
        np.array([10, 10, 11, 20, 30, 30, 40], dtype=np.int64),
        2,
    )
    assert merge_offsets.tolist() == [0, 2, 4, 6]


def test_bounded_group_state_kernel_preserves_cross_batch_top_k_and_dedup():
    counts = np.zeros(2, dtype=np.int8)
    state_integers = np.zeros((2, 2, 6), dtype=np.int64)
    state_floats = np.zeros((2, 2, 6), dtype=np.float64)
    first_integers = np.array(
        [
            [1, 1, 2],
            [10, 10, 20],
            [100, 100, 200],
            [101, 102, 201],
            [11, 12, 21],
            [0, 1, 2],
        ],
        dtype=np.int64,
    )
    first_floats = np.array(
        [
            [1.0, 1.0, 1.0],
            [2.0, 2.0, 2.0],
            [0.3, 0.1, 0.2],
            [3.0, 1.0, 2.0],
            [0.9, 0.8, 0.7],
            [0.6, 0.5, 0.4],
        ]
    )
    _bounded_state_update_impl(
        np.array([0, 0, 1], dtype=np.int64),
        first_integers[0],
        first_integers[1],
        first_integers[2],
        first_integers[3],
        first_integers[4],
        first_floats[0],
        first_floats[1],
        first_floats[2],
        first_floats[3],
        first_floats[4],
        first_floats[5],
        0,
        counts,
        state_integers,
        state_floats,
        2,
        False,
    )
    second_integers = np.array(
        [[1, 1], [10, 10], [100, 100], [101, 103], [13, 14], [3, 4]],
        dtype=np.int64,
    )
    second_floats = np.array(
        [
            [1.0, 1.0],
            [2.0, 2.0],
            [0.05, 0.2],
            [1.0, 2.0],
            [0.7, 0.6],
            [0.3, 0.2],
        ]
    )
    _bounded_state_update_impl(
        np.array([0, 0], dtype=np.int64),
        second_integers[0],
        second_integers[1],
        second_integers[2],
        second_integers[3],
        second_integers[4],
        second_floats[0],
        second_floats[1],
        second_floats[2],
        second_floats[3],
        second_floats[4],
        second_floats[5],
        3,
        counts,
        state_integers,
        state_floats,
        2,
        False,
    )

    assert counts.tolist() == [2, 1]
    assert state_integers[0, :, 3].tolist() == [101, 102]
    assert state_integers[0, :, 4].tolist() == [13, 12]


def test_best_group_prefix_kernel_matches_scalar_prefix_scores_exactly():
    time_values = np.array([0.8, 0.5, 0.9, 0.7, 0.6], dtype=np.float64)
    price_values = np.array([0.9, 0.6, 0.8, 0.5, 0.4], dtype=np.float64)
    replacements = np.array([50.0, 30.0, 20.0, 40.0, 60.0])
    cancels = np.array([100.0, 100.0, 100.0, 90.0, 90.0])
    starts = np.array([0, 3], dtype=np.int64)
    ends = np.array([3, 5], dtype=np.int64)

    actual_scores, actual_sizes = _best_group_prefixes_impl(
        starts,
        ends,
        time_values,
        price_values,
        replacements,
        cancels,
        2.0,
        2,
        False,
    )
    expected_scores = []
    expected_sizes = []
    for start, end in zip(starts, ends, strict=True):
        candidates = [
            _reallocation_group_score_arrays(
                time_values[start : start + size],
                price_values[start : start + size],
                total_new=float(np.sum(replacements[start : start + size])),
                total_cancel=float(cancels[start]),
                theta_qty=2.0,
            )
            for size in range(2, end - start + 1)
        ]
        best_offset = int(np.argmax(candidates))
        expected_scores.append(candidates[best_offset])
        expected_sizes.append(best_offset + 2)

    np.testing.assert_array_equal(actual_scores, expected_scores)
    assert actual_sizes.tolist() == expected_sizes
    if _best_group_prefixes_numba is not None:
        compiled_scores, compiled_sizes = _best_group_prefixes_numba(
            starts,
            ends,
            time_values,
            price_values,
            replacements,
            cancels,
            2.0,
            2,
            False,
        )
        np.testing.assert_array_equal(compiled_scores, actual_scores)
        np.testing.assert_array_equal(compiled_sizes, actual_sizes)


def _store(tmp_path, *, replacements: int, include_groups: bool = True):
    lifecycle = pd.DataFrame(
        [
            _order(1, 1, 0, cancels=[_cancel(10, 10)]),
            *(
                [_order(2, 2, 1, cancels=[_cancel(11, 11)])]
                if include_groups
                else []
            ),
            *[
                _order(order_id, 10 + order_id, 10 + order_id)
                for order_id in range(3, 3 + replacements)
            ],
        ]
    )
    prestate = pd.DataFrame(
        [
            {"seq": 10, "event_leg": "cancel", "action_order_id": 1, "spread_ticks_pre": 200.0},
            *(
                [{"seq": 11, "event_leg": "cancel", "action_order_id": 2, "spread_ticks_pre": 200.0}]
                if include_groups
                else []
            ),
        ]
    )
    specs = [("soft_repost", PARAMS)]
    if include_groups:
        specs.extend(
            [
                ("split_reallocation", PARAMS),
                ("merge_reallocation", PARAMS),
                ("cancel_repost_burst", PARAMS),
            ]
        )
    plan = PairReductionPlan.from_parameter_specs(specs)
    sink = PairReducerSink(plan)
    store = build_pair_candidate_store(
        lifecycle,
        prestate,
        staging_path=tmp_path / f"pairs-{replacements}-{include_groups}.parquet",
        batch_config=PairCandidateBatchConfig(
            cancel_batch_size=1,
            max_pairs_per_batch=2,
            parquet_row_group_rows=2,
        ),
        additional_sinks=(sink,),
    )
    return lifecycle, prestate, store, sink


def _artifacts(lifecycle, prestate, store):
    return SharedArtifacts(
        code="000001",
        date=DAY,
        lifecycle=lifecycle,
        event_prestate=prestate,
        order_prestate=pd.DataFrame(),
        pair_candidates=store,
    )


def test_local_group_and_burst_reducers_match_store_reference_across_batches(tmp_path):
    lifecycle, prestate, store, sink = _store(
        tmp_path, replacements=5, include_groups=True
    )
    assert sink.result is not None
    signature = PairScoreSignature.from_parameters(PARAMS)
    frames = list(
        iter_scored_pair_frames(
            store,
            sequence=PARAMS.sequence,
            theta_wall_seconds=PARAMS.theta_wall_seconds,
            theta_events=PARAMS.theta_events,
            theta_qty=PARAMS.theta_qty,
            theta_price=PARAMS.theta_price,
            p=PARAMS.p,
            w_t=PARAMS.w_t,
            w_q=PARAMS.w_q,
            w_p=PARAMS.w_p,
            include_price=True,
        )
    )
    expected = None
    for frame in frames:
        expected = reduce_local_best(expected, frame)
    assert_frame_equal(
        sink.result.local_best[signature].reset_index(drop=True),
        expected.reset_index(drop=True),
        check_exact=True,
        check_dtype=False,
    )

    artifacts = _artifacts(lifecycle, prestate, store)
    group_spec = GroupReductionSpec(signature, PARAMS.group_max_orders)
    expected_split = _bounded_grouped_pair_edges(
        artifacts,
        PARAMS,
        group_columns=("cancel_order_id", "cancel_seq"),
        sort_columns=("abs_delta_t_seconds", "abs_delta_event_count", "replacement_submit_seq"),
        deduplicate_columns=("replacement_order_id",),
    )
    for key, frame in expected_split.items():
        assert_frame_equal(
            sink.result.split_groups[group_spec][key], frame, check_exact=True
        )
    burst_spec = BurstReductionSpec(signature)
    assert list(sink.result.burst_evidence[burst_spec]) == _burst_evidence(
        artifacts, PARAMS
    )
    phase_seconds = sink.telemetry_phase_seconds()
    assert set(phase_seconds) == {
        "pair_score_derive",
        "pair_score_reduce",
    }
    assert all(value >= 0.0 for value in phase_seconds.values())
    assert sink.retained_bytes() > 0
    details = sink.result.telemetry_details
    assert details["accepted_batch_count"] == store.stats.batch_count
    assert details["accepted_pair_rows"] == store.stats.candidate_row_count
    assert details["arrow_to_pandas_count"] == 0
    assert details["pandas_dataframe_build_count"] == store.stats.batch_count
    assert details["pandas_dataframe_copy_count"] == 0
    assert details["pandas_dataframe_copy_estimated_bytes"] == 0
    assert details["retained_bytes"] == sink.retained_bytes()
    assert len(details["signatures"]) == 1
    assert details["transforms"] == {}
    signature_metrics = next(iter(details["signatures"].values()))
    assert {
        "derive_seconds",
        "score_seconds",
        "local_best_seconds",
        "group_seconds",
        "burst_seconds",
        "transform_seconds",
        "response_seconds",
        "retained_bytes",
        "cache_key",
    } == set(signature_metrics)
    assert all(
        signature_metrics[name] >= 0.0
        for name in (
            "derive_seconds",
            "score_seconds",
            "local_best_seconds",
            "group_seconds",
            "burst_seconds",
            "transform_seconds",
            "response_seconds",
        )
    )


@pytest.mark.parametrize("sequence", ["seq_cancel_first", "seq_replace_first", "seq_both"])
def test_lazy_sequence_projection_keeps_full_winner_schema(tmp_path, monkeypatch, sequence):
    lifecycle, prestate, store, _ = _store(tmp_path, replacements=5, include_groups=True)
    params = replace(PARAMS, sequence=sequence)
    plan = PairReductionPlan.from_parameter_specs(
        [(name, params) for name in ("soft_repost", "split_reallocation", "merge_reallocation", "cancel_repost_burst")]
    )
    reference = PairReducerSink(plan)
    for batch in store.iter_record_batches():
        reference.consume(batch)
    reference.finish(stats=store.stats)
    projections = []
    original_project = PairReducerSink._project_view_sequence
    def project(sink, view, sequence):
        result = original_project(sink, view, sequence)
        projections.append(result)
        return result
    monkeypatch.setattr(PairReducerSink, "_project_view_sequence", project)
    actual = PairReducerSink(plan, response_execution_mode="optimized")
    actual.bind_context(_artifacts(lifecycle, prestate, store))
    for batch in store.iter_record_batches():
        assert set(PAIR_CANDIDATE_BASE_COLUMNS) <= set(batch.schema.names)
        actual.consume(batch)
    actual.finish(stats=store.stats)
    assert actual.result is not None and reference.result is not None
    for signature, frame in actual.result.local_best.items():
        expected = reference.result.local_best[signature]
        assert_frame_equal(frame.reset_index(drop=True), expected.reset_index(drop=True),
                           check_exact=True, check_dtype=False)
    for name in ("split_groups", "merge_groups"):
        groups, expected = getattr(actual.result, name), getattr(reference.result, name)
        assert groups.keys() == expected.keys()
        for spec, frames in groups.items():
            assert frames.keys() == expected[spec].keys()
            for key, frame in frames.items():
                assert_frame_equal(frame, expected[spec][key], check_exact=True, check_dtype=False)
    assert actual.result.burst_evidence == reference.result.burst_evidence
    assert projections and all("candidate_gate_config_hash" not in projection._cache for projection in projections)


@pytest.mark.parametrize("sequence", ["seq_cancel_first", "seq_replace_first", "seq_both"])
def test_response_winner_gathers_keep_full_values_and_exactness(tmp_path, sequence):
    from algobench.formal_response_engine import ResponseArrayLocalBestReducer, ResponseScoreBatch, ScoredPairArrays
    from algobench.formal_exactness import frame_exactness_identity
    lifecycle, prestate, store, _ = _store(tmp_path, replacements=5, include_groups=True)
    signature = PairScoreSignature.from_parameters(replace(PARAMS, sequence=sequence))
    sink = PairReducerSink(PairReductionPlan(signatures=(signature,)), response_execution_mode="optimized")
    sink.bind_context(_artifacts(lifecycle, prestate, store))
    actual, expected = ResponseArrayLocalBestReducer(), ResponseArrayLocalBestReducer()
    for reducer in (actual, expected):
        reducer.bind_context(sink.pair_stock_context)
    for batch in store.iter_record_batches():
        view = PairCandidateBatchView.create(batch, metadata={})
        projection = sink._project_view_sequence(view, sequence)
        lazy = sink._score_view_signature_arrays(view, signature, projected_columns=projection)
        reference = sink._score_view_signature_arrays(PairCandidateBatchView.create(batch, metadata={}), signature)
        reference = ScoredPairArrays(dict(reference.columns))
        response = ResponseScoreBatch(
            cancel_order_id=lazy.array("cancel_order_id"),
            replacement_order_id=lazy.array("replacement_order_id"),
            edge_score=lazy.array("edge_score") * .5,
            response_action_ts_ns=lazy.array("replacement_submit_ts").astype("datetime64[ns]").astype(np.int64),
            response_source_code=np.zeros(lazy.num_rows, dtype=np.int32),
            selected_mask=np.ones(lazy.num_rows, dtype=bool), source_labels=("own_bbo_aggressive",),
        )
        actual.consume_response(lazy, response)
        expected.consume_response(reference, response)
        assert "candidate_gate_config_hash" not in projection._cache
    observed, reference = actual.finish(stats=None), expected.finish(stats=None)
    assert_frame_equal(observed, reference, check_exact=True)
    assert frame_exactness_identity(observed) == frame_exactness_identity(reference)


def test_local_reducer_retained_bytes_do_not_grow_with_edges_for_fixed_anchor(tmp_path):
    _, _, _, small = _store(tmp_path, replacements=4, include_groups=False)
    _, _, _, large = _store(tmp_path, replacements=40, include_groups=False)

    assert small.result is not None and large.result is not None
    assert small.result.retained_bytes() == large.result.retained_bytes()
    assert small.retained_bytes() == large.retained_bytes()
    assert next(iter(large.result.local_best.values())).shape[0] == 1
    small_workspace = ScoringWorkspace()
    large_workspace = ScoringWorkspace()
    small_workspace.store(
        "matching", "signature", next(iter(small.result.local_best.values()))
    )
    large_workspace.store(
        "matching", "signature", next(iter(large.result.local_best.values()))
    )
    assert (
        small_workspace.retained_bytes_by_cache()["matching"]
        == large_workspace.retained_bytes_by_cache()["matching"]
    )


def test_plan_deduplicates_identical_signatures_and_fixed_burst_horizon():
    plan = PairReductionPlan.from_parameter_specs(
        [
            ("soft_repost", PARAMS),
            ("soft_repost", PARAMS),
            ("split_reallocation", PARAMS),
            ("split_reallocation", replace(PARAMS, group_max_orders=5)),
            ("cancel_repost_burst", PARAMS),
            ("cancel_repost_burst", replace(PARAMS, theta_chain_length=3.0)),
        ]
    )

    assert len(plan.signatures) == 1
    assert len(plan.group_specs) == 2
    assert len(plan.burst_specs) == 1
    assert plan.telemetry_counts["pair_reduction_signature_count"] == 1


def test_response_plan_groups_only_by_semantic_dependencies():
    own = replace(
        PARAMS,
        registered_logic="best_quote_response_own_bbo",
        c_price=2.0,
        c_quantity_reduction=3.0,
        c_queue_improvement=4.0,
    )
    unrelated_change = replace(
        own,
        theta_bbo_ticks=99.0,
        theta_chain_length=88.0,
        group_max_orders=9,
    )
    related_change = replace(own, c_price=2.5)
    plan = PairReductionPlan.from_parameter_specs(
        [
            ("best_quote_response", own),
            ("best_quote_response", unrelated_change),
            ("best_quote_response", related_change),
        ]
    )

    assert len(plan.transform_specs) == 3
    assert len(plan.response_plan.outputs) == 3
    assert len(plan.response_plan.kernel_signatures) == 1
    assert len(plan.response_plan.rule_specs) == 2
    assert len(plan.response_plan.compute_groups) == 2
    manifest = plan.response_plan.manifest
    assert manifest["response_output_count"] == 3
    assert manifest["response_compute_group_count"] == 2
    assert len(manifest["output_to_compute_group"]) == 3
    assert len(set(manifest["output_to_compute_group"].values())) == 2
    json.dumps(manifest, sort_keys=True)


def test_response_plan_keeps_rule_and_kernel_semantics_distinct():
    own = replace(
        PARAMS,
        registered_logic="best_quote_response_own_bbo",
    )
    opposite = replace(
        PARAMS,
        registered_logic="best_quote_response_opposite_bbo",
    )
    slower = replace(own, theta_wall_seconds=2.0)
    plan = PairReductionPlan.from_parameter_specs(
        [
            ("best_quote_response", own),
            ("best_quote_response", opposite),
            ("best_quote_response", slower),
        ]
    )

    assert len(plan.response_plan.outputs) == 3
    assert len(plan.response_plan.kernel_signatures) == 2
    assert len(plan.response_plan.rule_specs) == 4
    assert len(plan.response_plan.compute_groups) == 3
    assert {
        rule.response_kind for rule in plan.response_plan.rule_specs
    } == {
        "own_bbo_aggressive",
        "own_bbo_retreat",
        "opponent_bbo_away",
        "opponent_bbo_toward",
    }


@pytest.mark.parametrize("quantity_gate", [-1., .1])
@pytest.mark.parametrize("quantity_component", ["cancelled", "residual", "best_of_cancelled_or_residual"])
@pytest.mark.parametrize('power,weights,include_price',[(1.,(1.,1.,1.),False),(1.,(1.,1.,1.),True),
    (2.,(.5,1.,1.5),True),(.5,(1.1,0.,0.),False)])
def test_response_pair_scoring_arrays_match_dataframe_projection(tmp_path, quantity_gate, quantity_component,power,weights,include_price):
    _, _, store, _ = _store(
        tmp_path,
        replacements=5,
        include_groups=False,
    )
    signature = PairScoreSignature.from_parameters(
        PARAMS,
        include_price=include_price,
    )
    signature = replace(signature, quantity_component=quantity_component, quantity_gate_fraction=quantity_gate,
        p=power,w_t=weights[0],w_q=weights[1],w_p=weights[2])
    sink = PairReducerSink(
        PairReductionPlan(signatures=(signature,)),
        response_execution_mode="optimized",
    )
    batch = next(store.iter_record_batches())
    view = PairCandidateBatchView.create(batch, metadata={})
    base = pd.DataFrame(
        {
            column: view.array(column)
            for column in PAIR_CANDIDATE_BASE_COLUMNS
        }
    )

    expected = sink._score_view_signature(view, base, signature)
    actual = sink._score_view_signature_arrays(view, signature)

    assert_frame_equal(pd.DataFrame(dict(actual.columns)), expected, check_exact=True, check_dtype=False)
    assert actual.num_rows == len(expected)
    for column in (
        "cancel_order_id",
        "cancel_seq",
        "replacement_order_id",
        "replacement_submit_seq",
        "abs_delta_t_seconds",
        "abs_delta_event_count",
        "time_similarity",
        "quantity_similarity",
        "price_similarity",
        "edge_score",
    ):
        np.testing.assert_array_equal(
            actual.array(column),
            expected[column].to_numpy(),
        )
        if actual.array(column).dtype==np.dtype('float64'):
            np.testing.assert_array_equal(actual.array(column).view(np.uint64),
                expected[column].to_numpy(dtype=np.float64).view(np.uint64))
        assert not actual.array(column).flags.writeable


def test_v3_score_uses_selected_quantity_reference_and_price_lane():
    candidates = pd.DataFrame(
        {
            "abs_delta_t_seconds": [0.0, 0.0],
            "abs_delta_event_count": [0.0, 0.0],
            "abs_log_qty_ratio_cancelled": [0.8, 0.7],
            "abs_log_qty_ratio_residual": [0.1, 0.2],
            "qty_log_distance_best": [0.1, 0.2],
            "qty_reference_selected": ["residual", "residual"],
            "price_gate_lane": [
                "limit_tick",
                "special_or_marketable",
            ],
            "price_gate_distance_ticks": [2.0, np.nan],
            "replacement_marketability": [np.nan, 0.65],
            "special_marketability_tick_gap": [np.nan, -np.log(.65)],
        }
    )

    scored = score_candidate_components(
        candidates,
        theta_wall_seconds=1.0,
        theta_events=1.0,
        theta_qty=2.0,
        theta_price_ticks=4.0,
        theta_marketability_ticks=1.0,
    )

    np.testing.assert_allclose(
        scored["quantity_similarity"],
        np.exp(-np.array([0.1, 0.2]) / 2.0),
    )
    np.testing.assert_allclose(
        scored["price_similarity"],
        np.array([np.exp(-2.0 / 4.0), 0.65]),
    )
    assert (
        PairScoreSignature.from_parameters(PARAMS).quantity_component
        == "best_of_cancelled_or_residual"
    )


def test_minus_price_score_ignores_unobservable_price_lane():
    candidates = pd.DataFrame(
        {
            "abs_delta_t_seconds": [0.0],
            "abs_delta_event_count": [0.0],
            "qty_log_distance_best": [0.0],
            "price_gate_lane": ["special_or_marketable"],
            "price_gate_distance_ticks": [np.nan],
            "replacement_marketability": [np.nan],
            "special_marketability_tick_gap": [np.nan],
        }
    )

    scored = score_candidate_components(
        candidates,
        theta_wall_seconds=1.0,
        theta_events=1.0,
        theta_qty=1.0,
        include_price=False,
    )

    assert scored["edge_score"].iloc[0] == 1.0
    assert np.isnan(scored["price_similarity"].iloc[0])


def test_response_template_plan_matches_shared_bank_pair_signature():
    plan = PairReductionPlan.from_parameter_specs((("response_template", PARAMS),))

    assert plan.signatures == (
        PairScoreSignature.from_parameters(
            PARAMS,
            quantity_component="residual",
            include_price=False,
        ),
    )


def test_empty_array_reduction_retains_stream_scorer_schema():
    plan = PairReductionPlan.from_parameter_specs(
        (("queue_priority_component", PARAMS),)
    )
    sink = PairReducerSink(plan, response_execution_mode="optimized")

    result = sink.finish(stats=object())

    assert "directed_price_change_ticks" in result.local_best[
        PairScoreSignature.from_parameters(PARAMS, include_price=False)
    ].columns


def test_gated_price_component_fails_closed_when_unobservable():
    candidates = pd.DataFrame(
        {
            "abs_delta_t_seconds": [0.0],
            "abs_delta_event_count": [0.0],
            "qty_log_distance_best": [0.0],
            "price_gate_lane": ["special_or_marketable"],
            "price_gate_distance_ticks": [np.nan],
            "replacement_marketability": [np.nan],
            "special_marketability_tick_gap": [np.nan],
        }
    )

    with pytest.raises(ValueError, match="replacement_marketability"):
        score_candidate_components(
            candidates,
            theta_wall_seconds=1.0,
            theta_events=1.0,
            theta_qty=1.0,
            theta_price_ticks=1.0,
        )
@pytest.mark.parametrize("reverse_columns", [False, True])
def test_response_winner_identity_projections_match_independent_frames(reverse_columns):
    from algobench.formal_exactness import frame_exactness_identity
    from algobench.formal_pair_reducers import _response_winner_exactness_evidence
    frame = pd.DataFrame(dict(channel_no=[1, 1], cancel_order_id=[1, 2], cancel_seq=[4, 5],
        replacement_order_id=[3, 4], replacement_submit_seq=[6, 7], sequence_mode=["after", "after"],
        arbitrary=[np.nan, -0.], edge_score=[0., -0.],
        response_action_ts=pd.to_datetime(["2026-01-13", None]), response_source=["own", "opponent"]))
    if reverse_columns:
        frame = frame.loc[:, frame.columns[::-1]]
    keys = ["channel_no", "cancel_order_id", "cancel_seq", "replacement_order_id", "replacement_submit_seq", "sequence_mode"]
    assert _response_winner_exactness_evidence(frame) == {
        "all_winner_values": frame_exactness_identity(frame),
        "local_best_identity": frame_exactness_identity(frame.loc[:, keys]),
        "response_source_anchor_score": frame_exactness_identity(frame.loc[:, keys + ["edge_score", "response_action_ts", "response_source"]])}
