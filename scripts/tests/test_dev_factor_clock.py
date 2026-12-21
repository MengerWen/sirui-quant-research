"""日内因子输入边界与时间顺序。"""
import numpy as np
from scipy.stats import rankdata

from scripts.dev_factor_clock import CLOCK, clock_grid, signals
from scripts.dev_factor_width import breadth, past_rank, rank_parts, settle, scores, valid_quote
from scripts.dev_factor_noon import decompose, tails


def test_trading_minutes_and_positive_holding_periods():
    t, known, entry, end = clock_grid()
    np.testing.assert_array_less(CLOCK[known], t)
    np.testing.assert_array_equal(CLOCK[entry], t + 1)
    assert CLOCK[known[t == 780]].item() == 690
    assert CLOCK[end[0, t == 689]].item() == 783
    assert (end >= 0).sum() == 684
    for e in end:
        assert ((e == -1) | ((e > entry) & (CLOCK[e] <= 897))).all()


def test_future_mutation_and_lookahead_control():
    t, known, _, _ = clock_grid()
    p = np.arange(240.)[:, None] + 10
    for minute in (572, 575, 780, 815):
        idx = known[t <= minute]
        poison = p.copy()
        poison[CLOCK >= minute] *= 2
        before, after = [signals(p[0], p[0], v, idx) for v in (p, poison)]
        for x, y in zip(before, after):
            np.testing.assert_array_equal(x, y)
        assert (p[idx[-1]+1:] != poison[idx[-1]+1:]).any()
        np.testing.assert_allclose(before[0] * before[1], before[2])


def test_shared_rank_excludes_tied_centre():
    x = np.array([1, 1, 1, 3, 4, 5, 6, 7, 8, 9])
    low, high = tails(x, np.ones(10, bool))
    assert not low.any()
    np.testing.assert_array_equal(high, rankdata(x) >= 9.5)


def test_noon_locked_repurchase_retains_the_original_slot():
    px = np.full((240, 60), 10.)
    px[CLOCK == 690] = np.arange(60) * .01 + 10
    px[CLOCK == 796, -1] = 11.
    op = np.full(60, 10.)
    row = decompose("2025-01-02", op, px, op, np.arange(60.), np.arange(60.),
                    op+1, op-1)[0]
    assert row["sell_count"] == 6 and row["unresolved"] == 1
    np.testing.assert_allclose(row["one_tick_bp"], -1000/6 - 6.8 - 10.)


def test_delayed_sale_and_terminal_mark_do_not_enter_immature_folds():
    nan = np.nan
    entry = np.array([[10., nan, 10., 10.], [nan]*4])
    exit_bid = np.array([[nan, 10., 11., nan], [nan]*4])
    next_bid = np.array([[12.]*4, [9., 9., nan, nan]])
    y, mature = settle(entry, exit_bid, next_bid, np.full_like(entry, 8.))
    np.testing.assert_allclose(y[0], [-1006.8, 0, 993.2, -2006.8])
    np.testing.assert_array_equal(mature[0], [1, 0, 0, 2])


def test_quote_support_and_cross_section_independence():
    import pandas as pd
    q = pd.DataFrame({"quote_0935_" + k: v for k, v in dict(
        window_seconds=[60]*3, uncovered_seconds=[0]*3, both_missing_seconds=[0]*3,
        no_ask_seconds=[0, 60, 0], ask_qty_mean=[1, 1, 0], ask_mean=[10.]*3).items()})
    np.testing.assert_allclose(valid_quote(q, "0935", "ask"), [10., np.nan, np.nan])
    v = np.arange(1., 41.).reshape(2, 20)
    m, x = scores(v, v/100, v/100, v)
    assert m.sum() == 32
    v[1] *= 100
    np.testing.assert_allclose(x[0], scores(v, v/100, v/100, v)[1][0])


def test_history_only_uses_previous_twenty_dates():
    s = np.tile([3., 2., 1.], (22, 1))
    s[0] = s[20] = s[0, ::-1].copy()
    now, prior = past_rank(s)
    assert np.isnan(prior[:10]).all()
    np.testing.assert_allclose(prior[20], now[:20].mean(axis=0))
    np.testing.assert_allclose(prior[21], now[1:21].mean(axis=0))
    s[20:] = 0
    np.testing.assert_allclose(past_rank(s)[1][:21], prior[:21])


def test_rank_components_and_common_history():
    x = np.tile([[.1, .5, .9], [.3, .7, np.nan]], (40, 1))
    x[-2, 2] = np.nan
    x[-2, :2] = [.3, .7]
    corr = breadth(np.stack((x, 1-x)), x)
    np.testing.assert_allclose(corr, [[1, 1, np.nan], [-1, -1, np.nan]])
    np.testing.assert_allclose(sum(rank_parts(x, 1-x)), -1)
