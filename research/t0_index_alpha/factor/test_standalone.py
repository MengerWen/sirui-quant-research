"""独立信号只消费逐帧签收和事前键。"""
import os

import pandas as pd
import pytest

from . import standalone as solo
from . import run_window as run
from . import window_signal as ws
from .test_window import DAY, T, SEC, args, bundle, sample


def raw():
    return pd.DataFrame([sample("000003"), sample("000001"), sample("000002", buy=False),
                         sample("300001"), sample("000001", T+5*SEC, False)])


def test_independent_both_sides_and_duplicate_keys():
    x = ws.verify(raw(), DAY, "XSHE")
    a = solo.freeze(x, DAY)
    assert len(a.events) == 10 and len(a.candidates) == 5
    assert a.candidates.eligible.all() and (a.candidates.strength > 0).all()
    assert a.candidates.reason.eq("ok").all()
    assert a.events.reason.value_counts().to_dict() == {"ok": 5, "opposite": 5}
    assert a.candidates.intent_id.is_unique
    assert not set(a.events) & {"model_id", "score_bp", "shares", "cash", "legacy_candidate"}
    assert a.candidates.loc[a.candidates.decision_ns.eq(T), "rank"].tolist() == [1, 2, 1, 1]
    assert a.candidates.query("side == 'sell'").alignment.lt(0).all()
    b = solo.freeze(pd.concat([x.iloc[::-1], x.iloc[:1]]), DAY)
    pd.testing.assert_frame_equal(a.events, b.events)
    pd.testing.assert_frame_equal(a.candidates, b.candidates)
    with pytest.raises(ValueError):
        solo.freeze(pd.concat([x, x.iloc[:1].assign(reason="collision")]), DAY)
    with pytest.raises(ValueError):
        solo.freeze(x.iloc[1:], DAY)


def test_diagnostic_only_and_false_qualification():
    x = ws.verify(raw().drop(columns=ws.SEQUENCE), DAY, "XSHE")
    result = solo.freeze(x.assign(candidate=True, request=True), DAY)
    assert result.candidates.empty and result.events.strength.isna().all()
    assert result.diagnostics.strength.notna().all()
    assert not result.events.eligible.any()
    for field, value in [("decision_ns", T+1), ("source_received_ns", 0),
                         ("feature_available_ns", T+1), ("evidence_sha256", ""),
                         ("strength", -1), ("event_id", "fake"), ("trigger", "3")]:
        y = ws.verify(raw(), DAY, "XSHE")
        y.loc[0, field] = value
        with pytest.raises(ValueError):
            solo.freeze(y, DAY)


@pytest.mark.parametrize("code", ["000003", "000001"])
def test_entry_quote_after_freeze_cannot_change_pool(code):
    # 两只同板块买先股票原来同分。仅改变其中一只在 D+3 秒的入场报价完整性。
    before = raw().assign(entry_quote_present="1", entry_bid="999", entry_ask="1001",
                          entry_received_ns=str(T+3*SEC), label="10")
    after = before.copy()
    mask = after.code.eq(code) & after.decision_ns.eq(str(T))
    after.loc[mask, ["entry_quote_present", "entry_bid", "entry_ask"]] = ["0", "", ""]
    assert mask.sum() == 1

    def decision(frame):
        result = solo.freeze(ws.verify(frame, DAY, "XSHE"), DAY)
        return (result.events.query("decision_ns == @T"), result.candidates.query("decision_ns == @T"))

    events, frozen = decision(before)
    assert frozen.query("board == 2 and side == 'buy'").code.tolist() == ["000001", "000003"]
    for altered in (after, after.assign(label="-999", entry_quote_present="0")):
        e, f = decision(altered)
        pd.testing.assert_frame_equal(events, e)
        pd.testing.assert_frame_equal(frozen, f)
    # 后一个决策的已实收盘口也可以改变，不能追溯改写前一个时点。
    later = before.copy()
    later.loc[later.decision_ns.eq(str(T+5*SEC)), "window_levels"] = ""
    e, f = decision(later)
    pd.testing.assert_frame_equal(events, e)
    pd.testing.assert_frame_equal(frozen, f)


def test_signed_daily_restart_and_coverage(tmp_path, monkeypatch):
    src, windows, out = [tmp_path/k for k in ("source", "windows", "independent")]
    run.main(args(src, windows, bundle(src, extended=True))+["--sequence-version", "raw-r-v1"])
    pin = run.file_sha256(windows/"summary.json")
    argv = ["--input", str(windows), "--summary-sha256", pin, "--out", str(out)]
    with monkeypatch.context() as patch:
        def crash(*args):
            raise InterruptedError
        patch.setattr(run, "sign", crash)
        with pytest.raises(InterruptedError):
            solo.main(argv)
        assert (out/f"{run.GATE[0]}-events.parquet").exists()
        assert not (out/"summary.json").exists()
    first = solo.main(argv)
    assert first == solo.main(argv)
    assert first["events"] == 456 and first["candidates"] == 222 and first["diagnostics"] == 12
    final = run.file_sha256(out/"summary.json")
    rows = solo.read_candidates(out, DAY, final)
    assert len(rows) == 74 and set(rows.exchange) == {"XSHE", "XSHG"}
    assert rows.intent_id.is_unique and rows.reason.eq("ok").all()
    with pytest.raises(ValueError):
        solo.read_candidates(out, "2025-10-01", final)
    with pytest.raises(ValueError):
        solo.read_candidates(out, DAY, "f"*64)
    with (out/f"{DAY}-candidates.parquet").open("ab") as stream:
        stream.write(b"corrupt")
    with pytest.raises(ValueError):
        solo.main(argv)
    with pytest.raises(ValueError):
        solo.read_candidates(out, DAY, final)


def test_account_allocation_without_tree(monkeypatch, tmp_path):
    import research.t0_index_alpha as pkg
    if "FACTOR_JOIN" in os.environ:
        monkeypatch.setattr(pkg, "__path__", [*pkg.__path__, os.environ["FACTOR_JOIN"]])
    gate = pytest.importorskip("research.t0_index_alpha.join.gate")
    day = gate.DAYS[0]
    market = pd.DataFrame([dict(sample(c, T, i % 2 == 0), date=day)
                           for i, c in enumerate(gate.CODES)])
    tables = solo.freeze(ws.verify(market, day, "XSHE"), day)
    meta = dict(fold="synthetic", mature_max="2024-06-28", test_start=day)
    items = solo.allocation_batch(tables.candidates, T, **meta)
    assert len(items) == 100 and all(v.arm not in gate.ARMS for v in items)
    assert all(v.model_id == solo.RULE and v.score == v.strength for v in items)
    with pytest.raises(ValueError):
        solo.allocation_batch(tables.candidates, T, **dict(meta, mature_max=day))
    session = gate.load(day, [])
    ranked = gate.rank(gate.HeadFirst(), items, None)
    assert all(ranked.audit[s.key]["rank"] == s.rank for s in items)
    orders, _, _ = gate.allocate(
        ranked, session.day, T, session.quotes[T], "CSI2000", session.releases,
        {s: gate.seed().shares[s[1]] for s in gate.STOCKS}, 7000000, 10**10, 90, 590, set(), set())
    funded = [(s, qty) for s, qty in orders if qty]
    assert funded and all(s in items for s, _ in funded)
    run.sign(tmp_path/"allocation.json", dict(synthetic=True, rule=solo.RULE, signals=len(items),
                                              funded=len(funded), sides=sorted({s.side for s in items})))


def test_strength_priority_and_neutral():
    from .test_window import seal
    rows = [sample("000003"), sample("000001"), sample("000002")]
    for i, signed in [(1, 1001), (2, 0)]:
        row = rows[i]
        total = 3001 if signed else 3000
        p = row["window_path"].replace(":12002000000:", ":12000000000:")
        row["window_path"] = p.replace(":13001000000:", f":{(10000+total)*10**6}:")
        row["window_unsigned_rmb"] = str(total)
        row["window_signed_rmb"] = str(signed)
        row["window_alignment"] = row["window_flow_15s"] = str(
            signed / (total+float(row["window_depth5_rmb"])/2+10000))
        seal(row)
    result = solo.freeze(ws.verify(pd.DataFrame(rows), DAY, "XSHE"), DAY)
    assert result.candidates.code.tolist() == ["000003", "000001"]
    neutral = result.events[result.events.code.eq("000002")]
    assert neutral.reason.eq("neutral").all() and neutral["rank"].isna().all()


def test_allocation_rejects_invalidated_evidence():
    x = solo.freeze(ws.verify(raw(), DAY, "XSHE"), DAY).candidates
    for field, value in [("trigger", "3"), ("side", "sell"), ("rank", 2),
                         ("event_id", "open_093505"), ("alignment", 0.0)]:
        altered = x.copy()
        altered.loc[0, field] = value
        with pytest.raises(ValueError):
            solo.allocation_batch(altered, T, fold="sample", mature_max="2025-08-01",
                                  test_start="2025-09-01")
