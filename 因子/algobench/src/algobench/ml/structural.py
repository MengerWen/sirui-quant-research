"""Weighted structural PCA, dimensions, and deterministic component alignment."""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np
from scipy.linalg import eigh
from scipy.optimize import linear_sum_assignment
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform
from sklearn.decomposition import FastICA

from .contracts import ContractError


@dataclass(frozen=True)
class PCAResult:
    mean: np.ndarray
    eigenvalues: np.ndarray
    components: np.ndarray
    numerical_rank: int
    condition_number: float | None
    participation_ratio: float | None
    effective_rank: float | None
    cumulative_dimensions: dict[str, int | None]

    def transform(self, x: np.ndarray, *, n_components: int) -> np.ndarray:
        if n_components < 1 or n_components > self.numerical_rank:
            raise ContractError("PCA component count exceeds numerical rank")
        return (np.asarray(x, dtype=np.float64) - self.mean) @ self.components[:, :n_components]


def weighted_pca(x: np.ndarray, sample_weight: np.ndarray) -> PCAResult:
    features = np.asarray(x, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    if features.ndim != 2 or weight.shape != (features.shape[0],) or not np.isfinite(features).all() or not np.isfinite(weight).all() or weight.sum() <= 0:
        raise ContractError("weighted PCA inputs are invalid")
    mean = np.average(features, axis=0, weights=weight)
    centered = features - mean
    covariance = centered.T @ (weight[:, None] * centered) / weight.sum()
    eigenvalues, components = eigh(covariance, driver="evd", check_finite=True)
    eigenvalues = eigenvalues[::-1]
    components = components[:, ::-1]
    eigen_tol = max(1e-12, 1e-10 * max(0.0, float(eigenvalues[0])))
    if float(eigenvalues.min()) < -eigen_tol:
        raise ContractError("weighted PCA covariance has materially negative eigenvalues")
    eigenvalues = np.where(eigenvalues < 0, 0.0, eigenvalues)
    for index in range(components.shape[1]):
        pivot = int(np.argmax(np.abs(components[:, index])))
        if components[pivot, index] < 0:
            components[:, index] *= -1
    rank = int(np.count_nonzero(eigenvalues > eigen_tol))
    positive = eigenvalues[eigenvalues > eigen_tol]
    condition = float(positive[0] / positive[-1]) if positive.size else None
    total = float(eigenvalues.sum())
    if total > eigen_tol:
        probabilities = eigenvalues / total
        nonzero = probabilities[probabilities > 0]
        participation = float(total**2 / np.sum(eigenvalues**2))
        effective = float(np.exp(-np.sum(nonzero * np.log(nonzero))))
        cumulative = np.cumsum(probabilities)
        dimensions = {str(level): int(np.searchsorted(cumulative, level) + 1) for level in (0.8, 0.9, 0.95)}
    else:
        participation = effective = None
        dimensions = {str(level): None for level in (0.8, 0.9, 0.95)}
    return PCAResult(mean, eigenvalues, components, rank, condition, participation, effective, dimensions)


def equal_date_structural_weights(date_index: np.ndarray) -> np.ndarray:
    dates = np.asarray(date_index)
    if dates.ndim != 1 or dates.size == 0:
        raise ContractError("date index must be a nonempty vector")
    _, inverse, counts = np.unique(dates, return_inverse=True, return_counts=True)
    return 1.0 / counts[inverse]


def weighted_correlation_clusters(
    x: np.ndarray, sample_weight: np.ndarray, *, cut_distance: float = 0.30,
) -> dict[str, list[int]]:
    features = np.asarray(x, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    if features.ndim != 2 or weight.shape != (len(features),) or not np.isfinite(features).all() or not np.isfinite(weight).all() or weight.sum() <= 0:
        raise ContractError("weighted correlation cluster inputs are invalid")
    if cut_distance != 0.30:
        raise ContractError("correlation cluster cut distance differs from the frozen contract")
    mean = np.average(features, axis=0, weights=weight)
    centered = features - mean
    covariance = centered.T @ (weight[:, None] * centered) / weight.sum()
    scale = np.sqrt(np.maximum(np.diag(covariance), 0.0))
    denominator = np.outer(scale, scale)
    correlation = np.divide(covariance, denominator, out=np.zeros_like(covariance), where=denominator > 1e-12)
    np.fill_diagonal(correlation, 1.0)
    distance = np.clip(1.0 - np.abs(correlation), 0.0, 1.0)
    distance = 0.5 * (distance + distance.T)
    np.fill_diagonal(distance, 0.0)
    tree = linkage(squareform(distance, checks=True), method="average", optimal_ordering=False)
    labels = fcluster(tree, t=cut_distance, criterion="distance")
    members = [sorted(np.flatnonzero(labels == label).tolist()) for label in np.unique(labels)]
    members.sort(key=lambda values: values[0])
    return {f"C{index:03d}": values for index, values in enumerate(members, start=1)}


def align_components(reference: np.ndarray, new: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    ref = np.asarray(reference, dtype=np.float64)
    candidate = np.asarray(new, dtype=np.float64)
    if ref.shape != candidate.shape or ref.ndim != 2:
        raise ContractError("component matrices must have the same 2D shape")
    rows, cols = linear_sum_assignment(1.0 - np.abs(ref.T @ candidate) + 1e-12 * (np.arange(ref.shape[1])[:, None] * ref.shape[1] + np.arange(ref.shape[1])))
    order = cols[np.argsort(rows)]
    aligned = candidate[:, order].copy()
    for index in range(aligned.shape[1]):
        if np.dot(ref[:, index], aligned[:, index]) < 0:
            aligned[:, index] *= -1
    return aligned, order


def representation_artifact(role: str, *, representation: str, payload: dict[str, object]) -> dict[str, object]:
    if role not in {"structural_diagnosis", "historical_structure_reconstruction"}:
        raise ContractError("structural artifacts cannot declare predictive role")
    if any(key in payload for key in ("predictions", "portfolio", "prediction_manifest")):
        raise ContractError("diagnosis-only representation cannot contain prediction artifacts")
    return {"representation": representation, "role": role, **payload}


def fit_structural_ica(
    x: np.ndarray, date_index: np.ndarray, *, dimension: int, seed: int,
    whitened_features: np.ndarray | None = None,
    return_sources: bool = True,
) -> dict[str, np.ndarray | int | bool | None]:
    if dimension not in {5, 10, 20, 40} or seed not in {20260804, 20260817, 20260831}:
        raise ContractError("ICA dimension or seed is outside the frozen table")
    features = np.asarray(x, dtype=np.float64)
    if whitened_features is None:
        equal_weights = equal_date_structural_weights(date_index)
        pca = weighted_pca(features, equal_weights)
        whitened = pca.transform(
            features, n_components=dimension,
        ) / np.sqrt(np.maximum(pca.eigenvalues[:dimension], 1e-12))
    else:
        shared = np.asarray(whitened_features, dtype=np.float64)
        if shared.shape[0] != len(features) or shared.shape[1] < dimension:
            raise ContractError("shared ICA whitening does not align")
        whitened = shared[:, :dimension]
    rng = np.random.Generator(np.random.PCG64DXSM(seed))
    initial, _ = np.linalg.qr(rng.normal(size=(dimension, dimension)))
    estimator = FastICA(
        n_components=None, algorithm="parallel", whiten=False,
        fun="logcosh", fun_args={"alpha": 1.0}, tol=1e-6, max_iter=2000,
        w_init=initial, random_state=seed,
    )
    if return_sources:
        sources = estimator.fit_transform(whitened)
    else:
        estimator.fit(whitened)
        sources = None
    if estimator.n_iter_ >= 2000 or (
        sources is not None and not np.isfinite(sources).all()
    ):
        raise ContractError("ICA did not converge")
    components = estimator.components_.copy()
    for index in range(dimension):
        pivot = int(np.argmax(np.abs(components[index])))
        if components[index, pivot] < 0:
            components[index] *= -1
            if sources is not None:
                sources[:, index] *= -1
    return {"sources": sources, "components": components, "iterations": int(estimator.n_iter_), "converged": True}
