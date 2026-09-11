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
