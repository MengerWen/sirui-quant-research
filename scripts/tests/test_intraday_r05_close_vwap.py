"""Check the exact minute endpoints and coverage in the close label."""
import pandas as pd
import pytest

from run_intraday_r05_close_vwap import close_prices, source_counts_match


def observation(code, minute, volume, turnover):
    return dict(rq_code=code, minute=minute, volume=volume, total_turnover=turnover)


def full_day(code):
    rows = [observation(code, 9 * 60 + 36, 10, 100)]
    rows.extend(observation(code, minute, 0, 0) for minute in range(14 * 60 + 28, 14 * 60 + 58))
    return rows


def test_strict_close_excludes_both_outside_end_minutes_and_weights_actual_volume():
    rows = full_day('600000.XSHG')
    rows[1].update(volume=3, total_turnover=30)
    rows[-1].update(volume=1, total_turnover=18)
    rows.append(observation('600000.XSHG', 14 * 60 + 27, 100, 7000))
    rows.append(observation('600000.XSHG', 14 * 60 + 58, 100, 9000))
    codes = pd.Index(['600000.XSHG'], name='rq_code')
    result = close_prices(pd.DataFrame(rows), codes, pd.Series(True, index=codes)).iloc[0]
    assert result.entry_vwap == 10
    assert result.exit_vwap == 12
    assert result.vwap == pytest.approx(.2)
    assert result.extra_traded_minute


def test_missing_bar_source_trade_and_invalid_quote_stay_distinct():
    codes = pd.Index(['incomplete', 'halted', 'invalid', 'unserved'], name='rq_code')
    rows = full_day('incomplete')[:-1] + full_day('halted') + full_day('invalid')
    rows[-1]['total_turnover'] = 100
    available = pd.Series([True, True, True, False], index=codes)
    result = close_prices(pd.DataFrame(rows), codes, available)
    assert result.exit_vwap_status.tolist() == [
        'incomplete_minutes', 'no_trade', 'invalid_values', 'source_missing',
    ]
    assert result.vwap.isna().all()


def test_duplicate_stock_minute_is_a_contract_error():
    rows = full_day('000001.XSHE')
    codes = pd.Index(['000001.XSHE'], name='rq_code')
    with pytest.raises(ValueError, match='Duplicate signed stock minute'):
        close_prices(pd.DataFrame(rows + rows[:1]), codes, pd.Series(True, index=codes))


def test_only_signed_prior_shards_may_omit_a_row_count():
    coverage = pd.DataFrame({'status': ['returned', 'prior'], 'rows': [240, None]})
    assert source_counts_match(coverage, pd.Series([240, 240]))
    assert not source_counts_match(coverage, pd.Series([239, 240]))
    assert not source_counts_match(coverage, pd.Series([240, 0]))
    assert not source_counts_match(coverage.assign(status='returned'), pd.Series([240, 240]))
