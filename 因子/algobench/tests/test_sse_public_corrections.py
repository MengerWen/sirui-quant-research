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
