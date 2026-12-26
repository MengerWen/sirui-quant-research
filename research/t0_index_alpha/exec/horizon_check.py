"""Freeze the protocol before verifying existing anonymous receipts. Offline only."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

from . import horizons as hz
from .close_audit import load, publish
from .relay_evidence import publish as publish_once
from .seal import digest, require

SIGNATURE = "bf5cfe8c8ddb3d632fc0381d28cfc1bc0f03c1f1b8630c6814843f79329f2bbc"
CALENDAR = "129ea9b7588bf3cd48d049655cad98b529903941df38d1ea0b99ea0e72efad94"
AUX = "c839369cfd282b2b64341660a74674905e524eefdac771a5328b9c999237cc22"
HERE = Path(__file__).resolve().parent


def plan(task):
    issue = json.loads((task / "successor21.json").read_bytes())
    (job,) = [j for j in issue["shift_left"] if j["key"] == "exec" and j["revision"] == "w22"]
    c = job["contract"]
    raw = json.dumps(
        {k: c[k] for k in ("inputs", "deps", "sample", "method", "access")},
        ensure_ascii=False,
        sort_keys=True,
    ).encode()
    require(sha256(raw).hexdigest() == job["signature"] == SIGNATURE, "contract")
    require(
        digest(task / "wave_spec.json")
        == "d3d4ef5ff5d241420b4d50ca8ca1c59c0af75dc5996a1bd229aef04ff1aa441d",
        "spec",
    )
    src = task.parent / "d5-dev-ledger-confluence-20261206" / "calendar.txt"
    dates = src.read_bytes()
    require(sha256(dates).hexdigest() == CALENDAR, "calendar")
    days = dates.decode().splitlines()
    require(
        len(days) == 308
        and days == sorted(set(days))
        and (days[0], days[-1]) == ("2024-07-01", "2025-09-30"),
        "development",
    )
    files = [
        HERE / n
        for n in (
            "HORIZONS.md",
            "horizons.py",
            "horizon_check.py",
            "source.py",
            "gate.py",
            "seal.py",
            "close_audit.py",
            "relay_evidence.py",
        )
    ]
    files += [HERE.parents[1] / "t0_track_b" / f"panel_v{v}_schema.py" for v in (2, 3, 4)]
    return {
        "signature": SIGNATURE,
        "contract": c,
        "receipts": c["inputs"] | c["deps"] | {"exec-w15": AUX},
        "calendar": CALENDAR,
        "days": days,
        "producer": hz.PRODUCER,
        "markets": ["XSHE", "XSHG"],
        "grid_ns": list(hz.GRID),
        "labels": list(hz.H),
        "reference_only": "5m",
        "buy_bp": 0.9,
        "sell_bp": 5.9,
        "notional_proxy": 100000,
        "code": {p.name: digest(p) for p in files},
        "shock": "external_only",
        "recovery": "same_session_grid_15m",
        "trial_increment": 0,
    }


def schedule():
    slots, counts = {}, {}
    for h in hz.H:
        stats = Counter()
        for t, d in zip(hz.schema.DECISION_CUTOFFS_HHMM_V2, hz.GRID, strict=True):
            end, minutes, lunch, cut = hz.timing(d, h)
            aliases = [k for k in hz.H if k != h and hz.timing(d, k)[0] == end]
            slots.setdefault(t, {})[h] = {
                "exit_ns": end,
                "trading_minutes": minutes,
                "across_lunch": lunch,
                "cut": cut,
                "aliases": aliases,
            }
            stats.update(
                slots=1, across_lunch=int(lunch), shortened=int(cut), shared_endpoint=int(bool(aliases))
            )
        counts[h] = dict(stats)
    return {
        "slots": slots,
        "counts": counts,
        "recovery_pairs": [
            t
            for t, d in zip(hz.schema.DECISION_CUTOFFS_HHMM_V2, hz.GRID, strict=True)
            if d + 15 * hz.M in hz.GRID
        ],
    }


def reconcile(task, spec, pin):
    verified, originals = {}, {}
    for name, sha in spec["receipts"].items():
        doc = verified[name] = load(task / (name + "-verified.json"), sha)
        originals[name] = load(Path(doc["source"]), doc.get("digest", doc.get("sha")))
    days = spec["days"]
    squeeze = [d for d in days if "2024-09-24" <= d <= "2024-10-15"]
    require(len(squeeze) == 11, "regime coverage")
    markets = {}
    old = originals["exec-w15"]
    require(old["calendar"]["sha256"] == CALENDAR, "axis")
    for market in spec["markets"]:
        catalog = verified["factor-w14"]["catalog"][market]
        p = old["markets"][market]
        m, x = p["physical"], p["collection"]
        v = verified["exec-w15"]["summary"][market]
        require(
            catalog["git_revision"] == hz.PRODUCER
            and m["column_days"] == v["fields"]
            and x["zero_next_dates"] == v["zero_next"]
            and x["r_null_dates"] == v["null_dates"]
            and m["date_verified"] == m["receipt_linked"] == 308,
            "panel",
        )
        markets[market] = {
            "physical": m,
            "collector_counts": x["counts"],
            "null_days": v["null_dates"],
            "zero_next": v["zero_next"],
            "stale_days": x["stale_dates"],
            "squeeze_partitions": 11,
            "squeeze_weight_verified": None,
            "squeeze_zero_next": sorted(set(squeeze) & set(v["zero_next"])),
        }
    prior = originals["exec-w21"]["result"]
    require(
        prior == verified["exec-w21"]["delta"]
        and prior["requested"] == prior["opened"] + prior["entry_unknown"] + prior["unfilled"]
        and prior["opened"]
        == prior["conditional_closed"] + prior["exit_unknown"] + prior["open_remaining_known"],
        "relay conservation",
    )
    model = {}
    for name, arm in originals["model-w26"]["summary"]["arms"].items():
        t, ref = arm["totals"], verified["model-w26"]["amounts"][name]
        q = [t[k] for k in ("submitted_shares", "entry_filled", "exit_filled", "pending_shares")]
        require(
            q == [ref[k] for k in ("submitted", "entered", "sold", "pending")]
            and q[1] == q[2] + q[3]
            and q[0] >= q[1]
            and t["entry_fee_1e7"] == t["entry_gross_fen"] * 9
            and t["exit_fee_1e7"] == t["exit_gross_fen"] * 59,
            "model quantities or fees",
        )
        model[name] = {
            "submitted": q[0],
            "entered": q[1],
            "closed": q[2],
            "pending": q[3],
            "entry_fee_1e7": t["entry_fee_1e7"],
            "exit_fee_1e7": t["exit_fee_1e7"],
        }
    flow = originals["factor-w14"]["w17_signed_flow_reconciled"]["afternoon/sell"]
    anchors = originals["exec-w18"]["summary"]
    require(
        flow == verified["factor-w14"]["flow"] and anchors == verified["exec-w18"]["summary"],
        "anchor or intent counts",
    )
    return {
        "plan": pin,
        "research_only": True,
        "formal_days": 0,
        "trading_eligible": False,
        "trial_increment": 0,
        "new_market_reads": 0,
        "grid": schedule(),
        "squeeze": squeeze,
        "markets": markets,
        "prior_separate_samples": {
            "afternoon_sell": flow,
            "relay": prior,
            "model": model,
            "anchors": {
                d: {k: row[k] for k in ("total", "causal", "paired", "strict_eligible")}
                for d, row in anchors["days"].items()
            },
        },
        "by_horizon_observations": None,
        "five_reference": None,
        "order_completion": None,
        "unclosed_value": None,
        "account_net": None,
        "passive_fill": None,
        "gaps": [
            "frozen daily intents",
            "independent E/R and completion",
            "exit ladders",
            "trade order cancel and queue evidence",
            "prior weights and settled inventory",
        ],
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["plan", "check"])
    p.add_argument("task", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--plan")
    p.add_argument("--receipt")
    args = p.parse_args()
    spec = plan(args.task)
    target = args.out / "plan.json"
    if args.action == "plan":
        args.out.mkdir(parents=True, exist_ok=True)
        print(publish_once(target, spec))
        return
    require(args.plan and load(target, args.plan) == spec, "changed plan")
    print(publish(args.out, reconcile(args.task, spec, args.plan), args.receipt))


if __name__ == "__main__":
    main()
