"""Verify and replay only the frozen W11 research orders, including same-arrival prints."""

import hashlib
import math
from collections import Counter
from dataclasses import asdict
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.capacity import valuation
from research.t0_index_alpha.ledger import account, events, run

from .. import active, agreement
from .. import agreement_feed as feed
from ..reconcile import read, require
from ..session import exact_units

SOURCE = Path("/tmp/wenjie-t0ia-join-w11")
ROOT = Path("/tmp/wenjie-t0ia-capacity-w10/valuation")
DAILY = "cb8c5a7e36d38d9bb20ac4f87e296203b08accd0836fb5b5ac0b01f89c3893b5"
INITIAL = "8d963d44b1b2e36906d74362980714e0e68d2b2aadba02fd58fba01000bb5f79"
NAMES = ("board_T", "venue_T")


def near(a, b):
    require(abs(a - b) < 1e-6, "cash reconciliation")


def replay(prior, market, original, budget):
    queue = agreement.ResearchQueue(prior, market)
    orders = original["orders"]
    cash = prior["free"]
    old = Counter(prior["shares"])
    sold = Counter()
    carry = sum(v["remaining_shares"] for v in prior["legs"].values())
    stats = Counter()
    agreement.native_gate.check(original)
    releases = []
    frozen = 0
    planned = 0
    for ns in feed.CUTS:
        queue.advance(ns)
        for o in orders:
            if o["decision_ns"] != ns:
                continue
            c = o["code"]
            kind = o["kind"]
            buy = kind == "open"
            require(
                not o["reject"]
                and (o["side"] == "buy") == buy
                and o["date"] == market.date,
                "unexpected order",
            )
            limit = exact_units(o["limit"], 100)
            qty = o["qty"]
            b = SimpleNamespace(
                code=c,
                exchange=o["exchange"],
                date=o["date"],
                received_ns=o["source_received_ns"],
            )
            i = queue.reserve(
                kind,
                b,
                o["side"],
                qty,
                limit,
                exact_units(o["reference"], 100),
                o["leg_id"],
            )
            require(
                i and all(o[k] == v for k, v in asdict(i).items()), "ticket identity"
            )
            report = o["report"].copy()
            require(report.pop("qty") == o["confirmed_qty"], "reported quantity")
            tape = active.ActiveTape(
                **dict(report, fills=tuple(events.Print(**p) for p in report["fills"]))
            )
            queue.schedule(i, tape, o["post_reason"])
            n = o["confirmed_qty"]
            stats[kind + "_orders"] += 1
            stats[kind + "_requested"] += qty
            stats[kind + "_shares"] += n
            stats[kind + "_trades"] += int(n > 0)
            stats[kind + "_gross"] += o["gross"]
            stats[kind + "_fee"] += o["fee"]
            stats[kind + "_cancel"] += o["cancelled"]
            if buy:
                frozen += limit * qty * 1.00009 / 100
                planned += cap._cash_terms("buy", limit * qty, 0, 90, 590)[0]
                near(
                    o["free_before"] - o["free_after_send"], limit * qty * 1.00009 / 100
                )
            else:
                old[c] -= n
                sold[c] += n
                require(old[c] >= 0, "T+1")
            cash += (1 if not buy else -1) * o["gross"] - o["fee"]
            for p in tape.fills:
                require(
                    p.ack_ns >= p.received_ns + 50_000_000
                    and p.ack_ns <= o["release_ns"],
                    "ack",
                )
                if kind == "close":
                    require(p.event_ns == tape.arrival_ns, "exit event boundary")
                    releases.append((p.ack_ns, p.qty * p.cents * 100000 - p.fee_1e7))
    last = max(o["release_ns"] for o in orders)
    queue.advance(last)
    free = queue.view("", "")["free"]
    near(cash, free)
    near(queue.view("", "")["frozen"], 0)
    proceeds = sum(x for _, x in releases) / 1e7
    near(proceeds, stats["close_gross"] - stats["close_fee"])
    near(free - proceeds, min(o["free_before"] for o in orders if o["kind"] == "close"))
    require(
        planned == budget["used_fen"]
        and budget["budget_fen"]
        == min(budget["free_fen"], math.floor(prior["nav"] * 100) * 3 // 100),
        "plan",
    )
    held = Counter()
    for k, (c, side, _) in queue.open_legs().items():
        require(side == "buy", "unexpected residual")
        held[c] += queue.view(c, k)["confirmed"]
    require(
        all(queue.view(c, "")["old"] == qty - held[c] for c, qty in old.items()),
        "old cover",
    )
    require(
        sum(held.values()) == carry + stats["open_shares"] - sum(sold.values()),
        "share conservation",
    )
    state, metrics, rows = queue.finish()
    require(run.digest(rows) == run.digest(orders), "original order mismatch")
    # W11 checkpoints predate compensated cash carry. Preserve every signed field
    # and bound the additional W7 compensation independently at each day boundary.
    original_state = original["state"]
    expected = original_state
    if "free_residual" in state:
        error = state["free_residual"]
        require(abs(error) <= math.ulp(state["free"]) / 2, "cash compensation")
        stats["compensation_rmb"] = error
        if "free_residual" not in original_state:
            expected = dict(original_state, free_residual=error)
    require(run.digest(state) == run.digest(expected), "original state mismatch")
    require(
        Counter(state["shares"]) == Counter(state["base"]) + held,
        "position reconciliation",
    )
    require(
        metrics["net_external_flow"] == 0 and state["base"] == prior["base"],
        "base change",
    )
    stats.update(
        {
            "carry_in": carry,
            "prior_unrepaired": carry - stats["repair_shares"],
            "residual": sum(held.values()),
            "sold_old": sum(sold.values()),
            "remaining_old": sum(old.values()),
            "unused_old": sum(old.values()) - sum(held.values()),
            "base_orders": 0,
            "planned_fen": planned,
            "actual_frozen": frozen,
            "rounding": planned / 100 - frozen,
            "cap_fen": budget["budget_fen"],
            "left_fen": budget["budget_fen"] - planned,
            "initial_cash": prior["free"],
            "raw_cap": prior["nav"] * 0.03,
            "post_ack_outstanding": queue.view("", "")["frozen"],
            "before": free - proceeds,
            "after": free,
            "receipts": proceeds,
            "last_ack_ns": last,
            "last_cash_ack_ns": max(t for t, _ in releases),
            "repair_receipts": stats["repair_gross"] - stats["repair_fee"],
        }
    )
    return {
        "stats": stats,
        "old": old,
        "locked": held,
        "sold": sold,
        "order_sha": run.digest(rows),
        "state_sha": run.digest(original_state),
        "replayed_state_sha": run.digest(state),
    }


def verify():
    listing = SOURCE / "once/daily.sha256"
    require(
        hashlib.sha256(listing.read_bytes()).hexdigest() == DAILY, "W11 signed index"
    )
    hashes = dict(x.split()[::-1] for x in listing.read_text().splitlines())
    source = SimpleNamespace(
        valuation_root=ROOT, initial_sha256=INITIAL, synthetic=False
    )
    init, seed = feed.initialize(source)
    states = {name: account.initial(seed) for name in NAMES}
    previous = INITIAL
    days = {}
    for key in feed.DAYS:
        day = date.fromisoformat(key)
        path = "paired/" + key + ".json"
        doc = read(SOURCE / path, hashes[path])
        pins = doc["pins"][0]
        refs = valuation.load_reference(ROOT, day, pins["reference"])
        require(not refs.get("synthetic"), "reference mode")
        refs = feed.by_code(refs["rows"])
        require(refs.keys() == init.keys(), "universe")
        valid = {c: r for c, r in refs.items() if r["valid_prices"]}
        market = account.Day(
            key,
            {c: r["limit_up_fen"] / 100 for c, r in valid.items()},
            {c: r["limit_down_fen"] / 100 for c, r in valid.items()},
            {},
        )
        nav = feed.mark(
            source, day, pins, previous, init, market, round(seed.cash * 100)
        )
        previous = pins["end"]
        near(nav / 100, doc["accounts"]["off"]["state"]["nav"])
        days[key] = {}
        for name in NAMES:
            orig = doc["accounts"][name]
            days[key][name] = replay(
                states[name], market, orig, doc["cuts"][0]["plans"][name]["budget"]
            )
            states[name] = orig["state"]
        days[key]["reference"] = pins["reference"]
    for name, count, qty, amount in (
        ("board_T", 148, 1114900, 7782130.56),
        ("venue_T", 137, 592400, 5085194.56),
    ):
        total = sum((d[name]["stats"] for d in days.values()), Counter())
        require(
            total["close_shares"] == qty and total["close_trades"] == count,
            "W19 coverage",
        )
        near(total["close_gross"], amount)
    return days
