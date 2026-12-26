"""Synthetic development axis, deterministic fixtures, no inference from real data."""

from dataclasses import asdict, replace
from time import perf_counter

import pytest
from research.t0_index_alpha.ledger.tests.test_continuous import init, request

from research.t0_index_alpha.capacity import projection
from research.t0_index_alpha.capacity import test_stream as fixture
from research.t0_index_alpha.ledger import events, run

from ..prints import fill
from ..reconcile import require
from .paired import ARMS, replay


def save(path, doc):
    data = run.encode(doc)
    if path.exists():
        require(path.read_bytes() == data, "fixture changed")
    else:
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
    return projection.sha(data)


def example(day, ordinal, arm):
    """D buys and closes, B sells and covers. New carries part of a sell to day two."""
    start = fixture.NS
    wait = events.LAG + events.relay.DEFAULT_ACK_LAG_NS
    orders = []
    tapes = {}

    def add(name, side, kind, qty, time, done):
        i = replace(
            request(day, name, side, kind, qty, time),
            source_hash=run.digest([str(day), arm, name]),
            model_id=arm,
            fold="0",
        )
        orders.append(asdict(i))
        arrival = time + events.LAG
        prints = (fill(side, arrival, done, 1000),) if done else ()
        t = events.Tape(
            str(day),
            i.code,
            side,
            name,
            arrival,
            prints,
            time + wait,
            "filled" if done == qty else "cancel",
        )
        tapes[name] = {"intent_sha256": run.digest(asdict(i)), "tape": asdict(t)}

    if ordinal == 0 and arm != "off":
        side = "buy" if arm == "D4b" else "sell"
        qty = {"D4b": 100, "B0": 200, "new": 300}[arm]
        add("entry", side, "open", qty, start, qty)
        add(
            "exit",
            "sell" if side == "buy" else "buy",
            "close",
            qty,
            start + wait,
            100 if arm == "new" else qty,
        )
    if ordinal == 1 and arm == "new":
        add("cover", "buy", "repair", 200, start, 200)
    if ordinal == 2 and arm == "B0":
        add("unfilled", "buy", "open", 100, start, 0)
    return orders, tapes


def generate(source, mp, n=308):
    source.mkdir(parents=True, exist_ok=True)
    shared = source / "shared"
    if (source / "manifest.json").exists():
        mp.setattr(projection, "AXIS", projection.sha(b"000001\n"))
        return projection.sha((source / "manifest.json").read_bytes())
    shared.mkdir(exist_ok=True)
    proof = fixture.fixture(shared, mp, n=n)
    first = init(fixture.opening(projection.DAYS[0]))
    days = dict.fromkeys(map(str, projection.DAYS))
    for ordinal, day in enumerate(projection.DAYS[:n]):
        d = str(day)
        packet = fixture.opening(day)
        if ordinal:
            packet.pop("ledger")
        if ordinal == 1:
            packet["rows"][0]["sellable"] = 800
        raw = fixture.encode(packet)
        (shared / "opening" / f"{d}.json").write_bytes(raw)
        proof["days"][d]["opening_sha256"] = projection.sha(raw)
        roster = run.digest(packet["release"]["members"])
        prior = {
            "day": d,
            "previous": str(projection.PREV[day]),
            "index": fixture.INDEX,
            "targets": [[*fixture.A, 1000], [*fixture.B, 0]],
            "start_ns": fixture.NS,
            "roster_sha256": roster,
        }
        end = {
            "date": d,
            "marks": [[*fixture.A, 10], [*fixture.B, 10]],
            "index_total_return_bp": None if ordinal == 1 else 1,
        }
        days[d] = item = {
            "prior": save(source / "prior" / f"{d}.json", prior),
            "end": save(source / "end" / f"{d}.json", end),
            "arms": {},
        }
        for arm in ARMS:
            orders, tapes = example(day, ordinal, arm)
            pre = {
                "date": d,
                "arm": arm,
                "roster_sha256": roster,
                "complete": True,
                "intents": orders,
            }
            post = {"date": d, "arm": arm, "orders": tapes}
            item["arms"][arm] = {
                "pre": save(source / arm / "pre" / f"{d}.json", pre),
                "post": save(source / arm / "post" / f"{d}.json", post),
            }
    manifest = {
        "synthetic": True,
        "axis": projection.AXIS,
        "calendar": projection.CALENDAR,
        "ownership": first,
        "ownership_sha256": run.digest(first),
        "capacity_sha256": save(shared / "manifest.json", proof),
        "fees_ppm": [90, 590],
        "capital": 100_000_000,
        "arms": list(ARMS),
        "days": days,
    }
    return save(source / "manifest.json", manifest)


def exercise(root, revision):
    source = root / "input"
    marks = []
    timings = []

    def capture(arm, commit):
        marks.append((arm, commit["sha256"], commit["reused"]))

    def check(n):
        marks.clear()
        start = perf_counter()
        result = replay(
            source,
            pin,
            root / "accounts",
            revision,
            synthetic=True,
            n=n,
            on_commit=capture,
        )
        timings.append(
            {
                "days": n,
                "seconds": perf_counter() - start,
                "reused": sum(x[2] for x in marks),
            }
        )
        require(len(marks) == 4 * n, "arm count")
        return result

    with pytest.MonkeyPatch.context() as mp:
        pin = generate(source, mp)
        gate = check(4)
        require(check(4) == gate and all(x[2] for x in marks), "gate reentry")
        a, b, c, d = gate["days"].values()
        require(
            abs(a["metrics"]["new"]["reserve"] - 2200.198) < 1e-6
            and b["metrics"]["new"]["reserve"] == 0,
            "repair",
        )
        require(
            b["metrics"]["new"]["relative_index_prev_bp"] is None
            and a["metrics"]["new"]["basis_net_rmb"] is None,
            "independent unknowns",
        )
        require(
            c["metrics"]["B0"]["opening_rmb"] == 0
            and all(m["daily_total_net_bp"] == 0 for m in d["metrics"].values()),
            "zero trades",
        )
        require(
            a["terminal"]["T"]["sell_qty"] == 200
            and b["terminal"]["T"]["sell_qty"] == 0
            and b["comparison"]["arms"]["T"]["relative_bp"] is None
            and all(x is not None for x in a["comparison"]["pairs"].values()),
            "terminal comparisons",
        )
        require(timings[0]["seconds"] < 10, "synthetic gate wall")
        result = check(308)
        require(all(x[2] for x in marks[:16]), "gate continuity")
        digests = run.digest([x[:2] for x in marks])
        require(
            check(308) == result
            and all(x[2] for x in marks)
            and run.digest([x[:2] for x in marks]) == digests,
            "full reentry",
        )
        if not (root / "timings.json").exists():
            run.publish(
                root / "timings.json", {"revision": revision, "timings": timings}
            )
        return {
            "synthetic": True,
            "formal_days": 0,
            "calendar": projection.CALENDAR,
            "account_days": len(marks),
            "reused": sum(x[2] for x in marks),
            "chain": digests,
            "input_sha": pin,
            "gate": gate,
            "groups": result["groups"],
            "days_sha": run.digest(result["days"]),
        }
