"""Offline morning-window arithmetic on three complete frozen rosters."""

import argparse
import math
import statistics
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from . import attribution as a
from . import evidence as e
from . import exposure as x
from . import frozen_rank as f
from .frozen_rank import fingerprint, oof, require, seal, sha256_file, shards

ROOT = Path("/tmp/wangly-t0ia-model-w24")
PARENT = "d146178904868ba01388de7f9c245e8d9cd2cfefc4b475b9a4f3083bc95b8d73"
ARMS = {"T": e.T, "D": "D", "B": "B"}
TAGS = ("T", "D", "B", "TD", "TB", "DB", "TDB")
BANDS = ("head", "top5")
MODES = ("own", "equal")
CASH = 3_000_000
BUY = 0.00009
LIMIT = CASH / (1 + BUY)
ZERO = [0.0] * 6
EPS = 1e-7


def book(lists, mask):
    """Identify exact exclusive memberships before any outcome is opened."""
    roster = {k: set(v) for k, v in lists.items()}
    require(all(len(roster[k]) == len(v) for k, v in lists.items()), "duplicates")
    bins = {k: [] for k in TAGS}
    cash = {}
    for c in sorted(set.union(*roster.values())):
        tag = "".join(k for k in ARMS if c in roster[k])
        bins[tag].append(c)
        state, w = mask[c]
        require(state in x.STATES[:-1], "weight day")
        if state == "positive":
            cash[c] = float(Decimal(w) * x.AMOUNT)
            require(0 < cash[c] <= x.AMOUNT, "weight")
    raw = {k: math.fsum(cash.get(c, 0.0) for c in ids) for k, ids in roster.items()}
    common = min(LIMIT, *raw.values())
    allocation = {}
    for mode in MODES:
        by_arm = {}
        for k, v in raw.items():
            principal = min(v, LIMIT) if mode == "own" else common
            scale = principal / v if v else 0.0
            idle = CASH - principal * (1 + BUY)
            require(0 <= scale <= 1 and idle >= -EPS, "cash")
            by_arm[k] = {"scale": scale, "principal": principal, "idle": max(0.0, idle)}
        allocation[mode] = by_arm
    return {
        "bins": bins,
        "cash": cash,
        "raw": raw,
        "allocation": allocation,
        "states": {
            tag: [sum(mask[c][0] == state for c in ids) for state in x.STATES[:-1]]
            for tag, ids in bins.items()
        },
    }


def prepare(day, prior, plan, mask, prev):
    require(a.prepare(day, prior, mask, plan) == prev, "W23 plan")
    result = {}
    for scope in e.SCOPES:
        entries = {
            k: [plan[b][scope][arm] for b in f.BOARDS] for k, arm in ARMS.items()
        }
        require(
            all(
                v["head"] + v["extension"] == v["top5"]
                for arms in entries.values()
                for v in arms
            ),
            "nested roster",
        )
        for band in BANDS:
            lists = {
                k: [c for v in arms for c in v[band]] for k, arms in entries.items()
            }
            result[scope + "/" + band] = book(lists, mask["mask"])
    return result


def freeze(root, days, axis, rid, pins, p22, p23, run_id):
    seals = {}
    for day in days:

        def build(dt=day):
            name = dt + ".json"
            plan = e.locked(f.ROOT / "full/plans" / name, rid, pins[dt])
            mask = oof._load(x.ROOT / "full/masks" / name, p22["masks"][dt])["data"]
            previous = oof._load(a.ROOT / "full/plans" / name, p23["plans"][dt])["data"]
            return prepare(dt, axis[dt], plan, mask, previous)

        path = root / "plans" / (day + ".json")
        seal(
            path,
            fingerprint([run_id, day, pins[day], p22["masks"][day], p23["plans"][day]]),
            build,
        )
        seals[day] = sha256_file(path)
    require(seal(root / "lock.json", run_id, lambda: seals) == seals, "plan lock")
    return seals


def cache(day, meta, key_hash):
    require(day == meta["date"] and "2024-07-01" <= day <= shards.DEV_MAX_DATE, "day")
    path = a.ROOT / "cache" / (day + ".parquet")
    require(
        path.absolute() == path.resolve()
        and path.stat().st_size == meta["bytes"] <= 128 << 20,
        "cache",
    )
    with f.pq.ParquetFile(path) as pf:
        shards.date_bounds(pf, "date", day, day)
        require(
            pf.num_row_groups == meta["row_groups"]
            and pf.metadata.num_rows == meta["rows"],
            "metadata",
        )
    raw = shards.checked(path.read_bytes(), meta["sha256"])
    df = shards._day_table(raw, day, shards.QUOTE_FIELDS + e.PRICE + ["no_long"])
    require(
        fingerprint(sorted(df.index)) == key_hash and df.no_long.notna().all(), "codes"
    )
    return e.windows(df)


def linear(*terms):
    if any(row is None and factor != 0 for factor, row in terms):
        return None
    return [
        math.fsum(factor * row[j] for factor, row in terms if factor) for j in range(6)
    ]


def same(left, right):
    if left is None or right is None:
        require(left is right, "availability")
    else:
        require(
            all(abs(a - b) < EPS for a, b in zip(left, right, strict=True)),
            "window identity",
        )


def price(plan, quotes, flags):
    bins = {}
    for tag, ids in plan["bins"].items():
        cash = plan["cash"]
        positive = [c for c in ids if c in cash]
        part = a.amounts(cash, positive, quotes)
        flagged = a.amounts(cash, [c for c in positive if c in flags], quotes)
        bins[tag] = {
            "states": plan["states"][tag],
            "seen": part["seen"],
            "amount": part["notional"],
            "missing_cash": part["notional"] - part["seen_cash"],
            "no_long": flagged["n"],
            "no_long_seen": flagged["seen"],
            "yuan": part["yuan"],
            "flag": flagged["yuan"],
        }
    return {"bins": bins, "allocation": plan["allocation"], "raw": plan["raw"]}


def subtotal(group, arm, field="yuan", shared=None):
    return linear(
        *[
            (1, v[field])
            for tag, v in group["bins"].items()
            if arm in tag and (shared is None or shared in tag)
        ]
    )


def values(group, mode, field):
    result = {
        k: (
            linear((group["allocation"][mode][k]["scale"], subtotal(group, k, field)))
            if group["allocation"][mode][k]["principal"] > 0
            else None
        )
        for k in ARMS
    }
    for ref in "DB":
        result["T-" + ref] = linear((1, result["T"]), (-1, result[ref]))
    return result


def bridge(group, mode, reference, signed):
    """Recover both full-list effects from one residual-pair comparison."""
    alloc = group["allocation"][mode]
    u, v = alloc["T"]["scale"], alloc[reference]["scale"]
    overlap = subtotal(group, "T", shared=reference)
    unique = linear(
        *[
            ((u if "T" in tag else -v), row["yuan"])
            for tag, row in group["bins"].items()
            if ("T" in tag) != (reference in tag)
        ]
    )
    full = values(group, mode, "yuan")["T-" + reference]
    shared = linear((u - v, overlap))
    if full is None or any(part["matched"]["all"] is None for part in signed):
        return None
    baseline = linear(*[(1, z["matched"]["all"]) for z in signed])
    same(
        linear((1, subtotal(group, "T")), (-1, subtotal(group, reference))),
        linear(*[(1, z["raw"]["all"]) for z in signed]),
    )
    correction = linear((1, unique), (-1, baseline))
    same(full, linear((1, baseline), (1, correction), (1, shared)))
    return {
        "w23": baseline[-1],
        "exclusive_change": correction[-1],
        "shared_change": shared[-1],
        "idle_difference": alloc["T"]["idle"] - alloc[reference]["idle"],
        "idle_contribution": 0.0,
        "full": full[-1],
    }


def expansion(head, top, mode):
    rows = {}
    for arm in ARMS:
        hi = head["allocation"][mode][arm]
        lo = top["allocation"][mode][arm]
        head_vector = subtotal(head, arm)
        tail = linear((1, subtotal(top, arm)), (-1, head_vector))
        added = linear((lo["scale"], tail))
        displaced = linear((lo["scale"] - hi["scale"], head_vector))
        actual = linear((lo["scale"], subtotal(top, arm)), (-hi["scale"], head_vector))
        if actual is None or not hi["principal"] or not lo["principal"]:
            rows[arm] = None
            continue
        same(actual, linear((1, added), (1, displaced)))
        added_cash = lo["scale"] * (top["raw"][arm] - head["raw"][arm])
        shift = (lo["scale"] - hi["scale"]) * head["raw"][arm]
        require(
            abs((shift + added_cash) * (1 + BUY) + lo["idle"] - hi["idle"]) < EPS,
            "increment budget",
        )
        rows[arm] = {
            "added_cash": added_cash,
            "head_cash_change": shift,
            "added_net": added[-1],
            "head_net_change": displaced[-1],
            "net": actual[-1],
        }
    return rows


def evaluate(plans, quotes, flags, prior):
    results = {key: price(plan, quotes, flags) for key, plan in plans.items()}
    for book_row in results.values():
        book_row["vectors"] = {
            mode: {
                k: [v, None if v is None else v[-1] / 1e4, flagged[k]]
                for k, v in raw.items()
            }
            for mode in MODES
            for raw, flagged in [
                (values(book_row, mode, "yuan"), values(book_row, mode, "flag"))
            ]
        }
    bridges = {}
    expansion_rows = {}
    for scope in e.SCOPES:
        head, top = [results[scope + "/" + band] for band in BANDS]
        for mode in MODES:
            expansion_rows[scope + "/" + mode] = expansion(head, top, mode)
            for ref in "DB":
                signed = []
                for band, old in zip(BANDS, e.BANDS, strict=True):
                    signed.append(prior[f"{scope}/{old}/{e.T}-{ref}"])
                    bridges[f"{scope}/{band}/{mode}/{ref}"] = bridge(
                        results[scope + "/" + band], mode, ref, signed
                    )
    return {"books": results, "bridges": bridges, "expansion": expansion_rows}


def statistics_row(rows):
    valid = {d: v for d, v in rows.items() if v[0] is not None}
    if not valid:
        return {"complete": 0, "mean_yuan": None, "mean_bp": None}
    numbers = {d: v[0][-1] for d, v in valid.items()}
    arr = sorted(numbers.values())
    mean = statistics.fmean(arr)
    return {
        "complete": len(arr),
        "mean_yuan": mean,
        "mean_bp": mean / 1e4,
        "components_yuan": [
            statistics.fmean(v[0][i] for v in valid.values()) for i in range(6)
        ],
        "no_long_yuan": statistics.fmean(v[1][-1] for v in valid.values()),
        "distribution": a.distribution(numbers),
        "less_high": statistics.fmean(arr[:-1]) if len(arr) > 1 else None,
        "less_low": statistics.fmean(arr[1:]) if len(arr) > 1 else None,
        "trim_three_each": statistics.fmean(arr[3:-3]) if len(arr) > 6 else None,
    }


def summarize(daily, axis):
    totals = defaultdict(lambda: defaultdict(dict))
    counts = Counter()
    classes = defaultdict(Counter)
    for d in axis:
        names = f.strata(d)
        if x.SQUEEZE not in names:
            names.append("without_11")
        counts.update(names)
        if d not in daily:
            continue
        books = daily[d]["books"]
        for name, group in books.items():
            for tag, cell in group["bins"].items():
                row = classes[name + "/" + tag]
                row.update(dict(zip(x.STATES[:-1], cell["states"], strict=True)))
                row.update(
                    {
                        k: cell[k]
                        for k in (
                            "seen",
                            "amount",
                            "missing_cash",
                            "no_long",
                            "no_long_seen",
                        )
                    }
                )
        for scope in e.SCOPES:
            for mode in MODES:
                by_band = {}
                for b in BANDS:
                    z = books[scope + "/" + b]
                    by_band[b] = [
                        {k: v[i] for k, v in z["vectors"][mode].items()} for i in (0, 2)
                    ]
                by_band["increment"] = [
                    {k: linear((1, t[k]), (-1, h[k])) for k in h}
                    for h, t in zip(by_band["head"], by_band["top5"], strict=True)
                ]
                for b, (raw, flagged) in by_band.items():
                    for k, v in raw.items():
                        key = f"{scope}/{b}/{mode}/{k}"
                        for name in names:
                            totals[name][key][d] = (v, flagged[k])
    return {
        "daily": daily,
        "calendar_days": counts,
        "membership": classes,
        "groups": {
            name: {k: statistics_row(totals[name][k]) for k in totals["all"]}
            for name in counts
        },
    }


def run(full):
    axis, rid, pins = x.preflight()
    p22 = oof._load(x.ROOT / "full/summary.json", a.W22)["data"]
    p23 = oof._load(a.ROOT / "full/summary.json", PARENT)["data"]
    proof = p23["identity"]
    eligible = [d for d, p in axis.items() if p in p22["sources"]]
    require(
        len(eligible) == 109
        and eligible == proof["dates"] == list(p23["daily"])
        and proof["parent"] == a.W22
        and proof["nominal"] == x.AMOUNT
        and proof["code"] == sha256_file(Path(a.__file__))
        and p22["identity"]["plan"] == x.W20_LOCK
        and p22["identity"]["result"] == x.W21
        and p23["missing_weights"] == [d for d in axis if d not in eligible]
        and set(a.GATE) <= set(eligible),
        "prior coverage",
    )
    days = eligible if full else a.GATE
    root = ROOT / ("full" if full else "gate")
    identity = {
        "code": sha256_file(Path(__file__)),
        "parent": PARENT,
        "days": days,
        "cash": CASH,
        "nominal": x.AMOUNT,
        "buy_rate": BUY,
        "off": {"idle": CASH, "yuan": ZERO},
        "memory_scaling": "streaming_bounded",
        "threads": 16,
        "tradable": False,
        "account_replay": False,
    }
    run_id = fingerprint(identity)
    seals = freeze(root, days, axis, rid, pins, p22, p23, run_id)
    w20, _, calendar, inv, keys = e.parents(True)
    obj = {dt: e.quote_object(dt, inv) for dt in eligible}
    require(
        calendar == list(axis)
        and w20["ranking"] == pins
        and fingerprint(obj) == p23["objects"],
        "signed objects",
    )
    daily = {}
    hashes = {}
    for day in days:

        def build(dt=day):
            plans = oof._load(root / "plans" / (dt + ".json"), seals[dt])["data"]
            quotes, flags = cache(dt, obj[dt], keys[dt]["keys_sha256"])
            return evaluate(plans, quotes, flags, p23["daily"][dt]["cells"])

        path = root / "days" / (day + ".json")
        daily[day] = seal(path, fingerprint([run_id, day, seals[day], obj[day]]), build)
        hashes[day] = sha256_file(path)
    doc = summarize(daily, axis)
    doc.update(
        identity=identity,
        fields=a.FIELDS,
        states=list(x.STATES[:-1]),
        missing_weights=p23["missing_weights"],
        checkpoints=hashes,
        plans=seals,
        index=None,
        total_account=None,
    )
    out = root / "summary.json"
    require(fingerprint(seal(out, run_id, lambda: doc)) == fingerprint(doc), "summary")
    print(
        f.encode(
            {"sha256": sha256_file(out), "days": len(days), "tradable": False}
        ).decode()
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--gate", action="store_true")
    mode.add_argument("--full", action="store_true")
    run(parser.parse_args().full)
