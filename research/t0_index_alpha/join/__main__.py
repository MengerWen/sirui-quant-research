"""Synthetic end-to-end engineering receipt. No external data reader."""

import hashlib
import json
from argparse import ArgumentParser
from datetime import date
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha import factor
from research.t0_index_alpha.ledger import account, events, run
from research.t0_index_alpha.model import comparison as model
from research.t0_index_alpha.model.smoke import _hash, sample

from . import ARMS, Projection, Quote, Session, paired, prepare_fold

S = cap.SECOND
OPEN = model.OPEN_NS
EXIT = 36600 * S
DAYS = ("2024-07-01", "2024-07-02", "2024-07-03", "2024-07-04")
A, B, C, D, E, Z = [f"{i:06}" for i in range(1, 7)]
STOCKS = tuple(("XSHE", c) for c in (A, B, C, D, E, Z))
SOURCE = run.digest("synthetic w1.1")
SEED = account.Seed(
    3e6,
    {A: 10000, B: 5000, C: 4000, D: 5000, E: 5000, Z: 9671000},
    {c: 10 for _, c in STOCKS},
    buy_fee=0.001,
    sell_fee=0.001,
)


def predictions():
    days, buy = sample()
    _, sell = sample(side="sell")
    _, extra = sample(side="sell", morning=False)
    extra = extra.loc[extra.decision_ns.eq(EXIT)].copy()
    extra.loc[extra.code.eq("000000"), "code"] = A
    parts = []
    for f, codes in ((buy, [A, C, D, E]), (sell, [B]), (extra, [A])):
        parts.append(
            f.loc[(f.date < DAYS[0]) | ((f.date == DAYS[0]) & f.code.isin(codes))]
        )
    panel = pd.concat(parts, ignore_index=True)
    out, audits = model.compare_fold(
        days, 0, panel, ["x_flow", "x_depth"], source_sha256=_hash(panel)
    )
    keys = out.loc[
        out.model_id.eq("T_absolute_bp"),
        model.KEY + model.CLOCK + ["fold", "test_start"],
    ]
    proof = pd.concat(
        [
            keys.assign(
                model_id=arm,
                score=np.linspace(-1.0, 1.0, len(keys)),
                source_sha256=_hash(keys),
                mature_max=days[116],
            )
            for arm in ("B", "D")
        ],
        ignore_index=True,
    )
    return days, out, audits, proof


def projection(days, proof):
    intents = proof.loc[proof.model_id.eq("B"), model.KEY].copy()
    intents["side"] = intents.side.map({"buy": 1, "sell": -1})
    intents = intents.assign(
        board="main",
        model_id="F",
        etf_exchange="XSHE",
        etf_code="159001",
        mapping_date=days[116],
    )
    data = []
    for ns in (OPEN, EXIT):
        for j in range(3):
            t = ns - (2 - j) * 10 * S
            data.append(
                {
                    "date": DAYS[0],
                    "exchange": "XSHE",
                    "event_ns": t - 2,
                    "source_received_ns": t - 1,
                    "feature_available_ns": t,
                    "covered": True,
                    "independent_r": True,
                    "bid10": [100, 60, 90][j],
                    "ask10": [100, 80, 85][j],
                    "mid": 100 + j,
                }
            )
    frame = pd.DataFrame(data)
    panel = factor.features(
        intents,
        pd.concat([frame.assign(code=c) for _, c in STOCKS]),
        frame.assign(code="159001"),
        previous_day=days[116],
        step_ns=10 * S,
    )
    rng = np.random.default_rng(37)
    parts = []
    for side, ns in ((1, OPEN), (-1, OPEN), (-1, EXIT)):
        n = 117 * 12
        h = pd.DataFrame(
            {
                "date": np.repeat(days[:117], 12),
                "code": np.tile([f"{k:06}" for k in range(12)], 117),
                "decision_ns": ns,
                "event_id": "fit",
                "side": side,
                "model_id": "F",
                "board": "main",
                "exchange": "XSHE",
                "fit_through": "2024-01-02",
                "lock": rng.integers(0, 2, n),
            }
        )
        h["maturity"] = h.date
        for name in ("B0", "D4b", "T", "recovery", "sector_bp", "cost"):
            h[name] = rng.normal(size=n)
        h["direction"] = h.recovery + 0.3 * rng.normal(size=n)
        for name in ("base", "recovery", "sector_bp"):
            h[name + "_received_ns"] = ns - 2
            h[name + "_available_ns"] = ns - 1
        parts.append(h)
    history = pd.concat(parts, ignore_index=True)
    rows = factor.screen(history, days[:117], DAYS[0])
    return Projection(
        panel,
        rows,
        "recovery",
        run.digest([_hash(history), _hash(panel)]),
        history.maturity.max(),
        "absolute_bp",
    )


def signals():
    days, out, audits, proof = predictions()
    return prepare_fold(
        days, 0, out, audits, verified=proof, projection=projection(days, proof)
    )


class SyntheticTape:
    """Deterministic fixture only. One inventory of displayed shares per account and snapshot."""

    def __init__(self, books):
        self.books = books
        self.left = {}

    def __call__(self, i):
        key = (i.exchange, i.code, i.side)
        arrival = i.decision_ns + events.LAG
        book = cap._first_books(
            (date.fromisoformat(i.date), i.decision_ns), self.books
        ).get(key)
        if book is None:
            return None
        left = self.left.setdefault(book, [q for _, q in book.levels])
        qty = amount = 0
        if book.halted is False:
            for j, (px, _) in enumerate(book.levels):
                if (px / 100 - i.limit) * (1 if i.side == "buy" else -1) > 0:
                    break
                take = min(i.qty - qty, left[j])
                left[j] -= take
                qty += take
                amount += take * px
        t = book.received_ns
        return events.Report(
            i.date,
            i.order_id,
            i.code,
            i.side,
            arrival,
            book.event_ns,
            t,
            t,
            t + S // 100,
            qty,
            amount / (100 * qty) if qty else 0,
            "partial_or_empty" if qty < i.qty else "",
        )


def session(day, items):
    d = date.fromisoformat(day)
    bounds = account.Day(
        day,
        {c: 11 for _, c in STOCKS},
        {c: 9 for _, c in STOCKS},
        {c: (10.1 if day == DAYS[0] and c in (B, C) else 10.0) for _, c in STOCKS},
    )
    at = (d, OPEN - S)
    stocks = tuple(s for s in STOCKS if s[1] != E)
    release = cap.Release(
        "CSI2000", at, at, at, d, SOURCE, stocks, tuple((s, 200000000) for s in stocks)
    )
    quotes = {
        ns: {s: Quote(1000, ns - 2, ns - 1, True, SOURCE, 1100, 900) for s in STOCKS}
        for ns in (OPEN, EXIT)
    }
    books = []

    def add(ns, code, side, *levels):
        t = ns + events.LAG
        books.append(cap.Book(d, ("XSHE", code), side, t - 1, t, levels, False))

    if day == DAYS[0]:
        add(OPEN, A, "buy", (1000, 1000), (1003, 2000))
        add(OPEN, B, "sell", (1000, 5000))
        add(OPEN, C, "buy", (1000, 4000))
        add(OPEN, D, "buy")
        add(EXIT, A, "sell", (1020, 3500))
        add(EXIT, B, "buy", (990, 3000))
        add(EXIT, C, "sell", (995, 3000))
    if day == DAYS[1]:
        add(OPEN, A, "buy", (1010, 500))
        add(OPEN, B, "buy", (1100, 2000))
        add(OPEN, C, "sell", (990, 1000))
    return Session(
        bounds,
        items,
        quotes,
        (release,),
        lambda: SyntheticTape(books),
        (EXIT,) if day == DAYS[0] else (OPEN,),
    )


def select(group):
    # Exercise all slots independently of synthetic returns. F has its own residual column.
    return [
        (s, 5000)
        for s in sorted(group, key=lambda s: (-(s.residual or 0), -s.score, s.key))
    ]


def probe(root):
    t = perf_counter()
    data = signals()
    root = Path(root)
    package = Path(__file__).resolve().parent.parent
    revision = run.digest(
        {
            f.relative_to(package).as_posix(): hashlib.sha256(
                f.read_bytes()
            ).hexdigest()
            for module in ("join", "capacity", "ledger", "model", "factor")
            for f in sorted((package / module).glob("*.py"))
        }
    )
    hashes = {d: run.digest([SOURCE, [vars(x) for x in data[d]]]) for d in DAYS}

    def replay(loader):
        return paired(
            SEED,
            DAYS,
            loader,
            select,
            root=root,
            revision=revision,
            source_hashes=hashes,
        )

    daily = replay(lambda d: session(d, data[d]))
    if replay(lambda d: (_ for _ in ()).throw(RuntimeError("reloaded"))) != daily:
        raise ValueError("reentry")
    totals = []
    for d in DAYS:
        body = json.loads((root / (d + ".json")).read_bytes())["body"]
        arm = body["accounts"]["T"]
        rows = arm["orders"]
        totals.append(
            dict(
                orders=len(rows),
                fills=sum(bool(r["gross"]) for r in rows),
                shares=sum((r.get("report") or {}).get("qty", 0) for r in rows),
                carry=len(arm["state"]["legs"]),
                **arm["metrics"],
            )
        )
    receipt = {
        "synthetic": True,
        "revision": revision,
        "reentry": True,
        "arms": ARMS,
        "calendar": DAYS,
        "max_error": max(
            m["max_error"] for day in daily for m in day["metrics"].values()
        ),
        "coverage": daily[0]["coverage"],
        "checkpoints": [
            json.loads((root / (d + ".json")).read_bytes())["sha256"] for d in DAYS
        ],
        "pairs": [{k: v for k, v in row.items() if k != "metrics"} for row in daily],
        "T": totals,
        "elapsed_seconds": perf_counter() - t,
    }
    run.publish(root / "receipt.json", receipt)
    return receipt


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--root", required=True)
    print(json.dumps(probe(parser.parse_args().root), allow_nan=False))
