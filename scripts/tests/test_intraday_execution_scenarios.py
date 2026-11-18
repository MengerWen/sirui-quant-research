from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _bootstrap

from algobench.ml.baseline_fill_rules import BUY_FEE, SECOND
from intraday_execution_scenarios import COLUMNS, Target, normalize, replay
from run_intraday_execution_pilot import freeze


DAY = '2025-02-10'
START = 34500 * SECOND


def sample(depth=100, trade_price=10, offer=10.02):
    raw = pd.DataFrame([
        ('000001', pd.Timestamp(DAY) + pd.Timedelta(START + t * SECOND, unit='ns'),
         10, depth, offer, depth, 10.01, 1000 + 500*i, (1000 + 500*i)*trade_price)
        for i, t in enumerate((-3, 0, 3, 6, 9, 12))
    ], columns=COLUMNS)
    return normalize(DAY, '000001', raw)


def order(key, side=1, shares=200, inventory=0, halted=False):
    return Target(key, side, START, START + 12 * SECOND, shares, 10, inventory, halted)


def test_opposite_twap_consumes_visible_depth_once_and_shares_participation():
    rows, fills = replay(sample(), [order('a'), order('b')], participation=.1, delay=SECOND)
    take = [r for r in rows if r['scenario'] == 'opposite_twap']
    assert sum(r['filled_shares'] for r in take) == 100
    assert sum(r['remaining_shares'] for r in take) == 300
    assert all(r['f3_f4_twap'] == pytest.approx(10.02) for r in take)
    assert sum(r['fee'] for r in take) == pytest.approx(100 * 10.02 * BUY_FEE)
    actual = pd.DataFrame(fills)
    assert actual.groupby(['scenario', 'clock_ns']).shares.sum().max() <= 50
    assert actual.clock_ns.min() >= START + SECOND
    assert actual.clock_ns.max() < START + 12 * SECOND


def test_vwap_has_no_prearrival_volume_and_queue_uses_only_posted_slice():
    rows, fills = replay(sample(), [order('a'), order('b')], participation=.1, delay=SECOND)
    actual = pd.DataFrame(fills)
    for scenario in ('interval_vwap', 'own_queue_twap'):
        events = actual.loc[actual.scenario.eq(scenario)]
        assert events.clock_ns.min() == START + 6*SECOND
        assert events.shares.sum() == 100
        assert events.price.eq(10).all()
    assert sum(r['quoted_spread_cost'] for r in rows if r['scenario']=='own_queue_twap') == pytest.approx(-1)


def test_sellable_inventory_is_shared_and_buys_do_not_replenish_it():
    rows, _ = replay(sample(trade_price=10.02),
                     [order('buy'), order('sell-a', -1, inventory=30), order('sell-b', -1, inventory=30)],
                     participation=.5, delay=SECOND)
    for _, group in pd.DataFrame(rows).groupby('scenario'):
        sells = group.loc[group.side.lt(0)]
        assert sells.filled_shares.sum() <= 30
        assert sells.remaining_shares.sum() >= 370


def test_all_fixed_orders_remain_with_no_counterparty_or_confirmed_halt():
    rows, fills = replay(sample(offer=0), [order('no-ask'), order('halt', halted=True)],
                         participation=.5, delay=SECOND)
    assert not fills
    assert len(rows) == 6
    assert {r['unfilled_reason'] for r in rows} == {'halted', 'no_counterparty'}
    assert all(r['cancelled_shares'] == r['target_shares'] for r in rows)


def test_freezes_top_five_percent_before_using_execution_prices():
    codes = [f'{i:06d}' for i in range(40)]
    signs = pd.DataFrame([(DAY, horizon, code, score, 1., 99., 1., 100.)
                          for horizon in ('morning', 'close') for score, code in enumerate(codes)],
                         columns=['date', 'horizon', 'code', 'score', 'long_entry_fraction',
                                  'long_entry_price', 'long_exit_fraction', 'long_exit_price'])
    reference = pd.DataFrame({'prev_close': 10.}, index=codes)
    frozen = freeze(signs, reference, DAY)
    assert {code for code, _, _ in frozen} == set(codes[-2:])
    for (_, _, nominal), legs in frozen.items():
        assert [target.shares for target, _ in legs] == [nominal // 10] * 2
