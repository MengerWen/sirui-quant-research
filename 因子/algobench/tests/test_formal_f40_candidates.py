import math

import numpy as np
import pandas as pd
import pytest

from algobench import formal_structural_calibration as structural
from algobench.formal_f40_candidates import linear_candidate_blocks, prepare_f40_candidate_kernel
from algobench.formal_structural_calibration import StructuralCalibrationParameters


@pytest.mark.parametrize("limit", [1, 7, 250000])
@pytest.mark.parametrize("scales", [(1., 1., 1.), (.019, 71.19, .101), (1e-300, 1e300, .0001)])
def test_linear_features_preserve_order_counts_and_weight_bits(limit, scales):
    prepare_f40_candidate_kernel()
    rng = np.random.default_rng(190211)
    n, m = 23, 71
    starts = rng.integers(0, m, n, dtype=np.int64)
    stops = starts + rng.integers(0, m - starts + 1, n, dtype=np.int64)
    index = dict(sequence=rng.integers(-10, 1000, m).astype(float),
        price=rng.uniform(1, 1100, m), quantity=np.exp(rng.uniform(-700, 700, m)),
        order_id=np.arange(m, dtype=float), timestamp_ns=rng.integers(-10**18, 10**18, m))
    end_sequence = rng.integers(0, 1000, n)
    episode_price = rng.uniform(1, 1100, n)
    consumed = np.exp(rng.uniform(-700, 700, n))
    end_timestamp = rng.integers(-10**18, 10**18, n)
    for name in ("sequence", "price", "quantity", "order_id"):
        index[name][:3] = [np.nan, np.inf, -np.inf]
    consumed[:5] = [np.nan, np.inf, 0., -1., np.nextafter(0., 1.)]
    end_sequence[3:5] = [2**53 + 1, 2**63 - 1]
    index["sequence"][3:5] = [float(2**53 + 3), float(2**63)]
    # Readonly strided arrays use the same prepared kernel as contiguous inputs.
    for name, values in index.items():
        backing = np.repeat(values, 2)
        index[name] = backing[::2]
        index[name].setflags(write=False)
    params = StructuralCalibrationParameters(theta_wall_seconds=scales[0], theta_events=scales[1],
        theta_price_ticks=scales[2], theta_qty=.107, p=1., f40_search_event_gap=1000,
        f40_price_upper_ticks=10000)
    for envelope in ((math.inf, math.inf, 0.), (700., 1e8, 1e-8)):
        with np.errstate(all="ignore"):
            actual = list(linear_candidate_blocks(starts, stops, index, end_sequence, episode_price,
                consumed, end_timestamp, .1, params, envelope, max_pairs=limit))
            expected = []
            for ep, op in structural._ragged_window_pairs(starts, stops, max_pairs=limit):
                keep, count = structural._f40_eligible_pairs(ep, op, index["sequence"], index["price"],
                    index["quantity"], index["order_id"], end_sequence, episode_price, consumed,
                    .1, 1000., 10000., *envelope)
                ep, op = ep[keep], op[keep]
                wall = (index["timestamp_ns"][op] - end_timestamp[ep]) / 1e9
                gap = index["sequence"][op] - end_sequence[ep]
                distance = np.abs(index["price"][op] - episode_price[ep]) / .1
                weight = np.exp((-0.5 * (wall / params.theta_wall_seconds) ** params.p
                    -0.5 * (gap / params.theta_events) ** params.p - distance / params.theta_price_ticks
                    -np.abs(np.log(index["quantity"][op] / consumed[ep])) / params.theta_qty) / 3.)
                expected.append((ep, op, weight, count))
        assert len(actual) == len(expected)
        for current, original in zip(actual, expected):
            assert current[3] == original[3]
            for a, b in zip(current[:3], original[:3]):
                np.testing.assert_array_equal(a.view(np.uint64), b.view(np.uint64))


@pytest.mark.parametrize("power", [1., .5, 2.])
@pytest.mark.parametrize("best_only", [False, True])
def test_complete_candidate_graph_and_anchors_match_vectorized_path(monkeypatch, power, best_only):
    rng = np.random.default_rng(551101)
    base = pd.Timestamp("2026-01-13 09:30:00")
    count = 360
    orders = pd.DataFrame(dict(order_id=np.arange(count) + 1000, side=np.where(np.arange(count)%3, "B", "S"),
        ord_type="L", submit_seq=np.arange(count)+10,
        submit_ts=base+pd.to_timedelta(np.arange(count)+1, unit="ms"),
        submit_price_tick=rng.integers(90, 110, count).astype(float),
        submit_qty=rng.integers(10, 20, count).astype(float)))
    episodes = pd.DataFrame(dict(episode_id=np.arange(19), side=np.where(np.arange(19)%2, "B", "S"),
        end_seq=np.arange(19), end_ts=base, price_tick=100., consumed_qty=15.))
    params = StructuralCalibrationParameters(theta_qty=.107, p=power, f40_search_event_gap=1000.)
    monkeypatch.setattr(structural, "_F40_CANDIDATE_PAIR_BATCH", 7)
    ragged = structural._ragged_window_pairs
    monkeypatch.setattr(structural, "_ragged_window_pairs", lambda a,b:ragged(a,b,max_pairs=7))
    with monkeypatch.context() as patch:
        patch.setattr(structural, "njit", None)
        expected_full, anchors = structural.build_f40_candidates(episodes, orders, params)
    positive = expected_full.W.to_numpy()
    thresholds = [0., 1., np.nextafter(0., 1.)]
    for weight in positive[(positive > 0) & (positive < 1)][:2]:
        thresholds.extend([np.nextafter(weight, 0.), weight, np.nextafter(weight, math.inf)])
    for threshold in thresholds:
        with monkeypatch.context() as patch:
            patch.setattr(structural, "njit", None)
            expected, _ = structural.build_f40_candidates(episodes, orders, params, minimum_weight=threshold,
                best_only=best_only)
        actual, current_anchors = structural.build_f40_candidates(episodes, orders, params,
            minimum_weight=threshold, best_only=best_only)
        pd.testing.assert_frame_equal(actual, expected, check_exact=True)
        assert actual.attrs == expected.attrs
        for key in anchors:
            np.testing.assert_array_equal(current_anchors[key], anchors[key])


def test_linear_candidate_blocks_accept_empty_axis():
    params = StructuralCalibrationParameters()
    integer = np.empty(0, dtype=np.int64)
    floating = np.empty(0)
    index = dict(sequence=floating, price=floating, quantity=floating, order_id=floating, timestamp_ns=integer)
    assert list(linear_candidate_blocks(integer, integer, index, integer, floating, floating,
        integer, 1., params, (math.inf, math.inf, 0.), max_pairs=7)) == []


@pytest.mark.parametrize("limit", [1, 97, 250000])
@pytest.mark.parametrize("theta_qty", [.107, 1e-300, 1e300])
def test_best_score_bound_preserves_exact_winners_and_complete_counts(limit, theta_qty):
    from algobench.formal_f40_candidates import best_candidate_positions
    rng = np.random.default_rng(20261024)
    n, m = 13, 1100
    starts = np.arange(n, dtype=np.int64)
    stops = np.full(n, m, dtype=np.int64)
    index = dict(sequence=np.arange(m, dtype=float) + n + 1,
        price=rng.choice([99., 100., np.nextafter(100., 101.)], m),
        quantity=rng.choice([np.nextafter(0., 1.), 1., np.nextafter(1., 2.), 2., 1e300], m),
        order_id=np.arange(m, dtype=float), timestamp_ns=np.arange(m, dtype=np.int64) * 10**7 + 1)
    parameters = StructuralCalibrationParameters(theta_qty=theta_qty, theta_wall_seconds=.01,
        theta_price_ticks=.1, theta_events=100., f40_search_event_gap=1e6)
    args = (starts, stops, index, np.zeros(n, dtype=np.int64), np.full(n, 100.),
        np.ones(n), np.zeros(n, dtype=np.int64), 1., parameters, (math.inf, math.inf, 0.))
    with np.errstate(all="ignore"):
        original = list(linear_candidate_blocks(*args, max_pairs=limit))
        bounded = list(linear_candidate_blocks(*args, max_pairs=limit, best_only=True))
    for expected, actual in zip(original, bounded, strict=True):
        assert expected[3] == actual[3]
        before = best_candidate_positions(expected[0], expected[2], n)
        after = best_candidate_positions(actual[0], actual[2], n)
        for a, b in zip(expected[:3], actual[:3]):
            np.testing.assert_array_equal(a[before].view(np.uint64), b[after].view(np.uint64))


def test_candidate_projection_preserves_source_and_ignores_unrelated_metadata():
    from test_f40_streaming_matching import graph_case
    episodes, orders, params = graph_case(300)
    expected, anchors = structural.build_f40_candidates(episodes, orders, params)
    class Workspace:
        def __deepcopy__(self, memo):
            raise AssertionError("candidate generation copied unrelated workspace metadata")
    workspace = Workspace()
    orders.attrs["workspace"] = workspace
    episodes.attrs["workspace"] = workspace
    orders["unrelated_children"] = [[dict(qty=123, seq=4)]] * len(orders)
    order_columns, episode_columns = tuple(orders.columns), tuple(episodes.columns)
    actual, current_anchors = structural.build_f40_candidates(episodes, orders, params)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert orders.attrs["workspace"] is episodes.attrs["workspace"] is workspace
    assert tuple(orders.columns) == order_columns and tuple(episodes.columns) == episode_columns
    for key in anchors:
        np.testing.assert_array_equal(current_anchors[key], anchors[key])
