"""No live reader. Exercise the pinned terminal producer and W9 consumer."""

import json
from copy import deepcopy

import pytest

cp = pytest.importorskip("research.t0_index_alpha.capacity.close_packet")
cm = cp.cm
from research.t0_index_alpha.ledger.tests import test_close_mark as fixture

from .day_source import commit_bytes, encode
from .projection import document

DAY = cm.DAYS[0]


@pytest.fixture
def sample(tmp_path, monkeypatch):
    for k in ("read_l1_day_page", "fetch_l1_day", "run_l1_query"):
        monkeypatch.setattr(cm.l1_io, k, lambda *a, **kw: pytest.fail("external read"))
    root = tmp_path / "daily"
    assert fixture.fixture(root) == cp.DEMO
    commit_bytes(tmp_path / "review.json", encode(cp.DEMO_REVIEW))
    commit_bytes(tmp_path / "original.json", encode(cp.DEMO_SOURCE))
    return root, tmp_path, cp.SyntheticReader()


def test_day_scope_and_missing_manifest(sample):
    root, cache, r = sample
    for day in ("2024-12-18", "2025-10-01"):
        with pytest.raises(ValueError, match="scope"):
            cp.assemble(root, day, cache, r)
    with pytest.raises(ValueError):
        cp.freeze(root, DAY)
    with pytest.raises(ValueError, match="producer"):
        cp.review(cache, cm.PIN)
    (root / DAY / "missing.json").write_bytes(
        (root / cm.DAYS[1] / "missing.json").read_bytes()
    )
    with pytest.raises(ValueError):
        cp.assemble(root, DAY, cache, r)
    assert r.calls == 0


def test_partial_resume_and_idempotence(sample, monkeypatch):
    root, cache, r = sample
    original = cp._page

    def stop(*a):
        if r.calls == 5:
            raise InterruptedError
        return original(*a)

    monkeypatch.setattr(cp, "_page", stop)
    with pytest.raises(InterruptedError):
        cp.assemble(root, DAY, cache, r)
    monkeypatch.setattr(cp, "_page", original)
    pin = cp.assemble(root, DAY, cache, r)
    assert pin == cp.assemble(root, DAY, cache, r) and r.calls == 20
    state = cp.freeze(root, DAY, synthetic=True)
    packet = document(cache / (DAY + ".json"), pin)
    result = cp.mark(state, packet, cache)
    assert result["priced"] == 20 and result["arms"]["T"]["value_fen"] == 2000 * 1001
    assert (
        result["account_net_yuan"] is None
        and result["historical_availability_ns"] is None
    )
    assert (
        result["pairs"]["T-D"]["value_fen"]
        == result["arms"]["T"]["value_fen"] - result["arms"]["D"]["value_fen"]
    )
    for k, v in (
        ("unit", "fen"),
        ("currency", "USD"),
        ("adjustment", "pre"),
        ("price_type", "last"),
        ("date", cm.DAYS[-1]),
        ("source_review_sha256", "0" * 64),
        ("manifest", cm.PIN),
    ):
        with pytest.raises(ValueError):
            cp.mark(state, {**packet, k: v}, cache)
    for k, v, reason in (
        ("volume", "0", "halt_or_no_activity"),
        ("close", None, "invalid_close"),
        ("close", "10.011", "invalid_close"),
    ):
        bad = deepcopy(packet)
        bad["records"][0][k] = v
        m = cp.mark(state, bad, cache)
        assert m["rejected"] == {reason: 1} and m["arms"]["T"]["value_fen"] is None
    missing = deepcopy(packet)
    missing["records"].pop()
    missing["pages"][-1].update(read_rows=0, retained_rows=0, bytes_read=0)
    assert cp.mark(state, missing, cache)["rejected"] == {"absent": 1}
    path = next((cache / DAY).glob("*/page.json"))
    path.write_bytes(b"{}")
    with pytest.raises(ValueError):
        cp.assemble(root, DAY, cache, r)
    assert r.calls == 20


@pytest.mark.parametrize("file", ["review", "original"])
def test_review_is_independent_of_cache(sample, file):
    root, cache, r = sample
    pin = cp.assemble(root, DAY, cache, r)
    path = cache / (file + ".json")
    path.write_bytes(encode({**json.loads(path.read_bytes()), "unit": "fen"}))
    with pytest.raises(ValueError):
        cp.assemble(root, DAY, cache, r)
    with pytest.raises(ValueError):
        cp.mark(
            cp.freeze(root, DAY, synthetic=True),
            document(cache / (DAY + ".json"), pin),
            cache,
        )
    assert r.calls == 20


@pytest.mark.parametrize(
    "field,value",
    [
        ("date", cm.DAYS[1]),
        ("upper", "000002"),
        ("query_count", 2),
        ("bytes_read", 4097),
        ("retained_rows", 2),
        ("sql_sha256", "0" * 64),
    ],
)
def test_bad_page_stops_without_retry(sample, field, value):
    root, cache, r = sample
    read = r.read

    def wrong(table, *, telemetry, **kw):
        return read(table, telemetry=lambda row: telemetry({**row, field: value}), **kw)

    r.read = wrong
    with pytest.raises(ValueError):
        cp.assemble(root, DAY, cache, r)
    with pytest.raises(ValueError, match="unknown attempt"):
        cp.assemble(root, DAY, cache, r)
    assert r.calls == 1


def test_future_page_not_opened(sample):
    root, cache, r = sample
    (root / cm.DAYS[-1] / "missing.json").write_bytes(b"poison")
    cp.assemble(root, DAY, cache, r)
    assert r.calls == 20


def test_frozen_plan_and_source_price(sample):
    root, cache, reader = sample
    needs = document(root / "manifest.json", cp.DEMO)["data"]["needs"]
    assert cp.compile_only(root, DAY, needs[DAY], synthetic=True)["queries"] == 0
    with pytest.raises(ValueError):
        cp.compile_only(root, DAY, needs[cm.DAYS[-1]], synthetic=True)
    pin = cp.assemble(root, DAY, cache, reader)
    packet = document(cache / (DAY + ".json"), pin)
    packet["records"][0]["close"] = "1001"
    with pytest.raises(ValueError):
        cp.mark(cp.freeze(root, DAY, synthetic=True), packet, cache)
