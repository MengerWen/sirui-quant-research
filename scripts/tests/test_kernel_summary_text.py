"""校准分类直接比较原生字符串，兼容可转换的外部输入。"""
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_open5m_kernel_calibration_szse_history as kernel


@pytest.mark.parametrize('dtype', [object, str, bytes])
def test_native_summary_categories_match_string_conversion(dtype):
    values = np.array(['cancel_first', 'replace_first', 'cancel_first'], dtype=dtype)
    actual = kernel._calibration_text_masks(values, 'cancel_first', 'replace_first')
    text = values.astype(str)
    for mask, label in zip(actual, ('cancel_first', 'replace_first')):
        np.testing.assert_array_equal(mask, text == label)


def test_native_category_comparison_does_not_convert_strings():
    class Text(str):
        def __str__(self):
            raise AssertionError('native string category should not be copied')
    first, second = kernel._calibration_text_masks(
        np.array([Text('limit_tick'), Text('special_or_marketable')], dtype=object),
        'limit_tick', 'special_or_marketable')
    assert first.tolist() == [True, False]
    assert second.tolist() == [False, True]
