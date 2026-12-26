import json
from decimal import Decimal
from itertools import combinations

import pytest

from . import exposure as x
from .test_frozen_rank import fixture


def test_prior_raw_keys_unscaled():
    table = {
        "000000.XSHE": Decimal(".15"),
        "000001.XSHE": Decimal(0),
        "000002.XSHE": None,
        "000003.XSHG": Decimal(".2"),
    }
    codes = ["000000", "000001", "000002", "000003"]
    assert [x.state(k, table)[0] for k in codes] == list(x.STATES[:4])
    assert x.state(codes[0], None) == ("no_day", None)
    plan = x.e.f.freeze(fixture())
    with pytest.raises(ValueError):
        x.freeze("2024-07-01", "2024-07-01", plan, table, None)
    d = x.freeze("2024-07-01", x.SEED, plan, table, None)
    assert d["mask"]["000003"][0] == "no_row"
    row = x.measure(
        codes,
        d["mask"],
        None,
        dict.fromkeys(codes, 10.0),
        {"n": 4, "seen": 4, "no_long": 0, "mid_sum": 40.0, "net_sum": 5.0},
        set(),
    )
    assert row["notional"] == 14550000 and row["nominal_mid_move"] == 14550
    assert row["positive_net_identified"] == 0
    assert row["positive_need"] == 1 and row["positive_seen"] == 1


def test_no_long_observability():
    ids = list("abcd")
    hist = dict(zip(ids, [-10.0, 4.0, 5.0, None], strict=True))
    mask = dict.fromkeys(ids, ("no_day", None))

    def evidence(n):
        return x.measure(
            ids,
            mask,
            None,
            hist,
            {"n": 4, "seen": 3, "mid_sum": -1, "net_sum": -7, "no_long": n},
            set(),
        )

    row = evidence(2)
    assignments = [sum(hist[k] or 0 for k in sub) for sub in combinations(ids, 2)]
    assert (
        min(assignments) == row["mid_no_long_lo"]
        and max(assignments) == row["mid_no_long_hi"]
    )
    assert row["mixed_net"] == -7 and row["flagged_net"] == 0 and row["mixed_seen"] == 3
    assert evidence(4)["flagged_net"] == -7 and evidence(0)["mixed_seen"] == 0
    assert row["n"] == 4 and row["seen"] == 3
    report = x.group_report({k: [dict(row, source_day=0)] for k in x.e.PARTS})
    assert report["delta"]["no_long_net_bp"] is None
    assert report["delta"]["notional"] is None


def test_schema_and_source_fence():
    day = "2024-08-06"
    data = [
        {
            "order_book_id": f"{i:06d}.XSHE",
            "date": day + "T00:00:00",
            "weight": "0.00049",
        }
        for i in range(2000)
    ]
    row = x.interval(data, [day])[day]
    assert sum(row.values()) == Decimal("0.98")
    with pytest.raises(ValueError):
        x.interval(data + [data[0]], [day])
    data[1]["date"] = "2025-10-01"
    with pytest.raises(ValueError):
        x.interval(data, [day])
    for v in ("Infinity", "NaN", "-0.01"):
        with pytest.raises(ValueError):
            x.weight("000001.XSHE", v)


def test_lock_then_outcomes_and_resume(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(x, "ROOT", root / "w22")
    monkeypatch.setattr(x, "W20", root / "w20")
    monkeypatch.setattr(x.e, "ROOT", root / "w21")
    day = "2024-07-01"
    monkeypatch.setattr(x, "SAMPLE", [day])
    fixture_x = fixture()
    fixture_x.loc["000005", x.e.T] = 9
    plan = x.e.f.freeze(fixture_x)
    x.seal(x.W20 / "full/plans" / (day + ".json"), "r", lambda: plan)
    monkeypatch.setattr(
        x, "preflight", lambda: ({day: x.SEED}, "r", {day: x.fingerprint(plan)})
    )

    def weights(axis):
        return {x.SEED: {"000005.XSHE": Decimal(".03")}}, {x.SEED: {"source": "seed"}}

    monkeypatch.setattr(x, "sources", weights)
    lock = x.ROOT / "gate/lock.json"

    def publish(path, obj):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(x.e.f.encode({"data": obj}))
        return x.sha256_file(path)

    prev = {}
    results = {"history": dict.fromkeys(fixture_x.index, 0.0), "boards": {}}
    for board in x.BOARDS:
        results["boards"][board] = {"raw": {"seen": 1, "sum_bp": 12}}
        rows = {}
        for k, parts in x.selections(plan[board]):
            rows[k] = {
                "hash": x.fingerprint(parts),
                "window": {
                    p: {
                        "n": len(ids),
                        "seen": len(ids),
                        "no_long": 0,
                        "mid_sum": 12 * len(ids),
                        "net_sum": 4 * len(ids),
                    }
                    for p, ids in parts.items()
                },
            }
        prev[board] = {"rows": rows}
    base = x.W20 / "full"
    h = publish(base / "results" / (day + ".json"), results)
    w20 = publish(base / "summary.json", {"results": {day: h}})
    monkeypatch.setattr(x.e, "W20", w20)
    target = x.e.ROOT / "full"
    h = publish(target / "days" / (day + ".json"), prev)
    w21 = publish(
        target / "summary.json",
        {"identity": {"source": w20}, "daily": {day: 1}, "checkpoints": {day: h}},
    )
    monkeypatch.setattr(x, "W21", w21)
    original = x.process

    def fail(*args):
        assert lock.exists()
        raise RuntimeError("interrupted")

    monkeypatch.setattr(x, "process", fail)
    with pytest.raises(RuntimeError):
        x.run(False)
    seal = x.sha256_file(lock)
    monkeypatch.setattr(x, "process", original)
    monkeypatch.setattr(x, "sources", lambda _: pytest.fail("weight reload"))
    x.run(False)
    summary = lock.with_name("summary.json")
    row = json.loads(summary.read_bytes())["data"]["groups"]["all"][
        "common/head/T_relative_bp-D"
    ]["in"]
    assert row["notional"] == 2910000 and row["positive_net_bp"] == 4
    stamp = summary.stat().st_mtime_ns
    x.run(False)
    assert x.sha256_file(lock) == seal and summary.stat().st_mtime_ns == stamp
    mask = lock.parent / "masks" / (day + ".json")
    obj = json.loads(mask.read_bytes())
    obj["data"]["prior"] = day
    mask.write_bytes(x.e.f.encode(obj))
    with pytest.raises(ValueError):
        x.run(False)
