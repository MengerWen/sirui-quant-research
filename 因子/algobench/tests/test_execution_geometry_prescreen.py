from __future__ import annotations

import pandas as pd

from algobench.execution_geometry_prescreen import (
    classify_execution_geometry,
    execution_geometry_coverage,
    local_repair_null,
    local_repair_null_histograms,
    ratio_native_bins,
)


DAY = "2026-04-01"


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
