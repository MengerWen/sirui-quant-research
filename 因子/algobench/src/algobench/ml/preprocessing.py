"""Leakage-free same-day robust preprocessing and tail telemetry."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
from typing import Any, Iterable, Mapping

import numpy as np

from .contracts import ContractError


MAD_NORMALIZER = 1.4826
IQR_NORMALIZER = 1.349
DEFAULT_ABS_TOL = 1.0e-12
DEFAULT_REL_TOL = 1.0e-10
TAIL_PROBABILITIES = (0.001, 0.005, 0.01, 0.05)


@dataclass(frozen=True)
class TransformTelemetry:
    count: int
    finite_count: int
    missing_count: int
    missing_rate: float
    zero_mass: float
    unique_count: int
    center: float | None
    scale: float | None
    scale_source: str | None
    fallback_flag: bool
    constant_flag: bool
    insufficient_flag: bool
    clip_count: int
    clip_rate: float


@dataclass(frozen=True)
class RobustTransform:
    values: np.ndarray
    telemetry: TransformTelemetry
    valid_mask: np.ndarray


@dataclass(frozen=True)
class DayTransform:
    values: np.ndarray
    factor_telemetry: tuple[TransformTelemetry, ...]
    raw_prediction_mask: np.ndarray
    invalid_feature_cross_section: bool
    all_constant_factors: bool


def minimum_cross_section_count(n_source_rows: int) -> int:
    if n_source_rows < 0:
        raise ContractError("n_source_rows must be nonnegative")
    return max(1000, math.ceil(0.5 * n_source_rows))


def _scale_tolerance(values: np.ndarray, absolute_floor: float, relative_multiplier: float) -> float:
    magnitude = float(np.max(np.abs(values))) if values.size else 0.0
    return max(float(absolute_floor), float(relative_multiplier) * magnitude)


def robust_transform_1d(
    raw: Iterable[float],
    *,
    min_finite_count: int,
    clip: float | None = 10.0,
    constant_is_invalid: bool = False,
    absolute_floor: float = DEFAULT_ABS_TOL,
    relative_multiplier: float = DEFAULT_REL_TOL,
) -> RobustTransform:
    """Transform one date/column using only values supplied in ``raw``."""
    values = np.asarray(raw, dtype=np.float64)
    if values.ndim != 1:
        raise ContractError("robust_transform_1d expects one dimension")
    finite = np.isfinite(values)
    observed = values[finite]
    n = int(values.size)
    finite_count = int(finite.sum())
    missing_count = n - finite_count
    insufficient = finite_count < int(min_finite_count)
    out = np.zeros(n, dtype=np.float64)
    center: float | None = None
    scale: float | None = None
    source: str | None = None
    constant = False
    clip_count = 0

    if not insufficient and observed.size:
        center = float(np.median(observed))
        mad = MAD_NORMALIZER * float(np.median(np.abs(observed - center)))
        q25, q75 = np.quantile(observed, (0.25, 0.75), method="linear")
        iqr_scale = float(q75 - q25) / IQR_NORMALIZER
        std_scale = float(np.std(observed, ddof=0))
        tol = _scale_tolerance(observed, absolute_floor, relative_multiplier)
        for candidate_source, candidate in (("mad", mad), ("iqr", iqr_scale), ("std", std_scale)):
            if np.isfinite(candidate) and candidate > tol:
                source = candidate_source
                scale = float(candidate)
                break
        if scale is None:
            constant = True
        else:
            z = (observed - center) / scale
            if clip is not None:
                clip_count = int(np.count_nonzero(np.abs(z) > clip))
                z = np.clip(z, -clip, clip)
            out[finite] = z

    if constant_is_invalid and constant:
        insufficient = True
    zero_mass = float(np.count_nonzero(observed == 0.0) / finite_count) if finite_count else 0.0
    telemetry = TransformTelemetry(
        count=n,
        finite_count=finite_count,
        missing_count=missing_count,
        missing_rate=(missing_count / n if n else 0.0),
        zero_mass=zero_mass,
        unique_count=int(np.unique(observed).size),
        center=center,
        scale=scale,
        scale_source=source,
        fallback_flag=source in {"iqr", "std"},
        constant_flag=constant,
        insufficient_flag=insufficient,
        clip_count=clip_count,
        clip_rate=(clip_count / finite_count if finite_count else 0.0),
    )
    return RobustTransform(out, telemetry, finite)


def transform_feature_day(
    raw_x: np.ndarray,
    *,
    min_finite_count: int | None = None,
    mode: str = "same_day_robust_z_clip10",
) -> DayTransform:
    x = np.asarray(raw_x, dtype=np.float64)
    if x.ndim != 2:
        raise ContractError("feature day must be a two-dimensional rows-by-factors array")
    if x.shape[1] != 127:
        raise ContractError(f"feature day must contain exactly 127 factors, got {x.shape[1]}")
    if mode not in {"same_day_robust_z_clip10", "no_clipping_development_only"}:
        raise ContractError(f"unknown preprocessing mode: {mode}")
    threshold = minimum_cross_section_count(x.shape[0]) if min_finite_count is None else int(min_finite_count)
    clip = 10.0 if mode == "same_day_robust_z_clip10" else None
    columns: list[np.ndarray] = []
    telemetry: list[TransformTelemetry] = []
    for column in range(x.shape[1]):
        result = robust_transform_1d(x[:, column], min_finite_count=threshold, clip=clip)
        columns.append(result.values)
        telemetry.append(result.telemetry)
    transformed = np.column_stack(columns)
    insufficient = any(item.insufficient_flag for item in telemetry)
    all_constant = all(item.constant_flag for item in telemetry)
    return DayTransform(
        values=transformed,
        factor_telemetry=tuple(telemetry),
        raw_prediction_mask=np.isfinite(x).any(axis=1),
        invalid_feature_cross_section=insufficient or all_constant,
        all_constant_factors=all_constant,
    )


def transform_target_day(raw_y: Iterable[float], *, n_source_x_rows: int) -> RobustTransform:
    result = robust_transform_1d(
        raw_y,
        min_finite_count=minimum_cross_section_count(n_source_x_rows),
        clip=10.0,
        constant_is_invalid=True,
    )
    if len(result.values) != n_source_x_rows:
        raise ContractError("target and source X row counts differ")
    return result


def _bias_corrected_shape(x: np.ndarray) -> tuple[float | None, float | None]:
    n = x.size
    if n < 3:
        return None, None
    centered = x - np.mean(x)
    m2 = float(np.mean(centered**2))
    if m2 <= DEFAULT_ABS_TOL:
        return None, None
    g1 = float(np.mean(centered**3) / m2**1.5)
    skew = math.sqrt(n * (n - 1)) / (n - 2) * g1
    kurt = None
    if n >= 4:
        g2 = float(np.mean(centered**4) / m2**2 - 3.0)
        kurt = ((n - 1) / ((n - 2) * (n - 3))) * ((n + 1) * g2 + 6.0)
    return skew, kurt


def _fractional_top_membership(scores: np.ndarray, fraction: float) -> np.ndarray:
    target_mass = fraction * scores.size
    membership = np.zeros(scores.size, dtype=np.float64)
    if target_mass <= 0 or not scores.size:
        return membership
    order = np.argsort(-scores, kind="stable")
    boundary_position = min(int(math.ceil(target_mass)) - 1, scores.size - 1)
    boundary = scores[order[boundary_position]]
    above = scores > boundary
    tied = scores == boundary
    membership[above] = 1.0
    remaining = target_mass - float(above.sum())
    if remaining > 0 and tied.any():
        membership[tied] = remaining / float(tied.sum())
    return membership


def tail_diagnostics(raw: Iterable[float]) -> dict[str, Any]:
    values = np.asarray(raw, dtype=np.float64)
    finite = values[np.isfinite(values)]
    count = int(values.size)
    n = int(finite.size)
    base: dict[str, Any] = {
        "count": count,
        "finite_count": n,
        "coverage": n / count if count else 0.0,
        "zero_mass": float(np.count_nonzero(finite == 0.0) / n) if n else 0.0,
        "unique_count": int(np.unique(finite).size),
    }
    if not n:
        return {**base, "status": "no_finite_values"}
    probs = (0.0, 0.001, 0.005, 0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99, 0.995, 0.999, 1.0)
    quantiles = np.quantile(finite, probs, method="linear")
    center = float(np.median(finite))
    mean = float(np.mean(finite))
    mad = float(np.median(np.abs(finite - center)))
    q25, q75 = np.quantile(finite, (0.25, 0.75), method="linear")
    std = float(np.std(finite, ddof=0))
    skew, kurt = _bias_corrected_shape(finite)
    scale_result = robust_transform_1d(finite, min_finite_count=1, clip=None)
    abs_z = np.abs(scale_result.values)
    abs_dev = np.abs(finite - center)
    variance_dev = (finite - mean) ** 2
    contributions: dict[str, Any] = {}
    for fraction in TAIL_PROBABILITIES:
        membership = _fractional_top_membership(abs_z, fraction)
        abs_denom = float(abs_dev.sum())
        var_denom = float(variance_dev.sum())
        key = f"top_{fraction:g}"
        contributions[key] = {
            "absolute_deviation_share": (float(np.dot(membership, abs_dev)) / abs_denom if abs_denom > DEFAULT_ABS_TOL else None),
            "variance_share": (float(np.dot(membership, variance_dev)) / var_denom if var_denom > DEFAULT_ABS_TOL else None),
            "status": "ok" if abs_denom > DEFAULT_ABS_TOL and var_denom > DEFAULT_ABS_TOL else "degenerate_denominator",
        }
    return {
        **base,
        "status": "ok",
        "quantiles": {f"q{100*p:g}": float(v) for p, v in zip(probs, quantiles, strict=True)},
        "mean": mean,
        "std": std,
        "median": center,
        "mad": mad,
        "iqr": float(q75 - q25),
        "skewness": skew,
        "excess_kurtosis": kurt,
        "robust_z_exceedance": {
            str(bound): {"count": int(np.count_nonzero(abs_z > bound)), "rate": float(np.mean(abs_z > bound))}
            for bound in (5.0, 10.0, 20.0)
        },
        "tail_contribution": contributions,
        "constant_flag": scale_result.telemetry.constant_flag,
        "industry_concentration_status": "not_run_source_contract_absent",
        "size_exposure_status": "not_run_source_contract_absent",
    }


def aggregate_concentration(shares: Mapping[str, float]) -> dict[str, float | None]:
    clean = np.asarray([float(v) for v in shares.values() if np.isfinite(v) and v >= 0], dtype=np.float64)
    total = float(clean.sum())
    if total <= DEFAULT_ABS_TOL:
        return {"hhi": None, "effective_n": None, "top1_share": None, "top5_share": None}
    normalized = clean / total
    hhi = float(np.sum(normalized**2))
    ordered = np.sort(normalized)[::-1]
    return {
        "hhi": hhi,
        "effective_n": 1.0 / hhi,
        "top1_share": float(ordered[0]),
        "top5_share": float(ordered[:5].sum()),
    }


def telemetry_record(item: TransformTelemetry) -> dict[str, Any]:
    return asdict(item)
