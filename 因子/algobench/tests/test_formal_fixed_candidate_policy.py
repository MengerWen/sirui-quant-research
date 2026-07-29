from __future__ import annotations

import math

import pytest

from algobench.formal_fixed_candidate_policy import (
    FIXED_CANDIDATE_POLICY_SCHEMA_VERSION,
    FixedCandidatePolicy,
    evaluate_fixed_candidate_policy,
)


def _ordinary(**overrides):
    values = {
        "replacement_qty": 1000,
        "cancel_event_qty": 1000,
        "cancel_remaining_before": 800,
        "side": "B",
        "cancel_ord_type": "L",
        "replacement_ord_type": "L",
        "cancel_price_raw": 100_000,
        "replacement_price_raw": 101_100,
        "replacement_best_opponent_raw_pre": 102_000,
        "replacement_effective_price_raw_pre": None,
        "raw_units_per_tick": 100,
    }
    values.update(overrides)
    return evaluate_fixed_candidate_policy(**values)


def test_fixed_policy_identity_is_immutable_and_fully_hashed():
    policy = FixedCandidatePolicy()

    assert policy.schema_version == FIXED_CANDIDATE_POLICY_SCHEMA_VERSION
    assert policy.quantity_gate_fraction == 0.10
    assert policy.quantity_gate_mode == "symmetric_fraction_hard_gate"
    assert policy.quantity_reference == "best_of_cancelled_or_residual"
    assert policy.ordinary_price_hard_gate is False
    assert policy.price_semantics_version == "continuous_price_no_hard_gate_v1"
    assert len(policy.policy_hash) == 64
    with pytest.raises((AttributeError, TypeError)):
        policy.quantity_gate_fraction = 0.20  # type: ignore[misc]


@pytest.mark.parametrize(
    ("replacement", "expected"),
    [
        (1100, True),
        (1101, False),
        (910, True),
        (900, False),
    ],
)
def test_exact_ten_percent_quantity_boundaries(replacement, expected):
    result = _ordinary(
        replacement_qty=replacement,
        cancel_event_qty=1000,
        cancel_remaining_before=None,
    )

    assert result.quantity_eligible is expected
    assert result.candidate_accepted_before_overlap is expected
    assert result.selected_quantity_source == "cancelled"


def test_quantity_uses_closest_valid_reference_and_stable_cancelled_tie():
    closer_residual = _ordinary(
        replacement_qty=1000,
        cancel_event_qty=500,
        cancel_remaining_before=1050,
    )
    tied = _ordinary(
        replacement_qty=1000,
        cancel_event_qty=800,
        cancel_remaining_before=1250,
    )

    assert closer_residual.selected_quantity_source == "residual"
    assert closer_residual.quantity_distance_fraction == pytest.approx(0.05)
    assert tied.selected_quantity_source == "cancelled"


@pytest.mark.parametrize(
    ("replacement", "cancelled", "residual"),
    [
        (0, 1000, 1000),
        (math.nan, 1000, 1000),
        (1000, 0, math.inf),
        (1000, None, math.nan),
    ],
)
def test_quantity_unobservable_fails_closed(replacement, cancelled, residual):
    result = _ordinary(
        replacement_qty=replacement,
        cancel_event_qty=cancelled,
        cancel_remaining_before=residual,
    )

    assert result.quantity_evidence_observable is False
    assert result.quantity_eligible is False
    assert result.candidate_accepted_before_overlap is False
    assert result.candidate_rejection_reason == "quantity_unobservable"


def test_observable_ordinary_price_above_ten_ticks_remains_a_candidate():
    result = _ordinary()

    assert result.price_lane == "ordinary_limit"
    assert result.ordinary_price_evidence_observable is True
    assert result.ordinary_price_distance_ticks == 11
    assert result.price_hard_gate_applied is False
    assert result.candidate_accepted_before_overlap is True
    assert result.candidate_rejection_reason is None


def test_missing_ordinary_price_evidence_still_fails_closed():
    result = _ordinary(cancel_price_raw=None)

    assert result.ordinary_price_evidence_observable is False
    assert result.candidate_accepted_before_overlap is False
    assert result.candidate_rejection_reason == "ordinary_price_unobservable"


def test_special_lane_retains_auditable_tick_gap_and_marketability():
    result = _ordinary(
        cancel_ord_type="M",
        replacement_price_raw=100_000,
        replacement_best_opponent_raw_pre=100_500,
    )

    assert result.price_lane == "special_or_marketable"
    assert result.special_marketability_observable is True
    assert result.special_marketability_tick_gap == 5
    assert result.special_marketability == pytest.approx(math.exp(-5.0))
    assert result.candidate_accepted_before_overlap is True


def test_market_order_has_unit_marketability_and_requires_quantity_gate():
    result = _ordinary(
        replacement_qty=1200,
        replacement_ord_type="M",
        replacement_price_raw=0,
        replacement_best_opponent_raw_pre=None,
    )

    assert result.special_marketability == 1.0
    assert result.quantity_eligible is False
    assert result.candidate_accepted_before_overlap is False
    assert result.candidate_rejection_reason == "quantity_distance"
