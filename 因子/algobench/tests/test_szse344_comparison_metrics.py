from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.ml.szse344_comparison_metrics import (
    apply_holm, compare_scores, market_strata, paired_blocks, paired_hac, path_risk,
)


def test_hac_keeps_missing_day_distance_and_multiplicity():
    old = [0, 0, np.nan, 0, 0, 0]
    new = [1, 3, 99, 5, 7, 9]
    observed = paired_hac(old, new, lags=(1, 2))
    assert observed['mean'] == 5 and observed['n'] == 5
    assert observed['lags']['1']['overlaps'] == [5,3]
    assert observed['lags']['2']['overlaps'] == [5,3,2]
    assert observed['lags']['1']['se'] == pytest.approx(np.sqrt((40+16)/20))
    lane = {'hac': {'lags': {'5': {'p_normal': .001}}}}
    family = apply_holm({('G1','morning'): {'lanes': {'L5': lane}}})
    assert len(family) == 28 and family['G1/morning/L5'] == pytest.approx(.028)


def test_path_and_paired_time_blocks_keep_missing_and_pairing():
    returns = np.array([.10,-.20,np.nan,-.10,.02,-.01,.02,-.01,.02,-.01,.02])
    profile = path_risk(returns)
    assert profile['wealth'][:5] == [1.1, pytest.approx(.88), None, .9, .918]
    assert profile['max_drawdown'] == pytest.approx(-.20)
    assert profile['loss_streak'] == 1
    intervals = paired_blocks(returns, returns, length=3, repeats=40)
    assert all(x['ci95'] == [0.,0.] for x in intervals.values())


def test_market_state_uses_lag_and_pre_oof_cutoff():
    dates = pd.date_range('2024-01-01', periods=45).strftime('%Y-%m-%d')
    proxy = pd.Series(np.sin(np.arange(45)), index=dates)
    folds = [SimpleNamespace(fold_id='fold', validation_dates=dates[33:])]
    first, cutoff = market_strata(proxy, folds)
    changed = proxy.copy()
    changed.loc[dates[33]:] = 999
    second, changed_cutoff = market_strata(changed, folds)
    assert cutoff == changed_cutoff
    assert first.iloc[0].to_dict() == second.iloc[0].to_dict()


def test_one_prediction_pass_yields_aligned_returns_trade_and_rank_diagnostics():
    days = ['2024-07-01', '2024-07-02']
    codes = np.array([f'{i:06d}' for i in range(100)])
    raw = np.linspace(-.01,.01,len(codes))
    blocks = [SimpleNamespace(trade_date=date.fromisoformat(d), size=len(codes),
        stock_codes=codes, raw_return=raw, no_long=np.zeros(len(codes), bool),
        no_short=np.zeros(len(codes), bool), short_return=-raw, mid_return=raw+.001) for d in days]
    old = [-raw, -raw]
    new = [raw, raw]
    state = pd.DataFrame({'fold':['f1','f1']}, index=days)
    extras = {d: pd.DataFrame(dict(industry=['industry']*len(codes), window_turnover=np.arange(len(codes))),
                              index=codes) for d in days}
    result = compare_scores(blocks,old,new,strata=state,extra=extras,bootstrap=False)
    assert result['lanes']['L5']['delta']['mean_bp'] > 0
    assert set(result['lanes']) == {'L1','L5','L10','L20','A1','A5','A10','A20'}
    assert result['profiles']['new']['rank'][days[0]]['rank_ic'] == pytest.approx(1.)
    assert result['profiles']['new']['execution'][days[0]]['winning_trades'] == 1
    assert result['profiles']['new']['execution'][days[0]]['exposure']['industry'] == {'industry':5}
    assert result['profiles']['new']['replacement'][1] == 0.
    change = result['selection_changes'][days[0]]
    assert change['jaccard'] == 0.
    assert sum(change['contribution'].values()) * 10000 == pytest.approx(result['lanes']['L5']['delta']['mean_bp'])
    assert result['extra_cost_L5']['new']['5']['mean_bp'] == pytest.approx(result['lanes']['L5']['new']['mean_bp']-5)
