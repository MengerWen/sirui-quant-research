"""Fixed decision phases. Keep the signed entry and never substitute an exit quote."""

import json
import subprocess
from collections import Counter
from itertools import combinations

from . import after_compare as ac
from .phase_inputs import ARMS, DECISIONS, D, S, require

PAIRS = tuple(combinations(ARMS, 2))


def lines(lib, key, body, start, end):
    day, c = key
    require(not body or body.endswith("\n"), "truncation")
    result = []
    for line in body.splitlines(True):
        z = line[:-1].split("\t")
        require(len(z) == 44 and z[0] == c, "key")
        e = lib.m.stamp(z[1], day)
        require(start <= e < end, "page")
        result.append((e, line))
    return result


def quote(lib, key, prior, d):
    if prior is None:
        return {"price": None, "reason": "missing_page"}
    eligible = "".join(s for e, s in prior if d - 3 * S <= e < d)
    q = lib.m.latest((*key, d), eligible.encode("ascii"))
    if q["price"] is not None:
        require(d - 3 * S <= q["e"] < q["r"] <= d and q["reason"] == "ok", "decision")
    return q


def lock(lib, pre, entries):
    require(set(pre) == {k[:2] for k in entries}, "opening axis")
    rows = {k: lines(lib, k, v, D - 6 * S, D) if v is not None else None for k, v in pre.items()}
    quotes = {m: {k: quote(lib, k, v, d) for k, v in rows.items()} for m, d in DECISIONS.items()}
    intents = []
    for k, a in sorted(entries.items()):
        n = a["filled"]
        if n:
            require(a["ack"] <= min(DECISIONS.values()), "late entry")
        intents.append(
            {
                "key": list(k),
                "entry": a,
                "qty": None if n is None else n // 100 * 100,
                "decisions": {
                    m: {
                        "decision_ns": d,
                        "quote": {f: v for f, v in quotes[m][k[:2]].items() if f != "counts"},
                        "ready_ns": None,
                    }
                    for m, d in DECISIONS.items()
                },
            }
        )
    return intents, rows, quotes


def select(lib, k, prior, post, d):
    if prior is None and d < D or post is None:
        return None, Counter(missing_page=1)
    packet = "".join(line for e, line in (prior or []) + post if d <= e < d + 6 * S)
    first, count = ac.batches(lib, *k, d, packet)
    count["same_eligible"] = 0
    count["later_eligible"] = 0
    for line in packet.splitlines():
        z = line.split("\t")
        e = lib.m.stamp(z[1], k[0])
        if z[2] not in ("", "NULL", r"\N", "0"):
            r = lib.m.stamp(z[2], k[0])
            if d + 3 * S <= e < r <= d + 6 * S:
                count["same_eligible" if e == d + 3 * S else "later_eligible"] += 1
    return "".join(s[7:] for s in first.splitlines(True)), count


def decode(binary, jobs):
    payload = b"".join(
        json.dumps([k[0], DECISIONS[m], body]).encode() + b"\n"
        for (m, k), (body, _) in jobs.items()
        if body is not None
    )
    raw = subprocess.run([binary], input=payload, capture_output=True, check=True).stdout.splitlines()
    answers = iter(raw)
    for (m, k), (body, count) in jobs.items():
        if body is None:
            yield m, k, {"reason": "missing_page"}, count
            continue
        b = json.loads(next(answers))
        require(b["rows"] == body.count("\n"), "batch length")
        d = DECISIONS[m]
        if b["reason"] == "ok":
            require(d + 3 * S < b["e"] < b["r"] <= d + 6 * S, "strict")
            for side in ("ask", "bid"):
                levels = b[side]
                require(len(levels) == 10, "depth")
                if any((p or n) and i and not levels[i - 1][0] for i, (p, n) in enumerate(levels)):
                    b["reason"] = "gap"
        yield m, k, b, count
    require(next(answers, None) is None, "extra result")


def settle(lib, old, q, book):
    entry = old["results"]["original"]["entry"]
    n = old["order"]["n"]
    opened = entry["filled"] if entry else (0 if n == 0 else None)
    result = {"entry": entry, "exit": None, "net": None, "stress": None, "pending": opened}
    if opened and opened >= 100:
        hit = lib.m.leg(lib.rp, book, False, q["price"], opened // 100 * 100)
        result["exit"] = hit
        if hit["filled"] is not None:
            result["pending"] -= hit["filled"]
            require(
                hit["ack"] == book["r"] + 50000000 and hit["gross_fen"] >= hit["filled"] * q["price"],
                "exit",
            )
            if result["pending"] == 0:
                net = hit["gross_fen"] * 99941 - entry["gross_fen"] * 100009
                result.update(net=net, stress=net - opened * 200000)
    return result


def scenario(old, q, x):
    order = dict(old["order"], sell=q["price"])
    return {
        "order": order,
        "result": x,
        "principal": order["principal"],
        "window": None,
        "quotes": [{"reason": "fixed"}, q],
    }


def reduce_arm(lib, group, mode):
    rows = [x[mode] for x in group.values()]
    stats = lib.r.additional(rows)
    t = stats["totals"]
    ac.audit(t)
    fields = [
        "keys",
        "below_lot",
        "unpriced",
        "opened",
        "unopened",
        "submitted_shares",
        "entry_filled",
        "entry_fee_1e7",
        "entry_gross_fen",
        "exit_filled",
        "exit_gross_fen",
        "exit_fee_1e7",
        "fees_1e7",
        "exit_limit_loss",
        "exit_depth_loss",
        "exit_partial",
        "odd_shares",
        "pending_shares",
        "unknown_exit_shares",
        "unknown_entry_shares",
        "matched_shares",
    ]
    out = {k: t.get(k, 0) for k in fields}
    out.update(
        matched_yuan=t["matched_yuan"],
        matched_tick_yuan=t["matched_tick_yuan"],
        pending_cost_yuan=t["pending_cost_yuan"],
    )
    out["priced_keys"] = sum(z["order"]["sell"] is not None for z in rows)
    out["exit_requested_shares"] = sum(
        ((z["result"]["entry"] or {}).get("filled") or 0) // 100 * 100
        for z in rows
        if z["order"]["sell"] is not None
    )
    out["known_pending"] = t["pending_shares"] - out["unknown_exit_shares"]
    out["cash_delta_1e7"] = out["exit_gross_fen"] * 99941 - out["entry_gross_fen"] * 100009
    out["break_even_1e7"] = -out["cash_delta_1e7"] if out["pending_shares"] else None
    reasons = stats["leg_reasons"]["exit"]
    out["exit_reasons"] = {
        r: reasons[r]
        for r in (
            "no_limit",
            "no_frame",
            "missing_page",
            "not_attempted",
            "partial",
            "full",
            "outside_limit",
            "no_quote",
            "same_r",
            "basis",
            "crossed",
            "invalid_depth",
            "gap",
            "unknown_clock",
            "clock_invalid",
            "stale_event",
            "excess_depth",
            "conflict",
        )
    }
    require(sum(out["exit_reasons"].values()) == out["keys"], "exit reason")
    return out


def contrast(group, left, right):
    pairs = [{"original": v[left], "alternate": v[right]} for v in group.values()]
    x = ac.compare(pairs, "alternate")
    t = x["counts"]
    delta = x["paired_delta_yuan"]
    x["paired_tick_delta_yuan"] = (
        None if delta is None else delta - 0.02 * (t["alternate_sold"] - t["original_sold"])
    )
    x["both_positive"] = sum(
        ac.resolved(a) and ac.resolved(b) and min(ac.amounts(a)[1], ac.amounts(b)[1]) > 0
        for a, b in ((v[left], v[right]) for v in group.values())
    )
    if not x["both_positive"]:
        x["common_price_yuan"] = None
    return x


def positions(group, mode):
    holds = {}
    unknown = {}
    known = {}
    for c, z in group.items():
        row = z[mode]
        pending = row["result"]["pending"]
        if pending:
            holds[c] = pending
        uncertain = 0
        if not ac.resolved(row):
            uncertain = pending // 100 * 100 if pending else None
            unknown[c] = uncertain
        if pending and pending > uncertain:
            known[c] = pending - uncertain
    return {"holdings": holds, "unknown": unknown, "known": known}


def difference(left, right, cash):
    a, b = left["holdings"], right["holdings"]
    delta = {c: v for c in sorted(a.keys() | b.keys()) if (v := a.get(c, 0) - b.get(c, 0))}
    common = sum(min(a[c], b.get(c, 0)) for c in a)
    absolute = sum(map(abs, delta.values()))
    require(2 * common + absolute == sum(a.values()) + sum(b.values()), "netting")
    holes = left["unknown"].keys() | right["unknown"].keys()
    return delta, {
        "common_shares": common,
        "difference_keys": len(delta),
        "signed_shares": sum(delta.values()),
        "absolute_shares": absolute,
        "cash_difference_1e7": cash,
        "break_even_difference_1e7": -cash if delta else None,
        "unresolved_keys": len(holes),
        "missing_price_and_unknown": len(holes & delta.keys()),
    }


def reduce_groups(lib, groups):
    modes = ("original", "exit_after", *DECISIONS)
    totals = {m: {arm: reduce_arm(lib, g, m) for arm, g in groups.items()} for m in modes}
    comparisons = {}
    for a, g in groups.items():
        comparisons[a] = {
            left + "_to_" + right: contrast(g, left, right)
            for left, right in combinations(modes, 2)
            if right in DECISIONS
        }
    return totals, comparisons


def marks(groups, totals):
    private = {}
    summary = {}
    for m, arms in totals.items():
        state = {a: positions(groups[a], m) for a in ARMS}
        coefs = {}
        pairs = {}
        for a, b in PAIRS:
            key = a + "-" + b
            coefs[key], pairs[key] = difference(
                state[a], state[b], arms[a]["cash_delta_1e7"] - arms[b]["cash_delta_1e7"]
            )
        keys = sorted(set().union(*(v["holdings"] for v in state.values())))
        diff = sorted(set().union(*coefs.values()))
        private[m] = {
            "arms": state,
            "coefficients": coefs,
            "full": keys,
            "difference": diff,
            "cash_1e7": {k: v["cash_delta_1e7"] for k, v in arms.items()},
        }
        summary[m] = {
            "unique": len(keys),
            "difference_keys": len(diff),
            "pairs": pairs,
            "arm_rows": sum(len(v["holdings"]) for v in state.values()),
        }
    shifts = {}
    for left, right in combinations(totals, 2):
        if right not in DECISIONS:
            continue
        name = left + "_to_" + right
        shifts[name] = {}
        summary[name] = {}
        for a in ARMS:
            delta, stats = difference(
                private[right]["arms"][a],
                private[left]["arms"][a],
                totals[right][a]["cash_delta_1e7"] - totals[left][a]["cash_delta_1e7"],
            )
            shifts[name][a] = {"coefficients": delta, "cash_1e7": stats["cash_difference_1e7"]}
            summary[name][a] = stats
    return {"modes": private, "time_differences": shifts}, summary
