import io
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from snapshot import bounded_page_io as bio

from . import range_limits as z
from .test_depth_probe import book
from .test_depth_probe import rp as exec_fixture
from .test_prior_limits import frame

rp = exec_fixture
DAY = z.DAYS[0]


def test_split_ranges_and_signed_windows():
    members = ["000001", "000003", "000006", "300001", "300003", "301100"]
    old = ["000002", "300002"]
    sig = set()
    for phase in z.WINDOWS:
        specs = z.ranges(DAY, members, old, phase)
        assert len(specs) == 5
        assert [c for s in specs for c in s.codes] == members
        with z.context(DAY):
            for spec in specs:
                lo, hi = spec.code_range
                assert all(not lo <= c <= hi for c in old)
                assert lo[:2] == hi[:2]
                sig.add(z.sql_hash(spec, phase))
                with pytest.raises(ValueError):
                    z.sql_hash(spec, "post" if phase == "pre" else "pre")
    assert len(sig) == 10
    for day, codes in [
        (DAY, members + old),
        (DAY, ["600000"]),
        ("2025-10-01", members),
        (DAY, members * 2),
    ]:
        with pytest.raises(ValueError):
            z.ranges(day, codes, old, "pre")


def stub(monkeypatch, body):
    calls = []

    def fake(*args, **kwargs):
        calls.append(1)
        return SimpleNamespace(
            stdin=io.BytesIO(),
            stdout=io.BytesIO(body),
            stderr=io.BytesIO(),
            wait=lambda: 0,
            poll=lambda: 0,
            returncode=0,
        )

    monkeypatch.setattr(bio, "query_slot", nullcontext)
    monkeypatch.setattr(bio, "seconds_until_page_allowed", lambda *a, **k: 0)
    monkeypatch.setattr(z, "account_sql_limit", lambda: 2)
    monkeypatch.setattr(z.gateway, "DB_NAME", "l2")
    monkeypatch.setattr(z.gateway, "process_peak_rss_bytes", lambda: 0)
    monkeypatch.setattr(z.subprocess, "Popen", fake)
    monkeypatch.setattr(z.time, "time", lambda: 1798294200)
    return calls


def test_gateway_filter_receipts_and_reentry(tmp_path, monkeypatch, rp):
    (spec,) = z.ranges(DAY, ["000001", "000004", "000005"], [], "pre")
    close = frame().replace(b"09:35:04", b"11:19:59").replace(b"09:35:05", b"11:20:00")
    body = (
        frame()
        + frame(code="000002", ask="bad")
        + frame(code="000005")
        + close
        + frame(r="05.100", ask="9.80")
    )
    with z.context(DAY):
        sig = z.sql_hash(spec, "pre")
    calls = stub(monkeypatch, body)
    prefix = tmp_path / "01"

    def query():
        return z.acquire(prefix, spec, "pre", sig, 64 << 20, 1_000_000)

    result = z.once(prefix, sig, query)
    assert z.once(prefix, sig, query) == result and len(calls) == 1
    assert result["metrics"]["discarded"] == 1 and result["metrics"][
        "raw_sha256"
    ] == z.p.digest(body)
    assert "000002" not in result["rows"]
    a = z.intent(DAY, "000001", {"T": 2002.00}, result["rows"]["000001"])
    assert a["intents"]["T"] == z.m.order(2002.0, [1001, 999])
    assert (
        z.intent(DAY, "000004", {"D": 1234}, result["rows"]["000004"])["intents"]["D"][
            "n"
        ]
        is None
    )
    assert (
        z.intent(DAY, "000005", {"B": 1234}, result["rows"]["000005"])["intents"]["B"][
            "sell"
        ]
        is None
    )
    order = a["intents"]["T"]
    x = z.m.replay(rp, order, [book(z.TIMES[0], 200), book(z.TIMES[1], 120)])
    totals = z.additional(
        [
            {
                "principal": 2002.0,
                "quotes": a["quotes"],
                "window": None,
                "order": order,
                "result": x,
            }
        ]
    )["totals"]
    assert totals["pending_shares"] == 80 and totals["matched_shares"] == 120
    assert totals["pending_cost_yuan"] == pytest.approx(80 * 10.01 * 1.00009)
    assert totals["matched_tick_yuan"] == pytest.approx(
        120 * (9.99 * 0.99941 - 10.01 * 1.00009 - 0.02)
    )
    assert totals["closed_net_1e7"] is None and totals["pending_mark_yuan"] is None
    assert totals["partial_yuan"] == totals["matched_yuan"]
    with pytest.raises(ValueError):
        z.once(prefix, "changed", query)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "body,cap",
    [
        (frame()[:-1], 99),
        (frame(code="000009"), 99),
        (frame() * 2, 1),
        (frame().replace(DAY.encode(), b"2025-10-01"), 99),
        (frame(e="05.000"), 99),
    ],
)
def test_stopped_page_is_not_reissued(tmp_path, monkeypatch, body, cap):
    (spec,) = z.ranges(DAY, ["000001", "000005"], [], "pre")
    with z.context(DAY):
        sig = z.sql_hash(spec, "pre")
    calls = stub(monkeypatch, body)
    prefix = tmp_path / "01"
    for _ in range(2):
        with pytest.raises(ValueError):
            z.once(prefix, sig, lambda: z.acquire(prefix, spec, "pre", sig, 4096, cap))
    assert len(calls) == 1 and prefix.with_suffix(".stop").exists()


def test_launch_journal_and_empty_attempts(tmp_path):
    prefix = tmp_path / "03"
    calls = []

    def crash():
        calls.append(1)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        z.once(prefix, "sig", crash)
    with pytest.raises(ValueError):
        z.once(prefix, "sig", crash)
    with pytest.raises(ValueError):
        z.once(tmp_path / "04", "sig", None)
    assert len(calls) == 1
    with pytest.raises(ValueError):
        z.CheckedInput(io.BytesIO(), "invalid").write(b"changed")
    assert z.additional([])["totals"]["matched_yuan"] is None
