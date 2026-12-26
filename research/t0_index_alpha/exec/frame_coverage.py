"""Verify the independent information content of archived XSHE decision rows."""
import argparse
from collections import Counter
import math
import os
from pathlib import Path
from struct import pack

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from . import close_audit as prev
from .gate import key_for
from .seal import digest, fingerprint, require
from .source import PinnedSource, read_day

OUT = Path("/tmp/wenjie-t0ia-exec-w20")
DATA = Path("/tmp/wenjie-t0fp-w4-p1-data/route1_full")
SIGNED = "3eae5e71bf4821fb85358e1d7bab9e090a28441d6e755ee48de46eba80a742c0"
ACCEPT = "e1e7ad8115b97b3f365ad391913bd29ad1e155b28a4fbf10ced0633d1587a94d"
D = 40800 * prev.SEC
A = D + 3 * prev.SEC
END = D + 6 * prev.SEC
SNAP = "snap-v4"
L2 = "l2-v3"
# Ledger and four individually pinned producer receipts, in prev.DAYS order.
PINS = {
    SNAP: (
        "a5f9a6acd843c43250b8fc0a0e598f486727706da5224d9db2eb3c7257516dc0",
        "86fa9eb202853d3cf1dfca78841c4bf1346f55de1f0886d6a36a13d30f3500d3",
        "f92db10b0308a68657506a08094e8a06a59ba2ee775d8fcf94844cc44ec4932c",
        "1c1d4e5ac80a5cda4deb92863c4b2b235369477987e6661614efe5e2ab142e54",
        "c6f76809b6db3d25ed4d90854625e78b54f1719fe07a927d4f1e465a6baf74d7",
    ),
    L2: (
        "3317786ce88c13457f3dc1396d50c18e5d15cf1996b2c343c5964eb8351acd55",
        "7baf5908a4d351ea0c400894784e46834d298f4f94a18ae0496a78b4ddf8170e",
        "f6a1d4713a68d1e1a19e8651850745488a3f19308a3b6832788b30b209246638",
        "d220166cdcebf2275c1878f412bd1177826501e34bbd2d351b860ea86fb72503",
        "4f928426bed5a24822c4da9485d09bcb6d91979d865ab566cf1b76ff92cacb0c",
    ),
}
AVAIL = "entry_next_snap_avail_ns"
ASK = "entry_next_snap_ask1"
BID = "entry_next_snap_bid1"
AD = "entry_next_d10_ask_rmb"
BD = "entry_next_d10_bid_rmb"
CLOCK = {SNAP: "max_feature_available_at_ns", L2: "max_l2_available_at_ns"}


def terms(day, body, signed):
    result, codes = {}, {}
    for name in prev.NAMES:
        selected = {}
        for o in body["accounts"][name]["orders"]:
            if o["kind"] != "close" or not o["confirmed_qty"]:
                continue
            c, rep = o["code"], o["report"]
            oid = f"{day}/{D}/close/XSHE/{c}/sell"
            require(o["order_id"] == oid and oid not in selected and o["decision_ns"] == D,
                    "close identity")
            selected[oid] = (o["qty"], round(o["limit"]*100), o["confirmed_qty"],
                             round(o["gross"]*100), rep["book_event_ns"], rep["book_received_ns"])
            codes[oid] = c
        result[name] = selected
    require(fingerprint(result) == signed["order_sha"] and prev.merge(result) == signed["union"],
            "signed account terms")
    return {name: {codes[k]: v for k, v in m.items()} for name, m in result.items()}


def selected_books(day, signed, pins):
    path = f"paired/{day}.json"
    doc = prev.load(prev.JOIN/path, signed["daily_sha"])
    body = doc["body"]
    require(doc["sha256"] == fingerprint(body) == signed["body"] and not body["synthetic"]
            and body["summary"]["date"] == day and pins["mode"] == "snapshot"
            and body["pins"][0]["post"] == pins["post"], "original identity")
    tickets = terms(day, body, signed)
    wanted = set().union(*tickets.values())
    prev.feed.verify_pair(prev.ROOT, day, pins)
    books = {}
    for row in prev.feed.read_post(prev.ROOT, day, pins["post"]):
        c = row["code"]
        if row["decision_ns"] == D and c in wanted:
            require(row["exchange"] == "XSHE" and len(row["books"]) == 1 and c not in books,
                    "selected frame count")
            books[c] = row["books"][0]
    require(books.keys() == wanted, "selected keys")
    return tickets, books


def proxy(orders, books):
    # Price-only attribution on the frozen filled slice. The observed ask is
    # a benchmark, never a price known at submission or a queue execution.
    out = Counter()
    for c, (qty, limit, n, gross, e, r) in orders.items():
        b = books[c]
        require((b["event_ns"], b["received_ns"]) == (e, r) and e == A < r <= END
                and 0 < n <= qty and gross >= n*limit, "basis")
        out.update(orders=1, requested=qty, filled=n, cancelled=qty-n,
                   original_sale_fen=gross, original_fee_1e7=gross*59)
        ask, bid = b["asks"][0][0], b["bids"][0][0]
        if not (ask > bid > 0 and ask >= limit):
            out["unpriced"] += 1
            continue
        delta = ask*n - gross
        out.update(priced=1, priced_shares=n, priced_sale_fen=gross,
                   spread_fen=(ask-bid)*n, sweep_fen=bid*n-gross,
                   ask_gap_fen=delta, gap_less_fee_1e7=delta*(prev.FEN-59))
    return dict(out)


def load_receipt(day, family):
    require(day in prev.DAYS and family in PINS, "fixed partition")
    prefix = "xshe_" + family.replace("-", "_")
    ledger = prev.load(DATA/"export"/(prefix+"_ledger.json"), PINS[family][0])
    pin = PINS[family][1+prev.DAYS.index(day)]
    rc = prev.load(DATA/(prefix+"_day_receipts")/(day+".json"), pin)
    key = key_for(day, "XSHE", family)
    require(ledger["prefix"]+day+".parquet" == key and ledger["max_date"] == "2025-09-30"
            and ledger["identity"] == rc["identity"] and ledger["market"] == rc["market"] == "XSHE"
            and rc["date"] == day and 0 < rc["parquet_bytes"] <= 64*1024**2, "archive identity")
    return key, rc, ledger["git_revision"]


def extract(s3, day, family, codes, key, rc):
    from research.t0_track_b.panel_v4_schema import binary_to_panel_v4_table, binary_to_l2_v3_table

    raw, meta = read_day(s3, key, day)
    require(meta["sha256"] == rc["parquet_sha256"] and len(raw) == rc["parquet_bytes"],
            "partition digest")
    f = pq.ParquetFile(pa.BufferReader(raw))
    schema = f.schema_arrow
    make = binary_to_panel_v4_table if family == SNAP else binary_to_l2_v3_table
    expected = make(day, ["000001"], b"").schema
    require(schema.names == expected.names and f.metadata.num_rows ==
            rc["panel_rows" if family == SNAP else "cutoff_l2_rows"], "unknown schema")
    for k in ("identity", "binary_sha256", "input_sha256", "market", "date"):
        require(schema.metadata[("t0fp_"+k).encode()].decode() == rc[k], "producer binding")
    columns = ["code", "decision_at_ns", CLOCK[family], "slot_id", "trigger_kind"]
    columns += [AVAIL, ASK, BID, AD, BD] if family == SNAP else ["valid_mask"]
    t = f.read(columns, use_threads=False)
    code = pc.cast(t["code"], pa.string())
    decision = t["decision_at_ns"]
    keep = pc.and_(pc.is_in(code, value_set=pa.array(sorted(codes))),
                   pc.and_(pc.greater_equal(decision, D), pc.less_equal(decision, END)))
    rows = t.filter(keep).to_pylist()
    fields = {field.name: str(field.type) for field in schema}
    require(len(fields) == len(schema) and fields[CLOCK[family]] == "int64", "fields")
    return rows, fields, meta["footer_sha256"]


def index(rows, family, codes):
    result = {}
    for row in rows:
        d, c = row["decision_at_ns"], row["code"]
        require(c in codes and D <= d <= END and (d, c) not in result
                and row[CLOCK[family]] <= d, "duplicate, date or clock")
        result[d, c] = row
    return result


def classify(snap, l2, books):
    x, y = index(snap, SNAP, books), index(l2, L2, books)
    require(x.keys() == y.keys() and all(x[k][f] == y[k][f] for k in x
            for f in ("slot_id", "trigger_kind")), "panel alignment")
    out = Counter(keys=len(books), later_decision_rows=sum(d > D for d, _ in x))
    for c, b in books.items():
        k = (D, c)
        if k not in x:
            out["missing_decision"] += 1
            continue
        s, t = x[k], y[k]
        out.update(decision=1, l2_mask_nonzero=int(bool(t["valid_mask"])),
                   l2_clock_positive=int(t[CLOCK[L2]] > 0))
        bid, ask = s[BID], s[ASK]
        if not all(p and math.isfinite(p) and p > 0 for p in (bid, ask)):
            out["incomplete_best"] += 1
        else:
            depth = all(p and math.isfinite(p) and p > 0 for p in (s[AD], s[BD]))
            out["best_with_amount" if depth else "best_without_amount"] += 1
            if (round(100*bid), round(100*ask)) == (b["bids"][0][0], b["asks"][0][0]):
                out["same_best"] += 1
                # Test compatibility at the producer's float32 precision only.
                if depth and s[AVAIL] == b["received_ns"] and all(
                    pack("<f", s[col]) == pack("<f", sum(p*n for p, n in b[side])/100)
                    for col, side in ((AD, "asks"), (BD, "bids"))
                ):
                    out["same_max_best_and_d10_f32"] += 1
        tmax = s[AVAIL]
        if tmax == b["received_ns"]:
            out["same_max_as_receipt"] += 1
        elif A < tmax <= END:
            out["other_max_in_window"] += 1
        else:
            out["outside_or_missing_max"] += 1
    # Both producer schemas are exhaustive. max(E,R) alone cannot establish E>A.
    return dict(out, raw_event_receipt_pairs=0, new_ladders=0, print_sequences=0,
                queue_witnesses=0, midpoint_only=0, silence_proven=0,
                strict_unresolved=len(books), passive_unresolved=len(books))


def run(cached=None):
    require(prev.load(prev.OUT/"acceptance.json", ACCEPT)["summary_sha256"] == SIGNED,
            "parent acceptance")
    signed = prev.load(prev.OUT/"summary.json", SIGNED)
    require(signed["reader"] == prev.feed.reader_revision() and signed["join"] == prev.PINS,
            "upstream reader")
    external = prev.load(prev.JOIN/"control/exec-w12-handoff.json",
                         prev.PINS["control/exec-w12-handoff.json"])
    require(external["feed_root"] == str(prev.ROOT), "feed origin")
    if cached is None:
        from research.t0_wave1_xshg.panel_runner import PayloadNativeS3
        s3 = PinnedSource(PayloadNativeS3("wenjie"))
    days, fields = {}, {}
    for day in prev.DAYS:
        tickets, books = selected_books(day, signed["days"][day], external["approved_days"][day])
        archives, rows = {}, {}
        for family in PINS:
            key, rc, producer = load_receipt(day, family)
            info = dict(producer=producer, sha256=rc["parquet_sha256"], size=rc["parquet_bytes"],
                        input_sha256=rc["input_sha256"], binary_sha256=rc["binary_sha256"])
            if cached is None:
                data, schema, footer = extract(s3, day, family, books, key, rc)
                require(fields.setdefault(family, schema) == schema, "schema drift")
                rows[family] = data
            else:
                fields = cached["fields"]
                footer = cached["days"][day]["archives"][family]["footer"]
            archives[family] = dict(info, footer=footer)
        coverage = (classify(rows[SNAP], rows[L2], books) if cached is None
                    else cached["days"][day]["coverage"])
        require(coverage["keys"] == len(books), "coverage size")
        days[day] = dict(coverage=coverage, archives=archives,
                         scenarios={n: proxy(tickets[n], books) for n in prev.NAMES})
    require(sum(d["coverage"]["keys"] for d in days.values()) == 181, "market keys")
    return dict(days=days, fields=fields, pins={k: list(v) for k, v in PINS.items()},
                upstream=SIGNED, acceptance=ACCEPT,
                source=digest(Path(__file__)), research_only=True, trading_eligible=False,
                formal_days=0, strict_fills=None, passive_fills=None, timeout=None,
                opportunity_loss=None, overnight_change=None, d04=None)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--receipt-sha")
    pin = cli.parse_args().receipt_sha
    require(Path(os.environ["TMPDIR"]) == OUT == OUT.resolve()
            and "guard-t0ia-exec-w20-" in Path("/proc/self/cgroup").read_text(), "guard")
    require(pin or not (OUT/"summary.json").exists(), "use signed reentry")
    cache = prev.load(OUT/"summary.json", pin) if pin else None
    print(prev.publish(OUT, run(cache), pin))
