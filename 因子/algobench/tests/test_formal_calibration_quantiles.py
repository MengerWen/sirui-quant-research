from __future__ import annotations

import json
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
