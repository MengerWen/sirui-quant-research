import numpy as np
import pandas as pd

from algobench.formal_window_states_v2 import build_window_states_v2


def full_path(values=None):
    price = np.full(300, 100.) if values is None else np.asarray(values)
    return pd.DataFrame({
        "ts": pd.date_range("2026-04-22 09:30", periods=300, freq="s"),
        "event_pos": np.arange(300), "seq": np.arange(300),
        "best_bid_tick_pre": price, "best_ask_tick_pre": price + 2.,
        "best_bid_qty_pre": 100., "best_ask_qty_pre": 100.,
        "bid_depth_topn_pre": 1000., "ask_depth_topn_pre": 1000.,
        "event_leg": "trade_bid", "price_tick": price,
        "trade_direction": 1., "action_side": "B",
    })


def calculate(frame):
    return build_window_states_v2(frame, lambda_rv=.1, bid_depth_scale=1000., ask_depth_scale=1000., raw_units_per_tick=1.)


def test_flat_observed_day_has_zero_path_states_and_unavailable_kurtosis():
    result = calculate(full_path())
    assert len(result.ids) == 12 and not any(x.startswith("z01") for x in result.ids)
    for name in result.ids:
        if name.startswith(("z03", "z04", "z05", "z08", "z09", "z10")):
            assert result[name] == 0 and result.coverage[result.ids.index(name)]
    assert not result.coverage[result.ids.index("z02_return_excess_kurtosis")]


def test_upward_path_has_runup_and_zero_drawdown():
    result = calculate(full_path(100. + np.arange(300)))
    assert result["z05_max_drawdown_strength"] == 0
    np.testing.assert_allclose(result["z05b_max_runup_strength"], 299. / 301.)
    assert result["z04_contiguous_path_efficiency"] > .999999


def test_thin_tailed_changes_preserve_negative_kurtosis():
    values = 100 + np.cumsum(np.tile([-1., 1.], 150))
    result = calculate(full_path(values))
    assert result["z02_return_excess_kurtosis"] < 0


def test_short_quote_history_does_not_publish_full_day_states():
    result = calculate(full_path().iloc[:20])
    assert not result.coverage[result.ids.index("z08_spread_normalized_realized_volatility")]
    assert not result.coverage[result.ids.index("z11_time_weighted_spread_wide")]


def test_spread_and_thinness_are_time_weighted_and_quantity_independent():
    result = calculate(full_path())
    assert result["z11_time_weighted_spread_wide"] == .5
    assert result["z12_time_weighted_two_sided_depth_thinness"] == .5
    assert result.telemetry["time_weighted_spread_ticks"] == 2.
    assert result.telemetry["time_weighted_two_sided_topn_depth_shares"] == 2000.


def test_trade_impact_excludes_nontrade_quote_changes():
    frame = full_path(100. + np.arange(300))
    frame.loc[::2, "event_leg"] = "cancel"
    result = calculate(frame)
    np.testing.assert_allclose(result["z10_trade_count_impact_illiquidity"], 1./3.)
