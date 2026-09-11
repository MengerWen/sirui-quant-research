import numpy as np
import pandas as pd
import pytest

from algobench.formal_datetime import to_datetime


@pytest.mark.parametrize("kind", ["series", "index", "array"])
@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])
def test_native_datetime_conversion_preserves_values_units_and_index(kind, unit):
    raw = np.array(["2026-01-13T09:30:00.123456789", "NaT", "2026-01-13T09:30:00.123456789"], dtype="datetime64["+unit+"]")
    values = pd.Series(raw, index=[3, 1, 7], name="ts") if kind == "series" else pd.DatetimeIndex(raw, name="ts") if kind == "index" else raw
    expected = pd.to_datetime(values, errors="coerce")
    actual = to_datetime(values, errors="coerce")
    if kind == "series":
        pd.testing.assert_series_equal(actual, expected, check_exact=True)
    else:
        pd.testing.assert_index_equal(actual, expected, exact=True)


@pytest.mark.parametrize("zone", ["Asia/Shanghai", "America/New_York", "UTC"])
@pytest.mark.parametrize("utc", [True, False])
def test_timezone_metadata_and_wall_time_are_preserved(zone, utc):
    values = pd.Series(pd.date_range("2026-03-08", periods=600, freq="min", tz=zone), name="ts")
    values.iloc[17] = pd.NaT
    pd.testing.assert_series_equal(to_datetime(values, utc=utc), pd.to_datetime(values, utc=utc))


@pytest.mark.parametrize("values,kwargs", [
    (["2026-01-13", "bad", None], {"errors":"coerce"}),
    ([0, 1, 1000000], {"unit":"ms"}),
    (pd.Series(["2026-01-13"] * 600), {}),
    (pd.Series([], dtype="datetime64[ns]"), {}),
    (pd.Timestamp("2026-01-13"), {}),
    (pd.Series([pd.Timestamp("2026-01-13")] * 600), {"cache":True}),
])
def test_generic_inputs_and_explicit_cache_options_keep_pandas_contract(values, kwargs):
    actual, expected = to_datetime(values, **kwargs), pd.to_datetime(values, **kwargs)
    if isinstance(expected, pd.Series):
        pd.testing.assert_series_equal(actual, expected)
    elif isinstance(expected, pd.Index):
        pd.testing.assert_index_equal(actual, expected)
    else:
        assert actual == expected


def test_native_columns_skip_parser_cache_scanning(monkeypatch):
    from pandas.core.tools import datetimes
    def unexpected_cache(*args, **kwargs):
        raise AssertionError("native datetime column scanned for string cache")
    monkeypatch.setattr(datetimes, "should_cache", unexpected_cache)
    values = pd.Series(pd.date_range("2026-01-13", periods=10000, freq="ms"))
    pd.testing.assert_series_equal(to_datetime(values), values)
