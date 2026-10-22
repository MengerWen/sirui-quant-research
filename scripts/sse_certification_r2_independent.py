"""Independent raw-field quantity, FIFO and pre-state reference; stdlib only."""
from __future__ import annotations

from bisect import bisect_left, insort
from collections import Counter, OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

EPOCH = datetime(1970, 1, 1)


def text(value):
    return (value.decode() if isinstance(value, bytes) else str(value)).strip()


def stamp(value):
    parsed = datetime.fromisoformat(text(value))
    if parsed.tzinfo is not None:
        parsed = datetime.fromtimestamp(parsed.timestamp(), timezone.utc).replace(tzinfo=None)
        from datetime import timedelta
        parsed += timedelta(hours=8)
    elapsed = parsed - EPOCH
    return (elapsed.days*86400 + elapsed.seconds)*1_000_000_000 + elapsed.microseconds*1000


@dataclass(frozen=True, slots=True)
class Event:
    kind: str
    seq: int
    channel: int
    code: str
    ts: int
    qty: int
    price: int
    side: str
    oid: int
    bid: int
    ask: int
    order_type: str

    @property
    def continuous_clock(self):
        seconds = self.ts//1_000_000_000 % 86400
        return 34200 <= seconds <= 41400 or 46800 <= seconds < 53820

    @property
    def active_id(self):
        if self.kind == 'trade' and self.continuous_clock and self.side in ('B', 'S'):
            return self.bid if self.side == 'B' else self.ask
        return None


def canonical_raw(tables, cutoff):
    """Read original fields and remove repeated receipts of one native message."""
    found = set()
    repeated = 0
    for kind, rows in zip(('order', 'trade', 'cancel'), tables):
        for row in rows:
            ts = stamp(row['data_time'])
            if ts >= cutoff:
                continue
            side = text(row.get('side', '')).upper()
            if kind == 'order':
                side = {'1': 'B', 'BUY': 'B', '2': 'S', 'SELL': 'S'}.get(side, side)
            value = Event(kind, int(row['seq']), int(row['channel_no']), text(row['code']).split('.')[0],
                ts, int(row['qty']), round(float(row['price'])*10000) if kind != 'cancel' else 0,
                side, int(row['order_id']) if kind != 'trade' else 0,
                int(row['bid_id']) if kind == 'trade' else 0,
                int(row['ask_id']) if kind == 'trade' else 0,
                text(row.get('ord_type', '')).upper() if kind == 'order' else '')
            if value in found:
                repeated += 1
            found.add(value)
    return sorted(found, key=lambda r: (r.channel, r.seq)), repeated


@dataclass(slots=True)
class Fact:
    oid: int
    side: str
    first_seq: int
    first_ts: int
    origin: str
    visible: int = 0
    traded: int = 0
    cancelled: int = 0
    add_qty: int = 0
    add_seq: int | None = None
    add_ts: int | None = None
    price: int | None = None
    initial_qty: int = 0
    deepest: int | None = None
    last_initial_seq: int | None = None
    last_initial_ts: int | None = None
    episode_end: int | None = None
    exhausted: bool | None = None
    successor: bool = False
    before_last: tuple | None = None
    after_last: tuple | None = None

    @property
    def remaining(self):
        return self.visible-self.traded-self.cancelled

    @property
    def complete(self):
        return self.initial_qty == 0 or self.add_seq is not None or self.exhausted is False or self.successor


class ReferenceBook:
    def __init__(self, *, evidence_start, top_n=10):
        self.start = evidence_start
        self.top_n = top_n
        self.levels = {'B': {}, 'S': {}}
        self.prices = {'B': [], 'S': []}
        self.total = {'B': 0, 'S': 0}
        self.queues = {}
        self.resting = {}
        self.facts = {}
        self.pending = None
        self.previous = None
        self.rules = Counter()
        self.rule_samples = []
        self.patterns = Counter()
        self.samples = {}
        self.branches = Counter()
        self.recent = deque()
        self.recent_qty = 0
        self.last_side = ''
        self.last_direction = 0
        self.last_qty = 0

    def depth(self, side, n=10):
        values = self.prices[side][-n:][::-1] if side == 'B' else self.prices[side][:n]
        return list(values), [self.levels[side][p] for p in values]

    def bbo(self):
        bp, bq = self.depth('B', 1)
        ap, aq = self.depth('S', 1)
        return (bp[0] if bp else None, bq[0] if bq else 0,
                ap[0] if ap else None, aq[0] if aq else 0)

    def signature(self):
        result = []
        for side in ('B', 'S'):
            p, q = self.depth(side, 10)
            result.extend((tuple((p+[0]*10)[:10]), tuple((q+[0]*10)[:10])))
        return tuple(result)

    def change(self, side, price, amount):
        levels = self.levels[side]
        before = levels.get(price, 0)
        after = before+amount
        self.total[side] += amount
        if before == 0 and after != 0:
            insort(self.prices[side], price)
        if after == 0:
            levels.pop(price, None)
            index = bisect_left(self.prices[side], price)
            if index < len(self.prices[side]) and self.prices[side][index] == price:
                self.prices[side].pop(index)
        else:
            levels[price] = after

    def fact(self, oid, side, event, origin):
        if oid not in self.facts:
            self.facts[oid] = Fact(oid, side, event.seq, event.ts, origin)
        return self.facts[oid]

    def prestate(self, event):
        """Emit the actual 34-field contract for each evidence action leg."""
        while self.recent and self.recent[0][0] < event.ts-1_000_000_000:
            _, qty = self.recent.popleft()
            self.recent_qty -= qty
        bp, bq = self.depth('B', self.top_n)
        ap, aq = self.depth('S', self.top_n)
        bid, ask = bp[0] if bp else None, ap[0] if ap else None
        b1, a1 = bq[0] if bq else 0, aq[0] if aq else 0
        bd, ad = sum(bq), sum(aq)
        complete = bid is not None and ask is not None and b1+a1 > 0
        common = dict(best_bid_tick_pre=bid, best_ask_tick_pre=ask,
            best_bid_qty_pre=b1, best_ask_qty_pre=a1, bid_prices_topn_pre=bp,
            bid_qty_topn_pre=bq, ask_prices_topn_pre=ap, ask_qty_topn_pre=aq,
            bid_depth_topn_pre=bd, ask_depth_topn_pre=ad,
            bid_depth_total_pre=self.total['B'], ask_depth_total_pre=self.total['S'],
            spread_ticks_pre=ask-bid if complete else None,
            book_imbalance_pre=(bd-ad)/(bd+ad) if bd+ad else None,
            microprice_tick_pre=(ask*b1+bid*a1)/(b1+a1) if complete else None,
            last_trade_side_pre=self.last_side, last_trade_direction_pre=self.last_direction,
            last_trade_qty_pre=self.last_qty, recent_trade_count_pre=len(self.recent),
            recent_trade_qty_pre=self.recent_qty, trade_intensity_pre=float(self.recent_qty),
            pre_state_complete_pre=complete)
        if event.kind == 'order':
            actions = [('order', event.oid, event.side, (event.order_type[:1] or 'L'), event.price, True)]
        else:
            ids = [('cancel', event.oid, '')] if event.kind == 'cancel' else [('trade_bid', event.bid, 'B'), ('trade_ask', event.ask, 'S')]
            actions = []
            for leg, oid, side in ids:
                state = self.resting.get(oid)
                actions.append((leg, oid, state[0] if state else side, 'L' if state else '', state[1] if state else 0, state is not None))
        for leg, oid, side, typ, price, ref in actions:
            same = side == 'B'
            best, opp, dep, odep = (b1, a1, bd, ad) if same else (a1, b1, ad, bd) if side == 'S' else (0, 0, 0, 0)
            level = price
            if leg == 'order':
                if typ == 'U':
                    level = (bid if same else ask) or 0
                elif typ == 'M':
                    level = 0
            ahead = None
            state = self.resting.get(oid) if leg != 'order' else None
            if side in self.levels and level > 0 and not (leg == 'order' and typ == 'M') and (leg == 'order' or state):
                better = sum(q for p, q in self.levels[side].items() if p > level) if same else sum(q for p, q in self.levels[side].items() if p < level)
                queue = self.queues.get((side, level), {})
                front = self.levels[side].get(level,0) if leg == 'order' else 0
                if leg != 'order':
                    for candidate, qty in queue.items():
                        if candidate == oid:
                            break
                        front += qty
                ahead = better+front
            reference = eligible = None
            reason = 'not_applicable'
            if leg == 'order':
                eligible = oid > 0 and event.qty > 0
                if typ == 'L':
                    reference = price if price > 0 else None
                    reason = 'submit_price' if reference else 'invalid_limit_price'
                elif typ in ('M', 'U'):
                    reference = ((ask if same else bid) if typ == 'M' else (bid if same else ask))
                    reason = ('opponent_bbo' if typ == 'M' else 'same_side_bbo') if reference else ('missing_opponent_bbo' if typ == 'M' else 'missing_same_side_bbo')
                else:
                    reason = 'unsupported_ord_type'
            self.branches['action_' + leg] += 1
            if leg == 'order':
                self.branches['order_type_'+typ] += 1
                self.branches['amount_reference_'+reason] += 1
            if event.kind == 'trade':
                self.branches['sse_trade_direction_from_source'] += 1
                self.branches['sse_leg_reference_independent'] += 1
            value = dict(common, same_best_qty_pre=best, opponent_best_qty_pre=opp,
                same_depth_topn_pre=dep, opponent_depth_topn_pre=odep,
                price_level_qty_pre=self.levels.get(side, {}).get(level, 0) if level > 0 else 0,
                qty_ahead_pre=ahead, ref_complete_pre=ref,
                amount_reference_price_tick_pre=reference, amount_reference_reason_pre=reason,
                count_eligible_pre=eligible, qty_eligible_pre=eligible,
                amount_eligible_pre=bool(eligible and reference and reference > 0) if leg == 'order' else None)
            yield leg, oid, value

    def violation(self, name, event, before):
        self.rules[name] += 1
        if len(self.rule_samples) < 12:
            self.rule_samples.append(dict(rule=name, seq=event.seq, time_ns=event.ts,
                oid=event.oid, bid=event.bid, ask=event.ask, price=event.price,
                qty=event.qty, side=event.side, before_bbo=before))

    def sample(self, category, event, before, *, oid=None, after=None, **extra):
        self.patterns[category] += 1
        bucket = self.samples.setdefault(category, [])
        if len(bucket) < 2:
            bucket.append(dict(label='【事实】', seq=event.seq, time_ns=event.ts,
                order_id=event.oid if oid is None else oid, bid_id=event.bid, ask_id=event.ask,
                price=event.price, qty=event.qty, before_bbo=before, after_bbo=self.bbo() if after is None else after, **extra))

    def reduce(self, oid, qty, event, before):
        state = self.resting.get(oid)
        if state is None:
            return
        side, price, live = state
        if qty > live:
            self.violation('reduction_exceeds_remaining', event, before)
        state[2] -= qty
        self.change(side, price, -qty)
        queue=self.queues[(side,price)]
        queue[oid]=queue.get(oid,live)-qty
        if state[2] == 0:
            self.queues[(side, price)].pop(oid,None)

    def apply(self, event):
        before = self.bbo()
        active = event.active_id
        if self.pending is not None and not (active == self.pending or event.kind == 'order' and event.oid == self.pending):
            self.facts[self.pending].episode_end = event.seq
            self.facts[self.pending].successor = True
            self.pending = None
        if event.kind == 'order':
            f = self.fact(event.oid, event.side, event, 'native_add')
            residual = f.initial_qty > 0
            if residual:
                if f.exhausted is False:
                    self.violation('residual_before_level_exhaustion', event, before)
                if self.previous is None or self.previous.seq != f.last_initial_seq:
                    self.violation('residual_not_contiguous', event, before)
                if f.episode_end is not None:
                    self.violation('residual_after_episode_closed', event, before)
            if event.oid in self.resting:
                self.violation('duplicate_native_add', event, before)
            f.visible += event.qty
            f.add_qty += event.qty
            f.add_seq, f.add_ts, f.price = event.seq, event.ts, event.price
            f.episode_end = event.seq
            self.resting[event.oid] = [event.side, event.price, event.qty]
            self.change(event.side, event.price, event.qty)
            self.queues.setdefault((event.side, event.price), OrderedDict())[event.oid] = event.qty
            self.pending = None
            if residual and f.exhausted is False:
                self.sample('residual_without_exhaustion', event, before,
                    last_trade_seq=f.last_initial_seq, last_trade_bbo=f.after_last)
            if residual and (self.previous is None or self.previous.seq != f.last_initial_seq):
                self.sample('residual_nonadjacent', event, before, last_trade_seq=f.last_initial_seq)
            if residual and event.seq != f.last_initial_seq+1:
                self.patterns['residual_sequence_numeric_gap'] += 1
        elif event.kind == 'trade':
            if active is not None and active in self.resting:
                self.violation('active_already_has_add', event, before)
            for side, oid in (('B', event.bid), ('S', event.ask)):
                f = self.fact(oid, side, event, 'active_execution' if oid == active else 'unknown_passive')
                if oid == active:
                    if f.episode_end is not None:
                        self.violation('active_episode_discontinuous', event, before)
                    f.visible += event.qty
                    f.initial_qty += event.qty
                    f.deepest = event.price if f.deepest is None else (max(f.deepest, event.price) if side == 'B' else min(f.deepest, event.price))
                    f.last_initial_seq, f.last_initial_ts = event.seq, event.ts
                    f.before_last = before
                    self.pending = oid
                else:
                    state = self.resting.get(oid)
                    if state is None or state[2] <= 0:
                        self.violation('passive_not_resting' if active is not None else 'auction_missing_reference', event, before)
                    else:
                        if side != state[0]:
                            self.violation('passive_side_mismatch', event, before)
                        if event.qty > state[2]:
                            self.violation('passive_quantity_exceeded', event, before)
                        if active is not None:
                            if state[1] != event.price:
                                self.violation('trade_price_not_passive_price', event, before)
                            best = before[0] if side == 'B' else before[2]
                            if state[1] != best:
                                self.violation('passive_not_best', event, before)
                            head = next((key for key, qty in self.queues[(side, state[1])].items() if qty > 0), None)
                            if head != oid:
                                self.violation('passive_not_fifo_head', event, before)
                        elif side == 'B' and state[1] < event.price or side == 'S' and state[1] > event.price:
                            self.violation('auction_outside_limit', event, before)
                    self.reduce(oid, event.qty, event, before)
                f.traded += event.qty
            if active is not None:
                f = self.facts[active]
                opposite = 'S' if event.side == 'B' else 'B'
                f.exhausted = self.levels[opposite].get(event.price, 0) == 0
                f.after_last = self.bbo()
            if event.ts >= self.start:
                self.last_direction = {'B': 1, 'S': -1}.get(event.side, 0)
                self.last_side = event.side if self.last_direction else ''
                self.last_qty = event.qty
                self.recent.append((event.ts, event.qty))
                self.recent_qty += event.qty
            if event.continuous_clock and event.side == 'N':
                self.sample('continuous_N_trade', event, before)
        elif event.kind == 'cancel':
            state = self.resting.get(event.oid)
            f = self.fact(event.oid, event.side, event, 'cancel_only')
            if state is None or state[2] <= 0:
                self.violation('cancel_not_resting', event, before)
            else:
                if event.qty > state[2]:
                    self.violation('cancel_quantity_exceeded', event, before)
                if event.side in ('B', 'S') and event.side != state[0]:
                    self.violation('cancel_side_mismatch', event, before)
            full = state is not None and event.qty == state[2]
            self.reduce(event.oid, event.qty, event, before)
            f.cancelled += event.qty
            if f.origin == 'cancel_only' and f.before_last is None:
                f.before_last, f.after_last = before, self.bbo()
            if full and self.previous is not None and event.seq == self.previous.seq+1 and event.ts == self.previous.ts:
                related = self.previous.oid == event.oid if self.previous.kind == 'order' else event.oid in (self.previous.bid, self.previous.ask) if self.previous.kind == 'trade' else False
                if related:
                    self.sample('immediate_full_cancel', event, before,
                        preceding_kind=self.previous.kind, preceding_seq=self.previous.seq)
        after = self.bbo()
        if event.continuous_clock and after[0] is not None and after[2] is not None and after[0] >= after[2]:
            self.violation('crossed_after_continuous_event', event, before)
        self.previous = event

    def finalize(self):
        for f in self.facts.values():
            if f.origin == 'cancel_only' and f.add_seq is None and f.traded == 0:
                event = Event('cancel', f.first_seq, 0, '', f.first_ts, f.cancelled, 0, f.side, f.oid, 0, 0, '')
                self.sample('cancel_only_order', event, f.before_last, after=f.after_last)
            if f.initial_qty and not f.complete:
                event = Event('trade', f.last_initial_seq, 0, '', f.last_initial_ts, f.initial_qty, f.deepest, f.side, 0, f.oid if f.side == 'B' else 0, f.oid if f.side == 'S' else 0, '')
                self.sample('unclosed_active', event, f.before_last, oid=f.oid, after=f.after_last,
                    executed_quantity=f.initial_qty, cutoff_bbo=self.bbo())
                self.patterns['unclosed_active_executed_quantity'] += f.initial_qty


def parse_queue(value):
    import json
    raw = text(value)
    values = json.loads(raw) if raw.startswith('[') else raw.split('|') if raw else []
    result = []
    for value in values:
        if not text(value):
            continue
        number = Decimal(text(value))
        if number != int(number) or number < 0:
            raise ValueError('invalid integer snapshot queue')
        result.append(int(number))
    if len(result) > 10:
        raise ValueError('snapshot queue exceeds ten levels')
    return tuple((result+[0]*10)[:10])
