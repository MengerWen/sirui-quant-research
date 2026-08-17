from __future__ import annotations

import inspect
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest
from sklearn.linear_model import ElasticNet

from algobench.ml import linear_models
from algobench.ml.contracts import ContractError
from algobench.ml.contracts import load_contract_bundle
from algobench.ml.bootstrap import paired_one_se
from algobench.ml.development import render_raw_linear_candidates
from algobench.ml.linear_models import (
    ELASTIC_FRACTIONS,
    LASSO_FRACTIONS,
    elastic_complexity_key,
    fit_coordinate_descent_path,
    fit_coordinate_descent_path_candidates,
    fit_weighted_ridge,
    fit_weighted_ridge_path,
    prepare_weighted_sufficient_statistics,
    weighted_lambda_max,
)
from algobench.ml.splits import inner_walk_forward, outer_walk_forward


CONFIG_DIR = Path(__file__).parents[1] / "configs"


def fixture(seed: int = 7) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(300, 7))
    beta = np.array([1.2, -0.8, 0.0, 0.3, 0.0, 0.0, 0.1])
    weight = np.exp(np.linspace(-1, 1, x.shape[0]))
    weight /= weight.mean()
    y = 2.5 + x @ beta + rng.normal(scale=0.05, size=x.shape[0])
    return x, y, weight


def test_raw_linear_candidate_renderer_is_exact_and_deterministic() -> None:
    table = load_contract_bundle(CONFIG_DIR).candidates
    first = render_raw_linear_candidates(table, "feature-hash")
    second = render_raw_linear_candidates(table, "feature-hash")
    assert first == second
    assert len(first) == 132
    assert {item.family for item in first} == {"raw_ridge", "raw_lasso", "raw_elastic_net"}
    assert [sum(item.family == family for item in first) for family in ("raw_ridge", "raw_lasso", "raw_elastic_net")] == [36, 24, 72]


def test_weighted_ridge_matches_augmented_reference_and_unpenalized_intercept() -> None:
    x, y, weight = fixture()
    lam = 0.1
    fit = fit_weighted_ridge(x, y, weight, normalized_lambda=lam)
    design = np.column_stack([np.ones(x.shape[0]), x])
    penalty = np.diag([0.0] + [weight.sum() * lam] * x.shape[1])
    reference = np.linalg.solve(design.T @ (weight[:, None] * design) + penalty, design.T @ (weight * y))
    np.testing.assert_allclose(np.r_[fit.intercept, fit.coefficient], reference, atol=1e-10, rtol=1e-9)
    assert fit.raw_alpha == pytest.approx(weight.sum() * lam)
    assert fit.residual is not None and fit.residual <= 1e-9


def test_weighted_ridge_path_matches_independent_fits() -> None:
    x, y, weight = fixture()
    lambdas = (10.0, 1.0, 0.1)
    path = fit_weighted_ridge_path(x, y, weight, normalized_lambdas=lambdas)
    separate = [fit_weighted_ridge(x, y, weight, normalized_lambda=value) for value in lambdas]
    for observed, expected in zip(path, separate, strict=True):
        np.testing.assert_allclose(observed.coefficient, expected.coefficient, rtol=1e-9, atol=1e-10)
        assert observed.intercept == pytest.approx(expected.intercept)


def test_sufficient_statistics_coordinate_path_matches_original_design_path() -> None:
    x, y, weight = fixture()
    ratio = 0.5
    fraction = 0.03
    stats = prepare_weighted_sufficient_statistics(x, y, weight, row_block_size=47)
    observed = fit_coordinate_descent_path(
        x, y, weight, family="raw_elastic_net", fractions=(fraction,),
        l1_ratio=ratio,
    )[0]
    centered_x = x - stats.x_mean
    centered_y = y - stats.y_mean
    factor = np.sqrt(x.shape[0] * weight / weight.sum())
    reference = ElasticNet(
        alpha=observed.normalized_lambda,
        l1_ratio=ratio,
        fit_intercept=False,
        selection="cyclic",
        tol=1.0e-12,
        max_iter=2_000_000,
    ).fit(np.asfortranarray(centered_x * factor[:, None]), centered_y * factor)
    np.testing.assert_allclose(observed.coefficient, reference.coef_, rtol=2.0e-7, atol=2.0e-9)
    np.testing.assert_allclose(observed.predict(x), stats.y_mean + centered_x @ reference.coef_, rtol=2.0e-7, atol=2.0e-9)
    assert observed.dual_gap is not None and observed.dual_gap <= 1.0e-7


def test_lambda_max_is_fold_local_and_lasso_fraction_one_is_null_diagnostic() -> None:
    x, y, weight = fixture()
    lambda_max = weighted_lambda_max(x, y, weight)
    path = fit_coordinate_descent_path(x, y, weight, family="raw_lasso", fractions=LASSO_FRACTIONS)
    assert path[0].normalized_lambda == pytest.approx(lambda_max)
    assert path[0].diagnostic_only
    assert path[0].nonzero_count == 0
    assert not any(item.diagnostic_only for item in path[1:])
    shifted_y = y.copy()
    shifted_y[:100] *= -1
    assert weighted_lambda_max(x[:100], shifted_y[:100], weight[:100]) != pytest.approx(lambda_max)


@pytest.mark.parametrize("rho", [0.1, 0.5, 0.9])
def test_elastic_net_path_converges_and_complexity_does_not_order_by_ratio_first(rho: float) -> None:
    x, y, weight = fixture()
    path = fit_coordinate_descent_path(x, y, weight, family="raw_elastic_net", fractions=ELASTIC_FRACTIONS, l1_ratio=rho)
    diagnostic = fit_coordinate_descent_path_candidates(
        x, y, weight, family="raw_elastic_net", fractions=ELASTIC_FRACTIONS, l1_ratio=rho,
    )
    assert len(path) == 6
    assert all(item.converged and not item.diagnostic_only for item in path)
    assert not diagnostic.failures
    for strict, (fraction, retained) in zip(path, diagnostic.fits, strict=True):
        assert fraction == pytest.approx(strict.normalized_lambda / weighted_lambda_max(x, y, weight, l1_ratio=rho))
        assert np.array_equal(strict.coefficient, retained.coefficient)
        assert strict.intercept == retained.intercept
    key = elastic_complexity_key(path[-1], l1_ratio=rho, candidate_order=4)
    assert key[0] == path[-1].nonzero_count
    assert key[1] == -path[-1].normalized_lambda


def test_fit_api_has_no_validation_or_final_label_channel() -> None:
    signature = inspect.signature(fit_weighted_ridge)
    assert set(signature.parameters) == {"x", "y", "sample_weight", "normalized_lambda"}
    assert all("validation" not in name and "final" not in name for name in signature.parameters)


def test_coordinate_path_rejects_unfrozen_order_or_ratio() -> None:
    x, y, weight = fixture()
    with pytest.raises(ContractError, match="strong-to-weak"):
        fit_coordinate_descent_path(x, y, weight, family="raw_lasso", fractions=[0.1, 0.3])
    with pytest.raises(ContractError, match="one of"):
        fit_coordinate_descent_path(x, y, weight, family="raw_elastic_net", fractions=[0.3], l1_ratio=0.2)


def test_partial_coordinate_path_retains_converged_candidate_and_reports_only_failure(monkeypatch) -> None:
    def fake_path(x, y, *, alphas, **kwargs):
        return (
            np.asarray(alphas),
            np.column_stack((
                np.full(x.shape[1], 0.1),
                np.full(x.shape[1], 0.2),
            )),
            np.asarray((1.0e-9, 1.0e-4)),
            [linear_models.COORDINATE_MAX_TOTAL_ITERATIONS] * 2,
        )

    monkeypatch.setattr(linear_models, "enet_path", fake_path)
    x, y, weight = fixture()
    result = fit_coordinate_descent_path_candidates(
        x, y, weight, family="raw_elastic_net", fractions=(0.3, 0.1), l1_ratio=0.1,
    )
    assert [fraction for fraction, _ in result.fits] == [0.3]
    assert [failure.fraction for failure in result.failures] == [0.1]
    assert result.fits[0][1].converged
    assert result.fits[0][1].iterations == linear_models.COORDINATE_MAX_TOTAL_ITERATIONS
    with pytest.raises(ContractError, match="did not satisfy convergence"):
        fit_coordinate_descent_path(
            x, y, weight, family="raw_elastic_net", fractions=(0.3, 0.1), l1_ratio=0.1,
        )


def test_miniature_inner_select_outer_refit_oof_flow() -> None:
    rng = np.random.default_rng(19)
    dates = [date(2025, 1, 2) + timedelta(days=i) for i in range(220)]
    outer = outer_walk_forward(dates)
    folds = inner_walk_forward(outer[0].train_dates)
    rows = 8
    x_by_day = [rng.normal(size=(rows, 4)) for _ in dates]
    y_by_day = [block @ np.array([0.8, -0.3, 0.0, 0.1]) + rng.normal(scale=0.2, size=rows) for block in x_by_day]
    daily = {"ridge_strong": [], "ridge_weak": []}
    lambdas = {"ridge_strong": 10.0, "ridge_weak": 0.01}
    for fold in folds:
        train_index = [dates.index(day) for day in fold.train_dates]
        x_train = np.vstack([x_by_day[i] for i in train_index])
        y_train = np.concatenate([y_by_day[i] for i in train_index])
        for candidate, lam in lambdas.items():
            fit = fit_weighted_ridge(x_train, y_train, np.ones(y_train.size), normalized_lambda=lam)
            for day in fold.validation_dates:
                i = dates.index(day)
                daily[candidate].append(float(np.corrcoef(fit.predict(x_by_day[i]), y_by_day[i])[0, 1]))
    selected = paired_one_se(daily, ["ridge_strong", "ridge_weak"], replicates=200)["observed_best"]
    train_indices = [dates.index(day) for day in outer[0].train_dates]
    validation_indices = [dates.index(day) for day in outer[0].validation_dates]
    final = fit_weighted_ridge(np.vstack([x_by_day[i] for i in train_indices]), np.concatenate([y_by_day[i] for i in train_indices]), np.ones(rows * len(train_indices)), normalized_lambda=lambdas[selected])
    outer_oof = final.predict(np.vstack([x_by_day[i] for i in validation_indices]))
    assert outer_oof.shape == (rows * 20,)
    assert np.isfinite(outer_oof).all()
