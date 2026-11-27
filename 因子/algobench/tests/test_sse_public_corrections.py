from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_engine import ScoreParameters
from algobench.formal_factor_input import (
    FactorInputOptions, display_marketability, parameters_for_input,
    public_escalation_scores, public_response_profiles,
)
from algobench.formal_primitives import sat
from algobench.formal_response_engine import (
    CancelColumnarLookup, IntColumnarLookup, ResponseActionProfileSignature,
)


def options(definition='v4', variant='px'):
    return FactorInputOptions(public_order_behavior=True, response_variant=variant,
                              public_definition=definition)


@pytest.mark.parametrize('variant', ['px', 'act'])
@pytest.mark.parametrize('quantity', [100., 50.])
def test_classic_pure_retreat_uses_qv_with_zero_price_retreat(variant, quantity):
    life = pd.DataFrame(dict(order_id=[1, 2, 3], submit_price_tick=[100., 101., 99.],
                             submit_qty=[100., quantity, quantity]))
    order = pd.DataFrame(dict(order_id=[2, 3], visible_has_add=[False, True],
        visible_side_sign=[1., 1.], best_bid_tick_pre=[99., 99.], best_ask_tick_pre=[101., 101.]))
    cancel = pd.DataFrame(dict(event_leg=['cancel'], action_order_id=[1], seq=[8], qty=[100.]))
    context = SimpleNamespace(input_options=options(variant=variant),
        quote_tick_metadata=SimpleNamespace(raw_units_per_tick=100.),
        lifecycle=IntColumnarLookup.from_frame(life, key_column='order_id'),
        order_prestate=IntColumnarLookup.from_frame(order, key_column='order_id'),
        cancel_prestate=CancelColumnarLookup.from_event_prestate(cancel))
    signature = ResponseActionProfileSignature('replacement_action_profile_v1', 2., .7, 2.,
                                               theta_marketability_ticks=2.)
    profiles = tuple(np.array(value) for value in ([.2, .3], [.9, .8], [.4, .5]))
    result = public_response_profiles(context, signature, cancel_ids=np.array([1, 1]),
        cancel_sequences=np.array([8, 8]), replacement_ids=np.array([2, 3]),
        cancel_remaining=np.array([100., 100.]), profiles=profiles)
    assert result[1][0] == sat((100.-quantity)/100., c=.7)
    assert result[1][1] == .8
    np.testing.assert_array_equal(result[2], profiles[2])
    assert profiles[1][0] == .9
    context.input_options = options('v3', variant)
    historical = public_response_profiles(context, signature, cancel_ids=np.array([1, 1]),
        cancel_sequences=np.array([8, 8]), replacement_ids=np.array([2, 3]),
        cancel_remaining=np.array([100., 100.]), profiles=profiles)
    assert historical[1][0] == 1.


@pytest.mark.parametrize('logic,registered', [
    ('same_level_refresh', 'same_level_refresh'),
    ('bbo_following_run', 'bbo_following_run'),
    ('iceberg_like_replenishment', 'iceberg_like_replenishment'),
    ('best_quote_response', 'best_quote_response_own_targetrepair'),
    ('best_quote_response', 'best_quote_response_opposite_targetrepair'),
])
def test_pure_public_new_order_enters_component_candidate_domain(logic, registered):
    params = ScoreParameters(theta_wall_seconds=1., theta_events=10., registered_logic=registered)
    assert not parameters_for_input(params, logic, options()).display_only
    assert parameters_for_input(params, logic, options('v3')).display_only
    for definition in ('v3', 'v4'):
        assert parameters_for_input(params, logic, FactorInputOptions(public_definition=definition)) is params
    priority = replace(params, registered_logic='priorityworse')
    assert parameters_for_input(priority, 'queue_priority_component', options()).display_only


def test_f40_same_price_pure_replenishment_uses_original_price_kernel():
    from test_formal_f40_stages import lifecycle_case
    from algobench.formal_scorers import score_iceberg_like_replenishment
    orders = lifecycle_case()
    orders['submit_price_tick'] = 100.
    orders['visible_has_add'] = [True, True, True, False]
    for trades in orders.trade_events:
        for trade in trades:
            trade['price_tick'] = 100.
    orders.at[3, 'trade_events'] = [dict(seq=32, ts=orders.submit_ts.iloc[3], qty=100., price_tick=100.)]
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
    artifacts.input_options = options()
    public = score_iceberg_like_replenishment(artifacts, params)
    pd.testing.assert_series_equal(native.scores, public.scores, check_exact=True)
    assert public.scores.loc[300] > 0.
    artifacts.input_options = options('v3')
    assert score_iceberg_like_replenishment(artifacts, params).scores.loc[300] == 0.


def test_f36_pure_replacement_enters_price_branch_with_same_formula():
    artifact = SimpleNamespace(edges=pd.DataFrame(dict(chain_id=['one'], cancel_order_id=[1],
        replacement_order_id=[2], directed_price_change_ticks=[2.])),
        chains=pd.DataFrame([dict(chain_id='one', order_ids=(1, 2), edge_quality_mean=.8,
                                  node_count=2, quantity_conservation=.9)]))
    life = pd.DataFrame(dict(order_id=[1, 2], visible_has_add=[True, False]))
    params = ScoreParameters(theta_wall_seconds=1., theta_events=10.)
    actual = public_escalation_scores(artifact, life, {1: 1., 2: 1.}, params, options=options())
    expected = .8*sat(1, c=params.theta_chain_length)*.9*sat(2., c=params.c_price)
    assert actual['one'] == expected > 0.
    assert public_escalation_scores(artifact, life, {1: 1., 2: 1.}, params,
                                    options=options('v3'))['one'] == 0.


def test_f36_groups_interleaved_edges_and_preserves_chain_evidence():
    artifact = SimpleNamespace(
        edges=pd.DataFrame(dict(
            chain_id=['a', 'b', 'a', 'b', 'a'],
            cancel_order_id=[1, 5, 2, 6, 3],
            replacement_order_id=[2, 6, 3, 7, 4],
            directed_price_change_ticks=[2., 3., -1., np.nan, 2.],
        ), index=[9, 5, 7, 9, 3]),
        chains=pd.DataFrame([
            dict(chain_id=key, order_ids=orders, edge_quality_mean=1.,
                 node_count=len(orders), quantity_conservation=1.)
            for key, orders in [('b', (5, 6, 7)), ('a', (1, 2, 3, 4)), ('missing', (8,))]
        ]),
    )
    lifecycle = pd.DataFrame(dict(order_id=range(1, 9),
        visible_has_add=[True, True, True, False, True, True, True, True]))
    params = ScoreParameters(theta_wall_seconds=1., theta_events=10.)
    marketability = {order: 1. for order in range(1, 9)}
    expected_b = sat(2, c=params.theta_chain_length) * sat(3., c=params.c_price)
    expected_a = sat(3, c=params.theta_chain_length) * ((1. / 3) * sat(4., c=params.c_price))
    assert public_escalation_scores(artifact, lifecycle, marketability, params,
        options=options()) == {'b': expected_b, 'a': expected_a, 'missing': 0.}
    assert public_escalation_scores(artifact, lifecycle, marketability, params,
        options=options('v3')) == {'b': expected_b, 'a': 0., 'missing': 0.}


@pytest.mark.parametrize('logic', ['same_level_refresh', 'bbo_following_run'])
def test_refresh_and_bbo_follow_score_a_pure_execution_new_order(logic):
    from test_formal_scorers import _event
    from algobench.formal_engine import build_shared_artifacts
    from algobench.formal_scorers import score_same_level_refresh, score_bbo_following_run
    events = pd.DataFrame([
        _event(1, '09:29:59.970', 'order', order_id=901, qty=1000, price_tick=100, side='B', ord_type='L'),
        _event(2, '09:29:59.980', 'order', order_id=902, qty=100, price_tick=101, side='S', ord_type='L'),
        _event(10, '09:30:00.000', 'order', order_id=1, qty=100, price_tick=100, side='B', ord_type='L'),
        _event(11, '09:30:00.010', 'cancel', order_id=1, qty=100),
        _event(12, '09:30:00.020', 'order', order_id=2, qty=100, price_tick=101, side='B', ord_type='L'),
        _event(13, '09:30:00.021', 'trade', bid_id=2, ask_id=902, qty=100, price_tick=101),
    ])
    artifacts = build_shared_artifacts(events)
    lifecycle = artifacts.lifecycle.copy()
    lifecycle['visible_has_add'] = ~lifecycle.order_id.eq(2)
    lifecycle['visible_initial_quantity'] = np.where(lifecycle.order_id.eq(2), 100, 0)
    order = artifacts.order_prestate.copy()
    order['visible_has_add'] = ~order.index.to_series().eq(2)
    order['visible_initial_quantity'] = np.where(order.index==2, 100, 0)
    artifacts = replace(artifacts, lifecycle=lifecycle, order_prestate=order,
                        pair_stock_context=None, input_options=options())
    params = parameters_for_input(ScoreParameters(theta_wall_seconds=1., theta_events=100.,
        theta_marketability_ticks=1., matching='match_local_best'), logic, options())
    scorer = score_same_level_refresh if logic=='same_level_refresh' else score_bbo_following_run
    output = scorer(artifacts, params)
    assert output.scores.loc[2] > 0.
    assert not params.display_only


def test_initial_execution_and_residual_have_zero_public_passivity():
    life = pd.DataFrame(dict(order_id=[1, 2, 3], side=['B']*3, submit_price_tick=[100.]*3,
                             visible_has_add=[True, False, True], visible_initial_quantity=[40, 100, 0]))
    pre = pd.DataFrame(dict(order_id=[1, 2, 3], best_bid_tick_pre=[99.]*3,
        best_ask_tick_pre=[100., 100., 101.], visible_display_best_bid_tick_pre=[100.]*3,
        visible_display_best_ask_tick_pre=[102.]*3)).set_index('order_id')
    current = display_marketability(life, pre, 1., 1., options=options())
    historical = display_marketability(life, pre, 1., 1., options=options('v3'))
    assert current[0] == current[1] == 1.
    assert historical[0] < 1.
    assert current[2] == np.exp(-1.)


@pytest.mark.parametrize('profile', ['target_repair_own', 'target_repair_opp'])
def test_public_px_target_repair_scores_pure_order_with_existing_distance_kernel(profile):
    from test_formal_response_actions import inputs, KWARGS
    from algobench.formal_response_templates import build_response_action_table, _profile_strength
    lifecycle, pre, edges = inputs(3)
    lifecycle['ord_type'] = 'L'
    lifecycle['side'] = edges['side'] = 'B'
    lifecycle['visible_has_add'] = [True, True, False]
    lifecycle['visible_initial_quantity'] = [0, 0, 100]
    actions = build_response_action_table(lifecycle, pre, edges, **KWARGS, input_options=options())
    arrays = actions.action_arrays
    position = np.flatnonzero(arrays[6] & (arrays[1]==lifecycle.order_id.iloc[2]))[0]
    action = SimpleNamespace(action_kind='replace', new_is_market=bool(arrays[13][position]),
        side='B', old_effective_price=arrays[10][position], new_effective_price=arrays[11][position])
    old, new = action.old_effective_price, action.new_effective_price
    event = SimpleNamespace(prestate=dict(best_bid_tick_pre=old,best_ask_tick_pre=old),
                            poststate=dict(best_bid_tick_pre=new,best_ask_tick_pre=new))
    strength = _profile_strength(profile, None, event, action, {})
    assert strength.observed and strength.value > 0.
    action.new_is_market = True
    assert not _profile_strength(profile, None, event, action, {}).observed


def test_registration_preserves_history_and_versions_root_and_propagated_columns():
    from algobench.sse_visible_v3 import registration_rows
    inventory = pd.DataFrame([dict(column=name+'__side_buy', logical_factor=logical,
        recommended_class=3, single_value_construction='test') for name, logical in
        [('f40_iceberg_c', 'f40'), ('f104_purpose_c', 'f104'), ('f03_curg_hybrid_c', 'f03')]])
    old = registration_rows(inventory, public_definition='v3')
    new = registration_rows(inventory)
    for before, after in zip(old, new):
        if before['logical_factor'] == 'f03':
            assert before == after
        else:
            assert before['registration_identity'].startswith('sse-visible-v3:')
            assert after['registration_identity'].startswith('sse-public-v4:')
