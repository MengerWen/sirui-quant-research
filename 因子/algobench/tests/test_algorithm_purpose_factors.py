from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.algorithm_purpose_factors import (
    PURPOSE_FACTOR_IDS,
    _cancel_price_association,
    build_shared_retreat_profile,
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
from algobench.formal_response_engine import (
    response_action_profile_values,
    response_retreat_profile_array,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v2.yaml"
DAY = "2026-04-01"


def test_directional_purposes_use_depletion_and_joint_coverage():
    from algobench.formal_contexts import ORDER_CONTEXT_IDS_V2
    from algobench.formal_window_states_v2 import WINDOW_STATE_IDS_V2
    from algobench.formal_recovery import RecoveryPrimitives
    from algobench.formal_consensus import FORMAL_SCORER_MEMBER_ORDER
    from algobench.algorithm_purpose_factors import PURPOSE_DIRECTIONAL_IDS_V2
    from dataclasses import replace
    aggregation, _, old_scores, old_contexts, old_states, lifecycle, events, impacts = _fixture()
    scores = {name: old_scores.get(name, np.zeros(4)) for name in FORMAL_SCORER_MEMBER_ORDER}
    mechanisms = build_mechanism_evidence(aggregation.order_id, scores, raw_member_contract=True)
    contexts = ContextMatrixResult(aggregation.order_id, ORDER_CONTEXT_IDS_V2, old_contexts.values.copy(), old_contexts.coverage.copy(), {})
    states = WindowStateResult(WINDOW_STATE_IDS_V2, np.full(12, .6), np.ones(12, bool), {})
    recovery = RecoveryPrimitives(aggregation.order_id, np.zeros(4, dtype=int), np.ones(4), np.full(4, 100.), np.full(4, 50.), np.ones(4, bool), np.zeros(4, bool))
    kwargs = dict(aggregation_context=aggregation, mechanisms=mechanisms, scorer_scores=scores,
        order_contexts=contexts, window_states=states, lifecycle=lifecycle, event_prestate=events,
        market_impacts=impacts, raw_bank=True, theta_p03=100.)
    result = build_algorithm_purpose_factors(**kwargs, recovery=recovery)
    assert tuple(result.values) == PURPOSE_DIRECTIONAL_IDS_V2
    assert result["p03_maker_depletion_refill__side_buy"] == pytest.approx(.7 * (1-np.exp(-1)) * .5 / 4)
    assert result["p34_maker_minus_taker__side_buy"] == pytest.approx(1/3)
    assert result["p36_directional_taker_net__side_buy"] == pytest.approx(.5)
    assert result["p36_directional_taker_net__side_sell"] == pytest.approx(.5)
    from algobench.formal_purpose_version_comparison import purpose_version_rows
    evidence = result.telemetry["version_comparison"]
    comparison = purpose_version_rows(evidence, date=DAY, code="000001")
    assert len(comparison) == 20
    for row in comparison:
        if row["version"] == "current":
            assert row["value"] == result[row["factor_id"]+"__side_"+row["side"]]
    coverage = next(row for row in evidence["recovery_coverage"] if row["side"] == "total")
    assert coverage["depth_observed_orders"] == coverage["recovered_orders"] == 4
    assert coverage["recovery_observed_orders"] == 4
    assert all(row["p36_activity"] > 0 for row in evidence["activities"])
    missing = replace(recovery, observed=np.array([True, True, True, False]))
    result_missing = build_algorithm_purpose_factors(**kwargs, recovery=missing)
    assert result_missing.telemetry["p35_joint_coverage"] == .75
    assert np.isnan(result_missing["p35_refill_minus_withdrawal__side_buy"])
    assert np.isnan(result_missing["p35_refill_minus_withdrawal__side_sell"])
    coverage = next(row for row in result_missing.telemetry["version_comparison"]["recovery_coverage"] if row["side"] == "total")
    assert coverage["reference_formula_observed_orders"] == 4
    assert coverage["depth_observed_orders"] == coverage["recovery_observed_orders"] == 3
    masks = {name: np.ones(4, dtype=bool) for name in scores}
    masks["f13_refresh_c"][-1] = masks["f40_iceberg_c"][-1] = False
    masked = build_algorithm_purpose_factors(**kwargs, recovery=recovery, scorer_observable=masks)
    assert masked.telemetry["p35_joint_coverage"] == .75
    assert np.isnan(masked["p35_refill_minus_withdrawal__side_buy"])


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
    scores["f04_fastcancel_1s_c"] = np.full(4, 0.8)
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
    assert coverage.tolist() == [True, True, False, False, False]
    assert truncated.tolist() == [False, False, False, True, True]


def test_cancel_price_association_anchors_the_exact_cancel_sequence() -> None:
    lifecycle = pd.DataFrame(
        {
            "order_id": [7],
            "first_cancel_seq": [11],
            "first_cancel_ts": pd.to_datetime([f"{DAY} 09:30:00.100"]),
        }
    )
    events = pd.DataFrame(
        {
            "event_pos": [0, 1, 2],
            "seq": [10, 11, 12],
            "ts": pd.to_datetime(
                [
                    f"{DAY} 09:30:00.100",
                    f"{DAY} 09:30:00.100",
                    f"{DAY} 09:30:00.350",
                ]
            ),
            "event_leg": ["trade", "cancel", "order"],
            "action_order_id": [0, 7, 8],
            "microprice_tick_pre": [90.0, 100.0, 101.0],
            "spread_ticks_pre": [2.0, 2.0, 2.0],
        }
    )

    values, coverage, truncated = _cancel_price_association(
        lifecycle,
        events,
        tick_size=1.0,
    )

    assert values[0] == pytest.approx(math.tanh(0.5))
    assert coverage.tolist() == [True]
    assert truncated.tolist() == [False]


def test_shared_retreat_profile_reuses_local_best_edge_and_replace_first_anchor() -> None:
    lifecycle = pd.DataFrame(
        {
            "order_id": [1, 2],
            "first_cancel_ts": pd.to_datetime(
                [f"{DAY} 09:30:01.000", f"{DAY} 09:30:02.000"]
            ),
        }
    )
    matched = pd.DataFrame(
        {
            "cancel_order_id": [1, 1],
            "cancel_seq": [10, 12],
            "cancel_ts": pd.to_datetime(
                [f"{DAY} 09:30:01.000", f"{DAY} 09:30:01.200"]
            ),
            "replacement_order_id": [11, 12],
            "replacement_submit_seq": [9, 13],
            "replacement_submit_ts": pd.to_datetime(
                [f"{DAY} 09:30:00.900", f"{DAY} 09:30:01.300"]
            ),
            "directed_price_change_ticks": [-2.0, -0.5],
            "cancel_remaining_before": [100.0, 100.0],
            "replacement_submit_qty": [100.0, 0.0],
        }
    )

    profile = build_shared_retreat_profile(
        lifecycle,
        matched,
        c_price=1.0,
        c_quantity_reduction=1.0,
    )

    expected = 1.0 - math.exp(-2.0)
    assert profile.scores.loc[1] == pytest.approx(expected)
    assert profile.scores.loc[2] == 0.0
    assert profile.action_timestamps.loc[1] == pd.Timestamp(
        f"{DAY} 09:30:00.900"
    )
    assert profile.action_timestamps.loc[2] == pd.Timestamp(
        f"{DAY} 09:30:02.000"
    )
    assert profile.matched_edge_count == 2


def test_vectorized_retreat_profile_matches_shared_scalar_semantics() -> None:
    directed = np.array([-2.0, 1.0, np.nan, -0.5])
    old_qty = np.array([100.0, 100.0, 0.0, np.nan])
    new_qty = np.array([100.0, 25.0, 0.0, 0.0])
    observed = response_retreat_profile_array(
        directed_price_change=directed,
        cancel_remaining_before=old_qty,
        replacement_submit_qty=new_qty,
        c_price=2.0,
        c_quantity_reduction=0.5,
    )
    expected = np.array(
        [
            response_action_profile_values(
                directed_price_change=float(price),
                cancel_remaining_before=float(old),
                replacement_submit_qty=float(new),
                c_price=2.0,
                c_quantity_reduction=0.5,
            )[1]
            for price, old, new in zip(directed, old_qty, new_qty, strict=True)
        ]
    )
    np.testing.assert_allclose(observed, expected, rtol=0.0, atol=0.0)
