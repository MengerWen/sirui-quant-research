"""SSE resting-book replay and an independent observed-order ledger.

A messages add resting residuals. Unrested aggressors consume only the
passive queue. Observed quantities and prices are never labelled submissions.
"""
from __future__ import annotations

from collections import deque
from bisect import bisect_left, insort
from dataclasses import dataclass

from .orderbook import OrderBook, normalize_side


def source_event_rows(events):
    """Prepare clock eligibility once without adding fields to public frames."""
    timestamps = events["ts"]
    seconds = timestamps.dt.hour * 3600 + timestamps.dt.minute * 60 + timestamps.dt.second
    prepared = events.copy(deep=False)
    prepared["sse_continuous_clock"] = ((seconds >= 34200) & (seconds <= 41400)) | (
        (seconds >= 46800) & (seconds < 53820))
    return prepared.itertuples(index=False)


def passive_priority_conflicts(book, order_id, side, price_i):
    """复用同价FIFO与最优价检查；返回全部冲突，供审计计数。"""
    state = book.orders.get(int(order_id))
    if state is None or not state.resting or state.remaining <= 0:
        return ('passive_not_resting',)
    conflicts = []
    if state.price_i != int(price_i):
        conflicts.append('passive_price')
    if book.best_price(side) != int(price_i):
        conflicts.append('passive_best')
    queue = book.queues.get((side, state.price_i))
    if queue is not None:
        while queue and book.orders[queue[0]].remaining == 0:
            queue.popleft()
    if not queue or queue[0] != int(order_id):
        conflicts.append('passive_fifo')
    return tuple(conflicts)


@dataclass
class ObservedOrder:
    order_id: int
    side: str
    first_seq: int
    first_ts: object
    origin: str
    observed_qty: int = 0
    traded_qty: int = 0
    cancelled_qty: int = 0
    native_add_seq: int | None = None
    native_add_ts: object = None
    resting_price: int | None = None
    native_source_order_type: str | None = None
    initial_episode_end_seq: int | None = None
    # Whether the latest initial execution emptied the passive price level.
    last_execution_exhausted_level: bool | None = None
    original_limit_price: int | None = None
    original_order_type: str | None = None
    original_submit_qty: int | None = None
    original_submit_ts: object = None


class SSEOrderBook(OrderBook):
    """Strict one-stock, one-channel book; sequence validation belongs to caller."""

    def __init__(self) -> None:
        super().__init__(strict=True)
        self.observed_orders: dict[int, ObservedOrder] = {}
        self.queues: dict[tuple[str, int], deque[int]] = {}
        self.pending_aggressor: int | None = None
        self.legal_unrested_trade_legs = 0
        self._active_prices: dict[str, list[int]] = {"B": [], "S": []}

    def _add_level(self, side, price_i, delta):
        normalized = normalize_side(side)
        book = self.bid_book if normalized == "B" else self.ask_book
        old_value = book.get(price_i, 0)
        new_value = old_value + int(delta)
        if new_value < 0 and self.strict:
            raise ValueError(f"negative book level side={side} price_i={price_i} qty={new_value}")
        prices = self._active_prices[normalized]
        if new_value <= 0:
            if old_value > 0:
                prices.pop(bisect_left(prices, price_i))
            book.pop(price_i, None)
        else:
            if old_value <= 0:
                insort(prices, price_i)
            book[price_i] = new_value

    def best_price(self, side):
        side = normalize_side(side)
        prices = self._active_prices[side]
        return (prices[-1] if side == "B" else prices[0]) if prices else None

    def depth(self, side, top_n=None):
        side = normalize_side(side)
        levels = self._active_prices[side]
        book = self.bid_book if side == "B" else self.ask_book
        if side == "B":
            count = len(levels) if top_n is None else slice(None, top_n).indices(len(levels))[1]
            prices = [levels[-i-1] for i in range(count)]
        else:
            prices = levels[:] if top_n is None else levels[:top_n]
        return prices, [book[p] for p in prices]

    def apply_order(self, order_id, side, price_i, qty, ord_type="L"):
        # SSE A prices describe the residual's actual resting level, including
        # any exchange conversion. They do not certify the original order type.
        if int(order_id) <= 0 or int(qty) <= 0 or int(price_i) <= 0:
            raise ValueError("invalid SSE resting order identity/quantity/price")
        if int(order_id) in self.orders:
            raise ValueError(f"duplicate SSE native order {order_id}")
        super().apply_order(order_id, side, price_i, qty, "L")
        self.queues.setdefault((normalize_side(side), int(price_i)), deque()).append(int(order_id))

    def validate_trade(self, bid_id, ask_id, qty, price_i, aggressor_side, *, continuous):
        if int(qty) <= 0 or int(price_i) <= 0 or min(int(bid_id), int(ask_id)) <= 0 or bid_id == ask_id:
            raise ValueError("invalid SSE trade identity/quantity/price")
        side = str(aggressor_side).upper()
        if side not in ("", "N", "B", "S"):
            raise ValueError("invalid SSE source trade side")
        if continuous and side not in ("B", "S"):
            raise ValueError("SSE continuous trade requires source aggressor side")
        active = int(bid_id if side == "B" else ask_id) if continuous else None
        for leg, oid in (("B", int(bid_id)), ("S", int(ask_id))):
            state = self.orders.get(oid)
            if oid == active:
                if state is not None:
                    raise ValueError(f"SSE aggressor already has native A: {oid}")
                continue
            if state is None:
                raise ValueError(f"SSE missing passive order {oid}")
            if state.side != leg or int(qty) > state.remaining:
                raise ValueError(f"SSE passive side/quantity conflict: {oid}")
            if continuous:
                conflicts = passive_priority_conflicts(self, oid, leg, price_i)
                if 'passive_price' in conflicts or 'passive_best' in conflicts:
                    raise ValueError(f"SSE passive price/best-level conflict: {oid}")
                if 'passive_fifo' in conflicts or 'passive_not_resting' in conflicts:
                    raise ValueError(f"SSE passive FIFO conflict: {oid}")
            elif (leg == "B" and state.price_i < int(price_i)) or (leg == "S" and state.price_i > int(price_i)):
                raise ValueError(f"SSE auction trade outside order limit: {oid}")
        return active

    def apply_source_event(self, event):
        kind, seq = str(event.etype), int(event.seq)
        qty = int(event.qty)
        oid = int(event.order_id)
        continuous_clock = getattr(event, "sse_continuous_clock", None)
        if continuous_clock is None:
            seconds = event.ts.hour * 3600 + event.ts.minute * 60 + event.ts.second
            continuous_clock = 34200 <= seconds <= 41400 or 46800 <= seconds < 53820
        # A resumed auction can occur inside clock-defined continuous hours.
        # An undirected match needs both native references and provides no
        # aggressor evidence; no FIFO claim is made for that match.
        continuous = continuous_clock and str(event.side) in ("B", "S")
        active = None
        if kind == "trade":
            active = self.validate_trade(event.bid_id, event.ask_id, qty, event.price_tick, event.side,
                                         continuous=continuous)
        if self.pending_aggressor is not None and not (
            kind == "trade" and active == self.pending_aggressor or
            kind == "order" and oid == self.pending_aggressor
        ):
            self.observed_orders[self.pending_aggressor].initial_episode_end_seq = seq
            self.pending_aggressor = None
        if kind == "order":
            side = normalize_side(event.side)
            ledger = self.observed_orders.get(oid)
            if ledger is not None and (ledger.side != side or ledger.initial_episode_end_seq is not None):
                raise ValueError(f"SSE residual does not continue active episode: {oid}")
            # Price-time priority keeps a remainder matching while its executed
            # level still has depth, so a residual can only follow exhaustion.
            if ledger is not None and ledger.last_execution_exhausted_level is False:
                raise ValueError(f"SSE residual follows a non-exhausting execution: {oid}")
            self.apply_order(oid, side, event.price_tick, qty, event.ord_type)
            if ledger is None:
                ledger = ObservedOrder(oid, side, seq, event.ts, "native_add")
                self.observed_orders[oid] = ledger
            ledger.observed_qty += qty
            ledger.native_add_seq, ledger.native_add_ts = seq, event.ts
            ledger.resting_price = int(event.price_tick)
            ledger.native_source_order_type = str(event.ord_type)
            ledger.initial_episode_end_seq = seq
            self.pending_aggressor = None
        elif kind == "trade":
            if active is not None:
                ledger = self.observed_orders.get(active)
                if ledger is None:
                    ledger = ObservedOrder(active, str(event.side), seq, event.ts, "active_execution")
                    self.observed_orders[active] = ledger
                elif ledger.side != str(event.side) or ledger.initial_episode_end_seq is not None:
                    raise ValueError(f"SSE discontinuous active episode: {active}")
                ledger.observed_qty += qty
                self.pending_aggressor = active
                self.legal_unrested_trade_legs += 1
            for ref in (int(event.bid_id), int(event.ask_id)):
                if ref != active:
                    self._reduce_order(ref, qty, reason="trade")
                self.observed_orders[ref].traded_qty += qty
            if active is not None:
                passive_book = self.ask_book if str(event.side) == "B" else self.bid_book
                self.observed_orders[active].last_execution_exhausted_level = (
                    passive_book.get(int(event.price_tick), 0) == 0)
        elif kind == "cancel":
            state = self.orders.get(oid)
            if state is None:
                raise ValueError(f"SSE cancel references unknown resting order {oid}")
            if qty <= 0 or qty > state.remaining:
                raise ValueError(f"SSE cancel quantity conflict: {oid}")
            if str(event.side) in ("B", "S") and str(event.side) != state.side:
                raise ValueError(f"SSE cancel side conflict: {oid}")
            self.apply_cancel(oid, qty)
            self.observed_orders[oid].cancelled_qty += qty
        else:
            raise ValueError(f"unknown SSE event type {kind!r}")

    def assert_conservation(self):
        for oid, ledger in self.observed_orders.items():
            state = self.orders.get(oid)
            live = state.remaining if state is not None else 0
            if ledger.observed_qty != ledger.traded_qty + ledger.cancelled_qty + live:
                raise ValueError(f"SSE observed quantity conservation failure: {oid}")

    def finalize_source_stream(self, *, last_seq, contract=None):
        """Close the terminal observed matching segment under an explicit contract.

        The final execution sequence is an observed segment boundary. It does
        not prove an original quantity or synthesize a successor message.
        """
        if contract is None:
            return {}
        from .replay.options import SSE_CUTOFF_CLOSURE_CONTRACT
        if contract != SSE_CUTOFF_CLOSURE_CONTRACT:
            raise ValueError('unknown SSE cutoff closure contract')
        oid = self.pending_aggressor
        if oid is None:
            return {}
        ledger = self.observed_orders[oid]
        if int(last_seq) < ledger.first_seq or ledger.initial_episode_end_seq is not None:
            raise ValueError('invalid terminal SSE matching segment boundary')
        ledger.initial_episode_end_seq = int(last_seq)
        self.pending_aggressor = None
        return {oid: dict(contract=contract, basis='截止前同时间戳撮合', end_seq=int(last_seq))}
