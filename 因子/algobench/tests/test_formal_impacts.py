from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from types import SimpleNamespace

from algobench.formal_impacts import (
    F42_BBO_IMPACT_COLUMNS,
    MARKET_IMPACT_SCHEMA_VERSION,
    MARKET_IMPACT_STRENGTH_COLUMNS,
    build_f42_bbo_impacts,
    build_market_impacts,
)
from algobench.formal_evaluation_specs import default_factor_window_spec
from algobench.formal_response_engine import (
    build_pair_stock_context,
    market_impacts_from_response_context,
)


DAY = "2024-01-02"


def _row(
    seq: int,
    *,
    etype: str,
    event_leg: str,
    action_order_id: int,
    action_side: str,
    price_tick: int,
    qty: int,
    bid: int,
    ask: int,
    bid_qty: int,
    ask_qty: int,
    bid_depth: int,
    ask_depth: int,
    imbalance: float,
    microprice: float,
    last_trade_direction: int = 0,
    recent_trade_count: int = 2,
    recent_trade_qty: int = 20,
) -> dict[str, object]:
    return {
        "date": DAY,
        "code": "000001",
        "channel_no": 1,
        "seq": seq,
        "ts": pd.Timestamp(f"{DAY} 09:30:00") + pd.Timedelta(milliseconds=10 * seq),
        "event_pos": seq - 1,
        "etype": etype,
        "event_leg": event_leg,
        "action_order_id": action_order_id,
        "action_side": action_side,
        "ord_type": "L",
        "price_tick": price_tick,
        "qty": qty,
        "best_bid_tick_pre": bid,
        "best_ask_tick_pre": ask,
        "best_bid_qty_pre": bid_qty,
        "best_ask_qty_pre": ask_qty,
        "bid_depth_topn_pre": bid_depth,
        "ask_depth_topn_pre": ask_depth,
        "spread_ticks_pre": ask - bid,
        "book_imbalance_pre": imbalance,
        "microprice_tick_pre": microprice,
        "same_depth_topn_pre": bid_depth if action_side == "B" else ask_depth,
        "opponent_depth_topn_pre": ask_depth if action_side == "B" else bid_depth,
        "last_trade_direction_pre": last_trade_direction,
        "recent_trade_count_pre": recent_trade_count,
        "recent_trade_qty_pre": recent_trade_qty,
        "amount_reference_price_tick_pre": price_tick,
    }


def _transition_prestate() -> pd.DataFrame:
    rows = [
        _row(
            1,
            etype="order",
            event_leg="order",
            action_order_id=11,
            action_side="B",
            price_tick=101,
            qty=100,
            bid=100,
            ask=104,
            bid_qty=100,
            ask_qty=100,
            bid_depth=200,
            ask_depth=200,
            imbalance=-0.50,
            microprice=101.0,
        ),
        _row(
            2,
            etype="trade",
            event_leg="trade_bid",
            action_order_id=11,
            action_side="B",
            price_tick=101,
            qty=80,
            bid=101,
            ask=104,
            bid_qty=100,
            ask_qty=100,
            bid_depth=300,
            ask_depth=200,
            imbalance=0.40,
            microprice=102.0,
        ),
        _row(
            2,
            etype="trade",
            event_leg="trade_ask",
            action_order_id=22,
            action_side="S",
            price_tick=104,
            qty=80,
            bid=101,
            ask=104,
            bid_qty=100,
            ask_qty=100,
            bid_depth=300,
            ask_depth=200,
            imbalance=0.40,
            microprice=102.0,
        ),
        _row(
            3,
            etype="order",
            event_leg="order",
            action_order_id=33,
            action_side="S",
            price_tick=106,
            qty=10,
            bid=101,
            ask=106,
            bid_qty=100,
            ask_qty=20,
            bid_depth=300,
            ask_depth=80,
            imbalance=0.58,
            microprice=105.0,
            last_trade_direction=1,
        ),
        _row(
            4,
            etype="cancel",
            event_leg="cancel",
            action_order_id=33,
            action_side="S",
            price_tick=106,
            qty=10,
            bid=101,
            ask=106,
            bid_qty=100,
            ask_qty=30,
            bid_depth=300,
            ask_depth=90,
            imbalance=0.54,
            microprice=105.0,
            last_trade_direction=1,
        ),
    ]
    return pd.DataFrame(rows)


def test_market_impact_flow_orients_bbo_queue_trade_spread_and_flip_by_side():
    impacts = build_market_impacts(
        _transition_prestate(), volatility_short_events=2, volatility_normal_events=4
    )

    assert impacts.attrs["market_impact_schema_version"] == MARKET_IMPACT_SCHEMA_VERSION
    assert not impacts.duplicated(["shock_seq", "response_side"]).any()

    buy_after_order = impacts.query("shock_seq == 1 and response_side == 'B'").iloc[0]
    sell_after_order = impacts.query("shock_seq == 1 and response_side == 'S'").iloc[0]
    assert buy_after_order["own_bbo_aggressive_strength"] > 0.0
    assert buy_after_order["queue_dilution_strength"] > 0.0
    assert buy_after_order["spread_narrowing_strength"] > 0.0
    assert buy_after_order["aggressive_imbalance_flip_strength"] == pytest.approx(0.45)
    assert sell_after_order["opponent_bbo_toward_strength"] > 0.0
    assert sell_after_order["retreat_imbalance_flip_strength"] == pytest.approx(0.45)

    buy_after_trade = impacts.query("shock_seq == 2 and response_side == 'B'").iloc[0]
    sell_after_trade = impacts.query("shock_seq == 2 and response_side == 'S'").iloc[0]
    assert buy_after_trade["aggressive_trade_pressure_strength"] > 0.0
    assert buy_after_trade["opponent_bbo_away_strength"] > 0.0
    assert buy_after_trade["spread_widening_strength"] > 0.0
    assert sell_after_trade["retreat_trade_pressure_strength"] == pytest.approx(
        buy_after_trade["aggressive_trade_pressure_strength"]
    )
    assert set(buy_after_trade["trigger_order_ids"]) == {11, 22}


def test_f42_bbo_projection_matches_full_market_impacts() -> None:
    prestate = _transition_prestate()
    full = build_market_impacts(
        prestate,
        volatility_short_events=2,
        volatility_normal_events=4,
    )

    projected = build_f42_bbo_impacts(prestate)

    expected = full.loc[:, list(F42_BBO_IMPACT_COLUMNS)].copy()
    expected.attrs.clear()
    actual = projected.copy()
    actual.attrs.clear()
    pd.testing.assert_frame_equal(
        actual,
        expected,
        check_flags=False,
    )
    assert projected.attrs == {
        "market_impact_projection": "f42_bbo_v1",
        "source_side_order_proven": True,
    }


def test_all_market_impact_strengths_are_finite_and_bounded():
    impacts = build_market_impacts(
        _transition_prestate(), volatility_short_events=2, volatility_normal_events=4
    )

    strengths = impacts.loc[:, list(MARKET_IMPACT_STRENGTH_COLUMNS)]
    assert strengths.notna().all().all()
    assert strengths.ge(0.0).all().all()
    assert strengths.le(1.0).all().all()
    assert impacts["volatility_jump_strength"].max() > 0.0


def test_columnar_market_impacts_preserve_full_reference_frame_contract():
    impacts = build_market_impacts(
        _transition_prestate(), volatility_short_events=2, volatility_normal_events=4
    )
    float_columns = [
        column for column in impacts if impacts[column].dtype == "float64"
    ]
    expected_numeric = np.asarray(
        [
            [0.22119921692859512, 0, 0, 0, 1 / 3, 0, 0, 0.22119921692859512, 0, 0.45, 0, 0.6321205588285577, 0, 0, 0.25, 0],
            [0, 0, 0.22119921692859512, 0, 0, 0, 0, 0.22119921692859512, 0, 0, 0.45, 0.6321205588285577, 0, 0, 0.25, 0],
            [0, 0, 0, 0.486582880967408, 0, 0.9996645373720975, 0, 0, 0.486582880967408, 0, 0, 0.8527282776935791, 10, 200, 0.7288689868556626, 0.25],
            [0, 0.486582880967408, 0, 0, 0, 0, 0.9996645373720975, 0, 0.486582880967408, 0, 0, 0.8527282776935791, 10, 200, 0.7288689868556626, 0.25],
            [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2**-0.5, 0.7288689868556626],
            [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2**-0.5, 0.7288689868556626],
        ],
        dtype="float64",
    )

    assert impacts["shock_seq"].tolist() == [1, 1, 2, 2, 3, 3]
    assert impacts["response_side"].tolist() == ["B", "S", "B", "S", "B", "S"]
    assert impacts["trigger_order_ids"].tolist() == [
        (11,), (11,), (22, 11), (22, 11), (33,), (33,)
    ]
    np.testing.assert_allclose(
        impacts.loc[:, float_columns].to_numpy(),
        expected_numeric,
        rtol=1e-14,
        atol=1e-15,
    )
    assert impacts.isna().sum().eq(0).all()
    assert impacts.dtypes.astype(str).to_dict() == {
        "schema_version": "object",
        "date": "object",
        "code": "object",
        "channel_no": "int64",
        "shock_seq": "int64",
        "shock_ts": "datetime64[ns]",
        "shock_event_pos": "int64",
        "shock_etype": "object",
        "trigger_order_ids": "object",
        "response_side": "object",
        **{column: "float64" for column in float_columns},
    }
    assert impacts.attrs == {
        "market_impact_schema_version": MARKET_IMPACT_SCHEMA_VERSION,
        "source_schema_version": "event_prestate_v1",
        "volatility_short_events": 2,
        "volatility_normal_events": 4,
        "source_side_order_proven": True,
    }

    context = build_pair_stock_context(
        SimpleNamespace(
            code="000001",
            date=DAY,
            lifecycle=pd.DataFrame(
                {
                    "order_id": [11, 22, 33],
                    "submit_seq": [1, 2, 3],
                    "submit_ts": pd.to_datetime(
                        [
                            f"{DAY} 09:30:00.010",
                            f"{DAY} 09:30:00.020",
                            f"{DAY} 09:30:00.030",
                        ]
                    ),
                }
            ),
            event_prestate=_transition_prestate(),
            order_prestate=pd.DataFrame(
                {"qty_ahead_pre": [10.0, 20.0, 30.0]},
                index=pd.Index([11, 22, 33], name="order_id"),
            ),
            market_impacts=impacts,
            factor_window_spec=default_factor_window_spec("open3m_v1"),
        )
    )
    response = context.response
    assert response.source_order_proven is True
    assert response.trigger_offsets.tolist() == [0, 1, 3, 4]
    assert response.trigger_order_ids.tolist() == [11, 22, 11, 33]
    assert int(response.trigger_offsets[-1]) == len(
        response.trigger_order_ids
    )
    assert all(
        not array.flags.writeable
        for array in (
            response.shock_sequences,
            response.shock_timestamps,
            response.trigger_offsets,
            response.trigger_order_ids,
        )
    )
    for storage in response.strengths.values():
        dense_values = storage.to_dense()
        sparse_bytes = int(np.count_nonzero(dense_values != 0.0)) * (
            np.dtype(np.int32).itemsize + np.dtype(np.float64).itemsize
        )
        dense_bytes = storage.logical_length * np.dtype(np.float64).itemsize
        assert (storage.mode == "sparse") == (sparse_bytes < dense_bytes)
    assert_frame = market_impacts_from_response_context(response)
    pd.testing.assert_frame_equal(assert_frame, impacts, check_exact=True)
    assert assert_frame.attrs == impacts.attrs


def test_market_impact_rejects_non_unique_stock_day_identity():
    prestate = _transition_prestate()
    prestate.loc[prestate.index[-1], "code"] = "000002"

    with pytest.raises(ValueError, match="one code and date"):
        build_market_impacts(prestate)


@pytest.mark.parametrize("permuted", [False, True])
def test_liquidity_projection_matches_full_flow_and_recovery_bitwise(permuted):
    from algobench.formal_recovery import LIQUIDITY_SHOCK_COMPONENTS, build_recovery_primitives

    prestate = _transition_prestate()
    prestate["bid_prices_topn_pre"] = [[100, 99, 98, 97, 96]] * len(prestate)
    prestate["ask_prices_topn_pre"] = [[104, 105, 106, 107, 108]] * len(prestate)
    if permuted:
        prestate = prestate.sample(frac=1, random_state=42)
    full = build_market_impacts(prestate)
    compact = build_market_impacts(prestate, liquidity_only=True)
    expected = full.loc[:, LIQUIDITY_SHOCK_COMPONENTS].to_numpy().max(axis=1)
    np.testing.assert_array_equal(compact.liquidity_shock_strength.to_numpy().view(np.uint64), expected.view(np.uint64))
    pd.testing.assert_frame_equal(compact[["shock_event_pos", "response_side"]], full[["shock_event_pos", "response_side"]])
    a = build_recovery_primitives(prestate, full)
    b = build_recovery_primitives(prestate, compact)
    for name in a.__dataclass_fields__:
        np.testing.assert_array_equal(getattr(a, name), getattr(b, name))


@pytest.mark.parametrize("invalid", ["code", "duplicate", "ts"])
def test_liquidity_projection_keeps_input_validation(invalid):
    frame = _transition_prestate()
    if invalid == "code":
        frame.loc[frame.index[-1], "code"] = "000002"
    elif invalid == "duplicate":
        frame = pd.concat([frame, frame.iloc[:1]], ignore_index=True)
    else:
        frame["ts"] = frame["ts"].astype(object)
        frame.loc[frame.index[0], "ts"] = "invalid"
    for projection in [False, True]:
        with pytest.raises(ValueError):
            build_market_impacts(frame, liquidity_only=projection)


def test_sse_single_leg_liquidity_projection_preserves_frozen_strengths():
    source = _transition_prestate().drop_duplicates(["channel_no", "seq"]).copy()
    source["code"] = "600000"
    source["visible_initial_quantity"] = np.where(source.etype.eq("order"), 1, 0)
    source["visible_has_add"] = source.etype.eq("order")
    source["best_bid_tick_pre"] = source["best_bid_tick_pre"].astype("Int64")
    source.loc[source.index[-1], "best_bid_tick_pre"] = pd.NA
    options = dict(liquidity_only=True, public_order_behavior=True)
    reference = build_market_impacts(source, **options)
    source.attrs["sse_calibration_projection"] = "structural_v1"
    projected = build_market_impacts(source, **options)
    np.testing.assert_array_equal(projected.liquidity_shock_strength.to_numpy().view(np.uint64),
                                  reference.liquidity_shock_strength.to_numpy().view(np.uint64))
    pd.testing.assert_frame_equal(projected, reference, check_exact=True)
