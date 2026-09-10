from __future__ import annotations

import pandas as pd
import json
import numpy as np
import pytest

from algobench.formal_exactness import (
    frame_exactness_identity,
    identities_sha256,
)


@pytest.mark.parametrize("value", [[], (), np.array([], dtype=np.int64), np.empty((2, 0)),
    np.array([], dtype=object), np.array([], dtype="datetime64[ns]"), [1], np.array([1])])
def test_cached_empty_evidence_preserves_canonical_type_shape_and_dtype(value):
    from algobench.formal_exactness import _canonical_cell, _canonical_value
    expected = json.dumps(_canonical_value(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert _canonical_cell(value) == expected


def test_frame_exactness_identity_is_stable_and_detects_value_null_changes():
    first = pd.DataFrame(
        {
            "order_id": pd.Series([1, 2], dtype="int64"),
            "score": [1.0, float("nan")],
            "evidence": [
                {"seq": 3, "ids": [7, 8]},
                {"seq": 4, "ids": []},
            ],
        }
    )
    same = first.copy(deep=True)
    changed = first.copy(deep=True)
    changed.at[0, "score"] = 1.0000000000000002
    filled = first.copy(deep=True)
    filled.at[1, "score"] = 0.0

    identity = frame_exactness_identity(first)
    assert identity == frame_exactness_identity(same)
    assert (
        identity["values_sha256"]
        != frame_exactness_identity(changed)["values_sha256"]
    )
    assert (
        identity["null_mask_sha256"]
        != frame_exactness_identity(filled)["null_mask_sha256"]
    )
    assert identities_sha256({"frame": identity}) == identities_sha256(
        {"frame": frame_exactness_identity(same)}
    )


@pytest.mark.parametrize("dtype", ["int64", ">i8", "uint64", "int32", "bool", "float64", object])
def test_compact_integer_evidence_preserves_exact_values_shape_and_byte_order(dtype):
    from algobench.formal_exactness import _canonical_cell, _canonical_value
    arrays = [np.array([0, 1, 2, 3], dtype=dtype), np.array([[0, 1], [2, 3]], dtype=dtype),
        np.array([0, 1, 2, 3], dtype=dtype)[::2], np.array(1, dtype=dtype)]
    if dtype == "uint64":
        arrays.append(np.array([2**64-1], dtype=dtype))
    for value in arrays:
        expected = json.dumps(_canonical_value(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        assert _canonical_cell(value) == expected
        value.flat[0] = 1
        assert _canonical_cell(value) == json.dumps(_canonical_value(value), ensure_ascii=False,
            sort_keys=True, separators=(",", ":"))


def test_repeated_string_encoding_preserves_v1_identity(monkeypatch):
    from algobench import formal_exactness as exactness
    values = ["B", "S", "", "中文", '"\\\n', None, pd.NA,
        np.str_("B"), {"ids": [1, 2], "side": "B"}, ("B", 1)] * 30
    frame = pd.DataFrame({"objects": values,
        "strings": pd.Series(["B", "S", pd.NA] * 100, dtype="string")})
    actual = exactness.frame_exactness_identity(frame)
    monkeypatch.setattr(exactness, "_canonical_cell", lambda value: json.dumps(
        exactness._canonical_value(value), ensure_ascii=False, sort_keys=True,
        separators=(",", ":")))
    assert actual == exactness.frame_exactness_identity(frame)
    assert exactness._canonical_string.cache_info().currsize <= 1024


@pytest.mark.parametrize("dtype", ["float16", "float32", "float64", ">f8"])
def test_depth_array_cache_preserves_v1_float_bits_and_mutable_snapshots(dtype, monkeypatch):
    from algobench import formal_exactness as exactness
    values = np.array([0., -0., np.nan, np.inf, -np.inf, 1., -3.5, .01, 99., 2.], dtype=dtype)
    arrays = [values.copy(), values.reshape(2, 5), values[::-1], values[::2],
        np.array(np.nextafter(np.float64(0), np.float64(1)), dtype=dtype)]
    frame = pd.DataFrame({"depth": arrays * 20})
    actual = exactness.frame_exactness_identity(frame)
    with monkeypatch.context() as context:
        context.setattr(exactness, "_canonical_cell", lambda value: json.dumps(
            exactness._canonical_value(value), ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        assert exactness.frame_exactness_identity(frame) == actual
    arrays[0][0] = 7.
    assert exactness.frame_exactness_identity(frame) != actual
    assert exactness._canonical_small_numeric_array.cache_info().currsize <= 32768


@pytest.mark.parametrize("dtype", [object, "string", "str"])
@pytest.mark.parametrize("values", [["B", "S", "B", "中文"],
    ["B", None, "S", pd.NA], ["B", None, pd.NA, float("nan"), "S"],
    [np.str_("B"), "B", np.str_("S"), "S"]])
def test_dictionary_string_normalization_preserves_original_frame_hash(monkeypatch, dtype, values):
    from algobench import formal_exactness as exactness
    frame = pd.DataFrame({"values": pd.Series(values * 40, dtype=dtype)})
    actual = exactness.frame_exactness_identity(frame)
    monkeypatch.setattr(exactness, "_hashable_series", lambda series: series.map(exactness._canonical_cell))
    assert actual == exactness.frame_exactness_identity(frame)
