import os
import sys

import numpy as np
import pandas as pd
import pytest

from algobench.formal_exactness import _canonical_cell, frame_exactness_identities
from algobench.formal_exactness_native import load_exact_object_library


@pytest.fixture
def native():
    manifest = os.environ.get('SIRUI_EXACT_OBJECT_NATIVE_MANIFEST')
    if not manifest:
        pytest.skip('explicit frozen exact-object build required')
    return load_exact_object_library(manifest)


def objects(values):
    array = np.empty(len(values), dtype=object)
    array[:] = values
    return pd.Series(array)


def test_native_object_cells_preserve_v1_tokens_and_fallbacks(native):
    class CustomInt(int):
        pass
    values = [None, pd.NA, True, False, 0, -1, 2**63-1, -2**63, 2**100, -2**100,
        0., -0., np.nan, np.inf, -np.inf, np.nextafter(0., 1.), np.finfo(float).max,
        '', '汉字😀\n\t\x00"\\', ''.join(map(chr, range(32))), [], (), {},
        {'汉': [1, {'b': -0., 'a': True}], 'a': None, '😀': ('x', 1.)},
        {7: 'key', '7': 3}, np.int64(3), np.float64(.5), np.bool_(True),
        np.array([1, 2], dtype=np.int64), pd.Timestamp('2024-10-10 09:30:00.123456789'),
        pd.NaT, b'bytes', CustomInt(2), [1, np.int64(2)], {'x': b'bytes'}]
    expected = pd.util.hash_array(np.asarray([_canonical_cell(value) for value in values], dtype=object))
    assert native.hashes(objects(values)).tobytes() == expected.tobytes()


def test_native_object_float_hex_matches_all_bits(native):
    rng = np.random.default_rng(904)
    bits = rng.integers(0, 2**64, 4096, dtype=np.uint64)
    values = [float(value) for value in bits.view(np.float64)]
    expected = pd.util.hash_array(np.asarray([_canonical_cell(value) for value in values], dtype=object))
    assert native.hashes(objects(values)).tobytes() == expected.tobytes()


def test_native_exact_projections_preserve_dtype_rows_null_masks_and_values(native):
    from algobench.formal_array_native import ArrayNativeExecution, array_native_execution
    frame = pd.DataFrame(dict(ids=np.arange(6), cells=objects([
        [], [{'seq': 1, 'quantity': 2.}], None, {'x': '中'}, (1, True), np.array([3])]),
        string=pd.Series(['a', None, 'b', 'a', '', 'b'], dtype=object)))
    projections = dict(all=tuple(frame.columns), cells=('cells',))
    positions = dict(cells=np.array([1, 3, 5], dtype=np.int64))
    before = frame_exactness_identities(frame, projections, row_positions=positions)
    with array_native_execution(ArrayNativeExecution(True, 'unused', object_hash_manifest=native.identity['manifest'])):
        after = frame_exactness_identities(frame, projections, row_positions=positions)
    assert before == after


def test_native_borrowed_references_remain_balanced(native):
    cell = {'key': [1, .25, True, None]}
    series = objects([cell] * 19)
    watched = (cell, cell['key'], type(cell), type(cell['key']))
    native.hashes(series)
    before = [sys.getrefcount(value) for value in watched]
    for _ in range(100):
        native.hashes(series)
    assert before == [sys.getrefcount(value) for value in watched]


@pytest.mark.parametrize('dtype', [object, 'string[python]', 'string[pyarrow]'])
@pytest.mark.parametrize('minimum', [1, 2048])
def test_dictionary_string_hashes_keep_missing_kinds_and_repeated_unicode(native, dtype, minimum):
    from algobench.formal_array_native import ArrayNativeExecution
    from algobench.formal_exactness import _hashable_series
    from algobench.formal_exactness_native import native_string_column_hashes
    from algobench.formal_numeric_hash import hash_array
    series = pd.Series(['汉\"\n😀', '', None, pd.NA, np.nan, 'x', '汉\"\n😀'] * 13, dtype=dtype)
    settings = ArrayNativeExecution(True, 'unused', object_hash_manifest=native.identity['manifest'],
        object_string_minimum_uniques=minimum)
    expected = hash_array(_hashable_series(series)._values)
    assert native_string_column_hashes(series, settings).tobytes() == expected.tobytes()


def test_string_native_frame_projections_preserve_block_boundaries(native):
    from algobench.formal_array_native import ArrayNativeExecution, array_native_execution
    values = ['order-'+str(i)+'汉😀' for i in range(33009)]
    frame = pd.DataFrame(dict(ids=np.arange(len(values)), tokens=pd.Series(values, dtype=object)))
    before = frame_exactness_identities(frame, dict(all=tuple(frame.columns)))
    settings = ArrayNativeExecution(True, 'unused', object_hash_manifest=native.identity['manifest'],
        object_string_minimum_uniques=2048)
    with array_native_execution(settings):
        after = frame_exactness_identities(frame, dict(all=tuple(frame.columns)))
    assert before == after
