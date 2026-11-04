from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import yaml

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import factor_candidates_batch3a as daily
import factor_candidates_batch3a_round15 as m
import run_factor_candidates_batch3a_round15 as runner
import verify_factor_candidates_batch3a_round15 as oracle
import run_factor_candidates_batch3a_round14 as engine
from test_factor_candidates_batch3a import sample,DAY


class InlinePool:
    def __init__(self,**kwargs):pass
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def map(self,fn,items,**kwargs):return map(fn,items)


def history():
    days=[d for d in pd.bdate_range('2023-09-01',periods=131).strftime('%Y-%m-%d') if d!='2024-02-09']
    n=np.arange(len(days),dtype=float)
    return pd.DataFrame(dict(date=days,code='000001',total_turnover=10000+n*100,volume=100.,
        circulation_a=1000000.,close=10+n*.01,limit_up=11+n*.01,limit_down=9+n*.01,
        U=n-20,M=200.,reference=10.,auction_open=10.,auction_volume=200.,depth_qty=500.,wiggle=n+1,variation=n+2,
        flips=n%3,tail_std=n*.01,revision=n*.1,efficiency=.2,tail_revision=n*.03,
        close_U=n-30,close_auction_volume=50.,spread=1+n*.01,depth=100+n*2,
        upper_touch=0.,lower_touch=0.,upper_unlocked=0.,lower_unlocked=0.,book_valid=100,auction_valid=60,
        close_reason='qualified')),days


def test_every_scalar_stock_form_matches_the_production_history():
    f,days=history()
    output=m.stock_history(f,days).set_index('date')
    for i in [0,1,19,20,60,100,129]:
        for c in output:
            if not c.startswith('VAR-'):continue
            expected=oracle.stock_scalar(f,days[i],c,days)
            assert runner.common.equal(output.loc[days[i],c],expected),(days[i],c,output.loc[days[i],c],expected)


def test_shared_counts_keep_missing_quotes_in_coverage_and_exclude_known_suspensions():
    f,days=history()
    one=f.iloc[[90]].copy()
    features=m.stock_history(f,days).iloc[90].drop(labels=['date','code'])
    one=one.assign(**{c:features[c] for c in features.index})
    x=pd.concat([one.assign(code=f'{i:06d}',industry='x',is_suspended=False) for i in range(10)],ignore_index=True)
    bounds={s:dict(eligible=10,valid=[10]*20,blocked=[2 if s=='lower' else 1]*20) for s in ['lower','upper']}
    actual,industries=m.market_day(x,bounds)
    expected,peers=oracle.scalar_aggregate(x,bounds)
    for c in expected:assert runner.common.equal(actual[c],expected[c]),c
    assert actual[m.vid('BREADTH-CONSTRAINT-001',1)]==pytest.approx(.2)
    assert industries[0][m.vid('LIQCOMMON-INDUSTRY-002',1)]==pytest.approx(peers['x'])
    bounds['lower']['valid'][-1]=8
    assert np.isnan(m.market_day(x,bounds)[0][m.vid('BREADTH-CONSTRAINT-001',1)])


def test_closing_reducer_excludes_1505_and_preserves_reason():
    f=sample().tail(1).copy()
    f['source_event_time']=pd.Timestamp(DAY+' 15:00:00')
    f['last_price']=10.
    f['total_volume']=1000.
    refs={'000001':dict(close=10.,minute_volume=1000.,auction_volume=100.)}
    out=engine.reduce_close_page((DAY,'szse',0,f,'old',refs))
    assert out['rows'][0][0]['close_reason']=='qualified'
    assert out['rows'][0][0]['close_U']==f.bid_qty_1.iloc[0]-f.ask_qty_1.iloc[0]


def test_gate_dates_are_cold_stratified_and_include_an_approved_clock_day():
    days=pd.bdate_range('2023-08-31','2026-10-30').strftime('%Y-%m-%d')
    amount=pd.Series(np.arange(1.,len(days)+1),index=days)
    dates=runner.select_dates(amount)
    assert len(set(dates))==5
    assert not set(dates)&(set(engine.REGRESSION_DAYS)|{'2026-10-23'})
    assert set(dates)&{'2026-10-22','2026-10-28','2026-10-29'}


def test_signed_source_checkpoint_is_reused_across_attempts_and_damage_is_rejected(tmp_path,monkeypatch):
    import json
    args=SimpleNamespace(root=tmp_path,attempt='new',reuse_attempt='old')
    old_root=tmp_path/'runs/old/primitives'
    record=runner.base.write_frame(pd.DataFrame(dict(date=[DAY],code=['000001'],U=[1.])),old_root/'batch.parquet')
    receipt=dict(science={'frozen':'identity'},days=[DAY],files=[record])
    (old_root/'full-000.json').write_text(json.dumps(receipt),encoding='utf-8')
    monkeypatch.setattr(runner,'science',lambda *a,**k:{'frozen':'identity'})
    monkeypatch.setattr(runner.batch2,'native_readback',lambda *a:None)
    monkeypatch.setattr(engine,'pipeline',lambda *a,**k:pytest.fail('signed checkpoint must not query again'))
    restored=runner.source_batch(args,[DAY],None,None,None,{},label='full-000')
    assert restored==receipt and not (tmp_path/'runs/new/primitives').exists()
    with pytest.raises(ValueError,match='identity differs'):
        runner.source_batch(args,['2000-01-01'],None,None,None,{},label='full-000')
    Path(record['path']).write_bytes(b'corrupt')
    with pytest.raises(ValueError,match='content differs'):
        runner.source_batch(args,[DAY],None,None,None,{},label='full-000')


def test_five_cold_days_use_the_production_batch_and_failed_prefixes_do_not_admit_full(tmp_path,monkeypatch):
    days=['2024-01-03','2024-03-15','2025-03-18','2026-01-14','2026-10-22']
    pre=yaml.safe_load(runner.old.PRE.read_text(encoding='utf-8'))
    raw=pd.DataFrame(dict(date=days,total_turnover=100.))
    tables=pd.DataFrame(dict(date=days))
    monkeypatch.setattr(runner.support,'require',lambda *a:None)
    monkeypatch.setattr(runner.old,'frozen_registry',lambda:pre)
    monkeypatch.setattr(runner,'setup',lambda args:(raw,days,tables,{},dict(compute_processes=11)))
    monkeypatch.setattr(runner,'select_dates',lambda amount:days)
    monkeypatch.setattr(runner,'science',lambda *a,**k:{'frozen':'identity'})
    monkeypatch.setattr(runner,'compute',lambda *a:(tables,tables,tables,dict(wall_seconds=1.),tables))
    monkeypatch.setattr(runner,'publish',lambda *a,**k:dict(files=[dict(rows=10)]))
    monkeypatch.setattr(runner.batch2,'native_readback',lambda *a:None)
    calls=[]
    def source(args,dates,*a,**k):
        calls.append(list(dates))
        timing=dict(source_cpu_seconds=1.,reduce_cpu_seconds=1.)
        return dict(days=dates,wall_seconds=2.,source_events=[],close_events=[],opening_timing=timing,
                    closing_timing=timing,minute_telemetry=[],parent_cpu_seconds=.1,publication_seconds=.1)
    monkeypatch.setattr(runner,'source_batch',source)
    monkeypatch.setattr(oracle,'verify',lambda *a,**k:dict(status='column_failures',failed=['one']))
    args=SimpleNamespace(root=tmp_path,attempt='gate-r15-r01',revision='published')
    runner.gate(args)
    import json
    proof=json.loads((tmp_path/'gate.json').read_text(encoding='utf-8'))
    assert calls==[days[:4],days[4:]]
    assert proof['dates']==days and not proof['full_admission']
    assert proof['status']=='stopped_prefix_check'


def test_complete_compute_produces_all_39_columns_and_immutable_scope_tables(tmp_path,monkeypatch):
    monkeypatch.setattr(runner,'ProcessPoolExecutor',InlinePool)
    monkeypatch.setattr(runner.mp,'get_context',lambda name:None)
    monkeypatch.setattr(runner.base,'lifecycle_grid',lambda raw,calendar:raw.copy())
    monkeypatch.setattr(runner.batch2,'native_readback',lambda *a:None)
    f,days=history()
    raw=[];opened=[];closed=[];pool=[]
    for j in range(12):
        g=f.assign(code=f'{j:06d}')
        n=np.arange(len(g),dtype=float)
        g['U']+=j
        g['depth']=100+20*np.sin(n+j)+n*.05
        g['spread']=1+.2*np.cos(n*.5+j)
        if j==0:g['limit_up']=g.close
        raw.append(g[['date','code','total_turnover','volume','circulation_a','close','limit_up','limit_down']])
        opened.append(g[['date','code',*runner.STOCK_RAW]])
        closed.append(g.loc[g.date.ge('2024-01-02'),['date','code','close_U','close_auction_volume','close_reason']])
        pool.append(g[['date','code','total_turnover','volume','circulation_a','close','limit_up','limit_down']].assign(
            market='szse',industry='x' if j<6 else 'y',is_suspended=False))
    files=[]
    for name,parts in [('opening',opened),('closing',closed)]:
        row=runner.base.write_frame(pd.concat(parts,ignore_index=True),tmp_path/(name+'.parquet'))
        row['kind']=name;files.append(row)
    bounds={d:{s:dict(eligible=12,valid=[12]*20,blocked=[i%3]*20) for s in ['lower','upper']} for i,d in enumerate(days)}
    receipts=[dict(files=files,bounds=bounds,opening_comparisons=12*len(days))]
    stock,market,industry,timing,joined=runner.compute(pd.concat(raw,ignore_index=True),days,pd.concat(pool,ignore_index=True),receipts,workers=1)
    pre=yaml.safe_load(runner.old.PRE.read_text(encoding='utf-8'))
    for record in pre['records']:
        table={'stock':stock,'market':market,'industry':industry}[record['scope']]
        assert record['variant_id'] in table,record['variant_id']
        if record['scope']=='stock':assert pd.api.types.is_float_dtype(table[record['variant_id']])
    assert stock.loc[stock.date.eq('2024-01-02'),m.vid('CLOSEAUC-RESID-002',1)].isna().all()
    assert len(stock)==len(days)*12 and len(market)==len(days) and len(industry)==len(days)*2
    assert not industry.duplicated(['date','industry']).any()
    args=SimpleNamespace(root=tmp_path/'run',attempt='r01',revision='published')
    manifest=runner.publish(args,pre,stock,market,industry,label='values')
    assert manifest['complete']
    for row in manifest['files']:runner.base.read_checked(row)
    with pytest.raises(ValueError,match='already exists'):
        runner.publish(args,pre,stock,market,industry,label='values')
    monkeypatch.setattr(oracle,'ProcessPoolExecutor',InlinePool)
    formal=stock.loc[stock.date.ge('2024-01-02')]
    pre['research_scope'].update(expected_rows=len(formal),expected_days=formal.date.nunique())
    picks=[dict(date=days[-1-i],code=f'{i%12:06d}',kind='test') for i in range(10)]
    monkeypatch.setattr(oracle.common,'stock_samples',lambda pool:picks)
    monkeypatch.setattr(oracle,'gap_reference',lambda:(
        formal[['date','code']].assign(**{'VAR-GAP-STATE-001-01':np.arange(len(formal),dtype=float)}),
        market.loc[market.date.ge('2024-01-02'),['date']].assign(**{'VAR-MARKET-GAP-001-01':1.})))
    accepted=oracle.verify(args,pre,stock,market,industry,joined,days,pd.concat(pool,ignore_index=True),receipts)
    assert accepted['failed']==[],accepted['failed']
    assert accepted['status']=='verified' and len(accepted['manual'])==390
    assert all(r['passed'] for r in accepted['future'])
