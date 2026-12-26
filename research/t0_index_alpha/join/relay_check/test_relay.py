import hashlib
import pickle
from dataclasses import replace
from types import SimpleNamespace

import pytest

from . import morning as m
from . import source
from .__main__ import checkpoint
from .demand import CUT, PM, Idea, candidates, compare, first

CODE = "000001"
KEY = "2024-09-27"
IDEA = Idea(
    "XSHE", CODE, "buy", PM + 10**9, PM, 10.0, 2000.0, 11.0, 10.0, 10.0, PM + 10**11
)
REF = {
    "exchange": "XSHE",
    "valid_prices": True,
    "halted": False,
    "limit_up_fen": 1100,
    "limit_down_fen": 900,
}


def test_original_queue_and_partial():
    prior = m.account.initial(
        m.account.Seed(
            99990000.0, {CODE: 1000}, {CODE: 10.0}, *m.active.Active.fee_rates
        )
    )
    market = m.account.Day(KEY, {CODE: 11.0}, {CODE: 9.0}, {CODE: 10.0})
    q = m.agreement.ResearchQueue(prior, market)
    for ns, side, kind, n in zip(
        m.feed.CUTS, ["buy", "sell"], ["open", "close"], [200, 100], strict=True
    ):
        q.advance(ns)
        book = SimpleNamespace(
            code=CODE, date=KEY, exchange="XSHE", received_ns=ns - 10**9
        )
        i = q.reserve(
            kind, book, side, 200, 1000, 1000, next(iter(q.open_legs()), None)
        )
        t = ns + m.events.LAG
        ack = t + 50_000_001
        fill = m.events.Print(
            t, t + 1, ack, n, 1000, n * 1000 * (9 if side == "buy" else 59)
        )
        q.schedule(
            i,
            m.active.ActiveTape(
                KEY,
                CODE,
                side,
                i.order_id,
                t,
                (fill,),
                ack,
                "filled" if n == 200 else "cancel",
            ),
            "ok",
        )
        q.advance(ack - 1)
        if side == "sell":
            assert q.view(CODE, i.leg_id)["free"] == pytest.approx(
                prior["free"] - 2000.18, abs=1e-7
            )
    orig = m.agreement.finish_accounts({"a": q})["a"]
    orig["state"].pop("free_residual", None)
    stats = m.replay(
        prior,
        market,
        orig,
        {"used_fen": 200018, "budget_fen": 300000000, "free_fen": 9999000000},
    )["stats"]
    assert (
        stats["residual"] == 100
        and stats["remaining_old"] == 900
        and stats["unused_old"] == 800
    )
    assert stats["receipts"] == pytest.approx(999.41)
    orig["state"]["free"] += 0.01
    with pytest.raises(ValueError, match="state mismatch"):
        m.replay(
            prior,
            market,
            orig,
            {"used_fen": 200018, "budget_fen": 300000000, "free_fen": 9999000000},
        )


def test_conditional_relay():
    other = replace(IDEA, code="000002", side="sell", ns=PM + 2 * 10**9)
    rows = [
        other,
        IDEA,
        replace(IDEA, ns=CUT - 1),
        replace(IDEA, ns=PM + 3 * 10**9, side="sell"),
    ]
    signals, early, info = first(rows)
    assert first(rows[::-1]) == (signals, early, info)
    assert info["two_directions"] == info["prior_signal"] == 1
    stats = {
        "before": 1100.1,
        "after": 3300.31,
        "cap_fen": 400000,
        "left_fen": 4494,
        "last_ack_ns": CUT + 1,
        "last_cash_ack_ns": CUT,
    }
    acc = {
        "stats": stats,
        "old": {CODE: 100, "000002": 200},
        "sold": {CODE: 100},
        "locked": {},
    }
    refs = {s.code: REF for s in signals}
    items, static = candidates(KEY, signals, early, acc, refs)
    assert static["size"] == 3000 and static["would_filter"] == 1000
    funded = [x[:3] for x in items]
    result = compare(funded, acc, False)
    assert result["delta"]["additional_shares"] == 200
    assert result["with_receipts"]["sell_cover_fen"] == 220020
    assert compare(funded, acc, True)["with_receipts"]["shares"] == 0
    assert (
        compare(funded, acc, False, True)["with_receipts"]["sell_cover_fen"] == 220020
    )
    acc["locked"][CODE] = 50
    assert len(candidates(KEY, signals, early, acc, refs)[0]) == 1
    stats["last_ack_ns"] = IDEA.ns + 1
    with pytest.raises(ValueError, match="flight"):
        candidates(KEY, signals, early, acc, refs)


def test_seal_and_restart(tmp_path):
    p = tmp_path / "p"
    raw = pickle.dumps(SimpleNamespace())
    p.write_bytes(raw)
    with pytest.raises(ValueError, match="payload"):
        source.decode(p, "0" * 64, len(raw))
    with pytest.raises(pickle.UnpicklingError):
        source.decode(p, hashlib.sha256(raw).hexdigest(), len(raw))
    q = tmp_path / "q"
    for _ in range(2):
        assert checkpoint(q, {}, lambda: {"v": 4}) == {"v": 4}
    assert checkpoint(q, {}, lambda: pytest.fail("duplicate")) == {"v": 4}
    with pytest.raises(ValueError, match="identity"):
        checkpoint(q, {"daily": "different"}, lambda: None)
    q.write_bytes(q.read_bytes().replace(b'"v":4', b'"v":5'))
    with pytest.raises(ValueError):
        checkpoint(q, {}, lambda: None)
