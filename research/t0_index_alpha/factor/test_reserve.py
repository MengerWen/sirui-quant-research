from copy import deepcopy

import numpy as np
import pytest

from . import reserve as alloc
from . import reserve_results as report
from . import reserve_run as runner
from .test_intent_attribution import DAY, example


def exercise(monkeypatch, **kwargs):
    f, raw, packed = example(monkeypatch, **kwargs)
    pre = alloc.freeze(DAY, f)
    result = report.pack(
        pre,
        pre,
        [packed],
        lambda: [raw] if kwargs.get("unfunded") else pytest.fail("extra"),
    )
    o = alloc.prev.Evidence([DAY, "2025-09-29"], {DAY: [packed], "2025-09-29": []})
    outputs = []
    for spec, arm in zip(alloc.ARMS, pre["scenarios"], strict=True):
        orders = np.asarray(arm["orders"])
        e = report.Effect(
            o, np.array(result["unit"], float), orders, spec, np.zeros(1, bool)
        )
        outputs.append(e.report(o.idx == 0))
        assert e.report(o.idx == 1)[1][0][3][1] is None
        assert orders[0, 1] + arm["free_fen"] == spec[2]
    return pre, outputs


@pytest.mark.parametrize("side", ["sell", "buy"])
def test_frozen_cash_and_future_poison(monkeypatch, side):
    frozen, outputs = exercise(monkeypatch, side=side)
    gaps = ["3m", "session_end"]
    if side == "sell":
        gaps.append("entry")
    else:
        # A missing ask on buy-first invalidates the input contract before aggregation.
        with pytest.raises(ValueError):
            example(monkeypatch, side=side, gap="entry")
    for gap in gaps:
        new, miss = exercise(monkeypatch, side=side, gap=gap)
        assert new == frozen
        assert miss[0][1][0][4][1] is None
    assert exercise(monkeypatch, side=side, extra=10)[0] == frozen
    c, f = frozen["scenarios"][0:2]
    q, cost, cover, fee, gross, _ = f["orders"][0]
    assert q == 100
    if side == "sell":
        assert cost == cover == 110010 and cost - c["orders"][0][1] == gross - fee
    else:
        assert cost == gross + fee == 100110 and c == f
        assert frozen["scenarios"][5]["orders"][0][0] == 0
    assert outputs[0][1][-1][6][2] == pytest.approx(outputs[1][1][-1][6][-1])
    assert outputs[1][5][0] == outputs[1][1][-1][4][4][0] - outputs[1][1][3][4][4][0]


def test_requested_restores_only_identifiable_terms(monkeypatch):
    f, a = exercise(monkeypatch)
    g, b = exercise(monkeypatch, unfunded=True)
    assert g["scenarios"][1]["orders"][0][0] == 0
    assert g["scenarios"][9]["orders"] == f["scenarios"][1]["orders"]
    assert b[9][1][-1][3][1] == pytest.approx(a[1][1][-1][3][1])
    assert b[9][1][-1][4][1] is None
    assert b[9][1][-1][5][8] == 100
    assert exercise(monkeypatch, unfunded=True, gap="session_end")[0] == g


def test_simultaneous_stable_order_exact_fen_and_no_reuse(monkeypatch):
    f, _, _ = example(monkeypatch)
    a = f["requests"][0]
    b = deepcopy(a)
    b.update(code="301" + "099", id="b" * 64)
    for p in (a, b):
        p.update(q=200000, requested=200000, demand=200000)
        p.update(alloc.rule.cash(p, p["q"]))
    f.update(requests=[a, b], free_fen=alloc.BUDGETS[0] - 2 * a["cash_need_fen"])
    x = alloc.freeze(DAY, f)["scenarios"][1]
    assert x["orders"][0][0] == 200000 and 0 < x["orders"][1][0] < 200000
    assert x["free_fen"] < alloc.cost(a, 100, "full")[0]
    assert alloc.order(a, "q", "both", "full", 110009)[0] == 0
    star = dict(a, market="XSHG", board="star", code="688" + "099")
    for count in (199, 200, 201):
        assert alloc.order(
            star, "q", "both", "full", alloc.cost(star, count, "full")[0]
        )[0] == (count if count >= 200 else 0)
    b.update(available=b["ns"] + 1)
    with pytest.raises(ValueError):
        alloc.freeze(DAY, f)


def test_interrupted_signed_pre_then_post(monkeypatch, tmp_path):
    f, _, packed = example(monkeypatch)
    monkeypatch.setattr(runner.old, "OUT", tmp_path / "upstream")
    monkeypatch.setattr(runner, "OUT", tmp_path / "downstream")
    for root in (runner.old.OUT, runner.OUT):
        for phase in ("join", "daily"):
            (root / phase).mkdir(parents=True)
    name = DAY + ".json"
    seal = runner.commit(runner.old.OUT / "join" / name, f, runner.read)
    x = {"chain": {DAY: [seal, None]}, "w16": {DAY: "d" * 64}, "protocol": "c" * 64}
    pre, link = runner.prepare(DAY, x, "e" * 64, None)
    with pytest.raises((ValueError, OSError)):
        runner.consume(DAY, x, pre)
    pins = {
        "day": DAY,
        "protocol": x["protocol"],
        "join": seal,
        "details": x["w16"][DAY],
    }
    x["chain"][DAY][1] = runner.commit(
        runner.old.OUT / "daily" / name, {"pins": pins, "result": [packed]}, runner.read
    )
    assert runner.prepare(DAY, x, "e" * 64, link) == (pre, link)
    data = runner.consume(DAY, x, pre)
    assert data["rows"] == [packed] and not data["extra"]
    with pytest.raises(ValueError):
        runner.prepare(DAY, x, "f" * 64, link)
    with pytest.raises(ValueError):
        runner.prepare(DAY, x, "e" * 64, "0" * 64)


def test_daily_numeric_schema_and_full_gate(monkeypatch):
    f, _, packed = example(monkeypatch)
    pre = alloc.freeze(DAY, f)
    data = report.pack(pre, pre, [packed], lambda: pytest.fail("extra"))
    for row in pre["scenarios"]:
        row["orders"] *= 273
        row["free_fen"] -= 272 * row["orders"][0][1]
    data["rows"] *= 273
    data["unit"] *= 273
    summary = runner.summarize([DAY], {DAY: pre}, {DAY: data}, True)
    assert len(summary["reports"]) == 16
    assert len(summary["schema"]["horizons"]) == 5
    assert summary["reports"][1]["daily"][0][1][-1][6][0] == 273
    assert runner.run.encode(summary)
