"""Two separate guarded phases with immutable, private, restartable checkpoints."""

import argparse
import gc
import subprocess
from datetime import date
from pathlib import Path
from time import perf_counter

from research.t0_index_alpha import capacity
from research.t0_index_alpha.ledger import events, run

from ..reconcile import read, require
from . import morning, source
from .demand import candidates, compare, first

ROOT = Path("/tmp/wenjie-t0ia-join-w15")
PINS = {
    "ledger": "60559528348eac4616c9d89c1d15ef3dfa596e02",
    "capacity": "55b8ce2739e333fd2820f07877f98047f14b30f0",
}


def identity():
    hashes = {}
    for name, module in (("code", morning), ("ledger", events), ("capacity", capacity)):
        tree = ROOT / name
        require(Path(module.__file__).resolve().is_relative_to(tree), "import location")

        def git(*args, repo=tree):
            return subprocess.check_output(
                ["git", "-C", str(repo), *args], text=True
            ).strip()

        hashes[name] = git("rev-parse", "HEAD")
        require(
            not git("status", "--porcelain")
            and (name == "code" or hashes[name] == PINS[name]),
            "source revision",
        )
    return {
        "revisions": hashes,
        "daily": morning.DAILY,
        "initial": morning.INITIAL,
        "signals": {k: list(v) for k, v in source.PINS.items()},
        "producer": source.PRODUCER,
        "exec_w20": "d2c36c79e9fa4c1e9fe2ab3d70d9f1a0ff0837e31bc3eb6a8cda0eeca43936a5",
        "decision_6": "7657e651e207972dec94b8d053efd890fa5f4b93ba9bb643dea2d9fbcea83578",
    }


def checkpoint(path, pins, compute):
    if not path.exists():
        start = perf_counter()
        result = compute()
        run.publish(
            path, {"pins": pins, "result": result, "seconds": perf_counter() - start}
        )
    body = read(path)
    require(body["pins"] == pins, "checkpoint identity")
    return body["result"]


def evaluate(days):
    by_day = {d: [] for d in morning.feed.DAYS}
    for m in source.PINS:
        source.collect(m, by_day)
        gc.collect()
    out = {}
    for key, ideas in by_day.items():
        signals, early, info = first(ideas)
        doc = morning.valuation.load_reference(
            morning.ROOT, date.fromisoformat(key), days[key]["reference"]
        )
        refs = morning.feed.by_code(doc["rows"])
        accounts = out[key] = {"first": info}
        for name in morning.NAMES:
            account = days[key][name]
            rows, static = candidates(key, signals, early, account, refs)
            st = account["stats"]
            for mode in ("before", "after"):
                static[mode + "_gap"] = (
                    min(st["cap_fen"] / 100, st[mode]) - static["fund"]
                )
            accounts[name] = {
                "morning": st,
                "order_sha": account["order_sha"],
                "state_sha": account["state_sha"],
                "replayed_state_sha": account["replayed_state_sha"],
                "static": static,
                "tests": {
                    test: compare(
                        [x[:3] for x in rows if x[3] or not quote],
                        account,
                        daily,
                        quote,
                    )
                    for test, daily, quote in (
                        ("round", False, False),
                        ("day", True, False),
                        ("quote_round", False, True),
                        ("quote_day", True, True),
                    )
                },
            }
    return {
        "days": out,
        "scope": "signed historical simulation and conditional demand only",
        "trading_eligible": False,
        "strict": {
            "unproven_exit_keys": 181,
            "close_receipts": None,
            "free": None,
            "shares": None,
            "additional_orders": None,
            "depth": None,
            "fills": None,
            "net": None,
        },
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("phase", choices=["gate", "check"])
    p.add_argument("--gate-sha")
    args = p.parse_args()
    pins = identity()
    gate = ROOT / "gate.json"
    if args.phase == "gate":
        checkpoint(gate, pins, morning.verify)
        return
    require(args.gate_sha and len(args.gate_sha) == 64, "external gate digest")
    data = read(gate, args.gate_sha)
    require(data["pins"] == pins, "stale gate")
    checkpoint(
        ROOT / "summary.json",
        dict(pins, gate_sha=args.gate_sha),
        lambda: evaluate(data["result"]),
    )


if __name__ == "__main__":
    main()
