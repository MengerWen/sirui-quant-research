"""板块数量上限必须在公共可行集内生效，端点调用方无需补过滤。"""
from dataclasses import replace
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / '因子/algobench/src'))
from algobench.sse_original_order_rules import (
    Observation, RuleContext, feasible_set, maximum_order_quantity, rule_identity,
)


def context(market='XSHE', board='chinext'):
    return RuleContext('2026-06-30', market, board, True,
        opposite_best=1000, own_best=999, daily_lower=800, daily_upper=1200)


@pytest.mark.parametrize('market,board,limit_cap,market_cap', [
    ('XSHE', 'chinext', 300000, 150000),
    ('XSHE', 'main', 1000000, 1000000),
    ('XSHG', 'main', 1000000, 1000000),
    ('XSHG', 'star', 100000, 50000),
])
def test_exchange_and_board_caps(market, board, limit_cap, market_cap):
    c = context(market, board)
    assert maximum_order_quantity(c, 'L') == limit_cap
    assert maximum_order_quantity(c, 'five_ioc') == market_cap
    o = Observation('B', 200, (1000,), last_level_exhausted=True, episode_complete=False)
    f = feasible_set(o, c)
    assert f.quantity_by_type['L'][1] == limit_cap
    assert all(hi == market_cap for kind, (_, hi) in f.quantity_by_type.items() if kind != 'L')


@pytest.mark.parametrize('side', ['B', 'S'])
def test_chinext_above_market_cap_identifies_limit(side):
    f = feasible_set(Observation(side, 150100, (1000,), last_level_exhausted=True), context())
    assert f.types == ('L',)
    assert f.quantity_by_type == {'L': (150100, 150100)}


def test_chinext_boundary_and_infeasible_quantity():
    at_market = feasible_set(Observation('B', 150000, (1000,), last_level_exhausted=True), context())
    assert 'five_ioc' in at_market.types
    at_limit = feasible_set(Observation('B', 300000, (1000,), last_level_exhausted=True), context())
    assert at_limit.types == ('L',)
    with pytest.raises(ValueError, match='empty quantity feasible set'):
        feasible_set(Observation('B', 300100, (1000,), last_level_exhausted=True), context())


def test_quantity_rule_identity_keeps_official_sse_source_binding():
    identity = rule_identity(ROOT / 'docs/sse-original-order-v2/rules-2023.json')
    assert len(identity['official_sse_text_sha256']) == 64
    assert identity['version'].endswith('-v2')
