"""Prior-weight, same-notional attribution for signed historical quote windows."""

import argparse
import math
import statistics
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from . import evidence as e
from . import exposure as x
from . import frozen_rank as f
from .frozen_rank import fingerprint, oof, require, seal, sha256_file, shards

ROOT = Path("/tmp/wangly-t0ia-model-w23")
W22 = "f914cefeeb0c283899d5fc107673d30f81ba1f078f3673d4a8e5f9c3eabba48a"
GATE = ["2024-07-01", "2024-08-08", "2024-09-12", "2025-09-04"]
MAIN = f"common/head/{e.T}-D"
SIDES = ("in", "out")
FIELDS = [k.removesuffix("_sum") for k in e.FIELDS[3:]]
CUTS = ("all", "no_long", "other", "mixed", "mixed_no_long")


def allocate(selected, mask):
    """Keep all original ids. Scale the larger side once per day across both boards."""
    legs = {}
    for side in SIDES:
        codes = [c for board in f.BOARDS for c in selected[board][side]]
        require(len(codes) == len(set(codes)), "duplicate")
        cash = {
            c: float(Decimal(mask[c][1]) * x.AMOUNT)
            for c in codes
            if mask[c][0] == "positive"
        }
        require(all(0 < v <= x.AMOUNT for v in cash.values()), "weight")
        legs[side] = {"cash": cash, "amount": math.fsum(cash.values()), "n": len(codes)}
    target = min(v["amount"] for v in legs.values())
    for v in legs.values():
        v["scale"] = target / v["amount"] if v["amount"] else 0
        v["unused"] = v["amount"] - target
    return {"parts": selected, "legs": legs, "target": target}


def prepare(day, prior, mask, plan):
    require(
        mask["date"] == day
        and mask["prior"] == prior
        and x.SEED <= prior < day <= shards.DEV_MAX_DATE,
        "prior",
    )
    blocks = {b: dict(x.selections(plan[b])) for b in f.BOARDS}
    require(
        mask["selected"] == blocks
        and all(v[0] in x.STATES[:-1] for v in mask["mask"].values()),
        "membership",
    )
    return {
        k: allocate({b: blocks[b][k] for b in f.BOARDS}, mask["mask"])
        for k in blocks["00"]
    }


def freeze(root, dates, axis, rid, pins, parent, run):
    hashes = {}
    for day in dates:

        def build(dt=day):
            plan = e.locked(f.ROOT / "full/plans" / (dt + ".json"), rid, pins[dt])
            mask = oof._load(
                x.ROOT / "full/masks" / (dt + ".json"), parent["masks"][dt]
            )["data"]
            return prepare(dt, axis[dt], mask, plan)

        path = root / "plans" / (day + ".json")
        seal(path, fingerprint([run, day, pins[day], parent["masks"][day]]), build)
        hashes[day] = sha256_file(path)
    require(seal(root / "lock.json", run, lambda: hashes) == hashes, "allocation lock")
    return hashes


def get_frame(day, meta, source, key_hash):
    require(
        day == meta["date"] and shards.DEV_MIN_DATE <= day <= shards.DEV_MAX_DATE,
        "quote date",
    )
    path = ROOT / "cache" / (day + ".parquet")
    require(path.absolute() == path.resolve(), "cache path")
    if path.exists():
        data = shards.checked(path.read_bytes(), meta["sha256"])
    else:
        data = source().get_bytes(
            meta["key"].removeprefix("outputs/sirui/"), expected_sha256=meta["sha256"]
        )
    df = shards._day_table(data, day, shards.QUOTE_FIELDS + e.PRICE + ["no_long"])
    require(
        fingerprint(sorted(df.index)) == key_hash and df.no_long.notna().all(),
        "quote keys or flag",
    )
    if not path.exists():
        f.atomic_write_bytes(path, data)
    return df


def amounts(cash, ids, quotes):
    rows = [(cash[c], quotes[c]) for c in ids if c in quotes]
    vals = [math.fsum(v * q[j] / 1e4 for v, q in rows) for j in range(len(FIELDS))]
    require(abs(vals[0] - math.fsum(vals[1:])) < 1e-7, "cash bridge")
    return {
        "n": len(ids),
        "seen": len(rows),
        "notional": math.fsum(cash[c] for c in ids),
        "seen_cash": math.fsum(v for v, _ in rows),
        "yuan": vals if len(rows) == len(ids) else None,
    }


def compare(plan, signed, quotes, flagged):
    mixed = {s: set() for s in SIDES}
    for board, parts in plan["parts"].items():
        old = signed[board]
        require(fingerprint(parts) == old["hash"], "W21 roster")
        for side, ids in parts.items():
            check = e.window_stats(ids, quotes, flagged)
            require(check == old["window"][side], "W21 decomposition")
            if side in SIDES and 0 < check["no_long"] < len(ids):
                mixed[side].update(ids)
    sides = {}
    for side, leg in plan["legs"].items():
        cash = leg["cash"]
        ids = set(cash)
        parts = (
            ids,
            ids & flagged,
            ids - flagged,
            ids & mixed[side],
            ids & mixed[side] & flagged,
        )
        sides[side] = dict(
            n=leg["n"],
            scale=leg["scale"],
            unused=leg["unused"],
            **{
                k: amounts(cash, sorted(c), quotes)
                for k, c in zip(CUTS, parts, strict=True)
            },
        )
    out = {"sides": sides, "target": plan["target"]}
    for mode in ("raw", "matched"):
        out[mode] = {}
        for k in CUTS:
            a, b = [sides[side][k]["yuan"] for side in SIDES]
            i, j = [sides[s]["scale"] if mode == "matched" else 1 for s in SIDES]
            out[mode][k] = (
                None
                if not plan["target"] or a is None or b is None
                else [i * u - j * v for u, v in zip(a, b, strict=True)]
            )
    return out


def daily(plans, old, frame, previous):
    quotes, flagged = e.windows(frame)
    result = {}
    ids = set()
    for k, p in plans.items():
        signed = {b: old[b]["rows"][k] for b in f.BOARDS}
        result[k] = compare(p, signed, quotes, flagged)
        for side in SIDES:
            ids.update(c for block in p["parts"].values() for c in block[side])
            s = result[k]["sides"][side]["all"]
            row = previous[k][e.PARTS.index(side)]
            z = dict(zip(x.COLS, row, strict=True))
            require(
                s["n"] == z["positive"]
                and s["seen"] == z["positive_seen"]
                and abs(s["notional"] - z["notional"]) < 1e-7
                and (
                    s["yuan"] is None
                    or abs(s["yuan"][0] - z["nominal_mid_move"]) < 1e-6
                ),
                "W22 positive amounts",
            )
    return {
        "cells": result,
        "flags": {c: [c in flagged, c in quotes] for c in sorted(ids)},
    }


def distribution(series):
    if not series:
        return None
    vals = list(series.values())
    return {
        "mean": statistics.fmean(vals),
        "median": statistics.median(vals),
        "positive": sum(v > 0 for v in vals),
        "low": min(series.items(), key=lambda p: p[1]),
        "high": max(series.items(), key=lambda p: p[1]),
    }


def report(group):
    use = {d: r for d, r in group.items() if r["matched"]["all"] is not None}

    def mean(values):
        return statistics.fmean(values) if use else None

    sides = {}
    for side in SIDES:
        items = [r["sides"][side] for r in group.values()]
        sides[side] = dict(
            **{k: sum(v["all"][k] for v in items) for k in ("n", "seen")},
            no_long=sum(v["no_long"]["n"] for v in items),
            no_long_seen=sum(v["no_long"]["seen"] for v in items),
            mean_cash=mean(r["sides"][side]["all"]["notional"] for r in use.values()),
            mean_unused=mean(r["sides"][side]["unused"] for r in use.values()),
        )
    stats = {
        "sides": sides,
        "weighted_days": len(group),
        "complete": len(use),
        "mean_target": mean(r["target"] for r in use.values()),
    }
    for mode in ("raw", "matched"):
        row = {}
        for k in CUTS:
            yuan = [
                mean(r[mode][k][j] for r in use.values()) for j in range(len(FIELDS))
            ]
            row[k] = {
                "mean_yuan": yuan,
                "bp_per_1e8": [None if v is None else v / 1e4 for v in yuan],
            }
        for j in (0, -1):
            row[FIELDS[j] + "_yuan"] = distribution(
                {d: r[mode]["all"][j] for d, r in use.items()}
            )
        stats[mode] = row
    return stats


def summarize(axis, stream):
    daily = {}
    counts = defaultdict(int)
    groups = defaultdict(lambda: defaultdict(dict))
    for d in axis:
        for name in f.strata(d):
            counts[name] += 1
    counts["without_11"] = counts["all"] - counts[x.SQUEEZE]
    for day, source, cells in stream:
        names = f.strata(day) + [source]
        if x.SQUEEZE not in names:
            names.append("without_11")
        for k, row in cells.items():
            for name in names:
                groups[name][k][day] = row
        daily[day] = {"source": source, "cells": cells}
    out = {}
    for name in sorted(set(counts) | set(groups)):
        out[name] = {k: report(groups[name][k]) for k in groups["all"]}
    return {"daily": daily, "groups": out, "calendar_days": counts, "fields": FIELDS}


def run(full):
    axis, rid, pins = x.preflight()
    parent = oof._load(x.ROOT / "full/summary.json", W22)["data"]
    proof = parent["identity"]
    require(
        proof["plan"] == x.W20_LOCK
        and proof["result"] == x.W21
        and proof["nominal"] == x.AMOUNT
        and proof["code"] == sha256_file(Path(x.__file__))
        and proof["dates"] == list(axis)
        and list(parent["fields"]) == list(x.COLS)
        and parent["parts"] == list(e.PARTS),
        "W22 identity",
    )
    eligible = [d for d, p in axis.items() if p in parent["sources"]]
    require(len(eligible) == 109 and set(GATE) <= set(eligible), "weight days")
    days = eligible if full else GATE
    root = ROOT / ("full" if full else "gate")
    identity = {
        "code": sha256_file(Path(__file__)),
        "parent": W22,
        "dates": days,
        "nominal": x.AMOUNT,
        "memory_scaling": "streaming_bounded",
        "threads": 16,
        "tradable": False,
        "account_replay": False,
    }
    run_id = fingerprint(identity)
    seals = freeze(root, days, axis, rid, pins, parent, run_id)
    w20, _, calendar, inv, keys = e.parents(True)
    prev = oof._load(e.ROOT / "full/summary.json", x.W21)["data"]
    require(
        calendar == list(axis)
        and w20["ranking"] == pins
        and prev["identity"]["source"] == e.W20
        and prev["identity"]["code"] == sha256_file(Path(e.__file__)),
        "W21 identity",
    )
    objs = {d: e.quote_object(d, inv) for d in days}
    reader = None
    hashes = {}

    def source():
        nonlocal reader
        if reader is None:
            reader = f.SignedReader(inv, days)
        return reader

    def stream():
        for day in days:

            def build(dt=day):
                plans = oof._load(root / "plans" / (dt + ".json"), seals[dt])["data"]
                raw = oof._load(
                    e.ROOT / "full/days" / (dt + ".json"), prev["checkpoints"][dt]
                )
                require(
                    raw["identity"]
                    == fingerprint(
                        [
                            fingerprint(prev["identity"]),
                            dt,
                            pins[dt],
                            w20["results"][dt],
                            objs[dt],
                        ]
                    ),
                    "W21 object binding",
                )
                frame = get_frame(dt, objs[dt], source, keys[dt]["keys_sha256"])
                return daily(plans, raw["data"], frame, parent["daily"][dt]["cells"])

            path = root / "days" / (day + ".json")
            data = seal(path, fingerprint([run_id, seals[day], day, objs[day]]), build)
            hashes[day] = sha256_file(path)
            yield day, parent["daily"][day]["source"], data["cells"]

    doc = summarize(axis, stream())
    if full:
        check = doc["groups"]["all"][MAIN]
        require(
            check["complete"] == 109
            and [check["sides"][s]["n"] for s in SIDES] == [1578, 1610]
            and abs(check["matched"]["mid_yuan"]["mean"] - 607.7201685916269) < 1e-6,
            "signed midpoint",
        )
    doc.update(
        identity=identity,
        plans=seals,
        checkpoints=hashes,
        objects=fingerprint(objs),
        missing_weights=[d for d in axis if d not in eligible],
    )
    out = root / "summary.json"
    require(fingerprint(seal(out, run_id, lambda: doc)) == fingerprint(doc), "summary")
    print(
        f.encode(
            {"sha256": sha256_file(out), "days": len(days), "trading_eligible": False}
        ).decode()
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--gate", action="store_true")
    mode.add_argument("--full", action="store_true")
    run(parser.parse_args().full)
