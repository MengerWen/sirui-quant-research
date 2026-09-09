import numpy as np
import pytest

from algobench.cross_stock_prescreen import prepare_pair_groups, quantity_order_degrees
from algobench.c33_quantity_states import quantity_pair_states


@pytest.mark.parametrize('workers', [1, 4])
@pytest.mark.parametrize('time_unit', [1, 10_000_000])
def test_grouped_degrees_and_oriented_state_counts_match_unordered_pair_enumeration(workers, time_unit):
    rng = np.random.default_rng(542)
    n, stock_count, state_count, bin_count = 180, 9, 3, 4
    for _ in range(5):
        times = rng.choice([0, 1, 2, 3, 10, 20, 99, 100, 101, 200, 1000], n) * 10_000_000 // time_unit
        times = times.astype(np.int32 if time_unit > 1 else np.int64)
        stocks = rng.integers(stock_count, size=n)
        quantities = rng.choice([100, 137, 2**53 + 1], n)
        sides = rng.choice([-1, 0, 1], n)
        bins = rng.integers(bin_count, size=(n, state_count))
        thresholds = np.array([20_000_000, 100_000_000, 1_000_000_000]) // time_unit
        groups = prepare_pair_groups(quantities, stocks, times)
        degree = np.zeros((3, 3, n), dtype=np.int32)
        states = np.zeros((3, 3, state_count, bin_count, bin_count), dtype=np.int64)
        for i in range(n):
            for j in range(i):
                if not sides[i] or not sides[j] or stocks[i] == stocks[j] or quantities[i] != quantities[j]:
                    continue
                direction = (0 if sides[i] == 1 else 1) if sides[i] == sides[j] else 2
                a, b = (i, j) if stocks[i] < stocks[j] else (j, i)
                for window, delta in enumerate(thresholds):
                    if abs(int(times[i]) - int(times[j])) <= delta:
                        degree[window, direction, i] += 1
                        degree[window, direction, j] += 1
                        for state in range(state_count):
                            states[window, direction, state, bins[a, state], bins[b, state]] += 1
        np.testing.assert_array_equal(quantity_order_degrees(times, sides, groups, thresholds), degree)
        np.testing.assert_array_equal(quantity_pair_states(times, stocks, sides, bins, groups, thresholds,
            stock_count, bin_count, workers=workers), states)
