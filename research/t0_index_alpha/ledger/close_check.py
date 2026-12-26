"""Signed W28 summary, offline original-machine page plan and dated mark audit."""

import argparse
import json
import re
from pathlib import Path

from . import close_mark as cm
from . import run
from .reference import agree

SIGNATURE = "77277a98b2813214cea6de92842cf75c4491fe490650997396a89e8cbe2c1cb9"
PINS = {
    "model-w28": "77da38362f483d6d8af99924e18bc02d3fb1c47e3147c281d2d2f581111dce7b",
    "model-w27": "86b04f999093123efebc0e2ab759fd534dbf26eb328e391f786ba768a7da96b8",
    "capacity-w17": "dcfc0c0882484b39f701cd4be97c1685be7e9f1aec577f386694fc0352111350",
    "ledger-w8": "bfa13ab06bf9c28bc8744d6a766d0020cb6252624cb6913303a1280e7c62dbc0",
    "join-w18": "8f7ab6ae452d53062c7b755624e83927c77e657b9e6887ffc96f3839b89e1a3d",
}


def aggregate(task):
    job = json.loads((task / "successor27.json").read_bytes())
    left = next(x for x in job["shift_left"] if x["key"] == "ledger" and x["revision"] == "w9")
    fields = {k: left["contract"][k] for k in ("inputs", "deps", "sample", "method", "access")}
    cm.need(
        cm.sealed.digest(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode())
        == SIGNATURE
        == left["signature"]
    )
    cm.need(fields["inputs"] | fields["deps"] == PINS)
    docs = {k: cm.sealed.pinned(task / (k + "-verified.json"), pin) for k, pin in PINS.items()}
    w = docs["model-w28"]
    cm.need(
        w["manifest"] == cm.PIN
        and w["revision"] == cm.MODEL
        and docs["capacity-w17"]["revision"] == cm.CAPACITY
    )
    cm.need(not set(docs["capacity-w17"]["scope"]["reference_any"]).intersection(cm.DAYS))
    needs = w["missing"]
    cm.need(set(needs) == set(cm.DAYS) and [needs[d]["unique"] for d in cm.DAYS] == list(cm.COUNTS))
    cm.need(
        sum(r["arm_rows"] for r in needs.values())
        == sum(r["pending_keys"] for r in w["arms"].values())
        == 105
    )
    arms = {}
    for arm, t in w["arms"].items():
        old = docs["model-w27"]["amounts"][arm]
        cm.need(
            t["opened"] == t["closed"] + t["pending_keys"] and t["pending_shares"] == old["unclosed"]
        )
        agree(t["paired_net_yuan"], old["paired"])
        agree(t["pending_cost_yuan"], old["cost"])
        cash = t["paired_net_yuan"] - t["pending_cost_yuan"]
        agree(cash, -t["required_terminal_yuan"])
        arms[arm] = {**t, "cash_delta_yuan": cash, "terminal_yuan": None}
    return {
        "pins": PINS,
        "versions": {k: doc["revision"] for k, doc in docs.items()},
        "signature": SIGNATURE,
        "arms": arms,
        "needs": needs,
        "unique": sum(r["unique"] for r in needs.values()),
        "arm_rows": 105,
        "difference_keys": None,
        "difference_target": 55,
        "summary_sha256": w["summary_sha256"],
        "budget": cm.budget(60),
        "reusable_signed_close_days": 0,
    }


def original(root, day, prices, pin):
    cm.need((prices is None) == (pin is None) and (day or prices is None))
    report = {}
    for d in [day] if day else cm.DAYS:
        state = cm.freeze(root, cm.PIN, d)
        cm.need(len(state["keys"]) == cm.COUNTS[cm.DAYS.index(d)])
        packet = None
        if prices is not None:
            cm.need(prices.name == d + ".json" and re.fullmatch("[0-9a-f]{64}", pin))
            packet = cm.sealed.pinned(prices, pin)
        report[d] = cm.value(state, packet)
    result = {"daily": report, "cache_sha256": pin}
    if not day:
        n = sum(r["difference_keys"] for r in report.values())
        cm.need(sum(r["arm_rows"] for r in report.values()) == 105)
        result.update(
            unique=sum(r["unique"] for r in report.values()),
            difference_keys=n,
            matches_55=n == 55,
            arm_rows=105,
        )
    return result


def main():
    p = argparse.ArgumentParser()
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--task", type=Path)
    mode.add_argument("--daily", type=Path)
    p.add_argument("--day", choices=cm.DAYS)
    p.add_argument("--prices", type=Path)
    p.add_argument("--pin")
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    cm.need(not args.task or not any((args.day, args.prices, args.pin)))
    version = cm.verify_sources()
    result = aggregate(args.task) if args.task else original(args.daily, args.day, args.prices, args.pin)
    receipt = {
        "version": "w28.mark.1",
        "manifest": cm.PIN,
        "sources": version,
        "queries": 0,
        "source": {
            "database": "l1",
            "table": "daily_bar",
            "fields": cm.COLUMNS,
            "gateway_defaults_match": cm.l1_io.default_database() == "l1"
            and cm.l1_io.default_login_path() == "l2",
            "interval": "singleton",
            "source_review_required": True,
            "execution_authorized": False,
            "verified_raw_price_days": 0 if not args.prices else None,
        },
        "carry": False,
        "account_net": None,
        "liquidation_fee": None,
        "formal_days": 0,
        **result,
    }
    dest = args.output
    cm.need(dest.suffix == ".json" and not dest.is_symlink() and dest.parent == dest.parent.resolve())
    cm.need(not dest.is_relative_to(args.daily or args.task))
    cm.need(not dest.with_suffix(".tmp").is_symlink())
    if dest.exists():
        cm.need(dest.read_bytes() == run.encode({"body": receipt, "sha256": run.digest(receipt)}))
    else:
        run.publish(dest, receipt)
    print(run.digest(receipt))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, OSError, LookupError, ArithmeticError, AttributeError, StopIteration):
        raise SystemExit(
            "W28 offline validation failed. Check pins, inputs and output identity."
        ) from None
