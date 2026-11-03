from pathlib import Path
import json
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_factor_candidates_round12 as audit


def fixture():
    day = '2026-06-29'
    times = list(pd.date_range(day+' 09:31', day+' 11:30', freq='min')) + list(pd.date_range(day+' 13:01', day+' 15:00', freq='min'))
    minutes = pd.DataFrame(dict(timestamp=times, volume=0, close=10.))
    minutes.loc[0, 'volume'] = 100
    minutes.loc[1, 'volume'] = 200
    minutes.loc[207, 'volume'] = 300
    trades = pd.DataFrame(dict(data_time=[day+' 09:25:00', day+' 09:31:59', str(times[207]-pd.Timedelta(seconds=1))],
                               qty=[100, 200, 300], price=[10., 10., 10.], seq=[1, 2, 3], channel_no=1))
    return day, trades, minutes


def test_exact_prefix_includes_opening_auction_and_needs_no_snapshot_cutoff():
    day, trades, minutes = fixture()
    result = audit.prefix_check(trades, minutes, day, price_check=True)
    assert result['all_day_passed'] == 240
    assert result['price_check']['passed']
    assert result['price_check']['minute'] == '14:57'
    assert result['checks'][0]['last_trade']['seq'] == 1
    json.dumps(result,allow_nan=False)


def test_minute_boundary_is_strict_and_quantity_has_no_tolerance():
    day, trades, minutes = fixture()
    trades.loc[1, 'data_time'] = day+' 09:32:00'
    result = audit.prefix_check(trades, minutes, day)
    assert not result['checks'][1]['passed']
    assert not result['checks'][1]['before_boundary']
    assert result['checks'][1]['boundary_trades']
    minutes.loc[0, 'volume'] = 101
    assert not audit.prefix_check(trades, minutes, day)['checks'][0]['prefix_match']


def test_price_must_match_last_trade_and_duplicate_sequence_is_rejected():
    day, trades, minutes = fixture()
    minutes.loc[0, 'close'] = 10.01
    assert not audit.prefix_check(trades, minutes, day)['checks'][0]['close_match']
    trades.loc[1, 'seq'] = 1
    with pytest.raises(ValueError, match='native sequence'):
        audit.prefix_check(trades, minutes, day)


def test_price_fallback_and_two_stop_decisions_are_independent():
    day, trades, minutes = fixture()
    result = audit.prefix_check(trades, minutes, day, price_check=True)
    decisive = [r for r in result['checks'] if r['boundary'] in ('09:35', '14:58')]
    row = dict(decisive=decisive, price_check=result['price_check'])
    assert not audit.decision([row])['defer_current_day_minutes']
    decisive[1]['passed'] = False
    decision = audit.decision([row])
    assert decision['defer_previous_close'] and not decision['defer_current_day_minutes']
    decisive[0]['passed'] = False
    assert audit.decision([row])['defer_current_day_minutes']


def test_approved_sample_inventory_has_twenty_unique_stock_days():
    samples = audit.sample_days()
    assert len(samples) == len(set(samples)) == 20
    assert ('2025-03-17', '688981') in samples
