from dataclasses import replace
import pytest
from algobench.sse_original_order_rules import RuleContext, Observation, price_bounds, feasible_set, half_up_ratio


def context(**changes):
    return replace(RuleContext('2024-01-02','XSHG','main',True,opposite_best=250,
                               own_best=249,previous_close=250,daily_lower=225,daily_upper=275),**changes)


def test_absolute_price_bounds_keep_exchange_specific_gateway_constraint():
    from algobench.sse_original_order_rules import absolute_price_bounds
    assert absolute_price_bounds('XSHG')==(1,999999)
    assert absolute_price_bounds('XSHG',225,275)==(225,275)
    assert absolute_price_bounds('XSHE')==(1,None)


def test_cage_board_floor_and_half_up():
    assert price_bounds(context(),'B') == (225,260)
    assert price_bounds(context(board='star'),'B') == (225,255)
    assert half_up_ratio(1025,102) == 1046
    assert price_bounds(context(market='XSHE',board='chinext'),'B') == (225,260)


def test_auction_order_keeps_its_daily_price_range():
    assert price_bounds(context(continuous=False),'B') == (225,275)
    f=feasible_set(Observation('B',100,(270,),last_level_exhausted=False),context(continuous=False))
    assert f.types == ('L',) and f.limit_upper == 275


def test_six_level_sweep_identifies_sse_limit_but_szse_ioc_remains():
    o=Observation('B',600,(250,251,252,253,254,255),last_level_exhausted=True)
    assert feasible_set(o,context()).types == ('L',)
    assert 'all_ioc' in feasible_set(o,context(market='XSHE')).types


def test_price_bound_proves_inability_to_reach_next_level():
    f=feasible_set(Observation('B',100,(250,),last_level_exhausted=True),context(),261)
    assert (f.limit_lower,f.limit_upper) == (250,260)
    assert f.cannot_reach_next_level is True
    assert f.quantity_by_type['five_ioc'] == (100,1000000)


def test_market_protection_is_not_limited_by_limit_cage():
    f=feasible_set(Observation('B',100,(265,),last_level_exhausted=True),context())
    assert 'L' not in f.types and f.protection_lower == 265 and f.protection_upper == 275


def test_visible_residual_preserves_proofs_and_quantity():
    f=feasible_set(Observation('B',100,(250,),100,255,True,
                              proof_price=255,proof_type='L',proof_qty=200),context())
    assert f.types == ('L',) and (f.limit_lower,f.limit_upper) == (255,255)
    assert f.quantity_by_type == {'L':(200,200)}


def test_star_quantity_minimum_and_per_type_cap():
    f=feasible_set(Observation('B',200,(250,),last_level_exhausted=True,episode_complete=False),context(board='star'))
    assert f.quantity_by_type['L'] == (200,100000)
    assert f.quantity_by_type['five_ioc'] == (200,50000)


def test_rule_identity_rejects_unverified_future_dates():
    with pytest.raises(ValueError,match='outside verified'):
        context(date='2026-07-06')


def test_main_no_band_auction_and_star_risk_warning_exemption():
    c=context(continuous=False,daily_lower=None,daily_upper=None,daily_band_known_absent=True)
    assert price_bounds(c,'B') == (125,2250)
    assert price_bounds(replace(c,auction_phase='halt',latest_trade=300),'S') == (270,330)
    o=Observation('B',200,(250,),last_level_exhausted=True)
    assert feasible_set(o,context(risk_warning_or_delisting=True)).types == ('L',)
    assert 'five_ioc' in feasible_set(o,context(board='star',risk_warning_or_delisting=True)).types


def test_rare_depth_proves_ioc_and_limit_component_has_exact_filled_quantity():
    f=feasible_set(Observation('B',37,(250,),last_level_exhausted=True),context())
    assert f.types == ('five_ioc',) and f.quantity_by_type['five_ioc'][0]==100
    f=feasible_set(Observation('B',100,(250,),last_level_exhausted=True),context())
    assert f.quantity_by_type['L']==(100,100) and f.quantity_by_type['five_ioc']==(100,1000000)


def test_star_quantity_between_market_and_limit_caps_identifies_limit():
    f=feasible_set(Observation('B',200,(250,),74800,250,True,proof_qty=75000),context(board='star'))
    assert f.types==('L',) and f.proof_qty==75000


def test_no_opposite_quote_excludes_opposite_best_residual():
    f=feasible_set(Observation('B',0,(),100,249),context(opposite_best=None))
    assert 'opposite_best' not in f.types and 'own_best' in f.types
