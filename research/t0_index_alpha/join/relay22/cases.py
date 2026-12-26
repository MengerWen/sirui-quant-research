"""Structured inputs only, same fixed upstream versions as the deployed gate."""

from copy import deepcopy

import audit
import pilot
import pytest

from research.t0_index_alpha.join.after.launch import publish
from research.t0_index_alpha.join.relay21.adapter import validate
from research.t0_index_alpha.join.relay21.cases import AM, PM, A, B, D, S, plan


def test_missing_band_and_fee():
    assert audit.pressure(100, 100000, 9, None) is None
    assert audit.pressure(100, 100000, 9, 900) == 10063
    with pytest.raises(ValueError):
        audit.pressure(100, 100000, 8, 900)


def test_release_cross_stock_and_boundary():
    rows = plan([(A, AM, "sell", 260000), (B, PM, "sell", 80000)])["orders"]
    validate(D, {"orders": rows, "eligible": False, "day": D, "queries": 0})
    q = rows[0]["arms"][0][0]
    ev = {0: {"q": q, "cancel": None, "cover": [PM + 1, 100000 * 1100 * 100009]}}

    def run(policy):
        return pilot.flow(rows, ev, 0, policy)[0]["qty"]

    old = run("isolated")
    assert run("relay") == old
    ev[0]["cover"][0] = PM
    assert run("relay") > old == run("cancel")
    ev[0]["cover"] = None
    assert run("relay") == old
    with pytest.raises(ValueError):
        pilot.flow(rows + rows, {}, 0, "isolated")


def test_w25_partial_unknown():
    b = pilot.tail_book
    o = {
        "qty": 300,
        "code": A,
        "sell": 999,
        "up": 1100,
        "ns": AM,
        "ends": {"60m": PM},
        "cover": b.ceiling(330000 * 100009),
    }
    e = {
        "reason": "partial",
        "filled": 150,
        "gross_fen": 150000,
        "fee_1e7": 150000 * 59,
        "depth_loss": 150,
        "limit_loss": 0,
        "e": AM + 3 * S,
        "r": AM + 3 * S + 10,
        "ack": AM + 3 * S + 10 + pilot.LAG,
    }
    book = {
        "reason": "ok",
        "e": PM + 3 * S,
        "r": PM + 3 * S + 10,
        "ask": [[1000, 100]] + [[0, 0]] * 9,
    }

    def evidence(price):
        x, t = b.result(o, e, book, "60m", price)
        return {
            "values": t,
            "entry": e,
            "exit": x,
            "mode": "base",
            "horizon": "60m",
            "sellable": None,
            "terminal": None,
            "limit": price,
        }

    z = evidence(None)
    s = pilot.money(o, z)
    assert s["pending"] == 50 and s["unknown"] == 100 and s["cover"] is None
    z = evidence(1000)
    assert pilot.money(o, z)["cover"] == [
        PM + 3 * S + 10 + pilot.LAG,
        1100 * 100 * 100009 - 6800000,
    ]
    z["entry"]["ack"] -= 1
    with pytest.raises(ValueError):
        pilot.money(o, z)


def test_original_identity_and_reentry(tmp_path):
    doc = plan([(A, AM, "sell", 300), (B, PM, "buy", 500)])
    path = tmp_path / "freeze.json"
    pin = publish(path, doc)
    stamp = path.stat().st_mtime_ns
    assert publish(path, doc) == pin and path.stat().st_mtime_ns == stamp
    other = deepcopy(doc)
    other["orders"][0]["pre"]["code"] = B
    with pytest.raises(ValueError):
        publish(path, other)
    with pytest.raises(ValueError):
        validate(D, other)


def test_joint_gap_without_band():
    rows = plan([(A, AM, "buy", 300)])["orders"]
    p = rows[0]["pre"]
    prev = audit.prev
    row = [
        prev.DIMS.index(("XSHE", "main", "buy", "am")),
        prev.TIMES.index(AM),
        0,
        prev.LIMITS.index("within"),
        0,
        0,
        prev.cash(p),
        [[0, 0, 1]],
    ]
    post = {"rows": [row], "unit": [[[None]]]}
    empty = {
        "within": 0,
        "unknown_qty": 0,
        "paired_qty": 0,
        "proxy": None,
        "accepted": 0,
        "used_fen": 0,
        "qty": 0,
        "reserve_fen": 0,
    }
    x = {
        "solo": empty,
        "both": empty,
        "buy": empty
        | {
            "within": 1,
            "unknown_qty": 300,
            "qty": 300,
            "accepted": 1,
            "used_fen": 300027,
        },
        "sell_delta": 0,
        "buy_contribution": 0,
        "relief": 0,
    }
    result, gaps = audit.classify(rows, post, dict.fromkeys(audit.BUDGET, x))
    assert result["gap_union"] == result["gap_shared"] == len(gaps) == 1
    assert result["terms"]["2550000"]["joint_stressed"] is None
    assert result["terms"]["3000000"]["gap_debit"] == 300027
    row[1] += 1
    with pytest.raises(ValueError):
        audit.classify(rows, post, dict.fromkeys(audit.BUDGET, x))
