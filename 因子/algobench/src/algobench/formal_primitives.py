"""Pure PLAN §3.1-§3.8 soft-score building blocks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
import math
from numbers import Real, Integral
from typing import Hashable, Iterable, Iterator

import numpy as np
import pandas as pd

try:
    from numba import njit
except ImportError:  # pragma: no cover - developer environments without Numba.
    njit = None

from .formal_evaluation_specs import FactorWindowSpec, default_factor_window_spec


EVIDENCE_START = time(9, 30)
EVIDENCE_END = time(10, 30)
_DEFAULT_WINDOW_SPEC = default_factor_window_spec()
DEFAULT_RAGGED_PAIR_BATCH = 250_000


def _ragged_window_pairs(starts: np.ndarray, stops: np.ndarray, *,
        max_pairs: int = DEFAULT_RAGGED_PAIR_BATCH) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    if max_pairs <= 0:
        raise ValueError("max_pairs must be positive")
    starts = np.asarray(starts, dtype=np.int64)
    stops = np.asarray(stops, dtype=np.int64)
    if starts.shape != stops.shape or starts.ndim != 1:
        raise ValueError("starts and stops must be one-dimensional arrays of equal length")
    counts = stops - starts
    if np.any(counts < 0):
        raise ValueError("window stop cannot precede its start")
    cumulative = np.cumsum(counts, dtype=np.int64)
    preceding = np.r_[np.int64(0), cumulative[:-1]]
    total = int(cumulative[-1]) if len(cumulative) else 0
    for begin in range(0, total, max_pairs):
        end = min(begin + max_pairs, total)
        first = int(np.searchsorted(cumulative, begin, side="right"))
        last = int(np.searchsorted(cumulative, end - 1, side="right")) + 1
        lengths = np.minimum(cumulative[first:last], end) - np.maximum(preceding[first:last], begin)
        episode_positions = np.repeat(np.arange(first, last, dtype=np.int64), lengths)
        order_positions = np.arange(begin, end, dtype=np.int64) + np.repeat(
            starts[first:last] - preceding[first:last], lengths)
        yield episode_positions, order_positions


def _exponential_array_impl(values):
    result = np.empty(len(values), dtype=np.float64)
    for position in range(len(values)):
        result[position] = math.exp(values[position])
    return result


_exponential_array_kernel = (
    njit(cache=True)(_exponential_array_impl) if njit is not None
    else _exponential_array_impl
)


def exponential_array_exact(values: np.ndarray) -> np.ndarray:
    """Evaluate the scalar libm exponential in a compiled array loop."""
    values = np.asarray(values, dtype=np.float64)
    return _exponential_array_kernel(values.ravel()).reshape(values.shape)


@dataclass(frozen=True)
class TimeKernels:
    wall_seconds: float
    event_count: float
    activity_count: float
    wall: float
    event: float
    activity: float
    hybrid: float
    within_boundary: bool


@dataclass(frozen=True)
class ActivityRateBucket:
    """One fixed intraday segment of a strict-prior-day rate schedule."""

    start: time
    end: time
    events_per_second: float

    def __post_init__(self) -> None:
        if not isinstance(self.start, time) or not isinstance(self.end, time):
            raise TypeError("activity bucket start/end must be datetime.time values")
        if self.start >= self.end:
            raise ValueError("activity bucket start must be before end")
        object.__setattr__(
            self,
            "events_per_second",
            _non_negative(self.events_per_second, "events_per_second"),
        )


@dataclass(frozen=True)
class LifecycleFractions:
    cancel_fraction: float
    execution_fraction: float
    unfilled_fraction: float

    @property
    def C(self) -> float:
        return self.cancel_fraction

    @property
    def E(self) -> float:
        return self.execution_fraction

    @property
    def U(self) -> float:
        return self.unfilled_fraction


def sat(x: float, *, c: float) -> float:
    """Return ``1-exp(-x/c)`` for non-negative evidence ``x``."""

    value = _finite(x, "x")
    scale = _positive(c, "c")
    if value < 0:
        raise ValueError("x must be non-negative")
    return 1.0 - math.exp(-value / scale)


def same_hard_boundary(
    start: object,
    end: object,
    *,
    segment_id_start: Hashable | None = None,
    segment_id_end: Hashable | None = None,
    window_spec: FactorWindowSpec | None = None,
) -> bool:
    """Whether two events may be connected inside one formal trading segment."""

    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    if pd.isna(start_ts) or pd.isna(end_ts):
        return False
    if start_ts.normalize() != end_ts.normalize():
        return False
    window = _factor_window_spec(window_spec)
    if not (
        _inside_evidence_window(start_ts, window)
        and _inside_evidence_window(end_ts, window)
    ):
        return False
    if (segment_id_start is None) != (segment_id_end is None):
        return False
    if segment_id_start is not None and segment_id_start != segment_id_end:
        return False
    return True


def wall_time_distance(
    start: object,
    end: object,
    *,
    segment_id_start: Hashable | None = None,
    segment_id_end: Hashable | None = None,
    window_spec: FactorWindowSpec | None = None,
) -> float:
    """Absolute wall-clock seconds, or infinity across a hard boundary."""

    if not same_hard_boundary(
        start,
        end,
        segment_id_start=segment_id_start,
        segment_id_end=segment_id_end,
        window_spec=window_spec,
    ):
        return math.inf
    return abs((pd.Timestamp(end) - pd.Timestamp(start)).total_seconds())


def event_time_distance(seq_start: int, seq_end: int, *, same_boundary: bool = True) -> float:
    """Count messages strictly between two channel sequence numbers."""

    if not same_boundary:
        return math.inf
    first = _integer(seq_start, "seq_start")
    second = _integer(seq_end, "seq_end")
    return float(max(abs(second - first) - 1, 0))


def activity_time_distance(
    start: object,
    end: object,
    *,
    historical_activity_rate: Real | Iterable[ActivityRateBucket],
    segment_id_start: Hashable | None = None,
    segment_id_end: Hashable | None = None,
    window_spec: FactorWindowSpec | None = None,
) -> float:
    """Return PLAN ``Delta tau = integral lambda(u) du`` over prior-day rates."""

    if not same_hard_boundary(
        start,
        end,
        segment_id_start=segment_id_start,
        segment_id_end=segment_id_end,
        window_spec=window_spec,
    ):
        return math.inf
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    left, right = sorted((start_ts, end_ts))
    wall_seconds = (right - left).total_seconds()
    if isinstance(historical_activity_rate, Real):
        return wall_seconds * _non_negative(
            historical_activity_rate, "historical_activity_rate"
        )

    try:
        buckets = tuple(historical_activity_rate)
    except TypeError as exc:
        raise TypeError(
            "historical_activity_rate must be a non-negative scalar or ActivityRateBucket iterable"
        ) from exc
    if not buckets or not all(isinstance(bucket, ActivityRateBucket) for bucket in buckets):
        raise TypeError(
            "historical_activity_rate schedule must contain ActivityRateBucket values"
        )
    dated = sorted(
        (
            pd.Timestamp(datetime.combine(left.date(), bucket.start)),
            pd.Timestamp(datetime.combine(left.date(), bucket.end)),
            bucket.events_per_second,
        )
        for bucket in buckets
    )
    cursor = left
    total = 0.0
    for bucket_start, bucket_end, rate in dated:
        overlap_start = max(left, bucket_start)
        overlap_end = min(right, bucket_end)
        if overlap_end <= overlap_start:
            continue
        if overlap_start > cursor:
            raise ValueError("historical activity schedule does not cover the full interval")
        if overlap_start < cursor:
            raise ValueError("historical activity schedule contains overlapping buckets")
        total += (overlap_end - overlap_start).total_seconds() * rate
        cursor = overlap_end
    if cursor < right:
        raise ValueError("historical activity schedule does not cover the full interval")
    return total


def stretched_exponential_kernel(distance: float, *, theta: float, p: float = 1.0) -> float:
    """Return ``exp(-((distance/theta)**p))`` for a finite distance."""

    scale = _positive(theta, "theta")
    power = _positive(p, "p")
    value = float(distance)
    if math.isinf(value):
        return 0.0
    value = _finite(value, "distance")
    if value < 0:
        raise ValueError("distance must be non-negative")
    return math.exp(-((value / scale) ** power))


def time_kernels(
    start: object,
    end: object,
    seq_start: int,
    seq_end: int,
    *,
    theta_wall_seconds: float,
    theta_events: float,
    theta_activity: float | None = None,
    p: float = 1.0,
    segment_id_start: Hashable | None = None,
    segment_id_end: Hashable | None = None,
    historical_activity_rate: object | None = None,
    window_spec: FactorWindowSpec | None = None,
) -> TimeKernels:
    """Return wall/event/activity kernels without using current-day rates."""
    within = same_hard_boundary(
        start,
        end,
        segment_id_start=segment_id_start,
        segment_id_end=segment_id_end,
        window_spec=window_spec,
    )
    wall_distance = wall_time_distance(
        start,
        end,
        segment_id_start=segment_id_start,
        segment_id_end=segment_id_end,
        window_spec=window_spec,
    )
    event_distance = event_time_distance(seq_start, seq_end, same_boundary=within)
    activity_distance = (
        activity_time_distance(
            start,
            end,
            historical_activity_rate=historical_activity_rate,
            segment_id_start=segment_id_start,
            segment_id_end=segment_id_end,
            window_spec=window_spec,
        )
        if historical_activity_rate is not None
        else math.nan
    )
    wall = stretched_exponential_kernel(wall_distance, theta=theta_wall_seconds, p=p)
    event = stretched_exponential_kernel(event_distance, theta=theta_events, p=p)
    activity = (
        stretched_exponential_kernel(
            activity_distance,
            theta=theta_events if theta_activity is None else theta_activity,
            p=p,
        )
        if historical_activity_rate is not None
        else math.nan
    )
    return TimeKernels(
        wall_seconds=wall_distance,
        event_count=event_distance,
        activity_count=activity_distance,
        wall=wall,
        event=event,
        activity=activity,
        hybrid=math.sqrt(wall * event),
        within_boundary=within,
    )


def lifecycle_fractions(
    *, submit_qty: int, traded_qty: int, cancelled_qty: int
) -> LifecycleFractions:
    """Return PLAN C/E/U without clipping an invalid quantity ledger."""

    submitted = _positive(submit_qty, "submit_qty")
    traded = _non_negative(traded_qty, "traded_qty")
    cancelled = _non_negative(cancelled_qty, "cancelled_qty")
    if traded + cancelled > submitted:
        raise ValueError("traded_qty + cancelled_qty cannot exceed submit_qty")
    return LifecycleFractions(
        cancel_fraction=cancelled / submitted,
        execution_fraction=traded / submitted,
        unfilled_fraction=1.0 - traded / submitted,
    )


def cancelled_qty_for_event(*, remaining_before: int, remaining_after: int) -> int:
    """Return the exact quantity removed by one cancel child event."""

    before = _non_negative(remaining_before, "remaining_before")
    after = _non_negative(remaining_after, "remaining_after")
    if after > before:
        raise ValueError("remaining quantity cannot increase during a cancel event")
    return int(before - after)


def quantity_similarity(
    replacement_qty: float,
    cancelled_event_qty: float,
    *,
    theta_q: float,
    epsilon: float = 1e-12,
) -> float:
    """PLAN Kq using the quantity actually cancelled by the matched event."""

    replacement = _non_negative(replacement_qty, "replacement_qty")
    cancelled = _non_negative(cancelled_event_qty, "cancelled_event_qty")
    scale = _positive(theta_q, "theta_q")
    eps = _positive(epsilon, "epsilon")
    log_ratio = math.log((replacement + eps) / (cancelled + eps))
    return math.exp(-abs(log_ratio) / scale)


def price_distance(
    old_price: float,
    new_price: float,
    *,
    tick_size: float,
    spread_at_cancel: float,
) -> float:
    """PLAN Dp, normalized by max(tick, action-before cancel spread)."""

    old = _finite(old_price, "old_price")
    new = _finite(new_price, "new_price")
    tick = _positive(tick_size, "tick_size")
    spread = _non_negative(spread_at_cancel, "spread_at_cancel")
    return abs(new - old) / max(tick, spread)


def price_similarity(
    old_price: float,
    new_price: float,
    *,
    tick_size: float,
    spread_at_cancel: float,
    theta_p: float,
) -> float:
    distance = price_distance(
        old_price,
        new_price,
        tick_size=tick_size,
        spread_at_cancel=spread_at_cancel,
    )
    return math.exp(-distance / _positive(theta_p, "theta_p"))


def directed_price_change(side: str, old_price: float, new_price: float) -> float:
    """PLAN Gij: positive always means a more aggressive replacement."""

    direction = _side_sign(side)
    return direction * (_finite(new_price, "new_price") - _finite(old_price, "old_price"))


def bbo_proximity(distance_ticks: float, *, theta_bbo: float) -> float:
    distance = _non_negative(distance_ticks, "distance_ticks")
    return math.exp(-distance / _positive(theta_bbo, "theta_bbo"))


def positive_exponential_decay(
    distance: float,
    *,
    theta: float,
) -> float:
    """Return a positive float approximation of ``exp(-distance/theta)``.

    A finite, observable distance can be larger than the float64 exponential
    range.  Saturating only those underflowed values at the smallest positive
    float preserves their ordering boundary without misclassifying them as
    missing observations.
    """

    value = _non_negative(distance, "distance")
    scale = _positive(theta, "theta")
    return max(math.exp(-(value / scale)), math.ulp(0.0))


def positive_exponential_decay_array(
    distances: np.ndarray,
    *,
    theta: float,
) -> np.ndarray:
    """Vectorized float64 counterpart of :func:`positive_exponential_decay`."""

    values = np.asarray(distances, dtype=np.float64)
    if np.any(~np.isfinite(values)) or np.any(values < 0.0):
        raise ValueError("distances must be finite and non-negative")
    scale = _positive(theta, "theta")
    with np.errstate(under="ignore"):
        result = exponential_array_exact(-(values / scale))
    return np.maximum(
        result,
        np.nextafter(np.float64(0.0), np.float64(1.0)),
    )


def marketability(
    side: str,
    ord_type: str,
    submit_price_tick: float,
    *,
    opponent_best_tick_pre: float | None,
    tick_size: float = 1.0,
    theta_ticks: float = 1.0,
    effective_price_tick_pre: float | None = None,
) -> float:
    """Causal soft M_i from order type and the action-before opponent BBO."""

    sign = _side_sign(side)
    tick = _positive(tick_size, "tick_size")
    theta = _positive(theta_ticks, "theta_ticks")
    kind = str(ord_type).strip().upper()
    if kind == "M":
        return 1.0
    opponent = _optional_positive(opponent_best_tick_pre)
    if opponent is None:
        return math.nan
    if kind == "L":
        effective = _optional_positive(submit_price_tick)
    elif kind == "U":
        effective = _optional_positive(effective_price_tick_pre)
    else:
        return math.nan
    if effective is None:
        return math.nan

    adverse_gap = max(opponent - effective, 0.0) if sign > 0 else max(effective - opponent, 0.0)
    return positive_exponential_decay(
        adverse_gap / tick,
        theta=theta,
    )


def execution_speed(
    submit_qty: float,
    *,
    trade_qtys: Iterable[float],
    time_kernel_values: Iterable[float],
) -> float:
    """PLAN Xi: decay-weighted executed quantity divided by initial quantity."""

    submitted = _positive(submit_qty, "submit_qty")
    quantities = [_non_negative(value, "trade_qty") for value in trade_qtys]
    kernels = [_unit_interval(value, "time_kernel") for value in time_kernel_values]
    if len(quantities) != len(kernels):
        raise ValueError("trade_qtys and time_kernel_values must have equal length")
    if sum(quantities) > submitted:
        raise ValueError("trade quantities cannot exceed submit_qty")
    return sum(qty * kernel for qty, kernel in zip(quantities, kernels)) / submitted


def link_score_full(
    same_side: bool,
    time_similarity: float,
    quantity_similarity_value: float,
    price_similarity_value: float,
    *,
    w_t: float = 1.0,
    w_q: float = 1.0,
    w_p: float = 1.0,
) -> float:
    """PLAN L_full with the hard same-side gate."""

    if not same_side:
        return 0.0
    return _kernel_power(time_similarity, w_t) * _kernel_power(
        quantity_similarity_value, w_q
    ) * _kernel_power(price_similarity_value, w_p)


def link_score_minus_price(
    same_side: bool,
    time_similarity: float,
    quantity_similarity_value: float,
    *,
    w_t: float = 1.0,
    w_q: float = 1.0,
) -> float:
    """PLAN L_minus_p for factors where repricing is itself the evidence."""

    if not same_side:
        return 0.0
    return _kernel_power(time_similarity, w_t) * _kernel_power(
        quantity_similarity_value, w_q
    )


def _inside_evidence_window(
    value: pd.Timestamp,
    window_spec: FactorWindowSpec,
) -> bool:
    wall_time = value.time()
    return (
        window_spec.evidence_start
        <= wall_time
        < window_spec.evidence_end_exclusive
    )


def _factor_window_spec(value: FactorWindowSpec | None) -> FactorWindowSpec:
    if value is None:
        return _DEFAULT_WINDOW_SPEC
    if not isinstance(value, FactorWindowSpec):
        raise TypeError("window_spec must be a FactorWindowSpec")
    return value


def _kernel_power(value: float, weight: float) -> float:
    kernel = _unit_interval(value, "kernel")
    exponent = _non_negative(weight, "weight")
    return kernel**exponent


def _side_sign(side: str) -> int:
    value = str(side).strip().upper()
    if value in {"B", "BUY"}:
        return 1
    if value in {"S", "SELL"}:
        return -1
    raise ValueError(f"unsupported side: {side!r}")


def _optional_positive(value: object | None) -> float | None:
    if value is None or pd.isna(value):
        return None
    number = _finite(value, "price")
    return number if number > 0 else None


def _unit_interval(value: float, name: str) -> float:
    number = _finite(value, name)
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"{name} must be inside [0, 1]")
    return number


def _non_negative(value: float, name: str) -> float:
    number = _finite(value, name)
    if number < 0:
        raise ValueError(f"{name} must be non-negative")
    return number


def _positive(value: float, name: str) -> float:
    number = _finite(value, name)
    if number <= 0:
        raise ValueError(f"{name} must be positive")
    return number


def _finite(value: object, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def _integer(value: object, name: str) -> int:
    if isinstance(value, Integral):
        return int(value)
    number = _finite(value, name)
    if not number.is_integer():
        raise ValueError(f"{name} must be an integer")
    return int(number)
