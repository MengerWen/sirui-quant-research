"""Contract checks for role-specific candidate diagnostics."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
import pytest
from scipy.stats import spearmanr

import evaluate_candidate_diagnostics as runner
from candidate_diagnostic_statistics import (conditioner_day, residual_ic, control_day,
    group_ids, independent_check, market_summary, signal_signs, direction_comparison,
    compact_summary, restore_summary)
from algobench.formal_raw_bank_evaluation import quantile_groups


@pytest.mark.parametrize('count', [3, 5, 10, 40])
def test_ties_constant_groups_and_conservation(count):
    x = np.repeat([0., 1., 4.], [13, 34, 7])
    ranks = pd.Series(x).rank(method='average', pct=True).to_numpy()
    expected = np.minimum(count-1, np.ceil(count*ranks).astype(int)-1)
    np.testing.assert_array_equal(quantile_groups(x, count), expected)
    ids, labels, counts = group_ids(np.r_[x, np.nan], count)
    assert counts.sum() == len(x)+1
    assert counts[-1] == 1
    assert len(np.unique(quantile_groups(np.ones(80), count))) == 1


def sample():
    rng = np.random.default_rng(615)
    n = 420
    value = np.repeat(np.arange(7), n//7).astype(float)
    signals = rng.normal(size=(n, 6)) + value[:, None]*.15
    returns = rng.normal(size=(n, 3)) + signals[:, :1]*.2
    signals[::17, 0] = np.nan
    returns[::19, 1] = np.nan
    value[::23] = np.nan
    return value, signals, returns


def test_conditioner_keeps_empty_groups_and_uses_minimum_thirty_pairs():
    value, signals, returns = sample()
    result = conditioner_day(value, signals, returns)
    assert sum(result['counts']) == np.isfinite(value).sum()
    assert independent_check(value, signals, returns, role='conditioner')['passed']
    empty = conditioner_day(np.ones(70), signals[:70], returns[:70])
    assert np.isnan(empty['groups'][0]).all()
    small = conditioner_day(np.arange(100.), signals[:100], returns[:100])
    assert np.isnan(small['groups']).all()


@pytest.mark.parametrize('categorical', [False, True])
def test_residuals_match_explicit_dummy_regression_on_paired_names(categorical):
    value, signals, returns = sample()
    if categorical:
        value = np.array(['ordinary', 'unknown', None, 'missing']*105, object)
    result = control_day(value, signals, returns, categorical=categorical)
    for j in range(6):
        for h in range(3):
            pair = np.isfinite(signals[:, j]) & np.isfinite(returns[:, h])
            assert sum(result['counts'][f'{j}:{h}']['counts']) == pair.sum()
    assert independent_check(value, signals, returns, role='control', categorical=categorical)['passed']
    if categorical:
        assert {'unknown', 'missing', '缺失'} <= result['categories'].keys()
    else:
        pair = np.isfinite(value) & np.isfinite(signals[:, 0])
        assert result['exposure'][0] == pytest.approx(spearmanr(value[pair], signals[pair, 0]).statistic)


def test_demeaning_uses_signal_label_mask_before_computing_deciles():
    x = np.arange(120.)
    signals = (x*x)[:, None]
    returns = np.sin(x)[:, None]
    returns[60:] = np.nan
    result = residual_ic(x, signals, returns)
    counts = result['counts']['0:0']['counts']
    assert counts == [6]*10+[0]
    assert independent_check(x, signals, returns, role='control')['passed']


def test_market_ties_daily_sign_and_welch_are_explicit():
    raw = np.array([-.1, -.2, -.3, np.nan, .1, -.4])[:, None, None]
    signs = signal_signs(raw)
    assert signs[0, 0] == -1
    values = np.array([0., 0., 1., 2., 3., np.nan])
    result = market_summary(values, raw*signs, raw[:, 0])
    assert sum(result['counts'])+result['missing_days'] == len(values)
    assert result['daily_groups'][0] == result['daily_groups'][1]
    assert result['missing_days'] == 1
    assert result['unique_values'] == 4
    const = market_summary(np.ones(6), raw, raw[:, 0])
    assert np.isnan(const['differences'][0][0]['welch_t'])
    assert np.isnan(const['correlations'][0][0]['spearman'])
    subset = market_summary(values[2:], raw[2:]*signs, raw[2:, 0], fixed_groups=result['daily_groups'][2:])
    np.testing.assert_array_equal(subset['daily_groups'], result['daily_groups'][2:])


def test_authorized_calendar_excludes_test_before_any_computation():
    dates = ['2023-12-29','2024-01-02','2025-09-30','2025-10-09','2026-01-05']
    assert runner.bounded_dates(dates, '2024-01-02','2025-09-30') == dates[1:3]
    with pytest.raises(ValueError, match='authorization'):
        runner.bounded_dates(dates, '2024-01-02','2025-10-09')


def test_key_substitution_rejected_and_missing_label_remains_missing():
    keys = pd.DataFrame(dict(date=['2024-01-02']*2, code=['000001','000002']))
    source = keys.copy().assign(x=[1.,2.]);source.loc[1,'code'] = '000003'
    with pytest.raises(ValueError, match='keys differ'):
        runner.align_keys(keys, source, ['x'])
    result = runner.align_keys(keys, source, ['x'], exact=False)
    assert len(result) == 2 and np.isnan(result.x.iloc[1])


def test_imported_labels_use_signed_global_manifest_without_source_sidecars(tmp_path, monkeypatch):
    import json
    day='2024-01-02'
    root=tmp_path/'import';(root/'labels').mkdir(parents=True)
    payload=root/'labels'/f'{day}.parquet'
    payload.write_bytes(b'signed label payload')
    row=dict(date=day,path='/producer/labels/'+day+'.parquet',sha256=runner.sha(payload.read_bytes()),
             contract_sha256=runner.sha(json.dumps(runner.CONTRACT,sort_keys=True).encode()),
             sources=[dict(date=day,sha256='raw-minute-source-hash')])
    manifest=root/'labels.json';manifest.write_text(json.dumps(dict(days=[row],dates=[day],complete=True,contract=runner.CONTRACT)),encoding='utf-8')
    monkeypatch.setattr(runner,'LABEL_SHA',runner.sha(manifest.read_bytes()))
    actual=runner.label_rows(root,[day],tmp_path/'receipts')
    assert actual[day]['sha256']==row['sha256'] and actual[day]['path']==str(payload)
    assert not (root/'receipts').exists()
    payload.write_bytes(b'changed label payload')
    with pytest.raises(ValueError,match='内容改变'):
        runner.label_rows(root,[day],tmp_path/'receipts')


def test_signed_inventory_has_exact_plan_roles_and_overrides():
    records, sources = runner.inventory()
    assert len(records) == 61
    assert len({r['family_id'] for r in records}) == 16
    assert sum(r['categorical'] for r in records) == 6
    assert sum(r['scope']=='market' for r in records) == 16
    expected = {'predictor':6,'conditioner':9,'control':30}
    assert {k:sum(r['role']==k and r['scope']=='stock' for r in records) for k in expected} == expected
    for record in records:
        if record['variant_id'].startswith('VAR-REGIME-REOPEN'):
            assert sources[record['source_index']]['name'] == '2026-11-03-batch1c-reopen-w120-acceptance'
    assert sum(r['excluded_from_model'] for r in records) == 2


def test_signal_selection_uses_current_collection_names():
    from types import SimpleNamespace
    import json
    path = runner.ROOT/'因子/algobench/configs/open5m_corrected_344_scope_v3.json'
    columns = [r['model_column'] for r in json.loads(path.read_text(encoding='utf-8'))['features']]
    selected = runner.signal_columns(SimpleNamespace(columns=columns))
    assert len(selected) == 4 and all(c.startswith('old__') for c in selected)


def test_direction_unknown_and_none_are_not_signed_conclusions():
    assert direction_comparison(-.1, dict(target='algo_signal_strength',sign='negative')) == 'same'
    assert direction_comparison(.1, dict(target='return',sign='negative')) == 'opposite'
    assert direction_comparison(.1, dict(target='none',sign='unknown')) == 'not_applicable'
    assert direction_comparison(.1, dict(target='algo_signal_strength',sign='unknown')) == 'shape_only'


def test_summary_encoding_restores_every_daily_value_exactly():
    import copy,json
    summary=dict(variants=[dict(metadata=dict(variant_id='x',scope='stock',role='control'),
        daily_raw=[[[.25,None]]],daily_residual=[[[.5,None]]],daily_difference=[[[.25,None]]],
        periods=[dict(mean=.25)])])
    before=copy.deepcopy(summary)
    compact_summary(summary)
    assert 'daily_difference' not in summary['variants'][0]
    restored=restore_summary(json.loads(json.dumps(summary)))
    assert restored==before
    restored['variants'][0]['daily_difference'][0][0][0]=.3
    with pytest.raises(AssertionError):compact_summary(restored)


def test_daily_pipeline_and_predictor_summary_share_row_order(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import json
    days = ['2024-01-02','2024-01-03']
    n = 180
    rng = np.random.default_rng(811)
    records = [dict(variant_id=k, family_id='FAM-'+k, role=role, scope='stock', categorical=False,
                    direction=dict(target=target, sign='positive'), excluded_from_model=False)
               for k, role, target in [('p','predictor','return'),('c','conditioner','algo_signal_strength'),('v','control','none')]]
    market_record = dict(variant_id='m', family_id='FAM-M', role='conditioner', scope='market', categorical=False,
                         direction=dict(target='algo_signal_strength',sign='negative'), excluded_from_model=False)
    panels, labels, stocks, all_y = {}, {}, [], {h:[] for h in runner.HORIZONS}
    for day in days:
        keys = pd.DataFrame(dict(date=[day]*n,code=[f'{i:06}' for i in range(n)]))
        signals = rng.normal(size=(n,4))
        panels[day] = pd.concat([keys,pd.DataFrame(signals,columns=['a','b','c','d'])],axis=1)
        stock = keys.assign(p=rng.normal(size=n),c=np.arange(n,dtype=float),v=rng.normal(size=n))
        stocks.append(stock)
        y = keys.assign(**{f'ret_{h}':rng.normal(size=n) for h in runner.HORIZONS})
        path = tmp_path/(day+'.parquet');y.to_parquet(path,index=False)
        labels[day] = dict(path=str(path),sha256=runner.sha(path.read_bytes()))
        for h in runner.HORIZONS:all_y[h].append(y[f'ret_{h}'].to_numpy())
    stock = pd.concat(stocks,ignore_index=True)
    monkeypatch.setattr(runner,'STATE',dict(collection=SimpleNamespace(read_day=lambda d:panels[d]),
        stock=stock.set_index('date'),stock_records=records,labels=labels,signal_columns=['a','b','c','d'],
        domains={'p':[-3.,3.]},scratch=tmp_path))
    daily = [runner.day_worker(d) for d in days]
    np.save(tmp_path/'matrix.npy',stock[['p']].to_numpy())
    for h in runner.HORIZONS:np.save(tmp_path/f'predictor-labels-{h}.npy',np.concatenate(all_y[h]))
    summary, rows = runner.summarize(daily,records+[market_record],pd.DataFrame(dict(date=days,m=[1.,2.])),runner.period_list(days))
    assert len(summary['variants']) == 4 and len(rows) == 4*6*3
    assert summary['variants'][0]['predictor']['10m']['distribution']['pairs'] == n*len(days)
    assert len(json.dumps(runner.json_safe(summary),allow_nan=False)) > 100
    coverage=runner.candidate_coverage(records+[market_record],stock,pd.DataFrame(dict(date=days,m=[1.,np.nan])))
    assert coverage['p']['rows'] == n*2 and coverage['m']['missing'] == 1
    runner.STATE.update(stock=pd.DataFrame(),stock_records=[])
    market_daily = runner.day_worker(days[0])
    assert market_daily['rows'] == n and market_daily['variants'] == {}
