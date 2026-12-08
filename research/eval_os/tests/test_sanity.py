"""Synthetic counterexamples for the evaluation contract, not research trials."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from scipy.stats import binom

from research.eval_os.causality import verify_generator_causality
from research.eval_os.evaluate import (evaluate_cross_section, evaluate_events,
                                       evaluate_time_series, statistics, tradability_mask)
from research.eval_os.telemetry import data_funnel_report, evaluate_execution_diagnostics


@pytest.mark.parametrize('horizon', [5, 20])
def test_overlap_white_noise_calibration(horizon, capsys):
    rng = np.random.default_rng(1402 + horizon)
    trials, days = 3000, 1000
    returns = rng.normal(size=(trials, days + horizon - 1))
    cumulative = np.c_[np.zeros(trials), np.cumsum(returns, axis=1)]
    windows = cumulative[:, horizon:] - cumulative[:, :-horizon]
    t = np.array([statistics(row, horizon=horizon, hac_lag=5)['hac_t'] for row in windows])
    hits = int((np.abs(t) > 1.959963984540054).sum())
    # One-sided binomial 99% calibration bound, not a hand-picked tolerance.
    upper = int(binom.ppf(.99, trials, .05))
    with capsys.disabled():
        print(f'\nMONTE_CARLO horizon={horizon} trials={trials} days={days} '
              f'rejections={hits} false_positive_rate={hits/trials:.6f} nominal=0.05 upper99={upper/trials:.6f}')
    assert hits <= upper
    stats = statistics(windows[0], horizon=horizon)
    assert stats['hac_se'] >= np.sqrt(horizon * stats['std']**2 / days) - 1e-14
    assert stats['annualized_volatility'] == pytest.approx(stats['hac_se'] * np.sqrt(days*252)/horizon)


def _panel(days=30, stocks=100):
    codes = [f'60{i:04}.XSHG' if i < stocks//2 else f'00{i:04}.XSHE' for i in range(stocks)]
    return pd.DataFrame(dict(date=np.repeat(pd.bdate_range('2024-01-02', periods=days), stocks),
                             asset=np.tile(codes, days), signal=np.tile(np.arange(stocks), days).astype(float),
                             forward_return=np.tile(np.arange(stocks)/10000, days)))


def test_future_poison_caught_but_evaluator_positive_control():
    frame = _panel()
    frame['signal'] = frame.forward_return
    out = evaluate_cross_section(frame, top_k=10)
    assert out['summary']['rank_ic']['mean'] == pytest.approx(1.)
    assert out['summary']['top_excess']['mean'] > 0
    with pytest.raises(ValueError, match='forbidden label'):
        verify_generator_causality(lambda d: d.forward_return, frame, [frame.date.iloc[1000]])


def test_data_funnel_exchange_year_all_true_and_bool_strings():
    a = _panel(days=4)
    b = a.assign(date=a.date + pd.offsets.DateOffset(years=1))
    frame = pd.concat([a, b], ignore_index=True)
    frame['st'] = np.where(frame.asset.str.endswith('XSHG'), 'True', 'False')
    frame['halted'] = 'False'
    frame.loc[0, 'halted'] = 'unknown'
    out = evaluate_cross_section(frame, exclude_st=True)
    report = out['summary']['data_funnel']
    assert report['rows'] == 800 and report['valid_rows'] == 400
    assert {a['year'] for a in report['anomalies'] if a['code'] == 'all_true' and a['field'] == 'st'} == {2024, 2025}
    assert {g['daily_mean_effective_assets'] for g in report['exchange_year'] if g['exchange'] == 'XSHE'} == {50.}
    assert any(a['code'] == 'unknown_boolean_state' for a in report['anomalies'])
    assert out['daily'].eligible_n.eq(50).all()
    # Anomaly persists even when ST intentionally stays in the universe.
    report = data_funnel_report(frame)
    assert any(a['code'] == 'all_true' for a in report['anomalies'])
    assert report['valid_rows'] == 799


def test_sparse_events_not_zero_fill_and_cash_idle():
    frame = _panel(days=10)
    frame['signal'] = 0.
    triggered = (frame.date == frame.date.min()) & frame.asset.str.endswith('XSHE')
    frame.loc[frame.index[triggered][:4], 'signal'] = 1.
    # 96% zero on the active date; other days have no trigger at all.
    cross = evaluate_cross_section(frame, top_q=.1)
    assert cross['daily'].iloc[0]['top_tied_or_zero_share'] == pytest.approx(.6)
    assert any(a['code'] == 'top_tied_or_zero' for a in cross['summary']['data_funnel']['anomalies'])
    event = evaluate_events(frame, horizon=5, cost_bps=(0, 2, 5))
    s, d = event['summary'], event['daily']
    assert s['event_count'] == 4 and s['event_hit_rate'] == 1.
    assert d.event_n.tolist() == [4] + [0]*9
    assert s['max_concurrent_events'] == 4
    assert s['max_single_asset_event_share'] == .25 and s['max_single_day_event_share'] == 1.
    assert s['capital_utilization'] == pytest.approx(.1)
    assert d.two_way_turnover.sum() == pytest.approx(.4)
    np.testing.assert_allclose(d['cost.0.0.net_excess'] - d['cost.5.0.cost'], d['cost.5.0.net_excess'])


def test_event_four_percent_each_day_and_no_event_case():
    frame = _panel(days=5)
    frame['signal'] = (frame.signal >= 96).astype(float)
    result = evaluate_events(frame, horizon=1)
    assert result['summary']['event_count'] == 20
    assert result['summary']['mean_daily_events'] == 4
    assert result['summary']['event_hit_rate'] == 1
    frame['signal'] = 0.
    empty = evaluate_events(frame)
    assert empty['summary']['event_count'] == 0
    assert empty['summary']['event_hit_rate'] is None
    assert empty['daily'].gross_return.eq(0).all()


def test_outlier_fwl_winsor_and_target_specific_attribution():
    frame = _panel(days=5)
    rng = np.random.default_rng(4)
    x = rng.normal(size=len(frame))
    frame['style'] = rng.normal(size=len(frame))
    frame['signal'] = x + frame['style'] * .1
    frame['o2o'] = x * .01
    frame['forward_return'] = -frame.o2o
    frame.loc[::100, 'signal'] = 1e14
    clean = evaluate_cross_section(frame, target='o2o', styles=['style'], top_k=10)
    raw = evaluate_cross_section(frame, target='o2o', styles=['style'], top_k=10, fwl_winsor=None)
    opposite = evaluate_cross_section(frame, target='forward_return', styles=['style'], top_k=10)
    assert clean['summary']['residual_ic']['mean'] > .8
    assert abs(raw['summary']['residual_ic']['mean']) < .3
    assert clean['summary']['residual_ic']['mean'] == pytest.approx(-opposite['summary']['residual_ic']['mean'])
    assert clean['summary']['top_excess']['mean'] == pytest.approx(-opposite['summary']['top_excess']['mean'])
    for leg in ['all_including_st', 'ex_st', 'central', 'central_days']:
        assert clean['summary'][leg+'.top_excess']['mean'] == pytest.approx(-opposite['summary'][leg+'.top_excess']['mean'])


def test_pit_limit_regime_open_block_and_missing_exit():
    f = pd.DataFrame(dict(date=['2020-08-21', '2020-08-24', '2020-08-24'],
                          board=['chinext']*3, price_return=[.1, .1, .02],
                          open_limit_up=[False, False, True]))
    with pytest.warns(UserWarning, match='PIT limit_pct'):
        assert tradability_mask(f).tolist() == [False, True, False]
    f['limit_pct'] = .2
    f['buy_blocked'] = [True, False, False]
    assert tradability_mask(f).tolist() == [False, True, False]
    panel = _panel(days=2)
    panel.loc[[99, 100], 'forward_return'] = np.nan
    out = evaluate_cross_section(panel, top_k=2)
    d, s = out['daily'], out['summary']
    assert d.iloc[0].top_missing_exit_n == 1 and d.iloc[1].bottom_missing_exit_n == 1
    assert s['top_missing_exit_rate'] == .25 and s['bottom_missing_exit_rate'] == .25
    assert np.isnan(d.iloc[0].gross_return)  # no silent renormalization in cost accounting
    penalized = evaluate_cross_section(panel, top_k=2, missing_exit_penalty=-.1)
    assert penalized['daily'].iloc[0].top == pytest.approx((.0098-.1)/2)
    assert penalized['daily'].iloc[0].gross_return == pytest.approx((.0098-.1)/2)
    assert penalized['summary']['top_missing_exit_n'] == 1


@pytest.mark.parametrize('cadence', [1, 5, 20])
def test_staggered_20d_turnover_and_cost_identity(cadence):
    frame = _panel(days=60, stocks=60)
    # Rotate disjoint single-stock top picks. Exact one-sleeve churn after warmup.
    frame['signal'] = np.where(np.tile(np.arange(60), 60) == np.repeat(np.arange(60), 60), 1., 0.)
    frame['forward_return'] = .02
    frame['day_return'] = .001
    out = evaluate_cross_section(frame, horizon=20, rebalance_every=cadence, top_k=1,
                                 daily_target='day_return', cost_bps=(0, 2, 5, 20))
    d, s = out['daily'], out['summary']
    np.testing.assert_allclose(d.two_way_turnover, 2*d.one_way_turnover)
    assert d.two_way_turnover.max() <= 2/(20//cadence) + 1e-12
    assert d.capital_utilization.iloc[19:].eq(1.).all() or np.allclose(d.capital_utilization.iloc[19:], 1.)
    assert d.gross_return.iloc[-1] == pytest.approx(.001)
    assert s['excess_break_even_bps'] == pytest.approx(0., abs=1e-10)
    for bps in (2., 5., 20.):
        np.testing.assert_allclose(d[f'cost.{bps}.cost'], d.two_way_turnover * bps * 1e-4)
        np.testing.assert_allclose(d['cost.0.0.net_gross'] - d[f'cost.{bps}.cost'], d[f'cost.{bps}.net_gross'])
        np.testing.assert_allclose(d['cost.0.0.net_excess'] - d[f'cost.{bps}.cost'], d[f'cost.{bps}.net_excess'])
    # Same holder corresponds to no replacement cost after ramp-up.
    frame['signal'] = np.tile(np.arange(60), 60)
    constant = evaluate_cross_section(frame, horizon=20, top_k=1)
    assert np.allclose(constant['daily'].two_way_turnover.iloc[20:], 0.)
    assert 'not realized daily P&L' in constant['summary']['return_basis']


def test_single_etf_fee_ladder_beta_removed():
    frame = pd.DataFrame(dict(date=pd.bdate_range('2024-01-02', periods=4),
                              signal=[1., 0., 1., 1.], forward_return=[.01, .01, .02, .03]))
    out = evaluate_time_series(frame, cost_bps=(0, 2, 5))
    d, s = out['daily'], out['summary']
    assert list(s['cost_ladder']) == ['0.0', '2.0', '5.0']
    assert s['gross_break_even_bps'] == pytest.approx(.06*1e4/3)
    assert s['excess_break_even_bps'] == pytest.approx(-.01*1e4/3)
    np.testing.assert_allclose(d['cost.2.0.net_excess'], d.excess-d.two_way_turnover*.0002)
    assert s['cost_ladder']['2.0']['net_excess']['hac_t'] is not None


def test_execution_diagnostics_unknown_and_adverse_selection():
    frame = pd.DataFrame(dict(touched=[True, True, False, None, False], filled=[True, False, False, None, True],
                              forward_return=[-.02, .03, .01, .04, -.05]))
    s = evaluate_execution_diagnostics(frame)
    assert s['touch_rate'] == .4 and s['fill_rate'] == .4
    assert s['unknown_state_rate'] == .2 and s['effective_coverage'] == .6
    assert s['inconsistent_state_n'] == 1
    assert s['adverse_selection'] == pytest.approx(-.04)


def test_explicit_event_column_without_continuous_signal():
    frame = _panel(days=3).drop(columns='signal')
    frame['event'] = False
    frame.loc[[99, 199], 'event'] = True
    result = evaluate_events(frame, event='event')
    assert result['summary']['event_count'] == 2
    assert result['daily'].event_n.tolist() == [1, 1, 0]


def test_attribution_same_target_and_paired_missing_rows():
    frame = _panel(days=3)
    frame['o2o'] = frame.forward_return
    frame['overnight'] = .3 * frame.o2o
    frame['intraday'] = .7 * frame.o2o
    frame.loc[99, 'o2o'] = np.nan
    frame['forward_return'] = -frame.forward_return
    result = evaluate_cross_section(frame, target='o2o', overnight='overnight', intraday='intraday', top_k=2)
    d = result['daily']
    np.testing.assert_allclose(d['overnight.top']+d['intraday.top'], d['attribution_target.top'])
    np.testing.assert_allclose(d['attribution_residual.top'], 0., atol=1e-15)
    assert result['summary']['attribution_columns']['target'] == 'o2o'


def test_intraday_effective_assets_distinct_per_day():
    frame = _panel(days=2, stocks=10)
    second = frame.assign(date=frame.date+pd.Timedelta(hours=1))
    report = data_funnel_report(pd.concat([frame, second], ignore_index=True))
    assert all(g['daily_mean_effective_assets'] == 5 for g in report['exchange_year'])


def test_short_missing_exit_penalty_is_loss_not_gain():
    frame = pd.DataFrame(dict(date=['2024-01-02', '2024-01-03'],
                              signal=[-1., 0.], forward_return=[np.nan, .01]))
    result = evaluate_time_series(frame, missing_exit_penalty=-.1, cost_bps=(0, 2))
    assert result['daily'].iloc[0].gross_return == -.1
    assert np.isnan(result['daily'].iloc[0].excess_return)
    assert result['summary']['missing_exit_n'] == 1
