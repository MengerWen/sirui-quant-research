"""Read-only intraday inventory and post-session capacity attribution."""

import itertools
import json
import math
from collections import Counter, defaultdict
from dataclasses import astuple, replace
from datetime import date
from decimal import Decimal

from . import (
    PPM,
    SECOND,
    STAGES,
    Account,
    _digest,
    _integer,
    _session_end,
    _stamp,
    compare,
    known_weights,
    measure_sequence,
)
from .day_source import INDEX, commit_bytes, encode
from .inventory import _number, _tick
from .projection import PREV, sha
from .stream import PROOFS, _stock

REQUIRED = (*PROOFS, "opening", "weight_unit", "original_codes", "clock", "marks")
COLUMNS = (*STAGES, "depth", "entry", "exit")
EPS = 1e-6
SESSIONS = ("am_before_1120", "am_from_1120", "pm")


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(obj):
    return sha(
        json.dumps(
            obj,
            sort_keys=True,
            allow_nan=False,
            separators=(",", ":"),
            default=date.isoformat,
        ).encode()
    )


def _period(ns):
    _session_end(ns)
    return (
        SESSIONS[0]
        if ns < 40800 * SECOND
        else SESSIONS[1]
        if ns < 41400 * SECOND
        else SESSIONS[2]
    )


def _rate(rate):
    ppm = Decimal(str(rate)) * PPM
    check(ppm == int(ppm), "fee precision")
    return int(ppm)


def _exposure(book):
    by_code = defaultdict(Counter)
    for leg in book._open_legs.values():
        if not leg.closed:
            item = by_code[leg.code]
            item[leg.side + "_open"] += _integer(leg.remaining_shares)
            item["reserve_rmb"] += leg.reserved_cash_rmb
    for order in book._pending_sell_entry_orders.values():
        if not order.acked:
            by_code[order.code]["reserve_rmb"] += order.topup_at_send_rmb
    check(
        abs(
            math.fsum(v["reserve_rmb"] for v in by_code.values())
            - book.reserved_buyback_cash_rmb
        )
        <= EPS,
        "buyback reserve",
    )
    return by_code


def _position(queue, stock, at, exposure, weight):
    code = stock[1]
    book = queue._book
    view = queue.view(code, None)
    check(view["ns"] == at[1], "clock")
    initial = _integer(book.t0_settled_shares.get(code, 0))
    cap = _integer(queue._caps[code])
    sold = _integer(book.cum_sold_shares.get(code, 0))
    pending = _integer(book.pending_sell_order_shares.get(code, 0))
    reserved = _integer(book.reserved_buy_first_exit_shares.get(code, 0))
    check(sold + view["settled"] == initial and cap <= initial, "ownership")
    uncommitted = book.uncommitted_sellable_shares(code)
    check(uncommitted == initial - sold - pending - reserved >= 0, "inventory")
    remaining = max(0, cap - sold - pending - reserved)
    old = 0 if view["suspended"] else remaining
    check(view["old"] == old, "remaining")
    return {
        "weight_ppb": weight,
        "initial": initial,
        "certified": cap,
        "sold": sold,
        "pending": pending,
        "exit_reserved": reserved,
        "buy_open": exposure["buy_open"],
        "sell_open": exposure["sell_open"],
        "reserve_rmb": exposure["reserve_rmb"],
        "suspended": view["suspended"],
        "held": view["held"],
        "old": old,
    }


def freeze(queue, release, at, intents, marks, proofs):
    """Call after advance and before sending this batch. Do not consume the future event heap."""
    day, t = _stamp(at)
    check(
        day in PREV
        and queue._day.date == str(day)
        and not queue._finished
        and queue._now == t,
        "day or queue clock",
    )
    _session_end(t)
    check(
        queue._last is None or queue._last[0] < t or queue._last[1] < 3,
        "already sent opening",
    )
    for name in REQUIRED:
        check(_digest(proofs.get(name)), name)
    check(
        proofs["sellable"].lower() != proofs["settlement"].lower(), "sellable evidence"
    )
    check(
        release is not None
        and release.code_space == "exchange"
        and release.source_sha256 == proofs["weights"]
        and proofs["members"].lower() != proofs["weights"].lower()
        and known_weights(INDEX, at, [release]) is not None,
        "weight release",
    )
    weights = {_stock(k, day): w for k, w in release.weights_ppb}
    book = queue._book
    check(
        queue._caps is not None and book.current_date == str(day),
        "missing certified inventory",
    )
    check(book.ack_lag_ns >= 50_000_000, "ack lag")
    err = book._conservation_lhs_rhs()[2]
    check(err <= EPS and book.free_cash_rmb >= -EPS, "ledger cash")
    exposure = _exposure(book)
    stocks = {}
    checked = []
    signatures = {}
    blocked = {}
    unknown_caps = set()
    for i in intents:
        k = _stock(i.stock, day)
        code = k[1]
        reason = None
        if k in weights and code not in queue._caps:
            reason = "missing_sellable"
            unknown_caps.add(k)
        elif k in weights:
            if k not in stocks:
                stocks[k] = _position(queue, k, at, exposure[code], weights[k])
            lower = _tick(_number(book.limit_down_px.get(code)))
            check(
                i.upper_fen == _tick(_number(book.limit_up_px.get(code)))
                and lower is not None
                and lower <= i.limit_fen,
                "limits",
            )
            if stocks[k]["suspended"]:
                reason = "suspended"
            elif not queue._enabled or book.total_reserve_deficit_rmb > EPS:
                reason = "disabled_or_deficit"
            elif not queue._parallel and (code, i.side) in book._active_locks:
                reason = "active_lock"
            elif t + 3 * SECOND >= _session_end(t):
                reason = "arrival_outside_session"
        if not i.source_received_ns or not i.feature_available_ns:
            reason = "missing_evidence"
        if reason:
            blocked[i.key] = reason
        signatures[i.key] = i.source_sha256
        checked.append(replace(i, tradable=False) if reason else i)
    # Only the decision's positions enter the allocator. Do not report tracking on this subset.
    free = int(Decimal(str(max(book.free_cash_rmb, 0))) * 100)
    account = Account(
        INDEX,
        at,
        round(book.total_equity_net_rmb * 100),
        free,
        {k: v["held"] for k, v in stocks.items()},
        {k: v["old"] for k, v in stocks.items()},
    )
    result = compare(
        at,
        checked,
        [account],
        [release],
        marks,
        buy_ppm=_rate(book.buy_fee_rate),
        sell_ppm=_rate(book.sell_fee_rate),
    )[INDEX]
    for row in result["rows"]:
        row["source_sha256"] = signatures[row["key"]]
        if row["key"] in blocked:
            row["reason"] = blocked[row["key"]]
    del result["tracking"], result["release"]
    check(free == result["cash_used_fen"] + result["free_left_fen"], "allocation")
    result.update(
        stocks=stocks,
        outstanding={code: dict(v) for code, v in exposure.items() if v},
        sold=sum(book.cum_sold_shares.values()),
        pending=sum(book.pending_sell_order_shares.values()),
        exit_reserved=sum(book.reserved_buy_first_exit_shares.values()),
        missing_sellable=len(unknown_caps),
        free_fen=free,
        reserve_rmb=book.reserved_buyback_cash_rmb,
        frozen_rmb=book.pending_buy_frozen_cash_rmb,
        cash_error_rmb=err,
        opening_sha256=proofs["opening"],
        proof_sha256=digest(proofs),
    )
    return result


def pins(frames, books, body):
    """Recompute signatures for comparison to external receipts."""
    return {
        "ledger": digest(body),
        "frames": digest([dict(x, stocks=sorted(x["stocks"].items())) for x in frames]),
        "books": digest([[astuple(b) for b in batch] for batch in books]),
    }


def _key(row):
    return (
        date.fromisoformat(row["date"]),
        row["exchange"],
        row["code"],
        row["decision_ns"],
        row["event_id"],
        row["model_id"],
        row["side"],
    )


def _settled(day, body):
    check(
        body["date"] == body["state"]["date"] == str(day)
        and 0 <= body["metrics"]["max_error"] <= EPS,
        "closing account",
    )
    opened = {}
    legs = {}
    closed = Counter()
    ids = set()
    for order in body["orders"]:
        key = _key(order)
        check(key[0] == day and order["order_id"] not in ids, "order identity")
        ids.add(order["order_id"])
        if order["kind"] == "base":
            continue
        leg = order["leg_id"]
        qty = _integer(order["confirmed_qty"])
        check(
            qty <= _integer(order["qty"], 1) and not (qty and order["reject"]),
            "confirmed shares",
        )
        if order["kind"] == "open":
            check(key not in opened, "duplicate entry")
            opened[key] = order
            if qty:
                check(leg not in legs, "duplicate leg")
                legs[leg] = key
        elif leg in legs and qty:
            entry = legs[leg]
            check(
                order["kind"] in ("repair", "close")
                and key[1:3] == entry[1:3]
                and key[-1] != entry[-1]
                and key[3] >= entry[3],
                "exit identity",
            )
            closed[entry] += qty
    for leg, key in legs.items():
        tail = body["state"]["legs"].get(leg)
        left = 0
        if tail is not None:
            check(
                tail["code"] == key[2]
                and tail["side"] == key[-1]
                and tail["open_date"] == str(day),
                "carry identity",
            )
            left = _integer(tail["remaining_shares"])
        check(opened[key]["confirmed_qty"] == closed[key] + left, "exit reconciliation")
    for leg, tail in body["state"]["legs"].items():
        if tail["open_date"] == str(day):
            check(leg in legs, "unmatched same-day carry")
    return opened, closed


def report(day, frames, books, body, expected, output):
    """Post-session, one day per arm. Independent pins are mandatory even for an empty day."""
    check(type(day) is date and day in PREV, "development day")
    check(
        len(frames) == len(books)
        and all(f["at"][0] == day for f in frames)
        and all(b.day == day for batch in books for b in batch),
        "daily partition",
    )
    check(expected == pins(frames, books, body), "input signature")
    opened, closed = _settled(day, body)
    groups = {f"{s}/{side}": Counter() for s in SESSIONS for side in ("buy", "sell")}
    earlier = set()
    overlap = defaultdict(set)
    names = defaultdict(set)
    missing = Counter()
    absent = Counter()
    by_session = {period: Counter() for period in SESSIONS}
    peak_reserve = peak_frozen = max_error = 0
    batches = (({INDEX: f}, batch) for f, batch in zip(frames, books, strict=True))
    for result in measure_sequence(batches):
        frame = result[INDEX]
        check(frame["opening_sha256"] == body["opening_sha256"], "wrong opening")
        peak_reserve = max(peak_reserve, frame["reserve_rmb"])
        peak_frozen = max(peak_frozen, frame["frozen_rmb"])
        max_error = max(max_error, frame["cash_error_rmb"])
        period = _period(frame["at"][1])
        levels = by_session[period]
        levels["batches"] += 1
        levels["missing_sellable"] += frame["missing_sellable"]
        for name in ("free_fen", "reserve_rmb", "frozen_rmb"):
            levels["peak_" + name] = max(levels["peak_" + name], frame[name])
        for name in ("sold", "pending", "exit_reserved"):
            levels["peak_" + name] = max(levels["peak_" + name], frame[name])
        for name in ("buy_open", "sell_open"):
            levels["peak_" + name] = max(
                levels["peak_" + name],
                sum(v.get(name, 0) for v in frame["outstanding"].values()),
            )
        levels["peak_old"] = max(
            levels["peak_old"], sum(v["old"] for v in frame["stocks"].values())
        )
        for row in frame["rows"]:
            key = row["key"]
            stock = key[1:3]
            bucket = period + "/" + key[-1]
            names[bucket].add(stock)
            if period == SESSIONS[0]:
                earlier.add(stock)
            elif stock in earlier:
                overlap[bucket].add(stock)
            order = opened.pop(key, None)
            if order:
                check(
                    order["qty"] <= row["cash"]
                    and row["source_sha256"] == order["source_hash"]
                    and not order["passive"]
                    and _tick(_number(order["limit"])) == row["limit_fen"],
                    "execution contract",
                )
            if row["reason"] in ("missing_sellable", "missing_evidence"):
                absent[bucket] += row["demand"] * row["mark_fen"]
            if row["depth_reason"] in ("missing_book", "halted_or_unknown"):
                missing[bucket] += row["cash"] * row["mark_fen"]
            row["entry"] = order["confirmed_qty"] if order else 0
            row["exit"] = closed[key]
            prior = row["demand"]
            for stage in COLUMNS:
                check(0 <= row[stage] <= prior, "execution and sweep differ")
                groups[bucket][stage] += row[stage] * row["mark_fen"]
                prior = row[stage]
    check(not opened, "unmatched opening order")
    summary = {}
    for bucket, values in groups.items():
        loss = {b: values[a] - values[b] for a, b in itertools.pairwise(COLUMNS)}
        loss["eligible"] -= absent[bucket]
        loss["unverified_eligibility"] = absent[bucket]
        loss["depth"] -= missing[bucket]
        loss["unverified_depth"] = missing[bucket]
        check(
            sum(loss.values()) + values["exit"] == values["demand"]
            and min(loss.values()) >= 0,
            "capacity conservation",
        )
        summary[bucket] = {
            "names": len(names[bucket]),
            "earlier_names": len(overlap[bucket]),
            "depth_complete": not missing[bucket],
            "fen": {k: values[k] for k in COLUMNS},
            "loss_fen": loss,
        }
    data = {
        "date": str(day),
        "pins": expected,
        "buckets": summary,
        "session_snapshots": {k: dict(v) for k, v in by_session.items()},
        "snapshots": len(frames),
        "max_error_rmb": max(max_error, body["metrics"]["max_error"]),
        "peak_reserve_rmb": peak_reserve,
        "peak_frozen_rmb": peak_frozen,
    }
    commit_bytes(output / f"{day}.json", encode(data))
    return data
