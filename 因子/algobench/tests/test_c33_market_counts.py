from fractions import Fraction
import numpy as np
import pytest


@pytest.mark.parametrize('delta', [20, 100, 1000])
@pytest.mark.parametrize('mechanism', ['Q', 'A', 'A_different'])
def test_market_counts_match_independent_enumeration(delta, mechanism):
    from algobench.c33_quantity_windows import full_market_quantity_counts
    from algobench.c33_continuous_accel import full_market_scale_counts
    rng = np.random.default_rng(718)
    t = np.sort(rng.choice([0, 20, 21, 100, 101, 1000], 90)).astype(np.int64)
    stock = rng.integers(0, 5, len(t))
    qty = rng.choice(np.array([100, 200, 2**53 + 1, 2**53 + 2], dtype=np.int64), len(t))
    side = rng.integers(-1, 2, len(t))
    values = rng.choice([0., np.nan, 100., 105., np.nextafter(105., np.inf), 200.], len(t))
    if mechanism == 'Q':
        degree, prior = full_market_quantity_counts(t, stock, qty, side, delta)
    else:
        degree, prior = full_market_scale_counts(t, stock, qty, side, values, delta, 500,
                                                different_qty=mechanism == 'A_different')
    expected, earlier = np.zeros_like(degree), np.zeros_like(prior)
    for i in range(len(t)):
        for j in range(i):
            if stock[i] == stock[j] or not side[i] or not side[j] or t[i] - t[j] > delta:
                continue
            if mechanism == 'Q':
                if qty[i] != qty[j]:
                    continue
            else:
                if mechanism == 'A_different' and qty[i] == qty[j]:
                    continue
                lo, hi = sorted([values[i], values[j]])
                if not np.isfinite(values[[i, j]]).all() or lo <= 0 or Fraction(float(hi)) * 10000 > Fraction(float(lo)) * 10500:
                    continue
            expected[i, int(side[j] == -1)] += 1
            expected[j, int(side[i] == -1)] += 1
            earlier[i, int(side[j] == -1)] += 1
    np.testing.assert_array_equal(degree, expected)
    np.testing.assert_array_equal(prior, earlier)


def test_three_order_quantity_participation():
    from algobench.c33_quantity_windows import full_market_quantity_counts
    degree, prior = full_market_quantity_counts(np.array([0, 10, 20]), np.array([0, 1, 0]),
                                               np.array([100] * 3), np.array([1] * 3), 20)
    assert prior.sum() == 2
    assert degree.sum() == 4
    assert (degree.sum(axis=1) > 0).sum() == 3


@pytest.mark.parametrize('different', [False, True])
def test_time_partition_halos_preserve_boundary_and_tie_counts(different):
    from algobench.c33_continuous_accel import full_market_scale_counts
    rng = np.random.default_rng(18)
    times = rng.integers(0, 1000, 2100)
    stocks, qty, sides = rng.integers(0, 9, 2100), rng.integers(1, 9, 2100), rng.choice([-1, 0, 1], 2100)
    values = rng.choice([100., 101., 105., np.nextafter(105., np.inf)], 2100)
    args = (times, stocks, qty, sides, values, 100, 500)
    serial = full_market_scale_counts(*args, different_qty=different)
    parallel = full_market_scale_counts(*args, different_qty=different, workers=4)
    for a, b in zip(serial, parallel):
        np.testing.assert_array_equal(a, b)


def test_native_summary_counts_match_order_sets():
    from algobench.c33_analysis import _coverage_aggregate, _quantity_aggregate, _market_pair_statistics
    from algobench.c33_quantity_windows import full_market_quantity_counts
    rng = np.random.default_rng(427)
    n, ns = 120, 7
    times = rng.choice([0, 20, 100, 60000, 60100, 299999], n).astype(np.int64)
    stocks = rng.integers(0, ns - 1, n)
    qty = rng.choice([100, 300, 700], n)
    sides = rng.choice([-1, 0, 1], n)
    bins = rng.integers(-2, 5, (n, 2))
    eligible = sides != 0
    degree, prior = full_market_quantity_counts(times, stocks, qty, sides, 100)
    quantities, qids = np.unique(qty, return_inverse=True)
    stock_values, state_values, pairs = _coverage_aggregate(stocks, sides, degree, prior, eligible, bins, ns)
    counts, qstocks, grouped_stocks = _quantity_aggregate(qids, qty, stocks, sides, times, degree, prior, len(quantities), ns, 60000)
    market = _market_pair_statistics(sides, times, degree, prior, 60000)
    for d in range(3):
        ids = np.flatnonzero(eligible if d == 2 else sides == (1 if d == 0 else -1))
        columns = (sides[ids] == 1).astype(int) if d == 2 else np.full(len(ids), d)
        degrees, earlier = degree[ids, columns], prior[ids, columns]
        hits = ids[degrees > 0]
        assert pairs[d] == earlier.sum() == market[d, 0]
        assert market[d, 1] == len(hits)
        for minute in range(5):
            assert market[d, 2 + minute] == earlier[times[ids] // 60000 == minute].sum()
        for stock in range(ns):
            member = stocks[ids] == stock
            assert stock_values[d, stock].tolist() == [int(member.sum()), int(member.sum()),
                int((stocks[hits] == stock).sum()), int(degrees[member].sum())]
        for k in range(2):
            for bucket in range(-2, 5):
                members, participants = ids[bins[ids, k] == bucket], hits[bins[hits, k] == bucket]
                assert state_values[k, bucket + 2, d].tolist() == [len(members), len(participants),
                    len(set(stocks[members])), len(set(stocks[participants]))]
        for q, quantity in enumerate(quantities):
            selected = qty[ids] == quantity
            assert counts[q, d, :3].tolist() == [int(selected.sum()), int((selected & (degrees > 0)).sum()), int(earlier[selected].sum())]
            assert qstocks[q, d] == len(set(stocks[hits[qty[hits] == quantity]]))
            for bucket in range(9):
                expected = selected & (np.searchsorted([0, 1, 2, 4, 9, 19, 49, 99], degrees) == bucket)
                assert counts[q, d, 8 + bucket] == expected.sum()
        for group in range(2):
            assert grouped_stocks[group, d] == len(set(stocks[hits[(qty[hits] != 100) == bool(group)]]))
