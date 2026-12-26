from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from . import native_priors as n

PIN = "3" * 64


class Source:
    rate = n.RATE
    __version__ = "3.5.3.1"

    def __init__(self, fail=""):
        self.fail = fail
        self.calls = []
        self.quota = 0

    def _prepare(self):
        self.quota += 1
        if self.fail == "denied":
            raise PermissionError
        return self, n.LIMIT - 1 if self.fail == "budget" else 10 * n.LIMIT

    def index_weights_ex(self, index, *, start_date, end_date):
        self.calls.append((index, start_date, end_date))
        if self.fail == "timeout":
            raise TimeoutError
        if self.fail == "empty":
            return None
        rows = n.ga.fixture(start_date)["data"]
        df = pd.DataFrame(rows)
        df["date"] = pd.Timestamp(start_date)
        if self.fail == "mixed":
            df.loc[1, "date"] = pd.Timestamp("2025-10-01")
        if self.fail == "index":
            df["index"] = "other"
        if self.fail == "repeat":
            df.loc[1, "order_book_id"] = df.loc[0, "order_book_id"]
        if self.fail == "size":
            df.loc[1, "weight"] = "9" * n.LIMIT
        return df.set_index(["date", "order_book_id"])

    def _remaining(self):
        self.quota += 1
        return {
            "unknown": None,
            "excess": 8 * n.LIMIT,
            "drift": 11 * n.LIMIT,
            "lag": 10 * n.LIMIT,
        }.get(self.fail, 10 * n.LIMIT - 100)


def check():
    return 8000


@pytest.mark.parametrize(
    "who,mode,owner,offset",
    [
        ("wangly", 0o100600, 123, -1),
        ("wenjie", 0o100644, 123, -1),
        ("wenjie", 0o120600, 123, -1),
        ("wenjie", 0o100600, 456, -1),
        ("wenjie", 0o100600, 123, 0),
    ],
)
def test_identity(who, mode, owner, offset):
    with pytest.raises(ValueError):
        n.identity(
            Path("/home") / who,
            123,
            SimpleNamespace(st_mode=mode, st_uid=owner),
            n.DEADLINE + timedelta(seconds=offset),
        )


def test_frozen_dates(tmp_path):
    assert n.gd.fingerprint(n.frozen()) == n.PLAN
    s = Source()
    for stamp in (
        "2024-09-24",
        "2025-10-01",
        n.frozen()["conditional"]["pages"][4]["start_date"],
    ):
        with pytest.raises(ValueError):
            n._fetch(s, tmp_path, stamp, PIN, check)
    assert not s.quota and not s.calls


@pytest.mark.parametrize(
    "reason",
    [
        "budget",
        "denied",
        "timeout",
        "empty",
        "mixed",
        "index",
        "repeat",
        "size",
        "unknown",
        "excess",
        "drift",
    ],
)
def test_stop_and_claim(tmp_path, reason):
    pytest.importorskip("research.t0_index_alpha.join.relay_days.weights")
    s = Source(reason)
    with pytest.raises((ValueError, PermissionError, TimeoutError)):
        n.run_gate(tmp_path, PIN, s, check)
    if reason in ("denied", "budget"):
        assert not s.calls
    else:
        assert len(s.calls) == 1 and s.quota == 2
        second = Source()
        with pytest.raises(ValueError):
            n.run_gate(tmp_path, PIN, second, check)
        assert not second.calls and not second.quota
    assert not (tmp_path / "anonymous.json").exists()


def test_reentry(tmp_path, monkeypatch):
    pytest.importorskip("research.t0_index_alpha.join.relay_days.weights")
    first = Source("lag")
    real = n._claim

    def stop(path, p, pin):
        if p == n.PRIOR[1]:
            raise InterruptedError
        real(path, p, pin)

    with monkeypatch.context() as m:
        m.setattr(n, "_claim", stop)
        with pytest.raises(InterruptedError):
            n.run_gate(tmp_path, PIN, first, check)
    s = Source()
    report = n.run_gate(tmp_path, PIN, s, check)
    assert first.calls + s.calls == [("932000.INDX", p, p) for p in n.PRIOR]
    assert report["quota_delta"] == 300 and report["remaining"] == 190
    assert report["pages"][0]["markets"]["XSHG"]["null"] == 1
    assert report["pages"][0]["markets"]["XSHE"]["zero"] == 1
    assert len(report["squeeze_remaining"]) == 5
    assert report == n.run_gate(tmp_path, PIN)
    again = Source()
    assert n.run_gate(tmp_path, PIN, again, check) == report
    assert not again.quota and not again.calls
    next(tmp_path.rglob("weights.*.json")).write_bytes(b"{}")
    with pytest.raises(ValueError):
        n.run_gate(tmp_path, PIN, again, check)
    assert not again.calls
