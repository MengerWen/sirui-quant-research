import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from algobench import formal_exactness as exactness


@pytest.mark.parametrize('layout', ['full', 'strided', 'empty'])
@pytest.mark.parametrize('kind', ['float', 'int', 'bool', 'object', 'string', 'arrow_string',
    'nullable_int', 'nullable_bool', 'category', 'datetime', 'timezone', 'timedelta', 'period'])
def test_v1_identity_preserves_series_null_mask_and_row_selection(monkeypatch, kind, layout):
    cases = {
        'float': pd.Series([0., -0., np.nan, np.inf, -np.inf, 3.]),
        'int': pd.Series([1, 2, 3, 4, 5, 6], dtype='int64'),
        'bool': pd.Series([True, False] * 3),
        'object': pd.Series([None, pd.NA, np.nan, pd.NaT, [], [1]], dtype=object),
        'string': pd.Series(['', 'A', None, pd.NA, '沪深', 'B'], dtype='string'),
        'nullable_int': pd.Series([1, None, 3, pd.NA, 5, 6], dtype='Int64'),
        'nullable_bool': pd.Series([True, False, pd.NA, None, True, False], dtype='boolean'),
        'category': pd.Series(pd.Categorical(['B', None, 'A', 'B', None, 'A'])),
        'datetime': pd.Series(pd.to_datetime(['2026-03-19', None] * 3)),
        'timezone': pd.Series(pd.to_datetime(['2026-03-19', None] * 3, utc=True)),
        'timedelta': pd.Series(pd.to_timedelta([1, None, 3, 4, None, 6], unit='ns')),
        'period': pd.Series(pd.PeriodIndex(['2026-03', None] * 3, freq='M')),
    }
    series = (pd.Series(['A', None, '', '沪深', None, 'B'], dtype='string[pyarrow]')
        if kind == 'arrow_string' else cases[kind])
    if layout == 'strided':
        series = series.iloc[::2]
    elif layout == 'empty':
        series = series.iloc[:0]
    frame = pd.DataFrame({'field': series})
    selected = np.arange(len(frame), dtype=np.int64)[::2]
    actual = exactness.frame_exactness_identities(frame, {'all': ('field',), 'selected': ('field',)},
        row_positions={'selected': selected})
    reference_mask = series.isna().to_numpy(dtype=np.uint8)
    np.testing.assert_array_equal(exactness._column_null_mask(series), reference_mask)
    for name, positions in [('all', np.arange(len(frame))), ('selected', selected)]:
        digest = hashlib.sha256(json.dumps(['field'], ensure_ascii=False, separators=(',', ':')).encode())
        digest.update(b'field\0' + np.packbits(reference_mask[positions], bitorder='little').tobytes())
        assert actual[name]['null_mask_sha256'] == digest.hexdigest()
    original = frame.copy(deep=True)
    input_identity = exactness.frame_input_identities(frame)
    with monkeypatch.context() as patch:
        patch.setattr(exactness, '_column_null_mask', lambda values:
            values.isna().to_numpy(dtype=np.uint8, copy=False))
        assert exactness.frame_exactness_identities(frame,
            {'all': ('field',), 'selected': ('field',)}, row_positions={'selected': selected}) == actual
        assert exactness.frame_input_identities(frame) == input_identity
    pd.testing.assert_frame_equal(frame, original)
