"""Synthetic four-day extension with a changed tail and later state divergence."""

import argparse
import json
from pathlib import Path

from research.t0_index_alpha.ledger import run

from .. import active
from .. import score_accounts as sa
from .. import score_gate as sg
from ..agreement_feed import DAYS
from .compare import compare


def scenario(doc):
    if doc["date"] == DAYS[0]:
        doc["rows"][2]["scores"]["T"] = 2.0
    elif doc["date"] == DAYS[1]:
        doc["rows"][1]["scores"]["D"] = 2.0


def check(root, engine):
    inputs = sg.fixture(root / "inputs", mutate=scenario, final_price=1050)
    primary = root / "accounts"
    original, _ = sa.paired(inputs, primary, engine, injected=sg.READERS)
    pin = run.digest(original)
    start = engine.requests
    out = root / "extension"
    receipt, days = compare(inputs, primary, pin, out, engine, injected=sg.READERS)
    calls = engine.requests - start
    second, replayed = compare(inputs, primary, pin, out, engine, injected=sg.READERS)
    if (
        receipt != second
        or replayed
        or engine.requests - start != calls
        or not receipt["days"][0]["head"]["identical_tickets"]
        or not receipt["days"][1]["head"]["differences"]
    ):
        raise ArithmeticError("extension verification")
    result = {
        "synthetic": True,
        "trading_eligible": False,
        "research_only": True,
        "primary": pin,
        "extension": run.digest(receipt),
        "computed": days,
        "native_calls": calls,
        "reentry_calls": 0,
        "totals": receipt["totals"],
    }
    run.publish(root / "gate.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    with active.worker() as worker:
        print(json.dumps(check(parser.parse_args().root, worker)))
