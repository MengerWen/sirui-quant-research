from __future__ import annotations

import numpy as np
import pytest

from algobench.ml.autoencoders import conditional_ae_architecture, conditional_ae_artifact
from algobench.ml.contracts import ContractError
from algobench.ml.ipca import fit_ipca
from algobench.ml.structural import fit_structural_ica, representation_artifact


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


def test_conditional_ae_is_reconstruction_only() -> None:
    spec = conditional_ae_architecture(3)
    assert spec["role"] == "historical_structure_reconstruction" and spec["prediction_eligible"] is False
    artifact = conditional_ae_artifact(beta=np.zeros((2, 3)), factors=np.zeros((2, 3)), reconstruction=np.zeros(2))
    assert "predictions" not in artifact and "portfolio" not in artifact
    with pytest.raises(ContractError):
        conditional_ae_architecture(4)


@pytest.mark.parametrize("representation", ["ica", "ipca", "conditional_autoencoder"])
def test_diagnosis_families_cannot_create_prediction_manifest(representation: str) -> None:
    role = "structural_diagnosis" if representation == "ica" else "historical_structure_reconstruction"
    with pytest.raises(ContractError, match="prediction"):
        representation_artifact(role, representation=representation, payload={"prediction_manifest": {}})
