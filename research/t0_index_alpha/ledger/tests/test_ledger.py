import json
from dataclasses import replace

import pytest

from research.t0_index_alpha.ledger import run
from research.t0_index_alpha.ledger.__main__ import (
    DATE,
    A,
    B,
    T,
    day,
    order,
    scenario,
    seed,
    trade,
)
from research.t0_index_alpha.ledger.account import CAPITAL, initial, relay
from research.t0_index_alpha.ledger.events import LAG, settle_day

S = relay.SECOND
NEXT = "2024-07-02"


def test_roundtrip():
    r = scenario()
    assert r["11"]["daily_total_net_bp"] == pytest.approx(-0.5105)
    assert r["9"]["daily_total_net_bp"] == pytest.approx(0.4905)
    assert r["off_bp"] == 0
    assert r["11"]["opening_rmb"] == 50000
    assert r["11"]["both_legs_rmb"] == 105000
    assert r["11"]["t_fees"] == 105
    assert r["11"]["t_impact"] == 5000


@pytest.mark.parametrize("ack", [0, 200_000_000])
def test_cash_clock(ack):
    t = T + 10 * S
    release = t + LAG + max(ack, 50_000_000)
    requests = [
        order("entry", "buy"),
        order("exit", "sell", "close", ts=t),
        order("before", "buy", ts=release - 1, leg="b", code=B),
        order("ready", "buy", ts=release, leg="b", code=B),
    ]
    state, m, rows = settle_day(
        initial(seed(50200)), day(), reversed(requests), lambda i: trade(i, lag=ack)
    )
    assert rows[1]["release_ns"] == release
    assert rows[2]["reject"] == "insufficient_free_cash"
    assert rows[2]["free_before"] == pytest.approx(150)
    assert not rows[3]["reject"] and rows[3]["free_before"] == pytest.approx(50100)
    assert state["free"] == pytest.approx(50)
    assert m["t_fees"] == 150


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_partial_and_repair(side):
    other = "buy" if side == "sell" else "sell"
    orders = [order("open", side), order("close", other, "close", qty=3000, ts=T + 10 * S)]
    close = 11 if side == "sell" else 9
    d = day()
    d.close[A] = close
    s, m, rows = settle_day(
        initial(seed()), d, orders, lambda i: trade(i, qty=3000 if i.kind == "open" else 1000)
    )
    assert rows[1]["old_before"] == 2000
    assert m["reserve"] == pytest.approx(22022 if side == "sell" else 0)
    assert m["D_plus" if side == "buy" else "D_minus"] == pytest.approx(2000)
    assert m[side + "_unrealized"] == pytest.approx(-2000)
    assert m["close_nav"] == pytest.approx(CAPITAL + 5000 * (close - 10) - 2000 - 40, abs=1e-6, rel=0)
    repair = order("repair", other, "repair", date=NEXT, qty=4000)
    d2 = replace(day(NEXT), actions={A: {"share_mult": 2, "cash_div_per_share": 1}})
    d2.up[A] = 6
    d2.down[A] = 3
    p = d2.close[A] = (close - 1) / 2
    end, m2, _ = settle_day(s, d2, [replace(repair, limit=p, reference=p)], lambda i: trade(i, p))
    assert end["shares"][A] == 10000 and not end["legs"]
    assert m2["reserve"] == pytest.approx(0, abs=1e-6)
    assert m2["matched_one_way_rmb"] == 20000
    assert m2["daily_total_net_bp"] == pytest.approx(-4000 * p * 0.001 / 10000)
    assert m2["prev_nav_bp"] == pytest.approx(-4000 * p * 0.001 * 1e4 / s["nav"])


def test_no_future_lock_or_zero_fill_fabrication():
    early = [order("a", "sell"), order("b", "buy", "close", qty=2000, ts=T + 10 * S)]
    late = order("late", "buy", "close", qty=3000, ts=T + 3600 * S)
    before = settle_day(initial(seed()), day(), early, trade)
    full = settle_day(initial(seed()), day(), early + [late], trade)
    locked = settle_day(
        initial(seed()), day(), early + [late], lambda i: None if i == late else trade(i)
    )
    assert before[2] == full[2][:2] == locked[2][:2]
    assert locked[0]["shares"][A] == 2000
    assert locked[2][-1]["reason"] == "missing_report"
    assert locked[1]["reserve"] == pytest.approx(33033)
    assert not full[0]["legs"]


@pytest.mark.parametrize(
    "code,q,accepted",
    [
        (A, 137, False),
        ("000002", 200, True),
        ("300001", 101, False),
        ("688001", 199, False),
        ("688001", 201, True),
    ],
)
def test_lots(code, q, accepted):
    p = seed()
    p.shares[code] = p.shares.pop(A)
    p.marks[code] = p.marks.pop(A)
    d = day()
    for table in (d.close, d.up, d.down):
        table[code] = table.pop(A)
    s, _, rows = settle_day(initial(p), d, [order("a", "buy", code=code, qty=q)], trade)
    assert bool(s["legs"]) == accepted
    assert rows[0]["reject"] == ("" if accepted else "lot")


def test_partial_odd_and_shared_old_shares():
    orders = [
        order("a", "buy"),
        order("b", "sell", "close", qty=137, ts=T + 10 * S),
        order("c", "sell", "close", qty=100, ts=T + 20 * S),
        order("d", "sell", qty=4900, ts=T + 30 * S, leg="d"),
    ]
    s, _, rows = settle_day(
        initial(seed()), day(), orders, lambda i: trade(i, qty=137 if i.kind == "open" else i.qty)
    )
    assert rows[1]["reject"] == "lot"
    assert s["legs"]["a"]["remaining_shares"] == 37
    assert rows[-1]["old_before"] == 4863 and rows[-1]["reject"]


def test_base_t1_and_futures():
    p = replace(seed(), cash=2997000, futures=(relay.FuturesOverlayPosition("IM", 200, 100),))
    d = replace(day(), futures_close={"IM": 101}, futures_fee=5, external_open_flow=500)
    req = [
        order("open", "buy", leg="t"),
        order("sell", "sell", "base", leg="b"),
        order("add", "buy", "base", ts=T + 10 * S, leg="c"),
        order("again", "sell", leg="d", ts=T + 20 * S),
    ]
    s, m, r = settle_day(initial(p), d, req, trade)
    assert r[0]["kind"] == "base" and r[1]["reject"] and r[-1]["reject"]
    assert s["shares"][A] == 5000 and s["base"][A] == 5000
    assert m["futures_gross"] == 200 and m["stock_fees"] == 100
    assert m["daily_total_net_bp"] == pytest.approx(0.0095)
    assert m["base_turnover"] == 100000 and not m["both_legs_rmb"]
    d2 = replace(day(NEXT), futures_close={"IM": 101})
    assert not settle_day(s, d2, [order("reset", "sell", date=NEXT)], trade)[2][0]["reject"]


def test_evidence_leakage_and_slots():
    i = order("a", "sell")
    s = initial(seed())
    for bad in (
        replace(i, feature_available_ns=T + 1),
        replace(i, mature_day=DATE),
        replace(i, exchange="XSHE"),
        replace(i, decision_ns=float(T)),
    ):
        with pytest.raises(ValueError):
            settle_day(s, day(), [bad], trade)
    for bad in (
        {"order_id": "b"},
        {"event_ns": T},
        {"arrival_ns": T},
        {"qty": 5001},
        {"received_ns": T + 7 * S, "fill_ns": T + 7 * S, "ack_ns": T + 7 * S},
        {"ack_ns": T},
    ):
        with pytest.raises(ValueError):
            settle_day(s, day(), [i], lambda x, bad=bad: replace(trade(x), **bad))
    with pytest.raises(ValueError):
        settle_day(s, day(), [i, i], trade)
    _, _, rows = settle_day(s, day(), [replace(i, fold="")], lambda x: pytest.fail())
    assert rows[0]["reject"] == "missing_evidence"
    _, _, rows = settle_day(
        s, day(), [order("a", "buy", ts=relay.CLOSE_AM - S)], lambda x: pytest.fail()
    )
    assert rows[0]["reject"] == "outside_window"


def test_reentry_and_cutoff(tmp_path, monkeypatch):
    dates = [DATE, NEXT, "2024-07-03"]
    loads = []

    def load(date):
        loads.append(date)
        intents = {DATE: [order("a", "sell")], NEXT: [order("repair", "buy", "repair", date=NEXT)]}
        return day(date), intents.get(date, []), lambda: trade

    config = {"root": tmp_path, "revision": "synthetic", "source_hashes": dict.fromkeys(dates, "v1")}
    with pytest.raises(ValueError):
        run.paired(seed(), dates + ["2025-10-01"], load, **config)
    assert not loads
    replace_file = run.os.replace

    def crash(src, dst):
        if dst.stem == NEXT:
            raise OSError("interrupted before publish")
        replace_file(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(run.os, "replace", crash)
        with pytest.raises(OSError):
            run.paired(seed(), dates, load, **config)
    assert loads == dates[:2]
    loads.clear()
    out = run.paired(seed(), dates, load, **config)
    assert loads == dates[1:]
    assert [m["increment_bp"] for m in out] == pytest.approx([-0.005, -0.005, 0])
    loads.clear()
    assert run.paired(seed(), dates, load, **config) == out and not loads
    assert run.paired(seed(), dates, load, **{**config, "root": tmp_path / "fresh"}) == out
    with pytest.raises(ValueError):
        run.paired(seed(), dates, load, **{**config, "revision": "other"})
    f = tmp_path / (DATE + ".json")
    damaged = json.loads(f.read_bytes())
    damaged["body"]["states"]["X"]["free"] += 1
    f.write_text(json.dumps(damaged))
    with pytest.raises(ValueError):
        run.paired(seed(), dates, load, **config)


def test_fill_before_ack_preserves_visible_inventory():
    probes = [order("sell", "sell", qty=100), order("next", "sell", qty=4900, leg="b", ts=T + LAG + 1)]

    def delayed(i):
        return trade(i, lag=S)

    def empty(i):
        return trade(i, qty=0, price=0, lag=S)

    a = settle_day(initial(seed()), day(), probes, delayed)[2][1]
    b = settle_day(initial(seed()), day(), probes, empty)[2][1]
    assert a == b and a["old_before"] == 4900


def test_vertical_buy_first_and_priority():
    t = T + 10 * S
    items = [
        order("buy", "buy"),
        replace(order("exit", "sell", "close", ts=t), limit=9),
        order("sell_base", "sell", "base", leg="rebalance", ts=t),
        order("repeat", "sell", ts=t + 10 * S, leg="repeat"),
    ]
    s, m, rows = settle_day(
        initial(seed()), day(), items, lambda i: trade(i, 9.98 if i.side == "buy" else 9.96)
    )
    assert rows[1]["kind"] == "close" and rows[2]["reject"] and rows[3]["reject"]
    assert rows[0]["fee"] == pytest.approx(49.9)
    assert rows[1]["fee"] == pytest.approx(49.8)
    assert m["t_impact"] == pytest.approx(100)
    assert m["daily_total_net_bp"] == pytest.approx(-0.01997)
    assert not s["legs"] and s["shares"][A] == 5000


def test_budget_reservation_before_partial_fill_and_ack():
    t = T + LAG + 50_000_000
    req = [
        order("a", "sell"),
        order("before", "buy", code=B, leg="b", qty=300, ts=t - 1),
        order("after", "buy", code=B, leg="b", qty=300, ts=t),
    ]
    s, _, rows = settle_day(
        initial(seed(6000)), day(), req, lambda i: trade(i, qty=1000 if i.side == "sell" else 300)
    )
    assert rows[0]["free_after_send"] == pytest.approx(895)
    assert rows[0]["reserve_after_ack"] == pytest.approx(11011)
    assert rows[1]["reject"] and not rows[2]["reject"]
    assert s["free"] == pytest.approx(6000 - 1021 - 3003)


def test_buyback_deficit_blocks_opens_until_repair_ack():
    s, _, _ = settle_day(initial(seed(5200)), day(), [order("a", "sell")], trade)
    d = day(NEXT)
    d.up[A] = 12
    t = T + LAG + 50_000_000
    items = [
        order("re", "buy", "repair", date=NEXT),
        order("blocked", "buy", qty=100, code=B, date=NEXT, ts=t - 1, leg="b"),
        order("ready", "buy", qty=100, code=B, date=NEXT, ts=t, leg="b"),
    ]
    s, m, rows = settle_day(s, d, items, trade)
    assert rows[1]["reject"] == "reserve_deficit"
    assert not rows[2]["reject"] and not m["deficit"]
    assert s["shares"][A] == 5000
