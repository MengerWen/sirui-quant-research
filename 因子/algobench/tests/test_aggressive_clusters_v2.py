from dataclasses import replace
import math

import numpy as np
import pandas as pd
import pytest

from algobench.formal_chains import (
    AGGRESSIVE_CLUSTER_SCHEMA_VERSION, AGGRESSIVE_LINK_NANOSECONDS,
    _cluster_aggressive_rows, _mutual_aggressive_groups,
)
from algobench.formal_pairing import match_candidate_edges
from algobench.formal_scoring_workspace import cluster_cache_key
from test_formal_pair_reducers import PARAMS


def node(i, ns=0, qty=100, side='B', seq=None):
    stamp = pd.Timestamp('2026-06-30 09:30:00')+pd.Timedelta(ns,unit='ns')
    return dict(schema_version=AGGRESSIVE_CLUSTER_SCHEMA_VERSION,cluster_id='',date='2026-06-30',code='600000',
        side=side,order_id=i,submit_seq=i if seq is None else seq,submit_ts=stamp,submit_qty=qty,
        aggressive_traded_qty=100.,aggressive_first_seq=i if seq is None else seq,aggressive_first_ts=stamp,
        aggressive_last_seq=i if seq is None else seq,aggressive_last_ts=stamp,
        opponent_depth_topn_pre=1000.,recent_trade_qty_pre=100.,state_response=.5)


def cluster(rows, **kwargs):
    return _cluster_aggressive_rows(rows,wall_scale=1.,event_scale=20.,qty_scale=1.,power=1.,depth_scale=1.,**kwargs)


def test_v2_known_path_and_statistics():
    result = cluster([node(1),node(2,1_000_000_000),node(3,2_000_000_000),node(4,10_000_000_000)])
    assert result.clusters.order_ids.tolist() == [(1,2,3),(4,)]
    assert result.clusters.iloc[0].edge_time_quality_mean == math.sqrt(math.exp(-1.))
    assert result.clusters.iloc[0].quantity_stability == 1.
    assert result.schema_version == 'aggressive_cluster_v2'


@pytest.mark.parametrize('delay,qty,connected',[
    (AGGRESSIVE_LINK_NANOSECONDS,110,True),
    (AGGRESSIVE_LINK_NANOSECONDS+1,110,False),
    (0,110,True), (0,111,False),
    (0,0,False), (0,-1,False), (0,100.5,False), (0,float('nan'),False),
])
def test_v2_exact_wall_and_quantity_boundaries(delay,qty,connected):
    result=cluster([node(1),node(2,delay,qty)])
    assert (len(result.clusters)==1) == connected


def test_v2_strict_sequence_and_same_side():
    for second in (node(2,0,seq=1),node(2,-1),node(2,0,side='S')):
        assert len(cluster([node(1),second]).clusters)==2


def test_v2_mutual_best_has_at_most_one_edge_in_each_direction():
    rows=[node(i,i*100_000_000,100+(i%3)*10) for i in range(1,20)]
    groups,quality=_mutual_aggressive_groups(rows,1.,20.,1.)
    left=[edge[0] for edge in quality];right=[edge[1] for edge in quality]
    assert len(left)==len(set(left)) and len(right)==len(set(right))
    assert sorted(i for group in groups for i in group)==list(range(len(rows)))
    for group in groups:
        assert [rows[i]['aggressive_first_seq'] for i in group]==sorted(rows[i]['aggressive_first_seq'] for i in group)


def test_v2_bounded_candidate_reduction_matches_exhaustive_matching(monkeypatch):
    from algobench import formal_chains as module
    rng=np.random.default_rng(31)
    rows=[node(i,int(rng.integers(0,10_000_000_000)),int(rng.choice([100,101,110,111,200]))) for i in range(1,30)]
    edges=[]
    for i,old in enumerate(rows):
        for j,new in enumerate(rows):
            dt=(new['aggressive_first_ts'].value-old['aggressive_first_ts'].value)
            q1,q2=old['submit_qty'],new['submit_qty']
            if new['aggressive_first_seq']<=old['aggressive_first_seq'] or not 0<=dt<=AGGRESSIVE_LINK_NANOSECONDS:
                continue
            if 10*abs(q2-q1)>min(q1,q2):
                continue
            wall=dt/1e9;events=new['aggressive_first_seq']-old['aggressive_first_seq']-1
            score=np.sqrt(np.exp(-wall)*np.exp(-events/20))*np.exp(-abs(np.log(q2/q1)))
            edges.append(dict(cancel_order_id=old['order_id'],cancel_seq=old['aggressive_first_seq'],
                replacement_order_id=new['order_id'],replacement_submit_seq=new['aggressive_first_seq'],
                abs_delta_t_seconds=wall,edge_score=score))
    expected=match_candidate_edges(pd.DataFrame(edges),mode='mutual_best')
    original=module._ragged_window_pairs
    monkeypatch.setattr(module,'_ragged_window_pairs',lambda a,b:original(a,b,max_pairs=7))
    _,actual=module._mutual_aggressive_groups(rows,1.,20.,1.)
    assert {(rows[i]['order_id'],rows[j]['order_id']) for i,j in actual}==set(zip(expected.cancel_order_id,expected.replacement_order_id))


def test_v2_input_order_and_batch_size_do_not_change_any_bits(monkeypatch):
    from algobench import formal_chains as module
    rows=[node(i,i*100_000_000,100+(i%3)*10) for i in range(1,30)]
    expected=cluster(rows)
    original=module._ragged_window_pairs
    monkeypatch.setattr(module,'_ragged_window_pairs',lambda a,b:original(a,b,max_pairs=3))
    actual=cluster(list(reversed(rows)))
    pd.testing.assert_frame_equal(expected.nodes,actual.nodes,check_exact=True)
    pd.testing.assert_frame_equal(expected.clusters,actual.clusters,check_exact=True)


def test_cluster_cache_separates_registered_v1_and_v2():
    assert cluster_cache_key(PARAMS, specification_id='f26_default_v1')!=cluster_cache_key(PARAMS, specification_id='f26_default_v2')


@pytest.mark.parametrize('schema', ['aggressive_cluster_v2', 'aggressive_cluster_v2_adjacent'])
def test_public_builder_v2_result_is_invariant_to_appended_and_rewritten_future(schema):
    from test_sse_public_adapter import adapt_tables
    from test_sse_order_flow import tables,book
    from algobench.formal_chains import build_aggressive_clusters
    kwargs=dict(theta_wall_seconds=1.,theta_events=20.,theta_qty=1.,p=1.,
        c_depth_consumption=1.,c_state_response_ratio=1.,schema_version=schema)
    trades=[(5,'09:30:00',10,2,'B',100,10.),(6,'09:30:01',11,2,'B',100,10.)]
    value,_=adapt_tables(tables(book(),trades))
    expected=build_aggressive_clusters(value.lifecycle,value.event_prestate,**kwargs)
    assert expected.clusters.node_count.tolist()==[2]
    for qty in (100,999):
        future=book()+[(20,'09:35:00',30,'B',qty,9.98)]
        changed,_=adapt_tables(tables(future,trades))
        actual=build_aggressive_clusters(changed.lifecycle,changed.event_prestate,**kwargs)
        pd.testing.assert_frame_equal(expected.nodes,actual.nodes,check_exact=True)
        pd.testing.assert_frame_equal(expected.clusters,actual.clusters,check_exact=True)
