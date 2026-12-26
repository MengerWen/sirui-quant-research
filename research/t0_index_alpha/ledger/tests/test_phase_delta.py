"""Independent-day cash and terminal-value invariants."""

from hashlib import sha256
from itertools import combinations

import pytest
from test_close_mark import DAY, end

from research.t0_index_alpha.ledger import phase_gate as gate
from research.t0_index_alpha.ledger import run
from research.t0_index_alpha.ledger.phase_delta import (
    ARMS,
    MODES,
    compare,
    component,
    reconcile,
)


def state(h, cash=0, unknown=None, known=None, day=DAY):
    return component(
        day, {"holdings": h, "unknown": unknown or {}, "known": h if known is None else known}, cash
    )


def test_common_and_distinct_prices():
    a = state({"x": 120, "y": 55}, 40)
    b = state({"x": 120, "z": 55}, 10)
    t, p = compare(a, b)
    assert p["common_shares"] == 120 and p["signed_shares"] == 0
    assert p["identified_net_1e7"] is t["single_price_yuan"] is None
    assert t["conditional"] == {"y": 55, "z": -55}
    for price in [8, 11, 14]:
        values = {"x": 22, "y": price, "z": 11}

        def value(s, values=values):
            return s["cash"] + sum(values[k] * n * 10**7 for k, n in s["holdings"].items())

        assert value(a) - value(b) == 30 + 55 * (price - 11) * 10**7
    assert compare(a, state(a["holdings"], 10))[1]["identified_net_1e7"] == 30
    with pytest.raises(ValueError):
        compare(a, state(a["holdings"], day=gate.cm.DAYS[1]))


def test_single_gap_with_partial_sale():
    c = "000001"
    positions, metrics = gate.cm._arm(DAY, "T", [end(DAY, "T", c, 200)])
    entry = {"filled": 300, "gross_fen": 300000, "fee_1e7": 300000 * 9}
    sale = {"filled": 100, "gross_fen": 110000, "fee_1e7": 110000 * 59}
    outcome = {"entry": entry, "exit": sale, "pending": 200}
    orders = {("T", c): {"D": outcome}}
    cash = metrics["cash_delta_1e7"]
    a = state(positions, cash)
    gate.verify_outcomes("T", "D", orders, a, cash)
    t, p = compare(a, state({c: 100}))
    assert p["required_value_gap_1e7"] == -cash
    assert t["single_price_yuan"] == pytest.approx(-cash / 1e9)
    assert p["identified_net_1e7"] is None
    sale["fee_1e7"] += 1
    with pytest.raises(ValueError):
        gate.verify_outcomes("T", "D", orders, a, cash)


def test_conditional_cancellation_needs_reports():
    a = state({"x": 213}, 1, {"x": 200}, {"x": 13})
    b = state({"x": 213})
    t, p = compare(a, b)
    assert t["conditional"] == {} and t["fixed"] == {"x": -200}
    assert p["zero_delta_unknown_keys"] == 1 and p["left_unknown_exit_shares"] == 200
    assert p["identified_net_1e7"] is compare(a, a)[1]["identified_net_1e7"] is None
    assert compare(state({}, unknown={"x": None}), state({}))[1]["identified_net_1e7"] is None
    with pytest.raises(ValueError):
        state({"x": 213}, 1, {"x": 213}, {})


def test_daily_union_and_signed_differences():
    books = {}
    for i, m in enumerate(MODES):
        h = {m: 100}
        books[m] = {
            "arms": {a: {"holdings": h, "known": h, "unknown": {}} for a in ARMS},
            "full": [m],
            "cash_1e7": dict.fromkeys(ARMS, i),
            "coefficients": {"-".join(pair): {} for pair in combinations(ARMS, 2)},
        }
    shifts = {
        f"{s}_to_{t}": {
            a: {"coefficients": {s: -100, t: 100}, "cash_1e7": MODES.index(t) - MODES.index(s)}
            for a in ARMS
        }
        for s, t in combinations(MODES, 2)
    }
    inputs = {"modes": books, "time_differences": shifts}
    detail, p = reconcile(DAY, inputs)
    assert (len(detail["comparisons"]), p["identified"], p["identified_time"]) == (30, 12, 0)
    assert p["counts"]["additional_full"] == 3 and p["counts"]["difference"] == 4
    p["arms"] = {
        m: {
            arm: {
                "cash_delta_1e7": i,
                "entry_filled": 100,
                "exit_filled": 0,
                "pending_shares": 100,
                "known_pending": 100,
            }
            for arm in ARMS
        }
        for i, m in enumerate(MODES)
    }
    gate.audit_day(p)
    p["arms"]["D"]["T"]["known_pending"] -= 1
    with pytest.raises(ValueError):
        gate.audit_day(p)
    shifts["D_to_D2"]["T"]["cash_1e7"] += 1
    with pytest.raises(ValueError):
        reconcile(DAY, inputs)


def test_registration_and_sealed_sections(tmp_path):
    assert gate.stamp("a" * 40)["dates"] == gate.cm.DAYS
    path = tmp_path / "day.json"
    body = {"data": {"day": DAY, "frames": [42], "marks": {"cash": 1}, "orders": []}}
    raw = run.encode(body)
    path.write_bytes(raw)
    pin = sha256(raw).hexdigest()
    del body["data"]["frames"]
    assert gate.daily_payload(path, pin) == body
    path.write_bytes(raw.replace(b"42", b"43"))
    with pytest.raises(ValueError):
        gate.daily_payload(path, pin)


def test_atomic_verified_restart(tmp_path, monkeypatch):
    path = tmp_path.resolve() / "seal.json"
    body = {"day": DAY, "delta": 3}

    def interrupt(*_):
        raise InterruptedError()

    with monkeypatch.context() as ctx:
        ctx.setattr(run.os, "replace", interrupt)
        with pytest.raises(InterruptedError):
            gate.commit(path, body)
    assert not path.exists()
    assert gate.commit(path, body) == gate.commit(path, body, True)
    with pytest.raises(ValueError):
        gate.commit(path, {**body, "delta": 4})
    path.write_bytes(b"{}")
    with pytest.raises(ValueError):
        gate.commit(path, body, True)
