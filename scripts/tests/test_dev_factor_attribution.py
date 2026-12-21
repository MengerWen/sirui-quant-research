"""Cross-sectional matching and execution boundary tests."""
import numpy as np
import pandas as pd

from scripts.dev_factor_attribution import components, conditional, groups, lagged, within
from scripts.dev_factor_exit import choose, evaluate, observed_bid, screen


def test_cash_zero_incomplete_and_carry_stay_in_original_denominator():
    nan = np.nan
    ask0 = np.array([10., 10., 10., nan])
    bid0 = np.array([9., 9., 9., 9.])
    ask1 = np.array([12., nan, 12., 12.])
    bid1 = np.array([11., 11., nan, 11.])
    y = np.array([993.2, 993.2, -1006.8, 0])
    valid, data = components(ask0, bid0, ask1, bid1, y)
    np.testing.assert_array_equal(valid, [True, False, False, False])
    np.testing.assert_allclose(data["delayed"], [0, 0, -1000, 0])
    np.testing.assert_allclose(data["single"], [0, 1000, 0, 0])
    np.testing.assert_allclose(data["price"][0], 1e4*(11.5/9.5-1))
    np.testing.assert_allclose(sum(v.mean() for v in data.values()), y.mean())


def test_conditioning_uses_only_past_and_centers_within_bucket():
    x = np.arange(72.).reshape(24, 3)
    a = lagged(x)
    x[20:] = -1
    np.testing.assert_allclose(a[:21], lagged(x)[:21])
    np.testing.assert_allclose(a[20], x[:20].mean(axis=0))
    assert np.isnan(a[:10]).all()
    g = groups(x[:, 0], x[:, 1])
    np.testing.assert_allclose(np.bincount(g, weights=within(x[:, 0], g)), 0., atol=1e-12)
    y = np.arange(20.)
    np.testing.assert_allclose(conditional(y, y), np.tile([.25, .75], 10))


def test_pre_entry_screen_has_no_quote_or_outcome_input():
    price = np.array([10., 9., np.nan, 9.00000001, 9.01, 10.])
    vol = np.array([1., 3., 4., 2., 4., 0.])
    good = screen(price, vol, np.array([np.nan]+[9.]*5))
    np.testing.assert_array_equal(good, [False]*4+[True, False])
    np.testing.assert_array_equal(choose(np.arange(6), 2, good, True), [4])
    assert choose(np.arange(6), 2, good, False).size == 0


def test_partial_window_unwinds_only_imputed_quote_seconds():
    avg = np.array([9.75, 9., 10.])
    bid = observed_bid(avg, np.full(3, 9.), np.full(3, 1800.), np.array([450., 1800., 0.]))
    np.testing.assert_allclose(bid, [10., np.nan, 10.])


def test_repurchase_only_after_exit_window_and_daily_budget():
    days = pd.Index(["2024-10-08", "2024-10-09", "2024-10-10"])
    score = np.tile(np.arange(20.), (3, 1))
    buy = np.ones_like(score)
    y = score.copy()
    maturity = np.broadcast_to(np.arange(3)[:, None], score.shape).copy()
    maturity[0, -1] = 1
    df = pd.DataFrame(evaluate(days, score, buy > 0, buy, y, maturity, [], "current"))
    np.testing.assert_array_equal(df[df.arm == "busy"].net, [19, 0, 19])
    np.testing.assert_array_equal(df[df.arm == "refill"].net, [19, 18, 19])
    np.testing.assert_array_equal(df[df.arm == "refill"].unique_new, [1, 1, 0])
    assert (df.budget == 1).all()
