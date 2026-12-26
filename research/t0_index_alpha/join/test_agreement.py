"""Causal account diagnostics with only four synthetic partitions."""

import hashlib
import json
from dataclasses import replace

import pytest

from research.t0_index_alpha.capacity import valuation
from research.t0_index_alpha.ledger import account, run

from . import active
from . import agreement as am
from . import agreement_feed as feed
from . import agreement_gate as gate
from .agreement_feed import CUTS, DAYS, SEC


@pytest.fixture(scope="module")
def engine():
    with active.worker() as worker:
        yield worker


def read(root, day):
    d = json.loads((root / (day + ".json")).read_bytes())
    assert d["sha256"] == run.digest(d["body"])
    return d["body"]


def test_paired_continuity(engine, tmp_path, monkeypatch):
    src = gate.fixture(tmp_path / "inputs")
    root = tmp_path / "result"
    calls = []
    load_initial = valuation.load_initial
    load_end = valuation.load_end
    reserve = am.ResearchQueue.reserve

    def initial(*args):
        calls.append("seed")
        return load_initial(*args)

    def end(*args):
        calls.append("mark")
        return load_end(*args)

    def record(q, *args):
        calls.append("freeze")
        return reserve(q, *args)

    def trace(stage):
        def reader(*args):
            calls.append("open_" + stage)

            def stream():
                for r in gate.reader(stage)(*args):
                    if r["code"] == "000001":
                        calls.append(stage + str(CUTS.index(r["decision_ns"])))
                    yield r

            return stream()

        return reader

    monkeypatch.setattr(valuation, "load_initial", initial)
    monkeypatch.setattr(valuation, "load_end", end)
    monkeypatch.setattr(am.ResearchQueue, "reserve", record)
    result, _ = am.diagnose(
        src, root, engine, read_pre=trace("pre"), read_post=trace("post")
    )
    assert calls.count("seed") == 1 and calls.count("mark") == 4
    assert calls[:15] == [
        "seed",
        "open_pre",
        "pre0",
        *(["freeze"] * 4),
        "open_post",
        "post0",
        "pre1",
        *(["freeze"] * 4),
        "post1",
    ]
    assert calls[15] == "mark"
    assert result["research_only"] and not result["trading_eligible"]
    assert result["historical_capacity"] is result["feature_available_ns"] is None
    for day in DAYS:
        d = read(root, day)
        off, on = (d["accounts"][k] for k in ("off", "on"))
        assert not off["orders"] and off["state"]["shares"] == gate.HOLDINGS
        assert d["off_nav_fen"] == valuation.NAV
        assert on["metrics"]["max_error"] < 1e-6
        assert d["increment_bp"] == pytest.approx(
            (on["state"]["nav"] - on["metrics"]["prev_nav"]) / 10000
        )
        for order in on["orders"]:
            assert not (
                {"fold", "feature_available_ns", "mature_day", "model_id"}
                & order.keys()
            )
            assert order["research_only"] and not order["trading_eligible"]
            assert order["confirmed_qty"] + order["cancelled"] == order["qty"]
        for cut in d["cuts"]:
            assert len(cut["pre"]) == len(cut["post"]) == len(gate.CODES)
            assert run.digest(cut["submitted"]) == cut["submitted_sha256"]
            assert cut["pre"]["688001"]["reason"] == "missing"
    d0, d1, d2, d3 = result["days"]
    assert d0["on"]["open"]["filled"] == 700
    assert d0["on"]["close"]["filled"] == 400
    assert d0["on"]["reserve"] == pytest.approx(550.0495, rel=0, abs=1e-7)
    assert d1["on"]["repair"]["filled"] == 200
    assert d2["on"]["open"]["requested"] == 400
    assert d2["on"]["open"]["filled"] == d2["on"]["stock_fees"] == 0
    assert not d3["on"]["open"]["submitted"] and d3["on"]["remaining_shares"] == 100
    assert sorted(
        v["remaining_shares"]
        for v in read(root, DAYS[3])["accounts"]["on"]["state"]["legs"].values()
    ) == [50, 50]
    first = read(root, DAYS[0])["cuts"][0]
    assert first["budget"]["budget_fen"] == 300000000
    assert [
        (first["pre"][c]["tier"], first["pre"][c]["pool"])
        for c in ("000001", "000002", "000003")
    ] == [("head", 21), ("tail", 21), ("outside", 21)]
    assert [
        (r["kind"], r["code"]) for r in read(root, DAYS[1])["cuts"][0]["submitted"]
    ] == [("repair", "000002"), ("open", "600002")]


def test_independent_pins_reentry_and_poison(engine, tmp_path, monkeypatch):
    src = gate.fixture(tmp_path / "in")
    full = tmp_path / "full"
    resumed = tmp_path / "resumed"
    expected, _ = gate.synthetic(src, full, engine)
    publish = run.publish

    def fail(path, body):
        if path.stem == DAYS[2]:
            raise InterruptedError
        publish(path, body)

    with monkeypatch.context() as patch:
        patch.setattr(run, "publish", fail)
        with pytest.raises(InterruptedError):
            gate.synthetic(src, resumed, engine)
    got, replay = gate.synthetic(src, resumed, engine)
    assert got == expected and replay == list(DAYS[2:])
    for day in DAYS:
        assert read(full, day) == read(resumed, day)
    calls = engine.requests
    assert gate.synthetic(src, resumed, engine) == (expected, [])
    assert calls == engine.requests
    src.days[DAYS[-1]]["post"] = "a" * 64
    with pytest.raises(ValueError, match="checkpoint"):
        gate.synthetic(src, resumed, engine)
    altered = gate.fixture(tmp_path / "poison", final_price=1050)
    for day in DAYS[1:]:
        valuation.commit_bytes(
            altered.valuation_root / day / "initial.json", b"invalid future inventory"
        )
    output = tmp_path / "future"
    gate.synthetic(altered, output, engine)
    for day in DAYS[:-1]:
        assert read(full, day) == read(output, day)
    orig, last = read(full, DAYS[-1]), read(output, DAYS[-1])
    assert orig["cuts"] == last["cuts"] and orig["off_nav_fen"] != last["off_nav_fen"]
    assert last["accounts"]["off"]["state"]["shares"] == gate.HOLDINGS
    assert last["increment_bp"] - orig["increment_bp"] == pytest.approx(25 / 10000)


def test_future_frame_and_bundles(engine, tmp_path):
    def poison(r, pre):
        if pre or r["date"] != DAYS[0] or r["decision_ns"] != CUTS[0]:
            return
        if r["code"] == "000001":
            r["books"][0]["asks"] = [[1020 + j, 100] for j in range(10)]
        elif r["code"] == "600001":
            r["books"].append(r["books"][0])
        elif r["code"] == "600002":
            r["books"][0]["received_ns"] = 0

    for name, mutate in [("control", None), ("shock", poison)]:
        gate.synthetic(
            gate.fixture(tmp_path / (name + "_in"), mutate), tmp_path / name, engine
        )
    before, after = (
        read(tmp_path / name, DAYS[0])["cuts"][0] for name in ("control", "shock")
    )
    assert before["submitted"] == after["submitted"]
    assert after["post"]["600001"] == "same_r"
    assert after["post"]["600002"] == "missing_clock"
    entries = [
        r
        for r in read(tmp_path / "shock", DAYS[0])["accounts"]["on"]["orders"]
        if r["kind"] == "open"
    ]
    assert [r["confirmed_qty"] for r in entries] == [0, 0, 200, 0]
    assert entries[0]["reason"] == "limit_price"


def test_time_isolation_and_account_depth(engine):
    day = DAYS[0]
    ns = CUTS[0]
    ticket = am.Ticket(
        day, "XSHE", "000001", ns, "buy", "a", "a", "open", 150, 10.0, 10.0, ns - SEC, 0
    )
    b = gate.native_gate.book((day, ticket.exchange, ticket.code), ns)
    base = engine.day(day, lambda *_: [b])().research(ticket)
    counts = engine.excluded_clocks.copy()
    future = replace(b, event_ns=ns + 3600 * SEC, received_ns=0)
    factory = engine.day(
        day,
        lambda *_: [
            b,
            future,
            replace(future, received_ns=None),
            replace(future, received_ns=ns),
        ],
    )
    a, beta = factory(), factory()
    assert a.research(ticket) == base == beta.research(ticket)
    assert [p.qty for p in base.fills] == [150]
    assert [p.qty for p in a.research(replace(ticket, order_id="b")).fills] == [50]
    assert not a.research(replace(ticket, order_id="c")).fills
    assert (
        sum(p.qty for p in a.research(replace(ticket, order_id="d", limit=10.01)).fills)
        == 150
    )
    assert engine.excluded_clocks - counts == {"missing_clock": 2, "invalid_clock": 1}
    for invalid in (replace(future, code="000002"), replace(future, date=DAYS[1])):
        with pytest.raises(ValueError, match="partition"):
            engine.day(day, lambda *_, bad=invalid: [bad])().research(ticket)
    with pytest.raises(ValueError, match="research ticket"):
        engine.day(day, lambda *_: [])().research(
            replace(ticket, trading_eligible=True)
        )


def test_feed_order_hash_and_clock_boundaries(tmp_path, engine):
    src = gate.fixture(tmp_path)
    codes = gate.CODES
    day = DAYS[0]
    rows = list(gate.sample(day, True))[: len(codes)]
    for wrong in (rows[:-1], list(reversed(rows)), [rows[0], *rows[:-1]]):
        with pytest.raises(ValueError, match="roster"):
            list(feed.batch(iter(wrong), day, CUTS[0], codes))
    rows[0]["book"]["received_ns"] += 1
    audit, books = feed.snapshot(rows)
    assert "000001" not in books and audit["000001"]["book_reason"] == "outside_cutoff"
    rows[1]["window_sha256"] = None
    with pytest.raises(ValueError, match="window"):
        feed.snapshot(rows)
    for key in ("pre", "post", "roster", "end", "reference"):
        pins = src.days[day].copy()
        pins[key] = "b" * 64
        replacement = replace(src, days={**src.days, day: pins})
        with pytest.raises(ValueError):
            gate.synthetic(replacement, tmp_path / key, engine)
        assert not (tmp_path / key / (day + ".json")).exists()
    with pytest.raises(ValueError):
        src.pins("2024-09-24")


def test_budget_and_nonmember_ranking():
    raw = list(gate.sample(DAYS[0], True))[: len(gate.CODES)]
    raw[2]["strength"] = 0.75
    audit, books = feed.snapshot(raw)
    seed = account.Seed(
        1300,
        {"000001": 5000, "000002": 5000, "300001": 9989870},
        {"000001": 10, "000002": 10, "300001": 10},
        *active.Active.fee_rates,
    )
    market = account.Day(
        DAYS[0], {"000001": 11, "000002": 11}, {"000001": 9, "000002": 9}, {}
    )
    q = am.ResearchQueue(account.initial(seed), market)
    q.advance(CUTS[0])
    budget, tickets = am.opening(q, market, audit, books, set())
    assert budget["used_fen"] <= budget["budget_fen"] == 130000
    assert audit["000003"]["rank"] == 1 and audit["000003"]["reject"] == "no_old"
    assert audit["000002"]["reject"] == "not_selected"
    assert [(t.code, t.qty) for t in tickets] == [("000001", 100)]


def test_valuation_identity_and_frozen_shares(tmp_path, engine):
    src = gate.fixture(tmp_path / "inputs")
    with pytest.raises(ValueError, match="mode"):
        gate.synthetic(replace(src, synthetic=False), tmp_path / "mode", engine)
    day = DAYS[-1]
    path = src.valuation_root / day / "end.json"
    data = json.loads(path.read_bytes())
    data["rows"][0]["shares"] += 100
    raw = run.encode(data)
    path.write_bytes(raw)
    src.days[day]["end"] = hashlib.sha256(raw).hexdigest()
    output = tmp_path / "out"
    with pytest.raises(ValueError, match="frozen inventory"):
        gate.synthetic(src, output, engine)
    assert not (output / (day + ".json")).exists()
    assert read(output, DAYS[-2])["accounts"]["off"]["state"]["shares"] == gate.HOLDINGS


def test_before_cutoff_depth_and_head_protection():
    raw = list(gate.sample(DAYS[0], True))[: len(gate.CODES)]
    # A valid signed score occupies the slot even if its sizing book is missing.
    raw[0]["book"] = None
    audit, books = feed.snapshot(raw)
    state = account.initial(
        account.Seed(
            1300,
            {"000001": 5000, "000002": 5000, "300001": 9989870},
            {"000001": 10, "000002": 10, "300001": 10},
            *active.Active.fee_rates,
        )
    )
    m = account.Day(
        DAYS[0], {"000001": 11, "000002": 11}, {"000001": 9, "000002": 9}, {}
    )
    q = am.ResearchQueue(state, m)
    q.advance(CUTS[0])
    budget, tickets = am.opening(q, m, audit, books, set())
    assert audit["000001"]["reject"] == "missing_book"
    assert audit["000002"]["tier"] == "tail" and audit["000002"]["pool"] == 21
    assert audit["000002"]["initial"] == 0 and audit["000002"]["added"] == 100
    assert [(i.code, i.qty) for i in tickets] == [("000002", 100)]
    assert budget["used_fen"] == 100110
    raw[0]["book"] = gate.frame(DAYS[0], "000001", CUTS[0], True)
    audit, books = feed.snapshot(raw)
    q = am.ResearchQueue(state, m)
    q.advance(CUTS[0])
    _, tickets = am.opening(q, m, audit, books, set())
    assert [(i.code, i.qty) for i in tickets] == [("000001", 100)]
    assert audit["000002"]["reject"] == "cash"


def test_strict_clock_isolation(engine):
    # The established strict synthetic fixture remains separate from research tickets.
    from research.t0_index_alpha.ledger.__main__ import order

    i = order("early", "buy", code="000001", qty=200, date=DAYS[0], ts=CUTS[0])
    b = gate.native_gate.book((i.date, i.exchange, i.code), i.decision_ns)
    original = engine.day(i.date, lambda *_: [b])()(i)
    counts = engine.excluded_clocks.copy()
    for invalid in (0, None):
        later = replace(b, event_ns=b.event_ns + 3600 * SEC, received_ns=invalid)
        executor = engine.day(i.date, lambda *_, tail=later: [b, tail])()
        assert original == executor(i) and sum(p.qty for p in original.fills) == 200
        with pytest.raises(ValueError, match="active admitted"):
            executor(replace(i, feature_available_ns=None))
    assert engine.excluded_clocks - counts == {"missing_clock": 2}


def test_late_pretrade_quote_and_direction_free_exit(tmp_path, engine):
    def late(r, pre):
        if not pre or r["decision_ns"] != CUTS[1]:
            return
        r.pop("strength")
        r.pop("window_sha256")
        r["reason"] = "ok" if r["book"] else "missing"
        if r["date"] == DAYS[0] and r["code"] == "600001":
            r["book"]["received_ns"] = CUTS[1] + 1

    control, changed = tmp_path / "normal", tmp_path / "changed"
    gate.synthetic(gate.fixture(tmp_path / "in"), control, engine)
    gate.synthetic(gate.fixture(tmp_path / "altered", late), changed, engine)
    first = read(control, DAYS[0])
    second = read(changed, DAYS[0])
    assert first["cuts"][0] == second["cuts"][0]
    assert (
        first["accounts"]["on"]["orders"][:4] == second["accounts"]["on"]["orders"][:4]
    )
    exit_cut = second["cuts"][1]
    assert exit_cut["pre"]["600001"]["book_reason"] == "outside_cutoff"
    assert [r["code"] for r in exit_cut["submitted"]] == ["000001", "000002", "600002"]
    assert second["accounts"]["on"]["metrics"]["reserve"] == pytest.approx(
        1650.1485, abs=1e-7, rel=0
    )
