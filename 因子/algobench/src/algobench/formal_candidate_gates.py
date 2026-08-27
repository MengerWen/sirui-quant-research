"""Pure, fail-closed candidate-gate semantics for the open3m study."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from numbers import Integral

from .formal_primitives import marketability
from .formal_price_units import raw_gap_to_ticks


LIMIT_TICK_LANE = "limit_tick"
SPECIAL_MARKETABLE_LANE = "special_or_marketable"
QUANTITY_CANCELLED_REFERENCE = "cancelled"
QUANTITY_RESIDUAL_REFERENCE = "residual"
_RECOGNISED_ORDER_TYPES = frozenset({"L", "M", "U"})
NANOSECONDS_PER_SECOND = 1_000_000_000


@dataclass(frozen=True)
class CandidateGateConfig:
    pair_horizon_seconds: float = 3.0
    event_horizon: int | None = None
    quantity_gate_fraction: float | None = None
    limit_price_gate_ticks: int | None = None
    response_lookback_seconds: float = 1.0

    def __post_init__(self) -> None:
        pair_horizon = _positive_finite(
            self.pair_horizon_seconds,
            "pair_horizon_seconds",
        )
        pair_horizon_ns = seconds_to_nanoseconds(pair_horizon)
        response_lookback = _positive_finite(
            self.response_lookback_seconds,
            "response_lookback_seconds",
        )
        event_horizon = self.event_horizon
        if event_horizon is not None and (
            isinstance(event_horizon, bool)
            or not isinstance(event_horizon, Integral)
            or int(event_horizon) <= 0
        ):
            raise ValueError("event_horizon must be a positive integer or None")
        quantity_gate = _optional_non_negative_finite(
            self.quantity_gate_fraction,
            "quantity_gate_fraction",
        )
        price_gate = self.limit_price_gate_ticks
        if price_gate is not None and (
            isinstance(price_gate, bool)
            or not isinstance(price_gate, Integral)
            or int(price_gate) < 0
        ):
            raise ValueError(
                "limit_price_gate_ticks must be a non-negative integer or None"
            )
        object.__setattr__(
            self,
            "pair_horizon_seconds",
            pair_horizon_ns / NANOSECONDS_PER_SECOND,
        )
        object.__setattr__(self, "response_lookback_seconds", response_lookback)
        object.__setattr__(
            self,
            "event_horizon",
            None if event_horizon is None else int(event_horizon),
        )
        object.__setattr__(self, "quantity_gate_fraction", quantity_gate)
        object.__setattr__(
            self,
            "limit_price_gate_ticks",
            None if price_gate is None else int(price_gate),
        )

    @property
    def config_hash(self) -> str:
        encoded = json.dumps(
            asdict(self),
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @property
    def pair_horizon_nanoseconds(self) -> int:
        return seconds_to_nanoseconds(self.pair_horizon_seconds)


@dataclass(frozen=True)
class QuantityGateResult:
    fraction: float
    log_distance: float
    reference: str | None


@dataclass(frozen=True)
class PriceGateResult:
    lane: str | None
    accepted: bool
    distance_ticks: float
    marketability: float
    marketability_tick_gap: float
    rejection_reason: str | None


def seconds_to_nanoseconds(value: object) -> int:
    """Convert a positive seconds contract to an exact integer nanosecond."""

    numeric = _positive_finite(value, "seconds")
    try:
        scaled = Decimal(str(numeric)) * NANOSECONDS_PER_SECOND
    except InvalidOperation as exc:
        raise ValueError("seconds must resolve to integer nanoseconds") from exc
    integral = scaled.to_integral_value()
    if scaled != integral:
        raise ValueError("seconds must resolve to integer nanoseconds")
    return int(integral)


def inclusive_wall_time_gate_ns(
    cancel_ts_ns: object,
    replacement_submit_ts_ns: object,
    horizon_ns: object,
) -> bool:
    """Apply the closed wall-clock gate without floating-point conversion."""

    values = (cancel_ts_ns, replacement_submit_ts_ns, horizon_ns)
    if any(isinstance(value, bool) or not isinstance(value, Integral) for value in values):
        raise TypeError("wall-clock gate inputs must be integer nanoseconds")
    horizon = int(horizon_ns)
    if horizon < 0:
        raise ValueError("wall-clock horizon must be non-negative")
    return abs(int(replacement_submit_ts_ns) - int(cancel_ts_ns)) <= horizon


def symmetric_ratio_distance(first: object, second: object) -> float:
    """Return ``max(a,b)/min(a,b)-1``, or infinity for invalid inputs."""

    left = _coerce_positive_or_none(first)
    right = _coerce_positive_or_none(second)
    if left is None or right is None:
        return math.inf
    return max(left, right) / min(left, right) - 1.0


def symmetric_ratio_within_fraction(
    first: object,
    second: object,
    maximum_fraction: object,
) -> bool:
    """Compare the ratio boundary without rounding the displayed distance."""

    left = _coerce_positive_or_none(first)
    right = _coerce_positive_or_none(second)
    maximum = _optional_non_negative_finite(
        maximum_fraction,
        "maximum_fraction",
    )
    if left is None or right is None or maximum is None:
        return False
    smaller = min(left, right)
    larger = max(left, right)
    return larger <= smaller * (1.0 + maximum)


def quantity_gate_distances(
    replacement_qty: object,
    cancel_event_qty: object,
    cancel_remaining_before: object,
) -> QuantityGateResult:
    """Use the closer cancelled/residual reference with a stable tie-break."""

    replacement = _coerce_positive_or_none(replacement_qty)
    if replacement is None:
        return QuantityGateResult(math.inf, math.inf, None)

    cancelled = _coerce_positive_or_none(cancel_event_qty)
    residual = _coerce_positive_or_none(cancel_remaining_before)
    cancelled_fraction = symmetric_ratio_distance(replacement, cancelled)
    residual_fraction = symmetric_ratio_distance(replacement, residual)

    if math.isinf(cancelled_fraction) and math.isinf(residual_fraction):
        return QuantityGateResult(math.inf, math.inf, None)
    if cancelled_fraction <= residual_fraction:
        reference = QUANTITY_CANCELLED_REFERENCE
        selected = cancelled
        fraction = cancelled_fraction
    else:
        reference = QUANTITY_RESIDUAL_REFERENCE
        selected = residual
        fraction = residual_fraction
    if selected is None:
        return QuantityGateResult(math.inf, math.inf, None)
    return QuantityGateResult(
        fraction=fraction,
        log_distance=abs(math.log(replacement / selected)),
        reference=reference,
    )


def evaluate_price_gate(
    *,
    side: object,
    cancel_ord_type: object,
    replacement_ord_type: object,
    cancel_price_tick: object,
    replacement_price_tick: object,
    replacement_best_opponent_tick_pre: object | None,
    replacement_effective_price_tick_pre: object | None,
    limit_price_gate_ticks: int | None,
    raw_units_per_tick: int,
    marketability_theta_ticks: float = 1.0,
) -> PriceGateResult:
    """Classify and evaluate the ordinary/special causal price gate."""

    normalised_side = _normalise_side(side)
    old_kind = _normalise_order_type(cancel_ord_type)
    new_kind = _normalise_order_type(replacement_ord_type)
    if normalised_side is None:
        return _rejected_price_result(None, "unrecognised_side")
    if old_kind is None or new_kind is None:
        return _rejected_price_result(None, "unrecognised_order_type")

    if new_kind == "M":
        return PriceGateResult(
            lane=SPECIAL_MARKETABLE_LANE,
            accepted=True,
            distance_ticks=math.nan,
            marketability=1.0,
            marketability_tick_gap=0.0,
            rejection_reason=None,
        )

    opponent = _coerce_positive_or_none(replacement_best_opponent_tick_pre)
    replacement_price = _coerce_positive_or_none(replacement_price_tick)
    effective_price = (
        replacement_price
        if new_kind == "L"
        else _coerce_positive_or_none(replacement_effective_price_tick_pre)
    )
    if opponent is None or effective_price is None:
        lane = (
            SPECIAL_MARKETABLE_LANE
            if new_kind == "U" or old_kind != new_kind
            else None
        )
        return _rejected_price_result(
            lane,
            "replacement_marketability_unobservable",
        )

    immediately_marketable = (
        effective_price >= opponent
        if normalised_side == "B"
        else effective_price <= opponent
    )
    special_lane = (
        old_kind != new_kind
        or new_kind == "U"
        or immediately_marketable
    )
    if special_lane:
        replacement_marketability = marketability(
            normalised_side,
            new_kind,
            replacement_price if replacement_price is not None else 0.0,
            opponent_best_tick_pre=opponent,
            effective_price_tick_pre=(
                effective_price if new_kind == "U" else None
            ),
            tick_size=raw_units_per_tick,
            theta_ticks=marketability_theta_ticks,
        )
        if not math.isfinite(replacement_marketability) or not (
            0.0 < replacement_marketability <= 1.0
        ):
            return _rejected_price_result(
                SPECIAL_MARKETABLE_LANE,
                "replacement_marketability_unobservable",
            )
        return PriceGateResult(
            lane=SPECIAL_MARKETABLE_LANE,
            accepted=True,
            distance_ticks=math.nan,
            marketability=replacement_marketability,
            marketability_tick_gap=raw_gap_to_ticks(
                (
                    max(opponent - effective_price, 0.0)
                    if normalised_side == "B"
                    else max(effective_price - opponent, 0.0)
                ),
                raw_units_per_tick,
                absolute=True,
            ),
            rejection_reason=None,
        )

    old_price = _coerce_positive_or_none(cancel_price_tick)
    if old_price is None or replacement_price is None:
        return _rejected_price_result(
            LIMIT_TICK_LANE,
            "limit_tick_price_unobservable",
        )
    distance = raw_gap_to_ticks(
        replacement_price - old_price,
        raw_units_per_tick,
        absolute=True,
    )
    if limit_price_gate_ticks is None:
        return PriceGateResult(
            lane=LIMIT_TICK_LANE,
            accepted=True,
            distance_ticks=distance,
            marketability=math.nan,
            marketability_tick_gap=math.nan,
            rejection_reason=None,
        )
    if (
        isinstance(limit_price_gate_ticks, bool)
        or not isinstance(limit_price_gate_ticks, Integral)
        or int(limit_price_gate_ticks) < 0
    ):
        raise ValueError(
            "limit_price_gate_ticks must be a non-negative integer or None"
        )
    accepted = distance <= int(limit_price_gate_ticks)
    return PriceGateResult(
        lane=LIMIT_TICK_LANE,
        accepted=accepted,
        distance_ticks=distance,
        marketability=math.nan,
        marketability_tick_gap=math.nan,
        rejection_reason=(
            None if accepted else "limit_tick_distance_exceeds_gate"
        ),
    )


def _rejected_price_result(
    lane: str | None,
    reason: str,
) -> PriceGateResult:
    return PriceGateResult(
        lane=lane,
        accepted=False,
        distance_ticks=math.nan,
        marketability=math.nan,
        marketability_tick_gap=math.nan,
        rejection_reason=reason,
    )


def _normalise_side(value: object) -> str | None:
    text = str(value).strip().upper()
    if text in {"B", "BUY"}:
        return "B"
    if text in {"S", "SELL"}:
        return "S"
    return None


def _normalise_order_type(value: object) -> str | None:
    text = str(value).strip().upper()
    return text if text in _RECOGNISED_ORDER_TYPES else None


def _coerce_positive_or_none(value: object) -> float | None:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric) or numeric <= 0.0:
        return None
    return numeric


def _positive_finite(value: object, name: str) -> float:
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be positive and finite") from exc
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError(f"{name} must be positive and finite")
    return numeric


def _optional_non_negative_finite(
    value: object | None,
    name: str,
) -> float | None:
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be non-negative and finite or None") from exc
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(f"{name} must be non-negative and finite or None")
    return numeric
