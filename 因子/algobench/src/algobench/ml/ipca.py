"""Historical-reconstruction-only Instrumented PCA ALS."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.sparse.linalg import LinearOperator, cg

from .contracts import ContractError


@dataclass(frozen=True)
class IPCAFit:
    gamma: np.ndarray
    factors: np.ndarray
    dates: np.ndarray
    intercepts: np.ndarray
    objective_history: tuple[float, ...]
    role: str = "historical_structure_reconstruction"

    def reconstruct(self, z: np.ndarray, date_codes: np.ndarray) -> np.ndarray:
        features = np.asarray(z, dtype=np.float64)
        codes = np.asarray(date_codes, dtype=np.int64)
        return self.intercepts[codes] + np.sum((features @ self.gamma) * self.factors[codes], axis=1)


@dataclass(frozen=True)
class IPCAStatistics:
    dates: np.ndarray
    intercepts: np.ndarray
    daily_grams: np.ndarray
    daily_cross: np.ndarray
    daily_target_second_moments: np.ndarray
    feature_covariance: np.ndarray
    row_count: int
    feature_count: int


def prepare_ipca_statistics(
    z: np.ndarray, raw_return: np.ndarray, date_codes: np.ndarray,
) -> IPCAStatistics:
    """Scan the panel once and cache every data-invariant daily moment."""

    features = np.asarray(z, dtype=np.float64)
    returns = np.asarray(raw_return, dtype=np.float64)
    codes = np.asarray(date_codes, dtype=np.int64)
    if (
        features.ndim != 2 or returns.shape != (features.shape[0],)
        or codes.shape != returns.shape or not np.isfinite(features).all()
        or not np.isfinite(returns).all()
    ):
        raise ContractError("IPCA arrays must be finite and aligned")
    unique = np.unique(codes)
    if not np.array_equal(unique, np.arange(unique.size)):
        raise ContractError("IPCA date codes must be contiguous")
    p = features.shape[1]
    intercepts = np.empty(len(unique), dtype=np.float64)
    grams = np.empty((len(unique), p, p), dtype=np.float64)
    cross = np.empty((len(unique), p), dtype=np.float64)
    target_second = np.empty(len(unique), dtype=np.float64)
    for day in unique:
        rows = np.flatnonzero(codes == day)
        block = features[rows]
        target = returns[rows]
        intercepts[day] = float(target.mean())
        centered_target = target - intercepts[day]
        inverse_rows = 1.0 / len(rows)
        grams[day] = (block.T @ block) * inverse_rows
        cross[day] = (block.T @ centered_target) * inverse_rows
        target_second[day] = float(centered_target @ centered_target) * inverse_rows
    feature_mean = features.mean(axis=0)
    feature_covariance = (
        features.T @ features / len(features)
        - np.outer(feature_mean, feature_mean)
    )
    return IPCAStatistics(
        unique, intercepts, grams, cross, target_second,
        0.5 * (feature_covariance + feature_covariance.T),
        len(features), p,
    )


def _objective_from_statistics(
    statistics: IPCAStatistics, gamma: np.ndarray, factors: np.ndarray,
) -> float:
    daily = np.empty(len(statistics.dates), dtype=np.float64)
    for day in statistics.dates:
        factor = factors[day]
        gamma_factor = gamma @ factor
        daily[day] = (
            statistics.daily_target_second_moments[day]
            - 2.0 * float(gamma_factor @ statistics.daily_cross[day])
            + float(gamma_factor @ statistics.daily_grams[day] @ gamma_factor)
        )
    return float(
        0.5 * daily.mean() + 0.5e-4 * np.sum(gamma**2)
        + 0.5e-6 * np.mean(np.sum(factors**2, axis=1))
    )


def fit_ipca(
    z: np.ndarray, raw_return: np.ndarray, date_codes: np.ndarray, *,
    dimension: int, max_iter: int = 500,
    statistics: IPCAStatistics | None = None,
) -> IPCAFit:
    if dimension not in {1, 2, 3, 5, 8, 10}:
        raise ContractError("IPCA dimension is outside the frozen table")
    features = np.asarray(z, dtype=np.float64)
    returns = np.asarray(raw_return, dtype=np.float64)
    codes = np.asarray(date_codes, dtype=np.int64)
    prepared = (
        prepare_ipca_statistics(features, returns, codes)
        if statistics is None else statistics
    )
    if (
        features.shape != (prepared.row_count, prepared.feature_count)
        or returns.shape != (prepared.row_count,) or codes.shape != returns.shape
        or prepared.feature_count < dimension
    ):
        raise ContractError("IPCA prepared statistics do not align")
    unique = prepared.dates
    intercepts = prepared.intercepts
    moments = prepared.daily_cross
    _, _, vt = np.linalg.svd(moments, full_matrices=False)
    gamma = vt[:dimension].T.copy()
    factors = np.zeros((unique.size, dimension))
    history: list[float] = []
    for iteration in range(max_iter):
        for day in unique:
            system = (
                gamma.T @ prepared.daily_grams[day] @ gamma
                + 1e-6 * np.eye(dimension)
            )
            rhs = gamma.T @ prepared.daily_cross[day]
            factors[day] = np.linalg.solve(system, rhs)
        p = features.shape[1]
        size = p * dimension
        rhs_matrix = np.zeros((p, dimension))
        for day in unique:
            rhs_matrix += (
                np.outer(prepared.daily_cross[day], factors[day]) / unique.size
            )

        def matvec(vector: np.ndarray) -> np.ndarray:
            matrix = vector.reshape(p, dimension)
            output = 1e-4 * matrix
            for day, gram in enumerate(prepared.daily_grams):
                output += gram @ matrix @ np.outer(factors[day], factors[day]) / unique.size
            return output.ravel()

        diagonal = np.full((p, dimension), 1e-4)
        for day, gram in enumerate(prepared.daily_grams):
            diagonal += np.diag(gram)[:, None] * (factors[day] ** 2)[None, :] / unique.size
        operator = LinearOperator((size, size), matvec=matvec, dtype=np.float64)
        preconditioner = LinearOperator((size, size), matvec=lambda value: value / np.maximum(diagonal.ravel(), 1e-12), dtype=np.float64)
        solution, info = cg(operator, rhs_matrix.ravel(), x0=gamma.ravel(), M=preconditioner, rtol=1e-10, atol=1e-12, maxiter=5000)
        if info != 0:
            raise ContractError(f"IPCA Gamma PCG failed: {info}")
        gamma = solution.reshape(p, dimension)
        covariance = factors.T @ factors / unique.size
        values, vectors = np.linalg.eigh(covariance)
        transform = vectors @ np.diag(1.0 / np.sqrt(np.maximum(values, 1e-12))) @ vectors.T
        factors = factors @ transform
        gamma = gamma @ np.linalg.inv(transform.T)
        contribution = np.diag(
            gamma.T @ prepared.feature_covariance @ gamma
        ) * np.var(factors, axis=0)
        order = np.argsort(-contribution, kind="stable")
        gamma, factors = gamma[:, order], factors[:, order]
        for k in range(dimension):
            pivot = int(np.argmax(np.abs(gamma[:, k])))
            if gamma[pivot, k] < 0:
                gamma[:, k] *= -1; factors[:, k] *= -1
        objective = _objective_from_statistics(prepared, gamma, factors)
        if history and objective > history[-1] + 1e-10 * max(1.0, abs(history[-1])):
            raise ContractError("IPCA ALS objective increased")
        history.append(objective)
        if len(history) > 1 and abs(history[-2] - history[-1]) / max(1.0, abs(history[-2])) <= 1e-8:
            break
    else:
        raise ContractError("IPCA ALS did not converge")
    return IPCAFit(gamma, factors, unique, intercepts, tuple(history))
