from __future__ import annotations

import numpy as np
import pandas as pd

from algobench.execution_geometry_prescreen import (
    classify_execution_geometry,
    classify_execution_geometry_events,
    classify_execution_geometry_fused,
    classify_price_reach,
    execution_geometry_coverage,
    local_repair_null,
    local_repair_null_histograms,
    ratio_native_bins,
)
from algobench.event_prestate import build_event_prestate
from algobench.event_prestate_accel import (
    build_event_prestate_with_depth_accelerated,
)
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_lifecycle import build_formal_lifecycle
from algobench.replay_options import ReplayOptions


DAY = "2026-04-01"


def _event(
    seq: int,
    time: str,
    etype: str,
    *,
    order_id: int = 0,
    bid_id: int = 0,
    ask_id: int = 0,
    qty: int = 0,
    price_tick: int = 0,
    side: str = "",
    ord_type: str = "",
) -> dict[str, object]:
    return {
        "channel_no": 1,
        "seq": seq,
        "ts": pd.Timestamp(f"{DAY} {time}"),
        "etype": etype,
        "code": "000001",
        "side": side,
        "price_tick": price_tick,
        "qty": qty,
        "order_id": order_id,
        "bid_id": bid_id,
        "ask_id": ask_id,
        "ord_type": ord_type,
    }


def _event_geometry_fixture():
    events = pd.DataFrame(
        [
            _event(1, "09:29:59.998", "order", order_id=901, qty=100, price_tick=99, side="B", ord_type="L"),
            _event(2, "09:29:59.999", "order", order_id=900, qty=100, price_tick=101, side="S", ord_type="L"),
            _event(10, "09:30:00.000", "order", order_id=1, qty=100, price_tick=101, side="B", ord_type="L"),
            _event(11, "09:30:00.010", "trade", bid_id=1, ask_id=900, qty=40, price_tick=101),
            _event(12, "09:30:00.020", "trade", bid_id=1, ask_id=900, qty=60, price_tick=101),
            _event(20, "09:31:00.000", "order", order_id=2, qty=150, price_tick=102, side="B", ord_type="L"),
            _event(21, "09:31:00.010", "trade", bid_id=2, ask_id=900, qty=100, price_tick=101),
            _event(22, "09:31:00.020", "trade", bid_id=2, ask_id=900, qty=50, price_tick=102),
            _event(30, "09:32:00.000", "order", order_id=3, qty=20, price_tick=101, side="B", ord_type="L"),
            _event(31, "09:32:00.010", "trade", bid_id=3, ask_id=999, qty=10, price_tick=101),
            _event(40, "09:33:00.000", "order", order_id=4, qty=10, price_tick=101, side="B", ord_type="L"),
            _event(41, "09:33:00.010", "cancel", order_id=4, qty=10),
            _event(42, "09:33:00.020", "trade", bid_id=4, ask_id=900, qty=1, price_tick=101),
            _event(50, "10:28:00.000", "order", order_id=950, qty=100, price_tick=101, side="S", ord_type="L"),
            _event(51, "10:29:00.000", "order", order_id=5, qty=100, price_tick=101, side="B", ord_type="L"),
            _event(52, "10:31:00.000", "trade", bid_id=5, ask_id=950, qty=100, price_tick=101),
        ]
    )
    return split_event_windows(canonicalize_event_block(events))


def _trade(order_id: int, qty: int, price_tick: int) -> dict[str, object]:
    return {
        "seq": order_id * 10 + qty,
        "qty": qty,
        "price_tick": price_tick,
        "formal_aggressor_determined": True,
        "formal_aggressor_order_id": order_id,
    }


def _fixtures() -> tuple[pd.DataFrame, pd.DataFrame]:
    lifecycle = pd.DataFrame(
        {
            "date": [DAY] * 4,
            "code": ["000001"] * 4,
            "channel_no": [1] * 4,
            "order_id": [1, 2, 3, 4],
            "submit_seq": [10, 20, 30, 40],
            "submit_ts": pd.to_datetime(
                [
                    f"{DAY} 09:30:00.000",
                    f"{DAY} 09:30:00.100",
                    f"{DAY} 09:30:00.200",
                    f"{DAY} 09:30:00.300",
                ]
            ),
            "side": ["B", "B", "B", "S"],
            "ord_type": ["L", "L", "L", "L"],
            "submit_price_tick": [101, 101, 102, 99],
            "submit_qty": [100, 80, 150, 100],
            "observable_for_lifecycle": [True, True, True, True],
            "trade_events": [
                [_trade(1, 40, 101), _trade(1, 60, 101)],
                [_trade(2, 80, 101)],
                [_trade(3, 100, 101), _trade(3, 50, 102)],
                [_trade(4, 100, 99)],
            ],
        }
    )
    prestate = pd.DataFrame(
        {
            "event_leg": ["order"] * 4,
            "action_order_id": [1, 2, 3, 4],
            "seq": [10, 20, 30, 40],
            "best_bid_tick_pre": [99, 99, 99, 99],
            "best_ask_tick_pre": [101, 101, 101, 101],
            "opponent_best_qty_pre": [100, 100, 100, 100],
            "pre_state_complete_pre": [True, True, True, False],
            "opponent_second_price_tick_pre": [102, 102, 102, 98],
        }
    )
    return lifecycle, prestate


def test_exact_depletion_blocked_penetration_and_unobservable_known_answers() -> None:
    lifecycle, prestate = _fixtures()
    result = classify_execution_geometry(lifecycle, prestate)

    assert result["order_id"].tolist() == [1, 2, 3, 4]
    assert result["geometry_status"].tolist() == [
        "exact_best_depletion",
        "blocked_by_best",
        "penetrated_next_level",
        "indeterminate",
    ]
    assert result["ratio"].tolist()[:3] == [1.0, 0.8, 1.5]
    assert result.loc[result["order_id"].eq(1), "best_trade_qty"].iloc[0] == 100


def test_multiple_trade_messages_contribute_one_candidate_observation() -> None:
    lifecycle, prestate = _fixtures()
    result = classify_execution_geometry(lifecycle, prestate)

    assert len(result) == lifecycle["order_id"].nunique()
    assert not result["order_id"].duplicated().any()
    assert result.loc[result["order_id"].eq(1), "trade_message_count"].iloc[0] == 2


def test_event_replay_matches_lifecycle_geometry_exactly() -> None:
    windows = _event_geometry_fixture()
    prestate = build_event_prestate(windows, top_n=1, replay_options=ReplayOptions())
    lifecycle = build_formal_lifecycle(windows, event_prestate=prestate)
    expected = classify_execution_geometry(lifecycle, prestate)
    expected = expected.loc[expected["trade_message_count"].gt(0)].reset_index(drop=True)

    actual = classify_execution_geometry_events(windows, prestate)

    pd.testing.assert_frame_equal(actual, expected, check_exact=True)


def test_fused_replay_matches_standalone_compiled_geometry_exactly() -> None:
    windows = _event_geometry_fixture()
    columns = (
        "date",
        "code",
        "channel_no",
        "seq",
        "event_leg",
        "action_order_id",
        "action_side",
        "ord_type",
        "price_tick",
        "best_bid_tick_pre",
        "best_ask_tick_pre",
        "opponent_best_qty_pre",
        "bid_prices_topn_pre",
        "ask_prices_topn_pre",
        "pre_state_complete_pre",
    )
    replayed = build_event_prestate_with_depth_accelerated(
        windows,
        top_n=2,
        event_prestate_columns=columns,
        emit_execution_geometry=True,
        replay_options=ReplayOptions(),
    )
    assert replayed is not None
    prestate, _, fused = replayed
    expected = classify_execution_geometry_events(windows, prestate)
    actual = classify_execution_geometry_fused(
        windows.canonical_block.frame,
        prestate,
        fused,
    )

    pd.testing.assert_frame_equal(actual, expected, check_exact=True)


def test_ratio_bins_zoom_exactly_at_one_and_local_repair_is_deterministic() -> None:
    lifecycle, prestate = _fixtures()
    geometry = classify_execution_geometry(lifecycle, prestate)
    bins = ratio_native_bins([0.49, 0.8, 0.995, 1.0, 1.005, 1.2, None])
    assert bins.tolist() == [
        "under_0.5",
        "0.8-0.95",
        "0.99-1.00",
        "exactly_1.00",
        "1.00-1.01",
        "over_1.2",
        None,
    ]

    first = local_repair_null(geometry, seed=9, block_seconds=1)
    second = local_repair_null(geometry, seed=9, block_seconds=1)
    assert first[["order_id", "repaired_best_qty", "null_ratio"]].equals(
        second[["order_id", "repaired_best_qty", "null_ratio"]]
    )
    assert sorted(first["repaired_best_qty"].dropna()) == sorted(
        geometry["opponent_best_qty_pre"].dropna()
    )


def test_batched_local_repair_histograms_are_deterministic_and_complete() -> None:
    lifecycle, prestate = _fixtures()
    geometry = classify_execution_geometry(lifecycle, prestate)
    seeds = (3, 4, 5)

    first = local_repair_null_histograms(
        geometry, seeds=seeds, block_seconds=1
    )
    second = local_repair_null_histograms(
        geometry, seeds=seeds, block_seconds=1
    )

    assert first.shape == (len(seeds), 10)
    pd.testing.assert_frame_equal(pd.DataFrame(first), pd.DataFrame(second))
    assert first.sum(axis=1).tolist() == [3, 3, 3]


def test_batched_local_repair_keeps_constant_depth_strata_fixed() -> None:
    geometry = pd.DataFrame(
        {
            "date": ["2026-04-01"] * 3,
            "code": ["000001"] * 3,
            "side": ["B"] * 3,
            "submit_ts": pd.to_datetime(
                [
                    "2026-04-01 09:30:00.100",
                    "2026-04-01 09:30:00.200",
                    "2026-04-01 09:30:00.300",
                ]
            ),
            "submit_qty": [50, 100, 150],
            "opponent_best_qty_pre": [100.0, 100.0, 100.0],
        }
    )

    histograms = local_repair_null_histograms(
        geometry, seeds=(3, 4, 5), block_seconds=1
    )

    np.testing.assert_array_equal(
        histograms,
        np.repeat(histograms[[0]], 3, axis=0),
    )
    assert histograms.sum(axis=1).tolist() == [3, 3, 3]


def test_execution_geometry_reports_depletion_penetration_and_direction_coverage() -> None:
    lifecycle, prestate = _fixtures()
    coverage = execution_geometry_coverage(
        classify_execution_geometry(lifecycle, prestate)
    )

    assert coverage == {
        "eligible_orders": 4,
        "decidable_orders": 3,
        "exact_best_depletion_orders": 1,
        "blocked_by_best_orders": 1,
        "penetrated_next_level_orders": 1,
        "indeterminate_orders": 1,
        "buy_decidable_orders": 3,
        "sell_decidable_orders": 0,
        "decidable_coverage": 0.75,
    }


def test_geometry_emits_ord_type_submit_price_and_int_quantity_relation() -> None:
    lifecycle, prestate = _fixtures()
    result = classify_execution_geometry(lifecycle, prestate)
    assert result["ord_type"].tolist() == ["L", "L", "L", "L"]
    assert result["submit_price_tick"].tolist() == [101, 101, 102, 99]
    assert result["q_relation"].tolist() == ["Q=D", "Q<D", "Q>D", "indeterminate"]


def test_limit_order_reaching_only_best_is_best_only() -> None:
    assert classify_price_reach(
        side="B", ord_type="L", submit_price_tick=101,
        opponent_best_price_tick=101, opponent_second_price_tick=102,
    ) == "best_only"


def test_limit_order_reaching_second_level_is_second_or_deeper() -> None:
    assert classify_price_reach(
        side="S", ord_type="L", submit_price_tick=98,
        opponent_best_price_tick=99, opponent_second_price_tick=98,
    ) == "second_or_deeper"


def test_market_order_type_reach_uses_szse_semantics() -> None:
    assert classify_price_reach(
        side="B", ord_type="M", submit_price_tick=0,
        opponent_best_price_tick=101, opponent_second_price_tick=102,
    ) == "second_or_deeper"
    assert classify_price_reach(
        side="B", ord_type="U", submit_price_tick=0,
        opponent_best_price_tick=101, opponent_second_price_tick=102,
    ) == "unknown"


def test_absent_second_level_is_not_classified_as_best_only() -> None:
    assert classify_price_reach(
        side="B", ord_type="L", submit_price_tick=101,
        opponent_best_price_tick=101, opponent_second_price_tick=pd.NA,
    ) == "second_level_absent"


def test_q_equals_d_full_fill_is_exact_depletion() -> None:
    lifecycle, prestate = _fixtures()
    result = classify_execution_geometry(lifecycle.iloc[[0]], prestate.iloc[[0]])
    assert result.loc[0, "geometry_status"] == "exact_best_depletion"


def test_q_greater_d_can_be_exact_depletion_without_penetration() -> None:
    lifecycle, prestate = _fixtures()
    lifecycle = lifecycle.iloc[[0]].copy()
    lifecycle["submit_qty"] = 150
    result = classify_execution_geometry(lifecycle, prestate.iloc[[0]])
    assert result.loc[0, "q_relation"] == "Q>D"
    assert result.loc[0, "geometry_status"] == "exact_best_depletion"
