import json

import numpy as np
import pandas as pd
import pytest

from research.t0_track_b import panel_v4_schema as abi
from research.t0_index_alpha.factor import adapter

DAY = "2024-10-08"
T = 34500 * 10**9
PARENT = "l2_pre60s_parent_order_net_buy_ratio"


def panels(day=DAY, market="XSHE"):
    sz = market == "XSHE"
    codes = ["000001", "302001"] if sz else ["600001", "688001"]
    snap = np.zeros(4, dtype=abi.PANEL_V4_ROW_DTYPE)
    l2 = np.zeros(4, dtype=abi.L2_V3_ROW_DTYPE)
    for block in (snap, l2):
        block["code_idx"] = [0, 1, 0, 1]
        block["decision_at_ns"] = [T, T, T+123, 53600 * 10**9]
        block["slot_id"] = [1, 1, 1, 17]
        block["trigger_kind"] = [0, 0, 4, 32]
    snap["market_board"] = np.array([0, 1, 0, 1]) + (2 if sz else 0)
    snap["state_flags"] = 1
    snap["max_feature_available_at_ns"] = snap["decision_at_ns"]-2
    snap["pre_d10_bid_rmb"] = [300, 100, 0, 100]
    snap["pre_d10_ask_rmb"] = [100, 300, 0, 200]
    snap["pre_bid1"], snap["pre_ask1"] = 10., 10.01
    snap["snap_flow_signed_15s"] = [.25, -.4, .1, .25]
    l2["valid_mask"] = [1, 1, 1, 0]
    l2["max_l2_available_at_ns"] = np.where(l2["valid_mask"], l2["decision_at_ns"]-1, 0)
    l2[PARENT] = [.3, -.2, .1, np.nan]
    md = dict(t0fp_date=day, t0fp_market=market, t0fp_identity="a"*64,
              t0fp_binary_sha256="b"*64, t0fp_input_sha256="c"*64)
    return (abi.binary_to_panel_v4_table(day, codes, snap.tobytes(), metadata=md),
            abi.binary_to_l2_v3_table(day, codes, l2[::-1].tobytes(), metadata=md))


def test_signals_and_gaps():
    x = adapter.candidates(*panels(), DAY, "XSHE")
    assert len(x) == 8 and x.event_id.nunique() == 3
    buy = x[(x.side == "buy") & (x.code == "000001") & (x.decision_ns == T)].iloc[0]
    assert buy.x_depth_flow == pytest.approx(.25)
    assert buy.x_depth_parent == pytest.approx(.3)
    assert buy.candidate and not buy.request and pd.isna(buy.source_received_ns)
    assert x.candidate.sum() == 2
    assert x.loc[x.trigger_kind == 4, "x_depth_flow"].isna().all()
    assert x.loc[x.trigger_kind == 32, "x_depth_parent"].isna().all()
    assert x.loc[x.trigger_kind == 32, "x_depth_flow"].eq(0).all()
    sh = adapter.candidates(*panels(market="XSHG"), DAY, "XSHG")
    assert sh.x_depth_parent.isna().all() and sh.candidate.sum() == 2
    assert sh.l2_diagnostic.notna().sum() == 6



def test_poison_and_bad_clocks():
    import pyarrow as pa
    snap, l2 = panels()
    x = adapter.candidates(snap, l2, DAY, "XSHE")

    def change(table, key, values):
        return table.set_column(table.column_names.index(key), key, pa.array(values))

    y = change(snap, "entry_next_d10_ask_rmb", [-1e9]*4)
    y = change(y, "exit_session_end_vwap_1m", [1e8]*4)
    y = change(y, "state_flags", [121]*4)
    pd.testing.assert_frame_equal(x, adapter.candidates(y, l2, DAY, "XSHE"))
    early = adapter.candidates(snap.slice(0, 2), l2.slice(2), DAY, "XSHE")
    pd.testing.assert_frame_equal(x.loc[x.decision_ns == T].reset_index(drop=True), early)
    for src, col in ((snap, adapter.SNAP_CLOCK), (l2, adapter.L2_CLOCK)):
        bad = change(src, col, src["decision_at_ns"].to_numpy()+1)
        with pytest.raises(ValueError, match="未来"):
            adapter.candidates(bad if src is snap else snap, bad if src is l2 else l2, DAY, "XSHE")
    with pytest.raises(ValueError, match="事件键"):
        adapter.candidates(snap, change(l2, "trigger_kind", [0]*4), DAY, "XSHE")
    with pytest.raises(ValueError, match="板块"):
        adapter.candidates(snap, l2, DAY, "XSHG")


def test_clock_proof_and_model():
    proof = pd.DataFrame(dict(code=["000001", "302001"], decision_ns=T, trigger=0,
                              pre_event_ns=T-3, source_received_ns=T-2,
                              pre_ask_cents=[1001, 1111], pre_bid_cents=1000, exit_ns=T+3))
    snap, l2 = panels()
    x = adapter.candidates(snap, l2, DAY, "XSHE", proof)
    assert x.request.sum() == 1
    with pytest.raises(ValueError, match="越时"):
        adapter.candidates(snap, l2, DAY, "XSHE", proof.assign(source_received_ns=T+1))
    model = adapter.model_view(x)
    assert model.x_depth_flow.notna().sum() == 2
    assert "x_depth_parent" not in model
    assert "exit_ns" not in model
    assert model.source_received_ns.dropna().eq(T-2).all()
    w = model[adapter.KEY].copy()
    w["side"] = np.where(w.side == "buy", 1, -1)
    for name in ("recovery", "sector_bp"):
        w[name] = .1
        w[name+"_available_ns"] = T
        w[name+"_received_ns"] = T-1
    linked = adapter.model_view(x, w)
    assert linked.x_recovery.notna().all()
    assert linked.feature_available_ns.eq(T).all()
    assert linked.source_received_ns.eq(T-1).all()
    with pytest.raises(ValueError, match="可见"):
        adapter.model_view(x, w.assign(recovery_available_ns=T+1))



def mirror(root, days):
    import pyarrow as pa
    for day in days:
        for market in ("XSHE", "XSHG"):
            for family, table in zip(("snap-v4", "l2-v3"), panels(day, market)):
                grid = []
                for j, d in enumerate(adapter.GRID):
                    part = table.slice(0 if family == "snap-v4" else 2, 2)
                    clock = adapter.SNAP_CLOCK if family == "snap-v4" else adapter.L2_CLOCK
                    for k, val in (("decision_at_ns", d), ("slot_id", j), (clock, d-2)):
                        part = part.set_column(part.column_names.index(k), k, pa.array([val]*2, type=part[k].type))
                    grid.append(part)
                all_rows = pa.concat_tables(grid+[table.slice(2 if family == "snap-v4" else 0, 2)])
                key = f"outputs/sirui/trials/t0fp-wave4-{market.lower()}-{family}-20261224"
                path = root / key / (day+".parquet")
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(abi.encode_lossless_zstd3_parquet_v4(all_rows))


def test_daily_gate_and_restart(tmp_path, monkeypatch):
    from research.t0_index_alpha.factor import run_adapter as run
    root, out = tmp_path / "mirror", tmp_path / "out"
    mirror(root, run.GATE)
    args = ["--mirror", str(root), "--out", str(out)]
    with monkeypatch.context() as patch:
        def fail(*args):
            raise InterruptedError
        patch.setattr(run, "sign", fail)
        with pytest.raises(InterruptedError):
            run.main(args)
    assert not list(out.glob("*.json"))
    run.main(args)
    shards = sorted(out.glob("*.parquet"))
    assert len(shards) == 6
    assert all(len(pd.read_parquet(path)) == 76 for path in shards)
    summary = (out/"summary.json").read_bytes()
    assert json.loads(summary)["requests"] == 0
    stamps = [p.stat().st_mtime_ns for p in shards]
    run.main(args)
    assert [p.stat().st_mtime_ns for p in shards] == stamps
    assert (out/"summary.json").read_bytes() == summary
    shards[-1].write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="签收"):
        run.main(args)


def test_boundary_before_io(tmp_path):
    from research.t0_index_alpha.factor import run_adapter as run
    with pytest.raises(ValueError, match="开发期"):
        run.load(None, "2025-10-01", "XSHG")
    with pytest.raises(ValueError, match="日历"):
        run.calendar(["2024-10-08"])



def test_verified_execution_gate(tmp_path):
    from research.t0_index_alpha.factor import run_adapter as run
    root, proof = tmp_path / "mirror", tmp_path / "execution"
    mirror(root, run.GATE)
    proof.mkdir()
    store = run.LocalMirrorNativeS3(root)
    for day in run.GATE:
        for market in run.PREFIX:
            tables, sources = run.load(store, day, market)
            p = tables[0].select(["code", "decision_at_ns", "trigger_kind"]).to_pandas()
            p.columns = ["code", "decision_ns", "trigger"]
            p["pre_event_ns"] = p.decision_ns-10
            p["source_received_ns"] = p.decision_ns-2
            p["pre_ask_cents"], p["pre_bid_cents"] = 1001, 1000
            p["active_open_shares"] = 0
            path = proof / f"{day}-{market}.csv"
            p.to_csv(path, index=False)
            identity = dict(day=day, market=market, spec=run.SPEC, scope="engineering", sources=sources)
            run.sign(path.with_suffix(".json"), dict(identity=identity, sha256=run.file_sha256(path)))
    args = ["--mirror", str(root), "--exec-root", str(proof), "--out"]
    summary = run.main(args+[str(tmp_path/"verified")])
    assert summary["requests"] == summary["candidates"] == 216
    p["active_open_shares"] = 100000
    p.to_csv(path, index=False)
    with pytest.raises(ValueError, match="验签"):
        run.read_proof(proof, day, market, sources)
    run.sign(path.with_suffix(".json"), dict(identity=identity, sha256=run.file_sha256(path)))
    result = run.main(args+[str(tmp_path/"poisoned")])
    assert result["requests"] == 216
    for part in (tmp_path/"verified").glob("*.parquet"):
        assert run.file_sha256(part) == run.file_sha256(tmp_path/"poisoned"/part.name)
        frame = pd.read_parquet(part)
        assert frame.loc[frame.request].groupby("side").size().to_dict() == {"buy": 18, "sell": 18}
        strict = adapter.model_view(frame)
        # 两个方向的末段动态事件有真实零值，只有缺盘口的一对为空。
        assert strict.x_depth_flow.notna().sum() == 74
        assert strict.x_depth_flow.eq(0).sum() == 2


def test_full_calendar_and_predecode_boundary(tmp_path):
    import pyarrow as pa
    from research.t0_index_alpha.factor import run_adapter as run
    required = {"2024-06-03", "2024-08-15", DAY, "2025-09-30"}
    days = []
    for start, end, n in (("2024-01-02", "2024-06-28", 117), ("2024-07-01", "2025-09-30", 308)):
        pool = pd.bdate_range(start, end).strftime("%Y-%m-%d").tolist()
        keep = required.intersection(pool)
        days.extend(sorted(keep.union([d for d in pool if d not in keep][:n-len(keep)])))
    assert run.calendar(days) == days
    mirror(tmp_path, [DAY])
    store = run.LocalMirrorNativeS3(tmp_path)
    target = tmp_path / run.PREFIX["XSHE"][0] / (DAY+".parquet")
    snap = panels()[0]
    snap = snap.set_column(0, "date", pa.array([DAY]*3+["2024-10-09"]))
    target.write_bytes(abi.encode_lossless_zstd3_parquet_v4(snap))
    with pytest.raises(ValueError, match="跨日行组"):
        run.load(store, DAY, "XSHE")
