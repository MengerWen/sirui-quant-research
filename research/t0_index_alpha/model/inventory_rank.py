"""Signed XSHE prior-weight ranking and independent daily window comparisons."""

import argparse
import math
from collections import Counter, defaultdict
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from . import attribution as a
from . import cash_windows as w
from . import evidence as e
from . import exposure as x
from . import frozen_rank as f
from .frozen_rank import fingerprint as fp
from .frozen_rank import oof, require, seal, sha256_file

ROOT = Path("/tmp/wangly-t0ia-model-w29")
W24 = "7d3c025d681019b9aa81d842eb56793b5215d891207378016dc0bf72117d1386"
OBJECTS = "4c8974e64167c533f27a2a876b76602bcf650c67b262ff15a01409314d8807a7"
CASH = (2550000, 3000000)
METHODS = ("market2", "market5", "seats2", "seats5", "inside2", "inside5", "fill")
VERSION = "xshe-prior-weight-v1"
EPS = 1e-7
FIELDS = ("mid", "entry_drag", "exit_drag", "buy_fee", "sell_fee", "net")


def near(x1, x2):
    require(abs(x1 - x2) < EPS, "cash identity")


def ranked(pool, states):
    require(len(pool) == len(set(pool)), "rank duplicates")
    live = [c for c in pool if states[c][0] == "positive"]
    result = {"eligible": live}
    counts = {}
    for pct in (2, 5):
        slots = (len(pool) * pct + 99) // 100
        retained = [c for c in pool[:slots] if states[c][0] == "positive"]
        # Filtering an ordered prefix preserves the first K elements of the filtered order.
        require(live[: len(retained)] == retained, "same-seat prefix")
        pct_key = str(pct)
        result["market" + pct_key] = retained
        result["seats" + pct_key] = live[:slots]
        result["inside" + pct_key] = live[: (len(live) * pct + 99) // 100]
        counts[pct_key] = {
            "slots": slots,
            "kept": len(retained),
            "wasted": slots - len(retained),
            "rejected": dict(
                Counter(
                    states[c][0] for c in pool[:slots] if states[c][0] != "positive"
                )
            ),
        }
    result["counts"] = counts
    result["pool"] = pool
    return result


def allocate(codes, cap, budget, tail=()):
    require(budget in CASH and len(codes) == len(set(codes)), "budget")
    limit = budget / (1 + w.BUY)
    nominal = math.fsum(cap[c] for c in codes)
    scale = min(1.0, limit / nominal) if nominal else 1.0
    money = {c: cap[c] * scale for c in codes}
    room = limit - nominal
    for c in tail:
        if room <= EPS:
            break
        require(c not in money, "repeated allocation")
        money[c] = min(cap[c], room)
        room -= money[c]
    invested = math.fsum(money.values())
    idle = budget - invested * (1 + w.BUY)
    require(
        idle >= -EPS and all(0 < amt <= cap[c] for c, amt in money.items()),
        "allocation",
    )
    return {
        "money": money,
        "idle": max(0.0, idle),
        "invested": invested,
        "initial_scale": scale,
    }


def portfolio(boards, cap, budget):
    # Both boards share one budget. Merge only the unallocated tails by exact
    # within-board percentile and exchange code. No cross-board score comparison.
    top = [c for b in f.BOARDS for c in boards[b]["market2"]]
    tail = []
    for b in f.BOARDS:
        order = boards[b]["pool"]
        cut = boards[b]["counts"]["2"]["slots"]
        tail.extend(
            (Fraction(i, len(order)), c)
            for i, c in enumerate(order, 1)
            if i > cut and c in cap
        )
    result = {}
    for method in METHODS:
        if method == "fill":
            result[method] = allocate(top, cap, budget, [c for _, c in sorted(tail)])
        else:
            result[method] = allocate(
                [c for b in f.BOARDS for c in boards[b][method]], cap, budget
            )
    return result


def freeze_day(day, prior, frame, table, signed):
    require(x.SEED <= prior < day <= f.shards.DEV_MAX_DATE and table, "prior date")
    require(
        list(frame.columns.sort_values()) == sorted(f.ARMS)
        and frame.index.is_unique
        and all(
            c.startswith(f.BOARDS) and len(c) == 6 and c.isdigit() for c in frame.index
        ),
        "score axis",
    )
    states = {c: x.state(c, table) for c in sorted(frame.index)}
    cap = {
        c: float(Decimal(v) * x.AMOUNT)
        for c, (s, v) in states.items()
        if s == "positive"
    }
    require(all(0 < v <= x.AMOUNT for v in cap.values()), "cap")
    plan = f.freeze(frame)
    require(plan == signed, "W20 rank")
    result = {}
    for scope in e.SCOPES:
        for arm in f.ARMS:
            boards = {b: ranked(plan[b][scope][arm]["pool"], states) for b in f.BOARDS}
            result[scope + "/" + arm] = {
                "boards": boards,
                "budgets": {str(b): portfolio(boards, cap, b) for b in CASH},
            }
    npositive = sum(
        v is not None and v > 0 and k.endswith(".XSHE") for k, v in table.items()
    )
    require(npositive >= len(cap), "positive weights")
    return {
        "date": day,
        "prior": prior,
        "table_sha256": fp(
            {c: str(v) if v is not None else None for c, v in table.items()}
        ),
        "axis_sha256": fp(sorted(states)),
        "states": states,
        "cap": cap,
        "arms": result,
        "table_rows": len(table),
        "positive_xshe": npositive,
        "intersected": len(cap),
        "states_count": dict(Counter(s for s, _ in states.values())),
    }


def read_allocation(root, lock_sha, day, scope, arm, budget, method):
    """Read only signed prior allocations. Window prices are not a dependency."""
    require(
        scope in e.SCOPES and arm in f.ARMS and budget in CASH and method in METHODS,
        "request",
    )
    root = Path(root)
    require(root.is_absolute() and root == root.resolve(), "root")
    lock = oof._load(root / "lock.json", lock_sha)["data"]
    require(
        lock["version"] == VERSION
        and day in lock["days"]
        and x.SEED < day <= f.shards.DEV_MAX_DATE,
        "day",
    )
    row = oof._load(root / "plans" / (day + ".json"), lock["days"][day])["data"]
    require(row["date"] == day and x.SEED <= row["prior"] < day, "phase")
    data = row["arms"][scope + "/" + arm]["budgets"][str(budget)][method]
    near(math.fsum(data["money"].values()) * (1 + w.BUY) + data["idle"], budget)
    return data


def subset(money, b):
    return money if b == "all" else {c: v for c, v in money.items() if c.startswith(b)}


def values(money, quotes, flags):
    seen = [c for c in money if c in quotes]
    raw = a.amounts(money, seen, quotes)
    tagged = [c for c in seen if c in flags]
    net = raw["yuan"][-1]
    return dict(
        n=len(money),
        principal=math.fsum(money.values()),
        missing=len(money) - len(seen),
        missing_cash=math.fsum(v for c, v in money.items() if c not in quotes),
        no_long=sum(c in flags for c in money),
        flag_seen=len(tagged),
        flag_net=math.fsum(money[c] * quotes[c][-1] / 1e4 for c in tagged),
        observed=net,
        net=net if len(money) == len(seen) else None,
        **dict(zip(FIELDS[:-1], raw["yuan"][:-1], strict=True)),
    )


def changes(new, old, quotes):
    retained = new.keys() & old.keys()
    parts = {
        "added": {c: new[c] for c in new.keys() - old.keys()},
        "removed": {c: -old[c] for c in old.keys() - new.keys()},
        "rescaled": {c: new[c] - old[c] for c in retained},
    }
    out = {"shared": len(retained)}
    for k, basket in parts.items():
        v = values(basket, quotes, set())
        out[k] = {
            "n": v["n"],
            "principal": v["principal"],
            "observed": v["observed"],
            "net": v["net"],
            "missing": v["missing"],
            "fees": v["buy_fee"] + v["sell_fee"],
            "spread": v["entry_drag"] + v["exit_drag"],
        }
    delta = math.fsum(new.values()) - math.fsum(old.values())
    near(math.fsum(out[k]["principal"] for k in parts), delta)
    out["idle_change"] = -delta * (1 + w.BUY)
    return out


def compare(new, old, capital_new, capital_old):
    match = min(capital_new, capital_old)

    def gap(key, smaller):
        if new[key] is None or old[key] is None:
            return None
        if not smaller:
            return new[key] - old[key]
        if not match:
            return None
        return new[key] * (match / capital_new) - old[key] * (match / capital_old)

    return {
        "delta": gap("net", False),
        "matched": gap("net", True),
        "common_capital": match,
        "principal_delta": new["principal"] - old["principal"],
        "observed_delta": gap("observed", False),
    }


def evaluate(plan, quotes, flags, old):
    result = {}
    checked = 0
    for scope in e.SCOPES:
        for budget in CASH:
            book = {
                arm: plan["arms"][scope + "/" + arm]["budgets"][str(budget)]
                for arm in f.ARMS
            }

            def one(arm, method, b, book=book):
                return subset(book[arm][method]["money"], b)

            rows = {
                (arm, method, b): values(one(arm, method, b), quotes, flags)
                for arm in f.ARMS
                for method in METHODS
                for b in ("all", *f.BOARDS)
            }
            for arm in f.ARMS:
                for method in METHODS:
                    name = "/".join((scope, str(budget), arm, method))
                    total = rows[arm, method, "all"]
                    for k in (
                        "principal",
                        "observed",
                        "n",
                        "missing",
                        "missing_cash",
                        "no_long",
                        *FIELDS[:-1],
                    ):
                        near(
                            total[k],
                            math.fsum(rows[arm, method, b][k] for b in f.BOARDS),
                        )
                    entry = book[arm][method]
                    for board in f.BOARDS:
                        v = rows[arm, method, board]
                        v["slot_change"] = v["n"] - rows[arm, "market2", board]["n"]
                    total["slot_change"] = total["n"] - rows[arm, "market2", "all"]["n"]
                    near(total["principal"] * (1 + w.BUY) + entry["idle"], budget)
                    for b in ("all", *f.BOARDS):
                        row = rows[arm, method, b]
                        comps = {}
                        for ref, ref_arm, base in (
                            ("origin", arm, "market2"),
                            ("D", "D", method),
                            ("B", "B", method),
                            ("D_original", "D", "market2"),
                            ("B_original", "B", "market2"),
                        ):
                            comps[ref] = compare(
                                row,
                                rows[ref_arm, base, b],
                                total["principal"],
                                rows[ref_arm, base, "all"]["principal"],
                            )
                        diff = changes(
                            one(arm, method, b), one(arm, "market2", b), quotes
                        )
                        near(
                            comps["origin"]["observed_delta"],
                            math.fsum(
                                diff[k]["observed"]
                                for k in ("added", "removed", "rescaled")
                            ),
                        )
                        if b == "all":
                            near(
                                diff["idle_change"],
                                entry["idle"] - book[arm]["market2"]["idle"],
                            )
                        result[name + "/" + b] = dict(
                            **row,
                            change=diff,
                            comparisons=comps,
                            idle=entry["idle"] if b == "all" else None,
                        )
                    if (
                        budget == w.CASH
                        and arm in w.ARMS.values()
                        and method in ("market2", "market5")
                    ):
                        code = next(k for k, v in w.ARMS.items() if v == arm)
                        ref = old["books"][
                            scope + ("/head" if method == "market2" else "/top5")
                        ]
                        near(
                            ref["allocation"]["own"][code]["principal"],
                            total["principal"],
                        )
                        w.same(
                            ref["vectors"]["own"][code][0],
                            None
                            if total["net"] is None or not total["principal"]
                            else [total[j] for j in FIELDS],
                        )
                        checked += 1
    for scope in e.SCOPES:
        for arm in f.ARMS:
            for method in METHODS:
                for b in ("all", *f.BOARDS):
                    low, high = [
                        result["/".join((scope, str(v), arm, method, b))] for v in CASH
                    ]
                    lt, ht = [
                        result["/".join((scope, str(v), arm, method, "all"))]
                        for v in CASH
                    ]
                    high["comparisons"]["budget"] = compare(
                        high, low, ht["principal"], lt["principal"]
                    )
                    if b == "all":
                        near(
                            (ht["principal"] - lt["principal"]) * (1 + w.BUY)
                            + ht["idle"]
                            - lt["idle"],
                            CASH[1] - CASH[0],
                        )
                        require(
                            ht["principal"] + EPS >= lt["principal"],
                            "cash monotonicity",
                        )
    require(checked == 12, "W24 arms")
    return result


def cuts(day, index, source):
    tags = f.strata(day) + [day[:7], "first154" if index < 154 else "last154", source]
    if x.SQUEEZE not in tags:
        tags.append("without11")
    return sorted(set(tags))


def accumulate(t, row):
    t["days"] += 1
    t["slot_change"] += row["slot_change"]
    for k in (
        "n",
        "missing",
        "principal",
        "missing_cash",
        "no_long",
        "flag_seen",
        "flag_net",
        "observed",
        *FIELDS[:-1],
    ):
        t[k] += row[k]
    t["zero_days"] += int(row["n"] == 0)
    if row["idle"] is not None:
        t["idle"] += row["idle"]
    if row["net"] is not None:
        t["priced"] += 1
        t["net"] += row["net"]
        t["positive"] += int(row["net"] > 0)
    for k in ("added", "removed", "rescaled"):
        sub = row["change"][k]
        for field in ("n", "principal", "observed", "missing", "fees", "spread"):
            t[k + "_" + field] += sub[field]
    t["idle_change"] += row["change"]["idle_change"]
    for ref, comp in row["comparisons"].items():
        for metric in ("delta", "matched", "observed_delta", "common_capital"):
            if comp[metric] is not None:
                t[ref + "_" + metric] += comp[metric]
                t[ref + "_" + metric + "_days"] += 1


def report(t):
    n = t["days"]
    out = dict(t)
    out.update(
        net_per_day=t["net"] / n if n == t["priced"] else None,
        priced_mean=t["net"] / t["priced"] if t["priced"] else None,
        known_per_day=t["observed"] / n,
        missing_days=n - t["priced"],
    )
    near(t["observed"], t["mid"] - math.fsum(t[k] for k in FIELDS[1:-1]))
    near(
        t["origin_observed_delta"],
        math.fsum(t[k + "_observed"] for k in ("added", "removed", "rescaled")),
    )
    for ref in ("origin", "D", "B", "D_original", "B_original", "budget"):
        for metric in ("delta", "matched"):
            k = ref + "_" + metric
            out[k + "_mean"] = t[k] / n if t[k + "_days"] == n else None
    return out


def count_ranks(plan):
    result = {}
    for name, block in plan["arms"].items():
        for b, v in block["boards"].items():
            result[name + "/" + b] = dict(
                pool=len(v["pool"]),
                eligible=len(v["eligible"]),
                **{method: len(v[method]) for method in METHODS if method != "fill"},
                **{
                    k + "_" + n: v["counts"][n][k]
                    for n in ("2", "5")
                    for k in ("slots", "kept", "wasted")
                },
                **{
                    k + "_" + n: v["counts"][n]["rejected"].get(k, 0)
                    for n in ("2", "5")
                    for k in ("no_row", "null", "zero")
                },
            )
    return result


def aggregate(root, axis, source, docs, lock):
    aggregate_by_cut = defaultdict(lambda: defaultdict(Counter))
    sizes = Counter()
    coverage = Counter()
    ranks = defaultdict(Counter)
    state = Counter()
    calendar = {}
    for i, (d, prior) in enumerate(axis.items()):
        src = source.get(prior, {}).get("source", "unknown")
        tags = cuts(d, i, src)
        sizes.update(tags)
        calendar[d] = {
            "prior": prior,
            "source": src,
            "status": "unknown" if src == "unknown" else "outside_gate",
            "net": None,
        }
        if d not in docs:
            continue
        coverage.update(tags)
        raw = oof._load(root / "days" / (d + ".json"), docs[d])["data"]
        require(raw["date"] == d and raw["plan"] == lock[d], "result binding")
        calendar[d].update(status="proxy", result_sha256=docs[d], plan_sha256=lock[d])
        state.update(raw["states"])
        for k, counts in raw["counts"].items():
            ranks[k].update(counts)
        for name, row in raw["cells"].items():
            for cut in tags:
                accumulate(aggregate_by_cut[cut][name], row)
    require(
        sizes[x.SQUEEZE] == 11 and sizes["unknown"] == 199 and sizes["all"] == 308,
        "calendar counts",
    )
    return {
        "calendar": calendar,
        "available": dict(coverage),
        "sizes": dict(sizes),
        "states": dict(state),
        "ranks": dict(ranks),
        "groups": {
            name: {k: report(t) for k, t in group.items()}
            for name, group in aggregate_by_cut.items()
        },
    }


def validate_axis():
    axis, rid, pins = x.preflight()
    for mod, pin in (
        (x, "79b4e9a5f4a937cdcece232c1404e1515b99bef76c9eb7d1fb3d5ea41f5c0c62"),
        (a, "5eea96c4a01436873bf5b500f4d937934df6a9f49a3c7437c3a7fdcb7b7941d0"),
        (w, "65c5b1acf12ab4a8ecba4cdfa669c87106097e0cc76fb31f8ae6195f27b05529"),
    ):
        require(sha256_file(Path(mod.__file__)) == pin, "source version")
    require(
        sha256_file(x.ROOT / "full/summary.json") == a.W22
        and sha256_file(a.ROOT / "full/summary.json") == w.PARENT
        and sha256_file(w.ROOT / "full/summary.json") == W24
        and sha256_file(f.ROOT / "full/summary.json") == e.W20,
        "signed summaries",
    )
    parent = oof._load(f.PARENT / "receipts/model-w19-receipt.json", f.PIN)
    require(
        parent["revision"] == "49c6cc4921ec02e22c704829071a1be5c1bc5b70"
        and parent["fresh_folds"] == 14
        and not parent["strict_trading_eligible"]
        and list(parent["daily"]) == list(axis),
        "W19",
    )
    inventory = oof._load(
        f.PARENT / "footers.json", parent["artifacts"]["footers.json"]
    )
    src = oof._load(x.ROOT / "full/sources.json")["data"]
    require(
        fp(src) == "4a40acb39361a75c82d04f03f51a6fec4c74a766d3432d43c372f26331cb536e",
        "W22 inventory",
    )
    days = [d for d, p in axis.items() if p in src]
    objects = {d: e.quote_object(d, inventory) for d in days}
    require(
        len(days) == 109 and set(a.GATE) <= set(days) and fp(objects) == OBJECTS,
        "sealed cache",
    )
    return axis, rid, pins, parent, src, objects


def registration():
    axis, _, pins, parent, src, objects = validate_axis()
    return {
        "version": VERSION,
        "axis": axis,
        "eligible": list(objects),
        "sample": a.GATE,
        "verified_trial_base": parent["trial_count_ledger_base"],
        "trial_family": "prior-positive-seat-allocation",
        "conditions": list(METHODS),
        "budgets": list(CASH),
        "arms": list(f.ARMS),
        "boards": list(f.BOARDS),
        "scopes": list(e.SCOPES),
        "memory_scaling": "resident_linear",
        "workers": 1,
        "threads": 1,
        "all_rows": True,
        "nominal": x.AMOUNT,
        "buy": w.BUY,
        "sell": 0.00059,
        "fill_rule": "after market2, exact board rank/pool ascending then code, residual cap on final name",
        "signed": [f.PIN, e.W20, a.W22, w.PARENT, W24],
        "objects": OBJECTS,
        "table_inventory": fp(src),
        "day_keys": {d: parent["daily"][d]["keys_sha256"] for d in objects},
        "rank_pins": pins,
        "model_trials_added": 0,
        "allocation_variants": ["seats2", "seats5", "inside2", "inside5", "fill"],
        "off_increment_yuan": 0,
        "allocation_experiments": 1,
        "trade_ready": False,
        "code": sha256_file(Path(__file__)),
        "dependencies": {
            p.__name__: sha256_file(Path(p.__file__)) for p in (f, e, x, a, w)
        },
    }


def run(mode, admit=None):
    require(mode in ("gate", "full", "verify"), "mode")
    identity = registration()
    run_id = fp(identity)
    require(
        ROOT.resolve() == ROOT and oof._load(ROOT / "registration.json") == identity,
        "registration",
    )
    root = ROOT / "output"
    verify = mode == "verify"
    gate = mode == "gate"
    if not gate:
        record = oof._load(root / "gate.json", admit)
        eff = oof._load(ROOT / "gate.efficiency.json")
        require(
            admit
            and record["identity"] == run_id
            and record["data"]["days"] == a.GATE
            and eff["passed"]
            and eff["metrics"]["memory_scaling"] == identity["memory_scaling"],
            "admission",
        )
    axis, rid, pins, parent, src, objects = validate_axis()
    days = a.GATE if gate else list(objects)
    stages = {}

    def checkpoint(path, sig, build):
        require(not verify or path.is_file(), "missing checkpoint")
        seal(path, sig, build)
        return sha256_file(path)

    tables = None
    for day in days:
        prior = axis[day]

        def create(dt=day, p=prior):
            nonlocal tables
            if tables is None:
                tables, inventory = x.sources(list(axis.values()))
                require(inventory == src and set(tables) == set(src), "W22 originals")
            signed = e.locked(f.ROOT / "full/plans" / (dt + ".json"), rid, pins[dt])
            scores, _, _ = f.scores(dt, parent["daily"][dt])
            return freeze_day(dt, p, scores, tables[p], signed)

        stages[day] = checkpoint(
            root / "plans" / (day + ".json"), [run_id, day, pins[day], prior], create
        )
    del tables
    lock = {"version": VERSION, "days": stages}
    key = "gate" if gate else "full"
    path = root / ("gate-lock.json" if gate else "lock.json")
    locked = checkpoint(path, run_id, lambda: lock)
    require(oof._load(path, locked)["data"] == lock, "lock mismatch")
    if not gate:
        require(
            all(record["data"]["plans"][d] == stages[d] for d in a.GATE), "gate plans"
        )
    # No quote decoding or W24 window result comparison until every plan is sealed.
    previous = oof._load(w.ROOT / "full/summary.json", W24)["data"]
    masks = oof._load(x.ROOT / "full/summary.json", a.W22)["data"]["masks"]
    require(
        list(previous["plans"]) == list(objects)
        and previous["identity"]["code"] == identity["dependencies"][w.__name__],
        "W24",
    )
    docs = {}
    for day in days:

        def evaluate_day(dt=day):
            name = dt + ".json"
            plan = oof._load(root / "plans" / name, stages[dt])["data"]
            mask = oof._load(x.ROOT / "full/masks" / name, masks[dt])["data"]
            require(
                mask["date"] == dt
                and mask["prior"] == axis[dt]
                and all(
                    plan["states"][c] == state for c, state in mask["mask"].items()
                ),
                "W22 subset",
            )
            baseline = oof._load(w.ROOT / "full/plans" / name, previous["plans"][dt])[
                "data"
            ]
            for arm, model in w.ARMS.items():
                for scope in e.SCOPES:
                    for method, band in (("market2", "head"), ("market5", "top5")):
                        ref = baseline[scope + "/" + band]
                        scale = ref["allocation"]["own"][arm]["scale"]
                        signed = {
                            c: ref["cash"][c] * scale
                            for tag, ids in ref["bins"].items()
                            if arm in tag
                            for c in ids
                            if c in ref["cash"]
                        }
                        require(
                            signed
                            == plan["arms"][scope + "/" + model]["budgets"][
                                str(w.CASH)
                            ][method]["money"],
                            "W24 allocation",
                        )
            quotes, flags = w.cache(dt, objects[dt], plan["axis_sha256"])
            return {
                "date": dt,
                "plan": stages[dt],
                "states": plan["states_count"],
                "counts": count_ranks(plan),
                "cells": evaluate(plan, quotes, flags, previous["daily"][dt]),
            }

        docs[day] = checkpoint(
            root / "days" / (day + ".json"),
            [run_id, day, stages[day], objects[day]["sha256"]],
            evaluate_day,
        )
    if not gate:
        require(
            all(record["data"]["results"][d] == docs[d] for d in a.GATE),
            "gate outcomes",
        )

    def summary():
        output = aggregate(root, axis, src, docs, stages)
        return dict(
            **output,
            days=days,
            lock=locked,
            plans=stages,
            results=docs,
            checked_w24=len(days) * 12,
            verified_seats=len(days) * 2 * 2 * 2 * len(f.ARMS),
            tradable=False,
            account_net=None,
        )

    output = root / (key + ".json")
    pin = checkpoint(output, run_id, summary)
    data = oof._load(output, pin)["data"]
    require(
        data["plans"] == stages and data["results"] == docs and data["lock"] == locked,
        "summary",
    )
    if verify:
        require(fp(data) == fp(summary()), "independent reduction")
    return pin


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("gate", "full", "verify"))
    parser.add_argument("--admit-sha")
    args = parser.parse_args()
    print(run(args.mode, args.admit_sha))
