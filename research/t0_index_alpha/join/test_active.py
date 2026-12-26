"""Native service tests. Every match here goes through the compiled exec kernel."""

import json
from dataclasses import replace

import pytest

from research.t0_index_alpha.ledger import account, events, run
from research.t0_index_alpha.ledger.__main__ import order, trade

from . import __main__ as sim
from . import active, edge_gate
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
        yield g.book(key, sim.OPEN + sim.S, ask=999, bid=998)

    tape = engine.day(D, invalid)()(i)
    assert tape.reason == "excess_depth" and not tape.fills
    assert tape.book_received_ns == sim.OPEN + events.LAG
    assert tape.book_event_ns == tape.book_received_ns - 1

    tape = engine.day(D, lambda *key: ())()(i)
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


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("defer", [False, True])
def test_native_partial_residue(engine, side, defer):
    result = edge_gate.partial(engine, side, defer)
    d0, d1 = result["first"], result["second"]
    entry = d0["orders"][0]
    assert (entry["qty"], entry["confirmed_qty"], entry["cancelled"]) == (200, 150, 50)
    assert result["opened"]["old"] == 4850
    exit_day = d1 if defer else d0
    (residue,) = exit_day["intents"]
    assert residue["residual_shares"] == 50 and residue["reject"] == "lot"
    assert residue["close_shares"] == 100 and residue["closable"] == 150
    assert exit_day["metrics"]["matched_one_way_rmb"] == 1000
    if not defer:
        assert not d1["orders"]
        assert d1["intents"][0]["residual_shares"] == 50
        assert d1["intents"][0]["close_shares"] == 0
        assert d1["metrics"]["stock_fees"] == 0
    assert d1["state"]["shares"][sim.B] == (5050 if side == "buy" else 4950)
    assert d1["state"]["basis"][entry["leg_id"]] == 500
    for a in (d0, d1):
        assert a["metrics"]["max_error"] < 1e-6
        assert all(not o["reject"] for o in a["orders"])
    if side == "sell":
        assert result["opened"]["reserve"] == pytest.approx(1650.1485, abs=1e-7, rel=0)
        assert d1["metrics"]["reserve"] == pytest.approx(550.0495, abs=1e-7, rel=0)


def close_case(code, old, side, qty, filled):
    # Only the requested symbol is tradeable. The other holding keeps NAV at 100m.
    marks = {code: 10, "600002": 1}
    seed = account.Seed(3_000_000, {code: old, "600002": 97_000_000 - 10 * old}, marks)

    def execute(i):
        return trade(i, qty=filled if i.kind == "open" else i.qty)

    s = sim.Session(
        account.Day(D, {code: 11}, {code: 9}, marks), [], {}, (), lambda: execute
    )
    day = AccountDay(account.initial(seed), s, execute, "CSI2000")
    i = order("entry", side, code=code, qty=qty)
    assert day.send(i) == ""
    day.advance(ACK)
    q = sim.Quote(1000, sim.OPEN - 2, sim.OPEN - 1, True, sim.SOURCE, 1100, 900)
    return day, {(i.exchange, code): q}


@pytest.mark.parametrize("after,expected", [(False, 100), (True, 150)])
def test_full_balance_requires_acknowledged_sale(after, expected):
    day, quotes = close_case(sim.B, 250, "buy", 200, 150)
    sale = order("sale", "sell", "base", code=sim.B, qty=100, ts=ACK, leg="base")
    assert not day.send(sale)
    assert day.queue.view(sim.B, "a")["old"] == 0
    day.close(ACK + edge_gate.ACK - (0 if after else 1), quotes)
    result = day.run({})
    assert [o["qty"] for o in result["orders"]] == [200, 100, expected]
    assert all(not o["reject"] for o in result["orders"])
    assert result["state"]["shares"][sim.B] == 300 - expected


@pytest.mark.parametrize(
    "side,filled,expected",
    [("buy", 199, 0), ("sell", 199, 0), ("buy", 201, 201), ("sell", 201, 201)],
)
def test_star_close_quantity(side, filled, expected):
    day, quotes = close_case("688001", 5000, side, 300, filled)
    day.close(sim.EXIT, quotes)
    result = day.run({})
    assert sum(r["qty"] for r in result["orders"] if r["kind"] == "close") == expected
    assert all(not r["reject"] for r in result["orders"])
    if not expected:
        assert result["intents"][0]["residual_shares"] == filled


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_sparse_native_side_stops_at_first_hole(engine, side):
    key = (D, "XSHE", sim.B)
    i = replace(
        order("one", side, code=sim.B, qty=1000), limit=11 if side == "buy" else 9
    )
    b = g.book(key, sim.OPEN)
    levels = b.asks if side == "buy" else b.bids

    def replay(ladder):
        frame = (
            replace(b, asks=ladder, bids=(), bid_total=0)
            if side == "buy"
            else replace(b, bids=ladder, asks=(), ask_total=0)
        )
        executor = engine.day(D, lambda *_: [frame])()
        other = executor(
            replace(i, order_id="other", side="buy" if side == "sell" else "sell")
        )
        assert other.reason == "no_quote" and not other.fills
        return executor

    three = replay(levels[:3])
    assert [p.qty for p in three(i).fills] == [200, 300, 100]
    hole = replay((levels[0], (0, 0), *levels[2:]))
    assert [p.qty for p in hole(i).fills] == [200]
    again = hole(replace(i, order_id="two"))
    assert not again.fills and again.reason == "depth_exhausted"
    missing = replay(((0, 0), *levels[1:]))(i)
    assert missing.reason == "no_quote" and not missing.fills


def test_late_depth_validation_is_local_to_selected_frame(engine):
    assert edge_gate.future(engine)["early_shares"] == 200
    key = (D, "XSHE", sim.B)
    b = g.book(key, sim.OPEN)
    for bad in [(0, 1), (1, 0), (-1, 50), (1001, -100), (0.0, 0), (True, 100)]:
        with pytest.raises(active.InvalidDepth):
            replace(b, bids=(*b.bids[:9], bad)).wire(key)
    later = replace(b, event_ns=b.event_ns + 1, received_ns=b.received_ns + 1)
    exe = engine.day(D, lambda *_: [replace(b, asks=((1000, 0),)), later])()
    with pytest.raises(active.InvalidDepth):
        exe(order("bad", "buy", code=sim.B))


def test_split_adjusted_star_repair_honors_single_order_cap():
    code = "688001"
    day, _ = close_case(code, 200_000, "buy", 100_000, 100_000)
    first = day.run({})
    market = account.Day(
        g.D1,
        {code: 6},
        {code: 4},
        {code: 5, "600002": 1},
        actions={code: {"share_mult": 2}},
    )
    q = sim.Quote(500, sim.OPEN - 2, sim.OPEN - 1, True, sim.SOURCE, 600, 400)
    s = replace(
        day.session,
        day=market,
        quotes={sim.OPEN: {("XSHG", code): q}},
        flatten=(sim.OPEN,),
    )
    repair = AccountDay(first["state"], s, lambda i: trade(i, price=5), "CSI2000").run(
        {}
    )
    (row,) = repair["orders"]
    assert row["kind"] == "repair" and row["confirmed_qty"] == 100_000
    (residue,) = repair["intents"]
    assert residue["reject"] == "order_cap" and residue["residual_shares"] == 100_000
    assert repair["state"]["legs"]["a"]["remaining_shares"] == 100_000
    assert repair["metrics"]["max_error"] < 1e-6
