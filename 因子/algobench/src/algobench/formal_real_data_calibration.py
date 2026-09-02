"""Weighted primitives for formal Open5m real-data calibration."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np


@dataclass(frozen=True)
class CalibrationCoverage:
    date_count: int
    stock_day_count: int
    observation_count: int
    positive_observation_count: int
    total_weight: float
    positive_weight: float


@dataclass(frozen=True)
class WeightedCalibrationMeasure:
    values: np.ndarray
    weights: np.ndarray
    dates: tuple[str, ...]
    codes: tuple[str, ...]
    coverage: CalibrationCoverage
    input_identity: Mapping[str, object]

    @classmethod
    def from_observations(
        cls,
        *,
        dates: Sequence[str],
        codes: Sequence[str],
        values: Sequence[float],
        input_identity: Mapping[str, object],
    ) -> "WeightedCalibrationMeasure":
        if not (len(dates) == len(codes) == len(values)):
            raise ValueError("dates, codes, and values must have equal length")
        if not values:
            raise ValueError("calibration observations must not be empty")
        value_array = np.asarray(values, dtype=np.float64)
        if not np.isfinite(value_array).all():
            raise ValueError("calibration values must be finite")
        date_values = tuple(str(value) for value in dates)
        code_values = tuple(str(value) for value in codes)
        unique_dates = tuple(sorted(set(date_values)))
        weights = np.empty(len(value_array), dtype=np.float64)
        stock_day_count = 0
        for date in unique_dates:
            date_positions = [
                index for index, value in enumerate(date_values) if value == date
            ]
            date_codes = sorted({code_values[index] for index in date_positions})
            stock_day_count += len(date_codes)
            for code in date_codes:
                positions = [
                    index
                    for index in date_positions
                    if code_values[index] == code
                ]
                order_weight = 1.0 / (
                    len(unique_dates) * len(date_codes) * len(positions)
                )
                weights[positions] = order_weight
        positive = value_array > 0.0
        coverage = CalibrationCoverage(
            date_count=len(unique_dates),
            stock_day_count=stock_day_count,
            observation_count=len(value_array),
            positive_observation_count=int(positive.sum()),
            total_weight=float(weights.sum()),
            positive_weight=float(weights[positive].sum()),
        )
        value_array.setflags(write=False)
        weights.setflags(write=False)
        return cls(
            values=value_array,
            weights=weights,
            dates=date_values,
            codes=code_values,
            coverage=coverage,
            input_identity=MappingProxyType(dict(input_identity)),
        )


@dataclass(frozen=True)
class WeightedEmpiricalCdf:
    method_id: str
    support: tuple[float, ...]
    cumulative_weight: tuple[float, ...]
    zero_mass: float
    positive_mass: float
    coverage: CalibrationCoverage
    input_identity: Mapping[str, object]

    @classmethod
    def fit_positive_conditional(
        cls,
        *,
        values: Sequence[float],
        weights: Sequence[float],
        coverage: CalibrationCoverage,
        input_identity: Mapping[str, object],
    ) -> "WeightedEmpiricalCdf":
        value_array, weight_array = _validated_weighted_sample(values, weights)
        if np.any(value_array < 0.0):
            raise ValueError("calibration values must be non-negative")
        total_weight = float(weight_array.sum())
        positive = value_array > 0.0
        positive_weight = float(weight_array[positive].sum())
        if positive_weight <= 0.0:
            raise ValueError("positive-conditional CDF requires positive samples")
        support, cumulative = _right_continuous_support(
            value_array[positive], weight_array[positive] / positive_weight
        )
        return cls(
            method_id="weighted_positive_conditional_right_continuous_v1",
            support=tuple(float(value) for value in support),
            cumulative_weight=tuple(float(value) for value in cumulative),
            zero_mass=float(weight_array[value_array == 0.0].sum() / total_weight),
            positive_mass=positive_weight / total_weight,
            coverage=coverage,
            input_identity=MappingProxyType(dict(input_identity)),
        )

    @classmethod
    def fit_full_distribution(
        cls,
        *,
        values: Sequence[float],
        weights: Sequence[float],
        coverage: CalibrationCoverage,
        input_identity: Mapping[str, object],
    ) -> "WeightedEmpiricalCdf":
        value_array, weight_array = _validated_weighted_sample(values, weights)
        if np.any(value_array < 0.0):
            raise ValueError("calibration values must be non-negative")
        total_weight = float(weight_array.sum())
        positive = value_array > 0.0
        positive_weight = float(weight_array[positive].sum())
        if positive_weight <= 0.0:
            raise ValueError("full-distribution CDF requires positive samples")
        support, positive_cumulative = _right_continuous_support(
            value_array[positive], weight_array[positive] / positive_weight
        )
        zero_mass = float(weight_array[value_array == 0.0].sum() / total_weight)
        positive_mass = positive_weight / total_weight
        cumulative = zero_mass + positive_mass * positive_cumulative
        cumulative[-1] = zero_mass + positive_mass
        return cls(
            method_id="weighted_full_distribution_right_continuous_v1",
            support=tuple(float(value) for value in support),
            cumulative_weight=tuple(float(value) for value in cumulative),
            zero_mass=zero_mass,
            positive_mass=positive_mass,
            coverage=coverage,
            input_identity=MappingProxyType(dict(input_identity)),
        )

    def transform(self, values: Sequence[float]) -> np.ndarray:
        query = np.asarray(values, dtype=np.float64)
        if not np.isfinite(query).all():
            raise ValueError("CDF queries must be finite")
        if np.any(query < 0.0):
            raise ValueError("CDF queries must be non-negative")
        support = np.asarray(self.support, dtype=np.float64)
        cumulative = np.asarray(self.cumulative_weight, dtype=np.float64)
        positions = np.searchsorted(support, query, side="right") - 1
        result = np.zeros(query.shape, dtype=np.float64)
        present = positions >= 0
        result[present] = cumulative[positions[present]]
        result[query == 0.0] = 0.0
        return result

    def to_artifact(self) -> dict[str, object]:
        return {
            "method_id": self.method_id,
            "support": list(self.support),
            "cumulative_weight": list(self.cumulative_weight),
            "zero_mass": self.zero_mass,
            "positive_mass": self.positive_mass,
            "coverage": asdict(self.coverage),
            "input_identity": dict(self.input_identity),
        }


@dataclass(frozen=True)
class WeightedQuantile:
    method_id: str
    probabilities: tuple[float, ...]
    values: tuple[float, ...]
    sample_weight: float
    input_identity: Mapping[str, object]

    @classmethod
    def from_sample(
        cls,
        *,
        values: Sequence[float],
        weights: Sequence[float],
        probabilities: Sequence[float],
        input_identity: Mapping[str, object],
    ) -> "WeightedQuantile":
        value_array, weight_array = _validated_weighted_sample(values, weights)
        probability_array = np.asarray(probabilities, dtype=np.float64)
        if probability_array.ndim != 1 or len(probability_array) == 0:
            raise ValueError("quantile probabilities must be one-dimensional and non-empty")
        if not np.isfinite(probability_array).all():
            raise ValueError("quantile probabilities must be finite")
        if np.any((probability_array < 0.0) | (probability_array > 1.0)):
            raise ValueError("quantile probabilities must be in [0, 1]")
        support, cumulative = _right_continuous_support(
            value_array, weight_array / float(weight_array.sum())
        )
        positions = np.searchsorted(cumulative, probability_array, side="left")
        positions = np.minimum(positions, len(support) - 1)
        return cls(
            method_id="weighted_right_continuous_generalized_inverse_v1",
            probabilities=tuple(float(value) for value in probability_array),
            values=tuple(float(value) for value in support[positions]),
            sample_weight=float(weight_array.sum()),
            input_identity=MappingProxyType(dict(input_identity)),
        )


def _validated_weighted_sample(
    values: Sequence[float], weights: Sequence[float]
) -> tuple[np.ndarray, np.ndarray]:
    value_array = np.asarray(values, dtype=np.float64)
    weight_array = np.asarray(weights, dtype=np.float64)
    if value_array.ndim != 1 or weight_array.ndim != 1:
        raise ValueError("values and weights must be one-dimensional")
    if len(value_array) == 0 or len(value_array) != len(weight_array):
        raise ValueError("values and weights must have equal non-zero length")
    if not np.isfinite(value_array).all():
        raise ValueError("calibration values must be finite")
    if not np.isfinite(weight_array).all():
        raise ValueError("calibration weights must be finite")
    if np.any(weight_array < 0.0):
        raise ValueError("calibration weights must be non-negative")
    if float(weight_array.sum()) <= 0.0:
        raise ValueError("calibration weight sum must be positive")
    return value_array, weight_array


def _right_continuous_support(
    values: np.ndarray, weights: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    order = np.argsort(values, kind="mergesort")
    ordered_values = values[order]
    ordered_weights = weights[order]
    support, first_positions = np.unique(ordered_values, return_index=True)
    grouped_weight = np.add.reduceat(ordered_weights, first_positions)
    cumulative = np.cumsum(grouped_weight, dtype=np.float64)
    cumulative[-1] = 1.0
    return support, cumulative


_FORBIDDEN_CALIBRATION_KEYS = frozenset(
    {"placebo", "permutation", "time_shift", "resample"}
)


def reject_forbidden_calibration_config(config: Mapping[str, object]) -> None:
    """Reject randomization and synthetic-sample controls at any nesting depth."""

    def visit(value: object, path: tuple[str, ...]) -> None:
        if isinstance(value, Mapping):
            for raw_key, child in value.items():
                key = str(raw_key).lower()
                child_path = (*path, str(raw_key))
                if key in _FORBIDDEN_CALIBRATION_KEYS:
                    raise ValueError(
                        "forbidden real-data calibration config key: "
                        + ".".join(child_path)
                    )
                visit(child, child_path)
        elif isinstance(value, (list, tuple)):
            for index, child in enumerate(value):
                visit(child, (*path, str(index)))

    visit(config, ())
