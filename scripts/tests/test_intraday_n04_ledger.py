from types import SimpleNamespace

import _bootstrap
import numpy as np
import pandas as pd
import pytest

from intraday_execution_scenarios import SECOND
from intraday_n04_ledger import CAPITAL, Ledger, Order, execute
from run_intraday_n04_ledger import strategy_day
from baseline_fill_replay import WINDOW_CLOCKS


def session(date='2025-02-10', factor=1.):
    return SimpleNamespace(date=date, factors=np.array([factor]), retired=np.array([], dtype=int),
                           opening=np.array([10.]), closing=np.array([10.]))


def snapshots(*windows):
    rows = []
    for start, end in windows:
        for clock in range(start - SECOND, end, 3 * SECOND):
            total = len(rows) * 10_000
            rows.append(dict(clock=clock, bid_price_1=10., bid_qty_1=1000.,
                             ask_price_1=10., ask_qty_1=1000., last_price=10.,
                             total_volume=total, total_turnover=10. * total))
    return pd.DataFrame(rows)


def test_sale_arrival_funds_the_second_round_and_cannot_reuse_old_shares():
    book = Ledger(['000001'], '50-opposite_twap', .5)
    book.old[0] = 15
    book.cash = 200.
    day = session()
    book.start(day)
    quotes = {0: snapshots(*WINDOW_CLOCKS.values())}
    paired, carry = strategy_day(book, day, quotes, ([(0, .9)], [(0, .8)]), [10.], None, 'opposite_twap')
    morning, restore, close = book.orders
    assert morning.shares == 19
    assert restore.shares == 15
    assert restore.planned - restore.admitted == 4
    assert close.budget == pytest.approx(200 - morning.amount - morning.fee + restore.amount - restore.fee)
    assert close.shares == 15
    assert paired[0] == (15, 150.)
    assert book.old[0] == 0
    assert book.locked[0] == 34
    assert set(carry) == {(0, 'passive_exit', 4, 10.), (0, 'active_exit', 15, 10.)}
    next_day = session('2025-02-11', factor=2.)
    book.start(next_day)
    assert book.old[0] == 68
    assert book.active_carry[0] == 30
    assert book.passive_carry[0] == 8
    assert book.locked[0] == 0


def test_open_orders_reserve_cash_and_old_inventory_before_fills():
    book = Ledger(['000001'], '50-opposite_twap', .5)
    book.cash = 100.
    book.old[0] = 7
    book.start(session())
    buy = Order(0, 'buy', 1, 10, 10., 100.)
    sell = Order(0, 'sell', -1, 7, 10.)
    repeated = Order(0, 'sell', -1, 7, 10.)
    start = WINDOW_CLOCKS['entry'][0]
    book.submit(buy, start)
    book.submit(sell, start)
    book.submit(repeated, start)
    assert book.free == pytest.approx(0)
    assert book.fees_held > 0
    assert buy.admitted == 9
    assert book.old_held[0] == 7
    assert repeated.admitted == 0
    assert book.fill(buy, start + SECOND, 25., 9) == 3
    assert buy.cash_clip == 6
    assert book.fill(sell, start + SECOND, 10., 2) == 2
    assert book.free == pytest.approx(2 * 10 * (1 - .00059))
    assert book.old[0] == 5
    assert book.locked[0] == 3
    for order in (buy, sell, repeated):
        book.cancel(order, start + 2 * SECOND)
    assert book.free == pytest.approx(book.cash)
    assert book.old_held[0] == 0


@pytest.mark.parametrize('scenario', ['opposite_twap', 'interval_vwap'])
def test_two_sell_orders_share_volume_and_missing_data_keeps_a_zero_fill_order(scenario):
    book = Ledger(['000001', '000002'], 'test', .5)
    book.old[:] = 10_000
    day = SimpleNamespace(date='2025-02-10', factors=np.ones(2), retired=[], opening=np.ones(2))
    book.start(day)
    clock = WINDOW_CLOCKS['entry'][0]
    orders = [Order(0, 'passive_exit', -1, 5_000, 10.), Order(0, 'active_exit', -1, 5_000, 10.),
              Order(1, 'passive_exit', -1, 5_000, 10.)]
    quotes = snapshots((clock, clock + 13 * SECOND))
    execute(book, orders, {0: quotes}, (clock, clock + 13 * SECOND), scenario, .1, SECOND)
    trades = pd.DataFrame([e for e in book.events if e['event'] == 'fill'])
    assert (trades.groupby('clock_ns').shares.sum() <= 1000).all()
    assert orders[0].shares > 0
    assert list(book.order_rows())[-1]['unfilled_reason'] == 'missing_snapshots'
    assert book.cash > CAPITAL


@pytest.mark.parametrize('scenario', ['opposite_twap', 'interval_vwap'])
def test_same_fixed_orders_match_r02_when_account_limits_do_not_bind(scenario):
    from intraday_execution_scenarios import Target, replay

    book = Ledger(['000001'], 'test', .5)
    book.old[0] = 10_000
    book.start(session())
    window = WINDOW_CLOCKS['entry']
    quotes = snapshots(window)
    buy = Order(0, 'buy', 1, 60, 10., 60 * 10. * 1.00009)
    sell = Order(0, 'sell', -1, 60, 10.)
    execute(book, [buy, sell], {0: quotes}, window, scenario, .1, SECOND)
    old_orders = [Target(str(order.oid), order.side, *window, order.planned, 10., 10_000)
                  for order in [buy, sell]]
    _, expected = replay(quotes, old_orders, participation=.1, delay=SECOND)
    expected = [(int(row['order_id']), row['clock_ns'], row['shares'], row['price'])
                for row in expected if row['scenario'] == scenario]
    actual = [(row['order_id'], row['clock_ns'], row['shares'], row['price'])
              for row in book.events if row['event'] == 'fill']
    assert actual == expected
