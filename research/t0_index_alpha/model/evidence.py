"""XSHE frozen substitutions. Window arithmetic and four-day probes stay separate."""

import argparse
import math
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path

import numpy as np

from . import frozen_rank as f
from . import paired as q
from .frozen_rank import fingerprint, oof, require, seal, shards

ROOT = Path("/tmp/wangly-t0ia-model-w21")
W20 = "ea58dfe41e6909c3c9df8aa8025d82717775c1a8e337a7e95179d6f28c7f4c7e"
W10 = "c137bba317c7b0e75527a8279b19e9a9b4c174e57e466f46ebf8fa4f9173a5d8"
T = "T_relative_bp"
PAIRS = ((T, "D"), (T, "B"), ("D", "B"))
PARTS = ("shared", "in", "out")
SCOPES = ("common", "native")
BANDS = ("head", "extension")
PRICE = ["entry_ask", "exit_bid"]
FIELDS = [
    "n",
    "seen",
    "no_long",
    "mid_sum",
    "entry_drag_sum",
    "exit_drag_sum",
    "buy_fee_sum",
    "sell_fee_sum",
    "net_sum",
]


def locked(path, identity, pin):
    doc = oof._load(path)
    require(
        doc["identity"] == identity
        and fingerprint(doc["data"]) == doc["sha256"] == pin,
        "locked payload",
    )
    return doc["data"]


def parents(full):
    root = f.ROOT / "full"
    doc = oof._load(root / "summary.json", W20)
    s = doc["data"]
    rid = fingerprint(s["identity"])
    cal = s["identity"]["calendar"]
    require(
        doc["identity"] == rid
        and fingerprint(s) == doc["sha256"]
        and s["identity"]["parent"] == f.PIN
        and s["identity"]["diagnostic"] is True
        and s["identity"]["code"] == f.sha256_file(Path(f.__file__))
        and len(cal) == 308
        and cal == sorted(set(cal)) == list(s["ranking"])
        and cal[-1] == shards.DEV_MAX_DATE
        and sha256(("\n".join(cal) + "\n").encode()).hexdigest() == oof.OOF_SHA
        and fingerprint([rid, s["ranking"]]) == s["locked"],
        "calendar or code",
    )
    locked(root / "lock.json", rid, fingerprint(s["ranking"]))
    parent = oof._load(f.PARENT / "receipts/model-w19-receipt.json", f.PIN)
    pins = parent["artifacts"]
    inv = oof._load(f.PARENT / "footers.json", pins["footers.json"])
    keys = oof._load(f.PARENT / "source_keysets.json", pins["source_keysets.json"])[
        "days"
    ]
    days = cal if full else f.GATE
    require(list(keys)[117:] == cal and set(days) <= set(cal), "source calendar")
    return s, rid, days, inv, keys


def reference():
    receipt = oof._load(q.ROOT / "model-w10-receipt.json", W10)
    s = oof._load(q.ROOT / "summary.json", receipt["summary_sha256"])
    require(
        s == receipt["summary"] and s["pins"] == q.PINS and not s["trading_eligible"],
        "probe source",
    )
    frozen = oof._load(q.ROOT / "locked.json", s["locked_sha256"])
    require(
        frozen["score_sha256"] == q.PINS["w9"] and list(frozen["days"]) == f.GATE,
        "W9 keys",
    )
    days = frozen["days"]
    # Check the existing ordered lists against W9 signatures without sorting scores.
    proof = oof._load(q.s.ROOT / "output/summary.json", q.PINS["w9"])
    for day, boards in days.items():
        for board, x in boards.items():
            p = proof["days"][day]["boards"][board]
            require(q.digest(x["pool"]) == p["common_sha256"], "prior pool")
            for arm in ("D", "T"):
                for band in q.TIERS:
                    require(
                        q.digest(x[arm][band]) == p["paired"][arm][band + "_sha256"],
                        "prior list",
                    )
    fills = q.settlements()
    for day, boards in days.items():
        for board, x in boards.items():
            require(
                q.settle(x, *fills[day]) == s["days"][day][board], "prior accounting"
            )
    return days, fills


def quote_object(day, inventory):
    require(shards.DEV_MIN_DATE <= day <= shards.DEV_MAX_DATE, "day")
    rows = [r for r in inventory if r["kind"] == "quotes" and r["date"] == day]
    prefix = (
        "outputs/sirui/"
        + str(Path(shards.track.QUOTES_V3_COLL_REL).parent).replace("\\", "/")
        + "/days/"
    )
    require(
        len(rows) == 1
        and re.fullmatch(
            re.escape(prefix) + rf"[a-zA-Z0-9_-]+/{day}/morning\.parquet",
            rows[0]["key"],
        ),
        "quote identity",
    )
    return rows[0]


def windows(frame):
    require(
        frame.index.is_unique and frame.horizon.eq("morning").fillna(False).all(),
        "quote keys",
    )
    ok = frame.label_valid & ~frame.missing_reference & ~frame.quote_review_required
    values = frame[["entry_mid", "exit_mid", *PRICE]].to_numpy(dtype=float)
    require(
        ok.notna().all() and (np.isfinite(values[ok]) & (values[ok] > 0)).all(),
        "quote prices",
    )
    # Only use the common W20 label mask. A synthetic limit price remains a proxy.
    x, y, a, b = values[ok].T
    mid = (y / x - 1) * 1e4
    entry = (y / x - y / a) * 1e4
    exit_ = (y - b) / a * 1e4
    gross = (b / a - 1) * 1e4
    buy = np.full_like(gross, 0.9)
    sell = b / a * 5.9
    require(np.allclose(mid - entry - exit_, gross, atol=1e-8, rtol=0), "spread")
    vals = zip(mid, entry, exit_, buy, sell, gross - buy - sell, strict=True)
    return dict(zip(frame.index[ok], vals, strict=True)), set(
        frame.index[frame.no_long.fillna(False)]
    )


def window_stats(ids, quotes, no_long):
    obs = [quotes[k] for k in ids if k in quotes]
    sums = [math.fsum(v) for v in zip(*obs, strict=True)] if obs else [0.0] * 6
    return dict(
        zip(FIELDS, [len(ids), len(obs), len(set(ids) & no_long), *sums], strict=True)
    )


def fixed(ids, trades, prices):
    rows = {k: trades[k] for k in ids if k in trades}
    marked = q.m.mark(rows, prices)
    value = q.metrics({k: marked[k] for k in q.FIELDS})
    for key in (
        "matched_gross_cents",
        "entry_impact_cents",
        "exit_impact_cents",
        "entry_unfilled",
        "exit_unfilled",
        "entry_reasons",
        "exit_reasons",
        "entry_prints",
        "exit_prints",
    ):
        value[key] = marked[key]
    value.update(
        n=len(ids),
        missing_record=len(ids) - len(rows),
        entry_received=sum(bool(t.entry.received) for t in rows.values()),
        exit_received=sum(bool(t.exit.received) for t in rows.values()),
        both_received=sum(
            bool(t.entry.received and t.exit.received) for t in rows.values()
        ),
        multi_level=sum(t.entry_prints > 1 or t.exit_prints > 1 for t in rows.values()),
    )
    if value["missing_record"]:
        for key in (
            "net_1e7",
            "net_yuan",
            "net_bp",
            "tick_net_yuan",
            "yuan_per_request",
        ):
            value[key] = None
    return value


def partition(a, b):
    x, y = set(a), set(b)
    require(len(a) == len(x) and len(b) == len(y), "duplicate")
    return dict(zip(PARTS, [sorted(x & y), sorted(x - y), sorted(y - x)], strict=True))


def gap(left, right):
    # Equal quote notional per observed request. One bp is one yuan per 10,000.
    a, b = left["seen"], right["seen"]
    if not a or not b:
        return None
    changes = {k: left[k] / a - right[k] / b for k in FIELDS[3:]}
    require(
        abs(changes["mid_sum"] - sum(changes[k] for k in FIELDS[4:])) < 1e-7, "bridge"
    )
    return dict(
        zip(
            (
                "mid_bp",
                "entry_drag_bp",
                "exit_drag_bp",
                "buy_fee_bp",
                "sell_fee_bp",
                "residual_bp",
            ),
            changes.values(),
            strict=True,
        ),
        complete=(a == left["n"] and b == right["n"]),
    )


def cell(plan, stats, quotes, no_long, old=None, fills=None):
    rows = {}
    changes = set()
    pools = {}
    for scope in SCOPES:
        arms = plan[scope]
        pools[scope] = {}
        for m in (T, "B", "D"):
            ids = arms[m]["pool"]
            pools[scope][m] = {"n": len(ids)}
            if fills:
                pools[scope][m].update(
                    {k: len(v) for k, v in partition(ids, old["pool"]).items()}
                )
        for band in BANDS:
            for a, b in PAIRS:
                key = f"{scope}/{band}/{a}-{b}"
                parts = partition(arms[a][band], arms[b][band])
                if scope == "common":
                    require(len(parts["in"]) == len(parts["out"]), "slots")
                win = {
                    k: window_stats(ids, quotes, no_long) for k, ids in parts.items()
                }
                if a == T:
                    for k, item in win.items():
                        r = stats[key]
                        require(
                            item["n"] == r[k + "_n"]
                            and item["seen"] == r[k + "_seen"]
                            and abs(item["mid_sum"] - r[k + "_sum_bp"]) < 1e-6,
                            "W20 label identity",
                        )
                    changes.update(parts["in"] + parts["out"])
                row = {
                    "hash": fingerprint(parts),
                    "window": win,
                    "gap": gap(win["in"], win["out"]),
                }
                if fills is not None:
                    row["probe"] = {k: fixed(v, *fills) for k, v in parts.items()}
                    for k, v in parts.items():
                        linked = [c for c in v if c in fills[0] and c in quotes]
                        row["probe"][k]["quote_and_probe"] = len(linked)
                        row["probe"][k]["quote_and_closed"] = sum(
                            fills[0][c].status == "closed" for c in linked
                        )
                    for arm in (a, b):
                        if arm in (T, "D"):
                            known = old["T" if arm == T else arm][band]
                            row[arm + "_vs_W10"] = {
                                k: len(v)
                                for k, v in partition(arms[arm][band], known).items()
                            }
                rows[key] = row
    return {
        "rows": rows,
        "pools": pools,
        "unique_changes": len(changes),
        "changes_sha256": fingerprint(sorted(changes)),
        "probe_keys": len(changes & set(fills[0])) if fills else 0,
    }


def merge_probes(probes):
    fields = q.FIELDS + [
        "quote_and_probe",
        "quote_and_closed",
        "entry_received",
        "exit_received",
        "both_received",
        "multi_level",
        "missing_record",
        "n",
        "matched_gross_cents",
        "entry_impact_cents",
        "exit_impact_cents",
        "entry_unfilled",
        "exit_unfilled",
        "entry_prints",
        "exit_prints",
        "tick_cost_cents",
    ]
    result = {}
    for k in PARTS:
        row = {name: q.total(p[k][name] for p in probes) for name in fields}
        for name in ("entry_reasons", "exit_reasons"):
            counts = Counter()
            for p in probes:
                counts.update(p[k][name])
            row[name] = counts
        row["net_yuan"] = q.yuan(row["net_1e7"])
        row["tick_net_yuan"] = q.yuan(
            q.difference(row["net_1e7"], row["tick_cost_cents"] * q.m.CENT)
        )
        result[k] = row
    a, b = result["in"], result["out"]
    result["delta_yuan"] = q.yuan(q.difference(a["net_1e7"], b["net_1e7"]))
    result["tick_delta_yuan"] = q.difference(a["tick_net_yuan"], b["tick_net_yuan"])
    return result


def summarize(stream):
    daily, groups, probes = {}, {}, {}
    counts = Counter()
    for day, cells in stream:
        labels = f.strata(day)
        counts.update(labels)
        daily[day] = {}
        for board, cell_data in cells.items():
            dest = daily[day][board] = {
                k: v for k, v in cell_data.items() if k != "rows"
            }
            dest["window"] = {}
            for key, row in cell_data["rows"].items():
                win = row["window"]
                dest["window"][key] = [[win[k][col] for col in FIELDS] for k in PARTS]
                for label in labels:
                    for segment in ("all", board):
                        group = groups.setdefault(f"{label}/{segment}", {})
                        sums = group.setdefault(key, {p: Counter() for p in PARTS})
                        for k in PARTS:
                            sums[k].update(win[k])
                if "probe" in row:
                    probes.setdefault(key, []).append(row["probe"])
                    dest.setdefault("probes", {})[key] = {
                        k: v for k, v in row.items() if k != "window" and k != "gap"
                    }
    for group in groups.values():
        for item in group.values():
            item["in_minus_out"] = gap(item["in"], item["out"])
    return {
        "days": counts,
        "groups": groups,
        "daily": daily,
        "probes": {k: merge_probes(v) for k, v in probes.items()},
        "daily_parts": PARTS,
        "daily_fields": FIELDS,
    }


def run(full):
    s, rid, days, inv, keys = parents(full)
    root = ROOT / ("full" if full else "gate")
    identity = {
        "days": days,
        "source": W20,
        "execution": W10,
        "code": f.sha256_file(Path(__file__)),
        "threads": 16,
        "memory_scaling": "streaming_bounded",
        "trading_eligible": False,
        "account_replay": False,
    }
    run_id = fingerprint(identity)
    require(
        seal(root / "identity.json", run_id, lambda: identity) == identity, "identity"
    )
    cache = {}
    hashes = {}

    def stream():
        for day in days:
            obj = quote_object(day, inv)
            stamp = fingerprint(
                [run_id, day, s["ranking"][day], s["results"][day], obj]
            )

            def compute(dt=day, meta=obj):
                plan = locked(
                    f.ROOT / "full/plans" / f"{dt}.json", rid, s["ranking"][dt]
                )
                if "reader" not in cache:
                    cache["old"], cache["fills"] = reference()
                    cache["reader"] = f.SignedReader(inv, days)
                stats = oof._load(
                    f.ROOT / "full/results" / f"{dt}.json", s["results"][dt]
                )["data"]["boards"]
                raw = cache["reader"].get_bytes(
                    meta["key"].removeprefix("outputs/sirui/"),
                    expected_sha256=meta["sha256"],
                )
                frame = shards._day_table(
                    raw, dt, shards.QUOTE_FIELDS + PRICE + ["no_long"]
                )
                require(
                    fingerprint(sorted(frame.index)) == keys[dt]["keys_sha256"],
                    "daily keys",
                )
                quotes, no_long = windows(frame)
                fills = cache["fills"].get(dt)
                if fills:
                    trades, prices = fills
                    valid = q.m.valid_codes(dt, trades)
                    fills = ({k: v for k, v in trades.items() if k in valid}, prices)
                return {
                    b: cell(
                        plan[b],
                        stats[b],
                        quotes,
                        no_long,
                        cache["old"].get(dt, {}).get(b),
                        fills,
                    )
                    for b in f.BOARDS
                }

            path = root / "days" / f"{day}.json"
            result = seal(path, stamp, compute)
            hashes[day] = f.sha256_file(path)
            yield day, result

    summary = summarize(stream())
    require(
        summary["days"]["all"] == len(days) and len(hashes) == len(days),
        "calendar coverage",
    )
    if full:
        require(summary["days"] == s["days"], "regimes")
    doc = dict(identity=identity, checkpoints=hashes, **summary)
    path = root / "summary.json"
    # Compare the canonical representation, including tuple fields serialized as arrays.
    require(fingerprint(seal(path, run_id, lambda: doc)) == fingerprint(doc), "summary")
    print(
        f.encode(
            {"summary": f.sha256_file(path), "days": len(days), "diagnostic_only": True}
        ).decode()
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--gate", action="store_true")
    mode.add_argument("--full", action="store_true")
    run(parser.parse_args().full)
