"""Bind a market-day checkpoint to the input version, accepted pages and output."""
import hashlib
import json
import os
import re


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fingerprint(obj):
    data = json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def coverage(identity, report):
    day, market = identity["day"], identity["market"]
    boards = report["boards"]
    require(report["date"] == day and report["market"] == market and report["mode"] == "fixture",
            "partition identity")
    expected = {"XSHE": {"00", "30"}, "XSHG": {"60", "68"}}[market]
    require(set(boards) == expected, "market boards")
    for key, rows in (("snapshot", "book_rows"), ("trade", "trade_rows")):
        source = report[key]
        require(re.fullmatch("[0-9a-f]{64}", source["sha256"]) and source["queries"] > 0
                and 0 <= source["max_bytes"] <= 64 * 1024**2 and 0 <= source["max_rows"] <= 1000000
                and source["rows"] == sum(b[rows] for b in boards.values()), "Doris source evidence")
    require(sum(b["intents"] for b in boards.values()) >= identity["events"] > 0,
            "missing requests")
    evidence = {}
    for board, b in boards.items():
        require(all(type(n) is int and n >= 0 for n in b.values()), "negative or noninteger count")
        require(0 < b["stocks"] <= b["intents"] and b["anchor_received"] <= b["stocks"]
                and b["usable_books"] + b["ambiguous_frames"] + b["excess_depth"] <= b["book_rows"]
                and b["no_exit_window"] <= b["rejected"] <= b["intents"]
                and b["unproved"] <= b["intents"] and b["tail"] <= b["intents"], "book counts")
        require(b["independent_trades"] + b["trade_invalid"] == b["trade_rows"]
                and b["trade_equal_clock"] <= b["trade_invalid"]
                and b["directed_trades"] + b["trade_duplicate"] + b.get("trade_ambiguous", 0)
                   + b.get("trade_repeated", 0) <= b["independent_trades"]
                and b["usable_trades"] == (b["directed_trades"] if market == "XSHE" else 0),
                "trade clock evidence")
        if identity.get("proof_version") == 1:
            groups = ["proof_"+g+"_" for g in ("grid","anchor","dynamic","tail_frame")]
            require(sum(b.get(g+"events",0) for g in groups)==b["intents"]
                    and b.get("proof_anchor_events",0)==b["stocks"], "window event counts")
            for g in groups:
                require(b.get(g+"aligned",0)<=b.get(g+"ok",0)<=b.get(g+"events",0)
                        and b.get(g+"legacy_values_match",0)<=b.get(g+"legacy_candidates",0),
                        "window evidence counts")
            for arm in ("active_", "passive_"):
                require(sum(b.get(arm+k,0) for k in ("odd","no_frame","no_quote",
                        "zero_depth","partial_depth"))==b[arm+"carry_shares"],"residual breakdown")
        if identity.get("sequence_version") == "raw-r-v1":
            require(b["raw_observed_rows"] + b["missing_receipts"] == b["book_rows"]
                    and 2*b["bundled_receipts"] <= b["bundled_rows"] <= b["raw_observed_rows"]
                    and sum(v for k,v in b.items() if k.startswith("raw_reason_")) == b["intents"]
                    and sum(v for k,v in b.items() if k.endswith("_raw_proven")) ==
                    b.get("raw_reason_ok",0), "raw window counts")
            require(identity.get("capture_source") in ("synthetic", "snapshot_projection")
                    and (identity["capture_source"] == "synthetic" or not b.get("raw_reason_ok")),
                    "unverified raw source")
        active = bool(b["usable_books"] and b["anchor_received"] and b["tail"])
        passive = active and bool(b["usable_trades"])
        require(identity["scope"] == "transport" or active, "missing active evidence")
        require(passive or not b["passive_open_shares"], "unproved passive fills")
        require(b["passive_filled_orders"] <= b["queued"] <= b["intents"]-b["rejected"],
                "queue counts")
        for arm in ("active_", "passive_"):
            filled = b[arm+"filled_orders"]
            opened, closed = b[arm+"open_shares"], b[arm+"close_shares"]
            require(opened == closed + b[arm+"carry_shares"]
                    and b[arm+"zero"] + filled == b["intents"]
                    and b[arm+"zero"] >= b["rejected"]
                    and b[arm+"partial"] <= filled <= b[arm+"open_prints"] <= opened
                    and bool(filled) == bool(opened) == bool(b[arm+"open_cents"])
                    and b[arm+"matched_open_cents"] <= b[arm+"open_cents"] <= b[arm+"both_cents"]
                    and bool(closed) == (b[arm+"both_cents"] > b[arm+"open_cents"]),
                    "execution totals")
        evidence[board] = dict(active=active, passive=passive,
                               independent_rate=b["independent_trades"]/max(1,b["trade_rows"]),
                               directed_rate=b["directed_trades"]/max(1,b["independent_trades"]))
    return evidence


def recover(out, identity):
    manifest = out.with_suffix(".json")
    if not manifest.exists():
        return None
    doc = json.loads(manifest.read_bytes())
    seal = doc.pop("seal", None)
    require(seal == fingerprint(doc), "checkpoint fingerprint")
    require(doc["identity"] == identity and doc["bytes"] == out.stat().st_size > 0
            and doc["sha256"] == digest(out), "sealed shard mismatch")
    require(doc["coverage"] == coverage(identity, doc["report"]), "coverage mismatch")
    doc["seal"] = seal
    return doc


def commit(out, staging, identity, report):
    if out.with_suffix(".json").exists():
        raise FileExistsError("already signed")
    evidence = coverage(identity, report)
    size = staging.stat().st_size
    require(size > 0, "empty output")
    sha = digest(staging)
    os.replace(staging, out)
    require(out.stat().st_size == size and digest(out) == sha, "readback mismatch")
    doc = dict(identity=identity, sha256=sha, bytes=size, report=report, coverage=evidence)
    doc["seal"] = fingerprint(doc)
    tmp = out.with_suffix(".json.part")
    tmp.write_text(json.dumps(doc, sort_keys=True))
    os.replace(tmp, out.with_suffix(".json"))
    return recover(out, identity)
