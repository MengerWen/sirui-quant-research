from pathlib import Path
import sys
import json
import numpy as np
import pandas as pd
import pytest

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'scripts'))
from run_cancel_phase_prescreen import load_contract,validate_approval,compute_stock
from evaluate_cancel_phase_prescreen import decomposition,evaluate_day,summarize_uncertainty,LABEL,rank_design
from algobench.cancel_phase_prescreen import descriptor_names


def test_contract_requires_frozen_workload(tmp_path):
    path=ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml'
    c=load_contract(path)
    assert c['history_authorized'] is False and c['bootstrap_repeats']==128
    changed=tmp_path/'config.yaml'
    changed.write_text(path.read_text(encoding='utf-8').replace('bootstrap_repeats: 128','bootstrap_repeats: 64'),encoding='utf-8')
    with pytest.raises(ValueError,match='contract'):load_contract(changed)


def test_history_requires_explicit_bound_approval(tmp_path):
    c=load_contract(ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml')
    with pytest.raises(ValueError,match='human approval'):validate_approval(c,None,'a'*40)
    p=tmp_path/'approval.json';p.write_text(json.dumps({'approved':True,'performance_passed':True}))
    with pytest.raises(ValueError,match='identity'):validate_approval(c,p,'a'*40)


def test_return_decomposition_keeps_zero_and_missing_conditional_mean():
    d=decomposition(np.array([.03,-.01,0,np.nan]),minimum=3)
    assert d['mean_return']==pytest.approx(d['up_contribution']-d['down_loss_contribution'])
    assert d['zero_count']==1 and d['count']==3
    d=decomposition(np.zeros(30))
    assert np.isnan(d['conditional_up']) and d['up_contribution']==0
    assert decomposition(np.ones(29))['status']=='insufficient_cell'


def frames():
    rng=np.random.default_rng(1);n=60
    keys=dict(date=['2026-06-30']*n,code=[f'{i:06}' for i in range(n)])
    factors=pd.DataFrame({**keys,'direction':'total',**{name:rng.normal(size=n) for name in descriptor_names()},'eligible_orders':rng.integers(100,1000,n)})
    markets=pd.DataFrame({**keys,'price':rng.uniform(1,10,n),'rv':rng.uniform(0,.01,n),'trade_amount':rng.uniform(1,100,n),
        'spread_relative':rng.uniform(.001,.005,n),'best_depth':rng.uniform(1,100,n),'price_direction':rng.choice([-1,0,1],n),'volume_imbalance':rng.uniform(-1,1,n)})
    labels=pd.DataFrame({**keys,LABEL:rng.normal(size=n)/100})
    return factors,markets,labels


def test_daily_common_sample_and_all_groups_survive_missing_state():
    f,m,l=frames();m.loc[0,'rv']=np.nan
    d=evaluate_day(f,m,l)
    corr=d.loc[d.analysis.eq('correlation')]
    assert corr.common_count.eq(59).all()
    assert corr.common_sample_loss.eq(1).all()
    for name in descriptor_names():
        groups=d.loc[d.descriptor.eq(name)&d.analysis.eq('conditional_groups')]
        assert set(groups.peak_group)=={1,2,3,4,5}
    changed=l.copy();changed[LABEL]*=-1
    other=evaluate_day(f,m,changed)
    assert not d.equals(other)
    pd.testing.assert_frame_equal(f,frames()[0])


def test_rank_deficiency_uses_fixed_control_order():
    a=np.arange(40,dtype=float)
    _,keep=rank_design(np.column_stack([a,a,2*a,np.ones(40),a%3]))
    assert keep==[0,4]


def test_uncertainty_preserves_common_names_and_migration_probabilities():
    n=len(descriptor_names());points=np.tile(np.arange(4)[:,None],(1,n)).astype(float)
    samples=np.repeat(points[:,None,:],8,axis=1)
    samples[0,0,0]=np.nan
    result=summarize_uncertainty(points,samples,estimable=[True,True,True,False])
    first=result.loc[result.descriptor.eq(descriptor_names()[0])]
    assert first.rank_common_count.eq(2).all()
    assert first.loc[first.stock_index.eq(0),'rank_low'].isna().all()
    probabilities=result[[f'group_{i}_probability' for i in range(1,6)]]
    np.testing.assert_allclose(probabilities.sum(axis=1,min_count=1).dropna(),1)
    assert result.loc[result.stock_index.eq(3),'standard_error'].isna().all()


def test_full_stock_builder_cannot_use_future_events():
    from test_cancel_phase_panel import events,DAY
    raw=events();a=compute_stock(raw,DAY,'000001')
    future=raw.iloc[:1].copy();future['ts']=pd.Timestamp(DAY+' 09:36');future['seq']=999;future['order_id']=999
    b=compute_stock(pd.concat([raw,future],ignore_index=True),DAY,'000001')
    for direction in ('total','buy','sell'):
        np.testing.assert_allclose(a['point'][direction],b['point'][direction],equal_nan=True)
    np.testing.assert_allclose(a['quote_mid'],b['quote_mid'],equal_nan=True)
    empty=compute_stock(raw.iloc[:0],DAY,'000001')
    assert empty['status']=='no_source_data'


@pytest.mark.parametrize('reuse_executor',[False,True])
def test_complete_daily_artifact_writer_keeps_full_workload(tmp_path,reuse_executor):
    from test_cancel_phase_panel import events,DAY
    from run_cancel_phase_prescreen import materialize_day
    from copy import deepcopy
    base=compute_stock(events(),DAY,'000001')
    results=[]
    for code in ('000001','000002','000003'):
        r=deepcopy(base);r['code']=code;results.append(r)
    labels=pd.DataFrame(dict(date=[DAY]*3,code=[r['code'] for r in results],**{LABEL:[.01,np.nan,-.02]}))
    c=load_contract(ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml')
    if reuse_executor:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=1) as executor:
            f,m,d=materialize_day(results,labels,tmp_path/'day',c,executor=executor)
            assert executor.submit(lambda:7).result()==7
    else:f,m,d=materialize_day(results,labels,tmp_path/'day',c)
    assert len(f)==9 and len(m)==3
    u=pd.read_parquet(tmp_path/'day/uncertainty.parquet')
    assert len(u)==3*3*3*len(descriptor_names())
    assert set(d.direction)=={'total','buy','sell'}
    assert set(pd.read_parquet(tmp_path/'day/peak_statistics.parquet').submit_window)=={'full','early','late','last10s'}
    from run_cancel_phase_prescreen import render_daily_evidence
    reference=tmp_path/'reference';reference.mkdir()
    render_daily_evidence(results,f,u,reference)
    keys=['direction','descriptor','block_seconds','support_layer','factor_group']
    a=pd.read_parquet(tmp_path/'day/support_diagnostics.parquet')
    b=pd.read_parquet(reference/'support_diagnostics.parquet')
    for frame in (a,b):
        for key in ('direction','descriptor','support_layer'):frame[key]=frame[key].astype(str)
    a=a.sort_values(keys).reset_index(drop=True);b=b.sort_values(keys).reset_index(drop=True)
    pd.testing.assert_frame_equal(a[b.columns],b,check_dtype=False,check_categorical=False)


def test_outer_timer_records_failed_child_as_failed_business(tmp_path):
    import subprocess
    command=[sys.executable,str(ROOT/'scripts/run_cancel_phase_prescreen.py'),'--expected-revision','0'*40,
        '--output',str(tmp_path/'output'),'--scratch',str(tmp_path/'scratch'),
        '--progress-hot-path',str(tmp_path/'progress.json'),'--input-audit',str(tmp_path/'audit.json')]
    result=subprocess.run(command,capture_output=True,text=True)
    assert result.returncode!=0
    timing=json.loads((tmp_path/'timing.json').read_text(encoding='utf-8'))
    status=json.loads((tmp_path/'PRESCREEN_RESULT.json').read_text(encoding='utf-8'))
    assert timing['full_day_wall_seconds']>0 and timing['exit_code']!=0
    assert not status['business_complete'] and not status['review_ready'] and not status['history_authorized']


def test_batch_quantiles_match_numpy_with_variable_missing_counts():
    from evaluate_cancel_phase_prescreen import row_quantiles
    import warnings
    rng=np.random.default_rng(314)
    values=rng.normal(size=(80,128));values[rng.uniform(size=values.shape)<.35]=np.nan
    values[0]=np.nan;values[1]=2;values[2,1:]=np.nan
    with warnings.catch_warnings():
        warnings.simplefilter('ignore',RuntimeWarning)
        expected=np.nanquantile(values,[.025,.975],axis=1)
    np.testing.assert_allclose(row_quantiles(values),expected,atol=1e-15,rtol=1e-15,equal_nan=True)


def test_batch_shapes_match_explicit_bin_search():
    from algobench.cancel_phase_prescreen_output import batch_shapes
    from algobench.cancel_phase_prescreen import shape_statistics
    rng=np.random.default_rng(5);hist=rng.poisson(1,size=(23,900))
    hist[0]=0;hist[0,0]=4;hist[1]=0
    batch=batch_shapes(hist)
    for i,h in enumerate(hist):
        reference=shape_statistics(h)
        for field in ('peak_position_ms','peak_offset_ms','peak_width_ms'):
            np.testing.assert_allclose(batch[field][i],[r[field] for r in reference],equal_nan=True)
        assert batch['shape_status'][i].tolist()==[r['shape_status'] for r in reference]


def test_shared_samples_and_sparse_blocks_preserve_full_arrays(tmp_path):
    from test_cancel_phase_panel import events,DAY
    from algobench.cancel_phase_prescreen_output import sample_values,sample_mapping,sparse_block_side
    path=tmp_path/'bootstrap.npy'
    mapped=np.lib.format.open_memmap(path,mode='w+',dtype=float,shape=(1,3,3,128,len(descriptor_names())))
    mapped._mmap.close()
    a=compute_stock(events(),DAY,'000001');b=compute_stock(events(),DAY,'000001',str(path),0)
    try:
        for seconds in (5,10,20):
            for direction in ('total','buy','sell'):
                np.testing.assert_array_equal(sample_values(a,seconds,direction),sample_values(b,seconds,direction))
            for side in (0,1):
                off,idx,count=sparse_block_side(b['blocks'][seconds],side)
                reconstructed=np.zeros_like(a['blocks'][seconds]['hist'][side])
                for i in range(len(off)-1):reconstructed[i,idx[off[i]:off[i+1]]]=count[off[i]:off[i+1]]
                np.testing.assert_array_equal(reconstructed,a['blocks'][seconds]['hist'][side])
    finally:
        sample_mapping(str(path))._mmap.close();sample_mapping.cache_clear()


def test_prepared_replay_accepts_stock_input_arrays():
    from algobench import cancel_phase_prescreen_startup
    from test_cancel_phase_panel import events,DAY
    result=compute_stock(events(),DAY,'000001')
    assert result['raw_events']==7 and result['status']=='observed'


def test_numeric_event_sharing_preserves_market_and_unknown_order_semantics():
    from test_cancel_phase_panel import events,DAY
    from algobench.cancel_phase_panel import canonicalize_phase_events
    from algobench.event_windows import split_event_windows
    from algobench.cancel_phase_prescreen_market import attach_numeric_events,market_states
    a=canonicalize_phase_events(events(),day=DAY);b=attach_numeric_events(a)
    assert b.event_arrays is not None and not b.event_arrays.qty.flags.writeable
    x=market_states(a,split_event_windows(a),day=DAY);y=market_states(b,split_event_windows(b),day=DAY)
    pd.testing.assert_series_equal(pd.Series(x[0]),pd.Series(y[0]))
    np.testing.assert_array_equal(x[1],y[1]);np.testing.assert_array_equal(x[2],y[2])
    bad=events();bad.loc[bad.etype.eq('order'),'side']='N'
    c=canonicalize_phase_events(bad,day=DAY)
    assert attach_numeric_events(c).event_arrays is None


def test_point_scores_keep_single_row_rounding_for_rank_ties():
    from algobench.cancel_phase_prescreen import Orders,measure_orders,descriptors
    rng=np.random.default_rng(87);n=80
    orders=Orders(rng.integers(0,270000,n),rng.integers(0,2,n),rng.integers(100,1000,500)*10,rng.integers(0,n,500))
    r=measure_orders(orders,code='000001')
    for direction,sides in [('total',[0,1]),('buy',[0]),('sell',[1])]:
        b=r['blocks'][10];h=b['hist'][sides].sum(axis=(0,1))[None,:]
        reference=descriptors(h,np.array([b['count'][sides].sum()]),np.array([b['self_count'][sides].sum()]),
            {p:v[sides].sum(axis=0).sum(axis=0)[None,:] for p,v in b['self_power'].items()})[0]
        np.testing.assert_array_equal(r['point'][direction][:-6],reference[:-6])


def test_direct_order_projection_matches_formal_ledger_and_defers_anomalies():
    from test_cancel_phase_panel import events,DAY
    from algobench.cancel_phase_panel import canonicalize_phase_events
    from algobench.event_windows import split_event_windows
    from algobench.formal_lifecycle import build_cancel_phase_lifecycle
    from algobench.cancel_phase_prescreen_market import attach_numeric_events
    from algobench.cancel_phase_prescreen import clean_order_arrays,orders_from_lifecycle
    raw=events();canonical=attach_numeric_events(canonicalize_phase_events(raw,day=DAY))
    expected=orders_from_lifecycle(build_cancel_phase_lifecycle(split_event_windows(canonical)),canonical.frame,day=DAY)
    actual=clean_order_arrays(canonical,day=DAY)
    assert actual is not None
    for field in ('submit_ms','side','lag_ms','event_order'):
        np.testing.assert_array_equal(getattr(actual,field),getattr(expected,field))
    for field,value in [('qty',10**9),('order_id',987654321)]:
        bad=raw.copy();bad.loc[bad.etype.eq('cancel'),field]=value
        c=attach_numeric_events(canonicalize_phase_events(bad,day=DAY))
        assert clean_order_arrays(c,day=DAY) is None


def test_grouped_pairwise_spearman_matches_pairwise_missing_and_ties():
    from evaluate_cancel_phase_prescreen import pairwise_spearman
    rng=np.random.default_rng(56);values=rng.integers(-4,5,size=(80,24)).astype(float)
    values[:12,0:8]=np.nan;values[15:27,8:16]=np.nan;values[:,23]=3
    frame=pd.DataFrame(values)
    np.testing.assert_allclose(pairwise_spearman(frame),frame.corr(method='spearman',min_periods=30),rtol=1e-12,atol=1e-12,equal_nan=True)


def test_historical_model_training_is_invariant_to_evaluation_period_changes():
    from cancel_phase_prescreen_history import diagnostic_models
    parts=[]
    for day in ('2024-01-03','2025-01-03','2026-01-05'):
        f,m,l=frames()
        for frame in (f,m,l):frame['date']=day
        m['return_5m']=m.price_direction*.002
        parts.append((f,m,l))
    f,m,l=[pd.concat([p[i] for p in parts],ignore_index=True) for i in range(3)]
    c=load_contract(ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml')
    names=descriptor_names()[:1]
    daily,before=diagnostic_models(f,m,l,c,names=names)
    f2=f.copy();f2.loc[f2.date.ge('2025'),names[0]]*=10000
    l2=l.copy();l2.loc[l2.date.ge('2025'),LABEL]*=-10
    _,after=diagnostic_models(f2,m,l2,c,names=names)
    a=[v for v in before if v['split']=='2024_to_2025'];b=[v for v in after if v['split']=='2024_to_2025']
    for x,y in zip(a,b):
        assert x['transform']==y['transform']
        np.testing.assert_array_equal(x['coefficients'],y['coefficients'])
        assert x['training_end']<x['evaluation_start']
    assert set(daily.model)==set(c['history_models'])


def test_arrow_dictionary_transport_preserves_full_stock_result():
    import pyarrow as pa
    import pyarrow.compute as pc
    from test_cancel_phase_panel import events,DAY
    raw=events();table=pa.Table.from_pandas(raw,preserve_index=False)
    for name in ('code','etype','side','ord_type'):
        table=table.set_column(table.schema.get_field_index(name),name,pc.dictionary_encode(table[name]))
    a=compute_stock(raw,DAY,'000001');b=compute_stock(table,DAY,'000001')
    for direction in ('total','buy','sell'):
        np.testing.assert_array_equal(a['point'][direction],b['point'][direction])
    np.testing.assert_array_equal(a['quote_mid'],b['quote_mid'])


def test_uncertainty_feature_shards_preserve_common_rank_sample():
    rng=np.random.default_rng(9);n=len(descriptor_names())
    points=rng.normal(size=(12,n));draws=rng.normal(size=(12,8,n));draws[0,0,0]=np.nan
    expected=summarize_uncertainty(points,draws,estimable=np.ones(12,bool))
    actual=pd.concat([summarize_uncertainty(points[:,lo:hi],draws[:,:,lo:hi],estimable=np.ones(12,bool),names=descriptor_names()[lo:hi]) for lo,hi in ((0,53),(53,n))],ignore_index=True)
    pd.testing.assert_frame_equal(actual,expected)


def test_owned_arrow_spool_preserves_stock_and_source_identity(tmp_path,monkeypatch):
    import pyarrow as pa
    from queue import Queue
    from test_cancel_phase_panel import events,DAY
    import run_open5m_cancel_phase_panel as source
    from run_cancel_phase_prescreen import stream_source_to_local
    raw=events()
    def fake_source(day,codes,summary,**kwargs):
        yield '000001',pa.Table.from_pandas(raw,preserve_index=False)
        summary['input_identity']={'source':'synthetic','rows':len(raw)}
    monkeypatch.setattr(source,'iter_source',fake_source)
    q=Queue();stream_source_to_local(DAY,['000001'],tmp_path/'source',q)
    kind,code,path=q.get_nowait();assert kind=='stock' and code=='000001'
    a=compute_stock(raw,DAY,code);b=compute_stock(path,DAY,code)
    for direction in ('total','buy','sell'):np.testing.assert_array_equal(a['point'][direction],b['point'][direction])
    kind,summary=q.get_nowait()
    assert kind=='complete' and summary['input_identity']=={'source':'synthetic','rows':len(raw)}
    assert summary['source_spool_seconds']>=0 and summary['source_queue_wait_seconds']>=0


def test_publication_waits_for_complete_persistent_files(tmp_path):
    from algobench.cancel_phase_prescreen_output import start_publication,end_publication,persist_parquet,WRITTEN_HASHES
    import hashlib
    stage=tmp_path/'stage';destination=tmp_path/'persistent';stage.mkdir()
    start_publication(stage,destination)
    frame=pd.DataFrame({'a':[1.,np.nan,3.]})
    try:
        persist_parquet(frame,stage/'part.parquet')
        (stage/'metadata.json').write_text('{"complete":true}')
    finally:end_publication()
    assert (destination/'metadata.json').read_text()=='{"complete":true}'
    assert hashlib.sha256((destination/'part.parquet').read_bytes()).hexdigest()==WRITTEN_HASHES[str(stage/'part.parquet')]
    pd.testing.assert_frame_equal(pd.read_parquet(destination/'part.parquet'),frame)


def test_columnar_uncertainty_keeps_all_values_and_null_masks():
    rng=np.random.default_rng(73);n=len(descriptor_names());points=rng.normal(size=(11,n));draws=rng.normal(size=(11,128,n))
    draws[0,:80,0]=np.nan;draws[1,:,1]=np.nan;draws[2]=1
    expected=summarize_uncertainty(points,draws,estimable=[True]*10+[False])
    actual=summarize_uncertainty(points,draws,estimable=[True]*10+[False],as_arrow=True).to_pandas()
    for column in ('descriptor','status','rank_status'):
        actual[column]=actual[column].astype(object);expected[column]=expected[column].astype(object)
    pd.testing.assert_frame_equal(actual,expected,check_dtype=False)
    assert np.isfinite(draws[10]).all()


def test_feature_major_shared_panel_preserves_stock_and_feature_axes(tmp_path):
    from test_cancel_phase_panel import events,DAY
    from algobench.cancel_phase_prescreen_output import sample_values,sample_panel,sample_mapping
    path=tmp_path/'feature-major.npy'
    m=np.lib.format.open_memmap(path,mode='w+',dtype=float,shape=(3,3,len(descriptor_names()),2,128));m._mmap.close()
    a=compute_stock(events(),DAY,'000001');b=compute_stock(events(),DAY,'000001',str(path),0)
    second=events();second['code']='000002'
    c=compute_stock(second,DAY,'000002',str(path),1)
    try:
        for seconds in (5,10,20):
            for direction in ('total','buy','sell'):
                np.testing.assert_array_equal(sample_values(a,seconds,direction),sample_values(b,seconds,direction))
                panel=sample_panel([b,c],seconds,direction,2,9)
                np.testing.assert_array_equal(panel,np.stack([sample_values(r,seconds,direction)[:,2:9] for r in [b,c]]))
    finally:sample_mapping(str(path))._mmap.close();sample_mapping.cache_clear()


def test_parquet_stream_closes_and_hashes_both_copies_with_distinct_dictionaries(tmp_path):
    import pyarrow as pa
    import hashlib
    from concurrent.futures import ThreadPoolExecutor
    from algobench.cancel_phase_prescreen_output import start_publication,end_publication,start_parquet_stream,WRITTEN_HASHES
    stage=tmp_path/'stage';stage.mkdir();destination=tmp_path/'persistent';path=stage/'stream.parquet'
    chunks=[pa.table({'name':pa.array(names).dictionary_encode(),'value':pa.array(values)})
            for names,values in [(['b','a'],[1.,None]),(['c','a'],[3.,4.])]]
    start_publication(stage,destination)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            result=start_parquet_stream(iter(chunks),path,pool).result()
            assert result['bytes']==path.stat().st_size
    finally:end_publication()
    assert path.read_bytes()==(destination/'stream.parquet').read_bytes()
    assert hashlib.sha256(path.read_bytes()).hexdigest()==WRITTEN_HASHES[str(path)]
    actual=pd.read_parquet(destination/'stream.parquet');actual['name']=actual['name'].astype(str)
    pd.testing.assert_frame_equal(actual,pd.DataFrame({'name':['b','a','c','a'],'value':[1.,np.nan,3.,4.]}))
