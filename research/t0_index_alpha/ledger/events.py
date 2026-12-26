"""Causal child-order settlement with separate execution, receipt and cancellation events."""

from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from heapq import heappop, heappush

from research.t0_wave4_joint_oof.continuous_sizing import legal_close_quantity

from . import im
from .account import EPS, begin, finish, positive, relay

PRIORITY = {"repair": 0, "close": 1, "base": 2, "open": 3}
LAG = 3 * relay.SECOND


@dataclass(frozen=True)
class Intent:
    date: str
    exchange: str
    code: str
    decision_ns: int
    event_id: str
    model_id: str
    side: str
    order_id: str
    leg_id: str
    kind: str
    qty: int
    limit: float
    reference: float
    source_received_ns: int | None
    feature_available_ns: int | None
    fold: str
    mature_day: str
    source_hash: str
    sequence: int = 0
    passive: bool = False


@dataclass(frozen=True)
class Report:
    date: str
    order_id: str
    code: str
    side: str
    arrival_ns: int
    event_ns: int
    received_ns: int
    fill_ns: int
    ack_ns: int
    qty: int
    price: float
    reason: str = ""
    queue_proof: str = ""


def clock(x):
    return type(x) is int and 0 <= x < relay.DAY


def window(ns):
    if relay.OPEN_AM <= ns < relay.CLOSE_AM:
        return relay.CLOSE_AM
    if relay.OPEN_PM <= ns < relay.CLOSE_PM:
        return relay.CLOSE_PM
    return 0


def validate(i, date):
    if (
        i.date != date
        or i.side not in ("buy", "sell")
        or i.kind not in PRIORITY
        or type(i.qty) is not int
        or i.qty <= 0
        or type(i.sequence) is not int
        or not clock(i.decision_ns)
        or not positive(i.limit)
        or not positive(i.reference)
        or not all((i.order_id, i.leg_id, i.event_id, i.model_id))
        or not i.code.isascii()
        or len(i.code) != 6
        or not i.code.isdigit()
    ):
        raise ValueError("invalid intent")
    board = relay.infer_board(i.code)
    if i.exchange != ("XSHG" if board in ("60", "688") else "XSHE"):
        raise ValueError("exchange mismatch")
    if (
        i.source_received_ns in (None, 0)
        or i.feature_available_ns in (None, 0)
        or not i.fold
        or not i.mature_day
        or not i.source_hash
    ):
        return "missing_evidence"
    if not (
        clock(i.source_received_ns)
        and clock(i.feature_available_ns)
        and i.source_received_ns <= i.feature_available_ns <= i.decision_ns
        and relay.validate_iso_date(i.mature_day) < date
    ):
        raise ValueError("future feature or immature training label")
    if i.decision_ns + LAG >= window(i.decision_ns):
        return "outside_window"
    return ""


def submit(b, i, ts, pending, basis):
    c = i.code
    if c not in b.limit_up_px or not b.limit_down_px[c] <= i.limit <= b.limit_up_px[c]:
        return "price_limit"
    if i.leg_id in pending:
        return "awaiting_ack"
    if b.total_reserve_deficit_rmb > EPS and i.kind == "open":
        return "reserve_deficit"
    if i.kind in ("close", "repair"):
        leg = b._open_legs.get(i.leg_id)
        if (
            not leg
            or leg.closed
            or leg.code != c
            or leg.side == i.side
            or i.qty > leg.remaining_shares
            or (i.kind == "repair") != (leg.open_date < i.date)
        ):
            return "no_matching_leg"
        if i.side == "buy" and i.qty * i.limit * (1 + b.buy_fee_rate) > leg.reserved_cash_rmb + EPS:
            return "short_reserve"
    elif i.leg_id in b._open_legs or i.leg_id in basis:
        return "duplicate_leg"
    # Until receipt, even the odd-lot full-balance exemption must use
    # the last acknowledged balance. Uncommitted shares stay escrowed.
    available = b.settled_live_shares.get(c, 0) + sum(
        lot.filled_shares for lot in b._awaiting_ack_sold_lots.values() if lot.code == c
    )
    if i.side == "sell" and i.qty > available:
        return "insufficient_old_shares"
    legal = legal_close_quantity(
        market=i.exchange,
        board=relay.infer_board(c),
        side=i.side,
        filled_shares=i.qty,
        sellable_shares=available,
    )
    if legal.close_shares != i.qty:
        return "lot"
    args = {
        "order_id": i.order_id,
        "leg_id": i.leg_id,
        "qty": i.qty,
        "t_order_send_ns": ts,
        "ref_px": i.reference,
    }
    if i.kind in ("close", "repair"):
        f = b.submit_sell_first_exit if i.side == "buy" else b.submit_buy_first_exit
        ok, reason = f(**args)
    else:
        args.update(code=c, order_limit_px=i.limit, t_decision_ns=ts)
        if i.side == "buy":
            ok, reason = b.submit_buy_first_entry(**args, enforce_t1_exit_cover=i.kind != "base")
        elif i.kind == "base":
            # A permanent reduction has no obligation to repurchase. The engine
            # captures the mode on the order and escrows proceeds until ack.
            mode = b.sell_first_mode
            try:
                b.sell_first_mode = relay.SELL_FIRST_MODE_LOCKED_NO_RELAY
                ok, reason = b.submit_sell_first_entry(**args)
            finally:
                b.sell_first_mode = mode
        else:
            ok, reason = b.submit_sell_first_entry(**args)
    return "" if ok else reason


def execution(b, i, r):
    arrival = i.decision_ns + LAG
    end = window(i.decision_ns)
    if r is None:
        # With no cancellation timestamp, escrow through the last trading window.
        end = relay.CLOSE_PM
        r = Report(
            i.date, i.order_id, i.code, i.side, arrival, end, end, end, end, 0, 0, "missing_report"
        )
    if (r.date, r.order_id, r.code, r.side) != (i.date, i.order_id, i.code, i.side):
        raise ValueError("wrong order slot")
    if not (
        all(clock(x) for x in (r.arrival_ns, r.event_ns, r.received_ns, r.fill_ns, r.ack_ns))
        and r.arrival_ns == arrival
        and i.decision_ns < r.event_ns <= r.received_ns
        and arrival <= r.received_ns <= r.fill_ns <= end
        and r.fill_ns <= r.ack_ns
        and type(r.qty) is int
        and 0 <= r.qty <= i.qty
    ):
        raise ValueError("report clock or quantity")
    if r.qty:
        if not (
            positive(r.price)
            and b.limit_down_px[i.code] <= r.price <= b.limit_up_px[i.code]
            and (r.price <= i.limit if i.side == "buy" else r.price >= i.limit)
        ):
            raise ValueError("execution price")
        if r.fill_ns >= end or (not i.passive and r.fill_ns > arrival + LAG):
            raise ValueError("stale execution")
        if i.passive and not r.queue_proof:
            raise ValueError("missing queue evidence")
    elif r.price != 0:
        raise ValueError("nonzero price without fill")
    release = max(r.ack_ns, r.fill_ns + relay.DEFAULT_ACK_LAG_NS)
    if not clock(release):
        raise ValueError("unsettled ack beyond day")
    role = (
        i.side + "_first_entry"
        if i.kind in ("base", "open")
        else ("sell_first_exit" if i.side == "buy" else "buy_first_exit")
    )
    fee = r.qty * r.price * (b.buy_fee_rate if i.side == "buy" else b.sell_fee_rate)
    offset = relay._offset(i.date)
    ev = relay.FillEvent(
        i.order_id,
        role,
        i.code,
        i.side,
        offset + i.decision_ns,
        offset + r.fill_ns,
        offset + release,
        r.qty,
        r.price,
        fee,
    )
    return r, ev, release


def confirm(b, i, r, ev, basis, allocation=None):
    getattr(b, "on_" + ev.leg_role + "_ack")(i.order_id, ev.t_ack_ns)
    if not r.qty:
        return 0.0
    leg = b._open_legs[i.leg_id]
    if i.kind == "base":
        delta = r.qty if i.side == "buy" else -r.qty
        b._initial_base_shares[i.code] = b._initial_base_shares.get(i.code, 0) + delta
        b._reserved_buyback_cs.add(-leg.reserved_cash_rmb)
        b._add_free_cash(leg.reserved_cash_rmb)
        del b._open_legs[i.leg_id]
    elif i.kind == "open":
        basis[i.leg_id] = r.qty * r.price
    else:
        # Allocate original opening notional across actual repaired shares,
        # including a change of share count on the ex date.
        n = leg.remaining_shares + r.qty
        unit, price = allocation or (basis[i.leg_id] / n, leg.entry_avg_px)
        amount = unit * r.qty
        if leg.closed:
            del basis[i.leg_id]
        else:
            # Later entries may have been confirmed after this exit was sent.
            leg.entry_avg_px += (leg.entry_avg_px - price) * r.qty / leg.remaining_shares
            basis[i.leg_id] -= amount
            if leg.side == "sell":
                target = leg.remaining_shares * b.limit_up_px[i.code] * (1 + b.buy_fee_rate)
                refund = max(0.0, leg.reserved_cash_rmb - target)
                b._reserved_buyback_cs.add(-refund)
                b._add_free_cash(refund)
                leg.reserved_cash_rmb -= refund
        return amount
    return 0.0


@dataclass(frozen=True)
class Print:
    event_ns: int
    received_ns: int
    ack_ns: int
    qty: int
    cents: int
    fee_1e7: int


@dataclass(frozen=True)
class Tape:
    date: str
    code: str
    side: str
    order_id: str
    arrival_ns: int
    fills: tuple[Print, ...]
    terminal_ack_ns: int
    reason: str
    queue_proof: str = ""


def _schedule(b, i, result):
    if not isinstance(result, Tape):
        r, ev, release = execution(b, i, result)
        return ([(r, ev, release, None)] if r.qty else []), release, r.reason
    t = result
    if (
        (t.date, t.code, t.side, t.order_id) != (i.date, i.code, i.side, i.order_id)
        or not clock(t.arrival_ns)
        or t.arrival_ns != i.decision_ns + LAG
        or not clock(t.terminal_ack_ns)
        or t.terminal_ack_ns < t.arrival_ns + relay.DEFAULT_ACK_LAG_NS
    ):
        raise ValueError("tape identity or terminal clock")
    parts = []
    total = 0
    units_per_cent = Decimal(str(b.buy_fee_rate if i.side == "buy" else b.sell_fee_rate)) * 100_000
    for p in t.fills:
        if (
            any(
                type(v) is not int
                for v in (p.event_ns, p.received_ns, p.ack_ns, p.qty, p.cents, p.fee_1e7)
            )
            or not 0 < p.qty <= i.qty - total
            or p.cents <= 0
            or p.event_ns >= p.received_ns
            or not p.received_ns + relay.DEFAULT_ACK_LAG_NS <= p.ack_ns <= t.terminal_ack_ns
        ):
            raise ValueError("invalid print quantity or clock")
        total += p.qty
        if p.fee_1e7 != round(p.qty * p.cents * units_per_cent):
            raise ValueError("incorrect print fee")
        r = Report(
            i.date,
            i.order_id,
            i.code,
            i.side,
            t.arrival_ns,
            p.event_ns,
            p.received_ns,
            p.received_ns,
            p.ack_ns,
            p.qty,
            p.cents / 100,
            queue_proof=t.queue_proof,
        )
        _, ev, release = execution(b, i, r)
        parts.append((r, replace(ev, fee_rmb=p.fee_1e7 / 10_000_000), release, p.fee_1e7))
    return parts, t.terminal_ack_ns, t.reason


def _pending(b, i):
    if i.kind in ("close", "repair"):
        return b._pending_exit_orders
    return b._pending_buy_orders if i.side == "buy" else b._pending_sell_entry_orders


def _portion(b, i, q):
    """Partition the existing commitment without re-running admission or lot rules."""
    orders = _pending(b, i)
    original = orders[i.order_id]
    if q == original.qty:
        return
    rest = replace(original, qty=original.qty - q)
    if i.kind in ("open", "base"):
        attr = "frozen_cash_rmb" if i.side == "buy" else "topup_at_send_rmb"
        held = getattr(original, attr)
        part = held * q / original.qty
        setattr(original, attr, part)
        setattr(rest, attr, held - part)
    original.qty = q
    # The remainder participates in the relay's compensated resync even
    # while the current print is being booked.
    orders[(i.order_id, "rest")] = rest


def _book_print(b, i, r, ev, basis, allocation):
    orders = _pending(b, i)
    _portion(b, i, r.qty)
    prior = b._open_legs.get(i.leg_id)
    cost = basis.get(i.leg_id, 0.0)
    getattr(b, "on_" + ev.leg_role + "_fill")(ev)
    matched = confirm(b, i, r, ev, basis, allocation)
    rest = orders.pop((i.order_id, "rest"), None)
    if rest is not None:
        orders[i.order_id] = rest
    if i.kind == "open" and prior is not None and not prior.closed:
        current = b._open_legs[i.leg_id]
        n = prior.remaining_shares
        current.entry_avg_px = (n * prior.entry_avg_px + r.qty * r.price) / (n + r.qty)
        current.entry_filled_shares += prior.entry_filled_shares
        current.remaining_shares += n
        current.entry_fee_rmb += prior.entry_fee_rmb
        current.reserved_exit_shares += prior.reserved_exit_shares
        current.reserved_cash_rmb += prior.reserved_cash_rmb
        basis[i.leg_id] += cost
    return matched


def _cancel(b, i, ns):
    order = _pending(b, i).get(i.order_id)
    if order is None:
        return 0
    # A terminal cancellation has no trade, price, fee or cash proceeds.
    order.fill_received = True
    role = i.side + "_first_entry" if i.kind in ("open", "base") else order.leg_role
    previous = b.reserved_buy_first_exit_shares.get(i.code, 0)
    getattr(b, "on_" + role + "_ack")(i.order_id, relay._offset(i.date) + ns)
    if i.kind == "base" and i.side == "buy" and previous:
        b.reserved_buy_first_exit_shares[i.code] = previous
    return order.qty


class _Physical:
    """Unreported fills change physical inventory but confer no spending power."""

    def __init__(self, b):
        self.shares = dict(b.settled_live_shares)
        self.cash = relay._CompSum(b.free_cash_rmb + b.reserved_buyback_cash_rmb)
        self.in_flight = relay._CompSum()
        self.transit = {}
        self.max_error = 0.0

    def update(self, i, ev, ack):
        signed = ev.filled_shares * (1 if i.side == "buy" else -1)
        change = -signed * ev.fill_px - ev.fee_rmb
        if not ack:
            self.shares[i.code] = self.shares.get(i.code, 0) + signed
            self.cash.add(change)
        self.in_flight.add(-change if ack else change)
        self.transit[i.code] = self.transit.get(i.code, 0) + (-signed if ack else signed)

    def check(self, b, c, ts):
        b._assert_invariants(ts)
        reported = b.settled_live_shares.get(c, 0) + b.intraday_bought_shares.get(c, 0)
        if self.shares.get(c, 0) != reported + self.transit.get(c, 0) or self.shares.get(c, 0) < 0:
            raise ValueError("physical share conservation")
        err = abs(
            self.cash.value
            - (
                b.free_cash_rmb
                + b.reserved_buyback_cash_rmb
                + b.pending_buy_frozen_cash_rmb
                + self.in_flight.value
            )
        )
        self.max_error = max(self.max_error, err)
        if err > EPS:
            raise ValueError("physical cash conservation")


def priority(i):
    return i.decision_ns, PRIORITY[i.kind], i.sequence, i.order_id


class SettlementQueue:
    """Forward-only session. Only acknowledgements are returned by advance."""

    def __init__(
        self,
        state,
        day,
        *,
        enabled=True,
        parallel_legs=False,
        im_execute=None,
        sellable=None,
        suspended=(),
    ):
        self._state = state
        self._day = day
        self._book = begin(state, day)
        self._suspended = set(suspended)
        self._halt_receipts = {}
        self._caps = None if sellable is None else dict(sellable)
        if self._caps is not None and any(
            type(q) is not int or not 0 <= q <= self._book.t0_settled_shares.get(code, 0)
            for code, q in self._caps.items()
        ):
            raise ValueError("invalid opening sellable")
        self._physical = _Physical(self._book)
        self._marks = dict(self._book.last_mark_px)
        self._basis = dict(state["basis"])
        self._enabled = enabled
        self._parallel = parallel_legs
        self._im_execute = im_execute
        self._prepared = None
        self._offset = relay._offset(day.date)
        self._rows = []
        self._entries = set()
        self._exits = set()
        self._pending_base = set()
        self._owners = self._live_owners()
        if self._book._active_locks != self._owners.keys():
            raise ValueError("inconsistent carried direction locks")
        self._ids = set()
        self._keys = set()
        self._heap = []
        self._last = None
        self._now = 0
        self._finished = False

    def _live_owners(self):
        owners = {}
        for key, (code, side, _) in self.open_legs().items():
            owners.setdefault((code, side), set()).add(key)
        return owners

    def _sync_owner(self, i):
        # The relay tracks one lock per direction. Its single-print ack can
        # finish before the child terminal or while another leg still owns it.
        side = i.side if i.kind in ("base", "open") else ("sell" if i.side == "buy" else "buy")
        key = (i.code, side)
        leg = self._book._open_legs.get(i.leg_id)
        owners = self._owners.setdefault(key, set())
        if (
            i.leg_id in self._entries
            or i.leg_id in self._exits
            or (leg and not leg.closed and leg.remaining_shares)
        ):
            owners.add(i.leg_id)
        else:
            owners.discard(i.leg_id)
        if owners:
            self._book._active_locks.add(key)
        else:
            del self._owners[key]
            self._book._active_locks.discard(key)

    def halt(self, code, received_ns, source_sha256):
        """Advance to a verified halt. Reopening requires new signed sellability evidence."""
        if (
            type(received_ns) is not int
            or not clock(received_ns)
            or received_ns <= 0
            or not isinstance(source_sha256, str)
            or len(source_sha256) != 64
            or any(c not in "0123456789abcdef" for c in source_sha256.lower())
            or code not in self._book.limit_up_px
            or code in self._suspended
            or (self._last is not None and self._last[0] >= received_ns)
        ):
            raise ValueError("invalid or late halt evidence")
        updates = self.advance(received_ns)
        self._suspended.add(code)
        self._halt_receipts[code] = {"received_ns": received_ns, "source_sha256": source_sha256}
        return updates

    def _available(self, code, *, include_cover=False):
        if code in self._suspended:
            return 0
        b = self._book
        n = b.uncommitted_sellable_shares(code)
        if self._caps is not None:
            n -= b.t0_settled_shares.get(code, 0) - self._caps.get(code, 0)
        if include_cover:
            n += b.reserved_buy_first_exit_shares.get(code, 0)
        return max(0, n)

    def _restriction(self, i):
        if i.code in self._suspended:
            return "suspended"
        if self._caps is None:
            return ""
        if i.code not in self._caps:
            return "missing_sellable"
        # A buy-first entry consumes old inventory for its later exit.
        # A sale closing a covered leg can use its own reserved shares.
        if (i.side == "sell" or i.kind == "open") and i.qty > self._available(
            i.code, include_cover=i.kind in ("close", "repair")
        ):
            return "sellable_limit"
        return ""

    def open_legs(self):
        """Identify confirmed exposure for repair or exit after a restart."""
        return {
            key: (leg.code, leg.side, leg.open_date)
            for key, leg in self._book._open_legs.items()
            if not leg.closed and leg.remaining_shares
        }

    def view(self, code, leg_id):
        """Snapshot after acknowledgements. Closable is before board lot and price validation."""
        b = self._book
        leg = b._open_legs.get(leg_id)
        n = leg.remaining_shares if leg and leg.code == code and not leg.closed else 0
        closable = 0 if leg_id in self._exits or code in self._suspended else n
        if closable and leg.side == "buy" and self._caps is not None:
            closable = min(closable, self._available(code, include_cover=True))
        return {
            "ns": self._now,
            "free": b.free_cash_rmb,
            "reserve": b.reserved_buyback_cash_rmb,
            "frozen": b.pending_buy_frozen_cash_rmb,
            "old": self._available(code),
            "settled": b.settled_live_shares.get(code, 0),
            "held": b.settled_live_shares.get(code, 0) + b.intraday_bought_shares.get(code, 0),
            "suspended": code in self._suspended,
            "limit_up": b.limit_up_px.get(code),
            "limit_down": b.limit_down_px.get(code),
            "confirmed": n,
            "closable": closable,
            "opening": leg_id in self._entries,
            "closing": leg_id in self._exits,
        }

    def _drain(self, until, updates):
        b = self._book
        while self._heap and self._heap[0][0] <= until:
            ns, phase, _, _, _, i, row, data = heappop(self._heap)
            ts = self._offset + ns
            if phase == 0:
                halt = self._halt_receipts.get(i.code)
                if halt and data[0].event_ns >= halt["received_ns"]:
                    raise ValueError("trade during confirmed halt")
                self._physical.update(i, data[1], False)
                self._physical.check(b, i.code, ts)
                continue
            if phase == 1:
                r, ev, units = data
                row["matched"] += _book_print(b, i, r, ev, self._basis, row.get("allocation"))
                self._physical.update(i, ev, True)
                row["gross"] += r.qty * r.price
                if units is not None:
                    row["fee_1e7"] += units
                    row["fee"] = row["fee_1e7"] / 10_000_000
                else:
                    row["fee"] += ev.fee_rmb
                row["impact"] += (1 if i.side == "buy" else -1) * r.qty * (r.price - i.reference)
                row["confirmed_qty"] += r.qty
                update = {
                    "ns": ns,
                    "order_id": i.order_id,
                    "leg_id": i.leg_id,
                    "qty": r.qty,
                    "price": r.price,
                    "fee": ev.fee_rmb,
                    "fee_1e7": units,
                    "fill_ns": r.fill_ns,
                    "event_ns": r.event_ns,
                    "terminal": False,
                }
            else:
                result, reason = data
                cancelled = _cancel(b, i, ns)
                if row["confirmed_qty"] + cancelled != i.qty:
                    raise ValueError("terminal share reconciliation")
                group = self._entries if i.kind in ("base", "open") else self._exits
                group.remove(i.leg_id)
                if i.kind == "base":
                    self._pending_base.remove((i.code, i.side))
                summary = asdict(result) if result is not None else None
                if isinstance(result, Tape):
                    summary["qty"] = row["confirmed_qty"]
                row.update(report=summary, reason=reason, release_ns=ns, cancelled=cancelled)
                update = {
                    "ns": ns,
                    "order_id": i.order_id,
                    "leg_id": i.leg_id,
                    "terminal": True,
                    "cancelled": cancelled,
                    "reason": reason,
                }
            self._sync_owner(i)
            if b.total_reserve_deficit_rmb > EPS:
                b.replenish_reserve_deficits(ts)
            self._physical.check(b, i.code, ts)
            row.update(free_after_ack=b.free_cash_rmb, reserve_after_ack=b.reserved_buyback_cash_rmb)
            update.update(free=b.free_cash_rmb, reserve=b.reserved_buyback_cash_rmb)
            updates.append(update)

    def advance(self, ns):
        """Process through ns inclusive, returning only newly visible reports in causal order."""
        if self._finished:
            raise ValueError("session finished")
        if type(ns) is not int or not self._now <= ns <= relay.DAY:
            raise ValueError("queue clock reversal")
        updates = []
        if self._day.im is not None and self._prepared is None and ns >= im.CUT:
            self._drain(im.CUT, updates)
            self._prepared = im.prepare(self._state, self._book, self._day.im, self._im_execute)
        self._drain(ns, updates)
        self._now = ns
        return updates

    def send(self, i, execute):
        """Call advance explicitly first if decisions need the reports that become visible at this clock."""
        reason = validate(i, self._day.date)
        key = (i.date, i.exchange, i.code, i.decision_ns, i.event_id, i.model_id, i.side)
        if key in self._keys or i.order_id in self._ids:
            raise ValueError("duplicate order or decision")
        if self._last is not None and priority(i) < self._last:
            raise ValueError("decision priority reversal")
        self.advance(i.decision_ns)
        self._last = priority(i)
        self._keys.add(key)
        self._ids.add(i.order_id)
        b = self._book
        row = {
            **asdict(i),
            "free_before": b.free_cash_rmb,
            "old_before": self._available(i.code),
            "gross": 0.0,
            "matched": 0.0,
            "fee": 0.0,
            "impact": 0.0,
            "confirmed_qty": 0,
        }
        self._rows.append(row)
        entry = i.kind in ("base", "open")
        if not reason and not self._enabled and i.kind != "base":
            reason = "disabled"
        if not reason:
            reason = self._restriction(i)
        if not reason:
            lock = (i.code, i.side)
            shared = (
                self._parallel
                and i.kind == "open"
                and lock in self._owners
                and lock not in self._pending_base
            )
            if shared:
                b._active_locks.remove(lock)
            try:
                blocked = self._entries if entry else self._exits
                reason = submit(b, i, self._offset + i.decision_ns, blocked, self._basis)
            finally:
                if shared:
                    b._active_locks.add(lock)
        row.update(reject=reason, free_after_send=b.free_cash_rmb)
        if reason:
            return dict(row)
        (self._entries if entry else self._exits).add(i.leg_id)
        if i.kind == "base":
            self._pending_base.add((i.code, i.side))
        self._sync_owner(i)
        self._physical.check(b, i.code, self._offset + i.decision_ns)
        if not entry:
            leg = b._open_legs[i.leg_id]
            row["allocation"] = (self._basis[i.leg_id] / leg.remaining_shares, leg.entry_avg_px)
        result = execute(i)
        parts, terminal, reason = _schedule(b, i, result)
        row["observed_report"] = result is not None
        if isinstance(result, Tape):
            row["fee_1e7"] = 0
        for index, (r, ev, release, units) in enumerate(parts):
            for ns, phase in ((r.fill_ns, 0), (release, 1)):
                heappush(self._heap, (ns, phase, i.sequence, i.order_id, index, i, row, (r, ev, units)))
        heappush(self._heap, (terminal, 2, i.sequence, i.order_id, 0, i, row, (result, reason)))
        return {"order_id": i.order_id, "reject": "", "free_after_send": b.free_cash_rmb}

    def finish(self):
        self.advance(relay.DAY)
        self._finished = True
        if (
            self._entries
            or self._exits
            or self._pending_base
            or self._owners != self._live_owners()
            or self._book._active_locks != self._owners.keys()
            or any(self._physical.transit.values())
            or abs(self._physical.in_flight.value) > EPS
        ):
            raise ValueError("unsettled events")
        s, m = finish(
            self._state, self._day, self._book, self._basis, self._rows, self._marks, self._prepared
        )
        m["max_error"] = max(m["max_error"], self._physical.max_error)
        if self._halt_receipts:
            m["halt_receipts"] = self._halt_receipts
        return s, m, self._rows


def settle_day(state, day, intents, execute, *, enabled=True):
    """Callbacks return an individual Report, a Tape or None."""
    q = SettlementQueue(
        state,
        day,
        enabled=enabled,
        parallel_legs=getattr(execute, "parallel_legs", False),
        im_execute=getattr(execute, "im", None),
    )
    for i in sorted(intents, key=priority):
        q.send(i, execute)
    return q.finish()
