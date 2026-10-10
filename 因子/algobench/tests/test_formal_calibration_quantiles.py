from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from algobench.formal_calibration_quantiles import (
    WeightedSupportRun,
    merge_equal_dates,
    merge_equal_stock_days,
    read_support_run,
    reduce_stock_day,
    right_continuous_quantiles,
    write_support_run,
)


def test_three_level_equal_weighting_does_not_favor_large_stock_days_or_dates() -> None:
    small = reduce_stock_day(np.asarray([0.0]))
    large = reduce_stock_day(np.full(99, 10.0))
    first_date = merge_equal_stock_days((small, large))
    second_date = merge_equal_stock_days((reduce_stock_day(np.asarray([20.0])),))
    merged = merge_equal_dates((first_date, second_date))

    assert dict(zip(merged.values, merged.weights, strict=True)) == pytest.approx(
        {0.0: 0.25, 10.0: 0.25, 20.0: 0.5}
    )
    assert right_continuous_quantiles((first_date, second_date), (0.5,))[0.5] == 10.0


@pytest.mark.parametrize("probability", (0.01, 0.05, 0.1, 0.5, 0.75, 0.9, 0.99, 0.999))
def test_right_continuous_quantiles_match_scalar_reference(probability: float) -> None:
    run = reduce_stock_day(np.asarray([-1.0, 0.0, 0.0, 2.0, np.finfo(float).max]))
    expected = sorted([-1.0, 0.0, 0.0, 2.0, np.finfo(float).max])[
        max(int(np.ceil(probability * 5)) - 1, 0)
    ]
    assert right_continuous_quantiles((run,), (probability,))[probability] == expected


def test_tie_at_threshold_returns_the_real_tied_observation() -> None:
    run = WeightedSupportRun(
        np.asarray([1.0, 2.0]), np.asarray([0.5, 0.5]), eligible_observations=2
    )
    assert right_continuous_quantiles((run,), (0.5, 0.5000000001)) == {
        0.5: 1.0,
        0.5000000001: 2.0,
    }


def test_large_exact_support_uses_the_same_right_continuous_boundary() -> None:
    values = np.arange(200_000, dtype=np.float64)
    run = reduce_stock_day(values)

    assert right_continuous_quantiles((run,), (0.5, 0.999))[0.5] == 99_999.0
    assert right_continuous_quantiles((run,), (0.5, 0.999))[0.999] == 199_799.0


def test_input_order_and_completion_order_produce_identical_support_bytes(tmp_path: Path) -> None:
    runs = (
        reduce_stock_day(np.asarray([3.0, 1.0, 1.0])),
        reduce_stock_day(np.asarray([2.0, 1.0])),
    )
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    write_support_run(first, merge_equal_stock_days(runs), weight_level="equal_stock_day")
    write_support_run(second, merge_equal_stock_days(tuple(reversed(runs))), weight_level="equal_stock_day")
    assert first.read_bytes() == second.read_bytes()
    assert read_support_run(first).to_artifact(weight_level="equal_stock_day") == json.loads(
        first.read_text(encoding="utf-8")
    )


def test_empty_support_fails_closed() -> None:
    empty = reduce_stock_day(np.asarray([np.nan, np.inf]))
    assert empty.eligible_observations == 0
    with pytest.raises(ValueError, match="eligible observation"):
        right_continuous_quantiles((empty,), (0.5,))


@pytest.mark.parametrize("scale", (1., 3.7))
def test_single_support_shares_sorted_values_and_preserves_weight_bits(scale):
    values = np.asarray([-0., 1., np.nextafter(1., 2.), 3.])
    weights = np.asarray([0.1, 0.2, 0.3, 0.4]) * scale
    run = WeightedSupportRun(values, weights, 17)
    merged = merge_equal_dates((WeightedSupportRun.empty(), run))
    assert np.shares_memory(merged.values, run.values)
    np.testing.assert_array_equal(merged.values.view(np.uint64), run.values.view(np.uint64))
    np.testing.assert_array_equal(merged.weights.view(np.uint64), (weights / run.total_weight).view(np.uint64))
    assert merged.eligible_observations == 17


@pytest.mark.parametrize("count", [2, 17, 601])
@pytest.mark.parametrize("merge", [merge_equal_dates, merge_equal_stock_days])
def test_multirun_merge_matches_original_sort_and_fsum_bits(count, merge):
    from algobench.formal_calibration_quantiles import _rle
    rng = np.random.default_rng(8193)
    runs = []
    for _ in range(count):
        values = np.unique(rng.integers(-30, 100, 127)).astype(np.float64)
        weights = np.exp2(rng.uniform(-900, 0, len(values)))
        runs.append(WeightedSupportRun(values, weights, len(values)))
    expected = _rle(np.concatenate([run.values for run in runs]),
        np.concatenate([run.weights / (run.total_weight * count) for run in runs]), sum(run.eligible_observations for run in runs))
    actual = merge(runs)
    np.testing.assert_array_equal(actual.values.view(np.uint64), expected.values.view(np.uint64))
    np.testing.assert_array_equal(actual.weights.view(np.uint64), expected.weights.view(np.uint64))
    assert actual.eligible_observations == expected.eligible_observations
    assert right_continuous_quantiles((actual,), (0., .05, .5, .999, 1.)) == right_continuous_quantiles((expected,), (0., .05, .5, .999, 1.))


def test_positive_expansion_keeps_fsum_half_even_rounding_and_subnormal_values():
    from algobench.formal_calibration_quantiles import _sum_sorted_positive
    rng = np.random.default_rng(7208)
    for size in (2, 3, 10, 50, 601):
        for _ in range(100):
            values = np.sort(np.exp2(rng.integers(-1074, 1, size)).astype(np.float64))
            expected = math.fsum(map(float, values))
            actual = _sum_sorted_positive(values, size, np.empty(size))
            assert np.float64(actual).view(np.uint64) == np.float64(expected).view(np.uint64)


def test_sorted_merge_keeps_first_signed_zero_identity_and_empty_date_weighting():
    runs = [WeightedSupportRun(np.array([-0., 2.]), np.array([.25, .75]), 2),
            WeightedSupportRun(np.array([0., 1.]), np.array([.5, .5]), 2)]
    merged = merge_equal_dates([runs[0], WeightedSupportRun.empty(), runs[1]])
    assert merged.values[0].view(np.uint64) == runs[0].values[0].view(np.uint64)
    np.testing.assert_array_equal(merged.weights, [.375, .25, .375])


def test_compiled_cumulative_keeps_each_scalar_compensation_bit():
    from algobench.formal_calibration_quantiles import _compensated_cumulative
    rng = np.random.default_rng(6403)
    weights = np.exp2(rng.uniform(-1074, 0, 10003))
    expected = np.empty_like(weights)
    running = compensation = 0.
    for i, weight in enumerate(weights):
        corrected = float(weight)-compensation
        updated = running+corrected
        compensation = (updated-running)-corrected
        running = updated
        expected[i] = running
    actual = np.empty_like(weights)
    _compensated_cumulative(weights, actual)
    np.testing.assert_array_equal(actual.view(np.uint64), expected.view(np.uint64))
