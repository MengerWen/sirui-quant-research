from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_engine import ScoreParameters
from algobench.formal_factor_input import FactorInputOptions, parameters_for_input
from algobench.formal_response_engine import (
    IntColumnarLookup, CancelColumnarLookup, ResponseBatchEvaluator,
    ResponseActionProfileSignature, build_pair_stock_context,
    ResponseKernelSignature, ResponseRuleSpec, ResponseComputeGroup,
    ResponseOutputSpec, ResponseReductionPlan, ScoredPairArrays,
    compare_response_batches_exact,
)
from algobench.sse_visible_input import substitute_public_input


def public_fixture():
    times = pd.to_datetime(['2026-06-30 09:30:00','2026-06-30 09:30:00.003'],format='mixed')
    facts = pd.DataFrame(dict(order_id=[1,2],side=['B','B'],quantity=[100,100],
        has_add=[True,False],initial_quantity=[0,100],display_price=[99900.,np.nan],
        execution_price=[np.nan,100100.],first_time=times,initial_end_seq=[1,2],
        removed_cancel_seq=[np.nan,np.nan])).set_index('order_id',drop=False)
    lifecycle = pd.DataFrame(dict(order_id=[1,2],side=['B','B'],ord_type=['U','M'],
        submit_price_tick=[0.,0.],effective_price_tick_pre=[99900.,0.],
        amount_reference_price_tick_pre=[99900.,0.],submit_qty=[100,100],
        submit_ts=times,traded_qty=[0,100],cancelled_qty=[0,0]))
    prestate = pd.DataFrame(dict(action_order_id=[1,2],event_leg=['order','order'],seq=[1,2],
        ts=times,ord_type=['U','M'],price_tick=[0.,0.],qty=[100,100],
        best_bid_tick_pre=[99900.,99900.],best_ask_tick_pre=[100000.,100000.],
        qty_ahead_pre=[500.,500.],effective_price_tick_pre=[99900.,0.],
        amount_reference_price_tick_pre=[99900.,0.]))
    prestate.attrs['top_n'] = 5
    events = pd.DataFrame(dict(order_id=[1,2],etype=['order','order'],ord_type=['U','M'],
        price_tick=[0.,0.],qty=[100,100],ts=times,seq=[1,2]))
    return events,SimpleNamespace(lifecycle=lifecycle,event_prestate=prestate),facts


def test_public_substitution_erases_two_distinct_hidden_encodings():
    events,replay,facts = public_fixture()
    expected = substitute_public_input(events,replay,facts,variant='px')
    for price,kind in ((0.,'M'),(-987654321.,'UNPUBLISHED')):
        changed_events,changed_replay,_ = public_fixture()
        changed_events['ord_type'] = kind
        changed_events['price_tick'] = price
        changed_replay.lifecycle['ord_type'] = kind
        changed_replay.event_prestate['ord_type'] = kind
        for frame,names in ((changed_replay.lifecycle,('submit_price_tick','effective_price_tick_pre','amount_reference_price_tick_pre')),
                            (changed_replay.event_prestate,('price_tick','effective_price_tick_pre','amount_reference_price_tick_pre'))):
            for name in names:frame[name] = price
        actual = substitute_public_input(changed_events,changed_replay,facts,variant='px')
        for name in ('events','lifecycle','event_prestate'):
            pd.testing.assert_frame_equal(getattr(expected,name),getattr(actual,name),check_exact=True)
    assert expected.lifecycle.ord_type.eq('L').all()
    assert expected.lifecycle.submit_price_tick.tolist() == [99900.,100100.]
    assert expected.event_prestate.qty_ahead_pre.tolist() == [500.,0.]
    assert not hasattr(expected,'replay_plan')
    assert expected.event_prestate.attrs['top_n'] == 5
    assert replay.lifecycle.ord_type.tolist() == ['U','M']


def test_public_post_state_overwrites_trade_leg_order_price_references():
    from algobench.event_prestate import _PostStateFrame
    events, replay, facts = public_fixture()
    post = replay.event_prestate.copy()
    trade = post.iloc[[1]].copy()
    trade['event_leg'] = 'trade_bid'
    trade['seq'] = 3
    trade['price_tick'] = 100100.
    post = pd.concat([post, trade], ignore_index=True)
    for price in (0., -987654321.):
        changed = post.copy()
        pure = changed.action_order_id.eq(2)
        changed.loc[pure, 'amount_reference_price_tick_pre'] = price
        changed.loc[pure, 'effective_price_tick_pre'] = price
        replay.event_prestate.attrs['szse_post_state_frame'] = _PostStateFrame(changed)
        public = substitute_public_input(events, replay, facts, variant='px')
        actual = public.event_prestate.attrs['szse_post_state_frame'].frame
        assert actual.loc[actual.action_order_id.eq(2), 'amount_reference_price_tick_pre'].eq(100100.).all()
        assert actual.loc[actual.action_order_id.eq(2), 'effective_price_tick_pre'].eq(100100.).all()


def test_display_qualification_is_in_pair_parameters_before_reduction():
    params = ScoreParameters(theta_wall_seconds=1.,theta_events=10.,registered_logic='frontkeep')
    options = FactorInputOptions(public_order_behavior=True,response_variant='act',union_a=True,public_definition='v3')
    assert parameters_for_input(params,'same_level_refresh',options).display_only
    assert parameters_for_input(replace(params,registered_logic='priorityworse'),'queue_priority_component',options).display_only
    assert not parameters_for_input(replace(params,registered_logic='priceprio'),'queue_priority_component',options).display_only
    assert parameters_for_input(params,'same_level_refresh',FactorInputOptions()) is params


def test_public_f40_requires_displayed_orders_before_global_matching():
    from test_formal_f40_stages import lifecycle_case
    from algobench.formal_scorers import score_iceberg_like_replenishment
    orders = lifecycle_case()
    orders['visible_has_add'] = [True, True, True, False]
    artifacts = SimpleNamespace(lifecycle=orders, canonical_events=None, pair_stock_context=None,
        date='2026-04-22', code='000001',
        quote_tick_metadata=SimpleNamespace(date='2026-04-22', code='000001', raw_units_per_tick=1),
        input_options=FactorInputOptions(),
        structural_parameters={'bundle': {'parameter_groups': {
            'f40_matching_gates': {'values': {'episode_wall_seconds': .3, 'episode_event_gate': 10,
                'search_wall_seconds': 3.11, 'search_event_gate': 100, 'price_upper_ticks': 4, 'theta40_L': 1.}},
            'lambda40': {'values': {'lambda40': .001}}}}})
    params = ScoreParameters(theta_wall_seconds=2., theta_events=100., contract_version=2)
    native = score_iceberg_like_replenishment(artifacts, params)
    assert (native.scores > 0).all()
    artifacts.input_options = FactorInputOptions(public_order_behavior=True, response_variant='px',public_definition='v3')
    public = score_iceberg_like_replenishment(artifacts, params)
    assert public.scores.loc[300] == 0.
    assert (public.scores.loc[[900, 700, 500]] > 0).all()


def test_public_queue_shock_uses_only_the_displayed_remainder():
    from algobench.formal_impacts import build_market_impacts
    from test_formal_impacts import _transition_prestate
    frame = _transition_prestate()
    frame['visible_has_add'] = True
    frame['visible_initial_quantity'] = 0.
    kwargs = dict(volatility_short_events=2, volatility_normal_events=4)
    native = build_market_impacts(frame, **kwargs)
    trigger = frame.seq.eq(1)
    frame.loc[trigger, 'visible_has_add'] = False
    frame.loc[trigger, 'visible_initial_quantity'] = frame.loc[trigger, 'qty']
    pd.testing.assert_frame_equal(native, build_market_impacts(frame, **kwargs), check_exact=True)
    pure = build_market_impacts(frame, public_order_behavior=True, **kwargs)
    assert pure.query("shock_seq == 1").queue_dilution_strength.eq(0.).all()
    frame.loc[trigger, 'visible_has_add'] = True
    frame.loc[trigger, 'visible_initial_quantity'] *= .5
    displayed = build_market_impacts(frame, public_order_behavior=True, **kwargs)
    old = native.query("shock_seq == 1 and response_side == 'B'").queue_dilution_strength.iloc[0]
    new = displayed.query("shock_seq == 1 and response_side == 'B'").queue_dilution_strength.iloc[0]
    assert 0. < new < old


@pytest.mark.parametrize('variant',['px','act'])
def test_public_batch_profiles_define_bounds_before_event_search(variant):
    options = FactorInputOptions(public_order_behavior=True,response_variant=variant)
    lifecycle = IntColumnarLookup.from_frame(pd.DataFrame(dict(order_id=[1,2],submit_price_tick=[99900.,99900.],submit_qty=[100.,100.])),key_column='order_id')
    orders = IntColumnarLookup.from_frame(pd.DataFrame(dict(order_id=[1,2],visible_has_add=[True,False],
        visible_side_sign=[1.,1.],best_bid_tick_pre=[99800.,99800.],best_ask_tick_pre=[100000.,100000.],
        qty_ahead_pre=[500.,0.])),key_column='order_id')
    cancels = CancelColumnarLookup.from_event_prestate(pd.DataFrame(dict(event_leg=['cancel'],
        action_order_id=[1],seq=[8],qty=[100.],qty_ahead_pre=[500.])))
    # act 由报价单位换算可成交距离：100 原始单位为 1 档。
    context = SimpleNamespace(input_options=options,lifecycle=lifecycle,order_prestate=orders,cancel_prestate=cancels,
        quote_tick_metadata=SimpleNamespace(raw_units_per_tick=100))
    signature = ResponseActionProfileSignature('replacement_action_profile_v1',2.,1.,2.,theta_marketability_ticks=2.)
    result = ResponseBatchEvaluator._batch_action_profiles(SimpleNamespace(context=context),
        signatures=(signature,),cancel_ids=np.array([1]),cancel_sequences=np.array([8]),
        replacement_ids=np.array([2]),directed_changes=np.array([0.]),
        cancel_remaining=np.array([100.]),replacement_quantities=np.array([100.]))[signature]
    aggressive,retreat,queue = result
    assert aggressive[0] == (0. if variant=='px' else 1.-np.exp(-.5))
    assert retreat[0] == 0.
    assert queue[0] == 1.-np.exp(-.5)


def test_act_pruning_preserves_zero_price_move_with_positive_activity():
    from test_formal_response_engine import _response_boundary_artifacts
    artifacts = _response_boundary_artifacts()
    lifecycle = artifacts.lifecycle.copy()
    lifecycle['submit_seq'] = [1,2]
    lifecycle['submit_price_tick'] = [99900.,99900.]
    lifecycle['terminal_seq'] = [100.,100.]
    order = artifacts.order_prestate.copy()
    order['visible_has_add'] = [False,True]
    order['visible_side_sign'] = 1.
    order['best_bid_tick_pre'] = 99800.
    order['best_ask_tick_pre'] = 100000.
    order.loc[3,'qty_ahead_pre'] = 0.
    cancel = artifacts.event_prestate.copy()
    cancel['qty'] = 100.
    impacts = artifacts.market_impacts.copy()
    strength = 'same_best_quote_move_ticks'
    from algobench.formal_impacts import MARKET_IMPACT_STRENGTH_COLUMNS
    strength = MARKET_IMPACT_STRENGTH_COLUMNS[0]
    impacts[strength] = .8
    options = FactorInputOptions(public_order_behavior=True,response_variant='act')
    from algobench.formal_price_units import resolve_quote_tick_metadata
    quote = resolve_quote_tick_metadata(date=artifacts.date,code=artifacts.code,exchange='XSHE')
    context = build_pair_stock_context(replace(artifacts,lifecycle=lifecycle,
        order_prestate=order,event_prestate=cancel,market_impacts=impacts,input_options=options,
        quote_tick_metadata=quote))
    pair_key = ('public-pruning',)
    kernel = ResponseKernelSignature(theta_wall_seconds=1.,theta_events=100.,p=1.)
    rule = ResponseRuleSpec(strength,'aggressive','best_quote')
    group = ResponseComputeGroup('public_pruning','market_impact_exact_v1',pair_key,kernel,
        ResponseActionProfileSignature('replacement_action_profile_v1',1.,1.,1.,theta_marketability_ticks=1.),(rule,))
    identity = ('public-pruning-output',)
    plan = ResponseReductionPlan(kernel_signatures=(kernel,),rule_specs=(rule,),compute_groups=(group,),
        outputs=(ResponseOutputSpec(identity,'public_pruning','public_pruning',group),))
    action = np.datetime64('2024-01-02T09:30:02.001','ns')
    arrays = ScoredPairArrays(columns=dict(cancel_order_id=np.array([7]),cancel_seq=np.array([71]),
        cancel_ts=np.array([action]),replacement_order_id=np.array([3]),replacement_submit_seq=np.array([72]),
        replacement_submit_ts=np.array([action]),directed_price_change_ticks=np.array([0.]),
        cancel_remaining_before=np.array([100.]),replacement_submit_qty=np.array([100.]),
        edge_score=np.array([.9]),abs_delta_t_seconds=np.array([.001]),side=np.array(['B'],object)))
    pruned = ResponseBatchEvaluator(context=context,plan=plan,execution_mode='optimized')
    complete = ResponseBatchEvaluator(context=context,plan=plan,execution_mode='optimized',enable_edge_pruning=False)
    actual = pruned.evaluate(None,{pair_key:arrays})[identity]
    reference = complete.evaluate(None,{pair_key:arrays})[identity]
    compare_response_batches_exact(reference,actual,code=context.code,date=context.date,output_identity=str(identity))
    assert np.any(actual.edge_score > 0.)
