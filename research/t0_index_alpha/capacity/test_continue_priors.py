from datetime import UTC, datetime, timedelta

import pytest

from . import continue_priors as c
from . import prior_authority as auth


@pytest.fixture(autouse=True)
def dependencies():
    pytest.importorskip("research.t0_index_alpha.join.relay_days.weights")
    pytest.importorskip("research.t0_index_alpha.model.exposure")


def test_order_and_scope(tmp_path):
    _, rem = c.schedule()
    pages = rem["pages"]
    assert not rem["execution_authorized"] and len(pages) == 190
    assert [p["day"] for p in pages[:5]] == c.RUSH
    client = c.MockSource()
    for page in c.gate.frozen()["conditional"]["pages"][:4] + [
        pages[0] | {"end_date": "2025-10-01"}
    ]:
        with pytest.raises(ValueError):
            c._request(tmp_path, page, client, "0" * 64, None)
    with pytest.raises(ValueError):
        c.run(tmp_path, client, synthetic=False)
    for cap, stop in ((c.TOTAL + 1, 190), (c.LIMIT, 1), (c.TOTAL, 191)):
        with pytest.raises(ValueError):
            c.run(tmp_path, client, cap=cap, stop=stop)
    assert client.checks == 0 and not client.calls


def test_signed_gate_read_only(tmp_path, monkeypatch):
    from .test_native_priors import Source, check

    reg = {"git": c.HEAD}
    pin = c.gd.publish(tmp_path, "registration.json", reg)
    proof = c.gate.run_gate(tmp_path, pin, Source(), check)
    monkeypatch.setattr(c.gate, "ROOT", tmp_path)
    monkeypatch.setattr(c, "REG", pin)
    monkeypatch.setattr(c, "REPORT", c.gd.fingerprint(proof))
    monkeypatch.setattr(c, "FIRST", c.gd.fingerprint(proof["first"]))

    def snapshot():
        return {
            f: (f.stat().st_mtime_ns, c.sha(f.read_bytes()))
            for f in tmp_path.rglob("*")
            if f.is_file()
        }

    initial = snapshot()
    assert c.read_gate() == proof and snapshot() == initial
    (tmp_path / "remaining.json").write_bytes(b"{}")
    with pytest.raises(ValueError):
        c.read_gate()


def test_prefix_resume_and_quota(tmp_path):
    a = c.MockSource()
    prefix = c.run(tmp_path, a, stop=2)
    assert len(a.calls) == 2 and a.checks == 4
    assert prefix["pages"][1]["quota_delta"] == 0 and prefix["pages"][1]["charged"] > 0
    b = c.MockSource()
    with pytest.raises(ValueError, match="reserve"):
        c.run(tmp_path, b, stop=5, cap=prefix["charged"] + c.LIMIT - 1)
    assert not b.calls and not b.checks
    full = c.run(tmp_path, b, stop=5)
    assert full["pages"][:2] == prefix["pages"]
    assert len(b.calls) == 3 and len(set(a.calls + b.calls)) == 5
    assert full == c.run(tmp_path, stop=5)
    assert full == c.run(tmp_path / "cold", c.MockSource(), stop=5)
    assert all(
        p["rows"] == 2000 and p["null"] == p["zero"] == 1 and p["sellable"] is None
        for p in full["pages"]
    )


@pytest.mark.parametrize(
    "issue",
    [
        "timeout",
        "disconnect",
        "overspend",
        "bad_quota",
        "mixed",
        "empty",
        "oversize",
        "crash",
    ],
)
def test_attempt_reserved(tmp_path, issue, monkeypatch):
    client = c.MockSource()
    request = client.index_weights_ex

    def invoke(*args, **kwargs):
        rows = request(*args, **kwargs)
        if issue == "timeout":
            raise TimeoutError
        if issue == "disconnect":
            raise ConnectionError
        if issue == "overspend":
            client.balance -= c.LIMIT
        if issue == "bad_quota":
            client.balance = None
        if issue == "mixed":
            rows[-1]["date"] = "2025-10-01"
        if issue == "empty":
            return None
        if issue == "oversize":
            rows[0]["weight"] = "9" * c.LIMIT
        return rows

    monkeypatch.setattr(client, "index_weights_ex", invoke)
    with monkeypatch.context() as m:
        if issue == "crash":
            save = c.ds.commit_bytes

            def interrupt(path, raw):
                if path.name == "seal.json":
                    raise InterruptedError
                save(path, raw)

            m.setattr(c.ds, "commit_bytes", interrupt)
        with pytest.raises((ValueError, OSError)):
            c.run(tmp_path, client, stop=2)
    assert len(client.calls) == 1 and client.checks == 2
    again = c.MockSource()
    with pytest.raises(ValueError, match="unsealed"):
        c.run(tmp_path, again, stop=2)
    assert not again.calls and not again.checks


@pytest.mark.parametrize(
    "issue", ["foreign", "seal", "payload", "request", "version", "missing"]
)
def test_cache_identity(tmp_path, issue, monkeypatch):
    c.run(tmp_path, c.MockSource(), stop=2)
    folder = tmp_path / "synthetic" / c.ds.INDEX / "2024-10-08"
    if issue == "foreign":
        (folder / "weights.other.json").write_bytes(b"{}")
    if issue == "version":
        monkeypatch.setattr(c, "GATE_CODE", "0" * 64)
    if issue == "seal":
        (folder / "seal.json").write_bytes(b"{}")
    if issue == "request":
        (folder / "weights.request").write_bytes(b"{}")
    if issue == "payload":
        next(folder.glob("weights.*.json")).write_bytes(b"{}")
    if issue == "missing":
        folder.rename(tmp_path / "isolated")
    again = c.MockSource()
    with pytest.raises(ValueError):
        c.run(tmp_path, again, stop=3)
    assert not again.calls and not again.checks


def test_denied_before_meter(tmp_path):
    client = c.MockSource()
    client.balance = c.LIMIT - 1
    with pytest.raises(ValueError, match="quota"):
        c.run(tmp_path, client, stop=1)
    assert not client.calls and not list(tmp_path.rglob("weights.request"))
    with pytest.raises((ValueError, OSError)):
        auth.execute(tmp_path, c.HEAD)


def test_separate_authority():
    now = datetime(2026, 12, 26, tzinfo=UTC)
    review = {
        "reviewer": "independent",
        "kind": "CLEAN_ROOM_AUDIT",
        "open_blockers": 0,
        "independent": True,
        "decision": "pass",
        "commit": "1" * 40,
        "gate": c.REPORT,
        "remaining": c.REMAINING,
    }
    h = c.gd.fingerprint(review)
    grant = {
        "review": h,
        "issuer": auth.OWNER,
        "dispatch": "2" * 64,
        "commit": "1" * 40,
        "gate": c.REPORT,
        "remaining": c.REMAINING,
        "gate_replay": c.REG,
        "lease_owner": auth.WORKER,
        "execution_authorized": True,
        "no_new_fees": True,
        "server": "wenjie",
        "root": str(auth.ROOT),
        "lock": "heavy_task",
        "supervised": True,
        "task": "t0-index-alpha-20261226",
        "index": c.ds.INDEX,
        "method": "index_weights_ex",
        "start": now.isoformat(),
        "end": (now + timedelta(minutes=30)).isoformat(),
        "cap": c.TOTAL,
        "rate": c.gate.RATE,
        "stop": 190,
        "prefix": 0,
        "prefix_sha256": c.initial_pin(),
    }
    auth.validate(grant, review, h, "1" * 40, now)
    for change in [
        {"execution_authorized": False},
        {"dispatch": c.SIGNATURE},
        {"server": "wangly"},
        {"end": now.isoformat()},
        {"rate": 625001},
        {"commit": c.HEAD},
        {"lease_owner": "other"},
    ]:
        with pytest.raises(ValueError):
            auth.validate(grant | change, review, h, "1" * 40, now)
    for change in [
        {"decision": "fail"},
        {"reviewer": auth.WORKER},
        {"open_blockers": 1},
        {"commit": c.HEAD},
    ]:
        with pytest.raises(ValueError):
            auth.validate(grant, review | change, h, "1" * 40, now)
