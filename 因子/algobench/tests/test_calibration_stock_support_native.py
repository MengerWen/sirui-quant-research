import os
from pathlib import Path

import numpy as np
import pytest

from algobench.formal_calibration_quantiles import _rle, reduce_stock_day
from algobench import formal_stock_support_native as native


def test_oracle_and_required_native_modes_bind_checkpoint_identity(tmp_path, monkeypatch):
    try:
        monkeypatch.setenv("SIRUI_CALIBRATION_SUPPORT_ENGINE", "python")
        native.verified_build.cache_clear()
        assert set(native.support_execution_identity().values()) == {"python"}
        monkeypatch.setenv("SIRUI_CALIBRATION_SUPPORT_ENGINE", "native")
        monkeypatch.setenv("SIRUI_STOCK_SUPPORT_BUILD", str(tmp_path/"missing.json"))
        native.verified_build.cache_clear()
        with pytest.raises(FileNotFoundError):
            native.support_execution_identity()
    finally:
        native.verified_build.cache_clear()


def test_native_stock_support_matches_frozen_equal_weight_rle(monkeypatch):
    library = os.environ.get("SIRUI_TEST_STOCK_SUPPORT_LIBRARY")
    function = native.bind_stock_support(Path(library)) if library else native.stock_support_function()
    if function is None:
        pytest.skip("requires a compiled calibration stock support library")
    monkeypatch.setattr(native, "stock_support_function", lambda: function)
    random = np.random.default_rng(20261122)
    samples = [
        [], [np.nan, np.inf, -np.inf], [-0., 0.], [0., -0.],
        [np.nextafter(0., 1.), -0., 1., -np.finfo(float).max, np.finfo(float).max],
        random.normal(size=31_007)[::2], random.integers(-71, 29, 150_007),
    ]
    for sample in samples:
        observations = np.asarray(sample, dtype=np.float64)
        finite = observations[np.isfinite(observations)]
        weights = np.full(len(finite), 1. / max(1, len(finite)))
        expected = _rle(finite, weights, len(finite))
        actual = reduce_stock_day(observations)
        assert actual.eligible_observations == expected.eligible_observations
        for field in ("values", "weights"):
            np.testing.assert_array_equal(getattr(actual, field).view(np.uint64),
                                          getattr(expected, field).view(np.uint64))
        assert not actual.values.flags.writeable and not actual.weights.flags.writeable


def test_native_merge_matches_frozen_stable_sort_and_fsum(monkeypatch):
    from algobench.formal_calibration_quantiles import WeightedSupportRun, merge_equal_dates, merge_equal_stock_days

    library = os.environ.get("SIRUI_TEST_MERGE_SUPPORT_LIBRARY")
    function = native.bind_merge_support(Path(library)) if library else native.merge_support_function()
    if function is None:
        pytest.skip("requires a compiled calibration merge support library")
    monkeypatch.setattr(native, "merge_support_function", lambda: function)
    random = np.random.default_rng(190983)
    for count in (2, 7, 601):
        runs = []
        for i in range(count):
            values = np.unique(random.integers(0, 127, 100)).astype(np.float64)
            if i % 2 and values[0] == 0:
                values[0] = -0.
            weights = np.exp2(random.uniform(-900., 1., len(values)))
            runs.append(WeightedSupportRun(values, weights, len(values)))
        expected = _rle(np.concatenate([r.values for r in runs]),
                        np.concatenate([r.weights / (r.total_weight * count) for r in runs]),
                        sum(r.eligible_observations for r in runs))
        for merge in (merge_equal_stock_days, merge_equal_dates):
            actual = merge([WeightedSupportRun.empty(), *runs])
            assert expected.eligible_observations == actual.eligible_observations
            for field in ("values", "weights"):
                np.testing.assert_array_equal(getattr(actual, field).view(np.uint64),
                                              getattr(expected, field).view(np.uint64))
