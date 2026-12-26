"""Synthetic-only vertical assertions, run by test_pinned in a clean interpreter."""

import json
import sys
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import pytest
from research.t0_index_alpha.ledger.tests.test_continuous import (
    ACK,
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
    init,
    inputs,
    marks,
    opening,
    request,
    trade,
)

from research.t0_index_alpha.capacity import stream, test_stream
from research.t0_index_alpha.join.obligations import TargetOrders
from research.t0_index_alpha.join.obligations.competition import compare_accounts
from research.t0_index_alpha.join.prints import fill
from research.t0_index_alpha.ledger import continuous, run
from research.t0_index_alpha.ledger.events import Tape

FIRST = NS + LAG + ACK
END = FIRST + 100_000_000
CODE = A[1]


def cash(actual, expected):
    assert abs(actual - expected) <= 1e-6, (actual, expected)


def tape(i, first, last=0):
    t = i.decision_ns + LAG
    fills = [fill(i.side, t, first, 1000)]
    if last:
        fills.append(fill(i.side, t + END - FIRST, last, 1000))
    return Tape(
        i.date,
        i.code,
        i.side,
        i.order_id,
        t,
        tuple(fills),
        t + ACK + END - FIRST,
        "filled" if first + last == i.qty else "cancel",
    )


def setup(root, edit, revision, mp):
    root.mkdir()
    args = inputs(root, mp, edit)
    doc = opening(D)
    edit(D, doc)
    owned = init(doc)
    return dict(
        args, ownership=owned, ownership_pin=run.digest(owned), revision=revision
    )


def base(day, key, ns, side="buy", qty=100):
    return request(day, key, side, "base", qty, ns, leg=key)


def carry(root, revision, mp, last):
    # A fixed synthetic mandate. Only the initial settled inventory is a Carry.
    def edit(day, packet):
        packet["release"]["weights_ppb"] = [[A, 103100], [B, 999896900]]
        if day != D:
            packet["rows"][0].update(halted=day == E, sellable=0 if day == E else 900)

    args = setup(root, edit, revision, mp)
    doc = opening(D)
    edit(D, doc)
    initial = test_stream.inputs(D, doc)
    assert not initial.issues and initial.target_shares[A] == 1000
    assert initial.delta[A] == 0
    source = run.digest(["synthetic", last, initial.target_shares[A]])
    prefix = []

    def drive(q, release):
        day = release.code_day
        writer = TargetOrders(q, initial.target_shares)
        if day == D:
            assert writer.send(request(D, "sell"), trade)["sent"] == 100
            writer.advance(FIRST)
            cash(q.view(CODE, "a")["reserve"], 1100.099)
            assert writer.gap(A) == {
                "target": 1000,
                "held": 900,
                "repair": 100,
                "pending": 0,
                "gap": 0,
            }
            return marks()
        v = q.view(CODE, "a")
        assert v["held"] == 900 and v["confirmed"] == 100
        cash(v["reserve"], 1100.099)
        fix = request(day, "fix", "buy", "repair")
        if day == E:
            assert v["suspended"] and v["old"] == 0
            assert writer.send(fix, block)["reject"] == "suspended"
            assert writer.send(base(E, "top", NS), block)["reject"] == "suspended"
            return marks()
        assert not v["suspended"] and v["old"] == 900
        assert writer.send(replace(fix, limit=12), block)["reject"] == "price_limit"
        assert writer.send(base(F, "top", NS), block)["reject"] == "no_net_demand"
        retry = replace(fix, decision_ns=NS + 1, order_id="retry")
        assert writer.send(retry, lambda i: tape(i, 40, last))["sent"] == 100
        for ns, held in [
            (NS + 1, 900),
            (FIRST, 900),
            (FIRST + 1, 940),
            (END + 1, 940 + last),
        ]:
            result = writer.send(base(F, str(ns), ns), block)
            assert result["sent"] == result["gap"] == 0
            assert result["held"] == held and result["repair"] == 1000 - held
            v = q.view(CODE, "a")
            assert v["closing"] == (ns < END + 1)
            cash(v["reserve"], (1000 - held) * 11 * 1.00009)
            if ns < END + 1:
                prefix.append([v, result])
        return marks()

    # Reopen from disk with a live obligation, then simulate a failed atomic day commit.
    a = Continuous(**args)
    head = a.run_day(D, NS, source, drive)
    with (
        patch.object(run.os, "replace", side_effect=OSError("stop")),
        pytest.raises(OSError),
    ):
        a.run_day(E, NS, source, drive)
    assert not (args["output"] / f"{E}.json").exists()
    b = Continuous(**args)
    assert b.run_day(D, NS, source, block)["sha256"] == head["sha256"]
    commits = [head] + [b.run_day(day, NS, source, drive) for day in (E, F)]
    assert max(c["metrics"]["max_error"] for c in commits) < 1e-6
    for day in (D, E):
        assert body(args, day)["state"]["legs"]["a"]["remaining_shares"] == 100
    state = body(args, F)["state"]
    assert state["shares"] == {CODE: 940 + last} and state["base"] == {CODE: 1000}
    assert sum(x["remaining_shares"] for x in state["legs"].values()) == 60 - last
    cash(
        state["free"] + commits[-1]["metrics"]["reserve"],
        99990000 + 1000 * 0.99941 - (40 + last) * 10 * 1.00009,
    )
    rows = body(args, F)["orders"]
    assert len(rows) == 2 and rows[0]["reject"] == "price_limit"
    assert rows[1]["confirmed_qty"] == 40 + last and rows[1]["cancelled"] == 60 - last
    resume = []
    for _ in range(2):
        flow = Continuous(**args)
        recovered = [flow.run_day(day, NS, source, block) for day in (D, E, F)]
        assert recovered == [dict(c, reused=True) for c in commits]
        resume.append(len(recovered))
    with pytest.raises(ValueError, match="changed input"):
        Continuous(**args).run_day(D, NS, run.digest("changed"), block)
    return {
        "prefix_sha256": run.digest(prefix),
        "resume_days": resume,
        "checkpoints": [c["sha256"] for c in commits],
        "final_held": 940 + last,
        "residual": 60 - last,
        "reserve": [c["metrics"]["reserve"] for c in commits],
        "max_error": max(c["metrics"]["max_error"] for c in commits),
    }


def rebalance(root, revision, mp, side):
    sign = 1 if side == "buy" else -1
    target = 1000 + sign * 200

    def edit(day, packet):
        if day != D:
            packet["rows"][0]["sellable"] = 1000 - sign * 100

    args = setup(root, edit, revision, mp)
    flow = Continuous(**args)
    source = run.digest(["repair and rebalance", side, target])

    def enter(q, _):
        writer = TargetOrders(q, {A: 1000})
        first = request(D, "enter", "sell" if sign == 1 else "buy")
        missing = replace(base(D, "unknown", NS), code=B[1], exchange=B[0])
        assert writer.send(missing, block)["reject"] == "missing_target"
        assert writer.send(first, trade)["sent"] == 100
        return marks()

    def adjust(q, _):
        writer = TargetOrders(q, {A: target})
        assert writer.send(request(E, "fix", side, "repair"), trade)["sent"] == 100
        before = writer.gap(A)
        assert before == {
            "target": target,
            "held": 1000 - sign * 100,
            "repair": sign * 100,
            "pending": 0,
            "gap": sign * 200,
        }
        # The child's request can exceed the net gap. A later cancel releases only its remainder.
        accepted = writer.send(base(E, "adjust", NS, side, 300), lambda i: tape(i, 100))
        assert accepted["sent"] == 200
        for ns, pending in [
            (NS + 1, 200),
            (FIRST - 1, 200),
            (FIRST, 100),
            (END - 1, 100),
        ]:
            check = writer.send(base(E, str(ns), ns, side), block)
            assert check["sent"] == check["gap"] == 0
            assert check["pending"] == sign * pending
            assert check["repair"] == (sign * 100 if ns < FIRST else 0)
        assert writer.advance(END)[-1]["cancelled"] == 100
        assert writer.gap(A)["gap"] == sign * 100
        assert writer.send(base(E, "retry", END, side, 200), trade)["sent"] == 100
        writer.advance(END + LAG + ACK)
        assert writer.gap(A) == {
            "target": target,
            "held": target,
            "repair": 0,
            "pending": 0,
            "gap": 0,
        }
        return marks()

    flow.run_day(D, NS, source, enter)
    last = flow.run_day(E, NS, source, adjust)
    closing = body(args, E)
    state = closing["state"]
    assert not state["legs"] and state["shares"] == state["base"] == {CODE: target}
    assert [
        (i["kind"], i["qty"], i["confirmed_qty"], i["cancelled"])
        for i in closing["orders"]
    ] == [("repair", 100, 100, 0), ("base", 200, 100, 100), ("base", 100, 100, 0)]
    cash(last["metrics"]["reserve"], 0)
    fee = 2000 * (0.00009 if sign == 1 else 0.00059)
    cash(state["free"], 99990000 - 0.68 - sign * 2000 - fee)
    return {
        "target": target,
        "held": state["shares"][CODE],
        "sha256": last["sha256"],
        "repair": 100,
        "base_fills": [100, 100],
        "base_cancelled": 100,
        "fees": 0.68 + fee,
    }


def relay_cash(root, revision, mp):
    def edit(day, packet):
        if day == D:
            packet["ledger"] = {"cash_fen": 301000, "shares": [[A, 1000], [B, 9998699]]}
        packet["rows"][1]["sellable"] = 9998699

    args = setup(root, edit, revision, mp)
    assert ACK == 50_000_000

    def drive(q, _):
        w = TargetOrders(q, {A: 1000, B: 9998899})
        assert w.send(request(D, "entry", "buy", qty=300), trade)["sent"] == 300
        exit_order = request(D, "exit", "sell", "close", 300, FIRST)
        assert w.send(exit_order, trade)["sent"] == 300
        deadline = FIRST + LAG + ACK
        child = replace(
            base(D, "early", deadline - 1, qty=200), exchange=B[0], code=B[1]
        )
        assert w.send(child, block)["reject"] == "insufficient_free_cash"
        cash(q.view(CODE, "a")["free"], 9.73)
        assert w.gap(B)["pending"] == 0 and w.gap(A)["gap"] == 0
        later = replace(child, decision_ns=deadline, order_id="relay", event_id="relay")
        assert w.send(later, trade)["sent"] == 200
        cash(q.view(CODE, "a")["free"], 9.73 + 3000 * 0.99941 - 2000 * 1.00009)
        return marks()

    day = Continuous(**args).run_day(D, NS, run.digest("relay"), drive)
    final = body(args, D)["state"]
    assert final["shares"] == {CODE: 1000, B[1]: 9998899}
    cash(final["free"], 3010 - 3000 * 0.00068 - 2000 * 1.00009)
    return {
        "sha256": day["sha256"],
        "ack_ns": ACK,
        "before_sent": 0,
        "after_sent": 200,
        "free": final["free"],
    }


def order_cap(root, revision, mp):
    opening_state = test_stream.inputs(D, opening(D))
    target = opening_state.target_shares[A]
    cap = opening_state.delta[A]
    assert target == 5820000 and cap == 1000000

    expected = [cap] * 5 + [819000]

    def drive(q, _):
        w = TargetOrders(q, opening_state.target_shares)
        for k, qty in enumerate(expected):
            ns = NS + k * (LAG + ACK)
            key = f"base{k}"
            before = w.gap(A)
            assert before["gap"] == target - 1000 - k * cap
            assert w.send(base(D, key, ns, qty=target), trade)["sent"] == qty
            w.advance(ns + LAG + ACK - 1)
            pending = w.gap(A)
            assert pending["pending"] == qty and pending["held"] == before["held"]
            cash(q.view(CODE, key)["frozen"], qty * 10 * 1.00009)
            updates = w.advance(ns + LAG + ACK)
            assert updates[-1]["terminal"] and not updates[-1]["cancelled"]
            assert w.gap(A)["gap"] == pending["gap"] == before["gap"] - qty
            assert q.view(CODE, key)["old"] == 1000
        assert w.gap(A)["gap"] == w.gap(A)["pending"] == 0
        return marks()

    def raw(q, _):
        for k, qty in enumerate(expected):
            ns = NS + k * (LAG + ACK)
            assert not q.send(base(D, f"base{k}", ns, qty=qty), trade)["reject"]
            assert q.advance(ns + LAG + ACK)[-1]["terminal"]
        return marks()

    args = setup(root, lambda *_: None, revision, mp)
    source = run.digest([cap, target])
    day = Continuous(**args).run_day(D, NS, source, drive)
    direct = dict(args, output=root / "direct")
    control = Continuous(**direct).run_day(D, NS, source, raw)
    assert day["sha256"] == control["sha256"]
    closing = body(args, D)
    state = closing["state"]
    assert [i["confirmed_qty"] for i in closing["orders"]] == expected
    assert all(not i["reject"] and not i["cancelled"] for i in closing["orders"])
    assert state["shares"][CODE] == state["base"][CODE] == target
    cash(state["free"], 99990000 - 10 * (target - 1000) * 1.00009)
    return {
        "children": expected,
        "old": 1000,
        "target": target,
        "cap": cap,
        "held": state["shares"][CODE],
        "remaining": target - state["shares"][CODE],
        "second_reject": closing["orders"][1]["reject"],
        "direct_ledger_sha256": control["sha256"],
        "sha256": day["sha256"],
    }


def opposing(root, revision, mp):
    def edit(day, packet):
        if day != D:
            packet["rows"][0]["sellable"] = 900

    args = setup(root, edit, revision, mp)
    flow = Continuous(**args)
    source = run.digest(["opposed", 800])

    def enter(q, _):
        assert TargetOrders(q, {A: 1000}).send(request(D, "sell"), trade)["sent"] == 100
        return marks()

    def adjust(q, _):
        w = TargetOrders(q, {A: 800})
        assert w.send(request(E, "fix", "buy", "repair"), trade)["sent"] == 100
        assert w.gap(A)["gap"] == -200
        assert w.send(base(E, "wrong", NS), block)["reject"] == "no_net_demand"
        assert w.send(base(E, "reduce", FIRST, "sell", 300), trade)["sent"] == 200
        w.advance(FIRST + LAG + ACK)
        assert w.gap(A)["gap"] == 0
        return marks()

    flow.run_day(D, NS, source, enter)
    last = flow.run_day(E, NS, source, adjust)
    state = body(args, E)["state"]
    assert not state["legs"] and state["shares"] == state["base"] == {CODE: 800}
    cash(state["free"], 99990000 - 0.68 + 2000 * 0.99941)
    return {"held": 800, "repair_buy": 100, "base_sell": 200, "sha256": last["sha256"]}


def raw_gap_control(root, revision, mp):
    """Two independently legal buys against the same 100-share shortfall."""

    def edit(day, packet):
        if day != D:
            packet["rows"][0]["sellable"] = 900

    def enter(q, _):
        assert not q.send(request(D, "sell"), trade)["reject"]
        return marks()

    def adjust(q, _):
        gap = 1000 - q.view(CODE, "a")["held"]
        assert gap == 100
        assert not q.send(request(E, "fix", "buy", "repair"), trade)["reject"]
        assert not q.send(base(E, "top", NS, qty=gap), trade)["reject"]
        return marks()

    args = setup(root, edit, revision, mp)
    flow = Continuous(**args)
    source = run.digest("synthetic raw gap control")
    flow.run_day(D, NS, source, enter)
    last = flow.run_day(E, NS, source, adjust)
    state = body(args, E)["state"]
    assert state["shares"][CODE] == 1100
    cash(state["free"], 99990000 + 1000 * 0.99941 - 2000 * 1.00009)
    return {"target": 1000, "held": 1100, "sha256": last["sha256"]}


def main(root, pins):
    loaded = {}
    for name, module in [("ledger", continuous), ("capacity", stream)]:
        assert (
            Path(module.__file__).resolve().parent
            == root / "research/t0_index_alpha" / name
        )
        directory = Path(module.__file__).resolve().parent
        for key, mod in tuple(sys.modules.items()):
            if key.startswith(f"research.t0_index_alpha.{name}") and getattr(
                mod, "__file__", None
            ):
                path = Path(mod.__file__).resolve()
                assert path.is_relative_to(directory)
                loaded[key] = sha256(path.read_bytes()).hexdigest()
    sources = {
        f.name: sha256(f.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        for f in Path(__file__).parent.glob("*.py")
    }
    repo = Path(__file__).resolve().parents[4]
    for relative in (
        "research/t0_relay_ledger/dynamic_t1_ledger.py",
        "research/t0_wave4_joint_oof/continuous_sizing.py",
        "research/t0_index_alpha/join/prints.py",
    ):
        sources[relative] = sha256(
            (repo / relative).read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest()
    revision = run.digest([pins, sources])
    with pytest.MonkeyPatch.context() as mp:
        partial = carry(root / "partial", revision, mp, 0)
        full = carry(root / "full", revision, mp, 60)
        assert partial["prefix_sha256"] == full["prefix_sha256"]
        report = {
            "synthetic": True,
            "formal_admission": False,
            "pins": pins,
            "loaded_sha256": loaded,
            "sources": sources,
            "partial": partial,
            "full": full,
            "buy": rebalance(root / "buy", revision, mp, "buy"),
            "sell": rebalance(root / "sell", revision, mp, "sell"),
            "raw_gap_control": raw_gap_control(root / "control", revision, mp),
            "opposed": opposing(root / "opposed", revision, mp),
            "relay": relay_cash(root / "relay", revision, mp),
            "competition": compare_accounts(root, revision, mp, setup),
            "order_cap": order_cap(root / "cap", revision, mp),
            "resume_days": full["resume_days"],
        }
    report["blockers"] = []
    (root / "receipt.json").write_bytes(run.encode(report))


if __name__ == "__main__":
    main(Path(sys.argv[1]), json.loads(sys.argv[2]))
