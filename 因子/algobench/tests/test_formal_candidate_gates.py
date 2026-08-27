from __future__ import annotations

import math

import pytest

from algobench.formal_candidate_gates import (
    CandidateGateConfig,
    evaluate_price_gate,
    inclusive_wall_time_gate_ns,
    quantity_gate_distances,
    seconds_to_nanoseconds,
    symmetric_ratio_distance,
)


def test_symmetric_quantity_distance_is_direction_invariant():
    assert symmetric_ratio_distance(1200, 1000) == pytest.approx(0.2)
    assert symmetric_ratio_distance(1000, 1200) == pytest.approx(0.2)


def test_quantity_gate_uses_best_of_cancelled_and_residual():
    result = quantity_gate_distances(
        replacement_qty=1000,
        cancel_event_qty=400,
        cancel_remaining_before=1050,
    )

    assert result.reference == "residual"
    assert result.fraction == pytest.approx(0.05)
    assert result.log_distance == pytest.approx(abs(math.log(1000 / 1050)))


def test_quantity_gate_tie_breaks_to_cancelled():
    result = quantity_gate_distances(
        replacement_qty=1000,
        cancel_event_qty=800,
        cancel_remaining_before=1250,
    )

    assert result.fraction == pytest.approx(0.25)
    assert result.reference == "cancelled"
    assert result.log_distance == pytest.approx(abs(math.log(1000 / 800)))


def test_quantity_gate_rejects_when_both_references_invalid():
    result = quantity_gate_distances(
        replacement_qty=1000,
        cancel_event_qty=0,
        cancel_remaining_before=math.nan,
    )

    assert math.isinf(result.fraction)
    assert math.isinf(result.log_distance)
    assert result.reference is None


def test_candidate_gate_config_is_immutable_validated_and_fully_hashed():
    config = CandidateGateConfig(
        quantity_gate_fraction=0.2,
        limit_price_gate_ticks=3,
    )
    same = CandidateGateConfig(
        quantity_gate_fraction=0.2,
        limit_price_gate_ticks=3,
    )
    different = CandidateGateConfig(
        quantity_gate_fraction=0.3,
        limit_price_gate_ticks=3,
    )

    assert config == same
    assert config.config_hash == same.config_hash
    assert len(config.config_hash) == 64
    assert config.config_hash != different.config_hash
    with pytest.raises(ValueError, match="pair_horizon_seconds"):
        CandidateGateConfig(pair_horizon_seconds=0)
    with pytest.raises(ValueError, match="event_horizon"):
        CandidateGateConfig(event_horizon=0)
    with pytest.raises(ValueError, match="quantity_gate_fraction"):
        CandidateGateConfig(quantity_gate_fraction=math.inf)
    with pytest.raises(ValueError, match="limit_price_gate_ticks"):
        CandidateGateConfig(limit_price_gate_ticks=1.5)
    with pytest.raises(ValueError, match="response_lookback_seconds"):
        CandidateGateConfig(response_lookback_seconds=0)


def test_calibration_wall_gate_uses_exact_inclusive_integer_nanoseconds():
    horizon = seconds_to_nanoseconds(3.11)

    assert horizon == 3_110_000_000
    assert inclusive_wall_time_gate_ns(10_000_000_000, 13_109_999_999, horizon)
    assert inclusive_wall_time_gate_ns(10_000_000_000, 13_110_000_000, horizon)
    assert not inclusive_wall_time_gate_ns(
        10_000_000_000, 13_110_000_001, horizon
    )
    assert inclusive_wall_time_gate_ns(10_000_000_000, 6_890_000_000, horizon)
    assert not inclusive_wall_time_gate_ns(
        10_000_000_000, 6_889_999_999, horizon
    )


def test_candidate_gate_config_exposes_canonical_nanosecond_horizon():
    config = CandidateGateConfig(pair_horizon_seconds=3.11, event_horizon=None)

    assert config.pair_horizon_nanoseconds == 3_110_000_000
    assert config.event_horizon is None


def test_non_marketable_limit_replacement_uses_literal_tick_lane():
    accepted = evaluate_price_gate(
        side="B",
        cancel_ord_type="L",
        replacement_ord_type="L",
        cancel_price_tick=100,
        replacement_price_tick=102,
        replacement_best_opponent_tick_pre=105,
        replacement_effective_price_tick_pre=None,
        limit_price_gate_ticks=2,
        raw_units_per_tick=1,
    )
    rejected = evaluate_price_gate(
        side="B",
        cancel_ord_type="L",
        replacement_ord_type="L",
        cancel_price_tick=100,
        replacement_price_tick=103,
        replacement_best_opponent_tick_pre=105,
        replacement_effective_price_tick_pre=None,
        limit_price_gate_ticks=2,
        raw_units_per_tick=1,
    )

    assert accepted.lane == "limit_tick"
    assert accepted.accepted is True
    assert accepted.distance_ticks == 2
    assert math.isnan(accepted.marketability)
    assert accepted.rejection_reason is None
    assert rejected.lane == "limit_tick"
    assert rejected.accepted is False
    assert rejected.distance_ticks == 3
    assert rejected.rejection_reason == "limit_tick_distance_exceeds_gate"


def test_raw_price_gap_is_normalized_before_gate_and_marketability() -> None:
    rejected_at_zero = evaluate_price_gate(
        side="B",
        cancel_ord_type="L",
        replacement_ord_type="L",
        cancel_price_tick=100000,
        replacement_price_tick=100100,
        replacement_best_opponent_tick_pre=100500,
        replacement_effective_price_tick_pre=None,
        limit_price_gate_ticks=0,
        raw_units_per_tick=100,
    )
    accepted_at_one = evaluate_price_gate(
        side="B",
        cancel_ord_type="L",
        replacement_ord_type="L",
        cancel_price_tick=100000,
        replacement_price_tick=100100,
        replacement_best_opponent_tick_pre=100500,
        replacement_effective_price_tick_pre=None,
        limit_price_gate_ticks=1,
        raw_units_per_tick=100,
    )
    special = evaluate_price_gate(
        side="B",
        cancel_ord_type="M",
        replacement_ord_type="L",
        cancel_price_tick=100000,
        replacement_price_tick=100000,
        replacement_best_opponent_tick_pre=100100,
        replacement_effective_price_tick_pre=None,
        limit_price_gate_ticks=1,
        raw_units_per_tick=100,
        marketability_theta_ticks=2,
    )
    assert rejected_at_zero.distance_ticks == 1
    assert rejected_at_zero.accepted is False
    assert accepted_at_one.distance_ticks == 1
    assert accepted_at_one.accepted is True
    assert special.marketability == pytest.approx(math.exp(-1 / 2))


def test_observable_special_lane_survives_marketability_float_underflow() -> None:
    result = evaluate_price_gate(
        side="B",
        cancel_ord_type="M",
        replacement_ord_type="L",
        cancel_price_tick=100_000,
        replacement_price_tick=100_000,
        replacement_best_opponent_tick_pre=200_000,
        replacement_effective_price_tick_pre=None,
        limit_price_gate_ticks=10,
        raw_units_per_tick=100,
    )

    assert result.lane == "special_or_marketable"
    assert result.accepted is True
    assert result.marketability == math.ulp(0.0)
    assert result.rejection_reason is None


@pytest.mark.parametrize(
    (
        "cancel_ord_type",
        "replacement_ord_type",
        "replacement_price_tick",
        "opponent_tick",
        "effective_tick",
        "expected_marketability",
    ),
    [
        ("L", "L", 105, 105, None, 1.0),
        ("L", "M", 0, None, None, 1.0),
        ("L", "U", 0, 105, 105, 1.0),
        ("M", "L", 102, 105, None, math.exp(-3.0)),
    ],
)
def test_special_or_marketable_lane_uses_causal_marketability(
    cancel_ord_type,
    replacement_ord_type,
    replacement_price_tick,
    opponent_tick,
    effective_tick,
    expected_marketability,
):
    result = evaluate_price_gate(
        side="B",
        cancel_ord_type=cancel_ord_type,
        replacement_ord_type=replacement_ord_type,
        cancel_price_tick=100,
        replacement_price_tick=replacement_price_tick,
        replacement_best_opponent_tick_pre=opponent_tick,
        replacement_effective_price_tick_pre=effective_tick,
        limit_price_gate_ticks=0,
        raw_units_per_tick=1,
    )

    assert result.lane == "special_or_marketable"
    assert result.accepted is True
    assert math.isnan(result.distance_ticks)
    assert result.marketability == pytest.approx(expected_marketability)
    assert result.rejection_reason is None


def test_special_lane_fails_closed_when_effective_price_is_unobservable():
    result = evaluate_price_gate(
        side="S",
        cancel_ord_type="L",
        replacement_ord_type="U",
        cancel_price_tick=100,
        replacement_price_tick=0,
        replacement_best_opponent_tick_pre=99,
        replacement_effective_price_tick_pre=None,
        limit_price_gate_ticks=10,
        raw_units_per_tick=1,
    )

    assert result.lane == "special_or_marketable"
    assert result.accepted is False
    assert result.rejection_reason == "replacement_marketability_unobservable"


def test_non_marketable_limit_has_no_hard_gate_when_threshold_is_none():
    result = evaluate_price_gate(
        side="S",
        cancel_ord_type="L",
        replacement_ord_type="L",
        cancel_price_tick=100,
        replacement_price_tick=100,
        replacement_best_opponent_tick_pre=99,
        replacement_effective_price_tick_pre=None,
        limit_price_gate_ticks=None,
        raw_units_per_tick=1,
    )

    assert result.lane == "limit_tick"
    assert result.accepted is True
    assert result.distance_ticks == 0
    assert result.rejection_reason is None
