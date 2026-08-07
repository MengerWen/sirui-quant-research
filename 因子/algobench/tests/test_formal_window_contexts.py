from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.formal_contexts import (
    WINDOW_STATE_IDS,
    ContextMatrixResult,
    build_window_state_vector,
)


DAY = "2026-04-01"


def _window_inputs() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, ContextMatrixResult]:
    micro = np.array([100.0, 101.0, 100.5, 102.0, 101.0, 103.0, 102.5, 104.0, 103.0, 105.0])
    events = pd.DataFrame(
        {
            "date": DAY,
            "code": "000001",
            "seq": np.arange(1, 11),
            "ts": pd.date_range(f"{DAY} 09:30:00", periods=10, freq="100ms"),
            "event_pos": np.arange(10),
            "event_leg": ["order", "trade", "order", "trade", "order", "trade", "order", "trade", "order", "trade"],
            "action_side": ["B", "S", "B", "B", "S", "S", "B", "B", "S", "S"],
            "price_tick": [100, 101, 101, 102, 101, 103, 103, 104, 104, 105],
            "microprice_tick_pre": micro,
            "spread_ticks_pre": np.full(10, 2.0),
        }
    )
    lifecycle = pd.DataFrame(
        {
            "order_id": [1, 2],
            "submit_ts": [events.iloc[0]["ts"], events.iloc[8]["ts"]],
            "count_eligible_pre": [True, True],
        }
    )
    impacts = pd.DataFrame(
        {
            "shock_event_pos": [4, 4, 8, 8],
            "response_side": ["B", "S", "B", "S"],
            "volatility_jump_strength": [0.0, 0.0, 0.8, 0.8],
        }
    )
    values = np.zeros((2, 28), dtype=np.float64)
    values[:, 0] = [0.5, 0.25]
    values[:, 2] = [0.2, 0.4]
    contexts = ContextMatrixResult(
        order_ids=np.array([1, 2], dtype=np.int64),
        ids=tuple(f"x{i:02d}" for i in range(1, 29)),
        values=values,
        coverage=np.ones((2, 28), dtype=bool),
        telemetry={"event_history_scan_count": 1},
    )
    return lifecycle, events, impacts, contexts


def test_window_states_match_manual_path_and_count_definitions() -> None:
    lifecycle, events, impacts, contexts = _window_inputs()
    result = build_window_state_vector(
        lifecycle,
        events,
        contexts,
        market_impacts=impacts,
    )

    assert result.ids == WINDOW_STATE_IDS
    assert result.values.shape == (12,)
    assert np.isfinite(result.values).all()
    signed = {"z01_return_skew_signed", "z03_semivariance_asymmetry", "z07_price_trade_resonance_signed"}
    for factor_id, value in zip(result.ids, result.values, strict=True):
        lower = -1.0 if factor_id in signed else 0.0
        assert lower <= value <= 1.0
    changes = np.diff(events["microprice_tick_pre"].to_numpy(dtype=float)) / 2.0
    expected_efficiency = abs(105.0 - 100.0) / np.abs(changes * 2.0).sum()
    assert result["z04_path_efficiency"] == pytest.approx(expected_efficiency)
    assert result["z11_average_spread_wide"] == pytest.approx(0.375)
    assert result["z12_average_opponent_thin"] == pytest.approx(0.3)
    assert result.telemetry["time_bucket_column_count"] == 0


def test_window_state_small_samples_zero_higher_moments_and_report_coverage() -> None:
    lifecycle, events, impacts, contexts = _window_inputs()
    result = build_window_state_vector(
        lifecycle,
        events.iloc[:6].copy(),
        contexts,
        market_impacts=impacts.iloc[:2].copy(),
    )

    assert result["z01_return_skew_signed"] == 0.0
    assert result["z02_return_excess_kurtosis"] == 0.0
    assert result["z03_semivariance_asymmetry"] == 0.0
    assert result.coverage[0] is np.False_ or not bool(result.coverage[0])


def test_window_states_reject_post_cutoff_events() -> None:
    lifecycle, events, impacts, contexts = _window_inputs()
    events.loc[9, "ts"] = pd.Timestamp(f"{DAY} 09:35:00")

    with pytest.raises(ValueError, match="strictly before 09:35:00"):
        build_window_state_vector(lifecycle, events, contexts, market_impacts=impacts)
