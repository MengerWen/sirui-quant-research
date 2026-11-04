from dataclasses import replace
import importlib.util
from pathlib import Path

import numpy as np
import pytest

from algobench import formal_bbo_matching as original
from algobench.formal_response_engine import ScoredPairArrays
from sse_bbo_windows import bind_parallel_windows
from sse_bbo_grid import BboTimeGrid


spec = importlib.util.spec_from_file_location('bbo_window_reference_fixtures',
    Path.cwd()/'因子/algobench/tests/test_formal_bbo_matching.py')
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


@pytest.mark.parametrize('own',[False,True])
@pytest.mark.parametrize('power',[1.,1.7])
@pytest.mark.parametrize('penalty',[0.,.001,.9])
@pytest.mark.parametrize('indexed',[False,True])
@pytest.mark.parametrize('fast_ranges',[False,True])
@pytest.mark.parametrize('small_chunks',[False,True])
def test_parallel_preparation_preserves_original_graph_counters_and_support(monkeypatch,own,power,penalty,indexed,fast_ranges,small_chunks):
    if indexed:
        monkeypatch.setattr(original,'_INDEXED_MIN_CANDIDATES',0)
    artifacts=fixtures._fixture(bid_after=101 if own else 100,ask_after=104 if own else 105)
    params=replace(fixtures.PARAMS,p=power,lambda42=penalty,
        registered_logic='best_quote_response_own_bbo' if own else 'best_quote_response_opposite_bbo')
    reference=original.BboResponseCollector(artifacts,params)
    candidate=original.BboResponseCollector(artifacts,params)
    for collector in (reference,candidate):
        collector._accumulator=original.BboEdgeAccumulator()
        collector.general_range_index=True
        collector.range_index_min_density=0 if indexed else 16
        windows=collector.inputs.support_windows
        def split_windows(p,viable,*,own,amplitude_viability=None,source=windows):
            for edge,event in source(p,viable,own=own,amplitude_viability=amplitude_viability):
                for start in range(len(edge)):
                    yield edge[start:start+1],event[start:start+1]
        if small_chunks:
            collector.inputs.support_windows=split_windows
    base=fixtures._pairs()
    columns={name:np.repeat(value,17) for name,value in base.columns.items()}
    columns['cancel_ts']=np.asarray([fixtures._ts(2+i/100) for i in range(17)])
    columns['replacement_submit_ts']=np.asarray([fixtures._ts(2.01+i/100) for i in range(17)])
    columns['cancel_seq']=np.arange(30,47)
    columns['replacement_submit_seq']=np.arange(31,48)
    columns['replacement_order_id']=np.resize([2,3],17)
    columns['directed_price_change_ticks']=np.resize([1.,-1.,0.],17)
    dispatcher=bind_parallel_windows(candidate,4,fast_ranges=fast_ranges)
    try:
        for step in range(2):
            values=dict(columns,edge_score=np.resize([.2,.9,np.nextafter(.9,1.)] if step else [.9,.3,.9],17))
            batch=ScoredPairArrays(values)
            reference.consume(batch);candidate.consume(batch)
            a,b=reference.export_graph(),candidate.export_graph()
            np.testing.assert_array_equal(a['data'],b['data'])
            np.testing.assert_array_equal(a['scores'].view(np.uint64),b['scores'].view(np.uint64))
            np.testing.assert_array_equal(a['best'].view(np.uint64),b['best'].view(np.uint64))
            for name in ('source_count','positive_count','rejected_count','traversal_diagnostics'):
                assert a[name]==b[name]
        assert dispatcher.chunks>1
        assert dispatcher.pending_peak_bytes<=dispatcher.maximum_pending_bytes
    finally:
        dispatcher.close()


def test_single_worker_keeps_the_original_consumer():
    collector=original.BboResponseCollector(fixtures._fixture(),fixtures.PARAMS)
    before=collector._consume_actions
    assert bind_parallel_windows(collector,1) is None
    assert collector._consume_actions==before


@pytest.mark.parametrize('own',[False,True])
@pytest.mark.parametrize('max_pairs',[1,3,8,250_000])
def test_window_tasks_expand_the_exact_original_chunks_and_lane_order(monkeypatch,own,max_pairs):
    from types import SimpleNamespace
    from sse_bbo_windows import support_window_tasks
    rng=np.random.default_rng(73)
    starts=rng.integers(0,12,30,dtype=np.int64)
    p=dict(buy=rng.integers(0,2,30).astype(bool),starts=starts,
        stops=np.minimum(starts+rng.integers(0,6,30),12))
    viable=rng.integers(0,2,30).astype(bool)
    inputs=SimpleNamespace(changed_axes={False:np.array([0,2,3,6,9,10]),True:np.array([1,4,5,7,8,11])})
    pairs=original._ragged_window_pairs
    monkeypatch.setattr(original,'_ragged_window_pairs',lambda a,b,**kw:
        pairs(a,b,max_pairs=kw.get('max_pairs',max_pairs)))
    expected=list(original.BboResponseInputs.support_windows(inputs,p,viable,own=own))
    actual=[task.expand() for task in support_window_tasks(inputs,p,viable,own=own,max_pairs=max_pairs)]
    assert len(actual)==len(expected)
    for left,right in zip(actual,expected):
        for a,b in zip(left,right):np.testing.assert_array_equal(a,b)


def test_empty_direction_amplitudes_do_not_require_response_weights():
    from types import SimpleNamespace
    from sse_bbo_windows import ParallelWindows
    seen=[]
    def weight(p,windows):
        for edge,event in windows:
            seen.extend(event.tolist())
            chase=np.where(p['buy'][edge],1,-1)*np.array([1.,-1.,1.,-1.])[event]>0
            yield edge,event,chase,np.ones(len(edge))
    collector=SimpleNamespace(best=np.zeros((2,4)),delta=np.array([1.,-1.,1.,-1.]),
        _consume_actions=lambda *a,**k:None,_weight_action_windows=weight,penalty=.1)
    dispatcher=ParallelWindows(collector,2)
    amplitudes=((np.array([.5]),np.array([0,1,1]),np.array([.5,0.]),np.array([0])),
        (np.array([.7]),np.array([0,0,1]),np.array([0.,.7]),np.array([1])))
    try:
        result=dispatcher._prepare(dict(buy=np.array([True,True])),amplitudes,
            (np.array([0,0,1,1]),np.arange(4)))
        assert seen==[0,3]
        assert sum(row[6] for row in result)==2
        assert sum(row[7] for row in result)==0
        assert sum(len(row[2]) for row in result)==2
        np.testing.assert_array_equal(dispatcher.bests[0],[[.5,0.,0.,.7],[0.,0.,0.,0.]])
    finally:
        dispatcher.close()


@pytest.mark.parametrize('parallel_dispatch',[False,True])
def test_window_workers_prepare_grid_dispatch_with_original_winners(parallel_dispatch):
    from test_sse_bbo_grid import grid,prepared,assert_graph
    candidate=grid(4,'direct',True)
    reference=original.BboEdgeAccumulator()
    from types import SimpleNamespace
    p=prepared();sources=np.arange(4);values=np.array([.8,.8,np.nextafter(.8,1.),.6])
    starts,stops=np.array([0,0,1,0]),np.full(4,4)
    groups,events=np.arange(4),np.array([2,0,2,1]);kernels=np.array([.5,1.,.8,1.])
    c=SimpleNamespace(_accumulator=candidate,positive_count=0,rejected_count=0,penalty=0.,
        _consume_actions=lambda *a,**k:None,traversal_diagnostics=dict(direct_candidates=0),best=np.zeros((2,4)))
    from sse_bbo_windows import ParallelWindows
    dispatcher=ParallelWindows(c,2,parallel_dispatch=parallel_dispatch)
    try:
        for step in range(2):
            dispatch=candidate.prepare_event_dispatch(starts,stops,events) if parallel_dispatch else None
            dispatcher._consume([(0,groups,events,kernels,starts,stops,15,0,dispatch)],p,
                [(values,None,None,sources)])
            reference.append_event_ranges(starts,stops,events,kernels,values,sources,p)
        assert_graph(reference,candidate)
    finally:
        dispatcher.close();candidate.close_workers()


@pytest.mark.parametrize('penalty',[0.,np.nextafter(0.,1.),.1,np.nextafter(.1,1.),1.])
def test_exact_endpoint_ranges_preserve_underflow_and_binary_search(penalty):
    from sse_bbo_windows import fast_product_ranges
    rng=np.random.default_rng(9295)
    sizes=np.r_[0,1,1,2,7,20,1,1,3,64]
    offsets=np.r_[0,np.cumsum(sizes)].astype(np.int64)
    values=np.concatenate([np.sort(rng.choice(np.r_[np.nextafter(0.,1.),np.finfo(float).tiny,
        .1,np.nextafter(.1,1.),.5,1.],int(size))) for size in sizes])
    groups=rng.integers(0,len(sizes),300,dtype=np.int64)
    kernels=rng.choice(np.r_[0.,np.nextafter(0.,1.),np.finfo(float).tiny,.1,
        np.nextafter(.1,1.),.5,1.,np.inf,np.nan],len(groups))
    expected=original._product_ranges(values,offsets,groups,kernels,penalty)
    actual=fast_product_ranges(values,offsets,groups,kernels,penalty)
    assert actual[:2]==expected[:2]
    np.testing.assert_array_equal(actual[2],expected[2])
    np.testing.assert_array_equal(actual[3],expected[3])


def test_worker_failure_propagates_and_closes_preparation(monkeypatch):
    collector=original.BboResponseCollector(fixtures._fixture(),fixtures.PARAMS)
    dispatcher=bind_parallel_windows(collector,4)
    def fail(*args):raise RuntimeError('window-worker-failed')
    monkeypatch.setattr(dispatcher,'_prepare',fail)
    try:
        with pytest.raises(RuntimeError,match='window-worker-failed'):
            collector.consume(fixtures._pairs())
        assert dispatcher.closed
        with pytest.raises(RuntimeError,match='window-worker-failed'):
            collector.consume(fixtures._pairs())
        with pytest.raises(RuntimeError,match='window-worker-failed'):
            dispatcher.consume({},(),zero_penalty_support=False,prepared={})
    finally:
        dispatcher.close()
