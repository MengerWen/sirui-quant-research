import ast
import json
import math
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd
import psutil
import pytest

from research.eval_os.causality import verify_generator_causality, verify_label_poison
from research.eval_os.evaluate import evaluate_cross_section, evaluate_time_series, statistics, tradability_mask


def test_5000_by_501_full_layer1_smoke():
    start = perf_counter()
    stocks, days = 5000, 501
    n = stocks * days
    rng = np.random.default_rng(23)
    score = rng.standard_normal(n, dtype=np.float32)
    style = rng.standard_normal(n, dtype=np.float32)
    r = .001 * score + .01 * rng.standard_normal(n, dtype=np.float32)
    frame = pd.DataFrame(dict(date=np.repeat(pd.bdate_range('2023-01-02', periods=days), stocks),
        asset=np.tile(np.arange(stocks, dtype=np.int32), days), signal=score, forward_return=r,
        industry=np.tile(np.arange(stocks, dtype=np.int32) % 20, days), style=style,
        st=rng.random(n) < .02, halted=pd.array(rng.random(n) < .01, dtype='boolean'),
        listing_days=np.full(n, 300, dtype=np.int16), limit_pct=np.tile(np.resize([.1, .2, .3], stocks), days),
        price_return=np.clip(style * .01, -.09, .09), overnight=r * .3, intraday=r * .7,
        r5m=r * .1, r20d=r + .01 * rng.standard_normal(n, dtype=np.float32)))
    frame.loc[::5000, 'halted'] = pd.NA
    frame.loc[::7500, 'signal'] = np.inf
    frame.loc[::11000, 'forward_return'] = np.nan
    prepared = perf_counter()
    result = evaluate_cross_section(frame, top_k=100, industry='industry', styles=['style'],
        decay={'5m': 'r5m', '20d': 'r20d'}, decay_horizons={'20d': 20}, overnight='overnight', intraday='intraday')
    elapsed = perf_counter() - prepared
    info = psutil.Process().memory_info()
    if hasattr(info, 'peak_wset'):
        peak = info.peak_wset
    else:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    print('SMOKE_JSON=' + json.dumps(dict(stocks=stocks, days=days, rows=n, data_seconds=prepared-start,
        evaluation_seconds=elapsed, total_seconds=perf_counter()-start, process_peak_rss_bytes=peak)), flush=True)
    daily, summary = result['daily'], result['summary']
    assert len(daily) == days and daily['eligible_n'].min() > 4800
    assert daily['residual_ic'].notna().all() and daily['decay.5m.ic'].notna().all()
    assert daily['decay.20d.top'].notna().all() and daily['central.spread'].notna().all()
    assert summary['overnight_split'] == 'provided' and summary['st_split'] == 'provided'
    assert summary['residual_ic']['mean'] > 0 and summary['residual_ic']['hac_t'] > 0
    assert 'annualized_ir' not in summary['decay.5m.ic'] and summary['decay.20d.ic']['hac_lag'] >= 19
    assert 0 < summary['top5_positive_contribution_share'] < 1
    assert summary['effective_holdings']['mean'] == 100
    assert json.dumps(summary, allow_nan=False)


def test_generator_truncation_and_poison():
    data = pd.DataFrame(dict(date=pd.bdate_range('2024-01-01', periods=30), price=np.arange(30.)**2))
    data['forward_return'] = data.price.shift(-1) - data.price
    cutoffs = data.date.iloc[[3, 12, 25]]
    assert verify_generator_causality(lambda d: d.price.rolling(3).mean(), data, cutoffs)
    with pytest.raises(ValueError, match='causal_leak: prefix'):
        verify_generator_causality(lambda d: d.price.shift(-1), data, cutoffs)
    with pytest.raises(ValueError, match='causal_leak: forbidden label'):
        verify_generator_causality(lambda d: d.forward_return, data, cutoffs)
    with pytest.raises(ValueError, match='causal_leak'):
        verify_label_poison(lambda d: d.forward_return, data)
    with pytest.raises(ValueError, match='proper cutoff|leave both'):
        verify_generator_causality(lambda d: d.price, data, [data.date.max()])


def _panel(days=10, stocks=20):
    return pd.DataFrame(dict(date=np.repeat(pd.bdate_range('2024-01-01', periods=days), stocks),
        asset=np.tile(np.arange(stocks), days), signal=np.tile(np.arange(stocks, dtype=float), days),
        forward_return=np.tile(np.arange(stocks, dtype=float) / 1000, days)))


def test_missing_and_inf_keep_all_days_and_do_not_select_on_future_labels():
    data = _panel()
    data.loc[0, 'signal'] = np.nan
    data.loc[21, 'signal'] = np.inf
    data.loc[18, 'forward_return'] = np.inf  # a selected stock; do not replace it with number 17
    data.loc[42, 'forward_return'] = np.nan
    result = evaluate_cross_section(data, top_k=2, winsor=None, decay={'custom-unit': data.forward_return})
    daily = result['daily']
    assert len(daily) == 10 and daily.ic.notna().all()
    assert daily.iloc[0]['top'] == .019 and daily.iloc[0]['top_priced_n'] == 1
    assert daily.iloc[0]['eligible_n'] == 19 and daily.iloc[0]['priced_n'] == 18
    assert daily['turnover'].iloc[1:].eq(0).all()  # label missingness never changes selection
    np.testing.assert_allclose(daily['ic'], daily['decay.custom-unit.ic'])
    assert daily['rank_ic'].eq(1).all() or np.allclose(daily['rank_ic'], 1)
    assert result['summary']['overnight_split'] == 'not_provided'
    data.loc[data.date == data.date.iloc[40], 'signal'] = np.nan
    daily = evaluate_cross_section(data, top_k=2)['daily']
    assert len(daily) == 10 and daily.iloc[2]['eligible_n'] == 0
    np.testing.assert_allclose(daily['two_way_turnover'].iloc[2:4], [1., 1.])  # cash exit then re-entry


def test_halted_nullable_st_listing_and_all_board_limits():
    data = pd.DataFrame(dict(halted=pd.array([False, None, True, False, False, False, False, False, False, False], dtype='boolean'),
        st=[False, False, False, True, False, False, False, False, False, False],
        listing_days=[100, 100, 100, 100, 20, 100, 100, 100, 100, 100],
        board=['main', 'main', 'main', 'main', 'main', 'main', 'star', 'bse', 'chinext', 'star'],
        price_return=[.03, .01, .01, .04, .01, .1, -.2, .3, .199, np.nan]))
    assert tradability_mask(data).tolist() == [True, False, False, True, False, False, False, False, True, False]
    assert tradability_mask(data, exclude_st=True).tolist() == [True, False, False, False, False, False, False, False, True, False]
    assert tradability_mask(pd.DataFrame({'halted': [None, np.nan, False]})).tolist() == [False, False, True]
    assert tradability_mask(pd.DataFrame({'limit_up': [True, False, None]})).tolist() == [False, True, False]


def _legacy_primitives():
    # Isolate only the approved functions from their coupled old module imports.
    source = Path(__file__).resolve().parents[3] / '因子/algobench/src/algobench/ml/szse344_comparison_metrics.py'
    tree = ast.parse(source.read_text(encoding='utf-8'))
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in
                 ('paired_hac', 'rank_quality', 'longest_run', 'path_risk')]
    scope = dict(np=np, pd=pd, math=math, ContractError=ValueError)
    exec(compile(tree, str(source), 'exec'), scope)
    return scope


def test_clean_statistics_match_approved_primitives():
    old = _legacy_primitives()
    r = np.array([.1, -.2, np.nan, -.1, .02, -.01, .02, -.01, .02])
    reference = old['paired_hac'](np.zeros(len(r)), r, lags=(3,))['lags']['3']
    assert statistics(r, hac_lag=3)['hac_t'] == pytest.approx(reference['t'])
    assert statistics(r, hac_lag=3)['hac_se'] == pytest.approx(reference['se'])
    frame = _panel(days=1, stocks=20)
    frame['signal'] = np.repeat(np.arange(10.), 2)
    ref = old['rank_quality'](frame.signal, frame.forward_return)
    day = evaluate_cross_section(frame, quantiles=10)['daily'].iloc[0]
    assert day.rank_ic == pytest.approx(ref['rank_ic'])
    np.testing.assert_allclose(day[[f'q{j}' for j in range(1, 11)]].to_numpy(float), ref['decile_returns'])
    frame = pd.DataFrame(dict(date=pd.bdate_range('2024-01-01', periods=len(r)), signal=1., forward_return=r))
    assert evaluate_time_series(frame)['summary']['return_']['max_drawdown'] == pytest.approx(old['path_risk'](r)['max_drawdown'])


@pytest.mark.parametrize('direction', [-1, 1])
def test_fwl_residual_ic_and_own_hac_sign(direction):
    frame = _panel(days=60, stocks=60)
    rng = np.random.default_rng(32)
    frame['industry'] = frame.asset % 3
    frame['style'] = rng.normal(size=len(frame))
    x = rng.normal(size=len(frame))
    amplitude = np.repeat(np.linspace(.1, 1., 60), 60)
    frame['signal'] = 5 * frame.industry + 3 * frame['style'] + x
    frame['forward_return'] = -direction * 4 * frame.industry + 2 * frame['style'] + direction * amplitude * x + rng.normal(size=len(frame))
    result = evaluate_cross_section(frame, industry='industry', styles=['style'], winsor=None, fwl_winsor=None, horizon=5, hac_lag=1)
    residual = []
    for _, day in frame.groupby('date'):
        design = np.column_stack([np.eye(3)[day.industry], day['style']])
        xy = day[['signal', 'forward_return']].to_numpy()
        z = xy - design @ np.linalg.pinv(design) @ xy
        residual.append(np.corrcoef(z.T)[0, 1])
    np.testing.assert_allclose(result['daily']['residual_ic'], residual, atol=1e-12)
    stats = result['summary']['residual_ic']
    old = _legacy_primitives()['paired_hac'](np.zeros(60), residual, lags=(4,))['lags']['4']
    se = max(old['se'], np.sqrt(5 * np.var(residual, ddof=1) / len(residual)))
    assert stats['hac_lag'] == 4 and stats['hac_t'] == pytest.approx(np.mean(residual) / se)
    assert np.sign(stats['hac_t']) == direction and np.sign(stats['mean']) == direction
    assert np.sign(result['summary']['ic']['mean']) == -direction


def test_overlap_annualization_and_timeseries_analytics():
    rng = np.random.default_rng(12)
    r = rng.normal(.0008, .01, 6000)
    h = 5
    overlapping = np.convolve(r, np.ones(h), 'valid')
    frame = pd.DataFrame(dict(date=pd.bdate_range('1999-01-01', periods=len(overlapping)), signal=1., forward_return=overlapping))
    one = statistics(r, hac_lag=0)
    five = evaluate_time_series(frame, horizon=h, hac_lag=0)['summary']['return_']
    assert five['hac_lag'] == 4
    assert five['sharpe'] == pytest.approx(one['annualized_ir'], rel=.12)
    assert five['annualized_volatility'] == pytest.approx(one['annualized_volatility'], rel=.12)
    assert five['annualized_return'] == pytest.approx(np.expm1(252 * np.mean(np.log1p(r))), rel=.12)
    assert five['path_basis'] == 'daily_equivalent_log_proxy'
    data = pd.DataFrame(dict(date=pd.bdate_range('2024-01-01', periods=4), signal=[1., 0., -1., 1.],
        forward_return=[.1, -.3, .05, .02], overnight=[.01, -.3, .01, .01], intraday=[.09, 0., .04, .01]))
    result = evaluate_time_series(data, overnight='overnight', intraday='intraday')
    stats = result['summary']['return_']
    assert stats['total_return'] == pytest.approx(1.1 * .95 * 1.02 - 1)
    assert stats['max_drawdown'] == pytest.approx(-.05)
    assert stats['win_rate'] == .5 and stats['payoff_ratio'] == pytest.approx(1.2)
    assert stats['turnover'] == pytest.approx(5/4)
    assert stats['break_even_bps'] == pytest.approx(1e4 * (.1 - .05 + .02) / 5)
    assert result['summary']['overnight_split'] == 'provided'
    assert result['summary']['overnight_excess']['mean'] > result['summary']['intraday_excess']['mean']


def test_st_and_tail_attribution_exposes_pure_st_avoidance():
    frame = _panel(days=8, stocks=20)
    frame['st'] = frame.asset < 4
    frame['signal'] = (~frame.st).astype(float)
    frame['forward_return'] = np.where(frame.st, -.08, .002)
    frame['overnight'] = np.where(frame.st, -.082, 0.)
    frame['intraday'] = .002
    result = evaluate_cross_section(frame, top_k=3, overnight='overnight', intraday='intraday', tail_q=.25)
    s = result['summary']
    assert s['all_including_st.spread']['mean'] == pytest.approx(.082)
    assert s['ex_st.spread']['mean'] == pytest.approx(0.)
    assert s['ex_st.top_excess']['mean'] == pytest.approx(0.)
    assert s['central.spread']['mean'] is None  # extreme bottom tail has no priced central member
    assert s['overnight.spread']['mean'] == pytest.approx(.082)
    assert s['intraday.spread']['mean'] == pytest.approx(0.)
