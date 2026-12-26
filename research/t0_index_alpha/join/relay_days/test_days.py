from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from ..relay_check.demand import Idea
from .__main__ import checkpoint, summarize
from .demand import BUDGET, CUT, PM, estimate, first, reduce_day
from .weights import SDK, projection, sdk_root, table

DAY = date(2024, 9, 30)
CODE = "000001"
A = ("XSHE", CODE)
R = Idea(*A, "buy", PM + 1, PM, 10, 2000, 11, 10, 10, PM + 10**12)
W = {A: Decimal(".001")}


def test_independent_windows_and_residual():
    sells = replace(R, side="sell", ns=CUT, available=CUT - 10**9)
    morning = replace(R, ns=CUT - 1, available=CUT - 2)
    afternoon = replace(R, side="sell", ns=PM + 2)
    rows = [sells, R, morning, afternoon]
    day = reduce_day(DAY, rows, {"sdk": W, "seed": None})
    assert day == reduce_day(DAY, rows[::-1], {"sdk": W, "seed": None})
    assert day["prior"] == "2024-09-27"
    mid = day["periods"]["pre_lunch"]["sources"]["sdk"]["base"]
    assert mid["reserved"] == 220020 and mid["required"] == 220020 - 200000 + 118
    pm = day["periods"]["afternoon"]
    assert pm["signals"]["two_sides"] == pm["signals"]["morning_overlap"] == 1
    assert pm["sources"]["sdk"]["base"]["used"] == 200018
    assert pm["sources"]["sdk"]["exhausted"]["required"] == 0
    assert pm["sources"]["seed"]["base"] is None
    assert pm["sources"]["seed"]["coverage"]["no_day"] == 1
    assert first([R, replace(R, side="sell"), afternoon], set())[0] == []
    bad = replace(R, exit_ns=1)
    assert estimate(DAY, [bad], set(), W) == estimate(DAY, [R], set(), W)


def test_stock_order_budget_and_directions():
    rows = [
        replace(R, requested=2_000_000),
        replace(R, requested=2_000_000, code="000002", ns=R.ns + 1),
    ]
    weights = {A: Decimal(".03"), ("XSHE", "000002"): Decimal(".03")}
    out = estimate(DAY, rows, {A}, weights)
    a, b = out["base"], out["exhausted"]
    assert a["required"] == 400036000 and a["used"] <= BUDGET
    assert a["proposed_buy"] == 299900 and a["clipped_buy"] == 1
    assert b["used"] == 200018000 and b["receipt_if_half_busy"] == 50018000
    q = estimate(
        DAY,
        [replace(R, code="688001", exchange="XSHG", requested=2010)],
        set(),
        {("XSHG", "688001"): Decimal(".001")},
    )
    assert q["base"]["proposed_buy"] == 201


def test_raw_missing_and_code_day():
    def row(n):
        return {"order_book_id": "302132.XSHE", "weight": n}

    assert table("2024-09-27", [row(None)], 1) == {("XSHE", "300114"): None}
    with pytest.raises(ValueError):
        table("2024-09-27", [row(0), row(None)], 2)
    for name, values in [
        ("no_row", {}),
        ("zero", {A: 0}),
        ("null", {A: None}),
        ("no_day", None),
    ]:
        assert estimate(DAY, [R], set(), values)["coverage"][name] == 1
    assert projection.PREV[projection.DAYS[0]] == date(2024, 6, 28)
    assert len(projection.PREV) == 308


def test_zero_calendar_restart(tmp_path):
    path = tmp_path / "day.json"
    doc = checkpoint(path, {}, lambda: reduce_day(DAY, [], {"sdk": W}))
    before = path.stat().st_mtime_ns
    assert checkpoint(path, {}, lambda: pytest.fail("duplicated")) == doc
    assert path.stat().st_mtime_ns == before
    with pytest.raises(ValueError, match="identity"):
        checkpoint(path, {"source": "other"}, lambda: None)
    agg = summarize({str(DAY): doc})["afternoon"]
    assert agg["signals"]["zero_signal_days"] == 1
    assert agg["sources"]["sdk"]["counts"]["zero_modelled"] == 1


def test_signed_sdk_partitions():
    for key in SDK:
        expected = "w8" if key.startswith("2024-09-") else "w7"
        assert (
            sdk_root(date.fromisoformat(key)).parent.name
            == "wenjie-t0ia-capacity-" + expected
        )
    with pytest.raises(ValueError, match="calendar"):
        sdk_root(DAY)
