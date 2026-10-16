from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'因子/algobench/src'))
from algobench.data import events_from_tables
from algobench.visible_depth_match import visible_depth_values
from test_szse_visible_tables import frames
from test_visible_candidate_policy import CONFIG, policy
from algobench.event_prestate_accel import NUMBA_EVENT_PRESTATE_AVAILABLE

pytestmark = pytest.mark.skipif(not NUMBA_EVENT_PRESTATE_AVAILABLE,
    reason='公开两档投影需要已认证的Numba回放环境')


@pytest.mark.parametrize('side', ['B', 'S'])
def test_two_public_levels_prove_reachability_without_an_original_price(side):
    buy = side == 'B'
    opposite = 'S' if buy else 'B'
    p1, p2, own = (10., 10.01, 9.99) if buy else (10., 9.99, 10.01)
    raw = frames([(1, 1, side, 500, own, 'L', '09:29:00'),
                  (2, 2, opposite, 100, p1, 'L', '09:29:00'),
                  (3, 3, opposite, 200, p2, 'L', '09:29:00'),
                  (4, 20, side, 300, p2, 'L', '09:30:00')],
                 [(5, 20 if buy else 2, 2 if buy else 20, 100, p1, 'N', '09:30:00'),
                  (6, 20 if buy else 3, 3 if buy else 20, 200, p2, 'N', '09:30:00')])
    visible, rules = policy(raw)
    events = events_from_tables(rules.replay_order(visible.order), visible.trade, visible.cancel,
        CONFIG, continuous_only=False, passthrough_vendor_side=True)
    result, diagnostics = visible_depth_values(events, visible)
    direction = 'buy' if buy else 'sell'
    assert result[f'dm09_two_level_{direction}'] == 1.
    assert result[f'dm10_excess_cancel_{direction}'] == 0.
    assert diagnostics['N'] == 1
    prior, _ = visible_depth_values(events, visible, version=1)
    assert prior[f'dm09_two_level_{direction}'] == 0.


@pytest.mark.parametrize('passive', [False, True])
def test_published_excess_requires_full_active_cancel_without_passive_execution(passive):
    orders = [(1, 1, 'B', 500, 9.99, 'L', '09:29:00'),
              (2, 2, 'S', 100, 10., 'L', '09:29:00'),
              (3, 3, 'S', 200, 10.01, 'L', '09:29:00'),
              (4, 20, 'B', 300, 10., 'L', '09:30:00')]
    trades = [(5, 20, 2, 100, 10., 'N', '09:30:00')]
    if passive:
        orders.append((6, 30, 'S', 100, 10., 'L', '09:30:00.010'))
        trades.append((7, 20, 30, 100, 10., 'N', '09:30:00.010'))
    raw = frames(orders, trades, [(8, 20, 'B', 100 if passive else 200, '09:30:00.050')])
    visible, rules = policy(raw)
    events = events_from_tables(rules.replay_order(visible.order), visible.trade, visible.cancel,
        CONFIG, continuous_only=False, passthrough_vendor_side=True)
    result, _ = visible_depth_values(events, visible)
    assert result['dm09_two_level_buy'] == 0.
    assert result['dm10_excess_cancel_buy'] == (0. if passive else 1.)
