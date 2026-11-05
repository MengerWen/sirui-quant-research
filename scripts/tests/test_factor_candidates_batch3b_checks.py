import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import verify_factor_candidates_batch3b_checks as checks
from algobench.read_cache import sha256_file


def test_scalar_trade_oracle_uses_exact_ticks_native_identity_and_strict_cutoff():
    frame=pd.DataFrame(dict(code=['510300']*3,channel_no=[1]*3,seq=[1,2,3],
        data_time=['2026-07-03 09:30:01','2026-07-03 09:34:59.999','2026-07-03 09:35:00'],
        price=[2.001,2.002,5.999],qty=[100]*3,side=['B','S','B']))
    value=checks.scalar_flow(pd.concat([frame,frame.iloc[:1]]),'2026-07-03')
    assert value['net_flow']==-.1 and value['positive_amount_ticks']=='400300' and value['unique_rows']==2
    duplicate=frame.iloc[:1].assign(qty=200)
    with pytest.raises(ValueError,match='conflicting'):
        checks.scalar_flow(pd.concat([frame,duplicate]),'2026-07-03')


def test_oracle_validation_failure_retains_the_executed_query_count(tmp_path,monkeypatch):
    day='2026-07-03'
    frame=pd.DataFrame(dict(code=['510300'],channel_no=[1],seq=[1],data_time=[day+' 09:30:01'],
                            price=[2.001],qty=[100],side=['B']))
    monkeypatch.setattr(checks.source,'ETFS',['510300'])
    monkeypatch.setattr(checks.source,'identity',lambda revision:None)
    monkeypatch.setattr(checks.source.QueryPlan,'for_research',lambda *a,**kw:SimpleNamespace(code_range_spec=lambda *x:None))
    def returned(*a,**kw):
        kw['metrics'].query_count=1
        return {'510300':frame}
    monkeypatch.setattr(checks.source,'load_table_code_range',returned)
    args=SimpleNamespace(root=tmp_path,revision='synthetic')
    flows=pd.DataFrame(dict(date=[day],etf=['510300'],net_flow=[0.]))
    with pytest.raises(ValueError,match='raw scalar ETF flow differs'):
        checks.raw_trade_checks(args,[day],flows)
    proof=json.loads((tmp_path/'work/progress'/('oracle-ETF-query-'+day+'.json')).read_text(encoding='utf-8'))
    assert proof['attempts'][0]['status']=='returned'
    assert proof['attempts'][0]['telemetry']['query_count']==1
    assert not (tmp_path/'work/oracles'/('raw-etf-'+day+'.json')).exists()


def test_future_checks_detect_future_basket_composition_and_cutoff_announcement_leaks(monkeypatch):
    import run_factor_candidates_batch3b_compute as compute
    day='2024-01-02';later='2024-01-03'
    lead='VAR-ETF-LEAD-001-01';congestion='VAR-EVENT-CONGESTION-001-01'
    raw=pd.DataFrame(dict(date=[day],total_turnover=[1.],volume=[1.]))
    weights=pd.DataFrame(dict(date=[later,later],code=['600000','600001'],weight=[1.,1.]))
    ann=pd.DataFrame(dict(info_date=[day],create_tm=[pd.Timestamp(day+' 09:35')],period=['2023:FY']))
    stock=pd.DataFrame(dict(date=[day],code=['600000'],**{lead:[.5]}))
    market=pd.DataFrame(dict(date=[day],**{congestion:[float(pd.Timestamp(day).toordinal())]}))
    def leaky(raw,days,pool,flows,endpoints,changed_weights,minutes,changed_ann,metadata,families):
        beta=float(changed_weights.weight.iloc[1]/changed_weights.weight.sum())
        ordinal=float(pd.to_datetime(changed_ann.info_date).max().toordinal())
        return (stock.assign(**{lead:beta}),market.assign(**{congestion:ordinal}),{})
    monkeypatch.setattr(compute,'panels',leaky)
    result=checks.future_checks(raw,[day],stock,stock,market,
        pd.DataFrame(dict(date=[day],net_flow=[1.])),pd.DataFrame(dict(date=[day],ret=[.01])),weights,
        pd.DataFrame(dict(date=[day],ret=[.01],early_amount=[1.])),ann,{},[dict(date=day,code='600000')],['lead','events'])
    assert set(result['failed'])=={lead,congestion}


def test_future_date_family_jobs_match_the_serial_nine_column_checks(monkeypatch):
    from test_verify_factor_candidates_batch3b import synthetic_case
    from run_factor_candidates_batch3b_compute import panels
    raw,days,pool,flow,endpoints,weights,minutes,events,metadata=synthetic_case()
    stock,market,_=panels(raw,days,pool,flow,endpoints,weights,minutes,events,metadata)
    samples=[dict(date=days[40]),dict(date=days[-1])]
    args=(raw,days,pool,stock,market,flow,endpoints,weights,minutes,events,metadata,samples,['pressure','lead','events'])
    serial=checks.future_checks(*args,workers=1)
    monkeypatch.setattr(checks.mp,'get_context',lambda name:None)
    monkeypatch.setattr(checks,'ProcessPoolExecutor',lambda max_workers,mp_context:ThreadPoolExecutor(max_workers=max_workers))
    parallel=checks.future_checks(*args,workers=3)
    assert parallel['checks']==serial['checks'] and not parallel['failed']
    assert len(parallel['checks'])==18 and len(parallel['jobs'])==6 and parallel['workers']==3


def test_cross_batch_correlations_use_stock_days_or_dates_as_appropriate(tmp_path,monkeypatch):
    report_dir=tmp_path/'research/factor-candidates/reviews';report_dir.mkdir(parents=True)
    old=tmp_path/'old';old.mkdir()
    old_stock='VAR-OLD-001-01';old_market='VAR-OLD-MARKET-001-01'
    new_stock='VAR-NEW-001-01';new_market='VAR-NEW-MARKET-001-01'
    dates=['2024-01-02']*2+['2024-01-03']*2
    codes=['600000','600001']*2
    frames=[('sse-2024.parquet',pd.DataFrame(dict(date=dates,code=codes,old_stock=[1.,2.,3.,4.]))),
            ('market-2024.parquet',pd.DataFrame(dict(date=['2024-01-02','2024-01-03'],old_market=[10.,20.])))]
    files=[]
    for name,frame in frames:
        path=old/name;frame.to_parquet(path,index=False)
        files.append(dict(path=str(path),sha256=sha256_file(path)))
    manifest=dict(records=[dict(variant_id=old_stock,scope='stock',market_columns=dict(sse='old_stock')),
                           dict(variant_id=old_market,scope='market',shared_market_column='old_market')],files=files)
    path=old/'manifest.json';path.write_text(json.dumps(manifest),encoding='utf-8')
    report=dict(status='verified',accepted=[old_stock,old_market],native_receipts=[dict(name='values-manifest',path=str(path),sha256=sha256_file(path))])
    (report_dir/'2026-11-03-batch2-acceptance.json').write_text(json.dumps(report),encoding='utf-8')
    monkeypatch.setattr(checks.source.common,'REPO',tmp_path)
    monkeypatch.setattr(checks.mp,'get_context',lambda name:None)
    monkeypatch.setattr(checks,'ProcessPoolExecutor',lambda max_workers,mp_context:ThreadPoolExecutor(max_workers=max_workers))
    stock=pd.DataFrame(dict(date=dates,code=codes,industry=['tech','bank','tech',None],**{new_stock:[4.,3.,2.,1.]}))
    market=pd.DataFrame(dict(date=['2024-01-02','2024-01-03'],**{new_market:[20.,10.]}))
    result=checks.correlations(stock,market)
    assert len(result['pairs'])==5 and result['market_shared']
    pair=next(r for r in result['pairs'] if {r['left'],r['right']}=={new_market,old_market})
    assert pair['n']==2 and pair['denominator']=='dates'
    pair=next(r for r in result['pairs'] if {r['left'],r['right']}=={new_stock,old_stock})
    assert pair['n']==4 and pair['denominator']=='stock_days'
    assert all(abs(v-1)<1e-12 for v in result['max_abs_by_new_column'].values())
    extra_id='VAR-ACCEPTED-3A-001-01'
    industry_id='VAR-ACCEPTED-3A-INDUSTRY-001-01'
    extra_path=tmp_path/'sse-extra.parquet'
    pd.DataFrame(dict(date=dates,code=codes,extra=[8.,7.,6.,5.],duplicate=[99.]*4)).to_parquet(extra_path,index=False)
    industry_path=tmp_path/'industry-2024.parquet'
    pd.DataFrame(dict(date=['2024-01-02','2024-01-02','2024-01-03'],industry=['tech','bank','tech'],
                      sector=[.5,-.5,1.5])).to_parquet(industry_path,index=False)
    extra=dict(complete=True,records=[
        dict(variant_id=extra_id,scope='stock',batch='3a',market_columns=dict(sse='extra')),
        dict(variant_id=industry_id,scope='industry',batch='3a',shared_market_column='sector'),
        dict(variant_id=new_stock,scope='stock',batch='3b',market_columns=dict(sse='duplicate'))],
        files=[dict(path=str(extra_path),sha256=sha256_file(extra_path)),
               dict(path=str(industry_path),sha256=sha256_file(industry_path))])
    extra_manifest=tmp_path/'extra-manifest.json';extra_manifest.write_text(json.dumps(extra),encoding='utf-8')
    binding=str(extra_manifest)+'#'+sha256_file(extra_manifest)
    prepared=checks.correlation_input(stock,market,extra_manifests=[binding])
    assert extra_id in prepared['names'] and prepared['stock'][new_stock].tolist()==[4.,3.,2.,1.]
    assert prepared['sources'][-1]['variants']==[extra_id,industry_id]
    assert len(prepared['stock'])==len(stock)
    assert prepared['stock'][industry_id].iloc[:3].tolist()==[.5,-.5,1.5]
    assert pd.isna(prepared['stock'][industry_id].iloc[3])
    expanded=checks.correlations(stock,market,prepared=prepared)
    industry_pair=next(r for r in expanded['pairs'] if {r['left'],r['right']}=={new_stock,industry_id})
    assert industry_pair['n']==3 and industry_pair['denominator']=='stock_days'
    assert not any(s.get('batch')=='batch3a' and s.get('columns')==0 for s in prepared['sources'])
    extra_manifest.write_text('{}',encoding='utf-8')
    with pytest.raises(ValueError,match='manifest differs'):
        checks.correlation_input(stock,market,extra_manifests=[binding])
