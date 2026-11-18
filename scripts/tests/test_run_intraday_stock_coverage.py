import numpy as np
import pytest

import _bootstrap
from algobench.ml.baseline_fill_rules import BUY_FEE
from baseline_base_evaluation import BaseDay, PriceDay
from run_intraday_stock_coverage import ANCHOR, aggregate_stock, stock_rows


def test_cash_buys_and_old_shares_stay_independent_on_rebalance():
    size = 20
    opening = np.full(size, 20.)
    factors = np.full(size, 2.)
    day = PriceDay('2024-09-02', 1, 'oof', opening, opening, factors,
                   np.ones(size, dtype=bool), np.ones(size, dtype=bool), np.array([], dtype=int))
    previous = np.full(size, .001)
    previous[0] = 0.
    current = np.full(size, .002)
    current[1] = .0005
    books = {w: [BaseDay(previous, previous, 1.), BaseDay(current, current, 1.)] for w in ('index', 'equal')}
    frame, totals, pools = stock_rows(day, books, 1, np.array([f'{i:06}' for i in range(size)]),
                                     np.arange(size) < 10, 'morning', 'combined', -np.arange(size))
    assert frame.code.tolist() == ['000000', '000001', '000002']
    assert frame.index_held_shares.tolist() == pytest.approx([400_000, 100_000, 400_000])
    assert frame.index_old_shares.tolist() == pytest.approx([0, 100_000, 200_000])
    assert frame.index_round_trip_q15_yuan.tolist() == pytest.approx([0, 1_000_000, 2_000_000])
    assert frame.loc[0, 'buy_plan_q5_shares'] == pytest.approx(ANCHOR / (1 + BUY_FEE) / 10)
    assert frame.actual_cash_spent_yuan.isna().all()
    result = aggregate_stock(frame, totals, pools)
    q15 = next(row for row in result if row['scope'] == 'all' and row['weight'] == 'index' and row['q'] == 15)
    assert q15['selected_count'] == 3
    assert q15['old_stock_count'] == 2
    assert q15['round_trip_upper_yuan'] == pytest.approx(3_000_000)
    assert q15['planned_cash_budget_yuan'] == pytest.approx(ANCHOR)


def test_first_day_has_planned_buy_and_no_old_inventory():
    day = PriceDay('2024-07-01', 0, 'oof', np.array([10.]), np.array([10.]), np.ones(1),
                   np.ones(1, dtype=bool), np.ones(1, dtype=bool), np.array([], dtype=int))
    base = BaseDay(np.array([.1]), np.zeros(1), 1.)
    frame, _, _ = stock_rows(day, {'index': [base], 'equal': [base]}, 0, np.array(['600000']),
                             np.ones(1, dtype=bool), 'morning', 'separate', np.array([.04]))
    assert frame.loc[0, 'buy_plan_q5_yuan'] == pytest.approx(ANCHOR / (1 + BUY_FEE))
    assert frame.loc[0, 'index_held_shares'] > 0
    assert frame.loc[0, 'index_old_shares'] == frame.loc[0, 'index_round_trip_q5_yuan'] == 0
