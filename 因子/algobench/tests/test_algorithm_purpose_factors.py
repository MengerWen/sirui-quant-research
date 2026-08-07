from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.algorithm_purpose_factors import (
    PURPOSE_FACTOR_IDS,
    _cancel_price_association,
    build_algorithm_purpose_factors,
)
from algobench.formal_aggregation import AggregationContext
from algobench.formal_contexts import (
    ORDER_CONTEXT_IDS,
    WINDOW_STATE_IDS,
    ContextMatrixResult,
    WindowStateResult,
)
from algobench.formal_impacts import MARKET_IMPACT_STRENGTH_COLUMNS
from algobench.formal_preregister_loader import load_count_proxy_registry
from algobench.formal_proxy_bank import build_mechanism_evidence


REPO_ROOT = Path(__file__).resolve().parents[3]
REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v2.yaml"
DAY = "2026-04-01"


def _fixture(shock_time: str = "09:30:00.950"):
    registry = load_count_proxy_registry(REGISTRY)
    lifecycle = pd.DataFrame(
        {
            "order_id": [1, 2, 3, 4],
            "side": ["B", "S", "B", "S"],
            "submit_ts": pd.to_datetime(
                [
                    f"{DAY} 09:30:01.000",
                    f"{DAY} 09:30:02.000",
                    f"{DAY} 09:30:03.000",
                    f"{DAY} 09:34:59.800",
                ]
            ),
            "first_cancel_ts": pd.to_datetime(
                [
                    f"{DAY} 09:30:01.200",
                    pd.NaT,
                    pd.NaT,
                    f"{DAY} 09:34:59.900",
                ]
            ),
            "submit_qty": [100, 100, 100, 100],
            "traded_qty": [0, 0, 0, 0],
            "amount_reference_price_tick_pre": [100, 100, 100, 100],
            "count_eligible_pre": [True] * 4,
            "qty_eligible_pre": [True] * 4,
            "amount_eligible_pre": [True] * 4,
            "observable_for_lifecycle": [True] * 4,
        }
    )
    aggregation = AggregationContext.from_lifecycle(lifecycle)
    scores = {
        alias: np.zeros(4, dtype=np.float64)
        for alias in (*registry.scorers, *registry.diagnostics)
    }
    scores["f01_cancel_c"] = np.full(4, 0.8)
    scores["f03_curg_hybrid_c"] = np.array([0.8, 0.0, 0.0, 0.8])
    scores["f13_refresh_c"] = np.array([0.7, 0.0, 0.0, 0.0])
    mechanisms = build_mechanism_evidence(aggregation.order_id, scores)
    context_values = np.zeros((4, 28), dtype=np.float64)
    for context_id, value in {
        "x01_spread_wide": 0.5,
        "x02_queue_crowded": 0.5,
        "x05_book_oppose": 0.5,
        "x06_passive_neartouch": 1.0,
        "x07_stale_quote_250ms": 0.5,
        "x09_ofi8_align": 0.5,
        "x10_ofi8_oppose": 0.5,
        "x15_aggressive": 0.5,
        "x16_depth_consuming": 0.5,
        "x17_multilevel_sweep": 0.5,
        "x21_trend32_align": 0.5,
    }.items():
        context_values[:, ORDER_CONTEXT_IDS.index(context_id)] = value
    contexts = ContextMatrixResult(
        order_ids=aggregation.order_id.copy(),
        ids=ORDER_CONTEXT_IDS,
        values=context_values,
        coverage=np.ones_like(context_values, dtype=bool),
        telemetry={"event_history_scan_count": 1},
    )
    state_values = np.zeros(12, dtype=np.float64)
    for state_id in (
        "z10_local_count_illiquidity",
        "z11_average_spread_wide",
        "z12_average_opponent_thin",
    ):
        state_values[WINDOW_STATE_IDS.index(state_id)] = 0.6
    states = WindowStateResult(
        ids=WINDOW_STATE_IDS,
        values=state_values,
        coverage=np.ones(12, dtype=bool),
        telemetry={"time_bucket_column_count": 0},
    )
    event_times = pd.to_datetime(
        [
            f"{DAY} 09:30:00.900",
            f"{DAY} 09:30:01.200",
            f"{DAY} 09:30:01.450",
            f"{DAY} 09:34:59.900",
        ]
    )
    events = pd.DataFrame(
        {
            "event_pos": np.arange(4),
            "seq": np.arange(1, 5),
            "ts": event_times,
            "microprice_tick_pre": [100.0, 100.0, 101.0, 101.0],
            "spread_ticks_pre": [2.0, 2.0, 2.0, 2.0],
        }
    )
    impact = {
        "shock_ts": pd.Timestamp(f"{DAY} {shock_time}"),
        "response_side": "B",
        **{column: 0.0 for column in MARKET_IMPACT_STRENGTH_COLUMNS},
    }
    impact["queue_dilution_strength"] = 0.9
    impact["aggressive_trade_pressure_strength"] = 0.8
    impacts = pd.DataFrame([impact])
    return aggregation, mechanisms, scores, contexts, states, lifecycle, events, impacts


def test_all_36_purpose_factors_are_finite_and_use_prior_triggers_only() -> None:
    args = _fixture()
    result = build_algorithm_purpose_factors(
        aggregation_context=args[0],
        mechanisms=args[1],
        scorer_scores=args[2],
        order_contexts=args[3],
        window_states=args[4],
        lifecycle=args[5],
        event_prestate=args[6],
        market_impacts=args[7],
    )

    assert tuple(result.values) == PURPOSE_FACTOR_IDS
    assert len(result.values) == 36
    assert np.isfinite(list(result.values.values())).all()
    assert result["p26_algo_refill_100ms"] > 0.0
    assert result.telemetry["non_algo_label_created"] is False
    assert "non_algo" not in " ".join(result.values)

    after_args = _fixture("09:30:01.050")
    after = build_algorithm_purpose_factors(
        aggregation_context=after_args[0],
        mechanisms=after_args[1],
        scorer_scores=after_args[2],
        order_contexts=after_args[3],
        window_states=after_args[4],
        lifecycle=after_args[5],
        event_prestate=after_args[6],
        market_impacts=after_args[7],
    )
    assert after["p26_algo_refill_100ms"] == 0.0


def test_cancel_impact_requires_a_complete_250ms_window_before_0935() -> None:
    args = _fixture()
    result = build_algorithm_purpose_factors(
        aggregation_context=args[0],
        mechanisms=args[1],
        scorer_scores=args[2],
        order_contexts=args[3],
        window_states=args[4],
        lifecycle=args[5],
        event_prestate=args[6],
        market_impacts=args[7],
    )

    assert result.telemetry["window_truncated_cancel_count"] == 1
    assert result["p25_cancel_impact_abs_250ms"] > 0.0
    assert result["p24_cancel_impact_signed_250ms"] > 0.0


def test_cancel_price_association_preserves_scalar_window_semantics() -> None:
    lifecycle = pd.DataFrame(
        {
            "first_cancel_ts": pd.to_datetime(
                [
                    f"{DAY} 09:30:00.100",
                    f"{DAY} 09:30:00.350",
                    None,
                    f"{DAY} 09:34:59.750",
                    f"{DAY} 09:34:59.751",
                ]
            )
        }
    )
    events = pd.DataFrame(
        {
            "event_pos": [0, 1, 2, 3, 4],
            "seq": [1, 2, 3, 4, 5],
            "ts": pd.to_datetime(
                [
                    f"{DAY} 09:30:00.000",
                    f"{DAY} 09:30:00.100",
                    f"{DAY} 09:30:00.200",
                    f"{DAY} 09:30:00.350",
                    f"{DAY} 09:30:00.600",
                ]
            ),
            "microprice_tick_pre": [100.0, 100.0, 101.0, 103.0, np.nan],
            "spread_ticks_pre": [2.0, 2.0, 2.0, 2.0, 2.0],
        }
    )

    values, coverage, truncated = _cancel_price_association(
        lifecycle,
        events,
        tick_size=1.0,
    )

    np.testing.assert_array_equal(
        values,
        np.array([math.tanh(1.5), 0.0, 0.0, 0.0, 0.0]),
    )
    assert coverage.tolist() == [True, False, False, False, False]
    assert truncated.tolist() == [False, False, False, True, True]
