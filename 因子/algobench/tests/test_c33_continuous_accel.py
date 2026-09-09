from fractions import Fraction
import numpy as np
import pandas as pd

from algobench.c33_analysis import continuous_relations
from algobench.c33_continuous_accel import continuous_relations_compiled, within_scale


def test_scale_index_preserves_exact_boundaries_and_chronological_candidates():
    from algobench.c33_continuous_stream import scale_candidate_ranks
    for base in (np.finfo(float).tiny, 1e-280, .1, 1., 1000., 1e200):
        boundary = base * 1.1
        values = np.sort(np.r_[np.full(80, base / 10), base,
            np.nextafter(boundary, 0.), boundary, np.nextafter(boundary, np.inf), np.full(80, base * 10)])
        ranks = np.random.default_rng(31).permutation(len(values)).astype(np.int64)
        expected = sorted(rank for value, rank in zip(values, ranks)
            if 5 <= rank < 155 and within_scale(base, value, 1000))
        actual = scale_candidate_ranks(base, values, ranks, 5, 155)
        assert actual is not None
        assert actual.tolist() == expected


def test_continuous_participation_bitmap_storage_is_bounded():
    from algobench.c33_continuous_stream import continuous_totals
    totals = continuous_totals(1003, 1, 1)
    assert totals[2].nbytes == 36 * 126


def test_indexed_dense_time_window_matches_full_candidate_scan():
    from algobench.c33_continuous_stream import continuous_stock_stream, continuous_totals, continuous_scale_layout
    rng = np.random.default_rng(910)
    n = 240
    times = np.sort(rng.integers(0, 101, n)).astype(np.int32)
    stocks = rng.integers(0, 3, n)
    qty = rng.choice([100, 137, 200], n)
    sides = rng.choice([-1, 1], n)
    x = rng.choice([.1, .101, 1., 1.01, 10., 10.5, 100., 1000.], n)
    bins, amounts = rng.integers(0, 2, (n, 1)), np.ones((n, 2))
    order = np.argsort(stocks, kind='stable')
    starts = np.searchsorted(stocks[order], np.arange(4))
    values, ranks = continuous_scale_layout(x, order, starts)
    expected, actual = continuous_totals(n, 1, 2), continuous_totals(n, 1, 2)
    args = (times, stocks, qty, sides, x, bins, amounts, False, order, starts, 0, 1)
    a = list(continuous_stock_stream(*args, expected, values, ranks, 10000000, False))
    b = list(continuous_stock_stream(*args, actual, values, ranks, 10000000, True))
    assert len(a) == len(b)
    for left, right in zip(expected, actual):
        np.testing.assert_array_equal(left, right)
    for left, right in zip(a, b):
        for old, new in zip(left, right):
            np.testing.assert_array_equal(old, new)


def test_native_scale_boundaries_match_exact_binary_rationals():
    rng = np.random.default_rng(125)
    for tolerance in (100, 250, 500, 1000):
        for base in [1e-280, 1e-15, .1, 1., 2., 1000., 1e200, *rng.uniform(.01, 10000., 200)]:
            boundary = base * (10000 + tolerance) / 10000
            for value in [np.nextafter(boundary, 0.), boundary, np.nextafter(boundary, np.inf)]:
                expected = Fraction(float(value)) * 10000 <= Fraction(float(base)) * (10000 + tolerance)
                assert within_scale(base, value, tolerance) == expected


def test_all_continuous_reductions_match_enumeration():
    rng = np.random.default_rng(85)
    n = 30
    frame = pd.DataFrame(dict(date='2026-04-01', code=rng.choice(['000001', '000002', '000003'], n),
        ts=pd.Timestamp('2026-04-01 09:30') + pd.to_timedelta(rng.choice([0, 20, 100, 101, 1000, 1020, 2000], n), unit='ms'),
        qty=rng.choice([100, 137, 200], n), side=rng.choice(['B', 'S', '?'], n),
        amount_limit=rng.choice([1000., 1010., 1025., 1100., np.nan], n),
        amount_mid=rng.choice([1000., 1050., 1100.], n), q_volume_1000ms=rng.choice([.1, .101, .2, np.nan], n),
        spread_0ms=rng.choice([1., 10.], n), depth_0ms=rng.choice([1000., 10000.], n),
        volume_1000ms=rng.choice([0., 100.], n), rv_10s=np.nan, rv_60s=0., history_1000ms=1.))
    expected, actual = continuous_relations(frame), continuous_relations_compiled(frame)
    for name in expected:
        a, b = actual[name], expected[name]
        if name.endswith('changes'):
            measures = ['changed_occurrence_count', 'comparable_occurrence_count']
            b = b.groupby([col for col in b if col not in measures], as_index=False, dropna=False)[measures].sum()
        elif 'states' in name:
            keys = [col for col in b if col != 'occurrence_count']
            b = b.groupby(keys, as_index=False, dropna=False).occurrence_count.sum()
        keys = [col for col in b if col not in ('mean_relative_distance', 'mean_gap_ns',
            'min_occurrence_qty_ratio', 'max_occurrence_qty_ratio', 'min_occurrence_scale', 'max_occurrence_scale')]
        a, b = [v.sort_values(keys).reset_index(drop=True) for v in (a, b)]
        pd.testing.assert_frame_equal(a, b, check_dtype=False, check_exact=False, rtol=1e-14, atol=1e-15, obj=name)
