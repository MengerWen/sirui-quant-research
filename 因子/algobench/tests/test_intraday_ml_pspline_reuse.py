from __future__ import annotations

from dataclasses import replace
import hashlib

import numpy as np
from sklearn.preprocessing import SplineTransformer

from algobench.ml.contracts import logical_hash
from algobench.ml.gam import (
    PSplineFit, build_pspline_design, fit_pspline_gam, second_difference_penalty,
)
from algobench.ml.model_adapters import PredictiveCandidate


def _old_fit_pspline_gam(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    interior_knots: int,
    smoothness_lambda: float,
) -> PSplineFit:
    features = np.asarray(x, dtype=np.float64)
    target = np.asarray(y, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    y_mean = float(np.average(target, weights=weight))
    transformers = []
    basis_means = []
    blocks = []
    penalties = []
    for column in range(features.shape[1]):
        transformer = SplineTransformer(
            n_knots=interior_knots + 2, degree=3, knots="quantile",
            extrapolation="constant", include_bias=False,
        )
        basis = transformer.fit_transform(features[:, [column]])
        basis_mean = np.average(basis, axis=0, weights=weight)
        basis -= basis_mean
        transformers.append(transformer)
        basis_means.append(basis_mean)
        blocks.append(basis)
        penalties.append(second_difference_penalty(basis.shape[1]))
    design = np.column_stack(blocks)
    penalty = np.zeros((design.shape[1], design.shape[1]))
    offset = 0
    for block_penalty in penalties:
        width = block_penalty.shape[0]
        penalty[offset:offset + width, offset:offset + width] = (
            smoothness_lambda * block_penalty
        )
        offset += width
    gram = design.T @ (weight[:, None] * design)
    system = gram + weight.sum() * penalty
    rhs = design.T @ (weight * (target - y_mean))
    coefficient = np.linalg.solve(
        system + 1e-12 * np.eye(system.shape[0]), rhs,
    )
    edf = float(np.trace(np.linalg.solve(
        system + 1e-12 * np.eye(system.shape[0]), gram,
    )))
    split = np.cumsum([block.shape[1] for block in blocks])[:-1]
    return PSplineFit(
        tuple(transformers), tuple(basis_means),
        tuple(np.split(coefficient, split)), y_mean, edf,
    )


def _array_hash(values: np.ndarray) -> str:
    array = np.ascontiguousarray(values)
    digest = hashlib.sha256()
    digest.update(array.dtype.str.encode("ascii"))
    digest.update(str(array.shape).encode("ascii"))
    digest.update(array.view(np.uint8))
    return digest.hexdigest()


def test_preallocated_cached_pspline_design_is_bitwise_equivalent() -> None:
    rng = np.random.default_rng(20260812)
    x = rng.standard_normal((320, 4))
    y = np.sin(x[:, 0]) + x[:, 1] ** 2 + rng.normal(scale=0.05, size=320)
    prediction_x = rng.standard_normal((41, 4))
    design = build_pspline_design(x, interior_knots=8)
    assert design.raw_design.shape == (320, 44)
    assert design.block_widths == (11, 11, 11, 11)
    for weight, smoothness_lambda in (
        (np.linspace(0.5, 1.5, 320), 100.0),
        (np.linspace(1.5, 0.5, 320), 0.1),
    ):
        reference = _old_fit_pspline_gam(
            x, y, weight, interior_knots=8,
            smoothness_lambda=smoothness_lambda,
        )
        reused = fit_pspline_gam(
            x, y, weight, interior_knots=8,
            smoothness_lambda=smoothness_lambda, design=design,
        )
        assert all(
            np.array_equal(left, right)
            for left, right in zip(reused.basis_means, reference.basis_means, strict=True)
        )
        assert all(
            np.array_equal(left, right)
            for left, right in zip(reused.coefficients, reference.coefficients, strict=True)
        )
        assert reused.intercept == reference.intercept
        assert reused.effective_degrees_of_freedom == reference.effective_degrees_of_freedom
        reference_prediction = reference.predict(prediction_x)
        reused_prediction = reused.predict(prediction_x)
        assert np.array_equal(reused_prediction, reference_prediction)
        assert _array_hash(reused_prediction) == _array_hash(reference_prediction)


def test_pspline_design_cache_ignores_h_and_lambda_but_not_context_or_knots(monkeypatch) -> None:
    import algobench.ml.model_adapters as adapters

    rng = np.random.default_rng(20260813)
    x = rng.standard_normal((300, 3))
    y = rng.standard_normal(300)
    prediction_x = rng.standard_normal((17, 3))
    weights = {
        120: np.linspace(0.5, 1.5, 300),
        60: np.linspace(1.5, 0.5, 300),
    }
    candidates = tuple(
        PredictiveCandidate(
            candidate_id=f"pspline_h{half_life}_l{smoothness_lambda}",
            family="pspline_gam", base_id="spline_k6",
            half_life=half_life,
            hyperparameters={
                "interior_knots": 6,
                "smoothness_lambda": smoothness_lambda,
            },
            checkpoint=None, order=order,
        )
        for order, (half_life, smoothness_lambda) in enumerate((
            (120, 100.0), (120, 0.1), (60, 100.0), (60, 0.1),
        ))
    )
    candidate_hash = logical_hash([
        {
            "candidate_id": candidate.candidate_id,
            "H": candidate.half_life,
            "hyperparameters": dict(candidate.hyperparameters),
        }
        for candidate in candidates
    ])
    original_build = adapters.build_pspline_design
    build_calls = 0

    def counted_build(*args, **kwargs):
        nonlocal build_calls
        build_calls += 1
        return original_build(*args, **kwargs)

    monkeypatch.setattr(adapters, "build_pspline_design", counted_build)
    references = [
        _old_fit_pspline_gam(
            x, y, weights[candidate.half_life], interior_knots=6,
            smoothness_lambda=float(candidate.hyperparameters["smoothness_lambda"]),
        )
        for candidate in candidates
    ]
    cache = {}
    optimized = [
        adapters.fit_predictive_candidate(
            candidate, x, y, weights[candidate.half_life], row_dates=(),
            seed=20260804, frozen_base_row={}, fit_context_id="outer_1:inner_1",
            pspline_design_cache=cache,
        )
        for candidate in candidates
    ]
    assert build_calls == 1
    assert tuple(cache) == (("outer_1:inner_1", 6),)
    assert candidate_hash == logical_hash([
        {
            "candidate_id": candidate.candidate_id,
            "H": candidate.half_life,
            "hyperparameters": dict(candidate.hyperparameters),
        }
        for candidate in candidates
    ])
    for reference, reused in zip(references, optimized, strict=True):
        assert np.array_equal(reused.predict(prediction_x), reference.predict(prediction_x))
    adapters.fit_predictive_candidate(
        candidates[0], x, y, weights[120], row_dates=(), seed=20260804,
        frozen_base_row={}, fit_context_id="outer_1:inner_2",
        pspline_design_cache=cache,
    )
    assert build_calls == 2
    assert tuple(cache) == (("outer_1:inner_2", 6),)
    knots_8 = replace(
        candidates[0], base_id="spline_k8",
        hyperparameters={"interior_knots": 8, "smoothness_lambda": 100.0},
    )
    adapters.fit_predictive_candidate(
        knots_8, x, y, weights[120], row_dates=(), seed=20260804,
        frozen_base_row={}, fit_context_id="outer_1:inner_2",
        pspline_design_cache=cache,
    )
    assert build_calls == 3
    assert tuple(cache) == (("outer_1:inner_2", 8),)
