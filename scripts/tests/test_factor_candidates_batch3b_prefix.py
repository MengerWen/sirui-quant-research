import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_factor_candidates_batch3b_prefix import DAY, evaluate


def fixture():
    stamps = list(pd.date_range(DAY+' 09:31', DAY+' 11:30', freq='min'))
    stamps += list(pd.date_range(DAY+' 13:01', DAY+' 15:00', freq='min'))
    minutes = pd.DataFrame(dict(timestamp=stamps, volume=100, close=2.555))
    trades = pd.DataFrame(dict(data_time=pd.DatetimeIndex(stamps)-pd.Timedelta(seconds=30),
        qty=100, price=2.555, seq=range(1, 241), channel_no=1))
    return trades, minutes


def test_etf_continuous_trading_allows_real_1459_volume():
    trades, minutes = fixture()
    result = evaluate(trades, minutes)
    assert result['passed']
    assert result['all_day_passed'] == 240
    late = next(r for r in result['decisive'] if r['boundary'] == '14:59')
    assert late['volume'] == 100 and late['passed']
    assert result['price_check'] is None


def test_exact_minute_boundary_trade_fails_strict_prefix():
    trades, minutes = fixture()
    trades.loc[0, 'data_time'] = pd.Timestamp(DAY+' 09:31')
    result = evaluate(trades, minutes)
    assert not result['passed']
    first = next(r for r in result['decisive'] if r['boundary'] == '09:31')
    assert not first['before_boundary']


def test_approved_gate_covers_early_and_all_145x_boundaries():
    trades, minutes = fixture()
    minutes.loc[minutes.timestamp.eq(pd.Timestamp(DAY+' 15:00')), 'close'] = 2.556
    result = evaluate(trades, minutes)
    assert result['passed']
    assert result['all_day_passed'] == 239
    assert {r['boundary'] for r in result['decisive']} == {
        '09:31', '09:32', '09:33', '09:34', '09:35', *[f'14:{n}' for n in range(50, 60)]}


def test_exported_summary_contains_derived_boundary_decisions():
    from check_factor_candidates_batch3b_prefix import report_summary
    trades, minutes = fixture()
    checked = evaluate(trades, minutes)
    checked['decisive'][0]['boundary_trades'] = [dict(price=2.555, qty=100, seq=1)]
    summary = report_summary(dict(identity=dict(account='wangly'), started_at='synthetic',
        attempts=[dict(table='trade')], result=checked, status='checked',
        bounded_trade_evidence_entries=16, source=dict(root='synthetic', manifest_sha256='synthetic')))
    assert summary['business_queries'] == 1
    assert summary['bounded_trade_evidence_entries'] == 16
    assert summary['result']['decisive'][0] == dict(boundary='09:31', prefix_match=True,
                                                  before_boundary=True, close_match=True, passed=True)
    assert all(set(r) == {'boundary', 'prefix_match', 'before_boundary', 'close_match', 'passed'}
               for r in summary['result']['decisive'])
