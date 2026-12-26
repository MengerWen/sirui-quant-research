"""Read-only W27 replay import. All exported trading days settle independently."""

import argparse
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

ROOT = Path("/tmp/wangly-t0ia-model-w28")
PARENT = ROOT.with_name("wangly-t0ia-model-w27")
RECEIPT = "449349e1c5258c422d84c9d3076259f7dfe9525d217d24d4c3ba3e0e6adc419b"
DETAILS = "b9c910507b099ef2aa6e6e085d8ea38137d441d4a724504763be3567492f5a69"
JOIN = "4e3ce11cc879919762f9009cc6c8b2a767452817"
LEDGER = "60559528348eac4616c9d89c1d15ef3dfa596e02"
DAYS = ("2024-12-16", "2024-12-17", "2024-12-20", "2024-12-25")
ARMS = {"T": "T_relative_bp", "D": "D4b", "B": "B0"}
TAGS = ("T", "D", "B", "TD", "TB", "DB", "TDB")
PHASES = (
    "roster",
    "entry_plan",
    "entry_report",
    "exit_plan",
    "exit_report",
    "terminal",
)
S = 10**9
OPEN, CLOSE = 34505 * S, 40800 * S
CASH = 3_000_000 * 10**7
VERSION = "xshe-frozen-import-v1"


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fp(doc):
    return digest(
        json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    )


def pinned(path, sha):
    check(path.is_absolute() and path == path.resolve() and path.is_file(), "file")
    data = path.read_bytes()
    check(digest(data) == sha, "file digest")
    return json.loads(data)


def read_phase(root, manifest_sha256, day, arm, phase):
    """Reader for join. Never opens a later stage. A trusted manifest hash is required."""
    root = Path(root)
    check(day in DAYS and arm in ARMS and phase in PHASES, "scope")
    manifest = pinned(root / "manifest.json", manifest_sha256)["data"]
    check(
        manifest["version"] == VERSION
        and manifest["parent"] == RECEIPT
        and manifest["ledger"] == LEDGER
        and manifest["join"] == JOIN,
        "contract",
    )
    info = manifest["daily"][day][arm]
    path = root / day / arm / (phase + ".json")
    item = pinned(path, info["phases"][phase])
    pos = PHASES.index(phase)
    prev = info["phases"][PHASES[pos - 1]] if pos else info["axis"]
    check(
        item["identity"] == [VERSION, day, arm, phase, prev]
        and item["sha256"] == fp(item["data"]),
        "stage",
    )
    rows = item["data"]
    codes = [x["code"] for x in rows]
    check(
        codes == sorted(set(codes))
        and fp(codes) == info["axis"]
        and len(rows) == info["n"]
        and all(
            x["date"] == day and x["arm"] == arm and x["exchange"] == "XSHE"
            for x in rows
        ),
        "axis",
    )
    return rows


def base(row):
    return {
        k: row[k]
        for k in (
            "date",
            "arm",
            "exchange",
            "code",
            "event_id",
            "leg_id",
            "board",
            "tag",
        )
    }


def member(day, c, arm, record, prior, weight):
    check(
        day in DAYS
        and c.isascii()
        and re.fullmatch(r"(?:00[0-3]|30[0-2])\d{3}", c)
        and arm in ARMS
        and record["tag"] in TAGS
        and arm in record["tag"]
        and prior < day,
        "member",
    )
    principal = record["amounts"][arm]
    check(
        weight[0] == "positive"
        and 0 < principal <= float(Decimal(weight[1]) * 97000000),
        "weight",
    )
    key = fp([VERSION, day, arm, c])
    return {
        "date": day,
        "arm": arm,
        "exchange": "XSHE",
        "code": c,
        "board": c[:2],
        "tag": record["tag"],
        "event_id": key,
        "leg_id": key,
        "principal_yuan": principal,
        "weight_date": prior,
        "weight_fraction": weight[1],
        "signal_ready_ns": None,
        "source_received_ns": None,
        "feature_available_ns": None,
        "old_sellable": None,
        "status": "missing_evidence",
        "official_eligible": False,
    }


def plan(row, quote, limit, qty, opening):
    d = OPEN if opening else CLOSE
    check(quote["price"] == limit, "limit mismatch")
    if limit is not None:
        check(
            type(limit) is int
            and limit > 0
            and quote["reason"] == "ok"
            and d - 6 * S <= quote["e"] < quote["r"] <= d,
            "prior quote",
        )
    else:
        check(quote["reason"] != "ok", "missing price")
    check(qty is None or type(qty) is int and qty >= 0 and qty % 100 == 0, "lots")
    side = "buy" if opening else "sell"
    order_id = row["leg_id"] + "/" + side
    intent = None
    if limit and qty:
        intent = {
            "date": row["date"],
            "exchange": "XSHE",
            "code": row["code"],
            "decision_ns": d,
            "event_id": row["event_id"],
            "model_id": ARMS[row["arm"]],
            "side": side,
            "order_id": order_id,
            "leg_id": row["leg_id"],
            "kind": "open" if opening else "close",
            "qty": qty,
            "limit": limit / 100,
            "reference": limit / 100,
            "source_received_ns": None,
            "feature_available_ns": None,
            "fold": "",
            "mature_day": "",
            "source_hash": "",
            "sequence": 0,
            "passive": False,
        }
    return dict(
        **base(row),
        quote=quote,
        limit_fen=limit,
        decision_ns=d,
        qty_if_priced=qty,
        order_id=order_id,
        side=side,
        intent=intent,
        official_eligible=False,
    )


def entry(row, prior):
    q = prior["quotes"][0]
    o = prior["intents"][row["arm"]]
    check(o["principal"] == row["principal_yuan"], "principal")
    result = plan(row, q, o["buy"], o["n"], True)
    price = o["buy"]
    qty = None if price is None else int(Decimal(str(o["principal"])) // price) * 100
    reserve = None if qty is None else qty * price * 100009
    check(qty == o["n"] and reserve == o["reserve"], "frozen size")
    return dict(**result, principal_yuan=o["principal"], reserve_1e7=reserve)


def exit_plan(row, prior, opened):
    qty = opened["filled"]
    if qty:
        check(opened["ack_ns"] <= CLOSE, "entry ack")
    return plan(
        row,
        prior["quotes"][1],
        prior["intents"][row["arm"]]["sell"],
        None if qty is None else qty // 100 * 100,
        False,
    )


def response(order, book, fill):
    d = order["decision_ns"]
    qty, limit = order["qty_if_priced"], order["limit_fen"]
    buy = order["side"] == "buy"
    valid = book["reason"] == "ok"
    event, received = book.get("e"), book.get("r")
    best = None
    if valid:
        check(
            d < event < received <= d + 6 * S and received >= d + 3 * S,
            "execution frame",
        )
        levels = book["ask" if buy else "bid"]
        check(len(levels) == 10, "ladder")
        best = levels[0][0] or None
    data = dict(
        **base(order),
        order_id=order["order_id"],
        side=order["side"],
        arrival_ns=d + 3 * S,
        event_ns=event,
        received_ns=received,
        book_reason=book["reason"],
        first_fen=best,
        fill_ns=None,
        simulated=True,
        ack_ns=None,
        filled=None,
        report_fields=None,
        price_yuan=None,
        gross_fen=None,
        fee_1e7=None,
        impact_fen=None,
        limit_loss=None,
        depth_loss=None,
        adverse_gap_fen=None,
        vs_prior_fen_shares=None,
    )
    if not qty:
        check(fill is None, "unexpected result")
        return dict(**data, reason="no_request" if qty == 0 else "unknown_request")
    if limit is None or not valid:
        reason = "no_limit" if limit is None else book["reason"]
        check(fill and fill["filled"] is None and fill["reason"] == reason, "evidence")
        return dict(**data, reason=reason)
    n = fill["filled"]
    gross = fill["gross_fen"]
    sign = 1 if buy else -1
    check(
        type(n) is int
        and 0 <= n <= qty
        and type(gross) is int
        and gross >= 0
        and (gross > 0) == (n > 0)
        and sign * (gross - limit * n) <= 0
        and fill["ack"] == received + 50_000_000
        and fill["fee_1e7"] == gross * (9 if buy else 59)
        and fill["impact_fen"] == sign * (gross - n * (best or 0))
        and n + fill["limit_loss"] + fill["depth_loss"] == qty
        and min(fill["depth_loss"], fill["limit_loss"]) >= 0,
        "signed execution",
    )
    data.update(
        filled=n,
        ack_ns=fill["ack"],
        price_yuan=gross / (100 * n) if n else None,
        adverse_gap_fen=sign * (best - limit) if best else None,
        vs_prior_fen_shares=sign * (gross - limit * n) if n else None,
    )
    data["report_fields"] = {
        "date": order["date"],
        "order_id": order["order_id"],
        "code": order["code"],
        "side": order["side"],
        "arrival_ns": d + 3 * S,
        "event_ns": event,
        "received_ns": received,
        "fill_ns": None,
        "ack_ns": fill["ack"],
        "qty": n,
        "price": data["price_yuan"] if n else 0,
        "reason": fill["reason"],
        "queue_proof": "",
    }
    data.update(
        {
            k: fill[k]
            for k in (
                "reason",
                "gross_fen",
                "fee_1e7",
                "limit_loss",
                "depth_loss",
                "impact_fen",
            )
        }
    )
    return data


def terminal(row, a, b, result, exit_order):
    qty, sold = a["filled"], b["filled"]
    left = result["pending"]
    if qty is None:
        check(left in (0, None) and sold is None, "no opening")
    else:
        check(left == qty - (sold or 0) and left >= 0, "share delta")
    paid = None if qty is None else a["gross_fen"] * 100009
    proceeds = None if sold is None else b["gross_fen"] * 99941
    pending_cost = Fraction(paid * left, qty) if qty else Fraction()
    matched = Fraction(proceeds) - paid + pending_cost if sold else None
    check(
        (result["net"] is None if not sold or left else result["net"] == matched), "net"
    )
    causes = {}
    if left:
        if qty % 100:
            causes["odd"] = qty % 100
        if sold is None and qty >= 100:
            reason = (
                "prior_" + exit_order["quote"]["reason"]
                if b["reason"] == "no_limit"
                else "post_" + b["reason"]
            )
            causes[reason] = qty // 100 * 100
        if sold is not None:
            for reason in ("limit_loss", "depth_loss"):
                if b[reason]:
                    causes[reason] = b[reason]
        check(sum(causes.values()) == left, "pending attribution")
    check(
        Fraction((proceeds or 0) - (paid or 0)) == (matched or 0) - pending_cost, "cash"
    )
    return dict(
        **base(row),
        pending=left,
        pending_reasons=causes,
        paid_1e7=paid,
        proceeds_1e7=proceeds,
        pending_cost_yuan=float(pending_cost / 10**7) if left else None,
        matched_yuan=float(matched / 10**7) if matched is not None else None,
        raw_close_fen=None,
        close_source=None,
        close_value_yuan=None,
        liquidation_fee_yuan=None,
        missing_mark=bool(left),
        official_eligible=False,
    )


def build(rows, priors, results, emit):
    # Each transition receives only the corresponding side of the signed record.
    emit("roster", rows)
    orders = [entry(r, priors[r["code"]]) for r in rows]
    check(sum(o["reserve_1e7"] or 0 for o in orders) <= CASH, "cash reserve")
    emit("entry_plan", orders)

    def reports(plans, leg, idx):
        return [
            response(
                o,
                results[o["code"]]["books"][idx],
                results[o["code"]]["arms"][o["arm"]][leg],
            )
            for o in plans
        ]

    opened = reports(orders, "entry", 0)
    emit("entry_report", opened)
    exits = [
        exit_plan(r, priors[r["code"]], a) for r, a in zip(rows, opened, strict=True)
    ]
    emit("exit_plan", exits)
    closed = reports(exits, "exit", 1)
    emit("exit_report", closed)
    end = [
        terminal(r, a, b, results[r["code"]]["arms"][r["arm"]], e)
        for r, a, b, e in zip(rows, opened, closed, exits, strict=True)
    ]
    emit("terminal", end)
    return list(zip(rows, orders, opened, exits, closed, end, strict=True))


def distribution(values):
    if not values:
        return {"n": 0, "mean": None}
    seq = sorted(values)
    return {
        "n": len(seq),
        "mean": math.fsum(seq) / len(seq),
        "lo": seq[0],
        "hi": seq[-1],
        "p50": seq[math.ceil(0.5 * len(seq)) - 1],
        "p90": seq[math.ceil(0.9 * len(seq)) - 1],
        "adverse": sum(v > 0 for v in seq),
        "flat": seq.count(0),
        "favorable": sum(v < 0 for v in seq),
    }


def aggregate(records):
    sums = Counter()
    why = defaultdict(Counter)
    gaps = defaultdict(list)
    pending = Fraction()
    for row, o, a, e, b, t in records:
        sums["principal_yuan"] += row["principal_yuan"]
        sums["reserved_1e7"] += o["reserve_1e7"] or 0
        if o["limit_fen"] is None:
            sums["unpriced"] += 1
            sums["unpriced_yuan"] += row["principal_yuan"]
        else:
            sums["requested_shares"] += o["qty_if_priced"]
            sums["requested_fen"] += o["limit_fen"] * o["qty_if_priced"]
        for prefix, plan_row, leg in (("entry", o, a), ("exit", e, b)):
            for name, reason in (
                ("prior", plan_row["quote"]["reason"]),
                ("book", leg["book_reason"]),
                ("result", leg["reason"]),
            ):
                why[prefix + "_" + name][reason] += 1
            if leg["adverse_gap_fen"] is not None:
                gaps[prefix + "_first"].append(leg["adverse_gap_fen"])
            if leg["filled"] is not None:
                for name in (
                    "filled",
                    "gross_fen",
                    "fee_1e7",
                    "impact_fen",
                    "limit_loss",
                    "depth_loss",
                ):
                    sums[prefix + "_" + name] += leg[name]
            if leg["filled"]:
                gaps[prefix + "_execution"].append(
                    leg["vs_prior_fen_shares"] / leg["filled"]
                )
                sums[prefix + "_adverse_fen"] += leg["vs_prior_fen_shares"]
        if o["qty_if_priced"] == 0:
            sums["below_lot"] += 1
        if o["qty_if_priced"] and a["filled"] is None:
            sums["unknown_entry_keys"] += 1
            sums["unknown_entry_shares"] += o["qty_if_priced"]
        if e["qty_if_priced"] and b["filled"] is None:
            sums["unknown_exit_shares"] += e["qty_if_priced"]
        if a["filled"]:
            sums["opened"] += 1
        elif a["filled"] == 0:
            sums["unopened"] += 1
        if t["pending"]:
            sums["pending_keys"] += 1
            sums["pending_shares"] += t["pending"]
            if b["filled"]:
                sums["partial_closes"] += 1
            for reason, n in t["pending_reasons"].items():
                amount = Fraction(t["paid_1e7"] * n, a["filled"])
                pending += amount
                why["pending_shares"][reason] += n
                why["pending_cost_yuan"][reason] += float(amount / 10**7)
        elif a["filled"]:
            sums["closed"] += 1
    check(
        len(records)
        == sum(
            sums[k]
            for k in (
                "opened",
                "unopened",
                "unpriced",
                "below_lot",
                "unknown_entry_keys",
            )
        )
        and sums["requested_shares"]
        == sum(
            sums[k]
            for k in (
                "entry_filled",
                "entry_limit_loss",
                "entry_depth_loss",
                "unknown_entry_shares",
            )
        ),
        "request coverage",
    )
    paid = sums["entry_gross_fen"] * 100009
    proceeds = sums["exit_gross_fen"] * 99941
    check(
        paid <= sums["reserved_1e7"]
        and sums["entry_filled"] == sums["exit_filled"] + sums["pending_shares"],
        "reconcile",
    )
    matched = Fraction(proceeds - paid) + pending
    check(
        abs(
            math.fsum(t["matched_yuan"] or 0 for *_, t in records)
            - float(matched / 10**7)
        )
        < 1e-6,
        "matched",
    )
    # This is a required total terminal value for the evidenced cash flows only.
    need = paid - proceeds
    left = sums["pending_shares"]
    stats = {
        "keys": len(records),
        "paid_1e7": paid,
        "proceeds_1e7": proceeds,
        "cash_delta_1e7": -need,
        "pending_cost_yuan": float(pending / 10**7),
        "missing_mark_keys": sums["pending_keys"],
        "paired_net_yuan": float(matched / 10**7) if sums["exit_filled"] else None,
        "required_terminal_yuan": need / 10**7 if left else None,
        "required_average_yuan": need / (10**7 * left) if left else None,
        "conditional_marked_yuan": None
        if left or not records or any(a["filled"] is None for _, _, a, *_ in records)
        else -need / 10**7,
        "close_mark_yuan": None,
        "liquidation_fee_yuan": None,
        "account_net_yuan": None,
        "causes": dict(why),
        "gaps": {
            k: distribution(gaps[k])
            for k in ("entry_first", "exit_first", "entry_execution", "exit_execution")
        },
    }
    for k in (
        "unpriced",
        "unopened",
        "below_lot",
        "unknown_entry_keys",
        "unknown_entry_shares",
        "unknown_exit_shares",
        "opened",
        "closed",
        "pending_shares",
        "pending_keys",
        "partial_closes",
        "entry_filled",
        "exit_filled",
        "entry_limit_loss",
        "exit_limit_loss",
        "entry_depth_loss",
        "exit_depth_loss",
    ):
        sums.setdefault(k, 0)
    stats.update(sums)
    for side in ("entry", "exit"):
        q = sums[side + "_filled"]
        stats[side + "_weighted_adverse_fen"] = (
            sums[side + "_adverse_fen"] / q if q else None
        )
    return stats


def arm_summary(rows):
    metrics = aggregate(rows)
    for day in DAYS:
        if any(row[0]["date"] == day for row in rows):
            check(
                sum(row[1]["reserve_1e7"] or 0 for row in rows if row[0]["date"] == day)
                <= CASH,
                "reserve",
            )
    return {
        "total": metrics,
        "strata": {k: aggregate([r for r in rows if r[0]["tag"] == k]) for k in TAGS},
        "boards": {
            k: aggregate([r for r in rows if r[0]["board"] == k]) for k in ("00", "30")
        },
        "ownership": {
            k: aggregate([r for r in rows if (len(r[0]["tag"]) > 1) == shared])
            for k, shared in (("shared", True), ("exclusive", False))
        },
    }


def write_arm(root, day, arm, rows, priors, results, verify):
    from .frozen_rank import seal, sha256_file

    path = root / day / arm
    if not verify:
        path.mkdir(parents=True, exist_ok=True)
    codes = [x["code"] for x in rows]
    check(
        codes == sorted(set(codes))
        and all(x["arm"] == arm and x["date"] == day for x in rows),
        "day arm",
    )
    axis = fp(codes)
    phases = {}

    def emit(phase, data):
        target = path / (phase + ".json")
        check(not verify or target.is_file(), "missing phase")
        prev = list(phases.values())[-1] if phases else axis
        check(
            phase == PHASES[len(phases)]
            and seal(target, [VERSION, day, arm, phase, prev], lambda: data) == data,
            "stage changed",
        )
        phases[phase] = sha256_file(target)

    data = build(rows, priors, results, emit)
    return {"n": len(rows), "axis": axis, "phases": phases}, data


def mark_inventory():
    import pyarrow.parquet as pq

    from .shards import date_bounds

    base = ROOT.parent
    manifest = pinned(
        base / "wangly-t0ia-model-w8/anchors/raw/reference/manifest.json",
        "41b85531730600bbe044cecec440865d6878af261f725bc65ed73ab4b0612728",
    )
    check(not set(DAYS).intersection(manifest["days"]), "review signed closes")
    footers = pinned(
        base / "wangly-t0ia-model-w19/footers.json",
        "b1f9a7a4abb9dd9fe0c58bac13c721499353c7eb012ad27fd73bc1d65743e1ac",
    )
    inspected = {}
    for day in DAYS:
        (obj,) = [x for x in footers if x["date"] == day and x["kind"] == "quotes"]
        path = base / "wangly-t0ia-model-w23/cache" / (day + ".parquet")
        check(
            path == path.resolve() and path.stat().st_size == obj["bytes"] <= 128 << 20,
            "quotes path",
        )
        with pq.ParquetFile(path) as pf:
            date_bounds(pf, "date", day, day)
            cols = pf.schema_arrow.names
            check(
                digest(path.read_bytes()) == obj["sha256"]
                and len(cols) == 25
                and not any(
                    re.search(
                        "close|last_price|eod|settle|final|15[0:]|ccy|currency|adjust|basis|factor",
                        k,
                        re.IGNORECASE,
                    )
                    for k in cols
                ),
                "review schema",
            )
            inspected[day] = {
                "schema_sha256": fp(cols),
                "sha256": obj["sha256"],
                "columns": len(cols),
                "verified_close": False,
            }
    return {
        "morning_labels": inspected,
        "raw_reference_overlap": 0,
        "approved_closing_days": 0,
        "needed": [
            "date",
            "XSHE code",
            "raw unadjusted CNY close",
            "price scale",
            "source revision",
            "sha256",
        ],
        "conditional_only": True,
    }


def sources():
    from . import prior_limits as m
    from .frozen_rank import sha256_file

    parent = pinned(PARENT / "receipts/model-w27-receipt.json", RECEIPT)
    proof = parent["proof_hashes"]
    check(
        proof["details.json"] == DETAILS
        and all(
            (PARENT / key).resolve() == PARENT / key
            and sha256_file(PARENT / key) == val
            for key, val in proof.items()
        ),
        "W27 files",
    )
    summary = parent["summary"]
    gate = parent["gate"]
    check(
        summary == pinned(PARENT / "summary.json", proof["summary.json"])["data"]
        and gate == pinned(PARENT / "gate.json", proof["gate.json"])["data"]
        and summary["gate"] == proof["gate.json"]
        and summary["prior"] == proof["prior.json"]
        and summary["details"] == DETAILS
        and gate["locked"] == proof["lock.json"],
        "W27 chain",
    )
    lock = pinned(PARENT / "lock.json", gate["locked"])["data"]
    prior = pinned(PARENT / "prior.json", summary["prior"])["data"]
    check(
        len(summary["pages"]) == len(gate["plans"]) == 36
        and prior["pins"] == summary["pages"][:18]
        and lock["plans"] == gate["plans"],
        "page manifest",
    )
    seen = set()
    for i, (plan, pin) in enumerate(zip(gate["plans"], summary["pages"], strict=True)):
        phase = "pre" if i < 18 else "post"
        path = PARENT / "pages" / f"{i:02}.json"
        pg = pinned(path, pin["page_sha256"])
        check(
            plan["phase"] == phase
            and pin["index"] == i
            and pg["identity"]
            == fp([summary["gate"] if i < 18 else summary["prior"], i, plan])
            and pg["identity"] == path.with_suffix(".started").read_text()
            and fp(pg["data"]) == pg["sha256"],
            "page link",
        )
        day = plan["day"]
        codes = sorted(pg["data"]["rows"])
        check(
            day in DAYS and fp(codes) == plan["axis"] and len(codes) == plan["keys"],
            "day projection",
        )
        for c in codes:
            check((day, c, phase) not in seen, "duplicate")
            seen.add((day, c, phase))
    roster, _, legacy = m.parents()
    old = pinned(
        m.ROOT / "receipts/model-w26-receipt.json", parent["upstream_sha256"]["26"]
    )
    previous = pinned(m.ROOT / "prior.json", old["proof_hashes"]["prior.json"])["data"]
    check(
        len(previous["pins"]) == 16
        and all(
            sha256_file(m.ROOT / "pages" / f"{i:02}.raw") == v["sha"]
            for i, v in enumerate(previous["pins"])
        ),
        "old pages",
    )
    check(
        roster == lock["roster"] and [list(k) for k in legacy] == lock["excluded"],
        "parent plans",
    )
    omitted = {(d, c) for d, c, _ in legacy}
    check(
        seen
        == {
            (d, c, phase)
            for d in DAYS
            for c in roster[d]
            if (d, c) not in omitted
            for phase in ("pre", "post")
        }
        and len(seen) == 402,
        "new pages",
    )
    w22 = ROOT.with_name("wangly-t0ia-model-w22") / "full"
    masks = pinned(
        w22 / "summary.json",
        "f914cefeeb0c283899d5fc107673d30f81ba1f078f3673d4a8e5f9c3eabba48a",
    )["data"]["masks"]
    members = {}
    for d in DAYS:
        table = pinned(w22 / "masks" / (d + ".json"), masks[d])["data"]
        check(
            table["date"] == d
            and gate["axis"][d]["full_strata"]
            == Counter(v["tag"] for v in roster[d].values()),
            "strata",
        )
        members[d] = {
            k: [
                member(d, c, k, rec, table["prior"], table["mask"][c])
                for c, rec in sorted(roster[d].items())
                if k in rec["amounts"]
            ]
            for k in ARMS
        }

    def group(rows):
        out = {d: {} for d in DAYS}
        for rec in rows:
            d, c = rec["day"], rec["code"]
            check(d in DAYS and c in roster[d] and c not in out[d], "key")
            out[d][c] = rec
        check(all(set(out[d]) == set(roster[d]) for d in DAYS), "coverage")
        return out

    orders = group(prior["orders"])
    details = group(pinned(PARENT / "details.json", DETAILS)["data"])
    for a in previous["orders"]:
        check(orders[a["day"]][a["code"]] == a, "old order")
    old_results = pinned(m.ROOT / "details.json", old["proof_hashes"]["details.json"])[
        "data"
    ]
    for a in old_results:
        check(details[a["day"]][a["code"]]["arms"] == a["arms"], "old result")
    for dt in DAYS:
        for c, entry_row in orders[dt].items():
            check(
                set(entry_row["intents"])
                == set(roster[dt][c]["tag"])
                == set(details[dt][c]["arms"]),
                "arm coverage",
            )
    return (
        members,
        orders,
        details,
        summary,
        {
            "proof": proof,
            "parents": parent["upstream_sha256"],
            "masks": {d: masks[d] for d in DAYS},
            "marks": mark_inventory(),
            "raw_pages": 32,
            "range_pages": 36,
        },
    )


def crosscheck(stats, reference):
    for k in (
        "keys",
        "opened",
        "closed",
        "unopened",
        "below_lot",
        "unknown_entry_keys",
        "unknown_entry_shares",
        "unknown_exit_shares",
        "pending_shares",
        "pending_keys",
        "unpriced",
        "entry_filled",
        "exit_filled",
        "entry_gross_fen",
        "exit_gross_fen",
        "entry_fee_1e7",
        "exit_fee_1e7",
        "entry_depth_loss",
        "entry_limit_loss",
        "exit_depth_loss",
        "exit_limit_loss",
        "reserved_1e7",
    ):
        check(stats.get(k, 0) == reference.get(k, 0), "integer reconciliation")
    check(
        stats.get("requested_fen", 0) == reference.get("request_fen", 0)
        and abs(stats["pending_cost_yuan"] - reference["pending_cost_yuan"]) < 1e-6
        and (stats["paired_net_yuan"] is None) == (reference["matched_yuan"] is None)
        and abs((stats["paired_net_yuan"] or 0) - (reference["matched_yuan"] or 0))
        < 1e-6,
        "money",
    )


def settlement(day, records):
    states = {}
    for arm, rows in records.items():
        t = aggregate(rows)
        cash = CASH + t["cash_delta_1e7"]
        check(cash >= 0 and t["paid_1e7"] <= t["reserved_1e7"] <= CASH, "cash")
        states[arm] = {
            "date": day,
            "initial_1e7": CASH,
            "conditional_cash_1e7": cash,
            "conditional_marked_yuan": t["conditional_marked_yuan"],
            "account_net": None,
            "required_terminal_yuan": t["required_terminal_yuan"],
            "unmarked": t["missing_mark_keys"],
        }
    diffs = {}
    for x, y in (("T", "D"), ("T", "B"), ("D", "B")):
        gap = states[x]["conditional_cash_1e7"] - states[y]["conditional_cash_1e7"]
        diffs[x + "-" + y] = {
            "cash_only_yuan": gap / 1e7,
            "required_terminal_difference_yuan": -gap / 1e7
            if states[x]["unmarked"] or states[y]["unmarked"]
            else None,
            "marked_difference_yuan": None,
            "account_difference_yuan": None,
        }
    return {"states": states, "deltas": diffs, "carry": False}


def registration():
    return {
        "version": VERSION,
        "parent": RECEIPT,
        "details": DETAILS,
        "join": JOIN,
        "ledger": LEDGER,
        "module": digest(Path(__file__).read_bytes()),
        "memory_scaling": "resident_linear",
        "dates": list(DAYS),
        "trial_change": 0,
        "amount_scale": 10**7,
        "decision_ns": [OPEN, CLOSE],
        "cash_1e7": CASH,
        "phases": list(PHASES),
        "arms": ARMS,
        "independent_days": True,
    }


def run(mode, admit=None):
    from .frozen_rank import seal, sha256_file

    verify = mode == "verify"
    check(mode in ("gate", "export", "verify") and ROOT == ROOT.resolve(), "mode")
    identity = registration()
    check(
        pinned(ROOT / "registration.json", sha256_file(ROOT / "registration.json"))
        == identity,
        "registration",
    )
    if mode != "gate":
        gate = pinned(ROOT / "gate.json", admit)["data"]
        eff = json.loads((ROOT / "gate.efficiency.json").read_bytes())
        check(
            gate["identity"] == identity
            and eff["passed"]
            and eff["metrics"]["memory_scaling"] == "resident_linear",
            "admission",
        )
    members, orders, details, summary, evidence = sources()
    root = ROOT / ("pilot" if mode == "gate" else "daily")
    if not verify:
        root.mkdir(exist_ok=True)

    def record(name, sig, doc):
        path = root / name
        check(not verify or path.is_file(), "missing delivery")
        check(seal(path, sig, lambda: doc) == doc, "immutable")
        return sha256_file(path)

    daily = {}
    metrics = {}
    combined = defaultdict(list)
    needs = {}
    stockdays = 0
    for day in DAYS:
        daily[day] = {}
        rows = {}
        missing = defaultdict(list)
        for arm in ARMS:
            info, batch = write_arm(
                root, day, arm, members[day][arm], orders[day], details[day], verify
            )
            daily[day][arm] = info
            rows[arm] = batch
            combined[arm].extend(batch)
            for *_, t in batch:
                if t["missing_mark"]:
                    missing[t["code"]].append(arm)
            crosscheck(aggregate(batch), summary["daily"][day][arm]["totals"])
        stockdays += len(orders[day])
        needed = [
            {"date": day, "exchange": "XSHE", "code": c, "arms": arms}
            for c, arms in sorted(missing.items())
        ]
        needs[day] = {
            "unique": len(needed),
            "arm_rows": sum(map(len, missing.values())),
            "keys_sha256": fp(sorted(missing)),
            "file_sha256": record(day + "/missing.json", fp(daily[day]), needed),
        }
        metrics[day] = {
            "arms": {arm: aggregate(batch) for arm, batch in rows.items()},
            "settlement": settlement(day, rows),
        }
    report = {k: arm_summary(rows) for k, rows in combined.items()}
    for arm, data in report.items():
        crosscheck(data["total"], summary["arms"][arm]["totals"])
        for tag, t in data["strata"].items():
            crosscheck(t, summary["strata"][tag][arm]["totals"])
    check(stockdays == 209 and sum(map(len, combined.values())) == 381, "denominator")
    manifest = dict(**identity, daily=daily, needs=needs, evidence=evidence)
    pin = record("manifest.json", fp(identity), manifest)
    for day in DAYS:
        for arm in ARMS:
            for phase in PHASES:
                read_phase(root, pin, day, arm, phase)
    proof = {
        "identity": identity,
        "manifest": pin,
        "days": 4,
        "stockdays": stockdays,
        "arm_rows": 381,
        "phase_files": 72,
        "verified": True,
        "queries": 0,
        "memory_scaling": "resident_linear",
    }
    if mode == "gate":
        check(seal(ROOT / "gate.json", fp(identity), lambda: proof) == proof, "gate")
        return sha256_file(ROOT / "gate.json")
    check(proof == gate, "pilot equivalence")
    return record(
        "summary.json",
        pin,
        dict(
            **proof,
            results=report,
            daily=metrics,
            missing=needs,
            mark_check=evidence["marks"],
            official_days=0,
            account_net=None,
            continuous_account=None,
            separate_liquidation_fee=None,
            relative_index=None,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("gate", "export", "verify"))
    parser.add_argument("--admit-sha")
    args = parser.parse_args()
    print(run(args.mode, args.admit_sha))
