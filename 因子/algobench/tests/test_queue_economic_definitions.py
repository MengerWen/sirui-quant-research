from types import SimpleNamespace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.formal_impacts import (
    QUEUE_HISTORICAL, _queue_dilution, _queue_dilution_arrays,
    build_market_impacts, queue_evidence,
)
from algobench.formal_definition_versions import column_definition
from algobench.formal_parameter_contracts import PARAMETER_CONTRACTS
from algobench.depth_match_registry import depth_match_contract
from test_formal_impacts import _transition_prestate


@pytest.mark.parametrize('initial,displayed,expected', [(100,False,0.),(40,True,60/260),(0,True,100/300)])
def test_queue_uses_only_displayed_residual_in_array_scalar_and_liquidity(initial, displayed, expected):
    frame = _transition_prestate()
    oid = int(frame.action_order_id.iloc[0])
    plan = SimpleNamespace(orders={oid:SimpleNamespace(initial_quantity=initial)},
        classifications={oid:SimpleNamespace(has_visible_add=displayed)})
    projected = queue_evidence(frame, plan)
    assert _queue_dilution_arrays(projected)[1][0] == expected
    assert _queue_dilution(projected.iloc[0])[1] == expected
    historical = _queue_dilution_arrays(projected, queue_definition=QUEUE_HISTORICAL)[1][0]
    assert historical == 100/300
    impacts = build_market_impacts(frame, replay_plan=plan)
    liquidity = build_market_impacts(frame, replay_plan=plan, liquidity_only=True)
    expected_liquidity = impacts[['queue_dilution_strength','aggressive_trade_pressure_strength',
        'own_bbo_retreat_strength','spread_widening_strength']].max(axis=1).to_numpy()
    np.testing.assert_array_equal(liquidity.liquidity_shock_strength, expected_liquidity)
    assert impacts.queue_dilution_strength.iloc[0] == expected


def test_public_residual_does_not_read_native_evidence():
    frame = _transition_prestate().assign(visible_initial_quantity=100., visible_has_add=False,
        queue_initial_quantity=-999., queue_has_add=True)
    assert not _queue_dilution_arrays(frame, public_order_behavior=True)[1].any()
    assert _queue_dilution(frame.iloc[0], public_order_behavior=True) == ('',0.)


def test_registration_and_p03_have_new_scientific_identity():
    assert column_definition('f43_qdformal_c__side_buy') == 'resting-residual-queue-v2'
    assert column_definition('f43_qd_eventmatch_c__side_buy') is None
    assert column_definition('f43_qdformal_eventmatch_c__side_buy') is None
    assert column_definition('f66_algo_ofi8_align_eventmatch_c__side_buy') is None
    assert column_definition('f110_taker_buy_pressure__side_sell') is None
    assert column_definition('f135_algo_max_runup_strength__side_buy') == 'resting-residual-queue-v2'
    assert column_definition('f54_algo_union_strength__side_buy') == 'resting-residual-queue-v2'
    assert depth_match_contract()['denominator'] == 'v6_executed_or_displayed_orders'
    assert depth_match_contract(historical=True)['denominator'] == 'all_valid_deduplicated_new_orders'
    assert PARAMETER_CONTRACTS['p03_depletion_scale']['observation'].endswith('residual_shock_recovery_v3')


def test_queue_registration_covers_the_independent_w7_scope_exactly():
    path = Path(__file__).resolve().parents[3]/'reports/2026-10/2026-10-21-sse-visible-v3-substitution-acceptance-r2-evidence/queue-impact-column-comparisons.csv'
    frame = pd.read_csv(path)
    expected = set(frame.loc[frame.bitwise_changed_stock_days>0,'column'])
    actual = {column for column in frame.column if column_definition(column)=='resting-residual-queue-v2'}
    assert len(expected)==144
    assert actual==expected
