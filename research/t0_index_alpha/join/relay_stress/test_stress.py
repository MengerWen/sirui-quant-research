from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from ..relay_check.demand import Idea
from ..relay_days import demand
from .__main__ import checkpoint
from .audit import analyze, bundle_flow, summarize
from .pressure import ACK, BOUNDARY, events, prepare, pressure, split, stock_quantity

DAY = date(2024, 9, 27)
A = ("XSHE", "000001")
B = ("XSHE", "000002")
W = {A: Decimal(".04"), B: Decimal(".04")}
AM = 36000 * 10**9
MID = demand.CUT
PM = demand.PM


def idea(ns, s=A, n=200000, side="buy", px=10):
    return Idea(*s, side, ns, ns - 10**9, px, px * n, 11, px, px, PM + 5 * 10**9)


def derive(rows, table=W):
    old, orders, _ = prepare(DAY, split(rows)[0], table)
    return pressure(old, orders)


def test_cash_isolation_fixed_history_and_conservation():
    rows = [idea(AM), idea(MID, B, 50000), idea(PM, B)]
    data = derive(rows)
    assert data == derive([replace(r, exit_ns=0) for r in rows[::-1]])
    a = data["afternoon"]["arms"]
    assert a["cancel"]["applications"]["proposed"] == 200000
    assert a["hold"]["prefix"]["unclosed_buy"] == 250000
    assert a["hold"]["prefix"]["free"] == 49977500
    assert a["hold"]["applications"]["proposed"] == 49900
    assert a["isolate"]["prefix"]["isolated"] == 249852500
    assert a["release"]["prefix"]["free"] == 299830000
    assert a["release"]["applications"]["proposed"] == 200000
    assert data["afternoon"]["comparisons"]["release_minus_isolate"]["added"] == 150100
    assert data["pre_lunch"]["comparisons"]["release_minus_isolate"]["added"] == 0


def test_stock_fixed_at_first_price_and_not_recycled():
    weights = {A: Decimal("0.0001")}
    rows = [idea(AM, n=900), idea(PM, n=1500, px=5)]
    a = derive(rows, weights)["afternoon"]["arms"]
    assert a["cancel"]["applications"]["proposed"] == 900
    for arm in ("hold", "release", "isolate"):
        assert a[arm]["applications"]["stock_loss_buy"] == 1500
        assert a[arm]["applications"]["proposed"] == 0
    assert stock_quantity(("XSHG", "688001"), Decimal("0.04"), 10) == 388000
    bad = derive([replace(rows[0], available=0), rows[1]], weights)
    assert bad["afternoon"]["arms"]["cancel"]["applications"]["proposed"] == 0


def test_sell_cover_opposite_and_rounding():
    rows = [idea(AM, n=200, side="sell"), idea(PM, n=200)]
    a = derive(rows, {A: Decimal("0.00003")})["afternoon"]["arms"]
    assert a["hold"]["prefix"]["reserved"] == 220020
    assert a["hold"]["prefix"]["free"] == demand.BUDGET - 20138
    for variant in ("release", "isolate"):
        assert a[variant]["prefix"]["free"] == demand.BUDGET - 136
        assert a[variant]["applications"]["proposed"] == 0
    star = ("XSHG", "688001")
    b = derive([idea(AM, star, 201), idea(PM, star, 199)], {star: Decimal(".01")})
    assert b["morning"]["arms"]["hold"]["applications"]["proposed"] == 201
    assert b["afternoon"]["arms"]["hold"]["applications"]["proposed"] == 0


def test_timing_strict_before_boundary():
    for offset, q in [(-1, 200), (0, 0), (1, 0)]:
        t = BOUNDARY[0] - ACK - events.LAG + offset
        a = derive([idea(t, n=200), idea(MID, B)])
        assert a["pre_lunch"]["arms"]["release"]["prefix"]["closed_buy"] == q


def test_direction_funnel_and_first_ties():
    rows = [
        idea(PM),
        idea(PM + 2, side="sell"),
        idea(PM + 1),
        idea(PM, B),
        idea(PM, B, side="sell"),
    ]
    firsts, c = split(rows)
    assert len(firsts[2]) == 1
    assert c["afternoon/XSHE/buy"]["repeat"] == 1
    assert c["afternoon/XSHE/sell"]["preceded_by_opposite"] == 1
    assert c["afternoon/XSHE/sell"]["excluded_tie"] == 1
    pack = {
        "signals_by_fold_start": {"x": {"total": 5, "buy": 3, "sell": 2}},
        "w4_fold_audits": [{"side": "buy", "skipped": True}],
        "w4_sigs": [
            SimpleNamespace(side=r.side, decision_at_ns=r.ns, pool_slice="CSI2000")
            for r in rows
        ],
    }
    assert bundle_flow("xshe", pack)["emitted"]["sell"] == 2
    pack["w4_sigs"].pop()
    with pytest.raises(ValueError, match="fold directions"):
        bundle_flow("xshe", pack)


def test_daily_chain_and_zero_day(tmp_path):
    cases = {}
    for i, rows in enumerate([[], [idea(AM), idea(PM, B)], [idea(PM, side="sell")]]):
        day = DAY.replace(day=25 + i)
        tables = {"range": W, "sdk": None}
        original = demand.reduce_day(day, rows, tables)
        result = analyze(day, rows, tables, original)
        with pytest.raises(ValueError, match="original reconciliation"):
            analyze(day, rows, tables, {})
        path = tmp_path / f"{day}.json"
        cases[str(day)] = checkpoint(path, {}, lambda r=result: r)
        for _ in range(2):
            assert (
                checkpoint(path, {}, lambda: pytest.fail("duplicate admission"))
                == cases[str(day)]
            )
        path.write_bytes(path.read_bytes().replace(b'"outside":0', b'"outside":1'))
        with pytest.raises(ValueError, match="digest"):
            checkpoint(path, {}, lambda: None)
    g = summarize(cases)
    assert g["sources"]["sdk"]["missing"] == 3
    assert g["sources"]["range"]["strata"]["afternoon"]["zero_proposal"] == 1
    assert g["sources"]["range"]["strata"]["afternoon"]["extra"] == 1
