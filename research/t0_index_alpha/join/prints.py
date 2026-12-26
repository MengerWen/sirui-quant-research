"""Synthetic, independent child receipts for the two execution paths."""

import json
from dataclasses import asdict, replace

from research.t0_index_alpha.ledger import events, run, w3

from . import paired
from .__main__ import OPEN

ACK = events.relay.DEFAULT_ACK_LAG_NS
ARRIVAL = OPEN + events.LAG
STEP = 100_000_000
FIRST = ARRIVAL + STEP + ACK
SECOND = FIRST + STEP
CANCEL = ARRIVAL + events.LAG + ACK
CODES = {"000002": "buy", "000003": "sell"}


def fill(side, received, qty, cents):
    units = qty * cents * (9 if side == "buy" else 59)
    return events.Print(received - 1, received, received + ACK, qty, cents, units)


def open_row(i):
    """Synthetic exec schema, including unusable exit fields."""
    row = {
        k: getattr(i, k)
        for k in (
            "date",
            "exchange",
            "code",
            "decision_ns",
            "event_id",
            "model_id",
            "source_received_ns",
            "feature_available_ns",
        )
    }
    row.update(order_id=i.sequence, side="0" if i.side == "buy" else "1")
    for path, prints, terminal in (
        (
            "active",
            (fill(i.side, ARRIVAL, 100, 1000), fill(i.side, ARRIVAL, 200, 1001)),
            ARRIVAL + ACK,
        ),
        (
            "passive",
            (
                fill(i.side, ARRIVAL + STEP, 100, 1000),
                fill(i.side, ARRIVAL + 2 * STEP, 100, 1000),
            ),
            CANCEL,
        ),
    ):
        fields = {
            "id": f"{i.date}-{i.exchange}-{i.code}-{i.sequence}{path[0].upper()}O",
            "requested": 500,
            "event_ns": ARRIVAL - 1,
            "received_ns": ARRIVAL,
            "arrival_ns": ARRIVAL,
            "terminal_ack_ns": terminal,
            "reason": "partial",
            "price_cents": 1000,
            "ahead": 200,
            "prints": len(prints),
            "shares": sum(p.qty for p in prints),
            "cash_cents": sum(p.qty * p.cents for p in prints),
            "fee_1e7": sum(p.fee_1e7 for p in prints),
            "fills": "".join(
                ":".join(map(str, asdict(p).values())) + "|" for p in prints
            ),
        }
        row.update({path + "_open_" + k: v for k, v in fields.items()})
        row[path + "_close_fills"] = "poison"
    return {k: str(v) for k, v in row.items()}


class SyntheticChildren:
    def __call__(self, i):
        if i.kind == "open":
            return w3.open_tape(
                i, open_row(i), queue_proof="synthetic-depth" if i.passive else ""
            )
        if i.kind != "close" or i.passive:
            raise ValueError("independent active close required")
        t = i.decision_ns + events.LAG
        return events.Tape(
            i.date,
            i.code,
            i.side,
            i.order_id,
            t,
            (fill(i.side, t, i.qty, 1000),),
            t + ACK,
            "filled",
        )


def session(source):
    signals = [s for s in source.signals if CODES.get(s.code) == s.side]
    times = (ARRIVAL + ACK - 1, ARRIVAL + ACK, FIRST - 1, FIRST, SECOND)
    quotes = {
        k: replace(v, buy_limit_fen=1100, sell_limit_fen=1000) if k[1] in CODES else v
        for k, v in source.quotes[OPEN].items()
    }
    day = replace(source.day, up={**source.day.up, **dict.fromkeys(CODES, 11)})
    return replace(
        source,
        signals=signals,
        day=day,
        new_executor=SyntheticChildren,
        flatten=times,
        quotes=dict.fromkeys((OPEN, *times), quotes),
    )


def select(items):
    return [(i, 500) for i in items]


def probe(root, source, seed, revision, source_hash):
    sample = session(source)
    date = sample.day.date
    output = {}
    for path in ("active", "passive"):
        directory = root / path

        def replay(loader, directory=directory, path=path):
            return paired(
                seed,
                [date],
                loader,
                select,
                root=directory,
                revision=revision,
                source_hashes={date: run.digest([source_hash, "prints", path])},
                passive=path == "passive",
            )

        daily = replay(lambda _: sample)
        if replay(lambda _: None) != daily:
            raise ValueError("receipt reentry")
        doc = json.loads((directory / (date + ".json")).read_bytes())
        result = doc["body"]["accounts"]["T"]
        orders = result["orders"]
        opened, closed = (200, 100) if path == "passive" else (300, 300)
        opens = [o for o in orders if o["kind"] == "open"]
        exits = [o for o in orders if o["kind"] == "close"]
        if (
            len(opens) != 2
            or len(exits) != 2
            or any(
                o["confirmed_qty"] != opened or o["cancelled"] != 500 - opened
                for o in opens
            )
            or any(
                o["confirmed_qty"] != closed
                or o["decision_ns"] != (FIRST if path == "passive" else ARRIVAL + ACK)
                or o["passive"]
                for o in exits
            )
            or result["metrics"]["max_error"] > 1e-6
        ):
            raise ValueError("child settlement")
        output[path] = {
            "checkpoint": doc["sha256"],
            "reentry": True,
            "open_per_side": opened,
            "close_per_side": closed,
            "cancel_per_side": 500 - opened,
            "carry_legs": len(result["state"]["legs"]),
            "reserve": result["metrics"]["reserve"],
            "fee_1e7": sum(o["fee_1e7"] for o in orders),
            "max_error": result["metrics"]["max_error"],
        }
    return output
