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


@pytest.mark.parametrize('own',[False,True])
@pytest.mark.parametrize('power',[1.,1.7])
@pytest.mark.parametrize('penalty',[0.,.001,.9])
def test_phased_shared_pool_preserves_original_graph_and_continuous_states(own,power,penalty):
    from types import SimpleNamespace
    from test_sse_bbo_grid import assert_graph
    artifacts=fixtures._fixture(bid_after=101 if own else 100,ask_after=104 if own else 105)
    params=replace(fixtures.PARAMS,p=power,lambda42=penalty,
        registered_logic='best_quote_response_own_bbo' if own else 'best_quote_response_opposite_bbo')
    reference=original.BboResponseCollector(artifacts,params)
    candidate=original.BboResponseCollector(artifacts,params)
    reference._accumulator=original.BboEdgeAccumulator()
    base=fixtures._pairs()
    columns={name:np.repeat(value,17) for name,value in base.columns.items()}
    columns['cancel_ts']=np.asarray([fixtures._ts(2+i/100) for i in range(17)])
    columns['replacement_submit_ts']=np.asarray([fixtures._ts(2.01+i/100) for i in range(17)])
    columns['cancel_seq']=np.arange(30,47)
    columns['replacement_submit_seq']=np.arange(31,48)
    columns['replacement_order_id']=np.arange(100,117)
    columns['directed_price_change_ticks']=np.resize([1.,-1.,0.],17)
    orders=SimpleNamespace(order_id=np.r_[1,columns['replacement_order_id']],
        submit_ts_ns=np.r_[fixtures._ts(0).value,original._ns(columns['replacement_submit_ts'])],
        submit_seq=np.r_[10,columns['replacement_submit_seq']],side_code=np.ones(18,np.int64))
    cancels=SimpleNamespace(cancel_ts_ns=original._ns(columns['cancel_ts']),
        cancel_seq=columns['cancel_seq'])
    grid=BboTimeGrid(orders,cancels,candidate.ts,candidate.seq,candidate.bid_changed,
        own=own,side=0,max_wall_seconds=3.11,event_workers=4,
        range_engine='direct',buffered_events=True,event_owner_block=1,event_dispatch_batch=8)
    candidate._accumulator=grid;grid.prefer_direct_ranges=True
    windows=candidate.inputs.support_windows
    def small(p,viable,**kwargs):
        for edge,event in windows(p,viable,**kwargs):
            for index in range(len(edge)):yield edge[index:index+1],event[index:index+1]
    candidate.inputs.support_windows=small
    dispatcher=bind_parallel_windows(candidate,3,parallel_dispatch=True,phased=True)
    try:
        for step in range(3):
            batch=ScoredPairArrays(dict(columns,edge_score=np.resize([.2,.9,np.nextafter(.9,1.)] if step else [.9,.3,.9],17)))
            reference.consume(batch);candidate.consume(batch)
            assert_graph(reference._accumulator,grid)
            np.testing.assert_array_equal(reference.best.view(np.uint64),candidate.best.view(np.uint64))
            assert candidate.positive_count==reference.positive_count
            assert candidate.rejected_count==reference.rejected_count
        assert dispatcher.summary()['maximum_active_cpu_slots']==4
        assert dispatcher.waves>1
        assert len(dispatcher.pool._threads)<=3
    finally:
        dispatcher.close()
    assert grid._owner_pools is None
    assert dispatcher.closed


def test_shared_owner_queue_keeps_submission_order_and_has_no_worker_exception_on_shutdown():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from sse_bbo_windows import _SharedOwnerQueue
    started,release=Event(),Event()
    seen=[]
    def first():
        started.set()
        assert release.wait(2)
        seen.append(1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        queue=_SharedOwnerQueue(pool)
        a=queue.submit(first)
        assert started.wait(2)
        b=queue.submit(lambda:seen.append(2))
        assert not b.done()
        release.set();a.result();b.result()
        assert seen==[1,2]
        queue.submit(lambda:1/0)
        queue.shutdown()


def test_phased_pool_rejects_changed_owner_configuration_before_scheduling():
    from types import SimpleNamespace
    from test_sse_bbo_grid import grid
    from sse_bbo_windows import PhasedWindows
    target=grid(4,'direct',True)
    collector=SimpleNamespace(_accumulator=target,best=np.zeros((2,4)),_consume_actions=lambda *a,**k:None)
    dispatcher=PhasedWindows(collector,3)
    target.event_workers=5
    with pytest.raises(ValueError,match='事件归属'):
        dispatcher.consume({},(),zero_penalty_support=False,prepared={})
    assert dispatcher.closed and target._owner_pools is None
