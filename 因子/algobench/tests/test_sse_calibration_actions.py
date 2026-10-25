from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_factor_input import FactorInputOptions, public_response_profiles
from algobench.formal_response_engine import (
    CancelColumnarLookup, IntColumnarLookup, ResponseActionProfileSignature,
)
from algobench.formal_response_templates import (
    build_response_action_table, _build_response_action_table_reference,
)
from test_formal_bbo_matching import _fixture, _pairs, PARAMS
from test_formal_response_actions import inputs, same, KWARGS


def public_context(tick=100.):
    life = pd.DataFrame(dict(order_id=[1, 2, 3], submit_price_tick=[9900., 10100., 10100.],
                             submit_qty=[100., 50., 50.]))
    order = pd.DataFrame(dict(order_id=[2, 3], visible_has_add=[False, True],
        visible_side_sign=[1., 1.], best_bid_tick_pre=[9900., 9900.],
        best_ask_tick_pre=[10100., 10100.]))
    cancel = pd.DataFrame(dict(event_leg=['cancel'], action_order_id=[1], seq=[30], qty=[100.]))
    return SimpleNamespace(
        input_options=FactorInputOptions(public_order_behavior=True, response_variant='act'),
        quote_tick_metadata=SimpleNamespace(raw_units_per_tick=tick, metadata_hash=f'tick-{tick}'),
        lifecycle=IntColumnarLookup.from_frame(life, key_column='order_id'),
        order_prestate=IntColumnarLookup.from_frame(order, key_column='order_id'),
        cancel_prestate=CancelColumnarLookup.from_event_prestate(cancel))


@pytest.mark.parametrize('theta',[.25,7.])
def test_public_entry_marketability_and_passivity_use_distinct_runtime_sentinel(theta):
    from algobench.formal_factor_input import display_marketability
    life=pd.DataFrame(dict(order_id=[1,2,3,4],side=['B','S','B','B'],
        submit_price_tick=[9900.,10300.,9900.,9900.],
        visible_has_add=[True,True,True,False],visible_initial_quantity=[0,0,20,100]))
    pre=pd.DataFrame(dict(order_id=[1,2,3,4],best_bid_tick_pre=[9900.,10100.,9900.,9900.],
        best_ask_tick_pre=[10100.]*4)).set_index('order_id')
    actual=display_marketability(life,pre,theta,100.,options=FactorInputOptions(public_order_behavior=True))
    expected=np.asarray([np.exp(-2/theta),np.exp(-2/theta),1.,1.])
    np.testing.assert_array_equal(actual,expected)
    np.testing.assert_array_equal(1-actual,1-expected)


@pytest.mark.parametrize('tick', [25., 100.])
def test_public_action_uses_verified_quote_unit_and_runtime_scale(tick):
    context = public_context(tick)
    signature = ResponseActionProfileSignature('replacement_action_profile_v1', 2., .7, 2.,
                                               theta_marketability_ticks=7.)
    args = dict(cancel_ids=np.array([1]), cancel_sequences=np.array([30]),
        replacement_ids=np.array([2]), cancel_remaining=np.array([100.]),
        profiles=tuple(np.array([v]) for v in (.2, .9, .4)))
    actual = public_response_profiles(context, signature, **args)
    assert actual[0][0] == np.clip(1.-np.exp(-200./(tick*7.)), 0., 1.)
    context.quote_tick_metadata = None
    with pytest.raises(ValueError, match='quote'):
        public_response_profiles(context, signature, **args)


def test_public_bbo_zero_penalty_support_matches_full_actions_and_cache_switches():
    from algobench.formal_bbo_matching import BboResponseInputs
    artifact = _fixture(old_price=9900)
    artifact.input_options = public_context().input_options
    artifact.pair_stock_context = public_context()
    artifact.quote_tick_metadata = artifact.pair_stock_context.quote_tick_metadata
    pairs = _pairs(replacement_submit_qty=[50.], directed_price_change_ticks=[0.])
    shared = BboResponseInputs(artifact)
    first = None
    for theta in (7., 3., 7.):
        params = replace(PARAMS, theta_marketability_ticks=theta)
        prepared = shared.prepare_pairs(pairs, params)
        fast = shared.prepare_zero_penalty_actions(pairs, params)
        expected = shared.prepare_zero_penalty_support(prepared)
        for actual, reference in zip(fast[1], expected[1]):
            for a, b in zip(actual, reference):
                np.testing.assert_array_equal(a, b)
        value = prepared['aggressive'].copy()
        assert value[0] == np.clip(1.-np.exp(-200./(100.*theta)), 0., 1.)
        if first is None:
            first = value
        elif theta == 7.:
            np.testing.assert_array_equal(first, value)


@pytest.mark.parametrize('theta', [3., 7.])
@pytest.mark.parametrize('tick', [1., 100.])
def test_response_templates_read_marketability_scale_in_encoded_and_reference(theta, tick):
    lifecycle, pre, edges = inputs(3)
    lifecycle['ord_type'] = 'L'
    lifecycle['side'] = 'B'
    lifecycle['effective_price_tick_pre'] = [99.*tick, 100.*tick, 101.*tick]
    pre['best_ask_tick_pre'] = 103.*tick
    pre['best_bid_tick_pre'] = 98.*tick
    edges['side'] = 'B'
    edges['directed_price_change_ticks'] = 0.
    kwargs = dict(KWARGS, theta_marketability_ticks=theta, raw_units_per_tick=tick)
    actual = build_response_action_table(lifecycle, pre, edges, **kwargs)
    same(actual, _build_response_action_table_reference(lifecycle, pre, edges, **kwargs))
    active = actual.audit_columns['channel_active'][actual.action_arrays[6]]
    assert np.isclose(active[0], np.exp(-3./theta)-np.exp(-4./theta))
