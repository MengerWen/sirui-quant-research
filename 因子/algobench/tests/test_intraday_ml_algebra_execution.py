from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import time

import numpy as np
import pytest

from algobench.ml.algebra_execution import execute_algebra_candidates
from algobench.ml.bootstrap import paired_one_se
from algobench.ml.candidate_execution import (
    CandidateExecutionOutcome, reduce_candidate_outcomes,
)
from algobench.ml.contracts import ContractError
from algobench.ml.model_adapters import PredictiveCandidate
from algobench.ml.representations import fit_pcr_ridge, fit_weighted_pls


def candidate(
    candidate_id: str,
    family: str,
    order: int,
    half_life: int,
    **hyperparameters: float | int,
) -> PredictiveCandidate:
    return PredictiveCandidate(
        candidate_id=candidate_id,
        family=family,
        base_id=candidate_id.split("__", 1)[0],
        half_life=half_life,
        hyperparameters=hyperparameters,
        checkpoint=None,
        order=order,
    )


def test_pcr_reuses_context_h_pca_and_ridge_sufficient_statistics_exactly() -> None:
    rng = np.random.default_rng(20260813)
    x = rng.normal(size=(180, 20))
    y = rng.normal(size=180)
    prediction_x = rng.normal(size=(31, 20))
    weights = {
        120: np.linspace(0.5, 1.5, x.shape[0]),
        60: np.linspace(1.5, 0.5, x.shape[0]),
    }
    candidates = (
        candidate("pcr5_l1", "pcr_ridge", 0, 120, dimension=5, normalized_lambda=1.0),
        candidate("pcr5_l01", "pcr_ridge", 1, 120, dimension=5, normalized_lambda=0.1),
        candidate("pcr10_l1", "pcr_ridge", 2, 120, dimension=10, normalized_lambda=1.0),
        candidate("pcr5_h60", "pcr_ridge", 3, 60, dimension=5, normalized_lambda=1.0),
    )

    result = execute_algebra_candidates(
        "outer_1:inner_1", candidates, x, y, weights,
    )

    assert result.reuse_counts == {
        "pca_decompositions": 2,
        "pcr_score_designs": 3,
        "ridge_sufficient_statistics": 3,
        "ridge_solves": 4,
        "pls_paths": 0,
        "pls_dimensions_materialized": 0,
    }
    assert [item.candidate_id for item in result.outcomes] == [
        item.candidate_id for item in candidates
    ]
    for outcome, item in zip(result.outcomes, candidates, strict=True):
        assert outcome.succeeded
        reference = fit_pcr_ridge(
            x, y, weights[item.half_life],
            dimension=int(item.hyperparameters["dimension"]),
            normalized_lambda=float(item.hyperparameters["normalized_lambda"]),
        )
        assert np.array_equal(outcome.predictor.pca.mean, reference.pca.mean)
        assert np.array_equal(outcome.predictor.pca.components, reference.pca.components)
        assert np.array_equal(outcome.predictor.ridge.coefficient, reference.ridge.coefficient)
        assert outcome.predictor.ridge.intercept == reference.ridge.intercept
        assert np.array_equal(outcome.predictor.predict(prediction_x), reference.predict(prediction_x))


def test_pls_maximum_dimension_prefix_reuse_is_exact_and_preserves_failures() -> None:
    rng = np.random.default_rng(19)
    latent = rng.normal(size=(160, 3))
    x = np.column_stack((latent, latent[:, :2]))
    y = latent @ np.array([1.0, -0.4, 0.2]) + rng.normal(scale=0.02, size=160)
    weight = np.linspace(0.7, 1.3, x.shape[0])
    candidates = (
        candidate("pls1", "weighted_pls", 0, 120, dimension=1),
        candidate("pls2", "weighted_pls", 1, 120, dimension=2),
        candidate("pls3", "weighted_pls", 2, 120, dimension=3),
        candidate("pls5", "weighted_pls", 3, 120, dimension=5),
    )

    result = execute_algebra_candidates(
        "outer_1:inner_2", candidates, x, y, {120: weight},
    )

    assert result.reuse_counts["pls_paths"] == 1
    assert result.reuse_counts["pls_dimensions_materialized"] == 3
    for outcome, item in zip(result.outcomes[:3], candidates[:3], strict=True):
        reference = fit_weighted_pls(
            x, y, weight, dimension=int(item.hyperparameters["dimension"]),
        )
        assert outcome.succeeded
        assert np.array_equal(outcome.predictor.weights, reference.weights)
        assert np.array_equal(outcome.predictor.loadings, reference.loadings)
        assert np.array_equal(outcome.predictor.rotations, reference.rotations)
        assert np.array_equal(outcome.predictor.coefficient, reference.coefficient)
    with pytest.raises(ContractError) as reference_failure:
        fit_weighted_pls(x, y, weight, dimension=5)
    assert not result.outcomes[3].succeeded
    assert result.outcomes[3].error_type == "ContractError"
    assert result.outcomes[3].error == str(reference_failure.value)


def test_random_completion_reduces_to_serial_candidate_selection_order() -> None:
    candidates = tuple(
        candidate(f"pcr_{index}", "pcr_ridge", index, 120, dimension=5, normalized_lambda=1.0)
        for index in range(8)
    )

    randomized_delays = np.random.default_rng(20260813).uniform(0.001, 0.02, len(candidates))

    def complete(item: PredictiveCandidate) -> CandidateExecutionOutcome:
        time.sleep(float(randomized_delays[item.order]))
        return CandidateExecutionOutcome.success(item, predictor=item.candidate_id)

    serial = reduce_candidate_outcomes(
        candidates, tuple(complete(item) for item in candidates),
    )
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(complete, item) for item in candidates]
        randomized = [future.result() for future in as_completed(futures)]
    parallel = reduce_candidate_outcomes(candidates, randomized)

    assert [item.candidate_id for item in parallel] == [item.candidate_id for item in serial]
    assert [item.predictor for item in parallel] == [item.predictor for item in serial]
    scores = {
        item.candidate_id: np.linspace(0.01 * item.order, 0.2 + 0.01 * item.order, 20)
        for item in candidates
    }
    serial_selection = paired_one_se(
        scores, [item.candidate_id for item in serial], replicates=100,
    )
    parallel_selection = paired_one_se(
        scores, [item.candidate_id for item in parallel], replicates=100,
    )
    assert parallel_selection["observed_best"] == serial_selection["observed_best"]
    assert parallel_selection["acceptance_set"] == serial_selection["acceptance_set"]
    assert parallel_selection["indices_sha256"] == serial_selection["indices_sha256"]
