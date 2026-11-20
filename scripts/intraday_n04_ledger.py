"""Self-financing stock and cash journal for N04's legacy-window probe."""
from collections import defaultdict
from dataclasses import dataclass, field
from heapq import merge
from math import floor, isfinite

import numpy as np

from algobench.ml.baseline_base_position import market_value, target_units
from algobench.ml.baseline_fill_rules import BUY_FEE, SELL_FEE
from intraday_execution_scenarios import MAX_GAP, Target, _quote, _released, tape_buckets


CAPITAL = 100_000_000.
OPEN = (9 * 60 + 30) * 60 * 10**9
TOLERANCE = 1e-6


@dataclass
class Order:
    index: int
    reason: str
    side: int
    planned: int
    reference: float
    budget: float = 0.
    score: float | None = None
    oid: int = 0
    admitted: int = 0
    remaining: int = 0
    funds: float = 0.
    fees_held: float = 0.
    observed: int = 0
    counterparty: int = 0
    market_cap_seen: int = 0
    cash_clip: int = 0
    shares: int = 0
    amount: float = 0.
    fee: float = 0.


class Ledger:
    def __init__(self, codes, name, stock_pct, *, passive=False):
        self.codes = codes
        self.name = name
        self.stock_pct = stock_pct
        self.passive = passive
        self.cash = CAPITAL
        self.reserved = 0.
        self.fees_held = 0.
        self.fees = 0.
        self.old = np.zeros(len(codes))
        self.locked = self.old.copy()
        self.old_held = self.old.copy()
        self.factor = np.ones(len(codes))
        self.active_carry = self.old.copy()
        self.passive_carry = self.old.copy()
        self.orders = []
        self.events = []
        self.oid = 0
        self.sequence = 0

    @property
    def free(self):
        return max(0., self.cash - self.reserved - self.fees_held)

    def record(self, clock, event, i=None, *, order=None, **fields):
        self.sequence += 1
        stock = {} if i is None else dict(code=self.codes[i], old_after=self.old[i],
                                         locked_after=self.locked[i], sell_held_after=self.old_held[i])
        self.events.append(dict(account=self.name, date=self.date, sequence=self.sequence,
                                clock_ns=clock, event=event, order_id=order.oid if order else None,
                                cash_after=self.cash, reserved_after=self.reserved,
                                fee_held_after=self.fees_held, available_after=self.free,
                                **stock, **fields))

    def start(self, day):
        self.date = day.date
        self.events.clear()
        self.orders.clear()
        ratio = day.factors / self.factor
        for i in np.flatnonzero((ratio != 1.) & ((self.old + self.locked) != 0)):
            d_old = self.old[i] * (ratio[i] - 1.)
            d_locked = self.locked[i] * (ratio[i] - 1.)
            self.old[i] += d_old
            self.locked[i] += d_locked
            self.active_carry[i] *= ratio[i]
            self.passive_carry[i] *= ratio[i]
            self.record(OPEN, 'corporate_action', i, delta_old=d_old, delta_locked=d_locked,
                        factor_ratio=ratio[i])
        self.factor = day.factors.copy()
        for i in np.flatnonzero(self.locked):
            quantity = self.locked[i]
            self.old[i] += quantity
            self.locked[i] = 0.
            self.record(OPEN, 'unlock', i, delta_old=quantity, delta_locked=-quantity)
        for i in day.retired:
            if self.old[i]:
                quantity = self.old[i]
                self.old[i] = self.active_carry[i] = self.passive_carry[i] = 0.
                self.record(OPEN, 'retire', i, delta_old=-quantity)
        self.open_mark = self.cash + market_value(self.old / self.factor, day.opening)

    def submit(self, order, clock):
        self.oid += 1
        order.oid = self.oid
        i = order.index
        self.orders.append(order)
        if order.side == 1:
            gross = min(order.budget, self.free) / (1 + BUY_FEE)
            order.admitted = min(order.planned, floor(gross / order.reference + 1e-10))
            if order.admitted:
                order.funds = gross
                order.fees_held = gross * BUY_FEE
            self.reserved += order.funds
            self.fees_held += order.fees_held
        else:
            order.admitted = min(order.planned, floor(self.old[i] - self.old_held[i] + 1e-8))
            self.old_held[i] += order.admitted
        order.remaining = order.admitted
        order.clock = clock
        self.record(clock, 'submit', i, order=order, reserve_delta=order.funds,
                    fee_hold_delta=order.fees_held, sell_hold_delta=order.admitted if order.side < 0 else 0,
                    order_cash_after=order.funds, order_fee_hold_after=order.fees_held,
                    planned_shares=order.planned, admitted_shares=order.admitted,
                    planned_budget=order.budget, order_remaining_after=order.remaining)

    def fill(self, order, clock, price, opportunity, **fields):
        if opportunity <= 0:
            return 0
        i = order.index
        quantity = opportunity
        if order.side == 1:
            cash_cap = floor(order.funds / price + 1e-9)
            order.cash_clip = max(order.cash_clip, max(0, quantity - cash_cap))
            quantity = min(quantity, cash_cap)
        if not quantity:
            return 0
        amount = price * quantity
        fee = amount * (BUY_FEE if order.side == 1 else SELL_FEE)
        cash_delta = -order.side * amount - fee
        reserve_delta = fee_hold_delta = d_old = d_locked = 0.
        if order.side == 1:
            reserve_delta, fee_hold_delta = -amount, -fee
            self.reserved -= amount
            self.fees_held -= fee
            order.funds -= amount
            order.fees_held -= fee
            d_locked = quantity
            self.locked[i] += quantity
        else:
            d_old = -quantity
            self.old[i] -= quantity
            self.old_held[i] -= quantity
        self.cash += cash_delta
        self.fees += fee
        order.shares += quantity
        order.amount += amount
        order.fee += fee
        order.remaining -= quantity
        self.record(clock, 'fill', i, order=order, shares=quantity, price=price, amount=amount, fee=fee,
                    cash_delta=cash_delta, reserve_delta=reserve_delta, fee_hold_delta=fee_hold_delta,
                    delta_old=d_old, delta_locked=d_locked, sell_hold_delta=d_old,
                    order_cash_after=order.funds, order_fee_hold_after=order.fees_held,
                    order_remaining_after=order.remaining, **fields)
        return quantity

    def cancel(self, order, clock):
        i = order.index
        d_held = -order.remaining if order.side < 0 else 0
        self.reserved -= order.funds
        self.fees_held -= order.fees_held
        self.old_held[i] += d_held
        self.record(clock, 'release', i, order=order, reserve_delta=-order.funds,
                    fee_hold_delta=-order.fees_held, sell_hold_delta=d_held, cancelled_shares=order.remaining,
                    order_cash_after=0., order_fee_hold_after=0., order_remaining_after=0)
        order.funds = order.fees_held = 0.
        order.end = clock

    def rebalance(self, day, target):
        holding = self.old + self.locked - self.active_carry - self.passive_carry
        mark = day.opening / self.factor
        executable = day.executable & (mark > 0)
        gap = target - holding
        for side in (-1, 1):
            indices = np.flatnonzero((gap * side >= 1 - 1e-8) & executable)
            # Freeze pro-rata cash on buy side after opening sales have booked.
            nominal = float(np.sum(gap[indices] * side * mark[indices]))
            scale = min(1., self.free / (nominal * (1 + BUY_FEE))) if side > 0 and nominal else 1.
            for i in indices:
                reference = mark[i]
                planned = floor(abs(gap[i]) + 1e-8)
                budget = planned * reference * (1 + BUY_FEE) * scale if side == 1 else 0.
                order = Order(i, 'base', side, planned, reference, budget)
                self.submit(order, OPEN)
                self.fill(order, OPEN, reference, order.remaining, price_evidence='l1_open_proxy')
                self.cancel(order, OPEN)

    def buy_orders(self, candidates, prices, reason, start):
        budget = self.free / len(candidates) if candidates else 0.
        self.record(start, 'decision', round=reason, round_budget=budget * len(candidates),
                    candidates=len(candidates))
        return [Order(i, reason, 1, floor(budget / ((1 + BUY_FEE) * prices[i])),
                      prices[i], budget, score) for i, score in candidates]

    def order_rows(self):
        for o in self.orders:
            rest = o.admitted - o.shares
            market_gap = None if o.reason == 'base' else rest
            reason = None
            if o.planned > o.shares:
                if rest == 0:
                    reason = 'cash' if o.side == 1 else 'old_stock'
                elif not o.observed:
                    reason = 'missing_snapshots'
                elif not o.counterparty:
                    reason = 'missing_counterparty'
                elif o.cash_clip:
                    reason = 'cash_and_market' if rest > o.cash_clip else 'cash_at_quote'
                else:
                    reason = 'depth_participation_or_timing'
            yield dict(account=self.name, date=self.date, code=self.codes[o.index], order_id=o.oid,
                       reason=o.reason, start_ns=o.clock, end_ns=o.end, side=o.side, score=o.score,
                       reference=o.reference, planned=o.planned, planned_yuan=o.planned * o.reference,
                       budget=o.budget, admitted=o.admitted, shares=o.shares,
                       amount=o.amount, fee=o.fee, unfilled=o.planned - o.shares,
                       cash_shortfall=o.planned - o.admitted if o.side == 1 else 0,
                       cash_clip_max=o.cash_clip, old_shortfall=o.planned - o.admitted if o.side < 0 else 0,
                       admitted_unfilled=market_gap, unfilled_reason=reason, observed=o.observed,
                       counterparty=o.counterparty, market_cap_seen=o.market_cap_seen)


def liquidity(quotes, index):
    tape = tape_buckets(quotes)
    for row in quotes.itertuples(index=False):
        yield row.clock, index, row, tape.get(row.clock, (row.clock, 0, None))


def execute(book, orders, market, window, scenario, participation, delay):
    """Interleave stock ticks, charging a shared tape allowance once per stock/timestamp."""
    start, end = window
    by_stock = defaultdict(list)
    for order in orders:
        book.submit(order, start)
        by_stock[order.index].append(order)
    tapes = [liquidity(market[i], i) for i in by_stock if i in market]
    targets = {o.oid: Target(str(o.oid), o.side, start, end, o.admitted, o.reference, o.admitted)
               for o in orders}
    touches = {}
    previous = {}
    for clock, i, row, (left, volume, vwap) in merge(*tapes, key=lambda entry: entry[:2]):
        if not start + delay <= clock < end:
            continue
        tape_budget = floor(volume * participation)
        for side in (-1, 1):
            price, displayed = _quote(row, -side)
            old_price, old_shown, available = touches.get((i, side), (None, 0, 0))
            if old_price == price and clock - previous.get(i, -MAX_GAP) <= MAX_GAP:
                available = min(displayed, available + max(0, displayed - old_shown))
            else:
                available = displayed
            touches[i, side] = price, displayed, available
        previous[i] = clock
        for order in by_stock[i]:
            price, displayed, depth = touches[i, order.side]
            order.observed += 1
            order.counterparty += int(price is not None)
            if price is None:
                continue
            if scenario == 'opposite_twap':
                top = min(depth, tape_budget)
                available = max(0, _released(targets[order.oid], clock, start + delay) - order.shares)
            else:
                price = vwap
                top = tape_budget if left >= start + delay and vwap is not None else 0
                available = order.remaining
            order.market_cap_seen += top
            opportunity = min(top, order.remaining, available)
            filled = book.fill(order, clock, price, opportunity, price_evidence=scenario,
                               bucket_volume=volume, tape_limit=floor(volume * participation),
                               volume_left_before=tape_budget, depth_left_before=depth,
                               displayed=displayed, released_available=available,
                               cash_shares_before=floor(order.funds / price + 1e-9)
                               if opportunity and order.side > 0 else None,
                               old_reserved_before=order.remaining if order.side < 0 else None)
            tape_budget -= filled
            if scenario == 'opposite_twap':
                touches[i, order.side] = price, displayed, depth - filled
    for order in orders:
        book.cancel(order, end)


def base_target(book, day, carry_target):
    if day.weights is None:
        target = carry_target * day.factors
        target[day.retired] = 0.
        return target
    held = book.open_mark - book.cash
    allocation = held if carry_target is not None else CAPITAL * book.stock_pct
    if carry_target is not None:
        # Keep uninvested target capital from suspended/deferred buys in the stock sleeve.
        gap = np.maximum(carry_target * day.factors - book.old, 0.)
        marked = np.isfinite(day.opening) & (day.opening > 0)
        allocation += float(gap[marked] @ (day.opening[marked] / day.factors[marked]))
    allocation = min(book.open_mark, allocation)
    if allocation <= TOLERANCE:
        return np.zeros_like(book.old)
    economic = target_units(day.weights, day.reference, day.opening, allocation)
    return np.floor(economic * day.factors + 1e-8)


def closing_positions(book, day, paired):
    """A row for every held stock, current member or stock with an order."""
    plan = defaultdict(lambda: np.zeros(8))
    for o in book.orders:
        if o.reason == 'base':
            continue
        offset = 0 if o.side == 1 else 4
        plan[o.index][offset:offset + 4] += [o.planned, o.planned * o.reference, o.shares, o.amount]
    holdings = book.old + book.locked
    mask = day.members | (holdings != 0)
    mask[list(plan)] = True
    idx = np.flatnonzero(mask)
    p = np.array([plan[i] for i in idx]).reshape((-1, 8))
    qty = np.array([paired.get(i, (0, 0.))[0] for i in idx])
    yuan = np.array([paired.get(i, (0, 0.))[1] for i in idx])
    close_prices = day.closing[idx] / day.factors[idx]
    return dict(account=np.repeat(book.name, len(idx)), date=np.repeat(day.date, len(idx)),
                code=np.asarray(book.codes)[idx], member=day.members[idx], old=book.old[idx],
                locked=book.locked[idx], close=close_prices,
                plan_buy_shares=p[:, 0], plan_buy_yuan=p[:, 1], buy_shares=p[:, 2], buy_yuan=p[:, 3],
                plan_sell_shares=p[:, 4], plan_sell_yuan=p[:, 5], sell_shares=p[:, 6], sell_yuan=p[:, 7],
                round_trip_shares=qty, round_trip_yuan=yuan, buy_plan_gap_yuan=p[:, 1] - yuan,
                active_carry=book.active_carry[idx], passive_carry=book.passive_carry[idx],
                active_carry_yuan=np.where(book.active_carry[idx] != 0, book.active_carry[idx] * close_prices, 0.),
                passive_carry_yuan=np.where(book.passive_carry[idx] != 0, book.passive_carry[idx] * close_prices, 0.))
