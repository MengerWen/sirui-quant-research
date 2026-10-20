"""共享输入、整数计数、历史日期边界和持久写入的等价性边界。"""
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'scripts'))


def test_block_projection_preserves_all_descriptor_counts_and_values():
    from algobench.cancel_phase_prescreen import Orders,measure_orders,anchor_counts,draw_weights,descriptors
    rng=np.random.default_rng(920);n=240
    orders=Orders(rng.integers(0,280000,n),rng.integers(0,2,n),rng.integers(100,1000,800)*10,rng.integers(0,n,800))
    result=measure_orders(orders,code='000001')
    for seconds in (5,10,20):
        block=result['blocks'][seconds];weights=draw_weights('000001',seconds)[0].astype(float)
        for direction,sides in [('total',[0,1]),('buy',[0]),('sell',[1])]:
            h=block['hist'][sides].sum(axis=0);counts=block['count'][sides].sum(axis=0)
            squares=block['self_count'][sides].sum(axis=0)
            powers={p:v[sides].sum(axis=0) for p,v in block['self_power'].items()}
            centers,backgrounds=anchor_counts(h);statistics=np.column_stack((centers,backgrounds,
                *[h[:,a:b].sum(axis=1) for a,b in ((0,200),(200,500),(500,900))],h.sum(axis=1)))
            hist=weights@h.astype(float);args=(hist,weights@counts,weights@squares,{p:weights@v for p,v in powers.items()})
            np.testing.assert_array_equal(descriptors(*args),descriptors(*args,counts=weights@statistics))
            np.testing.assert_allclose(result['samples'][seconds,direction][:,:100],descriptors(*args)[:,:100],atol=1e-12,rtol=1e-12,equal_nan=True)


def test_arrow_dictionary_order_and_null_types_keep_causal_semantics():
    import pyarrow as pa
    import pyarrow.compute as pc
    from test_cancel_phase_panel import events,DAY
    from run_cancel_phase_prescreen import compute_stock
    from algobench.cancel_phase_prescreen_inputs import canonical_arrow_events
    for order_type in ('','L','M','U',None):
        raw=events();raw['ts']=raw.ts.astype('datetime64[ns]');raw.loc[raw.etype.eq('order'),'ord_type']=order_type
        table=pa.Table.from_pandas(raw,preserve_index=False)
        for name in ('code','etype','side','ord_type'):
            encoded=pc.dictionary_encode(table[name]).combine_chunks()
            dictionary=encoded.dictionary.slice(0).to_pylist()[::-1]
            original=encoded.dictionary.to_pylist()
            indices=[dictionary.index(original[v]) if v is not None else None for v in encoded.indices.to_pylist()]
            value=pa.DictionaryArray.from_arrays(pa.array(indices,type=pa.int32()),pa.array(dictionary))
            table=table.set_column(table.schema.get_field_index(name),name,value)
        canonical=canonical_arrow_events(table,day=DAY,code='000001')
        assert canonical is not None and not canonical.event_arrays.qty.flags.writeable
        order_mask=canonical.frame.etype.eq('order').to_numpy()
        np.testing.assert_array_equal(canonical.event_arrays.ord_type[order_mask],
            np.full(order_mask.sum(), {'M':1,'U':2}.get(order_type,0),dtype=np.int8))
        if order_type != 'L':
            import re
            with pytest.raises((ValueError, KeyError)) as failure:
                compute_stock(raw,DAY,'000001')
            with pytest.raises(type(failure.value),match=re.escape(str(failure.value))):
                compute_stock(table,DAY,'000001')
            continue
        a=compute_stock(raw,DAY,'000001');b=compute_stock(table,DAY,'000001')
        for direction in ('total','buy','sell'):np.testing.assert_array_equal(a['point'][direction],b['point'][direction])
        pd.testing.assert_series_equal(pd.Series(a['market']),pd.Series(b['market']))


def test_reference_candidates_are_independent_of_completion_order():
    from algobench.cancel_phase_prescreen_inputs import ReferenceCandidates
    from itertools import permutations
    for order in permutations(range(4)):
        results=[dict(code=f'{i:06}',raw_events=[20,20,4,2][i],histograms={'total':np.array([[2,2,1,0][i]])},
                      reference_orders=i,market_reference=i) for i in range(4)]
        candidates=ReferenceCandidates()
        for i in order:candidates.retain(results[i])
        assert [r['code'] for r in results if 'reference_orders' in r]==['000000','000002']


def test_history_prediction_boundaries_keep_empty_and_small_days():
    from cancel_phase_prescreen_history import evaluate_prediction
    dates=np.array(['2025-01-02','2025-01-03','2025-01-06'])
    actual=np.arange(35)/100;prediction=actual[::-1]
    rows=evaluate_prediction(prediction,actual,dates,np.array([0,0,32]),np.array([0,32,35]),[5,40,8],30)
    assert [r['count'] for r in rows]==[0,32,3]
    assert [r['common_sample_loss'] for r in rows]==[5,8,5]
    assert [r['status'] for r in rows]==['insufficient_cell','valid','insufficient_cell']
    assert rows[1]['spearman']==pytest.approx(-1)


def test_shared_design_blocks_keep_column_order_and_numeric_values():
    from cancel_phase_prescreen_history import fit_transform,model_design,shape_designs
    rng=np.random.default_rng(18);x=rng.normal(size=(75,8));s=rng.normal(size=75);d=rng.normal(size=75)
    transform=fit_transform(x,s,d,[.25,.5,.75]);base=model_design(x,s,d,transform,'X')
    for name,value in shape_designs(base,s,d,transform).items():
        np.testing.assert_array_equal(value,model_design(x,s,d,transform,name))


def test_hac_shared_lags_keep_nan_positions_and_original_sum_order():
    from evaluate_cancel_phase_prescreen import hac_lags
    rng=np.random.default_rng(36)
    for n in (0,1,3,7,40):
        values=rng.normal(size=n);values[::3]=np.nan
        for lag,actual in hac_lags(values).items():
            finite=np.isfinite(values);count=int(finite.sum())
            if count<2:assert np.isnan(actual);continue
            centered=np.where(finite,values-np.nanmean(values),0)
            variance=float(centered@centered/count)
            for k in range(1,min(lag,len(values)-1)+1):
                variance+=2*(1-k/(lag+1))*float(centered[k:]@centered[:-k]/count)
            assert actual==float(np.sqrt(max(0,variance)/count))


def test_history_projection_store_reads_required_columns_and_preserves_dates(tmp_path):
    from test_cancel_phase_prescreen_contract import frames
    from algobench.cancel_phase_prescreen import descriptor_names
    from cancel_phase_prescreen_history import HistoryProjectionStore
    from evaluate_cancel_phase_prescreen import LABEL
    expected=[]
    with HistoryProjectionStore(tmp_path/'projection') as store:
        for i,date in enumerate(('2024-01-02','2025-01-02')):
            f,m,l=frames()
            for frame in (f,m,l):frame['date']=date
            m['return_5m']=.01;f['age_histogram']=[np.zeros(900)]*len(f)
            m['quote_mid_grid']=[np.zeros(300)]*len(m);m['quote_valid_grid']=[np.ones(300,bool)]*len(m)
            path=tmp_path/str(i);path.mkdir()
            for name,frame in [('factor_diagnostics',f),('market_states',m),('evaluation_labels',l),
                               ('return_diagnostics',pd.DataFrame({'date':[date],'direction':['total'],'value':[i]}))]:
                frame.to_parquet(path/(name+'.parquet'),index=False)
            store.add_day(path);expected.append(f[['date','code','direction',*descriptor_names(),'eligible_orders']])
    pd.testing.assert_frame_equal(store.read('factors_total'),pd.concat(expected,ignore_index=True))
    assert store.read('factors_buy').empty and 'quote_mid_grid' not in store.read('markets')
    assert list(store.read('labels'))==['date','code',LABEL]
    store.write_daily(tmp_path/'daily.parquet')
    assert pd.read_parquet(tmp_path/'daily.parquet').date.tolist()==['2024-01-02','2025-01-02']


def test_historical_fit_metadata_uses_json_scalar_types():
    import json
    from test_cancel_phase_prescreen_contract import frames
    from algobench.cancel_phase_prescreen import descriptor_names
    from cancel_phase_prescreen_history import diagnostic_models
    from run_cancel_phase_prescreen import load_contract
    parts=[]
    for date in ('2024-01-02','2025-01-02','2026-01-05'):
        f,m,l=frames()
        for frame in (f,m,l):frame['date']=date
        m['return_5m']=m.price_direction*.002;parts.append((f,m,l))
    f,m,l=(pd.concat([p[k] for p in parts],ignore_index=True) for k in range(3))
    contract=load_contract(ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml')
    _,fits=diagnostic_models(f,m,l,contract,names=descriptor_names()[:2])
    assert json.loads(json.dumps(fits,allow_nan=False))==fits


def test_persistent_writer_error_reaches_the_calling_thread(tmp_path,monkeypatch):
    import builtins
    import pyarrow as pa
    from concurrent.futures import ThreadPoolExecutor
    from algobench.cancel_phase_prescreen_output import start_publication,end_publication,start_parquet_stream
    stage=tmp_path/'stage';stage.mkdir();destination=tmp_path/'persistent'
    original=builtins.open
    def open_file(path,*args,**kwargs):
        if Path(path)==destination/'table.parquet':raise OSError('persistent write unavailable')
        return original(path,*args,**kwargs)
    start_publication(stage,destination);monkeypatch.setattr(builtins,'open',open_file)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(OSError,match='persistent write unavailable'):
                start_parquet_stream(iter([pa.table({'value':[1,2]})]),stage/'table.parquet',pool).result(timeout=10)
    finally:
        with pytest.raises(OSError,match='persistent write unavailable'):end_publication()
