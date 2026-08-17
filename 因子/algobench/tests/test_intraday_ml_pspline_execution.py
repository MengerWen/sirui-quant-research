from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.gam import fit_pspline_gam
from algobench.ml.model_adapters import PredictiveCandidate
from algobench.ml.pspline_execution import (
    APPROVED_PSPLINE_TOLERANCES, approved_pspline_close,
    execute_pspline_candidates, pspline_resource_metadata,
)


def candidate(
    candidate_id: str,
    order: int,
    half_life: int,
    knots: int,
    smoothness_lambda: float,
) -> PredictiveCandidate:
    return PredictiveCandidate(
        candidate_id, "pspline_gam", f"spline_k{knots}", half_life,
        {"interior_knots": knots, "smoothness_lambda": smoothness_lambda},
        None, order,
    )


def test_pspline_reuses_one_bounded_design_per_context_knots_and_keeps_chunking() -> None:
    rng = np.random.default_rng(20260813)
    x = rng.normal(size=(600, 4))
    y = np.sin(x[:, 0]) + 0.2 * x[:, 1] ** 2 + rng.normal(scale=0.05, size=x.shape[0])
    prediction_x = rng.normal(size=(37, 4))
    weights = {
        120: np.linspace(0.5, 1.5, x.shape[0]),
        60: np.linspace(1.5, 0.5, x.shape[0]),
    }
    candidates = (
        candidate("k4_h120_l100", 0, 120, 4, 100.0),
        candidate("k4_h120_l01", 1, 120, 4, 0.1),
        candidate("k4_h60_l100", 2, 60, 4, 100.0),
        candidate("k6_h120_l100", 3, 120, 6, 100.0),
    )

    result = execute_pspline_candidates(
        "outer_1:inner_1", candidates, x, y, weights, gram_row_block_size=128,
    )

    assert result.reuse_counts == {
        "design_builds": 2,
        "sufficient_statistic_builds": 3,
        "wide_gram_builds": 3,
        "candidate_fits": 4,
        "peak_resident_designs": 1,
    }
    for outcome, item in zip(result.outcomes, candidates, strict=True):
        assert outcome.succeeded
        reference = fit_pspline_gam(
            x, y, weights[item.half_life],
            interior_knots=int(item.hyperparameters["interior_knots"]),
            smoothness_lambda=float(item.hyperparameters["smoothness_lambda"]),
            gram_row_block_size=128,
        )
        assert approved_pspline_close(
            "prediction",
            reference.predict(prediction_x),
            outcome.predictor.predict(prediction_x),
        )
        assert all(
            approved_pspline_close("coefficient", left, right)
            for left, right in zip(outcome.predictor.coefficients, reference.coefficients, strict=True)
        )


def test_approved_pspline_tolerance_is_narrow_and_family_specific() -> None:
    assert APPROVED_PSPLINE_TOLERANCES == {
        "prediction": {"atol": 1.0e-10, "rtol": 1.0e-8},
        "coefficient": {"atol": 1.0e-8, "rtol": 1.0e-7},
        "edf": {"atol": 1.0e-8, "rtol": 1.0e-8},
    }
    reference = np.array([0.0, 1.0])
    assert approved_pspline_close("prediction", reference, reference + 0.5e-10)
    assert not approved_pspline_close("prediction", reference, reference + 2.0e-10)
    with pytest.raises(ContractError, match="P-spline"):
        approved_pspline_close("raw_ridge", reference, reference)


def test_pspline_resource_metadata_bounds_memory_and_concurrency() -> None:
    one = pspline_resource_metadata(requested_concurrency=1)
    assert one["memory_bound"] is True
    assert one["resource_request"] == {
        "cpu_tokens": 1, "memory_bytes": 16 * 1024**3, "gpu_tokens": 0,
    }
    assert one["max_concurrency"] == 1
    assert one["effective_concurrency"] == 1
    assert one["max_resident_designs_per_worker"] == 1
    with pytest.raises(ContractError, match="concurrency"):
        pspline_resource_metadata(requested_concurrency=2)


def test_pspline_failure_does_not_discard_other_candidates(monkeypatch) -> None:
    import algobench.ml.pspline_execution as execution

    rng = np.random.default_rng(31)
    x = rng.normal(size=(200, 3))
    y = rng.normal(size=200)
    weight = np.ones(200)
    candidates = (
        candidate("ok", 0, 120, 4, 100.0),
        candidate("fail", 1, 120, 4, 0.1),
    )
    original = execution.fit_pspline_gam_backfit

    def fail_one(*args, **kwargs):
        if kwargs["smoothness_lambda"] == 0.1:
            raise ContractError("frozen P-spline failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(execution, "fit_pspline_gam_backfit", fail_one)
    result = execute_pspline_candidates(
        "outer_1:inner_2", tuple(reversed(candidates)), x, y, {120: weight},
        gram_row_block_size=64,
    )
    assert [item.candidate_id for item in result.outcomes] == ["ok", "fail"]
    assert result.outcomes[0].succeeded
    assert not result.outcomes[1].succeeded
    assert result.outcomes[1].error == "frozen P-spline failure"
