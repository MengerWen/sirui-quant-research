from __future__ import annotations

import hashlib

import numpy as np

from algobench.ml.contracts import logical_hash
from algobench.ml.model_adapters import PredictiveCandidate


def _array_hash(values: np.ndarray) -> str:
    array = np.ascontiguousarray(values)
    digest = hashlib.sha256()
    digest.update(array.dtype.str.encode("ascii"))
    digest.update(str(array.shape).encode("ascii"))
    digest.update(array.view(np.uint8))
    return digest.hexdigest()


def test_pca_representation_cache_is_bitwise_equivalent_and_decomposes_once(monkeypatch) -> None:
    import algobench.ml.representations as representations
    from algobench.ml.model_adapters import fit_predictive_candidate

    rng = np.random.default_rng(20260812)
    x = rng.standard_normal((180, 127))
    y = rng.standard_normal(180)
    weight = np.linspace(0.75, 1.25, 180)
    prediction_x = rng.standard_normal((29, 127))
    candidates = tuple(
        PredictiveCandidate(
            candidate_id=f"pcr_k{dimension}_l{normalized_lambda}",
            family="pcr_ridge",
            base_id=f"pcr_k{dimension}",
            half_life=120,
            hyperparameters={
                "dimension": dimension,
                "normalized_lambda": normalized_lambda,
            },
            checkpoint=None,
            order=order,
        )
        for order, (dimension, normalized_lambda) in enumerate((
            (5, 0.01), (5, 1.0), (40, 0.01), (40, 1.0),
        ))
    )
    candidate_hash = logical_hash([
        {
            "candidate_id": candidate.candidate_id,
            "family": candidate.family,
            "half_life": candidate.half_life,
            "hyperparameters": dict(candidate.hyperparameters),
        }
        for candidate in candidates
    ])
    original_pca = representations.weighted_pca
    decomposition_calls = 0

    def counted_pca(*args, **kwargs):
        nonlocal decomposition_calls
        decomposition_calls += 1
        return original_pca(*args, **kwargs)

    monkeypatch.setattr(representations, "weighted_pca", counted_pca)
    references = [
        fit_predictive_candidate(
            candidate, x, y, weight, row_dates=(), seed=20260804,
            frozen_base_row={},
        )
        for candidate in candidates
    ]
    assert decomposition_calls == len(candidates)
    decomposition_calls = 0
    cache = {}
    optimized = [
        fit_predictive_candidate(
            candidate, x, y, weight, row_dates=(), seed=20260804,
            frozen_base_row={}, fit_context_id="outer_1:inner_1",
            pca_representation_cache=cache,
        )
        for candidate in candidates
    ]
    assert decomposition_calls == 1
    assert tuple(cache) == (("outer_1:inner_1", 120),)
    assert len({id(fit.pca) for fit in optimized}) == 1
    assert candidate_hash == logical_hash([
        {
            "candidate_id": candidate.candidate_id,
            "family": candidate.family,
            "half_life": candidate.half_life,
            "hyperparameters": dict(candidate.hyperparameters),
        }
        for candidate in candidates
    ])
    for reference, reused in zip(references, optimized, strict=True):
        assert np.array_equal(reused.pca.mean, reference.pca.mean)
        assert np.array_equal(reused.pca.eigenvalues, reference.pca.eigenvalues)
        assert np.array_equal(reused.pca.components, reference.pca.components)
        assert np.array_equal(reused.ridge.coefficient, reference.ridge.coefficient)
        assert reused.ridge.intercept == reference.ridge.intercept
        reference_prediction = reference.predict(prediction_x)
        reused_prediction = reused.predict(prediction_x)
        assert np.array_equal(reused_prediction, reference_prediction)
        assert _array_hash(reused_prediction) == _array_hash(reference_prediction)
