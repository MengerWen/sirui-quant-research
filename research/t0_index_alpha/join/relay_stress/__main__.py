"""Authenticated four-day gate, then a calendar reduction on the same inputs."""

import argparse
import subprocess
from pathlib import Path
from time import perf_counter

from research.t0_index_alpha import capacity
from research.t0_index_alpha.ledger import events, run

from ..reconcile import read, require
from ..relay_check.__main__ import PINS, checkpoint
from ..relay_days import __main__ as previous
from ..relay_days import demand, sealed, weights
from .audit import analyze, bundle_flow, summarize
from .pressure import ACK, BOUNDARY

ROOT = Path("/tmp/wenjie-t0ia-join-w17")
OUTPUT = ROOT / "results"
SEALS = {
    "verified": "b928c55905b9d50afb3ed5ab0f5d3f3dceecda9d78f89b00f25c4ea6552ed9bb",
    "gate2.guard.json": "f05607f62d3d51b8bd593e8a37b620092e81378069df165869e95d3659b376da",
    "gate.json": "f6dde4e69110819dd6e78aec123df754003b1e1f11690a03644a915daf4b370e",
    "summary.json": "6f58e22bebf7ccdc9c8028be7e0dce48e9de6eb3343eea49bb766ad1599b6e05",
    "audit.json": "64438796dcd3065b41bbcf80f60dbee18cf5b8f6d74870118cc69145ff5449ba",
}
GATE_DAYS = sealed.morning.feed.DAYS


def identity():
    revisions = {}
    for name, module in (("code", sealed), ("capacity", capacity), ("ledger", events)):
        repo = (ROOT if name == "code" else sealed.W15) / name
        require(Path(module.__file__).resolve().is_relative_to(repo), "module")

        def git(*args, root=repo):
            return subprocess.check_output(
                ["git", "-C", str(root), *args], text=True
            ).strip()

        rev = git("rev-parse", "HEAD")
        require(
            not git("status", "--porcelain") and (name == "code" or rev == PINS[name]),
            "version",
        )
        revisions[name] = rev
    require(ACK == 50_000_000 and events.LAG == 3_000_000_000, "timing")
    return {
        "revisions": revisions,
        "seals": SEALS,
        "controller": previous.SEALS,
        "calendar": weights.CALENDAR,
        "cash_fen": demand.BUDGET,
        "notional_yuan": demand.NOTIONAL,
        "ack_ns": ACK,
        "boundaries": list(BOUNDARY),
        "mode": "matched_prefix_external_release",
        "producer": sealed.source.PRODUCER,
        "weight_pins": run.digest([weights.RANGES, weights.SDK, weights.COUNTS]),
    }


def history():
    read(previous.ROOT / "gate2.guard.json", SEALS["gate2.guard.json"])
    read(previous.OUTPUT / "audit.json", SEALS["audit.json"])
    gate = read(previous.OUTPUT / "gate.json", SEALS["gate.json"])
    summary = read(previous.OUTPUT / "summary.json", SEALS["summary.json"])
    require(
        summary["pins"] == dict(gate["pins"], gate_sha=SEALS["gate.json"])
        and gate["pins"]["calendar"] == weights.CALENDAR
        and gate["pins"]["seals"] == previous.SEALS
        and gate["pins"]["original"] == sealed.SUMMARY,
        "preceding version",
    )
    old = {}
    for d, p in weights.projection.PREV.items():
        key = str(d)
        day = read(previous.OUTPUT / "daily" / f"{key}.json")
        pins = day["pins"]
        require(
            pins["pins"] == gate["pins"]
            and pins["date"] == key
            and pins["previous"] == str(p),
            "preceding day",
        )
        old[key] = day["result"]
    require(
        len(old) == 308
        and run.digest(old) == summary["result"]["days_sha"]
        and run.digest({k: old[k] for k in GATE_DAYS}) == gate["result"]["days_sha"],
        "original chain",
    )
    return old, summary["result"]


def reduce(pins, gate=None):
    t = perf_counter()
    old, signed = history()
    tables, coverage = weights.archive()
    require(coverage == signed["coverage"], "weight vintages")
    bundles = {}

    def inspect(market, doc):
        bundles[market] = bundle_flow(market, doc)

    days = sealed.collect(inspect)
    anchor = sealed.verify_history(days) if gate is None else gate["history"]
    require(run.digest(anchor) == run.digest(signed["history"]), "original cash")
    if gate is not None:
        require(run.digest(bundles) == run.digest(gate["bundles"]), "population change")
    folder = OUTPUT / "daily"
    folder.mkdir(exist_ok=True)
    results = {}
    start = perf_counter()
    for d, p in weights.projection.PREV.items():
        key = str(d)
        if gate is None and key not in GATE_DAYS:
            continue
        path = folder / f"{key}.json"
        if gate is not None and key in GATE_DAYS:
            require(path.exists(), "missing gate day")
        context = {
            "pins": pins,
            "date": key,
            "prior": str(p),
            "original_sha": run.digest(old[key]),
        }

        def compute(day=d, prior=str(p), date=key):
            return analyze(
                day, days[date], {k: v.get(prior) for k, v in tables.items()}, old[date]
            )

        results[key] = checkpoint(path, context, compute)
    require(len(results) == (4 if gate is None else 308), "calendar")
    if gate is not None:
        require(
            run.digest({k: results[k] for k in GATE_DAYS}) == gate["days_sha"],
            "reused days",
        )
    return {
        "days_sha": run.digest(results),
        "original_days_sha": signed["days_sha"],
        "history": anchor,
        "coverage": coverage,
        "bundles": bundles,
        "aggregate": summarize(results, bundles if gate is not None else None),
        "source_seconds": start - t,
        "reduce_seconds": perf_counter() - start,
        "trading_eligible": False,
        "preplanned_exits": None,
        "new_fills": None,
        "confirmed_proceeds": None,
        "profit": None,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["gate", "all"])
    parser.add_argument("--gate-sha")
    args = parser.parse_args()
    pins = identity()
    OUTPUT.mkdir(exist_ok=True)
    gate = OUTPUT / "gate.json"
    if args.phase == "gate":
        checkpoint(gate, pins, lambda: reduce(pins))
        return
    require(args.gate_sha and len(args.gate_sha) == 64, "gate seal")
    receipt = read(gate, args.gate_sha)
    require(receipt["pins"] == pins, "different revision")
    checkpoint(
        OUTPUT / "summary.json",
        dict(pins, gate_sha=args.gate_sha),
        lambda: reduce(pins, receipt["result"]),
    )


if __name__ == "__main__":
    main()
