import numpy as np
import pandas as pd
import pytest

from algobench.formal_bbo_matching import BboEdgeAccumulator, _complete_graph_node_codes


def complete_graph(seed=5, *, tied=False, duplicate_event_key=False, components=1):
    rng = np.random.default_rng(seed)
    events_per_side, orders_per_side = 400, 200
    event = np.repeat(np.arange(events_per_side*2, dtype=np.int64), orders_per_side)
    order = np.tile(np.arange(orders_per_side, dtype=np.int64), events_per_side*2)
    side = event // events_per_side
    if components > 1:
        selected = (event % components) == (order % components)
        event, order, side = event[selected], order[selected], side[selected]
    length = len(event)
    data = np.empty((9, length), dtype=np.int64)
    data[0], data[1], data[2] = event, side, 2**54 + order*7
    data[3] = rng.integers(1000, 1010, length)
    data[4] = rng.integers(2000, 2010, length)
    data[5] = rng.integers(2**54, 2**54+30, length)
    data[6], data[7], data[8] = 800+order, 900+order, np.arange(length)
    scores = np.full(length, .8) if tied else rng.integers(1, 10, length).astype(float)/10
    permutation = rng.permutation(length)
    accumulator = BboEdgeAccumulator()
    accumulator.data = data[:, permutation].copy()
    accumulator.scores = scores[permutation].copy()
    accumulator.count = length
    ts = rng.integers(0, 20, events_per_side*2, dtype=np.int64)
    seq = rng.permutation(events_per_side*2).astype(np.int64)
    if duplicate_event_key:
        ts[1], seq[1] = ts[0], seq[0]
    return accumulator, ts, seq


@pytest.mark.parametrize("tied", [False, True])
@pytest.mark.parametrize("seed", [1, 5, 9])
@pytest.mark.parametrize("penalty", [0., .2])
def test_node_axes_and_complete_matching_equal_stable_edge_priority(tied, seed, penalty):
    accumulator, ts, seq = complete_graph(seed, tied=tied)
    data = accumulator.data
    for side in (0, 1):
        positions = np.flatnonzero(data[1] == side)
        actual_left, actual_right = _complete_graph_node_codes(data, positions, ts, seq)
        ordered = np.lexsort((data[8, positions], -accumulator.scores[positions], data[2, positions],
            data[5, positions], data[4, positions], data[3, positions], seq[data[0, positions]], ts[data[0, positions]]))
        reference_positions = positions[ordered]
        left = pd.factorize(data[0, reference_positions], sort=False)[0]
        right_order = np.lexsort((data[2, reference_positions], data[5, reference_positions],
            data[4, reference_positions], data[3, reference_positions]))
        right = np.empty(len(positions), dtype=np.int64)
        right[right_order] = pd.factorize(data[2, reference_positions[right_order]], sort=False)[0]
        np.testing.assert_array_equal(actual_left[ordered], left)
        np.testing.assert_array_equal(actual_right[ordered], right)
    pd.testing.assert_frame_equal(accumulator.match(ts, seq, penalty),
        accumulator.match(ts, seq, penalty, accelerated=False), check_exact=True)


def test_repeated_event_keys_keep_stable_edge_order():
    accumulator, ts, seq = complete_graph(duplicate_event_key=True)
    assert _complete_graph_node_codes(accumulator.data, np.flatnonzero(accumulator.data[1] == 0), ts, seq) is None
    pd.testing.assert_frame_equal(accumulator.match(ts, seq, .2),
        accumulator.match(ts, seq, .2, accelerated=False), check_exact=True)


@pytest.mark.parametrize("penalty", [0., .5, .9, 2.])
@pytest.mark.parametrize("dense", [False, True])
def test_node_axes_preserve_inactive_edges_components_and_unmatched_nodes(penalty, dense):
    from algobench.formal_bbo_matching import _positive_numeric_pairs
    from algobench.formal_structural_calibration import _global_positive_matching_pairs
    accumulator, ts, seq = complete_graph(components=2)
    accumulator.scores[::17] = np.nan
    for side in (0, 1):
        positions = np.flatnonzero(accumulator.data[1] == side)
        left, right = _complete_graph_node_codes(accumulator.data, positions, ts, seq)
        l, r = _positive_numeric_pairs(left, right, accumulator.scores[positions], penalty, dense=dense)
        graph = pd.DataFrame(dict(left=left, right=right, value=accumulator.scores[positions]))
        graph.attrs["unique_pairs"] = True
        expected = _global_positive_matching_pairs(graph, left="left", right="right", value="value", penalty=penalty)
        actual = pd.DataFrame(dict(left=l, right=r)).sort_values(["left", "right"]).reset_index(drop=True)
        pd.testing.assert_frame_equal(actual, expected, check_exact=True)
