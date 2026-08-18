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
    raw_design: np.ndarray
    block_widths: tuple[int, ...]
    interior_knots: int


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
    raw_design = np.empty(
        (features.shape[0], features.shape[1] * width), dtype=np.float64,
        order="F",
    )
    transformers: list[SplineTransformer] = []
    block_widths: list[int] = []
    offset = 0
    for column in range(features.shape[1]):
        transformer = SplineTransformer(
            n_knots=interior_knots + 2, degree=3, knots="quantile",
            extrapolation="constant", include_bias=False,
        )
        basis = transformer.fit_transform(features[:, [column]])
        block_width = basis.shape[1]
        if block_width != width:
            raise ContractError("P-spline basis width differs from the frozen formula")
        raw_design[:, offset:offset + block_width] = basis
        transformers.append(transformer)
        block_widths.append(block_width)
        offset += block_width
    raw_design.setflags(write=False)
    return PSplineDesign(
        tuple(transformers), raw_design, tuple(block_widths), interior_knots,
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
        target.shape != (design.raw_design.shape[0],)
        or weight.shape != target.shape
        or not np.isfinite(target).all()
        or not np.isfinite(weight).all()
        or np.any(weight < 0)
        or float(weight.sum()) <= 0
    ):
        raise ContractError("P-spline backfit inputs are invalid")
    total = float(weight.sum())
    y_mean = float(np.average(target, weights=weight))
    basis_means: list[np.ndarray] = []
    block_slices: list[slice] = []
    penalties: list[np.ndarray] = []
    offset = 0
    for width in design.block_widths:
        block_slice = slice(offset, offset + width)
        block = design.raw_design[:, block_slice]
        mean = np.average(block, axis=0, weights=weight)
        basis_means.append(mean)
        block_slices.append(block_slice)
        penalties.append(second_difference_penalty(width))
        offset += width
    centered_target = target - y_mean
    gram, rhs = _chunked_gram_rhs(
        design,
        tuple(basis_means),
        tuple(block_slices),
        weight,
        centered_target,
        row_block_size=row_block_size,
    )
    gram = 0.5 * (gram + gram.T)
    return PSplineBackfitStatistics(
        design=design,
        basis_means=tuple(basis_means),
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


def _basis_means_exact(
    design: PSplineDesign, weight: np.ndarray,
) -> tuple[tuple[np.ndarray, ...], tuple[slice, ...]]:
    means: list[np.ndarray] = []
    slices: list[slice] = []
    offset = 0
    for width in design.block_widths:
        block_slice = slice(offset, offset + width)
        # SplineTransformer returns each standalone basis Fortran-contiguous.
        # Preserve that layout so NumPy takes the same weighted-reduction path.
        block = np.array(design.raw_design[:, block_slice], copy=True, order="F")
        means.append(np.average(block, axis=0, weights=weight))
        slices.append(block_slice)
        offset += width
    return tuple(means), tuple(slices)


def _centered_design_exact(
    design: PSplineDesign,
    basis_means: tuple[np.ndarray, ...],
    block_slices: tuple[slice, ...],
) -> np.ndarray:
    # np.column_stack of the frozen Fortran-contiguous basis blocks produced a
    # Fortran-contiguous wide design.  Keep that layout because BLAS GEMV for
    # the RHS otherwise changes its last bits even when every design value is
    # identical.
    centered = np.empty(design.raw_design.shape, dtype=np.float64, order="F")
    for basis_mean, block_slice in zip(basis_means, block_slices, strict=True):
        block = np.array(design.raw_design[:, block_slice], copy=True, order="F")
        block -= basis_mean
        centered[:, block_slice] = block
    return centered


def _chunked_gram_rhs(
    design: PSplineDesign,
    basis_means: tuple[np.ndarray, ...],
    block_slices: tuple[slice, ...],
    weight: np.ndarray,
    centered_target: np.ndarray,
    *,
    row_block_size: int,
) -> tuple[np.ndarray, np.ndarray]:
    if row_block_size < 1:
        raise ContractError("P-spline Gram row block size must be positive")
    width = design.raw_design.shape[1]
    gram = np.zeros((width, width), dtype=np.float64)
    rhs = np.zeros(width, dtype=np.float64)
    for start in range(0, design.raw_design.shape[0], row_block_size):
        stop = min(start + row_block_size, design.raw_design.shape[0])
        # Preserve the frozen full-design column-major layout inside every
        # row block.  For the weakly penalized systems, switching the block to
        # row-major selects a materially different BLAS accumulation kernel
        # and amplifies rounding through an ill-conditioned solve.
        chunk = np.array(design.raw_design[start:stop], copy=True, order="F")
        for basis_mean, block_slice in zip(basis_means, block_slices, strict=True):
            chunk[:, block_slice] -= basis_mean
        chunk_weight = weight[start:stop]
        gram += chunk.T @ (chunk_weight[:, None] * chunk)
        rhs += chunk.T @ (chunk_weight * centered_target[start:stop])
    return gram, rhs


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
    y_mean = float(np.average(target, weights=weight))
    design_value = build_pspline_design(
        features, interior_knots=interior_knots,
    ) if design is None else design
    if (
        design_value.interior_knots != interior_knots
        or design_value.raw_design.shape[0] != features.shape[0]
        or len(design_value.block_widths) != features.shape[1]
    ):
        raise ContractError("cached P-spline design does not align with fit inputs")
    basis_means, block_slices = _basis_means_exact(design_value, weight)
    penalties: list[np.ndarray] = []
    for width in design_value.block_widths:
        penalties.append(second_difference_penalty(width))
    penalty = np.zeros((design_value.raw_design.shape[1], design_value.raw_design.shape[1]))
    offset = 0
    for block_penalty in penalties:
        width = block_penalty.shape[0]
        penalty[offset:offset + width, offset:offset + width] = smoothness_lambda * block_penalty
        offset += width
    centered_target = target - y_mean
    if gram_row_block_size is None:
        centered_design = _centered_design_exact(
            design_value, basis_means, block_slices,
        )
        gram = centered_design.T @ (weight[:, None] * centered_design)
        rhs = centered_design.T @ (weight * centered_target)
    else:
        gram, rhs = _chunked_gram_rhs(
            design_value, basis_means, block_slices, weight, centered_target,
            row_block_size=gram_row_block_size,
        )
    system = gram + weight.sum() * penalty
    diagonal_scale = float(np.trace(system) / system.shape[0])
    if not np.isfinite(diagonal_scale) or diagonal_scale <= 0.0:
        raise ContractError("P-spline linear system has invalid diagonal scale")
    stabilized_system = system + (
        PSPLINE_LINEAR_SYSTEM_RELATIVE_JITTER * diagonal_scale
    ) * np.eye(system.shape[0])
    coefficient = np.linalg.solve(stabilized_system, rhs)
    edf = float(np.trace(np.linalg.solve(stabilized_system, gram)))
    split = np.cumsum(design_value.block_widths)[:-1]
    return PSplineFit(
        design_value.transformers, basis_means,
        tuple(np.split(coefficient, split)), y_mean, edf,
    )
