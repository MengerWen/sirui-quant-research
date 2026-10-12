import numpy as np
import pandas as pd
import pytest

from algobench.formal_exactness import _canonical_cell
from algobench.formal_numeric_cell_hash import (
    _hash_bytes, int64_ragged_array_hashes, prepare_numeric_cell_hash_kernel, numeric_sequence_hashes,
)


@pytest.mark.parametrize("size", [0, 1, 7, 8, 9, 15, 16, 17, 31, 32, 255, 256, 257, 10000])
def test_byte_hash_matches_installed_pandas(size):
    token = bytes((index * 117 + 13) % 256 for index in range(size))
    expected = pd.util.hash_array(np.array([token], dtype=object))[0]
    actual = _hash_bytes(np.frombuffer(token, dtype=np.uint8), size)
    assert actual == expected


@pytest.mark.parametrize("strided", [False, True])
def test_complete_ragged_array_identity_matches_canonical_cells(strided):
    rng = np.random.default_rng(4621)
    counts = rng.integers(0, 71, 600, dtype=np.int64)
    counts[:7] = [0, 1, 2, 20, 21, 100, 10000]
    offsets = np.r_[np.int64(0), np.cumsum(counts)]
    values = rng.integers(-(2**63), 2**63 - 1, int(offsets[-1]), dtype=np.int64)
    values[:8] = [0, -1, 1, -10, 10, -(2**63), 2**63 - 1, 2**54 + 1]
    selected = rng.integers(0, len(counts), 1900, dtype=np.int64)
    selected[:7] = np.arange(7)
    if strided:
        def expand(array):
            storage = np.zeros(len(array) * 2, dtype=array.dtype)
            storage[::2] = array
            return storage[::2]
        values, offsets, selected = map(expand, (values, offsets, selected))
    before = [array.copy() for array in (values, offsets, selected)]
    for array in (values, offsets, selected):
        array.flags.writeable = False
    expected = pd.util.hash_array(np.array([
        _canonical_cell(values[offsets[i]:offsets[i + 1]]) for i in selected], dtype=object))
    assert prepare_numeric_cell_hash_kernel()
    actual = int64_ragged_array_hashes(values, offsets, selected)
    np.testing.assert_array_equal(actual, expected)
    assert not actual.flags.writeable
    for array, original in zip((values, offsets, selected), before, strict=True):
        np.testing.assert_array_equal(array, original)


def test_empty_selection_and_empty_arrays_keep_array_type_identity():
    values = np.empty(0, dtype=np.int64)
    actual = int64_ragged_array_hashes(values, np.zeros(6, dtype=np.int64), np.arange(5))
    expected = pd.util.hash_array(np.full(5, _canonical_cell(values), dtype=object))
    np.testing.assert_array_equal(actual, expected)
    assert len(int64_ragged_array_hashes(values, np.zeros(1, dtype=np.int32), np.empty(0, dtype=np.int64))) == 0


@pytest.mark.parametrize("offsets, selected", [([1, 1], [0]), ([0, 2], [0]),
    ([0, 1, 0, 1], [0]), ([0, 1], [-1]), ([0, 1], [1]), ([], [])])
def test_invalid_ragged_axes_are_rejected(offsets, selected):
    with pytest.raises(ValueError, match="offsets or selected"):
        int64_ragged_array_hashes(np.array([1], dtype=np.int64),
            np.array(offsets, dtype=np.int64), np.array(selected, dtype=np.int64))


def test_response_trigger_hashes_preserve_duplicate_event_order_and_full_identity(monkeypatch):
    from types import SimpleNamespace
    import pyarrow as pa
    import algobench.formal_response_audit as audit
    from algobench.formal_exactness import table_exactness_identities
    rng = np.random.default_rng(472)
    offsets = np.r_[0, np.cumsum(rng.integers(0, 35, 120))].astype(np.int64)
    values = rng.integers(-(2**63), 2**63 - 1, offsets[-1], dtype=np.int64)
    events = SimpleNamespace(trigger_offsets=offsets, trigger_values=values)
    selected = rng.integers(0, 120, 2000, dtype=np.int64)
    actual = audit._gather_trigger_hashes(events, selected)
    with monkeypatch.context() as patch:
        patch.setattr(audit, "int64_ragged_array_hashes", lambda *args: None)
        expected = audit._gather_trigger_hashes(events, selected)
    np.testing.assert_array_equal(actual, expected)
    triggers = pa.ListArray.from_arrays(pa.array(offsets, type=pa.int32()), pa.array(values)).take(pa.array(selected))
    table = pa.table({"trigger_order_ids": triggers})
    _, reference = table_exactness_identities(table, {"complete": ("trigger_order_ids",)})
    _, observed = table_exactness_identities(table, {"complete": ("trigger_order_ids",)}, column_hashes={"trigger_order_ids": actual})
    assert observed == reference


@pytest.mark.parametrize("floats", [False, True])
def test_numeric_sequences_preserve_ieee_bits_and_padding(floats):
    rng = np.random.default_rng(5782)
    bits = rng.integers(-(2**63), 2**63 - 1, (2300, 22), dtype=np.int64)
    if floats:
        bits[:2048, 0] = np.arange(2048, dtype=np.int64) << 52
        bits[:2048, 1] = bits[:2048, 0] | np.int64(-(2**63))
    values = bits.view(np.float64) if floats else bits
    lengths = rng.integers(0, 23, len(bits), dtype=np.int64)
    lengths[:2048] = 2
    expected = pd.util.hash_array(np.array([
        _canonical_cell(row[:count].tolist()) for row, count in zip(values, lengths, strict=True)], dtype=object))
    values.flags.writeable = lengths.flags.writeable = False
    actual = numeric_sequence_hashes(values, lengths)
    assert actual is not None
    np.testing.assert_array_equal(actual, expected)
    assert not actual.flags.writeable


@pytest.mark.parametrize("floats", [False, True])
def test_complete_depth_column_hashes_match_generic_cell_encoding(floats):
    from algobench.formal_exactness import numeric_sequence_column_hashes
    rng = np.random.default_rng(12498)
    bits = rng.integers(-(2**63), 2**63 - 1, (103, 20), dtype=np.int64)
    dictionary = bits.view(np.float64) if floats else bits
    values = dictionary[np.arange(32799) % len(dictionary)]
    lengths = rng.integers(0, 21, len(values), dtype=np.int64)
    actual = numeric_sequence_column_hashes(values, lengths)
    expected = pd.util.hash_array(np.array([
        _canonical_cell(row[:count].tolist()) for row, count in zip(values, lengths, strict=True)], dtype=object))
    np.testing.assert_array_equal(actual, expected)


def test_zero_width_depth_and_invalid_prefix_lengths():
    values = np.empty((7, 0), dtype=np.float64)
    expected = pd.util.hash_array(np.full(7, _canonical_cell([]), dtype=object))
    np.testing.assert_array_equal(numeric_sequence_hashes(values, np.zeros(7, dtype=np.int64)), expected)
    with pytest.raises(ValueError, match="valid lengths"):
        numeric_sequence_hashes(values, np.ones(7, dtype=np.int64))


def test_persisted_integer_array_columns_keep_v1_identity_across_blocks(monkeypatch):
    import algobench.formal_exactness as exact
    rng = np.random.default_rng(92781)
    values = [np.empty(0, dtype=np.int64), np.array([-(2**63), 2**63-1, 2**53+1], dtype=np.int64),
              rng.integers(-(2**63), 2**63-1, 10000, dtype=np.int64),
              np.arange(34, dtype=np.int64)[::2]]
    frame = pd.DataFrame({"triggers": pd.Series(values + [values[i % 2] for i in range(32795)], dtype=object),
                          "score": np.linspace(0., 1., 32799)})
    before = [value.copy() for value in values]
    projections = {"all": tuple(frame.columns), "array": ("triggers",)}
    positions = {"array": np.arange(0, len(frame), 3)}
    observed = exact.frame_exactness_identities(frame, projections, row_positions=positions)
    with monkeypatch.context() as patch:
        patch.setattr(exact, "_int64_array_column_hashes", lambda series: None)
        expected = exact.frame_exactness_identities(frame, projections, row_positions=positions)
    assert observed == expected
    for value, original in zip(values, before):
        np.testing.assert_array_equal(value, original)


@pytest.mark.parametrize("other", [None, [1, 2], np.array([1, 2], dtype=np.int32),
                                  np.array([1, 2], dtype=">i8"), np.array([[1, 2]], dtype=np.int64)])
def test_integer_array_hashes_preserve_mixed_type_fallback(monkeypatch, other):
    import algobench.formal_exactness as exact
    frame = pd.DataFrame({"triggers": pd.Series([np.array([1, 2], dtype=np.int64), other], dtype=object)})
    observed = exact.frame_exactness_identity(frame)
    with monkeypatch.context() as patch:
        patch.setattr(exact, "_int64_array_column_hashes", lambda series: None)
        expected = exact.frame_exactness_identity(frame)
    assert observed == expected


def test_integer_array_hashes_keep_bounded_staging_and_portable_fallback(monkeypatch):
    import algobench.formal_exactness as exact
    import algobench.formal_numeric_cell_hash as native
    frame = pd.DataFrame({"triggers": pd.Series([np.arange(32, dtype=np.int64)] * 3, dtype=object)})
    with monkeypatch.context() as patch:
        patch.setattr(exact, "_int64_array_column_hashes", lambda series: None)
        expected = exact.frame_exactness_identity(frame)
    monkeypatch.setattr(exact, "_OBJECT_ARRAY_HASH_BYTES", 32)
    assert exact.frame_exactness_identity(frame) == expected
    monkeypatch.setattr(native, "prepare_numeric_cell_hash_kernel", lambda: False)
    assert exact.frame_exactness_identity(frame) == expected
