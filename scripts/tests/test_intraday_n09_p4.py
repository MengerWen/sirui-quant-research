import numpy as np
import pandas as pd
import pytest

import run_intraday_n09_p4 as n09
from run_intraday_r05_attribution import tail_members
from run_intraday_r05_followup_prices import bands


def panel(net_bp):
    scores = np.arange(100, dtype=float)
    scores[94] = scores[95]
    frame = pd.DataFrame(dict(code=[f'{i:06}' for i in range(len(scores))], score=scores,
                              f2_prepared_candidate=True, old_inventory_positive=True))
    frame['band'], frame['tail'] = bands(frame), tail_members(frame)
    quote = (net_bp / 1e4 + n09.BUY_FEE + n09.SELL_FEE) / (1 - n09.SELL_FEE)
    frame['mid'], frame['long_gross'], frame['long_net'] = quote + .0002, quote, net_bp / 1e4
    frame['long_entry_fraction'], frame['long_exit_fraction'], frame['vwap'] = 1., .9, np.nan
    return frame


def test_top5_ties_quote_missingness_and_inventory_correction():
    frame = panel(3.)
    frame.loc[96, ['long_gross', 'long_net']] = np.nan
    frame.loc[97, 'mid'] = np.nan
    actual = n09.day_stats(frame, {'000098'})
    assert actual['n'].sum() == 100
    assert actual['n'][:3].sum() == 6
    assert actual['valid'][:3].sum() == 4
    assert actual['quote'][:3].sum() == 5
    assert actual['old'][:3].sum() == 5
    assert actual['sums'][:, -1].sum() == pytest.approx(98 * 3.)


def test_prior_day_update_and_freeze_and_true_zero_days(monkeypatch):
    monkeypatch.setattr(n09, 'MIN_HISTORY_DAYS', 1)
    dates = ['2025-09-29', '2025-09-30', '2025-10-09', '2026-07-01']
    daily = {('sse', 'morning', day): n09.day_stats(panel(value), ())
             for day, value in zip(dates, [6., -8., 50., 100.], strict=True)}
    calibration, opportunities = n09.evaluate_cell(daily, dates, 'sse', 'morning')
    df = pd.DataFrame(calibration).query('band == 2')
    np.testing.assert_allclose(df.expected_net_bp, [np.nan, 6., -1., -1.])
    assert df.fit_last_label_date.tolist() == ['', dates[0], dates[1], dates[1]]
    gated = pd.DataFrame(opportunities).query('policy == "net_gt_0bp"')
    assert gated.selected.tolist() == [0, 100, 0, 0]
    assert gated.zero_opportunity.tolist() == [False, False, True, True]
    assert gated.near_opportunities.tolist() == [0, 0, 100, 100]


def test_period_difference_has_policy_minus_reference_sign():
    frame = panel(8.)
    top = panel(-6.)
    frame.loc[frame['tail'].eq(1), ['mid', 'long_gross', 'long_net']] = top
    dates = pd.date_range('2024-07-01', periods=28, freq='B').strftime('%Y-%m-%d')
    day = n09.day_stats(frame, ())
    events = {('sse', 'morning', date): day for date in dates}
    bands_, daily = n09.evaluate_cell(events, dates, 'sse', 'morning')
    _, policies = n09.period_tables(pd.DataFrame(bands_), pd.DataFrame(daily))
    result = policies.set_index('policy').loc['net_gt_5bp']
    assert result.paired_top5_days == 8
    assert result.vs_top5_net_bp == pytest.approx(14.)
    assert result.net_bp_mae == pytest.approx(0.)
