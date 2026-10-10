from types import SimpleNamespace
import numpy as np
import pandas as pd
import pytest
from algobench.sse_clock_runtime import bind_clock,prepare_daily_clock,preopen_pool,FIELDS

DAY='2026-06-30'


def frame(code,channel,slope):
    return pd.DataFrame([dict(code=code,channel_no=channel,seq=100+i*slope,
        data_time=pd.Timestamp(f'{DAY} 09:29:59')+pd.Timedelta(seconds=i)) for i in range(302)])


def test_cache_binds_date_rule_width_revision_inputs_and_profile_bytes(tmp_path):
    a,b=frame('000001',1,100),frame('600000',4,10)
    path=tmp_path/'clock.json'
    p,identity,reused=bind_clock(path,a,b,day=DAY,revision='v1')
    assert not reused and np.allclose(p[4].scales,10)
    q,_,reused=bind_clock(path,a,b,day=DAY,revision='v1',resume=True)
    assert reused and q==p
    for kwargs in [dict(revision='v2'),dict(bucket_seconds=2.),dict(day='2026-06-29')]:
        with pytest.raises(ValueError,match='identity'):
            bind_clock(path,a,b,**{**dict(day=DAY,revision='v1'),**kwargs},resume=True)
    changed=b.copy()
    changed.loc[0,'seq']+=1
    with pytest.raises(ValueError,match='identity'):
        bind_clock(path,a,changed,day=DAY,revision='v1',resume=True)
    path.write_text(path.read_text().replace('10.0','9.0'))
    with pytest.raises(ValueError,match='hash'):
        bind_clock(path,a,b,day=DAY,revision='v1',resume=True)


def test_cache_and_pool_ignore_payloads_at_and_after_causal_cutoffs(tmp_path):
    a,b=frame('000001',1,100),frame('600000',4,10)
    path=tmp_path/'clock.json'
    p,identity,_=bind_clock(path,a,b,day=DAY,revision='v1')
    future=pd.DataFrame([dict(code='bad',channel_no='bad',seq='bad',data_time=f'{DAY} 09:35:00')])
    q,other,_=bind_clock(path,pd.concat([a,future]),pd.concat([b,future]),day=DAY,revision='v1',resume=True)
    assert p==q and identity==other
    assert preopen_pool(pd.concat([a,a.assign(code='000002',data_time=pd.Timestamp(f'{DAY} 09:30:00'))]),DAY,1)==['000001']


def test_automatic_stage_generates_then_reuses_without_queries_and_rejects_changed_inputs(tmp_path):
    a,b=frame('000001',1,100),frame('600000',4,10)
    calls=[]
    def reader(day,codes,**kwargs):
        calls.append((tuple(codes),kwargs.get('upper')))
        f=b if codes[0].startswith('6') else a
        yield SimpleNamespace(code=codes[0],order=f,trade=f.iloc[:0],cancel=f.iloc[:0])
    kwargs=dict(sse_codes=['600000'],szse_codes=['000001'],root=tmp_path,revision='v1',reader=reader)
    p,proof=prepare_daily_clock(DAY,**kwargs)
    assert len(calls)==3 and not proof['reused']
    q,proof=prepare_daily_clock(DAY,**kwargs,resume=True)
    assert len(calls)==3 and proof['reused'] and p==q
    with pytest.raises(ValueError,match='identity'):
        prepare_daily_clock(DAY,**{**kwargs,'revision':'v2'},resume=True)
    changed=b.assign(seq=b.seq*2)
    stock=SimpleNamespace(code='600000',order=changed,trade=changed.iloc[:0],cancel=changed.iloc[:0])
    with pytest.raises(ValueError,match='identity'):
        prepare_daily_clock(DAY,**kwargs,resume=True,target_stream=iter([stock]))


def test_complete_message_counts_keep_sequence_gaps_out_of_target_rates(tmp_path):
    from algobench.sse_clock import calibrate_clock_profiles
    a,b=frame('000001',1,100),frame('600000',4,30)
    rates={4:np.full(300,2.)}
    p,proof=calibrate_clock_profiles(a,b,day=DAY,target_message_rates=rates)
    assert p[4].scales==(50.,)*300 and proof['target_rate_basis']=='messages'
    bind_clock(tmp_path/'clock.json',a,b,day=DAY,revision='v1',target_message_rates=rates)
    with pytest.raises(ValueError,match='identity'):
        bind_clock(tmp_path/'clock.json',a,b,day=DAY,revision='v1',resume=True,target_message_rates={4:np.full(300,3.)})


def test_decimal_message_segments_use_exact_boundaries():
    from algobench.sse_clock_runtime import message_buckets
    f=pd.DataFrame(dict(channel_no=[4]*5,data_time=pd.to_datetime([f'{DAY} 09:30:00.299999999',
        f'{DAY} 09:30:00.300000000',f'{DAY} 09:30:00.700000000',f'{DAY} 09:34:59.999999999',f'{DAY} 09:35:00.000000000'])))
    rates=message_buckets(f,DAY,.1)[4]
    assert len(rates)==3000 and rates[[2,3,7,2999]].tolist()==[10.]*4 and rates.sum()==40.
    assert message_buckets(f,DAY,1.)[4].sum()==4.


def test_formal_spool_preserves_full_payload_and_original_query_receipts(tmp_path):
    from dataclasses import asdict
    from algobench.sse_clock_runtime import spool_scheduler_factory
    from snapshot.query_plan import QueryPlan,QueryTelemetry
    from snapshot.io import DataTimeInterval
    f=frame('600000',4,10).assign(qty=100)
    for t in ('order','trade','cancel'):
        f.to_parquet(tmp_path/f'600000-{t}.parquet',index=False)
    receipt=QueryTelemetry(DAY,'order',1,len(f),1000,0.,1.,1000,
        data_time_intervals=(DataTimeInterval(None,f'{DAY} 09:35:00'),))
    factory=spool_scheduler_factory(lambda *a,**k:SimpleNamespace(),tmp_path,DAY,[asdict(receipt)])
    scheduler=factory(None)
    receipts=[]
    raw=list(scheduler.streaming_loader(QueryPlan.for_research(DAY,['600000'],tables=('order','trade','cancel')),telemetry_sink=receipts.append))
    pd.testing.assert_frame_equal(raw[0].order,f,check_exact=True)
    assert receipts==[receipt]


def test_clock_only_entry_runs_before_structural_parameters_and_score_preflight(monkeypatch,tmp_path):
    import importlib.util
    from pathlib import Path
    spec=importlib.util.spec_from_file_location('clock_runner',Path(__file__).resolve().parents[3]/'scripts/run_open5m_raw_bank.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls=[]
    monkeypatch.setattr(module.subprocess,'check_output',lambda *a,**k:'v1\n')
    monkeypatch.setattr(module,'load_config',lambda *a:None)
    monkeypatch.setattr('algobench.formal_reference.load_formal_universe',lambda *a,**k:pd.DataFrame(dict(code=['000001'])))
    monkeypatch.setattr('algobench.sse_clock_runtime.prepare_daily_clock',lambda *a,**k:calls.append(k))
    args=SimpleNamespace(expected_revision='v1',clock_only=True,exchange='XSHG',date=DAY,build_labels=False,
        config=tmp_path/'config',output_root=tmp_path/'out',clock_bucket_seconds=1.,resume=False,clock_rate_basis='messages')
    assert module.run(args)==0 and calls[0]['szse_codes']==['000001']
