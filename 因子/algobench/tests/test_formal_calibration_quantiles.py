from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np
import pytest


import algobench.formal_calibration_quantiles as calibration_quantiles
from algobench.formal_calibration_quantiles import (
    WeightedSupportRun,
    merge_equal_dates,
    merge_equal_stock_days,
    read_support_run,
    reduce_stock_day,
    right_continuous_quantiles,
    write_support_run,
)


@pytest.mark.skipif(os.name != "posix", reason="POSIX open-file unlink contract")
def test_temporary_mapping_unlinks_without_synchronizing_discarded_data(tmp_path: Path) -> None:
    path = tmp_path / "mapped.bin"
    path.write_bytes(b"temporary")

    class Mapping:
        def flush(self):
            raise AssertionError("unlinked temporary data must not be synchronized")

    calibration_quantiles._unlink_mapping(path, Mapping())
    assert not path.exists()


def test_private_mapping_preserves_values_until_the_mapping_closes(tmp_path: Path) -> None:
    path, array = calibration_quantiles._mapped_array(tmp_path, "private", np.float64, 1000)
    if os.name == "posix":
        assert not path.exists()
    array[:] = np.arange(1000, dtype=float)
    np.testing.assert_array_equal(array, np.arange(1000, dtype=float))
    calibration_quantiles._unlink_mapping(path, array)
    array._mmap.close()
    path.unlink(missing_ok=True)
    assert not list(tmp_path.iterdir())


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


def test_memory_bounded_merge_matches_the_previous_exact_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = np.random.default_rng(20260905)
    runs = tuple(
        reduce_stock_day(
            np.concatenate(
                (
                    rng.integers(0, 40, size=2_000).astype(np.float64),
                    rng.normal(size=2_000),
                )
            )
        )
        for _ in range(11)
    )
    present = tuple(run for run in runs if run.eligible_observations > 0)
    values = [run.values for run in present]
    normalized = [
        run.weights / (run.total_weight * len(present)) for run in present
    ]
    combined_values = np.concatenate(values)
    combined_weights = np.concatenate(normalized)
    order = np.argsort(combined_values, kind="mergesort")
    ordered_values = combined_values[order]
    ordered_weights = combined_weights[order]
    expected_values, starts, counts = np.unique(
        ordered_values, return_index=True, return_counts=True
    )
    expected_weights = np.empty(len(expected_values), dtype=np.float64)
    for position, (start, count) in enumerate(zip(starts, counts, strict=True)):
        expected_weights[position] = math.fsum(
            sorted(float(value) for value in ordered_weights[start : start + count])
        )

    actual = merge_equal_dates(runs)
    monkeypatch.setattr(calibration_quantiles, "_EXTERNAL_MERGE_MIN_VALUES", 0)
    monkeypatch.setattr(calibration_quantiles, "_EXTERNAL_MERGE_WEIGHT_VALUES", 7)
    spilled = merge_equal_dates(runs, workspace=tmp_path)

    assert actual.values.tobytes() == expected_values.tobytes()
    assert actual.weights.tobytes() == expected_weights.tobytes()
    assert spilled.values.tobytes() == expected_values.tobytes()
    assert spilled.weights.tobytes() == expected_weights.tobytes()
    assert actual.eligible_observations == sum(
        run.eligible_observations for run in present
    )
