from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.formal_text import normalized_text


@pytest.mark.parametrize('dtype', [object, 'string[python]', 'string[pyarrow]'])
@pytest.mark.parametrize('strip', [False, True])
@pytest.mark.parametrize('size', [0, 17, 4095, 4096, 10000])
def test_dictionary_conversion_matches_pandas_values_dtype_and_axis(dtype, strip, size):
    values = np.asarray([' B ', 's', 'l', 'ß', 'ı', 'ﬁ', ' 中文\n', '', 'nan', None, np.nan, pd.NA], dtype=object)
    series = pd.Series(values[np.arange(size) % len(values)], dtype=dtype,
        index=pd.Index(np.arange(size) * 3, name='row'), name='side')
    series.attrs['contract'] = {'version': 1}
    expected = (series.str.strip() if strip else series).str.upper()
    actual = normalized_text(series, strip=strip)
    pd.testing.assert_series_equal(actual, expected, check_exact=True)
    assert actual.attrs == expected.attrs


@pytest.mark.parametrize('strip', [False, True])
def test_object_string_conversion_keeps_subclasses_unicode_and_nonstring_fallback(strip):
    class CustomText(str):
        pass
    for values in ([CustomText('b'), np.str_('ß'), 'S'], [b'b', 7, ' S ']):
        series = pd.Series(values * 100, dtype=object)
        expected = (series.str.strip() if strip else series).str.upper()
        pd.testing.assert_series_equal(normalized_text(series, strip=strip), expected, check_exact=True)
