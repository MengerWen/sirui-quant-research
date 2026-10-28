from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.formal_contexts import (
    ORDER_CONTEXT_IDS,
    build_order_context_matrix,
)


DAY = "2026-04-01"


def test_event_axis_uses_the_maximum_finite_positive_jump_at_each_integer_position():
    from algobench.formal_contexts import _build_event_axis

    impacts = pd.DataFrame({
        'shock_event_pos': [0, 0.9, -0.9, 1.9, 2, 2, 3, 3, 39, 40,
            np.nan, np.inf, -np.inf, 1.e30, -1.e30, 2. ** 63, -(2. ** 63)],
        'volatility_jump_strength': [0.2, 0.7, 0.8, 0.4, -1., -0., np.nan, np.inf, 0.6, 0.9,
            0.9, 0.9, 0.9, 0.9, 0.9, 0.9, 0.9],
    })
    axis = _build_event_axis(_event_prestate(), impacts)
    expected = np.zeros(40)
    expected[[0, 1, 39]] = [0.8, 0.4, 0.6]
    np.testing.assert_array_equal(axis.jump_strength.view(np.uint64), expected.view(np.uint64))
    assert not axis.jump_strength.flags.writeable


@pytest.mark.parametrize('positions, expected', [([], []), ([2**54, 2**54 + 4], [0.7, 0.7]),
    ([np.iinfo(np.int64).min], [0.7]), ([np.iinfo(np.int64).max], [0.0])])
def test_event_axis_jump_alignment_keeps_exact_int64_positions_and_empty_axes(positions, expected):
    from algobench.formal_contexts import _build_event_axis

    events = _event_prestate(len(positions))
    if not positions:
        events = _event_prestate().iloc[:0].copy()
    events['event_pos'] = np.asarray(positions, dtype=np.int64)
    impacts = pd.DataFrame({'shock_event_pos': np.asarray(positions, dtype=np.float64),
        'volatility_jump_strength': np.full(len(positions), 0.7)})
    axis = _build_event_axis(events, impacts)
    np.testing.assert_array_equal(axis.positions, np.asarray(positions, dtype=np.int64))
    np.testing.assert_array_equal(axis.jump_strength, np.asarray(expected, dtype=float))


def _event_prestate(count: int = 40) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    bid = 100
    ask = 102
    for position in range(count):
        if position and position % 5 == 0:
            bid += 1
            ask += 1
        side = "S" if position % 3 == 0 else "B"
        leg = "trade" if position % 4 == 1 else "order"
        rows.append(
            {
                "date": DAY,
                "code": "000001",
                "channel_no": 2014,
                "seq": position + 1,
                "ts": pd.Timestamp(f"{DAY} 09:30:00") + pd.Timedelta(milliseconds=100 * position),
                "event_pos": position,
                "etype": leg,
                "event_leg": leg,
                "action_order_id": position + 100,
                "action_side": side,
                "ord_type": "L",
                "price_tick": bid if side == "B" else ask,
                "qty": 100,
                "best_bid_tick_pre": bid,
                "best_ask_tick_pre": ask,
                "best_bid_qty_pre": 500 + position,
                "best_ask_qty_pre": 400 + position,
                "bid_prices_topn_pre": [bid, bid - 1, bid - 2],
                "bid_qty_topn_pre": [300, 150, 50],
                "ask_prices_topn_pre": [ask, ask + 1, ask + 2],
                "ask_qty_topn_pre": [200, 100, 50],
                "bid_depth_topn_pre": 500,
                "ask_depth_topn_pre": 350,
                "bid_depth_total_pre": 500,
                "ask_depth_total_pre": 350,
                "spread_ticks_pre": ask - bid,
                "same_best_qty_pre": 500 if side == "B" else 400,
                "opponent_best_qty_pre": 400 if side == "B" else 500,
                "same_depth_topn_pre": 500 if side == "B" else 350,
                "opponent_depth_topn_pre": 350 if side == "B" else 500,
                "book_imbalance_pre": (500 - 350) / 850,
                "microprice_tick_pre": bid + 0.4 + position * 0.01,
                "price_level_qty_pre": 300,
                "qty_ahead_pre": 200,
                "pre_state_complete_pre": True,
                "ref_complete_pre": True,
                "count_eligible_pre": True,
                "qty_eligible_pre": True,
                "amount_eligible_pre": True,
            }
        )
    return pd.DataFrame(rows)


def _order_inputs() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    events = _event_prestate()
    chosen = events.loc[[10, 35]].copy()
    chosen["event_leg"] = "order"
    chosen["etype"] = "order"
    chosen["action_side"] = ["B", "S"]
    chosen["action_order_id"] = [1, 2]
    chosen["ord_type"] = "L"
    chosen["price_tick"] = [chosen.iloc[0]["best_bid_tick_pre"], chosen.iloc[1]["best_ask_tick_pre"]]
    chosen["qty"] = [100, 200]
    order_prestate = chosen.set_index("action_order_id", drop=False)
    order_prestate.index.name = "order_id"
    lifecycle = pd.DataFrame(
        {
            "date": [DAY, DAY],
            "code": ["000001", "000001"],
            "channel_no": [2014, 2014],
            "order_id": [1, 2],
            "submit_seq": chosen["seq"].to_numpy(),
            "submit_ts": chosen["ts"].to_numpy(),
            "side": ["B", "S"],
            "ord_type": ["L", "L"],
            "submit_price_tick": chosen["price_tick"].to_numpy(),
            "submit_qty": [100, 200],
            "count_eligible_pre": [True, True],
        }
    )
    impacts = pd.DataFrame(
        {
            "shock_event_pos": [7, 7, 33, 33],
            "shock_seq": [8, 8, 34, 34],
            "shock_ts": [events.iloc[7]["ts"], events.iloc[7]["ts"], events.iloc[33]["ts"], events.iloc[33]["ts"]],
            "response_side": ["B", "S", "B", "S"],
            "volatility_jump_strength": [0.2, 0.2, 0.7, 0.7],
        }
    )
    return lifecycle, order_prestate, events, impacts


def test_order_contexts_are_vectorized_bounded_and_share_order_alignment() -> None:
    lifecycle, order_prestate, events, impacts = _order_inputs()
    result = build_order_context_matrix(
        lifecycle,
        order_prestate,
        events,
        market_impacts=impacts,
        tick_size=1.0,
    )

    assert result.ids == ORDER_CONTEXT_IDS
    assert result.values.shape == (2, 28)
    assert result.order_ids.tolist() == [1, 2]
    assert np.isfinite(result.values).all()
    assert np.all((0.0 <= result.values) & (result.values <= 1.0))
    assert result.values[0, ORDER_CONTEXT_IDS.index("x01_spread_wide")] == pytest.approx(0.5)
    assert result.values[0, ORDER_CONTEXT_IDS.index("x02_queue_crowded")] == pytest.approx(2.0 / 3.0)
    assert result.values[0, ORDER_CONTEXT_IDS.index("x03_opponent_thin")] == pytest.approx(100.0 / 450.0)
    assert result.values[0, ORDER_CONTEXT_IDS.index("x24_recent_jump")] == pytest.approx(0.2)
    assert result.values[1, ORDER_CONTEXT_IDS.index("x24_recent_jump")] == pytest.approx(0.7)
    assert result.telemetry["event_history_scan_count"] == 1


def test_order_contexts_require_full_h_event_history_and_preserve_side_mirror() -> None:
    lifecycle, order_prestate, events, impacts = _order_inputs()
    result = build_order_context_matrix(
        lifecycle,
        order_prestate,
        events,
        market_impacts=impacts,
        tick_size=1.0,
    )

    early = result.values[0]
    late = result.values[1]
    assert early[ORDER_CONTEXT_IDS.index("x11_ofi32_align")] == 0.0
    assert early[ORDER_CONTEXT_IDS.index("x12_ofi32_oppose")] == 0.0
    assert late[ORDER_CONTEXT_IDS.index("x11_ofi32_align")] >= 0.0
    assert late[ORDER_CONTEXT_IDS.index("x12_ofi32_oppose")] >= 0.0
    assert early[ORDER_CONTEXT_IDS.index("x04_book_align")] == pytest.approx(
        max(float(order_prestate.iloc[0]["book_imbalance_pre"]), 0.0)
    )
    assert late[ORDER_CONTEXT_IDS.index("x05_book_oppose")] == pytest.approx(
        max(float(order_prestate.iloc[1]["book_imbalance_pre"]), 0.0)
    )


def test_order_contexts_reject_any_input_at_or_after_0935() -> None:
    lifecycle, order_prestate, events, impacts = _order_inputs()
    events.loc[0, "ts"] = pd.Timestamp(f"{DAY} 09:35:00")

    with pytest.raises(ValueError, match="strictly before 09:35:00"):
        build_order_context_matrix(
            lifecycle,
            order_prestate,
            events,
            market_impacts=impacts,
            tick_size=1.0,
        )
