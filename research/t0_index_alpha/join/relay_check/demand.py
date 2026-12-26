"""One frozen stream, with no later execution evidence and no hypothetical proceeds."""

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.ledger import events, run

from ..agreement import Terms
from ..reconcile import require

CUT = 40800 * 10**9
PM = 46800 * 10**9


@dataclass(frozen=True)
class Idea:
    exchange: str
    code: str
    side: str
    ns: int
    available: int
    price: float
    requested: float
    up: float
    limit: float
    opposite: float
    exit_ns: int


def first(rows):
    groups = defaultdict(list)
    early = set()
    for r in rows:
        if r.ns < CUT:
            early.add(r.code)
        else:
            groups[r.code].append(r)
    out = []
    detail = Counter()
    for group in groups.values():
        s = min(group, key=lambda x: x.ns)
        require(sum(x.ns == s.ns for x in group) == 1, "ambiguous first")
        require(
            s.side in ("buy", "sell") and min(s.price, s.requested, s.up) > 0, "demand"
        )
        detail["two_directions"] += len({x.side for x in group}) > 1
        detail["prior_signal"] += s.code in early
        detail["declared_available"] += 0 < s.available <= s.ns
        detail["assumed_one_second"] += s.available == s.ns - 10**9
        detail["declared_after_13"] += s.available >= PM
        detail["between_1120_1130"] += s.ns < events.relay.CLOSE_AM
        detail["after_13"] += s.ns >= PM
        detail["lunch"] += events.relay.CLOSE_AM <= s.ns < PM
        detail[s.exchange] += 1
        detail["outside_window"] += not events.window(s.ns)
        detail["exit_later"] += s.exit_ns > s.ns
        out.append(s)
    out.sort(key=lambda x: (x.ns, x.code, x.exchange, x.side))
    return (
        out,
        early,
        dict(
            detail,
            stock_days=len(out),
            late_rows=sum(map(len, groups.values())),
            earliest_ns=out[0].ns if out else None,
            latest_ns=out[-1].ns if out else None,
            min_declared_ns=min((x.available for x in out), default=None),
            max_declared_ns=max((x.available for x in out), default=None),
            real_ready_ns=None,
            order_sha=run.digest([vars(x) for x in out]),
        ),
    )


def candidates(key, rows, early, account, refs):
    out = []
    summary = Counter()
    for r in rows:
        c = r.code
        stock = cap._exchange_stock((r.exchange, c), date.fromisoformat(key))
        require(r.ns > account["stats"]["last_ack_ns"], "morning still in flight")
        available = account["old"].get(c, 0)
        summary["raw"] += r.requested
        summary["raw_" + r.side] += r.requested
        summary["before_stock_only"] += min(
            r.requested, (available + account["sold"].get(c, 0)) * r.price
        )
        summary["sold_overlap"] += account["sold"].get(c, 0) > 0
        amount = min(r.requested, available * r.price)
        summary["stock_only"] += amount
        if c in account["locked"]:
            summary["occupied"] += 1
            summary["occupied_amount"] += amount
            continue
        n = cap._lot(stock, min(available, math.floor(r.requested / r.price + 1e-8)))
        summary["round_loss"] += amount - n * r.price
        if not n:
            continue
        ref = refs[c]
        up = ref["limit_up_fen"]
        require(
            ref["exchange"] == r.exchange
            and ref["valid_prices"]
            and ref["halted"] is not True
            and abs(up / 100 - r.up) <= 0.005,
            "price disagreement",
        )
        cost = n * max(up / 100, r.up) * 1.00009
        summary["size"] += n * r.price
        summary["size_" + r.side] += n * r.price
        summary["shares_" + r.side] += n
        summary["fund"] += cost
        summary["fund_" + r.side] += cost
        summary["n_" + r.side] += 1
        if c in early:
            summary["would_filter"] += n * r.price
            summary["would_filter_count"] += 1
        if account["sold"].get(c, 0):
            summary["overlap_actual_sales"] += n * r.price
        lo = ref["limit_down_fen"]
        limit = round(r.limit * 100)
        opposite = round(r.opposite * 100)
        quoted = lo <= limit <= up and lo <= opposite <= up
        crosses = quoted and (
            limit >= opposite if r.side == "buy" else limit <= opposite
        )
        summary["quoted"] += quoted
        summary["marketable_at_declared_best"] += crosses
        summary["declared_non_crossing"] += quoted and not crosses
        summary["unpriced"] += not quoted
        if quoted:
            summary["declared_net_freeze"] += (
                n
                * (
                    limit * 1.00009
                    if r.side == "buy"
                    else up * 1.00009 - limit * 0.99941
                )
                / 100
            )
        if 0 < r.available <= r.ns and events.window(r.ns) > r.ns + events.LAG:
            out.append((r, n, up, quoted))
        else:
            summary["time_block"] += 1
    return out, summary


def allocate(rows, account, per_day, relay, quote=False):
    st = account["stats"]
    # All releases precede the first decision. The preceding overnight repair is fixed.
    cash = st["after"] if relay else st["before"]
    budget = st["left_fen"] if per_day else st["cap_fen"]
    old = Counter(account["old"])
    old.subtract(account["locked"])
    allocated = {}
    spent = reserved = 0
    for r, qty, up in rows:
        require(
            r.ns > st["last_ack_ns"] >= st["last_cash_ack_ns"]
            and 0 < r.available <= r.ns,
            "late or missing",
        )
        require(r.code not in allocated, "repeated first")
        qty = min(old[r.code], qty)
        # Full funding debits the whole repurchase cost even for a sell-first proposal.
        if quote:
            limit = round(r.limit * 100)
            side = r.side
        else:
            limit = up
            side = "buy"
        ticket = Terms((r.exchange, r.code), side, limit, up)
        n, cost, reserve = cap._fund(
            ticket, qty, min(budget, int(Decimal(str(cash)) * 100)) - spent, 90, 590
        )
        if r.side == "sell":
            expected = cap._cash_terms("sell", n * limit, n * up, 90, 590)[1]
            require((reserve if quote else cost) == expected, "sell reserve")
            reserved += expected
        spent += cost
        old[r.code] -= n
        require(
            spent <= budget and cash - spent / 100 >= -1e-7 and old[r.code] >= 0,
            "overcommit",
        )
        allocated[r.code] = (n, cost)
    return allocated, {
        "cash": cash,
        "budget_fen": budget,
        "used_fen": spent,
        "sell_cover_fen": reserved,
        "proposed": sum(n > 0 for n, _ in allocated.values()),
        "shares": sum(n for n, _ in allocated.values()),
        "plan_rmb": sum(allocated[r.code][0] * r.price for r, _, _ in rows),
        "remaining_fen": budget - spent,
        "conditional_free": cash - spent / 100,
    }


def compare(rows, account, per_day, quote=False):
    a, before = allocate(rows, account, per_day, False, quote)
    b, after = allocate(rows, account, per_day, True, quote)
    delta = Counter(
        {
            f"{k}_{s}": 0
            for k in ("additional", "displaced")
            for s in ("names", "shares", "rmb")
        }
    )
    for r, _, _ in rows:
        change = b[r.code][0] - a[r.code][0]
        if change:
            k = "additional" if change > 0 else "displaced"
            delta[k + "_names"] += 1
            delta[k + "_shares"] += abs(change)
            delta[k + "_rmb"] += abs(change) * r.price
    require(
        after["shares"] - before["shares"]
        == delta["additional_shares"] - delta["displaced_shares"],
        "delta",
    )
    return {
        "without": before,
        "with_receipts": after,
        "delta": delta,
        "filled": None,
        "proceeds": None,
    }
