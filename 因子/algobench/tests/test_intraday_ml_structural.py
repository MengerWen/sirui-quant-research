from __future__ import annotations

import inspect

import numpy as np
import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.representations import fit_pcr_ridge, fit_weighted_pls
from algobench.ml.structural import (
    align_components, equal_date_structural_weights, representation_artifact,
    weighted_correlation_clusters, weighted_pca,
)


def test_weighted_pca_matches_reference_covariance_and_full_spectrum() -> None:
    rng = np.random.default_rng(3)
    x = rng.normal(size=(400, 127)) @ np.diag(np.linspace(2.0, 0.2, 127))
    weight = np.exp(np.linspace(-1, 1, 400))
    result = weighted_pca(x, weight)
    centered = x - np.average(x, axis=0, weights=weight)
    reference = centered.T @ (weight[:, None] * centered) / weight.sum()
    expected = np.linalg.eigvalsh(reference)[::-1]
    np.testing.assert_allclose(result.eigenvalues, expected, atol=1e-10, rtol=1e-9)
    assert result.eigenvalues.shape == (127,)
    assert result.numerical_rank == 127
    assert result.effective_rank is not None


def test_equal_date_weights_ignore_daily_row_count() -> None:
    weights = equal_date_structural_weights(np.array([1, 1, 2, 2, 2, 2]))
    assert weights[:2].sum() == pytest.approx(1.0)
    assert weights[2:].sum() == pytest.approx(1.0)


def test_weighted_correlation_cluster_order_and_degenerate_variance() -> None:
    rng = np.random.default_rng(31)
    base = rng.normal(size=300)
    x = np.column_stack([base, -base + rng.normal(scale=0.01, size=300), rng.normal(size=300), np.ones(300)])
    clusters = weighted_correlation_clusters(x, np.linspace(0.5, 1.5, 300))
    assert list(clusters.values())[0] == [0, 1]
    assert sorted(sum(clusters.values(), [])) == [0, 1, 2, 3]
    assert list(clusters) == sorted(clusters)


def test_component_matching_and_sign_alignment() -> None:
    reference = np.eye(4)
    candidate = reference[:, [2, 0, 3, 1]] * np.array([-1, 1, -1, 1])
    aligned, order = align_components(reference, candidate)
    np.testing.assert_allclose(aligned, reference)
    assert sorted(order.tolist()) == [0, 1, 2, 3]


def test_pcr_is_fold_local_weighted_and_predictive() -> None:
    rng = np.random.default_rng(9)
    x = rng.normal(size=(500, 10)) * np.linspace(3.0, 0.3, 10)
    y = x[:, 0] - 0.5 * x[:, 1] + rng.normal(scale=0.1, size=500)
    weight = np.linspace(0.5, 1.5, 500)
    fit = fit_pcr_ridge(x, y, weight, dimension=5, normalized_lambda=0.01)
    assert np.corrcoef(fit.predict(x), y)[0, 1] > 0.95


def test_weighted_pls_unit_and_integer_replication_reference() -> None:
    rng = np.random.default_rng(11)
    x = rng.normal(size=(100, 6))
    y = x @ np.array([1.0, -0.5, 0.2, 0, 0, 0]) + rng.normal(scale=0.05, size=100)
    integer_weight = rng.integers(1, 4, size=100).astype(float)
    weighted = fit_weighted_pls(x, y, integer_weight, dimension=3)
    repeated_x = np.repeat(x, integer_weight.astype(int), axis=0)
    repeated_y = np.repeat(y, integer_weight.astype(int))
    replicated = fit_weighted_pls(repeated_x, repeated_y, np.ones(repeated_y.size), dimension=3)
    np.testing.assert_allclose(weighted.predict(x), replicated.predict(x), atol=1e-8, rtol=1e-7)
    assert np.corrcoef(weighted.predict(x), y)[0, 1] > 0.98


def test_pls_fit_api_cannot_receive_validation_y() -> None:
    signature = inspect.signature(fit_weighted_pls)
    assert set(signature.parameters) == {"x", "y", "sample_weight", "dimension"}
    assert not any("validation" in name for name in signature.parameters)


def test_structural_artifact_cannot_be_predictive() -> None:
    artifact = representation_artifact("structural_diagnosis", representation="pca", payload={"eigenvalues": [1.0]})
    assert artifact["role"] == "structural_diagnosis"
    with pytest.raises(ContractError, match="predictive role"):
        representation_artifact("predictive", representation="pca", payload={})
    with pytest.raises(ContractError, match="prediction"):
        representation_artifact("historical_structure_reconstruction", representation="ipca", payload={"predictions": []})
