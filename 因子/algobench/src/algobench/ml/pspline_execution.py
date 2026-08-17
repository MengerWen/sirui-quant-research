"""Memory-bounded P-spline candidate execution and approved comparisons."""

from __future__ import annotations

from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np

from .candidate_execution import (
    CandidateExecutionOutcome, CandidateExecutionResult, candidate_inventory,
    reduce_candidate_outcomes,
)
from .contracts import ContractError
from .execution_contracts import family_resource_policy
from .gam import (
    build_pspline_design,
    fit_pspline_gam_backfit,
    prepare_pspline_backfit_statistics,
)
from .model_adapters import PredictiveCandidate


APPROVED_PSPLINE_TOLERANCES: Mapping[str, Mapping[str, float]] = MappingProxyType({
    "prediction": MappingProxyType({"atol": 1.0e-10, "rtol": 1.0e-8}),
    "coefficient": MappingProxyType({"atol": 1.0e-8, "rtol": 1.0e-7}),
    "edf": MappingProxyType({"atol": 1.0e-8, "rtol": 1.0e-8}),
})


def approved_pspline_close(
    kind: str, reference: np.ndarray, candidate: np.ndarray,
) -> bool:
    """Apply the approved numerical relaxation to P-spline outputs only."""

    if kind not in APPROVED_PSPLINE_TOLERANCES:
        raise ContractError("P-spline approved tolerance kind is invalid")
    tolerance = APPROVED_PSPLINE_TOLERANCES[kind]
    return bool(np.allclose(
        np.asarray(candidate), np.asarray(reference),
        atol=tolerance["atol"], rtol=tolerance["rtol"],
        equal_nan=False,
    ))


def pspline_resource_metadata(*, requested_concurrency: int) -> dict[str, object]:
    """Return immutable-policy-derived metadata for integration task builders."""

    policy = family_resource_policy("pspline_gam")
    if (
        not isinstance(requested_concurrency, int)
        or isinstance(requested_concurrency, bool)
        or requested_concurrency < 1
        or requested_concurrency > policy.max_concurrency
    ):
        raise ContractError(
            f"P-spline concurrency must be between 1 and {policy.max_concurrency}"
        )
    return {
        "family": "pspline_gam",
        "memory_bound": True,
        "resource_request": policy.request.to_dict(),
        "max_concurrency": policy.max_concurrency,
        "effective_concurrency": requested_concurrency,
        "max_resident_designs_per_worker": 1,
        "design_cache_key": "(context_id, interior_knots)",
    }


def execute_pspline_candidates(
    context_id: str,
    candidates: Sequence[PredictiveCandidate],
    x: np.ndarray,
    y: np.ndarray,
    sample_weights_by_h: Mapping[int, np.ndarray],
    *,
    gram_row_block_size: int,
) -> CandidateExecutionResult:
    """Fit P-spline candidates while retaining one design at a time."""

    if not context_id:
        raise ContractError("P-spline execution context id is empty")
    if (
        not isinstance(gram_row_block_size, int)
        or isinstance(gram_row_block_size, bool)
        or gram_row_block_size <= 0
    ):
        raise ContractError("P-spline Gram row block size must be positive")
    inventory = candidate_inventory(candidates)
    if any(item.family != "pspline_gam" for item in inventory):
        raise ContractError("P-spline execution inventory contains another family")
    missing_h = sorted({item.half_life for item in inventory} - set(sample_weights_by_h))
    if missing_h:
        raise ContractError(f"P-spline execution weights are absent for H={missing_h}")
    completed: list[CandidateExecutionOutcome] = []
    counts = {
        "design_builds": 0,
        "sufficient_statistic_builds": 0,
        "wide_gram_builds": 0,
        "candidate_fits": 0,
        "peak_resident_designs": 0,
    }
    by_knots: dict[int, list[PredictiveCandidate]] = {}
    for item in inventory:
        by_knots.setdefault(int(item.hyperparameters["interior_knots"]), []).append(item)
    groups = sorted(by_knots.items(), key=lambda item: min(c.order for c in item[1]))
    for interior_knots, group in groups:
        try:
            design = build_pspline_design(x, interior_knots=interior_knots)
            counts["design_builds"] += 1
            counts["peak_resident_designs"] = max(
                counts["peak_resident_designs"], 1,
            )
        except Exception as exc:
            completed.extend(CandidateExecutionOutcome.failure(item, exc) for item in group)
            continue
        try:
            by_half_life: dict[int, list[PredictiveCandidate]] = {}
            for item in group:
                by_half_life.setdefault(item.half_life, []).append(item)
            for half_life, half_life_group in sorted(
                by_half_life.items(), key=lambda item: -item[0],
            ):
                try:
                    prepared = prepare_pspline_backfit_statistics(
                        design,
                        y,
                        sample_weights_by_h[half_life],
                        row_block_size=gram_row_block_size,
                    )
                    counts["sufficient_statistic_builds"] += 1
                    counts["wide_gram_builds"] += 1
                except Exception as exc:
                    completed.extend(
                        CandidateExecutionOutcome.failure(item, exc)
                        for item in half_life_group
                    )
                    continue
                warm_start = None
                ordered = sorted(
                    half_life_group,
                    key=lambda item: float(item.hyperparameters["smoothness_lambda"]),
                    reverse=True,
                )
                for item in ordered:
                    counts["candidate_fits"] += 1
                    try:
                        fit = fit_pspline_gam_backfit(
                            prepared,
                            smoothness_lambda=float(
                                item.hyperparameters["smoothness_lambda"]
                            ),
                            initial_coefficients=warm_start,
                        )
                        warm_start = fit.coefficients
                        completed.append(CandidateExecutionOutcome.success(
                            item, predictor=fit,
                        ))
                    except Exception as exc:
                        completed.append(CandidateExecutionOutcome.failure(item, exc))
        finally:
            # Never retain multiple wide raw designs in a worker-local cache.
            del design
    return CandidateExecutionResult(
        reduce_candidate_outcomes(inventory, completed), counts,
    )
