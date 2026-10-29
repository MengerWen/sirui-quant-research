"""Pure PLAN §1 aggregation and §8.5 right-censoring utilities."""

from __future__ import annotations

from .formal_text import normalized_text

from dataclasses import dataclass
from datetime import time
import math
import re
from types import MappingProxyType
from typing import Iterable, Mapping, Sequence

import numpy as np
import pandas as pd
from .formal_datetime import to_datetime

from .formal_evaluation_specs import FactorWindowSpec, default_factor_window_spec


EVIDENCE_START = time(9, 30)
EVIDENCE_END = time(10, 30)
_DEFAULT_WINDOW_SPEC = default_factor_window_spec()
DEFAULT_KERNEL_FLOOR = 0.01
_LOGIC_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_]*$")


@dataclass(frozen=True)
class EvidenceAssignment:
    """One evidence score assigned to every participating order."""

    order_ids: tuple[int, ...]
    score: float
    source: str = ""

    def __post_init__(self) -> None:
        ids = tuple(dict.fromkeys(int(value) for value in self.order_ids))
        if not ids:
            raise ValueError("evidence assignment requires at least one order_id")
        score = _unit_interval(self.score, "score")
        object.__setattr__(self, "order_ids", ids)
        object.__setattr__(self, "score", score)


@dataclass(frozen=True)
class CoverageThresholds:
    count: float
    qty: float
    amount: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "count", _unit_interval(self.count, "count coverage threshold"))
        object.__setattr__(self, "qty", _unit_interval(self.qty, "qty coverage threshold"))
        object.__setattr__(self, "amount", _unit_interval(self.amount, "amount coverage threshold"))


@dataclass(frozen=True)
class AggregationResult:
    share_count: float
    share_qty: float
    share_amount: float
    coverage_count: float
    coverage_qty: float
    coverage_amount: float
    activity_count: float
    activity_count_buy: float
    activity_count_sell: float
    activity_count_unknown_side: float
    positive_activity_order_count_buy: float
    positive_activity_order_count_sell: float
    positive_activity_order_count_unknown_side: float
    activity_qty: float
    activity_amount: float
    determinable_total_count: float
    determinable_total_count_buy: float
    determinable_total_count_sell: float
    determinable_total_count_unknown_side: float
    determinable_total_qty: float
    determinable_total_amount: float
    window_total_count: float
    window_total_count_buy: float
    window_total_count_sell: float
    window_total_count_unknown_side: float
    window_total_qty: float
    window_total_amount: float

    def as_dict(self) -> dict[str, float]:
        return {name: float(value) for name, value in self.__dict__.items()}


@dataclass(frozen=True)
class HorizonSpec:
    """Preregistered first-batch H_k based on a wall-time K_t floor."""

    logic: str
    anchor_column: str
    theta_wall_seconds: float
    p: float = 1.0
    kernel_floor: float = DEFAULT_KERNEL_FLOOR
    fixed_horizon_seconds: float | None = None
    right_boundary_inclusive: bool = True

    def __post_init__(self) -> None:
        logic = str(self.logic).strip()
        if not _LOGIC_PATTERN.fullmatch(logic) or "__" in logic:
            raise ValueError("logic must be a lowercase formal-name token")
        anchor = str(self.anchor_column).strip()
        if not anchor:
            raise ValueError("anchor_column is required")
        object.__setattr__(self, "logic", logic)
        object.__setattr__(self, "anchor_column", anchor)
        object.__setattr__(
            self,
            "theta_wall_seconds",
            _positive(self.theta_wall_seconds, "theta_wall_seconds"),
        )
        object.__setattr__(self, "p", _positive(self.p, "p"))
        floor = _finite(self.kernel_floor, "kernel_floor")
        if not 0.0 < floor < 1.0:
            raise ValueError("kernel_floor must be inside (0, 1)")
        object.__setattr__(self, "kernel_floor", floor)
        if self.fixed_horizon_seconds is not None:
            fixed = _positive(self.fixed_horizon_seconds, "fixed_horizon_seconds")
            from .formal_candidate_gates import seconds_to_nanoseconds
            seconds_to_nanoseconds(fixed)
            object.__setattr__(self, "fixed_horizon_seconds", fixed)
        if not isinstance(self.right_boundary_inclusive, bool):
            raise TypeError('right_boundary_inclusive must be bool')

    @property
    def horizon_seconds(self) -> float:
        if self.fixed_horizon_seconds is not None:
            return self.fixed_horizon_seconds
        return kernel_horizon_seconds(
            theta_wall_seconds=self.theta_wall_seconds,
            p=self.p,
            kernel_floor=self.kernel_floor,
        )

    @property
    def observable_column(self) -> str:
        return f"observable_for_{self.logic}"


@dataclass(frozen=True)
class AggregationContext:
    """Read-only stock-day arrays reused across every specification."""

    order_id: np.ndarray
    order_position: Mapping[int, int]
    submit_qty: np.ndarray
    amount_weight: np.ndarray
    count_base_mask: np.ndarray
    qty_base_mask: np.ndarray
    amount_base_mask: np.ndarray
    lifecycle_quality_mask: np.ndarray
    buy_side_mask: np.ndarray
    sell_side_mask: np.ndarray
    unknown_side_mask: np.ndarray
    window_count: float
    window_count_buy: float
    window_count_sell: float
    window_count_unknown_side: float
    window_qty: float
    window_amount: float

    @classmethod
    def from_lifecycle(
        cls,
        lifecycle: pd.DataFrame,
        *,
        price_tick_scale: float = 10000.0,
        required_quality_columns: Sequence[str] = (
            "observable_for_lifecycle",
        ),
    ) -> "AggregationContext":
        required = {
            "order_id",
            "submit_qty",
            "amount_reference_price_tick_pre",
            "count_eligible_pre",
            "qty_eligible_pre",
            "amount_eligible_pre",
            *required_quality_columns,
        }
        missing = sorted(required - set(lifecycle.columns))
        if missing:
            raise KeyError(f"lifecycle is missing required columns: {missing}")
        if lifecycle["order_id"].duplicated().any():
            raise ValueError("lifecycle order_id must be unique")
        scale = _positive(price_tick_scale, "price_tick_scale")

        order_id = pd.to_numeric(
            lifecycle["order_id"], errors="raise"
        ).to_numpy(dtype=np.int64, copy=True)
        submit_qty = pd.to_numeric(
            lifecycle["submit_qty"], errors="coerce"
        ).to_numpy(dtype=np.float64, copy=True)
        price = pd.to_numeric(
            lifecycle["amount_reference_price_tick_pre"],
            errors="coerce",
        ).to_numpy(dtype=np.float64, copy=True)
        count_base = _bool_array(lifecycle["count_eligible_pre"])
        qty_base = (
            _bool_array(lifecycle["qty_eligible_pre"])
            & np.isfinite(submit_qty)
            & (submit_qty > 0.0)
        )
        amount_base = (
            _bool_array(lifecycle["amount_eligible_pre"])
            & qty_base
            & np.isfinite(price)
            & (price > 0.0)
        )
        lifecycle_quality = np.ones(len(lifecycle), dtype=bool)
        for column in required_quality_columns:
            lifecycle_quality &= _bool_array(lifecycle[column])
        if "side" in lifecycle.columns:
            side = normalized_text(lifecycle["side"].astype("string"), strip=True)
            buy_side = side.eq("B").fillna(False).to_numpy(dtype=bool)
            sell_side = side.eq("S").fillna(False).to_numpy(dtype=bool)
        else:
            # Backward-compatible for small legacy unit fixtures.  Production
            # lifecycle_v1 always carries the original new-order side and the
            # directional result audit rejects any unknown-side activity.
            buy_side = np.zeros(len(lifecycle), dtype=bool)
            sell_side = np.zeros(len(lifecycle), dtype=bool)
        unknown_side = ~(buy_side | sell_side)
        amount_weight = submit_qty * price / scale
        arrays = (
            order_id,
            submit_qty,
            amount_weight,
            count_base,
            qty_base,
            amount_base,
            lifecycle_quality,
            buy_side,
            sell_side,
            unknown_side,
        )
        for values in arrays:
            values.setflags(write=False)
        return cls(
            order_id=order_id,
            order_position=MappingProxyType(
                {
                    int(order_id_value): position
                    for position, order_id_value in enumerate(order_id)
                }
            ),
            submit_qty=submit_qty,
            amount_weight=amount_weight,
            count_base_mask=count_base,
            qty_base_mask=qty_base,
            amount_base_mask=amount_base,
            lifecycle_quality_mask=lifecycle_quality,
            buy_side_mask=buy_side,
            sell_side_mask=sell_side,
            unknown_side_mask=unknown_side,
            window_count=float(np.count_nonzero(count_base)),
            window_count_buy=float(np.count_nonzero(count_base & buy_side)),
            window_count_sell=float(np.count_nonzero(count_base & sell_side)),
            window_count_unknown_side=float(
                np.count_nonzero(count_base & unknown_side)
            ),
            window_qty=float(np.sum(submit_qty[qty_base])),
            window_amount=float(np.sum(amount_weight[amount_base])),
        )

    def aligned_scores(
        self,
        scores: Mapping[int, float] | pd.Series,
    ) -> np.ndarray:
        if isinstance(scores, pd.Series):
            if scores.index.duplicated().any():
                raise ValueError("score index must contain unique order ids")
            try:
                index_values = scores.index.to_numpy(
                    dtype=np.int64,
                    copy=False,
                )
                aligned = scores.to_numpy(
                    dtype=np.float64,
                    na_value=np.nan,
                    copy=False,
                )
            except (TypeError, ValueError):
                pass
            else:
                invalid = np.isfinite(aligned) & (
                    (aligned < 0.0) | (aligned > 1.0)
                )
                if np.any(invalid):
                    raise ValueError("scores must be inside [0, 1]")
                if (
                    len(aligned) == len(self.order_id)
                    and np.array_equal(index_values, self.order_id)
                ):
                    readonly = aligned.view()
                    readonly.setflags(write=False)
                    return readonly
        score_series = _score_series(scores)
        unknown = set(score_series.index) - set(self.order_position)
        if unknown:
            raise KeyError(f"scores reference unknown order ids: {sorted(unknown)}")
        aligned = np.full(len(self.order_id), np.nan, dtype=np.float64)
        positions = np.fromiter(
            (
                self.order_position[int(order_id)]
                for order_id in score_series.index
            ),
            dtype=np.intp,
            count=len(score_series),
        )
        aligned[positions] = score_series.to_numpy(
            dtype=np.float64,
            copy=False,
        )
        aligned.setflags(write=False)
        return aligned

    def reduce(
        self,
        scores: Mapping[int, float] | pd.Series,
        *,
        horizon_observable_mask: np.ndarray | pd.Series,
        coverage_thresholds: CoverageThresholds,
    ) -> AggregationResult:
        return self.reduce_aligned(
            self.aligned_scores(scores),
            horizon_observable_mask=horizon_observable_mask,
            coverage_thresholds=coverage_thresholds,
        )

    def reduce_aligned(
        self,
        aligned_scores: np.ndarray,
        *,
        horizon_observable_mask: np.ndarray | pd.Series,
        coverage_thresholds: CoverageThresholds,
    ) -> AggregationResult:
        """Reduce one already-aligned score vector without repeating lookup."""

        if not isinstance(coverage_thresholds, CoverageThresholds):
            raise TypeError("coverage_thresholds must be CoverageThresholds")
        horizon = np.asarray(horizon_observable_mask, dtype=bool)
        if horizon.shape != self.order_id.shape:
            raise ValueError("horizon observable mask must match lifecycle rows")
        score = np.asarray(aligned_scores, dtype=np.float64)
        if score.shape != self.order_id.shape:
            raise ValueError("aligned score vector must match lifecycle rows")
        invalid = np.isfinite(score) & ((score < 0.0) | (score > 1.0))
        if np.any(invalid):
            raise ValueError("scores must be inside [0, 1]")
        score_available = np.isfinite(score)
        quality = self.lifecycle_quality_mask & horizon
        determinable = quality & score_available
        count_mask = self.count_base_mask & determinable
        qty_mask = self.qty_base_mask & determinable
        amount_mask = self.amount_base_mask & determinable

        determinable_count = float(np.count_nonzero(count_mask))
        count_mask_buy = count_mask & self.buy_side_mask
        count_mask_sell = count_mask & self.sell_side_mask
        count_mask_unknown_side = count_mask & self.unknown_side_mask
        determinable_count_buy = float(np.count_nonzero(count_mask_buy))
        determinable_count_sell = float(np.count_nonzero(count_mask_sell))
        determinable_count_unknown_side = float(
            np.count_nonzero(count_mask_unknown_side)
        )
        determinable_qty = float(np.sum(self.submit_qty[qty_mask]))
        determinable_amount = float(np.sum(self.amount_weight[amount_mask]))
        activity_count = float(np.sum(score[count_mask]))
        activity_count_buy = float(np.sum(score[count_mask_buy]))
        activity_count_sell = float(np.sum(score[count_mask_sell]))
        activity_count_unknown_side = float(
            np.sum(score[count_mask_unknown_side])
        )
        positive = score > 0.0
        positive_activity_order_count_buy = float(
            np.count_nonzero(count_mask_buy & positive)
        )
        positive_activity_order_count_sell = float(
            np.count_nonzero(count_mask_sell & positive)
        )
        positive_activity_order_count_unknown_side = float(
            np.count_nonzero(count_mask_unknown_side & positive)
        )
        activity_qty = float(
            np.sum(score[qty_mask] * self.submit_qty[qty_mask])
        )
        activity_amount = float(
            np.sum(score[amount_mask] * self.amount_weight[amount_mask])
        )
        coverage_count = _safe_ratio(determinable_count, self.window_count)
        coverage_qty = _safe_ratio(determinable_qty, self.window_qty)
        coverage_amount = _safe_ratio(
            determinable_amount,
            self.window_amount,
        )
        return AggregationResult(
            share_count=_published_share(
                activity_count,
                determinable_count,
                coverage_count,
                coverage_thresholds.count,
            ),
            share_qty=_published_share(
                activity_qty,
                determinable_qty,
                coverage_qty,
                coverage_thresholds.qty,
            ),
            share_amount=_published_share(
                activity_amount,
                determinable_amount,
                coverage_amount,
                coverage_thresholds.amount,
            ),
            coverage_count=coverage_count,
            coverage_qty=coverage_qty,
            coverage_amount=coverage_amount,
            activity_count=activity_count,
            activity_count_buy=activity_count_buy,
            activity_count_sell=activity_count_sell,
            activity_count_unknown_side=activity_count_unknown_side,
            positive_activity_order_count_buy=positive_activity_order_count_buy,
            positive_activity_order_count_sell=positive_activity_order_count_sell,
            positive_activity_order_count_unknown_side=(
                positive_activity_order_count_unknown_side
            ),
            activity_qty=activity_qty,
            activity_amount=activity_amount,
            determinable_total_count=determinable_count,
            determinable_total_count_buy=determinable_count_buy,
            determinable_total_count_sell=determinable_count_sell,
            determinable_total_count_unknown_side=(
                determinable_count_unknown_side
            ),
            determinable_total_qty=determinable_qty,
            determinable_total_amount=determinable_amount,
            window_total_count=self.window_count,
            window_total_count_buy=self.window_count_buy,
            window_total_count_sell=self.window_count_sell,
            window_total_count_unknown_side=self.window_count_unknown_side,
            window_total_qty=self.window_qty,
            window_total_amount=self.window_amount,
        )


@dataclass(frozen=True)
class CountDirectionalProjection:
    """Five count/all-orders projections for one contribution matrix."""

    total: np.ndarray
    buy: np.ndarray
    sell: np.ndarray
    net: np.ndarray
    absnet: np.ndarray
    denominator: float

    def __post_init__(self) -> None:
        arrays = (self.total, self.buy, self.sell, self.net, self.absnet)
        shape = np.asarray(arrays[0]).shape
        if any(np.asarray(value).shape != shape for value in arrays):
            raise ValueError("directional projection arrays must share one shape")
        for value in arrays:
            np.asarray(value).setflags(write=False)

    def as_matrix(self) -> np.ndarray:
        result = np.stack(
            (self.total, self.buy, self.sell, self.net, self.absnet), axis=0
        )
        result.setflags(write=False)
        return result


def reduce_count_directional_matrix(
    context: AggregationContext,
    contributions: np.ndarray,
    *,
    minimum: float = 0.0,
    maximum: float = 1.0,
    preserve_column_sum_order: bool = False,
) -> CountDirectionalProjection:
    """Apply the directional contract with the selected array backend."""
    from .formal_array_native import current_array_native_execution
    settings=current_array_native_execution()
    if settings.enabled and settings.directional_reduction_manifest:
        from .formal_directional_native import load_directional_library
        return load_directional_library(settings.directional_reduction_manifest).reduce(
            context,contributions,minimum=minimum,maximum=maximum,
            preserve_column_sum_order=preserve_column_sum_order,execution=settings)
    return _reduce_count_directional_matrix_reference(context,contributions,minimum=minimum,maximum=maximum,
        preserve_column_sum_order=preserve_column_sum_order)


def _reduce_count_directional_matrix_reference(
    context: AggregationContext,
    contributions: np.ndarray,
    *,
    minimum: float = 0.0,
    maximum: float = 1.0,
    preserve_column_sum_order: bool = False,
) -> CountDirectionalProjection:
    """Reduce many order contributions with one buy/sell grouped sum.

    The denominator is always the stock-day count base, never a factor-specific
    determinability mask. Missing contexts therefore have to enter as zero
    before this function is called.
    """

    if not isinstance(context, AggregationContext):
        raise TypeError("context must be an AggregationContext")
    matrix = np.asarray(contributions, dtype=np.float64)
    if matrix.ndim == 1:
        matrix = matrix[:, None]
    if matrix.ndim != 2 or matrix.shape[0] != len(context.order_id):
        raise ValueError("contribution matrix must have one row per lifecycle order")
    if not np.isfinite(matrix).all():
        raise ValueError("count/all-orders contributions must be finite")
    lower = float(minimum)
    upper = float(maximum)
    if not math.isfinite(lower) or not math.isfinite(upper) or lower > upper:
        raise ValueError("invalid contribution bounds")
    if np.any((matrix < lower) | (matrix > upper)):
        raise ValueError("count/all-orders contributions exceed declared bounds")

    base = context.count_base_mask
    unknown = base & context.unknown_side_mask
    if np.any(matrix[unknown] != 0.0):
        raise ValueError("unknown-side orders cannot carry directional activity")
    denominator = float(context.window_count)
    column_count = matrix.shape[1]
    if denominator == 0.0:
        missing = np.full(column_count, np.nan, dtype=np.float64)
        return CountDirectionalProjection(
            total=missing.copy(),
            buy=missing.copy(),
            sell=missing.copy(),
            net=missing.copy(),
            absnet=missing.copy(),
            denominator=0.0,
        )

    def side_sum(mask):
        selected = matrix[mask]
        if preserve_column_sum_order:
            # Each member keeps NumPy's contiguous one-dimensional reduction order.
            return np.sum(np.ascontiguousarray(selected.T), axis=1, dtype=np.float64)
        return np.sum(selected, axis=0, dtype=np.float64)
    buy_sum = side_sum(base & context.buy_side_mask)
    sell_sum = side_sum(base & context.sell_side_mask)
    buy = buy_sum / denominator
    sell = sell_sum / denominator
    total = buy + sell
    net = buy - sell
    absnet = np.abs(net)
    if not np.allclose(total, buy + sell, rtol=0.0, atol=1.0e-15):
        raise AssertionError("directional total identity failed")
    if not np.allclose(absnet, np.abs(buy - sell), rtol=0.0, atol=1.0e-15):
        raise AssertionError("directional absnet identity failed")
    return CountDirectionalProjection(
        total=total,
        buy=buy,
        sell=sell,
        net=net,
        absnet=absnet,
        denominator=denominator,
    )


def assign_evidence_scores(
    order_ids: Iterable[int], evidence: Iterable[EvidenceAssignment]
) -> pd.Series:
    """Fall direct/pair/chain evidence back to orders using a capped maximum."""

    ids = [int(value) for value in order_ids]
    if len(ids) != len(set(ids)):
        raise ValueError("order_ids must be unique")
    known = set(ids)
    scores = {order_id: 0.0 for order_id in ids}
    for assignment in evidence:
        if not isinstance(assignment, EvidenceAssignment):
            raise TypeError("evidence entries must be EvidenceAssignment instances")
        unknown = set(assignment.order_ids) - known
        if unknown:
            raise KeyError(f"evidence references unknown order ids: {sorted(unknown)}")
        for order_id in assignment.order_ids:
            scores[order_id] = max(scores[order_id], assignment.score)
    return pd.Series(scores, dtype="float64", name="score").rename_axis("order_id")


def aggregate_order_scores(
    lifecycle: pd.DataFrame,
    scores: Mapping[int, float] | pd.Series,
    *,
    observable_column: str,
    coverage_thresholds: CoverageThresholds,
    price_tick_scale: float = 10000.0,
    required_quality_columns: Sequence[str] = ("observable_for_lifecycle",),
) -> AggregationResult:
    """Aggregate one factor's order scores into PLAN count/qty/amount outputs."""

    required = {
        "order_id",
        "submit_qty",
        "amount_reference_price_tick_pre",
        "count_eligible_pre",
        "qty_eligible_pre",
        "amount_eligible_pre",
        observable_column,
        *required_quality_columns,
    }
    missing = sorted(required - set(lifecycle.columns))
    if missing:
        raise KeyError(f"lifecycle is missing required columns: {missing}")
    if lifecycle["order_id"].duplicated().any():
        raise ValueError("lifecycle order_id must be unique")
    if not isinstance(coverage_thresholds, CoverageThresholds):
        raise TypeError("coverage_thresholds must be CoverageThresholds")
    context = AggregationContext.from_lifecycle(
        lifecycle,
        price_tick_scale=price_tick_scale,
        required_quality_columns=required_quality_columns,
    )
    return context.reduce(
        scores,
        horizon_observable_mask=_bool_array(lifecycle[observable_column]),
        coverage_thresholds=coverage_thresholds,
    )


def kernel_horizon_seconds(
    *,
    theta_wall_seconds: float,
    p: float,
    kernel_floor: float = DEFAULT_KERNEL_FLOOR,
) -> float:
    """Solve ``exp(-((H/theta)**p)) = kernel_floor`` for H."""

    theta = _positive(theta_wall_seconds, "theta_wall_seconds")
    power = _positive(p, "p")
    floor = _finite(kernel_floor, "kernel_floor")
    if not 0.0 < floor < 1.0:
        raise ValueError("kernel_floor must be inside (0, 1)")
    return theta * ((-math.log(floor)) ** (1.0 / power))


def build_horizon_registry(specs: Iterable[HorizonSpec]) -> Mapping[str, HorizonSpec]:
    """Build a fresh immutable registry keyed by formal factor logic."""

    registry: dict[str, HorizonSpec] = {}
    for spec in specs:
        if not isinstance(spec, HorizonSpec):
            raise TypeError("horizon registry entries must be HorizonSpec instances")
        if spec.logic in registry:
            raise ValueError(f"duplicate horizon registration: {spec.logic}")
        registry[spec.logic] = spec
    return MappingProxyType(registry)


def factor_observability(
    anchors: pd.Series,
    spec: HorizonSpec,
    *,
    window_spec: FactorWindowSpec | None = None,
) -> pd.Series:
    """Return factor-specific right-censoring flags without future-event reads."""

    if not isinstance(spec, HorizonSpec):
        raise TypeError("spec must be HorizonSpec")
    window = _factor_window_spec(window_spec)
    timestamps = pd.Series(
        to_datetime(anchors, errors="coerce"),
        index=anchors.index,
    )
    if isinstance(timestamps.dtype, pd.DatetimeTZDtype):
        # Formal inputs are exchange-local wall timestamps.  Drop only the
        # timezone metadata so the evidence-window comparison retains those
        # wall-clock semantics.
        timestamps = timestamps.dt.tz_localize(None)
    timestamp_values = timestamps.to_numpy(dtype="datetime64[ns]")
    timestamp_ns = timestamp_values.view(np.int64)
    valid = ~np.isnat(timestamp_values)
    day_ns = (
        timestamp_values.astype("datetime64[D]")
        .astype("datetime64[ns]")
        .view(np.int64)
    )
    evidence_start_ns = int(
        pd.Timedelta(_time_offset(window.evidence_start)).value
    )
    evidence_end_ns = int(
        pd.Timedelta(_time_offset(window.evidence_end_exclusive)).value
    )
    horizon_ns = int(
        pd.Timedelta(seconds=spec.horizon_seconds).value
    )
    window_start_ns = day_ns + evidence_start_ns
    window_end_ns = day_ns + evidence_end_ns
    values = (
        valid
        & (timestamp_ns >= window_start_ns)
        & (timestamp_ns < window_end_ns)
        & ((timestamp_ns <= window_end_ns - horizon_ns) if spec.right_boundary_inclusive
           else (timestamp_ns < window_end_ns - horizon_ns))
    )
    return pd.Series(
        pd.array(values, dtype="boolean"),
        index=anchors.index,
        name=spec.observable_column,
    )


def with_factor_observability(
    frame: pd.DataFrame,
    spec: HorizonSpec,
    *,
    window_spec: FactorWindowSpec | None = None,
) -> pd.DataFrame:
    if spec.anchor_column not in frame.columns:
        raise KeyError(f"anchor column not found: {spec.anchor_column}")
    result = frame.copy()
    result[spec.observable_column] = factor_observability(
        result[spec.anchor_column],
        spec,
        window_spec=window_spec,
    )
    return result


def _factor_window_spec(value: FactorWindowSpec | None) -> FactorWindowSpec:
    if value is None:
        return _DEFAULT_WINDOW_SPEC
    if not isinstance(value, FactorWindowSpec):
        raise TypeError("window_spec must be a FactorWindowSpec")
    return value


def _time_offset(value: time) -> pd.Timedelta:
    return pd.Timedelta(
        hours=value.hour,
        minutes=value.minute,
        seconds=value.second,
        microseconds=value.microsecond,
    )


def _score_series(scores: Mapping[int, float] | pd.Series) -> pd.Series:
    if isinstance(scores, pd.Series):
        if scores.index.duplicated().any():
            raise ValueError("score index must contain unique order ids")
        result = scores.copy()
    else:
        result = pd.Series(dict(scores), dtype="float64")
    result.index = pd.Index([int(value) for value in result.index], name="order_id")
    numeric = pd.to_numeric(result, errors="coerce").astype("float64")
    invalid = numeric.notna() & ~numeric.between(0.0, 1.0, inclusive="both")
    if invalid.any():
        raise ValueError("scores must be inside [0, 1]")
    return numeric


def _bool_series(values: pd.Series) -> pd.Series:
    return values.astype("boolean").fillna(False).astype(bool)


def _bool_array(values: pd.Series) -> np.ndarray:
    return _bool_series(values).to_numpy(dtype=bool, copy=True)


def _published_share(
    activity: float,
    denominator: float,
    coverage: float,
    threshold: float,
) -> float:
    if denominator <= 0 or not math.isfinite(coverage) or coverage < threshold:
        return math.nan
    return activity / denominator


def _safe_ratio(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator > 0 else math.nan


def _unit_interval(value: float, name: str) -> float:
    number = _finite(value, name)
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"{name} must be inside [0, 1]")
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
