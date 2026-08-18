"""Frozen weighted linear estimators for the raw-linear and sparse batches."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Literal, Sequence

import numpy as np
from sklearn.linear_model import enet_path

from .contracts import ContractError


RIDGE_LAMBDAS = (10000.0, 1000.0, 100.0, 10.0, 1.0, 0.1, 0.01, 0.001, 0.0001)
LASSO_FRACTIONS = (1.0, 0.3, 0.1, 0.03, 0.01, 0.003, 0.001)
ELASTIC_FRACTIONS = (0.3, 0.1, 0.03, 0.01, 0.003, 0.001)
ELASTIC_L1_RATIOS = (0.1, 0.5, 0.9)
COEFFICIENT_ZERO_ATOL = 1.0e-10
COORDINATE_SOLVER_TOL = 1.0e-8
COORDINATE_DUAL_GAP_THRESHOLD = 1.0e-7
COORDINATE_INITIAL_ITERATIONS = 1_000_000
COORDINATE_CONTINUATION_ITERATIONS = 1_000_000
COORDINATE_MAX_TOTAL_ITERATIONS = 20_000_000
SUFFICIENT_STATISTICS_ROW_BLOCK_SIZE = 50_000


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


@dataclass(frozen=True)
class WeightedSufficientStatistics:
    """Complete float64 statistics for a centered weighted quadratic loss."""

    total_weight: float
    row_count: int
    feature_count: int
    x_mean: np.ndarray
    y_mean: float
    gram: np.ndarray
    rhs: np.ndarray
    y_quadratic: float

    def __post_init__(self) -> None:
        if (
            not np.isfinite(self.total_weight) or self.total_weight <= 0
            or self.row_count <= 0 or self.feature_count <= 0
            or self.x_mean.shape != (self.feature_count,)
            or self.gram.shape != (self.feature_count, self.feature_count)
            or self.rhs.shape != (self.feature_count,)
            or not np.isfinite(self.x_mean).all()
            or not np.isfinite(self.y_mean)
            or not np.isfinite(self.gram).all()
            or not np.isfinite(self.rhs).all()
            or not np.isfinite(self.y_quadratic)
            or self.y_quadratic < -1.0e-12
        ):
            raise ContractError("weighted sufficient statistics are invalid")


def prepare_weighted_sufficient_statistics(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    row_block_size: int = SUFFICIENT_STATISTICS_ROW_BLOCK_SIZE,
) -> WeightedSufficientStatistics:
    """Reduce all fit rows to centered Gram/X'y/y'y statistics.

    The two full-row passes are bounded and happen once per exact fold/H key.
    Every solver path thereafter works only on O(p^2) state.
    """

    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    if not isinstance(row_block_size, int) or isinstance(row_block_size, bool) or row_block_size <= 0:
        raise ContractError("sufficient-statistics row_block_size must be positive")
    total = float(weight.sum(dtype=np.float64))
    x_mean = np.average(features, axis=0, weights=weight).astype(np.float64, copy=False)
    y_mean = float(np.average(target, weights=weight))
    feature_count = int(features.shape[1])
    gram = np.zeros((feature_count, feature_count), dtype=np.float64)
    rhs = np.zeros(feature_count, dtype=np.float64)
    y_quadratic = 0.0
    for start in range(0, features.shape[0], row_block_size):
        stop = min(start + row_block_size, features.shape[0])
        block_x = np.asarray(features[start:stop], dtype=np.float64) - x_mean
        block_y = np.asarray(target[start:stop], dtype=np.float64) - y_mean
        block_weight = np.asarray(weight[start:stop], dtype=np.float64)
        weighted_x = block_weight[:, None] * block_x
        gram += block_x.T @ weighted_x
        rhs += block_x.T @ (block_weight * block_y)
        y_quadratic += float(np.dot(block_weight, block_y * block_y))
    gram /= total
    rhs /= total
    y_quadratic /= total
    gram = 0.5 * (gram + gram.T)
    scale = max(1.0, float(np.max(np.abs(gram))))
    if float(np.linalg.eigvalsh(gram)[0]) < -1.0e-10 * scale:
        raise ContractError("weighted sufficient-statistic Gram is not positive semidefinite")
    return WeightedSufficientStatistics(
        total_weight=total,
        row_count=int(features.shape[0]),
        feature_count=feature_count,
        x_mean=np.asarray(x_mean, dtype=np.float64),
        y_mean=y_mean,
        gram=gram,
        rhs=rhs,
        y_quadratic=max(0.0, float(y_quadratic)),
    )


def weighted_center(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    x_mean = np.average(features, axis=0, weights=weight)
    y_mean = float(np.average(target, weights=weight))
    return np.asfortranarray(features - x_mean), target - y_mean, x_mean, y_mean


def fit_weighted_ridge(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, normalized_lambda: float) -> LinearFit:
    if normalized_lambda < 0:
        raise ContractError("normalized_lambda must be nonnegative")
    stats = prepare_weighted_sufficient_statistics(x, y, sample_weight)
    return fit_weighted_ridge_from_statistics(stats, normalized_lambda=normalized_lambda)


def fit_weighted_ridge_from_statistics(
    stats: WeightedSufficientStatistics, *, normalized_lambda: float,
) -> LinearFit:
    if normalized_lambda < 0:
        raise ContractError("normalized_lambda must be nonnegative")
    system = stats.gram + normalized_lambda * np.eye(stats.feature_count)
    try:
        coefficient = np.linalg.solve(system, stats.rhs)
    except np.linalg.LinAlgError as exc:
        raise ContractError("weighted Ridge SPD solve failed") from exc
    residual = float(
        np.linalg.norm(system @ coefficient - stats.rhs)
        / max(1.0, np.linalg.norm(stats.rhs))
    )
    if not np.isfinite(coefficient).all() or residual > 1.0e-9:
        raise ContractError(f"weighted Ridge solution residual failed: {residual}")
    intercept = float(stats.y_mean - stats.x_mean @ coefficient)
    return LinearFit(
        family="raw_ridge", coefficient=coefficient, intercept=intercept,
        normalized_lambda=float(normalized_lambda),
        raw_alpha=stats.total_weight * normalized_lambda,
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
    stats = prepare_weighted_sufficient_statistics(x, y, sample_weight)
    return fit_weighted_ridge_path_from_statistics(stats, normalized_lambdas=normalized_lambdas)


def fit_weighted_ridge_path_from_statistics(
    stats: WeightedSufficientStatistics,
    *,
    normalized_lambdas: Sequence[float] = RIDGE_LAMBDAS,
) -> tuple[LinearFit, ...]:
    lambdas = tuple(float(value) for value in normalized_lambdas)
    if not lambdas or any(value < 0 for value in lambdas) or lambdas != tuple(sorted(lambdas, reverse=True)):
        raise ContractError("Ridge path must be nonempty and strong-to-weak")
    eigenvalues, eigenvectors = np.linalg.eigh(stats.gram)
    if float(eigenvalues.min()) < -1e-8 * max(1.0, float(eigenvalues.max())):
        raise ContractError("weighted Ridge Gram matrix is not positive semidefinite")
    projected = eigenvectors.T @ stats.rhs
    fits: list[LinearFit] = []
    for normalized_lambda in lambdas:
        denominator = np.maximum(eigenvalues, 0.0) + normalized_lambda
        if np.any(denominator <= 0):
            raise ContractError("unregularized singular Ridge candidate is invalid")
        coefficient = eigenvectors @ (projected / denominator)
        system = stats.gram + normalized_lambda * np.eye(stats.feature_count)
        residual = float(
            np.linalg.norm(system @ coefficient - stats.rhs)
            / max(1.0, np.linalg.norm(stats.rhs))
        )
        if not np.isfinite(coefficient).all() or residual > 1.0e-8:
            raise ContractError(f"weighted Ridge path residual failed: {residual}")
        fits.append(LinearFit(
            family="raw_ridge", coefficient=coefficient,
            intercept=float(stats.y_mean - stats.x_mean @ coefficient),
            normalized_lambda=normalized_lambda,
            raw_alpha=stats.total_weight * normalized_lambda,
            converged=True, iterations=None, dual_gap=None, residual=residual,
            nonzero_count=int(np.count_nonzero(np.abs(coefficient) > COEFFICIENT_ZERO_ATOL)),
        ))
    return tuple(fits)


def weighted_lambda_max(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, l1_ratio: float = 1.0) -> float:
    if not 0 < l1_ratio <= 1:
        raise ContractError("l1_ratio must be in (0,1]")
    stats = prepare_weighted_sufficient_statistics(x, y, sample_weight)
    return weighted_lambda_max_from_statistics(stats, l1_ratio=l1_ratio)


def weighted_lambda_max_from_statistics(
    stats: WeightedSufficientStatistics, *, l1_ratio: float = 1.0,
) -> float:
    if not 0 < l1_ratio <= 1:
        raise ContractError("l1_ratio must be in (0,1]")
    return float(np.max(np.abs(stats.rhs)) / l1_ratio)


def _weighted_sklearn_design(x: np.ndarray, y: np.ndarray, weight: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    centered_x, centered_y, x_mean, y_mean = weighted_center(x, y, weight)
    factor = np.sqrt(x.shape[0] * weight / weight.sum())
    return np.asfortranarray(centered_x * factor[:, None]), centered_y * factor, x_mean, y_mean


@dataclass(frozen=True)
class CoordinateDescentPrecompute:
    lambda_max: float
    statistics: WeightedSufficientStatistics

    @property
    def x_mean(self) -> np.ndarray:
        return self.statistics.x_mean

    @property
    def y_mean(self) -> float:
        return self.statistics.y_mean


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
    statistics: WeightedSufficientStatistics | None = None,
) -> CoordinateDescentPrecompute:
    stats = statistics or prepare_weighted_sufficient_statistics(x, y, sample_weight)
    lambda_max = weighted_lambda_max_from_statistics(stats, l1_ratio=l1_ratio)
    return CoordinateDescentPrecompute(lambda_max, stats)


def _elastic_net_dual_gap(
    stats: WeightedSufficientStatistics,
    coefficient: np.ndarray,
    *,
    alpha: float,
    l1_ratio: float,
) -> float:
    """Return sklearn-compatible per-sample ElasticNet primal/dual gap."""

    beta = alpha * (1.0 - l1_ratio)
    l1_reg = alpha * l1_ratio
    gram_beta = stats.gram @ coefficient
    residual_quadratic = max(
        0.0,
        float(
            stats.y_quadratic
            - 2.0 * np.dot(stats.rhs, coefficient)
            + np.dot(coefficient, gram_beta)
        ),
    )
    dual_vector = stats.rhs - gram_beta - beta * coefficient
    dual_norm = float(np.max(np.abs(dual_vector)))
    if dual_norm > l1_reg:
        const = l1_reg / dual_norm
        dual_residual_quadratic = residual_quadratic * const * const
        gap = 0.5 * (residual_quadratic + dual_residual_quadratic)
    else:
        const = 1.0
        gap = residual_quadratic
    residual_dot_y = stats.y_quadratic - float(np.dot(stats.rhs, coefficient))
    gap += (
        l1_reg * float(np.abs(coefficient).sum())
        - const * residual_dot_y
        + 0.5 * beta * (1.0 + const * const) * float(np.dot(coefficient, coefficient))
    )
    return max(0.0, float(gap))


def _fit_coordinate_descent_from_statistics(
    stats: WeightedSufficientStatistics,
    *,
    alpha: float,
    l1_ratio: float,
    initial_coefficient: np.ndarray,
) -> tuple[np.ndarray, int, float]:
    coefficient = np.asarray(initial_coefficient, dtype=np.float64).copy()
    if coefficient.shape != (stats.feature_count,):
        raise ContractError("coordinate-descent warm start shape differs")
    gradient = stats.gram @ coefficient - stats.rhs
    l1_penalty = alpha * l1_ratio
    l2_penalty = alpha * (1.0 - l1_ratio)
    diagonal = np.diag(stats.gram) + l2_penalty
    if np.any(diagonal <= 0) or not np.isfinite(diagonal).all():
        raise ContractError("coordinate-descent Gram diagonal is degenerate")
    last_gap = _elastic_net_dual_gap(
        stats, coefficient, alpha=alpha, l1_ratio=l1_ratio,
    )
    # Match sklearn's internal ``tol * (y_centered @ y_centered)`` stopping
    # scale.  The public 1e-7 per-sample gap remains the eligibility contract,
    # but it is intentionally not used as a looser solver stopping target.
    # Buying the tighter solve on a 127x127 Gram keeps the optimized path
    # numerically equivalent to the preregistered design-matrix solver.
    solver_gap_tolerance = min(
        COORDINATE_DUAL_GAP_THRESHOLD,
        COORDINATE_SOLVER_TOL * stats.y_quadratic,
    )
    if last_gap <= solver_gap_tolerance:
        return coefficient, 0, last_gap
    for iteration in range(1, COORDINATE_MAX_TOTAL_ITERATIONS + 1):
        max_update = 0.0
        max_coefficient = 0.0
        for feature in range(stats.feature_count):
            old = coefficient[feature]
            # gradient = G @ coefficient - rhs, so the coordinate-wise
            # partial residual correlation is G[j, j] * old - gradient[j].
            partial = stats.gram[feature, feature] * old - gradient[feature]
            updated = np.sign(partial) * max(abs(partial) - l1_penalty, 0.0) / diagonal[feature]
            delta = float(updated - old)
            if delta != 0.0:
                coefficient[feature] = updated
                gradient += delta * stats.gram[:, feature]
                max_update = max(max_update, abs(delta))
            max_coefficient = max(max_coefficient, abs(float(updated)))
        relative_update = max_update / max(1.0, max_coefficient)
        if relative_update <= COORDINATE_SOLVER_TOL or iteration % 100 == 0:
            last_gap = _elastic_net_dual_gap(
                stats, coefficient, alpha=alpha, l1_ratio=l1_ratio,
            )
            if np.isfinite(last_gap) and last_gap <= solver_gap_tolerance:
                return coefficient, iteration, last_gap
    last_gap = _elastic_net_dual_gap(
        stats, coefficient, alpha=alpha, l1_ratio=l1_ratio,
    )
    return coefficient, COORDINATE_MAX_TOTAL_ITERATIONS, last_gap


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
    if precomputed is None:
        features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    else:
        # The plan layer already validated and content-addressed these immutable
        # arrays.  Worker paths therefore check metadata only and never rescan or
        # reconvert the full fit matrix.
        features = np.asarray(x)
        target = np.asarray(y)
        weight = np.asarray(sample_weight)
        stats = precomputed.statistics
        if (
            features.ndim != 2
            or features.shape != (stats.row_count, stats.feature_count)
            or target.shape != (stats.row_count,)
            or weight.shape != (stats.row_count,)
        ):
            raise ContractError("coordinate-descent precompute metadata differs from fit arrays")
    if family == "raw_lasso" and l1_ratio != 1.0:
        raise ContractError("raw Lasso requires l1_ratio=1")
    if family == "raw_elastic_net" and l1_ratio not in ELASTIC_L1_RATIOS:
        raise ContractError(f"Elastic Net l1_ratio must be one of {ELASTIC_L1_RATIOS}")
    if tuple(fractions) != tuple(sorted(fractions, reverse=True)):
        raise ContractError("coordinate-descent path must run strong-to-weak")
    prepared = prepare_coordinate_descent(
        features, target, weight, l1_ratio=l1_ratio,
    ) if precomputed is None else precomputed
    lambda_max = prepared.lambda_max
    x_mean, y_mean = prepared.x_mean, prepared.y_mean
    fits: list[tuple[float, LinearFit]] = []
    failures: list[CoordinateDescentCandidateFailure] = []
    fraction_tuple = tuple(float(value) for value in fractions)
    alphas = np.asarray(
        [lambda_max * value for value in fraction_tuple], dtype=np.float64,
    )
    # sklearn's Gram coordinate kernel only needs n_samples, Gram, X'y and
    # ||y||^2.  A zero-stride placeholder and one-sparse norm proxy therefore
    # preserve its exact cyclic/warm-start/stopping implementation without
    # materialising or scanning the n x p transformed design.
    row_count = prepared.statistics.row_count
    feature_count = prepared.statistics.feature_count
    placeholder = np.broadcast_to(
        np.zeros((1, feature_count), dtype=np.float64),
        (row_count, feature_count),
    )
    target_norm_proxy = np.zeros(row_count, dtype=np.float64)
    target_norm_proxy[0] = np.sqrt(
        row_count * prepared.statistics.y_quadratic,
    )
    observed_alphas, coefficient_path, dual_gaps, n_iters = enet_path(
        placeholder,
        target_norm_proxy,
        l1_ratio=l1_ratio,
        alphas=alphas,
        precompute=prepared.statistics.gram * row_count,
        Xy=prepared.statistics.rhs * row_count,
        copy_X=False,
        coef_init=None,
        tol=COORDINATE_SOLVER_TOL,
        max_iter=COORDINATE_MAX_TOTAL_ITERATIONS,
        return_n_iter=True,
        check_input=False,
    )
    if not np.array_equal(observed_alphas, alphas):
        raise ContractError("coordinate-descent Gram path alpha order differs")
    for index, fraction in enumerate(fraction_tuple):
        if fraction <= 0 or fraction > 1 or (family == "raw_elastic_net" and fraction == 1.0):
            raise ContractError("invalid lambda-max fraction")
        normalized_lambda = lambda_max * fraction
        coefficient = np.asarray(coefficient_path[:, index], dtype=np.float64)
        iterations = int(n_iters[index])
        dual_gap = float(dual_gaps[index])
        converged = (
            np.isfinite(dual_gap)
            and dual_gap <= COORDINATE_DUAL_GAP_THRESHOLD
            and np.isfinite(coefficient).all()
        )
        if not converged:
            failures.append(CoordinateDescentCandidateFailure(
                fraction=float(fraction), iterations=iterations, dual_gap=dual_gap,
                error=(
                    f"{family} coordinate descent did not satisfy convergence contract: "
                    f"fraction={float(fraction)}, iterations={iterations}, "
                    f"max_iter_reached={iterations >= COORDINATE_MAX_TOTAL_ITERATIONS}, "
                    f"per_sample_dual_gap={dual_gap}"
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
    if precomputed is None:
        features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    else:
        features = np.asarray(x)
        target = np.asarray(y)
        weight = np.asarray(sample_weight)
        stats = precomputed.base_statistics
        if (
            features.shape != (stats.row_count, stats.feature_count)
            or target.shape != (stats.row_count,)
            or weight.shape != (stats.row_count,)
        ):
            raise ContractError("Adaptive Lasso precompute metadata differs from fit arrays")
    prepared = (
        prepare_adaptive_lasso(features, target, weight, gamma=gamma)
        if precomputed is None else precomputed
    )
    penalty_weight = prepared.penalty_weight
    theta_fit = fit_coordinate_descent_path(
        features, target, weight, family="raw_lasso",
        fractions=[lambda_max_fraction], precomputed=prepared.coordinate_descent,
    )[0]
    coefficient = theta_fit.coefficient / penalty_weight
    base_stats = prepared.base_statistics
    fit = LinearFit(
        family="adaptive_lasso", coefficient=coefficient,
        intercept=float(base_stats.y_mean - base_stats.x_mean @ coefficient),
        normalized_lambda=theta_fit.normalized_lambda, raw_alpha=theta_fit.raw_alpha,
        converged=theta_fit.converged, iterations=theta_fit.iterations, dual_gap=theta_fit.dual_gap,
        residual=None, nonzero_count=int(np.count_nonzero(np.abs(coefficient) > COEFFICIENT_ZERO_ATOL)),
    )
    return fit, {"penalty_weight_min": float(penalty_weight.min()), "penalty_weight_max": float(penalty_weight.max()), "preliminary_ridge_lambda": 1.0}


def fit_adaptive_lasso_path(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    gamma: float,
    lambda_max_fractions: Sequence[float],
    precomputed: "AdaptiveLassoPrecompute | None" = None,
) -> dict[float, LinearFit]:
    """Fit one strong-to-weak adaptive-Lasso path from shared statistics."""

    fractions = tuple(float(value) for value in lambda_max_fractions)
    if tuple(sorted(fractions, reverse=True)) != fractions or not fractions:
        raise ContractError("Adaptive Lasso path must be nonempty and strong-to-weak")
    if gamma not in {0.5, 1.0, 2.0} or any(
        value not in {0.3, 0.1, 0.03, 0.01, 0.003, 0.001}
        for value in fractions
    ):
        raise ContractError("Adaptive Lasso path is outside the frozen table")
    prepared = precomputed or prepare_adaptive_lasso(
        x, y, sample_weight, gamma=gamma,
    )
    theta_path = fit_coordinate_descent_path(
        x, y, sample_weight, family="raw_lasso", fractions=fractions,
        precomputed=prepared.coordinate_descent,
    )
    stats = prepared.base_statistics
    output: dict[float, LinearFit] = {}
    for fraction, theta in zip(fractions, theta_path, strict=True):
        coefficient = theta.coefficient / prepared.penalty_weight
        output[fraction] = LinearFit(
            family="adaptive_lasso", coefficient=coefficient,
            intercept=float(stats.y_mean - stats.x_mean @ coefficient),
            normalized_lambda=theta.normalized_lambda,
            raw_alpha=theta.raw_alpha, converged=theta.converged,
            iterations=theta.iterations, dual_gap=theta.dual_gap,
            residual=None,
            nonzero_count=int(np.count_nonzero(
                np.abs(coefficient) > COEFFICIENT_ZERO_ATOL
            )),
        )
    return output


@dataclass(frozen=True)
class AdaptiveLassoPrecompute:
    penalty_weight: np.ndarray
    base_statistics: WeightedSufficientStatistics
    coordinate_descent: CoordinateDescentPrecompute


def prepare_adaptive_lasso(
    x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, gamma: float,
    preliminary: LinearFit | None = None,
    statistics: WeightedSufficientStatistics | None = None,
) -> AdaptiveLassoPrecompute:
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    stats = statistics or prepare_weighted_sufficient_statistics(features, target, weight)
    ridge = preliminary or fit_weighted_ridge_from_statistics(stats, normalized_lambda=1.0)
    penalty_weight = (np.abs(ridge.coefficient) + 1.0e-4) ** (-gamma)
    if not np.isfinite(penalty_weight).all():
        raise ContractError("Adaptive Lasso penalty weights overflowed")
    inverse_penalty = 1.0 / penalty_weight
    transformed_stats = WeightedSufficientStatistics(
        total_weight=stats.total_weight,
        row_count=stats.row_count,
        feature_count=stats.feature_count,
        x_mean=stats.x_mean * inverse_penalty,
        y_mean=stats.y_mean,
        gram=stats.gram * np.outer(inverse_penalty, inverse_penalty),
        rhs=stats.rhs * inverse_penalty,
        y_quadratic=stats.y_quadratic,
    )
    coordinate = CoordinateDescentPrecompute(
        weighted_lambda_max_from_statistics(transformed_stats, l1_ratio=1.0),
        transformed_stats,
    )
    return AdaptiveLassoPrecompute(penalty_weight, stats, coordinate)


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


def _sparse_group_objective(
    stats: WeightedSufficientStatistics,
    beta: np.ndarray,
    normalized_lambda: float,
    l1_mix: float,
    groups: Sequence[np.ndarray],
) -> float:
    quadratic = (
        stats.y_quadratic
        - 2.0 * float(stats.rhs @ beta)
        + float(beta @ stats.gram @ beta)
    )
    penalty = l1_mix * np.abs(beta).sum() + (1.0 - l1_mix) * sum(np.sqrt(group.size) * np.linalg.norm(beta[group]) for group in groups)
    return float(0.5 * max(0.0, quadratic) + normalized_lambda * penalty)


def weighted_sparse_group_lambda_max(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    groups: Sequence[Sequence[int]],
    l1_mix: float,
    statistics: WeightedSufficientStatistics | None = None,
) -> float:
    """Return the fold-local zero-solution threshold for the SGL objective.

    For each group this solves
    ``||soft_threshold(g_g, lambda*rho)||_2 <= lambda*(1-rho)*sqrt(p_g)``
    for the smallest positive lambda, where ``g=X'Wy/sum(w)``.  The maximum
    group threshold is the lambda at which beta=0 satisfies the KKT system.
    """
    if statistics is None:
        features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    else:
        features = np.asarray(x)
        target = np.asarray(y)
        weight = np.asarray(sample_weight)
        if (
            features.shape != (statistics.row_count, statistics.feature_count)
            or target.shape != (statistics.row_count,)
            or weight.shape != (statistics.row_count,)
        ):
            raise ContractError("Sparse Group Lasso statistics metadata differs")
    if l1_mix not in {0.1, 0.5, 0.9}:
        raise ContractError("Sparse Group Lasso l1_mix is outside the frozen table")
    group_arrays = tuple(np.asarray(group, dtype=np.int64) for group in groups)
    flattened = np.concatenate(group_arrays) if group_arrays else np.array([], dtype=np.int64)
    if len(group_arrays) != 5 or not np.array_equal(np.sort(flattened), np.arange(features.shape[1])):
        raise ContractError("Sparse Group Lasso requires exactly five disjoint exhaustive L1-L5 groups")
    stats = statistics or prepare_weighted_sufficient_statistics(features, target, weight)
    gradient = np.abs(stats.rhs)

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
    statistics: WeightedSufficientStatistics
    lipschitz: float


def prepare_sparse_group_lasso(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    groups: Sequence[Sequence[int]],
    l1_mix: float,
    statistics: WeightedSufficientStatistics | None = None,
) -> SparseGroupPrecompute:
    features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    group_arrays = tuple(np.asarray(group, dtype=np.int64) for group in groups)
    stats = statistics or prepare_weighted_sufficient_statistics(features, target, weight)
    lambda_max = weighted_sparse_group_lambda_max(
        features, target, weight, groups=group_arrays, l1_mix=l1_mix,
        statistics=stats,
    )
    lipschitz = float(np.linalg.eigvalsh(stats.gram)[-1])
    if lipschitz <= 1e-12:
        raise ContractError("Sparse Group Lasso weighted Gram is degenerate")
    return SparseGroupPrecompute(group_arrays, lambda_max, stats, lipschitz)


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
    initial_coefficient: np.ndarray | None = None,
) -> SparseGroupFit:
    if precomputed is None:
        features, target, weight = _validate_fit_inputs(x, y, sample_weight)
    else:
        features = np.asarray(x)
        target = np.asarray(y)
        weight = np.asarray(sample_weight)
        stats = precomputed.statistics
        if (
            features.shape != (stats.row_count, stats.feature_count)
            or target.shape != (stats.row_count,)
            or weight.shape != (stats.row_count,)
        ):
            raise ContractError("Sparse Group Lasso precompute metadata differs")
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
        stats = prepare_weighted_sufficient_statistics(features, target, weight)
        lipschitz = float(np.linalg.eigvalsh(stats.gram)[-1])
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
        stats, lipschitz = precomputed.statistics, precomputed.lipschitz
    beta = (
        np.zeros(features.shape[1], dtype=np.float64)
        if initial_coefficient is None
        else np.asarray(initial_coefficient, dtype=np.float64).copy()
    )
    if beta.shape != (features.shape[1],) or not np.isfinite(beta).all():
        raise ContractError("Sparse Group Lasso warm start is invalid")
    momentum = beta.copy()
    acceleration = 1.0
    previous_objective = _sparse_group_objective(
        stats, beta, normalized_lambda, l1_mix, group_arrays,
    )
    converged = False
    kkt = float("inf")
    for iteration in range(1, max_iter + 1):
        gradient = stats.gram @ momentum - stats.rhs
        candidate = _sparse_group_prox(momentum - gradient / lipschitz, normalized_lambda / lipschitz, l1_mix, group_arrays)
        objective = _sparse_group_objective(
            stats, candidate, normalized_lambda, l1_mix, group_arrays,
        )
        if objective > previous_objective + 1e-12 * max(1.0, abs(previous_objective)):
            momentum = beta.copy()
            acceleration = 1.0
            gradient = stats.gram @ momentum - stats.rhs
            candidate = _sparse_group_prox(momentum - gradient / lipschitz, normalized_lambda / lipschitz, l1_mix, group_arrays)
            objective = _sparse_group_objective(
                stats, candidate, normalized_lambda, l1_mix, group_arrays,
            )
        mapping = lipschitz * (
            candidate - _sparse_group_prox(
                candidate - (stats.gram @ candidate - stats.rhs) / lipschitz,
                normalized_lambda / lipschitz,
                l1_mix,
                group_arrays,
            )
        )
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
        beta,
        float(stats.y_mean - stats.x_mean @ beta), normalized_lambda, lambda_max,
        lambda_max_fraction, l1_mix, iteration, previous_objective, kkt, True,
    )


def fit_sparse_group_lasso_path(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    groups: Sequence[Sequence[int]],
    l1_mix: float,
    lambda_max_fractions: Sequence[float],
    max_iter: int = 20000,
    precomputed: SparseGroupPrecompute | None = None,
) -> dict[float, SparseGroupFit]:
    """Fit the frozen SGL grid as one strong-to-weak warm-start path."""

    fractions = tuple(float(value) for value in lambda_max_fractions)
    if not fractions or tuple(sorted(fractions, reverse=True)) != fractions:
        raise ContractError("Sparse Group Lasso path must be nonempty and strong-to-weak")
    prepared = precomputed or prepare_sparse_group_lasso(
        x, y, sample_weight, groups=groups, l1_mix=l1_mix,
    )
    output: dict[float, SparseGroupFit] = {}
    coefficient: np.ndarray | None = None
    for fraction in fractions:
        fit = fit_sparse_group_lasso(
            x, y, sample_weight, groups=groups, l1_mix=l1_mix,
            lambda_max_fraction=fraction, max_iter=max_iter,
            precomputed=prepared, initial_coefficient=coefficient,
        )
        output[fraction] = fit
        coefficient = fit.coefficient
    return output


def spike_and_slab_status() -> dict[str, str]:
    return {"model_id": "spike_and_slab", "status": "deferred", "reason": "independent_methodological_subproject"}
