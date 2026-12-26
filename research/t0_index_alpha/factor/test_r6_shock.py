"""Anonymous aggregate bounds and sealed intent replay, synthetic inputs."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from . import r6_shock as audit


def test_rounding_and_pooling():
    row = {
        "n_days": 19,
        "stocks_per_day": 144.8,
        "buy_per_day": 33.4,
        "sell_per_day": 111.4,
        "buy_mid_gross_bp": 78.09,
        "sell_mid_gross_bp": 20.14,
        "mid_gross_bp_trade": 33.52,
    }
    options = audit.possibilities(row)
    assert len(options) == 3
    assert {c["total"] for c in options if c["pooled_compatible"]} == {2751, 2752}
    assert not any(
        c["pooled_compatible"]
        for c in audit.possibilities(dict(row, mid_gross_bp_trade=0))
    )


def test_calendar():
    days = [(date(2024, 9, 11) + timedelta(days=i)).isoformat() for i in range(20)]
    assert audit.neighbor(days, days) == days[:-1]
    for wrong in (days[:-1] + [days[0]], days[1:] + ["2025-10-01"], days[::-1]):
        with pytest.raises(ValueError):
            audit.neighbor(wrong, wrong)


def test_side_first_and_cash():
    from research.t0_index_alpha.join.relay_check.demand import Idea
    from research.t0_index_alpha.join.relay_days import demand
    from research.t0_index_alpha.join.relay_stress import pressure

    d = date(2024, 9, 30)
    t = 46805 * 10**9
    sell = Idea(
        "XSHE", "000001", "sell", t, t - 10**9, 10, 10000, 11, 10, 10, t + 10**11
    )
    buy = replace(sell, code="000002", side="buy")
    later = replace(buy, ns=t + 10**9, side="sell")
    rows = [later, sell, buy]
    prices = {
        ("XSHE", sell.code): Decimal("0.001"),
        ("XSHE", buy.code): Decimal("0.0008"),
    }
    tables = {
        "range": prices,
        "sdk": None,
        "dictionary": {("XSHE", sell.code): Decimal(0)},
    }
    first, flow = pressure.split(rows)
    signed = {
        "signals": flow,
        "sources": {
            k: {"coverage": pressure.prepare(d, first, tab)[2]}
            for k, tab in tables.items()
        },
    }
    out = audit.old_day(d, rows, tables, signed, pressure, demand)
    key = "afternoon/XSHE/sell"
    c = out["counts"][key]
    assert c["raw"] == c["range_positive_raw"] == 2
    assert c["first"] == c["preceded_by_opposite"] == 1
    assert out["versions"]["sdk"]["coverage"][key]["no_day"] == 1
    assert out["versions"]["dictionary"]["coverage"][key]["zero"] == 1
    costs = out["versions"]["range"]["independent_requests_only"][key]
    assert costs == {
        "open_fee_fen": 590,
        "close_fee_scenario_fen": 99,
        "sell_cover_fen": 1100099,
        "gross_fen": 1000000,
        "cash_need_fen": 100689,
    }
    poisoned = [replace(r, exit_ns=0) for r in reversed(rows)]
    other = audit.old_day(d, poisoned, tables, signed, pressure, demand)
    assert other["counts"][key]["later_exit_field"] == 0
    assert other["counts"][key]["first"] == 1 and other["versions"] == out["versions"]
    assert (
        pressure.split([sell, replace(sell, side="buy")])[1][key]["excluded_tie"] == 1
    )
    with pytest.raises(ValueError, match="W17 split"):
        audit.old_day(d, rows[:-1], tables, signed, pressure, demand)


def test_sealed_reentry(tmp_path):
    from research.t0_index_alpha.join.relay_check.__main__ import checkpoint

    path = tmp_path / "day.json"
    path.with_suffix(".tmp").write_bytes(b"{")
    pins = {"date": "2024-07-01", "prior": "2024-06-28"}
    assert checkpoint(path, pins, lambda: {"raw": 0}) == {"raw": 0}
    raw = path.read_bytes()
    assert checkpoint(path, pins, lambda: 4) == {"raw": 0} and path.read_bytes() == raw
    with pytest.raises(ValueError):
        checkpoint(path, dict(pins, date="2024-07-02"), lambda: 3)
    path.write_bytes(raw.replace(b'"raw":0', b'"raw":1'))
    with pytest.raises(ValueError):
        checkpoint(path, pins, lambda: 3)


def test_anonymous_summary_keeps_empty_days_and_unobserved_weights():
    days = ["2024-07-01", "2024-07-23"]
    g = "afternoon/XSHG/sell"
    versions = {
        s: {"available": s == "seed", "coverage": {}, "independent_requests_only": {}}
        for s in audit.SOURCES
    }
    data = {d: {"counts": {}, "versions": versions} for d in days}
    data[days[1]]["counts"] = {g: {"raw": 2, "first": 0, "preceded_by_opposite": 2}}
    meta = {m: {d: {"metrics": audit.Counter()} for d in days} for m in audit.MARKETS}
    result = audit.summarize(days, data, meta)
    assert result["emitted"][g]["zero_first_days"] == 2
    assert result["emitted"][g]["zero_raw_days"] == 1
    assert result["versions"]["range"]["days"] == []
    assert result["versions"]["seed"]["days"] == days


def test_identical_visible_totals_allow_exit_selection():
    # A conditional report of completed exits cannot identify prior intent counts.
    emitted = [("buy", True), ("sell", True)]
    expanded = emitted + [("sell", False)]
    assert [side for side, filled in expanded if filled] == [
        side for side, _ in emitted
    ]
    assert sum(side == "sell" for side, _ in expanded) == 2
    assert sum(side == "sell" for side, _ in emitted) == 1


def test_gate_seals_summary_and_binds_daily_context():
    gate = {"pins": {"calendar": "c", "weight_pins": "w"}}
    summary = {"pins": dict(gate["pins"], gate_sha=audit.PINS["gate.json"])}
    assert audit.gate_context(summary, gate) == gate["pins"]
    for field in ("calendar", "weight_pins", "gate_sha"):
        with pytest.raises(ValueError):
            audit.gate_context({"pins": {**summary["pins"], field: "x"}}, gate)
