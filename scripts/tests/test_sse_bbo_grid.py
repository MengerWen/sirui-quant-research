from types import SimpleNamespace

import numpy as np
import pytest

from algobench.formal_bbo_matching import BboEdgeAccumulator
from sse_bbo_grid import BboTimeGrid
from sse_bbo_grid_match import match_grid
import pandas as pd
from algobench import formal_structural_calibration as structural
from algobench.formal_bbo_range_index import BboRangeIndex
import os


def grid(event_workers=1,range_engine='local',buffered_events=False,event_owner_block=512,event_dispatch_batch=1):
    orders = SimpleNamespace(order_id=np.array([10, 20, 30]),
        submit_ts_ns=np.array([0, 10000000000, 10500000000]),
        submit_seq=np.array([0, 100, 105]), side_code=np.array([-1, -1, -1]))
    cancels = SimpleNamespace(cancel_ts_ns=np.array([8000000000, 8500000000, 9000000000]),
        cancel_seq=np.array([80, 85, 90]))
    return BboTimeGrid(orders, cancels, np.array([7000000000, 7500000000, 8000000000, 9000000000]),
        np.array([70, 75, 80, 90]), np.zeros(4, dtype=bool), own=True, side=1,
        max_wall_seconds=3.11,event_workers=event_workers,range_engine=range_engine,
        buffered_events=buffered_events,event_owner_block=event_owner_block,event_dispatch_batch=event_dispatch_batch)


def assert_graph(reference, candidate):
    actual = candidate._complete_graph()
    order = np.argsort(reference.data[8, :reference.count], kind='stable')
    np.testing.assert_array_equal(actual.data, reference.data[:, order])
    np.testing.assert_array_equal(actual.scores.view(np.uint64), reference.scores[order].view(np.uint64))
    assert actual.source_count == reference.source_count


def prepared():
    return dict(positions=np.arange(4), buy=np.zeros(4, dtype=bool),
        new_id=np.array([20, 30, 20, 30]), old_id=np.array([10, 10, 10, 20]),
        action_ts=np.array([8500000000, 8000000000, 8000000000, 9000000000]),
        action_seq=np.array([85, 80, 80, 90]),
        new_ts=np.array([10000000000, 10500000000, 10000000000, 10500000000]),
        new_seq=np.array([100, 105, 100, 105]))


def test_queued_range_views_charge_the_complete_owned_numpy_buffers_once():
    from sse_bbo_grid import retained_range_bytes
    base=np.arange(100,dtype=np.int64)
    separate=np.ones(9)
    assert retained_range_bytes((base[:2],base[20:25],separate))==base.nbytes+separate.nbytes


def test_range_calls_reuse_readonly_batch_encoding_and_refresh_new_projection(monkeypatch):
    candidate, reference = grid(), BboEdgeAccumulator()
    first = prepared()
    second = {name:value.copy() for name, value in first.items()}
    values, sources = np.array([.8, .8, np.nextafter(.8, 1.), .6]), np.arange(4)
    starts, stops, events, kernels = np.array([0, 0]), np.array([4, 4]), np.array([0, 1]), np.array([.8, 1.])
    batches = [first, first, second]
    for batch in batches:
        reference.append_ranges(starts, stops, events, kernels, values, sources, batch)
    calls = []
    factorize = pd.factorize
    def counted(*args, **kwargs):
        calls.append(1)
        return factorize(*args, **kwargs)
    monkeypatch.setattr(pd, 'factorize', counted)
    for batch in batches:
        candidate.append_ranges(starts, stops, events, kernels, values, sources, batch)
    assert_graph(reference, candidate)
    assert len(calls) == 2


@pytest.mark.parametrize('engine',['local','direct'])
@pytest.mark.parametrize('workers',[4,16])
@pytest.mark.parametrize('event_owner_block',[1,2,512])
@pytest.mark.parametrize('parallel_dispatch',[False,True])
@pytest.mark.parametrize('dispatch_batch',[1,8])
def test_buffered_event_owners_preserve_cross_call_fields_and_original_ordinals(engine,workers,event_owner_block,parallel_dispatch,dispatch_batch):
    candidate,reference=grid(workers,engine,True,event_owner_block,dispatch_batch),BboEdgeAccumulator()
    p=prepared();sources=np.tile(np.arange(4),2000)
    starts,stops=np.array([0,0,1,0]),np.full(4,len(sources))
    events=np.array([2,0,2,1]);kernels=np.array([.5,1.,.8,1.])
    for iteration in range(6):
        values=np.tile(np.array([.8,.8,np.nextafter(.8,1.),.6]),2000)
        if iteration==3:values[3::4]=.95
        reference.append_event_ranges(starts,stops,events,kernels,values,sources,p)
        dispatch=candidate.prepare_event_dispatch(starts,stops,events) if parallel_dispatch else None
        candidate.append_event_ranges(starts,stops,events,kernels,values,sources,p,dispatch=dispatch)
        assert candidate.source_count==reference.source_count
    assert candidate._pending_peak_bytes>0
    assert_graph(reference,candidate)
    assert candidate._pending_bytes==0
    assert candidate.count==reference.count
    candidate.close_workers()
    assert candidate._owner_pools is None


def test_prepared_event_dispatch_binds_the_exact_frozen_source_and_grid():
    candidate=grid(4,'direct',True);p=prepared()
    starts,stops,events=np.array([0]),np.array([4]),np.array([0])
    dispatch=candidate.prepare_event_dispatch(starts,stops,events)
    with pytest.raises(ValueError,match='冻结输入'):
        candidate.append_event_ranges(starts.copy(),stops,events,np.ones(1),np.ones(4),np.arange(4),p,dispatch=dispatch)
    with pytest.raises(ValueError,match='冻结输入'):
        grid(4,'direct',True).append_event_ranges(starts,stops,events,np.ones(1),np.ones(4),np.arange(4),p,dispatch=dispatch)


def test_buffered_worker_error_permanently_rejects_graph(monkeypatch):
    import sse_bbo_grid
    candidate=grid(4,'direct',True);p=prepared()
    def fail(*args):raise ValueError('worker-failed')
    monkeypatch.setattr(sse_bbo_grid,'_consume_grid_direct_block',fail)
    candidate.append_event_ranges(np.array([0]),np.array([4]),np.array([0]),np.array([1.]),
        np.ones(4),np.arange(4),p)
    for _ in range(2):
        with pytest.raises(ValueError,match='worker-failed'):
            candidate._complete_graph()
    with pytest.raises(ValueError,match='worker-failed'):
        candidate.close_workers()
    assert candidate._owner_pools is None


def test_recycled_projection_preserves_changed_winner_fields_and_source_ordinals():
    candidate,reference=grid(),BboEdgeAccumulator()
    p=prepared();values=np.array([.6,.7,.8,.9]);sources=np.arange(4,dtype=np.int64)
    starts=np.array([0,0]);stops=np.array([4,4]);events=np.array([0,1]);kernels=np.array([.8,1.])
    for step in range(2):
        if step:
            p['action_ts']=np.array([9000000000,8500000000,9000000000,8000000000])
            p['action_seq']=np.array([90,85,90,80])
            p['old_id']=np.array([20,10,20,10])
        reference.append_event_ranges(starts,stops,events,kernels,values,sources,p)
        candidate.append_event_ranges(starts,stops,events,kernels,values,sources,p)
        assert_graph(reference,candidate)


def test_append_preserves_all_nine_fields_float_bits_and_first_source_ties():
    candidate, reference = grid(), BboEdgeAccumulator()
    p = prepared()
    for sources, scores in ((np.array([0, 1, 2, 3]), np.array([.8, .8, .8, .5])),
                            (np.array([0, 1, 2, 3]), np.array([.8, .8, .8, .9]))):
        values = (np.array([0, 0, 0, 1]), np.ones(4, dtype=np.int64), p['new_id'][sources], scores,
            p['action_ts'][sources], p['action_seq'][sources], p['old_id'][sources],
            p['new_ts'][sources], p['new_seq'][sources])
        reference.append(*values);candidate.append(*values)
    assert_graph(reference, candidate)


@pytest.mark.parametrize('method', ['append_ranges', 'append_event_ranges'])
@pytest.mark.parametrize('block_size', [1, 2, 7])
@pytest.mark.parametrize('event_workers',[1,16])
@pytest.mark.parametrize('range_engine',['local','direct'])
def test_range_batches_preserve_original_winners_and_global_source_ordinals(method, block_size,event_workers,range_engine):
    candidate, reference = grid(event_workers,range_engine), BboEdgeAccumulator()
    p = prepared()
    starts, stops = np.array([0, 1, 0, 2]), np.array([4, 3, 3, 4])
    events, kernels = np.array([1, 0, 1, 2]), np.array([1., .5, .8, 1.])
    values, sources = np.array([.8, .8, .8, .6]), np.arange(4)
    for _ in range(2):
        getattr(reference, method)(starts, stops, events, kernels, values, sources, p, block_size=block_size)
        getattr(candidate, method)(starts, stops, events, kernels, values, sources, p, block_size=block_size)
    assert_graph(reference, candidate)


@pytest.mark.parametrize('event_workers', [1, 4, 16])
@pytest.mark.parametrize('range_engine',['local','direct'])
def test_compiled_event_blocks_keep_parallel_winners_and_reuse_workers(event_workers,range_engine):
    from algobench.formal_bbo_side_execution import NativeBboEdgeAccumulator
    manifest=os.environ.get('SIRUI_TEST_BBO_NATIVE_BUILD')
    candidate=grid(event_workers,range_engine)
    reference=NativeBboEdgeAccumulator(manifest) if manifest else BboEdgeAccumulator()
    p = prepared()
    sources = np.tile(np.arange(4, dtype=np.int64), 25000)
    values = np.tile(np.array([.8, .8, np.nextafter(.8, 1.), .6]), 25000)
    starts, stops = np.zeros(4, np.int64), np.full(4, len(values), np.int64)
    events, kernels = np.array([3, 1, 0, 2]), np.array([.5, 1., .8, 1.])
    pool = None
    for _ in range(2):
        reference.append_event_ranges(starts, stops, events, kernels, values, sources, p)
        candidate.append_event_ranges(starts, stops, events, kernels, values, sources, p)
        assert_graph(reference, candidate)
        if event_workers > 1:
            assert candidate._event_pool is not None
            if pool is not None:
                assert candidate._event_pool is pool
            pool = candidate._event_pool
    candidate.close_workers()
    assert candidate._event_pool is None


def test_empty_ranges_keep_original_source_offsets_and_reusable_workspace():
    candidate, reference = grid(), BboEdgeAccumulator()
    p = prepared()
    starts, stops = np.array([0, 0, 2, 2]), np.array([0, 2, 2, 4])
    events, kernels = np.array([3, 1, 0, 2]), np.array([1., .8, .5, 1.])
    values, sources = np.array([.8, .8, .8, .6]), np.arange(4)
    for _ in range(2):
        reference.append_event_ranges(starts, stops, events, kernels, values, sources, p)
        candidate.append_event_ranges(starts, stops, events, kernels, values, sources, p)
        assert_graph(reference, candidate)


def test_grid_rejects_an_edge_outside_the_proven_time_window():
    candidate = grid()
    with pytest.raises(ValueError, match='outside'):
        candidate.append(np.array([0]), np.array([1]), np.array([10]), np.array([.5]),
            np.array([8000000000]), np.array([80]), np.array([10]), np.array([0]), np.array([0]))


@pytest.mark.parametrize('event_workers',[1,16])
def test_indexed_ranges_keep_global_ordinals_and_exact_winner_metadata(event_workers):
    candidate, reference = grid(event_workers), BboEdgeAccumulator()
    p = prepared()
    values, offsets, sources = np.array([.8,.8,.8,.6]), np.array([0,2,4]), np.arange(4)
    row_codes = np.array([0,1,0,1])
    index = BboRangeIndex.build(values, offsets, sources, row_codes, np.array([1,0]))
    starts, stops = np.array([2,0,0,2]), np.array([4,2,2,4])
    events, kernels, groups = np.array([1,1,0,0]), np.array([1.,1.,.8,.8]), np.array([1,0,0,1])
    for _ in range(2):
        reference.append_indexed_event_ranges(starts, stops, events, kernels, groups, index, p, .2)
        candidate.append_indexed_event_ranges(starts, stops, events, kernels, groups, index, p, .2)
    assert_graph(reference, candidate)


@pytest.mark.skipif(not os.environ.get('SIRUI_TEST_BBO_NATIVE_BUILD'), reason='Frozen Linux native BBO build')
@pytest.mark.parametrize('event_workers',[1,16])
def test_native_general_range_index_preserves_complete_direct_graph_and_source_fields(event_workers):
    from algobench.formal_bbo_side_execution import NativeBboEdgeAccumulator
    groups, per_group = 1000, 1000
    old = np.arange(1, groups + 1, dtype=np.int64)
    action_ts = 8000000000 + old % 3 * 500000000
    action_seq = 80 + old % 3 * 5
    order_ids = np.r_[old,2000,2001]
    order_ts = np.r_[np.zeros(groups,np.int64),10000000000,10500000000]
    order_seq = np.r_[np.zeros(groups,np.int64),100,105]
    orders = SimpleNamespace(order_id=order_ids,submit_ts_ns=order_ts,submit_seq=order_seq,
        side_code=np.full(len(order_ids),-1,np.int64))
    cancels = SimpleNamespace(cancel_ts_ns=action_ts,cancel_seq=action_seq)
    manifest=os.environ['SIRUI_TEST_BBO_NATIVE_BUILD']
    candidate=BboTimeGrid(orders,cancels,np.array([7000000000,7500000000,8000000000,9000000000]),
        np.array([70,75,80,90]),np.zeros(4,bool),own=True,side=1,max_wall_seconds=3.11,native_manifest=manifest,event_workers=event_workers)
    reference=NativeBboEdgeAccumulator(manifest)
    size=groups*per_group
    replacement=np.tile(2000+np.arange(per_group)%2,groups)
    p=dict(positions=np.arange(size),buy=np.zeros(size,bool),new_id=replacement,
        old_id=np.repeat(old,per_group),action_ts=np.repeat(action_ts,per_group),
        action_seq=np.repeat(action_seq,per_group),new_ts=order_ts[groups+replacement-2000],
        new_seq=order_seq[groups+replacement-2000])
    values=np.tile(np.linspace(.5,1.,per_group),groups);sources=np.arange(size)
    offsets=np.arange(groups+1,dtype=np.int64)*per_group
    row_codes=(replacement-2000)*2+1
    group_order=np.lexsort((old,action_seq,action_ts));priority=np.empty(groups,np.int64)
    priority[group_order]=np.arange(groups)
    index=BboRangeIndex.build(values,offsets,sources,row_codes,priority,group_order=group_order)
    selected_groups=np.tile(np.arange(groups,dtype=np.int64),4)
    starts=offsets[selected_groups];stops=offsets[selected_groups+1]
    events=np.repeat(np.arange(4,dtype=np.int64),groups)
    kernels=np.tile(np.array([.5,.8,1.,.6])[np.arange(groups)%4],4)
    reference.append_event_ranges(starts,stops,events,kernels,values,sources,p,
        amplitude_encoding=(row_codes,4))
    candidate.append_indexed_event_ranges(starts,stops,events,kernels,selected_groups,index,p,.2)
    assert_graph(reference,candidate)


@pytest.mark.parametrize('seed', range(6))
def test_grid_matching_preserves_weighted_and_tied_original_assignments(seed, monkeypatch):
    candidate, reference = grid(), BboEdgeAccumulator()
    rng = np.random.default_rng(seed)
    sources, events = rng.integers(0, 4, 100), rng.integers(0, 4, 100)
    p = prepared()
    values = (events, np.ones(100, dtype=np.int64), p['new_id'][sources],
        rng.choice(np.array([.6, .8, np.nextafter(.8, 1.)]), 100),
        p['action_ts'][sources], p['action_seq'][sources], p['old_id'][sources],
        p['new_ts'][sources], p['new_seq'][sources])
    reference.append(*values);candidate.append(*values)
    assert_graph(reference, candidate)
    if seed % 2:
        monkeypatch.setattr(structural, '_DENSE_MATCHING_MAX_NODES', 1)
        monkeypatch.setattr(structural, '_DENSE_COMPONENT_MATCHING_MAX_NODES', 1)
    pd.testing.assert_frame_equal(match_grid(candidate, candidate.ts, candidate.seq, .2),
        reference.match(candidate.ts, candidate.seq, .2), check_exact=True)
    pd.testing.assert_frame_equal(match_grid(candidate, candidate.ts, candidate.seq, .2, index_dtype=np.int64),
        reference.match(candidate.ts, candidate.seq, .2), check_exact=True)


@pytest.mark.parametrize('components', [1, 4])
def test_complete_large_graph_preserves_original_node_axes_and_component_ties(components):
    rng = np.random.default_rng(731)
    nr, nc = 300, 400
    ts = 7000000000 + np.repeat(np.arange(nr // 3), 3) * 1000000
    seq = rng.permutation(nr).astype(np.int64) + 1
    orders = SimpleNamespace(order_id=np.arange(nc + 1, dtype=np.int64),
        submit_ts_ns=np.r_[0, 10000000000 + np.arange(nc) * 100],
        submit_seq=np.arange(nc + 1, dtype=np.int64) + 1000,
        side_code=np.full(nc + 1, -1, np.int64))
    cancels = SimpleNamespace(cancel_ts_ns=np.array([8000000000,8500000000,9000000000]),
        cancel_seq=np.array([80,85,90]))
    candidate = BboTimeGrid(orders, cancels, ts, seq, np.zeros(nr, bool), own=True, side=1,
        max_wall_seconds=3.11)
    reference = BboEdgeAccumulator()
    event, replacement = np.meshgrid(np.arange(nr), np.arange(1,nc + 1), indexing='ij')
    use = event // (nr // components) == (replacement - 1) // (nc // components)
    event, replacement = event[use], replacement[use]
    action = rng.integers(0, 3, len(event))
    values = (event, np.ones(len(event), np.int64), replacement,
        rng.choice(np.array([.5,.75,1.]), len(event)), cancels.cancel_ts_ns[action],
        cancels.cancel_seq[action], np.zeros(len(event), np.int64),
        orders.submit_ts_ns[replacement], orders.submit_seq[replacement])
    reference.append(*values);candidate.append(*values)
    assert_graph(reference, candidate)
    pd.testing.assert_frame_equal(match_grid(candidate, ts, seq, .2), reference.match(ts, seq, .2), check_exact=True)
