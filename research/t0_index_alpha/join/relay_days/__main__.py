"""Guarded gate and full reduction, with separate reusable per-day checkpoints."""

import argparse
import subprocess
from collections import Counter
from pathlib import Path
from time import perf_counter

from research.t0_index_alpha import capacity
from research.t0_index_alpha.ledger import events, run

from ..reconcile import read, require
from ..relay_check.__main__ import PINS, checkpoint
from . import demand, sealed, weights

ROOT = Path("/tmp/wenjie-t0ia-join-w16")
OUTPUT = ROOT / "results"
SEALS = {
    "controller": "7657e651e207972dec94b8d053efd890fa5f4b93ba9bb643dea2d9fbcea83578",
    "join": "d4fb12b5400062f283a969a43e93ef2eebb339b1ea27e38e44a8e3f3ef42d8f0",
    "exec": "87cef2bf6d53c28f246c861b45a6e663eae2f0efb457517f40fcefe9e4ac0dee",
    "capacity": "5f969743705009c76d0b03baad1148598dcfa2297ffd0a5c1b7ac57d510b49d8",
    "model": "bc2b73c2bf557e83a2ddd889ed42e1ca5f866e266a121083451527ce64158536",
}


def identity():
    revisions = {}
    for name, module in (("code", demand), ("capacity", capacity), ("ledger", events)):
        repo = (ROOT if name == "code" else sealed.W15) / name
        require(Path(module.__file__).resolve().is_relative_to(repo), "module")

        def git(*args, r=repo):
            return subprocess.check_output(
                ["git", "-C", str(r), *args], text=True
            ).strip()

        revision = git("rev-parse", "HEAD")
        require(
            not git("status", "--porcelain")
            and (name == "code" or revision == PINS[name]),
            "versions",
        )
        revisions[name] = revision
    return {
        "revisions": revisions,
        "seals": SEALS,
        "calendar": weights.CALENDAR,
        "original": sealed.SUMMARY,
        "gate": sealed.GATE,
        "budget_fen": demand.BUDGET,
        "weights": run.digest([weights.RANGES, weights.SDK, weights.COUNTS]),
        "mode": "nominal_only",
    }


def summarize(days):
    result = {}
    for name in ("morning", "pre_lunch", "afternoon"):
        signals = Counter()
        sources = {}
        days_with_prior = 0
        for day, item in days.items():
            period = item["periods"][name]
            s = period["signals"]
            signals.update(s)
            signals["zero_signal_days"] += s["stock_days"] == 0
            days_with_prior += any(
                a["base"] is not None for a in period["sources"].values()
            )
            for k, a in period["sources"].items():
                totals = sources.setdefault(
                    k,
                    {
                        "counts": Counter(),
                        "coverage": Counter(),
                        "base": Counter(),
                        "exhausted": Counter(),
                        "examples": {},
                    },
                )
                totals["coverage"].update(a["coverage"])
                tests = totals["counts"]
                if a["base"] is None:
                    tests["missing_days"] += 1
                    continue
                tests["covered_days"] += 1
                for tag in ("base", "exhausted"):
                    totals[tag].update(a[tag])
                b = a["base"]
                e = a["exhausted"]
                band = (
                    "over"
                    if b["required"] > demand.BUDGET
                    else "half_to_cap"
                    if b["required"] > demand.BUDGET // 2
                    else "low"
                    if b["required"]
                    else "zero_modelled"
                )
                markers = [band]
                if b["required"] > e["required"]:
                    markers.append("overlap_loss")
                if b["required"] > demand.BUDGET // 2 >= e["required"]:
                    markers.append("half_reversal")
                if b["required"] > demand.BUDGET >= e["required"]:
                    markers.append("cap_reversal")
                if b.get("need_sell"):
                    markers.append("sell_first")
                for marker in markers:
                    tests[marker] += 1
                    totals["examples"].setdefault(
                        marker, [day, b["required"], e["required"]]
                    )
        result[name] = {
            "signals": signals,
            "sources": sources,
            "union_days_only": days_with_prior,
        }
    return result


def reduce(pins, full, previous=None):
    t = perf_counter()
    tables, coverage = weights.archive()
    if full:
        require(coverage == previous["coverage"], "source availability changed")
    days = sealed.collect()
    inputs = perf_counter() - t
    history = previous["history"] if full else sealed.verify_history(days)
    folder = OUTPUT / "daily"
    folder.mkdir(exist_ok=True)
    results = {}
    start = perf_counter()
    for day, prior in weights.projection.PREV.items():
        key = str(day)
        if not full and key not in sealed.morning.feed.DAYS:
            continue
        context = {
            "pins": pins,
            "date": key,
            "previous": str(prior),
            "available": [k for k, v in tables.items() if str(prior) in v],
        }

        def compute(d=day, p=str(prior)):
            return demand.reduce_day(
                d, days[str(d)], {k: v.get(p) for k, v in tables.items()}
            )

        if full and key in sealed.morning.feed.DAYS:
            require((folder / (key + ".json")).exists(), "missing gate day")
        results[key] = checkpoint(folder / (key + ".json"), context, compute)
    require(len(results) == (308 if full else 4), "calendar count")
    if full:
        require(
            run.digest({k: results[k] for k in sealed.morning.feed.DAYS})
            == previous["days_sha"],
            "gate days",
        )
    return {
        "calendar_days": len(results),
        "days_sha": run.digest(results),
        "coverage": coverage,
        "history": history,
        "aggregate": summarize(results),
        "outside": sum(x["outside"] for x in results.values()),
        "resident_load_seconds": inputs,
        "reduction_seconds": perf_counter() - start,
        "verified_ready_days": 0,
        "trading_eligible": False,
        "confirmed_new_cash": None,
        "full_fills": None,
        "full_account_inventory": None,
        "profit": None,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("phase", choices=("gate", "all"))
    p.add_argument("--gate-sha")
    args = p.parse_args()
    pins = identity()
    OUTPUT.mkdir(exist_ok=True)
    gate = OUTPUT / "gate.json"
    if args.phase == "gate":
        checkpoint(gate, pins, lambda: reduce(pins, False))
        return
    require(args.gate_sha and len(args.gate_sha) == 64, "signed gate")
    old = read(gate, args.gate_sha)
    require(old["pins"] == pins, "changed input")
    checkpoint(
        OUTPUT / "summary.json",
        dict(pins, gate_sha=args.gate_sha),
        lambda: reduce(pins, True, old["result"]),
    )


if __name__ == "__main__":
    main()
