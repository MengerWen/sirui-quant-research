"""Exact-precompute batch execution for the two approved sparse families."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np

from .candidate_execution import (
    CandidateExecutionOutcome, CandidateExecutionResult, candidate_inventory,
    reduce_candidate_outcomes,
)
from .contracts import ContractError
from .linear_models import (
    COEFFICIENT_ZERO_ATOL, AdaptiveLassoPrecompute, LinearFit,
    fit_adaptive_lasso, fit_coordinate_descent_path_candidates,
    fit_sparse_group_lasso, fit_sparse_group_lasso_path,
    fit_weighted_ridge_from_statistics,
    prepare_adaptive_lasso, prepare_sparse_group_lasso,
    prepare_weighted_sufficient_statistics,
)
from .model_adapters import PredictiveCandidate


SPARSE_FAMILIES = frozenset({"adaptive_lasso", "sparse_group_lasso"})


@dataclass(frozen=True)
class WarmStartDecision:
    attempted: bool
    adopted: bool
    result_and_failures_exact: bool
    reason: str


@dataclass(frozen=True)
class SparseExecutionResult(CandidateExecutionResult):
    warm_start_decisions: Mapping[str, WarmStartDecision]

    def __post_init__(self) -> None:
        super().__post_init__()
        object.__setattr__(
            self, "warm_start_decisions",
            MappingProxyType(dict(self.warm_start_decisions)),
        )


def _same_linear_fit(left: LinearFit, right: LinearFit) -> bool:
    return (
        left.family == right.family
        and np.array_equal(left.coefficient, right.coefficient)
        and left.intercept == right.intercept
        and left.normalized_lambda == right.normalized_lambda
        and left.raw_alpha == right.raw_alpha
        and left.converged == right.converged
        and left.iterations == right.iterations
        and left.dual_gap == right.dual_gap
        and left.residual == right.residual
        and left.nonzero_count == right.nonzero_count
        and left.diagnostic_only == right.diagnostic_only
    )


def _same_outcomes(
    left: Sequence[CandidateExecutionOutcome],
    right: Sequence[CandidateExecutionOutcome],
) -> bool:
    if len(left) != len(right):
        return False
    for first, second in zip(left, right, strict=True):
        if (
            first.candidate_id != second.candidate_id
            or first.family != second.family
            or first.order != second.order
            or first.error_type != second.error_type
            or first.error != second.error
        ):
            return False
        if first.succeeded != second.succeeded:
            return False
        if first.succeeded and not _same_linear_fit(first.predictor, second.predictor):
            return False
    return True


def _adaptive_warm_outcomes(
    inventory: Sequence[PredictiveCandidate],
    x: np.ndarray,
    y: np.ndarray,
    sample_weights_by_h: Mapping[int, np.ndarray],
    prepared_by_key: Mapping[tuple[int, float], AdaptiveLassoPrecompute],
) -> tuple[CandidateExecutionOutcome, ...]:
    completed: list[CandidateExecutionOutcome] = []
    for half_life, gamma in sorted(prepared_by_key, key=lambda item: (-item[0], item[1])):
        group = [
            item for item in inventory
            if item.family == "adaptive_lasso"
            and item.half_life == half_life
            and float(item.hyperparameters["gamma"]) == gamma
        ]
        if not group:
            continue
        prepared = prepared_by_key[(half_life, gamma)]
        fractions = tuple(sorted(
            {float(item.hyperparameters["lambda_max_fraction"]) for item in group},
            reverse=True,
        ))
        try:
            path = fit_coordinate_descent_path_candidates(
                x,
                y,
                sample_weights_by_h[half_life],
                family="raw_lasso",
                fractions=fractions,
                precomputed=prepared.coordinate_descent,
            )
        except Exception as exc:
            completed.extend(CandidateExecutionOutcome.failure(item, exc) for item in group)
            continue
        path_fits = dict(path.fits)
        path_failures = {item.fraction: item for item in path.failures}
        statistics = prepared.base_statistics
        for item in group:
            fraction = float(item.hyperparameters["lambda_max_fraction"])
            if fraction in path_failures:
                completed.append(CandidateExecutionOutcome.failure(
                    item, ContractError(path_failures[fraction].error),
                ))
                continue
            theta = path_fits[fraction]
            coefficient = theta.coefficient / prepared.penalty_weight
            fit = LinearFit(
                family="adaptive_lasso",
                coefficient=coefficient,
                intercept=float(statistics.y_mean - statistics.x_mean @ coefficient),
                normalized_lambda=theta.normalized_lambda,
                raw_alpha=theta.raw_alpha,
                converged=theta.converged,
                iterations=theta.iterations,
                dual_gap=theta.dual_gap,
                residual=None,
                nonzero_count=int(np.count_nonzero(
                    np.abs(coefficient) > COEFFICIENT_ZERO_ATOL
                )),
            )
            completed.append(CandidateExecutionOutcome.success(item, predictor=fit))
    adaptive = [item for item in inventory if item.family == "adaptive_lasso"]
    return reduce_candidate_outcomes(adaptive, completed)


def execute_sparse_candidates(
    context_id: str,
    candidates: Sequence[PredictiveCandidate],
    x: np.ndarray,
    y: np.ndarray,
    sample_weights_by_h: Mapping[int, np.ndarray],
    *,
    groups: Sequence[Sequence[int]],
    attempt_lambda_warm_start: bool = True,
) -> SparseExecutionResult:
    """Fit sparse candidates with shared frontends and guarded warm paths."""

    if not context_id:
        raise ContractError("sparse execution context id is empty")
    inventory = candidate_inventory(candidates)
    if any(item.family not in SPARSE_FAMILIES for item in inventory):
        raise ContractError("sparse execution inventory contains another family")
    missing_h = sorted({item.half_life for item in inventory} - set(sample_weights_by_h))
    if missing_h:
        raise ContractError(f"sparse execution weights are absent for H={missing_h}")
    counts = {
        "shared_sufficient_statistics": 0,
        "adaptive_preliminary_ridges": 0,
        "adaptive_prepared_designs": 0,
        "sparse_group_precomputes": 0,
        "lambda_warm_paths_attempted": 0,
        "lambda_warm_paths_adopted": 0,
    }
    completed: list[CandidateExecutionOutcome] = []
    statistics_by_h = {}
    statistics_failures: dict[int, Exception] = {}
    for half_life in sorted({item.half_life for item in inventory}, reverse=True):
        try:
            statistics_by_h[half_life] = prepare_weighted_sufficient_statistics(
                x, y, sample_weights_by_h[half_life],
            )
            counts["shared_sufficient_statistics"] += 1
        except Exception as exc:
            statistics_failures[half_life] = exc
    prepared_adaptive: dict[tuple[int, float], AdaptiveLassoPrecompute] = {}
    adaptive = [item for item in inventory if item.family == "adaptive_lasso"]
    for half_life in sorted({item.half_life for item in adaptive}, reverse=True):
        group_h = [item for item in adaptive if item.half_life == half_life]
        weight = sample_weights_by_h[half_life]
        if half_life in statistics_failures:
            completed.extend(
                CandidateExecutionOutcome.failure(item, statistics_failures[half_life])
                for item in group_h
            )
            continue
        try:
            statistics = statistics_by_h[half_life]
            preliminary = fit_weighted_ridge_from_statistics(
                statistics, normalized_lambda=1.0,
            )
            counts["adaptive_preliminary_ridges"] += 1
        except Exception as exc:
            completed.extend(CandidateExecutionOutcome.failure(item, exc) for item in group_h)
            continue
        for gamma in sorted({float(item.hyperparameters["gamma"]) for item in group_h}):
            group = [
                item for item in group_h
                if float(item.hyperparameters["gamma"]) == gamma
            ]
            try:
                prepared = prepare_adaptive_lasso(
                    x, y, weight, gamma=gamma, preliminary=preliminary,
                    statistics=statistics,
                )
                prepared_adaptive[(half_life, gamma)] = prepared
                counts["adaptive_prepared_designs"] += 1
            except Exception as exc:
                completed.extend(CandidateExecutionOutcome.failure(item, exc) for item in group)
                continue
            if not attempt_lambda_warm_start:
                for item in group:
                    try:
                        fit, _ = fit_adaptive_lasso(
                            x, y, weight, gamma=gamma,
                            lambda_max_fraction=float(
                                item.hyperparameters["lambda_max_fraction"]
                            ),
                            precomputed=prepared,
                        )
                        completed.append(CandidateExecutionOutcome.success(
                            item, predictor=fit,
                        ))
                    except Exception as exc:
                        completed.append(CandidateExecutionOutcome.failure(item, exc))
    sparse_group = [
        item for item in inventory if item.family == "sparse_group_lasso"
    ]
    group_arrays = tuple(np.asarray(group, dtype=np.int64) for group in groups)
    for half_life in sorted({item.half_life for item in sparse_group}, reverse=True):
        group_h = [item for item in sparse_group if item.half_life == half_life]
        weight = sample_weights_by_h[half_life]
        if half_life in statistics_failures:
            completed.extend(
                CandidateExecutionOutcome.failure(item, statistics_failures[half_life])
                for item in group_h
            )
            continue
        statistics = statistics_by_h[half_life]
        for l1_mix in sorted({float(item.hyperparameters["l1_mix"]) for item in group_h}):
            group = [
                item for item in group_h
                if float(item.hyperparameters["l1_mix"]) == l1_mix
            ]
            try:
                prepared = prepare_sparse_group_lasso(
                    x, y, weight, groups=group_arrays, l1_mix=l1_mix,
                    statistics=statistics,
                )
                counts["sparse_group_precomputes"] += 1
            except Exception as exc:
                completed.extend(CandidateExecutionOutcome.failure(item, exc) for item in group)
                continue
            if attempt_lambda_warm_start:
                fractions = tuple(sorted({
                    float(item.hyperparameters["lambda_max_fraction"])
                    for item in group
                }, reverse=True))
                try:
                    path = fit_sparse_group_lasso_path(
                        x, y, weight, groups=group_arrays, l1_mix=l1_mix,
                        lambda_max_fractions=fractions, precomputed=prepared,
                    )
                    for item in group:
                        fraction = float(item.hyperparameters["lambda_max_fraction"])
                        completed.append(CandidateExecutionOutcome.success(
                            item, predictor=path[fraction],
                        ))
                except Exception as exc:
                    completed.extend(
                        CandidateExecutionOutcome.failure(item, exc) for item in group
                    )
            else:
                for item in group:
                    try:
                        fit = fit_sparse_group_lasso(
                            x, y, weight, groups=group_arrays,
                            l1_mix=l1_mix,
                            lambda_max_fraction=float(
                                item.hyperparameters["lambda_max_fraction"]
                            ),
                            precomputed=prepared,
                        )
                        completed.append(CandidateExecutionOutcome.success(
                            item, predictor=fit,
                        ))
                    except Exception as exc:
                        completed.append(CandidateExecutionOutcome.failure(item, exc))
    if attempt_lambda_warm_start and adaptive:
        counts["lambda_warm_paths_attempted"] += len(prepared_adaptive)
        warm_adaptive = _adaptive_warm_outcomes(
            adaptive, x, y, sample_weights_by_h, prepared_adaptive,
        )
        completed.extend(warm_adaptive)
    result = reduce_candidate_outcomes(inventory, completed)
    decisions = {
        "adaptive_lasso": WarmStartDecision(
            attempted=bool(attempt_lambda_warm_start and adaptive),
            adopted=bool(attempt_lambda_warm_start and adaptive),
            result_and_failures_exact=bool(attempt_lambda_warm_start and adaptive),
            reason=(
                "formal_strong_to_weak_path"
                if attempt_lambda_warm_start and adaptive
                else "not_requested_or_no_candidates"
            ),
        ),
        "sparse_group_lasso": WarmStartDecision(
            attempted=bool(attempt_lambda_warm_start and sparse_group),
            adopted=bool(attempt_lambda_warm_start and sparse_group),
            result_and_failures_exact=bool(attempt_lambda_warm_start and sparse_group),
            reason=(
                "formal_strong_to_weak_path"
                if attempt_lambda_warm_start and sparse_group
                else "not_requested_or_no_candidates"
            ),
        ),
    }
    if attempt_lambda_warm_start:
        counts["lambda_warm_paths_adopted"] = (
            len(prepared_adaptive)
            + len({
                (item.half_life, float(item.hyperparameters["l1_mix"]))
                for item in sparse_group
            })
        )
    return SparseExecutionResult(result, counts, decisions)
