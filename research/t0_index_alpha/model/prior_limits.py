"""Receipt-causal XSHE limit scenarios on four frozen morning rosters."""

import argparse
import importlib
import json
import os
import re
import subprocess
import time
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from . import depth_probe as p
from .depth_probe import DAYS, TIMES, S, digest, w
from .frozen_rank import fingerprint, oof, require, seal, sha256_file

ROOT = Path("/tmp/wangly-t0ia-model-w26")
PARENT = "46a166da37e53bdb546828434866a883b443050a8e7c1692a995f9c15e78eaab"
GATE = "ec1a20f44f1348835d77b23357378816b64b03e1748cdd4a1be9734c3087abfb"
SUMMARY = "6f012774f996da469c083d893dda12cd8eb2c7dde4aff674302231f3b3d463bf"
LEGS = ("entry", "exit")
PRICE_SCALE = 100000
TRIAL = "xshe_common_head_own_prior_bbo_lots_20261226"


def validate_keys(keys):
    require(len(keys) == len(set(keys)) == 16, "duplicate or missing key")
    require(
        all(
            keys[i][:2] == keys[i + 1][:2] and (keys[i][2], keys[i + 1][2]) == TIMES
            for i in range(0, 16, 2)
        ),
        "paired keys",
    )
    for day, c, d in keys:
        require(
            day in DAYS and re.fullmatch(r"(?:00[0-3]|30[0-2])\d{3}", c) and d in TIMES,
            "scope",
        )
    require(
        Counter((dt, t) for dt, _, t in keys)
        == Counter({(dt, t): 2 for dt in DAYS for t in TIMES}),
        "legs",
    )


def native(key, mode, approved=b""):
    dt, c, t = key
    require(
        dt in DAYS
        and t in TIMES
        and re.fullmatch(r"(?:00[0-3]|30[0-2])\d{3}", c)
        and mode in ("plan", "capability", "page"),
        "native",
    )
    cmd = [ROOT / "prior_page", dt, c, LEGS[TIMES.index(t)], mode]
    r = subprocess.run(cmd, input=approved, capture_output=True, check=False)
    require(r.returncode == 0, "native stop")
    return r.stdout


def projection(rp, key, capability=False):
    dt, c, t = key
    raw = native(key, "capability" if capability else "plan")
    cols, table, where = raw.decode("ascii").splitlines()
    require(
        cols.split(maxsplit=1)[1].split(", ") == ["code", *rp.COLUMNS]
        and table.split()[-1] == "snapshot",
        "fields",
    )
    endpoints = ["000001", "000003"] if capability else [c, c]
    require(
        re.findall(r"code (?:>=|<=) '([0-9]{6})'", where) == endpoints
        and where.count("code") == 2
        and " IN " not in where
        and " OR " not in where,
        "range",
    )
    start, end = ("09:34:59", "09:35:05") if t == TIMES[0] else ("11:19:54", "11:20:00")
    require(
        where.count(dt) == 3
        and f"date = '{dt}'" in where
        and f"source_event_time >= '{dt} {start}'" in where
        and f"source_event_time < '{dt} {end}'" in where
        and where.count("source_event_time") == 2,
        "interval",
    )
    return raw


def stamp(s, day):
    require(
        s.startswith(day + " ")
        and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d{1,9})?", s),
        "timestamp",
    )
    z = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    return (3600 * z.hour + 60 * z.minute + z.second) * S + int(s[20:].ljust(9, "0"))


def quote(v, scale):
    x = Decimal(v) * scale
    require(x.is_finite() and 0 <= x == int(x), "price or quantity")
    return int(x)


def latest(key, body):
    day, c, d = key
    eligible = []
    m = Counter()
    for line in body.decode("ascii").splitlines():
        z = line.split("\t")
        require(len(z) == 44 and z[0] == c, "attribution")
        event = stamp(z[1], day)
        require(d - 6 * S <= event < d, "event boundary")
        if z[2] in ("", "NULL", r"\N", "0"):
            m["missing"] += 1
            continue
        received = stamp(z[2], day)
        if received > d:
            m["late"] += 1
        elif event >= received:
            m["reverse"] += 1
        else:
            eligible.append((received, event, z))

    def state(reason, **kw):
        return dict(price=None, reason=reason, counts=dict(m), **kw)

    if m["missing"]:
        return state("missing_clock")
    if not eligible:
        return state("invalid_clock" if m["reverse"] else "no_frame")
    r, e, row = max(eligible)
    if sum(t == r for t, _, _ in eligible) > 1:
        return state("same_r")
    if e < max(v[1] for v in eligible):
        return state("stale_event")
    if row[3] != "OFFICIAL_MDDATE_MDTIME":
        return state("basis")
    ask, bid = [(quote(row[j], 100), quote(row[j + 10], 1)) for j in (4, 24)]
    if any(bool(px) != bool(n) for px, n in (ask, bid)):
        return state("invalid_depth")
    if ask[0] and bid[0] and ask[0] <= bid[0]:
        return state("crossed")
    px = (ask if d == TIMES[0] else bid)[0]
    if not px:
        return state("missing_ask" if d == TIMES[0] else "missing_bid")
    return {
        "price": px,
        "reason": "ok",
        "r": r,
        "e": e,
        "one_sided": not (ask[0] and bid[0]),
        "counts": dict(m),
    }


def order(principal, prices):
    buy, sell = prices
    require(
        0 < principal <= w.LIMIT
        and all(v is None or type(v) is int and v > 0 for v in prices),
        "order",
    )
    # W24 principal excludes the buy fee. The parent reserved the fee separately.
    n = None if buy is None else int(Decimal(str(principal)) // buy) * 100
    reserve = None if n is None else n * buy * (PRICE_SCALE + 9)
    if reserve is not None:
        require(reserve <= principal * 1e7 * (1 + w.BUY) + 1, "reserve")
    return {
        "buy": buy,
        "sell": sell,
        "n": n,
        "reserve": reserve,
        "principal": principal,
    }


def leg(rp, book, buy, limit, n):
    if limit is None or book["reason"] != "ok":
        return {
            "filled": None,
            "reason": "no_limit" if limit is None else book["reason"],
        }
    side = "ask" if buy else "bid"
    levels = book[side]
    hit = rp.match(book, "buy" if buy else "sell", limit, n)
    qty = hit["filled"]
    visible = min(n, sum(v for _, v in levels))
    impact = (hit["gross_fen"] - qty * levels[0][0]) * (1 if buy else -1)
    require(
        0 <= qty <= visible
        and impact >= 0
        and hit["fee_1e7"] == hit["gross_fen"] * (9 if buy else 59),
        "sweep",
    )
    hit.update(
        limit_loss=visible - qty,
        depth_loss=n - visible,
        impact_fen=impact,
        visible=visible,
    )
    return hit


def replay(rp, o, books):
    x = {"pending": None, "entry": None, "exit": None, "net": None, "stress": None}
    n = o["n"]
    if n is None:
        return x
    if n == 0:
        x["pending"] = 0
        return x
    a = x["entry"] = leg(rp, books[0], True, o["buy"], n)
    q = a["filled"]
    if q is None:
        return x
    require(
        a["gross_fen"] * (PRICE_SCALE + 9) <= o["reserve"] and a["ack"] <= TIMES[1],
        "funding",
    )
    x["pending"] = q
    if q < 100:
        return x
    b = x["exit"] = leg(rp, books[1], False, o["sell"], q // 100 * 100)
    if b["filled"] is None:
        return x
    x["pending"] -= b["filled"]
    if not x["pending"]:
        net = (
            (b["gross_fen"] - a["gross_fen"]) * PRICE_SCALE
            - a["fee_1e7"]
            - b["fee_1e7"]
        )
        x.update(net=net, stress=net - 2 * q * PRICE_SCALE)
    return x


def fetch(rp, i, key, plan, gate, verify):
    require(0 <= i < 16, "page index")
    path = ROOT / "pages" / f"{i:02}.raw"
    path.parent.mkdir(exist_ok=True)
    sig = fingerprint([gate, i, key, digest(plan)])
    record = path.with_suffix(".json")
    start = time.monotonic()
    if record.exists():
        doc = oof._load(record)
        require(
            doc["identity"] == sig
            and doc["sha256"] == fingerprint(doc["data"])
            and doc["data"]["sha"] == sha256_file(path)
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
        raw = rp.once(path, lambda: native(key, "page", plan))
    header, body = raw.split(b"\n", 1)
    meta = json.loads(header)
    require(
        meta["queries"] == 1
        and meta["bytes"] == len(body) < 4194304
        and meta["rows"] == body.count(b"\n") <= 50000
        and (not body or body.endswith(b"\n")),
        "page",
    )
    result = latest(key, body)
    pin = seal(
        record,
        sig,
        lambda: {
            "sha": digest(raw),
            "plan": digest(plan),
            "meta": meta,
            "wall": time.monotonic() - start,
        },
    )
    require(
        pin["meta"] == meta
        and pin["sha"] == digest(raw)
        and pin["plan"] == digest(plan),
        "page pin",
    )
    return result, pin


def parents():
    g = oof._load(p.ROOT / "gate.json", GATE)["data"]
    rec = oof._load(p.ROOT / "receipts/model-w25-receipt.json", PARENT)
    require(
        rec["gate"] == g
        and g["exec_revision"] == p.EXEC
        and g["prior"] == p.W24
        and g["binary"] == sha256_file(p.BIN)
        and g["model"] == sha256_file(Path(p.__file__)),
        "W25 identity",
    )
    require(
        sha256_file(p.ROOT / "summary.json") == SUMMARY
        and rec["audit"]["summary_sha"] == SUMMARY,
        "summary",
    )
    upstream = oof._load(w.ROOT / "full/summary.json", p.W24)["data"]
    verified = oof._load(w.ROOT / "receipts/model-w24-receipt.json", p.RECEIPT)
    require(
        verified["summary"] == upstream
        and upstream["identity"]["code"] == sha256_file(Path(w.__file__)),
        "W24",
    )
    roster = {}
    selected = []
    daily = {}
    for dt, n in zip(DAYS, (57, 52, 51, 49), strict=True):
        identity = g["daily"][dt]
        prev = oof._load(w.ROOT / "full/plans" / (dt + ".json"), upstream["plans"][dt])[
            "data"
        ]["common/head"]
        plan = p.roster(prev)
        require(
            plan == oof._load(p.ROOT / "plans" / (dt + ".json"))["data"]
            and fingerprint(plan) == identity["plan"],
            "plan",
        )
        ids = plan["rows"]
        require(
            n == len(ids) == identity["n"]
            and fingerprint(sorted(ids)) == identity["sha256"]
            and Counter(v["tag"] for v in ids.values()) == identity["strata"],
            "axis",
        )
        selected.extend(p.select(dt, plan))
        roster[dt] = ids
        daily[dt] = dict(**identity, own=prev["allocation"]["own"])
    require(
        fingerprint(selected) == g["selected"]
        and selected
        == oof._load(p.ROOT / "lock.json", rec["proof_hashes"]["lock.json"])["data"][
            "chosen"
        ],
        "sample",
    )
    keys = [(a["day"], a["code"], t) for a in selected for t in TIMES]
    validate_keys(keys)
    for i, pin in enumerate(rec["summary"]["pages"]):
        require(
            sha256_file(p.ROOT / "pages" / f"{i:02}.raw") == pin["sha"], "stored page"
        )
    require(len(rec["summary"]["pages"]) == 16, "post coverage")
    return roster, daily, keys


def prepare(rp):
    require(
        Path(rp.__file__).resolve().parent
        == p.ROOT / "exec-src/research/t0_index_alpha/exec"
        and os.environ.get("SIRUI_DB_NAME", "l2") == "l2",
        "origin",
    )
    roster, daily, keys = parents()
    cap = projection(rp, keys[0], True)
    plans = [projection(rp, k) for k in keys]
    require(len(set(plans)) == 16, "plans")
    for k in keys:
        require(latest(k, b"")["price"] is None, "empty")
        dt, c, d = k

        def instant(ns, date=dt):
            t = ns // S
            return f"{date} {t // 3600:02}:{t // 60 % 60:02}:{t % 60:02}.000"

        levels = (
            ["10.01"]
            + ["0"] * 9
            + ["100"]
            + ["0"] * 9
            + ["9.99"]
            + ["0"] * 9
            + ["100"]
            + ["0"] * 9
        )
        row = (
            "\t".join(
                [c, instant(d - 6 * S), instant(d), "OFFICIAL_MDDATE_MDTIME", *levels]
            )
            + "\n"
        ).encode()
        late = row.replace(instant(d).encode(), instant(d + S).encode())
        require(
            latest(k, late + row)["price"] == (1001 if d == TIMES[0] else 999)
            and latest(k, row + row)["reason"] == "same_r",
            "prior clocks",
        )
    p.synthetic(rp)
    identity = {
        "model": sha256_file(Path(__file__)),
        "binary": sha256_file(ROOT / "prior_page"),
        "parent": PARENT,
        "trial": TRIAL,
    }
    lock = {
        "roster": roster,
        "keys": [list(k) for k in keys],
        "plans": [digest(x) for x in plans],
    }
    require(
        seal(ROOT / "lock.json", fingerprint(identity), lambda: lock) == lock, "lock"
    )
    gate = {
        "identity": identity,
        "daily": daily,
        "plans": lock["plans"],
        "request_axis": fingerprint(keys),
        "locked": fingerprint(lock),
        "capability_sha": digest(cap),
        "exact_batch": False,
        "scope": "prior_only",
        "pages": 16,
        "queries": 0,
        "venue": "XSHE",
        "table": "l2.snapshot",
        "columns": ["code", *rp.COLUMNS],
        "memory_scaling": "streaming_bounded",
        "workers": 1,
        "threads": 16,
    }
    return gate, roster, keys, plans


def freeze_prior(rp, keys, plans, roster, admit, verify):
    orders = []
    pins = []
    for i in range(0, 16, 2):
        dt, c, _ = keys[i]
        quotes = []
        for j in (i, i + 1):
            q, pin = fetch(rp, j, keys[j], plans[j], admit, verify)
            quotes.append(q)
            pins.append(pin)
        amounts = roster[dt][c]["amounts"]
        intents = {
            k: order(v, [q["price"] for q in quotes]) for k, v in amounts.items()
        }
        orders.append({"day": dt, "code": c, "quotes": quotes, "intents": intents})
    for dt in DAYS:
        for k in w.ARMS:
            require(
                sum(
                    a["intents"][k]["reserve"] or 0
                    for a in orders
                    if a["day"] == dt and k in a["intents"]
                )
                <= w.CASH * 10**7,
                "budget",
            )
    require(
        sum(x["meta"]["bytes"] for x in pins) < 64 << 20
        and sum(x["meta"]["rows"] for x in pins) <= 1000000,
        "page budget",
    )
    frozen = {"orders": orders, "pins": pins}
    require(seal(ROOT / "prior.json", admit, lambda: frozen) == frozen, "order pin")
    return frozen


def post(rp, keys, frozen):
    old = oof._load(p.ROOT / "summary.json", SUMMARY)["data"]
    details = oof._load(p.ROOT / "details.json", old["details"])["data"]
    records = {}
    for i, a in enumerate(frozen["orders"]):
        dt, c = a["day"], a["code"]
        item = details[i]
        require((item["intent"]["day"], item["intent"]["code"]) == (dt, c), "post key")
        books = []
        for j in (2 * i, 2 * i + 1):
            pin = old["pages"][j]
            raw = (p.ROOT / "pages" / f"{j:02}.raw").read_bytes()
            require(
                digest(raw) == pin["sha"]
                and digest(p.render(rp, *keys[j])) == pin["plan"],
                "post identity",
            )
            b, meta = p.decode(raw, keys[j])
            require(b == item["books"][j % 2] and meta == pin["meta"], "post frame")
            books.append(b)
        fixed = p.pairing(rp, *books, item["pair"]["window"])
        require(fixed == item["pair"], "fixed probe")
        records[(dt, c)] = {
            "fixed": fixed,
            "arms": {k: replay(rp, o, books) for k, o in a["intents"].items()},
        }
    require(len(records) == 8, "post")
    return records


def collect(group):
    # Every record is one arm's independent intent. Never pool their shares.
    m = Counter()
    reasons = {side: Counter() for side in LEGS}
    for z in group:
        m["keys"] += 1
        m["principal_yuan"] += z["principal"]
        if z["window"] is not None:
            m["window_keys"] += 1
            m["window_yuan"] += z["principal"] * z["window"] / 1e4
        if "order" not in z:
            m["outside_keys"] += 1
            m["outside_yuan"] += z["principal"]
            continue
        o, x = z["order"], z["result"]
        m["covered_keys"] += 1
        m["covered_yuan"] += o["principal"]
        if z["window"] is not None:
            m["covered_window_yuan"] += o["principal"] * z["window"] / 1e4
        for j, name in enumerate(LEGS):
            quote = z["quotes"][j]
            reasons[name][quote["reason"]] += 1
            m[name + "_prior_one_sided"] += int(quote.get("one_sided", False))
            leg_result = x[name]
            if leg_result and leg_result["filled"] is not None:
                for field in (
                    "filled",
                    "gross_fen",
                    "impact_fen",
                    "fee_1e7",
                    "limit_loss",
                    "depth_loss",
                ):
                    m[name + "_" + field] += leg_result[field]
                m[name + "_tick_fen"] += leg_result["filled"]
                m[name + "_no_quote"] += int(leg_result["reason"] == "no_quote")
                m[name + "_partial"] += int(leg_result["reason"] == "partial")
        if o["n"] is None:
            m["unpriced"] += 1
            continue
        m["submitted_shares"] += o["n"]
        m["reserved_1e7"] += o["reserve"]
        m["lot_left_yuan"] += o["principal"] - o["n"] * o["buy"] / 100
        if not o["n"]:
            m["below_lot"] += 1
            continue
        a = x["entry"]
        if a["filled"] is None:
            m["unknown_entry_shares"] += o["n"]
            m["unknown_entry_keys"] += 1
            continue
        if not a["filled"]:
            m["unopened"] += 1
            continue
        m["opened"] += 1
        m["odd_shares"] += a["filled"] % 100
        if x["exit"] and x["exit"]["filled"] is None:
            m["unknown_exit_shares"] += a["filled"] // 100 * 100
        if x["pending"]:
            m["pending_keys"] += 1
            m["pending_shares"] += x["pending"]
            m["pending_cost_yuan"] += (
                (a["gross_fen"] / 100 + a["fee_1e7"] / 1e7) * x["pending"] / a["filled"]
            )
            continue
        m["closed"] += 1
        m["closed_net_1e7"] += x["net"]
        m["closed_stress_1e7"] += x["stress"]
        if z["window"] is not None:
            m["closed_window_yuan_on_open"] += a["gross_fen"] * z["window"] / 1e6
            m["closed_window_keys"] += 1
    require(
        m["keys"] == m["covered_keys"] + m["outside_keys"]
        and m["covered_keys"]
        == sum(
            m[k]
            for k in (
                "opened",
                "unopened",
                "below_lot",
                "unpriced",
                "unknown_entry_keys",
            )
        ),
        "keys",
    )
    require(
        m["submitted_shares"]
        == m["entry_filled"]
        + m["entry_limit_loss"]
        + m["entry_depth_loss"]
        + m["unknown_entry_shares"],
        "entry shares",
    )
    require(
        m["entry_filled"] == m["exit_filled"] + m["pending_shares"]
        and m["pending_shares"]
        == m["odd_shares"]
        + m["exit_limit_loss"]
        + m["exit_depth_loss"]
        + m["unknown_exit_shares"],
        "exit shares",
    )
    require(
        m["entry_gross_fen"] * PRICE_SCALE + m["entry_fee_1e7"] <= m["reserved_1e7"],
        "cash",
    )
    out = dict(m)
    for k in (
        "keys",
        "covered_keys",
        "outside_keys",
        "opened",
        "unopened",
        "pending_keys",
        "closed",
        "unpriced",
        "below_lot",
    ):
        out.setdefault(k, 0)
    if out["covered_keys"]:
        for k in (
            "submitted_shares",
            "reserved_1e7",
            "pending_shares",
            "entry_filled",
            "exit_filled",
            "entry_limit_loss",
            "exit_limit_loss",
            "entry_depth_loss",
            "exit_depth_loss",
            "entry_impact_fen",
            "exit_impact_fen",
            "entry_fee_1e7",
            "exit_fee_1e7",
        ):
            out.setdefault(k, 0)
    for k in (
        "closed_net_1e7",
        "closed_stress_1e7",
        "closed_window_yuan_on_open",
        "covered_window_yuan",
        "window_yuan",
    ):
        out.setdefault(k, None)
    return {"totals": out, "prior_reasons": reasons, "account_net": None}


def report(roster, frozen, records):
    _, _, _, inv, keys = p.e.parents(True)
    old = oof._load(w.ROOT / "full/summary.json", p.W24)["data"]["daily"]
    orders = {(a["day"], a["code"]): a for a in frozen["orders"]}
    groups = []
    fixed = []
    for dt in DAYS:
        windows, _ = w.cache(dt, p.e.quote_object(dt, inv), keys[dt]["keys_sha256"])
        for c, v in roster[dt].items():
            k = (dt, c)
            window = windows.get(c)
            if k in records:
                probe = records[k]["fixed"]
                require(fingerprint(probe["window"]) == fingerprint(window), "window")
                fixed.append(k)
            for arm, principal in v["amounts"].items():
                z = {
                    "day": dt,
                    "tag": v["tag"],
                    "arm": arm,
                    "principal": principal,
                    "window": None if window is None else float(window[-1]),
                }
                if k in records:
                    z.update(
                        order=orders[k]["intents"][arm],
                        quotes=orders[k]["quotes"],
                        result=records[k]["arms"][arm],
                    )
                groups.append(z)

    def by_arm(items):
        return {k: collect([x for x in items if x["arm"] == k]) for k in w.ARMS}

    daily = {d: by_arm([x for x in groups if x["day"] == d]) for d in DAYS}
    for d, arms in daily.items():
        parent = old[d]["books"]["common/head"]
        for k, result in arms.items():
            t = result["totals"]
            require(
                abs(t["principal_yuan"] - parent["allocation"]["own"][k]["principal"])
                <= w.EPS
                and t.get("reserved_1e7", 0) <= w.CASH * 1e7,
                "daily cash",
            )
            v = parent["vectors"]["own"][k][0]
            if v is not None:
                require(
                    t["window_keys"] == t["keys"]
                    and abs(v[-1] - t["window_yuan"]) <= w.EPS,
                    "W24",
                )
    return {
        "arms": by_arm(groups),
        "daily": daily,
        "strata": {t: by_arm([x for x in groups if x["tag"] == t]) for t in w.TAGS},
        "fixed_probe": oof._load(p.ROOT / "summary.json", SUMMARY)["data"]["tags"],
        "fixed_keys": len(fixed),
    }


def run(mode, admit):
    rp = importlib.import_module("exec.relay_probe")
    gate, roster, keys, plans = prepare(rp)
    path = ROOT / "gate.json"
    if mode == "gate":
        require(seal(path, gate["identity"], lambda: gate) == gate, "gate")
        print(sha256_file(path))
        return
    require(admit == sha256_file(path) and gate == oof._load(path)["data"], "admission")
    eff = oof._load(ROOT / "gate.efficiency.json")
    require(
        eff["passed"] and eff["metrics"]["memory_scaling"] == "streaming_bounded",
        "guard",
    )
    if mode == "prior":
        proof = oof._load(ROOT / "check.json")
        require(
            proof["gate_sha"] == admit
            and proof["queries"] == 0
            and proof["prior_only"]
            and proof["reentry"]
            and proof["plans"] == gate["plans"],
            "independent gate",
        )
    verify = mode == "verify"
    if verify:
        require(
            all(
                (ROOT / k).is_file()
                for k in ("prior.json", "details.json", "summary.json")
            ),
            "incomplete",
        )
    if mode != "prior":
        require((ROOT / "prior.json").is_file(), "missing prior")
    frozen = freeze_prior(rp, keys, plans, roster, admit, mode != "prior")
    if mode == "prior":
        print(sha256_file(ROOT / "prior.json"))
        return
    records = post(rp, keys, frozen)
    prior_sha = sha256_file(ROOT / "prior.json")
    data = [dict(day=k[0], code=k[1], **v) for k, v in records.items()]
    require(seal(ROOT / "details.json", prior_sha, lambda: data) == data, "results")
    summary = dict(
        gate=admit,
        prior=prior_sha,
        details=sha256_file(ROOT / "details.json"),
        pages=frozen["pins"],
        trial=TRIAL,
        additional_execution_trials=1,
        formal_days=0,
        signal_available=None,
        old_inventory=None,
        original_order=None,
        exchange_cage=None,
        price_band_lock=None,
        **report(roster, frozen, records),
    )
    out = ROOT / "summary.json"
    require(seal(out, admit, lambda: summary) == summary, "summary")
    print(sha256_file(out))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=["gate", "prior", "offline", "verify"])
    cli.add_argument("--admit-sha")
    args = cli.parse_args()
    run(args.mode, args.admit_sha)
