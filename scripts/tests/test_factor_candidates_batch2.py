from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import factor_candidates_batch2 as f
import verify_factor_candidates_batch2 as oracle


def test_market_membership_keeps_interval_pool_rows_without_a_daily_annotation():
    import run_factor_candidates_batch2 as runner
    pool = pd.DataFrame(dict(code=['002002','600519'], market=[None,'sse'], date='2024-03-18'))
    actual = runner.attach_market(pool)
    assert actual.market.tolist() == ['szse','sse'] and len(actual) == len(pool)
    pool.loc[0,'market'] = 'sse'
    with pytest.raises(ValueError, match='declared market'):
        runner.attach_market(pool)


def test_capacity_snapshot_is_local_and_shared_control_is_restored(tmp_path, monkeypatch):
    import hashlib
    import run_factor_candidates_batch2 as runner
    import measure_szse344_search_design as published
    original = tmp_path/'source'
    original.mkdir()
    payload = b'{"signed":true}\n'
    (original/'snapshot.json').write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(published, 'CAPACITY_SNAPSHOT', 'snapshot.json')
    monkeypatch.setattr(published, 'CAPACITY_SHA', digest)
    monkeypatch.setattr(runner.signed_sources, 'CONTROL', original)
    def capacity(*, own_snapshot):
        path, expected = own_snapshot
        assert path.parent == tmp_path/'hot/capacity'
        assert path.read_bytes() == payload and expected == digest
        return {'projected_bytes': 10}
    monkeypatch.setattr(runner.signed_sources, 'capacity', capacity)
    proof = runner.capacity_admission(tmp_path/'hot')
    assert proof['source_snapshot']['path'] == str(original/'snapshot.json')
    assert runner.signed_sources.CONTROL == original
    (original/'snapshot.json').write_bytes(b'changed')
    with pytest.raises(ValueError, match='signed capacity'):
        runner.capacity_admission(tmp_path/'hot')


def bars(day='2024-03-15', code='000001.XSHE'):
    clocks = list(pd.date_range(day+' 09:31', day+' 11:30', freq='min'))+list(pd.date_range(day+' 13:01', day+' 15:00', freq='min'))
    return pd.DataFrame(dict(rq_code=code, timestamp=clocks, open=10., close=10., volume=100., total_turnover=1000.))


@pytest.mark.parametrize('page_size', [None, 7])
@pytest.mark.parametrize('fails', [False, True])
def test_capacity_listing_page_size_is_scoped_to_the_call(tmp_path, monkeypatch, page_size, fails):
    import hashlib
    import run_factor_candidates_batch2 as runner
    import measure_szse344_search_design as published
    original_control = tmp_path/'source'
    original_control.mkdir()
    payload = b'{"signed":true}\n'
    (original_control/'snapshot.json').write_bytes(payload)
    monkeypatch.setattr(published, 'CAPACITY_SNAPSHOT', 'snapshot.json')
    monkeypatch.setattr(published, 'CAPACITY_SHA', hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(runner.signed_sources, 'CONTROL', original_control)
    original_listing = runner.signed_sources.listing
    calls = []

    class Objects:
        def page(self, prefix, *, token, limit):
            calls.append((prefix, token, limit))
            return dict(rows=[{'bytes': 1}], complete=token is not None,
                        next_token='second' if token is None else None)

    def capacity(*, own_snapshot):
        assert runner.signed_sources.listing(Objects(), 'task/') == [{'bytes': 1}, {'bytes': 1}]
        if fails:
            raise RuntimeError('capacity failed')
        return {'projected_bytes': 10}

    monkeypatch.setattr(runner.signed_sources, 'capacity', capacity)
    kwargs = {} if page_size is None else {'listing_page_size': page_size}
    if fails:
        with pytest.raises(RuntimeError, match='capacity failed'):
            runner.capacity_admission(tmp_path/'hot', **kwargs)
    else:
        assert runner.capacity_admission(tmp_path/'hot', **kwargs)['projected_bytes'] == 10
    assert calls == [('task/', None, page_size or 16), ('task/', 'second', page_size or 16)]
    assert runner.signed_sources.listing is original_listing
    assert runner.signed_sources.CONTROL == original_control


def test_previous_close_uses_1458_when_traded_and_1457_fallback():
    b = bars()
    b.loc[236, 'close'] = 9.
    b.loc[237, 'close'] = 9.5
    result = f.minute_summary(b, '2024-03-15').iloc[0]
    assert result.prev_offset == pytest.approx((10/9.5-1)*10000)
    b.loc[237, ['volume', 'total_turnover']] = 0
    assert f.minute_summary(b, '2024-03-15').prev_offset.iloc[0] == pytest.approx((10/9-1)*10000)


def test_early_prices_ignore_later_minutes_and_no_trade_is_not_flat():
    b = bars()
    original = f.minute_summary(b, '2024-03-15')
    b.loc[5:, ['open', 'close', 'volume', 'total_turnover']] *= 100
    actual = f.minute_summary(b, '2024-03-15')
    pd.testing.assert_frame_equal(original[['early_open', 'early_close', 'early_volume']],
                                  actual[['early_open', 'early_close', 'early_volume']])
    b.loc[:4, 'volume'] = 0
    actual = f.minute_summary(b, '2024-03-15')
    assert actual.early_volume.iloc[0] == 0


def test_complete_grid_and_duplicate_keys_are_enforced():
    b = bars()
    incomplete = f.minute_summary(b.iloc[:-1], '2024-03-15')
    assert incomplete.amount.isna().all()
    names = ['code', 'date', 'early_open', 'early_close', 'early_volume']
    pd.testing.assert_frame_equal(f.minute_summary(b.iloc[:5], '2024-03-15')[names],
                                  f.minute_summary(b, '2024-03-15')[names])
    with pytest.raises(ValueError, match='duplicate'):
        f.minute_summary(pd.concat([b, b.iloc[:1]]), '2024-03-15')


def temporal_frame():
    days = pd.bdate_range('2024-01-02', periods=100).strftime('%Y-%m-%d').tolist()
    a = np.arange(1., 101.)
    return pd.DataFrame(dict(date=days, close_ratio=a/1000, amount=a*10000,
        auction_amount=a*10, prev_offset=a, is_suspended=False)), days


def test_close_history_excludes_tminus1_and_suspension_is_not_zero():
    frame, days = temporal_frame()
    frame.loc[45, 'is_suspended'] = True
    actual = f.stock_temporal(frame, days)
    i = 60
    history = frame.iloc[i-21:i-1].loc[lambda x:~x.is_suspended]
    assert actual[f.vid('CLOSE-CONCENTRATION', 4)].iloc[i] == pytest.approx(frame.auction_amount.iloc[i-1]/history.amount.mean())
    assert actual[f.vid('CLOSE-CONCENTRATION', 5)].iloc[i] == pytest.approx(frame.close_ratio.iloc[i-1]-history.close_ratio.median())
    frame.loc[40:45, 'is_suspended'] = True
    assert np.isnan(f.stock_temporal(frame, days)[f.vid('CLOSE-CONCENTRATION', 4)].iloc[i])


def test_all_history_only_values_are_invariant_to_t_and_future_inputs():
    frame, days = temporal_frame()
    original = f.stock_temporal(frame, days).iloc[70]
    frame.loc[70:, ['close_ratio', 'amount', 'auction_amount', 'prev_offset']] *= 1000
    frame.loc[70:, 'is_suspended'] = True
    pd.testing.assert_series_equal(original, f.stock_temporal(frame, days).iloc[70])


def test_industry_relative_excludes_self_and_needs_five_other_members():
    x = pd.DataFrame(dict(date='2024-03-15', industry=['x']*6+['y']*5))
    for family in ['CLOSE-CONCENTRATION', 'PREV-CLOSE']:
        x[f.vid(family, 1)] = np.arange(11.)
    result = f.stock_cross(x)
    assert result[f.vid('CLOSE-CONCENTRATION', 2)].iloc[0] == -3
    assert result[f.vid('CLOSE-CONCENTRATION', 2)].iloc[6:].isna().all()


def test_lead_returns_use_thirty_prices_and_twenty_eight_intraday_pairs():
    day = '2024-03-15'
    b = bars(day).iloc[:30]
    b['close'] = np.exp(np.arange(30.)**2/1000)
    pairs = f.paired_returns(b, b, day)
    assert pairs.shape == (28, 4)
    assert pairs[0, 0] == pytest.approx(.001)
    assert pairs[-1, 1] == pytest.approx(.057)
    assert f.paired_returns(b.iloc[:-1], b, day) is None
    b.loc[0, 'close'] = 0
    assert f.paired_returns(b, b, day) is None


def test_var_one_lead_direction_and_zero_variance():
    rng = np.random.default_rng(12)
    future = rng.normal(size=10000)
    future_next = rng.normal(size=10000)
    spot = rng.normal(size=10000)
    spot_next = 2*future+rng.normal(size=10000)*.1
    correlation, regression = f.lead_values(np.column_stack([future, future_next, spot, spot_next]))
    assert correlation > .95 and regression > .99
    assert np.isnan(f.r_squared(np.ones(10), np.arange(10)))


def test_futures_window_uses_fifteen_valid_days_and_never_current_day():
    days = pd.bdate_range('2024-01-02', periods=40).strftime('%Y-%m-%d').tolist()
    rng = np.random.default_rng(10)
    pairs = {day:{s:rng.normal(size=(28, 4)) for s in ['IC', 'IM']} for day in days}
    original = f.futures_history(pairs, days)
    assert original[f.vid('FUTLEAD-DOMINANCE', 1)].iloc[:15].isna().all()
    assert original[f.vid('FUTLEAD-DOMINANCE', 1)].iloc[15:].notna().all()
    pairs[days[30]]['IC'] *= 100
    pd.testing.assert_series_equal(original.iloc[30], f.futures_history(pairs, days).iloc[30])


def test_market_groups_are_frozen_by_size_and_coverage_is_exact():
    x = pd.DataFrame(dict(date='2024-03-15', code=[f'{i:06d}' for i in range(20)],
        industry=['a']*10+['b']*10, cap=list(range(1, 11))*2, momentum=list(range(10))*2,
        early_open=10., early_close=np.tile(np.arange(10., 11., .1), 2), early_volume=100., prev_close=10.))
    values = f.market_day(x)
    assert values[f.vid('BREADTH-SECTOR', 1)] == pytest.approx(0)
    assert values[f.vid('STYLE-ROTATION', 1)] == pytest.approx(-700)
    assert values[f.vid('STYLE-ROTATION', 3)] == pytest.approx(700)
    x.loc[:2, 'early_volume'] = 0
    assert np.isnan(f.market_day(x)[f.vid('BREADTH-ONESIDED', 1)])


def test_independent_scalar_prefixes_match_every_history_transform():
    frame,days = temporal_frame()
    frame['code'],frame['industry'] = '000001','x'
    frame.loc[35, 'is_suspended'] = True
    output = f.stock_temporal(frame,days)
    for i in [0,1,16,60,80,99]:
        for column in output:
            expected = oracle.stock_oracle(frame,days[i],column,days)
            assert oracle.equal(output[column].iloc[i],expected),(column,i)


def test_independent_centered_normal_equations_match_var_and_correlations():
    rng = np.random.default_rng(32)
    pairs = rng.normal(size=(560,4))
    np.testing.assert_allclose(f.lead_values(pairs),oracle.independent_lead(pairs),rtol=1e-6,atol=1e-8)
    x = pd.DataFrame(dict(date='2024-03-15',code=[f'{i:06d}' for i in range(20)],industry=['a']*10+['b']*10,
        cap=list(range(1,11))*2,momentum=list(range(10))*2,early_open=10.,
        early_close=np.tile(np.arange(10.,11.,.1),2),early_volume=100.,prev_close=9.8))
    expected = oracle.market_oracle(x)
    actual = f.market_day(x)
    for column in expected:
        if column != 'date':
            assert oracle.equal(actual[column],expected[column]),column


def test_compute_pipeline_keeps_pool_keys_and_same_day_future_outcomes_out(monkeypatch):
    import run_factor_candidates_batch2 as runner
    class InlinePool:
        def __init__(self,**kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self,*args):
            pass
        def map(self,fn,items,**kwargs):
            return map(fn,items)
    monkeypatch.setattr(runner,'ProcessPoolExecutor',InlinePool)
    monkeypatch.setattr(runner.mp,'get_context',lambda name:None)
    days = pd.bdate_range('2024-01-02',periods=85).strftime('%Y-%m-%d').tolist()
    raw,primitives = [],[]
    rng = np.random.default_rng(89)
    for j in range(20):
        code = f'{j+1:06d}'
        for i,day in enumerate(days):
            raw.append(dict(date=day,code=code,close=10+i*.01,prev_close=9.99+i*.01,
                volume=100,circulation_a=(j+1)*1e6,industry='x' if j < 10 else 'y',market='szse',is_suspended=False))
            primitives.append(dict(date=day,code=code,close_ratio=(i+j+1)/1000,amount=(i+j+1)*10000,
                auction_amount=(i+j+1)*10,prev_offset=i+j,early_open=10.,early_close=10+(j-10)*.01,
                early_volume=100))
    raw,primitives = pd.DataFrame(raw),pd.DataFrame(primitives)
    pairs = {day:{s:rng.normal(size=(28,4)) for s in ['IC','IM']} for day in days}
    selected = {f.vid('CLOSE-CONCENTRATION',i) for i in range(1,7)}|{f.vid('PREV-CLOSE',i) for i in range(1,4)}
    selected |= {f.vid('FUTLEAD-DOMINANCE',i) for i in range(1,7)}|{f.vid('STYLE-ROTATION',i) for i in range(1,6)}
    selected |= {f.vid('BREADTH-ONESIDED',i) for i in range(1,4)}|{f.vid('BREADTH-SECTOR',i) for i in range(1,3)}
    stock,market,_,_ = runner.compute_features(primitives,pairs,raw,days,raw,workers=2,selected=selected)
    assert len(stock)==len(raw) and not stock.duplicated(['date','code']).any()
    assert len(market)==len(days) and len(selected)==25
    target = days[70]
    raw2,minute2 = raw.copy(),primitives.copy()
    raw2.loc[raw2.date.ge(target),['close','volume','circulation_a']] *= 997
    minute2.loc[minute2.date.ge(target),['amount','auction_amount','prev_offset','close_ratio']] *= 997
    stock2,market2,_,_ = runner.compute_features(minute2,pairs,raw2,days,raw2,workers=2,selected=selected)
    pd.testing.assert_frame_equal(stock.loc[stock.date.eq(target)].reset_index(drop=True),
                                  stock2.loc[stock2.date.eq(target)].reset_index(drop=True))
    pd.testing.assert_frame_equal(market.loc[market.date.eq(target)].reset_index(drop=True),
                                  market2.loc[market2.date.eq(target)].reset_index(drop=True))


def test_published_partition_recovery_reuses_bytes_and_rejects_tampering(tmp_path,monkeypatch):
    import run_factor_candidates_batch2 as runner
    from types import SimpleNamespace
    root = tmp_path/'result'
    raw_root = tmp_path/'raw'
    (raw_root/'inputs').mkdir(parents=True)
    (raw_root/'inputs/manifest.json').write_text('{}',encoding='utf-8')
    preregister = tmp_path/'preregister.yaml'
    preregister.write_text('schema_version: factor_preregister_v1\n',encoding='utf-8')
    monkeypatch.setattr(runner,'RAW',raw_root)
    monkeypatch.setattr(runner,'PRE',preregister)
    monkeypatch.setattr(runner,'native_readback',lambda *args:[])
    a,b = f.vid('CLOSE-CONCENTRATION',1),f.vid('FUTLEAD-DOMINANCE',1)
    pre = dict(records=[dict(variant_id=a,scope='stock',market_columns={'szse':'stock_value'}),
                        dict(variant_id=b,scope='market',shared_market_column='market_value')])
    stock = pd.DataFrame(dict(date=['2024-03-15']*2,code=['000001','000002'],market='szse',**{a:[.1,.2]}))
    market = pd.DataFrame(dict(date=['2024-03-15'],**{b:[.01]}))
    first = runner.write_values(root,pre,stock,market,SimpleNamespace(revision='first'),'full')
    paths = [Path(r['path']) for r in first['files']]+[root/'manifest.json']
    original = [(p.read_bytes(),p.stat().st_mtime_ns) for p in paths]
    restored = runner.write_values(root,pre,stock,market,SimpleNamespace(revision='second'),'full')
    assert restored['code_sha']=='first'
    assert [(p.read_bytes(),p.stat().st_mtime_ns) for p in paths]==original
    paths[0].write_bytes(paths[0].read_bytes()+b'corrupt')
    with pytest.raises(ValueError,match='content differs'):
        runner.write_values(root,pre,stock,market,SimpleNamespace(revision='second'),'full')


def test_completed_batch_can_be_read_after_pilot_retirement_without_recomputation(tmp_path,monkeypatch):
    import json
    import run_factor_candidates_batch2 as runner
    payload = tmp_path/'values.parquet'
    payload.write_bytes(b'accepted numeric values')
    record = dict(path=str(payload),sha256=runner._sha256_file(payload))
    (tmp_path/'COMPLETE.json').write_text(json.dumps(dict(status='verified',preregister_sha256='frozen',files=[record])),encoding='utf-8')
    def readback(root,rows):
        for row in rows:
            if runner._sha256_file(row['path'])!=row['sha256']:
                raise ValueError('accepted payload changed')
    monkeypatch.setattr(runner,'native_readback',readback)
    assert not (tmp_path/'pilot').exists()
    assert runner.reuse_complete(tmp_path,'frozen')
    with pytest.raises(ValueError,match='identity differs'):
        runner.reuse_complete(tmp_path,'different')
    payload.write_bytes(b'corrupt')
    with pytest.raises(ValueError,match='payload changed'):
        runner.reuse_complete(tmp_path,'frozen')
