import numpy as np
import pandas as pd
import pytest

from algobench.formal_bbo_interval import (
    BboIntervalAccumulator,
    build_interval_accumulator,
    side_interval_geometry,
)
from algobench.formal_bbo_matching import BboEdgeAccumulator


@pytest.mark.parametrize("block_size", [1, 31, 250000])
@pytest.mark.parametrize("method", ["append_ranges", "append_event_ranges"])
@pytest.mark.parametrize("side_geometry", [False, True])
def test_interval_and_hash_partitions_preserve_complete_graph_across_batches(block_size, method, side_geometry):
    rng = np.random.default_rng(3135)
    count, event_count = 103, 17
    ids = np.arange(13, dtype=np.int64) + 2**54
    starts = rng.integers(0, 8, len(ids), dtype=np.int64)
    stops = starts + rng.integers(1, 10, len(ids), dtype=np.int64)
    sides = rng.integers(0, 2, event_count, dtype=np.int8)
    geometry = {}
    if side_geometry:
        order_sides = (np.arange(len(ids)) % 3 - 1).astype(np.int8)
        compact = side_interval_geometry(starts, stops, sides, order_sides)
        expected_cells = sum(np.count_nonzero(sides[start:stop] == side)
            for start, stop, side in zip(starts, stops, order_sides, strict=True))
        assert compact[1].sum() == expected_cells < (stops - starts).sum()
        geometry = dict(order_sides=order_sides, geometry=compact)
    actual = BboIntervalAccumulator(ids, starts, stops, sides, **geometry)
    reference = BboEdgeAccumulator()
    for _ in range(3):
        sources = rng.integers(0, count, 160, dtype=np.int64)
        lower = rng.integers(0, 103, 57, dtype=np.int64)
        upper = lower + rng.integers(0, 50, len(lower), dtype=np.int64)
        events = rng.integers(0, event_count, len(lower), dtype=np.int64)
        kernels = rng.choice([.1, .5, 1.], len(lower))
        values = rng.choice([.1, .5, 1., np.nextafter(.5, 1.)], len(sources))
        prepared = dict(positions=rng.permutation(count), buy=rng.integers(0, 2, count).astype(bool),
            new_id=rng.choice(np.r_[ids, np.iinfo(np.int64).min], count),
            old_id=rng.integers(0, 17, count, dtype=np.int64))
        for name in ("action_ts", "action_seq", "new_ts", "new_seq"):
            prepared[name] = rng.integers(0, 31, count, dtype=np.int64)
        arguments = lower, upper, events, kernels, values, sources, prepared
        getattr(actual, method)(*arguments, block_size=block_size)
        reference.append_ranges(*arguments, block_size=block_size)
        pd.testing.assert_frame_equal(actual.frame(np.arange(event_count), np.arange(event_count)),
            reference.frame(np.arange(event_count), np.arange(event_count)), check_exact=True)
        actual.clear_batch()
    assert actual.source_count == reference.source_count
    assert actual.direct_candidates > 0 and actual.fallback_candidates > 0
    assert actual.direct_candidates + actual.fallback_candidates == actual.source_count
    if side_geometry:
        reasons = actual.telemetry()["fallback_reasons"]
        assert all(value > 0 for value in reasons.values())
        assert sum(reasons.values()) == actual.fallback_candidates
    pd.testing.assert_frame_equal(actual.match(np.arange(event_count), np.arange(event_count), 0.),
        reference.match(np.arange(event_count), np.arange(event_count), 0.), check_exact=True)


def test_replacement_overlap_counts_viable_rows_on_the_same_action_axis():
    from algobench.formal_bbo_side_execution import bbo_replacement_overlap

    prepared = dict(positions=np.array([2, 4, 5, 7, 6]), new_id=np.array([0, 0, 41, 0, 41, 41, 41, 52]),
        is_limit=np.array([True, True, True, True, False]), old_price=np.full(5, 100),
        starts=np.zeros(5), stops=np.ones(5), submit_ts=np.ones(5,dtype=np.int64),
        aggressive=np.ones(5), retreat=np.zeros(5),
        buy=np.array([True, True, True, False, True]), action_ts=np.array([10, 10, 12, 10, 10]),
        action_seq=np.array([20, 20, 21, 20, 20]))
    assert bbo_replacement_overlap(prepared) == dict(viable_rows=4, replacement_keys=2, action_keys=3,
        repeated_replacements=1, repeated_action_rows=1, largest_replacement_group=3)


def test_interval_layout_only_controls_storage_and_obeys_memory_bound():
    orders = pd.DataFrame({"order_id": [1, 2, 3],
        "submit_ts": pd.to_datetime([0, 10_000_000_000, None])}).set_index("order_id")
    timestamps = np.array([0, 3_779_999_999, 3_780_000_000, 10_000_000_000, 10_000_000_001])
    changed = np.array([True, False, True, False, True])
    for own in (True, False):
        layout = build_interval_accumulator(orders, timestamps, changed, own=own)
        np.testing.assert_array_equal(layout.starts, [0, 2, 0])
        np.testing.assert_array_equal(layout.stops, [1, 4, 0])
        np.testing.assert_array_equal(layout.event_sides, (~(changed if own else ~changed)).astype(np.int8))
        assert len(layout.slots) == 3
    assert build_interval_accumulator(orders, timestamps, changed, own=True, max_cells=2) is None
    assert build_interval_accumulator(orders, timestamps[::-1], changed, own=True) is None


@pytest.mark.parametrize("own", [True, False])
def test_collector_interval_storage_preserves_exhaustive_matching_and_counts(own, monkeypatch):
    from dataclasses import replace
    from test_formal_bbo_matching import _fixture, _pairs, _ts, PARAMS, ExhaustiveBboCollector
    from algobench.formal_bbo_matching import BboResponseCollector
    import algobench.formal_bbo_matching as matching
    artifacts = _fixture(side="B" if own else "S", old_price=99 if own else 105)
    artifacts.lifecycle["submit_ts"] = artifacts.lifecycle["submit_ts"].astype("datetime64[ns]")
    artifacts.lifecycle.loc[artifacts.lifecycle.order_id == 2, "submit_ts"] = _ts(2.01)
    params = replace(PARAMS, registered_logic="best_quote_response_own_bbo" if own else "best_quote_response_opposite_bbo")
    actual, expected = BboResponseCollector(artifacts, params), ExhaustiveBboCollector(artifacts, params)
    assert isinstance(actual._accumulator, BboIntervalAccumulator)
    monkeypatch.setattr(matching, "_INDEXED_MIN_CANDIDATES", 0)
    monkeypatch.setattr(matching, "_INDEXED_MIN_DENSITY", 0)
    def forbid_index(*args, **kwargs):
        raise AssertionError("direct interval traversal prepares only its existing cell layout")
    monkeypatch.setattr(matching.BboResponseInputs, "range_index", forbid_index)
    for replacement in (2, 3, 2):
        batch = _pairs(replacement_order_id=[replacement], side=["B" if own else "S"],
            directed_price_change_ticks=[1. if own else -1.])
        actual.consume(batch)
        expected.consume(batch)
        assert actual._accumulator._prepared is None
    a, b = actual.finish(), expected.finish()
    pd.testing.assert_frame_equal(a.matches, b.matches, check_exact=True)
    np.testing.assert_array_equal(a.best_positive.view(np.uint64), b.best_positive.view(np.uint64))
    for key in ("positive_response_candidates", "penalty_rejected_candidates", "matching_graph_edges", "matched_edges"):
        assert a.telemetry[key] == b.telemetry[key]
    storage = a.telemetry["graph_storage"]
    assert storage["direct_edges"] > 0 and storage["fallback_edges"] > 0
    assert storage["direct_candidates"] + storage["fallback_candidates"] == (
        a.telemetry["positive_response_candidates"] - a.telemetry["penalty_rejected_candidates"])
    assert a.telemetry["traversal_diagnostics"]["indexed_candidates"] == 0


def test_flat_interval_append_preserves_float_bits_without_arithmetic():
    ids = np.arange(7, dtype=np.int64)
    scores = np.array([0, 0x8000000000000000, 0x7ff0000000000001, 0x7ff8000000000001,
        0x7ff0000000000000, 1, 0xfff0000000000000], dtype=np.uint64).view(np.float64)
    accumulator = BboIntervalAccumulator(ids, np.zeros(7, dtype=np.int64),
        np.ones(7, dtype=np.int64), np.zeros(1, dtype=np.int8))
    accumulator.append(np.zeros(7, dtype=np.int64), np.zeros(7, dtype=np.int8), ids, scores, ids, ids, ids, ids, ids)
    np.testing.assert_array_equal(accumulator.direct.scores[:7].view(np.uint64), scores.view(np.uint64))


@pytest.mark.parametrize("own", [True, False])
def test_indexed_and_interval_batches_share_exact_graph_winners_and_source_counts(own, monkeypatch):
    from dataclasses import replace
    from test_formal_bbo_matching import _fixture, _pairs, _ts, PARAMS, ExhaustiveBboCollector
    import algobench.formal_bbo_matching as matching
    artifacts = _fixture(side="B" if own else "S", old_price=99 if own else 105)
    artifacts.lifecycle["submit_ts"] = artifacts.lifecycle["submit_ts"].astype("datetime64[ns]")
    artifacts.lifecycle.loc[artifacts.lifecycle.order_id == 2, "submit_ts"] = _ts(2.01)
    params = replace(PARAMS, registered_logic="best_quote_response_own_bbo" if own else "best_quote_response_opposite_bbo")
    actual, expected = matching.BboResponseCollector(artifacts, params), ExhaustiveBboCollector(artifacts, params)
    assert isinstance(actual._accumulator, BboIntervalAccumulator)
    monkeypatch.setattr(actual._accumulator, "prefer_direct_ranges", False)
    monkeypatch.setattr(matching, "_INDEXED_MIN_DENSITY", 0)
    for indexed, score in ((True, .8), (False, .9), (True, .9)):
        monkeypatch.setattr(matching, "_INDEXED_MIN_CANDIDATES", 0 if indexed else 10**9)
        batch = _pairs(replacement_order_id=[2], side=["B" if own else "S"], edge_score=[score],
            directed_price_change_ticks=[1. if own else -1.])
        actual.consume(batch)
        expected.consume(batch)
    storage = actual._accumulator
    a, b = actual.finish(), expected.finish()
    pd.testing.assert_frame_equal(a.matches, b.matches, check_exact=True)
    np.testing.assert_array_equal(a.best_positive.view(np.uint64), b.best_positive.view(np.uint64))
    for key in ("positive_response_candidates", "penalty_rejected_candidates", "matching_graph_edges", "matched_edges"):
        assert a.telemetry[key] == b.telemetry[key]
    assert a.telemetry["traversal_diagnostics"]["indexed_candidates"] > 0
    assert storage.direct_candidates + storage.fallback_candidates == storage.source_count
