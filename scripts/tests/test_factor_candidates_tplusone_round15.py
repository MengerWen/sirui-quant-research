from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import factor_candidates_tplusone_round15 as m
import run_factor_candidates_tplusone_round15 as runner


def bars(day, code='000001.XSHE'):
    stamps = pd.date_range(day+' 09:31', periods=120, freq='min').append(
        pd.date_range(day+' 13:01', periods=120, freq='min'))
    return pd.DataFrame(dict(rq_code=code, timestamp=stamps, close=10., volume=100., total_turnover=1000.))


def test_vector_costs_match_independent_scalar_sums_with_price_only_adjustment():
    previous = bars('2024-01-02')
    previous.loc[10:, 'total_turnover'] = 1200.
    current = bars('2024-01-03')
    current.loc[4, 'close'] = 6.
    refs = pd.DataFrame(dict(code=['000001'], k=[.5], previous_shares=[100000.]))
    out = m.reduce_day(previous, current, refs, '2024-01-03', '2024-01-02').iloc[0]
    expected = m.scalar_cost(previous, 6., .5)
    np.testing.assert_allclose(out[['mass', 'winning_fraction', 'winning_shares']].to_numpy(float), expected,
                               rtol=1e-12, atol=1e-14)
    assert out.winning_shares == 1000
    assert out.previous_shares == 100000


def test_no_trade_endpoint_is_missing_and_suffix_cannot_change_primitives():
    previous, current = bars('2024-01-02'), bars('2024-01-03')
    refs = pd.DataFrame(dict(code=['000001'], k=[1.], previous_shares=[1000.]))
    initial = m.reduce_day(previous, current, refs, '2024-01-03', '2024-01-02')
    current.loc[5:, ['close', 'volume', 'total_turnover']] = 987654321.
    pd.testing.assert_frame_equal(initial, m.reduce_day(previous, current, refs, '2024-01-03', '2024-01-02'))
    current.loc[4, 'volume'] = 0.
    assert m.reduce_day(previous, current, refs, '2024-01-03', '2024-01-02')[
        ['mass', 'winning_fraction', 'winning_shares']].isna().all().all()


def test_previous_day_grid_and_invalid_weights_are_checked_before_calculation():
    previous, current = bars('2024-01-02'), bars('2024-01-03')
    refs = pd.DataFrame(dict(code=['000001'], k=[1.], previous_shares=[1000.]))
    with pytest.raises(ValueError, match='240-label'):
        m.reduce_day(previous.iloc[:-1], current, refs, '2024-01-03', '2024-01-02')
    with pytest.raises(ValueError, match='duplicate signed minute'):
        m.reduce_day(pd.concat([previous, previous.iloc[:1]]), current, refs, '2024-01-03', '2024-01-02')
    previous.loc[3, 'volume'] = -1.
    with pytest.raises(ValueError, match='unknown or negative'):
        m.reduce_day(previous, current, refs, '2024-01-03', '2024-01-02')


def test_history_counts_calendar_days_excludes_current_and_requires_five_other_members():
    days = pd.bdate_range('2024-01-02', periods=70).strftime('%Y-%m-%d').tolist()
    primitive, pool = [], []
    for j in range(6):
        for i, day in enumerate(days):
            primitive.append(dict(date=day, code=f'{j:06d}', mass=float(i+j), winning_fraction=.5,
                                  winning_shares=100., previous_shares=1000.))
            pool.append(dict(date=day, code=f'{j:06d}', market='szse', industry='x'))
    primitive, pool = pd.DataFrame(primitive), pd.DataFrame(pool)
    out = m.forms(primitive, pool, days)
    chosen = out.loc[out.date.eq(days[60]) & out.code.eq('000000')].iloc[0]
    expected = runner.oracle.scalar_z(60., list(np.arange(60.)))
    assert chosen[m.COLUMNS[2]] == pytest.approx(expected)
    assert chosen[m.COLUMNS[1]] == -3.
    assert chosen[m.COLUMNS[4]] == .1
    primitive.loc[primitive.date.gt(days[60]), 'mass'] = 999999.
    altered = m.forms(primitive, pool, days)
    pd.testing.assert_frame_equal(out.loc[out.date.eq(days[60])], altered.loc[altered.date.eq(days[60])])
    missing_peer = primitive.loc[~primitive.code.eq('000005')]
    assert m.forms(missing_peer, pool.loc[~pool.code.eq('000005')], days)[m.COLUMNS[1]].isna().all()


def test_references_use_previous_asof_shares_and_current_effective_prev_close(monkeypatch):
    raw = pd.DataFrame(dict(date=['2024-01-02', '2024-01-03', '2024-01-04'], code='000001',
        close=[10., 5., 6.], prev_close=[9., 5., 5.], circulation_a=[1000., 2000., np.nan]))
    monkeypatch.setattr(runner.base, 'lifecycle_grid', lambda raw, days:raw.copy())
    refs = runner.references(raw, raw.date.tolist(), raw[['date', 'code']])
    assert refs['2024-01-03'].k.iloc[0] == .5
    assert refs['2024-01-03'].previous_shares.iloc[0] == 1000.
    assert refs['2024-01-04'].previous_shares.iloc[0] == 2000.


def test_immutable_values_recovery_verifies_every_column(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(runner.batch2, 'native_readback', lambda *a:None)
    raw = tmp_path/'raw'
    (raw/'inputs').mkdir(parents=True)
    (raw/'inputs/manifest.json').write_text('{}', encoding='utf-8')
    monkeypatch.setattr(runner.batch2, 'RAW', raw)
    pre = dict(records=[dict(variant_id=c, market_columns={'szse':'v'+str(i), 'sse':'s'+str(i)})
                        for i,c in enumerate(m.COLUMNS)])
    args = SimpleNamespace(root=tmp_path, attempt='r01', revision='published')
    values = pd.DataFrame(dict(date=['2024-01-02'], code=['000001'], market=['szse'],
                              **{c:[float(i)] for i,c in enumerate(m.COLUMNS)}))
    first = runner.publish(args, pre, values)
    assert runner.publish(args, pre, values) == first
    args_new = SimpleNamespace(root=tmp_path, attempt='r02', revision='next-published', reuse_attempt='r01')
    assert runner.publish(args_new, pre, values) == first
    assert not (tmp_path/'runs/r02/values').exists()
    values.loc[0, m.COLUMNS[3]] = 100.
    with pytest.raises(AssertionError):
        runner.publish(args, pre, values)
    Path(first['files'][0]['path']).write_bytes(b'corrupt')
    with pytest.raises(ValueError, match='content differs'):
        runner.publish(args, pre, values)


def test_new_attempt_reuses_signed_months_and_refuses_changed_bytes(tmp_path, monkeypatch):
    from types import SimpleNamespace
    class InlinePool:
        def __init__(self, **kwargs):pass
        def __enter__(self):return self
        def __exit__(self, *args):pass
        def map(self, fn, items, **kwargs):return map(fn, items)
    monkeypatch.setattr(runner, 'ProcessPoolExecutor', InlinePool)
    monkeypatch.setattr(runner.mp, 'get_context', lambda name:None)
    monkeypatch.setattr(runner.batch2, 'native_readback', lambda *a:None)
    raw=tmp_path/'raw'
    (raw/'inputs').mkdir(parents=True)
    (raw/'inputs/manifest.json').write_text('{}',encoding='utf-8')
    monkeypatch.setattr(runner.batch2,'RAW',raw)
    day='2024-01-02'
    monkeypatch.setattr(runner,'_REFS',{day:pd.DataFrame(dict(code=['000001']))})
    calls=[]
    def task(d):
        calls.append(d)
        return pd.DataFrame(dict(date=[d],code=['000001'],mass=[.1])),[],dict(date=d)
    monkeypatch.setattr(runner,'day_task',task)
    args=SimpleNamespace(root=tmp_path/'run',hot=tmp_path/'hot',attempt='r01',reuse_attempt=None)
    first,_,_=runner.extract(args,[day])
    args.attempt='r02';args.reuse_attempt='r01'
    restored,_,_=runner.extract(args,[day])
    pd.testing.assert_frame_equal(first,restored)
    assert calls==[day]
    payload=tmp_path/'run/runs/r01/primitives/2024-01.parquet'
    payload.write_bytes(b'corrupt')
    with pytest.raises(ValueError,match='content differs'):
        runner.extract(args,[day])
