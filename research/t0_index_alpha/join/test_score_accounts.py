"""Four fixed dates, synthetic inventories, scores, books and real native fills."""

import json
from dataclasses import replace
from hashlib import sha256

import pytest

from research.t0_index_alpha.capacity import valuation
from research.t0_index_alpha.ledger import run

from . import active, agreement
from . import score_accounts as sa
from . import score_feed as sf
from . import score_gate as sg
from .agreement_feed import CUTS, DAYS, SEC


@pytest.fixture(scope="module")
def engine():
    with active.worker() as worker:
        yield worker


def body(root, name):
    doc = json.loads((root / (name + ".json")).read_bytes())
    assert doc["sha256"] == run.digest(doc["body"])
    return doc["body"]


def run_case(root, engine, **kwargs):
    src = sg.fixture(root / "inputs", **kwargs)
    data, dates = sa.paired(src, root, engine, injected=sg.READERS)
    assert dates == list(DAYS) and data == body(root, "receipt")
    return [body(root, d) for d in DAYS]


def test_same_book_independent_depth_and_continuity(tmp_path, engine, monkeypatch):
    calls = []
    initial = valuation.load_initial
    reserve = agreement.ResearchQueue.reserve
    read_post = sg.Tables.read_post

    def seed(*args):
        calls.append("seed")
        return initial(*args)

    def freeze(q, *args):
        calls.append("freeze")
        return reserve(q, *args)

    def post(*args):
        calls.append("post")
        return read_post(*args)

    monkeypatch.setattr(valuation, "load_initial", seed)
    monkeypatch.setattr(agreement.ResearchQueue, "reserve", freeze)
    monkeypatch.setattr(sg.Tables, "read_post", staticmethod(post))
    days = run_case(tmp_path, engine, final_price=1050)
    assert calls.count("seed") == 1 and calls[:7] == ["seed"] + ["freeze"] * 5 + [
        "post"
    ]
    first, second, third, last = days
    assert first["summary"]["common_pool"] == 23
    assert first["summary"]["roster"]["excluded"] == 1
    assert "302132" not in first["scores"] and "300114" in first["scores"]
    assert first["summary"]["coverage"]["D"]["00"]["unknown_ready"] == 21
    assert first["summary"]["coverage"]["R"]["00"]["missing"] == 21
    assert first["summary"]["accounts"]["T"]["tail"]["rejects"] == {"no_old": 1}
    assert first["summary"]["accounts"]["D"]["head"]["remaining"] == 100
    assert first["summary"]["accounts"]["D"]["tail"]["remaining"] == 200
    for name in ("D", "T"):
        plan = first["cuts"][0]["plans"][name]
        assert [
            plan["boards"]["00"][k] for k in ("pool", "head", "added", "slots")
        ] == [21, 1, 1, 2]
        assert plan["ranking"]["000002"]["rank"] == (2 if name == "D" else 1)
        assert plan["ranking"]["000002"]["tier"] == ("tail" if name == "D" else "head")
        rows = first["accounts"][name]["orders"]
        assert [
            (o["qty"], o["confirmed_qty"], o["cancelled"])
            for o in rows
            if o["code"] == "300001"
        ] == [(200, 150, 50), (100, 100, 0)]
        assert [
            (o["qty"], o["confirmed_qty"]) for o in rows if o["code"] == "000002"
        ] == [(200, 200), (200, 0)]
        assert all(
            o["side"] == ("buy" if o["kind"] == "open" else "sell") for o in rows
        )
        assert all(
            o["fee"]
            == pytest.approx(o["gross"] * (0.00009 if o["side"] == "buy" else 0.00059))
            for o in rows
        )
        assert all(
            u["ns"] >= u["fill_ns"] + SEC // 20
            for u in first["updates"][name]
            if not u["terminal"]
        )
        assert second["summary"]["accounts"][name]["repair"]["filled"] == 200
        assert (
            second["cuts"][0]["plans"][name]["ranking"]["000002"]["reject"] == "carry"
        )
        assert third["summary"]["accounts"][name]["open"]["cancelled"] == 200
        assert third["summary"]["accounts"][name]["open"]["filled"] == 0
        assert last["summary"]["accounts"][name]["open"]["filled"] == 200
    for i, b in enumerate(days):
        assert b["historical_diagnostic"] and not b["trading_eligible"]
        assert not b["accounts"]["off"]["orders"]
        m = b["summary"]["accounts"]
        for k, a in m.items():
            assert a["prev_nav"] == (
                days[i - 1]["summary"]["accounts"][k]["close_nav"] if i else 1e8
            )
        for name, (l, r) in sa.PAIRS.items():
            c = b["summary"]["comparisons"][name]
            assert c["net_fen"] == c["capital_effect_fen"] + c["return_effect_fen"]
            assert c["fixed_bp"] == pytest.approx(
                m[l]["daily_total_net_bp"] - m[r]["daily_total_net_bp"], abs=1e-10
            )
            assert c["return_diff_bp"] == pytest.approx(
                m[l]["prev_nav_bp"] - m[r]["prev_nav_bp"], abs=1e-10
            )
    assert body(tmp_path, "receipt")["totals"]["new_old"]["days"] == 4


def test_poison_execution_and_final_mark(tmp_path, engine):
    def change(r, pre):
        if not pre and r["date"] == DAYS[0] and r["decision_ns"] == CUTS[0]:
            r.update(reason="missing", books=[])

    a = run_case(tmp_path / "a", engine)
    b = run_case(tmp_path / "b", engine, change_feed=change)
    c = run_case(tmp_path / "c", engine, final_price=1050)
    assert a[0]["cuts"][0]["plans"] == b[0]["cuts"][0]["plans"]
    for k in ("D", "T"):
        assert b[0]["summary"]["accounts"][k]["open"]["filled"] == 0
    assert [d["cuts"] for d in a] == [d["cuts"] for d in c]
    assert c[-1]["summary"]["comparisons"]["old_off"]["net_rmb"] - a[-1]["summary"][
        "comparisons"
    ]["old_off"]["net_rmb"] == pytest.approx(25)


def test_missing_d_is_not_zero_or_reseeded(tmp_path, engine):
    def change(doc):
        if doc["date"] == DAYS[1]:
            doc["sources"]["D"] = "archive missing"
            for row in doc["rows"]:
                row["scores"]["D"] = None

    days = run_case(tmp_path, engine, mutate=change)
    for b in days[1:]:
        assert "D" not in b["accounts"] and b["summary"]["mode"] == "native_unpaired"
        assert (
            b["summary"]["comparisons"]["old_off"]
            is b["summary"]["comparisons"]["new_old"]
            is None
        )
        assert b["summary"]["comparisons"]["new_off"] is not None
    assert body(tmp_path, "receipt")["totals"]["new_old"] is None
    assert days[-1]["summary"]["unavailable"]["D"] == "prior_gap"


def test_missing_partition(tmp_path, engine):
    src = sg.fixture(tmp_path / "inputs")
    src.score_pins[DAYS[0]] = None
    before = engine.requests
    receipt, _ = sa.paired(src, tmp_path, engine, injected=sg.READERS)
    assert engine.requests == before and all(
        x is None for x in receipt["totals"].values()
    )
    assert receipt["days"][0]["common_pool"] is None


def test_valid_zero_and_late_score_change_common_denominator(tmp_path, engine):
    def change(doc):
        doc["rows"][0]["ready_ns"]["D"] = CUTS[0] + 1
        doc["rows"][1]["scores"]["T"] = 0
        doc["rows"][2]["scores"]["T"] = -5

    b = run_case(tmp_path, engine, mutate=change)[0]
    for plan in b["cuts"][0]["plans"].values():
        assert plan["boards"]["00"]["pool"] == 20 and plan["boards"]["00"]["slots"] == 1
        assert (
            "000001" not in plan["ranking"] and plan["ranking"]["000002"]["rank"] == 1
        )
    assert b["summary"]["coverage"]["D"]["00"]["late"] == 1
    assert b["summary"]["coverage"]["T"]["00"]["native"] == 21


@pytest.mark.parametrize(
    "key",
    [
        "alias",
        "missing",
        "board",
        "roster",
        "date",
        "ready",
        "source",
        "duplicate",
        "nan",
        "digest",
    ],
)
def test_signed_identity_and_coverage(tmp_path, key):
    src = sg.fixture(tmp_path)
    day = DAYS[0]
    path = src.score_root / (day + ".json")
    doc = json.loads(path.read_bytes())
    r = doc["rows"][-1]
    if key == "alias":
        r["code"] = "302132"
    if key == "missing":
        doc["rows"].pop()
    if key == "board":
        r["board"] = "00"
    if key == "roster":
        doc["roster_sha256"] = "a" * 64
    if key == "date":
        doc["date"] = DAYS[1]
    if key == "ready":
        r["ready_ns"]["T"] = 0
    if key == "source":
        doc["sources"]["D"] = "absent"
    if key == "nan":
        r["scores"]["T"] = float("nan")
    data = json.dumps(doc).encode()
    if key == "duplicate":
        data = b'{"date":"' + day.encode() + b'",' + data[1:]
    path.write_bytes(data)
    if key != "digest":
        src.score_pins[day] = sha256(data).hexdigest()
    with pytest.raises(ValueError):
        sf.load_scores(src, day, sg.VALID)


def test_reentry_and_signed_pins(tmp_path, engine, monkeypatch):
    src = sg.fixture(tmp_path / "inputs")
    root = tmp_path / "result"
    publish = run.publish

    def interrupt(path, obj):
        if path.stem == DAYS[2]:
            raise InterruptedError
        publish(path, obj)

    with monkeypatch.context() as m:
        m.setattr(run, "publish", interrupt)
        with pytest.raises(InterruptedError):
            sa.paired(src, root, engine, injected=sg.READERS)
    data, replayed = sa.paired(src, root, engine, injected=sg.READERS)
    assert replayed == list(DAYS[2:])
    assert data == sa.paired(src, tmp_path / "control", engine, injected=sg.READERS)[0]
    before = engine.requests
    assert sa.paired(src, root, engine, injected=sg.READERS) == (data, [])
    assert before == engine.requests
    with pytest.raises(ValueError, match="synthetic"):
        sf.readers(
            replace(src, market=replace(src.market, synthetic=False)), sg.READERS
        )
    for pins in (src.score_pins, src.usable_pins, src.pair_pins[DAYS[0]]):
        key = "summary" if "summary" in pins else DAYS[0]
        with monkeypatch.context() as m:
            m.setitem(pins, key, "c" * 64)
            with pytest.raises(ValueError):
                sa.paired(src, root, engine, injected=sg.READERS)
    assert engine.requests == before


def test_flow_and_unequal_equity():
    a = {"prev_nav": 110, "close_nav": 119, "net_external_flow": -2}
    b = {"prev_nav": 100, "close_nav": 108, "net_external_flow": 3}
    c = sa.bridge(a, b)
    assert (
        c["net_rmb"],
        c["return_effect_fen"],
        c["capital_effect_fen"],
        c["external_flow_diff_rmb"],
    ) == (6, 550, 50, -5)
    assert c["return_diff_bp"] == 500


def test_alias_changes_slots_only_in_isolated_synthetic_control():
    control = sg.alias_control()
    for arm, head in (("D", "300114"), ("T", "300019")):
        assert control["before"][arm]["head_sha256"] == run.digest(["302132"])
        assert control["after"][arm]["head_sha256"] == run.digest([head])
        assert control["after"][arm]["added"] == 0
