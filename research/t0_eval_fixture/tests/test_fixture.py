import json
from dataclasses import replace

import numpy as np
import pytest

from research.t0_eval_fixture.execution import (
    OPEN_AM, CLOSE_AM, OPEN_PM, CLOSE_PM, SECOND, Quote, arrival, f5, c_book, execution_curve, besm,
)
from research.t0_eval_fixture.transform import Recipe, basis, recover, member_groups, order_consensus
from research.t0_eval_fixture.gates import (
    Panel, gate, hac, injected_signal, injection_test, run, folds, predict, KS,
)

D = "2024-06-03"
E = "2024-06-04"


def q(t, *, day=D, bid=9., ask=11., last=10., lag=0, halted=False):
    return Quote(day, t, t+lag, bid, ask, 100, 100, last, halted)


def test_prefix_and_late_event():
    a, b = q(OPEN_AM), q(OPEN_AM+SECOND, bid=11., ask=13., lag=2*SECOND)
    future = q(OPEN_AM+4*SECOND, bid=100, ask=110)
    assert arrival([a, b, future], D, OPEN_AM, 2*SECOND).mid() == 10
    assert arrival([a, b], D, OPEN_AM, 3*SECOND).mid() == 12
    assert arrival([a, b, replace(future, bid=1)], D, OPEN_AM, 3*SECOND) == b
    assert arrival([a], D, OPEN_PM, 0) is None
    assert replace(a, ask_qty=0).mid() is None
    with pytest.raises(ValueError):
        arrival([a, a], D, OPEN_AM, 0)
    with pytest.raises(ValueError):
        q(OPEN_AM, day="2025-10-01")


def test_f5_split_pause_lunch_overnight():
    a = CLOSE_AM-30*SECOND
    frames = [q(a-SECOND, bid=0), q(a, bid=8), q(a+15*SECOND, bid=10),
              q(CLOSE_AM, bid=100), q(OPEN_PM, halted=True),
              q(CLOSE_PM-30*SECOND, bid=8), q(CLOSE_PM, bid=100),
              q(OPEN_AM, day=E, bid=7)]
    pos = f5(frames, "long", 10, D, a-SECOND, through=E)
    assert [x.price for x in pos.sales] == [9, 8, 7]
    assert [x.fraction for x in pos.sales] == [.5, .25, .25]
    assert pos.planned_return() == pytest.approx(-.175)
    prefix = f5(frames, "long", 10, D, a-SECOND, through=D)
    assert prefix.sales == pos.sales[:2] and prefix.remaining == .25 and prefix.terminal == "marked"
    assert np.isfinite(prefix.planned_return())


def test_f5_sell_side_and_missing():
    tape = [q(OPEN_AM, ask=0, last=11), q(OPEN_AM+SECOND, ask=12),
            q(OPEN_AM+31*SECOND, ask=0), q(OPEN_AM+65*SECOND, ask=14)]
    pos = f5(tape, "short", 10, D, OPEN_AM, through=D)
    assert [x.price for x in pos.sales] == [12, 14]
    assert pos.planned_return() == pytest.approx(5/12+5/14-1)
    assert f5([], "long", 10, D, OPEN_AM, through=D, delisted=True).planned_return() == -1
    assert f5(tape[:1], "short", 10, D, OPEN_AM, through=D).planned_return() == pytest.approx(10/11-1)
    with pytest.raises(ValueError):
        f5([], "long", 10, D, OPEN_AM, through=D)


def test_price_and_curve():
    sweep = c_book(2300, 10., [(11., 100), (12., 400)], buy=True)
    assert sweep["vwap"] == 11.5 and sweep["complete"]
    assert c_book(1900, 10., [(9., 100)], buy=False)["missing"] == 1000
    assert c_book(1900, 10., [(9., 100)]+[(0.,0)]*9, buy=False)["missing"] == 1000
    assert c_book(1900, 10., [], buy=True)["cost_bp"] is None
    assert besm(16.8, 5., 5.) == pytest.approx(1.)
    with pytest.raises(ValueError):
        c_book(500, 10., [(11., 50), (10., 20)], buy=True)
    a = [(0, 1e6, 1e5), (10, 1e6, 1e5), (30, 1e6, 1e5)]
    b = [(t, v*1.1, n) for t, v, n in a]
    curve = execution_curve(300000, a, b, side="long", board="main", st=False)
    assert [r["seconds"] for r in curve] == [10, 30, 60, 180, 300]
    assert not curve[0]["allowed30"] and not curve[1]["allowed15"] and curve[2]["allowed15"]
    assert curve[2]["net_bp"] == pytest.approx(993.2)
    assert execution_curve(100, [], b, side="short", board="main", st=False)[0]["net_bp"] is None


@pytest.mark.parametrize("qty,board,st,expected", [(100000, "main", True, False),
    (300000, "main", False, False), (100000, "star", False, True), (100001, "star", False, False)])
def test_budget(qty, board, st, expected):
    trades = [(0, 1e8, 1e7)]
    assert execution_curve(qty*10, trades, trades, side="short", board=board, st=st)[0]["allowed15"] == expected


@pytest.mark.parametrize("size", [2, 3, 4, 12, 24, 48])
def test_basis(size):
    b = basis(size)
    np.testing.assert_allclose(b.T@b, np.eye(size), atol=1e-13)
    assert np.linalg.matrix_rank(b) == size
    assert np.allclose(b[:, 0], 1/np.sqrt(size))
    assert np.arange(size)@b[:, 1] == pytest.approx((size-1)/np.sqrt(2))


def raw_matrix(recipe, n):
    rng = np.random.default_rng(39)
    x = rng.random((n, len(recipe.raw)))
    x[:, recipe.products] = rng.normal(size=(n, 6, 1))*x[:, None, recipe.f[54]]
    return x


@pytest.mark.parametrize("exchange,width,members", [("XSHE",344,63), ("XSHG",340,57)])
def test_manifests_and_consensus(exchange, width, members):
    r = Recipe(exchange)
    x = raw_matrix(r, 17)
    x[1, r.groups[0][1][0]] = np.nan
    x[2, r.f[54]] = 0
    x[2, r.products] = 0
    x[3, r.products[0, 0]] = np.nan
    z, audit = r.encode(x)
    assert audit["unidentified"] == 6 and audit["max_abs_error"] < 1e-14
    assert z.shape == (17, width-6) and len(set(r.names)) == width-6
    np.testing.assert_allclose(x, r.decode(z, np.isnan(x)), atol=1e-14, equal_nan=True)
    groups = member_groups(exchange)
    data = {m: np.zeros(2) for group in groups.values() for m in group}
    assert len(data) == members
    first, second = list(groups.values())[:2]
    data[first[0]][0] = 1
    data[second[0]][1] = 1
    evidence = order_consensus(data, exchange)
    assert evidence.union.mean() == 1
    assert max(v.mean() for v in data.values()) == .5
    assert evidence.family_values.shape == (2, 4)
    assert r.document(list(range(width-6)))["path"]["64"]["discarded"]


def test_recover_tiny_and_invalid():
    a = np.array([[0., 1e-30], [.6, .4]])
    z = np.arange(12.).reshape(2, 6)
    p = a[:, None, :]*z[..., None]
    np.testing.assert_allclose(recover(a, p)[0], z)
    p[1, 2, 1] += .1
    with pytest.raises(ValueError):
        recover(a, p)


def test_gate_negative_controls():
    days = [f"2024-{m:02d}-{d:02d}" for m in range(7, 11) for d in range(1, 11)]
    x = np.ones((40, 2, 4))
    x[:, :, 3] += np.arange(40)[:, None]
    null = np.zeros(40)
    assert gate(days, x, x, x, null, null)["passed"]
    assert not gate(days, x, x*.98, x*.98, null, null)["passed"]
    neg = x.copy()
    neg[:, 1, 2] = -0.2
    assert gate(days, neg, neg, neg, null, null)["passed"]
    worse_neg = neg.copy()
    worse_neg[:, 1, 2] = -0.21
    assert not gate(days, neg, worse_neg, worse_neg, null, null)["passed"]
    y = x.copy()
    y[:10, 1, 3] += 2
    assert not gate(days, x, x, y, null, null)["residual_net_bp"]["worst_2024-07"]["pass"]
    assert not gate(days, x, x, x, null+1, null)["passed"]
    assert hac(null)["t"] == 0 and hac(null+1)["t"] is None
    with pytest.raises(ValueError):
        hac([1, np.nan, 2])


def test_signal():
    rng = np.random.default_rng(1)
    x = rng.normal(size=(100, 13))
    x[:, 3] = x[:, 0]
    y = rng.normal(size=100)
    s, err, ic = injected_signal(x, y, 7)
    assert err < 1e-10 and ic == pytest.approx(.015)
    np.testing.assert_allclose(x.T@s, 0., atol=1e-10)
    with pytest.raises(ValueError):
        injected_signal(x, x[:, 0], 7)


PARAMS = dict(objective="regression", num_threads=1, seed=33, num_leaves=4, verbosity=-1,
              deterministic=True, force_col_wise=True, min_data_in_leaf=5)


def sample(r, n=400):
    days = np.array([f"2024-{m:02d}-{d:02d}" for m in (4, 5, 6, 7, 8, 9) for d in (3, 4, 5)])
    dates = np.repeat(days, n)
    x = raw_matrix(r, len(dates))
    y = (x[:, 0]-.5)*100 + np.random.default_rng(5).normal(size=len(x))
    return Panel(dates, dates.copy(), x, np.column_stack((y, -y)), np.ones((len(x), 2)), x[:, 2])


def test_oof_grid_and_poison():
    r = Recipe("XSHE")
    p = sample(r)
    p.maturity[0] = "2024-07-03"
    assert 0 not in p.rows("2024-07-03")
    result, mapping = run(p, r, params=PARAMS, rounds=2)
    assert result["oof_days"] == 9 and list(map(int, result["grid"])) == list(KS)
    assert len(mapping["path"]["64"]["kept"]) == 64
    json.dumps(result, allow_nan=False)
    blocks = folds(p.dates)
    before = predict(p, p.raw, [0], blocks, PARAMS, 3, dropped=[1])
    p.y[0] = -1e7
    p.y[p.dates >= "2024-07-03"] = 1e7
    after = predict(p, p.raw, [0], blocks, PARAMS, 3, dropped=[1])
    for i in (0, 1):
        ix = p.dates == "2024-07-03"
        np.testing.assert_array_equal(before[i][ix], after[i][ix])


def test_paired_injection():
    r = Recipe("XSHG")
    p = sample(r, 65)
    x = p.raw[:, :4]
    p.raw = x
    blocks = folds(p.dates)
    base = predict(p, x, None, blocks, PARAMS, 2)[0]
    small = predict(p, x, [0, 2], blocks, PARAMS, 2)[0]
    result = injection_test(p, x, [0, 2], base, small, blocks, PARAMS, 2)
    assert abs(result["max_ic"]-.015) < 1e-8 and result["max_orth_error"] < 1e-8
    assert np.isfinite(result["recovery_gain"])
