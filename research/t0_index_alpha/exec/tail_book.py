"""Separate each decision from future receipts and value only observed quantities."""

import re
import subprocess
from collections import Counter
from datetime import datetime
from decimal import Decimal

from .relay_probe import match
from .seal import fingerprint
from .tail_gateway import S, decode, require

HORIZONS = ("60m", "session_end")
MODES = ("base", "strict")


def stamp(t, day):
    require(
        t.startswith(day + " ") and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d{1,9})?", t),
        "stamp",
    )
    z = datetime.strptime(t[:19], "%Y-%m-%d %H:%M:%S")
    return (3600 * z.hour + 60 * z.minute + z.second) * S + int(t[20:].ljust(9, "0"))


def frame(day, line):
    cells = line.rstrip("\n").split("\t")
    require(len(cells) == 43, "columns")
    e = stamp(cells[0], day)
    r = None if cells[1] in ("", "NULL", r"\N", "0") else stamp(cells[1], day)
    return e, r, cells, line


def parse(page, packet):
    if packet is None:
        return None
    rows = [frame(page["date"], s) for s in packet.decode("ascii").splitlines(True)]
    require(all(page["start_inclusive_ns"] <= e < page["end_exclusive_ns"] for e, *_ in rows), "bound")
    return rows


def unit(v, k):
    n = Decimal(v) * k
    require(n.is_finite() and 0 <= n == int(n) <= 10**12, "unit")
    return int(n)


def quote(rows, d, width=6):
    def missing(reason):
        return {"reason": reason, "bid": None, "ask": None}

    if rows is None:
        return missing("missing_page")
    before = [z for z in rows if d - width * S <= z[0] < d]
    if any(not z[1] for z in before):
        return missing("unknown_clock")
    valid = [z for z in before if z[0] < z[1] <= d]
    if not valid:
        return missing("no_quote")
    e, r, v, _ = max(valid, key=lambda z: z[1])
    if sum(z[1] == r for z in valid) != 1:
        return missing("same_r")
    if any(z[0] > e for z in valid):
        return missing("stale")
    if v[2] != "OFFICIAL_MDDATE_MDTIME":
        return missing("basis")
    try:
        a, na, b, nb = (unit(v[k], p) for k, p in ((3, 100), (13, 1), (23, 100), (33, 1)))
    except (ArithmeticError, ValueError):
        return missing("unit")
    if bool(a) != bool(na) or bool(b) != bool(nb) or (a and b and a <= b):
        return missing("invalid")
    return {
        "reason": "ok",
        "e": e,
        "r": r,
        "bid": b or None,
        "ask": a or None,
        "bid_shares": nb,
        "ask_shares": na,
    }


def observe(binary, page, rows, d, mode):
    require(mode in MODES, "clock")
    counts = Counter()
    if rows is None:
        return {"reason": "missing_page"}, counts
    relevant = [z for z in rows if d <= z[0] < d + 6 * S]
    a = d + 3 * S
    for e, r, *_ in relevant:
        counts[
            "missing_r"
            if not r
            else "reverse"
            if e >= r
            else "late"
            if r > d + 6 * S
            else "early"
            if r < a
            else "on_arrival"
            if e == a
            else "before_arrival"
            if e < a
            else "after_arrival"
        ] += 1
    first = min(
        (
            r
            for e, r, *_ in relevant
            if r and (a if mode == "strict" else d) < e < r <= d + 6 * S and r >= a
        ),
        default=None,
    )
    if any(not z[1] for z in relevant):
        return {"reason": "unknown_clock"}, counts
    if first is None:
        return {"reason": "no_frame"}, counts
    batch = [z for z in relevant if z[1] == first and d < z[0] < first]
    if len(batch) != 1:
        return {"reason": "same_r"}, counts
    e = batch[0][0]
    if any(r < first and e <= t < r for t, r, *_ in relevant):
        return {"reason": "stale"}, counts
    try:
        book = decode(binary, page, d, batch[0][3].encode("ascii"))
    except ValueError:
        return {"reason": "invalid"}, counts
    if book["reason"] == "ok":
        require(book["r"] == first and book["e"] == e, "first receipt")
        counts["lag_ns"] = first - a
        counts["selected_equal" if e == a else "selected_before" if e < a else "selected_after"] += 1
    return book, counts


def quotes(pages, packets):
    result = []
    for page, raw in zip(pages, packets, strict=True):
        d, links = page["decisions"][0]
        rows = parse(page, raw)
        q = quote(rows, d)
        result.append(
            {
                "d": d,
                "quote": q,
                "links": links,
                "ready": None,
                "shifts": [quote(rows, d - i * S, 3) for i in range(3)]
                if links[0][1] != "open"
                else [],
            }
        )
    return result


def books(binary, pages, packets, frozen):
    data = {}
    clocks = {}
    for page, raw, plan in zip(pages, packets, frozen, strict=True):
        d = plan["d"]
        rows = parse(page, raw)
        for i in range(len(plan["shifts"]) or 1):
            for m in MODES:
                if i and m == "base":
                    continue
                name = (
                    ("open" if not plan["shifts"] else "close")
                    + ("_shift" + str(i) if i or plan["shifts"] and m == "strict" else "")
                    + "_"
                    + m
                )
                group = page["market"] + "_" + ("am" if d < 43200 * S else "pm")
                stats = clocks.setdefault(group, {}).setdefault(name, Counter())
                t = d - i * S
                try:
                    b, z = observe(binary, page, rows, t, m)
                except subprocess.CalledProcessError:
                    b, z = {"reason": "invalid_depth"}, Counter()
                stats.update(z)
                stats["pages"] += 1
                if rows is not None:
                    width = 3 if plan["shifts"] and m == "strict" else 6
                    for e, r, *_ in rows:
                        if t - width * S <= e < t:
                            stats[
                                "pre_unknown"
                                if not r
                                else "pre_late"
                                if r > t
                                else "pre_reverse"
                                if r <= e
                                else "pre_causal"
                            ] += 1
                stats["book_" + b["reason"]] += 1
                q = plan["shifts"][i] if plan["shifts"] and m == "strict" else plan["quote"]
                px = q["ask" if plan["shifts"] else "bid"]
                stats["pre_" + q["reason"]] += 1
                stats["price_missing" if not px else "priced"] += 1
                stats["joint"] += int(bool(px) and b["reason"] == "ok")
                if i:
                    stats["six_second_pre_incomplete"] += 1
                if not i:
                    for idx, leg in plan["links"]:
                        require((idx, leg, m) not in data, "overlap")
                        data[idx, leg, m] = b
    return data, clocks


def ceiling(n):
    return (n + 99999) // 100000


def quantity(code, n):
    return (n if n >= 200 else 0) if code.startswith("68") else n // 100 * 100


def trade(b, side, limit, n):
    if not n:
        return {
            "reason": "no_order",
            "filled": 0,
            "gross_fen": 0,
            "fee_1e7": 0,
            "depth_loss": 0,
            "limit_loss": 0,
        }
    if not limit:
        return {"reason": "missing_limit", "filled": None}
    hit = match(b, side, limit, n)
    q = hit["filled"]
    if q is not None:
        visible = min(n, sum(z[1] for z in b["ask" if side == "buy" else "bid"]))
        require(
            0 <= q <= visible and (hit["gross_fen"] - q * limit) * (1 if side == "sell" else -1) >= 0,
            "sweep",
        )
        hit.update(depth_loss=n - visible, limit_loss=visible - q, e=b["e"], r=b["r"])
    return hit


def result(o, entry, exit_book, h, buy_limit):
    q, up = o["qty"], o["up"]
    t = Counter(orders=1, requested=q, full_reserve_fen=o["cover"], nominal_fen=q * o["sell"])
    t["open_" + entry["reason"]] += 1
    n = entry["filled"]
    if n is None:
        t["open_unknown"] = q
        return None, t
    credit = entry["gross_fen"] * 99941
    t.update(
        opened=n,
        open_unfilled=q - n,
        open_depth_loss=entry["depth_loss"],
        open_limit_loss=entry["limit_loss"],
        open_gross_fen=entry["gross_fen"],
        open_fee_1e7=entry["fee_1e7"],
        reserve_1e7=n * up * 100009,
        reserve_fen=ceiling(n * up * 100009),
        independent_limit_missing=n,
    )
    if n:
        require(entry["ack"] <= o["ends"][h], "ack")
    req = quantity(o["code"], n)
    t["rounding"] = n - req
    t["buy_lots_shares"] = req
    t["buy_submitted"] = req if buy_limit and buy_limit <= up else 0
    x = trade(exit_book, "buy", buy_limit if buy_limit and buy_limit <= up else None, req)
    t["close_" + x["reason"]] += 1
    k = x["filled"]
    if k is None:
        t.update(
            exit_unknown=req,
            known_pending=n - req,
            known_liability_1e7=(n - req) * up * 100009,
            unresolved_reserve_1e7=req * up * 100009,
            conditional_cash_1e7=credit,
        )
        return x, t
    debit = x["gross_fen"] * 100009
    require(debit <= k * up * 100009 and k <= n, "cover")
    t["covered_reserve_1e7"] = k * up * 100009
    t.update(
        closed=k,
        known_pending=n - k,
        known_liability_1e7=(n - k) * up * 100009,
        close_gross_fen=x["gross_fen"],
        close_fee_1e7=x["fee_1e7"],
        close_depth_loss=x["depth_loss"],
        close_limit_loss=x["limit_loss"],
        conditional_cash_1e7=credit - debit,
    )
    if k:
        # Keep exact numerator and denominator when a partial sale spans multiple prices.
        x.update(matched_num=credit * k - debit * n, matched_den=n)
        t["matched_yuan"] += x["matched_num"] / n / 10**7
        t["matched_tick_yuan"] += x["matched_num"] / n / 10**7 - 0.02 * k
    return x, t


def audit(t):
    require(
        t["requested"] == t["opened"] + t["open_unfilled"] + t["open_unknown"]
        and t["opened"] == t["closed"] + t["known_pending"] + t["exit_unknown"]
        and t["open_fee_1e7"] == t["open_gross_fen"] * 59
        and t["close_fee_1e7"] == t["close_gross_fen"] * 9
        and t["conditional_cash_1e7"] == t["open_gross_fen"] * 99941 - t["close_gross_fen"] * 100009
        and t["reserve_1e7"] <= t["full_reserve_fen"] * 100000
        and t["reserve_1e7"]
        == t["covered_reserve_1e7"] + t["known_liability_1e7"] + t["unresolved_reserve_1e7"]
        and abs(t["matched_yuan"] - t["matched_tick_yuan"] - t["closed"] * 0.02) < 1e-6,
        "amounts",
    )


def report(orders, frozen, data):
    limits = {(i, h): f["quote"] for f in frozen for i, h in f["links"]}
    results = []
    summary = {}
    for o in orders:
        i = o["idx"]
        for m in MODES:
            e = trade(data[i, "open", m], "sell", o["sell"], o["qty"])
            for h in HORIZONS:
                limit = limits[i, h]["ask"]
                b = data[i, h, m]
                x, t = result(o, e, b, h, limit)
                t[
                    "open_bid_missing"
                    if not limits[i, "open"]["bid"]
                    else "open_bid_equal"
                    if limits[i, "open"]["bid"] == o["sell"]
                    else "open_bid_changed"
                ] += 1
                t["ask_over_band"] += int(bool(limit) and limit > o["up"])
                audit(t)
                scenario = m + "_" + h
                for g in (
                    "all",
                    o["market"],
                    o["market"] + "_" + o["board"] + "_" + ("am" if o["ns"] < 43200 * S else "pm"),
                ):
                    summary.setdefault(scenario, {}).setdefault(g, Counter()).update(t)
                results.append(
                    {
                        "idx": i,
                        "mode": m,
                        "horizon": h,
                        "entry": e,
                        "exit": x,
                        "values": t,
                        "limit": limit,
                        "open_book": fingerprint(data[i, "open", m]),
                        "close_book": fingerprint(b),
                        "sellable": None,
                        "terminal": None,
                    }
                )
    for group in summary.values():
        for t in group.values():
            audit(t)
    return results, summary
