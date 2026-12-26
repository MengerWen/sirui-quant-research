"""Synthetic only. Use the pinned producer and ledger without editing either."""

from dataclasses import replace

import pytest

from research.t0_index_alpha.factor import reserve, tail_plan
from research.t0_index_alpha.ledger import account, events, run

from ..after.launch import encode, sha
from .adapter import MODES, Account, Evidence, frozen, run_day, validate

D = "2025-09-03"
A, B, C = "000001", "000002", "000003"
S = 10**9
AM = reserve.rule.TIMES[1]
PM = next(t for t in reserve.rule.TIMES if t >= 13 * 3600 * S)
END = 689 * 60 * S
BUD = 300000000


def plan(items, day=D):
    rows = []
    for i, (code, t, side, q) in enumerate(items):
        rows.append(
            {
                "id": str(i),
                "market": "XSHE",
                "code": code,
                "board": "main",
                "side": side,
                "ns": t,
                "available": t - 2,
                "bid": 999,
                "ask": 1000,
                "upper": 1100,
                "demand": q,
                "resid": 221 if side == "sell" else -221,
            }
        )
    free = reserve.rule.allocate(rows)
    source = {
        "day": day,
        "requests": rows,
        "free_fen": free,
        "live": False,
        "confirmed_stock": None,
        "confirmed_credit": None,
    }
    return tail_plan.prepare(day, reserve.freeze(day, source), True)


def session(day=D):
    return account.Day(
        day,
        {k: 11.0 for k in (A, B, C)},
        {k: 9.0 for k in (A, B, C)},
        {k: 10.0 for k in (A, B, C)},
    )


def seed():
    return account.initial(
        account.Seed(
            3000000.0,
            {A: 400000, B: 400000, C: 8900000},
            {A: 10.0, B: 10.0, C: 10.0},
            0.00009,
            0.00059,
        )
    )


def evidence(day, m, c, l, s, t):
    return Evidence(
        day,
        m,
        c,
        l,
        s,
        t,
        t - 10,
        t - 1,
        "2025-09-02",
        "0",
        "a" * 64,
        1000 if s == "buy" else 999,
    )


def tape(i, n=None, delay=50000000):
    n = i.qty if n is None else n
    a = i.decision_ns + 3 * S
    ack = a + 2 + delay
    px = round(i.limit * 100)
    fills = (
        (
            events.Print(
                a + 1, a + 2, ack, n, px, n * px * (9 if i.side == "buy" else 59)
            ),
        )
        if n
        else ()
    )
    return events.Tape(
        i.date,
        i.code,
        i.side,
        i.order_id,
        a,
        fills,
        ack,
        "filled" if n == i.qty else "cancel",
    )


def apply(doc, mode="relay", ev=evidence, exe=tape):
    return run_day(doc, seed(), session(), seed()["shares"], BUD, mode, ev, exe)


def test_offline_and_binding(tmp_path):
    doc = plan([(A, AM, "sell", 100)])
    assert not apply(doc, ev=lambda *_: None)["orders"]
    path = tmp_path / "join" / (D + ".json")
    path.parent.mkdir()
    run.publish(
        path, {"pins": {"day": D, "protocol": "p", "parent": "q"}, "result": doc}
    )
    bd = {
        "days": [D],
        "arms": [list(reserve.ARMS[i]) for i in tail_plan.INDEX],
        "chain": {D: [sha(path.read_bytes())]},
        "protocol": "p",
        "parent": {D: ["q"]},
    }
    assert frozen(tmp_path, sha(encode(bd)), bd, D) == doc
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError):
        frozen(tmp_path, sha(encode(bd)), bd, D)


@pytest.mark.parametrize("budget", reserve.BUDGETS)
def test_modes(budget):
    doc = plan(
        [(A, AM, "sell", 200000), (B, AM, "buy", 150000), (C, PM, "sell", 100000)]
    )

    def invoke(m):
        return run_day(
            doc, seed(), session(), seed()["shares"], budget, m, evidence, tape
        )

    out = {m: invoke(m) for m in MODES}
    for v in out.values():
        assert v["max_error"] < 1e-5
    for m in ("solo", "both"):
        assert all(t["sent"] == t["frozen_qty"] for t in out[m]["trace"])
    assert out["relay"]["released_1e7"] > 0
    assert out["isolated"]["released_1e7"] == 0
    assert sum(t["sent"] for t in out["relay"]["trace"]) > sum(
        t["sent"] for t in out["isolated"]["trace"]
    )
    assert out["relay"] == invoke("relay")


def test_ack_old_and_cash():
    x = plan([(A, AM, "buy", 100)])["orders"][0]
    q = Account(seed(), session(), {A: 100}, BUD, "relay")
    q.submit(x, True, AM, 0, evidence, tape)
    assert q.q.view(A, "0")["old"] == 0
    q.submit(x, False, END, 0, evidence, tape)
    q.advance(END + 3 * S + 2 + 49999999)
    assert q.released == 0
    q.advance(END + 3 * S + 2 + 50000000)
    assert q.released == 99900 * 99941
    assert q.q.view(A, "0")["old"] == 0
    assert not q.finish()["state"]["legs"]


def test_sale_pending_missing_and_carry():
    doc = plan([(A, AM, "sell", 200)])
    q = Account(seed(), session(), {A: 200}, BUD, "relay")
    q.submit(doc["orders"][0], True, AM, 0, evidence, tape)
    q.advance(AM + 5 * S)
    assert q.q.view(A, "0")["reserve"] == pytest.approx(2200.198)
    assert q.balance == BUD * 100000 - 220020 * 100000
    assert q.released == 0
    out = apply(doc, exe=lambda i: tape(i, 100) if i.kind == "close" else tape(i))
    assert out["state"]["legs"]["0"]["remaining_shares"] == 100
    nextday = Account(out["state"], session("2025-09-04"), {A: 100}, BUD, "relay")
    assert nextday.q.view(A, "0")["reserve"] == pytest.approx(1100.099)
    assert nextday.finish()["state"]["legs"]["0"]["remaining_shares"] == 100
    missing = apply(doc, exe=lambda i: None)
    assert missing["released_1e7"] == 0 and missing["state"] is None


def test_quote_and_tape():
    doc = plan([(A, AM, "buy", 100)])

    def changed(**kw):
        return lambda *args: replace(evidence(*args), **kw)

    assert not apply(doc, ev=changed(price=None))["orders"]
    with pytest.raises(ValueError):
        apply(doc, ev=changed(code=B))
    with pytest.raises(ValueError):
        apply(doc, ev=changed(ready=AM + 1))
    with pytest.raises(ValueError):
        apply(doc, exe=lambda i: replace(tape(i), code=B))
    x = apply(doc)
    y = apply(doc, exe=lambda i: tape(i, 0))
    assert x["trace"][0] == y["trace"][0]
    assert not y["state"]["legs"]
    doc["orders"][0]["arms"][2][0] += 100
    with pytest.raises(ValueError):
        validate(D, doc)


def test_same_stock_and_next_ticket():
    q = Account(seed(), session(), {A: 299900, B: 100, C: 100}, BUD, "relay")
    x = plan([(A, AM, "buy", 299900)])["orders"][0]
    q.submit(x, True, AM, 0, evidence, tape)
    q.submit(x, False, END, 0, evidence, tape)
    ack = END + 3 * S + 2 + 50000000

    def attempt(c, t, seq):
        new = plan([(c, PM, "buy", 100)])["orders"][0]
        new["pre"].update(id=str(seq), ns=t, available=t - 2)
        q.submit(new, True, t, seq, evidence, tape)
        return q.trace[-1]

    assert attempt(B, ack - 1, 1)["reason"] == "cash"
    assert attempt(C, ack, 2)["sent"] == 100
    assert attempt(A, ack, 3)["reason"] == "old"
    assert q.finish()["state"]["shares"][C] == 8900100


def test_no_credit_without_closed_leg():
    doc = plan([(A, AM, "sell", 300000), (B, PM, "buy", 20000)])

    def one(i):
        if i.kind == "close":
            return None
        return tape(i)

    result = apply(doc, exe=one)
    assert result["released_1e7"] == 0 and result["state"] is None
    assert result["trace"][2]["sent"] == 0
    assert apply(doc)["trace"][2]["sent"] > 0
    partial = apply(doc, exe=lambda i: tape(i, 100) if i.kind == "close" else tape(i))
    assert 0 < partial["trace"][2]["sent"] < 20000


def test_gap_and_unknown():
    doc = plan([(A, AM, "sell", 100)])

    def no_exit(*args):
        return None if args[-1] == END else evidence(*args)

    r = apply(doc, ev=no_exit)
    assert r["released_1e7"] == 0 and r["state"]["legs"]["0"]["remaining_shares"] == 100
    assert r["trace"][-1]["reason"] == "missing_evidence"
    with pytest.raises(ValueError):
        apply(doc, exe=lambda i: tape(i, delay=49999999))


def test_daily_reader_gate_and_resume(tmp_path):
    from datetime import date, timedelta

    from .adapter import consume

    base = date(2024, 8, 7)
    days = [
        str(base + timedelta(days=i))
        for i in range(152)
        if (base + timedelta(days=i)).weekday() < 5
    ][:104]
    bd = {
        "days": days,
        "pilot": days[:4],
        "arms": [list(reserve.ARMS[i]) for i in tail_plan.INDEX],
        "protocol": "p",
        "chain": {},
        "parent": {},
    }
    (tmp_path / "join").mkdir()
    for n, d in enumerate(days):
        size = (68 + int(n == 0)) if n < 4 else (56 + int(n < 75))
        doc = plan(
            [
                (str(100 + i).zfill(6), AM, "buy" if i % 2 else "sell", 100)
                for i in range(size)
            ],
            d,
        )
        path = tmp_path / "join" / (d + ".json")
        run.publish(
            path, {"pins": {"day": d, "protocol": "p", "parent": "q"}, "result": doc}
        )
        bd["chain"][d] = [sha(path.read_bytes())]
        bd["parent"][d] = ["q"]

    def check(gate=None):
        return consume(bd, sha(encode(bd)), tmp_path, gate, "rev", "deps", tmp_path)

    gate = check()
    assert check() == gate
    with pytest.raises(ValueError):
        check("0" * 64)
    assert check(gate) == check(gate)
