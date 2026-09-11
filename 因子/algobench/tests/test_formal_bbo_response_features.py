from __future__ import annotations

import numpy as np
import pytest
from algobench.formal_bbo_matching import _eligible_response_pairs
from algobench.formal_bbo_response_features import _linear_features, prepare_bbo_response_kernel


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("readonly", [False, True])
@pytest.mark.parametrize("theta_wall,theta_events", [(0.031, 7.3), (1., 100.), (1.e-12, 1.e12)])
def test_linear_response_features_preserve_complete_candidate_order_and_bits(own, readonly, theta_wall, theta_events):
    rng = np.random.default_rng(4927)
    n, count = 111, 13001
    edge, event = (rng.integers(0, n, count, dtype=np.int64) for _ in range(2))
    bid_changed, buy = (rng.choice([False, True], n) for _ in range(2))
    bid = rng.uniform(98., 100., n)
    ask = bid + rng.uniform(.01, 3., n)
    old_price = rng.uniform(97., 103., n)
    submit_seq = rng.integers(0, 100, n).astype(float)
    terminal_seq = rng.integers(100, 300, n).astype(float)
    terminal_seq[::7] = np.nan
    terminal_seq[1::7] = np.inf
    seq = rng.integers(80, 130, n, dtype=np.int64)
    action_seq = rng.integers(100, 220, n, dtype=np.int64)
    ts = rng.integers(100, 2000000000, n, dtype=np.int64) + 1770000000000000000
    submit_ts = ts - 1000000000
    terminal_ts = ts + 1000000000
    action_ts = ts + rng.integers(1, 3000000000, n, dtype=np.int64)
    delta = rng.choice([-2., -1., -0., 0., 1., 2., np.nan], n)
    bid[::13] = np.nan
    ask[1::13] = np.inf
    old_price[2::13] = -np.inf
    args = [edge, event, bid_changed, bid, ask, ts, seq, own, buy, old_price, submit_seq,
        submit_ts, terminal_ts, terminal_seq, action_seq, action_ts, delta]
    # 非连续、只读数组也使用同一个预编译签名。
    for i, value in enumerate(args):
        if isinstance(value, np.ndarray):
            storage = np.empty(len(value) * 2, dtype=value.dtype)
            storage[::2] = value
            args[i] = storage[::2]
            args[i].flags.writeable = not readonly
    mask = _eligible_response_pairs(*args[:15])
    groups, events = edge[mask], event[mask]
    chase = np.where(buy[groups], 1, -1) * delta[events] > 0
    wall = (action_ts[groups] - ts[events]) / 1e9
    gap = np.maximum(action_seq[groups] - seq[events] - 1, 0)
    exponent = -.5 * (wall / theta_wall) ** 1. - .5 * (gap / theta_events) ** 1.
    prepare_bbo_response_kernel()
    actual = _linear_features(*args, theta_wall, theta_events)
    for received, expected in zip(actual, (groups, events, chase, exponent), strict=True):
        if expected.dtype == np.float64:
            np.testing.assert_array_equal(received.view(np.uint64), expected.view(np.uint64))
        else:
            np.testing.assert_array_equal(received, expected)
    with np.errstate(over="ignore"):
        np.testing.assert_array_equal(np.exp(actual[3]).view(np.uint64), np.exp(exponent).view(np.uint64))


def test_linear_response_empty_candidate_axis():
    integer = np.empty(0, dtype=np.int64)
    floating = np.empty(0, dtype=np.float64)
    boolean = np.empty(0, dtype=bool)
    result = _linear_features(integer, integer, boolean, floating, floating, integer, integer,
        True, boolean, floating, floating, integer, integer, floating, integer,
        integer, floating, 1., 1.)
    assert all(not len(value) for value in result)
