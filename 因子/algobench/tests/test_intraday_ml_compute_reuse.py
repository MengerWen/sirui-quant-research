from __future__ import annotations

from datetime import date, timedelta
import hashlib
from pathlib import Path

import numpy as np

from algobench.ml.contracts import logical_hash
from algobench.ml.development import DevelopmentDataset, DevelopmentDay
from algobench.ml import development as development_module
from algobench.ml.linear_models import fit_weighted_ridge
from algobench.ml.weights import HALF_LIVES, WeightResult, date_balanced_decay_weights


def _old_date_balanced_decay_weights(
    row_dates: tuple[date, ...], eligible: np.ndarray, *, half_life: int,
) -> WeightResult:
    dates = tuple(row_dates)
    mask = np.asarray(tuple(eligible), dtype=bool)
    eligible_dates = tuple(sorted(set(
        day for day, ok in zip(dates, mask, strict=True) if ok
    )))
    age_by_date = {
        day: len(eligible_dates) - 1 - index
        for index, day in enumerate(eligible_dates)
    }
    count_by_date = {
        day: sum(
            ok and current == day
            for current, ok in zip(dates, mask, strict=True)
        )
        for day in eligible_dates
    }
    raw = np.zeros(mask.size, dtype=np.float64)
    ages = np.full(mask.size, -1, dtype=np.int64)
    for index, (day, ok) in enumerate(zip(dates, mask, strict=True)):
        if ok:
            ages[index] = age_by_date[day]
            raw[index] = 2.0 ** (-ages[index] / half_life) / count_by_date[day]
    normalization_mean = float(raw[mask].mean())
    values = np.zeros_like(raw)
    values[mask] = raw[mask] / normalization_mean
    return WeightResult(values, raw, ages, dates, half_life, normalization_mean)


def _array_hash(values: np.ndarray) -> str:
    array = np.ascontiguousarray(values)
    digest = hashlib.sha256()
    digest.update(array.dtype.str.encode("ascii"))
    digest.update(str(array.shape).encode("ascii"))
    digest.update(array.view(np.uint8))
    return digest.hexdigest()


def _weight_logical_hash(result: WeightResult) -> str:
    return logical_hash({
        "values": _array_hash(result.values),
        "raw_values": _array_hash(result.raw_values),
        "ages": _array_hash(result.ages),
        "row_dates": [item.isoformat() for item in result.row_dates],
        "half_life": result.half_life,
        "normalization_mean_hex": result.normalization_mean.hex(),
    })


def test_vectorized_weights_are_bitwise_identical_to_frozen_reference() -> None:
    days = tuple(date(2025, 1, 2) + timedelta(days=index) for index in range(37))
    dates = tuple(day for index, day in enumerate(days) for _ in range(1 + index % 11))
    eligible = np.asarray([
        (index % 7 != 0) and (day != days[5])
        for index, day in enumerate(dates)
    ], dtype=bool)
    rng = np.random.default_rng(20260812)
    x = rng.standard_normal((len(dates), 7))
    y = rng.standard_normal(len(dates))
    prediction_x = rng.standard_normal((31, 7))
    for half_life in HALF_LIVES:
        old = _old_date_balanced_decay_weights(dates, eligible, half_life=half_life)
        new = date_balanced_decay_weights(dates, eligible, half_life=half_life)
        assert _weight_logical_hash(new) == _weight_logical_hash(old)
        assert np.array_equal(new.ages, old.ages)
        assert np.array_equal(new.raw_values, old.raw_values)
        assert new.normalization_mean == old.normalization_mean
        assert np.array_equal(new.values, old.values)
        old_fit = fit_weighted_ridge(
            x[eligible], y[eligible], old.values[eligible], normalized_lambda=1.0,
        )
        new_fit = fit_weighted_ridge(
            x[eligible], y[eligible], new.values[eligible], normalized_lambda=1.0,
        )
        assert np.array_equal(new_fit.coefficient, old_fit.coefficient)
        assert new_fit.intercept == old_fit.intercept
        assert np.array_equal(new_fit.predict(prediction_x), old_fit.predict(prediction_x))


def test_process_shared_weight_cache_computes_each_fold_half_life_once(
    tmp_path: Path, monkeypatch,
) -> None:
    dates = ("2025-01-02", "2025-01-03")
    key = logical_hash(list(dates))
    arrays = (
        np.arange(24, dtype=np.float64).reshape(6, 4),
        np.linspace(-1.0, 1.0, 6),
        np.asarray([date(2025, 1, 2)] * 3 + [date(2025, 1, 3)] * 3, dtype=object),
    )
    calls = 0
    original = development_module.date_balanced_decay_weights

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(development_module, "date_balanced_decay_weights", counted)
    outputs = []
    for _ in range(2):
        dataset = DevelopmentDataset(
            {"feature_ids": [f"f{i}" for i in range(4)]}, tmp_path, tmp_path,
            shared_weight_cache_root=tmp_path / "weights",
        )
        dataset._fit_array_cache[key] = arrays
        outputs.append(np.asarray(dataset.fit_data(dates, 40)[2]))
    assert calls == 1
    assert np.array_equal(outputs[0], outputs[1])
    assert len(list((tmp_path / "weights").glob("*.npy"))) == 1


def test_process_shared_fit_array_cache_assembles_once_and_loads_exact_memmaps(
    tmp_path: Path, monkeypatch,
) -> None:
    dates = ("2025-01-02", "2025-01-03")
    arrays = (
        np.arange(24, dtype=np.float64).reshape(6, 4),
        np.linspace(-1.0, 1.0, 6),
        np.asarray([date(2025, 1, 2)] * 3 + [date(2025, 1, 3)] * 3, dtype=object),
    )
    calls = 0

    def assemble(self, values):
        nonlocal calls
        calls += 1
        return arrays

    monkeypatch.setattr(DevelopmentDataset, "_assemble_fit_arrays", assemble)
    outputs = []
    for _ in range(2):
        dataset = DevelopmentDataset(
            {"feature_ids": [f"f{i}" for i in range(4)]}, tmp_path, tmp_path,
            shared_fit_cache_root=tmp_path / "fit_arrays",
        )
        outputs.append(dataset.fit_data(dates, 40)[:3])
    assert calls == 1
    for left, right in zip(outputs[0], outputs[1], strict=True):
        assert np.array_equal(left, right)


def test_development_dataset_releases_reloadable_worker_dispatch_caches(
    tmp_path: Path, monkeypatch,
) -> None:
    dates = ("2025-01-02", "2025-01-03")
    arrays = (
        np.arange(24, dtype=np.float64).reshape(6, 4),
        np.linspace(-1.0, 1.0, 6),
        np.asarray(
            [date(2025, 1, 2)] * 3 + [date(2025, 1, 3)] * 3,
            dtype=object,
        ),
    )

    monkeypatch.setattr(
        DevelopmentDataset, "_assemble_fit_arrays",
        lambda self, values: arrays,
    )
    dataset = DevelopmentDataset(
        {"feature_ids": [f"f{i}" for i in range(4)]}, tmp_path, tmp_path,
        shared_weight_cache_root=tmp_path / "weights",
        shared_fit_cache_root=tmp_path / "fit_arrays",
    )
    loaded = dataset.fit_data(dates, 40)
    dataset._cache["reloadable"] = object()  # type: ignore[assignment]
    del loaded

    record = dataset.release_cached_arrays(
        clear_days=True, drop_file_cache=True,
    )

    assert record["released_fit_cache_entries"] == 1
    assert record["released_weight_cache_entries"] == 1
    assert record["released_day_cache_entries"] == 1
    assert record["released_mmap_count"] >= 3
    assert record["dropped_file_cache_path_count"] >= 3
    assert not dataset._fit_array_cache
    assert not dataset._weight_cache
    assert not dataset._cache


def _cached_dataset() -> tuple[DevelopmentDataset, tuple[str, ...]]:
    values = tuple((date(2025, 1, 2) + timedelta(days=index)).isoformat() for index in range(4))
    dataset = DevelopmentDataset(
        {"feature_ids": [f"f{index}" for index in range(127)]}, Path("unused-x"), Path("unused-y"),
    )
    for day_index, value in enumerate(values):
        rows = 3 + day_index
        features = np.arange(rows * 127, dtype=np.float64).reshape(rows, 127) + day_index
        target = np.linspace(-1.0, 1.0, rows) + day_index
        mask = np.ones(rows, dtype=bool)
        dataset._cache[value] = DevelopmentDay(
            value=value,
            codes=np.asarray([f"c{index}" for index in range(rows)]),
            features=features,
            target=target,
            raw_return=target.copy(),
            prediction_mask=mask.copy(),
            evaluation_mask=mask.copy(),
            data_valid=True,
            alpha_feature_valid_count=np.full(rows, 127, dtype=np.int16),
        )
    return dataset, values


def test_development_weight_cache_is_fold_and_half_life_scoped() -> None:
    dataset, values = _cached_dataset()
    first = dataset.fit_data(values, 120)
    repeated = dataset.fit_data(values, 120)
    other_half_life = dataset.fit_data(values, 60)
    other_fold = dataset.fit_data(values[:-1], 120)
    assert len(dataset._weight_cache) == 3
    assert repeated[2] is first[2]
    assert other_half_life[2] is not first[2]
    assert other_fold[2] is not first[2]
    assert not first[2].flags.writeable
    assert np.array_equal(repeated[2], first[2])


def test_development_fit_array_cache_is_exact_read_only_lru_two() -> None:
    dataset, values = _cached_dataset()
    first = dataset.fit_data(values, 120)
    expected_x = np.vstack([
        dataset.day(value).features[dataset.day(value).evaluation_mask]
        for value in values
    ])
    expected_y = np.concatenate([
        dataset.day(value).target[dataset.day(value).evaluation_mask]
        for value in values
    ])
    expected_dates = np.asarray([
        date.fromisoformat(value)
        for value in values
        for _ in range(int(dataset.day(value).evaluation_mask.sum()))
    ], dtype=object)
    assert np.array_equal(first[0], expected_x)
    assert np.array_equal(first[1], expected_y)
    assert np.array_equal(first[3], expected_dates)
    expected_fit = fit_weighted_ridge(
        expected_x, expected_y, first[2], normalized_lambda=1.0,
    )
    cached_fit = fit_weighted_ridge(
        first[0], first[1], first[2], normalized_lambda=1.0,
    )
    assert np.array_equal(cached_fit.coefficient, expected_fit.coefficient)
    assert cached_fit.intercept == expected_fit.intercept
    other_h = dataset.fit_data(values, 60)
    assert other_h[0] is first[0]
    assert other_h[1] is first[1]
    assert other_h[3] is first[3]
    assert all(not item.flags.writeable for item in (first[0], first[1], first[3]))
    second = dataset.fit_data(values[:-1], 120)
    # Touch the first key, making the second key least-recently-used.
    assert dataset.fit_data(values, 40)[0] is first[0]
    third = dataset.fit_data(values[1:], 120)
    assert len(dataset._fit_array_cache) == 2
    first_key = logical_hash(list(values))
    second_key = logical_hash(list(values[:-1]))
    third_key = logical_hash(list(values[1:]))
    assert tuple(dataset._fit_array_cache) == (first_key, third_key)
    assert second_key not in dataset._fit_array_cache
    rebuilt_second = dataset.fit_data(values[:-1], 120)
    assert rebuilt_second[0] is not second[0]
    assert np.array_equal(rebuilt_second[0], second[0])
    assert np.array_equal(rebuilt_second[1], second[1])
    assert np.array_equal(rebuilt_second[3], second[3])
