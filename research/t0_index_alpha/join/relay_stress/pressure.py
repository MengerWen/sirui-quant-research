"""Matched prefix counterfactuals, integer fen, no executable fills."""

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.ledger import events

from ..agreement import Terms
from ..reconcile import require
from ..relay_days import demand

PHASES = ("morning", "pre_lunch", "afternoon")
SIDES = ("buy", "sell")
ACK = events.relay.DEFAULT_ACK_LAG_NS
BOUNDARY = (demand.CUT - 10**9, events.relay.CLOSE_AM - 10**9)
ARMS = ("cancel", "hold", "isolate", "release")


@dataclass(frozen=True)
class Order:
    terms: Terms
    ns: int
    qty: int
    phase: int


def key(r):
    return r.exchange, r.code


def split(rows):
    groups = defaultdict(list)
    for r in rows:
        groups[demand.window(r.ns)].append(r)
    firsts = []
    flow = defaultdict(Counter)
    for phase in PHASES:
        raw = groups[phase]
        first, _ = demand.first(raw, set())
        firsts.append(first)
        selected = {key(r): r for r in first}
        per_side = Counter((key(r), r.side) for r in raw)
        for r in raw:
            require(r.side in SIDES, "direction")
            count = flow[f"{phase}/{r.exchange}/{r.side}"]
            count["raw"] += 1
            lead = selected.get(key(r))
            if lead is None:
                count["excluded_tie"] += 1
            elif lead is r:
                count["first"] += 1
                count["two_sides"] += int(
                    (key(r), "sell" if r.side == "buy" else "buy") in per_side
                )
            elif lead.side == r.side:
                count["repeat"] += 1
            else:
                count["preceded_by_opposite"] += 1
    for c in flow.values():
        require(
            c["raw"]
            == sum(
                c[k]
                for k in ("first", "excluded_tie", "repeat", "preceded_by_opposite")
            ),
            "raw partition",
        )
    require(
        sum(c["raw"] for c in flow.values()) + len(groups["outside"]) == len(rows),
        "all rows",
    )
    return firsts, flow


def stock_quantity(stock, weight, price):
    n = int(weight * demand.NOTIONAL / Decimal(str(price)))
    if cap._board(stock) == "star":
        return n if n >= 200 else 0
    return n // 100 * 100


def prepare(day, firsts, table):
    old = {}
    flow = defaultdict(Counter)
    by_phase = [[] for _ in PHASES]
    for i, rows in enumerate(firsts):
        for r in rows:
            s = key(r)
            c = flow[f"{PHASES[i]}/{r.exchange}/{r.side}"]
            c["first"] += 1
            try:
                cap._exchange_stock(s, day)
            except ValueError:
                c["invalid_identity"] += 1
                continue
            state = demand.status(table, s)
            c[state] += 1
            if state != "positive":
                continue
            if s not in old:
                old[s] = (
                    stock_quantity(s, table[s], r.price)
                    if 0 < r.available <= r.ns
                    else 0
                )
                c["initial"] += old[s]
                c["first_price_unknown"] += int(not 0 < r.available <= r.ns)
            if not 0 < r.available <= r.ns or events.window(r.ns) <= r.ns + events.LAG:
                c["invalid_clock"] += 1
                continue
            n = cap._lot(s, math.floor(r.requested / r.price + 1e-8))
            c["demand_qty"] += n
            if not n:
                c["under_lot"] += 1
                continue
            c["stock_limited_qty"] += cap._lot(s, min(n, old[s]))
            limit, opp, upper = (
                round(x * 100) if math.isfinite(x) else 0
                for x in (r.limit, r.opposite, r.up)
            )
            if min(limit, opp) <= 0 or max(limit, opp) > upper:
                c["bad_quote"] += 1
                continue
            # Align to W16: non-crossing limit still consumes application capacity.
            c["non_crossing"] += int((limit - opp) * (1 if r.side == "buy" else -1) < 0)
            c["valid"] += 1
            c["valid_qty"] += n
            by_phase[i].append(Order(Terms(s, r.side, limit, upper), r.ns, n, i))
    for c in flow.values():
        require(
            c["first"] == c["invalid_identity"] + sum(c[k] for k in demand.STATES),
            "weights",
        )
        require(
            c["positive"]
            == sum(c[k] for k in ("invalid_clock", "under_lot", "bad_quote", "valid")),
            "request partition",
        )
    return old, by_phase, flow


def fee(gross, buy):
    return (gross * (9 if buy else 59) + 99999) // 100000


def prefix(old, prior, arm, cut):
    """Reconcile frozen prior orders once, excluding any current proposals."""
    require(arm in ARMS, "arm")
    left = dict(old)
    c = Counter()
    for order, n in prior:
        t = order.terms
        if arm == "cancel":
            c["cancelled"] += n
            continue
        left[t.stock] -= n
        buy = t.side == "buy"
        amount = t.limit_fen * n
        c["entry_" + t.side] += n
        c["debit" if buy else "credit"] += amount
        c["fees"] += fee(amount, buy)
        cost, cover, _ = demand.funds(t, n)
        c["frozen"] += cost
        boundary = BOUNDARY[order.phase]
        closed = (
            arm in ("isolate", "release")
            and order.ns + events.LAG + ACK < boundary
            and boundary + ACK < cut
        )
        if closed:
            c["closed_" + t.side] += n
            c["credit" if buy else "debit"] += amount
            c["fees"] += fee(amount, not buy)
            returned = (
                amount - fee(amount, False)
                if buy
                else cover - amount - fee(amount, True)
            )
            require(returned >= 0, "closing proceeds")
            if buy and arm == "isolate":
                c["isolated"] += returned
            else:
                c["returned"] += returned
        else:
            c["unclosed_" + t.side] += n
            c["reserved"] += cover
            c["unclosed_value"] += amount
            if not buy:
                upper = t.upper_fen * n
                require(cover == upper + fee(upper, True), "upper reserve")
    c["free"] = demand.BUDGET - c["frozen"] + c["returned"]
    require(
        c["free"]
        == demand.BUDGET
        + c["credit"]
        - c["debit"]
        - c["fees"]
        - c["reserved"]
        - c["isolated"]
        >= 0,
        "prefix cash",
    )
    c["old_left"] = sum(left.values())
    require(
        all(v >= 0 for v in left.values())
        and sum(old.values()) == c["old_left"] + sum(c["entry_" + s] for s in SIDES),
        "prefix stock",
    )
    require(
        sum(n for _, n in prior)
        == c["cancelled"]
        + sum(c[k + s] for k in ("closed_", "unclosed_") for s in SIDES),
        "prefix quantity",
    )
    return left, c


def propose(orders, left, free, opening):
    c = Counter()
    quantities = []
    for order in orders:
        t = order.terms
        side = t.side
        n = cap._lot(t.stock, min(left[t.stock], order.qty))
        q, cost, reserve = cap._fund(t, n, free, 90, 590)
        require(
            q == cap._lot(t.stock, q) and 0 <= q <= n <= order.qty and cost <= free,
            "ticket",
        )
        amount = q * t.limit_fen
        backup = q * t.upper_fen
        buy = side == "buy"
        require(
            reserve == (0 if buy else backup + fee(backup, True))
            and cost == reserve + fee(amount, buy) + (amount if buy else -amount),
            "application cash",
        )
        left[t.stock] -= q
        free -= cost
        quantities.append(q)
        c["requests"] += 1
        c["requested_" + side] += order.qty
        c["same_name_loss_" + side] += (
            cap._lot(t.stock, min(opening[t.stock], order.qty)) - n
        )
        c["stock_loss_" + side] += order.qty - n
        c["cash_loss_" + side] += n - q
        c["proposed_" + side] += q
        c["amount_" + side] += amount
        c["held"] += cost
        c["cover"] += reserve
        c["entry_fee"] += fee(amount, buy)
        c[
            "no_old"
            if not n
            else "no_cash"
            if not q
            else "partial"
            if q < order.qty
            else "whole"
        ] += 1
    c["free_after"] = free
    c["old_after"] = sum(left.values())
    c["proposed"] = sum(quantities)
    require(
        free >= 0
        and all(n >= 0 for n in left.values())
        and c["held"]
        == c["amount_buy"] - c["amount_sell"] + c["cover"] + c["entry_fee"],
        "frozen resources",
    )
    for s in SIDES:
        require(
            c["requested_" + s]
            == c["stock_loss_" + s] + c["cash_loss_" + s] + c["proposed_" + s],
            "attrition",
        )
    return quantities, c


def delta(orders, before, after):
    c = Counter()
    for o, a, b in zip(orders, before, after, strict=True):
        c["added"] += max(0, b - a)
        c["displaced"] += max(0, a - b)
        c["net_" + o.terms.side] += b - a
    require(
        sum(after) - sum(before) == c["added"] - c["displaced"], "matched difference"
    )
    return c


def pressure(old, by_phase):
    prior = []
    cancelled = []
    phases = {}
    for i, orders in enumerate(by_phase):
        cut = orders[0].ns if orders else (0, demand.CUT, demand.PM)[i]
        states = {}
        qty = {}
        for arm in ARMS:
            left, start = prefix(old, cancelled if arm == "cancel" else prior, arm, cut)
            qty[arm], stats = propose(orders, left, start["free"], old)
            require(
                start["free"] == stats["free_after"] + stats["held"]
                and start["old_left"] == stats["old_after"] + stats["proposed"],
                "current funding",
            )
            states[arm] = {"prefix": start, "applications": stats}
        a, b = (states[k]["prefix"] for k in ("isolate", "release"))
        require(
            b["free"] == a["free"] + a["isolated"] and b["old_left"] == a["old_left"],
            "matched prefix",
        )
        phases[PHASES[i]] = {
            "arms": states,
            "comparisons": {
                k: delta(orders, qty[x], qty[y])
                for k, x, y in (
                    ("hold_minus_cancel", "cancel", "hold"),
                    ("release_minus_isolate", "isolate", "release"),
                    ("release_minus_cancel", "cancel", "release"),
                )
            },
        }
        if i < 2:
            cancelled.extend(
                (o, n) for o, n in zip(orders, qty["cancel"], strict=True) if n
            )
            prior.extend((o, n) for o, n in zip(orders, qty["hold"], strict=True) if n)
    return phases
