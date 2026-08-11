"""Proper additive P-spline regression with second-difference penalties."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from sklearn.preprocessing import SplineTransformer

from .contracts import ContractError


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


def second_difference_penalty(n_basis: int) -> np.ndarray:
    if n_basis < 3:
        raise ContractError("cubic P-spline needs at least three basis functions")
    difference = np.diff(np.eye(n_basis), n=2, axis=0)
    return difference.T @ difference


def fit_pspline_gam(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, interior_knots: int, smoothness_lambda: float) -> PSplineFit:
    features = np.asarray(x, dtype=np.float64)
    target = np.asarray(y, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    if features.ndim != 2 or target.shape != (features.shape[0],) or weight.shape != target.shape or features.shape[1] > 127 or not np.isfinite(features).all() or not np.isfinite(target).all() or not np.isfinite(weight).all():
        raise ContractError("P-spline inputs are invalid")
    if interior_knots not in {4, 6, 8} or smoothness_lambda not in {100.0, 10.0, 1.0, 0.1}:
        raise ContractError("P-spline hyperparameters are outside the frozen table")
    x_mean = np.average(features, axis=0, weights=weight)
    y_mean = float(np.average(target, weights=weight))
    transformers: list[SplineTransformer] = []
    basis_means: list[np.ndarray] = []
    blocks: list[np.ndarray] = []
    penalties: list[np.ndarray] = []
    for column in range(features.shape[1]):
        transformer = SplineTransformer(n_knots=interior_knots + 2, degree=3, knots="quantile", extrapolation="constant", include_bias=False)
        basis = transformer.fit_transform(features[:, [column]])
        basis_mean = np.average(basis, axis=0, weights=weight)
        basis -= basis_mean
        transformers.append(transformer)
        basis_means.append(basis_mean)
        blocks.append(basis)
        penalties.append(second_difference_penalty(basis.shape[1]))
    design = np.column_stack(blocks)
    penalty = np.zeros((design.shape[1], design.shape[1]))
    offset = 0
    for block_penalty in penalties:
        width = block_penalty.shape[0]
        penalty[offset:offset + width, offset:offset + width] = smoothness_lambda * block_penalty
        offset += width
    gram = design.T @ (weight[:, None] * design)
    system = gram + weight.sum() * penalty
    rhs = design.T @ (weight * (target - y_mean))
    coefficient = np.linalg.solve(system + 1e-12 * np.eye(system.shape[0]), rhs)
    edf = float(np.trace(np.linalg.solve(system + 1e-12 * np.eye(system.shape[0]), gram)))
    split = np.cumsum([block.shape[1] for block in blocks])[:-1]
    return PSplineFit(tuple(transformers), tuple(basis_means), tuple(np.split(coefficient, split)), y_mean, edf)
