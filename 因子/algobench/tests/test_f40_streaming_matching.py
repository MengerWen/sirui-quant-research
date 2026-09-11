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
    for margin in counts["positive_candidate_margin_by_side"]:
        assert margin["matched_edges"] == len(actual)
        for axis, key in (("episode", "episode_id"), ("replacement_order", "replacement_order_id")):
            pairs = [np.sort(row.W.to_numpy())[::-1] for _, row in complete.groupby(key)]
            expected_gaps = np.array([weights[0] - weights[1] for weights in pairs if len(weights) > 1])
            from algobench.formal_raw_consensus_audit import value_summary
            assert margin[axis]["gap"] == value_summary(expected_gaps)
            assert margin[axis]["tied_best_nodes"] == int(np.count_nonzero(expected_gaps == 0))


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


@pytest.mark.parametrize("tied,active", [(False, 300), (True, 300), (True, 10), (False, 0)])
def test_disk_candidate_replay_preserves_matching_and_releases_temporary_files(tmp_path, monkeypatch, tied, active):
    from algobench.formal_f40_execution import F40Execution, f40_execution
    from algobench import formal_f40_streaming as streaming
    episodes, orders, params = graph_case(300, tied=tied)
    episodes.loc[active:, "consumed_qty"] = 0.
    expected, expected_counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    from algobench import formal_structural_calibration as structural
    ragged = structural._ragged_window_pairs
    monkeypatch.setattr(structural, "_ragged_window_pairs", lambda starts, stops: ragged(starts, stops, max_pairs=4096))
    original = stages.build_f40_candidates
    calls = []
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(stages, "build_f40_candidates", counted)
    monkeypatch.setattr(streaming, "_CANDIDATE_REPLAY_MIN_ORDERS", 1)
    with f40_execution(F40Execution(candidate_spool_root=str(tmp_path))):
        actual, counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert counts == expected_counts
    assert len(calls) == 1
    assert list(tmp_path.iterdir()) == []


def test_candidate_replay_rejects_file_corruption_and_changed_parameters(tmp_path):
    from algobench.formal_f40_streaming import _CandidateReplay
    episodes, orders, params = graph_case(10)
    replay = _CandidateReplay(build_f40_candidates, tmp_path/'edges.arrow')
    kwargs = dict(raw_units_per_tick=1., minimum_weight=params.lambda40, candidate_sink=lambda batch: None)
    replay(episodes, orders, params, **kwargs)
    with pytest.raises(ValueError, match="input identity changed"):
        replay(episodes, orders, replace(params, theta_qty=params.theta_qty*2), **kwargs)
    with replay.path.open('ab') as handle:
        handle.write(b'changed')
    with pytest.raises(ValueError, match="file hash mismatch"):
        replay(episodes, orders, params, **kwargs)


def test_candidate_margins_preserve_ties_zero_degree_and_batch_order():
    from algobench.formal_f40_streaming import candidate_margin_arrays, candidate_margin_summary, _top_two_edges
    rows = np.array([0, 0, 0, 1, 2, 2])
    columns = np.array([0, 1, 2, 0, 0, 2])
    values = np.array([.9, .9, .2, .5, .6, .4])
    observed = []
    for order in (np.arange(6), np.array([5, 3, 1, 4, 2, 0])):
        arrays = candidate_margin_arrays(4, 4)
        for batch in np.array_split(order, 3):
            _top_two_edges(rows[batch], columns[batch], values[batch], *arrays)
        observed.append(candidate_margin_summary(arrays))
    assert observed[0] == observed[1]
    assert observed[0]["episode"]["best"]["count"] == 3
    assert observed[0]["episode"]["gap"]["count"] == 2
    assert observed[0]["episode"]["tied_best_nodes"] == 1
    assert observed[0]["episode"]["gap"]["total"] == .6 - .4
