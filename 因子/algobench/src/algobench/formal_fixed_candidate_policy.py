"""Canonical fixed candidate policy for the 2026Q2 open3m study."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import math

from .formal_candidate_gates import (
    LIMIT_TICK_LANE,
    SPECIAL_MARKETABLE_LANE,
    evaluate_price_gate,
    quantity_gate_distances,
    symmetric_ratio_within_fraction,
)


FIXED_CANDIDATE_POLICY_SCHEMA_VERSION = "fixed_candidate_policy_v1"
PRICE_SEMANTICS_VERSION = "continuous_price_no_hard_gate_v1"
PAIR_CANDIDATE_SCHEMA_VERSION = "pair_candidates_v5"


@dataclass(frozen=True)
class FixedCandidatePolicy:
    """Immutable user-approved eligibility policy, not a calibrated model."""

    schema_version: str = field(
        default=FIXED_CANDIDATE_POLICY_SCHEMA_VERSION,
        init=False,
    )
    quantity_gate_mode: str = field(
        default="symmetric_fraction_hard_gate",
        init=False,
    )
    quantity_gate_fraction: float = field(default=0.10, init=False)
    quantity_reference: str = field(
        default="best_of_cancelled_or_residual",
        init=False,
    )
    ordinary_price_hard_gate: bool = field(default=False, init=False)
    price_semantics_version: str = field(
        default=PRICE_SEMANTICS_VERSION,
        init=False,
    )
    provenance: str = field(
        default="user_approved_fixed_policy",
        init=False,
    )

    @property
    def policy_hash(self) -> str:
        encoded = json.dumps(
            asdict(self),
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


FIXED_CANDIDATE_POLICY = FixedCandidatePolicy()


@dataclass(frozen=True)
class FixedCandidatePolicyResult:
    quantity_distance_fraction: float
    quantity_log_distance: float
    quantity_evidence_observable: bool
    quantity_eligible: bool
    quantity_rejection_reason: str | None
    selected_quantity_source: str | None
    price_lane: str | None
    ordinary_price_distance_ticks: float
    ordinary_price_evidence_observable: bool
    price_hard_gate_applied: bool
    special_marketability_tick_gap: float
    special_marketability_observable: bool
    special_marketability: float
    candidate_accepted_before_overlap: bool
    candidate_rejection_reason: str | None
    candidate_policy_schema_version: str
    candidate_policy_hash: str


def evaluate_fixed_candidate_policy(
    *,
    replacement_qty: object,
    cancel_event_qty: object,
    cancel_remaining_before: object,
    side: object,
    cancel_ord_type: object,
    replacement_ord_type: object,
    cancel_price_raw: object,
    replacement_price_raw: object,
    replacement_best_opponent_raw_pre: object | None,
    replacement_effective_price_raw_pre: object | None,
    raw_units_per_tick: int,
    policy: FixedCandidatePolicy = FIXED_CANDIDATE_POLICY,
) -> FixedCandidatePolicyResult:
    """Evaluate quantity and price evidence before lifecycle overlap."""

    if not isinstance(policy, FixedCandidatePolicy):
        raise TypeError("policy must be a FixedCandidatePolicy")
    quantity = quantity_gate_distances(
        replacement_qty,
        cancel_event_qty,
        cancel_remaining_before,
    )
    quantity_observable = (
        quantity.reference is not None
        and math.isfinite(quantity.fraction)
        and math.isfinite(quantity.log_distance)
    )
    selected_reference = (
        cancel_event_qty
        if quantity.reference == "cancelled"
        else cancel_remaining_before
    )
    quantity_eligible = quantity_observable and symmetric_ratio_within_fraction(
        replacement_qty,
        selected_reference,
        policy.quantity_gate_fraction,
    )
    quantity_reason = (
        None
        if quantity_eligible
        else "quantity_unobservable"
        if not quantity_observable
        else "quantity_distance"
    )

    price = evaluate_price_gate(
        side=side,
        cancel_ord_type=cancel_ord_type,
        replacement_ord_type=replacement_ord_type,
        cancel_price_tick=cancel_price_raw,
        replacement_price_tick=replacement_price_raw,
        replacement_best_opponent_tick_pre=(
            replacement_best_opponent_raw_pre
        ),
        replacement_effective_price_tick_pre=(
            replacement_effective_price_raw_pre
        ),
        limit_price_gate_ticks=None,
        raw_units_per_tick=raw_units_per_tick,
    )
    ordinary = price.lane == LIMIT_TICK_LANE
    special = price.lane == SPECIAL_MARKETABLE_LANE
    ordinary_observable = (
        ordinary
        and price.accepted
        and math.isfinite(price.distance_ticks)
        and price.distance_ticks >= 0.0
    )
    special_observable = (
        special
        and price.accepted
        and math.isfinite(price.marketability)
        and 0.0 < price.marketability <= 1.0
        and math.isfinite(price.marketability_tick_gap)
        and price.marketability_tick_gap >= 0.0
    )
    price_accepted = ordinary_observable or special_observable
    if quantity_reason is not None:
        rejection_reason = quantity_reason
    elif price_accepted:
        rejection_reason = None
    elif ordinary:
        rejection_reason = "ordinary_price_unobservable"
    else:
        rejection_reason = "special_price_unobservable"
    return FixedCandidatePolicyResult(
        quantity_distance_fraction=quantity.fraction,
        quantity_log_distance=quantity.log_distance,
        quantity_evidence_observable=quantity_observable,
        quantity_eligible=quantity_eligible,
        quantity_rejection_reason=quantity_reason,
        selected_quantity_source=quantity.reference,
        price_lane=(
            "ordinary_limit"
            if ordinary
            else "special_or_marketable"
            if special
            else None
        ),
        ordinary_price_distance_ticks=(
            price.distance_ticks if ordinary else math.nan
        ),
        ordinary_price_evidence_observable=ordinary_observable,
        price_hard_gate_applied=False,
        special_marketability_tick_gap=(
            price.marketability_tick_gap if special else math.nan
        ),
        special_marketability_observable=special_observable,
        special_marketability=price.marketability,
        candidate_accepted_before_overlap=(
            quantity_eligible and price_accepted
        ),
        candidate_rejection_reason=rejection_reason,
        candidate_policy_schema_version=policy.schema_version,
        candidate_policy_hash=policy.policy_hash,
    )
