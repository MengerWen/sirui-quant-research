"""Synthetic partial executions and sparse books through the active account callback."""

import argparse
import json
from dataclasses import replace
from pathlib import Path

from research.t0_index_alpha.ledger import account, events, run
from research.t0_index_alpha.ledger.__main__ import order

from . import __main__ as sim
from . import active
from . import native_gate as gate
from .session import AccountDay

ACK = events.LAG + events.relay.DEFAULT_ACK_LAG_NS
CODE = sim.B


def partial(engine, side, defer):
    def feed(*key):
        ask = 1000 if side == "buy" else 1001
        entry = gate.book(key, sim.OPEN, ask=ask, bid=ask - 1, first=150)
        yield replace(entry, asks=entry.asks[:3], bids=entry.bids[:3])
        yield gate.book(key, sim.EXIT)

    item = order("partial", side, code=CODE, qty=200)
    source = replace(gate.session(engine, gate.D0, [], feed), flatten=())
    day = AccountDay(
        account.initial(gate.SEED), source, source.new_executor(), "CSI2000"
    )
    if day.send(item):
        raise ValueError("unexpected entry rejection")
    day.close(sim.OPEN + ACK - 1, source.quotes[sim.OPEN])
    if day.queue.view(CODE, item.leg_id)["closable"] or len(day.pending) != 1:
        raise ValueError("unconfirmed entry used")
    day.advance(sim.OPEN + ACK)
    opened = day.queue.view(CODE, item.leg_id)
    if opened["closable"] != 150 or opened["opening"]:
        raise ValueError("partial entry")
    if not defer:
        day.close(sim.EXIT, source.quotes[sim.EXIT])
    first = day.run({})
    source = gate.session(engine, gate.D1, [], feed)
    second = AccountDay(first["state"], source, source.new_executor(), "CSI2000").run(
        {}
    )
    for result in (first, second):
        gate.check(result)
    exit_day = second if defer else first
    exit_order = exit_day["orders"][-1]
    final = second["state"]["legs"][item.leg_id]
    if (
        exit_order["kind"] != ("repair" if defer else "close")
        or exit_order["confirmed_qty"] != exit_order["qty"]
        or exit_order["qty"] != 100
        or final["remaining_shares"] != 50
        or any(
            abs(actual - expected) > 1e-7
            for actual, expected in (
                (opened["reserve"], 1650.1485 if side == "sell" else 0),
                (final["reserved_cash_rmb"], 550.0495 if side == "sell" else 0),
            )
        )
        or not any(
            x["reject"] == "lot" and x["residual_shares"] == 50
            for x in exit_day["intents"]
        )
    ):
        raise ArithmeticError("partial exit or reserve")
    return {"opened": opened, "first": first, "second": second}


def future(engine):
    i = order("early", "buy", code=CODE, qty=200)
    later = sim.OPEN + 3600 * sim.S

    def replay(tail):
        def load(*key):
            yield gate.book(key, sim.OPEN)
            if tail is not None:
                frame = gate.book(key, later)
                yield replace(frame, asks=(*frame.asks[:9], tail))

        executor = engine.day(gate.D0, load)()
        return executor(i), executor

    original, _ = replay(None)
    empty, _ = replay((0, 0))
    invalid, executor = replay((1009, 0))
    if not (original == empty == invalid and sum(p.qty for p in original.fills) == 200):
        raise ArithmeticError("future input affected an earlier execution")
    try:
        executor(order("late", "buy", code=CODE, qty=200, ts=later))
    except active.InvalidDepth:
        return {
            "early_shares": 200,
            "late_empty_identical": True,
            "late_invalid_identical": True,
            "selected_invalid_rejected": True,
        }
    raise ValueError("invalid depth accepted")


def probe(root, engine):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    cases = {}
    for side in ("buy", "sell"):
        for defer in (False, True):
            case = side + ("_repair" if defer else "_close")
            result = partial(engine, side, defer)
            run.publish(root / (case + ".json"), result)
            cases[case] = {
                "sha256": run.digest(result),
                "initial_reserve": result["opened"]["reserve"],
                "final_reserve": result["second"]["metrics"]["reserve"],
                "residual": result["second"]["state"]["legs"]["a"]["remaining_shares"],
                "max_error": max(
                    result[d]["metrics"]["max_error"] for d in ("first", "second")
                ),
            }
    receipt = {
        "synthetic": True,
        "source": gate.revision(),
        "binary": engine.binary_sha256,
        "cases": cases,
        "future": future(engine),
    }
    run.publish(root / "receipt.json", receipt)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    with active.worker() as w:
        print(json.dumps(probe(parser.parse_args().root, w)))
