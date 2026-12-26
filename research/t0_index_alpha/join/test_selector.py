import json
from dataclasses import replace

import pandas as pd
import pytest

from research.t0_index_alpha.ledger import account, events, im
from research.t0_index_alpha.model import comparison as model

from . import gate as g
from . import paired, prepare_fold
from .selector import HeadFirst, rank
from .session import AccountDay, freeze


@pytest.fixture(scope="module")
def inputs():
    return g.panel(), g.flow()


@pytest.fixture(scope="module")
def items(inputs):
    return g.prepare(*inputs)[g.DAYS[0]]


def run(s, arm="T", seed=None):
    return AccountDay(
        account.initial(seed or g.seed()), s, s.new_executor(), "CSI2000"
    ).run(freeze(s, HeadFirst())[arm])


def test_original_rounding_and_compaction(items):
    priority, _, _ = g.reference(items, False)
    final, audit, m = g.reference(items)
    assert priority == [100, 2500, 600, 100, 600]
    assert final == [100, 5000, 700, 100, 600]
    assert [
        v["priority2"]
        for v in sorted(
            (r for r in audit.values() if r.get("rank", 101) <= 5),
            key=lambda r: r["rank"],
        )
    ] == priority
    assert (m["head_spent_fen"], m["tail_spent_fen"], m["unallocated_fen"]) == (
        5100459,
        1800162,
        99379,
    )
    assert g.reference(items, free=2000000)[0] == [100, 1800, 0, 0, 0]
    assert g.reference(items, free=100008)[0] == [0] * 5
    assert g.reference(items, free=100009)[0] == [100, 0, 0, 0, 0]


def test_stock_tie_and_dispatch_sequence(items):
    s = g.load(g.DAYS[0], items)
    tied = [
        replace(x, score=1.0) if x.arm == "D" and x.status == "ok" else x for x in items
    ]
    frozen = replace(s, signals=tied, stock_ids={k: 100 - i for k, i in g.IDS.items()})
    direct = run(frozen, "D")
    inverted = run(
        replace(
            frozen, signals=tied[::-1], quotes=dict(reversed(list(s.quotes.items())))
        ),
        "D",
    )
    assert direct == inverted
    assert [r["code"] for r in direct["orders"] if r["kind"] == "open"] == list(
        g.CODES[-5:][::-1]
    )
    shortlist = [x for x in tied if x.arm == "D" and x.side == "buy"][:51]
    a = rank(HeadFirst(), shortlist, None)
    assert sum(row["tier"] == "head" for row in a.audit.values()) == 2
    assert sum(row["tier"] == "tail" for row in a.audit.values()) == 1


def test_full_universe_cut_before_inventory_and_quotes(items):
    s = g.load(g.DAYS[0], items)
    v = s.releases[0]
    w = dict(v.weights_ppb)
    w[g.STOCKS[1]] += w.pop(g.STOCKS[0])
    v = replace(v, weights_ppb=tuple(w.items()), members=tuple(w))
    q = dict(s.quotes[g.OPEN])
    q[g.STOCKS[1]] = replace(q[g.STOCKS[1]], history_fen=None)
    limited = run(replace(s, releases=(v,), quotes={**s.quotes, g.OPEN: q}), "D")
    by_rank = {
        r["selection"]["rank"]: r
        for r in limited["intents"]
        if "rank" in r["selection"]
    }
    assert by_rank[1]["reject"] == "outside_index"
    assert by_rank[2]["reject"] == "missing_pretrade_capacity"
    assert by_rank[6]["reject"] == "not_selected"
    assert by_rank[6]["selection"]["pool"] == 100
    assert len(limited["intents"]) == 200


def test_flow_is_signed_once_and_no_future_rerank(inputs, items):
    parts, frame = inputs
    active = [s for s in items if s.arm == "F" and s.code == g.CODES[1]]
    assert {s.side: s.residual for s in active} == {"buy": -0.25, "sell": 0.25}
    corrupt = frame.assign(
        candidate=False, request=False, strength=9999, realized_bp=99999
    )
    days, pred, meta, proof = parts
    modified = prepare_fold(
        days,
        0,
        pred.sample(frac=1, random_state=2),
        meta,
        verified=proof,
        depth_flow=corrupt.sample(frac=1, random_state=4),
        depth_sha256=g._hash(frame),
    )
    assert modified[g.DAYS[0]] == items
    leaking = frame.assign(feature_available_ns=g.OPEN + 1)
    with pytest.raises(ValueError):
        g.prepare(parts, leaking)
    missing = frame.copy()
    missing.loc[0, "source_received_ns"] = pd.NA
    assert (
        sum(s.status == "missing_factor" for s in g.prepare(parts, missing)[g.DAYS[0]])
        == 1
    )
    s = g.load(g.DAYS[0], items)
    empty = run(replace(s, new_executor=lambda: g.SyntheticTape([])), "F")
    live = run(s, "F")
    assert empty["intents"] == live["intents"] and empty["budgets"] == live["budgets"]
    assert (
        empty["metrics"]["both_legs_rmb"] == 0 and live["metrics"]["both_legs_rmb"] > 0
    )


def test_same_stock_both_sides_and_separate_events(items):
    chosen = [s for s in items if s.code == g.CODES[1]]
    signals = chosen + [
        replace(
            s, event_id="another", score=s.score - 1 if s.score is not None else None
        )
        for s in chosen
    ]
    s = g.load(g.DAYS[0], signals)
    r = run(s)
    assert len(r["intents"]) == 4
    assert sum(i["reject"] == "same_stock_event" for i in r["intents"]) == 2
    assert sum(i["requested"] for i in r["intents"]) == 5000
    assert sorted(i["requested"] for i in r["intents"]) == [0, 0, 2000, 3000]
    single = run(g.load(g.DAYS[0], [x for x in items if x.code == g.CODES[0]]))
    assert sum(i["requested"] for i in single["intents"]) == 100
    assert (
        sum(i["reject"] == "shared_inventory_or_depth" for i in single["intents"]) == 1
    )
    small = replace(
        g.seed(),
        cash=20000,
        shares={**g.seed().shares, "000101": g.seed().shares["000101"] + 298000},
    )
    dual = run(s, seed=small)
    orders = [o for o in dual["orders"] if o["kind"] == "open"]
    assert {o["side"] for o in orders} == {"buy", "sell"}
    assert sum(o["qty"] for o in orders) <= 5000
    assert all(not o["reject"] for o in orders)
    assert dual["budgets"][0]["budget_fen"] == 2000000


def test_real_shard_fold_and_anchor(inputs):
    parts, _ = inputs
    days, pred, meta, _ = parts
    t = model.OPENING_ANCHOR_SLOT_V5_NS
    frame = pred.assign(
        fold="f0", event_id="open_093505", decision_ns=t, mode="strict", usable=True
    )
    audits = [dict(x, anchor="open_093505") for x in meta]
    signals = prepare_fold(days, 0, frame, audits)[g.DAYS[0]]
    assert all(s.fold == 0 and s.decision_ns == t for s in signals)
    with pytest.raises(ValueError):
        prepare_fold(days, 0, frame.assign(mode="diagnostic"), audits)
    with pytest.raises(ValueError):
        prepare_fold(days, 0, frame.assign(fold="f1"), audits)


def test_daily_cost_and_trial_receipt(tmp_path):
    result = g.probe(tmp_path)
    assert result["reentry"] and result["max_error"] < 1e-6
    first = result["daily"][0]
    assert first["audit"]["F"]["new_requests"] > 0
    assert first["audit"]["F"]["displaced_requests"] > 0
    assert len({v["trial"] for v in first["audit"].values()}) == 7
    for d in result["daily"]:
        doc = json.loads((tmp_path / (d["date"] + ".json")).read_bytes())["body"]
        assert doc["trial_counts_inherited"] == {"main": 20, "factor": 471}
        for arm, acc in doc["accounts"].items():
            m = acc["metrics"]
            fees = sum(
                r["gross"] * (0.00009 if r["side"] == "buy" else 0.00059)
                for r in acc["orders"]
            )
            assert fees == pytest.approx(m["stock_fees"])
            assert d["audit"][arm]["component_pnl_rmb"] == pytest.approx(
                m["hold_pnl"] + m["trade_gross"] - fees, abs=1e-6
            )
            assert (m["close_nav"] - m["prev_nav"]) / 10000 == pytest.approx(
                m["daily_total_net_bp"]
            )
            if arm != "C":
                assert d["vs_C"][arm] == pytest.approx(m["daily_total_net_bp"])
            if d["date"] == g.DAYS[0] and arm == "D":
                assert any(
                    o["report"]["qty"] == 0 and o["fee"] == 0 for o in acc["orders"]
                )
            if d["date"] in g.DAYS[2:]:
                assert not acc["orders"]


def test_im_bridge_and_restart_policy(tmp_path):
    d = g.DAYS[0]
    s = g.load(d, [])
    prev = "2024-06-28"
    instrument = "IM2407"
    market = im.Session(
        d,
        prev,
        {instrument: im.Bar(5000, 5000, 100)},
        {instrument: im.Bar(5020, 5010, 200)},
        {instrument: "2024-07-19"},
        prev,
        0.002,
    )

    class Tape:
        def __call__(self, i):
            raise AssertionError

        def im(self, p):
            return [
                im.Fill(
                    d,
                    instrument,
                    p.orders[instrument],
                    5010,
                    im.CUT + 1,
                    im.CUT + 2,
                    "synthetic",
                )
            ]

    ss = replace(s, day=replace(s.day, im=market), new_executor=Tape)

    def replay(policy):
        return paired(
            g.seed(),
            [d],
            lambda _: ss,
            policy,
            root=tmp_path,
            revision="scenario",
            source_hashes={d: g.SOURCE},
        )

    m = replay(HeadFirst())[0]["metrics"]["C"]
    _, ref, _ = events.settle_day(account.initial(g.seed()), ss.day, [], Tape())
    assert m == ref and m["futures_fee"] > 0
    with pytest.raises(ValueError, match="checkpoint"):
        replay(HeadFirst(False))
