"""Synthetic directional ownership checks through signed daily checkpoints."""

import pytest
from research.t0_index_alpha.capacity import test_stream

from research.t0_index_alpha.ledger import run
from research.t0_index_alpha.ledger.events import Print, Tape, relay
from research.t0_index_alpha.ledger.tests.test_continuous import (
    ACK,
    LAG,
    NS,
    PIN,
    A,
    Continuous,
    D,
    E,
    F,
    block,
    body,
    inputs,
    marks,
    money,
    opening,
    request,
    trade,
)

CODE = A[1]
WAIT = LAG + ACK
PM = relay.OPEN_PM + 60 * relay.SECOND
LOCK = "overlap_active_lock"


def delayed(i, qty, terminal):
    t = i.decision_ns + LAG
    fee = 9 if i.side == "buy" else 59
    fills = (Print(t - 1, t, t + ACK, qty, 1000, qty * 1000 * fee),) if qty else ()
    return Tape(i.date, i.code, i.side, i.order_id, t, fills, terminal, "terminal")


def test_capped_base(tmp_path, monkeypatch):
    args = inputs(tmp_path, monkeypatch)
    plan = test_stream.inputs(D, opening(D))
    target, cap = plan.target_shares[A], plan.delta[A]
    assert (target, cap) == (5_820_000, 1_000_000)
    steps = []

    def drive(q, _):
        for k in range(6):
            now = NS + k * WAIT
            key = f"base{k}"
            before = q.view(CODE, key)
            gap = target - before["held"]
            qty = min(cap, gap)
            i = request(D, key, "buy", "base", qty, now, leg=key)
            assert not q.send(i, trade)["reject"]
            q.advance(now + WAIT - 1)
            pending = q.view(CODE, key)
            assert pending["opening"] and pending["held"] == before["held"]
            money(pending["frozen"], qty * 10 * 1.00009)
            updates = q.advance(now + WAIT)
            assert updates[-1]["terminal"] and not updates[-1]["cancelled"]
            after = q.view(CODE, key)
            assert not after["opening"] and not q.open_legs()
            assert after["old"] == after["settled"] == 1000
            assert after["held"] == before["held"] + qty
            money(after["free"], 99_990_000 - (after["held"] - 1000) * 10 * 1.00009)
            steps.append(
                {
                    "gap": gap,
                    "available": qty,
                    "confirmed": updates[0]["qty"],
                    "before": before,
                    "pending": pending,
                    "after": after,
                    "next_gap": target - after["held"],
                }
            )
        assert steps[0]["next_gap"] == 4_819_000 and steps[-1]["next_gap"] == 0
        i = request(D, "resell", "sell", "base", 1100, NS + 6 * WAIT, leg="resell")
        assert q.send(i, block)["reject"] == "sellable_limit"
        return marks()

    day = Continuous(**args).run_day(D, NS, PIN, drive)
    assert body(args, D)["state"]["base"][CODE] == target
    (tmp_path / "cap.json").write_bytes(run.encode({"steps": steps, "day": day["sha256"]}))


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("qty", [0, 100, 200])
def test_base_terminal(tmp_path, monkeypatch, side, qty):
    args = inputs(tmp_path, monkeypatch)
    terminal = NS + WAIT + ACK

    def drive(q, _):
        i = request(D, "a", side, "base", 200, leg="a")
        assert not q.send(i, lambda x: delayed(x, qty, terminal))["reject"]
        q.advance(terminal - 1)
        v = q.view(CODE, "a")
        assert v["opening"] and v["held"] == 1000 + (qty if side == "buy" else -qty)
        if side == "buy":
            money(v["frozen"], (200 - qty) * 10 * 1.00009)
        else:
            assert v["old"] == 800
        j = request(D, "b", side, "open", 100, terminal - 1, leg="b")
        assert q.send(j, block)["reject"] == LOCK
        assert q.advance(terminal)[-1]["cancelled"] == 200 - qty
        assert q.view(CODE, "a")["old"] == 1000 - (qty if side == "sell" else 0)
        assert not q.send(request(D, "c", side, "base", 100, terminal, leg="c"), trade)["reject"]
        return marks()

    Continuous(**args, parallel_legs=True).run_day(D, NS, PIN, drive)
    assert not body(args, D)["state"]["legs"]


@pytest.mark.parametrize("parallel", [True, False])
def test_open_terminal_and_sibling(tmp_path, monkeypatch, parallel):
    args = inputs(tmp_path, monkeypatch)
    terminal = NS + 3 * WAIT

    def drive(q, _):
        i = request(D, "a", "buy", "open", 200)
        assert not q.send(i, lambda x: delayed(x, 100, terminal))["reject"]
        if parallel:
            assert not q.send(request(D, "b", "buy", leg="b"), trade)["reject"]
        q.advance(NS + WAIT)
        assert not q.send(request(D, "c", "sell", "close", 100, NS + WAIT), trade)["reject"]
        q.advance(NS + 2 * WAIT)
        assert not q.view(CODE, "a")["confirmed"]
        assert (
            q.send(request(D, "early", "buy", "base", 100, terminal - 1, leg="d"), block)["reject"]
            == LOCK
        )
        assert q.advance(terminal)[-1]["cancelled"] == 100
        now = terminal
        if parallel:
            assert q.send(request(D, "busy", "buy", "base", 100, now, leg="e"), block)["reject"] == LOCK
            assert not q.send(request(D, "exit", "sell", "close", 100, now + 1, leg="b"), trade)[
                "reject"
            ]
            now += WAIT + 1
        assert not q.send(request(D, "next", "buy", "base", 100, now, leg="f"), trade)["reject"]
        return marks()

    Continuous(**args, parallel_legs=parallel).run_day(D, NS, PIN, drive)
    assert not body(args, D)["state"]["legs"]


def test_three_rounds(tmp_path, monkeypatch):
    def edit(day, packet):
        if day == E:
            packet["rows"][0].update(sellable=900, limit_up=12)

    args = inputs(tmp_path, monkeypatch, edit)
    rounds = []
    buy, sell = 10 * 1.00009, 10 * 0.99941
    reserve = 11 * 1.00009

    def drive(q, _):
        old = 1000
        for k, (qty, now, exit_ns) in enumerate(
            [
                (100, NS, NS + WAIT),
                (200, relay.CLOSE_AM - 2 * WAIT, PM + 1),
                (200, PM + 2 * WAIT, PM + 3 * WAIT),
            ]
        ):
            b, s = f"b{k}", f"s{k}"
            q.advance(now)
            before = q.view(CODE, b)
            assert before["old"] == before["settled"] == old
            assert before["held"] == 1000 and not q.open_legs()
            money(before["free"], 99_990_000 - (1000 - old) * (buy - sell))
            sent = []
            for key, side in [(b, "buy"), (s, "sell")]:
                assert not q.send(request(D, key, side, "open", qty, now, leg=key), trade)["reject"]
                sent.append(q.view(CODE, key))
                assert sent[-1]["old"] == old - len(sent) * qty
            old -= 2 * qty
            q.advance(now + WAIT - 1)
            pending = q.view(CODE, b)
            assert pending["old"] == old and not q.open_legs()
            money(pending["frozen"], qty * buy)
            money(pending["reserve"], qty * (reserve - sell))
            money(pending["free"], before["free"] - qty * (buy + reserve - sell))
            reports = q.advance(now + WAIT)
            assert [r["qty"] for r in reports if not r["terminal"]] == [qty, qty]
            opened = q.view(CODE, b)
            assert opened["old"] == old and opened["settled"] == old + qty
            assert opened["held"] == 1000 and opened["confirmed"] == q.view(CODE, s)["confirmed"] == qty
            money(opened["reserve"], qty * reserve)
            money(opened["free"], pending["free"])
            if k == 1:
                for side in ["buy", "sell"]:
                    i = request(D, "overlap" + side, side, ns=PM, leg="other")
                    assert q.send(i, block)["reject"] == LOCK
            assert not q.send(request(D, "close" + b, "sell", "close", qty, exit_ns, leg=b), trade)[
                "reject"
            ]
            assert not q.send(
                request(D, "close" + s, "buy", "close", qty, exit_ns, leg=s),
                lambda x, n=100 if k == 2 else qty: trade(x, qty=n),
            )["reject"]
            q.advance(exit_ns + WAIT - 1)
            exiting = q.view(CODE, b)
            assert exiting["closing"] and exiting["confirmed"] == qty
            money(exiting["free"], opened["free"])
            money(exiting["reserve"], qty * reserve)
            q.advance(exit_ns + WAIT)
            after = q.view(CODE, s)
            remaining = 100 if k == 2 else 0
            assert after["old"] == after["settled"] == old
            assert after["held"] == 1000 - remaining and after["confirmed"] == remaining
            money(after["reserve"], remaining * reserve)
            money(
                after["free"],
                before["free"] + 2 * qty * sell - (2 * qty - remaining) * buy - remaining * reserve,
            )
            rounds.append(
                {
                    "requested_each": qty,
                    "eligible_old": before["old"],
                    "before": before,
                    "after_buy_send": sent[0],
                    "after_sell_send": sent[1],
                    "pending": pending,
                    "opened": opened,
                    "opened_each": qty,
                    "opened_gross": 20 * qty,
                    "exit_pending": exiting,
                    "after": after,
                    "unclosed": remaining,
                    "next_old": old,
                    "next_free": after["free"],
                }
            )
        assert (
            q.send(request(D, "again", ns=exit_ns + WAIT, leg="more"), block)["reject"]
            == "sellable_limit"
        )
        return marks()

    carry = {}

    def repair(q, _):
        v = q.view(CODE, "s2")
        assert v["old"] == 900 and v["confirmed"] == 100
        carry["before_repair"] = v
        money(v["reserve"], 1200 * 1.00009)
        assert q.send(request(E, "busy", leg="new"), block)["reject"] == LOCK
        assert not q.send(request(E, "repair", "buy", "repair", ns=NS + 1, leg="s2"), trade)["reject"]
        q.advance(NS + WAIT)
        assert q.view(CODE, "s2")["confirmed"] == 100
        q.advance(NS + WAIT + 1)
        v = q.view(CODE, "s2")
        assert not q.open_legs() and v["old"] == 900 and v["held"] == 1000
        money(v["reserve"], 0)
        money(v["free"], 99_990_000 - 1000 * (buy - sell))
        carry["repaired"] = v
        return marks()

    def next_day(q, _):
        carry["next_day"] = q.view(CODE, "s2")
        assert carry["next_day"]["old"] == 1000
        return marks()

    flow = Continuous(**args)
    first = flow.run_day(D, NS, PIN, drive)
    assert body(args, D)["state"]["legs"]["s2"]["remaining_shares"] == 100
    with monkeypatch.context() as mp:

        def interrupt(*_):
            raise OSError("interrupt")

        mp.setattr(run.os, "replace", interrupt)
        with pytest.raises(OSError, match="interrupt"):
            flow.run_day(E, NS, PIN, repair)
    assert not (args["output"] / f"{E}.json").exists()
    flow = Continuous(**args)
    assert flow.run_day(D, NS, PIN, block)["reused"]
    chain = [
        first["sha256"],
        flow.run_day(E, NS, PIN, repair)["sha256"],
        flow.run_day(F, NS, PIN, next_day)["sha256"],
    ]
    replay = Continuous(**args)
    for day, digest in zip((D, E, F), chain, strict=True):
        item = replay.run_day(day, NS, PIN, block)
        assert item["reused"] and item["sha256"] == digest
    (tmp_path / "rounds.json").write_bytes(
        run.encode({"rounds": rounds, "carry": carry, "reused": chain})
    )


@pytest.mark.parametrize(("side", "opposite"), [("buy", "sell"), ("sell", "buy")])
def test_exit_terminal(tmp_path, monkeypatch, side, opposite):
    args = inputs(tmp_path, monkeypatch)
    terminal = NS + 2 * WAIT + ACK

    def drive(q, _):
        assert not q.send(request(D, "open", side), trade)["reject"]
        i = request(D, "exit", opposite, "close", ns=NS + WAIT)
        assert not q.send(i, lambda x: delayed(x, 100, terminal))["reject"]
        q.advance(terminal - 1)
        v = q.view(CODE, "a")
        assert v["closing"] and v["confirmed"] == 0
        assert q.send(request(D, "busy", side, ns=terminal - 1, leg="b"), block)["reject"] == LOCK
        assert q.advance(terminal)[-1]["cancelled"] == 0
        assert not q.send(request(D, "next", side, ns=terminal, leg="b"), trade)["reject"]
        return marks()

    Continuous(**args).run_day(D, NS, PIN, drive)
    assert set(body(args, D)["state"]["legs"]) == {"b"}
