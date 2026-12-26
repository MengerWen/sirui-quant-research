from copy import deepcopy
from datetime import date

import pytest

from . import bridge as b
from . import continuity as c
from . import stream as s
from .test_stream import NS, A, B, opening

PROJECT = {A: (1.0, 10.0, 0.0, 1.0, 1.0)}


def signed_day(day, ck):
    p = opening(day)
    p["ledger_pin"] = ck["sha256"]
    p["completed"] = [str(day), NS]
    p["settled"] = {"cash": s.NAV - 1000000, "shares": [[A, 1000]]}
    p["event"] = {
        "active": [A],
        "current": [A],
        "published": [str(s.PREV[day]), NS],
        "effective": [str(day), 0],
        "vintage": "v1",
        "asof": str(day),
    }
    for k in ("event", "active"):
        p["proofs"][k] = s.sha(k.encode())
    del p["release"]
    del p["proofs"]["weights"]
    return p


def check(day, p, ck):
    return c.check(day, NS, p, PROJECT, c.input_pin(p, PROJECT), ck, ck["sha256"])


@pytest.fixture
def first(tmp_path, monkeypatch):
    t = pytest.importorskip("research.t0_index_alpha.ledger.tests.test_terminal")
    args = t.inputs(tmp_path, monkeypatch)
    book = t.Continuous(**args)
    book.run_day(t.D, NS, t.PIN, t.marks)
    ck = t.read(args, t.D)
    return t, args, book, ck


def test_continuous_valuation_and_reentry(first):
    t, args, book, ck = first
    p = signed_day(t.E, ck)
    result = check(t.E, p, ck)
    assert result.status == "verified_carry" and result.target is None
    assert result.ownership.held == {A: 1000} and result.sellable == {A: 1000}
    book.run_day(t.E, NS, t.PIN, t.marks)
    end = t.read(args, t.E)
    assert end["body"]["spot_open"] == {
        "cash": result.ownership.cash,
        "shares": [[list(A), 1000]],
    }
    previous = t.mark_day(str(t.D), ck, ck["sha256"], t.packet(t.D, "T"))
    evidence = t.packet(t.E, "T", previous)
    mark = t.mark_day(str(t.E), end, end["sha256"], evidence, previous=previous)
    assert mark["close_nav"] * 100 == result.ownership.cash + 1000 * 1000 == s.NAV
    evidence["close"] = {}
    assert t.mark_day(str(t.E), end, end["sha256"], evidence, previous=previous) is None
    assert check(t.E, p, ck) == result
    replay = t.Continuous(**args)
    for day in (t.D, t.E):
        replay.run_day(day, NS, t.PIN, t.block)
    assert t.read(args, t.E) == end
    pin = c.input_pin(p, PROJECT)
    p["completed"][1] += 1
    with pytest.raises(ValueError):
        c.check(t.E, NS, p, PROJECT, pin, ck, ck["sha256"])
    assert check(t.E, p, ck).status == "clock"
    p["completed"][1] -= 1
    ck["body"]["state"]["free"] += 1
    with pytest.raises(ValueError):
        check(t.E, p, ck)


def test_effective_change_requires_snapshot(first):
    t, _, _, ck = first
    p = signed_day(t.E, ck)
    p["event"]["current"].append(B)
    result = check(t.E, p, ck)
    assert (
        result.event == "pending"
        and result.ownership.held[A] == 1000
        and result.target is None
    )
    p["release"] = opening(t.E)["release"]
    p["proofs"]["weights"] = s.sha(b"weights")
    p["snapshot"] = str(t.E)
    assert check(t.E, p, ck).event == "pending"
    p["snapshot"] = str(t.D)
    assert check(t.E, p, ck).event == "pending"
    p["weight_vintage"] = "v1"
    result = check(t.E, p, ck)
    assert result.status == "target_only" and result.target.delta[B] == 100000
    assert result.ownership.held == {A: 1000}
    p["event"]["published"] = [str(t.E), NS + 1]
    assert check(t.E, p, ck).event is None


def test_independent_gaps(first):
    t, _, _, ck = first
    p = signed_day(t.E, ck)
    for k in ("event", "members", "active", "action", "settlement", "sellable", "halt"):
        q = deepcopy(p)
        del q["proofs"][k]
        result = check(t.E, q, ck)
        assert result.status != "verified_carry"
        assert (result.ownership is None) == (k in ("action", "settlement"))
        assert (result.sellable is not None) == (k in ("event", "members", "active"))
    q = deepcopy(p)
    q["event"]["asof"] = str(t.D)
    assert check(t.E, q, ck).event is None
    q = deepcopy(p)
    q["rows"][0]["previous_close"] = 11
    assert check(t.E, q, ck).sellable is None
    p["rows"][0]["halted"] = True
    assert check(t.E, p, ck).sellable[A] == 0
    p["settled"]["shares"][0][1] = 999
    assert check(t.E, p, ck).ownership is None
    p["settled"]["shares"][0][1] = 1000
    p["rows"][0]["action"] = "split"
    assert check(t.E, p, ck).status == "action"
    p["rows"][0]["action"] = "none"
    assert check(t.E, p, ck).status == "verified_carry"
    p["ledger"]["cash_delta_fen"] = 1
    with pytest.raises(ValueError):
        check(t.E, p, ck)


def test_code_switch_and_scope(first):
    t, _, _, ck = first
    p = signed_day(t.E, ck)
    p["event"]["active"] = [("XSHE", "302132")]
    with pytest.raises(ValueError):
        check(t.E, p, ck)
    assert s._stock(("XSHE", "302132"), date(2025, 2, 17))[1] == "302132"
    with pytest.raises(ValueError):
        s._stock(("XSHE", "300114"), date(2025, 2, 17))
    ck["body"]["state"]["margin"] = 1
    ck["sha256"] = t.run.digest(ck["body"])
    assert check(t.E, signed_day(t.E, ck), ck).status == "ledger_only"


def test_request_bounds():
    jobs = b.requests_for(["2025-03-31", "2024-09-30", "2024-09-30"])
    assert len(jobs["jobs"]) == 2 and jobs["requests_made"] == 0
    assert all(
        x["start_date"] == x["end_date"] and not x["enabled"] for x in jobs["jobs"]
    )
    for stamp in ("2024-10-08", "2025-10-01"):
        with pytest.raises(ValueError):
            b.requests_for([stamp])
        with pytest.raises(ValueError):
            b.comparator(stamp, None, None)


def test_publish_interrupted_and_reentered(tmp_path, monkeypatch):
    monkeypatch.setattr(b, "plan", lambda _: ({"id": 1}, {}))

    def fail(*_):
        raise InterruptedError

    monkeypatch.setattr(b, "build", fail)
    with pytest.raises(InterruptedError):
        b.publish(None, tmp_path)
    assert (tmp_path / "plan.json").exists() and not (tmp_path / "bridge.json").exists()
    monkeypatch.setattr(b, "build", lambda *_: {"check": 1})
    assert b.publish(None, tmp_path) == b.publish(None, tmp_path)
    (tmp_path / "bridge.json").write_bytes(b"{}")
    with pytest.raises(ValueError):
        b.publish(None, tmp_path)


def test_join_calendar_and_parent(tmp_path):
    days = {
        d: {"step": "carry", "prior": p, "prior_close_pins": {}}
        for d, p in b.li.AXIS.items()
    }
    w17 = {
        d: {"event_step": "carry", "prior": p, "strict": False, "sellable": None}
        for d, p in b.li.AXIS.items()
    }
    spec = {"axis": b.li.AXIS, "pins": b.PINS}
    raw = s.encode(
        {"schema": b.SCHEMA, "plan_sha256": s.sha(s.encode(spec)), "days": days}
    )
    path = tmp_path / "bridge.json"
    path.write_bytes(raw)
    assert (
        b.load_for_join(path, s.sha(raw), spec, w17)["2024-10-08"]["previous"]
        == "2024-09-30"
    )
    w17["2025-04-01"]["prior"] = "2025-04-01"
    with pytest.raises(ValueError):
        b.load_for_join(path, s.sha(raw), spec, w17)


def test_joint_drift_chain(first):
    t, args, book, ck = first
    for day in s.DAYS[1:3]:
        p = signed_day(day, ck)
        p["rows"][0]["sellable"] = 300
        result = check(day, p, ck)
        assert result.ownership.held[A] == 1000 and result.sellable[A] == 300
        book.run_day(day, NS, t.PIN, t.marks)
        ck = t.read(args, day)
        assert ck["body"]["state"]["shares"] == {A[1]: 1000}
