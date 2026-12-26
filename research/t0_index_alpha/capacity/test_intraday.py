"""Synthetic cases against the versioned account queue. No market-data access."""

from dataclasses import replace
from datetime import date

import pytest

from . import SECOND, Book, Intent, Release
from . import intraday as m
from .day_source import INDEX

D = date(2024, 7, 1)
OLD = date(2024, 6, 28)
A = ("XSHG", "600001")
B = ("XSHE", "000001")
T = 34500 * SECOND
L = 40800 * SECOND
P = 46900 * SECOND
H = "a" * 64
R = Release(
    INDEX, (OLD, T), (OLD, T), (D, 0), D, H, (A, B), ((A, 600000000), (B, 400000000))
)
PROOF = {k: m.digest(k) for k in m.REQUIRED}
PROOF["weights"] = H


def request(t, code=A, side="sell", qty=5000):
    return Intent(
        (D, t),
        code,
        str(t),
        "synthetic",
        side,
        0,
        qty,
        1000,
        1100,
        t - 1,
        t,
        "fold1",
        OLD,
        D,
        H,
        True,
    )


@pytest.fixture
def ledger():
    pytest.importorskip(
        "research.t0_index_alpha.ledger",
        reason="requires ledger 7127e1d0f on PYTHONPATH",
    )
    from research.t0_index_alpha.ledger import __main__ as driver

    return driver


def queue(ledger):
    from research.t0_index_alpha.ledger import events

    return events.SettlementQueue(
        ledger.initial(ledger.seed()), ledger.day(), sellable={A[1]: 5000, B[1]: 5000}
    )


def capture(q, t, stock=A, side="sell", proof=PROOF, release=R):
    return m.freeze(
        q, release, (D, t), [request(t, stock, side)], {stock: (1000, t)}, proof
    )


def book(t, k=A, side="sell", qty=5000):
    return Book(D, k, side, t + 3 * SECOND - 1, t + 3 * SECOND, ((1000, qty),), False)


def test_real_queue(ledger, tmp_path):
    q = queue(ledger)
    q.advance(T)
    frames = [capture(q, T)]
    q.send(
        replace(ledger.order(str(T), "sell", ts=T, qty=3000), source_hash=H),
        ledger.trade,
    )
    with pytest.raises(ValueError, match="already sent"):
        capture(q, T)
    q.advance(T + SECOND)
    pending = capture(q, T + SECOND)
    assert pending["stocks"][A]["pending"] == 3000
    assert pending["stocks"][A]["old"] == 2000
    assert pending["stocks"][A]["reserve_rmb"] == pytest.approx(3063)
    q.advance(L)
    x = capture(q, L)
    frames.append(x)
    assert x["stocks"][A]["sell_open"] == 3000
    assert x["stocks"][A]["reserve_rmb"] == pytest.approx(33033)
    assert x["stocks"][A]["sold"] == 3000 and x["stocks"][A]["old"] == 2000
    assert x["rows"][0]["cash"] == 0
    q.send(
        replace(
            ledger.order("exit", "buy", "close", qty=1000, ts=L + SECOND), limit=11
        ),
        ledger.trade,
    )
    q.advance(P)
    frames.append(capture(q, P, B, "buy"))
    q.send(
        replace(
            ledger.order(str(P), "buy", code=B[1], qty=1000, leg="b", ts=P),
            source_hash=H,
        ),
        ledger.trade,
    )
    q.advance(P + 10 * SECOND)
    y = capture(q, P + 10 * SECOND, B)
    assert y["stocks"][B]["buy_open"] == y["stocks"][B]["exit_reserved"] == 1000
    assert y["stocks"][B]["old"] == 4000
    state, metrics, orders = q.finish()
    body = {
        "date": str(D),
        "orders": orders,
        "metrics": metrics,
        "state": state,
        "opening_sha256": PROOF["opening"],
    }
    books = [[book(T, qty=3000)], [book(L)], [book(P, B, "buy", 2000)]]
    pins = m.pins(frames, books, body)

    def run():
        return m.report(D, frames, books, body, pins, tmp_path)

    out = run()
    assert out == run()
    assert out["session_snapshots"]["am_from_1120"]["peak_sell_open"] == 3000
    assert out["session_snapshots"]["am_from_1120"]["peak_old"] == 2000
    assert out["session_snapshots"]["pm"]["peak_sell_open"] == 2000
    assert out["session_snapshots"]["pm"]["peak_old"] == 5000
    assert frames[-1]["outstanding"][A[1]]["reserve_rmb"] == pytest.approx(22022)
    first = out["buckets"]["am_before_1120/sell"]
    assert first["fen"]["exit"] == 1000000 and first["loss_fen"]["exit"] == 2000000
    assert first["loss_fen"]["depth"] == 2000000
    assert out["buckets"]["am_from_1120/sell"]["earlier_names"] == 1
    pm = out["buckets"]["pm/buy"]
    assert pm["fen"]["entry"] == 1000000 and pm["fen"]["exit"] == 0
    assert pm["loss_fen"]["entry"] == 1000000
    assert sum(pm["loss_fen"].values()) == pm["fen"]["demand"]
    orders[0]["confirmed_qty"] += 100
    with pytest.raises(ValueError):
        run()
    orders[0]["confirmed_qty"] -= 100
    altered = tmp_path / "altered"
    altered.mkdir()
    (altered / f"{D}.json").write_bytes(b"bad")
    with pytest.raises(ValueError):
        m.report(D, frames, books, body, pins, altered)
    state["legs"]["a"]["remaining_shares"] += 1
    with pytest.raises(ValueError, match="exit reconciliation"):
        m.report(D, frames, books, body, m.pins(frames, books, body), altered)


def test_missing_evidence_and_clock(ledger):
    q = queue(ledger)
    q.advance(T)
    for k in PROOF:
        with pytest.raises(ValueError):
            capture(q, T, proof={j: v for j, v in PROOF.items() if j != k})
    with pytest.raises(ValueError):
        capture(q, T, release=replace(R, received=(D, T + 1)))
    with pytest.raises(ValueError):
        capture(q, T + 1)
    with pytest.raises(ValueError):
        m.report(date(2025, 10, 1), None, None, None, None, None)
    del q._caps[A[1]]
    sparse = m.freeze(
        q,
        R,
        (D, T),
        [request(T, A), request(T, B)],
        {A: (1000, T), B: (1000, T)},
        PROOF,
    )
    assert sparse["missing_sellable"] == 1
    assert {v["key"][2]: v["cash"] for v in sparse["rows"]} == {A[1]: 0, B[1]: 5000}
    q._caps[A[1]] = 700
    assert capture(q, T)["rows"][0]["inventory"] == 700
    q.halt(A[1], T + SECOND, H)
    assert capture(q, T + SECOND)["rows"][0]["cash"] == 0


def test_missing_book_zero_day_and_depth_identity(ledger, tmp_path):
    q = queue(ledger)
    q.advance(T)
    frames = [capture(q, T)]
    state, metrics, orders = q.finish()
    body = {
        "date": str(D),
        "orders": orders,
        "metrics": metrics,
        "state": state,
        "opening_sha256": PROOF["opening"],
    }
    for label, events, swept, missing in [
        ("missing", [[]], 0, 5000000),
        ("early", [[replace(book(T), received_ns=T + 3 * SECOND - 1)]], 0, 5000000),
        ("valid", [[book(T, qty=300)]], 300000, 0),
    ]:
        result = m.report(
            D, frames, events, body, m.pins(frames, events, body), tmp_path / label
        )
        bucket = result["buckets"]["am_before_1120/sell"]
        assert bucket["fen"]["depth"] == swept
        assert bucket["loss_fen"]["unverified_depth"] == missing
        assert bucket["fen"]["entry"] == 0
    blank = m.report(D, [], [], body, m.pins([], [], body), tmp_path / "zero")
    assert (
        len(blank["buckets"]) == 6
        and sum(v["fen"]["exit"] for v in blank["buckets"].values()) == 0
    )


def test_intraday_budget(ledger, tmp_path):
    """Time and memory of this adapter alone on three full batches per synthetic day."""
    import time

    import psutil
    from research.t0_index_alpha.ledger.events import SettlementQueue

    from .day_source import encode
    from .projection import DAYS

    stocks = [("XSHE", f"{i:06d}") for i in range(1, 1201)] + [
        ("XSHG", str(i)) for i in range(600000, 600800)
    ]
    codes = [s[1] for s in stocks]
    qty = dict.fromkeys(codes, 4850)
    prices = dict.fromkeys(codes, 10)
    seed = ledger.Seed(3000000, qty, prices, buy_fee=0.001, sell_fee=0.001)
    state = ledger.initial(seed)
    times = []
    for d in DAYS[:16]:
        market = ledger.Day(
            str(d), dict.fromkeys(codes, 11), dict.fromkeys(codes, 9), prices
        )
        q = SettlementQueue(state, market, sellable=qty)
        rel = replace(
            R,
            valid_through=d,
            members=tuple(stocks),
            weights_ppb=tuple(
                (k, 499999 + j % 3 + (j == 0)) for j, k in enumerate(stocks)
            ),
        )
        frames = []
        events = []
        elapsed = 0.0
        for t in [T, L, P]:
            q.advance(t)
            requests = [replace(request(t, k, qty=100), at=(d, t)) for k in stocks]
            quotes = [replace(book(t, k, qty=100), day=d) for k in stocks]
            marks = dict.fromkeys(stocks, (1000, t))
            start = time.perf_counter()
            frames.append(m.freeze(q, rel, (d, t), requests, marks, PROOF))
            elapsed += time.perf_counter() - start
            events.append(quotes)
        state, metrics, orders = q.finish()
        body = {
            "date": str(d),
            "orders": orders,
            "metrics": metrics,
            "state": state,
            "opening_sha256": PROOF["opening"],
        }
        pins = m.pins(frames, events, body)
        start = time.perf_counter()
        result = m.report(d, frames, events, body, pins, tmp_path)
        elapsed += time.perf_counter() - start
        assert result["buckets"]["pm/sell"]["fen"]["depth"] == 200_000_000
        assert not orders
        times.append(elapsed)
    mem = psutil.Process().memory_info()
    (tmp_path / "intraday-budget.json").write_bytes(
        encode(
            {
                "synthetic": True,
                "days": 16,
                "stocks": len(stocks),
                "batches_per_day": 3,
                "orders_sent": 0,
                "seconds": sum(times),
                "estimated_308_seconds_same_workload": sum(times) * 308 / 16,
                "rss_bytes": mem.rss,
                "peak_working_set_bytes": getattr(mem, "peak_wset", None),
            }
        )
    )
