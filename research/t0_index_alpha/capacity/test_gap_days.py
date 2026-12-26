from copy import deepcopy
from datetime import date

import pytest

from . import gap_archive as ga
from . import gap_days as gd


@pytest.fixture
def plan():
    weights = pytest.importorskip("research.t0_index_alpha.join.relay_days.weights")
    prior = {weights.SEED, *weights.COUNTS}
    for lo, hi, *_ in weights.RANGES.values():
        prior.update(p for p in gd.li.AXIS.values() if lo <= p <= hi)
    return gd.make_plan([d for d, p in gd.li.AXIS.items() if p in prior])


def test_scope_and_prior(plan):
    assert len(plan["axis"]) == 308 and len(plan["unknown"]) == 194
    assert plan["ordered"][:4] == gd.GATE and len(plan["lag_gaps"]) == 10
    assert set(plan["squeeze_gaps"]) <= set(plan["ordered"][:9])
    assert {x["start_date"] for x in plan["conditional"]["pages"]}.isdisjoint(
        gd.SDK_PRIORS
    )
    assert all(
        x["start_date"] == x["end_date"] < x["day"]
        for x in plan["conditional"]["pages"]
    )
    assert (
        plan["axis"]["2024-10-08"] == "2024-09-30"
        and plan["axis"]["2025-04-01"] == "2025-03-31"
    )
    with pytest.raises(ValueError):
        gd.make_plan(plan["model"][:-1])


def save(root, p, item):
    raw = gd.ds.encode(item)
    pin = gd.sha(raw)
    path = root / gd.ds.INDEX / p / f"weights.{pin}.json"
    gd.ds.commit_bytes(path, raw)
    return path, pin


def test_versions_and_consumer(plan, tmp_path):
    from research.t0_index_alpha.join.relay_days import weights
    from research.t0_index_alpha.model import exposure

    for stamp in ("2024-10-08", "2025-04-01"):
        day = date.fromisoformat(stamp)
        p = plan["axis"][stamp]
        item = ga.fixture(p)
        path, pin = save(tmp_path, p, item)
        with pytest.raises(ValueError, match="isolation"):
            ga.load_for_join(plan, tmp_path, day, pin)
        meta, table = ga.load_for_join(plan, tmp_path, day, pin, synthetic=True)
        assert not meta["strict"] and meta["sellable"] is None
        assert table == weights.table(p, item["data"], 4)
        code = "300114" if p < "2025-02-17" else "302132"
        assert ("XSHE", code) in table
        for key in (code, "000001", "000002"):
            state, val = ga.lookup(table, ("XSHE", key))
            assert (state, None if val is None else str(val)) == exposure.state(
                key, ga.for_model(table)
            )
        assert ga.lookup(table, ("XSHG", "600001")) == ("null", None)
        assert ga.lookup(
            ga.load_for_join(plan, tmp_path, day, None)[1], ("XSHE", code)
        ) == ("no_day", None)
        path.write_bytes(b"{}")
        with pytest.raises(ValueError):
            ga.load_for_join(plan, tmp_path, day, pin, synthetic=True)


@pytest.mark.parametrize(
    "change",
    [
        {"date": "2025-10-01"},
        {"request_start": "2024-09-27"},
        {"response_date": "2024-10-08"},
        {"provider": "index_weights"},
        {"weight_unit": "percent"},
        {"sdk": "3.5.3.2"},
        {"sdk_source_sha256": "0" * 64},
        {"data": []},
        {"code_space": "exchange"},
    ],
)
def test_bad_archive(plan, tmp_path, change):
    p = "2024-09-30"
    _, pin = save(tmp_path, p, ga.fixture(p) | change)
    with pytest.raises(ValueError):
        ga.load_for_join(plan, tmp_path, date(2024, 10, 8), pin, synthetic=True)


def test_scope_before_read(plan, tmp_path):
    for day in (date(2025, 10, 1), date(2024, 9, 25)):
        with pytest.raises(ValueError, match="scope"):
            ga.load_for_join(plan, tmp_path, day, "0" * 64)
    poison = deepcopy(plan)
    poison["axis"]["2024-10-08"] = "2024-10-08"
    with pytest.raises(ValueError, match="scope"):
        ga.load_for_join(poison, tmp_path, date(2024, 10, 8), "0" * 64)


def test_resume(plan, tmp_path, monkeypatch):
    root = tmp_path / "demo"
    with monkeypatch.context() as m:
        real = ga.ds.commit_bytes

        def crash(path, raw):
            if "2024-09-30" in path.parts:
                raise InterruptedError
            real(path, raw)

        m.setattr(ga.ds, "commit_bytes", crash)
        with pytest.raises(InterruptedError):
            ga.exercise(plan, root, gd.GATE)
    a = ga.exercise(plan, root, gd.GATE)
    assert a == ga.exercise(plan, root, gd.GATE)
    assert all(
        v["state"] == "needs_review"
        for v in gd.inventory(plan, gd.GATE, [root]).values()
    )
