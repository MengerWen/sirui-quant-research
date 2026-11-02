import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
import inspect_sse_factor_admission as admission
from algobench.formal_f40_stages import match_f40_sources
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.formal_sse_production import build_production_engine
from test_sse_factor_production import runtime


@pytest.mark.parametrize('seed',range(4))
def test_count_only_f40_matches_full_positive_graph_without_allocating_matching_graph(seed):
    rng=np.random.default_rng(seed)
    start=pd.Timestamp('2026-06-30 09:30')
    episodes=pd.DataFrame(dict(episode_id=np.arange(24),order_id=np.arange(24)+1000,
        side=np.tile(['B','S'],12),end_ts=start+pd.to_timedelta(np.arange(24)*.05,unit='s'),
        end_seq=np.arange(24)*5+1,price_tick=rng.integers(100,103,24)*100.,consumed_qty=100.))
    orders=pd.DataFrame(dict(order_id=np.arange(40)+2000,ord_type='L',side=np.tile(['S','B'],20),
        submit_ts=start+pd.to_timedelta(np.arange(40)*.05+.001,unit='s'),submit_seq=np.arange(40)*5+2,
        submit_price_tick=rng.integers(100,103,40)*100.,submit_qty=100.))
    parameters=StructuralCalibrationParameters(f40_price_upper_ticks=3,f40_search_wall_seconds=2.,lambda40=.001)
    _,reference=match_f40_sources(episodes,orders,parameters,raw_units_per_tick=100.)
    actual=admission.count_f40_candidates(episodes,orders,parameters,raw_units_per_tick=100.)
    assert actual['f40_retained_candidates']==reference['retained_candidates']>0
    assert actual['f40_maximum_side_edges']==max(row['episode']['edge_count']
        for row in reference['positive_candidate_degree_by_side'])
    assert sum(row['candidate_edges'] for row in actual['f40_sides'])==reference['candidates']


def test_public_descriptor_matches_materialized_candidates_and_frozen_f40_graph(runtime,tmp_path,monkeypatch):
    from test_sse_order_flow import book,tables
    from test_sse_public_adapter import adapt_tables
    from algobench.formal_bbo_matching import BboResponseCollector
    raw=tables(book()+[(6,'09:30:00',10,'B',400,10.),(7,'09:30:00.050',4,'S',600,10.01),
        (9,'09:30:02.050',12,'B',100,10.)],[(5,'09:30:00',10,2,'B',600,10.)],
        [(8,'09:30:02',10,'B',100)])
    public,_=adapt_tables(raw)
    engine=build_production_engine(runtime,tmp_path)
    from algobench.formal_pair_stream import produce_pair_candidate_stream,ParquetPairCandidateSink
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.event_windows import canonicalize_event_block,split_event_windows
    from algobench.formal_engine import resolve_quote_tick_metadata
    from algobench.formal_structural_calibration import build_f40_trade_episodes
    events=canonicalize_event_block(public.events,window_spec=engine.config.window_spec)
    from algobench.formal_pairing import PairCandidateBatchConfig
    target=ParquetPairCandidateSink(target=tmp_path/'reference.parquet',batch_config=PairCandidateBatchConfig())
    source=produce_pair_candidate_stream(public.lifecycle,public.event_prestate,sinks=(target,),
        source_events=split_event_windows(events).evidence_events,max_wall_seconds=3.11,
        candidate_gate_config=CandidateGateConfig(pair_horizon_seconds=3.11,quantity_gate_fraction=.1),
        date='2026-06-30',code='600000',quote_tick_metadata=resolve_quote_tick_metadata(date='2026-06-30',code='600000'))
    groups=runtime['structural_calibration']['parameter_groups'];gates=groups['f40_matching_gates']['values']
    kernel=runtime['parameters']
    params=StructuralCalibrationParameters(**{key:kernel[key] for key in
        ('theta_wall_seconds','theta_events','theta_qty','theta_price_ticks')},p=1.,
        f40_episode_wall_seconds=gates['episode_wall_seconds'],f40_episode_event_gap=gates['episode_event_gate'],
        f40_search_wall_seconds=gates['search_wall_seconds'],f40_search_event_gap=gates['search_event_gate'],
        f40_price_upper_ticks=gates['price_upper_ticks'],lambda40=groups['lambda40']['values']['lambda40'])
    episodes,_,_=build_f40_trade_episodes(public.lifecycle,canonical_events=events.frame,
        episode_wall_seconds=params.f40_episode_wall_seconds,episode_event_gap=params.f40_episode_event_gap)
    _,matching=match_f40_sources(episodes,public.lifecycle,params,raw_units_per_tick=100)
    def forbidden(*args,**kwargs):raise AssertionError('descriptor must not evaluate BBO responses')
    monkeypatch.setattr(BboResponseCollector,'consume',forbidden)
    before=set(tmp_path.rglob('*'))
    result=admission.describe_public_input(engine,public,day='2026-06-30',code='600000')
    assert result['candidate_edges']==source.stats.candidate_row_count>0
    assert result['f40_retained_candidates']==matching['retained_candidates']
    assert result['f40_maximum_side_edges']==max(row['episode']['edge_count']
        for row in matching['positive_candidate_degree_by_side'])
    assert set(tmp_path.rglob('*'))==before


def descriptor():
    identity=dict(schema_version=admission.SCHEMA,execution_revision='a'*40,date='2026-07-01')
    value=dict(schema_version=admission.SCHEMA,date='2026-07-01',identity=identity,
        stocks=[dict(code='600000',status='described',input_rows=3,input_sha256='b'*64,
            candidate_edges=5,f40_maximum_side_edges=2,f40_retained_candidates=3)],
        factor_production_accepted=False,parameters_reestimated=False,raw_three_tables_persisted=False)
    value['content_sha256']=admission.production.content_hash(value)
    return value


@pytest.mark.parametrize('change',['keys','revision','negative','fractional','input','accepted','parameters','raw'])
def test_descriptor_rejects_coverage_identity_and_unusable_counts(change):
    from copy import deepcopy
    value=descriptor();expected=deepcopy(value['identity'])
    if change=='keys':value['stocks'][0]['code']='600001'
    elif change=='revision':value['identity']['execution_revision']='c'*40
    elif change=='negative':value['stocks'][0]['candidate_edges']=-1
    elif change=='fractional':value['stocks'][0]['candidate_edges']=.5
    elif change=='input':value['stocks'][0]['input_sha256']='changed'
    elif change=='accepted':value['factor_production_accepted']=True
    elif change=='parameters':value['parameters_reestimated']=True
    elif change=='raw':value['raw_three_tables_persisted']=True
    value['content_sha256']=admission.production.content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    with pytest.raises(ValueError):admission.checked_descriptor(value,expected,['600000'])


def test_descriptor_is_compressed_and_full_namespace_budget_is_checked_before_publication(tmp_path,monkeypatch):
    import gzip,hashlib,json
    from types import SimpleNamespace
    mount=tmp_path/'mount';args=SimpleNamespace(output=mount/'A',control=tmp_path/'control')
    monkeypatch.setattr(admission.production,'MOUNT',mount)
    retained=[0];published=[]
    monkeypatch.setattr(admission.production,'client',lambda account:
        SimpleNamespace(page=lambda *args,**kwargs:dict(rows=[dict(bytes=retained[0])],complete=True)))
    monkeypatch.setattr(admission.production,'publication',lambda:None)
    def publish(source,target,**kwargs):
        published.append((source,target));return hashlib.sha256(source.read_bytes()).hexdigest()
    monkeypatch.setattr(admission,'publish_file',publish)
    value=descriptor();reference=admission.write_descriptor(args,value['date'],value)
    restored=json.loads(gzip.decompress(published[0][0].read_bytes()))
    assert reference['bytes']==published[0][0].stat().st_size
    assert admission.checked_descriptor(restored,value['identity'],['600000'])==value
    retained[0]=admission.LIMIT
    with pytest.raises(ValueError,match='64MiB'):admission.write_descriptor(args,value['date'],value)
    assert len(published)==1


def test_clock_restore_uses_pinned_native_bytes_and_rejects_changed_retained_arrays(tmp_path,monkeypatch):
    import hashlib,json
    from types import SimpleNamespace
    from algobench.sse_channel_sequence import ChannelSequenceIndex,EQUITY_CLOCK
    args=SimpleNamespace(output=tmp_path/'remote',hot=tmp_path/'hot')
    day='2026-07-01';directory=args.output/'clocks'/day;directory.mkdir(parents=True)
    index=ChannelSequenceIndex(day,1,np.array([1],np.int64),np.array([],np.int64),np.array([1,2],np.int64),
        dict(cutoff_exclusive=day+' 09:35:00',observed_messages=2),'source','code',clock=EQUITY_CLOCK)
    path=directory/'equity.npz';index.save(path)
    digest=lambda path:hashlib.sha256(Path(path).read_bytes()).hexdigest()
    proof=dict(date=day,indices={'1':dict(name=path.name,sha256=digest(path),identity=index.identity)})
    target=directory/'clock.json';target.write_text(json.dumps(proof))
    reference=dict(path=str(target),sha256=digest(target))
    class Native:
        def read_json(self,path,**kwargs):return json.loads(Path(path).read_bytes()),digest(path)
        def readback_sha256(self,path):return digest(path)
        def stage_verified(self,path,destination,*,expected_sha256,maximum_bytes):
            raw=Path(path).read_bytes();assert len(raw)<=maximum_bytes and digest(path)==expected_sha256
            Path(destination).write_bytes(raw)
    monkeypatch.setattr(admission.production,'publication',Native)
    assert admission.restore_clock(args,day,reference)==proof
    actual=ChannelSequenceIndex.load(args.hot/'clocks'/day/path.name,expected_clock=EQUITY_CLOCK,
        expected_identity=index.identity)
    np.testing.assert_array_equal(actual.observed,index.observed)
    path.write_bytes(path.read_bytes()+b'changed')
    with pytest.raises(ValueError):admission.restore_clock(args,day,reference)
