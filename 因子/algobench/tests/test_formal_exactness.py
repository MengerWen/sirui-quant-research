from __future__ import annotations

import pandas as pd
import json
import numpy as np
import pytest

from algobench.formal_exactness import (
    frame_exactness_identity,
    identities_sha256,
)


@pytest.mark.parametrize('subclass', [False, True])
def test_string_dictionary_identity_preserves_scalar_types_and_missing_sentinels(subclass):
    from algobench.formal_exactness import _hashable_series, _canonical_cell
    from algobench.formal_numeric_hash import hash_array
    class CustomText(str):
        pass
    values = ['B', 'S', '', None, np.nan, pd.NA, 'B']
    if subclass:
        values += [np.str_('B'), CustomText('B')]
    series = pd.Series(values * 100, dtype=object)
    expected = hash_array(series.map(_canonical_cell)._values)
    actual = hash_array(_hashable_series(series)._values)
    np.testing.assert_array_equal(actual, expected)


def test_value_identities_preserve_the_source_and_ignore_unrelated_metadata():
    from algobench.formal_exactness import frame_input_identities
    frame = pd.DataFrame(dict(side=['B', None, 'S'], quantity=[0., -0., np.nan]))
    values_only = frame.copy()
    metadata = {'projection': {'quantities': {1: 100, 2: 0}}, 'version': 'v1'}
    frame.attrs = metadata
    before = frame.copy(deep=True)
    assert frame_exactness_identity(frame) == frame_exactness_identity(values_only)
    assert frame_input_identities(frame) == frame_input_identities(values_only)
    pd.testing.assert_frame_equal(frame, before, check_exact=True)
    assert frame.attrs == metadata


def test_contiguous_projections_keep_ordered_values_and_null_bits_across_blocks(monkeypatch):
    from algobench import formal_exactness as exactness

    monkeypatch.setattr(exactness, '_OBJECT_HASH_BLOCK_ROWS', 7)
    frame = pd.DataFrame(dict(side=pd.Series(['B', None, 'S', 'B', pd.NA] * 6, dtype=object),
        quantity=[0., -0., np.nan, 3., float('inf')] * 6))
    positions = {'full': slice(0, len(frame)), 'across': slice(3, 20), 'empty': slice(20, 20)}
    projections = dict.fromkeys(positions, tuple(frame.columns))
    actual = exactness.frame_exactness_identities(frame, projections, row_positions=positions)
    assert actual == {name: exactness.frame_exactness_identity(frame.iloc[selection])
        for name, selection in positions.items()}
    indexed = {name: np.arange(selection.start, selection.stop) for name, selection in positions.items()}
    assert actual == exactness.frame_exactness_identities(frame, projections, row_positions=indexed)


@pytest.mark.parametrize('dtype', ['int64', 'float64'])
@pytest.mark.parametrize('width', [0, 1, 5, 20])
def test_plain_numeric_sequences_use_the_same_v1_cell_hashes(dtype, width):
    from algobench import formal_exactness as exactness
    rng = np.random.default_rng(19)
    values = rng.integers(-7, 8, size=(257, width)).astype(dtype)
    if width:
        if dtype == 'float64':
            values[:7, 0] = [0., -0., np.inf, -np.inf, np.nan, np.nextafter(0., 1.),
                np.array([0x7ff8000000000001], dtype=np.uint64).view(np.float64)[0]]
        else:
            values[:2, 0] = [np.iinfo(np.int64).min, np.iinfo(np.int64).max]
    lengths = rng.integers(0, width+1, size=len(values))
    lengths[:7] = width
    cells = [row[:count].tolist() for row, count in zip(values, lengths)]
    cells[::2] = list(map(tuple, cells[::2]))
    series = pd.Series(cells, dtype=object)
    actual = exactness._plain_numeric_sequence_column_hashes(series)
    expected = exactness.hash_array(series.map(exactness._canonical_cell)._values)
    np.testing.assert_array_equal(actual, expected)
    assert not actual.flags.writeable


@pytest.mark.parametrize('dtype', ['int64', 'float64'])
def test_plain_numeric_sequence_identities_keep_block_boundaries_and_row_projections(monkeypatch, dtype):
    from algobench import formal_exactness as exactness
    size = exactness._OBJECT_HASH_BLOCK_ROWS + 7
    cells = [np.arange(position % 6, dtype=dtype).tolist() for position in range(size)]
    frame = pd.DataFrame({'evidence': cells, 'number': np.arange(size)})
    positions = np.arange(1, size, 13, dtype=np.int64)
    projections = {'full': tuple(frame.columns), 'selected': ('evidence',)}
    actual = exactness.frame_exactness_identities(frame, projections, row_positions={'selected': positions})
    with monkeypatch.context() as patch:
        patch.setattr(exactness, '_plain_numeric_sequence_column_hashes', lambda series: None)
        patch.setattr(exactness, '_hashable_series', lambda series:
            series.map(exactness._canonical_cell) if series.dtype == object else series)
        expected = exactness.frame_exactness_identities(frame, projections, row_positions={'selected': positions})
    assert actual == expected
    frame.evidence.iloc[1].append(7 if dtype == 'int64' else -0.)
    assert exactness.frame_exactness_identity(frame) != actual['full']


def test_nonuniform_numeric_sequence_contracts_keep_the_generic_v1_normalization(monkeypatch):
    from algobench import formal_exactness as exactness
    class Sequence(list):
        pass
    populations = [
        [[1], [2.]], [[1, 2.]], [[np.int64(1)]], [[True]], [['1']], [[2**80]],
        [list(range(21))], [Sequence([1, 2])], [[1], None], [[1], pd.NA], [[1], np.nan]]
    for cells in populations:
        series = pd.Series(cells*3, dtype=object)
        assert exactness._plain_numeric_sequence_column_hashes(series) is None
        frame = pd.DataFrame({'evidence': series})
        actual = exactness.frame_exactness_identity(frame)
        with monkeypatch.context() as patch:
            patch.setattr(exactness, '_plain_numeric_sequence_column_hashes', lambda series: None)
            patch.setattr(exactness, '_hashable_series', lambda series: series.map(exactness._canonical_cell))
            assert exactness.frame_exactness_identity(frame) == actual


@pytest.mark.parametrize("dictionary", [False, True])
@pytest.mark.parametrize("large", [False, True])
def test_native_arrow_strings_preserve_v1_values_nulls_chunks_and_row_projections(dictionary, large):
    import pyarrow as pa
    from algobench.formal_exactness import canonical_table_frame, frame_exactness_identities
    strings = np.asarray([None, "买\n\\\"é", "", "abc", "nan", "\0", "x" * 5000], dtype=object)
    size = 32779
    values = strings[np.arange(size) % len(strings)].tolist()
    dtype = pa.large_string() if large else pa.string()
    pieces = [pa.array(values[:17001], type=dtype), pa.array(values[17001:], type=dtype)]
    if dictionary:
        pieces = [piece.dictionary_encode() for piece in pieces]
    table = pa.table(dict(text=pa.chunked_array(pieces), integer=np.arange(size, dtype=np.int64))).slice(3, size-7)
    reference = pa.table(dict(text=table["text"].cast(dtype), integer=table["integer"])).to_pandas()
    actual = canonical_table_frame(table, arrow_strings=True, use_threads=False)
    assert isinstance(actual.text.dtype, pd.ArrowDtype)
    projections = dict(full=tuple(reference.columns), text=("text",))
    selected = dict(text=np.arange(1, len(actual), 3, dtype=np.int64))
    assert frame_exactness_identities(actual, projections, row_positions=selected) == frame_exactness_identities(
        reference, projections, row_positions=selected)
    assert actual.text.isna().tolist() == reference.text.isna().tolist()


def test_native_string_reader_preserves_declared_pandas_string_and_category_metadata():
    import pyarrow as pa
    from algobench.formal_exactness import canonical_table_frame
    frame = pd.DataFrame(dict(text=pd.array(["买", None, "S"], dtype="string[pyarrow]"),
        category=pd.Categorical(["B", "S", "B"])))
    table = pa.Table.from_pandas(frame, preserve_index=False)
    actual = canonical_table_frame(table, arrow_strings=True)
    pd.testing.assert_frame_equal(actual, table.to_pandas(), check_exact=True)
    assert frame_exactness_identity(actual) == frame_exactness_identity(table.to_pandas())


@pytest.mark.parametrize("infer_string", [False, True])
def test_raw_stock_arrow_identity_preserves_v1_values_and_nulls_across_chunks(infer_string):
    import pyarrow as pa
    from algobench.formal_exactness import raw_stock_arrow_identity

    table = pa.table(dict(
        code=pa.array(["000001"] * 7 + [None, "000001"], type=pa.string()),
        side=pa.array(["B", None, "", "S", "B", None, "S", "B", "S"], type=pa.string()),
        price=pa.array([0., -0., float("nan"), None, 1., 2., 3., None, -2.]),
        seq=pa.array([0, 1, -2, 3, 4, 5, 6, 7, 2**63 - 1], type=pa.int64()),
        channel_no=pa.array([0, 1, -2, 3, 4, 5, 6, 7, 8], type=pa.int32()),
        data_time=pa.array([0, 1, -2, 3, None, 5, 6, 7, 8], type=pa.timestamp("ns")),
    ))
    table = pa.concat_tables([table.slice(0, 4), table.slice(4)]).slice(1)
    with pd.option_context("future.infer_string", infer_string):
        for page in (table, table.slice(0, 6), table.slice(0, 0)):
            reference = page.to_pandas(split_blocks=True, use_threads=False)
            reference["code"] = reference["code"].astype("string")
            expected = frame_exactness_identity(reference)
            assert raw_stock_arrow_identity(page) == expected
            assert raw_stock_arrow_identity(page, stock_code="000001") == expected
            assert raw_stock_arrow_identity(page, stock_code="000002") == expected
    nullable_int = table.set_column(table.schema.get_field_index("seq"), "seq", pa.nulls(len(table), pa.int64()))
    assert raw_stock_arrow_identity(nullable_int) is None


@pytest.mark.parametrize("infer_string", [False, True])
def test_native_string_identity_uses_the_runtime_reader_missing_scalar(infer_string):
    import pyarrow as pa
    from algobench.formal_exactness import canonical_table_frame
    with pd.option_context("future.infer_string", infer_string):
        values = pa.array(["B", None, "S", "B"], type=pa.string())
        reference = pa.table(dict(text=values)).to_pandas()
        actual = canonical_table_frame(pa.table(dict(text=values.dictionary_encode())), arrow_strings=True)
        assert frame_exactness_identity(actual) == frame_exactness_identity(reference)


@pytest.mark.parametrize("nullable", [False, True])
@pytest.mark.parametrize("sliced", [False, True])
def test_arrow_int64_lists_preserve_complete_v1_identities_for_chunks_and_slices(nullable, sliced):
    import pyarrow as pa
    from algobench.formal_exactness import canonical_table_frame, frame_exactness_identities
    values = [[], [0], [2**63-1, -2**63], list(range(21)), [99, 2**54+1, 99], [-7]]
    if nullable:
        values[1] = None
        values[4] = [99, None, 99]
    arrays = [pa.array(values[:3], type=pa.list_(pa.int64())), pa.array(values[3:], type=pa.list_(pa.int64()))]
    table = pa.table(dict(trigger_order_ids=pa.chunked_array(arrays), score=[0., -0., .5, .75, 1., None]))
    if sliced:
        table = table.slice(1, 4)
    expected = table.to_pandas()
    actual = canonical_table_frame(table, arrow_int64_lists=True)
    assert isinstance(actual.trigger_order_ids.dtype, pd.ArrowDtype)
    projections = dict(full=tuple(expected.columns), lists=("trigger_order_ids",))
    positions = dict(lists=np.arange(0, len(actual), 2, dtype=np.int64))
    assert frame_exactness_identities(actual, projections, row_positions=positions) == frame_exactness_identities(
        expected, projections, row_positions=positions)


@pytest.mark.parametrize("dtype", [np.int8, np.int64, np.uint64])
@pytest.mark.parametrize("length", [0, 19, 32817])
def test_owned_dictionary_hashes_preserve_unicode_empty_tokens_and_row_projections(dtype, length):
    from algobench.formal_exactness import dictionary_string_column_hashes, frame_exactness_identities
    values = ("", "买\n\\\"é", "S", "B", "B", "nan", "x" * 5000)
    codes = (np.arange(length) % len(values)).astype(dtype)
    codes.flags.writeable = False
    hashes = dictionary_string_column_hashes(values, codes)
    frame = pd.DataFrame({"kind":np.asarray(values, dtype=object)[codes]})
    selected = np.arange(0,length,3,dtype=np.int64)
    expected = frame_exactness_identities(frame,{"full":("kind",),"subset":("kind",)},row_positions={"subset":selected})
    actual = frame_exactness_identities(frame,{"full":("kind",),"subset":("kind",)},row_positions={"subset":selected},_column_hashes={"kind":hashes})
    assert actual == expected
    assert not hashes.flags.writeable


@pytest.mark.parametrize("values,codes", [([None],np.array([0])),([np.str_("B")],np.array([0])),
    (["B"],np.array([-1])),(["B"],np.array([1])),(["B"],np.array([0.])),(["B"],np.array([[0]]))])
def test_owned_dictionary_hashes_reject_ambiguous_types_and_invalid_codes(values,codes):
    from algobench.formal_exactness import dictionary_string_column_hashes
    with pytest.raises(ValueError,match="dictionary string"):
        dictionary_string_column_hashes(values,codes)


@pytest.mark.parametrize("metadata", [False, True])
@pytest.mark.parametrize("length", [0, 11, 32779])
def test_arrow_identity_matches_canonical_pandas_across_chunks_nulls_and_types(metadata, length):
    import pyarrow as pa
    from algobench.formal_exactness import table_exactness_identities, frame_exactness_identities
    selection = np.arange(length) % 7
    frame = pd.DataFrame(dict(
        text=np.asarray([None, "买\n\\\"", "", "abc", "abc", "é", "nan"], dtype=object)[selection],
        values=np.asarray([0., -0., np.nan, np.inf, -np.inf, np.nextafter(0., 1.), .1])[selection],
        integer=np.asarray([0, 1, 2, -1, 2**53+1, 2**63-1, -2**63], dtype=np.int64)[selection],
        trigger=[np.array([int(i)], dtype=np.int64) if i % 2 else np.empty(0, dtype=np.int64) for i in selection]))
    table = pa.Table.from_pandas(frame, preserve_index=False)
    if not metadata:
        table = table.replace_schema_metadata(None)
    table = pa.concat_tables([table.slice(0, length//2), table.slice(length//2)])
    projections = dict(full=tuple(frame.columns), text_only=("text",), numeric=("values", "integer"))
    canonical, identities = table_exactness_identities(table, projections)
    pd.testing.assert_frame_equal(canonical, table.to_pandas(), check_exact=True)
    assert identities == frame_exactness_identities(canonical, projections)


def test_recursive_evidence_tokens_preserve_v1_types_escaping_and_mutation():
    from algobench.formal_exactness import _canonical_cell, _canonical_value
    values = [True, np.bool_(False), 2**100, np.uint64(2**64-1), np.float32(.1),
        -0., np.nextafter(0., 1.), np.nan, np.inf, -np.inf, None, pd.NA,
        {'买"\\\n': [1, (2, np.float64(-0.)), {'seq': 42, 'qty': 100}],
            'a': np.array([1, 2]), 'é': pd.Timestamp('2026-01-13')},
        {1: 'integer key', '1': 'string key'}, {np.str_('x'): 1}]
    for value in values:
        assert _canonical_cell(value) == json.dumps(_canonical_value(value),
            ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    events = [{'seq': i, 'qty': i*100, 'observed': bool(i % 2)} for i in range(100)]
    before = _canonical_cell(events)
    events[0]['qty'] = 1
    assert _canonical_cell(events) != before
    assert _canonical_cell(events) == json.dumps(_canonical_value(events),
        ensure_ascii=False, sort_keys=True, separators=(',', ':'))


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


def test_object_hash_blocks_preserve_whole_column_v1_hash_and_null_packbits(monkeypatch):
    from algobench import formal_exactness as exactness
    size = 70001
    cells = [None, pd.NA, float("nan"), "买", np.array([0., -0., np.nan]),
        {"ids": [1, 2]}, (), np.array([], dtype=np.int64)]
    frame = pd.DataFrame(dict(objects=[cells[i % len(cells)] for i in range(size)],
        strings=pd.Series(["B" if i % 3 else None for i in range(size)], dtype="string"),
        values=np.arange(size, dtype=float)))
    with monkeypatch.context() as patch:
        patch.setattr(exactness, "_OBJECT_HASH_BLOCK_ROWS", size+1)
        expected = exactness.frame_exactness_identity(frame)
    original, observed = exactness._hashable_series, []
    def bounded(series):
        if series.name != "values":
            observed.append(len(series))
        return original(series)
    monkeypatch.setattr(exactness, "_hashable_series", bounded)
    assert exactness.frame_exactness_identity(frame) == expected
    assert max(observed) <= 32768 and sum(observed) == 2*size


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


@pytest.mark.parametrize("dtype", ["float16", "float32", "float64", ">f8", np.longdouble])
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


def test_builtin_fast_paths_preserve_subclasses_and_numpy_scalar_tokens():
    from algobench.formal_exactness import _canonical_cell, _canonical_value
    class Integer(int):
        pass
    class Real(float):
        pass
    class Sequence(list):
        pass
    values = [Integer(3), Real(-0.), Sequence([np.int64(1), np.float32(.1)]),
        True, False, np.bool_(True), np.uint64(2**64-1), float('nan'), float('-inf'),
        {"int": 4, "float": .1, "items":[1, 2, None], "quoted":'"中文\\\n'},
        {1: "numeric key", "1": "string key"}, "long"*2000]
    for value in values:
        assert _canonical_cell(value) == json.dumps(_canonical_value(value),
            ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@pytest.mark.parametrize("storage", ["python", "pyarrow"])
@pytest.mark.parametrize("missing", [pd.NA, np.nan])
def test_native_string_identity_uses_dictionary_and_declared_missing_sentinel(monkeypatch, storage, missing):
    from algobench import formal_exactness as exactness
    series = pd.Series(["B", "S", "中文", None, np.str_("B"), '"\\\n'] * 100,
        dtype=pd.StringDtype(storage=storage, na_value=missing))
    expected = pd.util.hash_pandas_object(series.map(exactness._canonical_cell), index=False)
    def reject_object_expansion(*args, **kwargs):
        raise AssertionError("原生字符串身份应复用字典编码")
    if storage == "pyarrow":
        monkeypatch.setattr(series, "to_numpy", reject_object_expansion)
    actual = pd.util.hash_pandas_object(exactness._hashable_series(series), index=False)
    pd.testing.assert_series_equal(actual, expected)


def test_dictionary_hashing_preserves_uncategorized_v1_nested_value_identity(monkeypatch):
    from algobench import formal_exactness as exactness
    cells = [None, pd.NA, float("nan"), [], (), {"ids": [1, 2], "side": "B"},
        np.array([0., -0., np.nan, np.inf]), np.array([1, 2], dtype="int64"),
        pd.Timestamp("2026-01-13"), b"\x00\xff", "中文"]
    frame = pd.DataFrame(dict(evidence=cells*100,
        number=np.arange(len(cells)*100, dtype=np.int64),
        nullable=pd.array([1, None]*550, dtype="Int64")))
    actual = exactness.frame_exactness_identity(frame)
    hash_object = pd.util.hash_pandas_object
    def original_hash(obj, **kwargs):
        kwargs["categorize"] = False
        return hash_object(obj, **kwargs)
    monkeypatch.setattr(pd.util, "hash_pandas_object", original_hash)
    monkeypatch.setattr(exactness, "_hashable_series", lambda series:
        series.map(exactness._canonical_cell) if series.dtype == object else series)
    assert exactness.frame_exactness_identity(frame) == actual


@pytest.mark.parametrize("size", [0, 7, 32771])
def test_shared_projection_hashes_match_independent_v1_frames(size, monkeypatch):
    from algobench import formal_exactness as exactness
    frame = pd.DataFrame(dict(date=["2026-04-22"]*size,
        number=np.arange(size, dtype=np.int64),
        nested=[np.array([1, 2], dtype=np.int64)]*size,
        value=np.resize(np.array([0., -0., np.nan]), size)))
    projections = dict(full=tuple(frame.columns), evidence=tuple(frame.columns[1:]),
        sparse=("date", "nested"), empty=())
    expected = {name: frame_exactness_identity(frame.loc[:, columns]) for name, columns in projections.items()}
    normalized = []
    native = []
    original = exactness._hashable_series
    original_arrays = exactness._int64_array_column_hashes
    def observe(series):
        normalized.append((series.name, len(series)))
        return original(series)
    monkeypatch.setattr(exactness, "_hashable_series", observe)
    def observe_arrays(series):
        result = original_arrays(series)
        if result is not None:
            native.append((series.name, len(series)))
        return result
    monkeypatch.setattr(exactness, "_int64_array_column_hashes", observe_arrays)
    assert exactness.frame_exactness_identities(frame, projections) == expected
    assert sum(length for _, length in normalized + native) == size * 2
    assert all(length <= exactness._OBJECT_HASH_BLOCK_ROWS for _, length in native)
    for invalid in [("value", "date"), ("missing",), ("date", "date")]:
        with pytest.raises(ValueError, match="column order"):
            exactness.frame_exactness_identities(frame, dict(invalid=invalid))


@pytest.mark.parametrize("size", [0, 17, 32779])
def test_row_and_column_projection_preserves_independent_hashes_and_null_bits(size, monkeypatch):
    from algobench import formal_exactness as exactness
    cells = [None, pd.NA, np.nan, np.str_("B"), "B", [1, 2], np.array([0., -0.])]
    frame = pd.DataFrame(dict(nested=[cells[i % len(cells)] for i in range(size)],
        number=np.arange(size), value=np.resize([0., -0., np.nan], size),
        nullable=pd.array(np.resize([1, None], size), dtype="Int64")))
    positions = dict(sparse=np.arange(1, size, 3), empty=np.empty(0, dtype=np.int64),
        window=np.arange(size // 3, size))
    projections = {name: tuple(frame.columns) for name in ("full", *positions)}
    projections["sparse"] = ("nested", "value")
    expected = {name: frame_exactness_identity(
        frame.iloc[positions[name]].loc[:, columns] if name in positions else frame.loc[:, columns])
        for name, columns in projections.items()}
    calls = []
    original = exactness._hashable_series
    def observed(series):
        calls.append(len(series))
        return original(series)
    monkeypatch.setattr(exactness, "_hashable_series", observed)
    assert exactness.frame_exactness_identities(frame, projections, row_positions=positions) == expected
    assert sum(calls) == size


@pytest.mark.parametrize("positions", [[-1], [3], [1, 1], [2, 1], [0.5], [[1]]])
def test_invalid_row_projection_is_rejected(positions):
    from algobench.formal_exactness import frame_exactness_identities
    with pytest.raises(ValueError, match="strictly increasing"):
        frame_exactness_identities(pd.DataFrame(dict(value=[1, 2, 3])),
            {"subset": ("value",)}, row_positions={"subset": positions})


def test_numeric_sequence_identity_preserves_types_bits_and_mutable_depth_snapshots(monkeypatch):
    from algobench import formal_exactness as exactness
    cells = [[0., -0., np.nextafter(0., 1.), np.nan, np.inf, -np.inf],
        [1, 2, 3], [1., 2., 3.], [True, False], [1, 2.], [1, True],
        [np.float32(.1), np.float64(-0.)], [2**100, -(2**100)],
        [2**63-1, -2**63], [np.uint64(2**64-1)], [None, pd.NA],
        list(range(21)), (), [], ((1, 2), (3., -0.))]
    frame = pd.DataFrame(dict(depth=[list(value) for _ in range(30) for value in cells]))
    original = exactness.frame_exactness_identity(frame)
    with monkeypatch.context() as context:
        context.setattr(exactness, "_canonical_cell", lambda value: json.dumps(
            exactness._canonical_value(value), ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        assert exactness.frame_exactness_identity(frame) == original
    frame.at[0, "depth"][0] = -0.
    changed = exactness.frame_exactness_identity(frame)
    assert changed != original
    with monkeypatch.context() as context:
        context.setattr(exactness, "_canonical_cell", lambda value: json.dumps(
            exactness._canonical_value(value), ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        assert exactness.frame_exactness_identity(frame) == changed


@pytest.mark.parametrize("width", [0, 1, 10, 20])
def test_numeric_depth_dictionary_matches_canonical_tokens_with_nan_payloads(width, monkeypatch):
    from algobench import formal_exactness as exactness
    different_nan = np.array([0x7ff8000000000001], dtype=np.uint64).view(np.float64)[0]
    values = [0., -0., np.nan, float(different_nan), np.nextafter(0., 1.), np.inf, -np.inf]
    cells = [[float(values[i % len(values)]) for i in range(width)],
        [float(values[(i+3) % len(values)]) for i in range(width)],
        list(range(width)), tuple(range(width)), []]
    frame = pd.DataFrame(dict(depth=[list(value) for _ in range(100) for value in cells]))
    actual = exactness.frame_exactness_identity(frame)
    with monkeypatch.context() as context:
        context.setattr(exactness, "_hashable_series", lambda series: series.map(
            lambda value: json.dumps(exactness._canonical_value(value), ensure_ascii=False,
                sort_keys=True, separators=(",", ":"))))
        assert exactness.frame_exactness_identity(frame) == actual
    frame.at[0, "depth"].append(42.)
    assert exactness.frame_exactness_identity(frame) != actual


@pytest.mark.parametrize("dtype", ["int64", "float64"])
@pytest.mark.parametrize("width", [0, 1, 5, 21])
def test_native_depth_prefix_hashes_preserve_list_identity_bits_and_row_projections(dtype, width):
    from algobench import formal_exactness as exactness
    rng = np.random.default_rng(817)
    size = 32779
    values = rng.integers(-20, 20, size=(size, width)).astype(dtype)
    if width:
        if dtype == "float64":
            values[:7, 0] = [0., -0., np.nan, np.inf, -np.inf, np.nextafter(0., 1.),
                np.array([0x7ff8000000000001], dtype=np.uint64).view(np.float64)[0]]
        else:
            values[:2, 0] = [np.iinfo(np.int64).min, np.iinfo(np.int64).max]
    lengths = rng.integers(0, width + 1, size=size)
    lengths[:7] = width
    # Strides and untouched numeric padding cannot change persisted list values.
    backing = np.zeros((size, width * 2), dtype=dtype)
    backing[:, ::2] = values
    values = backing[:, ::2]
    values.setflags(write=False)
    hashes = exactness.numeric_sequence_column_hashes(values, lengths)
    frame = pd.DataFrame(dict(depth=[row[:count].tolist() for row, count in zip(values, lengths)]))
    expected_hashes = exactness.hash_array(frame.depth.map(exactness._canonical_cell)._values)
    np.testing.assert_array_equal(hashes, expected_hashes)
    assert not hashes.flags.writeable
    selected = np.arange(1, size, 7)
    actual = exactness.frame_exactness_identities(frame, {"all": ("depth",), "subset": ("depth",)},
        row_positions={"subset": selected}, _column_hashes={"depth": hashes})
    assert actual == {"all": exactness.frame_exactness_identity(frame),
        "subset": exactness.frame_exactness_identity(frame.iloc[selected])}


def test_repeated_mapping_schemas_and_native_timestamps_preserve_v1_canonical_json():
    from algobench import formal_exactness as exactness
    timestamps = [pd.Timestamp("2026-01-13 09:30:00.123456789"), np.datetime64("2026-01-13", "D"),
        pd.Timestamp("2026-01-13 09:30", tz="Asia/Shanghai"), np.datetime64("NaT", "ns"), pd.NaT]
    for stamp in timestamps:
        items = [("ts", stamp), ("seq", 2**63 - 1), ("金额\n\"", [-0., np.nan, np.inf]),
            ("nested", [{"ts": stamp, "value": None}])]
        for ordered in (items, items[::-1]):
            value = dict(ordered)
            assert exactness._canonical_cell(value) == json.dumps(exactness._canonical_value(value),
                ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    for value in ({1: "one", "1": "string"}, {("a", "b"): {True: 1}}, {}):
        assert exactness._canonical_cell(value) == json.dumps(exactness._canonical_value(value),
            ensure_ascii=False, sort_keys=True, separators=(",", ":"))
