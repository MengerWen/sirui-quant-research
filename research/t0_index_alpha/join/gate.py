"""Synthetic selector-to-settlement check. The tape contains no observed trades."""

import argparse
import hashlib
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.factor import adapter
from research.t0_index_alpha.ledger import account, events, run
from research.t0_index_alpha.model import comparison as model
from research.t0_index_alpha.model.smoke import _hash, sample

from . import ARMS, Quote, Session, paired, prepare_fold, prints
from .__main__ import DAYS, EXIT, OPEN, SyntheticTape
from .selector import HeadFirst, allocate, rank
from .session import AccountDay, freeze
from .window import Snapshot, Window, depth_frame

CODES = tuple(f"{i:06}" for i in range(1, 101))
STOCKS = tuple(("XSHE", c) for c in CODES)
SOURCE = run.digest("synthetic.depth-flow")
IDS = {s: j for j, s in enumerate(STOCKS)}


def panel():
    parts = []
    for side in ("buy", "sell"):
        days, f = sample(side=side)
        prior = f.loc[f.date < DAYS[0]]
        live = f.loc[f.date == DAYS[0]]
        live = pd.concat([live] * 10, ignore_index=True).assign(code=CODES)
        parts.extend((prior, live))
    sample_frame = pd.concat(parts, ignore_index=True)
    pred, meta = model.compare_fold(
        days, 0, sample_frame, ["x_flow", "x_depth"], source_sha256=_hash(sample_frame)
    )
    keys = pred.loc[
        (pred.model_id == "T_absolute_bp") & (pred.side == "buy"),
        model.KEY + model.CLOCK + ["fold", "test_start"],
    ]
    verified = pd.concat(
        [
            keys.assign(
                model_id=a,
                score=np.arange(100, dtype=float) * sign,
                source_sha256=_hash(keys),
                mature_max=days[116],
            )
            for a, sign in (("D", -1), ("B", 1))
        ],
        ignore_index=True,
    )
    return days, pred, meta, verified


def synthetic_window(code, positive):
    # The simulated feed publishes every three seconds, with variable transport
    # and processing delays. Its sequence bounds are independent of row filtering.
    scale = price(code) // 10
    bid_size, ask_size = (707, 297) if positive else (303, 495)
    bids = tuple(((999 - 2 * i) * scale, bid_size) for i in range(10))
    asks = tuple(((1001 + 2 * i) * scale, ask_size) for i in range(10))
    frames = []
    receipts = []
    volume = 100000
    turnover = volume * 1000 * scale
    for seq, delay_ms in enumerate((40, 70, 30, 55, 25, 60)):
        event = OPEN - 15_100_000_000 + seq * 3_000_000_000
        received = event + delay_ms * 1_000_000
        receipts.append((seq, received))
        available = received + (seq + 1) * 1_000_000
        if seq:
            quantity = 10000 + 100 * seq
            volume += quantity
            turnover += quantity * (asks if positive else bids)[0][0]
        frames.append(
            Snapshot(
                seq,
                event,
                received,
                available,
                turnover,
                volume,
                bids,
                asks,
                adapter.abi.FLAG_BOOK_VALID,
            )
        )
    return Window(
        DAYS[0], "XSHE", code, OPEN, "open", 2, tuple(receipts), OPEN, tuple(frames)
    )


def flow():
    return depth_frame(synthetic_window(c, j % 2 == 0) for j, c in enumerate(CODES))


def single_frame():
    plus = np.arange(100) % 2 == 0
    df = pd.DataFrame(
        {
            "date": DAYS[0],
            "code": CODES,
            "decision_at_ns": OPEN,
            "slot_id": 1,
            "trigger_kind": 0,
            "market_board": 2,
            "state_flags": 1,
            "pre_bid1": 9.0,
            "pre_ask1": 9.01,
            "pre_d10_bid_rmb": np.where(plus, 300.0, 100.0),
            "pre_d10_ask_rmb": np.where(plus, 100.0, 300.0),
            "snap_flow_signed_15s": np.where(plus, 0.4, -0.25),
            "max_feature_available_at_ns": OPEN - 1,
            "max_l2_available_at_ns": OPEN - 1,
            "valid_mask": 0,
        }
    )
    df[adapter.PARENT] = np.nan
    proof = pd.DataFrame(
        {
            "code": CODES,
            "decision_ns": OPEN,
            "trigger": 0,
            "pre_event_ns": OPEN - 2,
            "source_received_ns": OPEN - 1,
            "pre_ask_cents": 901,
            "pre_bid_cents": 900,
        }
    )
    return adapter.candidates(
        pa.Table.from_pandas(df[adapter.SNAP]),
        pa.Table.from_pandas(df[adapter.L2]),
        DAYS[0],
        "XSHE",
        proof,
    )


def prepare(parts, frame):
    days, pred, meta, proof = parts
    return prepare_fold(
        days, 0, pred, meta, verified=proof, depth_flow=frame, depth_sha256=_hash(frame)
    )


def price(c):
    return 50 if c == CODES[3] else 10


def seed():
    held = {c: 5000 for c in CODES}
    held[CODES[0]] = 100
    held["000101"] = (97000000 - sum(n * price(c) for c, n in held.items())) // 10
    return account.Seed(3e6, held, {c: price(c) for c in held})


def load(d, items):
    dt = date.fromisoformat(d)
    start = (dt, OPEN - 100)
    weights = tuple((s, (i + 1) * 100000) for i, s in enumerate(STOCKS))
    rest = (("XSHE", "000101"), cap.PPB - sum(w for _, w in weights))
    release = cap.Release(
        "CSI2000", start, start, start, dt, SOURCE, (*STOCKS, rest[0]), (*weights, rest)
    )
    marks = seed().marks
    day = account.Day(d, marks, {c: 0.8 * p for c, p in marks.items()}, marks)
    quotes = {
        ns: {
            ("XSHE", c): Quote(
                p * 100,
                ns - 2,
                ns - 1,
                True,
                SOURCE,
                p * 100,
                p * 80,
                100000000,
                100000000,
            )
            for c, p in marks.items()
        }
        for ns in (OPEN, EXIT)
    }
    tape = []
    for c in CODES:
        for side in ("buy", "sell"):
            for ns in (OPEN, EXIT):
                t = ns + events.LAG
                levels = (
                    (
                        price(c) * 100 - (1 if side == "sell" else 0),
                        3000 if d == DAYS[0] and ns == EXIT else 5000,
                    ),
                )
                if ns == OPEN and d == DAYS[0] and c == CODES[2]:
                    levels = ()
                tape.append(cap.Book(dt, ("XSHE", c), side, t - 1, t, levels, False))
    return Session(
        day,
        items,
        quotes,
        (release,),
        lambda: SyntheticTape(tape),
        (EXIT,) if d == DAYS[0] else (OPEN,),
        stock_ids=IDS,
    )


def reference(items, refill=True, free=7000000):
    s = load(DAYS[0], items)
    selected = rank(HeadFirst(refill), [x for x in items if x.arm == "D"], IDS)
    qty, audit, budget = allocate(
        selected,
        s.day,
        OPEN,
        s.quotes[OPEN],
        "CSI2000",
        s.releases,
        {stock: seed().shares[stock[1]] for stock in STOCKS},
        free,
        10**10,
        90,
        590,
        set(),
        set(),
    )
    return [n for _, n in qty[:5]], audit, budget


def probe(root):
    root = Path(root)
    parts = panel()
    single = single_frame()
    session = load(DAYS[0], prepare(parts, single)[DAYS[0]])
    negative = AccountDay(
        account.initial(seed()), session, session.new_executor(), "CSI2000"
    ).run(freeze(session, HeadFirst())["F"])
    if (
        not single.clock_match.all()
        or len(negative["intents"]) != len(single)
        or any(i["reject"] != "missing_factor" for i in negative["intents"])
        or negative["orders"]
    ):
        raise ValueError("single snapshot eligibility")
    frame = flow()
    data = prepare(parts, frame)
    original, _, _ = reference(data[DAYS[0]], False)
    final, _, budget = reference(data[DAYS[0]])
    if original != [100, 2500, 600, 100, 600] or final != [100, 5000, 700, 100, 600]:
        raise ValueError("headfirst reference")
    base = Path(__file__).resolve().parent.parent
    rev = run.digest(
        {
            p.relative_to(base).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for mod in ("join", "capacity", "ledger", "model", "factor")
            for p in (base / mod).glob("*.py")
        }
    )
    hashes = {
        d: run.digest([SOURCE, rev, d, [asdict(s) for s in data[d]]]) for d in DAYS
    }
    attempt = {
        "feature": "flow_depth_v1+synthetic",
        "label": "absolute_bp",
        "execution": "synthetic_tape",
        "attempt_id": "join.w4.engineering",
    }

    def execute(loader):
        return paired(
            seed(),
            DAYS,
            loader,
            root=root,
            revision=rev,
            source_hashes=hashes,
            attempt=attempt,
        )

    results = execute(lambda d: load(d, data[d]))
    if execute(lambda _: None) != results:
        raise ValueError("resume mismatch")
    if any(not results[0]["audit"][a]["submitted"] for a in ARMS[1:]):
        raise ValueError("unexercised arm")
    summary = {
        "synthetic": True,
        "revision": rev,
        "child_settlement": prints.probe(
            root / "prints", load(DAYS[0], data[DAYS[0]]), seed(), rev, hashes[DAYS[0]]
        ),
        "depth_proof": {
            "synthetic_only": True,
            "single_frame_matches": int(single.clock_match.sum()),
            "single_frame_missing_factor": len(negative["intents"]),
            "single_frame_orders": len(negative["orders"]),
            "windows": frame.code.nunique(),
            "input_snapshots": sum(
                len(w.frames) for w in frame.loc[frame.side == "buy", "window"]
            ),
            "eligible_sides": results[0]["coverage"]["F"]["eligible"],
            "source_sha256": _hash(frame),
        },
        "reentry": True,
        "attempt": attempt,
        "priority2": original,
        "headfirst": final,
        "reference_budget": budget,
        "max_error": max(
            m["max_error"] for d in results for m in d["metrics"].values()
        ),
        "daily": results,
        "checkpoints": [
            json.loads((root / (d + ".json")).read_bytes())["sha256"] for d in DAYS
        ],
    }
    run.publish(root / "receipt.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    receipt = probe(parser.parse_args().root)
    print(json.dumps({k: v for k, v in receipt.items() if k != "daily"}))
