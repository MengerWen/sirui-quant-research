from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from algobench import formal_f40_stages as stages
from algobench.formal_structural_calibration import StructuralCalibrationParameters, build_f40_candidates


def graph_case(n=300, seed=1, tied=False):
    rng = np.random.default_rng(seed)
    start = pd.Timestamp("2024-11-01 09:30")
    episodes = pd.DataFrame({"episode_id": np.arange(n) + 1000, "order_id": np.arange(n) + 2000,
        "side": "B", "end_ts": start + pd.to_timedelta(np.arange(n), unit="ms"),
        "end_seq": np.arange(n), "price_tick": 100., "consumed_qty": 100.})
    orders = pd.DataFrame({"order_id": np.arange(n) + 3000, "side": "B", "ord_type": "L",
        "submit_ts": start + pd.to_timedelta(n + np.arange(n), unit="ms"),
        "submit_seq": n + np.arange(n), "submit_price_tick": 100.,
        "submit_qty": np.full(n, 100.) if tied else rng.integers(1, 6, n)*100.})
    params = StructuralCalibrationParameters(f40_search_wall_seconds=2., f40_search_event_gap=100000,
        f40_price_upper_ticks=5., theta_wall_seconds=100., theta_events=100000., lambda40=.001)
    return episodes, orders, params


def test_source_matching_keeps_candidate_batches_bounded(monkeypatch):
    episodes, orders, params = graph_case(520)
    builder = stages.build_f40_candidates
    calls = []

    def bounded(*args, **kwargs):
        frame, anchors = builder(*args, **kwargs)
        calls.append(len(frame))
        assert len(frame) <= 250000, "matching materialized the complete candidate table"
        return frame, anchors

    monkeypatch.setattr(stages, "build_f40_candidates", bounded)
    matches, counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    assert len(matches) == 520
    assert counts["retained_candidates"] == 520**2
    degree = counts["positive_candidate_degree_by_side"][0]
    assert degree["side"] == "B"
    for axis in ("episode", "replacement_order"):
        assert degree[axis] == {"node_count": 520, "edge_count": 520**2,
            "histogram": [{"degree": 520, "nodes": 520}]}
    assert calls


@pytest.mark.parametrize("seed,tied", [(1, False), (2, False), (3, True)])
def test_streaming_source_matching_equals_complete_graph(seed, tied):
    episodes, orders, params = graph_case(seed=seed, tied=tied)
    complete, _ = build_f40_candidates(episodes, orders, params, minimum_weight=params.lambda40)
    expected = stages.match_f40_candidates(complete, episodes, orders, penalty=params.lambda40)
    actual, counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    np.testing.assert_array_equal(actual.W.to_numpy().view(np.uint64), expected.W.to_numpy().view(np.uint64))
    assert {name: counts[name] for name in ("candidates", "retained_candidates")} == {"candidates": complete.attrs["full_candidate_count"], "retained_candidates": len(complete)}
    shuffled, _ = stages.match_f40_sources(episodes.sample(frac=1, random_state=4), orders.sample(frac=1, random_state=5), params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(shuffled, expected, check_exact=True)


def test_streaming_disconnected_components_and_empty_positive_graph():
    episodes, orders, params = graph_case(300)
    episodes.loc[150:, "end_ts"] += pd.Timedelta(seconds=10)
    orders.loc[150:, "submit_ts"] += pd.Timedelta(seconds=10)
    complete, _ = build_f40_candidates(episodes, orders, params, minimum_weight=params.lambda40)
    expected = stages.match_f40_candidates(complete, episodes, orders, penalty=params.lambda40)
    actual, _ = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    empty, counts = stages.match_f40_sources(episodes, orders, replace(params, lambda40=1.), raw_units_per_tick=1.)
    assert empty.empty and counts["retained_candidates"] == 0
    for axis in ("episode", "replacement_order"):
        assert counts["positive_candidate_degree_by_side"][0][axis] == {
            "node_count": 300, "edge_count": 0, "histogram": [{"degree": 0, "nodes": 300}]}


@pytest.mark.parametrize("penalty", [0., .001])
def test_source_matching_preserves_small_active_graph_in_large_node_axes(penalty):
    episodes, orders, params = graph_case(300, tied=True)
    episodes.loc[10:, "consumed_qty"] = 0.
    orders.loc[10:, "submit_qty"] = 0.
    params = replace(params, lambda40=penalty)
    complete, _ = build_f40_candidates(episodes, orders, params, minimum_weight=params.lambda40)
    expected = stages.match_f40_candidates(complete, episodes, orders, penalty=params.lambda40)
    actual, _ = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)


def test_streaming_fill_rejects_inconsistent_replay_capacity():
    from algobench.formal_f40_streaming import _fill_edges
    indices, values = np.empty(1, dtype=np.int32), np.empty(1)
    with pytest.raises(ValueError, match="exceeds counted row capacity"):
        _fill_edges(np.array([0, 0]), np.array([0, 0]), np.array([.5, .5]), np.array([0]),
            np.array([0]), np.array([0]), np.array([1]), indices, values)
