import os
from pathlib import Path

import numpy as np
import pytest

from algobench.formal_calibration_quantiles import _rle, reduce_stock_day
from algobench import formal_stock_support_native as native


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
