import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_factor_candidates_batch3b import metadata


def calendar():
    return pd.bdate_range('2023-06-01', '2026-08-31').strftime('%Y-%m-%d').tolist()


def test_universe_includes_early_delisted_and_sse_requires_daily_membership():
    days = ['2024-01-02', '2024-01-03', '2024-01-04']
    raw = pd.DataFrame([
        ['2024-01-02', '000001', '1991-04-03', '2024-01-02'],
        ['2024-01-02', '000002', '1991-01-29', ''],
        ['2024-01-02', '600000', '1999-11-10', ''],
        ['2024-01-04', '600000', '1999-11-10', ''],
    ], columns=['date', 'code', 'listed_date', 'de_listed_date'])
    result = metadata(raw, days, calendar())
    assert result['announcement_codes'] == ['000001.XSHE', '000002.XSHE', '600000.XSHG']
    assert result['company_counts'] == {'2024-01-02': 3, '2024-01-03': 1, '2024-01-04': 2}
    assert result['formal_rows'] == 6
    assert len(result['month_ends']) == 39
    assert result['month_ends'][8] == '2024-02-29'


def test_metadata_rejects_calendar_outside_signed_calendar():
    with pytest.raises(ValueError, match='public calendar'):
        metadata(pd.DataFrame(), ['2026-09-01'], calendar())
