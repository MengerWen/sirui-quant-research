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


def test_support_discovery_selects_its_source_hash_alongside_previous_builds(tmp_path, monkeypatch):
    import hashlib
    import json
    root = tmp_path / "因子/algobench/native"
    root.mkdir(parents=True)
    component = "calibration-merge-support"
    source = root / "calibration_merge_support.cpp"
    source.write_bytes(b"current kernel")
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    builds = tmp_path / ".local-output/native"
    old = builds / component
    old.mkdir(parents=True)
    (old / "BUILD.json").write_text("{}", encoding="utf-8")
    current = builds / (component + "-" + sha[:16])
    current.mkdir()
    lib = current / "libalgobench_calibration_merge_support.so"
    lib.write_bytes(b"library identity")
    manifest = dict(schema_version=component+"-native-v1", abi=1, flags=list(native.FROZEN_FLAGS),
                    compiler_version="test", source_sha256=sha, library=lib.name,
                    library_sha256=hashlib.sha256(lib.read_bytes()).hexdigest())
    (current / "BUILD.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(native, "NATIVE", root)
    monkeypatch.delenv("SIRUI_MERGE_SUPPORT_BUILD", raising=False)
    monkeypatch.setenv("SIRUI_CALIBRATION_SUPPORT_ENGINE", "native")
    try:
        native.verified_build.cache_clear()
        assert native.verified_build(component)[0] == lib
        monkeypatch.setenv("SIRUI_MERGE_SUPPORT_BUILD", str(old / "BUILD.json"))
        native.verified_build.cache_clear()
        with pytest.raises(ValueError):
            native.verified_build(component)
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


@pytest.mark.parametrize("run_count", [1, 2, 9])
def test_native_quantiles_keep_normalized_cdf_boundaries_and_signed_zero(monkeypatch, run_count):
    from algobench import formal_calibration_quantiles as q
    library = os.environ.get("SIRUI_TEST_MERGE_SUPPORT_LIBRARY")
    fn = native.bind_support_quantiles(Path(library)) if library else native.support_quantile_function()
    if fn is None:
        pytest.skip("requires the calibration merge support library")
    rng = np.random.default_rng(10490)
    values = np.r_[-0., np.arange(1, 2049)]
    runs = [q.WeightedSupportRun(values + i if i else values,
                np.exp2(rng.integers(-40, 10, len(values))).astype(float), len(values)) for i in range(run_count)]
    reference = q._merge_equal(runs)
    cdf = np.empty_like(reference.weights)
    q._compensated_cumulative(reference.weights, cdf)
    cuts = np.clip(cdf[::73] / reference.total_weight, 0., 1.)
    probabilities = np.clip(np.r_[1., cuts[::-1], np.nextafter(cuts, 0), np.nextafter(cuts, 1), 0., .5], 0., 1.)
    monkeypatch.setattr(native, "support_quantile_function", lambda: None)
    expected = q.right_continuous_quantiles(runs, probabilities)
    monkeypatch.setattr(native, "support_quantile_function", lambda: fn)
    actual = q.right_continuous_quantiles(runs, probabilities)
    np.testing.assert_array_equal(np.array(list(actual.values())).view(np.uint64),
                                  np.array(list(expected.values())).view(np.uint64))
    for mode in (None, fn):
        monkeypatch.setattr(native, "support_quantile_function", lambda: mode)
        with pytest.raises(ValueError):
            extreme = q.WeightedSupportRun(np.array([0., 1.]), np.array([np.nextafter(0., 1.), 1e308]), 2)
            q.right_continuous_quantiles((extreme,), [.5])
        with pytest.raises(OverflowError):
            overflowing = q.WeightedSupportRun(np.array([0., 1.]), np.array([1e308, 1e308]), 2)
            q.right_continuous_quantiles((overflowing,), [.5])
