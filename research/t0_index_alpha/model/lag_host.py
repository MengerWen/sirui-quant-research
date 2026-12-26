"""Future approved host run. No data service, upstream writes or fitting."""

import argparse
import json
import re
import sys
from pathlib import Path

from . import cost_bridge as cb
from . import lag_cost as lc
from . import lag_run as local
from .frozen_rank import fingerprint, require

inv = lc.inv


def daily(cells, refs):
    out = {}
    for scope in inv.e.SCOPES:
        for budget in inv.CASH:
            for arm in inv.f.ARMS:
                key = f"{scope}/{budget}/{arm}"
                base = cells[key + "/market2/all"]
                full = cells[key + "/fill/all"]
                cb.agree(full["principal"] * (1 + inv.w.BUY), budget)
                row = out[key] = lc.decompose(cells, key)
                if arm in inv.w.ARMS.values():
                    ref = refs[key]
                    cb.agree(base["principal"], ref["principal"])
                    for i, k in enumerate(lc.FIELDS):
                        cb.agree(base[k], ref["original"][i])
                        cb.agree(row["boards"]["all"]["shift"][k], ref["shift"][i])
    return out


def synthetic_cost(plan, *, inputs=False):
    """Two boards with different spread costs, no security observations."""
    quotes = {}
    for c in plan["cap"]:
        entry = 1.0 if c.startswith("00") else 3.0
        ratio = 1.002
        gross = (ratio - 1) * 1e4
        quotes[c] = (
            gross + entry + 2,
            entry,
            2.0,
            0.9,
            5.9 * ratio,
            gross - 0.9 - 5.9 * ratio,
        )
    cells, refs = {}, {}
    book = next(iter(plan["arms"].values()))
    for budget in inv.CASH:
        raw = book["budgets"][str(budget)]
        p, q = [raw[k]["invested"] for k in ("market2", "fill")]
        for b in lc.BOARDS:
            a, z = [inv.subset(raw[k]["money"], b) for k in ("market2", "fill")]
            old, new = [inv.values(m, quotes, set()) for m in (a, z)]
            new["comparisons"] = {"origin": inv.compare(new, old, q, p)}
            new["change"] = inv.changes(z, a, quotes)
            for sc in inv.e.SCOPES:
                for arm in inv.f.ARMS:
                    prefix = f"{sc}/{budget}/{arm}"
                    cells[prefix + "/market2/" + b] = old
                    cells[prefix + "/fill/" + b] = new
                    if b == "all":
                        vec = [old[k] for k in lc.FIELDS]
                        refs[prefix] = {
                            "principal": p,
                            "original": vec,
                            "shift": [v * (p / q - 1) for v in vec],
                        }
    return (cells, refs) if inputs else daily(cells, refs)


def summarize(days, cal, targets, full):
    stats = {}
    for key, target in targets.items():
        groups = stats[key] = {}
        for period in ("all", "first154", "last154"):
            sample = [d for d in days if period == "all" or cal[d]["period"] == period]
            for board in lc.BOARDS:
                for kind in ("shift", "added", "equal"):
                    label = f"{period}/{board}/{kind}"
                    fields = groups[label] = {}
                    for k in (*lc.FIELDS, "principal"):
                        fields[k] = lc.stats(
                            (days[d]["cost"][key]["boards"][board][kind][k], d)
                            for d in sample
                        )
                    if full and kind == "equal" and (period == "all" or board == "all"):
                        cb.agree(
                            fields["net"]["mean"],
                            target[period if board == "all" else board],
                        )
    lag = {}
    for key in sorted({k for row in days.values() for k in row["lag"]}):
        rows = {d: t["lag"][key] for d, t in days.items() if key in t["lag"]}
        lag[key] = {
            "eligible": False,
            "attempts": len(rows),
            "unpaired": sum("principal" not in r for r in rows.values()),
            "missing_slots": sum(r["missing"] for r in rows.values()),
            "missing_outcome": sum(
                "principal" in r and r["net"] is None for r in rows.values()
            ),
            "observed": lc.stats(
                (r["net"], d) for d, r in rows.items() if r["net"] is not None
            ),
        }
    return {"cost": stats, "lag": lag, "account_net": None, "tradable": False}


def bind(root, pin):
    require(
        root == root.resolve()
        and re.fullmatch(r"/tmp/wangly-t0ia-model-w[0-9]+", str(root))
        and int(root.name.rsplit("w", 1)[1]) >= 31,
        "dedicated root",
    )
    bundle = inv.oof._load(root / "bundle.json", pin)
    reg = bundle["registration"]
    require(
        reg["version"] == lc.VERSION
        and reg["contracts"] == local.PINS
        and reg["shared_sha256"] == local.shared_pins()
        and reg["left_signature"] == local.LEFT
        and reg["lock"] == lc.net_rank.W29_LOCK
        and cb.git("rev-parse", "HEAD").decode().strip() == reg["revision"]
        and local.code_pins(reg["script_sha256"]) == reg["script_sha256"],
        "code identity",
    )
    return bundle


def checked_inputs(reg):
    base = inv.ROOT / "output"
    lock = inv.oof._load(base / "lock.json", reg["lock"])["data"]
    require(
        lock["version"] == inv.VERSION
        and sorted(lock["days"]) == reg["days"]
        and all(
            reg["calendar"][d]["plan_sha256"] == h for d, h in lock["days"].items()
        ),
        "plans",
    )
    parent = inv.oof._load(
        inv.f.PARENT / "receipts/model-w19-receipt.json", reg["upstream_sha256"]["19"]
    )
    require(
        parent["revision"] == reg["revisions"]["19"]
        and sorted(parent["daily"]) == sorted(reg["calendar"]),
        "W19",
    )
    inventory = inv.oof._load(
        inv.f.PARENT / "footers.json", parent["artifacts"]["footers.json"]
    )
    objects = {d: inv.e.quote_object(d, inventory) for d in reg["days"]}
    require(fingerprint(objects) == inv.OBJECTS, "W23 objects")
    return parent["daily"], objects


def previous_costs(day, cal, objects, source):
    prior = cal[day]["prior"]
    require(prior in objects and prior < day, "adjacency")
    quoted, flags = inv.w.cache(prior, objects[prior], source[prior]["keys_sha256"])
    return lc.lagged(day, cal, prior, quoted, flags)


def read_orders(root, summary_sha, day):
    """For an authorized host-only consumer. No outcome data returned."""
    require(
        re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", day)
        and "2024-07-01" <= day <= "2025-09-30",
        "day",
    )
    record = inv.oof._load(root / "host/full.json", summary_sha)
    require(day in record["intents"], "unavailable")
    data = inv.oof._load(root / "host/intent" / (day + ".json"), record["intents"][day])
    require(data["day"] == day and data["bundle"] == record["bundle"], "intent")
    return data["orders"]


def run(root, pin, mode, admit=None):
    data = bind(root, pin)
    reg = data["registration"]
    cal = lc.calendar(reg["calendar"], set(reg["days"]))
    out = root / "host"
    require(out.resolve() == out, "output root")
    full = mode != "gate"
    if full:
        require(bool(admit), "admission")
        gate = inv.oof._load(out / "gate.json", admit)
        require(
            gate["bundle"] == pin
            and gate["days"] == reg["gate"]
            and gate["repeatable"],
            "gate",
        )
    dates = reg["days"] if full else reg["gate"]
    verify = mode == "verify"
    if verify:
        require((out / "full.json").is_file(), "full output")
    else:
        source, objects = checked_inputs(reg)
    base = inv.ROOT / "output"
    results, intents, days = {}, {}, {}
    for day in dates:
        name = day + ".json"
        record = reg["calendar"][day]
        intent = out / "intent" / name
        result = out / "day" / name
        require(intent.resolve() == intent and result.resolve() == result, "path")
        checkpoint = out / "checkpoints" / name
        require(checkpoint.resolve() == checkpoint, "checkpoint path")
        if verify or (full and checkpoint.exists()):
            record_day = inv.oof._load(checkpoint)
            require(
                record_day["day"] == day and record_day["bundle"] == pin, "checkpoint"
            )
            intents[day] = record_day["intent"]
            results[day] = record_day["result"]
            pending = inv.oof._load(intent, intents[day])
            days[day] = inv.oof._load(result, results[day])
            require(
                pending["day"] == days[day]["day"] == day
                and pending["bundle"] == days[day]["bundle"] == pin
                and days[day]["intent"] == intents[day],
                "day binding",
            )
            if day in reg["gate"]:
                require(
                    results[day] == gate["results"][day]
                    and intents[day] == gate["intents"][day],
                    "gate mismatch",
                )
            continue
        plan = inv.oof._load(base / "plans" / name, record["plan_sha256"])["data"]
        require(
            plan["date"] == day
            and plan["prior"] == record["prior"]
            and plan["axis_sha256"] == source[day]["keys_sha256"],
            "plan axis",
        )
        frozen = None
        gap = "no_prior_archive"
        if cal[day]["lag"]:
            try:
                costs = previous_costs(day, cal, objects, source)
                frame, _, _ = inv.f.scores(day, source[day])
                frozen = lc.freeze(plan, frame.to_dict(), costs)
                gap = None
            except FileNotFoundError:
                gap = "missing_prior_or_scores"
        intents[day] = cb.immutable(
            intent, {"bundle": pin, "day": day, "orders": frozen}
        )
        # All orders are immutable before this day's prices or retained results are opened.
        signed = inv.oof._load(base / "days" / name, record["result_sha256"])["data"]
        require(
            signed["date"] == day and signed["plan"] == record["plan_sha256"], "result"
        )
        cost = daily(signed["cells"], data["reference"][day])
        lag = {}
        if frozen:
            try:
                lag = lc.price(
                    frozen, *inv.w.cache(day, objects[day], plan["axis_sha256"])
                )
            except FileNotFoundError:
                gap = "missing_outcome"
        row = days[day] = {
            "day": day,
            "bundle": pin,
            "intent": intents[day],
            "cost": cost,
            "lag": lag,
            "lag_gap": gap,
        }
        results[day] = cb.immutable(result, row)
        require(inv.oof._load(result, results[day]) == row, "round trip")
        cb.immutable(
            checkpoint,
            {"day": day, "bundle": pin, "intent": intents[day], "result": results[day]},
        )
        if full and day in reg["gate"]:
            require(
                results[day] == gate["results"][day]
                and intents[day] == gate["intents"][day],
                "gate mismatch",
            )
    result = {
        "bundle": pin,
        "days": dates,
        "intents": intents,
        "results": results,
        "repeatable": True,
        "gaps": {d: v["lag_gap"] for d, v in days.items() if v["lag_gap"]},
        "summary": summarize(days, cal, data["targets"], full),
    }
    return cb.immutable(out / ("full.json" if full else "gate.json"), result, verify)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("mode", choices=("gate", "full", "verify"))
    cli.add_argument("--root", required=True, type=Path)
    cli.add_argument("--bundle-sha", required=True)
    cli.add_argument("--admit-sha")
    args = cli.parse_args()
    try:
        require(args.mode == "gate" or bool(args.admit_sha), "gate pin")
        sha = run(args.root, args.bundle_sha, args.mode, args.admit_sha)
    except Exception:  # noqa: BLE001 - no security-level diagnostics
        print('{"status":"blocked"}')
        sys.exit(1)
    print(json.dumps({"mode": args.mode, "sha256": sha}))
