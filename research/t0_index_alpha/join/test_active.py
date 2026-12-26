"""Native service tests. Every match here goes through the compiled exec kernel."""

import json
from dataclasses import replace

import pytest

from research.t0_index_alpha.ledger import account, events, run
from research.t0_index_alpha.ledger.__main__ import order

from . import __main__ as sim
from . import active
from . import native_gate as g
from .session import AccountDay, freeze

D = g.D0
ACK = sim.OPEN + events.LAG + events.relay.DEFAULT_ACK_LAG_NS


@pytest.fixture(scope="module")
def engine():
    with active.worker() as w:
        yield w


@pytest.mark.parametrize("side,best,step", [("buy", 1000, 1), ("sell", 999, -1)])
def test_limited_depth_survives_for_a_later_order(engine, side, best, step):
    calls = []

    def feed(*key):
        calls.append(key)
        yield g.book(key, sim.OPEN)

    factory = engine.day(D, feed)
    a, b = factory(), factory()
    child = replace(order("first", side, qty=500), limit=best / 100)

    def submit(executor, oid, k):
        tape = executor(replace(child, order_id=oid, limit=(best + k * step) / 100))
        assert tape.order_id == oid and tape.arrival_ns == sim.OPEN + events.LAG
        return [(f.cents, f.qty) for f in tape.fills]

    assert submit(a, "blocked", -1) == []
    assert submit(a, "first", 0) == [(best, 200)]
    assert submit(a, "same", 0) == []
    assert submit(a, "relaxed", 1) == [(best + step, 300)]
    assert submit(b, "first", 1) == [(best, 200), (best + step, 300)]
    assert len(calls) == 1
    # A different exchange and symbol gets a different native account.
    other = a(replace(child, exchange="XSHE", code=sim.A, order_id="elsewhere"))
    assert other.fills[0].qty == 200 and len(calls) == 2
    tomorrow = engine.day(g.D1, feed)()
    with pytest.raises(ValueError, match="inactive date"):
        a(child)
    assert tomorrow(replace(child, date=g.D1)).fills[0].qty == 200


def test_admission_firewall_and_invalid_books(engine):
    def forbidden(*key):
        pytest.fail("read before admission")

    with pytest.raises(ValueError, match="development"):
        engine.day("2025-10-01", forbidden)
    s = g.session(engine, D, [], forbidden)
    exe = s.new_executor()
    i = order("guard", "buy", code=sim.A)
    for change in ({"passive": True}, {"source_received_ns": 0}, {"limit": 10.001}):
        with pytest.raises(ValueError):
            exe(replace(i, **change))
    with pytest.raises(ValueError, match="fee rates"):
        AccountDay(account.initial(sim.SEED), s, exe, "CSI2000")
    with pytest.raises(ValueError, match="execution path"):
        AccountDay(account.initial(g.SEED), s, exe, "CSI2000", passive=True)
    day = AccountDay(account.initial(g.SEED), replace(s, flatten=()), exe, "CSI2000")
    previous = engine.requests
    assert day.send(replace(i, source_received_ns=0)) == "missing_evidence"
    assert day.send(replace(i, order_id="lot", event_id="lot", qty=55)) == "lot"
    assert engine.requests == previous
    assert [o["reject"] for o in day.run({})["orders"]] == ["missing_evidence", "lot"]

    def invalid(*key):
        yield replace(g.book(key, sim.OPEN), ask_total=1)

    tape = engine.day(D, invalid)()(i)
    assert (
        tape.reason == "no_fresh_book"
        and not tape.fills
        and tape.book_received_ns is None
    )

    def wrong(*key):
        yield replace(g.book(key, sim.OPEN), date=g.D1)

    with pytest.raises(ValueError, match="partition"):
        engine.day(D, wrong)()(i)


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_fill_clock_is_not_spending_power(engine, side):
    code = sim.A if side == "buy" else sim.B
    s = g.session(engine, D, [])
    day = AccountDay(
        account.initial(g.SEED), replace(s, flatten=()), s.new_executor(), "CSI2000"
    )
    child = replace(order("entry", side, code=code, qty=900), limit=g.LIMIT[side] / 100)

    def view():
        return day.queue.view(code, child.leg_id)

    assert day.send(child) == ""
    frozen = view()
    day.close(ACK - 1, s.quotes[sim.OPEN])
    assert day.held[code] == g.SEED.shares[code] and view()["free"] == frozen["free"]
    assert not day.acknowledgements and view()["closable"] == 0
    reports = day.advance(ACK)
    assert [r["qty"] for r in reports if not r["terminal"]] == [200, 300]
    assert reports[-1]["cancelled"] == 400 and view()["closable"] == 500
    assert view()["reserve"] == pytest.approx(
        500 * 11 * 1.00009 if side == "sell" else 0, abs=1e-7, rel=0
    )
    day.close(sim.EXIT, s.quotes[sim.EXIT])
    exit_ack = sim.EXIT + events.LAG + 50_000_000
    balance = view()["free"]
    day.advance(exit_ack - 1)
    assert view()["free"] == balance and view()["confirmed"] == 500
    day.advance(exit_ack)
    if side == "buy":
        assert view()["free"] == pytest.approx(
            balance + (300 * 10 + 200 * 9.99) * 0.99941, abs=1e-7, rel=0
        )
    else:
        assert view()["reserve"] == pytest.approx(200 * 11 * 1.00009, abs=1e-7, rel=0)
    result = day.run({})
    assert len(result["orders"]) == 2
    g.check(result)


def test_future_reprice_preserves_decisions(engine):
    data = sim.signals()[D]

    def replay(price):
        def load(*key):
            if key[-1] == sim.A:
                yield g.book(key, sim.OPEN, ask=price)
            else:
                yield from g.feed(*key)

        s = replace(g.session(engine, D, data, load), flatten=())
        requests = freeze(s, g.request)["T"]
        return AccountDay(account.initial(g.SEED), s, s.new_executor(), "CSI2000").run(
            {sim.OPEN: requests[sim.OPEN]}
        )

    good, bad = replay(1000), replay(1002)
    assert good["intents"] == bad["intents"] and good["batches"] == bad["batches"]
    assert [
        r["confirmed_qty"]
        for result in (good, bad)
        for r in result["orders"]
        if r["code"] == sim.A
    ] == [500, 0]


def test_native_chain_and_day_restart(engine, tmp_path, monkeypatch):
    full = tmp_path / "full"
    restart = tmp_path / "resume"
    report = g.probe(full, engine)
    assert report["admitted"] == report["new_native_calls"] == 66
    assert report["new_tape_loads"] == 7 and report["shared_depth"] == [500, 200]
    assert report["repairs"] == {sim.A: 200, sim.B: 200, sim.C: 500}
    assert report["max_error"] < 1e-6
    first = json.loads((full / (D + ".json")).read_bytes())["body"]["accounts"]["T"]
    assert first["metrics"]["reserve"] == pytest.approx(
        400 * 11 * 1.00009, abs=1e-7, rel=0
    )
    assert first["metrics"]["stock_fees"] == pytest.approx(8.24659)
    assert first["metrics"]["matched_one_way_rmb"] == pytest.approx(8001.2)
    missing, blocked = [
        next(r for r in first["orders"] if r["reason"] == reason)
        for reason in ("no_fresh_book", "limit_price")
    ]
    assert missing["kind"] == "close" and missing["cancelled"] == 500
    assert missing["report"]["book_event_ns"] is None
    assert blocked["cancelled"] == 4100 and blocked["gross"] == blocked["fee"] == 0
    assert any(row["reject"] == "outside_index" for row in first["intents"])
    assert [r["qty"] for r in first["orders"] if r["code"] == sim.C] == [4000, 500]
    assert not any(r["passive"] for r in first["orders"])
    publish = run.publish

    def stop(path, body):
        if path.stem == g.D1:
            raise InterruptedError
        publish(path, body)

    with monkeypatch.context() as m:
        m.setattr(run, "publish", stop)
        with pytest.raises(InterruptedError):
            g.probe(restart, engine)
    resumed = g.probe(restart, engine)
    assert resumed["replayed"] == [g.D1] and resumed["new_native_calls"] == 18
    assert resumed["checkpoints"] == report["checkpoints"]
    for date in (D, g.D1):
        assert (full / (date + ".json")).read_bytes() == (
            restart / (date + ".json")
        ).read_bytes()
