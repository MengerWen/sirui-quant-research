from dataclasses import replace
import math

import numpy as np
import pandas as pd
import pytest

from algobench.formal_chains import build_aggressive_clusters,regroup_aggressive_clusters
from algobench.formal_cluster_observation import ClusterObservationSource,cluster_observation_certificates
from test_formal_chain_scorers import _active_artifacts,_ts


def parameters(wall=10.,events=1000.):
    return dict(schema_version='aggressive_cluster_v1',theta_wall_seconds=wall/math.log(100),theta_events=events/math.log(100),
        theta_qty=1.,p=1.,c_depth_consumption=1.,c_state_response_ratio=1.)


def fixture(times=(299.,),wall=10.,events=1000.):
    a=_active_artifacts(list(times),[0.]*len(times))
    life=a.lifecycle.copy()
    life['visible_initial_quantity']=100
    life['visible_has_add']=False
    complete=pd.Series(True,index=pd.Index(life.order_id,name='order_id'))
    clusters=build_aggressive_clusters(life,a.event_prestate,**parameters(wall,events))
    source=ClusterObservationSource('a'*64,'full-channel-test',True,True,True,True,
        100,_ts(299.99),'materialized')
    return a,life,complete,clusters,source


def certify(life,complete,clusters,source,wall=10.,events=1000.):
    return cluster_observation_certificates(clusters,life,initial_complete=complete,source=source,
        cutoff=_ts(300),wall_horizon_seconds=wall,event_horizon=events).set_index('order_id')


def test_regrouping_reuses_identical_formal_nodes_statistics_and_ordering():
    a,life,complete,clusters,source=fixture((1.,2.,30.,31.))
    regrouped=regroup_aggressive_clusters(clusters.nodes,**parameters())
    pd.testing.assert_frame_equal(regrouped.nodes,clusters.nodes,check_exact=True)
    pd.testing.assert_frame_equal(regrouped.clusters,clusters.clusters,check_exact=True)


def test_next_same_side_break_closes_the_group_only_after_member_execution_is_complete():
    _,life,complete,clusters,source=fixture((293.,294.,299.8),wall=2.)
    result=certify(life,complete,clusters,source,wall=2.)
    assert result.loc[1,'state']==result.loc[2,'state']=='closed'
    assert result.loc[1,'reason']=='next_same_side_node_break'
    assert result.loc[3,'state']=='unknown'
    complete.loc[1]=False
    result=certify(life,complete,clusters,source,wall=2.)
    assert result.loc[1,'state']==result.loc[2,'state']=='unknown'
    assert result.loc[2,'reason']=='member_initial_execution_incomplete'


def test_event_gate_alone_proves_closure_without_a_wall_order_proof():
    _,life,complete,clusters,source=fixture(events=20.)
    source=replace(source,time_order_proven=False)
    result=certify(life,complete,clusters,source,events=20.)
    assert result.loc[1,'state']=='closed'
    assert result.loc[1,'reason']=='event_gate_exhausted'


def test_inclusive_dual_gate_boundaries_do_not_create_a_strict_exhaustion_certificate():
    _,life,complete,clusters,source=fixture((290.,))
    first=pd.Timestamp(clusters.nodes.aggressive_first_ts.iloc[0])
    wall=(_ts(300)-first).total_seconds()
    event=source.last_channel_seq-int(clusters.nodes.aggressive_first_seq.iloc[0])
    assert certify(life,complete,clusters,source,wall,event).loc[1,'state']=='unknown'
    assert certify(life,complete,clusters,source,wall-.001,event).loc[1,'state']=='closed'


@pytest.mark.parametrize('field,reason',[
    ('sequence_order_proven','unproven_source_order'),
    ('stream_complete','incomplete_channel_axis'),
    ('initial_mechanism_proven','unproven_initial_execution_mechanism')])
def test_missing_source_proofs_keep_even_early_groups_unknown(field,reason):
    _,life,complete,clusters,source=fixture((1.,2.))
    result=certify(life,complete,clusters,replace(source,**{field:False}))
    assert result.state.eq('unknown').all() and result.reason.eq(reason).all()


def test_unmaterialized_projection_cannot_be_interpreted_as_no_active_orders():
    _,life,complete,clusters,source=fixture((1.,2.))
    result=certify(life,complete,clusters,replace(source,lifecycle_child_mode='canonical_event_arrays'))
    assert result.state.eq('unknown').all()
    assert result.reason.eq('unmaterialized_execution_facts').all()


def test_resting_zero_requires_mechanism_order_and_initial_closure_proofs():
    _,life,complete,clusters,source=fixture()
    life=life.iloc[:0].copy()
    life.loc[0]=dict(order_id=2**53+17,date='2024-01-02',code='000001',submit_seq=10,
        submit_ts=_ts(299),side='B',submit_qty=100,trade_events=[],traded_qty=0,
        visible_initial_quantity=0,visible_has_add=True)
    clusters=build_aggressive_clusters(life,pd.DataFrame(),**parameters())
    complete=pd.Series([True],index=pd.Index([2**53+17],name='order_id'))
    result=certify(life,complete,clusters,source)
    assert result.index.tolist()==[2**53+17] and result.iloc[0].state=='zero'
    assert certify(life,complete*False,clusters,source).iloc[0].state=='unknown'


def test_an_opposite_side_node_does_not_certify_the_same_side_tail():
    a,life,complete,clusters,source=fixture((299.,299.2))
    life.loc[life.order_id.eq(2),'side']='S'
    clusters=build_aggressive_clusters(life,a.event_prestate,**parameters())
    result=certify(life,complete,clusters,source)
    assert result.state.eq('unknown').all()


def test_future_or_unaccounted_execution_facts_cannot_receive_certificates():
    _,life,complete,clusters,source=fixture()
    changed=replace(clusters,nodes=clusters.nodes.assign(aggressive_last_ts=_ts(301)))
    with pytest.raises(ValueError,match='beyond the cutoff'):
        certify(life,complete,changed,source)
    life['visible_initial_quantity']=200
    with pytest.raises(ValueError,match='differ from complete initial'):
        certify(life,complete,clusters,source)


def test_joint_relaxation_can_connect_an_edge_not_seen_in_either_single_gate_relaxation():
    _,_,_,clusters,_=fixture((0.,10.))
    nodes=clusters.nodes.copy()
    nodes.loc[1,['aggressive_first_seq','aggressive_last_seq']]=22
    groups={}
    for key,(w,e) in dict(base=(9.6,9.6),wall=(10.08,9.6),event=(9.6,10.08),joint=(10.08,10.08)).items():
        groups[key]=regroup_aggressive_clusters(nodes,**parameters(w,e))
    assert all(len(groups[k].clusters)==2 for k in ('base','wall','event'))
    assert len(groups['joint'].clusters)==1


def test_first_active_endpoint_can_close_a_complete_group_whose_last_execution_anchor_is_censored():
    from algobench.formal_aggregation import HorizonSpec,factor_observability
    from algobench.cancel_phase_panel import WINDOW
    a,life,complete,_,source=fixture((280.,281.))
    first=dict(life.trade_events.iloc[0][0]);first['qty']=50
    last={**first,'seq':30,'ts':_ts(299),'qty':50}
    life.at[0,'trade_events']=[first,last]
    cluster=build_aggressive_clusters(life,a.event_prestate,**parameters())
    anchors=pd.Series([_ts(299),_ts(299)],index=life.order_id)
    horizon=HorizonSpec('aggressive_burst','cluster_end_ts',10/math.log(100))
    assert not factor_observability(anchors,horizon,window_spec=WINDOW).any()
    result=certify(life,complete,cluster,source)
    assert result.state.eq('closed').all() and result.reason.eq('wall_gate_exhausted').all()
    complete.loc[1]=False
    assert certify(life,complete,cluster,source).state.eq('unknown').all()
