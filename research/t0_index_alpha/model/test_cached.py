import pandas as pd
import pytest
from factor import test_prior_probes as fixture

from . import cached as c


def scores(codes):
    return pd.DataFrame(
        [
            {
                "code": code,
                "model_id": arm + "_" + target,
                "diagnostic_score_bp": float(i if arm == "T" else 0),
            }
            for i, code in enumerate(codes)
            for arm in ("R", "T", "TR")
            for target in ("absolute_bp", "relative_bp")
        ]
    )


def test_pretrade_intersection():
    codes = [f"{i:06}" for i in range(104)]
    f = scores(codes)
    f.loc[0, "diagnostic_score_bp"] = float("nan")
    f["future_fill"] = 0
    a = c.freeze(f, codes[:-1])
    f["future_fill"] = 1
    assert a == c.freeze(f.sample(frac=1, random_state=4), codes[:-1])
    block = a["00/absolute_bp"]
    assert len(block["pool"]) == 102
    assert len(a["00/relative_bp"]["pool"]) == 103
    assert block["R/head"] == codes[1:4]
    assert block["T/top5"] == codes[102:96:-1]
    assert block["T/extension"] == codes[99:96:-1]
    assert block["T-R/head/in"] == codes[100:103]
    assert block["T-R/head/out"] == codes[1:4]


def fixture_args(root, mutate=None):
    from types import SimpleNamespace

    values = fixture.fixture(root, mutate)
    return SimpleNamespace(
        input=root,
        roster=root / (fixture.DAY + ".json"),
        day=fixture.DAY,
        roster_sha256=values[5],
        summary_sha256=values[9],
        synthetic=True,
    )


def test_cash_poison_restart(tmp_path):
    raw = scores(fixture.CODES[:4])
    reports = []
    for name, change in [
        ("original", None),
        ("poison", lambda rows: fixture._change_future(rows, "000001")),
    ]:
        root = tmp_path / name
        args = fixture_args(root, change)
        plan = c.freeze(raw, fixture.CODES)
        out = root / "audit"
        lock = c.lock_day(out, args, raw, fixture.CODES, plan)
        assert (out / "frozen.json").is_file()
        report = c.settle(out, args, plan)
        assert c.settle(out, args, plan) == report
        assert not any('"' + code + '"' in str(c.json.dumps(report)) for code in fixture.CODES)
        assert report["frozen_sha256"] == c.digest(lock)
        reports.append(report)
        (out / "frozen.json").write_bytes(b"{}")
        with pytest.raises(ValueError):
            c.settle(out, args, plan)
    assert reports[0]["frozen_sha256"] == reports[1]["frozen_sha256"]
    a, b = [r["groups"]["00/absolute_bp"]["R/head"] for r in reports]
    assert a["closed_net_1e7"] == 820 * 100000 - 100140 * 9 - 100960 * 59
    assert a["conditional_bp"] == pytest.approx(a["closed_net_1e7"] * 10000 / (100140 * 100000))
    assert b["not_opened"] == 1 and b["conditional_bp"] is None


def test_wrong_fee_and_clock(tmp_path):
    for name, index in [("fee", 16), ("clock", 6)]:

        def poison(rows, i=index):
            row = next(r for r in rows["probes"] if r[5] == "000001" and r[6] == fixture.D)
            row[i] += 1

        args = fixture_args(tmp_path / name, poison)
        raw = scores(fixture.CODES[:4])
        plan = c.freeze(raw, fixture.CODES)
        c.lock_day(tmp_path / name, args, raw, fixture.CODES, plan)
        with pytest.raises(ValueError, match="费用|全键"):
            c.settle(tmp_path / name, args, plan)


def test_unsigned_or_wrong_day(tmp_path):
    args = fixture_args(tmp_path)
    args.roster_sha256 = "a" * 64
    with pytest.raises(ValueError, match="摘要"):
        c.roster(args)
    args.day = "2025-10-01"
    with pytest.raises(ValueError, match="分区"):
        c.roster(args)


def test_partial_is_carried():
    from factor import probe_costs as costs

    e, _ = fixture.leg("000001", fixture.D, "buy")
    x, _ = fixture.leg("600001", fixture.X, "sell")
    entry = costs.leg(list(map(str, e)), "buy", fixture.D, 100)
    close = costs.leg(list(map(str, x)), "sell", fixture.X, 100)
    row = next(r for r in fixture.make_rows()["exit1120"] if r[5] == "600001" and r[7] == "buy")
    t = costs.reconcile(list(map(str, row)), "buy", entry, close)
    totals = c.amounts([t])
    assert totals["pending_shares"] == 20 and totals["pending_entry_cents"] == 20040
    assert totals["entry_fee_1e7"] == entry.cash * 9 and totals["conditional_bp"] is None


def test_prediction_time_and_identity():
    f = scores(["000001", "300001"])
    f = f.assign(
        date=fixture.DAY,
        fold="f2",
        decision_ns=fixture.D,
        event_id="open_093505",
        exchange="XSHE",
        side="buy",
        mode="diagnostic",
        board=f.code.map({"000001": 2, "300001": 3}),
        usable=False,
        score_bp=None,
        source_received_ns=None,
        feature_available_ns=None,
        status="diagnostic",
    )
    c.check_events(f)
    for change in [
        {"decision_ns": fixture.D - 5 * fixture.S},
        {"usable": True},
        {"side": "sell"},
        {"date": "2025-10-01"},
        {"fold": "f0"},
        {"exchange": "XSHG"},
    ]:
        with pytest.raises(ValueError):
            c.check_events(f.assign(**change))
    with pytest.raises(ValueError):
        c.check_events(pd.concat([f, f]))
    # 缺一臂仍保留预测键，交集只排除该目标。
    sparse = f.iloc[1:]
    c.check_events(sparse)
    assert not c.freeze(sparse, ["000001"])["00/absolute_bp"]["pool"]


def test_no_prediction_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "MODEL_ROOT", tmp_path)
    (tmp_path / "model-w6-receipt.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="摘要"):
        c.predictions()


def test_frozen_before_execution_and_reentry(tmp_path, monkeypatch):
    args = fixture_args(tmp_path)
    raw = scores(fixture.CODES[:4])
    plan = c.freeze(raw, fixture.CODES)
    out = tmp_path / "audit"
    real = c.read_trades

    def interrupt(_):
        assert (out / "frozen.json").is_file()
        raise InterruptedError

    monkeypatch.setattr(c, "read_trades", interrupt)
    c.lock_day(out, args, raw, fixture.CODES, plan)
    saved = (out / "frozen.json").read_bytes()
    with pytest.raises(InterruptedError):
        c.settle(out, args, plan)
    assert not (out / "audit.json").exists()
    monkeypatch.setattr(c, "read_trades", real)
    c.lock_day(out, args, raw, fixture.CODES, plan)
    c.settle(out, args, plan)
    assert (out / "frozen.json").read_bytes() == saved
    plan["00/absolute_bp"]["R/head"] = []
    with pytest.raises(ValueError, match="排名漂移"):
        c.settle(out, args, plan)
