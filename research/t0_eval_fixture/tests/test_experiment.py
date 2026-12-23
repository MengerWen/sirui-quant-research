import json
import numpy as np
import pandas as pd
import pytest

from research.t0_eval_fixture.__main__ import admit, seal, write, check_guard, StorageOnly, measure
from research.t0_eval_fixture.experiment import label_reference, assemble, settle_quote_windows
from research.t0_eval_fixture.execution import OPEN_AM, SECOND, Quote
from research.t0_eval_fixture.gates import gate
from research.t0_eval_fixture.inputs import PILOT
from research.t0_eval_fixture.transform import Recipe


D = "2024-06-03"


def test_real_clock_and_delayed_label():
    def observation(s, bid, ask):
        t = OPEN_AM+s*SECOND
        return Quote(D, t, t, bid, ask, 1., 1., 10.)
    tape = [observation(0, 9.9, 10.1), observation(60, 0, 9.), observation(80, 8.9, 9.)]
    label = label_reference(tape, D, OPEN_AM, 0, OPEN_AM+60*SECOND, D)
    assert label["buy"]["delayed"] and not label["sell"]["delayed"]
    assert label["buy"]["gross_bp"] == pytest.approx(-1100)
    assert label["sell"]["gross_bp"] == pytest.approx((10/9-1)*1e4)
    with pytest.raises(ValueError):
        label_reference(tape[1:], D, OPEN_AM, 0, OPEN_AM+60*SECOND, D)


def test_full_pool_before_filtering():
    recipe = Recipe("XSHG")
    x = pd.DataFrame(np.ones((2,340)), columns=recipe.raw).assign(code=["A","B"], date=D)
    labels = pd.DataFrame(dict(date=[D,D], code=["B","A"], eligible=[True,False], gross_buy_bp=[2,0],
        gross_sell_bp=[-2,0], spread_buy_bp=[1.,1.], spread_sell_bp=[1.,1.],
        maturity=[D,D], lag_amount=[1.,2.], f5_buy=[True,False], f5_sell=[False,False]))
    z, y, diag = assemble(D, x, labels, recipe)
    assert z.shape == (1,340) and diag["f5_buy"] == 1 and y.gross_buy_bp.iloc[0] == 2
    with pytest.raises(ValueError):
        assemble(D, x, labels.iloc[:1], recipe)
    with pytest.raises(ValueError):
        assemble(D, x, labels.assign(gross_buy_bp=np.nan), recipe)
    with pytest.raises(ValueError):
        assemble(D, x, labels.assign(maturity="2025-10-01"), recipe)


def test_discarded_dependencies():
    r = Recipe("XSHE")
    all_ids = list(range(len(r.names)))
    assert r.discarded(all_ids) == []
    all_ids.remove(r.keep.index(r.f[56][0]))
    assert set(r.discarded(all_ids)) == {r.f[55][0], r.f[56][0]}
    assert not set(r.f[54]).intersection(r.discarded(r.fixed))


def test_signed_speed_gate(monkeypatch):
    identity = {"commit":"first"}
    pilot = dict(stage="pilot", identity=identity, dates=list(PILOT), same_results=True, reference_verified=True,
                 database_queries=0, passed=True, workers=4, projected_seconds=600.)
    admit(pilot, identity)
    for changed in (dict(identity={"commit":"second"}), dict(projected_seconds=600.1),
                    dict(database_queries=1), dict(same_results=False), dict(reference_verified=False),
                    dict(dates=list(PILOT[1:]))):
        with pytest.raises(ValueError):
            admit({**pilot, **changed}, identity)
    monkeypatch.delenv("SIRUI_TRADING_EVENT_LOGS", raising=False)
    with pytest.raises(RuntimeError):
        check_guard()


def test_no_overwrite(tmp_path):
    write(tmp_path, "summary.json", {"days":3})
    seal(tmp_path, ["summary.json"])
    assert json.loads((tmp_path/"summary.json").read_text())["days"] == 3
    with pytest.raises(FileExistsError):
        write(tmp_path, "summary.json", {"days":425})
    with pytest.raises(ValueError):
        write(tmp_path, "bad.json", {"ic": float("nan")})


def test_residual_sell_only_blocks():
    days = [f"2024-{m:02d}-{d:02d}" for m in [7,8,9] for d in range(1,11)]
    x = np.ones((30,2,4))
    null = np.zeros(30)
    sliced = dict(middle80=null, buy=null, sell=np.linspace(.01,.02,30))
    result = gate(days, x, x, x, null, null, sliced_ic=sliced)
    assert result["residual_ic"]["sell"]["t"] > 1.5 and not result["passed"]


def test_storage_only():
    audit = StorageOnly("http://127.0.0.1:9900")
    audit("socket.connect", (None, ("127.0.0.1", 9900)))
    with pytest.raises(PermissionError):
        audit("socket.connect", (None, ("127.0.0.1", 9901)))
    assert audit.blocked == 1


def test_pilot_requires_same_kernel_outputs():
    class SyntheticDays:
        def one(self, day, kernel):
            cube = np.ones((9, 240, 10))
            if kernel == "bad":
                cube[1, 2, 3] += 1
            return ({"sse/main/500":cube}, {"500/1":(2, np.ones((88,4), int))},
                    {"sse":dict(st_known=2, st=1, valid_days=2, eligible=2, traded=480, valid_minutes=480)})
    out, status = measure(SyntheticDays(), "ok", 0)
    assert status["reference_verified"] and status["same_results"] and out["days"] == 3
    with pytest.raises(AssertionError):
        measure(SyntheticDays(), "bad", 0)


def test_settle_quote_windows_f5_and_open_mark():
    days = ("2024-06-03", "2024-06-04")
    codes = ["000001", "000002"]
    bid_px = np.full((2, 2, 4), 9.9)
    ask_px = np.full((2, 2, 4), 10.1)
    bid_ok = np.ones((2, 2, 4), dtype=bool)
    ask_ok = np.ones((2, 2, 4), dtype=bool)
    # 000001 在首日 morning/close 跌停无买盘，次日 entry 开板可卖
    bid_ok[0, 0, 2] = False
    bid_ok[0, 0, 3] = False
    bid_px[1, 0, 0], ask_px[1, 0, 0] = 8.9, 9.1
    # 000002 在首日 morning 起涨停锁死至样本末，标为 open 并按复权收盘估值
    ask_ok[0, 1, 2:] = False
    ask_ok[1, 1, :] = False
    adj = np.ones((2, 2))
    econ_close = np.array([[10.0, 11.0], [9.0, 12.1]])
    lag = np.array([[1e7, 2e7], [1.5e7, 2.5e7]])
    frames = settle_quote_windows(days, codes, bid_px, ask_px, bid_ok, ask_ok, adj, econ_close, lag)
    f0 = frames["2024-06-03"].set_index("code")
    assert f0.loc["000001", "f5_buy"] and not f0.loc["000001", "f5_sell"]
    assert f0.loc["000001", "maturity"] == "2024-06-04"
    assert f0.loc["000001", "gross_buy_bp"] == pytest.approx((9.0/10.0 - 1)*1e4)
    assert not f0.loc["000002", "f5_buy"] and f0.loc["000002", "f5_sell"]
    assert f0.loc["000002", "maturity"] == "open"
    assert f0.loc["000002", "gross_sell_bp"] == pytest.approx((10.0/12.1 - 1)*1e4)


def test_assemble_rejects_sparse_eligibility_on_large_pool():
    recipe = Recipe("XSHE")
    codes = [f"{i:06d}" for i in range(1, 121)]
    x = pd.DataFrame(np.ones((120, 344)), columns=recipe.raw).assign(code=codes, date=D)
    elig = [i < 10 for i in range(120)]
    labels = pd.DataFrame(dict(
        date=[D]*120, code=codes, eligible=elig,
        gross_buy_bp=[1.0]*120, gross_sell_bp=[-1.0]*120,
        spread_buy_bp=[1.0]*120, spread_sell_bp=[1.0]*120,
        maturity=[D]*120, lag_amount=[1e7]*120,
        f5_buy=[False]*120, f5_sell=[False]*120,
    ))
    with pytest.raises(ValueError, match="有效入选股票比例异常偏低"):
        assemble(D, x, labels, recipe)
