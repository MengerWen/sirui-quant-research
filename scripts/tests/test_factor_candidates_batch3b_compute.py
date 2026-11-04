import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_factor_candidates_batch3b_compute as compute
from algobench.read_cache import sha256_file


@pytest.mark.parametrize('workers,seconds,expected',[
    ({4:3,8:4,16:4},{4:164.,8:87.,16:88.},(8,16)),
    ({4:3,8:7,16:10},{4:164.,8:87.,16:88.},(8,8)),
    ({4:3,8:4,16:4},{4:80.,8:87.,16:88.},(4,4)),
])
def test_future_configuration_preserves_the_fastest_observed_worker_concurrency(workers,seconds,expected):
    trials={c:dict(workers=n) for c,n in workers.items()}
    times={'future_checks_'+str(c):dict(wall_seconds=t) for c,t in seconds.items()}
    assert compute.future_configuration(trials,times)==expected


def test_lead_and_events_keep_their_values_without_pressure_source():
    from test_verify_factor_candidates_batch3b import synthetic_case
    raw,days,pool,flow,endpoints,weights,minutes,events,metadata=synthetic_case()
    all_stock,all_market,_=compute.panels(raw,days,pool,flow,endpoints,weights,minutes,events,metadata)
    missing_flow=pd.DataFrame(columns=['date','etf','net_flow'])
    stock,market,_=compute.panels(raw,days,pool,missing_flow,endpoints,weights,minutes,events,metadata,
                                ['lead','events'])
    columns=[c for c in stock if c.startswith('VAR-')]
    assert len(columns)==4 and len([c for c in market if c.startswith('VAR-')])==2
    assert not any('PRESSURE' in c for c in stock)
    pd.testing.assert_frame_equal(stock,all_stock[stock.columns],check_exact=True)
    pd.testing.assert_frame_equal(market,all_market,check_exact=True)


def test_historical_warmup_is_pending_until_full_period_finiteness_is_known():
    z='VAR-EVENT-CONGESTION-001-02';raw='VAR-EVENT-CONGESTION-001-01'
    stock=pd.DataFrame({'date':['2024-01-02']})
    market=pd.DataFrame({raw:[.1],z:[float('nan')]})
    assert compute.column_admission(stock,market,set(),pilot=True)==(set(),{z})
    assert compute.column_admission(stock,market,set(),pilot=False)==({z},set())
    assert compute.column_admission(stock,market,{z},pilot=True)==({z},set())
    market.loc[1,z]=.2
    assert compute.column_admission(stock,market,set(),pilot=False)==(set(),set())


def test_model_release_notice_must_follow_the_hold_and_precede_execution():
    from datetime import datetime
    now=datetime.fromisoformat('2026-11-04T20:00:00+08:00')
    for value in ('2026-11-04T15:36:15+08:00','2026-11-04T19:00:00','2026-11-04T21:00:00+08:00'):
        with pytest.raises(ValueError,match='release notice'):compute.release_notice(value,now)
    assert compute.release_notice('2026-11-04T19:00:00+08:00',now).hour==19


def test_returned_etf_grid_accepts_zero_volume_and_refuses_wrong_or_duplicate_labels():
    from test_factor_candidates_batch3b_prefix_sample import minutes,DAY
    frame=minutes().assign(volume=0.)
    assert compute.validate_etf_day(frame,DAY)==1
    with pytest.raises(ValueError,match='240-label'):compute.validate_etf_day(frame.iloc[:-1],DAY)
    altered=frame.copy();altered.loc[0,'timestamp']=altered.loc[1,'timestamp']
    with pytest.raises(ValueError,match='240-label'):compute.validate_etf_day(altered,DAY)


def test_panel_publication_uses_frozen_names_and_preserves_accepted_bytes(tmp_path,monkeypatch):
    (tmp_path/'input-publication.json').write_text(json.dumps(dict(manifest_sha256='synthetic')),encoding='utf-8')
    monkeypatch.setattr(compute.source.batch2,'native_readback',lambda root,rows:rows)
    args=SimpleNamespace(root=tmp_path,revision='synthetic')
    stock=pd.DataFrame(dict(date=['2024-01-02'],code=['600000'],market=['sse'],
        **{'VAR-ETF-PRESSURE-001-01':[.0125]}))
    market=pd.DataFrame(dict(date=['2024-01-02'],**{'VAR-EVENT-CONGESTION-001-01':[.2]}))
    manifest=compute.values(args,'values',stock,market)
    assert len(manifest['records'])==2 and len(manifest['blocked'])==7
    frame=pd.read_parquet(tmp_path/'values/sse-2024.parquet')
    name=next(r for r in manifest['records'] if r['scope']=='stock')['market_columns']['sse']
    assert list(frame)==['date','code',name]
    again=compute.values(args,'values',stock,market)
    assert again==manifest
    path=tmp_path/'values/sse-2024.parquet';original=sha256_file(path)
    stock.loc[0,'VAR-ETF-PRESSURE-001-01']=.5
    with pytest.raises(AssertionError):compute.values(args,'values',stock,market)
    assert sha256_file(path)==original


def test_complete_pilot_wires_nine_prefixes_future_checks_and_publication(tmp_path,monkeypatch):
    from test_verify_factor_candidates_batch3b import synthetic_case
    import verify_factor_candidates_batch3b_checks as checks
    raw,days,pool,flow,endpoints,weights,minutes,events,metadata=synthetic_case()
    endpoints.loc[endpoints.date.eq(days[45]),'ret']=float('nan')
    pool=pool.merge(raw[['date','code','total_turnover']],on=['date','code'])
    pool['listed_date']=days[1];pool['is_suspended']=False
    pool.loc[pool.date.eq(days[10])&pool.code.eq('600001'),'is_suspended']=True
    metadata['pool_keys_sha256']={d:compute.source.batch2.base.content_hash(sorted(g.code)) for d,g in pool.groupby('date')}
    formal=pool.loc[pool.date.ge('2024-01-02')].copy()
    monkeypatch.setattr(compute,'admission',lambda args:dict(model_released_at='synthetic'))
    monkeypatch.setattr(compute,'feature_inputs',lambda:(raw,days,pool,formal,{}))
    monkeypatch.setattr(compute,'source_inputs',lambda args:(weights,minutes,events,metadata,
        dict(manifest_sha256='synthetic',publication_wall_seconds=12.5),{}))
    def primitive(args,selected,kind):
        frame=flow if kind=='etf' else endpoints
        return frame.loc[frame.date.isin(selected)].copy(),[]
    monkeypatch.setattr(compute,'primitives',primitive)
    monkeypatch.setattr(compute.source.batch2,'native_readback',lambda root,rows:rows)
    monkeypatch.setattr(checks,'raw_checks',lambda *args:dict(synthetic_adapter=True))
    real_future=checks.future_checks
    future_cache=[];future_workers=[]
    def local_future_adapter(*args,workers):
        future_workers.append(workers)
        if not future_cache:future_cache.append(real_future(*args,workers=1))
        return dict(future_cache[0],workers=1)
    monkeypatch.setattr(checks,'future_checks',local_future_adapter)
    monkeypatch.setattr(checks,'correlation_input',lambda *args:dict())
    monkeypatch.setattr(checks,'correlations',lambda *args,**kwargs:dict(pairs=[],high=[],max_abs_by_new_column={},sources=[],market_shared=True))
    (tmp_path/'input-publication.json').write_text(json.dumps(dict(manifest_sha256='synthetic')),encoding='utf-8')
    for name,body in [('etf-source-r01',dict(acquisition_estimates=dict(longest_day_seconds=1))),
                       ('lead-source-r01',dict(full_stock_minute_acquisition_seconds=1))]:
        path=tmp_path/'runs'/name;path.mkdir(parents=True)
        (path/('source-gate.json' if name.startswith('etf') else 'lead-source-gate.json')).write_text(json.dumps(body),encoding='utf-8')
    args=SimpleNamespace(root=tmp_path,revision='synthetic',stage='gate',attempt='r01',hot=tmp_path/'hot',
                         families=['pressure','lead','events'])
    compute.execute(args)
    result=json.loads((tmp_path/'pilot-acceptance-r01.json').read_text(encoding='utf-8'))
    assert len(result['prefixes']['checks'])==90
    assert all(r['passed'] for r in result['prefixes']['checks'])
    assert result['prefixes']['basket_coverage_case']['kind']=='missing_basket_coverage'
    assert result['prefixes']['basket_coverage_case']['coverage']==0
    assert sum(r.get('kind')=='missing_basket_coverage' for r in result['prefixes']['checks'])==3
    assert all(r['passed'] for r in result['future']['checks'])
    assert set(result['duration']['worker_trials'])=={'4','8','16'}
    assert future_workers==[3,7,15]
    assert set(result['duration']['future_worker_trials'])=={'4','8','16'}
    assert result['duration']['components']['input_publication']==12.5
    audit=json.loads((tmp_path/'input-audit-gate-r01.json').read_text(encoding='utf-8'))
    assert audit['source_manifest_sha256']=='synthetic'
    assert not (tmp_path/'COMPLETE.json').exists()
