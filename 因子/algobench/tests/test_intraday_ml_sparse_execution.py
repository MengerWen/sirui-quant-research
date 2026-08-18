from __future__ import annotations

import numpy as np

from algobench.ml.contracts import ContractError
from algobench.ml.linear_models import fit_adaptive_lasso, fit_sparse_group_lasso
from algobench.ml.model_adapters import PredictiveCandidate
from algobench.ml.sparse_execution import execute_sparse_candidates


def candidate(
    candidate_id: str,
    family: str,
    order: int,
    **hyperparameters: float,
) -> PredictiveCandidate:
    return PredictiveCandidate(
        candidate_id, family, candidate_id.split("__", 1)[0], 120,
        hyperparameters, None, order,
    )


def data() -> tuple[np.ndarray, np.ndarray, np.ndarray, tuple[np.ndarray, ...]]:
    rng = np.random.default_rng(20260813)
    x = rng.normal(size=(260, 10))
    y = x[:, 0] - 0.6 * x[:, 4] + rng.normal(scale=0.1, size=x.shape[0])
    weight = np.linspace(0.5, 1.5, x.shape[0])
    groups = tuple(np.asarray(item) for item in np.array_split(np.arange(10), 5))
    return x, y, weight, groups


def test_sparse_frontends_are_reused_and_outputs_remain_equivalent() -> None:
    x, y, weight, groups = data()
    candidates = (
        candidate("adaptive_g1_l03", "adaptive_lasso", 0, gamma=1.0, lambda_max_fraction=0.03),
        candidate("adaptive_g1_l01", "adaptive_lasso", 1, gamma=1.0, lambda_max_fraction=0.01),
        candidate("adaptive_g2_l03", "adaptive_lasso", 2, gamma=2.0, lambda_max_fraction=0.03),
        candidate("sgl_m5_l03", "sparse_group_lasso", 3, l1_mix=0.5, lambda_max_fraction=0.03),
        candidate("sgl_m5_l01", "sparse_group_lasso", 4, l1_mix=0.5, lambda_max_fraction=0.01),
        candidate("sgl_m9_l03", "sparse_group_lasso", 5, l1_mix=0.9, lambda_max_fraction=0.03),
    )

    result = execute_sparse_candidates(
        "outer_1:inner_1", candidates, x, y, {120: weight}, groups=groups,
        attempt_lambda_warm_start=True,
    )

    assert result.reuse_counts["adaptive_preliminary_ridges"] == 1
    assert result.reuse_counts["adaptive_prepared_designs"] == 2
    assert result.reuse_counts["sparse_group_precomputes"] == 2
    for outcome, item in zip(result.outcomes, candidates, strict=True):
        assert outcome.succeeded
        if item.family == "adaptive_lasso":
            reference, _ = fit_adaptive_lasso(
                x, y, weight, gamma=float(item.hyperparameters["gamma"]),
                lambda_max_fraction=float(item.hyperparameters["lambda_max_fraction"]),
            )
        else:
            reference = fit_sparse_group_lasso(
                x, y, weight, groups=groups,
                l1_mix=float(item.hyperparameters["l1_mix"]),
                lambda_max_fraction=float(item.hyperparameters["lambda_max_fraction"]),
            )
        # Strong-to-weak warm starts are the formal path.  They need not retain
        # signed-zero bits or the cold-start iterate history, but must preserve
        # coefficients, support, and predictions within the registered solver
        # eligibility threshold.  The real-fold gate separately verifies
        # RankIC and final-selection equivalence.
        assert np.allclose(
            outcome.predictor.coefficient, reference.coefficient,
            rtol=1e-9, atol=1e-7,
        )
        assert np.array_equal(
            np.abs(outcome.predictor.coefficient) > 1e-12,
            np.abs(reference.coefficient) > 1e-12,
        )
        prediction_difference = np.max(np.abs(
            outcome.predictor.predict(x) - reference.predict(x)
        ))
        # A coefficient-infinity bound propagates to prediction error through
        # the exact row L1 norm; do not hide amplification behind an arbitrary
        # prediction tolerance.
        assert prediction_difference <= (
            1.1e-7 * float(np.max(np.sum(np.abs(x), axis=1)))
        )
    assert set(result.warm_start_decisions) == {"adaptive_lasso", "sparse_group_lasso"}
    assert all(
        not decision.adopted or decision.result_and_failures_exact
        for decision in result.warm_start_decisions.values()
    )


def test_sparse_candidate_failure_is_isolated_and_deterministically_ordered(monkeypatch) -> None:
    import algobench.ml.sparse_execution as execution

    x, y, weight, groups = data()
    candidates = (
        candidate("adaptive_ok", "adaptive_lasso", 0, gamma=1.0, lambda_max_fraction=0.03),
        candidate("adaptive_fail", "adaptive_lasso", 1, gamma=1.0, lambda_max_fraction=0.01),
        candidate("adaptive_ok_2", "adaptive_lasso", 2, gamma=2.0, lambda_max_fraction=0.03),
    )
    original = execution.fit_adaptive_lasso

    def fail_one(*args, **kwargs):
        if kwargs["lambda_max_fraction"] == 0.01:
            raise ContractError("frozen candidate failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(execution, "fit_adaptive_lasso", fail_one)
    result = execute_sparse_candidates(
        "outer_1:inner_2", tuple(reversed(candidates)), x, y, {120: weight},
        groups=groups, attempt_lambda_warm_start=False,
    )

    assert [item.candidate_id for item in result.outcomes] == [item.candidate_id for item in candidates]
    assert [item.succeeded for item in result.outcomes] == [True, False, True]
    assert result.outcomes[1].error_type == "ContractError"
    assert result.outcomes[1].error == "frozen candidate failure"
