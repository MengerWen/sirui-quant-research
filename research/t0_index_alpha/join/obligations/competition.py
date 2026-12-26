"""Deterministic, synthetic competition for settled inventory and acknowledged cash."""

from collections import Counter
from dataclasses import replace

from research.t0_index_alpha.ledger.tests.test_continuous import (
    LAG,
    NS,
    A,
    B,
    Continuous,
    D,
    E,
    F,
    block,
    body,
    marks,
    money,
    request,
    trade,
)
from research.t0_index_alpha.ledger.tests.test_lifecycle import LOCK, PM, WAIT

from research.t0_index_alpha.ledger import run
from research.t0_index_alpha.ledger.events import Tape, relay

from . import TargetOrders

X, Y = A[1], B[1]
SEED = {X: 1000, Y: 9998699}
CASH = 3010
TARGETS = {D: 900, E: 1100, F: 0}


def limit_up(i):
    # A synthetic empty offer at the intraday upper limit. This is a cancellation, never a fill.
    assert i.side == "buy" and i.limit == 11
    return Tape(
        i.date,
        i.code,
        i.side,
        i.order_id,
        i.decision_ns + LAG,
        (),
        i.decision_ns + WAIT,
        "limit_up_no_offers",
    )


def session(q, day, arm, audit):
    on = arm != "off"
    extra = arm == "new"
    w = TargetOrders(q, {A: TARGETS[day]})
    audit["target"] = TARGETS[day]
    audit["start"] = {c: q.view(c, "")["held"] for c in SEED}
    audit["available"] = {c: q.view(c, "")["old"] for c in SEED}

    intents = audit["requests"] = {}

    def send(
        key,
        side,
        n,
        t,
        *,
        code=X,
        kind="open",
        leg=None,
        execute=trade,
        reject="",
        sent=None,
    ):
        i = request(day, key, side, kind, n, t, code, leg or key)
        i = replace(i, sequence=len(intents))
        if execute is limit_up:
            i = replace(i, limit=q.view(code, leg)["limit_up"])
        result = w.send(i, block if reject else execute)
        assert result["reject"] == reject, (arm, key, result)
        assert result["sent"] == (0 if reject else n if sent is None else sent)
        intents[key] = {
            "kind": kind,
            "code": code,
            "side": side,
            "requested": n,
            "sent": result["sent"],
            "reject": result["reject"],
            "ns": t,
        }
        return result

    def close(key, n, t, code=X):
        send("exit-" + key, "sell", n, t, kind="close", leg=key, code=code)

    if day == D:
        send("reduce", "sell", 100, NS, kind="base")
        w.advance(NS + WAIT)
        assert q.view(X, "")["old"] == 900
        if on:
            first = NS + WAIT
            send("a1", "buy", 200, first)
            close("a1", 200, first + WAIT)
            if extra:
                deadline = first + 2 * WAIT
                send(
                    "early",
                    "buy",
                    300,
                    deadline - 1,
                    code=Y,
                    reject="insufficient_free_cash",
                )
                send("b1", "buy", 300, deadline, code=Y)
                close("b1", 300, deadline + WAIT, Y)
            lunch = relay.CLOSE_AM - 2 * WAIT
            send("a2", "buy", 200, lunch)
            if extra:
                send("b2", "buy", 200, lunch, code=Y)
            send("overlap", "buy", 100, PM, reject=LOCK)
            close("a2", 200, PM + 1)
            if extra:
                close("b2", 200, PM + 1, Y)
            third = PM + 2 * WAIT
            if extra:
                send("b3", "buy", 200, third, code=Y)
            send(
                "major",
                "buy",
                300,
                third + 1,
                reject="insufficient_free_cash" if extra else "",
            )
            send("minor", "buy", 200, third + 2, reject="" if extra else LOCK)
            close(
                "minor" if extra else "major", 200 if extra else 300, third + 2 * WAIT
            )
            if extra:
                close("b3", 200, third + 2 * WAIT, Y)
                t = third + 4 * WAIT
                send("carry", "sell", 300, t)
                w.advance(t + WAIT)
                money(q.view(X, "carry")["reserve"], 3300.297)
                send(
                    "limit",
                    "buy",
                    300,
                    t + WAIT,
                    kind="close",
                    leg="carry",
                    execute=limit_up,
                )
                send("spent", "sell", 100, t + 2 * WAIT, reject="sellable_limit")
    elif day == E:
        if extra:
            send(
                "partial",
                "buy",
                300,
                NS,
                kind="repair",
                leg="carry",
                execute=lambda i: trade(i, qty=200),
            )
        order = send("increase", "buy", 500, NS, kind="base", sent=200)
        assert order["repair"] == (300 if extra else 0)
        assert w.gap(A)["pending"] == 200 and w.gap(A)["gap"] == 0
        if on:
            send("occupied", "buy", 100, NS, reject=LOCK)
        send(
            "duplicate", "buy", 500, NS + WAIT - 1, kind="base", reject="no_net_demand"
        )
        w.advance(NS + WAIT)
        assert w.gap(A)["repair"] == (100 if extra else 0)
        assert w.gap(A)["gap"] == w.gap(A)["pending"] == 0
        assert q.view(X, "")["old"] == audit["available"][X]
    else:
        if extra:
            send("finish", "buy", 100, NS, kind="repair", leg="carry")
            w.advance(NS + WAIT)
            assert q.view(X, "")["held"] == 1100 and q.view(X, "")["old"] == 1000
        if on:
            send("cover", "buy", 100, NS + WAIT)
        # One covered exit is reserved. Neither today's repair nor the new buy adds to old.
        sell = audit["available"][X] - (100 if on else 0)
        send("liquidate", "sell", 1100, NS + 2 * WAIT, kind="base", sent=sell)
        if on:
            send(
                "no_old",
                "sell",
                100,
                NS + 3 * WAIT,
                kind="base",
                reject="sellable_limit",
            )
            close("cover", 100, NS + 3 * WAIT + 1)
            send("no_resale", "sell", 100, NS + 5 * WAIT, reject="sellable_limit")

    w.advance(relay.CLOSE_PM)
    audit["old"] = {c: q.view(c, "")["old"] for c in SEED}
    audit["gap"] = w.gap(A)["gap"]
    return marks()


def reconcile(entry, audit, prior_cash, prior_shares):
    assert audit["available"] == audit["start"] == prior_shares
    state = entry["state"]
    assert state["buy_fee"] == 0.00009 and state["sell_fee"] == 0.00059
    held = prior_shares.copy()
    old = audit["available"].copy()
    reasons = Counter()
    opened = {}
    totals = Counter()
    fee_units = 0
    for r in entry["orders"]:
        intent = audit["requests"][r["order_id"]]
        intent.update(
            filled=r["confirmed_qty"],
            cancelled=r.get("cancelled", 0),
            terminal_ns=r.get("release_ns"),
        )
        if r["kind"] == "open" and r["confirmed_qty"]:
            opened[r["order_id"]] = r["confirmed_qty"]
        side = r["side"]
        qty = r["confirmed_qty"]
        if r["reject"]:
            assert not qty and not r["fee"] and not r["gross"]
            reasons[r["reject"]] += r["qty"]
            continue
        assert qty + r["cancelled"] == r["qty"]
        if qty:
            assert r["release_ns"] >= r["decision_ns"] + WAIT
        signed = qty if side == "buy" else -qty
        fee = qty * 1000 * (9 if side == "buy" else 59)
        money(r["fee"], fee / 10**7)
        money(r["gross"], qty * 10)
        fee_units += fee
        prior_cash -= signed * 10 + fee / 10**7
        held[r["code"]] += signed
        if side == "sell":
            old[r["code"]] -= qty
        totals[r["kind"] + "_" + side] += qty
    assert min(old.values()) >= 0 and old == audit["old"]
    assert held == {c: state["shares"].get(c, 0) for c in SEED}
    legs = list(state["legs"].values())
    assert all(x["code"] == X and x["side"] == "sell" for x in legs)
    remaining = sum(x["remaining_shares"] for x in legs)
    reserve = remaining * 11 * 1.00009
    money(entry["metrics"]["reserve"], reserve)
    money(entry["metrics"]["stock_fees"], fee_units / 10**7)
    money(prior_cash, state["free"] + reserve)
    money(state["nav"], prior_cash + sum(held.values()) * 10)
    assert state["base"].get(X, 0) == held[X] + remaining
    assert audit["gap"] == audit["target"] - held[X] - remaining
    assert entry["metrics"]["max_error"] < 1e-6
    audit.update(
        date=entry["date"],
        held=held,
        free=state["free"],
        reserve=reserve,
        unclosed=remaining,
        fee_1e7=fee_units,
        fills=dict(totals),
        opened=opened,
        rejected_shares=dict(reasons),
        max_error=entry["metrics"]["max_error"],
    )
    return prior_cash, held


def compare_accounts(root, revision, mp, setup):
    results = {}
    for arm in ("off", "baseline", "new"):

        def edit(day, packet, arm=arm):
            if day == D:
                packet["ledger"] = {
                    "cash_fen": CASH * 100,
                    "shares": [[A, SEED[X]], [B, SEED[Y]]],
                }
            elif day == E:
                packet["rows"][0]["sellable"] = 600 if arm == "new" else 900
            else:
                packet["rows"][0]["sellable"] = 1000 if arm == "new" else 1100
            packet["rows"][1]["sellable"] = SEED[Y]

        args = setup(root / arm, edit, revision, mp)
        args["enabled"] = arm != "off"
        flow = Continuous(**args)
        days = []
        funds, held = CASH, SEED.copy()
        for day, target in TARGETS.items():
            row = {}
            pin = run.digest(["synthetic", arm, str(day), target])

            def drive(q, release, day=day, arm=arm, row=row):
                assert release.code_day == day
                return session(q, day, arm, row)

            commit = flow.run_day(day, NS, pin, drive)
            row.update(sha256=commit["sha256"], pin=pin)
            funds, held = reconcile(body(args, day), row, funds, held)
            days.append(row)
        assert [r["unclosed"] for r in days] == (
            [300, 100, 0] if arm == "new" else [0] * 3
        )
        replay = Continuous(**args)
        for day, row in zip(TARGETS, days, strict=True):
            check = replay.run_day(day, NS, row["pin"], block)
            assert check["reused"] and check["sha256"] == row["sha256"]
        results[arm] = {"days": days, "reused_days": len(days)}
    major = results["baseline"]["days"][0]["requests"]["major"]
    displaced = results["new"]["days"][0]["requests"]["major"]
    assert major["filled"] == 300 and displaced["reject"] == "insufficient_free_cash"
    assert displaced["filled"] == 0
    for arm, expected in (("off", 0), ("baseline", 100), ("new", 200)):
        first, second, third = results[arm]["days"]
        assert [first["gap"], second["gap"], third["gap"]] == [0, 0, -expected]
        assert third["old"][X] == 0 and third["held"][X] == expected
    first = results["new"]["days"][0]
    assert first["opened"] == {
        "a1": 200,
        "b1": 300,
        "a2": 200,
        "b2": 200,
        "b3": 200,
        "minor": 200,
        "carry": 300,
    }
    attempts = first["requests"]
    assert (
        attempts["early"]["ns"] + 1
        == attempts["b1"]["ns"]
        == attempts["exit-a1"]["terminal_ns"]
    )
    assert attempts["limit"]["cancelled"] == 300
    assert results["new"]["days"][1]["requests"]["partial"]["cancelled"] == 100
    return results
