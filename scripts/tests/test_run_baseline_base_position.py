import numpy as np
import pytest

import _bootstrap
from algobench.ml.baseline_fill_rules import DECISION, MINUTE
from algobench.ml.contracts import ContractError
from baseline_base_evaluation import (
    CONFIGURATIONS, Configuration, ExecutionDay, PriceDay, base_path, evaluate, select_market,
    summarize, verify_rows,
)
from baseline_base_sources import schedule_inputs
from run_baseline_base_position import configurations, logical_digest, verified_payload


def test_schedule_respects_actual_delay_and_end():
    dates, _, _, plan, pending = schedule_inputs()
    assert len(dates) == 566
    assert len(CONFIGURATIONS) == len({c.key for c in CONFIGURATIONS}) == 64
    assert (plan[0]['snapshot_date'], plan[0]['execution_date']) == ('2024-06-28', '2024-07-01')
    assert (plan[-1]['snapshot_date'], plan[-1]['execution_date']) == ('2026-09-30', '2026-10-08')
    assert all(r['snapshot_date'] <= r['query_date'] < r['execution_date'] for r in plan)
    assert all(e <= r['execution_date'] for r in plan for e in r['covered_events'])
    assert pending == ['2026-10-12', '2026-10-19']


def test_combined_uses_raw_scores_and_same_market_ties_expand_once():
    scores = [1., .5, 2., 2.]
    eligible = np.array([True, True, True, True])
    sh = np.array([True, True, False, False])
    combined = select_market(scores, eligible, sh, .01, side='long', sorting='combined')
    separate = select_market(scores, eligible, sh, .01, side='long', sorting='separate')
    assert combined.tolist() == [2, 3]
    assert separate.tolist() == [0, 2, 3]


def test_carry_marks_through_split_across_segment_and_ends_before_future_exit():
    base_ns = 1_720_000_000_000_000_000
    stamps = [base_ns + i * 1440 * MINUTE for i in range(4)]
    prices = [10., 9.8, 10.1, 10.2]
    labels = ('oof', 'oof', 'test_seen', 'test_unseen')
    weights = np.array([1., 0.])
    days = [
        PriceDay(str(i), stamp, stage, np.array([10., 20.]), np.array([price, 20.]),
                 np.array([1. if i < 2 else 2., 1.]), np.array([True, True]),
                 np.array([True, True]), np.array([], int),
                 weights if i == 0 else None, np.array([10., 20.]) if i == 0 else None)
        for i, (stamp, price, stage) in enumerate(zip(stamps, prices, labels, strict=True))
    ]
    # Long enters on day 1 and can exit only after the evaluation ends.
    # A current score on day 3 is blocked by F2d. A missing score on day 2
    # leaves its existing exposure to move with the day 2 mark.
    far_exit = stamps[-1] + 1500 * MINUTE
    executions = [
        ExecutionDay(np.array([1. if i != 2 else np.nan, 9.]), np.array([True, True]),
                     {'long': np.array([1., 1.])}, {'long': np.array([10., 20.])},
                     {'long': np.ones(2)}, {'long': np.array([10.1, 20.])},
                     {(0, 'long'): ((far_exit, 1., 100.),)} if i == 1 else {},
                     stamp + DECISION + 40 * MINUTE)
        for i, stamp in enumerate(stamps)
    ]
    config = Configuration('index', 'combined', 'morning', 'L', 20)
    base = base_path(days, config.weight, 1000.)
    rows = evaluate(config, days, base, executions, np.array([True, False]), 1000.)
    assert [r['filled'] for r in rows] == [0, 1, 0, 0]
    assert [r['addition'] for r in rows] == pytest.approx([0., -2., 1., 2.])
    assert [r['pnl'] for r in rows] == pytest.approx([0., -2., 3., 1.])
    assert [r['days'] for r in summarize(rows, 1000.)] == [2, 1, 1]
    verify_rows(rows, [d.date for d in days], config, 1000.)
    with pytest.raises(ContractError, match='Incomplete'):
        verify_rows(rows[1:], [d.date for d in days], config, 1000.)


def test_corrupted_checkpoint_is_rejected():
    value = {'rows': [{'base': 100, 'addition': -2, 'wealth': 98}]}
    checkpoint = dict(value=value, payload_sha256=logical_digest(value))
    assert verified_payload(checkpoint) == value
    value['rows'][0]['wealth'] = 97
    with pytest.raises(ContractError, match='payload hash'):
        verified_payload(checkpoint)


def test_market_ledger_attributes_trades_and_excludes_rebalance_transfers():
    stamp = 1_720_000_000_000_000_000
    market = np.array([0, 1], dtype=np.int8)
    prices = np.array([10., 20.])
    days = [
        PriceDay(str(i), stamp + i * 1440 * MINUTE, 'oof', prices, prices,
                 np.ones(2), np.ones(2, dtype=bool), np.ones(2, dtype=bool),
                 np.array([], int), weights, prices)
        for i, weights in enumerate((np.array([.4, .6]), None, np.array([.5, .5])))
    ]
    executions = [
        ExecutionDay(np.array([1., 2.]), np.array([i == 1, i == 1]),
                     {'long': np.ones(2)}, {'long': prices},
                     {'long': np.ones(2)}, {'long': np.array([11., 18.])}, {},
                     day.stamp + DECISION + 40 * MINUTE)
        for i, day in enumerate(days)
    ]
    config = Configuration('index', 'separate', 'morning', 'L', 20)
    base = base_path(days, 'index', 100., market=market)
    assert base[0].initial == (40., 60.)
    np.testing.assert_allclose(base[2].units, [5., 2.5])
    assert base[2].markets == pytest.approx([40., 60.])
    rows = evaluate(config, days, base, executions, market == 0, 100.)
    assert rows[1]['markets'][1] == pytest.approx([.4, -.6])
    assert rows[2]['markets'][1] == pytest.approx([.4, -.6])
    assert rows[1]['markets'][2] == [1, 1]
    for row in rows:
        assert sum(row['markets'][0]) == pytest.approx(row['base'])
        assert sum(row['markets'][1]) == pytest.approx(row['addition'])


@pytest.mark.parametrize('fraction', [.1, .2, .3])
def test_trade_statistics_use_executed_notionals_and_net_cash(fraction):
    stamp = 1_720_000_000_000_000_000
    market = np.array([0, 1], dtype=np.int8)
    prices = np.array([10., 20.])
    days = [PriceDay(str(i), stamp + i * 1440 * MINUTE, 'oof', prices, prices,
                     np.ones(2), np.ones(2, bool), np.ones(2, bool), np.array([], int),
                     np.array([.4, .6]) if i == 0 else None, prices if i == 0 else None)
            for i in range(2)]
    executions = [ExecutionDay(np.array([1., 2.]), np.ones(2, bool),
                    {'long': np.ones(2)}, {'long': prices}, {'long': np.ones(2)},
                    {'long': np.array([11., 18.])}, {}, day.stamp + DECISION + 40 * MINUTE)
                  for day in days]
    rates = (.9e-4, 5.9e-4)
    books = base_path(days, 'index', 100., market=market, fee_rates=rates)
    config = Configuration('index', 'separate', 'morning', 'L', 20, fraction)
    rows = evaluate(config, days, books, executions, market == 0, 100., fee_rates=rates)
    assert rows[0]['filled'] == 0
    np.testing.assert_allclose(rows[1]['trading'],
                               np.array([[4., .4, .002956], [6., -.6, .003726]]) * (fraction / .1))
    assert rows[1]['addition'] == pytest.approx(-.206682 * (fraction / .1))
    assert sum(rows[1]['markets'][0]) == pytest.approx(rows[1]['base'])
    assert sum(rows[1]['markets'][1]) == pytest.approx(rows[1]['addition'])
    assert rows[0]['base'] == pytest.approx(99.991)
    verify_rows(rows, [d.date for d in days], config, 100.)


def test_fraction_grid_and_inventory_cap():
    grid = configurations({'trade_fractions': [.1, .2, .3]})
    assert len(grid) == len({c.key for c in grid}) == 192
    assert tuple(grid[:64]) == CONFIGURATIONS
    with pytest.raises(ContractError, match='fraction'):
        configurations({'trade_fractions': [.1, .1]})
    from algobench.ml.baseline_base_position import OverlayBook
    quantities = []
    for fraction in (.1, .2, .3):
        book = OverlayBook(1)
        book.units[:] = 10
        book.open(np.array([10.]), np.array([10.]), np.array([True]))
        quantities.append(book.enter(0, 1, 100 * fraction, 1., 1.))
    assert quantities == [10., 10., 10.]


def test_short_leg_audit_preserves_entry_denominator_and_delayed_buy_fee():
    stamp = 1_720_000_000_000_000_000
    day_ns = 1440 * MINUTE
    prices = np.array([10., 10.])
    shanghai = np.array([True, False])
    days = [
        PriceDay(str(i), stamp + i * day_ns, 'oof', prices, prices, np.ones(2),
                 np.ones(2, bool), np.ones(2, bool), np.array([], int),
                 np.array([.5, .5]) if i == 0 else None, prices if i == 0 else None)
        for i in range(3)
    ]
    rates = (.9e-4, 5.9e-4)
    base = base_path(days, 'equal', 100., market=(~shanghai).astype(np.int8), fee_rates=rates)
    exits = ((stamp + day_ns + DECISION + 40 * MINUTE, .5, 9.),
             (stamp + 2 * day_ns + DECISION - MINUTE, .5, 8.))
    execution = [
        ExecutionDay(np.array([1., 2.]), np.ones(2, bool), {'short': np.array([.5, 0.])},
                     {'short': prices}, {'short': np.zeros(2)}, {'short': prices},
                     {(0, 'short'): exits} if i == 1 else {},
                     day.stamp + DECISION + 40 * MINUTE)
        for i, day in enumerate(days)
    ]
    audit = []
    config = Configuration('equal', 'separate', 'morning', 'S', 5)
    rows = evaluate(config, days, base, execution, shanghai, 100., fee_rates=rates, entry_audit=audit)
    batch = next(order for order in audit if order.date == '1' and order.side == 'short' and order.index == 0)
    assert batch.planned == pytest.approx(base[1].budget[0])
    assert batch.entered == pytest.approx(.5 * batch.planned)
    assert batch.closed_entry == pytest.approx(batch.entered)
    assert batch.delayed_entry == pytest.approx(.5 * batch.entered)
    assert batch.closed_gross == pytest.approx(.15 * batch.entered)
    assert batch.sell_fees == pytest.approx(rates[1] * batch.entered)
    assert batch.buy_fees == pytest.approx(rates[0] * .85 * batch.entered)
    assert rows[1]['trading'][0] == pytest.approx(
        [batch.entered, batch.closed_gross, batch.buy_fees + batch.sell_fees])
