from types import SimpleNamespace

import numpy as np
import pytest

import algobench.formal_pairing as pairing
from algobench.formal_pair_counts import complete_enumeration_counts, prepare_pair_count_kernel, _range_counts


class Orders(SimpleNamespace):
    def __len__(self):
        return len(self.order_id)


class Cancels(SimpleNamespace):
    def __len__(self):
        return len(self.cancel_seq)


def inputs(monotone, n=701, count=213):
    rng = np.random.default_rng(426)
    ts = rng.integers(0, 5000, n, dtype=np.int64)
    if monotone:
        ts.sort()
    orders = Orders(order_id=np.arange(n, dtype=np.int64) + 2**54,
        submit_seq=np.sort(rng.integers(0, 2000, n, dtype=np.int64)), submit_ts_ns=ts,
        side_code=rng.choice(np.array([-1, 0, 1], dtype=np.int8), n),
        submit_qty=rng.choice([0., 1., 10., 100., np.nan], n))
    cancels = Cancels(cancel_seq=rng.integers(-5, 2300, count, dtype=np.int64),
        cancel_ts_ns=rng.integers(-5, 5500, count, dtype=np.int64),
        cancel_old_position=rng.integers(0, n, count, dtype=np.int64),
        cancel_event_qty=rng.choice([0., 1., 10., 100., np.nan], count),
        remaining_before=rng.choice([0., 1., 10., 100., np.nan], count))
    return orders, cancels, rng.integers(-2, 4, n, dtype=np.int32), rng.integers(-2, 4, count, dtype=np.int32)


@pytest.mark.parametrize("monotone", [False, True])
@pytest.mark.parametrize("event_limit", [None, 0, 371])
@pytest.mark.parametrize("quantity_gate", [None, .2])
def test_indexed_counts_preserve_every_audit_and_candidate_batch(monkeypatch, monotone, event_limit, quantity_gate):
    orders, cancels, segments, cancel_segments = inputs(monotone)
    prepare_pair_count_kernel()
    kwargs = dict(wall_limit_ns=1200, event_limit=event_limit,
        batch_config=pairing.PairCandidateBatchConfig(cancel_batch_size=17, max_pairs_per_batch=37),
        order_segments=segments, cancel_segments=cancel_segments, quantity_gate_fraction=quantity_gate)
    assert complete_enumeration_counts(orders, cancels, segments, cancel_segments,
        pairing._build_grouped_order_index(orders, segments), 1200,
        None if event_limit is None else event_limit + 1) is not None
    actual_audit = []
    actual = list(pairing._iter_candidate_pair_windows(orders, cancels, **kwargs, audit_sink=actual_audit.append))
    with monkeypatch.context() as patch:
        patch.setattr(pairing, "complete_enumeration_counts", lambda *args: None)
        expected_audit = []
        expected = list(pairing._iter_candidate_pair_windows(orders, cancels, **kwargs, audit_sink=expected_audit.append))
    assert actual_audit == expected_audit
    assert len(actual) == len(expected)
    for observed, reference in zip(actual, expected, strict=True):
        for a, b in zip(observed, reference, strict=True):
            np.testing.assert_array_equal(a, b)


@pytest.mark.parametrize("mode", ["contiguous", "interleaved"])
def test_indexed_counts_keep_complete_shard_coverage(monkeypatch, mode):
    orders, cancels, segments, cancel_segments = inputs(False)
    kwargs = dict(wall_limit_ns=2000, event_limit=500,
        batch_config=pairing.PairCandidateBatchConfig(cancel_batch_size=11, max_pairs_per_batch=41),
        order_segments=segments, cancel_segments=cancel_segments,
        cancel_shard_count=3, cancel_shard_mode=mode)
    for shard in range(3):
        actual_audit = []
        actual = list(pairing._iter_candidate_pair_windows(orders, cancels, **kwargs,
            cancel_shard_index=shard, audit_sink=actual_audit.append))
        with monkeypatch.context() as patch:
            patch.setattr(pairing, "complete_enumeration_counts", lambda *args: None)
            expected_audit = []
            expected = list(pairing._iter_candidate_pair_windows(orders, cancels, **kwargs,
                cancel_shard_index=shard, audit_sink=expected_audit.append))
        assert actual_audit == expected_audit
        assert len(actual) == len(expected)
        for a, b in zip(actual, expected, strict=True):
            np.testing.assert_array_equal(np.vstack(a), np.vstack(b))


@pytest.mark.parametrize("monotone", [False, True])
def test_rectangle_counter_matches_inclusive_timestamp_and_half_open_position_bounds(monotone):
    orders, _, _, _ = inputs(monotone, n=400, count=1)
    rng = np.random.default_rng(839)
    positions = np.sort(rng.choice(400, 271, replace=False)).astype(np.int64)
    left, right = (rng.integers(-1, 402, 300, dtype=np.int64) for _ in range(2))
    lower, upper = (rng.integers(-1, 5002, 300, dtype=np.int64) for _ in range(2))
    expected = [np.count_nonzero((positions >= a) & (positions < b)
        & (orders.submit_ts_ns[positions] >= lo) & (orders.submit_ts_ns[positions] <= hi))
        for a, b, lo, hi in zip(left, right, lower, upper, strict=True)]
    for array in (positions, orders.submit_ts_ns, left, right, lower, upper):
        array.flags.writeable = False
    actual = _range_counts(positions, orders.submit_ts_ns, np.arange(300, dtype=np.int64), left, right, lower, upper)
    np.testing.assert_array_equal(actual, expected)


def test_out_of_int64_window_uses_general_enumerator():
    orders, cancels, segments, cancel_segments = inputs(True)
    groups = pairing._build_grouped_order_index(orders, segments)
    cancels.cancel_ts_ns[0] = np.iinfo(np.int64).max
    assert complete_enumeration_counts(orders, cancels, segments, cancel_segments, groups, 1, 3) is None


def test_counts_reject_duplicate_order_axis():
    orders, cancels, segments, cancel_segments = inputs(True)
    groups = pairing._build_grouped_order_index(orders, segments)
    orders.order_id[1] = orders.order_id[0]
    assert complete_enumeration_counts(orders, cancels, segments, cancel_segments, groups, 1, None) is None
