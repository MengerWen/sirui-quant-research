"""Cold-start independent audit regressions (round two)."""
from __future__ import annotations

import json
import warnings

import numpy as np
import pandas as pd
import pytest

from research.eval_os.evaluate import (evaluate_cross_section, evaluate_events,
                                       evaluate_time_series, statistics, tradability_mask)
from research.eval_os.index import index_header, read_headers
from research.eval_os.ledger import Ledger
from research.eval_os.telemetry import boolean_state, data_funnel_report


def _panel(days=3, stocks=4):
    return pd.DataFrame(dict(date=np.repeat(pd.bdate_range('2024-01-02', periods=days), stocks),
                             asset=np.tile([f'60{i:04}.XSHG' for i in range(stocks)], days),
                             signal=np.tile(np.arange(stocks), days).astype(float),
                             forward_return=np.tile(np.arange(stocks)/100, days)))


def _card(**fields):
    return dict(card_id='audit', hypothesis_id='audit-h', stage='stage1_dev', status='active',
                dev_cutoff='2025-09-30', diagnostic_only=False, trial_count=1, metrics={}) | fields


def test_p0_1_real_is_st_alias_and_conflict():
    f = _panel()
    f['is_st'] = f.signal.eq(3)
    assert not tradability_mask(f, exclude_st=True)[3]
    result = evaluate_cross_section(f, exclude_st=True, top_k=1)
    assert result['daily'].eligible_n.eq(3).all()
    assert result['summary']['st_split'] == 'provided'
    assert result['summary']['data_funnel']['boolean_states']['st']['positive_rate'] == .25
    evt = evaluate_events(f, exclude_st=True)
    assert evt['summary']['event_count'] == 6
    f['st'] = f.is_st.astype(str)
    assert tradability_mask(f, exclude_st=True).sum() == 9
    f.loc[3, 'st'] = 'False'
    with pytest.raises(ValueError, match='conflict'):
        tradability_mask(f)
    with pytest.raises(ValueError, match='conflict'):
        data_funnel_report(f)


@pytest.mark.parametrize('func', [tradability_mask, evaluate_cross_section, evaluate_events, data_funnel_report])
def test_p0_1_missing_st_fails_closed(func):
    with pytest.raises(ValueError, match='ST|is_st'):
        func(_panel(), exclude_st=True)


@pytest.mark.parametrize('weights', [[1., 1., 0.], [-1., -1., 0.]])
def test_p0_2_marked_penalty_matches_forward_single_asset(weights):
    frame = pd.DataFrame(dict(date=pd.bdate_range('2024-01-02', periods=3),
                              signal=weights, forward_return=[np.nan, .01, .01]))
    window = evaluate_time_series(frame, missing_exit_penalty=-.1)
    marked = evaluate_time_series(frame, daily_target='forward_return', missing_exit_penalty=-.1)
    assert marked['daily'].gross_return.iloc[0] == -.1
    for col in ['gross_return', 'excess_return', 'two_way_turnover', 'cost.5.0.net_gross', 'cost.5.0.net_excess']:
        np.testing.assert_allclose(window['daily'][col], marked['daily'][col])
    assert window['summary']['gross_break_even_bps'] == marked['summary']['gross_break_even_bps']


@pytest.mark.parametrize('func', [evaluate_cross_section, evaluate_events])
def test_p0_2_marked_penalty_matches_forward_cross_and_event(func):
    f = _panel()
    f.loc[3, 'forward_return'] = np.nan
    f.loc[0, 'signal'] = np.nan
    kwargs = dict(top_k=1) if func is evaluate_cross_section else {}
    window = func(f, missing_exit_penalty=-.1, **kwargs)
    marked = func(f, daily_target='forward_return', missing_exit_penalty=-.1, **kwargs)
    for col in ['gross_return', 'excess_return', 'two_way_turnover', 'cost.5.0.net_excess']:
        np.testing.assert_allclose(window['daily'][col], marked['daily'][col])


def test_p0_3_cross_missing_signal_preserves_held_pnl_and_tradable_benchmark():
    f = _panel(days=3)
    f['daily'] = 0.
    f.loc[4:7, 'signal'] = np.nan
    f.loc[4:7, 'daily'] = [-.02, 0., 0., -.1]
    out = evaluate_cross_section(f, horizon=2, daily_target='daily', top_k=1)
    day = out['daily'].iloc[1]
    assert day.gross_return == pytest.approx(-.05)
    assert day.excess_return == pytest.approx(-.05 - (-.12/4)*.5)


def test_p0_3_single_asset_missing_signal_preserves_held_pnl():
    f = pd.DataFrame(dict(date=pd.bdate_range('2024-01-02', periods=3),
                          signal=[1., np.nan, 0.], forward_return=[.02, .02, .02], daily=[.01, -.1, .01]))
    day = evaluate_time_series(f, horizon=2, daily_target='daily')['daily'].iloc[1]
    assert day.gross_return == pytest.approx(-.05)
    assert day.excess_return == pytest.approx(0.)


def test_p0_4_single_asset_benchmark_same_deployed_slot_capital():
    f = pd.DataFrame(dict(date=pd.bdate_range('2024-01-02', periods=4),
                          signal=1., forward_return=.02, daily=.01))
    for daily_target in (None, 'daily'):
        s = evaluate_time_series(f, horizon=2, daily_target=daily_target)
        assert s['summary']['excess_break_even_bps'] == pytest.approx(0.)
        assert np.allclose(s['daily'].excess_return, 0.)
    # A valid zero-position decision DOES deploy a benchmark slot; otherwise
    # being cash in a rising market would look like zero excess.
    f['signal'] = 0.
    result = evaluate_time_series(f, horizon=2, daily_target='daily')
    np.testing.assert_allclose(result['daily'].excess_return, [-.005, -.01, -.01, -.01])


@pytest.mark.parametrize('horizon', [1, 5, 20])
def test_p0_5_constant_return_degenerate(horizon):
    s = statistics([.1, .1, .1], horizon=horizon)
    assert s['std'] == 0. and s['hac_se'] == 0. and s['annualized_volatility'] == 0.
    assert all(np.isnan(s[k]) for k in ('ir', 'hac_t', 'annualized_ir'))


@pytest.mark.parametrize('field,dates', [('decision_dates', ['2025-10-01']),
                                        ('dates', ['2025-09-30', '2025-09-29']),
                                        ('decision_dates', ['2025-09-29', '2025-09-29']),
                                        ('dates', ['2025-09']),
                                        ('dates', ['NaT'])])
def test_p0_6_card_dates_checked_without_return_attachment(tmp_path, field, dates):
    ledger = Ledger(tmp_path)
    with pytest.raises(ValueError, match='date|boundary'):
        ledger.append(_card(**{field: dates}))
    assert not ledger.cards() and not ledger.headers()


def test_p1_8_all_turnover_visible_when_returns_missing():
    f = pd.DataFrame(dict(date=pd.bdate_range('2024-01-02', periods=3),
                          signal=[1., 0., 1.], forward_return=[np.nan, .01, .02]))
    s = evaluate_time_series(f)['summary']
    assert s['total_two_way_turnover'] == 3.
    assert s['priced_day_two_way_turnover'] == 2.
    assert s['unpriced_day_turnover_share'] == pytest.approx(1/3)
    assert s['full_turnover_conservative_break_even_bps'] == pytest.approx(-.01*1e4/3)
    assert s['full_turnover_gross_break_even_bps'] == pytest.approx(.02*1e4/3)


def test_p1_9_cumulative_98_percent_loss_and_local_cliff():
    n = 1024
    f = _panel(days=1, stocks=n)
    start, end = 0, n
    for col in ['halted', 'limit_up', 'limit_down', 'open_limit_up', 'buy_blocked', 'is_st']:
        f[col] = False
        take = (end-start)//2
        f.loc[start:start+take-1, col] = True
        start += take
    report = data_funnel_report(f, exclude_st=True)
    assert report['valid_rows'] == 16 and report['retention_rate'] == 16/1024
    assert not any(a['code'] == 'coverage_cliff' for a in report['anomalies'])
    assert any(a['code'] == 'cumulative_coverage_cliff' for a in report['anomalies'])
    assert any(a['code'] == 'exchange_year_coverage_cliff' for a in report['anomalies'])
    g = _panel(days=1, stocks=20)
    g['exchange'] = ['SH']*5 + ['SZ']*15
    g.loc[:3, 'signal'] = np.nan
    report = data_funnel_report(g)
    assert not any(a['code'] == 'cumulative_coverage_cliff' for a in report['anomalies'])
    assert any(a['code'] == 'exchange_year_coverage_cliff' and a['exchange'] == 'XSHG' for a in report['anomalies'])


def test_p1_10_event_raw_and_scenario_counts_reconcile():
    f = _panel(days=2)
    f.loc[3, 'forward_return'] = np.nan
    out = evaluate_events(f, missing_exit_penalty=-.1)
    d, s = out['daily'], out['summary']
    assert s['event_raw_priced_n'] == 5
    assert s['event_penalty_substituted_n'] == 1
    assert s['event_scenario_priced_n'] == 6
    for name in ('event_raw_priced_n', 'event_penalty_substituted_n', 'event_scenario_priced_n', 'event_priced_n'):
        assert d[name].sum() == s[name]
    assert s['event_priced_n'] == s['event_raw_priced_n']


def test_p1_11_short_leg_missing_penalty_does_not_inflate_spread():
    f = _panel(days=1)
    f.loc[0, 'forward_return'] = np.nan
    r = evaluate_cross_section(f, top_k=1, missing_exit_penalty=-.1)['daily'].iloc[0]
    assert r.top == .03
    assert r.bottom == .1
    assert r.spread == pytest.approx(-.07)


def test_p1_12_event_capital_concentration_not_event_counts():
    f = _panel(days=2)
    f['signal'] = [0., 0., 0., 1., 1., 1., 1., 1.]
    s = evaluate_events(f, horizon=2)['summary']
    assert s['max_single_asset_event_share'] == pytest.approx(2/5)
    assert s['max_single_asset_capital_share'] == pytest.approx(.625)
    assert s['max_single_asset_peak_weight'] == pytest.approx(.625)


@pytest.mark.parametrize('mutation', ['missing_hash', 'wrong_hash', 'changed_card', 'changed_trial_count'])
def test_p1_13_index_identity_validation(tmp_path, mutation):
    ledger = Ledger(tmp_path)
    ledger.append(_card())
    card = tmp_path / 'cards/audit.json'
    head = tmp_path / 'index/audit.json'
    if mutation == 'changed_card':
        data = json.loads(card.read_bytes())
        data['trial_count'] = 2
        card.write_text(json.dumps(data), encoding='utf-8')
    else:
        data = json.loads(head.read_bytes())
        if mutation == 'missing_hash':
            data.pop('card_sha256')
        elif mutation == 'wrong_hash':
            data['card_sha256'] = '0'*64
        else:
            data['trial_count'] = 200
        head.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(ValueError, match='index|SHA-256'):
        list(read_headers(tmp_path))


def test_p1_14_header_statistics_and_legacy_pricing_turnover():
    card = _card(metrics={'return_': dict(n=10, mean=.01, annualized_volatility=.2, hac_lag=5,
                                         hac_lag_requested=8, turnover=.4, turnover_basis='absolute position change')},
                 tradability={'priced_counts': {'top_slots': 100, 'top_1d_o2o': 99, 'top_5d_o2o': 90,
                                                'market_slots': 1000, 'market_1d_o2o': 990}})
    h = index_header(card)
    for field in ('annualized_volatility', 'hac_lag', 'hac_lag_requested'):
        assert h['metrics']['return_'][field] == card['metrics']['return_'][field]
    assert any(a['code'] == 'legacy_turnover_basis' for a in h['anomalies'])
    assert any(a['code'] == 'partially_priced_legacy_top' and a['priced_fraction'] == .9 for a in h['anomalies'])


@pytest.mark.parametrize('func', [evaluate_cross_section, evaluate_events])
def test_p2_board_fallback_warns_exactly_once(func):
    f = _panel(days=12)
    f['board'] = 'main'
    f['price_return'] = .01
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        func(f)
    assert sum('prefer PIT limit_pct' in str(w.message) for w in caught) == 1


def test_p2_mixed_object_boolean_numeric_and_exchange_aliases():
    p, k = boolean_state(pd.Series([0., 1., 'False', 'True', None, 'unknown'], dtype=object))
    assert p.tolist() == [False, True, False, True, False, False]
    assert k.tolist() == [True, True, True, True, False, False]
    f = _panel(days=1, stocks=7)
    f['exchange'] = ['SH', 'SSE', 'SZ', 'SZSE', 'BJ', 'BSE', None]
    report = data_funnel_report(f)
    assert {g['exchange']: g['rows'] for g in report['exchange_year']} == {'XSHG': 3, 'XSHE': 2, 'XBSE': 2}


@pytest.mark.parametrize('unit', ['Y', 'M', 'W'])
def test_p2_incomplete_numpy_dates_rejected(tmp_path, unit):
    ledger = Ledger(tmp_path)
    with pytest.raises(ValueError, match='date'):
        ledger.append(_card(), [.01], dates=np.array(['2025-09-01'], dtype=f'datetime64[{unit}]'))
    assert not ledger.cards()


def test_p0_1_is_st_applies_board_limit_and_resolves_unknown_alias():
    f = pd.DataFrame(dict(board=['main']*3, price_return=[.05, .049, .01],
                          is_st=[True, True, None], st=[None, True, None]))
    with pytest.warns(UserWarning):
        assert tradability_mask(f).tolist() == [False, True, False]
    with pytest.warns(UserWarning):
        assert tradability_mask(f, exclude_st=True).tolist() == [False, False, False]


def test_p0_2_missing_mark_of_still_held_asset_penalized():
    f = _panel(days=3)
    f['daily'] = .01
    f.loc[7, 'daily'] = np.nan
    f.loc[4:7, 'signal'] = np.nan
    d = evaluate_cross_section(f, horizon=2, daily_target='daily', top_k=1,
                               missing_exit_penalty=-.1)['daily']
    assert d.gross_return.iloc[1] == pytest.approx(-.05)
    assert d.excess_return.iloc[1] == pytest.approx(-.055)


def test_p0_6_valid_and_conflicting_no_attachment_calendars(tmp_path):
    ledger = Ledger(tmp_path)
    with pytest.raises(ValueError, match='conflicting card date'):
        ledger.append(_card(decision_dates=['2025-09-29'], dates=['2025-09-30']))
    ledger.append(_card(decision_dates=['2025-09-29', '2025-09-30']))
    assert ledger.headers()[0]['sample_dates'] == dict(start='2025-09-29', end='2025-09-30', n=2)


def test_p1_10_scenario_excess_requires_benchmark_not_merely_exit():
    f = _panel(days=1)
    f['benchmark'] = [.01, .01, np.nan, .01]
    f.loc[3, 'forward_return'] = np.nan
    out = evaluate_events(f, benchmark='benchmark', missing_exit_penalty=-.1)
    d, s = out['daily'], out['summary']
    assert s['event_raw_priced_n'] == 2
    assert s['event_penalty_substituted_n'] == 1
    assert s['event_scenario_priced_n'] == 2
    assert d.event_scenario_priced_n.sum() == s['event_scenario_priced_n']


def test_p2_hac_nonoverlap_and_strong_dependence_boundaries():
    alternating = np.tile([-.01, .02], 100)
    nonoverlap = statistics(alternating, horizon=20, overlap_horizon=1, hac_lag=5)
    one = statistics(alternating, horizon=1, hac_lag=5)
    overlap = statistics(alternating, horizon=20, hac_lag=5)
    assert nonoverlap['hac_se'] == one['hac_se']
    assert nonoverlap['annualized_volatility'] == pytest.approx(one['annualized_volatility']/20)
    assert one['hac_se'] < one['std']/np.sqrt(len(alternating))
    assert overlap['hac_se'] == pytest.approx(overlap['std'] * np.sqrt(20/len(alternating)))
    persistent = np.r_[np.full(100, -.01), np.full(100, .02)]
    strong = statistics(persistent, horizon=5, hac_lag=30)
    assert strong['hac_se'] > strong['std'] * np.sqrt(5/len(persistent))
    assert strong['annualized_volatility'] == pytest.approx(strong['hac_se'] * np.sqrt(len(persistent)*252)/5)


def test_p2_mixed_datetime64_partial_unit_rejected(tmp_path):
    ledger = Ledger(tmp_path)
    with pytest.raises(ValueError, match='date'):
        ledger.append(_card(), [.01, .02],
                      dates=[np.datetime64('2025-09', 'M'), np.datetime64('2025-09-30', 'D')])
