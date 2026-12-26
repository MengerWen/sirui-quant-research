from copy import deepcopy

import pytest

from . import reserve as base
from . import reserve_results as prices
from . import tail_plan as plan
from . import tail_risk as risk
from . import tail_run as run
from .test_intent_attribution import DAY, example


def sample(monkeypatch, **opts):
    src, raw, atom = example(monkeypatch, **opts)
    pre = base.freeze(DAY, src)
    post = prices.pack(pre, pre, [atom], lambda: [raw])
    locked = plan.prepare(DAY, pre, True)
    result = risk.pack(locked, post, lambda: [raw])
    return locked, result, pre, post, raw


@pytest.mark.parametrize("gap", ["entry", "session_end", "60m", "3m", None])
def test_original_pressure_and_unobserved(monkeypatch, gap):
    pre, post, *_ = sample(monkeypatch, gap=gap)
    assert pre == sample(monkeypatch, extra=12)[0]
    assert pre == sample(monkeypatch)[0]
    assert pre["orders"][0]["pressure_fen"][0] == 10069
    assert pre["orders"][0]["break_even_buy_fen"][0] == 999
    f = risk.Frame([DAY], {DAY: post})
    arr, mask = f.matrix(0, 1)
    out = dict(zip(risk.FIELDS, risk.compress(arr[mask]), strict=True))
    assert out["pressure_fen"] == 10069
    if gap in ("entry", "session_end"):
        assert out["gap"] == 1 and out["gap_shares"] == 100
        assert out["proxy_net_yuan"] is None and out["gap_pressure_fen"] == 10069
    elif gap:
        assert out["additional"] == 1 and out["common"] == 0
    else:
        assert out["common"] == 1 and not post["extra"]
        assert out["net_minus_pressure"] == out["proxy_net_yuan"]
    assert pre["queries"] == 0
    assert pre["plans"]["pilot"] == pre["plans"]["primary"]


def test_empty_direction_and_corrupt_orders(monkeypatch):
    x, _, pre, _, _ = sample(monkeypatch, side="buy")
    assert x["plans"]["buyer"]["pages"] and not x["plans"]["seller"]["pages"]
    x, _, pre, _, _ = sample(monkeypatch, unfunded=True)
    assert len(x["orders"]) == 1 and not x["plans"]["seller"]["pages"]
    pre["scenarios"][5]["orders"][0][1] += 1
    with pytest.raises(ValueError):
        plan.prepare(DAY, pre, True)


def test_timing_alias_and_displacement(monkeypatch):
    pre, post, _, _, _ = sample(monkeypatch)
    with pytest.raises(ValueError):
        plan.phase(690 * plan.M)
    t = next(t for t in plan.prev.TIMES if plan.prev.schedule(t, "60m")[2])
    assert plan.prev.schedule(t, "60m")[0] > plan.prev.schedule(t, "session_end")[0]
    orders = deepcopy(pre["orders"])
    orders[0]["ends"] = [896 * plan.M] * 2
    pages, budget = plan.pages(DAY, orders, [0])
    assert len(pages) == 2 and budget[6] == 1 and budget[9] == 1
    f = risk.Frame([DAY], {DAY: post})
    f.arms[:, 2] = 0
    a = f.displacement(0, 1, f.within)
    assert a[1] == 1 and a[5] == 100 and a[7] == 110010 and a[10] == a[13]


def test_pressure_threshold_and_plan_resume(monkeypatch, tmp_path):
    a, b, pre, post, _ = sample(monkeypatch)
    _, missing, *_ = sample(monkeypatch, gap="session_end")
    f = risk.Frame([DAY], {DAY: {"rows": b["rows"] + missing["rows"]}})
    mat, live = f.matrix(0, 1)
    mat[0, risk.POS("next_mid_yuan")] += 50
    for k in ("proxy_net_yuan", "net_minus_pressure"):
        mat[0, risk.POS(k)] += 50
    vals = dict(zip(risk.FIELDS, risk.compress(mat[live]), strict=True))
    assert vals["minimum_gap_keys"] == 1 and vals["pressure_fraction"] < 1
    assert vals["net_minus_pressure"] < 0 < vals["proxy_net_yuan"]
    monkeypatch.setattr(run.parent, "OUT", tmp_path / "old")
    monkeypatch.setattr(run, "OUT", tmp_path / "new")
    for root in (run.parent.OUT, run.OUT):
        for d in ("join", "daily"):
            (root / d).mkdir(parents=True)
    name = DAY + ".json"
    seal = run.commit(
        run.parent.OUT / "join" / name,
        {"pins": {"day": DAY, "protocol": "p", "parent": "a"}, "result": pre},
        run.read,
    )
    x = {
        "protocol": "p",
        "gate": [DAY],
        "chain": {DAY: [seal, "c" * 64]},
        "parent": {DAY: ["a", "b"]},
    }
    locked, sha = run.prepare(DAY, x, "r", None)
    assert locked == a
    with pytest.raises(ValueError):
        run.consume(DAY, x, locked)
    x["chain"][DAY][1] = run.commit(
        run.parent.OUT / "daily" / name,
        {
            "pins": {"day": DAY, "protocol": "p", "parent": "b", "join": seal},
            "result": post,
        },
        run.read,
    )
    assert run.prepare(DAY, x, "r", sha) == (locked, sha)
    assert run.consume(DAY, x, locked) == b
    with pytest.raises(ValueError):
        run.prepare(DAY, x, "p", sha)
    locked["orders"] *= 273
    b["rows"] *= 273
    summary = risk.summarize([DAY], {DAY: locked}, {DAY: b}, True)
    assert summary["seller_intents"] == 273 and run.run.encode(summary)
