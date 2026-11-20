"""Read persisted N04 tables and independently reconcile orders, inventory and cash."""
from collections import Counter

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from algobench.ml.baseline_fill_rules import BUY_FEE, SELL_FEE

TOLERANCE = 2e-6
ACCOUNT_KEY = ['account', 'date']
POSITION_KEY = [*ACCOUNT_KEY, 'code']
ORDER_KEY = ['account', 'order_id']
CAPITAL = 100_000_000.


def near(actual, expected):
    np.testing.assert_allclose(actual, expected, atol=TOLERANCE, rtol=0, equal_nan=False)


def check(condition, message):
    if not bool(condition):
        raise ValueError(message)


def verify(paths):
    events = pd.read_parquet(paths['events'])
    orders = pd.read_parquet(paths['orders'])
    daily = pd.read_parquet(paths['daily'])
    check(not orders.duplicated(ORDER_KEY).any(), 'Duplicate order IDs')
    check(not daily.duplicated(ACCOUNT_KEY).any(), 'Duplicate account dates')
    check((orders.planned >= orders.admitted).all() and (orders.admitted >= orders.shares).all(),
          'Order sizing or overfill')
    check((orders.unfilled == orders.planned - orders.shares).all() and
          (orders.planned - orders.admitted == orders.cash_shortfall + orders.old_shortfall).all(),
          'Order share shortfall')
    events.sort_values(['account', 'sequence'], inplace=True)
    grouped = events.groupby('account', sort=False)
    check(grouped.clock_ns.size().sum() == len(events)
          and (events.sequence == grouped.cumcount() + 1).all(), 'Broken journal sequence')
    timeline = pd.to_datetime(events.date).astype('datetime64[ns]').astype('int64') + events.clock_ns
    check(timeline.groupby(events.account).diff().dropna().ge(0).all(), 'Journal time went backwards')
    for delta, after, initial in [('cash_delta', 'cash_after', CAPITAL),
                                  ('reserve_delta', 'reserved_after', 0.),
                                  ('fee_hold_delta', 'fee_held_after', 0.)]:
        near(events[delta].fillna(0).groupby(events.account).cumsum() + initial, events[after])
    near(events.available_after, events.cash_after - events.reserved_after - events.fee_held_after)
    check((events[['cash_after', 'reserved_after', 'fee_held_after']] >= -TOLERANCE).all().all(),
          'Cash or cash hold went negative')
    decisions = events.loc[events.event.eq('decision')]
    near(decisions.round_budget, decisions.available_after)
    stocks = events.dropna(subset=['code']).copy()
    for delta, after in [('delta_old', 'old_after'), ('delta_locked', 'locked_after'),
                         ('sell_hold_delta', 'sell_held_after')]:
        near(stocks[delta].fillna(0).groupby([stocks.account, stocks.code]).cumsum(), stocks[after])
    check((stocks.old_after + TOLERANCE >= stocks.sell_held_after).all()
          and (stocks[['old_after', 'locked_after', 'sell_held_after']] >= -TOLERANCE).all().all(),
          'Locked shares or outstanding sell reservation')
    unlock = stocks.loc[stocks.event.eq('unlock')]
    near(unlock.delta_locked, -unlock.delta_old)
    near(unlock.locked_after, 0.)
    fills = events.loc[events.event.eq('fill')].merge(
        orders[ORDER_KEY + ['side', 'reason', 'reference', 'start_ns', 'end_ns']],
        on=ORDER_KEY, how='left', validate='many_to_one')
    check(fills.side.notna().all(), 'Fill without matching order')
    near(fills.amount, fills.shares * fills.price)
    near(fills.fee, fills.amount * np.where(fills.side.eq(1), BUY_FEE, SELL_FEE))
    near(fills.cash_delta, -fills.side * fills.amount - fills.fee)
    near(fills.delta_locked, fills.shares.where(fills.side.eq(1), 0))
    near(fills.delta_old, -fills.shares.where(fills.side.eq(-1), 0))
    totals = fills.groupby(ORDER_KEY)[['shares', 'amount', 'fee']].sum()
    order_index = orders.set_index(ORDER_KEY).index
    near(totals.reindex(order_index, fill_value=0), orders[['shares', 'amount', 'fee']])
    submits = events.loc[events.event.eq('submit')].set_index(ORDER_KEY).reindex(order_index)
    releases = events.loc[events.event.eq('release')].set_index(ORDER_KEY).reindex(order_index)
    near(submits.planned_shares, orders.planned)
    near(submits.admitted_shares, orders.admitted)
    near(releases.cancelled_shares, orders.admitted - orders.shares)
    near(releases.order_cash_after, 0.)
    near(releases.order_fee_hold_after, 0.)
    l2 = fills.loc[fills.reason.ne('base')]
    check((l2.clock_ns >= l2.start_ns + 10**9).all() and (l2.clock_ns < l2.end_ns).all(),
          'L2 fill outside order window')
    check((l2.shares <= l2.volume_left_before).all()
          and (l2.shares <= l2.released_available).all(), 'Per-print capacity exceeded')
    aggressive = l2.loc[l2.price_evidence.eq('opposite_twap')]
    check((aggressive.shares <= aggressive.depth_left_before).all(), 'Visible depth exceeded')
    bid = l2.loc[l2.side.eq(1)]
    ask = l2.loc[l2.side.eq(-1)]
    check((bid.shares <= bid.cash_shares_before).all() and (ask.shares <= ask.old_reserved_before).all(),
          'Fill over available cash or old shares')
    tape = l2.groupby([*POSITION_KEY, 'clock_ns']).agg(shares=('shares', 'sum'), limit=('tape_limit', 'min'))
    check((tape.shares <= tape.limit).all(), 'Participation spent twice')
    last = events.groupby(ACCOUNT_KEY).tail(1).set_index(ACCOUNT_KEY)
    near(last.reserved_after, 0.)
    near(last.fee_held_after, 0.)
    last = last.cash_after.rename('event_cash').reset_index()
    daily = daily.sort_values(ACCOUNT_KEY).merge(last, how='left', on=ACCOUNT_KEY, validate='one_to_one')
    expected_cash = daily.event_cash.groupby(daily.account).ffill().fillna(CAPITAL)
    near(daily.cash, expected_cash)
    check(daily.groupby('account').date.nunique().nunique() == 1, 'Account date gap')
    near(daily.nav, daily.cash + daily.holding_value)
    fees = fills.groupby(ACCOUNT_KEY).fee.sum().reindex(daily.set_index(ACCOUNT_KEY).index, fill_value=0)
    near(daily.fee_to_date, fees.groupby(level=0).cumsum())
    positions = pq.ParquetFile(paths['positions'])
    count = Counter()
    day_rollups = []
    for group in range(positions.num_row_groups):
        frame = positions.read_row_group(group).to_pandas()
        check(not frame.duplicated(POSITION_KEY).any(), 'Duplicate stock-day')
        holding = frame.old + frame.locked
        frame['held_value'] = (holding * frame.close).where(holding.ne(0), 0.)
        check(frame.held_value.notna().all(), 'Missing close mark on held stock')
        check((frame.active_carry + frame.passive_carry <= holding + TOLERANCE).all(), 'Carry quantity')
        near(frame.buy_plan_gap_yuan, frame.plan_buy_yuan - frame.round_trip_yuan)
        count['held_without_score_rows'] += int((holding.gt(0) & frame.plan_buy_shares.eq(0)).sum())
        count['held_outside_pool_rows'] += int((holding.gt(0) & ~frame.member).sum())
        day_rollups.append(frame.groupby(ACCOUNT_KEY)[['held_value', 'old', 'locked', 'active_carry',
                                                      'passive_carry', 'round_trip_shares', 'round_trip_yuan']].sum())
    simple = pd.concat(day_rollups).groupby(level=[0, 1]).sum()
    near(daily[['holding_value', 'sellable_shares', 'locked_shares', 'active_carry_shares',
                'passive_carry_shares', 'round_trip_shares', 'round_trip_yuan']],
         simple.reindex(daily.set_index(ACCOUNT_KEY).index))
    return dict(events=len(events), orders=len(orders), fills=len(fills), market_fills=len(l2),
                account_days=len(daily), stock_days=positions.metadata.num_rows,
                no_strategy_fill_days=int(daily.strategy_fills.eq(0).sum()),
                cash_bound_orders=int((orders.cash_shortfall.gt(0) | orders.cash_clip_max.gt(0)).sum()),
                old_stock_bound_orders=int(orders.old_shortfall.gt(0).sum()),
                market_residual_orders=int(orders.admitted_unfilled.fillna(0).gt(0).sum()),
                orders_without_counterparty=int((orders.reason.ne('base') & orders.counterparty.eq(0)).sum()),
                unlock_events=len(unlock), corporate_action_events=int(events.event.eq('corporate_action').sum()),
                **count)
