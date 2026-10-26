from dataclasses import replace
import math

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from algobench.formal_pairing import (
    PAIR_CANDIDATE_BASE_COLUMNS, PairCandidateBatchView, score_candidate_components,
    SPECIAL_LANE_SIMILARITY_CONTRACT,
)
from algobench.formal_pair_reducers import PairReducerSink, PairReductionPlan, PairScoreSignature
from algobench.formal_primitives import positive_exponential_decay
from algobench.formal_scoring_workspace import pair_score_key
from algobench.formal_engine import ScoreParameters
from test_formal_pair_reducers import _store, PARAMS


@pytest.mark.parametrize("gap,theta,expected", [
    (2., 2.8853900817779268, .5),
    (0., .25, 1.),
    (0., 7., 1.),
    (10000., .25, math.ulp(0.)),
])
def test_special_lane_scalar_frame_and_stream_are_exact(tmp_path, gap, theta, expected):
    _, _, store, _ = _store(tmp_path, replacements=3, include_groups=False)
    batch = next(store.iter_record_batches())
    for name, values in {
        "price_gate_lane": ["special_or_marketable"] * batch.num_rows,
        "special_marketability_tick_gap": [gap] * batch.num_rows,
        "replacement_marketability": [.125] * batch.num_rows,
    }.items():
        batch = batch.set_column(batch.schema.get_field_index(name), name, pa.array(values))
    view = PairCandidateBatchView.create(batch, metadata={})
    base = pd.DataFrame({name: view.array(name) for name in PAIR_CANDIDATE_BASE_COLUMNS})
    signature = PairScoreSignature.from_parameters(replace(PARAMS, theta_marketability_ticks=theta))
    sink = PairReducerSink(PairReductionPlan(signatures=(signature,)))
    frame = sink._score_view_signature(view, base, signature)
    stream = sink._score_view_signature_arrays(view, signature)
    assert positive_exponential_decay(gap, theta=theta) == expected
    np.testing.assert_array_equal(frame.price_similarity.to_numpy(), np.full(len(frame), expected))
    for name in ("time_similarity", "quantity_similarity", "price_similarity", "edge_score"):
        np.testing.assert_array_equal(frame[name].to_numpy().view(np.uint64), stream.array(name).view(np.uint64))
    np.testing.assert_array_equal(frame.replacement_marketability, np.full(len(frame), .125))


def test_special_lane_scale_is_in_all_score_cache_identities(tmp_path):
    _, _, store, _ = _store(tmp_path, replacements=3, include_groups=False)
    batch = next(store.iter_record_batches())
    for name, values in {"price_gate_lane": ["special_or_marketable"] * batch.num_rows,
                         "special_marketability_tick_gap": [2.] * batch.num_rows,
                         "replacement_marketability": [1.] * batch.num_rows}.items():
        batch = batch.set_column(batch.schema.get_field_index(name), name, pa.array(values))
    view = PairCandidateBatchView.create(batch, metadata={})
    first = PairScoreSignature.from_parameters(replace(PARAMS, theta_marketability_ticks=2.8853900817779268))
    second = replace(first, theta_marketability_ticks=1.)
    sink = PairReducerSink(PairReductionPlan(signatures=(first, second)))
    cache = {}
    left = sink._score_view_signature_arrays(view, first, component_cache=cache)
    right = sink._score_view_signature_arrays(view, second, component_cache=cache)
    assert np.all(left.array("price_similarity") == .5)
    assert np.all(right.array("price_similarity") != .5)
    assert first.cache_key != second.cache_key
    assert SPECIAL_LANE_SIMILARITY_CONTRACT in first.cache_key
    assert first.cache_key == pair_score_key(replace(PARAMS, theta_marketability_ticks=first.theta_marketability_ticks),
        quantity_component=first.quantity_component, include_price=True)


def test_zero_special_gap_retains_audit_one_exactly():
    frame = pd.DataFrame(dict(abs_delta_t_seconds=[0.], abs_delta_event_count=[0.], qty_log_distance_best=[0.],
        price_gate_lane=["special_or_marketable"], price_gate_distance_ticks=[np.nan],
        replacement_marketability=[1.], special_marketability_tick_gap=[0.]))
    for theta in (.25, 7.):
        scored = score_candidate_components(frame, theta_wall_seconds=1., theta_events=1., theta_qty=1.,
            theta_price_ticks=1., theta_marketability_ticks=theta)
        assert scored.edge_score.iloc[0] == 1.


@pytest.mark.parametrize("source", ["direct", "constructor", "mapping"])
@pytest.mark.parametrize("include_price", [False, True])
def test_special_lane_requires_explicit_scale_only_when_price_is_consumed(source, include_price):
    frame = pd.DataFrame(dict(abs_delta_t_seconds=[0.], abs_delta_event_count=[0.],
        qty_log_distance_best=[0.], price_gate_lane=["special_or_marketable"],
        price_gate_distance_ticks=[np.nan], replacement_marketability=[1.],
        special_marketability_tick_gap=[2.]))
    supplied = {}
    if source != "direct":
        params = (ScoreParameters(theta_wall_seconds=1., theta_events=1.)
            if source == "constructor" else ScoreParameters.from_mapping({"theta_price": 9.}))
        assert params.theta_marketability_ticks is None
        signature = PairScoreSignature.from_parameters(params, include_price=include_price)
        assert signature.cache_key == pair_score_key(params,
            quantity_component=signature.quantity_component, include_price=include_price)
        supplied["theta_marketability_ticks"] = signature.theta_marketability_ticks
    def score():
        return score_candidate_components(frame, theta_wall_seconds=1., theta_events=1.,
            theta_qty=1., theta_price_ticks=1., include_price=include_price, **supplied)
    if include_price:
        with pytest.raises(ValueError, match="theta_marketability_ticks"):
            score()
    else:
        assert score().edge_score.iloc[0] == 1.
    explicit = score_candidate_components(frame, theta_wall_seconds=1., theta_events=1.,
        theta_qty=1., theta_price_ticks=1., theta_marketability_ticks=1.)
    assert explicit.price_similarity.iloc[0] == math.exp(-2.)


@pytest.mark.parametrize("include_price", [False, True])
def test_streaming_special_lane_preserves_missing_scale_until_consumption(tmp_path, include_price):
    _, _, store, _ = _store(tmp_path, replacements=3, include_groups=False)
    batch = next(store.iter_record_batches())
    for name, values in {"price_gate_lane": ["special_or_marketable"] * batch.num_rows,
                         "special_marketability_tick_gap": [2.] * batch.num_rows,
                         "replacement_marketability": [1.] * batch.num_rows}.items():
        batch = batch.set_column(batch.schema.get_field_index(name), name, pa.array(values))
    view = PairCandidateBatchView.create(batch, metadata={})
    signature = PairScoreSignature.from_parameters(replace(PARAMS, theta_marketability_ticks=None),
        include_price=include_price)
    sink = PairReducerSink(PairReductionPlan(signatures=(signature,)))
    if include_price:
        with pytest.raises(ValueError, match="theta_marketability_ticks"):
            sink._score_view_signature_arrays(view, signature)
    else:
        assert np.isfinite(sink._score_view_signature_arrays(view, signature).array("edge_score")).all()


@pytest.mark.parametrize('logic',['split_reallocation','cancel_repost_burst','queue_improving_repost','best_quote_response'])
def test_reduction_plan_orders_missing_and_explicit_scales_without_consuming_them(logic):
    params=replace(PARAMS,contract_version=2,registered_logic='best_quote_response_own_bbo')
    sources=[(logic,replace(params,theta_marketability_ticks=value)) for value in (None,1.)]
    plan=PairReductionPlan.from_parameter_specs(sources)
    reverse=PairReductionPlan.from_parameter_specs(reversed(sources))
    assert plan==reverse
    assert {s.theta_marketability_ticks for s in plan.signatures}=={None,1.}
