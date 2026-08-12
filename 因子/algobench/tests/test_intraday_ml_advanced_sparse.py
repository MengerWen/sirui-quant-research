from __future__ import annotations

import inspect

import numpy as np
import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.linear_models import (
    fit_adaptive_lasso, fit_sparse_group_lasso, prepare_adaptive_lasso,
    prepare_sparse_group_lasso, spike_and_slab_status,
    weighted_sparse_group_lambda_max,
)


def test_advanced_sparse_precomputes_are_bitwise_equivalent() -> None:
    x, y, weight, groups = data()
    adaptive_precomputed = prepare_adaptive_lasso(
        x, y, weight, gamma=1.0,
    )
    adaptive_reference, _ = fit_adaptive_lasso(
        x, y, weight, gamma=1.0, lambda_max_fraction=0.03,
    )
    adaptive_reused, _ = fit_adaptive_lasso(
        x, y, weight, gamma=1.0, lambda_max_fraction=0.03,
        precomputed=adaptive_precomputed,
    )
    assert np.array_equal(adaptive_reused.coefficient, adaptive_reference.coefficient)
    assert adaptive_reused.intercept == adaptive_reference.intercept
    sparse_precomputed = prepare_sparse_group_lasso(
        x, y, weight, groups=groups, l1_mix=0.5,
    )
    sparse_reference = fit_sparse_group_lasso(
        x, y, weight, groups=groups, lambda_max_fraction=0.3, l1_mix=0.5,
    )
    sparse_reused = fit_sparse_group_lasso(
        x, y, weight, groups=groups, lambda_max_fraction=0.3, l1_mix=0.5,
        precomputed=sparse_precomputed,
    )
    assert np.array_equal(sparse_reused.coefficient, sparse_reference.coefficient)
    assert sparse_reused.intercept == sparse_reference.intercept
    assert sparse_reused.lambda_max == sparse_reference.lambda_max
    assert sparse_reused.objective == sparse_reference.objective
    assert sparse_reused.kkt_residual == sparse_reference.kkt_residual


def data() -> tuple[np.ndarray, np.ndarray, np.ndarray, list[list[int]]]:
    rng = np.random.default_rng(13)
    x = rng.normal(size=(500, 10))
    y = x[:, 0] - 0.7 * x[:, 4] + rng.normal(scale=0.1, size=500)
    weight = np.linspace(0.5, 1.5, 500)
    groups = [[0, 1], [2, 3], [4, 5], [6, 7], [8, 9]]
    return x, y, weight, groups


def test_adaptive_lasso_uses_fixed_preliminary_ridge_and_no_validation_label() -> None:
    x, y, weight, _ = data()
    fit, telemetry = fit_adaptive_lasso(x, y, weight, gamma=1.0, lambda_max_fraction=0.03)
    assert telemetry["preliminary_ridge_lambda"] == 1.0
    assert telemetry["penalty_weight_max"] >= telemetry["penalty_weight_min"] > 0
    assert np.corrcoef(fit.predict(x), y)[0, 1] > 0.9
    assert not any("validation" in key for key in inspect.signature(fit_adaptive_lasso).parameters)


def test_sparse_group_fista_converges_and_respects_five_groups() -> None:
    x, y, weight, groups = data()
    fit = fit_sparse_group_lasso(x, y, weight, groups=groups, normalized_lambda=0.01, l1_mix=0.5)
    assert fit.converged and fit.kkt_residual <= 1e-7
    assert np.corrcoef(fit.predict(x), y)[0, 1] > 0.95
    with pytest.raises(ContractError, match="five"):
        fit_sparse_group_lasso(x, y, weight, groups=groups[:4], normalized_lambda=0.01, l1_mix=0.5)


def test_sparse_group_fraction_uses_fold_local_lambda_max() -> None:
    x, y, weight, groups = data()
    maximum = weighted_sparse_group_lambda_max(x, y, weight, groups=groups, l1_mix=0.5)
    fit = fit_sparse_group_lasso(
        x, y, weight, groups=groups, lambda_max_fraction=0.03, l1_mix=0.5,
    )
    assert fit.lambda_max == pytest.approx(maximum)
    assert fit.lambda_max_fraction == 0.03
    assert fit.normalized_lambda == pytest.approx(maximum * 0.03)
    with pytest.raises(ContractError, match="exactly one"):
        fit_sparse_group_lasso(
            x, y, weight, groups=groups, normalized_lambda=0.01,
            lambda_max_fraction=0.03, l1_mix=0.5,
        )


@pytest.mark.parametrize("mix", [0.1, 0.5, 0.9])
def test_sparse_group_frozen_mix_and_sqrt_group_penalty(mix: float) -> None:
    x, y, weight, groups = data()
    fit = fit_sparse_group_lasso(x, y, weight, groups=groups, normalized_lambda=0.03, l1_mix=mix)
    assert fit.l1_mix == mix and np.isfinite(fit.objective)


def test_spike_and_slab_is_explicitly_deferred_not_substituted() -> None:
    status = spike_and_slab_status()
    assert status == {"model_id": "spike_and_slab", "status": "deferred", "reason": "independent_methodological_subproject"}
    assert "estimator" not in status
