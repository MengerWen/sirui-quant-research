"""Frozen weighted linear estimators for the raw-linear and sparse batches."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Literal, Sequence

import numpy as np
from sklearn.linear_model import ElasticNet, Lasso

from .contracts import ContractError


RIDGE_LAMBDAS = (10000.0, 1000.0, 100.0, 10.0, 1.0, 0.1, 0.01, 0.001, 0.0001)
LASSO_FRACTIONS = (1.0, 0.3, 0.1, 0.03, 0.01, 0.003, 0.001)
ELASTIC_FRACTIONS = (0.3, 0.1, 0.03, 0.01, 0.003, 0.001)
ELASTIC_L1_RATIOS = (0.1, 0.5, 0.9)
COEFFICIENT_ZERO_ATOL = 1.0e-10


@dataclass(frozen=True)
class LinearFit:
    family: str
    coefficient: np.ndarray
    intercept: float
    normalized_lambda: float
    raw_alpha: float
    converged: bool
    iterations: int | None
    dual_gap: float | None
    residual: float | None
    nonzero_count: int
    diagnostic_only: bool = False

    def predict(self, x: np.ndarray) -> np.ndarray:
        features = np.asarray(x, dtype=np.float64)
        if features.ndim != 2 or features.shape[1] != self.coefficient.size:
            raise ContractError("prediction feature shape differs from fitted coefficient")
        return self.intercept + features @ self.coefficient


def _validate_fit_inputs(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    features = np.asfortranarray(x, dtype=np.float64)
    target = np.asarray(y, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    if features.ndim != 2 or target.shape != (features.shape[0],) or weight.shape != target.shape:
        raise ContractError("X, y, and sample_weight shapes do not align")
    if not np.isfinite(features).all() or not np.isfinite(target).all() or not np.isfinite(weight).all():
        raise ContractError("linear fit inputs must be finite")
    if np.any(weight < 0) or float(weight.sum()) <= 0:
        raise ContractError("linear fit weights must be nonnegative with positive sum")
    return features, target, weight


def weighted_center(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    x_mean = np.average(features, axis=0, weights=weight)
    y_mean = float(np.average(target, weights=weight))
    return np.asfortranarray(features - x_mean), target - y_mean, x_mean, y_mean


def fit_weighted_ridge(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, normalized_lambda: float) -> LinearFit:
    if normalized_lambda < 0:
        raise ContractError("normalized_lambda must be nonnegative")
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    centered_x, centered_y, x_mean, y_mean = weighted_center(features, target, weight)
    total = float(weight.sum())
    gram = centered_x.T @ (weight[:, None] * centered_x)
    rhs = centered_x.T @ (weight * centered_y)
    system = gram + total * normalized_lambda * np.eye(features.shape[1])
    try:
        coefficient = np.linalg.solve(system, rhs)
    except np.linalg.LinAlgError as exc:
        raise ContractError("weighted Ridge SPD solve failed") from exc
    residual = float(np.linalg.norm(system @ coefficient - rhs) / max(1.0, np.linalg.norm(rhs)))
    if not np.isfinite(coefficient).all() or residual > 1.0e-9:
        raise ContractError(f"weighted Ridge solution residual failed: {residual}")
    intercept = float(y_mean - x_mean @ coefficient)
    return LinearFit(
        family="raw_ridge", coefficient=coefficient, intercept=intercept,
        normalized_lambda=float(normalized_lambda), raw_alpha=total * normalized_lambda,
        converged=True, iterations=None, dual_gap=None, residual=residual,
        nonzero_count=int(np.count_nonzero(np.abs(coefficient) > COEFFICIENT_ZERO_ATOL)),
    )


def fit_weighted_ridge_path(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    normalized_lambdas: Sequence[float] = RIDGE_LAMBDAS,
) -> tuple[LinearFit, ...]:
    """Fit the frozen Ridge grid from one weighted sufficient-statistic pass."""
    lambdas = tuple(float(value) for value in normalized_lambdas)
    if not lambdas or any(value < 0 for value in lambdas) or lambdas != tuple(sorted(lambdas, reverse=True)):
        raise ContractError("Ridge path must be nonempty and strong-to-weak")
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    centered_x, centered_y, x_mean, y_mean = weighted_center(features, target, weight)
    total = float(weight.sum())
    gram = centered_x.T @ (weight[:, None] * centered_x)
    rhs = centered_x.T @ (weight * centered_y)
    eigenvalues, eigenvectors = np.linalg.eigh(gram)
    if float(eigenvalues.min()) < -1e-8 * max(1.0, float(eigenvalues.max())):
        raise ContractError("weighted Ridge Gram matrix is not positive semidefinite")
    projected = eigenvectors.T @ rhs
    fits: list[LinearFit] = []
    for normalized_lambda in lambdas:
        denominator = np.maximum(eigenvalues, 0.0) + total * normalized_lambda
        if np.any(denominator <= 0):
            raise ContractError("unregularized singular Ridge candidate is invalid")
        coefficient = eigenvectors @ (projected / denominator)
        system = gram + total * normalized_lambda * np.eye(features.shape[1])
        residual = float(np.linalg.norm(system @ coefficient - rhs) / max(1.0, np.linalg.norm(rhs)))
        if not np.isfinite(coefficient).all() or residual > 1.0e-8:
            raise ContractError(f"weighted Ridge path residual failed: {residual}")
        fits.append(LinearFit(
            family="raw_ridge", coefficient=coefficient,
            intercept=float(y_mean - x_mean @ coefficient),
            normalized_lambda=normalized_lambda, raw_alpha=total * normalized_lambda,
            converged=True, iterations=None, dual_gap=None, residual=residual,
            nonzero_count=int(np.count_nonzero(np.abs(coefficient) > COEFFICIENT_ZERO_ATOL)),
        ))
    return tuple(fits)


def weighted_lambda_max(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, l1_ratio: float = 1.0) -> float:
    if not 0 < l1_ratio <= 1:
        raise ContractError("l1_ratio must be in (0,1]")
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    centered_x, centered_y, _, _ = weighted_center(features, target, weight)
    return float(np.max(np.abs(centered_x.T @ (weight * centered_y))) / (weight.sum() * l1_ratio))


def _weighted_sklearn_design(x: np.ndarray, y: np.ndarray, weight: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    centered_x, centered_y, x_mean, y_mean = weighted_center(x, y, weight)
    factor = np.sqrt(x.shape[0] * weight / weight.sum())
    return np.asfortranarray(centered_x * factor[:, None]), centered_y * factor, x_mean, y_mean


@dataclass(frozen=True)
class CoordinateDescentPrecompute:
    lambda_max: float
    transformed_x: np.ndarray
    transformed_y: np.ndarray
    x_mean: np.ndarray
    y_mean: float


@dataclass(frozen=True)
class CoordinateDescentCandidateFailure:
    fraction: float
    iterations: int
    dual_gap: float
    error: str


@dataclass(frozen=True)
class CoordinateDescentPathResult:
    fits: tuple[tuple[float, LinearFit], ...]
    failures: tuple[CoordinateDescentCandidateFailure, ...]


def prepare_coordinate_descent(
    x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, l1_ratio: float,
) -> CoordinateDescentPrecompute:
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    lambda_max = weighted_lambda_max(features, target, weight, l1_ratio=l1_ratio)
    transformed_x, transformed_y, x_mean, y_mean = _weighted_sklearn_design(
        features, target, weight,
    )
    return CoordinateDescentPrecompute(
        lambda_max, transformed_x, transformed_y, x_mean, y_mean,
    )


def fit_coordinate_descent_path_candidates(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    family: Literal["raw_lasso", "raw_elastic_net"],
    fractions: Sequence[float],
    l1_ratio: float = 1.0,
    precomputed: CoordinateDescentPrecompute | None = None,
) -> CoordinateDescentPathResult:
    """Fit a warm-start path while isolating individual nonconverged candidates."""
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    if family == "raw_lasso" and l1_ratio != 1.0:
        raise ContractError("raw Lasso requires l1_ratio=1")
    if family == "raw_elastic_net" and l1_ratio not in ELASTIC_L1_RATIOS:
        raise ContractError(f"Elastic Net l1_ratio must be one of {ELASTIC_L1_RATIOS}")
    if tuple(fractions) != tuple(sorted(fractions, reverse=True)):
        raise ContractError("coordinate-descent path must run strong-to-weak")
    prepared = (
        prepare_coordinate_descent(features, target, weight, l1_ratio=l1_ratio)
        if precomputed is None else precomputed
    )
    lambda_max = prepared.lambda_max
    transformed_x, transformed_y = prepared.transformed_x, prepared.transformed_y
    x_mean, y_mean = prepared.x_mean, prepared.y_mean
    estimator: Lasso | ElasticNet
    if family == "raw_lasso":
        estimator = Lasso(alpha=1.0, fit_intercept=False, selection="cyclic", tol=1e-8, max_iter=50000, warm_start=True)
    else:
        estimator = ElasticNet(alpha=1.0, l1_ratio=l1_ratio, fit_intercept=False, selection="cyclic", tol=1e-8, max_iter=50000, warm_start=True)
    fits: list[tuple[float, LinearFit]] = []
    failures: list[CoordinateDescentCandidateFailure] = []
    for fraction in fractions:
        if fraction <= 0 or fraction > 1 or (family == "raw_elastic_net" and fraction == 1.0):
            raise ContractError("invalid lambda-max fraction")
        normalized_lambda = lambda_max * fraction
        estimator.set_params(alpha=normalized_lambda)
        estimator.fit(transformed_x, transformed_y)
        coefficient = np.asarray(estimator.coef_, dtype=np.float64).copy()
        iterations = int(estimator.n_iter_)
        dual_gap = float(estimator.dual_gap_)
        converged = iterations < 50000 and np.isfinite(dual_gap) and dual_gap <= 1.0e-7 and np.isfinite(coefficient).all()
        if not converged:
            failures.append(CoordinateDescentCandidateFailure(
                fraction=float(fraction), iterations=iterations, dual_gap=dual_gap,
                error=(
                    f"{family} coordinate descent did not satisfy convergence contract: "
                    f"fraction={float(fraction)}, iterations={iterations}, dual_gap={dual_gap}"
                ),
            ))
            continue
        fits.append((float(fraction), LinearFit(
            family=family, coefficient=coefficient, intercept=float(y_mean - x_mean @ coefficient),
            normalized_lambda=normalized_lambda, raw_alpha=normalized_lambda,
            converged=True, iterations=iterations, dual_gap=dual_gap, residual=None,
            nonzero_count=int(np.count_nonzero(np.abs(coefficient) > COEFFICIENT_ZERO_ATOL)),
            diagnostic_only=(family == "raw_lasso" and fraction == 1.0),
        )))
    return CoordinateDescentPathResult(tuple(fits), tuple(failures))


def fit_coordinate_descent_path(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    family: Literal["raw_lasso", "raw_elastic_net"],
    fractions: Sequence[float],
    l1_ratio: float = 1.0,
    precomputed: CoordinateDescentPrecompute | None = None,
) -> tuple[LinearFit, ...]:
    """Fit the frozen path and fail when any requested candidate is ineligible."""
    result = fit_coordinate_descent_path_candidates(
        x, y, sample_weight, family=family, fractions=fractions,
        l1_ratio=l1_ratio, precomputed=precomputed,
    )
    if result.failures:
        raise ContractError(result.failures[0].error)
    return tuple(fit for _, fit in result.fits)


def elastic_complexity_key(fit: LinearFit, *, l1_ratio: float, candidate_order: int) -> tuple[int, float, int, int]:
    if fit.family != "raw_elastic_net":
        raise ContractError("Elastic complexity is only defined for raw_elastic_net")
    ratio_order = ELASTIC_L1_RATIOS.index(l1_ratio)
    return (fit.nonzero_count, -fit.normalized_lambda, ratio_order, candidate_order)


def fit_adaptive_lasso(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    gamma: float,
    lambda_max_fraction: float,
    precomputed: "AdaptiveLassoPrecompute | None" = None,
) -> tuple[LinearFit, dict[str, float]]:
    if gamma not in {0.5, 1.0, 2.0} or lambda_max_fraction not in {0.3, 0.1, 0.03, 0.01, 0.003, 0.001}:
        raise ContractError("Adaptive Lasso hyperparameters are outside the frozen table")
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    prepared = (
        prepare_adaptive_lasso(features, target, weight, gamma=gamma)
        if precomputed is None else precomputed
    )
    penalty_weight = prepared.penalty_weight
    theta_fit = fit_coordinate_descent_path(
        prepared.transformed_x, target, weight, family="raw_lasso",
        fractions=[lambda_max_fraction], precomputed=prepared.coordinate_descent,
    )[0]
    coefficient = theta_fit.coefficient / penalty_weight
    x_mean = np.average(features, axis=0, weights=weight)
    y_mean = float(np.average(target, weights=weight))
    fit = LinearFit(
        family="adaptive_lasso", coefficient=coefficient, intercept=float(y_mean - x_mean @ coefficient),
        normalized_lambda=theta_fit.normalized_lambda, raw_alpha=theta_fit.raw_alpha,
        converged=theta_fit.converged, iterations=theta_fit.iterations, dual_gap=theta_fit.dual_gap,
        residual=None, nonzero_count=int(np.count_nonzero(np.abs(coefficient) > COEFFICIENT_ZERO_ATOL)),
    )
    return fit, {"penalty_weight_min": float(penalty_weight.min()), "penalty_weight_max": float(penalty_weight.max()), "preliminary_ridge_lambda": 1.0}


@dataclass(frozen=True)
class AdaptiveLassoPrecompute:
    penalty_weight: np.ndarray
    transformed_x: np.ndarray
    coordinate_descent: CoordinateDescentPrecompute


def prepare_adaptive_lasso(
    x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, gamma: float,
    preliminary: LinearFit | None = None,
) -> AdaptiveLassoPrecompute:
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    ridge = preliminary or fit_weighted_ridge(
        features, target, weight, normalized_lambda=1.0,
    )
    penalty_weight = (np.abs(ridge.coefficient) + 1.0e-4) ** (-gamma)
    if not np.isfinite(penalty_weight).all():
        raise ContractError("Adaptive Lasso penalty weights overflowed")
    transformed = features / penalty_weight
    coordinate = prepare_coordinate_descent(
        transformed, target, weight, l1_ratio=1.0,
    )
    return AdaptiveLassoPrecompute(penalty_weight, transformed, coordinate)


@dataclass(frozen=True)
class SparseGroupFit:
    coefficient: np.ndarray
    intercept: float
    normalized_lambda: float
    lambda_max: float | None
    lambda_max_fraction: float | None
    l1_mix: float
    iterations: int
    objective: float
    kkt_residual: float
    converged: bool

    def predict(self, x: np.ndarray) -> np.ndarray:
        return self.intercept + np.asarray(x, dtype=np.float64) @ self.coefficient


def _sparse_group_prox(vector: np.ndarray, threshold: float, l1_mix: float, groups: Sequence[np.ndarray]) -> np.ndarray:
    output = np.sign(vector) * np.maximum(np.abs(vector) - threshold * l1_mix, 0.0)
    for group in groups:
        norm = float(np.linalg.norm(output[group]))
        group_threshold = threshold * (1.0 - l1_mix) * np.sqrt(group.size)
        if norm <= group_threshold:
            output[group] = 0.0
        else:
            output[group] *= 1.0 - group_threshold / norm
    return output


def _sparse_group_objective(x: np.ndarray, y: np.ndarray, weight: np.ndarray, beta: np.ndarray, normalized_lambda: float, l1_mix: float, groups: Sequence[np.ndarray]) -> float:
    error = y - x @ beta
    penalty = l1_mix * np.abs(beta).sum() + (1.0 - l1_mix) * sum(np.sqrt(group.size) * np.linalg.norm(beta[group]) for group in groups)
    return float(0.5 * np.dot(weight, error**2) / weight.sum() + normalized_lambda * penalty)


def weighted_sparse_group_lambda_max(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    groups: Sequence[Sequence[int]],
    l1_mix: float,
) -> float:
    """Return the fold-local zero-solution threshold for the SGL objective.

    For each group this solves
    ``||soft_threshold(g_g, lambda*rho)||_2 <= lambda*(1-rho)*sqrt(p_g)``
    for the smallest positive lambda, where ``g=X'Wy/sum(w)``.  The maximum
    group threshold is the lambda at which beta=0 satisfies the KKT system.
    """
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    if l1_mix not in {0.1, 0.5, 0.9}:
        raise ContractError("Sparse Group Lasso l1_mix is outside the frozen table")
    group_arrays = tuple(np.asarray(group, dtype=np.int64) for group in groups)
    flattened = np.concatenate(group_arrays) if group_arrays else np.array([], dtype=np.int64)
    if len(group_arrays) != 5 or not np.array_equal(np.sort(flattened), np.arange(features.shape[1])):
        raise ContractError("Sparse Group Lasso requires exactly five disjoint exhaustive L1-L5 groups")
    centered_x, centered_y, _, _ = weighted_center(features, target, weight)
    gradient = np.abs(centered_x.T @ (weight * centered_y) / float(weight.sum()))

    thresholds: list[float] = []
    for group in group_arrays:
        values = gradient[group]
        # Pure lasso is not in the frozen SGL grid, but this upper bound is
        # valid for every approved rho and gives a deterministic bracket.
        high = float(values.max() / l1_mix) if values.size else 0.0
        low = 0.0
        scale = (1.0 - l1_mix) * np.sqrt(group.size)
        for _ in range(80):
            middle = 0.5 * (low + high)
            residual = float(np.linalg.norm(np.maximum(values - middle * l1_mix, 0.0)))
            if residual <= middle * scale:
                high = middle
            else:
                low = middle
        thresholds.append(high)
    result = max(thresholds, default=0.0)
    if not np.isfinite(result) or result <= 0:
        raise ContractError("Sparse Group Lasso fold-local lambda_max is degenerate")
    return result


@dataclass(frozen=True)
class SparseGroupPrecompute:
    group_arrays: tuple[np.ndarray, ...]
    lambda_max: float
    centered_x: np.ndarray
    centered_y: np.ndarray
    x_mean: np.ndarray
    y_mean: float
    total_weight: float
    lipschitz: float


def prepare_sparse_group_lasso(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    groups: Sequence[Sequence[int]],
    l1_mix: float,
) -> SparseGroupPrecompute:
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    group_arrays = tuple(np.asarray(group, dtype=np.int64) for group in groups)
    lambda_max = weighted_sparse_group_lambda_max(
        features, target, weight, groups=group_arrays, l1_mix=l1_mix,
    )
    centered_x, centered_y, x_mean, y_mean = weighted_center(
        features, target, weight,
    )
    total = float(weight.sum())
    gram = centered_x.T @ (weight[:, None] * centered_x) / total
    lipschitz = float(np.linalg.eigvalsh(gram)[-1])
    if lipschitz <= 1e-12:
        raise ContractError("Sparse Group Lasso weighted Gram is degenerate")
    return SparseGroupPrecompute(
        group_arrays, lambda_max, centered_x, centered_y, x_mean, y_mean,
        total, lipschitz,
    )


def fit_sparse_group_lasso(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    groups: Sequence[Sequence[int]],
    normalized_lambda: float | None = None,
    lambda_max_fraction: float | None = None,
    l1_mix: float,
    max_iter: int = 20000,
    precomputed: SparseGroupPrecompute | None = None,
) -> SparseGroupFit:
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    group_arrays = tuple(np.asarray(group, dtype=np.int64) for group in groups)
    flattened = np.concatenate(group_arrays) if group_arrays else np.array([], dtype=np.int64)
    if len(group_arrays) != 5 or not np.array_equal(np.sort(flattened), np.arange(features.shape[1])):
        raise ContractError("Sparse Group Lasso requires exactly five disjoint exhaustive L1-L5 groups")
    if (normalized_lambda is None) == (lambda_max_fraction is None):
        raise ContractError("provide exactly one of normalized_lambda or lambda_max_fraction")
    if lambda_max_fraction is not None and lambda_max_fraction not in {0.3, 0.1, 0.03, 0.01, 0.003, 0.001}:
        raise ContractError("Sparse Group Lasso lambda_max fraction is outside the frozen table")
    lambda_max = None
    if lambda_max_fraction is not None:
        lambda_max = (
            precomputed.lambda_max if precomputed is not None
            else weighted_sparse_group_lambda_max(
                features, target, weight, groups=group_arrays, l1_mix=l1_mix,
            )
        )
        normalized_lambda = lambda_max * lambda_max_fraction
    assert normalized_lambda is not None
    if normalized_lambda <= 0 or l1_mix not in {0.1, 0.5, 0.9}:
        raise ContractError("Sparse Group Lasso hyperparameters are outside the frozen table")
    if precomputed is None:
        centered_x, centered_y, x_mean, y_mean = weighted_center(features, target, weight)
        total = float(weight.sum())
        gram = centered_x.T @ (weight[:, None] * centered_x) / total
        lipschitz = float(np.linalg.eigvalsh(gram)[-1])
        if lipschitz <= 1e-12:
            raise ContractError("Sparse Group Lasso weighted Gram is degenerate")
    else:
        if (
            l1_mix not in {0.1, 0.5, 0.9}
            or len(precomputed.group_arrays) != len(group_arrays)
            or any(
                not np.array_equal(left, right)
                for left, right in zip(precomputed.group_arrays, group_arrays, strict=True)
            )
        ):
            raise ContractError("Sparse Group Lasso precompute does not align")
        centered_x, centered_y = precomputed.centered_x, precomputed.centered_y
        x_mean, y_mean = precomputed.x_mean, precomputed.y_mean
        total, lipschitz = precomputed.total_weight, precomputed.lipschitz
    beta = np.zeros(features.shape[1])
    momentum = beta.copy()
    acceleration = 1.0
    previous_objective = _sparse_group_objective(centered_x, centered_y, weight, beta, normalized_lambda, l1_mix, group_arrays)
    converged = False
    kkt = float("inf")
    for iteration in range(1, max_iter + 1):
        gradient = centered_x.T @ (weight * (centered_x @ momentum - centered_y)) / total
        candidate = _sparse_group_prox(momentum - gradient / lipschitz, normalized_lambda / lipschitz, l1_mix, group_arrays)
        objective = _sparse_group_objective(centered_x, centered_y, weight, candidate, normalized_lambda, l1_mix, group_arrays)
        if objective > previous_objective + 1e-12 * max(1.0, abs(previous_objective)):
            momentum = beta.copy()
            acceleration = 1.0
            gradient = centered_x.T @ (weight * (centered_x @ momentum - centered_y)) / total
            candidate = _sparse_group_prox(momentum - gradient / lipschitz, normalized_lambda / lipschitz, l1_mix, group_arrays)
            objective = _sparse_group_objective(centered_x, centered_y, weight, candidate, normalized_lambda, l1_mix, group_arrays)
        mapping = lipschitz * (beta - _sparse_group_prox(beta - (centered_x.T @ (weight * (centered_x @ beta - centered_y)) / total) / lipschitz, normalized_lambda / lipschitz, l1_mix, group_arrays))
        kkt = float(np.max(np.abs(mapping)))
        relative = abs(previous_objective - objective) / max(1.0, abs(previous_objective))
        beta_previous = beta
        beta = candidate
        next_acceleration = (1.0 + np.sqrt(1.0 + 4.0 * acceleration**2)) / 2.0
        momentum = beta + ((acceleration - 1.0) / next_acceleration) * (beta - beta_previous)
        acceleration = next_acceleration
        previous_objective = objective
        if relative <= 1e-9 and kkt <= 1e-7:
            converged = True
            break
    if not converged:
        raise ContractError(f"Sparse Group Lasso failed convergence/KKT contract: iter={iteration}, kkt={kkt}")
    return SparseGroupFit(
        beta, float(y_mean - x_mean @ beta), normalized_lambda, lambda_max,
        lambda_max_fraction, l1_mix, iteration, previous_objective, kkt, True,
    )


def spike_and_slab_status() -> dict[str, str]:
    return {"model_id": "spike_and_slab", "status": "deferred", "reason": "independent_methodological_subproject"}
