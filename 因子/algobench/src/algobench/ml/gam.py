"""Proper additive P-spline regression with second-difference penalties."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.linalg import cho_factor, cho_solve
from sklearn.preprocessing import SplineTransformer

from .contracts import ContractError


PSPLINE_LINEAR_SYSTEM_RELATIVE_JITTER = 1.0e-6


@dataclass(frozen=True)
class PSplineFit:
    transformers: tuple[SplineTransformer, ...]
    basis_means: tuple[np.ndarray, ...]
    coefficients: tuple[np.ndarray, ...]
    intercept: float
    effective_degrees_of_freedom: float

    def predict(self, x: np.ndarray) -> np.ndarray:
        features = np.asarray(x, dtype=np.float64)
        prediction = np.full(features.shape[0], self.intercept)
        for index, (transformer, basis_mean, coefficient) in enumerate(zip(self.transformers, self.basis_means, self.coefficients, strict=True)):
            prediction += (transformer.transform(features[:, [index]]) - basis_mean) @ coefficient
        return prediction


@dataclass(frozen=True)
class PSplineDesign:
    transformers: tuple[SplineTransformer, ...]
    features: np.ndarray
    block_widths: tuple[int, ...]
    interior_knots: int

    @property
    def shape(self) -> tuple[int, int]:
        return self.features.shape[0], sum(self.block_widths)


@dataclass(frozen=True)
class PSplineBackfitStatistics:
    design: PSplineDesign
    basis_means: tuple[np.ndarray, ...]
    block_slices: tuple[slice, ...]
    penalties: tuple[np.ndarray, ...]
    gram: np.ndarray
    rhs: np.ndarray
    y_mean: float
    total_weight: float


def second_difference_penalty(n_basis: int) -> np.ndarray:
    if n_basis < 3:
        raise ContractError("cubic P-spline needs at least three basis functions")
    difference = np.diff(np.eye(n_basis), n=2, axis=0)
    return difference.T @ difference


def build_pspline_design(x: np.ndarray, *, interior_knots: int) -> PSplineDesign:
    features = np.asarray(x, dtype=np.float64)
    if (
        features.ndim != 2
        or features.shape[1] > 127
        or not np.isfinite(features).all()
        or interior_knots not in {4, 6, 8}
    ):
        raise ContractError("P-spline design inputs are invalid")
    width = interior_knots + 3
    transformers: list[SplineTransformer] = []
    block_widths: list[int] = []
    for column in range(features.shape[1]):
        transformer = SplineTransformer(
            n_knots=interior_knots + 2, degree=3, knots="quantile",
            extrapolation="constant", include_bias=False,
        )
        transformer.fit(features[:, [column]])
        block_width = int(transformer.n_features_out_)
        if block_width != width:
            raise ContractError("P-spline basis width differs from the frozen formula")
        transformers.append(transformer)
        block_widths.append(block_width)
    return PSplineDesign(
        tuple(transformers), features, tuple(block_widths), interior_knots,
    )


def prepare_pspline_backfit_statistics(
    design: PSplineDesign,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    row_block_size: int = 50_000,
) -> PSplineBackfitStatistics:
    """Reduce the full-row spline problem to reusable small-matrix statistics.

    The O(n) scan is performed once for an exact (fold, H, knot-count) key.
    Every smoothness candidate thereafter solves only the frozen basis Gram.
    Chunking bounds temporary memory and avoids re-reading the raw design for
    every backfitting sweep or lambda.
    """

    target = np.asarray(y, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    if (
        target.shape != (design.features.shape[0],)
        or weight.shape != target.shape
        or not np.isfinite(target).all()
        or not np.isfinite(weight).all()
        or np.any(weight < 0)
        or float(weight.sum()) <= 0
    ):
        raise ContractError("P-spline backfit inputs are invalid")
    total = float(weight.sum())
    y_mean = float(np.average(target, weights=weight))
    block_slices: list[slice] = []
    penalties: list[np.ndarray] = []
    offset = 0
    for width in design.block_widths:
        block_slice = slice(offset, offset + width)
        block_slices.append(block_slice)
        penalties.append(second_difference_penalty(width))
        offset += width
    gram, rhs, basis_means = _chunked_gram_rhs(
        design,
        tuple(block_slices),
        weight,
        target,
        row_block_size=row_block_size,
    )
    gram = 0.5 * (gram + gram.T)
    return PSplineBackfitStatistics(
        design=design,
        basis_means=basis_means,
        block_slices=tuple(block_slices),
        penalties=tuple(penalties),
        gram=gram,
        rhs=rhs,
        y_mean=y_mean,
        total_weight=total,
    )


def _centered_block_matvec(
    block: np.ndarray, mean: np.ndarray, coefficient: np.ndarray,
) -> np.ndarray:
    return block @ coefficient - float(mean @ coefficient)


def _centered_block_rhs(
    block: np.ndarray, mean: np.ndarray, weighted_values: np.ndarray,
) -> np.ndarray:
    return block.T @ weighted_values - mean * float(weighted_values.sum())


def fit_pspline_gam_backfit(
    prepared: PSplineBackfitStatistics,
    *,
    smoothness_lambda: float,
    initial_coefficients: tuple[np.ndarray, ...] | None = None,
    max_sweeps: int = 1000,
    relative_update_tolerance: float = 1.0e-10,
    kkt_tolerance: float = 1.0e-7,
) -> PSplineFit:
    """Solve the exact additive penalized loss from reusable statistics.

    ``max_sweeps`` and update/KKT tolerances remain accepted for API
    compatibility, but the v2 backend uses a direct small-matrix solve.  This
    preserves the original coefficient and EDF definitions while eliminating
    all n-row work from the lambda path.
    """

    if smoothness_lambda not in {100.0, 10.0, 1.0, 0.1}:
        raise ContractError("P-spline smoothness lambda is outside the frozen table")
    if max_sweeps <= 0 or relative_update_tolerance <= 0 or kkt_tolerance <= 0:
        raise ContractError("P-spline backfit convergence contract is invalid")
    widths = prepared.design.block_widths
    if initial_coefficients is not None and (
        len(initial_coefficients) != len(widths)
        or any(
            np.asarray(value).shape != (width,)
            for value, width in zip(initial_coefficients, widths, strict=True)
        )
    ):
        raise ContractError("P-spline warm start does not align")
    penalty = np.zeros_like(prepared.gram)
    offset = 0
    for block_penalty in prepared.penalties:
        width = block_penalty.shape[0]
        penalty[offset:offset + width, offset:offset + width] = block_penalty
        offset += width
    system = prepared.gram + prepared.total_weight * smoothness_lambda * penalty
    diagonal_scale = float(np.trace(system) / system.shape[0])
    if not np.isfinite(diagonal_scale) or diagonal_scale <= 0.0:
        raise ContractError("P-spline sufficient-statistic system scale is invalid")
    stabilized = system + (
        PSPLINE_LINEAR_SYSTEM_RELATIVE_JITTER * diagonal_scale
    ) * np.eye(system.shape[0])
    factor = cho_factor(stabilized, lower=True, check_finite=False)
    coefficient = cho_solve(factor, prepared.rhs, check_finite=False)
    residual = float(
        np.linalg.norm(stabilized @ coefficient - prepared.rhs)
        / max(1.0, np.linalg.norm(prepared.rhs))
    )
    if not np.isfinite(coefficient).all() or residual > 1.0e-8:
        raise ContractError(f"P-spline sufficient-statistic solve failed: {residual}")
    edf = float(np.trace(cho_solve(
        factor, prepared.gram, check_finite=False,
    )))
    coefficients = tuple(np.split(coefficient, np.cumsum(widths)[:-1]))
    return PSplineFit(
        prepared.design.transformers,
        prepared.basis_means,
        coefficients,
        prepared.y_mean,
        edf,
    )


def predict_pspline_path(
    fits: tuple[PSplineFit, ...], x: np.ndarray,
) -> np.ndarray:
    """Predict a common P-spline lambda path with one basis transform.

    All fits in a production task share the exact fold/H/knot statistics.  The
    legacy candidate loop transformed every feature once per lambda; this
    routine transforms it once and multiplies all registered coefficients.
    """

    if not fits:
        raise ContractError("P-spline prediction path is empty")
    features = np.asarray(x, dtype=np.float64)
    reference = fits[0]
    if features.ndim != 2 or features.shape[1] != len(reference.transformers):
        raise ContractError("P-spline path prediction shape differs")
    for fit in fits[1:]:
        if (
            len(fit.transformers) != len(reference.transformers)
            or any(
                left is not right
                for left, right in zip(
                    fit.transformers, reference.transformers, strict=True,
                )
            )
            or any(
                not np.array_equal(left, right)
                for left, right in zip(
                    fit.basis_means, reference.basis_means, strict=True,
                )
            )
        ):
            raise ContractError("P-spline path does not share one frozen basis")
    prediction = np.broadcast_to(
        np.asarray([fit.intercept for fit in fits], dtype=np.float64),
        (features.shape[0], len(fits)),
    ).copy()
    for index, transformer in enumerate(reference.transformers):
        basis = transformer.transform(features[:, [index]])
        basis -= reference.basis_means[index]
        coefficients = np.column_stack([
            fit.coefficients[index] for fit in fits
        ])
        prediction += basis @ coefficients
    return prediction


def _chunked_gram_rhs(
    design: PSplineDesign,
    block_slices: tuple[slice, ...],
    weight: np.ndarray,
    target: np.ndarray,
    *,
    row_block_size: int,
) -> tuple[np.ndarray, np.ndarray, tuple[np.ndarray, ...]]:
    if row_block_size < 1:
        raise ContractError("P-spline Gram row block size must be positive")
    width = design.shape[1]
    gram = np.zeros((width, width), dtype=np.float64)
    rhs = np.zeros(width, dtype=np.float64)
    weighted_sum = np.zeros(width, dtype=np.float64)
    weighted_target_sum = float(weight @ target)
    total_weight = float(weight.sum())
    for start in range(0, design.features.shape[0], row_block_size):
        stop = min(start + row_block_size, design.features.shape[0])
        chunk = np.empty((stop - start, width), dtype=np.float64, order="F")
        for column, (transformer, block_slice) in enumerate(zip(
            design.transformers, block_slices, strict=True,
        )):
            chunk[:, block_slice] = transformer.transform(
                design.features[start:stop, column:column + 1],
            )
        chunk_weight = weight[start:stop]
        weighted_sum += chunk.T @ chunk_weight
        rhs += chunk.T @ (chunk_weight * target[start:stop])
        # Reuse the only wide temporary for the weighted Gram.
        chunk *= np.sqrt(chunk_weight)[:, None]
        gram += chunk.T @ chunk
    mean = weighted_sum / total_weight
    gram -= total_weight * np.outer(mean, mean)
    rhs -= mean * weighted_target_sum
    return gram, rhs, tuple(np.split(mean, np.cumsum(design.block_widths)[:-1]))


def fit_pspline_gam(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    interior_knots: int,
    smoothness_lambda: float,
    design: PSplineDesign | None = None,
    gram_row_block_size: int | None = None,
) -> PSplineFit:
    features = np.asarray(x, dtype=np.float64)
    target = np.asarray(y, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    if features.ndim != 2 or target.shape != (features.shape[0],) or weight.shape != target.shape or features.shape[1] > 127 or not np.isfinite(features).all() or not np.isfinite(target).all() or not np.isfinite(weight).all():
        raise ContractError("P-spline inputs are invalid")
    if interior_knots not in {4, 6, 8} or smoothness_lambda not in {100.0, 10.0, 1.0, 0.1}:
        raise ContractError("P-spline hyperparameters are outside the frozen table")
    design_value = build_pspline_design(
        features, interior_knots=interior_knots,
    ) if design is None else design
    if (
        design_value.interior_knots != interior_knots
        or design_value.features.shape != features.shape
        or len(design_value.block_widths) != features.shape[1]
    ):
        raise ContractError("cached P-spline design does not align with fit inputs")
    prepared = prepare_pspline_backfit_statistics(
        design_value, target, weight,
        row_block_size=(50_000 if gram_row_block_size is None else gram_row_block_size),
    )
    return fit_pspline_gam_backfit(
        prepared, smoothness_lambda=smoothness_lambda,
    )
