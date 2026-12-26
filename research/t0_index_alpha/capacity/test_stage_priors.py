from copy import deepcopy
from datetime import date

import pytest

from . import gap_days as gd
from . import stage_priors as sp


@pytest.fixture(scope="module")
def plan():
    weights = pytest.importorskip("research.t0_index_alpha.join.relay_days.weights")
    prior = {weights.SEED, *weights.COUNTS}
    for lo, hi, *_ in weights.RANGES.values():
        prior.update(p for p in gd.li.AXIS.values() if lo <= p <= hi)
    return gd.make_plan([d for d, p in gd.li.AXIS.items() if p in prior])


def run(plan, root, client, **kw):
    return sp.simulate(plan, root, sp.MockPermit("gate", **kw), client)


@pytest.mark.parametrize(
    "param",
    [
        {"account": "wangly"},
        {"permission": False},
        {"owner_matches": False},
        {"mode": 0o644},
        {"regular": False},
        {"source": "0" * 64},
        {"connection": "0" * 64},
        {"sdk": "3.6"},
        {"outside_session": False},
        {"bounded_init": False},
        {"signature": "0" * 64},
        {"plan_sha": "1" * 64},
        {"rate": 625001},
        {"rate": 0},
        {"call_limit": 195},
        {"byte_limit": sp.MAX_BYTES + 1},
    ],
)
def test_preflight(plan, tmp_path, param):
    client = sp.MockClient()
    with pytest.raises(ValueError):
        run(plan, tmp_path, client, **param)
    assert not client.calls and not client.quota_checks


def test_mock_only(plan, tmp_path):
    with pytest.raises(ValueError, match="simulation only"):
        run(plan, tmp_path, object())
    with pytest.raises(ValueError, match="scope"):
        sp.simulate(plan, tmp_path, sp.MockPermit("rest"), sp.MockClient())
    for day in plan["ordered"]:
        with pytest.raises(ValueError):
            gd.ds._native_day(
                date.fromisoformat(plan["axis"][day]), "weights", "september"
            )


@pytest.mark.parametrize(
    "mutation", ["live", "end", "day", "index", "order", "overlap"]
)
def test_frozen_scope(plan, tmp_path, mutation):
    p = deepcopy(plan)
    pages = p["conditional"]["pages"]
    if mutation == "live":
        p["execution_authorized"] = True
    if mutation == "end":
        pages[0]["end_date"] = "2025-10-01"
    if mutation == "day":
        pages[0]["day"] = "2024-07-01"
    if mutation == "index":
        p["conditional"]["index"] = "other"
    if mutation == "order":
        pages.reverse()
    if mutation == "overlap":
        pages[1] = pages[0]
    client = sp.MockClient()
    with pytest.raises(ValueError, match="scope"):
        run(p, tmp_path, client)
    assert not list(tmp_path.iterdir()) and not client.quota_checks


@pytest.mark.parametrize(
    "initial,opts,calls",
    [
        (None, {}, 0),
        (sp.RESERVE - 1, {}, 0),
        (sp.RESERVE, {}, 1),
        (sp.MAX_BYTES, {"call_limit": 1}, 1),
        (sp.MAX_BYTES, {"byte_limit": sp.RESERVE}, 1),
    ],
)
def test_quota(plan, tmp_path, initial, opts, calls):
    client = sp.MockClient(initial)
    with pytest.raises(ValueError):
        run(plan, tmp_path, client, **opts)
    assert len(client.calls) == calls


@pytest.mark.parametrize(
    "failure",
    [
        "timeout",
        "empty",
        "shape",
        "mixed",
        "wrong",
        "overspend",
        "quota",
        "symbol",
        "null",
    ],
)
def test_incomplete_stops(plan, tmp_path, monkeypatch, failure):
    client = sp.MockClient()
    original = client.index_weights_ex

    def response(*args, **kwargs):
        frame = original(*args, **kwargs)
        if failure == "timeout":
            raise TimeoutError
        if failure == "empty":
            return sp.MockFrame()
        if failure == "shape":
            return {}
        if failure == "mixed":
            frame[0]["date"] = "2024-09-23"
        if failure == "wrong":
            for r in frame:
                r["date"] = "2024-09-30"
        if failure == "overspend":
            client.remaining -= sp.RESERVE
        if failure == "quota":
            client.remaining = None
        if failure == "symbol":
            frame[0]["order_book_id"] = "300114.XSHE"
        if failure == "null":
            frame[1]["weight"] = None
        return frame

    monkeypatch.setattr(client, "index_weights_ex", response)
    with pytest.raises((TimeoutError, ValueError)):
        run(plan, tmp_path, client)
    assert len(client.calls) == 1 and client.quota_checks == 2
    assert len(list(tmp_path.rglob("weights.request"))) == 1
    again = sp.MockClient()
    with pytest.raises(ValueError, match="unverified"):
        run(plan, tmp_path, again)
    assert not again.calls and not again.quota_checks


def test_crash_after_seal(plan, tmp_path, monkeypatch):
    client = sp.MockClient()
    claim = sp._claim

    def interrupt(path, page):
        if len(client.calls) == 2:
            raise InterruptedError
        claim(path, page)

    with monkeypatch.context() as m:
        m.setattr(sp, "_claim", interrupt)
        with pytest.raises(InterruptedError):
            run(plan, tmp_path, client)
    second = sp.MockClient()
    gate = run(plan, tmp_path, second)
    assert len(second.calls) == 2
    assert [a for _, a, b in client.calls + second.calls if a == b] == [
        "2024-07-01",
        "2024-09-23",
        "2024-09-30",
        "2025-03-31",
    ]
    assert gate["first_bytes"] * 193 == gate["estimate_remaining_after_first"]
    assert not gate["execution_authorized"]
    assert gate["pages"][0]["after_first"]["further_pages_at_first_size"] == 193
    assert (
        gate["pages"][0]["after_first"]["remaining_estimate"]
        == gate["first_bytes"] * 193
    )
    for row in gate["pages"]:
        assert row["quota_before"] - row["quota_after"] == row["bytes"]
    assert second.waits == [sp.RESERVE / sp.RATE] * 2
    replay = sp.MockClient()
    assert run(plan, tmp_path, replay) == gate
    assert not replay.calls and not replay.quota_checks


@pytest.mark.parametrize(
    "file", ["weights.*.json", "weights.request", "receipt.json", "gate.json"]
)
def test_substitution(plan, tmp_path, file):
    gate = run(plan, tmp_path, sp.MockClient())
    path = next(tmp_path.rglob(file))
    path.write_bytes(b"{}")
    client = sp.MockClient()
    with pytest.raises(ValueError):
        sp.simulate(plan, tmp_path, sp.MockPermit("rest", gd.fingerprint(gate)), client)
    assert not client.calls and not client.quota_checks


def test_existing_other_source(plan, tmp_path):
    root = tmp_path / "synthetic" / gd.ds.INDEX / "2024-07-01"
    root.mkdir(parents=True)
    (root / "weights.other.json").write_bytes(b"{}")
    client = sp.MockClient()
    with pytest.raises(ValueError, match="unverified"):
        run(plan, tmp_path, client)
    assert not client.calls and not client.quota_checks
