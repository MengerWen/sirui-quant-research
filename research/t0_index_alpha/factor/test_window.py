"""逐帧盘口与日切边界，仅用合成数据。"""
from hashlib import sha256

import pandas as pd
import pytest

from . import window_signal as ws

DAY, SEC = "2025-09-30", 10**9
T = 34500 * SEC


def seal(row):
    data = row["window_path"] + "#" + row["window_levels"]
    row["window_sha256"] = sha256(data.encode("ascii")).hexdigest()
    return row


def sample(code="000001", t=T, buy=True):
    bid, ask = (300, 100) if buy else (100, 300)
    b = [(999-i, bid) for i in range(10)]
    a = [(1001+i, ask) for i in range(10)]
    levels = "/".join("".join(f"{p}:{n}|" for p, n in side) for side in (b, a))
    first, second = (1001, 999) if buy else (999, 1001)
    times = [t-16*SEC, t-7*SEC, t-1]
    amounts = [10000, 10000+2*first, 10000+2*first+second]
    path = "".join(f"{r-7}:{r}:{m*10**6}:{v*10**6}:999:1001|"
                   for r, m, v in zip(times, amounts, (1000, 1200, 1300), strict=True))
    left, right = sum(p*n for p, n in b)/100, sum(p*n for p, n in a)/100
    five = sum(p*n for p, n in b[:5]+a[:5])/100
    signed = (2*first-second)*(1 if buy else -1)
    unsigned = 2*first+second
    flow = signed/(unsigned+0.5*five+10000)
    anchor = t == T+5*SEC
    row = dict(date=DAY, exchange="XSHE" if code[0] != "6" else "XSHG", code=code,
               decision_ns=t, event_id=str(t), trigger=-1 if anchor else 0,
               pre_event_ns=t-8, pre_bid_cents=999, pre_ask_cents=1001,
               proof_group="anchor" if anchor else "grid",
               proof_session="AM" if t < 41400*SEC else "PM", proof_reason="ok",
               same_r_conflicts=0, excluded_frames=0, input_frames=3, first_e_ns=times[0]-7,
               first_r_ns=times[0], last_e_ns=t-8, last_r_ns=t-1, max_spacing_ns=9*SEC,
               window_proven=1, window_source_received_ns=t-1, window_asof_ns=t,
               window_bid10_rmb=left, window_ask10_rmb=right, window_depth5_rmb=five,
               window_signed_rmb=signed, window_unsigned_rmb=unsigned,
               window_depth_bias=(left-right)/(left+right), window_flow_15s=flow,
               window_alignment=flow, window_path=path, window_levels=levels,
               window_sequences="17|18|19|", window_r_counts="1|1|1|",
               window_through_ns=t, window_available_ns="".join(f"{r+1}|" for r in times))
    return seal({k: str(v) for k, v in row.items()})


@pytest.mark.parametrize("code,board", [("000001", 2), ("300001", 3), ("600001", 0), ("688001", 1)])
def test_signed_window_and_side(code, board):
    rows = [sample(code), sample(code, T+5*SEC, False), sample(code, 47100*SEC)]
    x = ws.verify(pd.DataFrame(rows), DAY, rows[0]["exchange"])
    assert len(x) == 6 and x.timely_proven.all() and x.board.eq(board).all()
    assert x.request.sum() == 3
    assert set(zip(x.event_id[x.request], x.side[x.request])) == {
        ("open", "buy"), ("open_093505", "sell"), ("v4_11_0", "buy")}
    assert x.source_received_ns.eq(x.decision_ns-1).all()
    assert x.feature_available_ns.eq(x.decision_ns).all()
    assert "model_id" not in x
    assert x.strength[x.request].iloc[0] == pytest.approx(float(rows[0]["window_alignment"]))
    assert x.evidence_sha256.nunique() == 3
    assert x.signed_rmb.iloc[0] == pytest.approx(1003)
    assert x.unsigned_rmb.iloc[0] == pytest.approx(3001)


@pytest.mark.parametrize("field,bad", [
    ("window_sha256", "a"*64), ("window_flow_15s", "nan"), ("window_depth5_rmb", "1"),
    ("window_bid10_rmb", "1"), ("window_signed_rmb", "1003.5"), ("window_alignment", "0"),
    ("pre_event_ns", "0"), ("input_frames", "2"), ("last_r_ns", str(T)),
    ("same_r_conflicts", "1"), ("excluded_frames", "1"), ("max_spacing_ns", "0"),
    ("window_sequences", "17|16|19|"), ("window_sequences", "17|19|20|"),
    ("window_through_ns", str(T-1)), ("window_available_ns", f"0|1|{T+1}|"),
    ("window_r_counts", "1|2|1|"), ("window_asof_ns", str(T+1)),
    ("window_source_received_ns", "0"), ("window_proven", "0"),
    ("proof_session", "PM"), ("proof_group", "anchor"), ("trigger", "1"),
    ("event_id", "open"), ("proof_reason", "no_predecessor")])
def test_rejection_keeps_other_keys(field, bad):
    x = ws.verify(pd.DataFrame([dict(sample(), **{field: bad}), sample("300001")]), DAY, "XSHE")
    rejected = x[x.code.eq("000001")]
    assert len(x) == 4 and x.request.sum() == 1
    assert not rejected.timely_proven.any() and rejected.source_received_ns.isna().all()
    assert rejected.feature_available_ns.isna().all() and rejected.reason.ne("ok").all()


def test_resealed_corruption_and_non_grid():
    row = sample()
    frames = [item.split(":") for item in row["window_path"][:-1].split("|")]
    rows = []
    for i, k, bad in [(0, 0, 0), (1, 0, T-16*SEC-8), (1, 1, T-16*SEC),
                      (2, 1, T+1), (0, 1, T-14*SEC), (1, 3, 1200), (2, 2, 1),
                      (2, 4, 1001), (1, 2, 12*10**11), (1, 2, 10**19-1)]:
        copy = [a[:] for a in frames]
        copy[i][k] = str(bad)
        path = "".join(":".join(frame)+"|" for frame in copy)
        rows.append(seal(dict(row, window_path=path)))
    for bad in ("999:300000000", "999:0", "1000:300", "999:300|999:1", "999:300|997:1"):
        rows.append(seal(dict(row, window_levels=row["window_levels"].replace("999:300", bad))))
    lunch = sample(t=47100*SEC)
    lunch["window_path"] = lunch["window_path"].replace(str(47084*SEC-7), str(T))
    rows.extend([seal(lunch), sample(t=T+1), dict(sample(t=T+5*SEC), trigger="3")])
    for i, item in enumerate(rows):
        item["code"] = f"000{i:03}"
    x = ws.verify(pd.DataFrame(rows), DAY, "XSHE")
    assert len(x) == 2*len(rows) and not x.timely_proven.any()
    assert not x.request.any() and x.strength.isna().all()


def test_observed_path_and_trigger_diagnostics():
    row = sample()
    for k in ws.SEQUENCE:
        row.pop(k)
    dynamic = dict(sample(t=T+1), trigger="4", proof_group="dynamic", window_proven="0",
                   window_asof_ns="", window_source_received_ns="")
    x = ws.verify(pd.DataFrame([row, dynamic]), DAY, "XSHE")
    assert x.path_verified.all() and x.candidate.sum() == 2 and not x.request.any()
    assert set(x.reason) == {"missing_sequence", "trigger_unproved"}
    assert x.source_received_ns.isna().all() and x.feature_available_ns.isna().all()


def test_counter_scale_on_internally_consistent_path():
    row = sample()
    row["window_path"] = row["window_path"].replace(":1200000000:", ":1002000000:")
    x = ws.verify(pd.DataFrame([seal(row)]), DAY, "XSHE")
    assert x.reason.eq("units").all()


def bundle(root, extended=False, poison="0", bad=None):
    from . import run_window as run
    root.mkdir(exist_ok=True)
    documents = []
    for day in run.GATE:
        for market, prefixes in run.PREFIX.items():
            codes = ("000001", "300001") if market == "XSHE" else ("600001", "688001")
            times = sorted([*ws.GRID.tolist(), T+5*SEC])
            rows = [dict(sample(code, t, code == codes[0]), date=day, exit_ns=poison,
                         active_open_fee_1e7=poison, legacy_candidate=poison, model_id=poison,
                         active_open_shares=poison, future_price=poison)
                    for code in codes for t in times]
            rows[-1].update(proof_reason="no_predecessor", window_proven="0", window_path="",
                            window_levels="", window_sha256="", window_asof_ns="",
                            window_source_received_ns="")
            csv = root / f"{day}-{market}.csv"
            frame = pd.DataFrame(rows)
            if not extended:
                frame = frame.drop(columns=ws.SEQUENCE)
            frame.to_csv(csv, index=False)
            sources = {family: dict(key=prefix+day+".parquet", sha256="b"*64, etag="etag",
                                    bytes=1234, footer_sha256="d"*64)
                       for family, prefix in zip(("snap-v4", "l2-v3"), prefixes, strict=True)}
            ident = dict(spec=run.SPEC, scope="engineering", git="1"*40, binary="2"*64,
                         day=day, market=market, sources=sources, proof_version=1,
                         events=len(rows)-2, request_sha="f"*64)
            if extended:
                ident["sequence_version"] = "raw-r-v1"
            report = dict(date=day, market=market, mode="fixture",
                          snapshot=dict(sha256="c"*64, rows=1000, queries=1),
                          boards={c[:2]: dict(intents=len(times), stocks=1) for c in codes})
            if bad:
                bad(ident)
            doc = dict(identity=ident, report=report, bytes=csv.stat().st_size,
                       sha256=run.file_sha256(csv))
            doc["seal"] = run.digest(doc)
            run.sign(csv.with_suffix(".json"), doc)
            documents.append(doc)
    run.sign(root/"summary.json", documents)
    return run.file_sha256(root/"summary.json")


def args(root, out, pin):
    return ["--input", str(root), "--out", str(out), "--summary-sha256", pin, "--exec-git", "1"*40]


def test_signed_day_restart_and_future_immunity(tmp_path, monkeypatch):
    from . import run_window as run
    src, dst = tmp_path/"engineering", tmp_path/"out"
    argv = args(src, dst, bundle(src))
    with monkeypatch.context() as patch:
        def crash(*a):
            raise InterruptedError
        patch.setattr(run, "sign", crash)
        with pytest.raises(InterruptedError):
            run.main(argv)
    run.main(argv)
    first = (dst/"summary.json").read_bytes()
    run.main(argv)
    assert (dst/"summary.json").read_bytes() == first
    changed, again = tmp_path/"changed", tmp_path/"again"
    run.main(args(changed, again, bundle(changed, poison="9999999999999999999")))
    files = list(dst.glob("*.parquet"))
    assert len(files) == 6
    for path in files:
        frame = pd.read_parquet(path)
        assert len(frame) == 76 and not frame.timely_proven.any()
        assert frame.candidate.sum() == 37 and frame.source_received_ns.isna().all()
        assert frame.loc[frame.path_verified, "evidence_sha256"].str.len().eq(64).all()
        pd.testing.assert_frame_equal(frame, pd.read_parquet(again/path.name))
    with files[0].open("ab") as stream:
        stream.write(b"bad")
    with pytest.raises(ValueError):
        run.main(argv)


@pytest.mark.parametrize("bad", [
    lambda i: i.update(day="2025-10-01"), lambda i: i.update(proof_version=2),
    lambda i: i.update(git="a"*40), lambda i: i.update(market="XSHG"),
    lambda i: i["sources"]["snap-v4"].update(key="foreign.parquet"),
    lambda i: i["sources"]["l2-v3"].update(sha256="")])
def test_pinned_partition_before_payload(tmp_path, bad, monkeypatch):
    from . import run_window as run
    src = tmp_path/"src"
    argv = args(src, tmp_path/"out", bundle(src, bad=bad))
    monkeypatch.setattr(run, "file_sha256", lambda path: pytest.fail("touched CSV")
                        if path.suffix == ".csv" else "e"*64)
    with pytest.raises(ValueError):
        run.main(argv)


def test_signed_downstream_read(tmp_path):
    from . import run_window as run
    from . import window_join as bridge
    src, dst = tmp_path/"in", tmp_path/"verified"
    argv = args(src, dst, bundle(src, extended=True))
    with pytest.raises(ValueError):
        run.main(argv)
    run.main(argv+["--sequence-version", "raw-r-v1"])
    pin = run.file_sha256(dst/"summary.json")
    x = bridge.read(dst, DAY, pin)
    assert len(x) == 152 and x.request.sum() == 74
    with pytest.raises(ValueError):
        bridge.read(dst, "2025-10-01", pin)
    with pytest.raises(ValueError):
        bridge.read(dst, DAY, "f"*64)
    with (dst/f"{DAY}-XSHE.parquet").open("ab") as stream:
        stream.write(b"tamper")
    with pytest.raises(ValueError):
        bridge.read(dst, DAY, pin)


def test_join_selection(tmp_path, monkeypatch):
    import os
    import research.t0_index_alpha as pkg
    if "FACTOR_JOIN" in os.environ:
        monkeypatch.setattr(pkg, "__path__", [*pkg.__path__, os.environ["FACTOR_JOIN"]])
    gate = pytest.importorskip("research.t0_index_alpha.join.gate")
    from . import window_join as bridge
    from . import run_window as run
    day = gate.DAYS[0]
    days, predictions, meta, refs = gate.panel()
    items = gate.prepare_fold(days, 0, predictions, meta, verified=refs)[day]
    raw = pd.DataFrame([dict(sample(code, T, j % 2 == 0), date=day)
                        for j, code in enumerate(gate.CODES)])
    x = ws.verify(raw, day, "XSHE")
    augmented = bridge._attach(items, x)
    trees = {s.key: s for s in items if s.arm == "T"}
    chosen = [s for s in augmented if s.arm == "F" and s.status == "ok"]
    assert len(chosen) == 100
    assert all(s.residual > 0 and s.model_id == trees[s.key].model_id
               and s.score == trees[s.key].score and s.feature_available_ns == T for s in chosen)
    session = gate.load(day, augmented)
    frozen = gate.freeze(session, gate.HeadFirst())
    delta = bridge.selection_delta(frozen["T"][T], frozen["F"][T])
    assert delta["added"] and delta["displaced"]
    report = gate.AccountDay(gate.account.initial(gate.seed()), session, session.new_executor(),
                             "CSI2000").run(frozen["F"])
    assert report["orders"]
    receipt = dict(synthetic=True, selected=delta, eligible=len(chosen), orders=len(report["orders"]))
    run.sign(tmp_path/"join.json", receipt)
    legacy = ws.verify(raw.drop(columns=ws.SEQUENCE), day, "XSHE")
    blocked = bridge._attach(items, legacy)
    assert all(s.source_received_ns is None and s.status != "ok" for s in blocked if s.arm == "F")
