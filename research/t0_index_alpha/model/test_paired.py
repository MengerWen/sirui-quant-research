import pytest

from . import paired as q
from .test_marked import trade


def sample():
    ids = [f"{i:06d}" for i in range(1, 102)]
    return {k: {"D": -i, "T": 0 if i == 0 else i} for i, k in enumerate(ids)}


def test_locked_head_uses_whole_t_order():
    vals = sample()
    vals["000002"]["T"] = 500
    vals["000100"]["D"] = None
    vals["000099"]["T"] = None
    g = q.select(vals)
    assert len(g["pool"]) == 99
    assert g["M"]["head"] == g["D"]["head"] == ["000001", "000002"]
    assert g["T"]["head"] == ["000002", "000101"]
    assert g["M"]["extension"] == ["000101", "000098", "000097"]
    vals["000101"]["future_open"] = 0
    assert q.select(dict(reversed(list(vals.items())))) == g
    assert q.select({k: {"T": 0, "D": 0} for k in reversed(vals)})["T"]["head"] == [
        "000001",
        "000002",
        "000003",
    ]
    with pytest.raises(ValueError):
        q.select({"000001": {"D": None, "T": 0}})


def test_fixed_quantity_diff_and_carry():
    plan = q.select(sample())
    opened, miss, left = map(trade, ["000001", "000002", "600001"])
    trades = dict.fromkeys(plan["pool"], opened)
    trades["000101"] = miss
    trades["000100"] = left
    cell = q.settle(plan, trades, {"000100": 1100})
    t = cell["groups"]["T"]["head"]
    assert (t["requests"], t["not_opened"], t["pending"], t["closed"]) == (3, 1, 1, 1)
    assert t["tick_cost_cents"] == 380
    assert t["closed_entry_cents"] == opened.entry.cash
    assert t["net_1e7"] == t["realized_net_1e7"] + t["unrealized_net_1e7"]
    d = cell["diff"]["T-D"]["head"]
    assert d["delta_1e7"] == d["in"]["net_1e7"] - d["out"]["net_1e7"]
    assert cell["diff"]["M-D"]["head"]["delta_1e7"] == 0
    assert (
        cell["diff"]["T-M"]["top5"]["delta_1e7"]
        == cell["diff"]["T-D"]["top5"]["delta_1e7"] - cell["diff"]["M-D"]["top5"]["delta_1e7"]
    )
    bad = q.settle(plan, trades, {})
    assert bad["diff"]["T-D"]["head"]["delta_1e7"] is None
    assert bad["groups"]["D"]["head"]["above_pool_yuan"] is None
    assert bad["groups"]["T"]["head"]["net_1e7"] is None
    assert q.combine([cell, bad])["groups"]["T"]["top5"]["net_1e7"] is None


def test_reentry_before_execution(tmp_path, monkeypatch):
    fake = {d: {b: q.select(sample()) for b in q.c.BOARDS} for d in q.c.PINS}
    monkeypatch.setattr(q, "plans", lambda: fake)
    root = tmp_path.resolve()
    monkeypatch.setattr(q, "ROOT", root)

    def fault():
        assert (root / "locked.json").is_file()
        raise RuntimeError("interrupted")

    monkeypatch.setattr(q, "settlements", fault)
    with pytest.raises(RuntimeError):
        q.run()

    def data():
        return {d: (dict.fromkeys(sample(), trade("000001")), {}) for d in q.c.PINS}

    monkeypatch.setattr(q, "settlements", data)
    q.run()
    path = root / "summary.json"
    pin = q.file_sha256(path)
    q.run()
    assert q.file_sha256(path) == pin
    (root / "locked.json").write_bytes(b"{}")
    monkeypatch.setattr(q, "settlements", lambda: pytest.fail("unlocked"))
    with pytest.raises(ValueError):
        q.run()


def test_day_binding_and_post_trade_poison():
    day = min(q.c.PINS)
    keys = sorted([*sample(), q.m._OLD[1], q.m._NEW[1]])
    values = {a: dict.fromkeys(keys, 0.0) for a in q.s.ARMS}
    values["D"][q.m._NEW[1]] = 50.0
    pins = dict.fromkeys(q.s.ARMS, "a" * 64)
    doc, ref = q.s.day_slice(day, keys, values, pins)
    ref["roster_sha256"] = doc["roster_sha256"]
    plan = q.day_plan(day, doc, ref, pins, keys)
    assert plan["30"]["pool"] == [q.m._OLD[1]]
    for r in doc["rows"]:
        r["future_price"] = 1
    assert plan == q.day_plan(day, doc, ref, pins, keys)
    with pytest.raises(ValueError):
        q.day_plan(max(q.c.PINS), doc, ref, pins, keys)
    doc["rows"][-1]["ready_ns"]["T"] = 0
    with pytest.raises(ValueError):
        q.day_plan(day, doc, ref, pins, keys)
    doc["rows"][-1]["ready_ns"]["T"] = None
    doc["rows"][5]["scores"]["D"] = 100.0
    with pytest.raises(ValueError):
        q.day_plan(day, doc, ref, pins, keys)
