"""Independent heads, cross-session accounting and explicit gaps."""

from dataclasses import replace

import pytest

from research.t0_index_alpha.ledger import run

from .. import active, agreement, native_gate
from .. import score_accounts as sa
from .. import score_gate as sg
from ..agreement_feed import CUTS, DAYS, SEC
from . import compare as cm
from .gate import scenario


@pytest.fixture(scope="module")
def engine():
    with active.worker() as worker:
        yield worker


def primary(root, engine, mutate=scenario, **opts):
    inputs = sg.fixture(root / "inputs", mutate=mutate, **opts)
    base = root / "original"
    receipt, _ = sa.paired(inputs, base, engine, injected=sg.READERS)
    return inputs, base, run.digest(receipt)


def execute(root, engine, **opts):
    args = primary(root, engine, **opts)
    out = root / "mixed"
    report, dates = cm.compare(*args, out, engine, injected=sg.READERS)
    assert dates == list(DAYS)
    return report, [cm.read(out / (d + ".json"))[0] for d in DAYS]


def test_fixed_head_group_attribution_and_carry(tmp_path, engine):
    receipt, docs = execute(tmp_path, engine, final_price=1050)
    assert receipt["additional_candidates"] == 1 and not receipt["trading_eligible"]
    first, second, third, fourth = receipt["days"]
    assert first["head"]["identical_tickets"] and not first["head"]["differences"]
    assert second["head"]["differences"] == [
        {
            "code": "000002",
            "D": None,
            "H": [200, 10.01],
            "D_reject": "carry",
            "H_reject": "",
        }
    ]
    h = first["groups"]["H"]
    assert h["00"]["tail"]["slot_reasons"] == {"no_old": 1}
    assert h["00"]["tail"]["open"]["submitted"] == 0
    for board in ("00", "30"):
        head = h[board]["head"]
        assert head["planned_fen"] == 200 * 1001 and head["known_depth_shares"] == 200
        assert head["open"]["filled"] == 150 and head["open"]["unfilled_reasons"] == {
            "unknown": 50
        }
        assert head["remaining_mv_fen"] == 50000
    assert second["groups"]["D"]["00"]["tail"]["repair"]["filled"] == 200
    assert second["groups"]["H"]["00"]["head"]["open"]["filled"] == 200
    assert third["groups"]["H"]["00"]["head"]["repair"]["unfilled_reasons"] == {
        "no_fresh_book": 200
    }
    assert fourth["groups"]["H"]["00"]["head"]["repair"]["filled"] == 200
    for i, d in enumerate(receipt["days"]):
        comp = d["comparisons"]
        a, _ = cm.read(tmp_path / "original" / (DAYS[i] + ".json"))
        assert comp["mixed_old"]["net_rmb"] + comp["new_mixed"][
            "net_rmb"
        ] == pytest.approx(a["summary"]["comparisons"]["new_old"]["net_rmb"])
        for k in ("D", "T", "H"):
            metrics = d["H"] if k == "H" else a["summary"]["accounts"][k]
            groups = [g for b in d["groups"][k].values() for g in b.values()]
            assert (
                sum(g["remaining_qty"] for g in groups) == metrics["remaining_shares"]
            )
            assert sum(g["remaining_mv_fen"] for g in groups) == round(
                metrics["buy_carry_mv"] * 100
            )
            assert sum(
                g[t]["fee_1e7"] for t in ("open", "close", "repair") for g in groups
            ) == round(metrics["t_fees"] * 1e7)
        opening = docs[i]["cuts"][0]["plans"]["H"]["submitted"]
        assert len({o["code"] for o in opening}) == len(opening)


def test_tail_skips_head_across_ceilings_and_ties():
    rows = {
        f"{i:06}": {
            "scores": {"D": -i, "T": 10 if i in (1, 2, 58, 59, 60) else -i},
            "ready_ns": {"D": None, "T": None},
        }
        for i in range(1, 61)
    }
    audit, chosen, boards = cm.ranking(
        rows, set(rows), "H", {c: {"book_reason": ""} for c in rows}
    )
    assert boards["00"]["head"] == 2 and boards["00"]["slots"] == 3
    assert chosen == ["000001", "000002", "000058"]
    assert audit["000058"]["source"] == "T" and audit["000058"]["t_rank"] == 3
    assert audit["000059"]["reject"] == "not_selected"


@pytest.mark.parametrize("missing", ["D", "T"])
def test_missing_arm_stops_comparison(tmp_path, engine, missing):
    def gap(doc):
        if doc["date"] == DAYS[1]:
            for row in doc["rows"]:
                row["scores"][missing] = None

    receipt, docs = execute(tmp_path, engine, mutate=gap)
    assert all(x is None for x in receipt["totals"].values())
    assert receipt["days"][0]["comparable"]
    for b in docs[1:]:
        assert "accounts" not in b and not b["summary"]["comparable"]
        assert all(x is None for x in b["summary"]["comparisons"].values())


def test_future_quotes_and_marks(tmp_path, engine):
    def poison(row, pre):
        if (
            not pre
            and row["date"] == DAYS[0]
            and row["decision_ns"] == CUTS[0]
            and row["code"] == "000001"
        ):
            book = row["books"][0]
            book["asks"] = [(px + 3, n) for px, n in book["asks"]]

    a, x = execute(tmp_path / "a", engine)
    b, y = execute(tmp_path / "b", engine, change_feed=poison, final_price=1050)
    assert x[0]["cuts"][0]["plans"] == y[0]["cuts"][0]["plans"]
    assert (
        a["days"][0]["H"]["open"]["filled"] - b["days"][0]["H"]["open"]["filled"] == 150
    )
    assert b["days"][0]["groups"]["H"]["00"]["head"]["open"]["unfilled_reasons"] == {
        "limit_price": 200
    }
    _, z = execute(tmp_path / "c", engine, final_price=1050)
    assert [v["cuts"] for v in x] == [v["cuts"] for v in z]


def test_native_depth_is_shared_within_one_account(engine):
    d, ns = DAYS[0], CUTS[0]
    b = native_gate.book((d, "XSHE", "000001"), ns, first=150)
    factory = engine.day(d, lambda *_: [b])
    x, y = factory(), factory()
    ticket = agreement.Ticket(
        d, "XSHE", "000001", ns, "buy", "a", "a", "open", 100, 10.0, 10.0, ns - SEC, 0
    )
    second = replace(ticket, order_id="b", leg_id="b", sequence=1)
    assert [
        sum(f.qty for f in t.fills)
        for t in (x.research(ticket), x.research(second), y.research(ticket))
    ] == [100, 50, 100]


def test_independent_checkpoint_resume(tmp_path, engine, monkeypatch):
    inputs, base, pin = primary(tmp_path, engine)
    before = {p: p.read_bytes() for p in base.glob("*.json")}
    out = tmp_path / "extension"
    publish = run.publish

    def interrupted(path, body):
        if path.stem == DAYS[2]:
            raise InterruptedError
        publish(path, body)

    def call(root, expected=pin):
        return cm.compare(inputs, base, expected, root, engine, injected=sg.READERS)

    with monkeypatch.context() as m:
        m.setattr(run, "publish", interrupted)
        with pytest.raises(InterruptedError):
            call(out)
    report, replay = call(out)
    assert replay == list(DAYS[2:]) and report == call(tmp_path / "control")[0]
    start = engine.requests
    assert call(out) == (report, []) and engine.requests == start
    with pytest.raises(ValueError):
        call(base)
    with pytest.raises(ValueError):
        call(out, "c" * 64)
    assert all(p.read_bytes() == raw for p, raw in before.items())


def test_lots_and_budget_are_bounded_before_execution(tmp_path, engine):
    def deep(row, pre):
        if (
            pre
            and row["date"] == DAYS[0]
            and row["decision_ns"] == CUTS[0]
            and row["code"] in ("000001", "300001")
        ):
            b = row["book"]
            n = 400000 if row["code"] == "300001" else 49
            b["asks"] = [(px, n) for px, _ in b["asks"]]
            b["ask_total"] = 10 * n

    report, docs = execute(tmp_path, engine, change_feed=deep)
    first = report["days"][0]
    for name in ("D", "H"):
        g = first["groups"][name]
        assert g["00"]["head"]["below_lot_shares"] == 98
        assert g["00"]["head"]["slot_reasons"] == {"lot": 1}
        large = g["30"]["head"]
        assert large["budget_shortfall_shares"] > 0
        assert large["planned_fen"] < large["frozen_fen"] <= 300000000
        assert large["open"]["requested"] % 100 == 0
    assert docs[0]["cuts"][0]["plans"]["H"]["budget"]["used_fen"] <= 300000000
