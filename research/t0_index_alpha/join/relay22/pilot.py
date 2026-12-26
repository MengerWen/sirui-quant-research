"""Only consume signed structured W25 files, never page contents."""

from collections import Counter
from fractions import Fraction
from pathlib import Path

from exec import tail_book, tail_manifest
from exec.relay_evidence import checked

from research.t0_index_alpha.factor import reserve, tail_plan
from research.t0_index_alpha.join.after.launch import require
from research.t0_index_alpha.join.relay21.adapter import ARMS, CENT

OUT = Path("/tmp/wenjie-t0ia-exec-w25")
LAG = 50_000_000


def align(plan, d, doc):
    x = checked(OUT / "plan.json", plan["w25_plan"])
    pin = x["days"][d]["sha256"]
    source = checked(OUT / (d + ".orders.json"), pin)
    orders, pages = tail_manifest.pilot(d, doc, tail_plan.pages)
    require(
        source["registration"] == x["registration"]
        and orders == source["orders"]
        and all(len(page["render"] or "") in (0, 64) for page in source["pages"])
        and pages
        == [
            {k: v for k, v in page.items() if k != "render"} for page in source["pages"]
        ],
        "pilot terms",
    )
    return pin, orders


def ack(leg, mode, d):
    r, e = leg["r"], leg["e"]
    require(
        (d if mode == "base" else d + 3 * 10**9) < e < r <= d + 6 * 10**9
        and r >= d + 3 * 10**9
        and leg["ack"] == r + LAG,
        "clock",
    )
    return leg["ack"]


def money(o, z):
    t = Counter(z["values"])
    tail_book.audit(t)
    q, up = o["qty"], o["up"]
    e, x = z["entry"], z["exit"]
    require(
        t["requested"] == q
        and t["full_reserve_fen"] == o["cover"]
        and z["sellable"] is z["terminal"] is None,
        "pilot key",
    )
    out = {
        "q": q,
        "locked": o["cover"] * CENT,
        "cancel": None,
        "cover": None,
        "actual_available": None,
    }
    if e["filled"] is None:
        require(t["open_unknown"] == q and x is None, "unknown entry")
        return out
    n = e["filled"]
    require(
        n == t["opened"]
        and t["open_gross_fen"] == e["gross_fen"] >= n * o["sell"]
        and t["reserve_1e7"] == n * up * 100009,
        "open",
    )
    out["entry_ack"] = ack(e, z["mode"], o["ns"])
    out["cancel"] = [out["entry_ack"], (o["cover"] - t["reserve_fen"]) * CENT]
    out.update(
        credit=e["gross_fen"] * 99941,
        open_q=n,
        unfilled=q - n,
        pending=t["known_pending"],
        unknown=t["exit_unknown"],
        pending_reserve=t["known_liability_1e7"],
        unresolved_reserve=t["unresolved_reserve_1e7"],
    )
    if x["filled"] is None:
        require(t["exit_unknown"] == t["buy_lots_shares"], "unknown exit")
        return out
    k = x["filled"]
    require(k == t["closed"] and x["gross_fen"] == t["close_gross_fen"], "exit")
    if t["buy_submitted"]:
        a = ack(x, z["mode"], o["ends"][z["horizon"]])
        require(
            a > out["entry_ack"] and x["gross_fen"] <= k * z["limit"] <= k * up,
            "cover terms",
        )
        out["exit_ack"] = a
    if k:
        net = Fraction(out["credit"] * k, n) - x["gross_fen"] * 100009
        require(net == Fraction(x["matched_num"], x["matched_den"]), "matched")
        # Original W25 prorates the seller credit. Never release profits or unpaired sales.
        released = t["covered_reserve_1e7"] + min(0, net.__floor__())
        require(0 <= released <= k * up * 100009, "budget release")
        out.update(cover=[a, released], k=k, debit=x["gross_fen"] * 100009)
    return out


def verified(plan, d, pin, orders):
    path = OUT / d
    day = checked(path / "daily.json", plan["w25_days"][d])
    require(day["plan"] == plan["w25_plan"] and day["orders"] == pin, "day")
    limits = checked(path / "limits.json", day["limits"])
    r = checked(path / "receipts.json", day["receipts"])
    require(
        r["eligible"] is False
        and r["frames"] == day["frames"]
        and limits["orders"] == r["orders"] == pin
        and r["limits"] == day["limits"],
        "receipt identity",
    )
    quotes = {(i, h): q for q in limits["quotes"] for i, h in q["links"]}
    require(
        len(r["rows"]) == len(orders) * 4 and len(quotes) == 3 * len(orders), "count"
    )
    data = {(x["idx"], x["mode"], x["horizon"]): x for x in r["rows"]}
    for mode in plan["modes"]:
        for h in plan["endpoints"]:
            keys = {}
            stats = Counter()
            for o in orders:
                i = o["idx"]
                z = data[i, mode, h]
                require(
                    z["entry"] == data[i, mode, "60m"]["entry"],
                    "mutually exclusive exits",
                )
                quote = quotes[i, h]
                require(
                    quote["d"] == o["ends"][h]
                    and quote["quote"]["ask"] == z["limit"]
                    and quotes[i, "open"]["d"] == o["ns"],
                    "limit",
                )
                if z["limit"]:
                    require(
                        quote["quote"]["e"] < quote["quote"]["r"] <= quote["d"],
                        "lookahead",
                    )
                keys[i] = money(o, z)
                stats.update(z["values"])
                stats["quote_absent"] += int(not z["limit"])
            name = mode + "_" + h
            require(
                dict(stats)
                == day["results"][name]["all"]
                | {"quote_absent": stats["quote_absent"]},
                "pilot sums",
            )
            yield name, keys, stats


def flow(rows, events, i, policy):
    """Only exact unchanged requests qualify for conditional release."""
    _, direction, budget, _ = ARMS[i]
    free = budget * CENT
    queue = []
    stats = Counter()
    trace = []
    seen = set()
    for idx, x in enumerate(rows):
        p = x["pre"]
        code = p["market"], p["code"]
        require(code not in seen, "same stock")
        seen.add(code)
        t = p["ns"]
        while queue and queue[0][0] <= t:
            _, credit, kind = queue.pop(0)
            free += credit
            stats[kind] += credit
        require(0 <= free <= budget * CENT, "cash prefix")
        q, cost, *_ = reserve.order(p, "q", direction, "full", free // CENT)
        orig = x["arms"][i][0]
        if policy == "isolated":
            require(q == orig, "immutable allocation")
        require(0 <= q <= p["q"] <= p["demand"], "old stock")
        free -= cost * CENT
        side = p["side"]
        stats.update(debit=cost * CENT, qty=q, orders=int(q > 0))
        stats[side + "_qty"] += q
        stats[side + "_added"] += max(q - orig, 0)
        stats[side + "_displaced"] += max(orig - q, 0)
        stats["changed"] += int(q != orig)
        trace.append([idx, t, q, cost, free, stats["cancel"], stats["cover"]])
        ev = events.get(idx)
        if ev and q == ev["q"]:
            stats["exact"] += 1
            for kind in ("cancel", "cover"):
                if (
                    ev[kind]
                    and policy != "isolated"
                    and (kind != "cover" or policy == "relay")
                ):
                    at, credit = ev[kind]
                    require(at > t and credit >= 0, "release order")
                    queue.append((at, credit, kind))
            queue.sort()
        elif q:
            stats["unmodelled"] += 1
    require(
        free == budget * CENT + stats["cancel"] + stats["cover"] - stats["debit"]
        and free >= 0,
        "conservation",
    )
    stats["free_after_last"] = free
    return stats, trace


def contrast(rows, events, i):
    hits = Counter()
    for j, ev in events.items():
        q = rows[j]["arms"][i][0]
        hits["intersect"] += int(q > 0)
        hits["same_quantity"] += int(q == ev["q"])
        hits["intersect_qty"] += min(q, ev["q"])
        if q != ev["q"] or not ev["cover"]:
            continue
        at, amount = ev["cover"]
        hits["cover_events"] += 1
        hits["conditional_amount"] += amount
        later = [
            x["pre"]
            for x in rows
            if x["pre"]["ns"] >= at
            and x["pre"]["q"]
            and (i >= 2 or x["pre"]["side"] == "sell")
        ]
        hits["with_later"] += bool(later)
        hits["later_pairs"] += len(later)
        hits["later_buy_pairs"] += sum(p["side"] == "buy" for p in later)
        hits["in_50ms"] += sum(at - LAG <= x["pre"]["ns"] < at for x in rows)
    paths = {k: flow(rows, events, i, k) for k in ("isolated", "cancel", "relay")}
    for a, b in (("isolated", "cancel"), ("cancel", "relay")):
        for x, y in zip(paths[a][1], paths[b][1], strict=True):
            hits[b + "_increment"] += max(0, y[2] - x[2])
            hits[b + "_squeeze"] += max(0, x[2] - y[2])
    return {
        "counts": hits,
        "arms": {k: v[0] for k, v in paths.items()},
        "actual_change": None,
    }, {k: v[1] for k, v in paths.items()}
