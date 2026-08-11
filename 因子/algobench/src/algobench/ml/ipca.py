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


def _objective(z: np.ndarray, y: np.ndarray, codes: np.ndarray, gamma: np.ndarray, factors: np.ndarray, intercepts: np.ndarray) -> float:
    errors = y - intercepts[codes] - np.sum((z @ gamma) * factors[codes], axis=1)
    daily = [np.mean(errors[codes == code] ** 2) for code in range(factors.shape[0])]
    return float(0.5 * np.mean(daily) + 0.5e-4 * np.sum(gamma**2) + 0.5e-6 * np.mean(np.sum(factors**2, axis=1)))


def fit_ipca(z: np.ndarray, raw_return: np.ndarray, date_codes: np.ndarray, *, dimension: int, max_iter: int = 500) -> IPCAFit:
    if dimension not in {1, 2, 3, 5, 8, 10}:
        raise ContractError("IPCA dimension is outside the frozen table")
    features = np.asarray(z, dtype=np.float64)
    returns = np.asarray(raw_return, dtype=np.float64)
    codes = np.asarray(date_codes, dtype=np.int64)
    if features.ndim != 2 or returns.shape != (features.shape[0],) or codes.shape != returns.shape or not np.isfinite(features).all() or not np.isfinite(returns).all():
        raise ContractError("IPCA arrays must be finite and aligned")
    unique = np.unique(codes)
    if not np.array_equal(unique, np.arange(unique.size)) or features.shape[1] < dimension:
        raise ContractError("IPCA date codes must be contiguous and dimension feasible")
    intercepts = np.array([returns[codes == day].mean() for day in unique])
    moments = np.vstack([features[codes == day].T @ (returns[codes == day] - intercepts[day]) / np.sum(codes == day) for day in unique])
    _, _, vt = np.linalg.svd(moments, full_matrices=False)
    gamma = vt[:dimension].T.copy()
    factors = np.zeros((unique.size, dimension))
    history: list[float] = []
    for iteration in range(max_iter):
        for day in unique:
            mask = codes == day
            projected = features[mask] @ gamma
            system = projected.T @ projected / mask.sum() + 1e-6 * np.eye(dimension)
            rhs = projected.T @ (returns[mask] - intercepts[day]) / mask.sum()
            factors[day] = np.linalg.solve(system, rhs)
        p = features.shape[1]
        size = p * dimension
        rhs_matrix = np.zeros((p, dimension))
        daily_grams: list[np.ndarray] = []
        for day in unique:
            mask = codes == day
            gram = features[mask].T @ features[mask] / mask.sum()
            daily_grams.append(gram)
            rhs_matrix += np.outer(features[mask].T @ (returns[mask] - intercepts[day]) / mask.sum(), factors[day]) / unique.size

        def matvec(vector: np.ndarray) -> np.ndarray:
            matrix = vector.reshape(p, dimension)
            output = 1e-4 * matrix
            for day, gram in enumerate(daily_grams):
                output += gram @ matrix @ np.outer(factors[day], factors[day]) / unique.size
            return output.ravel()

        diagonal = np.full((p, dimension), 1e-4)
        for day, gram in enumerate(daily_grams):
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
        contribution = np.var(features @ gamma, axis=0) * np.var(factors, axis=0)
        order = np.argsort(-contribution, kind="stable")
        gamma, factors = gamma[:, order], factors[:, order]
        for k in range(dimension):
            pivot = int(np.argmax(np.abs(gamma[:, k])))
            if gamma[pivot, k] < 0:
                gamma[:, k] *= -1; factors[:, k] *= -1
        objective = _objective(features, returns, codes, gamma, factors, intercepts)
        if history and objective > history[-1] + 1e-10 * max(1.0, abs(history[-1])):
            raise ContractError("IPCA ALS objective increased")
        history.append(objective)
        if len(history) > 1 and abs(history[-2] - history[-1]) / max(1.0, abs(history[-2])) <= 1e-8:
            break
    else:
        raise ContractError("IPCA ALS did not converge")
    return IPCAFit(gamma, factors, unique, intercepts, tuple(history))
