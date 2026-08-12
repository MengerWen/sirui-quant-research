"""Proper additive P-spline regression with second-difference penalties."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from sklearn.preprocessing import SplineTransformer

from .contracts import ContractError


PSPLINE_LINEAR_SYSTEM_RELATIVE_JITTER = 1.0e-10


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
    raw_design = np.empty((features.shape[0], features.shape[1] * width), dtype=np.float64)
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
