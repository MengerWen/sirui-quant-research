import math

import pandas as pd
import pytest

from algobench.cancel_phase_panel import WINDOW
from algobench.formal_sse_order_ledger_native import order_ledger_build
from algobench.public_aggressiveness import (
    ATOM_COLUMNS, aggregate_public_aggressiveness, public_aggressiveness_orders,
)
from algobench.sse_reconstruction import reconstruct_sse_orders
from test_sse_reconstruction import event


@pytest.mark.parametrize("sign", [1, -1])
def test_native_sweep_counts_distinct_prices_fifo_legs_and_pretrade_depth(sign):
    if order_ledger_build() is None:
        pytest.skip("requires the native SSE order ledger build")
    rows = [
        event(1, "order", "09:29:58", order_id=1, side="S", qty=40, price_tick=100000),
        event(2, "order", "09:29:58", order_id=2, side="S", qty=60, price_tick=100000),
        event(3, "order", "09:29:58", order_id=3, side="S", qty=200, price_tick=100100),
        event(4, "trade", bid_id=10, ask_id=1, side="B", qty=40, price_tick=100000),
        event(5, "trade", bid_id=10, ask_id=2, side="B", qty=60, price_tick=100000),
        event(6, "trade", bid_id=10, ask_id=3, side="B", qty=50, price_tick=100100),
        event(7, "trade", "09:34:59", bid_id=11, ask_id=3, side="B", qty=100, price_tick=100100),
        event(8, "trade", "09:35:00", bid_id=11, ask_id=3, side="B", qty=50, price_tick=100100),
    ]
    if sign == -1:
        for row in rows:
            row["side"] = {"B": "S", "S": "B"}[row["side"]]
            row["bid_id"], row["ask_id"] = row["ask_id"], row["bid_id"]
            row["price_tick"] = 200000 - row["price_tick"]
    source = pd.DataFrame(rows)
    replay = reconstruct_sse_orders(source, window_spec=WINDOW, capture_book_state=False,
                                    materialize_orders=False, capture_public_aggressiveness=True)
    default = reconstruct_sse_orders(source, window_spec=WINDOW, capture_book_state=False,
                                     materialize_orders=False)
    for captured, expected in zip(replay._numeric_order_projection, default._numeric_order_projection):
        assert (captured == expected).all()
    orders = public_aggressiveness_orders(replay)
    assert orders.order_id.tolist() == [10, 11]
    assert orders.side.tolist() == [sign, sign]
    assert tuple(orders.iloc[0].loc[list(ATOM_COLUMNS)]) == (
        2, 100, 200, 3, 100000, 100000 + sign * 100, 150, 1)
    assert tuple(orders.iloc[1].loc[list(ATOM_COLUMNS)]) == (
        1, 150, 0, 1, 100000 + sign * 100, 100000 + sign * 100, 100, 0)


def test_cross_market_reduction_uses_per_metric_denominators_and_tail_threshold():
    orders = pd.DataFrame([
        (1, 2, 100, 200, 3, 100000, 100100, 150, 1),
        (1, 1, 0, 0, 1, 100100, 100100, 50, 0),
        (-1, 1, 100, 0, 1, 100100, 100100, 100, 1),
    ], columns=("side", *ATOM_COLUMNS))
    score = aggregate_public_aggressiveness(orders, tick_size=100, high_legs=3)
    assert score["sweep_levels_mean_buy"] == 1.5
    assert score["sweep_levels_ge2_share_buy"] == 0.5
    assert score["sweep_levels_max_buy"] == 2
    assert score["trade_legs_mean_buy"] == 2
    assert score["trade_legs_high_share_buy"] == 0.5
    assert score["leg_price_dispersion_ticks_mean_buy"] == 0.5
    assert score["leg_price_dispersion_bps_mean_buy"] == 5
    assert score["depth_consumption_l1_mean_buy"] == 1.5
    assert score["depth_consumption_l1_l2_mean_buy"] == 0.5
    assert score["depth_consumption_l1_orders_buy"] == 1
    assert score["unclosed_orders_buy"] == 1
    assert score["depth_consumption_l1_mean_sell"] == 1
    assert math.isnan(score["depth_consumption_l1_l2_mean_sell"])
    assert score["depth_consumption_l1_l2_orders_sell"] == 0
    with pytest.raises(ValueError, match="tick_size"):
        aggregate_public_aggressiveness(orders, tick_size=0, high_legs=3)
    with pytest.raises(ValueError, match="high_legs"):
        aggregate_public_aggressiveness(orders, tick_size=100, high_legs=0)
