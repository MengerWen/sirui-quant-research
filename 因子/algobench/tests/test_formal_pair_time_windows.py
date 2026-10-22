from dataclasses import asdict

import numpy as np
import pytest

import algobench.formal_pairing as pairing
from test_formal_pair_counts import inputs


@pytest.mark.parametrize('monotone', [True, False])
@pytest.mark.parametrize('quantity_gate', [None, .2, 1.])
@pytest.mark.parametrize('mode', ['contiguous', 'interleaved'])
def test_bounded_time_windows_preserve_ordered_edges_and_audit(monkeypatch, monotone, quantity_gate, mode):
    orders, cancels, segments, cancel_segments = inputs(monotone)
    calls = []
    optimized = pairing._iter_grouped_time_pair_windows
    def observe(*args, **kwargs):
        calls.append(True)
        yield from optimized(*args, **kwargs)
    monkeypatch.setattr(pairing, '_iter_grouped_time_pair_windows', observe)
    kwargs = dict(wall_limit_ns=1200, event_limit=None,
        batch_config=pairing.PairCandidateBatchConfig(cancel_batch_size=17, max_pairs_per_batch=37),
        order_segments=segments, cancel_segments=cancel_segments, quantity_gate_fraction=quantity_gate,
        cancel_shard_count=3, cancel_shard_mode=mode, full_enumeration_audit=False)
    def flatten(batches):
        return np.concatenate([np.column_stack(batch) for batch in batches]) if batches else np.empty((0, 2), np.int64)
    for shard in range(3):
        observed_audit, reference_audit = [], []
        actual = list(pairing._iter_candidate_pair_windows(orders, cancels, **kwargs,
            cancel_shard_index=shard, audit_sink=observed_audit.append))
        expected = list(pairing._iter_candidate_pair_windows(orders, cancels, **kwargs,
            cancel_shard_index=shard, audit_sink=reference_audit.append, _vectorized=False))
        np.testing.assert_array_equal(flatten(actual), flatten(expected))
        assert all(len(batch[0]) <= 37 for batch in actual)
        for key in asdict(reference_audit[0]):
            assert sum(getattr(x, key) for x in observed_audit) == sum(getattr(x, key) for x in reference_audit)
    assert bool(calls) == monotone


@pytest.mark.parametrize('fraction', [0., .1, 1., np.inf, np.nan])
def test_quantity_window_filter_preserves_float_boundaries_and_resume(fraction):
    orders, cancels, segments, cancel_segments = inputs(True, n=701, count=213)
    values = np.array([np.nan, np.inf, -np.inf, 0., -1., np.nextafter(0., 1.),
        np.finfo(float).tiny, 1., np.nextafter(1.1, 0.), 1.1,
        np.nextafter(1.1, np.inf), np.finfo(float).max])
    rng = np.random.default_rng(382)
    orders.submit_qty = rng.choice(values, len(orders))
    cancels.cancel_event_qty = rng.choice(values, len(cancels))
    cancels.remaining_before = rng.choice(values, len(cancels))
    pairing.prepare_pair_window_kernel()
    kwargs = dict(wall_limit_ns=1200, event_limit=None,
        batch_config=pairing.PairCandidateBatchConfig(cancel_batch_size=17, max_pairs_per_batch=7),
        order_segments=segments, cancel_segments=cancel_segments,
        quantity_gate_fraction=fraction, full_enumeration_audit=False)
    audits, reference_audits = [], []
    with np.errstate(over='ignore', invalid='ignore'):
        batches = list(pairing._iter_candidate_pair_windows(orders, cancels,
            **kwargs, audit_sink=audits.append))
        reference = list(pairing._iter_candidate_pair_windows(orders, cancels,
            **kwargs, audit_sink=reference_audits.append, _vectorized=False))
    def flatten(rows):
        return np.concatenate([np.column_stack(row) for row in rows]) if rows else np.empty((0, 2), np.int64)
    np.testing.assert_array_equal(flatten(batches), flatten(reference))
    assert all(len(batch[0]) <= 7 for batch in batches)
    for key in asdict(reference_audits[0]):
        assert sum(getattr(row, key) for row in audits) == sum(getattr(row, key) for row in reference_audits)
