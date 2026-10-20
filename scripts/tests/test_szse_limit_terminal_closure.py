from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_visible_tables import DAY, frames
from test_szse_replay_book import normalized
from test_native_replay_migration import numeric_kernel
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate
from algobench.replay_options import ReplayOptions, validate_replay_plan
from algobench.szse_replay import ReplayPlan

CONTRACT = 'szse-limit-terminal-price-v1'


def terminal_limit(side='B', next_price=10.01, kind='L'):
    source = frames([
        (1, 1, 'S', 100, 10., 'L', '09:24:00'),
        (2, 2, 'S', 100, next_price, 'L', '09:24:00'),
        (3, 10, 'B', 200, 10., kind, '09:34:59.990')],
        [(4, 10, 1, 100, 10., 'N', '09:34:59.990')])
    if side == 'S':
        source[0].loc[:, 'side'] = ['B', 'B', 'S']
        source[0].loc[:, 'price'] = [10., 20.-next_price, 10.]
        source[1].loc[:, ['bid_id', 'ask_id']] = [[1, 10]]
    return source


@pytest.mark.parametrize('side', ['B', 'S'])
@pytest.mark.parametrize('empty_opposite', [False, True])
def test_limit_price_certifies_terminal_matching_completion(side, empty_opposite):
    source = terminal_limit(side)
    if empty_opposite:
        source = (source[0].loc[source[0].order_id.ne(2)].copy(), *source[1:])
        source[0].loc[source[0].order_id.eq(10), 'seq'] = 2
        source[1].loc[:, 'seq'] = 3
    plan = ReplayPlan.from_tables(*source, day=DAY, terminal_closure=CONTRACT)
    row = plan.classifications[10]
    assert not row.terminal_incomplete
    assert row.has_visible_add and row.published_remainder == 100 and row.visible_quantity == 200
    assert plan.terminal_price_proofs[10]['contract'] == CONTRACT
    validate_replay_plan(ReplayOptions.corrected(), plan)
    with pytest.raises(ValueError, match='closure.*contract'):
        validate_replay_plan(ReplayOptions('szse-matching-episodes-v4', True), plan)


@pytest.mark.parametrize('next_price', [10., 9.99])
def test_executable_opposite_liquidity_leaves_terminal_unclosed(next_price):
    plan = ReplayPlan.from_tables(*terminal_limit(next_price=next_price), day=DAY, terminal_closure=CONTRACT)
    assert plan.classifications[10].terminal_incomplete and not plan.terminal_price_proofs
    with pytest.raises(ValueError, match='closure'):
        validate_replay_plan(ReplayOptions.corrected(), plan)


def test_market_terminal_requires_independent_closure():
    plan = ReplayPlan.from_tables(*terminal_limit(kind='M'), day=DAY, terminal_closure=CONTRACT)
    assert plan.classifications[10].terminal_incomplete and not plan.terminal_price_proofs
    with pytest.raises(ValueError, match='closure'):
        validate_replay_plan(ReplayOptions.corrected(), plan)


def test_noncontiguous_limit_block_cannot_use_price_proof():
    source = terminal_limit()
    source[1].loc[:, 'seq'] = 5
    plan = ReplayPlan.from_tables(*source, day=DAY, terminal_closure=CONTRACT)
    assert plan.classifications[10].terminal_incomplete and not plan.terminal_price_proofs
    with pytest.raises(ValueError, match='noncontiguous'):
        validate_replay_plan(ReplayOptions.corrected(), plan)


@pytest.mark.parametrize('accelerated', [False, True])
def test_public_prestate_publishes_price_closed_limit_residual(numeric_kernel, accelerated):
    source = terminal_limit()
    windows = split_event_windows(canonicalize_event_block(normalized(source)))
    result = build_event_prestate(windows, accelerated=accelerated, _capture_post=True)
    assert result.attrs['replay_options']['version'] == 'szse-matching-episodes-v5'
    post = result.attrs['szse_post_state_frame'].frame.iloc[-1]
    assert post.best_bid_tick_pre == 100000
    assert post.best_bid_qty_pre == 100
    assert result.attrs['szse_closure_diagnostics']['terminal_price_closed'] == 1


def test_explicit_v4_preserves_its_terminal_contract():
    plan = ReplayPlan.from_tables(*terminal_limit(), day=DAY)
    assert plan.classifications[10].terminal_incomplete
    with pytest.raises(ValueError, match='closure'):
        validate_replay_plan(ReplayOptions('szse-matching-episodes-v4', True), plan)
