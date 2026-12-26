from dataclasses import replace

import pytest

from research.t0_index_alpha.ledger.__main__ import (
    DATE,
    A,
    B,
    T,
    day,
    order,
    seed,
    trade,
)
from research.t0_index_alpha.ledger.account import initial, relay
from research.t0_index_alpha.ledger.events import (
    LAG,
    Print,
    SettlementQueue,
    Tape,
    settle_day,
)
from research.t0_index_alpha.ledger.run import paired
from research.t0_index_alpha.ledger.w3 import open_tape

S = relay.SECOND
D = relay.DEFAULT_ACK_LAG_NS
F = T + LAG


def tape(i, *spec, end=2 * S):
    ns = i.decision_ns + LAG
    fills = tuple(Print(ns + t - 1, ns + t, ns + t + D, n, c, n * c * 100) for t, n, c in spec)
    return Tape(i.date, i.code, i.side, i.order_id, ns, fills, ns + end + D, "done")


def money(got, expected):
    assert got == pytest.approx(expected, abs=1e-7, rel=0)


def test_report_clock_limits_exit_and_release():
    q = SettlementQueue(initial(seed()), day())
    i = order("in", "buy", qty=500)
    q.send(i, lambda x: tape(x, (0, 100, 980), (D, 50, 990)))
    assert q.advance(F + D - 1) == []
    assert q.view(A, "a")["closable"] == 0
    early = order("early", "sell", "close", ts=F + D - 1, qty=100)
    assert q.send(early, trade)["reject"]
    assert [r["qty"] for r in q.advance(F + D)] == [100]
    v = q.view(A, "a")
    assert (v["confirmed"], v["closable"], v["old"]) == (100, 100, 4500)
    money(v["frozen"], 4004)
    money(v["free"], 3_000_000 - 980 * 1.001 - 4004)
    assert q.send(order("excess", "sell", "close", ts=F + D, qty=200), trade)["reject"]
    out = order("out", "sell", "close", ts=F + D, qty=100)
    assert not q.send(out, trade)["reject"]
    assert q.view(A, "a")["closable"] == 0
    assert [r["qty"] for r in q.advance(F + 2 * D)] == [50]
    q.advance(F + 2 * S + D - 1)
    assert q.view(A, "a")["old"] == 4500
    assert q.advance(F + 2 * S + D)[0]["cancelled"] == 350
    assert q.view(A, "a")["old"] == 4850
    before = 3_000_000 - (980 + 495) * 1.001
    q.advance(out.decision_ns + LAG + D - 1)
    money(q.view(A, "a")["free"], before)
    q.advance(out.decision_ns + LAG + D)
    money(q.view(A, "a")["free"], before + 999)
    state, m, rows = q.finish()
    assert state["shares"][A] == 5050 and rows[0]["fee_1e7"] == 14_750_000
    money(state["basis"]["a"], 495)
    money(state["legs"]["a"]["entry_avg_px"], 9.90)
    money(m["matched_one_way_rmb"], 980)
    money(m["stock_fees"], 2.475)
    money(state["nav"], 100_000_000 + 25 - 2.475)
    with pytest.raises(ValueError, match="finished"):
        q.finish()


def test_sell_first_split_reserve_buyback_and_cancel():
    q = SettlementQueue(initial(seed()), day())
    q.send(order("sell", "sell", qty=500), lambda x: tape(x, (0, 100, 1020), (1, 200, 1010)))
    top = 11 * 1.001 - 10 * 0.999
    q.advance(F + D - 1)
    money(q.view(A, "a")["reserve"], 500 * top)
    q.advance(F + D)
    money(q.view(A, "a")["reserve"], 100 * 11 * 1.001 + 400 * top)
    q.advance(F + D + 1)
    money(q.view(A, "a")["reserve"], 300 * 11 * 1.001 + 200 * top)
    assert q.view(A, "a")["old"] == 4500
    q.advance(F + D + 2 * S)
    assert q.view(A, "a")["old"] == 4700
    money(q.view(A, "a")["reserve"], 300 * 11 * 1.001)
    out = replace(order("back", "buy", "close", ts=T + 6 * S, qty=300), limit=11)
    assert not q.send(out, lambda x: tape(x, (0, 1, 990), (1, 199, 1000)))["reject"]
    q.advance(T + 9 * S + D - 1)
    money(q.view(A, "a")["reserve"], 300 * 11 * 1.001)
    q.advance(T + 9 * S + D)
    money(q.view(A, "a")["reserve"], 299 * 11 * 1.001)
    q.advance(T + 9 * S + D + 1)
    money(q.view(A, "a")["reserve"], 100 * 11 * 1.001)
    assert q.view(A, "a")["closable"] == 0
    q.advance(T + 11 * S + D)
    assert q.view(A, "a")["closable"] == 100
    state, m, rows = q.finish()
    assert state["shares"][A] == 4900 and rows[1]["cancelled"] == 100
    money(state["free"], 3_000_000 + 3040 * 0.999 - 1999.9 * 1.001 - 1101.1)
    money(m["t_fees"], 5.0399)
    money(m["reserve"], 1101.1)


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_zero_and_one_share(side):
    q = SettlementQueue(initial(seed()), day())
    i = order("zero", side, qty=300)
    q.send(i, tape)
    q.advance(F + 2 * S + D - 1)
    assert q.view(A, "a")["old"] == 4700
    assert q.advance(F + 2 * S + D)[0]["cancelled"] == 300
    money(q.view(A, "a")["free"], 3_000_000)
    assert q.view(A, "a")["old"] == 5000
    q.send(order("one", side, qty=100, ts=F + 2 * S + D), lambda x: tape(x, (1, 1, 1000)))
    state, m, rows = q.finish()
    assert state["legs"]["a"]["remaining_shares"] == 1
    assert rows[1]["cancelled"] == 99
    money(m["stock_fees"], 0.01)


@pytest.mark.parametrize("key", ["source_received_ns", "feature_available_ns"])
def test_sentinel_rejection(key):
    i = replace(order("missing", "buy"), **{key: 0})
    _, m, rows = settle_day(initial(seed()), day(), [i], lambda _: pytest.fail("no submission"))
    assert rows[0]["reject"] == "missing_evidence" and m["t_fees"] == 0


def test_future_print_changes_neither_decision_nor_prior_match():
    def replay(cents, qty):
        q = SettlementQueue(initial(seed()), day())
        result = q.send(order("in", "buy", qty=400), lambda x: tape(x, (0, 100, 980), (S, qty, cents)))
        updates = q.advance(F + D)
        v = q.view(A, "a")
        out = q.send(order("out", "sell", "close", qty=100, ts=F + D), trade)
        state, m, _ = q.finish()
        return (result, updates, v, out, m["matched_one_way_rmb"]), state

    a, s = replay(990, 100)
    b, r = replay(920, 200)
    assert a == b and s["basis"] != r["basis"]
    money(a[-1], 980)


def test_same_clock_confirmation_order_then_terminal_then_intent():
    q = SettlementQueue(initial(seed()), day(), parallel_legs=True)
    for name, seq in (("z", 2), ("a", 10)):
        i = replace(order(name, "buy", qty=200, leg=name), sequence=seq)
        q.send(i, lambda x: tape(x, (0, 20, 980), (0, 80, 990), end=0))
    assert [(r["order_id"], r.get("qty")) for r in q.advance(F + D)] == [
        ("z", 20),
        ("z", 80),
        ("a", 20),
        ("a", 80),
        ("z", None),
        ("a", None),
    ]
    assert q.advance(F + D) == []
    with pytest.raises(ValueError, match="reversal"):
        q.advance(F)
    assert not q.send(order("close", "sell", "close", leg="z", qty=100, ts=F + D), trade)["reject"]
    with pytest.raises(ValueError, match="priority"):
        q.send(order("repair", "sell", "repair", ts=F + D), trade)
    s, _, _ = q.finish()
    assert set(s["legs"]) == {"a"}


def test_crash_between_acknowledgements_replays_from_prior_day(tmp_path):
    dates = [DATE, "2024-07-02"]
    interrupted = True
    calls = []

    def execute(i):
        if i.order_id == "stop" and interrupted:
            raise OSError("interrupted")
        return tape(i, (0, 100, 1000), (S, 50, 1000))

    def load(d):
        calls.append(d)
        items = (
            []
            if d == DATE
            else [
                order("in", "buy", qty=300, date=d),
                order("stop", "buy", qty=200, ts=F + D, code=B, leg="b", date=d),
            ]
        )
        return day(d), items, lambda: execute

    def run(folder):
        return paired(
            seed(),
            dates,
            load,
            root=tmp_path / folder,
            revision="r",
            source_hashes=dict.fromkeys(dates, "s"),
        )

    with pytest.raises(OSError, match="interrupted"):
        run("resume")
    assert not (tmp_path / "resume" / "2024-07-02.json").exists()
    interrupted = False
    continued = run("resume")
    assert calls == [DATE, dates[1], dates[1]]
    assert run("resume") == continued == run("clean")
    assert (tmp_path / "resume" / "2024-07-02.json").read_bytes() == (
        tmp_path / "clean" / "2024-07-02.json"
    ).read_bytes()
    money(continued[-1]["X"]["stock_fees"], 3)


def test_out_of_order_acks_and_partial_exit_cash_relay():
    q = SettlementQueue(initial(seed(free=3010)), day())
    i = order("enter", "buy", qty=300)
    raw = tape(i, (0, 100, 990), (1, 200, 1000))
    first, second = raw.fills
    q.send(i, lambda _: replace(raw, fills=(replace(first, ack_ns=F + 2 * D), second)))
    assert q.advance(F + D) == []
    assert q.advance(F + D + 1)[0]["qty"] == 200
    assert q.view(A, "a")["confirmed"] == 200
    q.advance(F + 2 * D)
    out = order("sell", "sell", "close", ts=T + 6 * S, qty=300)
    q.send(out, lambda x: tape(x, (0, 100, 1000), (D, 100, 1005)))
    ack = T + 9 * S + D

    def other(name, ts, qty):
        i = order(name, "buy", ts=ts, qty=qty, leg=name, code=B)
        return q.send(i, trade)["reject"]

    assert other("early", ack - 1, 100) == "insufficient_free_cash"
    assert other("large", ack, 200) == "insufficient_free_cash"
    assert not other("valid", ack, 100)
    q.advance(ack + 2 * S - 1)
    assert q.view(A, "a")["closable"] == 0
    q.advance(ack + 2 * S)
    assert q.view(A, "a")["closable"] == 100
    state, m, rows = q.finish()
    assert rows[1]["cancelled"] == 100 and state["shares"][A] == 5100
    assert state["shares"][B] == 5100
    money(m["stock_fees"], 5.995)


def test_open_ack_after_flat_reinstates_only_remaining_print():
    q = SettlementQueue(initial(seed()), day())
    i = order("in", "buy", qty=300)
    raw = tape(i, (0, 100, 990), (1, 100, 980), end=5 * S)
    a, b = raw.fills
    q.send(i, lambda _: replace(raw, fills=(a, replace(b, ack_ns=F + 4 * S))))
    q.send(order("out", "sell", "close", qty=100, ts=F + D), trade)
    q.advance(F + 4 * S - 1)
    assert q.view(A, "a")["confirmed"] == 0
    q.advance(F + 4 * S)
    assert q.view(A, "a")["confirmed"] == 100
    s, _, _ = q.finish()
    money(s["basis"]["a"], 980)
    assert s["legs"]["a"]["reserved_exit_shares"] == 100


def test_parallel_legs_carry_and_restore_cover_after_ex_date():
    q = SettlementQueue(initial(seed()), day(), parallel_legs=True)
    for k in ("a", "b"):
        q.send(order(k, "buy", leg=k, qty=300), lambda x: tape(x, (0, 100, 980), (1, 100, 990)))
    s, _, _ = q.finish()
    tomorrow = replace(day("2024-07-02"), actions={A: {"cash_div_per_share": 0.1}})
    nxt = SettlementQueue(s, tomorrow)
    assert nxt.view(A, "a")["old"] == 5000
    for k in ("a", "b"):
        assert not nxt.send(
            order(k, "sell", "repair", leg=k, date=tomorrow.date, qty=200),
            lambda x: tape(x, (0, 1, 1010), (1, 199, 1000)),
        )["reject"]
    end, m, _ = nxt.finish()
    assert not end["legs"] and end["shares"][A] == 5000
    money(m["matched_one_way_rmb"], 3940)


@pytest.mark.parametrize(
    "change",
    [{"fee_1e7": 1_000_001}, {"ack_ns": F + D - 1}, {"event_ns": F}, {"qty": 101}, {"cents": 0}],
)
def test_malformed_print_fails_closed(change):
    i = order("in", "buy", qty=100)
    raw = tape(i, (0, 100, 1000))
    with pytest.raises(ValueError, match="print"):
        settle_day(
            initial(seed()), day(), [i], lambda _: replace(raw, fills=(replace(raw.fills[0], **change),))
        )


def test_exec_open_only_integer_fee_and_receipt_binding():
    child = f"{DATE}-XSHE-{B}-7PO"
    i = replace(order("a", "sell", code=B, qty=300), order_id=child, sequence=7, passive=True)
    row = {
        "date": DATE,
        "exchange": "XSHE",
        "code": B,
        "event_id": "a",
        "model_id": "synthetic",
        "side": "1",
        "order_id": "7",
        "decision_ns": str(T),
        "source_received_ns": str(T - 1),
        "feature_available_ns": str(T),
        "passive_open_requested": "300",
        "passive_open_id": child,
        "passive_open_arrival_ns": str(F),
        "passive_open_event_ns": str(T + 1),
        "passive_open_received_ns": str(F),
        "passive_open_ahead": "150",
        "passive_open_price_cents": "1001",
        "passive_open_reason": "partial",
        "passive_open_prints": "1",
        "passive_open_shares": "1",
        "passive_open_cash_cents": "1001",
        "passive_open_fee_1e7": "59059",
        "passive_open_fills": f"{F + 1}:{F + 2}:{F + D + 2}:1:1001:59059|",
        "passive_open_terminal_ack_ns": str(F + LAG + D),
        "exit_ns": "poison",
        "passive_close_fills": "poison",
    }
    with pytest.raises(ValueError, match="queue evidence"):
        open_tape(i, row)
    for key in (
        "event_id",
        "order_id",
        "passive_open_cash_cents",
        "passive_open_terminal_ack_ns",
        "passive_open_fee_1e7",
        "passive_open_price_cents",
        "passive_open_prints",
    ):
        with pytest.raises(ValueError):
            open_tape(i, {**row, key: "0"}, queue_proof="proof")
    s = initial(replace(seed(), buy_fee=0.00009, sell_fee=0.00059))
    state, m, rows = settle_day(s, day(), [i], lambda x: open_tape(x, row, queue_proof="proof"))
    assert state["shares"][B] == 4999 and rows[0]["fee_1e7"] == 59059
    money(m["stock_fees"], 0.0059059)
    money(m["reserve"], 11 * 1.00009)
    empty = {
        **row,
        "passive_open_shares": "0",
        "passive_open_cash_cents": "0",
        "passive_open_fee_1e7": "0",
        "passive_open_prints": "0",
        "passive_open_fills": "",
        "passive_open_reason": "queue_unfilled",
    }
    _, m, rows = settle_day(s, day(), [i], lambda x: open_tape(x, empty, queue_proof="proof"))
    assert rows[0]["cancelled"] == 300 and m["stock_fees"] == 0 and m["reserve"] == 0
