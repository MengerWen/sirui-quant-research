"""Synthetic W8-like checkpoints and dated two-table input contracts."""

from copy import deepcopy
from dataclasses import replace

import pytest

from research.t0_index_alpha.capacity import valuation
from research.t0_index_alpha.ledger import run

from . import active, native_gate, reconcile
from . import agreement as am
from . import score_feed as sf
from . import score_gate as sg
from .agreement_feed import CUTS, DAYS


@pytest.fixture(scope="module")
def engine():
    with active.worker() as worker:
        yield worker


@pytest.fixture
def source(tmp_path):
    s = sg.fixture(tmp_path / "inputs")
    return sf.BoundInputs(s.market, s.usable_root, s.usable_pins, s.pair_pins)


def test_alias_precedes_ranking_and_both_streams_end(
    source, engine, tmp_path, monkeypatch
):
    log = []
    reserve = am.ResearchQueue.reserve

    def record(q, *args):
        log.append("freeze")
        return reserve(q, *args)

    monkeypatch.setattr(am.ResearchQueue, "reserve", record)

    class Poison(sg.Tables):
        @staticmethod
        def read_pre(*args):
            for r in sg.Tables.read_pre(*args):
                if r["code"] == "302132" and r["decision_ns"] == CUTS[0]:
                    r.update(strength=0.99, reason="ok", window_sha256="f" * 64)
                yield r
            log.append("pre_end")

        @staticmethod
        def read_post(*args):
            log.append("post")
            yield from sg.Tables.read_post(*args)
            log.append("post_end")

    root = tmp_path / "paired"
    api = sf.Readers(sg.Roster, Poison)
    result, replay = am.diagnose(source, root, engine, injected=api)
    assert replay == list(DAYS)
    assert (
        log[:5] == ["freeze"] * 4 + ["post"]
        and log.count("pre_end") == log.count("post_end") == 4
    )
    for day in DAYS:
        b = reconcile.read(root / (day + ".json"))
        assert (
            b["verification"]["excluded"] == 1
            and b["verification"]["coverage"]["absent"] == 0
        )
        for cut in b["cuts"]:
            assert sorted(cut["pre"]) == sorted(cut["post"]) == sg.VALID
    first = reconcile.read(root / (DAYS[0] + ".json"))
    assert first["cuts"][0]["pre"]["000002"]["rank"] == 2
    assert first["cuts"][0]["pre"]["000002"]["planned"] == 200
    assert first["accounts"]["on"]["metrics"]["remaining_shares"] > 0
    before = engine.requests
    assert am.diagnose(source, root, engine, injected=api) == (result, [])
    assert engine.requests == before
    old = deepcopy(first)
    del old["external"], old["verification"]
    old["identity"] = "0" * 64
    for cut in old["cuts"]:
        cut["pre"]["302132"] = {"reason": "missing"}
        cut["post"]["302132"] = "missing"

    def comparison():
        return reconcile.differences(old, first, sg.PARENT, sg.VALID)

    assert comparison()["equal"]
    old["accounts"]["on"]["orders"][0]["release_ns"] += 1
    diff = comparison()
    assert not diff["equal"] and not diff["tests"]["on.release_ns"]
    for dep in (
        "dynamic_t1_ledger.py",
        "continuous_sizing.py",
        "dev_catalog.py",
        "roster.py",
        "account_feed.py",
    ):
        manifest = deepcopy(result["source_manifest"])
        key = next(k for k in manifest["files"] if k.endswith("/" + dep))
        manifest["files"][key] = "0" * 64
        with monkeypatch.context() as patch:
            patch.setattr(native_gate, "manifest", lambda manifest=manifest: manifest)
            with pytest.raises(ValueError, match="checkpoint"):
                am.diagnose(source, root, engine, injected=api)
    assert engine.requests == before


@pytest.mark.parametrize(
    "key",
    ["roster", "summary", "pre", "post", "git", "binary", "sources", "mode", "usable"],
)
def test_input_poison_before_send(source, engine, tmp_path, key):
    d = DAYS[0]
    if key == "usable":
        source.usable_pins[d] = "a" * 64
    else:
        source.pair_pins[d][key] = "a" * 64
    before = engine.requests
    with pytest.raises(ValueError):
        am.diagnose(source, tmp_path / "output", engine, injected=sg.READERS)
    assert before == engine.requests


def test_non_synthetic_injection_fails_closed(source, engine, tmp_path):
    src = replace(source.market, synthetic=False)
    with pytest.raises(ValueError, match="synthetic"):
        am.diagnose(
            replace(source, market=src),
            tmp_path / "output",
            engine,
            injected=sg.READERS,
        )
    with pytest.raises(ValueError, match="mode"):
        am.evaluate(
            src,
            engine,
            {},
            valuation.DECISIONS[0],
            {},
            None,
            {},
            None,
            sg.Tables.read_pre,
            sg.Tables.read_post,
        )
    with pytest.raises(ValueError, match="mode"):
        am.diagnose(source, tmp_path / "out", engine, read_post=sg.Tables.read_post)


@pytest.mark.parametrize(
    "mode", ["bad_final_digest", "missing_stale", "extra_post", "short_post"]
)
def test_complete_stream_required_before_publication(source, engine, tmp_path, mode):
    class Broken(sg.Tables):
        @staticmethod
        def read_post(*args):
            rows = list(sg.Tables.read_post(*args))
            if mode == "missing_stale":
                rows = [r for r in rows if r["code"] != "302132"]
            if mode == "extra_post":
                rows.append(rows[-1])
            if mode == "short_post":
                rows.pop()
            yield from rows
            if mode == "bad_final_digest":
                raise ValueError("stream digest")

    root = tmp_path / "result"
    with pytest.raises(ValueError):
        am.diagnose(source, root, engine, injected=sf.Readers(sg.Roster, Broken))
    assert not list(root.glob("*.json"))


def test_all_inventory_rows_and_signed_restart(source, tmp_path, engine, monkeypatch):
    initial, _ = sf.feed.initialize(source.market)
    day = valuation.DECISIONS[0]
    ref = sf.feed.reference(source.market, day, source.market.pins(DAYS[0]), initial)
    initial["000099"] = {"code": "000099", "shares": 0}
    with pytest.raises(ValueError, match="reference coverage"):
        sf.verify(source, sg.READERS, day, initial)
    with monkeypatch.context() as p:
        p.setattr(sf.feed, "reference", lambda *args: ref)
        with pytest.raises(ValueError, match="missing inventory"):
            sf.verify(source, sg.READERS, day, initial)
        initial["000099"]["shares"] = 100
        with pytest.raises(ValueError, match="missing inventory"):
            sf.verify(source, sg.READERS, day, initial)
    publish = run.publish

    def fail(path, data):
        if path.stem == DAYS[2]:
            raise InterruptedError
        publish(path, data)

    root = tmp_path / "resume"
    with monkeypatch.context() as p:
        p.setattr(run, "publish", fail)
        with pytest.raises(InterruptedError):
            am.diagnose(source, root, engine, injected=sg.READERS)
    report, dates = am.diagnose(source, root, engine, injected=sg.READERS)
    assert dates == list(DAYS[2:])
    assert (
        report
        == am.diagnose(source, tmp_path / "control", engine, injected=sg.READERS)[0]
    )
    source.pair_pins[DAYS[0]]["binary"] = "a" * 64
    with pytest.raises(ValueError, match="checkpoint"):
        am.diagnose(source, root, engine, injected=sg.READERS)


def test_external_hash_and_mutation(tmp_path):
    assert len(bytes.fromhex(reconcile.HANDOFF)) == 32
    obj = {"original": "signed"}
    p = tmp_path / "source.json"
    p.write_bytes(run.encode(obj))
    pin = run.digest(obj)
    assert reconcile.read(p, pin) == obj
    p.write_bytes(run.encode({"original": "changed"}))
    with pytest.raises(ValueError, match="external digest"):
        reconcile.read(p, pin)
