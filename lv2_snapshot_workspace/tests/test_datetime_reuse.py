import pandas as pd
import pytest

from snapshot.events import datetime_series, _to_exchange_local_naive


@pytest.mark.parametrize('kind', ['ns', 'us', 'tz', 'text', 'missing'])
def test_datetime_reuse_preserves_parser_values_precision_and_timezone(kind):
    values = pd.Series(pd.to_datetime(['2026-06-30 09:25:00.000000001', '2026-06-30 09:30:00.100']))
    if kind == 'us':values=values.astype('datetime64[us]')
    if kind == 'tz':values=values.dt.tz_localize('Asia/Shanghai')
    if kind == 'text':values=values.astype(str)
    if kind == 'missing':values.iloc[0]=pd.NaT
    expected = pd.to_datetime(values)
    pd.testing.assert_series_equal(datetime_series(values), expected, check_exact=True)
    if kind in ('ns','us','tz','missing'):
        assert datetime_series(values) is values
    local = expected.dt.tz_localize(None) if kind == 'tz' else expected
    pd.testing.assert_series_equal(_to_exchange_local_naive(values),local,check_exact=True)
