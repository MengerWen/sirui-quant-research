from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'因子/algobench/src'))
sys.path.insert(0, str(ROOT/'scripts'))
from summarize_visible_g1_acceptance import recovery_summary, write_csv


def test_delivery_csv_keeps_identifiers_empty_fields_and_repository_newlines(tmp_path):
    path = tmp_path/'delivery.csv'
    write_csv(path,[dict(code='000001',maximum=None)])
    assert path.read_bytes().decode('utf-8-sig') == 'code,maximum\n000001,\n'


def test_recovery_uses_same_finite_stock_pairs_and_full_reference_scale():
    reference = pd.DataFrame({'factor': [0., 2., 8.]}, index=['000001', '000002', '000003'])
    first = [dict(values=[2.]), dict(values=[4.])]
    second = [dict(values=[1.]), dict(values=[2.])]
    row, = recovery_summary(['000001', '000002'], ['factor'], reference, first, second)
    assert row['v1_scale'] == 2.
    assert row['normalized_error_sum_v1'] == 2.
    assert row['normalized_error_sum_v2'] == .5
    assert row['recovered_fraction'] == .75
    assert row['exactly_restored_stock_days'] == 1
    assert row['closer_stock_days'] == 2


@pytest.mark.parametrize('original,visible', [(np.nan, 1.), (0., 0.)])
def test_recovery_without_error_denominator_is_unmeasured(original, visible):
    reference = pd.DataFrame({'factor': [original]}, index=['000001'])
    row, = recovery_summary(['000001'], ['factor'], reference,
                           [dict(values=[visible])], [dict(values=[visible])])
    assert row['recovered_fraction'] is None
    if np.isnan(original):
        assert row['paired_finite'] == 0
        assert row['normalized_error_sum_v1'] is None
        assert row['normalized_error_sum_v2'] is None
        assert row['v2_p99'] is None
        assert row['v2_maximum'] is None
        assert row['v2_original_missing_to_finite'] == 1
