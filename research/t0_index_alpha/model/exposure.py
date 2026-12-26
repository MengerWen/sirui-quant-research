"""Offline, prior-session CSI 2000 coverage of signed XSHE substitution requests."""

import argparse
import ast
import json
import lzma
import math
import re
import subprocess
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha1, sha256
from pathlib import Path

from . import evidence as e
from .frozen_rank import (
    BOARDS,
    GATE,
    fingerprint,
    oof,
    require,
    seal,
    sha256_file,
    strata,
)
from .frozen_rank import ROOT as W20

ROOT = Path("/tmp/wangly-t0ia-model-w22")
REPO = Path("/home/wangly/src/sirui-quant-research")
REPORT = REPO / "reports/2026-11"
ZERO = REPORT / "2026-11-13-csi2000-membership-weight-audit"
BASE = REPORT / "2026-11-12-baseline-base-position-events"
W21 = "33214457bdab69f3737d8f1b69f60f42157c51636657488342d40f376a2773a9"
W20_LOCK = "5fb140c8fc9c218c4f4099e5aa4ff7b327879086b7d393dcba270da1a23397bd"
SEED = "2024-06-28"
SQUEEZE = "2024_0924_1015_squeeze"
SAMPLE = ["2024-07-01", "2024-08-08", "2024-09-12", "2024-09-26"]
AMOUNT = 97_000_000
RANGES = {
    "2024-08": (
        "2024-08-06",
        "2024-09-03",
        21,
        "994f839e10e375b681d84f812ffe9ff675d2b85aba77c72d7eb61991b39924ef",
        "4484264ad543a6c6a77931c19e696497dd9d043da6210d89bfe1d0cf9b6554fd",
    ),
    "2024-12": (
        "2024-12-13",
        "2025-01-03",
        15,
        "0913fa1ef61e83fdad4c30ea9a966cefbe9859819d91b1cb36858cf0e74f9e97",
        "5785d8383e3c00b57b62eadae4043e22daec816d539a75bf30cd7fcd106dc8f7",
    ),
    "2025-04-05": (
        "2025-04-11",
        "2025-06-03",
        34,
        "6972c88074629a0804310bb6c9b1c961f861c5ca5ed8b03f2fc4eb7978fcd91b",
        "4572bb85a8abf66416cd661a9cefd60573cede723092ec2434ac6e6227ca1355",
    ),
    "2025-06": (
        "2025-06-13",
        "2025-07-03",
        15,
        "a1a6ef4313cdab009aa20539d9b62ad558f0484e43a0dd98ef1f65679efca6c7",
        "a4e9946ac164412c21fa3c0f6095b850ef952745bd5f12d2dc4b891b35f1f49c",
    ),
    "2025-08": (
        "2025-08-08",
        "2025-09-03",
        19,
        "ef6a48a8096bd2a04ffcaf133a1e16c1536c45d5e10eda1fae17034de63b853f",
        "01f779fe7540ae1d10dba5839a471a16e985200ff2cb5d6dd48c7d6a98ebd5e9",
    ),
}
EVENTS = {
    "2024-08-07": (2000, "7a15d0e80804a7b85619b10283b0aaf286a5418b"),
    "2024-08-12": (2000, "6651505878239ca6f8c97a82135b250935efe02e"),
    "2024-08-26": (2000, "ea556ee9491758d2eb4d1e517c387f11eb4f4ab5"),
    "2024-09-11": (2000, "7cf1e4b4e8379e4235b651ed7954b682b89a857d"),
    "2024-09-18": (2000, "aa46f2c447e7f8c32c81e81549762d753ea19a8d"),
    "2024-12-16": (1993, "26704d078e9e44eeee5a8fbcc9aafa5ee76dfa72"),
    "2025-03-17": (1993, "645f48ed6c994887f6799c711c5b8a945010859c"),
    "2025-04-14": (1993, "21ae4626c8c86bf593b4461e58e8b6cf6186f9a9"),
    "2025-05-12": (1993, "c724149a85ae276746ed71d2070b15dd1b9fd64b"),
    "2025-06-16": (1980, "11a4c21786fc4a9587af3d1ce02075e75314d97d"),
    "2025-08-11": (1979, "2a52db67ea11cf0fa4b9ec2e0f2fd27beb621156"),
    "2025-09-15": (1979, "3bf8831c412fbd22db2402adb17888e9302aaf42"),
}


def checked_file(path):
    require(
        path.resolve() == path.absolute()
        and path.is_file()
        and path.stat().st_size < 2**21,
        "source path",
    )
    return path.read_bytes()


def metadata(path, signature, revision, code_sha):
    # Signatures were issued in a CRLF checkout. Binary and payload pins stay byte exact.
    raw = checked_file(path)
    require(
        sha256(raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")).hexdigest()
        == signature,
        "manifest",
    )
    doc = json.loads(raw, object_pairs_hook=oof._unique)
    require(
        doc.get("commit", doc.get("code_sha")) == revision
        and doc.get("exit", doc.get("exit_code")) == 0,
        "producer",
    )
    source = subprocess.check_output(
        [
            "git",
            "-C",
            str(REPO),
            "-c",
            "protocol.allow=never",
            "show",
            revision + ":scripts/probe_baseline_base_position.py",
        ]
    )
    require(sha256(source).hexdigest() == code_sha, "producer script")
    return doc["records"], source.decode()


def records():
    rows, code = metadata(
        ZERO / "probe-r01.json",
        "6781fa3e2d021e407c469796edad505faa54f8a5f2114a272e19023725589ca0",
        "4e57a4b1c50ea3bf301bca5e39a1b068e76391b8",
        "94e8f5dd06c7fe6cdfa6833ab9f2e69b9edbd438b114593aa62b5ea8fa3605bb",
    )
    (limits,) = [
        ast.literal_eval(x.value)
        for x in ast.parse(code).body
        if isinstance(x, ast.Assign)
        and getattr(x.targets[0], "id", None) == "ZERO_RECOVERY_WINDOWS"
    ]
    files = {}
    for tag, (lo, hi, n, blob, plain) in RANGES.items():
        name = "zero-" + tag
        require(
            limits[name] == (lo, hi) and SEED < lo <= hi <= "2025-09-30",
            "producer dates",
        )
        (r,) = [
            v for v in rows if v.get("check") == name and v["status"] == "completed"
        ]
        require(
            (
                r["api"],
                r["file"],
                r["rows"],
                r["compressed_sha256"],
                r["payload_sha256"],
            )
            == ("index_weights_ex", f"rq-{name}.json.xz", 2000 * n, blob, plain),
            "interval signature",
        )
        files[tag] = r
    rows, code = metadata(
        BASE / "rq-initialization-probe.json",
        "0a4fb832fa197a00ae657f432157c2baa5e2a0aa9b3940c4e70734bcddebee2a",
        "2f610f91a5f844d196ed6ad7fd7896c367367843",
        "c7e7760e40bd071696192a1d14f066345d1d89233ffea89321b794f4d419866c",
    )
    (r,) = [v for v in rows if v.get("date") == SEED and v["status"] == "completed"]
    require(
        SEED in code
        and (
            r["file"],
            r["api"],
            r["rows"],
            r["compressed_sha256"],
            r["payload_sha256"],
        )
        == (
            "rq-initialization-2024-06-28.json.xz",
            "index_weights",
            2000,
            "dbcae62ba077f7c4ad40020129137329fc5c7944884e0d69a9b0718fa21fef9c",
            "92cc28acb0d876a618f2f3aaee96c7ee47d351f19b7299d2eede246ceec4bcda",
        ),
        "seed",
    )
    files[SEED] = r
    return files


def decompress(folder, meta):
    blob = checked_file(folder / meta["file"])
    require(sha256(blob).hexdigest() == meta["compressed_sha256"], "compressed")
    raw = lzma.decompress(blob)
    require(sha256(raw).hexdigest() == meta["payload_sha256"], "payload")
    return json.loads(raw, object_pairs_hook=oof._unique, parse_float=Decimal)


def weight(symbol, v):
    require(re.fullmatch(r"[0-9]{6}\.(?:XSHG|XSHE|BJSE)", symbol), "symbol")
    if v is None:
        return None
    w = Decimal(str(v))
    require(w.is_finite() and 0 <= w <= 1, "weight")
    return w


def interval(rows, expected):
    groups = defaultdict(dict)
    for item in rows:
        day = item["date"][:10]
        k = item["order_book_id"]
        require(day in expected and k not in groups[day], "date or duplicate")
        groups[day][k] = weight(k, item["weight"])
    require(
        set(groups) == set(expected) and all(len(v) == 2000 for v in groups.values()),
        "coverage",
    )
    return groups


def event(day):
    n, pin = EVENTS[day]
    blob = checked_file(BASE / f"rq-event-weights-{day}.json.xz")
    require(
        sha1(f"blob {len(blob)}\0".encode() + blob, usedforsecurity=False).hexdigest()
        == pin,
        "event blob",
    )
    data = json.loads(
        lzma.decompress(blob), object_pairs_hook=oof._unique, parse_float=Decimal
    )
    require(len(data) == n, "event rows")
    return {k: weight(k, v) for k, v in data.items()}


def sources(priors):
    files = records()
    rows = {}
    audit = {}
    for tag, (lo, hi, n, *_) in RANGES.items():
        days = [d for d in priors if lo <= d <= hi]
        require(
            len(days) == n
            and days[0] == lo
            and days[-1] == hi
            and not (set(rows) & set(days)),
            "range",
        )
        for d, part in interval(decompress(ZERO, files[tag])["data"], days).items():
            rows[d] = part
            audit[d] = {"source": "range"}
    require(len(rows) == 104, "interval days")
    for d in EVENTS:
        require(d in priors, "event outside calendar")
        tab = event(d)
        if d in rows:
            hs = {k: v for k, v in rows[d].items() if not k.endswith(".BJSE")}
            require(hs.keys() == tab.keys(), "overlap keys")
            err = max(abs(hs[k] - tab[k]) for k in hs)
            require(err <= Decimal("1e-15"), "conflicting vintage")
            audit[d]["dictionary_max_abs"] = str(err)
        else:
            audit[d] = {"source": "dictionary"}
            rows[d] = tab
    seed = decompress(BASE, files[SEED])
    rows[SEED] = {k: weight(k, v) for k, v in seed.items()}
    require(
        len(seed) == 2000
        and sum(rows[SEED].values()) == Decimal("0.99991999999999999141"),
        "initial weights",
    )
    audit[SEED] = {"source": "seed"}
    for d, table in rows.items():
        for venue in ("XSHE", "XSHG", "BJSE"):
            vals = [v for k, v in table.items() if k.endswith("." + venue)]
            audit[d][venue] = {
                "rows": len(vals),
                "zero": vals.count(0),
                "null": vals.count(None),
                "sum": str(sum(v for v in vals if v is not None)),
            }
    return rows, audit


def preflight():
    identity = oof._load(W20 / "full/identity.json")
    rid = fingerprint(identity["data"])
    cal = identity["data"]["calendar"]
    require(
        len(cal) == 308
        and sorted(set(cal)) == cal
        and cal[-1] == "2025-09-30"
        and identity["data"]["warm"][-1] == SEED
        and sha256(("\n".join(cal) + "\n").encode()).hexdigest() == oof.OOF_SHA,
        "calendar",
    )
    plans = oof._load(W20 / "full/lock.json")
    require(
        plans["identity"] == rid
        and fingerprint([rid, plans["data"]]) == W20_LOCK
        and list(plans["data"]) == cal,
        "W20 order",
    )
    return dict(zip(cal, [SEED] + cal[:-1], strict=True)), rid, plans["data"]


def selections(plan):
    for scope in e.SCOPES:
        for band in e.BANDS:
            for ref in ("D", "B"):
                block = plan[scope]
                yield (
                    f"{scope}/{band}/{e.T}-{ref}",
                    e.partition(block[e.T][band], block[ref][band]),
                )


def state(code, table):
    key = code + ".XSHE"
    if table is None:
        return "no_day", None
    if key not in table:
        return "no_row", None
    v = table[key]
    if v is None:
        return "null", None
    return ("positive" if v > 0 else "zero"), str(v)


def freeze(day, prior, plan, table, bridge):
    require(SEED <= prior < day <= "2025-09-30", "lookahead")
    selected = {b: dict(selections(plan[b])) for b in BOARDS}
    ids = {
        code
        for rows in selected.values()
        for block in rows.values()
        for side in block.values()
        for code in side
    }
    return {
        "date": day,
        "prior": prior,
        "selected": selected,
        "mask": {k: state(k, table) for k in sorted(ids)},
        "prior_member": None if bridge is None else sorted(ids & bridge),
    }


def masks(root, run, dates, axis, rid, pins):
    cache = {}

    def initial():
        rows, inventory = sources(list(axis.values()))
        cache["rows"] = rows
        return inventory

    archive = seal(root / "sources.json", run, initial)

    def bridge():
        if "prior" not in cache:
            p = ROOT.parent / "wangly-t0ia-model-w11/projection.json"
            cache["prior"] = oof._load(
                p, "12b2d7a0b5573cc25479df314ffff9c3a7eaa80502f45ed006f5efb2f2d55e3f"
            )["days"]
        return cache["prior"]

    seals = {}
    for day in dates:

        def create(dt=day):
            if "rows" not in cache:
                require(initial() == archive, "weight replay")
            prior = axis[dt]
            members = set(bridge()[prior]["members"]) if prior in GATE else None
            plan = e.locked(W20 / "full/plans" / (dt + ".json"), rid, pins[dt])
            return freeze(dt, prior, plan, cache["rows"].get(prior), members)

        path = root / "masks" / (day + ".json")
        seal(path, fingerprint([run, day, pins[day]]), create)
        seals[day] = sha256_file(path)
    require(seal(root / "lock.json", run, lambda: seals) == seals, "changed masks")
    return archive, seals


STATES = ("positive", "zero", "null", "no_row", "no_day")
COLS = (
    *STATES,
    "n",
    "seen",
    "no_long",
    "mid",
    "net",
    "positive_seen",
    "positive_mid",
    "notional",
    "notional_seen",
    "nominal_mid_move",
    "bridge_n",
    "bridge_members",
    "probe_known",
    "positive_need",
    "mid_no_long_lo",
    "mid_no_long_hi",
    "flagged_net",
    "mixed_net",
    "mixed_seen",
    "unknown_partial_fill_seen",
    "positive_net_identified",
    "positive_net_sum_known",
    "no_long_positive_lo",
    "no_long_positive_hi",
)


def measure(ids, mask, bridge, labels, win, probed):
    keys = [k for k in ids if mask[k][0] == "positive"]
    obs = [labels[k] for k in ids if labels[k] is not None]
    n, seen, flag = win["n"], win["seen"], win["no_long"]
    require(
        n == len(ids)
        and seen == len(obs)
        and 0 <= flag <= n
        and abs(math.fsum(obs) - win["mid_sum"]) < 1e-6,
        "label reconciliation",
    )
    row = Counter(mask[k][0] for k in ids)
    require(sum(row[k] for k in STATES) == n, "weight states")
    money = {k: Decimal(mask[k][1]) * AMOUNT for k in keys}
    active = [k for k in keys if labels[k] is not None]
    # W21 signs counts only. Bound the unknown subset sum on this fixed cell.
    low = max(0, flag - (n - seen))
    high = min(flag, seen)
    ordered = sorted(obs)
    lower = min(math.fsum(ordered[:i]) for i in range(low, high + 1))
    upper = max(math.fsum(ordered[seen - i :]) for i in range(low, high + 1))
    mixed = 0 < flag < n
    identified = len(active) in (0, seen)
    row.update(
        n=n,
        seen=seen,
        no_long=flag,
        mid=win["mid_sum"],
        net=win["net_sum"],
        positive_seen=len(active),
        positive_mid=math.fsum(labels[k] for k in active),
        notional=float(sum(money.values())),
        notional_seen=float(sum(money[k] for k in active)),
        nominal_mid_move=math.fsum(float(money[k]) * labels[k] / 1e4 for k in active),
        bridge_n=n if bridge is not None else 0,
        bridge_members=len(set(ids) & bridge) if bridge is not None else 0,
        probe_known=len(set(ids) & probed),
        positive_need=len(set(keys) - probed),
        mid_no_long_lo=lower,
        mid_no_long_hi=upper,
        flagged_net=win["net_sum"] if n and flag == n else 0,
        mixed_net=win["net_sum"] if mixed else 0,
        mixed_seen=seen if mixed else 0,
        unknown_partial_fill_seen=seen if flag == 0 else 0,
        positive_net_identified=len(active) if identified else 0,
        positive_net_sum_known=win["net_sum"] if identified and active else 0,
        no_long_positive_lo=max(0, len(keys) + flag - n),
        no_long_positive_hi=min(len(keys), flag),
    )
    for name in COLS:
        row.setdefault(name, 0)
    return row


def process(m, prev, results, probed):
    daily = {}
    unique = defaultdict(set)
    mask = m["mask"]
    bridge = None if m["prior_member"] is None else set(m["prior_member"])
    for board in BOARDS:
        stats = results["boards"][board]
        raw = stats["raw"]
        avg = raw["sum_bp"] / raw["seen"] if raw["seen"] else None
        labels = {
            k: None if v is None else v + avg
            for k, v in results["history"].items()
            if k.startswith(board)
        }
        for key, parts in m["selected"][board].items():
            signed = prev[board]["rows"][key]
            require(fingerprint(parts) == signed["hash"], "membership")
            row = daily.setdefault(key, {p: Counter() for p in e.PARTS})
            for side, ids in parts.items():
                row[side].update(
                    measure(ids, mask, bridge, labels, signed["window"][side], probed)
                )
                if side != "shared":
                    scope, band, _ = key.split("/")
                    for group in (key, scope + "/" + band, scope, "both_pools"):
                        unique[group].update(ids)
    need = {}
    for group, ids in unique.items():
        positive = {k for k in ids if mask[k][0] == "positive"}
        need[group] = {
            "total": len(ids),
            "known_probe": len(ids & probed),
            "missing_probe": len(ids - probed),
            "positive": len(positive),
            "positive_need": len(positive - probed),
            "no_day": len([k for k in ids if mask[k][0] == "no_day"]),
            "keys_sha256": fingerprint(sorted(positive - probed)),
        }
    return {"cells": daily, "needs": need}


def ratio(n, d):
    return n / d if d else None


def diff(x, y):
    return None if x is None or y is None else x - y


def group_report(sides):
    report = {}
    for name, values in sides.items():
        totals = Counter()
        daily = defaultdict(list)
        for v in values:
            totals.update(v)
            for field, den in (
                ("net", "seen"),
                ("mid", "seen"),
                ("positive", "n"),
                ("positive_mid", "positive_seen"),
            ):
                if v[den] and (field != "positive" or not v["no_day"]):
                    daily[field].append(v[field] / v[den])
            if v["source_day"]:
                daily["notional"].append(v["notional"])
        for k in COLS:
            totals.setdefault(k, 0)
        require(totals["n"] == sum(totals[k] for k in STATES), "missing denominator")
        report[name] = dict(
            totals,
            positive_fraction=ratio(totals["positive"], totals["n"]),
            positive_given_source=ratio(
                totals["positive"], totals["n"] - totals["no_day"]
            ),
            daily={
                k: {"days": len(v), "mean": ratio(math.fsum(v), len(v))}
                for k, v in daily.items()
            },
            positive_mid_bp=ratio(totals["positive_mid"], totals["positive_seen"]),
            positive_net_bp=ratio(
                totals["positive_net_sum_known"], totals["positive_seen"]
            )
            if totals["positive_net_identified"] == totals["positive_seen"]
            else None,
            notional_mid_bp=ratio(
                totals["nominal_mid_move"] * 1e4, totals["notional_seen"]
            ),
        )
    a, b = report["in"], report["out"]
    delta = {}
    for x, y in (
        ("net", "net"),
        ("mid", "mid"),
        ("mid_no_long_lo", "mid_no_long_hi"),
        ("mid_no_long_hi", "mid_no_long_lo"),
        ("flagged_net", "flagged_net"),
        ("mixed_net", "mixed_net"),
    ):
        delta[x + "_bp"] = diff(ratio(a[x], a["seen"]), ratio(b[y], b["seen"]))
    delta["no_long_net_bp"] = (
        delta["flagged_net_bp"] if not (a["mixed_seen"] or b["mixed_seen"]) else None
    )
    delta["no_flag_cells_bp"] = (
        None
        if delta["net_bp"] is None
        else delta["net_bp"] - delta["flagged_net_bp"] - delta["mixed_net_bp"]
    )
    for field in (
        "notional",
        "nominal_mid_move",
        "positive",
        "positive_need",
        "positive_fraction",
        "positive_mid_bp",
        "notional_mid_bp",
        "positive_net_bp",
    ):
        delta[field] = diff(a[field], b[field])
    for field, den in (
        ("net", "seen"),
        ("mid", "seen"),
        ("positive_mid", "positive_seen"),
        ("positive", "n"),
        ("notional", None),
    ):
        diffs = []
        for new, old in zip(sides["in"], sides["out"], strict=True):
            if field in ("positive", "notional") and not new["source_day"]:
                continue
            if den is None:
                diffs.append(new[field] - old[field])
            elif new[den] and old[den]:
                diffs.append(new[field] / new[den] - old[field] / old[den])
        delta["day_equal_" + field] = {
            "days": len(diffs),
            "mean": ratio(math.fsum(diffs), len(diffs)),
        }
    if not a["source_day"]:
        for field in (
            "notional",
            "nominal_mid_move",
            "positive",
            "positive_need",
            "positive_fraction",
        ):
            delta[field] = None
    report["delta"] = delta
    return report


def summarize(stream, archive, axis):
    groups = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    totals = defaultdict(Counter)
    days = Counter()
    daily = {}
    for day, res in stream:
        prior = axis[day]
        src = archive.get(prior, {}).get("source", "no_day")
        names = strata(day)
        if SQUEEZE not in names:
            names.append("without_11")
        if src != "no_day":
            names += ["with_source", src]
        days.update(names)
        daily[day] = {
            "prior": prior,
            "source": src,
            "needs": {k: v["keys_sha256"] for k, v in res["needs"].items()},
            "cells": {
                k: [[block[p][i] for i in COLS] for p in e.PARTS]
                for k, block in res["cells"].items()
            },
        }
        for k, v in res["needs"].items():
            totals[k].update(
                {field: n for field, n in v.items() if field != "keys_sha256"}
            )
        for name in names:
            for key, block in res["cells"].items():
                for p in e.PARTS:
                    groups[name][key][p].append(
                        dict(block[p], source_day=int(src != "no_day"))
                    )
    return {
        "days": days,
        "needs": totals,
        "groups": {
            name: {k: group_report(v) for k, v in rows.items()}
            for name, rows in groups.items()
        },
        "daily": daily,
        "fields": list(COLS),
        "parts": list(e.PARTS),
    }


def run(full):
    axis, rid, pins = preflight()
    dates = list(axis) if full else SAMPLE
    require(set(dates) <= set(axis), "gate dates")
    root = ROOT / ("full" if full else "gate")
    identity = {
        "code": sha256_file(Path(__file__)),
        "plan": W20_LOCK,
        "result": W21,
        "dates": dates,
        "nominal": AMOUNT,
        "memory_scaling": "streaming_bounded",
        "threads": 16,
        "real_holdings": False,
        "tradable": False,
    }
    run_id = fingerprint(identity)
    archive, seals = masks(root, run_id, dates, axis, rid, pins)
    # Only signed aggregate outcomes are opened after the mask lock.
    prev = oof._load(e.ROOT / "full/summary.json", W21)["data"]
    w20 = oof._load(W20 / "full/summary.json", e.W20)["data"]
    require(
        prev["identity"]["source"] == e.W20 and list(prev["daily"]) == list(axis),
        "calendar alignment",
    )
    digests = {}

    def stream():
        for d in dates:

            def create(dt=d):
                m = oof._load(root / "masks" / (dt + ".json"), seals[dt])["data"]
                require(m["date"] == dt and m["prior"] == axis[dt], "prior date")
                old = oof._load(
                    e.ROOT / "full/days" / (dt + ".json"), prev["checkpoints"][dt]
                )["data"]
                results = oof._load(
                    W20 / "full/results" / (dt + ".json"), w20["results"][dt]
                )["data"]
                known = set()
                if dt in GATE:
                    codes = e.q.c.roster(e.q.inputs(dt))
                    known = e.q.m.valid_codes(
                        dt, [k for k in codes if k.startswith(BOARDS)]
                    )
                return process(m, old, results, known)

            file = root / "cells" / (d + ".json")
            data = seal(file, fingerprint([run_id, seals[d], d]), create)
            digests[d] = sha256_file(file)
            yield d, data

    doc = summarize(stream(), archive, axis)
    if full:
        require(
            doc["days"]["all"] == 308
            and doc["days"]["without_11"] == 297
            and doc["days"]["range"] == 104
            and doc["needs"][f"common/head/{e.T}-D"]["missing_probe"] == 19944,
            "full reconciliation",
        )
    doc.update(identity=identity, masks=seals, results=digests, sources=archive)
    out = root / "summary.json"
    require(seal(out, run_id, lambda: doc) == doc, "summary")
    print(
        e.f.encode(
            {"days": len(dates), "sha256": sha256_file(out), "trading_eligible": False}
        ).decode()
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--gate", action="store_true")
    mode.add_argument("--full", action="store_true")
    run(parser.parse_args().full)
