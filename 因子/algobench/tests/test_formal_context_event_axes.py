from __future__ import annotations

import math
import numpy as np
import pandas as pd
import pytest

from algobench.formal_contexts import _build_event_axis, _event_trade_signs, _quote_age_seconds
from algobench.algorithm_purpose_factors import _cancel_price_association


@pytest.mark.parametrize("size", [0, 1, 2, 3000])
def test_quote_age_matches_scalar_timestamp_and_nonfinite_rules(size):
    rng = np.random.default_rng(802)
    values = rng.choice([0., -0., 100., 101., np.nan, np.inf, -np.inf], size=size)
    times = rng.integers(np.iinfo(np.int64).min, np.iinfo(np.int64).max, size=size, dtype=np.int64)
    expected = np.zeros(size)
    last = 0
    with np.errstate(over="ignore"):
        for i in range(1, size):
            if not (math.isfinite(float(values[i])) and math.isfinite(float(values[i-1])) and values[i] == values[i-1]):
                last = i
            expected[i] = max(float(times[i] - times[last]) / 1e9, 0.)
    values.flags.writeable = times.flags.writeable = False
    actual = _quote_age_seconds(values, times)
    np.testing.assert_array_equal(actual.view(np.uint64), expected.view(np.uint64))


def _events():
    return pd.DataFrame(dict(event_pos=[0, 1, 2, 2, 3, 4], seq=[10, 11, 13, 12, 14, 15],
        ts=pd.to_datetime(["2026-01-13 09:30:00"] * 4 + ["2026-01-13 09:30:00.100", "2026-01-13 09:30:00.250"], format="mixed"),
        event_leg=["order", "trade_buy", "cancel", "cancel", "trade_sell", "order"],
        action_side=["B", " s ", "B", "B", "S", "B"], price_tick=[100., 101., 99., 100., 102., 102.],
        spread_ticks_pre=2., microprice_tick_pre=[100., 100.5, 999., 101., 102., 103.],
        action_order_id=[1, 2, 2**54+3, 2**54+3, 5, 6],
        best_bid_tick_pre=[100., 100., 100., 100., 101., 101.], best_ask_tick_pre=102.,
        best_bid_qty_pre=100., best_ask_qty_pre=200.,
        trade_direction=[0., 0., 0., 0., -1., 0.], last_trade_direction_pre=[0., 0., 0., 1., -1., 0.],
        unrelated_book=[[1., 2., 3.]] * 6))


def test_event_axis_retains_stable_first_event_and_shared_trade_arrays():
    events = _events().iloc[[5, 2, 0, 4, 1, 3]].copy()
    before = events.copy(deep=True)
    impacts = pd.DataFrame(dict(shock_event_pos=[2., 2., np.nan, 4.], volatility_jump_strength=[.2, .7, 1., -.1]))
    axis = _build_event_axis(events, impacts)
    expected = events.sort_values(["event_pos", "seq"], kind="mergesort").drop_duplicates("event_pos", keep="first").reset_index(drop=True)
    pd.testing.assert_frame_equal(axis.frame, expected.loc[:, axis.frame.columns])
    np.testing.assert_array_equal(axis.trade_mask, expected.event_leg.str.startswith("trade").to_numpy())
    np.testing.assert_array_equal(axis.trade_sign, _event_trade_signs(expected))
    np.testing.assert_array_equal(axis.trade_prefix, np.r_[0., np.cumsum(axis.trade_sign)])
    np.testing.assert_array_equal(axis.jump_strength, [0., 0., .7, 0., 0.])
    assert not axis.trade_mask.flags.writeable and not axis.trade_sign.flags.writeable
    assert "unrelated_book" not in axis.frame
    pd.testing.assert_frame_equal(events, before)


def test_cancel_association_retains_large_order_ids_and_last_exact_anchor():
    events = _events()
    # 两个实际事件共享订单/序号时，定位采用最后一个事件；同一 event_pos 先按 seq 去重。
    extra = events.iloc[[3]].copy()
    extra["event_pos"] = 3
    extra["microprice_tick_pre"] = 102.
    events = pd.concat([events.loc[events.event_pos != 3], extra], ignore_index=True)
    lifecycle = pd.DataFrame(dict(order_id=[2**54+3, 2**54+4, 2**54+3],
        first_cancel_seq=[12., 12., np.nan], first_cancel_ts=pd.to_datetime(["2026-01-13 09:30:00"] * 3)))
    before = events.copy(deep=True)
    actual, coverage, truncated = _cancel_price_association(lifecycle, events, tick_size=1.)
    expected = np.array([math.tanh((103. - 102.) / 2.), 0., 0.])
    np.testing.assert_array_equal(actual.view(np.uint64), expected.view(np.uint64))
    np.testing.assert_array_equal(coverage, [True, False, False])
    assert not truncated.any()
    pd.testing.assert_frame_equal(events, before)
