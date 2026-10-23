"""事件规范化的稳定排序、类型及调用者所有权约定。"""

import numpy as np
import pandas as pd
import pytest

from algobench.paths import ensure_reuse_paths

ensure_reuse_paths()
from lowlat.events import standardize_events
from lowlat.events import _vendor_side_for_events


@pytest.mark.parametrize("storage", ["python", "pyarrow", "object"])
@pytest.mark.parametrize("shuffled", [False, True])
def test_dictionary_normalization_keeps_rows_types_and_stable_ties(storage, shuffled, monkeypatch):
    count = 2400
    dtype = object if storage == 'object' else pd.StringDtype(storage=storage)
    frame = pd.DataFrame({
        "channel_no": np.repeat([10, 20], count // 2),
        "seq": np.tile(np.arange(count // 4).repeat(2), 2),
        "ts": pd.date_range("2026-01-13 09:30", periods=count, freq="ms"),
        "etype": pd.Series(["order"] * count, dtype=dtype),
        "code": pd.Series([" 000001.sz ", "300001.XSHE"] * (count // 2), dtype=dtype),
        "side": pd.Series(["b", "s"] * (count // 2), dtype=dtype),
        "ord_type": pd.Series(["limit", "market"] * (count // 2), dtype=dtype),
        "price_tick": np.ones(count, dtype=np.int64),
        "qty": np.ones(count, dtype=np.int64),
        "order_id": np.arange(count, dtype=np.int64),
        "bid_id": np.zeros(count, dtype=np.int64),
        "ask_id": np.zeros(count, dtype=np.int64),
    })
    if shuffled:
        frame = frame.sample(frac=1, random_state=37)
    source = frame.copy(deep=True)
    # Small independent partitions establish the same public conversion rules.
    expected = pd.concat([standardize_events(frame.iloc[start:start + 400])
        for start in range(0, count, 400)], ignore_index=True)
    expected = expected.sort_values(["channel_no", "seq"], kind="stable").reset_index(drop=True)
    expected["event_pos"] = np.arange(count)
    from lowlat import events as module
    original = module.normalize_code
    calls = []
    def counted(value):
        calls.append(value)
        return original(value)
    monkeypatch.setattr(module, 'normalize_code', counted)
    result = standardize_events(frame)
    assert len(calls) == 2
    pd.testing.assert_frame_equal(result, expected, check_exact=True)
    pd.testing.assert_frame_equal(frame, source, check_exact=True)
    result.loc[0, "qty"] = 99
    assert frame["qty"].eq(1).all()


def test_object_dictionary_preserves_mixed_keys_missing_values_and_unhashable_strings():
    from lowlat.events import _normalize_string_dictionary, normalize_code
    values = pd.Series([1, True, None, np.nan, pd.NA, b'b', ['s'], ' 000001.sz '] * 200, dtype=object)
    expected = values.map(normalize_code)
    result = _normalize_string_dictionary(values, lambda series: series.map(normalize_code))
    pd.testing.assert_series_equal(result, expected, check_exact=True)


def test_standardization_handles_nullable_numbers_missing_strings_and_unsorted_channels():
    frame = pd.DataFrame({
        "channel_no": [2, 1, 1], "seq": [1, 4, 2],
        "ts": ["2026-01-13 09:30:00"] * 3, "etype": ["order"] * 3,
        "code": [None, "000002.sz", 300001], "side": [None, "s", "b"],
        "ord_type": [None, "limit", "market"], "price_tick": ["bad", "10", "20"],
        "qty": pd.array([1, None, 2], dtype="Int64"),
        "order_id": [1, 2, 3], "bid_id": [0, 0, 0], "ask_id": [0, 0, 0],
    }, index=[4, 5, 6])
    result = standardize_events(frame)
    assert result["order_id"].tolist() == [3, 2, 1]
    assert result["qty"].tolist() == [2, 0, 1]
    assert result["price_tick"].tolist() == [20, 10, 0]
    assert result["side"].tolist() == ["B", "S", ""]
    assert result["ord_type"].tolist() == ["M", "L", ""]
    assert result["code"].tolist() == ["300001", "000002", "NONE"]
    assert all(result[name].dtype == np.dtype("int64") for name in
        ("channel_no", "seq", "qty", "price_tick", "order_id", "bid_id", "ask_id"))


def test_vendor_annotation_uses_normalized_partition_keys_and_preserves_missing_values():
    events = pd.DataFrame({"evtype": ["order", "trade", "trade", "trade", "cancel"],
        "code": ["000001", "000001.SZ", "000002", "000001", "000001"],
        "channel_no": [1, 1, 1, 2, 1], "seq": [1, 2, 2, 2, 3]}, index=[9, 8, 7, 6, 5])
    source = pd.DataFrame({"code": [b"000001.sz", "000002", "000001"],
        "channel_no": [1, 1, 1], "seq": [2, 2, 99], "side": [b"s", None, "B"]})
    result = _vendor_side_for_events(events, source, event_kind="trade")
    expected = pd.Series([pd.NA, b"s", None, pd.NA, pd.NA], index=events.index, dtype=object)
    pd.testing.assert_series_equal(result, expected)
    duplicate = pd.concat([source, source.iloc[[0]].assign(code="000001.XSHE")])
    with pytest.raises(ValueError, match="duplicate trade vendor-side key"):
        _vendor_side_for_events(events.iloc[:0], duplicate, event_kind="trade")
    empty = _vendor_side_for_events(events, source.iloc[:0], event_kind="trade")
    assert empty.isna().all() and empty.dtype == object
