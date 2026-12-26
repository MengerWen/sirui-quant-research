"""Paired evidence for two event-clock conventions, with unchanged raw receipt times."""

import argparse
import json
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path

from .after_pages import BIN, DAYS, EXEC, MODEL, ROOTS, SUMS, TIMES, S, freeze, library
from .close_audit import window
from .seal import digest, fingerprint, require

MODES = ("original", "exit_after", "both_after")
LEGS = ("entry", "exit")
ARMS = ("T", "D", "B")


def batches(lib, day, c, d, body):
    """Retain the entire first qualifying receipt batch, including any same-R ambiguity."""
    times = []
    counts = Counter()
    a, end = d + 3 * S, d + 6 * S
    require(not body or body.endswith("\n"), "truncated")
    for line in body.splitlines(True):
        z = line[:-1].split("\t")
        require(len(z) == 44 and z[0] == c, "page identity")
        e = lib.m.stamp(z[1], day)
        require(d <= e < end, "event range")
        r = None if z[2] in ("", "NULL", r"\N", "0") else lib.m.stamp(z[2], day)
        counts["event_equal" if e == a else "event_before" if e < a else "event_after"] += 1
        counts[
            "missing"
            if not r
            else "reverse"
            if e >= r
            else "early"
            if r < a
            else "late"
            if r > end
            else "right_edge"
            if r == end
            else "arrival"
            if r == a
            else "inside"
        ] += 1
        times.append((e, r, line))
    first = min((r for e, r, _ in times if r and a < e < r <= end), default=None)
    if not times:
        counts["empty_page_leg"] += 1
    elif first is None:
        counts["no_after_batch"] += 1
    if first is not None:
        counts["first_after_batches"] += 1
        counts["ambiguous_after_batches"] += sum(d < e < first for e, r, _ in times if r == first) > 1
    # An unclocked row anywhere invalidates the original page, even if another frame qualifies.
    return "".join(line for e, r, line in times if not r or r == first or (e > a and r <= e)), counts


def clocks(lib, day, c, parts):
    sliced, counts = zip(
        *(batches(lib, day, c, d, s) for d, s in zip(TIMES, parts, strict=True)), strict=True
    )
    base = lib.r.books(day, c, parts)
    strict = lib.r.books(day, c, sliced)
    for i, d in enumerate(TIMES):
        for name, b in (("original", base[i]), ("strict", strict[i])):
            counts[i][name + "_" + b["reason"]] += 1
            if b["reason"] == "ok":
                kind = window({"event_ns": b["e"], "received_ns": b["r"], "official": True}, d)
                require(name == "original" or kind == "after", "strict clock")
                counts[i][name + "_ok_" + kind] += 1
        counts[i]["joint_book"] += base[i]["reason"] == strict[i]["reason"] == "ok"
    return {"original": base, "exit_after": [base[0], strict[1]], "both_after": strict}, counts


def resolved(z):
    return z["order"]["n"] is not None and all(
        leg is None or leg["filled"] is not None for leg in (z["result"][s] for s in LEGS)
    )


def amounts(z):
    require(resolved(z), "unobserved")
    x = z["result"]
    a, b = x["entry"], x["exit"]
    q = a["filled"] if a else 0
    sold = b["filled"] if b else 0
    cost = a["gross_fen"] * 100009 if a else 0
    credit = b["gross_fen"] * 99941 if b else 0
    pending = Fraction(cost * x["pending"], q) if q else 0
    require(q == sold + x["pending"] and 0 <= sold <= q, "conservation")
    return q, sold, credit - cost + pending, pending


def compare(rows, mode):
    """Subtract within identical resolved intents only. Exact average-cost decomposition."""
    n = Counter()
    price = size = change = carry = cash = Fraction(0)
    for pair in rows:
        a, b = pair["original"], pair[mode]
        if not (resolved(a) and resolved(b)):
            n["excluded_unknown"] += 1
            continue
        n["supported"] += 1
        q0, s0, v0, p0 = amounts(a)
        q1, s1, v1, p1 = amounts(b)
        common = min(s0, s1)
        n.update(
            original_entry=q0,
            alternate_entry=q1,
            original_sold=s0,
            alternate_sold=s1,
            common_sold=common,
            original_only=s0 - common,
            alternate_only=s1 - common,
            original_pending=q0 - s0,
            alternate_pending=q1 - s1,
        )
        u0, u1 = (Fraction(v, s) if s else 0 for v, s in ((v0, s0), (v1, s1)))
        price += common * (u1 - u0)
        size += (s1 - common) * u1 - (s0 - common) * u0
        change += v1 - v0
        carry += p1 - p0
        cash += v1 - p1 - v0 + p0
    require(change == price + size and change - carry == cash, "paired identity")
    return dict(
        counts=dict(n),
        **{
            k: float(v / 10**7) if n["supported"] else None
            for k, v in {
                "common_price_yuan": price,
                "quantity_yuan": size,
                "paired_delta_yuan": change,
                "pending_cost_delta_yuan": carry,
                "cash_delta_yuan": cash,
            }.items()
        },
    )


def audit(t):
    require(t["entry_filled"] >= t["exit_filled"] == t["matched_shares"], "quantity")
    for side, rate in zip(LEGS, (9, 59), strict=True):
        require(t[side + "_fee_1e7"] == t.get(side + "_gross_fen", 0) * rate, "fees")
    require(
        t["entry_filled"] == t["exit_filled"] + t["pending_shares"]
        and t["submitted_shares"]
        == t["entry_filled"]
        + t["entry_depth_loss"]
        + t["entry_limit_loss"]
        + t.get("unknown_entry_shares", 0)
        and t["pending_shares"]
        == t.get("odd_shares", 0)
        + t["exit_depth_loss"]
        + t["exit_limit_loss"]
        + t.get("unknown_exit_shares", 0)
        and t["fees_1e7"] == t["entry_fee_1e7"] + t["exit_fee_1e7"],
        "ledger",
    )
    v = (t.get("exit_gross_fen", 0) - t.get("entry_gross_fen", 0)) * 100000 - t["fees_1e7"]
    require(abs(v / 10**7 - ((t["matched_yuan"] or 0) - t["pending_cost_yuan"])) < 1e-6, "cash")


def reduce_arm(lib, rows, expected):
    out = {}
    for mode in MODES:
        z = [v[mode] for v in rows]
        agg = lib.r.additional(z)
        t = agg["totals"]
        audit(t)
        if mode == "original":
            require(
                all(
                    t.get(k, 0) == expected["totals"].get(k, 0)
                    for k in t.keys() | expected["totals"].keys()
                    if not k.endswith("_yuan") and "window" not in k
                )
                and agg["leg_reasons"] == expected["leg_reasons"]
                and agg["prior_reasons"] == expected["prior_reasons"],
                "baseline drift",
            )
        for k in list(t):
            if "window" in k or "stress" in k or "tick" in k:
                del t[k]
        t["known_pending_shares"] = t["pending_shares"] - t.get("unknown_exit_shares", 0)
        t["fully_resolved_keys"] = sum(map(resolved, z))
        t["pending_mark_yuan"] = None
        agg["filled_by_event"] = {}
        for i, s in enumerate(LEGS):
            counts = Counter()
            for row in z:
                hit = row["result"][s]
                if hit and hit["filled"]:
                    book = row["books"][i]
                    kind = window(
                        {"event_ns": book["e"], "received_ns": book["r"], "official": True}, TIMES[i]
                    )
                    counts[kind] += hit["filled"]
            require(sum(counts.values()) == t[s + "_filled"], "event totals")
            agg["filled_by_event"][s] = dict(counts)
        out[mode] = agg
        if mode != "original":
            agg["common_vs_original"] = compare(rows, mode)
    return out


def run(lib, roots=ROOTS):
    orders, parts, records, u = freeze(lib, roots)
    daily = defaultdict(list)
    stats = {day: {s: Counter() for s in LEGS} for day in DAYS}
    private = []
    for k, item in zip(orders, records, strict=True):
        day, c = k
        books, counters = clocks(lib, day, c, parts[k])
        require(books["original"] == item["books"], "first frame")
        for s, v in zip(LEGS, counters, strict=True):
            stats[day][s].update(v)
        o = orders[k]
        require(o["intents"].keys() == item["arms"].keys() <= set(ARMS), "arm identity")
        for arm, order in sorted(o["intents"].items()):
            results = {name: lib.m.replay(lib.rp, order, b) for name, b in books.items()}
            require(results["original"] == item["arms"][arm], "original replay")
            daily[day, arm].append(
                {
                    name: {
                        "principal": order["principal"],
                        "order": order,
                        "window": None,
                        "quotes": o["quotes"],
                        "books": books[name],
                        "result": x,
                    }
                    for name, x in results.items()
                }
            )
            private.append(
                {
                    "day": day,
                    "code": c,
                    "arm": arm,
                    "order": order,
                    "clocks": {
                        mode: [{key: b.get(key) for key in ("e", "r", "reason")} for b in pair]
                        for mode, pair in books.items()
                    },
                    "results": results,
                }
            )
    table = {
        day: {arm: reduce_arm(lib, daily[day, arm], u["daily"][day][arm]) for arm in ARMS}
        for day in DAYS
    }
    total = {
        arm: reduce_arm(lib, [z for d in DAYS for z in daily[d, arm]], u["arms"][arm]) for arm in ARMS
    }
    return {
        "version": "xshe_after_v1",
        "reader": {
            name: digest(Path(__file__).with_name(name))
            for name in ("after_compare.py", "after_pages.py", "seal.py", "close_audit.py")
        },
        "summaries": {str(k): v for k, v in SUMS.items()},
        "model": MODEL,
        "execution": EXEC,
        "source": SUMS[27],
        "prior": u["prior"],
        "details_sha256": fingerprint(private),
        "keys": len(orders),
        "requests": len(private),
        "clocks": stats,
        "daily": table,
        "arms": total,
        "account_net": None,
        "trading_eligible": False,
        "queries": 0,
    }, private


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("archive", type=Path)
    args = cli.parse_args()
    binary = ROOTS[25] / "depth_page"
    require(binary.resolve() == binary and digest(binary) == BIN, "native identity")
    try:
        report, _ = run(library(args.archive, binary))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SystemExit("offline verification stopped: " + type(exc).__name__) from None
    print(json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    main()
