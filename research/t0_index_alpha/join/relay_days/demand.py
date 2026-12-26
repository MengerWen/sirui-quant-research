"""Ordered first requests. No receipt, depth, replacement or exit inferred."""

import math
from collections import Counter, defaultdict
from decimal import Decimal

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.capacity import projection
from research.t0_index_alpha.ledger import events

from ..agreement import Terms
from ..reconcile import require
from ..relay_check.demand import CUT, PM

BUDGET = 300_000_000
NOTIONAL = 97_000_000
STATES = ("positive", "zero", "null", "no_row", "no_day")


def window(ns):
    if not events.window(ns):
        return "outside"
    return "morning" if ns < CUT else "pre_lunch" if ns < PM else "afternoon"


def first(rows, early):
    groups = defaultdict(list)
    for r in rows:
        groups[r.exchange, r.code].append(r)
    out = []
    stats = Counter(rows=len(rows), stock_days=len(groups))
    for stock, group in groups.items():
        times = Counter(r.ns for r in group)
        t = min(times)
        stats["conflict_times"] += sum(n > 1 for n in times.values())
        stats["two_sides"] += len({r.side for r in group}) > 1
        stats["morning_overlap"] += stock in early
        if times[t] > 1:
            stats["first_conflicts"] += 1
            continue
        r = next(v for v in group if v.ns == t)
        require(
            r.side in ("buy", "sell")
            and all(math.isfinite(v) and v > 0 for v in (r.price, r.requested)),
            "demand",
        )
        stats[r.side] += 1
        stats["raw_" + r.side] += r.requested
        stats["first_" + r.exchange] += 1
        stats["assumed_1s"] += r.available == t - 10**9
        stats["exit_" + window(r.exit_ns)] += 1
        stats["exit_after"] += r.exit_ns > r.ns
        stats["time_" + str(t // (900 * 10**9))] += 1
        out.append(r)
    out.sort(key=lambda x: (x.ns, x.code, x.exchange, x.side))
    return out, stats


def status(table, stock):
    if table is None:
        return "no_day"
    if stock not in table:
        return "no_row"
    w = table[stock]
    return "null" if w is None else "positive" if w > 0 else "zero"


def lots(r, stock, weight):
    # At the first reference price only, not a reconstructed opening position.
    old = cap._lot(stock, int(weight * NOTIONAL / Decimal(str(r.price))))
    return cap._lot(stock, min(old, math.floor(r.requested / r.price + 1e-8)))


def funds(ticket, n):
    amount = n * ticket.limit_fen
    cost, cover, fee = cap._cash_terms(
        ticket.side, amount, n * ticket.upper_fen, 90, 590
    )
    # The closing sell fee uses an unchanged price sensitivity, never future prices.
    fee += (
        cap._ceil_fee(amount, 590)
        if ticket.side == "buy"
        else cover - n * ticket.upper_fen
    )
    return cost, cover, fee


def allocate(orders, exhaust):
    used = 0
    stats = Counter()
    for ticket, n, overlap in orders:
        side = ticket.side
        if exhaust and overlap:
            stats["stress_excluded_" + side] += n
            continue
        need, cover, fees = funds(ticket, n)
        q, cost, reserve = cap._fund(ticket, n, BUDGET - used, 90, 590)
        require(0 <= q <= n and funds(ticket, q)[:2] == (cost, reserve), "funding")
        used += cost
        require(used <= BUDGET, "budget")
        stats["need_" + side] += need
        stats["used_" + side] += cost
        stats["request_" + side] += n
        stats["proposed_" + side] += q
        stats["clipped_" + side] += int(q < n)
        stats["full_cover"] += cover
        stats["reserved"] += reserve
        stats["two_leg_fee_proxy"] += fees
        stats["proposed_two_leg_fee_proxy"] += funds(ticket, q)[2]
    required = stats["need_buy"] + stats["need_sell"]
    stats.update(
        {
            "required": required,
            "used": used,
            "over_cap": int(required > BUDGET),
            "above_cap_fen": max(0, required - BUDGET),
            "active": int(required > 0),
            "min_for_admitted": used,
            "receipt_if_half_busy": max(0, used - BUDGET // 2),
            "receipt_if_all_busy": used,
            "half_short": int(used > BUDGET // 2),
        }
    )
    return stats


def estimate(day, rows, early, table):
    counts = Counter()
    orders = []
    for r in rows:
        stock = (r.exchange, r.code)
        try:
            cap._exchange_stock(stock, day)
        except ValueError:
            counts["invalid_identity"] += 1
            continue
        st = status(table, stock)
        counts[st] += 1
        counts[st + "_" + r.side] += 1
        counts["raw_" + st] += r.requested
        if st != "positive":
            continue
        n = lots(r, stock, table[stock])
        if not n:
            counts["under_lot"] += 1
            continue
        counts["nominal_" + r.side] += n
        counts["nominal_rmb"] += n * r.price
        if not (0 < r.available <= r.ns and events.window(r.ns) > r.ns + events.LAG):
            counts["invalid_clock"] += 1
            continue
        if not all(math.isfinite(x) and x > 0 for x in (r.limit, r.opposite, r.up)):
            counts["missing_quote"] += 1
            continue
        limit, opposite, up = (round(x * 100) for x in (r.limit, r.opposite, r.up))
        if min(limit, opposite) <= 0 or max(limit, opposite) > up:
            counts["invalid_quote"] += 1
            continue
        if (limit - opposite) * (1 if r.side == "buy" else -1) < 0:
            counts["non_crossing"] += 1
        orders.append((Terms(stock, r.side, limit, up), n, stock in early))
    require(
        sum(counts[k] for k in STATES) + counts["invalid_identity"] == len(rows),
        "coverage",
    )
    if table is None:
        return {"coverage": counts, "base": None, "exhausted": None}
    base = allocate(orders, False)
    stress = allocate(orders, True)
    require(stress["required"] <= base["required"], "exhaustion stress")
    return {"coverage": counts, "base": base, "exhausted": stress}


def reduce_day(day, ideas, tables):
    groups = defaultdict(list)
    for r in ideas:
        groups[window(r.ns)].append(r)
    early = {(r.exchange, r.code) for r in groups["morning"]}
    result = {}
    for phase in ("morning", "pre_lunch", "afternoon"):
        prior = set() if phase == "morning" else early
        rows, signals = first(groups[phase], prior)
        result[phase] = {
            "signals": signals,
            "sources": {k: estimate(day, rows, prior, t) for k, t in tables.items()},
        }
    return {
        "prior": str(projection.PREV[day]),
        "outside": len(groups["outside"]),
        "periods": result,
    }
