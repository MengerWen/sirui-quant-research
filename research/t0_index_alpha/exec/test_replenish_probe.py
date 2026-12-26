"""Synthetic cross-check against the exact replenishment consumer and W16 page units."""
import sys
from pathlib import Path

import pandas as pd
import pytest

from research.t0_index_alpha.exec import replenish_probe as probe
from research.t0_index_alpha.exec import test_day_pre as fixture


def row(r, lots=1):
    u = probe.UNIT
    return (r-10, r, *((1001+i)*10000 for i in range(10)), *([u*lots]*10),
            *((1000-i)*10000 for i in range(10)), *([u*2*lots]*10))


def sample():
    return [row(t-100, n) for t, n in zip(probe.AT, (3, 1, 2), strict=True)]


def test_clock_and_missing():
    before, middle, end = sample()
    clean = probe.inspect(sample())
    assert clean["clock_depth_only"] and clean["feature_complete_ns"] is None
    assert not clean["strict_eligible"]
    assert probe.inspect(sample()+[row(probe.D+1)]) == clean
    assert probe.inspect(sample()+[(probe.D, end[1], *end[2:])]) == clean
    for extra in (middle, row(middle[1], 20)):
        result = probe.inspect(sample()+[extra])
        assert result["anchors"][1]["reason"] == "same_r" and not result["clock_depth_only"]
    assert not probe.inspect([before, end])["distinct_halves"]
    assert probe.inspect([row(probe.AT[0]-probe.STEP+10)])["anchors"][0]["reason"] == "stale"
    assert not probe.inspect([(before[0], 46800*probe.S, *before[2:])])["clock_depth_only"]
    with pytest.raises(ValueError):
        probe.inspect([end[:-1]])


def test_depth_terminal():
    for idx, value, expected in ((12, 7, "ask_units"), (33, 0, "bid_units"), (22, 10010000, "crossed")):
        bad = list(row(probe.D))
        bad[idx] = value
        out = probe.inspect(sample()+[bad])
        assert out["anchors"][2]["reason"] == expected and not out["clock_depth_only"]
    bad = list(sample()[0])
    bad[5] = bad[15] = 0
    assert probe.ladder(bad)[0] == "ask_hole"
    short = list(sample()[0])
    short[11] = short[21] = 0
    assert probe.ladder(short)[1]["ask10"] == 27


def test_commit_and_interruption(tmp_path):
    page = dict(input_sha256="0"*64, queries=1, bytes=500, rows=3)
    args = tmp_path, probe.CODES[0], dict(plan="1"*64, input=page)
    def fail():
        raise InterruptedError
    with pytest.raises(InterruptedError):
        probe.acquire(*args, fail)
    with pytest.raises(FileExistsError):
        probe.acquire(*args, fail)
    args = tmp_path, probe.CODES[1], args[2]
    doc = probe.acquire(*args, lambda: (page, sample()))
    assert probe.acquire(*args, fail) == doc
    (tmp_path/(args[1]+".json")).write_text("{}")
    with pytest.raises(ValueError, match="receipt drift"):
        probe.acquire(*args, fail)


def test_factor(tmp_path, monkeypatch):
    monkeypatch.setattr(fixture, "FACTOR", probe.FACTOR)
    fixture.export_deps(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    def modules():
        return {k: v for k, v in sys.modules.items() if k.split(".")[0] in {"factor", "capacity"}}
    saved = modules()
    try:
        for name in saved:
            del sys.modules[name]
        from factor import replenish
        assert Path(replenish.__file__).parent == tmp_path/"factor"
        rows = sample()
        picks = probe.inspect(rows)["anchors"]
        # Available clocks below exist only in this explicit synthetic control.
        raw = pd.DataFrame([dict(code="000001", decision_ns=probe.D, feature_complete_ns=probe.D-1,
            window_path="".join(f"{e}:{r}:0:0:1000:1001|" for e, r, *_ in rows),
            window_available_ns="".join(f"{r+1}|" for _, r, *_ in rows),
            window_levels="/".join("".join(f"{p}:{n}|" for p, n in picks[2][s]) for s in ("bid", "ask")))])
        _, _, _, full, e, r, at = replenish._flow(raw)
        assert full.all() and list(at[0]) == list(probe.AT)
        assert list(r[0]) == [a["source_received_ns"] for a in picks]
        assert list(e[0]) == [a["event_ns"] for a in picks]
        book = pd.DataFrame([dict(code="000001", event_ns=a["event_ns"],
            source_received_ns=a["source_received_ns"], feature_available_ns=a["source_received_ns"]+1,
            independent_r=True, covered=True, bid10=a["bid10"], ask10=a["ask10"]) for a in picks])
        def ok(frame):
            idx = frame.set_index(["code", "source_received_ns"])
            return replenish._recover(raw, idx, e, r, at)[0].all()
        assert ok(book)
        assert not ok(book.assign(covered=False))
        assert not ok(book.assign(event_ns=book.event_ns+1))
        assert not ok(book.assign(bid10=book.bid10+1))
        assert not ok(book.assign(feature_available_ns=probe.D))
    finally:
        for name in modules():
            del sys.modules[name]
        sys.modules.update(saved)
