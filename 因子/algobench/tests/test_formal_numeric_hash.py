import numpy as np
import pandas as pd
import pytest
from pandas.core.util.hashing import combine_hash_arrays

from algobench.formal_numeric_hash import ConstantObjectArray, combined_array_hashes, hash_array


@pytest.mark.parametrize("dtype", ["i1", "u1", "i2", "u2", "i4", "u4", "i8", "u8", ">i8", ">u4",
    "f2", "f4", "f8", ">f8", "datetime64[ns]", "datetime64[us]", "timedelta64[ns]", "bool"])
@pytest.mark.parametrize("reverse", [False, True])
def test_numeric_hash_is_bitwise_pandas_hash_for_width_endian_nulls_and_strides(dtype, reverse):
    kind = np.dtype(dtype).kind
    if kind == "f":
        values = np.array([0., -0., 1., -.25, np.nan, np.inf, -np.inf], dtype=dtype)
    elif kind in "Mm":
        values = np.array([0, -1, 1, np.iinfo(np.int64).min, np.iinfo(np.int64).max], dtype="i8").astype(dtype)
    elif kind in "iu":
        limits = np.iinfo(dtype)
        values = np.array([0, 1, limits.min, limits.max], dtype=dtype)
    else:
        values = np.array([0, 1, 2, 255], dtype="u1").view(bool)
    if reverse:
        values = values[::-1]
    before = values.tobytes()
    expected = pd.util.hash_array(values, categorize=True)
    observed = hash_array(values)
    np.testing.assert_array_equal(observed, expected)
    assert values.tobytes() == before


def test_fused_row_hash_preserves_mixed_columns_and_float_nan_payloads():
    floats = np.array([0, 1 << 63, 0x7FF8000000000001, 0x7FF8000000000002], dtype="u8").view("f8")
    columns = [floats, np.array([1, 2, 3, 2**64 - 1], dtype="u8"),
        np.array(["B", "S", None, "B"], dtype=object),
        pd.array([1, None, 2, 3], dtype="Int64"),
        pd.Categorical(["b", "a", None, "a"]),
        pd.array(["x", None, "y", "x"], dtype="string[pyarrow]")]
    expected = combine_hash_arrays((pd.util.hash_array(value, categorize=True) for value in columns), len(columns))
    observed = combined_array_hashes(iter(columns), len(columns))
    np.testing.assert_array_equal(observed, expected)
    np.testing.assert_array_equal(hash_array(floats), pd.util.hash_array(floats))


def test_numeric_hash_fallback_and_empty_columns_preserve_pandas(monkeypatch):
    import algobench.formal_numeric_hash as module
    arrays = [np.array([], dtype="f8"), np.array([], dtype=object)]
    assert combined_array_hashes(iter(arrays), 2).size == 0
    assert combined_array_hashes(iter(()), 0).size == 0
    monkeypatch.setattr(module, "njit", None)
    values = np.array([0., -0., np.nan])
    np.testing.assert_array_equal(module.hash_array(values), pd.util.hash_array(values))
    np.testing.assert_array_equal(module.combined_array_hashes(iter([values]), 1),
        combine_hash_arrays(iter([pd.util.hash_array(values)]), 1))


@pytest.mark.parametrize("count", [0, 5])
@pytest.mark.parametrize("value", ["", "2026-01-13", "盘口", 'quoted"value'])
def test_constant_metadata_hash_matches_complete_object_column(value, count):
    arrays = [np.arange(count, dtype=np.int64), np.full(count, value, dtype=object)]
    expected = combine_hash_arrays((pd.util.hash_array(array) for array in arrays), 2)
    observed = combined_array_hashes(iter([arrays[0], ConstantObjectArray(value, count)]), 2)
    np.testing.assert_array_equal(observed, expected)


@pytest.mark.parametrize("value,dtype", [("abc" * 20, "U60"), (b"abc", "S3"),
    ("盘口", object), (None, object), (np.nan, object), (np.nan, "f8"), (-0., "f8"),
    (2**64 - 1, "u8"), (-1, "i2"), (True, bool), ("NaT", "datetime64[ns]")])
def test_broadcast_column_hashes_match_expanded_dtype_and_values(value, dtype):
    expanded = np.full(19, value, dtype=dtype)
    broadcast = np.broadcast_to(np.asarray(value, dtype=dtype), expanded.shape)
    np.testing.assert_array_equal(hash_array(broadcast), pd.util.hash_array(expanded))
    expected = combine_hash_arrays(iter([pd.util.hash_array(expanded)]), 1)
    np.testing.assert_array_equal(combined_array_hashes(iter([broadcast]), 1), expected)
    assert not broadcast.flags.writeable
