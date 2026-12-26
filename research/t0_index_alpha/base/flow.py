"""XSHE five-minute source clock audit. Aggregates never grant trading eligibility."""

import hashlib
import time
from collections import Counter

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc

from .ledger import require

NS = 10**9
AUCTION, OPEN, END = (m * 60 * NS for m in (555, 570, 575))
DECISION = END + 5 * NS
DAYS = ("2024-09-25", "2024-09-26", "2024-09-27", "2024-09-30")
BASE = ("code", "data_time", "received_time", "channel_no", "seq", "qty")
FIELDS = {
    "order": (*BASE, "order_id", "side", "price", "ord_type"),
    "trade": (*BASE, "bid_id", "ask_id"),
    "cancel": (*BASE, "order_id", "side"),
}
LAG_MS = np.array(
    [
        0,
        1,
        5,
        10,
        20,
        50,
        100,
        250,
        500,
        1000,
        2000,
        5000,
        10000,
        30000,
        60000,
        300000,
        900000,
        3600000,
    ],
    dtype=np.int64,
)


def _int(table, k):
    col = table[k]
    require(pa.types.is_integer(col.type), "identifier precision")
    return pc.fill_null(col, 0).to_numpy().astype("int64", copy=False)


def _equals(table, k, value):
    return pc.fill_null(pc.equal(table[k], value), False).to_numpy()


def _summary(e, r, valid, selection):
    on = valid & selection
    d = r[on] - e[on]
    out = Counter(
        rows=int(selection.sum()),
        missing=int((selection & ~valid).sum()),
        zero=int((on & (r == 0)).sum()),
        event_sub_ms=int((selection & ((e % 1_000_000) != 0)).sum()),
        received_sub_ms=int((on & ((r % 1_000_000) != 0)).sum()),
        received_sub_us=int((on & ((r % 1000) != 0)).sum()),
        equal=int((d == 0).sum()),
        negative=int((d < 0).sum()),
        other_date=int((selection & ((r < 0) | (r >= 86400 * NS)) & valid).sum()),
        late=int((on & (r > DECISION)).sum()),
        timely=int((on & (r > e) & (r <= DECISION)).sum()),
    )
    bins = np.bincount(
        np.searchsorted(LAG_MS * 1_000_000, d[d > 0], side="right"),
        minlength=len(LAG_MS) + 1,
    )
    out.update({f"lag{i}": int(n) for i, n in enumerate(bins) if n})
    return out


def project(table, kind, midnight, stats):
    if isinstance(table, pd.DataFrame):
        table = pa.Table.from_pandas(table, preserve_index=False)
    require(set(table.column_names) == set(FIELDS[kind]), "projection")
    e, r = (
        table[k].to_numpy().astype("datetime64[ns]").view("i8")
        for k in ("data_time", "received_time")
    )
    require(((e >= midnight + AUCTION) & (e < midnight + END)).all(), "event window")
    valid = r > 0
    e = e - midnight
    r = np.where(valid, r, midnight) - midnight
    pre = e < OPEN
    for name, mask in (("auction", pre), ("open", ~pre)):
        tally = _summary(e, r, valid, mask)
        tally["stocks"] = int(tally["rows"] > 0)
        tally["timely_stocks"] = int(tally["timely"] > 0)
        stats[name].update(tally)
    use = valid & (r > e) & (r <= DECISION)
    idx = np.flatnonzero(use)
    channel, seq, qty = (_int(table, k) for k in ("channel_no", "seq", "qty"))
    stats["raw"].update(
        rows=len(e),
        stocks=1,
        zero_channel=int((channel <= 0).sum()),
        zero_seq=int((seq <= 0).sum()),
        zero_qty=int((qty <= 0).sum()),
        zero_ref=int(
            ((_int(table, "bid_id") <= 0) | (_int(table, "ask_id") <= 0)).sum()
        )
        if kind == "trade"
        else int((_int(table, "order_id") <= 0).sum()),
    )
    idx = idx[np.lexsort((seq[idx], channel[idx]))]
    a = {"e": e[idx], "r": r[idx], "seq": seq[idx], "ch": channel[idx], "qty": qty[idx]}
    if kind == "trade":
        for k in ("bid_id", "ask_id"):
            a[k] = _int(table, k)[idx]
    else:
        a["id"] = _int(table, "order_id")[idx]
        a["side"] = (
            _equals(table, "side", "B").astype("int8")
            - _equals(table, "side", "S").astype("int8")
        )[idx]
        if kind == "order":
            price = table["price"].to_numpy()
            stats["raw"]["zero_price"] += int(
                (~np.isfinite(price) | (price <= 0)).sum()
            )
            a["price"] = np.rint(
                np.where(np.isfinite(price), price, 0)[idx] * 10000
            ).astype("int64")
            a["limit"] = _equals(table, "ord_type", "L")[idx]
    return a


def _key(ch, ref):
    # Channel and order identifiers are exact integers. Reject aliases before packing.
    require(((ch > 0) & (ch < 2**23) & (ref > 0) & (ref < 2**40)).all(), "key bounds")
    return ch * 2**40 + ref


def amounts(events, stat):
    o, t, c = (events[k] for k in FIELDS)
    if any(not (x["e"] >= OPEN).any() for x in events.values()):
        return "no_timely_stream", None
    if any(np.any(x["qty"] <= 0) or np.any(x["qty"] > 10**9) for x in events.values()):
        return "quantity", None
    try:
        seq = np.concatenate([_key(x["ch"], x["seq"]) for x in events.values()])
        keys = _key(o["ch"], o["id"])
        cancel_id = _key(c["ch"], c["id"])
        trades = [_key(t["ch"], t[k]) for k in ("bid_id", "ask_id")]
    except ValueError:
        return "identifier", None
    dup = len(seq) - len(np.unique(seq))
    index = pd.Index(keys)
    stat["repeated_channel_seq"] += dup
    stat["repeated_order_id"] += int(index.duplicated().sum())
    if dup or not index.is_unique:
        return "conflict", None
    orig = index.get_indexer(cancel_id)
    match = (orig >= 0) & (o["seq"][orig] < c["seq"]) & (o["e"][orig] <= c["e"])
    cross = match & (c["side"] != 0) & (c["side"] != o["side"][orig])
    stat["unknown_cancel_origin"] += int((~match).sum())
    stat["cancel_side_conflict"] += int(cross.sum())
    stat["cancel_no_explicit_side"] += int((c["side"] == 0).sum())
    stat["auction_origin_open_cancel"] += int(
        (match & (o["e"][orig] < OPEN) & (c["e"] >= OPEN)).sum()
    )
    if not match.all() or cross.any():
        return "cancel_origin", None
    used = np.zeros(len(keys), dtype=np.int64)
    np.add.at(used, orig, c["qty"])
    for refs, sign in zip(trades, (1, -1), strict=True):
        pos = index.get_indexer(refs)
        found = pos >= 0
        stat["unknown_trade_origin"] += int((~found).sum())
        if (
            not found.all()
            or (o["side"][pos] != sign).any()
            or (o["seq"][pos] >= t["seq"]).any()
            or (o["e"][pos] > t["e"]).any()
        ):
            return "trade_origin", None
        np.add.at(used, pos, t["qty"])
    if (used > o["qty"]).any():
        return "overdraw", None
    limit = o["limit"]
    if ((o["side"] == 0) | (limit & (o["price"] <= 0))).any():
        return "order_fields", None
    result = []
    for x, pos in ((o, np.arange(len(keys))), (c, orig)):
        keep = (x["e"] >= OPEN) & limit[pos]
        for sign in (1, -1):
            take = keep & (o["side"][pos] == sign)
            qty = x["qty"][take]
            px = o["price"][pos[take]]
            if len(qty) and int(qty.sum()) * int(px.max()) > np.iinfo("int64").max:
                return "overflow", None
            result.append(int(px @ qty))
    return "ok", result


def stock(day, code, frames, stats):
    require(day in DAYS, "day")
    midnight = pd.Timestamp(day).value
    events = {}
    row = {"date": day, "code": code}
    for k, f in frames.items():
        if f is None or not len(f):
            continue
        a = project(f, k, midnight, stats[k])
        events[k] = a
        row[k + "_event_ns"] = int(a["e"].max(initial=0))
        row[k + "_received_ns"] = int(a["r"].max(initial=0))
        row[k + "_used"] = len(a["e"])
        row[k + "_opening"] = int((a["e"] >= OPEN).sum())
        digest = hashlib.sha256(f"{day}/{code}/{k}".encode())
        for key, v in a.items():
            digest.update(key.encode())
            digest.update(v.tobytes())
        row[k + "_sha256"] = digest.hexdigest()
    if not events:
        return None
    start = time.perf_counter_ns()
    status, cash = (
        amounts(events, stats["quality"])
        if len(events) == 3
        else ("no_timely_stream", None)
    )
    row["compute_ns"] = time.perf_counter_ns() - start
    stats["status"][status] += 1
    row["status"] = status
    if cash is not None:
        buy, sell, cb, cs = cash
        for name, x in zip(
            ("order_buy", "order_sell", "cancel_buy", "cancel_sell"), cash, strict=True
        ):
            row[name + "_1e4"] = x
        for name, num, den in (
            ("order", buy - sell, buy + sell),
            ("cancel", cb - cs, cb + cs),
            ("net", buy - sell - cb + cs, sum(cash)),
        ):
            row[name + "_buy"] = num / den if den else None
            row[name + "_sell"] = -num / den if den else None
    return row
