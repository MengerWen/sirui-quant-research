from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_engine import ScoreParameters, SharedArtifacts
from algobench.formal_factor_input import FactorInputOptions, parameters_for_input
from algobench.formal_pairing import reduce_local_best
from algobench.formal_scorers import score_queue_priority_component


def test_identical_public_fills_can_have_different_native_priorityworse_scores():
    from algobench.formal_engine import build_shared_artifacts
    day='2026-06-30'
    def event(seq,time,etype,**kwargs):
        return dict(code='000001',date=day,channel_no=2011,seq=seq,ts=pd.Timestamp(day+' '+time),
            etype=etype,order_id=kwargs.get('order_id',0),bid_id=kwargs.get('bid_id',0),ask_id=kwargs.get('ask_id',0),
            qty=kwargs.get('qty',100),price_tick=kwargs.get('price_tick',0),side=kwargs.get('side',''),ord_type=kwargs.get('ord_type','L'))
    prefix=[event(1,'09:29:59.970','order',order_id=1,side='B',price_tick=99900,qty=1000),
        event(2,'09:29:59.980','order',order_id=2,side='S',price_tick=100200,qty=1000),
        event(3,'09:30:00.000','order',order_id=10,side='B',price_tick=100100),
        event(4,'09:30:01.000','cancel',order_id=10,side='B'),
        event(5,'09:30:01.010','order',order_id=30,side='S',price_tick=100000)]
    public,scores=[],[]
    for limit in (100000,100200):
        events=pd.DataFrame(prefix+[event(6,'09:30:01.020','order',order_id=20,side='B',price_tick=limit),
            event(7,'09:30:01.020','trade',bid_id=20,ask_id=30,side='B',price_tick=100000)])
        public.append(events.loc[events.seq.ne(6)].reset_index(drop=True))
        artifacts=build_shared_artifacts(events)
        params=ScoreParameters(theta_wall_seconds=1.,theta_events=10.,matching='match_local_best',registered_logic='priorityworse')
        scores.append(score_queue_priority_component(artifacts,params).scores.loc[20])
        if artifacts.pair_candidates is not None:artifacts.pair_candidates.close()
    pd.testing.assert_frame_equal(*public,check_exact=True)
    assert scores[0]>0. and scores[1]==0.


def test_public_priorityworse_preserves_the_pure_local_best_winner(monkeypatch):
    import algobench.formal_scorers as scorers
    time=pd.Timestamp('2026-06-30 09:30:00')
    life=pd.DataFrame(dict(order_id=[1,2,3],submit_seq=[1,3,4],
        submit_ts=[time,time+pd.Timedelta(milliseconds=20),time+pd.Timedelta(milliseconds=30)],
        visible_has_add=[True,False,True]))
    cancel=pd.DataFrame(dict(event_leg=['cancel'],action_order_id=[1],seq=[2],qty_ahead_pre=[100.]))
    order=pd.DataFrame(dict(action_order_id=[1,2,3],qty_ahead_pre=[100.,0.,200.]),index=pd.Index([1,2,3],name='order_id'))
    candidate=pd.DataFrame(dict(cancel_order_id=[1,1],replacement_order_id=[2,3],cancel_seq=[2,2],
        cancel_ts=[time+pd.Timedelta(milliseconds=10)]*2,replacement_submit_seq=[3,4],
        abs_delta_t_seconds=[.01,.02],sequence_mode=['cancel_first']*2,
        directed_price_change_ticks=[-1.,-2.],edge_score=[.9,.8]))
    choices=[]
    def collect(artifacts,params,**kwargs):
        eligible=candidate.loc[candidate.replacement_order_id.ne(2)] if params.display_only else candidate
        result=reduce_local_best(None,eligible)
        result.attrs['formal_matching_mode']='match_local_best'
        choices.append(result.replacement_order_id.tolist())
        return result
    monkeypatch.setattr(scorers,'_collect_local_best_pair_edges',collect)
    options=SimpleNamespace(public_order_behavior=True,public_definition='v5')
    artifacts=SharedArtifacts(code='000001',date='2026-06-30',lifecycle=life,event_prestate=cancel,
        order_prestate=order,pair_candidates=None,market_impacts=pd.DataFrame(),input_options=options)
    base=ScoreParameters(theta_wall_seconds=1.,theta_events=10.,matching='match_local_best',registered_logic='priorityworse')
    params=parameters_for_input(base,'queue_priority_component',options)
    current=score_queue_priority_component(artifacts,params)
    assert choices[-1]==[2]
    assert current.scores.loc[1]==current.scores.loc[2]==current.scores.loc[3]==0.
    native=score_queue_priority_component(replace(artifacts,input_options=FactorInputOptions()),base)
    assert choices[-1]==[2]
    assert native.scores.loc[1]>0. and native.scores.loc[2]>0.
    historical=FactorInputOptions(public_order_behavior=True,public_definition='v4')
    old=score_queue_priority_component(replace(artifacts,input_options=historical),
        parameters_for_input(base,'queue_priority_component',historical))
    assert choices[-1]==[3]
    assert old.scores.loc[1]>0. and old.scores.loc[3]>0.


def test_public_priorityworse_uses_shared_signature_and_native_options_keep_parameters():
    from algobench.formal_pair_reducers import PairScoreSignature
    params=ScoreParameters(theta_wall_seconds=1.,theta_events=10.,registered_logic='priorityworse')
    public=FactorInputOptions(public_order_behavior=True,public_definition='v5')
    current=parameters_for_input(params,'queue_priority_component',public)
    shared=replace(params,registered_logic='queueimp_same')
    assert not current.display_only
    assert PairScoreSignature.from_parameters(current,include_price=False)==PairScoreSignature.from_parameters(shared,include_price=False)
    for definition in ('v3','v4','v5'):
        native=FactorInputOptions(public_definition=definition)
        assert parameters_for_input(params,'queue_priority_component',native) is params


def test_only_priorityworse_and_its_static_dependents_receive_new_identities():
    from algobench.sse_visible_v3 import priorityworse_revision_reasons,registration_rows
    names=['f16_priorityworse_c','f54_algo_union_strength','f118_withdraw_spread_widening',
           'f105_queue_competition','f76_algo_trend8_align_eventmatch_c','f131_maker_minus_taker']
    inventory=pd.DataFrame([dict(column=n+'__side_buy',logical_factor=n.split('_')[0],
        recommended_class=3,single_value_construction='test') for n in names])
    old,new=(registration_rows(inventory,public_definition=v) for v in ('v4','v5'))
    for a,b in zip(old,new):
        affected=bool(priorityworse_revision_reasons(a['source_column']))
        assert (a['registration_identity']!=b['registration_identity'])==affected
        if affected:assert b['registration_identity'].startswith('sse-public-v5:')
