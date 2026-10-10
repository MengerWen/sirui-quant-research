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
    with pytest.raises(ValueError,match='identity'):
        bind_clock(path,a,b,day=DAY,revision='v1',resume=True,target_pool_identity={'manifest_sha256':'a'*64})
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


def test_messages_basis_fails_before_any_input_or_cache_is_consumed(tmp_path):
    from algobench.sse_clock import calibrate_clock_profiles
    a,b=frame('000001',1,100),frame('600000',4,30)
    rates={4:np.full(300,2.)}
    with pytest.raises(ValueError,match='incompatible'):
        calibrate_clock_profiles(a,b,day=DAY,target_message_rates=rates)
    with pytest.raises(ValueError,match='incompatible'):
        bind_clock(tmp_path/'clock.json',a,b,day=DAY,revision='v1',target_message_rates=rates)
    with pytest.raises(ValueError,match='incompatible'):
        prepare_daily_clock(DAY,sse_codes=[],szse_codes=[],root=tmp_path,revision='v1',rate_basis='messages',
                            reader=lambda *a,**k:pytest.fail('reader must not open'))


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
    def universe(*args,**kwargs):
        f=pd.DataFrame(dict(code=['600000'] if kwargs.get('exchanges')==('XSHG',) else ['000001']))
        f.attrs['xshg_reference_identity']={'manifest_sha256':'a'*64}
        return f
    monkeypatch.setattr('algobench.formal_reference.load_formal_universe',universe)
    monkeypatch.setattr('algobench.sse_clock_runtime.prepare_daily_clock',lambda *a,**k:calls.append(k))
    args=SimpleNamespace(expected_revision='v1',clock_only=True,exchange='XSHG',date=DAY,build_labels=False,
        config=tmp_path/'config',output_root=tmp_path/'out',clock_bucket_seconds=1.,resume=False,clock_rate_basis='sequence')
    assert module.run(args)==0 and calls[0]['szse_codes']==['000001']
    assert calls[0]['sse_codes']==['600000'] and calls[0]['target_pool_identity']['manifest_sha256']=='a'*64


def test_boundary_map_preserves_each_second_and_integrates_long_native_gaps():
    from algobench.sse_clock import calibrate_clock_profiles
    from algobench.sse_order_flow import profiled_sequence
    from test_sse_formal_integration import curve
    reference=curve({1:[100,200,100],2:[100,200,100]})
    target=curve({4:[10,40,20],5:[50,100,100]})
    profiles,_=calibrate_clock_profiles(reference,target,day=DAY)
    for p in profiles.values():
        for left,right,z1,z2 in zip(p.native_boundaries[:-1],p.native_boundaries[1:],
                                  p.equivalent_boundaries[:-1],p.equivalent_boundaries[1:]):
            distances=np.diff(p.map_sequence(np.linspace(left,right,21)))
            assert distances.sum()==pytest.approx(z2-z1,abs=1e-9)
        # The integrated path spans unequal slopes; the last slope alone fails.
        actual=p.map_sequence(p.native_boundaries[3])-p.map_sequence(p.native_boundaries[0])
        assert actual==400.
        assert actual!=(p.native_boundaries[3]-p.native_boundaries[0])*p.scales[2]
    p=profiles[4]
    seq=np.asarray([1005,1030,1060])
    mapped=profiled_sequence(seq,pd.to_datetime([f'{DAY} 09:30:00.5',f'{DAY} 09:30:01.5',f'{DAY} 09:30:02.5']),p)
    np.testing.assert_array_equal(np.diff(mapped),[150,150])


def test_old_clock_schema_and_cache_identity_are_not_reused(tmp_path):
    import json
    from algobench.sse_clock import load_clock_profiles
    path=tmp_path/'clock.json'
    a,b=frame('000001',1,100),frame('600000',4,10)
    bind_clock(path,a,b,day=DAY,revision='v1')
    document=json.loads(path.read_text())
    document['schema_version']='sse-channel-clock-v1'
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError,match='schema/date'):
        load_clock_profiles(path,day=DAY)
    receipt=path.with_suffix('.identity.json')
    document=json.loads(receipt.read_text())
    document['identity'].pop('schema_version')
    receipt.write_text(json.dumps(document))
    with pytest.raises(ValueError,match='identity'):
        bind_clock(path,a,b,day=DAY,revision='v1',resume=True)


def test_saved_clock_only_cannot_query_and_excludes_future_payload(tmp_path):
    from algobench.sse_clock_runtime import prepare_saved_daily_clock
    a,b=frame('000001',1,100),frame('600000',4,10)
    reference=tmp_path/'saved-reference.parquet'
    a.to_parquet(reference,index=False)
    raw=tmp_path/'raw'
    raw.mkdir()
    for table in ('order','trade','cancel'):
        pd.concat([b,b.assign(code='689009',seq=b.seq*2)]).to_parquet(raw/f'{table}.parquet',index=False)
    scope=dict(target_codes=['600000'],target_pool_identity={'manifest_sha256':'a'*64})
    p,proof=prepare_saved_daily_clock(DAY,raw_root=raw,reference_path=reference,
                                   root=tmp_path/'out',revision='v1',**scope)
    assert proof['query_count']==0 and p[4].scales==(10.,)*300
    q,other=prepare_saved_daily_clock(DAY,raw_root=raw,reference_path=reference,
                                     root=tmp_path/'out',revision='v1',resume=True,**scope)
    assert other['reused'] and p==q
    assert proof['identity']['target_pool_identity']==scope['target_pool_identity']
