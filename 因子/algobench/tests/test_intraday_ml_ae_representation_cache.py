from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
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


def _candidate_hash(candidate: PredictiveCandidate) -> str:
    return logical_hash({
        "candidate_id": candidate.candidate_id,
        "family": candidate.family,
        "base_id": candidate.base_id,
        "half_life": candidate.half_life,
        "hyperparameters": dict(candidate.hyperparameters),
        "checkpoint": candidate.checkpoint,
        "order": candidate.order,
    })


def test_ae_representation_cache_is_bitwise_equivalent_and_trains_once(monkeypatch) -> None:
    import torch
    import algobench.ml.model_adapters as adapters

    torch.set_num_threads(1)
    try:
        torch.set_num_interop_threads(1)
    except RuntimeError:
        pass
    torch.use_deterministic_algorithms(True)
    rng = np.random.default_rng(20260812)
    x = rng.standard_normal((25, 127))
    y = rng.standard_normal(25)
    weight = np.linspace(0.75, 1.25, 25)
    dates = tuple(date(2025, 1, 2) + timedelta(days=index) for index in range(25))
    prediction_x = rng.standard_normal((13, 127))
    candidates = tuple(
        PredictiveCandidate(
            candidate_id=f"{family}_{normalized_lambda}",
            family=family,
            base_id="ae_k5",
            half_life=120,
            hyperparameters={"dimension": 5, "normalized_lambda": normalized_lambda},
            checkpoint=None,
            order=order,
        )
        for order, (family, normalized_lambda) in enumerate((
            ("ae_ridge", 0.01),
            ("ae_ridge", 1.0),
            ("raw_plus_ae_ridge", 0.01),
            ("raw_plus_ae_ridge", 1.0),
        ))
    )
    hashes_before = tuple(_candidate_hash(candidate) for candidate in candidates)
    original_fit = adapters.fit_autoencoder
    fit_calls = 0

    def counted_fit(*args, **kwargs):
        nonlocal fit_calls
        fit_calls += 1
        return original_fit(*args, **kwargs)

    monkeypatch.setattr(adapters, "fit_autoencoder", counted_fit)
    references = [
        adapters.fit_predictive_candidate(
            candidate, x, y, weight, row_dates=dates, seed=20260804,
            frozen_base_row={},
        )
        for candidate in candidates
    ]
    assert fit_calls == len(candidates)
    fit_calls = 0
    cache: adapters.AutoencoderRepresentationCache = {}
    optimized = [
        adapters.fit_predictive_candidate(
            candidate, x, y, weight, row_dates=dates, seed=20260804,
            frozen_base_row={}, fit_context_id="outer_1:inner_1",
            ae_representation_cache=cache,
        )
        for candidate in candidates
    ]
    assert fit_calls == 1
    assert tuple(cache) == (("outer_1:inner_1", 120, 5, 20260804),)
    assert len({id(predictor.autoencoder) for predictor in optimized}) == 1
    variants = (
        (candidates[0], "outer_1:inner_2", 20260804),
        (candidates[0], "outer_1:inner_1", 20260817),
        (replace(candidates[0], half_life=60), "outer_1:inner_1", 20260804),
        (
            replace(
                candidates[0], base_id="ae_k10",
                hyperparameters={"dimension": 10, "normalized_lambda": 0.01},
            ),
            "outer_1:inner_1",
            20260804,
        ),
    )
    for candidate, context, seed in variants:
        adapters.fit_predictive_candidate(
            candidate, x, y, weight, row_dates=dates, seed=seed,
            frozen_base_row={}, fit_context_id=context,
            ae_representation_cache=cache,
        )
    assert fit_calls == 5
    assert len(cache) == 5
    assert tuple(_candidate_hash(candidate) for candidate in candidates) == hashes_before
    for reference, reused in zip(references, optimized, strict=True):
        reference_state = reference.autoencoder.state_dict()
        reused_state = reused.autoencoder.state_dict()
        assert reference_state.keys() == reused_state.keys()
        assert all(torch.equal(reference_state[name], reused_state[name]) for name in reference_state)
        reference_prediction = reference.predict(prediction_x)
        reused_prediction = reused.predict(prediction_x)
        assert np.array_equal(reused_prediction, reference_prediction)
        assert _array_hash(reused_prediction) == _array_hash(reference_prediction)
