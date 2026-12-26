import json
from copy import deepcopy
from dataclasses import fields, replace

import pandas as pd
import pytest

from research.t0_index_alpha.ledger import account, events, run
from research.t0_index_alpha.model import comparison as model

from . import ARMS, paired, prepare_fold
from . import __main__ as sim
from .session import AccountDay, freeze

D0, D1, D2, D3 = sim.DAYS


@pytest.fixture(scope="module")
def inputs():
    days, out, meta, proof = sim.predictions()
    return days, out, meta, proof, sim.projection(days, proof)


@pytest.fixture(scope="module")
def data(inputs):
    days, out, meta, proof, p = inputs
    return prepare_fold(days, 0, out, meta, verified=proof, projection=p)


def read(path, day):
    obj = json.loads((path / (day + ".json")).read_bytes())
    assert obj["sha256"] == run.digest(obj["body"])
    return obj["body"]["accounts"]


def replay(root, data, *, loader=None, select=sim.select, hashes=None):
    return paired(
        sim.SEED,
        sim.DAYS,
        loader or (lambda d: sim.session(d, data[d])),
        select,
        root=root,
        revision="test1",
        source_hashes=hashes or dict.fromkeys(sim.DAYS, sim.SOURCE),
    )


def test_vertical_ledger_identity(data, tmp_path):
    daily = replay(tmp_path, data)
    assert [d["date"] for d in daily] == list(sim.DAYS)
    assert daily[0]["common_events"] == 6
    assert daily[0]["vs_C"]["T"] == pytest.approx((690 - 215.31) / 10000)
    assert daily[1]["vs_C"]["T"] == pytest.approx((100 - 2150 - 36.95) / 10000)
    assert [d["vs_C"]["T"] for d in daily[2:]] == [0.0, 0.0]
    state = account.initial(sim.SEED)
    proofs = {}
    for d in sim.DAYS:
        a = read(tmp_path, d)
        assert not a["C"]["orders"]
        t = a["T"]
        ss = sim.session(d, data[d])
        intents = [
            events.Intent(**{f.name: r[f.name] for f in fields(events.Intent)})
            for r in t["orders"]
        ]
        state, m, rows = events.settle_day(state, ss.day, intents, ss.new_executor())
        proofs.update(
            {
                i.leg_id: [i.fold, i.mature_day, i.source_hash]
                for i in intents
                if i.kind == "open"
            }
        )
        proofs = {k: proofs[k] for k in state["legs"]}
        assert run.encode(t["state"]) == run.encode(dict(state, proofs=proofs))
        assert m == t["metrics"]
        assert run.encode(rows) == run.encode(t["orders"])
        assert m["max_error"] < 1e-6
        for arm in ARMS[1:]:
            observed = a[arm]
            assert observed["metrics"] == m
            for r in observed["orders"]:
                report = r["report"]
                assert (
                    r["fold"] == "0"
                    and report["arrival_ns"] == r["decision_ns"] + 3 * sim.S
                )
                assert r["release_ns"] == report["fill_ns"] + 50_000_000
                assert r["fee"] == pytest.approx(
                    report["price"] * report["qty"] * 0.001
                )
                assert r["gross"] == pytest.approx(
                    report["qty"] * r["reference"]
                    + (1 if r["side"] == "buy" else -1) * r["impact"]
                )
            if d == D0:
                assert len(observed["intents"]) == 6
                assert (
                    sum(r["reject"] == "outside_index" for r in observed["intents"])
                    == 1
                )
                qty = [
                    r["report"]["qty"] for r in observed["orders"] if r["code"] == sim.A
                ]
                assert qty == [3000, 3000, 500]
                assert sum(r["report"]["qty"] == 0 for r in observed["orders"]) == 1
        if d == D0:
            assert m["opening_rmb"] == 125160 and m["matched_one_way_rmb"] == 90060
            assert m["both_legs_rmb"] == 215310 and m["stock_fees"] == pytest.approx(
                215.31
            )
            assert m["t_impact"] == pytest.approx(-790) and m[
                "trade_gross"
            ] == pytest.approx(690)
            assert m["reserve"] == pytest.approx(2500 * 11 * 1.001)
            assert m["D_plus"] == 1000 and m["D_minus"] == pytest.approx(2400)
            assert len(state["legs"]) == 3
        else:
            assert state["shares"] == sim.SEED.shares and not state["legs"]
            assert m["reserve"] == pytest.approx(0, abs=1e-6)


def test_independent_pair_differences(data, tmp_path):
    def choose(group):
        return [
            (s, 5000)
            for s in group
            if s.arm != "D" and (s.arm != "F" or s.residual is None)
        ]

    daily = replay(tmp_path, data, select=choose)
    for d in daily:
        assert d["vs_D"]["T"] == d["vs_C"]["T"] == -d["F_minus_T"]
    assert daily[0]["F_minus_T"] != 0


def test_legacy_diagnostic_only(inputs, tmp_path):
    days, out, meta, _, p = inputs
    legacy = {v: {(D0, sim.A): 5} for v in model.LEGACY.values()}
    data = prepare_fold(days, 0, out, meta, legacy=legacy, projection=p)
    daily = replay(tmp_path, data)
    a = read(tmp_path, D0)
    for arm in ("D", "B", "F"):
        assert not a[arm]["orders"]
        assert len(a[arm]["intents"]) == 6
        assert daily[1]["vs_C"][arm] is None
    assert daily[0]["coverage"]["D"]["diagnostic"] == 1
    assert daily[0]["vs_C"]["T"] and daily[-1]["vs_D"]["T"] is None
    assert daily[0]["common_events"] == 0


def test_maturity_evidence_and_slots(inputs):
    days, out, meta, proof, p = inputs
    bad = deepcopy(meta)
    bad[0]["val"]["mature_max"] = D0
    with pytest.raises(ValueError):
        prepare_fold(days, 0, out, bad)
    with pytest.raises(ValueError):
        prepare_fold(days, 0, out, meta, verified=proof.assign(fold=1))
    with pytest.raises(ValueError):
        prepare_fold(days, 0, out, meta, verified=proof.assign(event_id="other"))
    with pytest.raises(ValueError):
        prepare_fold(
            days, 0, out.assign(feature_available_ns=out.decision_ns + 1), meta
        )
    with pytest.raises(ValueError):
        prepare_fold(
            days,
            0,
            out,
            meta,
            verified=proof,
            projection=replace(
                p, panel=p.panel.assign(recovery_available_ns=p.panel.decision_ns + 1)
            ),
        )
    with pytest.raises(ValueError, match="projection maturity"):
        prepare_fold(
            days, 0, out, meta, verified=proof, projection=replace(p, mature_max=D0)
        )
    with pytest.raises(ValueError, match="base target"):
        prepare_fold(days, 0, out, meta, target="relative_bp", projection=p)
    missing = proof.copy()
    missing["source_received_ns"] = missing.source_received_ns.astype("Int64")
    missing.loc[0, "source_received_ns"] = pd.NA
    a = prepare_fold(days, 0, out, meta, verified=missing, projection=p)[D0]
    assert [s.arm for s in a if s.status != "ok"] == ["B", "F"]
    assert all(s.residual is not None for s in a if s.arm == "F" and s.status == "ok")
    alt = prepare_fold(days, 0, out, meta, target="relative_bp")
    assert {s.model_id for s in alt[D0] if s.arm == "TR"} == {"TR_relative_bp"}


def run_day(s, seed=sim.SEED):
    return AccountDay(account.initial(seed), s, s.new_executor(), "CSI2000").run(
        freeze(s, sim.select)["T"]
    )


def test_no_future_rerank_and_absent_receipt(data):
    s = sim.session(D0, data[D0])
    t = run_day(s)
    day = replace(s.day, close={c: 9 for c in s.day.close})
    changed = run_day(replace(s, day=day, new_executor=lambda: sim.SyntheticTape([])))

    def early(a):
        return [r for r in a["intents"] if r["signal"]["decision_ns"] == sim.OPEN]

    assert early(t) == early(changed)
    assert t["batches"][0] == changed["batches"][0]
    assert all(
        r["report"] is None and r["reason"] == "missing_report"
        for r in changed["orders"]
    )
    assert changed["metrics"]["opening_rmb"] == 0
    with pytest.raises(ValueError, match="invalid quote"):
        q = s.quotes[sim.OPEN]
        run_day(
            replace(
                s,
                quotes={
                    sim.OPEN: {
                        k: replace(v, available_ns=sim.OPEN + 1) for k, v in q.items()
                    }
                },
            )
        )


def test_capital_fen_inventory_and_release(data):
    # 3,000 free cannot open 5,000 shares at a conservative sell limit of 10 RMB.
    s = sim.session(D0, [v for v in data[D0] if v.code == sim.B])
    quotes = {k: replace(q, sell_limit_fen=1000) for k, q in s.quotes[sim.OPEN].items()}
    s = replace(s, quotes={sim.OPEN: quotes}, flatten=())
    seed = replace(sim.SEED, cash=3000, shares={**sim.SEED.shares, sim.Z: 9970700})
    t = run_day(s, seed)
    row = t["intents"][0]["capacity"]
    assert (row["inventory"], row["cash"], row["cash_used_fen"]) == (5000, 2900, 296090)
    assert t["orders"][0]["free_after_send"] == pytest.approx(39.1)
    assert t["metrics"]["reserve"] == pytest.approx(2900 * 11 * 1.001)
    absent = run_day(replace(s, releases=()))
    assert absent["intents"][0]["reject"] == "missing_release" and not absent["orders"]


def test_wrong_fill_or_shared_executor(data, tmp_path):
    s = sim.session(D0, data[D0])
    tape = s.new_executor()
    with pytest.raises(ValueError, match="shared executor"):
        replay(tmp_path, data, loader=lambda _: replace(s, new_executor=lambda: tape))
    for fault in (
        {"order_id": "other"},
        {"arrival_ns": sim.OPEN + 3000},
        {"qty": 999999},
    ):

        def factory(fault=fault):
            execute = s.new_executor()
            return lambda i: replace(execute(i), **fault)

        with pytest.raises(ValueError):
            run_day(replace(s, new_executor=factory))


def test_interrupted_atomic_publish_and_hash_chain(tmp_path, data, monkeypatch):
    full = tmp_path / "ordinary"
    restart = tmp_path / "restart"
    expected = replay(full, data)
    replace_file = run.os.replace

    def crash(src, dst):
        if dst.name == D1 + ".json":
            raise OSError("interrupted")
        replace_file(src, dst)

    with monkeypatch.context() as m:
        m.setattr(run.os, "replace", crash)
        with pytest.raises(OSError, match="interrupted"):
            replay(restart, data)
    assert not (restart / (D1 + ".json")).exists()
    seen = []

    def load(d):
        seen.append(d)
        return sim.session(d, data[d])

    assert replay(restart, data, loader=load) == expected and seen == list(sim.DAYS[1:])
    assert all(
        f.read_bytes() == (restart / f.name).read_bytes() for f in full.glob("*.json")
    )
    with pytest.raises(ValueError, match="checkpoint"):
        replay(
            restart, data, hashes={**dict.fromkeys(sim.DAYS, sim.SOURCE), D1: "f" * 64}
        )
    file = restart / (D0 + ".json")
    obj = json.loads(file.read_bytes())
    obj["body"]["accounts"]["T"]["state"]["free"] += 1
    file.write_text(json.dumps(obj))
    with pytest.raises(ValueError, match="checkpoint"):
        replay(restart, data)


def test_firewall_before_reader(tmp_path):
    called = []
    dates = (*sim.DAYS, "2025-10-01")
    with pytest.raises(ValueError, match="development"):
        paired(
            sim.SEED,
            dates,
            called.append,
            sim.select,
            root=tmp_path,
            revision="test",
            source_hashes=dict.fromkeys(dates, sim.SOURCE),
        )
    assert not called


def test_ack_only_releases_partial_and_preserves_depth(data):
    before = sim.OPEN + events.LAG + 50_000_000 - 1
    after = before + 1
    items = [v for v in data[D0] if v.code == sim.A and v.side == "buy"]
    for ns in (before, after):
        items.extend(
            replace(v, decision_ns=ns, event_id="next")
            for v in data[D0]
            if v.code == sim.D
        )
    s = sim.session(D0, items)
    q = s.quotes[sim.OPEN]
    s = replace(s, quotes={sim.OPEN: q, before: q, after: q}, flatten=())
    result = run_day(s)
    a, b, c = result["batches"]
    assert b["free_fen"] == a["free_fen"] - 5505500
    assert c["free_fen"] == a["free_fen"] - 3009006 - 5505500
    assert result["intents"][-1]["reject"] == "inventory_or_lot"

    def empty_first():
        tape = s.new_executor()

        def execute(i):
            r = tape(i)
            if i.code == sim.A:
                return replace(r, price=0, qty=0)
            return r

        return execute

    empty = run_day(replace(s, new_executor=empty_first))
    assert empty["batches"][:2] == result["batches"][:2]
    assert empty["batches"][2]["free_fen"] == a["free_fen"] - 5505500


def test_incomplete_fold_or_wrong_units_rejected_before_selection(data):
    s = sim.session(D0, data[D0])
    v, *rest = s.signals
    for change in (
        {"fold": 1},
        {"decision_ns": sim.OPEN // 1000},
        {"feature_available_ns": sim.OPEN + 1},
    ):
        with pytest.raises(ValueError):
            freeze(
                replace(s, signals=[replace(v, **change), *rest]),
                lambda _: pytest.fail("unverified"),
            )
    for items in ([v, *s.signals], rest):
        with pytest.raises(ValueError):
            freeze(
                replace(s, signals=items), lambda _: pytest.fail("duplicate or absent")
            )
