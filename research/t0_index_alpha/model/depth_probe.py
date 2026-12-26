"""Frozen XSHE head union, eight prespecified depth probes and offline verification."""

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import time
from collections import Counter
from pathlib import Path

from . import cash_windows as w
from . import evidence as e
from . import frozen_rank as f
from .frozen_rank import fingerprint, oof, require, seal, sha256_file

ROOT = Path("/tmp/wangly-t0ia-model-w25")
BIN = ROOT / "depth_page"
W24 = "7d3c025d681019b9aa81d842eb56793b5215d891207378016dc0bf72117d1386"
RECEIPT = "fdf76fc465f7be85a01be5bce2a6a8cb827a9946af2fb12ed71cce0055ec3dad"
EXEC = "b70d3966419b0d2cc2e10767ee3c52f6fbd443b8"
DAYS = ("2024-12-16", "2024-12-17", "2024-12-20", "2024-12-25")
S = 10**9
TIMES = (34505 * S, 40800 * S)
TAGS = ("TDB", "T")
W8 = (
    "87e0492cee64491589f225d1c706c75c8d5401b1a9b873e5c5dcc0c8e8525da1",
    "e17238ff65da1af56495dc14dc9dfd1264db4fd58d4e939d5f0584b4d660ce5a",
    "ebb0e85e834c13cf099217d650abe5e828ca557ba09ea67eceeddf0016921c54",
    "31c984fc6d570e03279cc089d9fcfc79ac93ec7006a8f4d83f20cb712b0b8fa6",
)


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def roster(book):
    rows = {}
    ratios = book["allocation"]["own"]
    for tag, codes in book["bins"].items():
        for c in codes:
            if c not in book["cash"]:
                continue
            require(
                re.fullmatch(r"(?:00[0-3]|30[0-2])[0-9]{3}", c)
                and c not in rows
                and tag in w.TAGS,
                "code",
            )
            cash = book["cash"][c]
            amounts = {k: cash * ratios[k]["scale"] for k in tag}
            require(all(0 < v <= cash for v in amounts.values()), "positive")
            rows[c] = {"tag": tag, "amounts": amounts}
    for k in w.ARMS:
        require(
            abs(
                math.fsum(v["amounts"].get(k, 0) for v in rows.values())
                - ratios[k]["principal"]
            )
            < w.EPS,
            "funding",
        )
    return {"rows": rows, "capped": ratios["T"]["scale"] < 1}


def select(day, plan):
    require(day in DAYS and plan["capped"] == (day in DAYS[:2]), "date or funding")
    chosen = []
    for tag in TAGS:
        ids = [k for k, v in plan["rows"].items() if v["tag"] == tag]
        require(ids, "empty stratum")
        c = min(ids, key=lambda i: (-plan["rows"][i]["amounts"]["T"], i))
        chosen.append(dict(day=day, code=c, **plan["rows"][c]))
    return chosen


def freeze():
    s = oof._load(w.ROOT / "full/summary.json", W24)["data"]
    signed = oof._load(w.ROOT / "receipts/model-w24-receipt.json", RECEIPT)
    days = s["identity"]["days"]
    require(
        signed["summary"] == s
        and s["identity"]["parent"] == w.PARENT
        and s["identity"]["code"] == sha256_file(Path(w.__file__))
        and days == sorted(set(days)) == list(s["plans"])
        and len(days) == 109
        and not set(days) & set(f.GATE)
        and "2024-07-01" <= days[0] <= days[-1] <= "2025-09-30",
        "W24",
    )
    root = Path(
        "/tmp/wangly-t0ia-exec-w8/e7e23092c85a52e4324b31413f9e05bdeb5a7e25/prior_session_reference/receipt_flow_assumed_1s_exit1120_v1/snapshot"
    )
    for dt, pin in zip(f.GATE, W8, strict=True):
        require(sha256_file(root / dt / "summary.json") == pin, "W8 dates")
    chosen = []
    daily = {}
    seen = {}
    for d in days:
        pin = s["plans"][d]

        def build(dt=d, sha=pin):
            parent = oof._load(w.ROOT / "full/plans" / (dt + ".json"), sha)["data"]
            return roster(parent["common/head"])

        doc = seal(ROOT / "plans" / (d + ".json"), fingerprint([W24, d, pin]), build)
        ids = doc["rows"]
        check = {"n": len(ids), "sha256": fingerprint(sorted(ids))}
        require(check == signed["audit"]["main_union"][d], "union")
        daily[d] = dict(
            **check,
            plan=fingerprint(doc),
            capped=doc["capped"],
            strata=Counter(v["tag"] for v in ids.values()),
        )
        if d.startswith("2024-12-"):
            seen.setdefault(doc["capped"], []).append(d)
        if d in DAYS:
            chosen.extend(select(d, doc))
    require(
        tuple(seen[True][:2] + seen[False][:2]) == DAYS
        and len(chosen) == 8
        and sum(v["n"] for v in daily.values()) == 5034,
        "sample",
    )
    frozen = {"daily": daily, "chosen": chosen}
    require(seal(ROOT / "lock.json", W24, lambda: frozen) == frozen, "freeze")
    return frozen


def invoke(day, c, d, mode, payload=b""):
    require(
        day in DAYS
        and d in TIMES
        and re.fullmatch(r"(?:00[0-3]|30[0-2])[0-9]{3}", c)
        and mode in ("plan", "offline", "page"),
        "scope",
    )
    p = subprocess.run(
        [BIN, c, str(d), mode, day], input=payload, capture_output=True, check=False
    )
    require(p.returncode == 0, "native stop")
    return p.stdout


def render(rp, day, c, d):
    raw = invoke(day, c, d, "plan")
    cols, table, where = raw.decode("ascii").splitlines()
    require(
        cols.split(maxsplit=1)[1].split(", ") == rp.COLUMNS
        and len(rp.COLUMNS) == 43
        and table.split()[-1] == "snapshot"
        and where.count(day) == 3
        and where.count("'" + c + "'") == 2
        and where.count("source_event_time") == 2
        and "code >= " in where
        and "code <= " in where,
        "projection",
    )
    for t, op in ((d // S, ">="), (d // S + 6, "<")):
        require(
            f"source_event_time {op} '{day} {t // 3600:02}:{t // 60 % 60:02}:{t % 60:02}'"
            in where,
            "interval",
        )
    return raw


def synthetic(rp):
    day = DAYS[0]
    for d in TIMES:

        def row(ev, rc, n=100, start=d // S):
            stamp = f"{day} {start // 3600:02}:{start // 60 % 60:02}:"
            levels = [
                v
                for side in (1, -1)
                for v in (
                    [f"{10 + side * i / 100:.2f}" for i in range(1, 11)] + [str(n)] * 10
                )
            ]
            return (
                "\t".join(
                    [
                        stamp + f"{start % 60 + ev:06.3f}",
                        stamp + f"{start % 60 + rc:06.3f}",
                        "OFFICIAL_MDDATE_MDTIME",
                    ]
                    + levels
                )
                + "\n"
            ).encode()

        def test(data, t=d):
            return json.loads(invoke(day, "000001", t, "offline", data))

        edge = row(5.999, 6)
        first = row(2, 3, 10)
        require(
            test(edge)["r"] == d + 6 * S
            and test(row(5, 6.001))["reason"] == "no_frame",
            "end",
        )
        require(test(first + row(2, 3, 20) + edge)["reason"] == "same_r", "batch")
        require(
            test(row(3, 3))["reason"] == "clock_invalid"
            and test(row(0, 3))["reason"] == "no_frame",
            "causal",
        )
        front = test(edge + first)
        require(
            front["r"] == d + 3 * S
            and rp.match(front, "buy", 1010, 100)["levels"] == 10,
            "sweep",
        )
        require(test(row(2, 3, 0) + edge)["reason"] == "invalid_depth", "skip")


def prepare(rp):
    require(
        Path(rp.__file__).resolve().parent
        == ROOT / "exec-src/research/t0_index_alpha/exec"
        and os.environ.get("SIRUI_DB_NAME", "l2") == "l2",
        "origin",
    )
    frozen = freeze()
    pages = [(x["day"], x["code"], t) for x in frozen["chosen"] for t in TIMES]
    require(len(set(pages)) == len(pages) == 16, "budget")
    plans = [render(rp, *v) for v in pages]
    require(len(set(plans)) == 16, "repeated plan")
    synthetic(rp)
    for request in pages:
        mock = b'{"queries":1,"rows":0,"bytes":0}\n'
        require(decode(mock, request)[0]["rows"] == 0, "empty page")
    gate = {
        "model": sha256_file(Path(__file__)),
        "binary": sha256_file(BIN),
        "exec_revision": EXEC,
        "prior": W24,
        "locked": fingerprint(frozen),
        "daily": frozen["daily"],
        "selected": fingerprint(frozen["chosen"]),
        "plans": fingerprint([digest(raw) for raw in plans]),
        "columns": rp.COLUMNS,
        "queries": 0,
        "snapshot": "l2.snapshot",
        "venue": "XSHE",
        "dates": list(DAYS),
        "decision_ns": list(TIMES),
        "memory_scaling": "streaming_bounded",
        "threads": 16,
        "max_rows": 800000,
        "max_bytes": 64 << 20,
    }
    return gate, frozen["chosen"], list(zip(pages, plans, strict=True))


def decode(raw, request):
    header, payload = raw.split(b"\n", 1)
    meta = json.loads(header)
    require(
        meta["queries"] == 1
        and meta["bytes"] == len(payload) < 4194304
        and meta["rows"] == payload.count(b"\n") <= 50000
        and (not payload or payload.endswith(b"\n")),
        "page",
    )
    book = json.loads(invoke(*request, "offline", payload))
    require(book["rows"] == meta["rows"], "rows")
    if book["reason"] == "ok":
        d = request[2]
        require(
            d < book["e"] < book["r"] <= d + 6 * S and book["r"] >= d + 3 * S, "clock"
        )
        for side in ("ask", "bid"):
            levels = book[side]
            require(len(levels) == 10, "levels")
            for i, (price, n) in enumerate(levels):
                if (price or n) and i and not levels[i - 1][0]:
                    book["reason"] = "gap"
    return book, meta


def fetch(rp, idx, request, plan, gate, verify):
    require(0 <= idx < 16, "page index")
    path = ROOT / "pages" / f"{idx:02}.raw"
    path.parent.mkdir(exist_ok=True)
    record = path.with_suffix(".json")
    sig = fingerprint([gate, idx, request, digest(plan)])
    if record.exists():
        doc = oof._load(record)
        require(
            doc["identity"] == sig
            and doc["sha256"] == fingerprint(doc["data"])
            and sha256_file(path) == doc["data"]["sha"]
            and path.with_suffix(".started").is_file(),
            "pin",
        )
        raw = path.read_bytes()
    else:
        require(
            not verify
            and not path.exists()
            and not path.with_suffix(".started").exists(),
            "unsealed attempt",
        )
        start = time.monotonic()
        raw = rp.once(path, lambda: invoke(*request, "page", plan))
        elapsed = time.monotonic() - start
    book, meta = decode(raw, request)
    pin = seal(
        record,
        sig,
        lambda: {
            "sha": digest(raw),
            "wall": elapsed,
            "plan": digest(plan),
            "meta": meta,
        },
    )
    require(pin["meta"] == meta and pin["sha"] == digest(raw), "page pin")
    return book, pin


def sweep(rp, book, buy, n):
    if book["reason"] != "ok":
        return {"reason": book["reason"], "filled": None}
    levels = book["ask" if buy else "bid"]
    prices = [p for p, q in levels if p and q]
    boundary = (max(prices) if buy else min(prices)) if prices else 0
    result = rp.match(book, "buy" if buy else "sell", boundary, n)
    delta = result["gross_fen"] - levels[0][0] * result["filled"]
    result["impact_fen"] = delta if buy else -delta
    result["tick_fen"] = result["filled"]
    require(
        0 <= result["filled"] <= n
        and result["impact_fen"] >= 0
        and result["fee_1e7"] == result["gross_fen"] * (9 if buy else 59),
        "cost",
    )
    return result


def pairing(rp, opening, closing, window):
    entry = sweep(rp, opening, True, 100)
    n = entry["filled"]
    result = {
        "entry": entry,
        "exit": None,
        "open_unknown": n is None,
        "pending": None,
        "net_1e7": None,
        "tick_net_1e7": None,
        "window": window,
        "window_yuan_on_open": None,
    }
    if n is None:
        return result
    result["pending"] = n
    if not n or n < 100 or entry["ack"] > TIMES[1]:
        return result
    exit_leg = sweep(rp, closing, False, n)
    result["exit"] = exit_leg
    if exit_leg["filled"] is None:
        result["exit_unknown_shares"] = n
        return result
    result["pending"] = n - exit_leg["filled"]
    if result["pending"]:
        return result
    net = (
        (exit_leg["gross_fen"] - entry["gross_fen"]) * 100000
        - entry["fee_1e7"]
        - exit_leg["fee_1e7"]
    )
    result.update(
        net_1e7=net,
        tick_net_1e7=net - 2 * n * 100000,
        window_yuan_on_open=None
        if window is None
        else entry["gross_fen"] * window[-1] / 1e6,
    )
    return result


def aggregate(rows):
    counts = Counter()
    status = {leg: Counter() for leg in ("entry", "exit")}
    for r in rows:
        counts["requests"] += 1
        z = r["pair"]
        counts["window_seen"] += int(z["window"] is not None)
        counts["no_long"] += int(r["no_long"])
        for leg, book in zip(status, r["books"], strict=True):
            status[leg][book["reason"] if book["rows"] else "empty"] += 1
            if book["reason"] == "ok":
                counts[leg + "_E_before_arrival"] += int(
                    book["e"] < (TIMES[leg == "exit"] + 3 * S)
                )
            fill = z[leg]
            if fill is not None and fill["filled"] is not None:
                for k in ("filled", "fee_1e7", "impact_fen", "gross_fen", "tick_fen"):
                    counts[leg + "_" + k] += fill[k]
        counts["entry_unknown_shares"] += 100 * int(z["open_unknown"])
        if z["pending"] is not None:
            counts["pending_no_confirmed_close"] += z["pending"]
            counts["known_entry_unfilled"] += 100 - z["entry"]["filled"]
        counts["exit_unknown_shares"] += z.get("exit_unknown_shares", 0)
    require(
        counts["requests"] * 100
        == counts["entry_unknown_shares"]
        + counts["known_entry_unfilled"]
        + counts["entry_filled"]
        and counts["entry_filled"]
        == counts["exit_filled"] + counts["pending_no_confirmed_close"],
        "inventory",
    )
    done = [r["pair"] for r in rows if r["pair"]["net_1e7"] is not None]
    paired = [v for v in done if v["window_yuan_on_open"] is not None]
    return {
        "counts": counts,
        "frames": status,
        "closed": len(done),
        "paired": len(paired),
        "closed_net_1e7": sum(v["net_1e7"] for v in done) if done else None,
        "stressed_1e7": sum(v["tick_net_1e7"] for v in done) if done else None,
        "paired_net_1e7": sum(v["net_1e7"] for v in paired) if paired else None,
        "paired_window_yuan": sum(v["window_yuan_on_open"] for v in paired)
        if paired
        else None,
    }


def run(mode, admit):
    from importlib import import_module

    rp = import_module("exec.relay_probe")
    gate, chosen, plans = prepare(rp)
    path = ROOT / "gate.json"
    if mode == "gate":
        require(seal(path, gate["model"], lambda: gate) == gate, "gate mismatch")
        print(sha256_file(path))
        return
    require(
        admit and sha256_file(path) == admit and oof._load(path)["data"] == gate,
        "admission",
    )
    if mode == "run":
        guard = oof._load(ROOT / "gate.efficiency.json")
        require(
            guard["passed"]
            and guard["metrics"]["memory_scaling"] == "streaming_bounded",
            "guard",
        )
    _, _, _, inv, keys = e.parents(True)
    quotes = {
        d: w.cache(d, e.quote_object(d, inv), keys[d]["keys_sha256"]) for d in DAYS
    }
    rows = []
    receipts = []
    for i, item in enumerate(chosen):
        frames = []
        for j in (2 * i, 2 * i + 1):
            request, plan = plans[j]
            require(request == (item["day"], item["code"], TIMES[j % 2]), "key")
            book, pin = fetch(rp, j, request, plan, admit, mode == "verify")
            frames.append(book)
            receipts.append(pin)
        windows, flags = quotes[item["day"]]
        pair = pairing(rp, *frames, windows.get(item["code"]))
        rows.append(
            {
                "intent": item,
                "books": frames,
                "pair": pair,
                "no_long": item["code"] in flags,
            }
        )
    require(
        len(receipts) == 16
        and sum(r["meta"]["bytes"] for r in receipts) <= 64 << 20
        and sum(r["meta"]["rows"] for r in receipts) <= 800000,
        "budget",
    )
    details = ROOT / "details.json"
    if mode == "verify":
        require(details.is_file() and (ROOT / "summary.json").is_file(), "verify only")
    require(
        fingerprint(seal(details, admit, lambda: rows)) == fingerprint(rows), "detail"
    )
    doc = {
        "gate": admit,
        "details": sha256_file(details),
        "pages": receipts,
        "total": aggregate(rows),
        "tags": {
            tag: aggregate([r for r in rows if r["intent"]["tag"] == tag])
            for tag in TAGS
        },
        "daily": {
            d: {
                "requests": 2,
                "closed": sum(
                    r["pair"]["net_1e7"] is not None
                    for r in rows
                    if r["intent"]["day"] == d
                ),
            }
            for d in DAYS
        },
        "conditional": True,
        "independent_limit": False,
        "account": False,
        "trade_ready": False,
    }
    out = ROOT / "summary.json"
    require(seal(out, admit, lambda: doc) == doc, "summary")
    print(sha256_file(out))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("gate", "run", "verify"))
    parser.add_argument("--admit-sha")
    args = parser.parse_args()
    run(args.mode, args.admit_sha)
