from __future__ import annotations

import numpy as np
import pytest

from algobench.ml.autoencoders import (
    conditional_ae_architecture, conditional_ae_artifact,
    fit_conditional_autoencoder, prepare_conditional_ae_data,
)
from algobench.ml.contracts import ContractError
from algobench.ml.ipca import fit_ipca, prepare_ipca_statistics
from algobench.ml.structural import (
    equal_date_structural_weights, fit_structural_ica, representation_artifact,
    weighted_pca,
)


def test_ica_is_structural_and_seed_alignable() -> None:
    rng = np.random.default_rng(20)
    sources = rng.laplace(size=(240, 5))
    x = sources @ rng.normal(size=(5, 8))
    dates = np.repeat(np.arange(12), 20)
    fit = fit_structural_ica(x, dates, dimension=5, seed=20260804)
    assert fit["converged"] and fit["sources"].shape == (240, 5)
    artifact = representation_artifact("structural_diagnosis", representation="ica", payload={"components": fit["components"].tolist()})
    assert artifact["role"] == "structural_diagnosis"


def test_ipca_recovers_synthetic_historical_reconstruction_only() -> None:
    rng = np.random.default_rng(21)
    days, per_day, p, k = 16, 50, 6, 2
    z = rng.normal(size=(days * per_day, p))
    codes = np.repeat(np.arange(days), per_day)
    gamma = rng.normal(size=(p, k))
    factors = rng.normal(size=(days, k))
    intercept = rng.normal(scale=0.1, size=days)
    returns = intercept[codes] + np.sum((z @ gamma) * factors[codes], axis=1) + rng.normal(scale=0.02, size=z.shape[0])
    fit = fit_ipca(z, returns, codes, dimension=2, max_iter=100)
    assert fit.role == "historical_structure_reconstruction"
    assert np.corrcoef(fit.reconstruct(z, codes), returns)[0, 1] > 0.95
    assert all(a >= b for a, b in zip(fit.objective_history, fit.objective_history[1:]))


def test_structural_sufficient_statistics_and_whitening_are_reusable() -> None:
    rng = np.random.default_rng(20260818)
    days, rows, p = 14, 30, 7
    z = rng.laplace(size=(days * rows, 5)) @ rng.normal(size=(5, p))
    codes = np.repeat(np.arange(days), rows)
    returns = rng.normal(size=len(z))
    statistics = prepare_ipca_statistics(z, returns, codes)
    direct = fit_ipca(z, returns, codes, dimension=2, max_iter=100)
    reused = fit_ipca(
        z, returns, codes, dimension=2, max_iter=100,
        statistics=statistics,
    )
    np.testing.assert_array_equal(reused.gamma, direct.gamma)
    np.testing.assert_array_equal(reused.factors, direct.factors)
    pca = weighted_pca(z, equal_date_structural_weights(codes))
    whitened = pca.transform(z, n_components=5) / np.sqrt(
        np.maximum(pca.eigenvalues[:5], 1e-12)
    )
    ica = fit_structural_ica(
        z, codes, dimension=5, seed=20260804,
        whitened_features=whitened, return_sources=False,
    )
    assert ica["sources"] is None and np.isfinite(ica["components"]).all()


def test_conditional_ae_is_reconstruction_only() -> None:
    spec = conditional_ae_architecture(3)
    assert spec["role"] == "historical_structure_reconstruction" and spec["prediction_eligible"] is False
    artifact = conditional_ae_artifact(beta=np.zeros((2, 3)), factors=np.zeros((2, 3)), reconstruction=np.zeros(2))
    assert "predictions" not in artifact and "portfolio" not in artifact
    with pytest.raises(ContractError):
        conditional_ae_architecture(4)


def test_conditional_ae_reuses_preindexed_panel_without_numeric_change() -> None:
    rng = np.random.default_rng(20260818)
    codes = np.repeat(np.arange(10), 7)
    x = rng.normal(size=(len(codes), 127))
    returns = rng.normal(size=len(codes))
    direct = fit_conditional_autoencoder(
        x, returns, codes, latent_dimension=1, seed=20260804,
        max_epochs=2,
    )
    panel = prepare_conditional_ae_data(x, returns, codes, device="cpu")
    reused = fit_conditional_autoencoder(
        x, returns, codes, latent_dimension=1, seed=20260804,
        max_epochs=2, prepared=panel,
    )
    np.testing.assert_array_equal(reused["beta"], direct["beta"])
    np.testing.assert_array_equal(reused["factors"], direct["factors"])
    np.testing.assert_array_equal(reused["reconstruction"], direct["reconstruction"])


@pytest.mark.parametrize("representation", ["ica", "ipca", "conditional_autoencoder"])
def test_diagnosis_families_cannot_create_prediction_manifest(representation: str) -> None:
    role = "structural_diagnosis" if representation == "ica" else "historical_structure_reconstruction"
    with pytest.raises(ContractError, match="prediction"):
        representation_artifact(role, representation=representation, payload={"prediction_manifest": {}})
