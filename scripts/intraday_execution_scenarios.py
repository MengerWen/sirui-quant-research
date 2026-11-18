"""Fixed-order execution on official L2 snapshots."""
from dataclasses import dataclass
from math import floor, isfinite

import numpy as np
import pandas as pd

from algobench.ml.baseline_fill_rules import BUY_FEE, SELL_FEE, SECOND, QuoteSide
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_quotes import SNAPSHOT_COLUMNS, normalize_quotes


COLUMNS = (*SNAPSHOT_COLUMNS, 'total_volume', 'total_turnover')
SCENARIOS = ('opposite_twap', 'interval_vwap', 'own_queue_twap')
MAX_GAP = 9 * SECOND
SLICE = 3 * SECOND


@dataclass(frozen=True)
class Target:
    order_id: str
    side: int
    start: int
    end: int
    shares: int
    reference: float
    sellable: int
    halted: bool = False


def normalize(day, code, raw):
    if raw.empty:
        return pd.DataFrame(columns=[*COLUMNS, 'clock'])
    quotes = normalize_quotes(raw, day=day, codes=[code])
    counters = raw[['source_event_time', 'total_volume', 'total_turnover']].copy()
    counters['source_event_time'] = pd.to_datetime(counters.source_event_time, format='mixed')
    fields = list(COLUMNS[-2:])
    counters[fields] = counters[fields].apply(pd.to_numeric, errors='raise')
    quotes = quotes.merge(counters.drop_duplicates(), on='source_event_time', validate='one_to_one')
    quotes['clock'] = quotes.source_event_time.astype('datetime64[ns]').astype('int64') - pd.Timestamp(day).value
    return quotes


def reference_prices(quotes, target):
    times = quotes.clock.to_numpy(dtype='int64')
    i = times.searchsorted(target.start, side='right') - 1
    j = times.searchsorted(target.end, side='left') - 1
    arrival = end = None
    if i >= 0 and target.start - times[i] <= MAX_GAP:
        q = quotes.iloc[i]
        if 0 < q.bid_price_1 <= q.ask_price_1 and q.bid_qty_1 > 0 and q.ask_qty_1 > 0:
            arrival = (q.bid_price_1 + q.ask_price_1) / 2
    if j >= 0 and target.end - times[j] <= MAX_GAP and quotes.iloc[j].last_price > 0:
        end = float(quotes.iloc[j].last_price)
    use = (times >= target.start - SLICE) & (times < target.end)
    side = 'ask' if target.side > 0 else 'bid'
    legacy = QuoteSide(times[use], quotes[f'{side}_price_1'][use],
                       quotes[f'{side}_qty_1'][use], target.end)
    duration, price = legacy.measure(target.start, target.end)
    return arrival, end, duration / (target.end - target.start), price or None


def tape_buckets(quotes):
    result = {}
    previous = None
    for row in quotes.itertuples(index=False):
        if previous is not None and row.clock - previous.clock <= MAX_GAP:
            volume = row.total_volume - previous.total_volume
            amount = row.total_turnover - previous.total_turnover
            if (isfinite(volume) and isfinite(amount) and volume >= 0 and amount >= 0
                    and volume == floor(volume) and (volume == 0) == (amount == 0)):
                price = amount / volume if volume else None
                # Reject unit errors and discontinuities in the cumulative counters.
                marks = (previous.last_price, row.last_price)
                if price is None or (all(isfinite(p) and p > 0 for p in marks)
                                     and min(marks) * .8 <= price <= max(marks) * 1.2):
                    result[row.clock] = (int(previous.clock), int(volume), price)
        previous = row
    return result


def _quote(row, side):
    price, shares = ((row.bid_price_1, row.bid_qty_1) if side > 0 else (row.ask_price_1, row.ask_qty_1))
    return (float(price), floor(shares)) if isfinite(price) and isfinite(shares) and price > 0 and shares > 0 else (None, 0)


def _released(target, clock, arrival):
    elapsed = min(target.end - arrival, clock + SLICE - arrival)
    return target.shares * max(0, elapsed) // (target.end - arrival)


def replay(quotes, targets, *, participation, delay):
    """Return parent rows and fills for one stock, day and independent sizing experiment."""
    targets = sorted(targets, key=lambda o: (o.start, o.order_id))
    if (not 0 < participation <= 1 or delay < 0 or len({o.order_id for o in targets}) != len(targets)
            or any(o.side not in (1, -1) or o.shares <= 0 or o.end <= o.start + delay
                   or o.sellable < 0 or not isfinite(o.reference) or o.reference <= 0 for o in targets)):
        raise ContractError('Invalid fixed order or replay parameter')
    inventory = {o.sellable for o in targets if o.side == -1}
    if len(inventory) > 1:
        raise ContractError('Sell orders on one stock-day must share the opening sellable quantity')
    opening_sellable = next(iter(inventory), 0)
    tape = tape_buckets(quotes)
    refs = {o.order_id: reference_prices(quotes, o) for o in targets}
    for target in targets:
        buckets = [(t - l, v, p) for t, (l, v, p) in tape.items() if target.start <= l < t < target.end]
        shares = sum(v for _, v, _ in buckets)
        price = sum(v * p for _, v, p in buckets if v) / shares if shares else None
        refs[target.order_id] += (sum(span for span, _, _ in buckets), shares, price)
    parents, fills = [], []
    for scenario in SCENARIOS:
        remain = {o.order_id: o.shares for o in targets}
        totals = {o.order_id: [0., 0., 0.] for o in targets}  # amount, fee, signed half-spread
        live_quotes = {o.order_id: 0 for o in targets}
        observed_quotes = {o.order_id: 0 for o in targets}
        posted = {}
        book = {side: (None, 0, 0) for side in (-1, 1)}
        sellable = opening_sellable
        previous_clock = None
        for row in quotes.itertuples(index=False):
            clock = row.clock
            active = [o for o in targets if not o.halted and o.start + delay <= clock < o.end
                      and remain[o.order_id]]
            if previous_clock is None or clock - previous_clock > MAX_GAP:
                book = {side: (None, 0, 0) for side in (-1, 1)}
                posted.clear()
            touches = {side: _quote(row, side) for side in (-1, 1)}
            for side, (price, depth) in touches.items():
                old, displayed, available = book[side]
                depth_available = min(depth, available + max(0, depth - displayed)) if old == price else depth
                book[side] = (price, depth, depth_available)
            left, volume, vwap = tape.get(clock, (clock, 0, None))
            available_tape = floor(volume * participation)
            aggressive = scenario == 'opposite_twap'
            queued = scenario == 'own_queue_twap'
            eligible_queues = {}
            for target in active:
                key = target.order_id
                touch = -target.side if aggressive else target.side
                price, displayed, available = book[touch]
                has_counterparty = touches[-target.side][0] is not None
                live_quotes[key] += int(has_counterparty)
                observed_quotes[key] += 1
                size = remain[key]
                if aggressive or queued:
                    released = _released(target, clock, target.start + delay)
                    size = max(0, released - (target.shares - size))
                if target.side < 0:
                    size = min(size, sellable)
                if aggressive:
                    size = min(size, available)
                elif queued:
                    old_price, ahead, ready = posted.get(touch, (None, 0, 0))
                    bid, ask = touches[1][0], touches[-1][0]
                    eligible = (bid is not None and ask is not None and bid < ask
                                and old_price == price and vwap is not None
                                and ready <= left and target.side * (vwap - price) <= 0)
                    if touch not in eligible_queues:
                        # Without aggressor flags all compatible bucket volume is optimistic.
                        cleared = min(ahead, volume) if eligible else 0
                        eligible_queues[touch] = max(0, volume - cleared) if eligible else 0
                        posted[touch] = (price, ahead - cleared if old_price == price else displayed,
                                         ready if old_price == price else clock)
                    size = min(size, eligible_queues[touch])
                    # Orders cannot receive fills on volume from before their arrival or first release.
                    if left < target.start + delay:
                        size = 0
                    else:
                        size = min(size, max(0, _released(target, left, target.start + delay)
                                             - (target.shares - remain[key])))
                else:
                    price = vwap
                    if left < target.start + delay:
                        size = 0
                if not has_counterparty or price is None:
                    size = 0
                quantity = min(size, available_tape)
                if quantity <= 0:
                    continue
                amount = quantity * price
                fee = amount * (BUY_FEE if target.side > 0 else SELL_FEE)
                mid = None
                if touches[1][0] is not None and touches[-1][0] is not None:
                    mid = (touches[1][0] + touches[-1][0]) / 2
                spread = target.side * quantity * (price - mid) if mid is not None and scenario != 'interval_vwap' else None
                fills.append(dict(order_id=key, scenario=scenario, clock_ns=clock,
                                  shares=quantity, price=price, amount=amount, fee=fee,
                                  quoted_spread_cost=spread, bucket_volume=volume,
                                  visible_shares=displayed if scenario != 'interval_vwap' else None))
                remain[key] -= quantity
                available_tape -= quantity
                if aggressive:
                    book[touch] = (price, displayed, available - quantity)
                if queued:
                    eligible_queues[touch] -= quantity
                if target.side < 0:
                    sellable -= quantity
                totals[key][0] += amount
                totals[key][1] += fee
                totals[key][2] += spread or 0.
            # If no own-side order remains live, the next order joins the back again.
            for side in posted.keys() - {o.side for o in active if remain[o.order_id]}:
                del posted[side]
            previous_clock = clock
        for target in targets:
            key = target.order_id
            rest = remain[key]
            filled = target.shares - rest
            arrival, mark, legacy_fraction, legacy_price, tape_ns, market_shares, market_vwap = refs[key]
            amount, fee, spread = totals[key]
            reason = None
            if rest:
                if target.halted:
                    reason = 'halted'
                elif target.side < 0 and sellable == 0:
                    reason = 'sellable_inventory'
                elif not observed_quotes[key]:
                    reason = 'no_snapshot_after_arrival'
                elif not live_quotes[key]:
                    reason = 'no_counterparty'
                else:
                    reason = {'opposite_twap': 'depth_participation_or_latency',
                              'interval_vwap': 'eligible_tape_participation_or_latency',
                              'own_queue_twap': 'queue_participation_or_latency'}[scenario]
            parents.append(dict(order_id=key, scenario=scenario, side=target.side,
                                start_ns=target.start, end_ns=target.end, delay_ns=delay,
                                target_shares=target.shares, target_amount=target.shares * target.reference,
                                opening_sellable=opening_sellable, filled_shares=filled,
                                remaining_shares=rest, cancelled_shares=rest,
                                fill_price=amount / filled if filled else None, fill_amount=amount,
                                fee=fee, quoted_spread_cost=spread,
                                arrival_mid=arrival, end_mark=mark, unfilled_reason=reason,
                                market_observed_shares=market_shares, tape_covered_ns=tape_ns,
                                market_observed_vwap=market_vwap,
                                f3_f4_fraction=legacy_fraction, f3_f4_twap=legacy_price,
                                valid_counterparty_quotes=live_quotes[key]))
    return parents, fills
