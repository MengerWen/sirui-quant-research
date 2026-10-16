from dataclasses import replace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '因子/algobench/src'))
from algobench.sse_original_order_rules import Observation, RuleContext, feasible_set
from algobench.visible_order_predicates import (
    Truth, decide, marketable, price_comparison as price, types_in, native_truth, truth_conflicts,
)


def feasible(**changes):
    c = RuleContext('2026-06-30', 'XSHE', 'chinext', True,
        opposite_best=1000, own_best=999, daily_lower=800, daily_upper=1200)
    return feasible_set(Observation('B', 200, (1000,), last_level_exhausted=True), replace(c, **changes))


def test_three_values_and_correlated_boolean_conditions():
    f = feasible()
    assert decide(marketable('B', 1000), f) == Truth.TRUE
    assert decide(types_in('own_best'), f) == Truth.FALSE
    assert decide(types_in('L'), f) == Truth.UNKNOWN
    assert decide(types_in('L') & price('lt', 1000), f) == Truth.FALSE
    assert decide(types_in('L') & price('eq', 1010), f) == Truth.UNKNOWN
    # A joint expression can be certain even when its separate atoms are not.
    assert decide(~types_in('L') | (price('lt', 1010) | price('ge', 1010)), f) == Truth.TRUE


def test_internal_price_partition_is_checked_not_just_extreme_endpoints():
    f = replace(feasible(), types=('L',), limit_lower=1000, limit_upper=1020)
    assert decide(price('lt', 1010) | price('gt', 1010), f) == Truth.UNKNOWN
    assert decide(price('le', 1020), f) == Truth.TRUE
    assert decide(price('lt', 1000), f) == Truth.FALSE


def test_market_protection_cannot_satisfy_a_limit_price_comparison():
    f = replace(feasible(), types=('five_ioc',), limit_lower=None, limit_upper=None,
                protection_lower=1000, protection_upper=1200)
    assert decide(price('ge', 1000), f) == Truth.UNKNOWN
    assert decide(types_in('L') & price('ge', 1000), f) == Truth.FALSE
    assert decide(marketable('B', 1000), f) == Truth.TRUE


def test_sell_direction_and_quantity_identification():
    c = RuleContext('2026-06-30', 'XSHE', 'chinext', True,
        opposite_best=1000, own_best=1001, daily_lower=800, daily_upper=1200)
    f = feasible_set(Observation('S', 150100, (1000,), last_level_exhausted=True), c)
    assert decide(types_in('L'), f) == Truth.TRUE
    assert decide(marketable('S', 1000), f) == Truth.TRUE
    assert decide(price('gt', 1000), f) == Truth.FALSE


def test_boolean_kernel_matches_exhaustive_integer_prices():
    f = replace(feasible(), types=('L',), limit_lower=995, limit_upper=1020)
    predicates = [price(op, t) for op in ('lt', 'le', 'eq', 'ge', 'gt') for t in (990, 995, 1000, 1020, 1025)]
    predicates += [price('lt', 1000) | price('gt', 1000), price('ge', 1000) & price('le', 1010)]
    for p in predicates:
        outcomes = {p.evaluate('L', x) for x in range(995, 1021)}
        expected = next(iter(outcomes)) if len(outcomes) == 1 else Truth.UNKNOWN
        assert decide(p, f) == expected


def test_unbounded_interval_and_invalid_operation():
    f = replace(feasible(), types=('L',), limit_lower=1000, limit_upper=None)
    assert decide(price('lt', 2000), f) == Truth.UNKNOWN
    assert decide(price('ge', 1000), f) == Truth.TRUE
    with pytest.raises(ValueError, match='Boolean'):
        price('distance', 1000)


def test_native_type_category_and_fail_closed_truth_audit():
    p = marketable('B', 1000)
    assert native_truth(p, 'M', None) == Truth.TRUE
    assert truth_conflicts(Truth.TRUE, native_truth(p, 'L', 1000)) is False
    assert truth_conflicts(Truth.FALSE, Truth.TRUE) is True
    with pytest.raises(ValueError, match='determinate truth'):
        truth_conflicts(Truth.TRUE, Truth.UNKNOWN)
