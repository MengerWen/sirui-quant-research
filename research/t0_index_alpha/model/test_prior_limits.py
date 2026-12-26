import pytest

from . import prior_limits as m
from .test_depth_probe import book
from .test_depth_probe import rp as exec_fixture

rp = exec_fixture

D = m.TIMES[0]
DAY = m.DAYS[0]
CODE = "000001"


def frame(e="04.000", r="05.000", code=CODE, ask="10.01"):
    prefix = DAY + " 09:35:"
    cols = [code, prefix + e, prefix + r, "OFFICIAL_MDDATE_MDTIME"]
    for x in (ask, "9.99"):
        cols += [x] + ["0"] * 9 + ["100"] + ["0"] * 9
    return ("\t".join(cols) + "\n").encode()


def test_receipt_cutoff_and_conflict():
    k = (DAY, CODE, D)
    a = frame()
    b = frame(r="05.001", ask="12.00")
    assert m.latest(k, b + a)["price"] == 1001
    assert m.latest(k, b)["reason"] == "no_frame"
    assert m.latest(k, a + frame(ask="10.02"))["reason"] == "same_r"
    assert m.latest(k, frame(r="04.000"))["reason"] == "invalid_clock"
    with pytest.raises(ValueError):
        m.latest(k, frame(e="05.000"))
    with pytest.raises(ValueError):
        m.latest(k, frame(code="000002"))
    with pytest.raises(ValueError):
        m.latest(k, frame().replace(DAY.encode(), b"2025-10-01"))
    assert m.latest(k, b"")["price"] is None


def test_order_and_depth(rp):
    a, b = map(book, m.TIMES)
    x = m.order(2002.0, [1001, 999])
    assert x["n"] == 200
    assert m.order(2001.99, [1001, 999])["n"] == 100
    assert m.order(2002.0, [None, 999])["n"] is None
    fill = m.replay(rp, x, [a, b])
    assert fill["entry"]["filled"] == 10
    assert fill["entry"]["limit_loss"] == 90 and fill["entry"]["depth_loss"] == 100
    assert fill["pending"] == 10 and fill["net"] is None
    a, b = [book(t, 300) for t in m.TIMES]
    fill = m.replay(rp, x, [a, b])
    assert fill["pending"] == 0
    assert fill["net"] == (999 - 1001) * 200 * 100000 - 200 * (1001 * 9 + 999 * 59)
    assert fill["stress"] == fill["net"] - 400 * 100000
    assert m.replay(rp, m.order(2002.0, [1001, None]), [a, b])["pending"] == 200
    assert (
        m.replay(rp, m.order(2002.0, [1001, 1000]), [a, b])["exit"]["limit_loss"] == 200
    )
    assert m.replay(rp, x, [{"reason": "same_r"}, b])["pending"] is None


def test_unique_plan_and_unsealed_stop(tmp_path, monkeypatch, rp):
    monkeypatch.setattr(m, "ROOT", tmp_path)
    k = (DAY, CODE, D)
    with pytest.raises(ValueError):
        m.validate_keys([k] * 16)
    with pytest.raises(ValueError):
        m.validate_keys([(DAY, "600001", D)])
    calls = []

    def fail(*args):
        calls.append(1)
        raise InterruptedError()

    monkeypatch.setattr(m, "native", fail)
    with pytest.raises(InterruptedError):
        m.fetch(rp, 0, k, b"plan", "digest", False)
    with pytest.raises(ValueError):
        m.fetch(rp, 0, k, b"plan", "digest", False)
    assert len(calls) == 1
    with pytest.raises(ValueError):
        m.fetch(rp, 1, k, b"plan", "digest", True)
    assert len(calls) == 1


def test_roster_denominator_and_conservation(rp):
    q = [{"reason": "ok"}] * 2
    o = m.order(2002.0, [1001, 999])
    frames = [book(t, 300) for t in m.TIMES]
    z = {"principal": 2002.0, "order": o, "quotes": q, "window": 12}
    missed = {"principal": 500.0, "window": None}
    rows = [missed, dict(**z, result=m.replay(rp, o, frames))]
    for limit in (None, 1000):
        x = m.order(2002.0, [1001, limit])
        rows.append(dict(z, order=x, result=m.replay(rp, x, frames)))
    t = m.collect(rows)["totals"]
    assert t["keys"] == 4 and t["outside_keys"] == 1 and t["window_keys"] == 3
    assert (
        t["entry_filled"] == 600
        and t["exit_filled"] == 200
        and t["pending_shares"] == 400
    )
    assert t["unknown_exit_shares"] == 200 and t["exit_limit_loss"] == 200
    assert m.collect(rows[2:])["totals"]["closed_net_1e7"] is None
    rows[1]["result"]["pending"] = 1
    with pytest.raises(ValueError):
        m.collect(rows)


def test_frozen_pages_offline(rp, monkeypatch, tmp_path):
    monkeypatch.setattr(m, "ROOT", tmp_path)
    n = []

    def raw(*args):
        n.append(1)
        return b'{"queries":1,"bytes":0,"rows":0}\n'

    monkeypatch.setattr(m, "native", raw)
    args = (rp, 0, (DAY, CODE, D), b"plan", "digest")
    a = m.fetch(*args, False)
    assert m.fetch(*args, True) == a and len(n) == 1
    with pytest.raises(ValueError):
        m.fetch(rp, 0, (DAY, CODE, D), b"other", "digest", True)
    assert len(n) == 1
