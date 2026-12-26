"""Synthetic calendar, signed-prefix, cash and restart checks."""

from decimal import Decimal
from itertools import combinations
from pathlib import Path

import pandas as pd
import pytest

from . import inventory_rank as m


def inputs():
    codes = [b + f"{i:04d}" for b in m.f.BOARDS for i in range(100)]
    scores = pd.DataFrame(
        {a: [100 - (i % 100) for i in range(200)] for a in m.f.ARMS}, index=codes
    )
    scores.loc[codes[2], "D"] = None
    scores.loc[codes[4], "B"] = None
    scores.loc[codes[6], "T_absolute_bp"] = scores.loc[codes[5], "T_absolute_bp"]
    table = {c + ".XSHE": Decimal("0.002") for c in codes if not c.endswith("0000")}
    table[codes[10] + ".XSHE"] = None
    table[codes[11] + ".XSHE"] = 0
    table[codes[0] + ".XSHG"] = Decimal("0.1")
    return scores, table


def test_filter_prefix_identity_and_boundary():
    order = list("abcde")
    for n in range(6):
        for keys in combinations(order, n):
            states = {c: ("positive" if c in keys else "zero", None) for c in order}
            z = m.ranked(order, states)
            for key in ("2", "5"):
                k = z["counts"][key]["kept"]
                assert z["eligible"][:k] == z["market" + key]
    # One slot retained on the full list can disappear, while the new first
    # holding still receives a slot under a percentage recomputed on the subpool.
    z = m.ranked(order, {k: ("zero" if k == "a" else "positive", None) for k in order})
    assert z["market2"] == [] and z["inside2"] == ["b"] and z["seats2"] == ["b"]
    with pytest.raises(ValueError):
        m.ranked(["x", "x"], {})


def freeze():
    frame, table = inputs()
    return m.freeze_day("2024-07-01", "2024-06-28", frame, table, m.f.freeze(frame))


def priced(plan, quotes, flags):
    result = {}
    for scope in m.e.SCOPES:
        for method, band in (("market2", "head"), ("market5", "top5")):
            lists = {
                k: [
                    c
                    for b in m.f.BOARDS
                    for c in plan["arms"][scope + "/" + model]["boards"][b][method]
                ]
                for k, model in m.w.ARMS.items()
            }
            ref = m.w.price(m.w.book(lists, plan["states"]), quotes, flags)
            values = m.w.values(ref, "own", "yuan")
            ref["vectors"] = {"own": {k: [v] for k, v in values.items()}}
            result[scope + "/" + band] = ref
    return m.evaluate(plan, quotes, flags, {"books": result})


def test_prior_only_and_window_poison():
    plan = freeze()
    first = m.fp(plan)
    ids, table = inputs()
    for bad in ("2024-07-01", "2025-10-01"):
        with pytest.raises(ValueError):
            m.freeze_day("2024-07-01", bad, ids, table, m.f.freeze(ids))
    wrong = m.f.freeze(ids)
    wrong["00"]["native"]["D"]["pool"].reverse()
    with pytest.raises(ValueError):
        m.freeze_day("2024-07-01", "2024-06-28", ids, table, wrong)
    assert plan["states"][ids.index[0]][0] == "no_row"
    assert plan["states"][ids.index[10]][0] == "null"
    assert plan["states"][ids.index[11]][0] == "zero"
    label = pd.DataFrame(
        {
            "horizon": "morning",
            "label_valid": True,
            "missing_reference": False,
            "quote_review_required": False,
            "no_long": False,
            "entry_mid": 10.0,
            "entry_ask": 10.01,
            "exit_mid": 10.2,
            "exit_bid": 10.19,
        },
        index=ids.index,
    )
    a = priced(plan, *m.e.windows(label))
    label.loc[ids.index[1], "missing_reference"] = True
    label.loc[ids.index[3], "no_long"] = True
    label["exit_bid"] = 8.0
    b = priced(plan, *m.e.windows(label))
    assert first == m.fp(plan)
    key = "common/3000000/D/market2/all"
    assert (
        a[key]["net"] is not None and b[key]["net"] is None and b[key]["missing"] == 1
    )
    assert (
        a[key]["principal"] == b[key]["principal"]
        and b[key]["comparisons"]["B"]["delta"] is None
    )
    for budget in m.CASH:
        rows = [a[f"native/{budget}/D/{k}/all"] for k in m.METHODS]
        for row in rows:
            assert row["principal"] * 1.00009 + row["idle"] == pytest.approx(
                budget, abs=1e-7
            )
        assert rows[-1]["idle"] == pytest.approx(0, abs=1e-7)
        assert rows[-1]["comparisons"]["origin"]["matched"] == pytest.approx(
            0, abs=1e-7
        )
        assert rows[-1]["change"]["added"]["fees"] > 0
    assert m.fp(freeze()) == first


def test_budget_shrink_and_increment():
    d = m.allocate(["a", "b"], {"a": 2500000, "b": 1000000}, 2550000)
    assert d["invested"] == pytest.approx(2550000 / 1.00009, abs=1e-7)
    assert d["initial_scale"] < 1 and d["money"]["a"] / d["money"][
        "b"
    ] == pytest.approx(2.5)
    z = m.changes(d["money"], {"a": 2500000}, {"a": [0] * 6, "b": [0] * 6})
    assert z["added"]["principal"] > 0 > z["rescaled"]["principal"]
    assert m.allocate([], {}, 3000000)["idle"] == 3000000
    assert (
        m.compare(
            {"net": 0, "principal": 0, "observed": 0},
            {"net": 0, "principal": 0, "observed": 0},
            0,
            0,
        )["matched"]
        is None
    )


def test_plan_reader_and_crash(tmp_path):
    root = Path(tmp_path)
    day = "2024-07-01"
    path = root / "plans" / (day + ".json")

    def fail():
        raise InterruptedError

    with pytest.raises(InterruptedError):
        m.seal(path, "test", fail)
    assert not path.exists()
    original = m.seal(path, "test", freeze)
    saved = path.stat().st_mtime_ns
    assert m.seal(path, "test", fail) == original and saved == path.stat().st_mtime_ns
    sig = m.sha256_file(path)
    m.seal(
        root / "lock.json", "test", lambda: {"version": m.VERSION, "days": {day: sig}}
    )
    lock = m.sha256_file(root / "lock.json")

    def read(d):
        return m.read_allocation(root, lock, d, "common", "D", 3000000, "inside2")

    assert read(day) == original["arms"]["common/D"]["budgets"]["3000000"]["inside2"]
    with pytest.raises(ValueError):
        read("2025-10-01")
    path.write_bytes(b"{}")
    with pytest.raises(ValueError):
        read(day)
