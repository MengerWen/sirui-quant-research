"""Local, synthetic verification of the wenjie L1 roster chain."""

import hashlib
import json
from datetime import timedelta

import pytest

from . import wenjie_roster as w
from .test_reference import fail, master


def test_authorization():
    now = w.LAST_START - timedelta(minutes=1)
    cwd = w.ROOT / "repo"
    w.authorize("wenjie", cwd, "guard-ok", now)
    for args in [
        ("wangly", cwd, "guard-x", now),
        ("wenjie", cwd.parent, "guard-x", now),
        ("wenjie", cwd, "none", now),
        ("wenjie", cwd, "guard-x", w.LAST_START),
    ]:
        with pytest.raises(ValueError, match="lease"):
            w.authorize(*args)


def test_prior_only(tmp_path, monkeypatch):
    monkeypatch.setitem(w.ref.PRIOR, "2024-09-30", "2024-09-30")
    with pytest.raises(ValueError, match="date contract"):
        w.run(tmp_path, "rev", fail)


def test_compact_codes_and_replay(tmp_path):
    reads = []

    def page(table, **kw):
        reads.append((kw["day"], kw["exchange"], kw["lower"], kw["upper"]))
        return master(table, **kw)

    pin = w.run(tmp_path, "rev", page)
    assert reads == [
        (p, x, lo, hi)
        for p in ("2024-09-24", "2024-09-25", "2024-09-26", "2024-09-27")
        for x, ranges in w.ref.RANGES.items()
        for lo, hi in ranges
    ]
    assert w.run(tmp_path, "rev", fail, pin) == w.run(tmp_path, "rev", fail) == pin
    report = w.ref.read(tmp_path / "receipt.json")
    assert not report["trading_eligible"] and not report["preopen_verified"]
    assert set(report["days"]) == set(w.BASELINE)
    for date, item in report["days"].items():
        packet = w.ref.read(tmp_path / "universe" / (date + ".json"))
        assert set(packet) == {"scope", "date", "prior_date", "source_sha256", "codes"}
        assert packet["scope"] == "prior_session_reference"
        assert (
            item["codes_sha256"]
            == hashlib.sha256(
                b'["000001","000002","301001","600001","688001"]'
            ).hexdigest()
        )
        assert "codes" not in item and item["delta_vs_w6"]["sh_main"] == 1 - 1691
        assert item["total"] == 5 and item["source_sha256"] == packet["source_sha256"]
    with pytest.raises(ValueError, match="receipt pin"):
        w.run(tmp_path, "rev", fail, "0" * 64)


@pytest.mark.parametrize(
    "name",
    [
        "universe/2024-09-30.json",
        "anchors/raw/reference/2024-09-24.json",
        "roster.json",
        "receipt.json",
    ],
)
def test_pinned_files(tmp_path, name):
    pin = w.run(tmp_path, "rev", master)
    path = tmp_path / name
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="pin"):
        w.run(tmp_path, "rev", fail, pin)


def test_crash_before_receipt(tmp_path, monkeypatch):
    def stop(*args):
        raise RuntimeError

    with monkeypatch.context() as m:
        m.setattr(w, "publish", stop)
        with pytest.raises(RuntimeError):
            w.run(tmp_path, "rev", master)
    assert not (tmp_path / "receipt.json").exists()
    pin = w.run(tmp_path, "rev", fail)
    batch = tmp_path / "anchors/raw/reference/batch.json"
    batch.write_text(
        json.dumps({**w.ref.read(batch), "fetched_at": "other"}), encoding="utf8"
    )
    with pytest.raises(ValueError, match="batch identity"):
        w.run(tmp_path, "rev", fail, pin)
