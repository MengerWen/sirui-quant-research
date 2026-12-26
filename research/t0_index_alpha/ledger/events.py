"""Accepted child orders consume one terminal execution report each."""

from dataclasses import asdict, dataclass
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
        i.source_received_ns is None
        or i.feature_available_ns is None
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


def confirm(b, i, r, ev, basis):
    getattr(b, "on_" + ev.leg_role + "_ack")(i.order_id, ev.t_ack_ns)
    if not r.qty:
        return 0.0
    leg = b._open_legs[i.leg_id]
    if i.kind == "base":
        delta = r.qty if i.side == "buy" else -r.qty
        b._initial_base_shares[i.code] = b._initial_base_shares.get(i.code, 0) + delta
        b._reserved_buyback_cs.add(-leg.reserved_cash_rmb)
        b._add_free_cash(leg.reserved_cash_rmb)
        b._active_locks.discard((i.code, i.side))
        del b._open_legs[i.leg_id]
    elif i.kind == "open":
        basis[i.leg_id] = r.qty * r.price
    else:
        # Allocate original opening notional across actual repaired shares,
        # including a change of share count on the ex date.
        amount = basis[i.leg_id] * r.qty / (leg.remaining_shares + r.qty)
        if leg.closed:
            del basis[i.leg_id]
        else:
            basis[i.leg_id] -= amount
            if leg.side == "sell":
                target = leg.remaining_shares * b.limit_up_px[i.code] * (1 + b.buy_fee_rate)
                refund = max(0.0, leg.reserved_cash_rmb - target)
                b._reserved_buyback_cs.add(-refund)
                b._add_free_cash(refund)
                leg.reserved_cash_rmb -= refund
        return amount
    return 0.0


def settle_day(state, day, intents, execute, *, enabled=True):
    """execute(intent) receives accepted requests only; return Report or None."""
    b = begin(state, day)
    opening_marks = dict(b.last_mark_px)
    basis = dict(state["basis"])
    queue = []
    rows = []
    pending = set()
    deferred = set()
    ids = set()
    keys = set()
    offset = relay._offset(day.date)

    def advance(until):
        while queue and queue[0][0] <= until:
            ns, phase, _, _, i, r, ev, row = heappop(queue)
            if phase == 0:
                # A buyback can cure a carry deficit. Defer that change to
                # reported buying power until its own acknowledgement.
                if ev.leg_role == "sell_first_exit" and b.total_reserve_deficit_rmb > EPS:
                    deferred.add(i.order_id)
                else:
                    getattr(b, "on_" + ev.leg_role + "_fill")(ev)
                continue
            if i.order_id in deferred:
                deferred.remove(i.order_id)
                b.on_sell_first_exit_fill(ev)
            matched = confirm(b, i, r, ev, basis)
            pending.remove(i.leg_id)
            if b.total_reserve_deficit_rmb > EPS:
                b.replenish_reserve_deficits(offset + ns)
            b._assert_invariants(offset + ns)
            row.update(
                report=asdict(r) if row["observed_report"] else None,
                reason=r.reason,
                release_ns=ns,
                matched=matched,
                gross=r.qty * r.price,
                fee=ev.fee_rmb,
                impact=(1 if i.side == "buy" else -1) * r.qty * (r.price - i.reference),
                free_after_ack=b.free_cash_rmb,
                reserve_after_ack=b.reserved_buyback_cash_rmb,
            )

    for i in sorted(intents, key=lambda x: (x.decision_ns, PRIORITY[x.kind], x.sequence, x.order_id)):
        reason = validate(i, day.date)
        key = (i.date, i.exchange, i.code, i.decision_ns, i.event_id, i.model_id, i.side)
        if key in keys or i.order_id in ids:
            raise ValueError("duplicate order or decision")
        keys.add(key)
        ids.add(i.order_id)
        advance(min(i.decision_ns, im.CUT) if day.im is not None else i.decision_ns)
        row = dict(
            **asdict(i),
            free_before=b.free_cash_rmb,
            old_before=b.uncommitted_sellable_shares(i.code),
            gross=0.0,
            matched=0.0,
            fee=0.0,
            impact=0.0,
        )
        rows.append(row)
        if not enabled and i.kind != "base":
            reason = "disabled"
        if not reason:
            reason = submit(b, i, offset + i.decision_ns, pending, basis)
        row.update(reject=reason, free_after_send=b.free_cash_rmb)
        if reason:
            continue
        pending.add(i.leg_id)
        report = execute(i)
        row["observed_report"] = report is not None
        r, ev, release = execution(b, i, report)
        for ns, phase in ((r.fill_ns, 0), (release, 1)):
            heappush(queue, (ns, phase, i.sequence, i.order_id, i, r, ev, row))
    prepared = None
    if day.im is not None:
        advance(im.CUT)
        prepared = im.prepare(state, b, day.im, getattr(execute, "im", None))
    advance(relay.DAY)
    state, metrics = finish(state, day, b, basis, rows, opening_marks, prepared)
    return state, metrics, rows
