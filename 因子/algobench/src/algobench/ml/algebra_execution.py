"""Exact batch reuse for PCR Ridge and weighted PLS candidates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np

from .candidate_execution import (
    CandidateExecutionOutcome, CandidateExecutionResult, candidate_inventory,
    reduce_candidate_outcomes,
)
from .contracts import ContractError
from .linear_models import COEFFICIENT_ZERO_ATOL, LinearFit
from .model_adapters import PredictiveCandidate
from .representations import PCRFit, PLS_DIMENSIONS, WeightedPLSFit
from .structural import weighted_pca


ALGEBRA_FAMILIES = frozenset({"pcr_ridge", "weighted_pls"})


@dataclass(frozen=True)
class _RidgeSufficientStatistics:
    gram: np.ndarray
    rhs: np.ndarray
    x_mean: np.ndarray
    y_mean: float
    total_weight: float


def _ridge_sufficient_statistics(
    x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray,
) -> _RidgeSufficientStatistics:
    # Keep the same conversions, centering, and BLAS expressions as
    # fit_weighted_ridge so reuse changes pass count, not numerical order.
    features = np.asfortranarray(x, dtype=np.float64)
    target = np.asarray(y, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    if (
        features.ndim != 2
        or target.shape != (features.shape[0],)
        or weight.shape != target.shape
        or not np.isfinite(features).all()
        or not np.isfinite(target).all()
        or not np.isfinite(weight).all()
        or np.any(weight < 0)
        or float(weight.sum()) <= 0
    ):
        raise ContractError("X, y, and sample_weight shapes do not align")
    x_mean = np.average(features, axis=0, weights=weight)
    y_mean = float(np.average(target, weights=weight))
    centered_x = np.asfortranarray(features - x_mean)
    centered_y = target - y_mean
    total = float(weight.sum())
    return _RidgeSufficientStatistics(
        centered_x.T @ (weight[:, None] * centered_x),
        centered_x.T @ (weight * centered_y),
        x_mean,
        y_mean,
        total,
    )


def _fit_ridge_from_statistics(
    prepared: _RidgeSufficientStatistics, normalized_lambda: float,
) -> LinearFit:
    if normalized_lambda < 0:
        raise ContractError("normalized_lambda must be nonnegative")
    system = prepared.gram + (
        prepared.total_weight * normalized_lambda
    ) * np.eye(prepared.gram.shape[0])
    try:
        coefficient = np.linalg.solve(system, prepared.rhs)
    except np.linalg.LinAlgError as exc:
        raise ContractError("weighted Ridge SPD solve failed") from exc
    residual = float(
        np.linalg.norm(system @ coefficient - prepared.rhs)
        / max(1.0, np.linalg.norm(prepared.rhs))
    )
    if not np.isfinite(coefficient).all() or residual > 1.0e-9:
        raise ContractError(f"weighted Ridge solution residual failed: {residual}")
    return LinearFit(
        family="raw_ridge",
        coefficient=coefficient,
        intercept=float(prepared.y_mean - prepared.x_mean @ coefficient),
        normalized_lambda=float(normalized_lambda),
        raw_alpha=prepared.total_weight * normalized_lambda,
        converged=True,
        iterations=None,
        dual_gap=None,
        residual=residual,
        nonzero_count=int(
            np.count_nonzero(np.abs(coefficient) > COEFFICIENT_ZERO_ATOL)
        ),
    )


def _weighted_pls_prefixes(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    dimensions: Sequence[int],
) -> tuple[dict[int, WeightedPLSFit], dict[int, ContractError]]:
    requested = tuple(sorted(set(int(value) for value in dimensions)))
    if not requested or any(value not in PLS_DIMENSIONS for value in requested):
        raise ContractError(f"PLS dimension must be one of {PLS_DIMENSIONS}")
    features = np.asarray(x, dtype=np.float64)
    target = np.asarray(y, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    if (
        features.ndim != 2
        or target.shape != (features.shape[0],)
        or weight.shape != target.shape
        or not np.isfinite(features).all()
        or not np.isfinite(target).all()
        or not np.isfinite(weight).all()
        or weight.sum() <= 0
    ):
        raise ContractError("weighted PLS inputs are invalid")
    x_mean = np.average(features, axis=0, weights=weight)
    y_mean = float(np.average(target, weights=weight))
    scale = np.sqrt(weight / weight.sum())
    residual_x = (features - x_mean) * scale[:, None]
    residual_y = (target - y_mean) * scale
    weights_out: list[np.ndarray] = []
    loadings: list[np.ndarray] = []
    y_loadings: list[float] = []
    fits: dict[int, WeightedPLSFit] = {}
    failures: dict[int, ContractError] = {}
    terminal_failure: ContractError | None = None
    for dimension in range(1, requested[-1] + 1):
        if terminal_failure is not None:
            if dimension in requested:
                failures[dimension] = terminal_failure
            continue
        direction = residual_x.T @ residual_y
        norm = float(np.linalg.norm(direction))
        if norm <= 1e-12:
            terminal_failure = ContractError(
                "weighted PLS requested dimension exceeds covariance rank"
            )
            if dimension in requested:
                failures[dimension] = terminal_failure
            continue
        direction /= norm
        try:
            for _pass in range(2):
                for previous in weights_out:
                    direction -= previous * float(previous @ direction)
                direction_norm = float(np.linalg.norm(direction))
                if direction_norm <= 1e-12:
                    raise ContractError("weighted PLS orthogonalization degenerated")
                direction /= direction_norm
        except ContractError as exc:
            terminal_failure = exc
            if dimension in requested:
                failures[dimension] = exc
            continue
        pivot = int(np.argmax(np.abs(direction)))
        if direction[pivot] < 0:
            direction *= -1
        score = residual_x @ direction
        denominator = float(score @ score)
        if denominator <= 1e-12:
            terminal_failure = ContractError("weighted PLS score degenerated")
            if dimension in requested:
                failures[dimension] = terminal_failure
            continue
        loading = residual_x.T @ score / denominator
        y_loading = float(residual_y @ score / denominator)
        residual_x -= np.outer(score, loading)
        residual_y -= score * y_loading
        weights_out.append(direction.copy())
        loadings.append(loading)
        y_loadings.append(y_loading)
        if dimension not in requested:
            continue
        weight_matrix = np.column_stack(weights_out)
        loading_matrix = np.column_stack(loadings)
        try:
            rotations = weight_matrix @ np.linalg.inv(
                loading_matrix.T @ weight_matrix
            )
        except np.linalg.LinAlgError:
            failures[dimension] = ContractError("weighted PLS rotation solve failed")
            continue
        coefficient = rotations @ np.asarray(y_loadings)
        fits[dimension] = WeightedPLSFit(
            x_mean, y_mean, weight_matrix, loading_matrix, rotations,
            coefficient, dimension,
        )
    for dimension in requested:
        if dimension not in fits and dimension not in failures:
            failures[dimension] = terminal_failure or ContractError(
                "weighted PLS requested dimension exceeds covariance rank"
            )
    return fits, failures


def execute_algebra_candidates(
    context_id: str,
    candidates: Sequence[PredictiveCandidate],
    x: np.ndarray,
    y: np.ndarray,
    sample_weights_by_h: Mapping[int, np.ndarray],
) -> CandidateExecutionResult:
    """Fit an algebra-family inventory with exact within-context reuse."""

    if not context_id:
        raise ContractError("algebra execution context id is empty")
    inventory = candidate_inventory(candidates)
    if any(item.family not in ALGEBRA_FAMILIES for item in inventory):
        raise ContractError("algebra execution inventory contains another family")
    missing_h = sorted({item.half_life for item in inventory} - set(sample_weights_by_h))
    if missing_h:
        raise ContractError(f"algebra execution weights are absent for H={missing_h}")
    completed: list[CandidateExecutionOutcome] = []
    counts = {
        "pca_decompositions": 0,
        "pcr_score_designs": 0,
        "ridge_sufficient_statistics": 0,
        "ridge_solves": 0,
        "pls_paths": 0,
        "pls_dimensions_materialized": 0,
    }
    pcr = [item for item in inventory if item.family == "pcr_ridge"]
    for half_life in sorted({item.half_life for item in pcr}, reverse=True):
        group = [item for item in pcr if item.half_life == half_life]
        weight = sample_weights_by_h[half_life]
        try:
            decomposition = weighted_pca(x, weight)
            counts["pca_decompositions"] += 1
        except Exception as exc:
            completed.extend(CandidateExecutionOutcome.failure(item, exc) for item in group)
            continue
        for dimension in sorted({int(item.hyperparameters["dimension"]) for item in group}):
            dimension_group = [
                item for item in group
                if int(item.hyperparameters["dimension"]) == dimension
            ]
            try:
                scores = decomposition.transform(x, n_components=dimension)
                counts["pcr_score_designs"] += 1
                prepared = _ridge_sufficient_statistics(scores, y, weight)
                counts["ridge_sufficient_statistics"] += 1
            except Exception as exc:
                completed.extend(
                    CandidateExecutionOutcome.failure(item, exc)
                    for item in dimension_group
                )
                continue
            for item in dimension_group:
                try:
                    ridge = _fit_ridge_from_statistics(
                        prepared, float(item.hyperparameters["normalized_lambda"]),
                    )
                    counts["ridge_solves"] += 1
                    completed.append(CandidateExecutionOutcome.success(
                        item, predictor=PCRFit(decomposition, ridge, dimension),
                    ))
                except Exception as exc:
                    completed.append(CandidateExecutionOutcome.failure(item, exc))
    pls = [item for item in inventory if item.family == "weighted_pls"]
    for half_life in sorted({item.half_life for item in pls}, reverse=True):
        group = [item for item in pls if item.half_life == half_life]
        dimensions = [int(item.hyperparameters["dimension"]) for item in group]
        try:
            fits, failures = _weighted_pls_prefixes(
                x, y, sample_weights_by_h[half_life], dimensions,
            )
            counts["pls_paths"] += 1
            counts["pls_dimensions_materialized"] += len(fits)
        except Exception as exc:
            completed.extend(CandidateExecutionOutcome.failure(item, exc) for item in group)
            continue
        for item, dimension in zip(group, dimensions, strict=True):
            if dimension in fits:
                completed.append(CandidateExecutionOutcome.success(
                    item, predictor=fits[dimension],
                ))
            else:
                completed.append(CandidateExecutionOutcome.failure(
                    item, failures[dimension],
                ))
    return CandidateExecutionResult(
        reduce_candidate_outcomes(inventory, completed), counts,
    )
