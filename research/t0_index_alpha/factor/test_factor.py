import numpy as np
import pandas as pd
import pytest

from research.t0_index_alpha import factor

D = "2024-07-01"
PREV = "2024-06-28"
S = 10**9
T = 34500 * S


def inputs():
    intents = pd.DataFrame([dict(date=D, exchange="XSHE", code="000001", board="main",
                                 decision_ns=T, event_id="a", side=1, model_id="F",
                                 etf_exchange="XSHE", etf_code="159001", mapping_date=PREV)])
    times = np.array([T - 20*S, T - 10*S, T, T + 1])
    book = pd.DataFrame(dict(date=D, exchange="XSHE", code="000001", event_ns=times-2,
                             source_received_ns=times-1, feature_available_ns=times,
                             independent_r=True, covered=True, bid10=[100, 60, 90, 0],
                             ask10=[100, 80, 85, 0]))
    etf = book.drop(columns=["bid10", "ask10"]).assign(code="159001", mid=[100, 101, 102, 10])
    return intents, book, etf


def build(i, b, e):
    return factor.features(i, b, e, previous_day=PREV, step_ns=10*S)


def test_sources():
    i, b, e = inputs()
    out = build(i, b, e)
    assert out.recovery.item() == pytest.approx(.75 - .25)
    assert out.sector_bp.item() == pytest.approx(200)
    assert out.recovery_received_ns.item() == T-1
    assert out.sector_bp_available_ns.item() == T
    pd.testing.assert_frame_equal(out, build(i, b.iloc[:-1], e.iloc[:-1]))
    b.loc[3, "bid10"] = e.loc[3, "mid"] = 1e9
    pd.testing.assert_frame_equal(out, build(i, b, e))


def test_visibility_and_identity(tmp_path):
    i, b, e = inputs()
    with pytest.raises(ValueError, match="快照"):
        build(i.assign(mapping_date=D), b, e)
    with pytest.raises(ValueError, match="重复"):
        build(pd.concat([i, i]), b, e)
    with pytest.raises(ValueError, match="倒置"):
        build(i, b.assign(source_received_ns=T+2), e)
    a = build(i, b.assign(independent_r=False), e)
    assert pd.isna(a.recovery.item()) and np.isfinite(a.sector_bp.item())
    assert pd.isna(build(i, b, e.assign(covered=False)).sector_bp.item())
    assert pd.isna(build(i, b.assign(exchange="XSHG"), e).recovery.item())
    with pytest.raises(ValueError, match="开发期"):
        factor.read_day(tmp_path, "2025-10-01", "book")
    (tmp_path / D).mkdir()
    b.assign(date=[D, D, D, PREV]).to_parquet(tmp_path / D / "book.parquet", row_group_size=1)
    with pytest.raises(ValueError, match="行组"):
        factor.read_day(tmp_path, D, "book")


def history():
    # 仅合成矩阵验证折边界、正交性与索引对齐。
    days = pd.bdate_range(end=PREV, periods=117).strftime("%Y-%m-%d").tolist()
    x = pd.concat([build(*inputs())]*12, ignore_index=True)
    x["code"] = [f"{j:06d}" for j in range(12)]
    h = pd.concat([x.assign(date=d, maturity=d) for d in days], ignore_index=True)
    rng = np.random.default_rng(45)
    h["fit_through"] = "2024-01-02"
    h["base_available_ns"] = T
    h["base_received_ns"] = T-1
    for col in ("B0", "D4b", "T", "direction", "cost", "recovery", "sector_bp"):
        h[col] = rng.normal(size=len(h))
    h["cost"] = h.cost.abs()
    h["lock"] = rng.integers(0, 2, len(h))
    h["recovery"] += 3*h.B0
    return days, h


def test_inner_fold():
    days, h = history()
    out = factor.screen(h, days, D)
    assert len(out) == 6
    a = out[0]
    assert a["n_train"] == 87*12 and a["n_days"] == 30
    assert a["gamma"][1] == pytest.approx(3, abs=.12)
    assert all(x["q"] >= x["p"] for x in out)
    h.loc[h.date >= days[87], "recovery"] = 55
    assert factor.screen(h, days, D)[0]["gamma"] == a["gamma"]
    with pytest.raises(ValueError, match="可见"):
        factor.screen(h.assign(base_available_ns=T+1), days, D)
    with pytest.raises(ValueError, match="可见"):
        factor.screen(h.assign(recovery_available_ns=T+1), days, D)
    with pytest.raises(ValueError, match="折外"):
        factor.screen(h.assign(fit_through=h.date), days, D)
    with pytest.raises(ValueError, match="117"):
        factor.screen(h, days[:4], D)
    h.loc[0, "maturity"] = days[87]
    h.loc[len(h)-1, "maturity"] = D
    a = factor.screen(h, days, D)[0]
    assert a["n_train"] == 87*12-1 and a["n_cal"] == 30*12-1


def orders():
    out = pd.concat([build(*inputs())]*3, ignore_index=True)
    out["event_id"] = ["kept", "replacement", "old"]
    out["requested"] = [200, 100, 0]
    out["filled"] = [100, 100, 0]
    out["gross"] = [11., 30., 0.]
    out["entry_fee"] = [1., 2., 0.]
    out["exit_fee"] = [1., 3., 0.]
    out["net"] = [9., 25., 0.]
    base = out.assign(model_id="T", requested=[100, 0, 100], filled=[0, 0, 100],
                      gross=[0., 0., 18.], entry_fee=[0., 0., 2.],
                      exit_fee=[0., 0., 1.], net=[0., 0., 15.])
    return base, out


def test_daily_attribution():
    base, out = orders()
    accounts = pd.DataFrame(dict(date=[D, "2024-07-02"], T=[.0015, 0.], F=[.0035, 0.]))
    daily = factor.compare(base, out, accounts)
    assert daily.new_requests.tolist() == [1, 0]
    assert daily.displaced_requests.tolist() == [1, 0]
    assert daily.new_fills.tolist() == [2, 0]
    assert daily.displaced_fills.tolist() == [1, 0]
    assert daily.new_net.tolist() == [34., 0.]
    assert daily.displaced_net.tolist() == [15., 0.]
    assert daily.other_account_rmb.iloc[0] == pytest.approx(1.)
    assert daily.delta_bp.iloc[0] == pytest.approx(.002)
    with pytest.raises(ValueError, match="成本"):
        factor.compare(base, out.assign(net=out.net+out.exit_fee), accounts)
    with pytest.raises(ValueError, match="身份"):
        factor.compare(base, out.assign(decision_ns=T+1), accounts)


def test_separate_ledgers_and_reentry(tmp_path, monkeypatch):
    import os
    path = tmp_path / "trial.json"
    attempt = dict(source_sha="f"*64, sample="dev", feature="recovery", label="cost",
                   model="T", parameters={"k": 1}, execution="active", basket="A", attempt_id="v1")
    first = factor.record(path, "factor", attempt, p=.01)
    assert first["factor"]["count"] == 472 and first["main"]["count"] == 20
    assert factor.record(path, "factor", attempt, p=.01) == first
    with pytest.raises(ValueError, match="冲突"):
        factor.record(path, "factor", attempt, p=.02)
    before = path.read_bytes()
    with monkeypatch.context() as patch:
        def interrupt(*args):
            raise InterruptedError
        patch.setattr(os, "replace", interrupt)
        with pytest.raises(InterruptedError):
            factor.record(path, "main", attempt)
    assert path.read_bytes() == before
    second = factor.record(path, "main", attempt)
    assert second["main"]["count"] == 21 and second["factor"] == first["factor"]
    assert factor.record(path, "main", attempt) == second
    third = factor.record(path, "factor", dict(attempt, label="direction"), p=.5)
    assert third["factor"]["count"] == 473
    assert sorted(third["factor"]["q"].values()) == pytest.approx([.02, .5])


def test_day_entry_and_recovery(tmp_path, monkeypatch):
    import json
    from research.t0_index_alpha.factor import __main__ as cli

    i, b, e = inputs()
    src = tmp_path / "source"
    dest = tmp_path / "result"
    (src / D).mkdir(parents=True)
    for k, x in zip(("intents", "book", "etf"), (i, b, e)):
        x.to_parquet(src / D / f"{k}.parquet", index=False)
    args = ["--root", str(src), "--out", str(dest), "--day", D,
            "--previous-day", PREV, "--step-ns", str(10*S), "--machine", "synthetic"]
    with monkeypatch.context() as patch:
        def interrupt(*args):
            raise InterruptedError
        patch.setattr(cli, "_write_json_atomic", interrupt)
        with pytest.raises(InterruptedError):
            cli.main(args)
    receipt = dest / D / "receipt.json"
    assert not receipt.exists()
    cli.main(args)
    before = receipt.read_bytes()
    cli.main(args)
    assert receipt.read_bytes() == before
    doc = json.loads(before)
    assert doc["available"] == {"sector_bp": 1, "recovery": 1}
    frame = pd.read_parquet(dest / D / "factors.parquet")
    pd.testing.assert_frame_equal(frame, build(i, b, e))
    with pytest.raises(ValueError, match="不一致"):
        cli.main(args + ["--step-ns", str(9*S)])


def test_clock_and_side_isolation():
    i, b, e = inputs()
    late = b.copy()
    late.loc[2, ["source_received_ns", "feature_available_ns"]] = [T+2, T+3]
    assert pd.isna(build(i, late, e).recovery.item())
    out = build(i.assign(exchange="XSHG"), b.assign(exchange="XSHG", source_received_ns=b.event_ns), e)
    assert pd.isna(out.recovery.item())
    with pytest.raises(ValueError, match="可见"):
        days, h = history()
        factor.screen(h.assign(sector_bp_received_ns=T+1), days, D)
    x = build(pd.concat([i, i.assign(side=-1)]), b, e)
    assert x.side.tolist() == [1, -1]
    assert x.sector_bp.nunique() == 1


def test_frozen_projection_to_settlement(tmp_path):
    import json

    days, h = history()
    h["lock_maturity"] = D
    rows = factor.screen(h, days, D)
    assert all(x["n_cal"] == 0 for x in rows if x["target"] == "lock")
    assert rows[0]["n_cal"] == 360
    base, out = orders()
    panel = out.assign(B0=.4, D4b=.2, T=.1, base_received_ns=T-1, base_available_ns=T)
    # 同一事件的标签和成交结果不得进入投影。
    projected = factor.project(panel, rows, [D], "direction")
    expected = .5 - np.dot([1., .4, .2, .1], rows[0]["gamma"])
    np.testing.assert_allclose(projected.recovery_residual, expected)
    pd.testing.assert_frame_equal(projected, factor.project(panel.assign(net=999), rows, [D], "direction"))
    mismatch = factor.project(panel.assign(board="other"), rows, [D], "direction")
    assert mismatch.recovery_residual.isna().all()
    with pytest.raises(ValueError, match="预测"):
        factor.project(panel.assign(date=PREV), rows, [D], "direction")

    accounts = pd.DataFrame(dict(date=[D], T=[.0015], F=[.0034]))
    # 合成撮合按事前投影生成申请，再用固定回执检验费用与整户差额。
    planned = projected.assign(requested=np.where(
        projected.recovery_residual.notna(), [200, 100, 0], 0))
    settled = planned.merge(out[["event_id", "filled", "gross", "entry_fee", "exit_fee", "net"]],
                            on="event_id", validate="one_to_one")
    daily = factor.compare(base, settled, accounts)
    assert daily.other_account_rmb.iloc[0] == pytest.approx(0.)
    assert daily.gross_delta.iloc[0] == 23.
    assert daily.entry_fee_delta.iloc[0] == 1.
    assert daily.exit_fee_delta.iloc[0] == 3.
    receipt = dict(fold=D, n_tests=len(rows), projected=len(projected),
                   synthetic=True, attribution=daily.to_dict("records"))
    (tmp_path / "vertical.json").write_text(json.dumps(receipt, allow_nan=False), encoding="utf-8")


def test_sparse_coverage_and_replay(tmp_path):
    days, h = history()
    h.loc[h.date >= days[-16], "recovery"] = np.nan
    h["direction"] = h["recovery"]
    assert not factor.screen(h, days, D)[0]["inner_pass"]
    attempt = dict(source_sha="f"*64, sample="dev", feature="recovery", label="cost",
                   model="T", parameters={}, execution="active", basket="A", attempt_id="replay")
    doc = factor.record(tmp_path / "replay.json", "main", attempt,
                        inherited_ids=[factor.fingerprint(attempt)])
    assert doc["main"]["count"] == 20


def test_missing_and_degenerate():
    days, h = history()
    h["D4b"] = h["B0"]
    h["recovery"] = 2*h["B0"]+1
    rows = factor.screen(h, days, D)
    assert rows[0]["n_days"] == 0 and not rows[0]["inner_pass"]
    panel = build(*inputs()).assign(B0=np.nan, D4b=0., T=0., base_received_ns=T-1,
                                   base_available_ns=T)
    projected = factor.project(panel, rows, [D], "cost")
    assert projected.recovery_residual.isna().all()
    assert projected.recovery_available_ns.isna().all()
    t, f = orders()
    accounts = pd.DataFrame(dict(date=[D], T=[0.], F=[0.]))
    daily = factor.compare(t.iloc[:0], f.iloc[:0], accounts)
    assert daily.net_delta.item() == 0 and daily.delta_bp.item() == 0
