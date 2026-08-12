"""Approved predictive PCA/PCR and weighted PLS representations."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .contracts import ContractError
from .linear_models import LinearFit, fit_weighted_ridge
from .structural import PCAResult, weighted_pca


PCR_DIMENSIONS = (5, 10, 20, 40, 80)
PLS_DIMENSIONS = (1, 2, 3, 5, 8, 10, 15, 20)


@dataclass(frozen=True)
class PCRFit:
    pca: PCAResult
    ridge: LinearFit
    dimension: int

    def predict(self, x: np.ndarray) -> np.ndarray:
        return self.ridge.predict(self.pca.transform(x, n_components=self.dimension))


def fit_pcr_ridge(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    dimension: int,
    normalized_lambda: float,
    pca: PCAResult | None = None,
) -> PCRFit:
    if dimension not in PCR_DIMENSIONS:
        raise ContractError(f"PCR dimension must be one of {PCR_DIMENSIONS}")
    decomposition = weighted_pca(x, sample_weight) if pca is None else pca
    scores = decomposition.transform(x, n_components=dimension)
    ridge = fit_weighted_ridge(scores, y, sample_weight, normalized_lambda=normalized_lambda)
    return PCRFit(decomposition, ridge, dimension)


@dataclass(frozen=True)
class WeightedPLSFit:
    x_mean: np.ndarray
    y_mean: float
    weights: np.ndarray
    loadings: np.ndarray
    rotations: np.ndarray
    coefficient: np.ndarray
    dimension: int

    def predict(self, x: np.ndarray) -> np.ndarray:
        features = np.asarray(x, dtype=np.float64)
        return self.y_mean + (features - self.x_mean) @ self.coefficient


def fit_weighted_pls(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, dimension: int) -> WeightedPLSFit:
    if dimension not in PLS_DIMENSIONS:
        raise ContractError(f"PLS dimension must be one of {PLS_DIMENSIONS}")
    features = np.asarray(x, dtype=np.float64)
    target = np.asarray(y, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    if features.ndim != 2 or target.shape != (features.shape[0],) or weight.shape != target.shape or not np.isfinite(features).all() or not np.isfinite(target).all() or not np.isfinite(weight).all() or weight.sum() <= 0:
        raise ContractError("weighted PLS inputs are invalid")
    x_mean = np.average(features, axis=0, weights=weight)
    y_mean = float(np.average(target, weights=weight))
    scale = np.sqrt(weight / weight.sum())
    residual_x = (features - x_mean) * scale[:, None]
    residual_y = (target - y_mean) * scale
    weights_out: list[np.ndarray] = []
    loadings: list[np.ndarray] = []
    y_loadings: list[float] = []
    for _ in range(dimension):
        direction = residual_x.T @ residual_y
        norm = float(np.linalg.norm(direction))
        if norm <= 1e-12:
            raise ContractError("weighted PLS requested dimension exceeds covariance rank")
        direction /= norm
        # Twice re-orthogonalize X weights against prior weights.
        for _pass in range(2):
            for previous in weights_out:
                direction -= previous * float(previous @ direction)
            direction_norm = float(np.linalg.norm(direction))
            if direction_norm <= 1e-12:
                raise ContractError("weighted PLS orthogonalization degenerated")
            direction /= direction_norm
        pivot = int(np.argmax(np.abs(direction)))
        if direction[pivot] < 0:
            direction *= -1
        score = residual_x @ direction
        denominator = float(score @ score)
        if denominator <= 1e-12:
            raise ContractError("weighted PLS score degenerated")
        loading = residual_x.T @ score / denominator
        y_loading = float(residual_y @ score / denominator)
        residual_x -= np.outer(score, loading)
        residual_y -= score * y_loading
        weights_out.append(direction.copy())
        loadings.append(loading)
        y_loadings.append(y_loading)
    weight_matrix = np.column_stack(weights_out)
    loading_matrix = np.column_stack(loadings)
    try:
        rotations = weight_matrix @ np.linalg.inv(loading_matrix.T @ weight_matrix)
    except np.linalg.LinAlgError as exc:
        raise ContractError("weighted PLS rotation solve failed") from exc
    coefficient = rotations @ np.asarray(y_loadings)
    return WeightedPLSFit(x_mean, y_mean, weight_matrix, loading_matrix, rotations, coefficient, dimension)
