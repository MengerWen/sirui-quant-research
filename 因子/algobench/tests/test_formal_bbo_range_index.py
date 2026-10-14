import numpy as np
import pytest

from algobench.formal_bbo_range_index import BboRangeIndex


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("penalty", [0.0, 0.125, np.nextafter(0.125, 1.0)])
def test_indexed_winners_equal_complete_float64_candidate_comparison(seed, penalty):
    rng = np.random.default_rng(seed)
    group_count, row_count = 31, 23
    counts = rng.integers(0, 40, group_count)
    offsets = np.r_[0, np.cumsum(counts)].astype(np.int64)
    groups = np.repeat(np.arange(group_count), counts)
    values = rng.choice([np.nextafter(0., 1.), 1e-300, .25, np.nextafter(.25, 1.), .5, 1.], len(groups))
    for start, stop in zip(offsets[:-1], offsets[1:]):
        values[start:stop].sort()
    row_codes = rng.integers(0, row_count, len(values), dtype=np.int64)
    priority = rng.integers(0, group_count // 2, group_count, dtype=np.int64)
    sources = rng.permutation(len(values))
    index = BboRangeIndex.build(values, offsets, sources, row_codes, priority,
        group_order=rng.permutation(group_count).astype(np.int64))
    for _ in range(4):
        kernels = rng.choice([0., np.nextafter(0., 1.), .25, .5, 1.], group_count)
        bases = rng.permutation(group_count).astype(np.int64) * (len(values) + 1)
        winners, scores, ordinals, _, _ = index.query(kernels, bases, penalty)
        expected = {}
        for amplitude in range(len(values)):
            group = groups[amplitude]
            score = kernels[group] * values[amplitude]
            if score <= 0. or score <= penalty:
                continue
            key = (-score, priority[group], bases[group] + amplitude)
            row = row_codes[amplitude]
            if row not in expected or key < expected[row][0]:
                expected[row] = key, amplitude
        assert np.flatnonzero(winners >= 0).tolist() == sorted(expected)
        for row, (key, amplitude) in expected.items():
            assert winners[row] == amplitude
            assert scores[row].view(np.uint64) == np.float64(-key[0]).view(np.uint64)
            assert ordinals[row] == key[2]
        compact, compact_scores, compact_ordinals, _, _ = index.query(kernels, bases, penalty, compact=True)
        observed = {int(row_codes[winner]): (int(winner), score.view(np.uint64), int(ordinal))
            for winner, score, ordinal in zip(compact, compact_scores, compact_ordinals) if winner >= 0}
        assert observed == {row: (int(winners[row]), scores[row].view(np.uint64), int(ordinals[row]))
            for row in expected}


def test_monotone_product_bound_reduces_visits_without_changing_any_graph_winner():
    group_count, row_count = 256, 64
    values = np.ones(group_count * row_count)
    offsets = np.arange(group_count + 1, dtype=np.int64) * row_count
    row_codes = np.tile(np.arange(row_count, dtype=np.int64), group_count)
    sources = np.arange(len(values), dtype=np.int64)
    index = BboRangeIndex.build(values, offsets, sources, row_codes, np.arange(group_count, dtype=np.int64))
    kernels = np.full(group_count, .1)
    kernels[0] = 1.
    winners, scores, ordinals, visits, evaluated = index.query(kernels, offsets[:-1], 0.)
    np.testing.assert_array_equal(winners, np.arange(row_count))
    np.testing.assert_array_equal(scores, np.ones(row_count))
    np.testing.assert_array_equal(ordinals, np.arange(row_count))
    assert evaluated <= len(values) // 8
    assert visits < len(values) // 4


def test_range_index_admission_uses_actual_event_kernels_and_action_priority():
    from algobench.formal_bbo_matching import _ranges_have_monotone_kernels
    groups = np.array([2, 0, 1, 1, 2, 0], dtype=np.int64)
    events = np.array([0, 0, 0, 1, 1, 1], dtype=np.int64)
    priority = np.array([2, 0, 1], dtype=np.int64)
    starts = np.zeros(6, dtype=np.int64)
    stops = np.ones(6, dtype=np.int64)
    kernels = np.array([.5, .1, .9, .7, .4, .2])
    assert _ranges_have_monotone_kernels(starts, stops, events, kernels, groups, priority)
    kernels[1] = 1.
    assert not _ranges_have_monotone_kernels(starts, stops, events, kernels, groups, priority)
    stops[1] = 0
    assert _ranges_have_monotone_kernels(starts, stops, events, kernels, groups, priority)


def test_active_action_bins_visit_only_rows_that_can_have_eligible_sources():
    groups = np.repeat(np.arange(256, dtype=np.int64), 32)
    rows = (groups // 16) * 32 + np.tile(np.arange(32, dtype=np.int64), 256)
    offsets = np.arange(257, dtype=np.int64) * 32
    values = np.ones(len(rows))
    index = BboRangeIndex.build(values, offsets, np.arange(len(rows), dtype=np.int64), rows,
        np.arange(256, dtype=np.int64))
    kernels = np.zeros(256)
    kernels[64:80] = 1.
    compact, scores, _, visits, _ = index.query(kernels, offsets[:-1], 0., compact=True)
    assert len(compact) == 32
    assert np.array_equal(rows[compact], np.arange(128, 160))
    assert np.all(scores == 1.)
    assert visits < 128
    assert index.query_row_upper_bound(np.arange(64, 80), np.zeros(16, dtype=np.int64)) == 32


def test_overlapping_action_bins_bound_each_event_by_the_shared_root_universe():
    groups, row_count = 128, 7
    offsets = np.arange(groups + 1, dtype=np.int64) * row_count
    rows = np.tile(np.arange(row_count, dtype=np.int64), groups)
    index = BboRangeIndex.build(np.ones(len(rows)), offsets,
        np.arange(len(rows), dtype=np.int64), rows, np.arange(groups, dtype=np.int64))
    action_groups = np.tile(np.arange(groups, dtype=np.int64), 2)
    events = np.repeat([9, 3], groups)
    assert index.query_row_upper_bound(action_groups, events) == 2 * row_count
    assert index.query_row_upper_bound(action_groups[:groups], events[:groups]) == row_count
    assert index.query_row_upper_bound(action_groups[:0], events[:0]) == 0
    winners, _, _, _, _ = index.query(np.ones(groups), offsets[:-1], 0., compact=True)
    assert len(winners) == row_count


def test_partially_active_overlapping_bins_count_the_exact_compact_row_union():
    groups, row_count = 128, 64
    offsets = np.arange(groups + 1, dtype=np.int64) * 7
    rows = np.tile(np.arange(7, dtype=np.int64), groups)
    rows[-7:] = np.arange(row_count - 7, row_count)
    index = BboRangeIndex.build(np.ones(len(rows)), offsets,
        np.arange(len(rows), dtype=np.int64), rows, np.arange(groups, dtype=np.int64))
    active = np.arange(32, dtype=np.int64)
    assert index.query_row_upper_bound(active, np.zeros(len(active), dtype=np.int64)) == 7
    kernels = np.zeros(groups); kernels[active] = 1.
    winners, _, _, _, _ = index.query(kernels, offsets[:-1], 0., compact=True)
    assert len(winners) == 7


@pytest.mark.parametrize("kernels", [[1., 0., .5, 0., .25], [0., .5, 0., 1., .25], [0., 0., 0., 0., 0.]])
def test_sparse_kernel_successors_reproduce_all_range_maxima_and_detect_monotonicity(kernels):
    from algobench.formal_bbo_range_index import _kernel_successors
    kernels = np.array(kernels)
    successors = np.empty(len(kernels), dtype=np.int64)
    positive = kernels[kernels > 0]
    monotone = _kernel_successors(kernels, successors)
    assert monotone == bool(np.all(positive[1:] <= positive[:-1]))
    if monotone:
        for start in range(len(kernels)):
            for stop in range(start, len(kernels)):
                first = successors[start]
                actual = kernels[first] if first <= stop else 0.
                assert actual == kernels[start:stop+1].max()
