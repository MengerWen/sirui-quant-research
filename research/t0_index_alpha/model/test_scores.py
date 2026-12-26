import json
import math

import pandas as pd
import pytest

from . import scores as s

DAY = min(s.c.PINS)
CODES = [f"{i:06d}" for i in range(1, 52)]


def test_daily_masks_order_and_identity(tmp_path):
    old, wrong = s.m._OLD[1], s.m._NEW[1]
    codes = CODES + [old, wrong]
    values = {a: dict.fromkeys(codes, 0.0) for a in s.ARMS}
    values["D"].pop(old)
    values["D"][wrong] = 100
    values["B"].pop(CODES[0])
    values["T"][old] = None
    values["T"][CODES[-1]] = -1
    values["D"][CODES[-1]] = 1
    doc, report = s.day_slice(DAY, codes, values, {a: "b" * 64 for a in s.ARMS})
    assert [r["code"] for r in doc["rows"]] == CODES + [old]
    assert doc["rows"][-1]["scores"]["D"] is None
    assert not doc["trading_eligible"] and all(
        v is None for r in doc["rows"] for v in r["ready_ns"].values()
    )
    board = report["boards"]["00"]
    assert board["common"] == 51 and board["all_five"] == 50
    assert board["paired"]["D"]["head_sha256"] == s.digest([CODES[-1], CODES[0]])
    assert board["paired"]["T"]["extension_sha256"] == s.digest([CODES[2]])
    assert report["boards"]["30"]["both_missing"] == 1
    path = tmp_path / "day.json"
    s.publish(path, doc)
    s.publish(path, doc)
    path.write_text('{"date":0,"date":1}')
    with pytest.raises(ValueError):
        s.publish(path, doc)


def test_missing_is_not_an_arm():
    values = {a: {CODES[0]: 0} for a in s.ARMS}
    values["D"] = {}
    doc, report = s.day_slice(DAY, CODES, values, {a: "missing" if a == "D" else "a" * 64 for a in s.ARMS})
    assert doc["rows"][0]["scores"]["D"] is None
    assert report["boards"]["00"]["paired"] is None
    values["D"][CODES[0]] = math.inf
    with pytest.raises(ValueError):
        s.day_slice(DAY, CODES, values, {a: "a" * 64 for a in s.ARMS})
    with pytest.raises(ValueError):
        s.day_slice("2025-10-01", CODES, values, {})


def test_mixed_footer_stops_before_body(monkeypatch):
    class Reader:
        def footer(self, key):
            return None, None, s.SimpleNamespace(num_rows=876572)

        def signed(self, *args):
            pytest.fail("body accessed")

    monkeypatch.setattr(s.sources, "intervals", lambda meta: iter([(DAY, "2025-10-01")]))
    with pytest.raises(ValueError, match="Dev"):
        s.archive(Reader(), "D")


def test_projection_reentry(tmp_path):
    f = pd.DataFrame([(d, CODES[0], 0.0) for d in s.c.PINS], columns=["date", "code", "score"])
    with pytest.raises(ValueError):
        s.split(pd.concat([f, f]))
    with pytest.raises(ValueError):
        s.split(f.assign(date="2025-10-01"))

    def read():
        return {a: s.split(f) for a in s.OLD}

    old, seal = s.cache(tmp_path, None, read)

    def deny():
        pytest.fail("release reopened")

    assert s.cache(tmp_path, seal, deny) == (old, seal)
    (tmp_path / (DAY + ".json")).write_bytes(b"{}")
    with pytest.raises(ValueError):
        s.cache(tmp_path, seal, deny)


def test_frozen_to_daily_projection(tmp_path, monkeypatch):
    from .test_cached import scores

    codes = CODES + [s.m._OLD[1], s.m._NEW[1]]
    root = tmp_path.resolve()
    monkeypatch.setattr(s, "ROOT", root)
    monkeypatch.setattr(s.m, "BASE", root / "parent")
    monkeypatch.setattr(s.m, "ROOT", root / "signed")
    monkeypatch.setattr(s.c, "ROSTERS", root)
    monkeypatch.setattr(s.c, "MODEL_ROOT", root)
    monkeypatch.setattr(
        s.c,
        "RECEIPT",
        s.publish(
            root / "model-w6-receipt.json", {"artifact_sha256": {"A/diagnostic/f2.parquet": "c" * 64}}
        ),
    )
    f = scores(codes)
    f.loc[f.model_id.str.contains("absolute"), "diagnostic_score_bp"] = -7
    for day in s.c.PINS:
        pin = s.publish(
            root / (day + ".json"),
            {"codes": codes, "date": day, "prior_date": s.p.PRIOR[day], "scope": s.p.SCOPE},
        )
        monkeypatch.setitem(s.c.PINS, day, [pin, None])
        plan = s.c.freeze(f, codes)
        parent = s.m.BASE / day
        parent.mkdir(parents=True)
        s.c.lock_day(
            parent,
            s.SimpleNamespace(roster=root / (day + ".json"), day=day, roster_sha256=pin, synthetic=False),
            f,
            codes,
            plan,
        )
        monkeypatch.setitem(s.m.PINS, f"output/{day}/frozen.json", s.file_sha256(parent / "frozen.json"))
        folder = s.m.ROOT / "output" / day
        folder.mkdir(parents=True)
        monkeypatch.setitem(
            s.COUNTER, day, s.publish(folder / "counterfactual.json", s.m.alias_check(day, f, codes, plan))
        )
    monkeypatch.setattr(s.c, "predictions", lambda: pd.concat([f.assign(date=d) for d in s.c.PINS]))
    monkeypatch.setattr(
        s, "gateway", lambda: {a: {day: dict.fromkeys(codes, 1.0) for day in s.c.PINS} for a in s.OLD}
    )
    monkeypatch.setattr(s, "original_selection", lambda d: {})
    out = root / "output"
    s.run(out, None)
    proof = json.loads((out / "summary.json").read_bytes())
    path = out / (DAY + ".json")
    assert s.file_sha256(path) == proof["days"][DAY]["sha256"]
    doc = json.loads(path.read_bytes())
    assert doc["rows"][1]["scores"] == {"T": 1, "R": 0, "TR": 0, "D": 1, "B": 1}
    f["future_fill"] = 999
    monkeypatch.setattr(s, "gateway", lambda: pytest.fail("unexpected fetch"))
    s.run(out, proof["projection_sha256"])
    (s.m.BASE / DAY / "frozen.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="外部摘要"):
        s.run(out, proof["projection_sha256"])
