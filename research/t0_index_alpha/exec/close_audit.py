"""Offline reconciliation of the two signed, mutually exclusive XSHE ticket ledgers."""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from . import account_feed as feed
from .seal import digest, fingerprint, require

JOIN = Path("/tmp/wenjie-t0ia-join-w11")
ROOT = Path("/tmp/wenjie-t0ia-exec-w10/98100f04a04cf82f8f4f01ae9d3cea4c501a68d9/feed")
OUT = Path("/tmp/wenjie-t0ia-exec-w19")
PINS = {
    "once/daily.sha256": "cb8c5a7e36d38d9bb20ac4f87e296203b08accd0836fb5b5ac0b01f89c3893b5",
    "control/exec-w12-handoff.json": "34f9202901d2498316bb6855a1903b078e410b3fa8b96a1165732512936353cc",
    "paired/receipt.json": "2114451394302e5b5efb76698982bbafbde86b81c24a23e4cf9cfcc5cc91a2c5",
}
INPUT = "dbce2ddf8fd2f708aa739ff466dd2338727fe54f2ff69aa10780b6fc16fe176a"
DAYS = ("2024-09-25", "2024-09-26", "2024-09-27", "2024-09-30")
NAMES = ("board_T", "venue_T")
SEC = 10**9
FEN = 100000  # One fen in 1e-7 RMB.


def load(path, sha):
    require(not path.is_symlink() and path.is_file(), "missing receipt")
    data = path.read_bytes()
    require(sha256(data).hexdigest() == sha, "receipt mismatch")
    return json.loads(data, object_pairs_hook=feed.prior.unique)


def window(book, decision):
    """Classify evidence, never assign zero execution to an unobserved subsequent frame."""
    arrival = decision+3*SEC
    e, r = book["event_ns"], book["received_ns"]
    require(book["official"] is True and decision < e < r and arrival <= r <= arrival+3*SEC,
            "original clock")
    return "after" if e > arrival else "equal" if e == arrival else "before"


def sweep(left, key, levels, side, limit, qty):
    remaining = left.setdefault((key, side), [n for _, n in levels])
    prints = []
    for i, (price, shares) in enumerate(levels):
        if not price or not shares or not qty or (price-limit)*(1 if side == "buy" else -1) > 0:
            break
        take = min(remaining[i], qty)
        if take:
            prints.append((price, take))
            remaining[i] -= take
            qty -= take
    return prints


def reconcile(order, day, pre, post, left):
    kind, side, code = (order[k] for k in ("kind", "side", "code"))
    buy = kind == "open"
    d, qty, limit = order["decision_ns"], order["qty"], round(order["limit"]*100)
    key = (d, code)
    rep = order["report"]
    oid = f"{day}/{d}/{kind}/XSHE/{code}/{side}"
    require(order["date"] == rep["date"] == day and order["exchange"] == "XSHE"
            and (rep["code"], rep["side"]) == (code, side)
            and order["order_id"] == rep["order_id"] == oid and not order["reject"]
            and kind in ("open", "close", "repair") and side == ("buy" if buy else "sell")
            and d == (40800 if kind == "close" else 34505)*SEC
            and rep["arrival_ns"] == d+3*SEC and qty > 0 and limit > 0
            and abs(limit/100-order["limit"]) < 1e-7, "ticket")
    levels = "asks" if buy else "bids"
    sign = 1 if buy else -1
    prior = pre[key]
    require(prior["received_ns"] == order["source_received_ns"] <= d-SEC
            and 0 <= (limit-prior[levels][0][0])*sign <= 1
            and sum(n for p, n in prior[levels] if p and sign*(p-limit) <= 0) >= qty,
            "limit or quantity")
    book = post[key]
    actual = [(z["cents"], z["qty"]) for z in rep["fills"]]
    expect = sweep(left, key, book[levels], side, limit, qty) if book else []
    require(actual == expect, "shared depth or limit")
    filled = sum(n for _, n in actual)
    gross = sum(p*n for p, n in actual)
    rate = 9 if buy else 59
    require(filled == order["confirmed_qty"] == rep["qty"] == qty-order["cancelled"]
            and abs(order["gross"]-gross/100) <= 1e-7 and order["fee_1e7"] == gross*rate
            and abs(order["fee"]-gross*rate/10**7) <= 1e-7, "settlement")
    stats = Counter(submitted=1, requested=qty, cancelled=qty-filled, filled=filled,
                    prints=len(actual), gross_fen=gross, fee_1e7=gross*rate,
                    trades=int(bool(filled)), partial=int(0 < filled < qty))
    if not actual:
        return stats
    status = window(book, d)
    e, r = book["event_ns"], book["received_ns"]
    require((rep["book_event_ns"], rep["book_received_ns"]) == (e, r) and
            all((z["event_ns"], z["received_ns"], z["ack_ns"]) == (e, r, r+50000000)
                and z["ack_ns"] <= order["release_ns"] and z["fee_1e7"] == z["qty"]*z["cents"]*rate
                for z in rep["fills"]), "receipt clock or fee")
    stats.update({status: 1, "receipt_after_arrival": int(r > rep["arrival_ns"]),
                  "receipt_same_ms": int(r//1000000 == rep["arrival_ns"]//1000000),
                  "limit_at_best": int(limit == prior[levels][0][0]), "event_integral_s": int(e % SEC == 0),
                  "receipt_integral_ms": int(r % 1000000 == 0),
                  "receipt_integral_s": int(r % SEC == 0),
                  "receipt_same_second": int(r//SEC == rep["arrival_ns"]//SEC),
                  "event_same_second": int(e//SEC == rep["arrival_ns"]//SEC),
                  "limit_value_fen": qty*limit, "limit_checked": 1,
                  "better_than_limit_fen": sign*(limit*filled-gross)})
    return stats


def account(day, acct, pre, post, carry):
    totals = defaultdict(Counter)
    left, seen, legs, matched = {}, set(), {}, {}
    snapshots = {}
    times = []
    for i, o in enumerate(acct["orders"]):
        oid, leg, kind, code = (o[k] for k in ("order_id", "leg_id", "kind", "code"))
        require(o["sequence"] == i and oid not in seen, "sequence or duplicate order")
        seen.add(oid)
        result = reconcile(o, day, pre, post, left)
        totals[kind].update(result)
        n = result["filled"]
        if kind == "open":
            require(leg not in legs, "duplicate leg")
            legs[leg] = (code, n, result["gross_fen"], result["fee_1e7"])
        if kind != "close" or not n:
            continue
        require(leg not in matched and legs[leg][0] == code and 0 < n <= legs[leg][1], "leg binding")
        matched[leg] = n
        rep = o["report"]
        e, r, a = rep["book_event_ns"], rep["book_received_ns"], rep["arrival_ns"]
        times.append((e-a, r-a, r-e))
        status = "confirmed" if e > a else "missing_followup"
        s = totals[status]
        s.update(result)
        _, opened, cost, fees = legs[leg]
        s["allocated_buy_1e7"] += Fraction(cost*FEN*n, opened)
        s["allocated_buy_fee_1e7"] += Fraction(fees*n, opened)
        s["mark_fen"] += round(acct["state"]["marks"][code]*100)*n
        snapshots[oid] = (o["qty"], round(o["limit"]*100), n, result["gross_fen"], e, r)
    for status in ("confirmed", "missing_followup"):
        s = totals[status]
        for name in ("allocated_buy_1e7", "allocated_buy_fee_1e7"):
            s[name] = round(s[name])
        net_sale = s["gross_fen"]*FEN-s["fee_1e7"]
        s["matched_net_1e7"] = net_sale-s["allocated_buy_1e7"]-s["allocated_buy_fee_1e7"]
        s["mark_minus_net_sale_1e7"] = s["mark_fen"]*FEN-net_sale
    q = totals["open"]["filled"]-totals["close"]["filled"]
    residual = sum(x["remaining_shares"] for x in acct["state"]["legs"].values())
    require(q >= 0 and residual == q+carry-totals["repair"]["filled"], "remaining shares")
    stats = dict(totals, fresh_unclosed=q, end_remaining=residual,
                 arrival_ranges_ns={k: [min(v), max(v)] for k, v in
                                    zip(("event", "receipt", "receipt_minus_event"), zip(*times))})
    return stats, snapshots


def merge(scenarios):
    # A common ID may carry different quantities or limits across independent accounts.
    x, y = (scenarios[name] for name in NAMES)
    same = x.keys() & y.keys()
    common_terms = sum(x[k][:2] == y[k][:2] for k in same)
    require(all(x[k][-2:] == y[k][-2:] for k in same), "market clock disagreement")
    terms = {(k, *v[:2]): v[2:4] for m in (x, y) for k, v in m.items()}
    require(all(x[k][2:4] == y[k][2:4] for k in same if x[k][:2] == y[k][:2]), "terms mismatch")
    return dict(distinct_market_keys=len(x.keys() | y.keys()), overlap_keys=len(same),
                same_terms=common_terms, different_terms=len(same)-common_terms,
                distinct_requests=len(terms), distinct_requested=sum(k[1] for k in terms),
                distinct_filled=sum(v[0] for v in terms.values()), distinct_fen=sum(v[1] for v in terms.values()),
                missing_market_keys=len({k for m in (x, y) for k, v in m.items() if v[-2] <= 40803*SEC}))


def run():
    external = load(JOIN/"control/exec-w12-handoff.json", PINS["control/exec-w12-handoff.json"])
    require(external["feed_root"] == str(ROOT) and set(external["approved_days"]) == set(DAYS),
            "feed binding")
    original = load(ROOT.parent/"acceptance.json", INPUT)
    for path, pin in PINS.items():
        require(digest(JOIN/path) == pin, "join source")
    files = dict((path, sha) for sha, path in
                 (s.split() for s in (JOIN/"once/daily.sha256").read_text().splitlines()))
    result = {}
    carry = dict.fromkeys(NAMES, 0)
    for day in DAYS:
        path = f"paired/{day}.json"
        doc = load(JOIN/path, files[path])
        body = doc["body"]
        require(doc["sha256"] == fingerprint(body) and body["summary"]["date"] == day
                and body["synthetic"] is False, "account hash or day")
        pins = external["approved_days"][day]
        require(pins["summary"] == original["days"][day]["receipt"]["summary_sha256"]
                and all(body["pins"][0][k] == pins[k] for k in ("pre", "post")), "day identity")
        feed.verify_pair(ROOT, day, pins)
        need = {(o["decision_ns"], o["code"]) for name in NAMES for o in body["accounts"][name]["orders"]}
        pre, post = {}, {}
        for row in feed.read_pre(ROOT, day, pins["pre"]):
            key = row["decision_ns"], row["code"]
            if key in need:
                pre[key] = row["book"]
        for row in feed.read_post(ROOT, day, pins["post"]):
            key = row["decision_ns"], row["code"]
            if key in need:
                post[key] = next(iter(row["books"]), None)
        require(need == pre.keys() == post.keys(), "coverage")
        accounts, scenarios = {}, {}
        for name in NAMES:
            stats, scenarios[name] = account(day, body["accounts"][name], pre, post, carry[name])
            accounts[name] = stats
            carry[name] = stats["end_remaining"]
        result[day] = dict(daily_sha=files[path], body=doc["sha256"], accounts=accounts,
                           union=merge(scenarios), order_sha=fingerprint(scenarios))
    return dict(days=result, join=PINS, input=INPUT, reader=feed.reader_revision(),
                probe=digest(Path(__file__)), research_only=True, trading_eligible=False,
                formal_days=0, later_frame_coverage=False)


def publish(folder, report, pin=None):
    path = folder/"summary.json"
    if pin is not None:
        require(load(path, pin) == report, "reentry mismatch")
    else:
        require(not path.exists(), "existing report requires pin")
        with TemporaryDirectory(dir=folder) as stage:
            tmp = Path(stage)/path.name
            tmp.write_text(json.dumps(report, sort_keys=True, separators=(",", ":")), encoding="ascii")
            tmp.rename(path)
    return digest(path)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--receipt-sha")
    args = cli.parse_args()
    require(Path(os.environ["TMPDIR"]) == OUT == OUT.resolve()
            and "guard-t0ia-exec-w19-" in Path("/proc/self/cgroup").read_text(), "guard")
    print(publish(OUT, run(), args.receipt_sha))
