"""Mergeable sufficient statistics for Open5m real-data calibration."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np


STATISTICS_SCHEMA_VERSION = "open5m-real-data-calibration-statistics-v1"
PARAMETER_GROUP_IDS = (
    "f16_priority_scales",
    "f31_bottleneck",
    "f40_gates",
    "f40_penalty",
    "f42_penalty",
    "scorer_maps",
    "within_family_dependence",
    "family_maps",
    "cross_family_dependence",
    "active_family_thresholds",
    "best_depth_scale",
    "variance_noise",
    "thin_depth_scales",
    "depletion_scale",
)


@dataclass(frozen=True)
class WeightedDistributionStatistic:
    mode: str
    support: tuple[float, ...]
    weight: tuple[float, ...]
    zero_weight: float
    histogram_edges: tuple[float, ...] = ()

    @classmethod
    def from_artifact(
        cls, artifact: Mapping[str, object]
    ) -> "WeightedDistributionStatistic":
        try:
            mode = str(artifact["mode"])
            support = tuple(float(value) for value in artifact["support"])
            weight = tuple(float(value) for value in artifact["weight"])
            zero_weight = float(artifact["zero_weight"])
            histogram_edges = tuple(
                float(value) for value in artifact.get("histogram_edges", [])
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("distribution artifact is invalid") from exc
        if mode not in {"exact", "histogram"}:
            raise ValueError(f"unsupported distribution mode: {mode}")
        if len(support) != len(weight):
            raise ValueError("distribution artifact support and weight differ")
        if (
            not np.isfinite(np.asarray(support, dtype=np.float64)).all()
            or not np.isfinite(np.asarray(weight, dtype=np.float64)).all()
            or not np.isfinite(zero_weight)
            or zero_weight < 0.0
            or any(value < 0.0 for value in support)
            or any(value < 0.0 for value in weight)
            or any(left >= right for left, right in zip(support, support[1:]))
        ):
            raise ValueError("distribution artifact contains invalid values")
        if mode == "histogram":
            if (
                len(histogram_edges) != len(support) + 1
                or tuple(histogram_edges[1:]) != support
                or any(
                    left >= right
                    for left, right in zip(histogram_edges, histogram_edges[1:])
                )
            ):
                raise ValueError("histogram artifact edges are invalid")
        elif histogram_edges:
            raise ValueError("exact distribution artifact cannot have histogram edges")
        if zero_weight + sum(weight) <= 0.0:
            raise ValueError("distribution artifact has non-positive total weight")
        return cls(
            mode=mode,
            support=support,
            weight=weight,
            zero_weight=zero_weight,
            histogram_edges=histogram_edges,
        )

    @classmethod
    def from_samples(
        cls,
        values: Sequence[float],
        weights: Sequence[float],
        *,
        mode: str,
        histogram_edges: Sequence[float] | None = None,
    ) -> "WeightedDistributionStatistic":
        value_array = np.asarray(values, dtype=np.float64)
        weight_array = np.asarray(weights, dtype=np.float64)
        if value_array.ndim != 1 or weight_array.ndim != 1:
            raise ValueError("distribution values and weights must be one-dimensional")
        if len(value_array) == 0 or len(value_array) != len(weight_array):
            raise ValueError("distribution values and weights must have equal non-zero length")
        if not np.isfinite(value_array).all():
            raise ValueError("distribution values must be finite")
        if np.any(value_array < 0.0):
            raise ValueError("distribution values must be non-negative")
        if not np.isfinite(weight_array).all() or np.any(weight_array < 0.0):
            raise ValueError("distribution weights must be finite and non-negative")
        if float(weight_array.sum()) <= 0.0:
            raise ValueError("distribution weight sum must be positive")
        zero = value_array == 0.0
        positive = value_array > 0.0
        zero_weight = float(weight_array[zero].sum())
        if mode == "histogram":
            if histogram_edges is None:
                raise ValueError("histogram mode requires fixed edges")
            edges = np.asarray(histogram_edges, dtype=np.float64)
            if (
                edges.ndim != 1
                or len(edges) < 2
                or not np.isfinite(edges).all()
                or np.any(np.diff(edges) <= 0.0)
            ):
                raise ValueError("histogram edges must be finite and strictly increasing")
            if positive.any() and (
                float(value_array[positive].min()) < edges[0]
                or float(value_array[positive].max()) > edges[-1]
            ):
                raise ValueError("histogram edges do not cover the sample support")
            counts, _ = np.histogram(
                value_array[positive], bins=edges, weights=weight_array[positive]
            )
            return cls(
                mode="histogram",
                support=tuple(float(value) for value in edges[1:]),
                weight=tuple(float(value) for value in counts),
                zero_weight=zero_weight,
                histogram_edges=tuple(float(value) for value in edges),
            )
        if mode != "exact":
            raise ValueError(f"unsupported distribution mode: {mode}")
        order = np.argsort(value_array[positive], kind="mergesort")
        ordered_values = value_array[positive][order]
        ordered_weights = weight_array[positive][order]
        if len(ordered_values) == 0:
            return cls(mode="exact", support=(), weight=(), zero_weight=zero_weight)
        support, starts = np.unique(ordered_values, return_index=True)
        grouped = np.add.reduceat(ordered_weights, starts)
        return cls(
            mode="exact",
            support=tuple(float(value) for value in support),
            weight=tuple(float(value) for value in grouped),
            zero_weight=zero_weight,
        )

    def merge(self, other: "WeightedDistributionStatistic") -> "WeightedDistributionStatistic":
        if self.mode != other.mode or self.histogram_edges != other.histogram_edges:
            raise ValueError("distribution statistics use incompatible modes or bins")
        if self.mode == "histogram":
            return WeightedDistributionStatistic(
                mode="histogram",
                support=self.support,
                weight=tuple(
                    left + right for left, right in zip(self.weight, other.weight)
                ),
                zero_weight=self.zero_weight + other.zero_weight,
                histogram_edges=self.histogram_edges,
            )
        combined: dict[float, float] = {}
        for support, weight in (
            (self.support, self.weight),
            (other.support, other.weight),
        ):
            for value, item_weight in zip(support, weight):
                combined[value] = combined.get(value, 0.0) + item_weight
        ordered = sorted(combined.items())
        return WeightedDistributionStatistic(
            mode="exact",
            support=tuple(value for value, _ in ordered),
            weight=tuple(weight for _, weight in ordered),
            zero_weight=self.zero_weight + other.zero_weight,
        )

    @property
    def positive_weight(self) -> float:
        return float(sum(self.weight))

    @property
    def total_weight(self) -> float:
        return self.zero_weight + self.positive_weight

    def cdf(self, values: Sequence[float]) -> np.ndarray:
        query = np.asarray(values, dtype=np.float64)
        if not np.isfinite(query).all():
            raise ValueError("CDF queries must be finite")
        support = np.asarray(self.support, dtype=np.float64)
        cumulative = self.zero_weight + np.cumsum(
            np.asarray(self.weight, dtype=np.float64)
        )
        cumulative /= self.total_weight
        positions = np.searchsorted(support, query, side="right") - 1
        result = np.zeros(query.shape, dtype=np.float64)
        present = positions >= 0
        result[present] = cumulative[positions[present]]
        result[query == 0.0] = 0.0
        return result

    def quantiles(
        self, probabilities: Sequence[float], *, positive_only: bool = False
    ) -> np.ndarray:
        probability_array = np.asarray(probabilities, dtype=np.float64)
        if (
            probability_array.ndim != 1
            or not np.isfinite(probability_array).all()
            or np.any((probability_array < 0.0) | (probability_array > 1.0))
        ):
            raise ValueError("quantile probabilities must be finite values in [0, 1]")
        if self.positive_weight <= 0.0:
            raise ValueError("distribution has no positive samples")
        cumulative = np.cumsum(np.asarray(self.weight, dtype=np.float64))
        if positive_only:
            cumulative /= self.positive_weight
        else:
            cumulative = (self.zero_weight + cumulative) / self.total_weight
        positions = np.searchsorted(cumulative, probability_array, side="left")
        positions = np.minimum(positions, len(self.support) - 1)
        result = np.asarray(self.support, dtype=np.float64)[positions]
        if not positive_only:
            result = result.copy()
            result[probability_array <= self.zero_weight / self.total_weight] = 0.0
        return result

    def to_artifact(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "support": list(self.support),
            "weight": list(self.weight),
            "zero_weight": self.zero_weight,
            "positive_weight": self.positive_weight,
            "histogram_edges": list(self.histogram_edges),
        }


@dataclass(frozen=True)
class WeightedTailMomentStatistic:
    member_names: tuple[str, ...]
    threshold: float
    observation_count: int
    total_weight: float
    weighted_sum: tuple[float, ...]
    weighted_outer: tuple[tuple[float, ...], ...]

    @classmethod
    def from_artifact(
        cls, artifact: Mapping[str, object]
    ) -> "WeightedTailMomentStatistic":
        try:
            member_names = tuple(str(value) for value in artifact["member_names"])
            threshold = float(artifact["threshold"])
            observation_count = int(artifact["observation_count"])
            total_weight = float(artifact["total_weight"])
            weighted_sum = tuple(float(value) for value in artifact["weighted_sum"])
            weighted_outer = tuple(
                tuple(float(value) for value in row)
                for row in artifact["weighted_outer"]
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("tail-moment artifact is invalid") from exc
        size = len(member_names)
        numeric = np.asarray(
            [threshold, total_weight, *weighted_sum, *(v for row in weighted_outer for v in row)],
            dtype=np.float64,
        )
        if (
            not member_names
            or len(set(member_names)) != size
            or observation_count <= 0
            or total_weight <= 0.0
            or len(weighted_sum) != size
            or len(weighted_outer) != size
            or any(len(row) != size for row in weighted_outer)
            or not np.isfinite(numeric).all()
        ):
            raise ValueError("tail-moment artifact dimensions or values are invalid")
        return cls(
            member_names=member_names,
            threshold=threshold,
            observation_count=observation_count,
            total_weight=total_weight,
            weighted_sum=weighted_sum,
            weighted_outer=weighted_outer,
        )

    @classmethod
    def from_samples(
        cls,
        *,
        member_names: Sequence[str],
        values: Sequence[Sequence[float]],
        weights: Sequence[float],
        threshold: float,
    ) -> "WeightedTailMomentStatistic":
        names = tuple(str(value) for value in member_names)
        if not names or len(set(names)) != len(names):
            raise ValueError("tail-moment member names must be unique and non-empty")
        value_array = np.asarray(values, dtype=np.float64)
        weight_array = np.asarray(weights, dtype=np.float64)
        if value_array.ndim != 2 or value_array.shape[1] != len(names):
            raise ValueError("tail-moment values do not match the member set")
        if weight_array.shape != (value_array.shape[0],):
            raise ValueError("tail-moment weights do not match observations")
        if not np.isfinite(value_array).all():
            raise ValueError("tail-moment values must be finite")
        if (
            not np.isfinite(weight_array).all()
            or np.any(weight_array < 0.0)
            or float(weight_array.sum()) <= 0.0
        ):
            raise ValueError("tail-moment weights must be finite with positive sum")
        if not np.isfinite(threshold):
            raise ValueError("tail-moment threshold must be finite")
        indicators = (value_array >= float(threshold)).astype(np.float64)
        weighted_sum = indicators.T @ weight_array
        weighted_outer = indicators.T @ (indicators * weight_array[:, None])
        return cls(
            member_names=names,
            threshold=float(threshold),
            observation_count=value_array.shape[0],
            total_weight=float(weight_array.sum()),
            weighted_sum=tuple(float(value) for value in weighted_sum),
            weighted_outer=tuple(
                tuple(float(value) for value in row) for row in weighted_outer
            ),
        )

    def merge(self, other: "WeightedTailMomentStatistic") -> "WeightedTailMomentStatistic":
        if self.member_names != other.member_names or self.threshold != other.threshold:
            raise ValueError("tail-moment statistics use incompatible members or threshold")
        left_sum = np.asarray(self.weighted_sum, dtype=np.float64)
        right_sum = np.asarray(other.weighted_sum, dtype=np.float64)
        left_outer = np.asarray(self.weighted_outer, dtype=np.float64)
        right_outer = np.asarray(other.weighted_outer, dtype=np.float64)
        return WeightedTailMomentStatistic(
            member_names=self.member_names,
            threshold=self.threshold,
            observation_count=self.observation_count + other.observation_count,
            total_weight=self.total_weight + other.total_weight,
            weighted_sum=tuple(float(value) for value in left_sum + right_sum),
            weighted_outer=tuple(
                tuple(float(value) for value in row)
                for row in left_outer + right_outer
            ),
        )

    @property
    def constant_members(self) -> dict[str, str]:
        means = np.asarray(self.weighted_sum, dtype=np.float64) / self.total_weight
        result: dict[str, str] = {}
        for name, mean in zip(self.member_names, means):
            if np.isclose(mean, 0.0):
                result[name] = "all_zero"
            elif np.isclose(mean, 1.0):
                result[name] = "all_one"
        return result

    def correlation_matrix(self) -> np.ndarray:
        means = np.asarray(self.weighted_sum, dtype=np.float64) / self.total_weight
        second = np.asarray(self.weighted_outer, dtype=np.float64) / self.total_weight
        covariance = second - np.outer(means, means)
        variance = np.maximum(np.diag(covariance), 0.0)
        result = np.eye(len(self.member_names), dtype=np.float64)
        for left in range(len(self.member_names)):
            for right in range(left + 1, len(self.member_names)):
                denominator = float(np.sqrt(variance[left] * variance[right]))
                correlation = 0.0 if denominator == 0.0 else covariance[left, right] / denominator
                correlation = float(np.clip(correlation, -1.0, 1.0))
                result[left, right] = correlation
                result[right, left] = correlation
        return result

    def effective_dimension(self) -> float:
        correlation = self.correlation_matrix()
        trace = float(np.trace(correlation))
        denominator = float(np.trace(correlation @ correlation))
        if denominator <= 0.0:
            raise ValueError("tail correlation has non-positive squared trace")
        return float(np.clip(trace * trace / denominator, 1.0, len(self.member_names)))

    def to_artifact(self) -> dict[str, object]:
        return {
            "member_names": list(self.member_names),
            "threshold": self.threshold,
            "observation_count": self.observation_count,
            "total_weight": self.total_weight,
            "weighted_sum": list(self.weighted_sum),
            "weighted_outer": [list(row) for row in self.weighted_outer],
            "constant_members": self.constant_members,
        }


@dataclass(frozen=True)
class DailyCalibrationStatistics:
    schema_version: str
    business_revision: str
    calculation_contract_hash: str
    config_hash: str
    date: str
    universe_hash: str
    input_fingerprints: Mapping[str, str]
    scorer_member_set_hash: str
    kernel_bundle_hash: str
    distributions: Mapping[str, WeightedDistributionStatistic]
    tail_moments: Mapping[str, WeightedTailMomentStatistic]
    coverage: Mapping[str, int]
    fallback_counts: Mapping[str, int]
    right_censored_counts: Mapping[str, int]
    stage_telemetry: Mapping[str, float]

    @classmethod
    def from_artifact(
        cls, artifact: Mapping[str, object]
    ) -> "DailyCalibrationStatistics":
        if artifact.get("schema_version") != STATISTICS_SCHEMA_VERSION:
            raise ValueError("daily calibration shard schema_version is invalid")
        try:
            statistics = artifact["statistics"]
            distributions = statistics["distributions"]
            tail_moments = statistics["tail_moments"]
            result = cls(
                schema_version=str(artifact["schema_version"]),
                business_revision=str(artifact["business_revision"]),
                calculation_contract_hash=str(artifact["calculation_contract_hash"]),
                config_hash=str(artifact["config_hash"]),
                date=str(artifact["date"]),
                universe_hash=str(artifact["universe_hash"]),
                input_fingerprints=MappingProxyType(
                    {str(key): str(value) for key, value in artifact["input_fingerprints"].items()}
                ),
                scorer_member_set_hash=str(artifact["scorer_member_set_hash"]),
                kernel_bundle_hash=str(artifact["kernel_bundle_hash"]),
                distributions=MappingProxyType(
                    {
                        str(name): WeightedDistributionStatistic.from_artifact(value)
                        for name, value in distributions.items()
                    }
                ),
                tail_moments=MappingProxyType(
                    {
                        str(name): WeightedTailMomentStatistic.from_artifact(value)
                        for name, value in tail_moments.items()
                    }
                ),
                coverage=MappingProxyType(
                    {str(key): int(value) for key, value in artifact["coverage"].items()}
                ),
                fallback_counts=MappingProxyType(
                    {
                        str(key): int(value)
                        for key, value in statistics["fallback_counts"].items()
                    }
                ),
                right_censored_counts=MappingProxyType(
                    {
                        str(key): int(value)
                        for key, value in statistics["right_censored_counts"].items()
                    }
                ),
                stage_telemetry=MappingProxyType(
                    {
                        str(key): float(value)
                        for key, value in artifact["stage_telemetry"].items()
                    }
                ),
            )
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ValueError("daily calibration shard artifact is invalid") from exc
        required_identity = (
            result.business_revision,
            result.calculation_contract_hash,
            result.config_hash,
            result.date,
            result.universe_hash,
            result.scorer_member_set_hash,
            result.kernel_bundle_hash,
        )
        if any(not value for value in required_identity):
            raise ValueError("daily calibration shard identity is incomplete")
        if not result.distributions or any(value < 0 for value in result.coverage.values()):
            raise ValueError("daily calibration shard coverage or statistics are incomplete")
        return result

    def to_artifact(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "business_revision": self.business_revision,
            "calculation_contract_hash": self.calculation_contract_hash,
            "config_hash": self.config_hash,
            "date": self.date,
            "universe_hash": self.universe_hash,
            "input_fingerprints": dict(self.input_fingerprints),
            "scorer_member_set_hash": self.scorer_member_set_hash,
            "kernel_bundle_hash": self.kernel_bundle_hash,
            "statistics": {
                "distributions": {
                    name: statistic.to_artifact()
                    for name, statistic in sorted(self.distributions.items())
                },
                "tail_moments": {
                    name: statistic.to_artifact()
                    for name, statistic in sorted(self.tail_moments.items())
                },
                "fallback_counts": dict(self.fallback_counts),
                "right_censored_counts": dict(self.right_censored_counts),
            },
            "coverage": dict(self.coverage),
            "stage_telemetry": dict(self.stage_telemetry),
        }

    def canonical_sha256(self) -> str:
        encoded = json.dumps(
            self.to_artifact(), sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class MergedCalibrationStatistics:
    schema_version: str
    calculation_contract_hash: str
    config_hash: str
    universe_hash: str
    scorer_member_set_hash: str
    kernel_bundle_hash: str
    dates: tuple[str, ...]
    business_revisions: tuple[str, ...]
    input_fingerprints: Mapping[str, Mapping[str, str]]
    distributions: Mapping[str, WeightedDistributionStatistic]
    tail_moments: Mapping[str, WeightedTailMomentStatistic]
    coverage: Mapping[str, int]
    fallback_counts: Mapping[str, int]
    right_censored_counts: Mapping[str, int]
    stage_telemetry: Mapping[str, float]


@dataclass(frozen=True)
class DistributionApproximationError:
    max_cdf_absolute_error: float
    max_quantile_absolute_error: float
    target_probabilities: tuple[float, ...]


@dataclass(frozen=True)
class EstimatedParameterGroup:
    group_id: str
    method_id: str
    values: Mapping[str, object]
    sample_quality: Mapping[str, object]
    coverage: dict[str, int]
    fallback_counts: dict[str, int]

    def to_artifact(self) -> dict[str, object]:
        return {
            "group_id": self.group_id,
            "method_id": self.method_id,
            "values": _jsonable(self.values),
            "sample_quality": _jsonable(self.sample_quality),
            "coverage": dict(self.coverage),
            "fallback_counts": dict(self.fallback_counts),
        }


@dataclass(frozen=True)
class CalibrationEstimationResult:
    schema_version: str
    statistics_schema_version: str
    calculation_contract_hash: str
    dates: tuple[str, ...]
    parameter_groups: Mapping[str, EstimatedParameterGroup]

    def to_artifact(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "statistics_schema_version": self.statistics_schema_version,
            "calculation_contract_hash": self.calculation_contract_hash,
            "dates": list(self.dates),
            "parameter_groups": {
                name: group.to_artifact()
                for name, group in self.parameter_groups.items()
            },
        }


def estimate_calibration_parameters(
    statistics: MergedCalibrationStatistics,
    *,
    scorer_members: Sequence[str],
    family_ids: Sequence[str] = ("L", "P", "C", "R"),
) -> CalibrationEstimationResult:
    """Estimate the frozen parameter payload without reopening source orders."""

    scorers = tuple(str(value) for value in scorer_members)
    families = tuple(str(value) for value in family_ids)
    if not scorers or len(set(scorers)) != len(scorers):
        raise ValueError("scorer members must be unique and non-empty")
    if families != ("L", "P", "C", "R"):
        raise ValueError("formal family order must be exactly L, P, C, R")
    common_coverage = {
        "date_count": len(statistics.dates),
        "stock_day_count": int(statistics.coverage.get("stock_days", 0)),
    }

    def distribution(name: str) -> WeightedDistributionStatistic:
        try:
            return statistics.distributions[name]
        except KeyError as exc:
            raise ValueError(f"missing calibration distribution: {name}") from exc

    def group(
        group_id: str,
        method_id: str,
        values: Mapping[str, object],
        distribution_names: Sequence[str],
        *,
        fallback_prefixes: Sequence[str] = (),
        extra_quality: Mapping[str, object] | None = None,
    ) -> EstimatedParameterGroup:
        quality: dict[str, object] = {
            name: _distribution_quality(distribution(name))
            for name in distribution_names
        }
        if extra_quality:
            quality.update(extra_quality)
        fallbacks = {
            name: int(value)
            for name, value in statistics.fallback_counts.items()
            if any(name.startswith(prefix) for prefix in fallback_prefixes)
        }
        return EstimatedParameterGroup(
            group_id=group_id,
            method_id=method_id,
            values=MappingProxyType(dict(values)),
            sample_quality=MappingProxyType(quality),
            coverage=dict(common_coverage),
            fallback_counts=fallbacks,
        )

    f16_names = ("f16.queue_improvement", "f16.price_priority_ticks")
    f16_queue, f16_price = (distribution(name) for name in f16_names)
    groups: dict[str, EstimatedParameterGroup] = {}
    groups["f16_priority_scales"] = group(
        "f16_priority_scales",
        "positive_weighted_median_div_ln2_v1",
        {
            "q0": 0.0,
            "c_queue": float(f16_queue.quantiles([0.5], positive_only=True)[0] / np.log(2.0)),
            "c_priceprio": float(f16_price.quantiles([0.5], positive_only=True)[0] / np.log(2.0)),
        },
        f16_names,
    )

    f31 = distribution("f31.bottleneck_quality")
    groups["f31_bottleneck"] = group(
        "f31_bottleneck",
        "positive_weighted_quantile_p75_v1",
        {
            "tau_hc": float(f31.quantiles([0.75], positive_only=True)[0]),
            "telemetry_quantiles": {
                "p50": float(f31.quantiles([0.5], positive_only=True)[0]),
                "p90": float(f31.quantiles([0.9], positive_only=True)[0]),
            },
        },
        ("f31.bottleneck_quality",),
    )

    f40_gate_names = (
        "f40.episode_gap_seconds",
        "f40.episode_gap_events",
        "f40.search_gap_seconds",
        "f40.search_gap_events",
        "f40.price_distance_ticks",
        "f40.path_transitions",
    )
    gate_distributions = {name: distribution(name) for name in f40_gate_names}
    groups["f40_gates"] = group(
        "f40_gates",
        "positive_weighted_p99_p999_two_round_path_v1",
        {
            "episode_wall_seconds": float(
                gate_distributions["f40.episode_gap_seconds"].quantiles(
                    [0.99], positive_only=True
                )[0]
            ),
            "episode_event_gate": int(
                np.ceil(
                    gate_distributions["f40.episode_gap_events"].quantiles(
                        [0.99], positive_only=True
                    )[0]
                )
            ),
            "search_wall_seconds": float(
                gate_distributions["f40.search_gap_seconds"].quantiles(
                    [0.999], positive_only=True
                )[0]
            ),
            "search_event_gate": int(
                np.ceil(
                    gate_distributions["f40.search_gap_events"].quantiles(
                        [0.999], positive_only=True
                    )[0]
                )
            ),
            "price_upper_ticks": int(
                np.ceil(
                    gate_distributions["f40.price_distance_ticks"].quantiles(
                        [0.999], positive_only=True
                    )[0]
                )
            ),
            "theta40_L": float(
                gate_distributions["f40.path_transitions"].quantiles(
                    [0.5], positive_only=True
                )[0]
            ),
            "provisional_theta40_L": float(1.0 / np.log(2.0)),
            "merge_rounds": 2,
        },
        f40_gate_names,
        extra_quality={
            "right_censored_count": int(
                statistics.right_censored_counts.get("f40", 0)
            )
        },
    )

    f40_penalty = distribution("f40.best_candidate_weight")
    groups["f40_penalty"] = group(
        "f40_penalty",
        "candidate_episode_positive_weighted_p05_v1",
        {
            "lambda40": float(f40_penalty.quantiles([0.05], positive_only=True)[0]),
            "telemetry_quantiles": {
                "p01": float(f40_penalty.quantiles([0.01], positive_only=True)[0]),
                "p10": float(f40_penalty.quantiles([0.1], positive_only=True)[0]),
            },
        },
        ("f40.best_candidate_weight",),
    )

    f42_penalty = distribution("f42.best_candidate_response")
    groups["f42_penalty"] = group(
        "f42_penalty",
        "combined_own_opp_positive_weighted_p05_v1",
        {
            "lambda42": float(f42_penalty.quantiles([0.05], positive_only=True)[0]),
            "telemetry_quantiles": {
                "p01": float(f42_penalty.quantiles([0.01], positive_only=True)[0]),
                "p10": float(f42_penalty.quantiles([0.1], positive_only=True)[0]),
            },
        },
        ("f42.best_candidate_response",),
    )

    scorer_names = tuple(f"scorer.{name}" for name in scorers)
    groups["scorer_maps"] = group(
        "scorer_maps",
        "weighted_positive_conditional_right_continuous_cdf_v1",
        {
            "h": {
                name: _cdf_artifact(distribution(f"scorer.{name}"), full=False)
                for name in scorers
            }
        },
        scorer_names,
    )

    beta: dict[str, float] = {}
    effective_dimension: dict[str, float] = {}
    dependence_quality: dict[str, object] = {}
    for family in families:
        key = f"within_family.{family}"
        try:
            moment = statistics.tail_moments[key]
        except KeyError as exc:
            raise ValueError(f"missing calibration tail moments: {key}") from exc
        member_count = len(moment.member_names)
        m_eff = moment.effective_dimension()
        effective_dimension[family] = m_eff
        beta[family] = (
            0.0
            if member_count == 1
            else float(np.clip((m_eff - 1.0) / (member_count - 1), 0.0, 1.0))
        )
        dependence_quality[family] = {
            "observation_count": moment.observation_count,
            "total_weight": moment.total_weight,
            "constant_members": moment.constant_members,
        }
    groups["within_family_dependence"] = group(
        "within_family_dependence",
        "tail_indicator_correlation_effective_dimension_v1",
        {"m_eff": effective_dimension, "beta": beta},
        (),
        extra_quality=dependence_quality,
    )

    family_names = tuple(f"family.{family}" for family in families)
    groups["family_maps"] = group(
        "family_maps",
        "weighted_full_distribution_right_continuous_cdf_v1",
        {
            "q": {
                family: _cdf_artifact(distribution(f"family.{family}"), full=True)
                for family in families
            }
        },
        family_names,
    )

    try:
        cross = statistics.tail_moments["cross_family"]
    except KeyError as exc:
        raise ValueError("missing calibration tail moments: cross_family") from exc
    if cross.member_names != families:
        raise ValueError("cross-family tail moments do not use the formal family order")
    cross_m_eff = cross.effective_dimension()
    alpha = float(np.clip((cross_m_eff - 1.0) / 3.0, 0.0, 1.0))
    groups["cross_family_dependence"] = group(
        "cross_family_dependence",
        "tail_indicator_correlation_effective_dimension_v1",
        {"m_eff_cross": cross_m_eff, "alpha": alpha},
        (),
        extra_quality={
            "observation_count": cross.observation_count,
            "total_weight": cross.total_weight,
            "constant_members": cross.constant_members,
        },
    )

    tau: dict[str, float] = {}
    actual_activation_rate: dict[str, float] = {}
    sensitivity: dict[str, dict[str, float]] = {}
    for family in families:
        family_distribution = distribution(f"family.{family}")
        mapped = _mapped_family_distribution(family_distribution)
        tau[family] = float(mapped.quantiles([0.8])[0])
        sensitivity[family] = {
            "p70": float(mapped.quantiles([0.7])[0]),
            "p90": float(mapped.quantiles([0.9])[0]),
        }
        support = np.asarray(mapped.support, dtype=np.float64)
        weight = np.asarray(mapped.weight, dtype=np.float64)
        actual_activation_rate[family] = float(
            weight[support >= tau[family]].sum() / mapped.total_weight
        )
    groups["active_family_thresholds"] = group(
        "active_family_thresholds",
        "mapped_family_weighted_p80_positive_activation_v1",
        {
            "tau": tau,
            "actual_activation_rate": actual_activation_rate,
            "telemetry_quantiles": sensitivity,
        },
        family_names,
    )

    f85_names = tuple(
        sorted(
            name
            for name in statistics.distributions
            if name.startswith("f85.best_opponent_depth.")
        )
    )
    if not f85_names:
        raise ValueError("missing f85 best-opponent-depth distributions")
    groups["best_depth_scale"] = group(
        "best_depth_scale",
        "positive_weighted_median_preregistered_fallback_v1",
        {
            "theta_D_f85": {
                name.removeprefix("f85.best_opponent_depth."): float(
                    distribution(name).quantiles([0.5], positive_only=True)[0]
                )
                for name in f85_names
            }
        },
        f85_names,
        fallback_prefixes=("f85.",),
    )

    variance = distribution("z09.v32")
    groups["variance_noise"] = group(
        "variance_noise",
        "complete_32s_positive_weighted_p10_v1",
        {"lambda_RV": float(variance.quantiles([0.1], positive_only=True)[0])},
        ("z09.v32",),
    )

    z12_names = tuple(
        sorted(name for name in statistics.distributions if name.startswith("z12."))
    )
    if not z12_names:
        raise ValueError("missing z12 depth distributions")
    groups["thin_depth_scales"] = group(
        "thin_depth_scales",
        "top5_positive_weighted_median_preregistered_fallback_v1",
        {
            "depth_scale": {
                name.removeprefix("z12."): float(
                    distribution(name).quantiles([0.5], positive_only=True)[0]
                )
                for name in z12_names
            }
        },
        z12_names,
        fallback_prefixes=("z12.",),
    )

    depletion = distribution("p03.depletion")
    groups["depletion_scale"] = group(
        "depletion_scale",
        "positive_real_depletion_weighted_median_v1",
        {"theta_D_p03": float(depletion.quantiles([0.5], positive_only=True)[0])},
        ("p03.depletion",),
    )

    if tuple(groups) != PARAMETER_GROUP_IDS:
        raise AssertionError("calibration estimator did not emit the 14-group contract")
    return CalibrationEstimationResult(
        schema_version="open5m-real-data-calibration-estimates-v1",
        statistics_schema_version=statistics.schema_version,
        calculation_contract_hash=statistics.calculation_contract_hash,
        dates=statistics.dates,
        parameter_groups=MappingProxyType(groups),
    )


def compare_distribution_approximation(
    *,
    exact: WeightedDistributionStatistic,
    approximate: WeightedDistributionStatistic,
    target_probabilities: Sequence[float],
) -> DistributionApproximationError:
    if exact.mode != "exact":
        raise ValueError("reference distribution must use exact mode")
    if approximate.mode != "histogram":
        raise ValueError("approximate distribution must use histogram mode")
    cdf_points = np.unique(
        np.concatenate(
            [
                np.asarray(exact.support, dtype=np.float64),
                np.asarray(approximate.histogram_edges, dtype=np.float64),
            ]
        )
    )
    cdf_error = float(
        np.max(np.abs(exact.cdf(cdf_points) - approximate.cdf(cdf_points)))
    )
    exact_quantiles = exact.quantiles(target_probabilities)
    approximate_quantiles = approximate.quantiles(target_probabilities)
    quantile_error = float(np.max(np.abs(exact_quantiles - approximate_quantiles)))
    return DistributionApproximationError(
        max_cdf_absolute_error=cdf_error,
        max_quantile_absolute_error=quantile_error,
        target_probabilities=tuple(float(value) for value in target_probabilities),
    )


def build_daily_calibration_statistics(
    *,
    schema_version: str,
    business_revision: str,
    calculation_contract_hash: str,
    config_hash: str,
    date: str,
    universe_hash: str,
    input_fingerprints: Mapping[str, str],
    scorer_member_set_hash: str,
    kernel_bundle_hash: str,
    distributions: Mapping[str, tuple[Sequence[float], Sequence[float]]],
    tail_moments: Mapping[str, Mapping[str, object]],
    coverage: Mapping[str, int],
    fallback_counts: Mapping[str, int],
    right_censored_counts: Mapping[str, int],
    stage_telemetry: Mapping[str, float],
    mode: str = "exact",
    histogram_edges: Sequence[float] | None = None,
) -> DailyCalibrationStatistics:
    if schema_version != STATISTICS_SCHEMA_VERSION:
        raise ValueError(f"unsupported statistics schema: {schema_version}")
    required_identity = {
        "business_revision": business_revision,
        "calculation_contract_hash": calculation_contract_hash,
        "config_hash": config_hash,
        "date": date,
        "universe_hash": universe_hash,
        "scorer_member_set_hash": scorer_member_set_hash,
        "kernel_bundle_hash": kernel_bundle_hash,
    }
    missing = [name for name, value in required_identity.items() if not str(value)]
    if missing:
        raise ValueError(f"daily shard identity is incomplete: {missing}")
    built_distributions = {
        name: WeightedDistributionStatistic.from_samples(
            values,
            weights,
            mode=mode,
            histogram_edges=histogram_edges,
        )
        for name, (values, weights) in distributions.items()
    }
    built_tail_moments = {
        name: WeightedTailMomentStatistic.from_samples(
            member_names=specification["member_names"],
            values=specification["values"],
            weights=specification["weights"],
            threshold=float(specification["threshold"]),
        )
        for name, specification in tail_moments.items()
    }
    return DailyCalibrationStatistics(
        schema_version=schema_version,
        business_revision=business_revision,
        calculation_contract_hash=calculation_contract_hash,
        config_hash=config_hash,
        date=date,
        universe_hash=universe_hash,
        input_fingerprints=MappingProxyType(dict(input_fingerprints)),
        scorer_member_set_hash=scorer_member_set_hash,
        kernel_bundle_hash=kernel_bundle_hash,
        distributions=MappingProxyType(built_distributions),
        tail_moments=MappingProxyType(built_tail_moments),
        coverage=MappingProxyType({key: int(value) for key, value in coverage.items()}),
        fallback_counts=MappingProxyType(
            {key: int(value) for key, value in fallback_counts.items()}
        ),
        right_censored_counts=MappingProxyType(
            {key: int(value) for key, value in right_censored_counts.items()}
        ),
        stage_telemetry=MappingProxyType(
            {key: float(value) for key, value in stage_telemetry.items()}
        ),
    )


def make_shard_receipt(shard: DailyCalibrationStatistics) -> dict[str, str]:
    return {
        "schema_version": "open5m-real-data-calibration-receipt-v1",
        "date": shard.date,
        "shard_sha256": shard.canonical_sha256(),
    }


def merge_calibration_statistics(
    shards: Sequence[DailyCalibrationStatistics],
    *,
    receipts: Mapping[str, Mapping[str, str]],
) -> MergedCalibrationStatistics:
    if not shards:
        raise ValueError("at least one daily statistics shard is required")
    ordered = sorted(shards, key=lambda shard: shard.date)
    dates = tuple(shard.date for shard in ordered)
    if len(set(dates)) != len(dates):
        raise ValueError("duplicate daily statistics date")
    first = ordered[0]
    invariant_fields = (
        "schema_version",
        "calculation_contract_hash",
        "config_hash",
        "universe_hash",
        "scorer_member_set_hash",
        "kernel_bundle_hash",
    )
    for shard in ordered:
        receipt = receipts.get(shard.date)
        if receipt is None:
            raise ValueError(f"missing receipt for {shard.date}")
        if receipt.get("shard_sha256") != shard.canonical_sha256():
            raise ValueError(f"receipt hash mismatch for {shard.date}")
        for field in invariant_fields:
            if getattr(shard, field) != getattr(first, field):
                raise ValueError(f"daily statistics {field} mismatch")
    distribution_names = set(first.distributions)
    if any(set(shard.distributions) != distribution_names for shard in ordered):
        raise ValueError("daily statistics distribution member set mismatch")
    merged_distributions: dict[str, WeightedDistributionStatistic] = {}
    for name in sorted(distribution_names):
        statistic = ordered[0].distributions[name]
        for shard in ordered[1:]:
            statistic = statistic.merge(shard.distributions[name])
        merged_distributions[name] = statistic
    tail_moment_names = set(first.tail_moments)
    if any(set(shard.tail_moments) != tail_moment_names for shard in ordered):
        raise ValueError("daily statistics tail-moment member set mismatch")
    merged_tail_moments: dict[str, WeightedTailMomentStatistic] = {}
    for name in sorted(tail_moment_names):
        statistic = ordered[0].tail_moments[name]
        for shard in ordered[1:]:
            statistic = statistic.merge(shard.tail_moments[name])
        merged_tail_moments[name] = statistic
    return MergedCalibrationStatistics(
        schema_version=first.schema_version,
        calculation_contract_hash=first.calculation_contract_hash,
        config_hash=first.config_hash,
        universe_hash=first.universe_hash,
        scorer_member_set_hash=first.scorer_member_set_hash,
        kernel_bundle_hash=first.kernel_bundle_hash,
        dates=dates,
        business_revisions=tuple(sorted({shard.business_revision for shard in ordered})),
        input_fingerprints=MappingProxyType(
            {shard.date: dict(shard.input_fingerprints) for shard in ordered}
        ),
        distributions=MappingProxyType(merged_distributions),
        tail_moments=MappingProxyType(merged_tail_moments),
        coverage=MappingProxyType(_sum_integer_mappings(shard.coverage for shard in ordered)),
        fallback_counts=MappingProxyType(
            _sum_integer_mappings(shard.fallback_counts for shard in ordered)
        ),
        right_censored_counts=MappingProxyType(
            _sum_integer_mappings(shard.right_censored_counts for shard in ordered)
        ),
        stage_telemetry=MappingProxyType(
            _sum_float_mappings(shard.stage_telemetry for shard in ordered)
        ),
    )


def _sum_integer_mappings(values: Sequence[Mapping[str, int]]) -> dict[str, int]:
    result: dict[str, int] = {}
    for mapping in values:
        for key, value in mapping.items():
            result[key] = result.get(key, 0) + int(value)
    return result


def _sum_float_mappings(values: Sequence[Mapping[str, float]]) -> dict[str, float]:
    result: dict[str, float] = {}
    for mapping in values:
        for key, value in mapping.items():
            result[key] = result.get(key, 0.0) + float(value)
    return result


def _distribution_quality(
    distribution: WeightedDistributionStatistic,
) -> dict[str, object]:
    return {
        "mode": distribution.mode,
        "support_count": len(distribution.support),
        "total_weight": distribution.total_weight,
        "positive_weight": distribution.positive_weight,
        "zero_weight": distribution.zero_weight,
        "histogram_bins": (
            len(distribution.histogram_edges) - 1
            if distribution.histogram_edges
            else None
        ),
    }


def _cdf_artifact(
    distribution: WeightedDistributionStatistic, *, full: bool
) -> dict[str, object]:
    if distribution.positive_weight <= 0.0:
        raise ValueError("CDF estimation requires positive samples")
    cumulative = np.cumsum(np.asarray(distribution.weight, dtype=np.float64))
    if full:
        cumulative = (distribution.zero_weight + cumulative) / distribution.total_weight
        method_id = "weighted_full_distribution_right_continuous_v1"
    else:
        cumulative /= distribution.positive_weight
        method_id = "weighted_positive_conditional_right_continuous_v1"
    if len(cumulative):
        cumulative[-1] = 1.0
    return {
        "method_id": method_id,
        "source_mode": distribution.mode,
        "support": list(distribution.support),
        "cumulative_weight": [float(value) for value in cumulative],
        "zero_mass": distribution.zero_weight / distribution.total_weight,
        "positive_mass": distribution.positive_weight / distribution.total_weight,
    }


def _mapped_family_distribution(
    distribution: WeightedDistributionStatistic,
) -> WeightedDistributionStatistic:
    artifact = _cdf_artifact(distribution, full=True)
    values = list(artifact["cumulative_weight"])
    weights = list(distribution.weight)
    if distribution.zero_weight > 0.0:
        values.append(0.0)
        weights.append(distribution.zero_weight)
    return WeightedDistributionStatistic.from_samples(
        values, weights, mode="exact"
    )


def _jsonable(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(child) for key, child in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(child) for child in value]
    if isinstance(value, np.generic):
        return value.item()
    return value
