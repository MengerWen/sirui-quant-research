"""Only synthetic partitions. This gate exercises no live reader or eligibility claim."""

import argparse
import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path

from research.t0_index_alpha.capacity import valuation as val
from research.t0_index_alpha.ledger import run

from . import active, native_gate
from . import agreement as am
from . import agreement_feed as feed
from .agreement_feed import CUTS, DAYS, SEC, prior

CODES = sorted(
    [f"{p}{n:04}" for p in ("00", "60") for n in range(1, 22)] + ["300001", "688001"]
)
HOLDINGS = {
    "000001": 5000,
    "000002": 5000,
    "600001": 5000,
    "600002": 5000,
    "300001": 9680000,
}


def market(c):
    return "XSHG" if c.startswith("6") else "XSHE"


def frame(day, c, ns, pre):
    b = native_gate.book((day, market(c), c), ns, first=100, second=100)
    if pre:
        b = replace(b, event_ns=ns - SEC - 1, received_ns=ns - SEC)
    elif ns == CUTS[0] and day == DAYS[0] and c.endswith("0001"):
        b = native_gate.book((day, market(c), c), ns, ask=1001, bid=998, first=150)
    return {k: v for k, v in asdict(b).items() if k not in ("date", "exchange", "code")}


def sample(day, pre, mutate=None):
    for ns in CUTS:
        for c in CODES:
            row = {
                "date": day,
                "exchange": market(c),
                "code": c,
                "decision_ns": ns,
                "reason": "ok",
            }
            b = frame(day, c, ns, pre)
            if pre:
                strength = 0.25 if c.startswith("00") else -0.25
                if c in ("300001", "688001") or ns == CUTS[1] or day == DAYS[3]:
                    strength = 0.0
                row.update(
                    strength=strength,
                    window_sha256=run.digest(["synthetic", day, c, ns, strength, b]),
                    reason="ok" if strength else "neutral",
                    book=b,
                )
                if c == "688001":
                    row.update(
                        reason="missing", book=None, window_sha256=None, strength=None
                    )
            else:
                row["books"] = [b]
                if day == DAYS[2] or (ns == CUTS[1] and c == "000002") or c == "688001":
                    row.update(reason="missing", books=[])
            if mutate:
                mutate(row, pre)
            yield row


def fixture(root, mutate=None, final_price=1000):
    root = Path(root)
    value = root / "valuation"
    cash = 300_000_000
    names = {c: {"exchange": market(c), "code": c} for c in HOLDINGS}
    rows = [
        dict(names[c], price_fen=1000, shares=n, amount_fen=n * 1000)
        for c, n in HOLDINGS.items()
    ]
    first = val.FIRST
    initial = dict(
        val._header(first, "initial"),
        synthetic=True,
        asof=prior.PRIOR[DAYS[0]],
        cash_fen=cash,
        nav_fen=val.NAV,
        rows=rows,
    )
    previous = seed = val._save(value, first, initial)
    days = {}
    for d in val.DECISIONS:
        day = d.isoformat()

        def save(path, data):
            raw = run.encode(data)
            val.commit_bytes(path, raw)
            return hashlib.sha256(raw).hexdigest()

        roster = {
            "date": day,
            "prior_date": prior.PRIOR[day],
            "scope": prior.SCOPE,
            "codes": CODES,
            "source_sha256": run.digest(["synthetic", day, CODES]),
        }
        pins = days[day] = {"roster": save(root / "universe" / (day + ".json"), roster)}
        for k in ("pre", "post"):
            pins[k] = save(
                root / "feed" / day / (k + ".json"),
                list(sample(day, k == "pre", mutate)),
            )
        refs = [
            dict(
                r,
                prev_close_fen=1000,
                limit_up_fen=1100,
                limit_down_fen=900,
                halted=None,
                trading_eligible=None,
                valid_prices=True,
            )
            for r in names.values()
        ]
        pins["reference"] = val._save(
            value, d, dict(val._header(d, "reference"), synthetic=True, rows=refs)
        )
        marks = []
        for c, n in HOLDINGS.items():
            price = final_price if c == "000001" and day == DAYS[-1] else 1000
            marks.append(
                dict(
                    names[c],
                    shares=n,
                    close_fen=price,
                    market_value_fen=n * price,
                    action_confirmed=None,
                )
            )
        total = sum(r["market_value_fen"] for r in marks)
        end = dict(
            val._header(d, "end"),
            synthetic=True,
            cash_fen=cash,
            nav_fen=cash + total,
            market_value_fen=total,
            rows=marks,
            previous_sha256=previous,
            reference_sha256=pins["reference"],
        )
        pins["end"] = previous = val._save(value, d, end)
    return feed.Inputs(value, root / "universe", root / "feed", seed, days, True)


def reader(stage):
    def read(root, day, pin):
        if day not in DAYS:
            raise ValueError("date")
        data = (root / day / (stage + ".json")).read_bytes()
        if hashlib.sha256(data).hexdigest() != pin:
            raise ValueError("feed digest")
        return iter(json.loads(data))

    return read


def synthetic(src, root, engine):
    return am.diagnose(
        src, root, engine, read_pre=reader("pre"), read_post=reader("post")
    )


def clock_probe(engine):
    """Compare an early ticket before and after three unplaceable observations."""
    day, ns = DAYS[0], CUTS[0]
    ticket = am.Ticket(
        day,
        "XSHE",
        "000001",
        ns,
        "buy",
        "early",
        "early",
        "open",
        200,
        10.0,
        10.0,
        ns - SEC,
        0,
    )
    b = native_gate.book((day, ticket.exchange, ticket.code), ns)
    control = engine.day(day, lambda *_: [b])().research(ticket)
    c = engine.excluded_clocks.copy()
    later = replace(b, event_ns=b.event_ns + 3600 * SEC)
    feed_rows = [b, *(replace(later, received_ns=r) for r in (None, 0, ns))]
    replay = engine.day(day, lambda *_: feed_rows)().research(ticket)
    rejected = engine.excluded_clocks - c
    if (
        control != replay
        or sum(p.qty for p in replay.fills) != 200
        or rejected != {"missing_clock": 2, "invalid_clock": 1}
    ):
        raise ArithmeticError("clock isolation")
    return {"early_shares": 200, "identical": True, "excluded": dict(rejected)}


def check(root, engine):
    src = fixture(root / "inputs")
    output = root / "paired"
    start = engine.requests
    receipt, replayed = synthetic(src, output, engine)
    calls = engine.requests - start
    repeat, again = synthetic(src, output, engine)
    if repeat != receipt or again or engine.requests - start != calls:
        raise ArithmeticError("reentry")
    days = receipt["days"]
    if (
        not calls
        and replayed
        or any(d["off_nav_fen"] != val.NAV for d in days)
        or days[0]["on"]["open"]["filled"] != 700
        or days[0]["on"]["close"]["filled"] != 400
        or days[1]["on"]["repair"]["filled"] != 200
        or days[2]["on"]["open"]["filled"]
        or days[3]["on"]["open"]["submitted"]
    ):
        raise ArithmeticError("synthetic account totals")
    result = {
        "synthetic": True,
        "replayed": replayed,
        "account_native_calls": calls,
        "clock_probe": clock_probe(engine),
        "reentry_calls": 0,
        "receipt_sha256": run.digest(receipt),
        "research_only": True,
        "trading_eligible": False,
    }
    run.publish(root / "gate.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    with active.worker() as worker:
        print(json.dumps(check(parser.parse_args().root, worker)))
