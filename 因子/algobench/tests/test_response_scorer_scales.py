from types import SimpleNamespace

import pytest

from algobench.formal_engine import ScoreParameters
from algobench.formal_factor_input import FactorInputOptions
from algobench import formal_scorers as scorers
from algobench.formal_response_templates import (
    THETA_MARKETABILITY_TICKS, THETA_PRICE_TICKS, build_response_action_table,
)
from test_formal_response_actions import inputs, same


@pytest.mark.parametrize('public', [False, True])
def test_response_scorer_uses_scales_from_its_input_contract(monkeypatch, public):
    lifecycle, prestate, edges = inputs(3)
    lifecycle['ord_type'] = 'L'
    lifecycle['side'] = 'B'
    lifecycle['effective_price_tick_pre'] = [9900., 10000., 10100.]
    prestate['best_ask_tick_pre'] = 10300.
    prestate['best_bid_tick_pre'] = 9800.
    edges['side'] = 'B'
    edges['directed_price_change_ticks'] = 0.
    if public:
        lifecycle['visible_has_add'] = True
        lifecycle['visible_initial_quantity'] = 0
    options = FactorInputOptions(public_order_behavior=public)
    params = ScoreParameters(registered_logic=next(k for k, v in scorers.RESPONSE_TEMPLATE_BY_LOGIC.items()
        if v.factor_id == 'f44_deplete_eventmatch_c'),
        theta_price=3., theta_marketability_ticks=7.,
        theta_wall_seconds=.347, theta_events=13.2, theta_qty=.2)
    artifacts = SimpleNamespace(lifecycle=lifecycle, order_prestate=prestate,
        event_prestate=None, input_options=options,
        quote_tick_metadata=SimpleNamespace(raw_units_per_tick=100., metadata_hash='quote'))
    expected = build_response_action_table(lifecycle, prestate, edges,
        theta_wall_seconds=params.theta_wall_seconds, theta_events=params.theta_events,
        theta_qty=params.theta_qty, encoded_only=True, input_options=options,
        theta_price_ticks=params.theta_price if public else THETA_PRICE_TICKS,
        theta_marketability_ticks=params.theta_marketability_ticks if public else THETA_MARKETABILITY_TICKS,
        raw_units_per_tick=100. if public else 1.)
    monkeypatch.setattr(scorers, 'build_response_event_table', lambda *a, **k: None)
    monkeypatch.setattr(scorers, '_collect_local_best_pair_edges', lambda *a, **k: edges)
    captured = []

    class ActionBoundary(Exception):
        pass

    def capture(*args, **kwargs):
        captured.append(build_response_action_table(*args, **kwargs))
        raise ActionBoundary

    monkeypatch.setattr(scorers, 'build_response_action_table', capture)
    with pytest.raises(ActionBoundary):
        scorers.score_response_template(artifacts, params)
    same(captured[0], expected)
