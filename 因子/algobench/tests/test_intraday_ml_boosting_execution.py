from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import pickle
import random

import numpy as np
import pytest

from algobench.ml.boosting_execution import (
    BoostingExecutionAdapter,
    BoostingFitData,
    BoostingFoldEvaluation,
    BoostingTaskOutcome,
    compare_prediction_arrays,
    execute_boosting_task_isolated,
    materialize_boosting_prediction_hashes,
    prediction_array_sha256,
    reduce_boosting_outcomes,
    select_boosting_candidate,
)
from algobench.ml.boosting_tasks import BoostingTaskContext, build_boosting_task_graph
from algobench.ml.contracts import ContractError
from algobench.ml.execution_contracts import ExecutionContext
from algobench.ml.model_adapters import (
    AdaCheckpointPredictor, CandidateFailure, CheckpointGroupDiagnostics,
    CheckpointGroupResult, PredictiveCandidate, fit_checkpoint_group,
    fit_checkpoint_group_result, is_registered_adaboost_checkpoint_unreachable,
)
from algobench.ml.tree_models import (
    predict_lightgbm, predict_xgboost, render_lightgbm_config,
    render_xgboost_config,
)


class _Predictor:
    def __init__(self, value: float) -> None:
        self.value = value

    def predict(self, x: np.ndarray) -> np.ndarray:
        return np.full(len(x), self.value, dtype=np.float64)


class _FailingPredictor:
    def predict(self, x: np.ndarray) -> np.ndarray:
        raise RuntimeError("injected late prediction failure")


class _InplaceBooster:
    def __init__(self) -> None:
        self.calls = []

    def inplace_predict(self, values, **kwargs):
        self.calls.append((values, kwargs))
        return np.arange(len(values), dtype=np.float32)


class _LightGBMBooster:
    def __init__(self) -> None:
        self.calls = []

    def predict(self, values, **kwargs):
        self.calls.append((values, kwargs))
        return np.arange(len(values), dtype=np.float64)


def test_xgboost_prediction_uses_bitwise_gated_inplace_backend() -> None:
    model = _InplaceBooster()
    values = np.arange(12, dtype=np.float32).reshape(4, 3)
    prediction = predict_xgboost(model, values, checkpoint=500)
    assert prediction.dtype == np.float64
    assert prediction.tolist() == [0.0, 1.0, 2.0, 3.0]
    passed, kwargs = model.calls[0]
    assert passed.dtype == np.float64
    assert kwargs == {
        "iteration_range": (0, 500), "validate_features": True,
    }


def test_lightgbm_prediction_uses_frozen_eight_threads() -> None:
    model = _LightGBMBooster()
    values = np.arange(12, dtype=np.float32).reshape(4, 3)
    prediction = predict_lightgbm(model, values, checkpoint=500)
    assert prediction.tolist() == [0.0, 1.0, 2.0, 3.0]
    passed, kwargs = model.calls[0]
    assert passed.dtype == np.float64
    assert kwargs == {"num_iteration": 500, "num_threads": 8}


def _group_result(candidates, predictors, failures=()):
    checkpoints = tuple(
        int(item.checkpoint) for item in candidates if item.checkpoint is not None
    )
    reached = tuple(
        int(item.checkpoint) for item in candidates
        if item.checkpoint is not None and item.candidate_id in predictors
    )
    return CheckpointGroupResult(
        predictors, tuple(failures), CheckpointGroupDiagnostics(
            candidates[0].family, checkpoints,
            max(reached) if reached else (None if not checkpoints else 0),
            reached, tuple(item for item in checkpoints if item not in reached),
            "test_fixture",
        ),
    )


def _candidates(family: str = "adaboost") -> tuple[PredictiveCandidate, ...]:
    hp = {"base_depth": 1, "learning_rate": 0.1}
    return tuple(
        PredictiveCandidate(f"candidate_{checkpoint}", family, "AB01", 120, hp, checkpoint, order)
        for order, checkpoint in enumerate((100, 300, 600))
    )


def _graph(candidates: tuple[PredictiveCandidate, ...], *, seeds=(20260804,)):
    context = BoostingTaskContext(
        "outer_01", "inner_01", {"kind": "inner_broad"},
        {"dataset": "a" * 64},
    )
    return build_boosting_task_graph(
        (context,), candidates, seeds=seeds,
        base_config_path="/config/candidates.yaml", producer_revision="b" * 40,
    )


def _fit_data() -> BoostingFitData:
    x = np.arange(30, dtype=np.float64).reshape(10, 3)
    y = np.linspace(-1.0, 1.0, 10)
    return BoostingFitData(x, y, np.ones(10), tuple(range(10)))


def test_adapter_calls_checkpoint_group_once_and_reuses_returned_models(monkeypatch, tmp_path) -> None:
    calls = []
    shared = _Predictor(1.5)

    def fake_fit(candidates, x, y, sample_weight, **kwargs):
        calls.append((tuple(item.checkpoint for item in candidates), kwargs["seed"]))
        return _group_result(
            candidates, {item.candidate_id: shared for item in candidates},
        )

    monkeypatch.setattr("algobench.ml.boosting_execution.fit_checkpoint_group_result", fake_fit)
    graph = _graph(_candidates())
    adapter = BoostingExecutionAdapter("adaboost", lambda task, context: _fit_data())
    outcome = adapter.execute(
        graph.tasks[0], ExecutionContext(tmp_path / "out", tmp_path / "scratch"),
    )
    assert calls == [((100, 300, 600), 20260804)]
    assert outcome.status == "complete"
    assert len({id(model) for model in outcome.predictors.values()}) == 1
    assert tuple(outcome.predictors) == tuple(item.candidate_id for item in _candidates())
    assert pickle.loads(pickle.dumps(outcome)).candidate_ids == outcome.candidate_ids


class _FakeAdaModel:
    def __init__(self, reached: int) -> None:
        self.estimators_ = [object()] * reached
        self.estimator_errors_ = np.ones(600, dtype=np.float64)
        if reached:
            self.estimator_errors_[reached - 1] = 0.25

    def staged_predict(self, x: np.ndarray):
        for stage in range(1, len(self.estimators_) + 1):
            yield np.full(len(x), stage, dtype=np.float64)


@pytest.mark.parametrize(
    ("reached", "expected_reached", "expected_unreachable"),
    (
        (600, (100, 300, 600), ()),
        (100, (100,), (300, 600)),
        (350, (100, 300), (600,)),
        (99, (), (100, 300, 600)),
    ),
)
def test_adaboost_reachability_is_candidate_local_and_never_refits(
    monkeypatch, reached, expected_reached, expected_unreachable,
) -> None:
    calls = []
    model = _FakeAdaModel(reached)

    def fake_fit(*args, n_estimators, **kwargs):
        calls.append(n_estimators)
        return model

    monkeypatch.setattr("algobench.ml.model_adapters.fit_adaboost", fake_fit)
    candidates = _candidates()
    fit_data = _fit_data()
    result = fit_checkpoint_group_result(
        candidates, fit_data.x, fit_data.y, fit_data.sample_weight,
        row_dates=fit_data.row_dates, seed=20260804,
        frozen_base_row={"id": "AB01", **dict(candidates[0].hyperparameters)},
    )
    assert calls == [600]
    assert result.diagnostics.reached_stage_count == reached
    assert result.diagnostics.reached_checkpoints == expected_reached
    assert result.diagnostics.unreachable_checkpoints == expected_unreachable
    assert tuple(
        item.checkpoint for item in candidates if item.candidate_id in result.predictors
    ) == expected_reached
    assert tuple(item.checkpoint for item in result.failures) == expected_unreachable
    assert all(item.error_type == "FrozenCheckpointUnavailable" for item in result.failures)


def test_only_registered_adaboost_algorithm_terminal_states_are_nonfatal() -> None:
    allowed = CandidateFailure(
        "AB04-600", "adaboost", 600, "checkpoint_reachability",
        "FrozenCheckpointUnavailable",
        "sklearn_next_weak_learner_weighted_error_at_least_half",
        "AdaBoost fit reached 122 stages",
    )
    overflow = replace(allowed, reason="sklearn_nonfinite_sample_weight_sum")
    native_allowed = replace(
        allowed, reason="next_weak_learner_weighted_error_at_least_half",
    )
    other_family = replace(allowed, family="hist_gbrt")
    assert is_registered_adaboost_checkpoint_unreachable(allowed)
    assert is_registered_adaboost_checkpoint_unreachable(native_allowed)
    assert not is_registered_adaboost_checkpoint_unreachable(overflow)
    assert not is_registered_adaboost_checkpoint_unreachable(other_family)


def test_reachable_adaboost_prediction_is_exact_public_staged_prediction(monkeypatch) -> None:
    model = _FakeAdaModel(350)
    monkeypatch.setattr("algobench.ml.model_adapters.fit_adaboost", lambda *args, **kwargs: model)
    candidates = _candidates()
    fit_data = _fit_data()
    result = fit_checkpoint_group_result(
        candidates, fit_data.x, fit_data.y, fit_data.sample_weight,
        row_dates=fit_data.row_dates, seed=20260804,
        frozen_base_row={"id": "AB01", **dict(candidates[0].hyperparameters)},
    )
    x = fit_data.x[:4]
    staged = {
        stage: prediction.copy()
        for stage, prediction in enumerate(model.staged_predict(x), start=1)
        if stage in (100, 300)
    }
    for candidate in candidates[:2]:
        assert isinstance(result.predictors[candidate.candidate_id], AdaCheckpointPredictor)
        assert np.array_equal(
            result.predictors[candidate.candidate_id].predict(x),
            staged[int(candidate.checkpoint)],
        )
    assert candidates[2].candidate_id not in result.predictors


def test_late_prediction_failure_is_candidate_local() -> None:
    candidates = _candidates()
    failures = (CandidateFailure(
        candidates[2].candidate_id, "adaboost", 600, "checkpoint_reachability",
        "FrozenCheckpointUnavailable", "test_unreachable", "unreachable",
    ),)
    outcome = BoostingTaskOutcome(
        "task", "adaboost", tuple(item.candidate_id for item in candidates), "partial",
        {
            candidates[0].candidate_id: _Predictor(1.0),
            candidates[1].candidate_id: _FailingPredictor(),
        },
        failures,
        CheckpointGroupDiagnostics(
            "adaboost", (100, 300, 600), 350, (100, 300), (600,), "test",
        ),
    )
    result = materialize_boosting_prediction_hashes(
        outcome, np.zeros((5, 3), dtype=np.float64),
    )
    assert result.completed_candidate_ids == (candidates[0].candidate_id,)
    assert result.failed_candidate_ids == (
        candidates[1].candidate_id, candidates[2].candidate_id,
    )
    assert [item.stage for item in result.failures] == ["predict", "checkpoint_reachability"]


@pytest.mark.parametrize(
    ("family", "base_id", "checkpoints", "hyperparameters"),
    (
        ("regression_tree", "T01", (None,), {"max_depth": 2, "min_weight_fraction_leaf": 0.01}),
        ("adaboost", "AB01", (100, 300, 600), {"base_depth": 1, "learning_rate": 0.1}),
        ("hist_gbrt", "H01", (100, 300, 600, 1000), {"max_depth": 2, "max_leaf_nodes": None, "min_samples_leaf": 20, "learning_rate": 0.1, "l2_regularization": 0}),
        ("lightgbm", "L01", (200, 500, 1000), {"num_leaves": 15, "max_depth": 6, "min_data_in_leaf": 500, "feature_fraction": 1.0, "bagging_fraction": 1.0, "learning_rate": 0.05, "lambda_l1": 0, "lambda_l2": 1}),
        ("xgboost", "X01", (200, 500, 1000), {"max_depth": 3, "min_child_weight": 500, "subsample": 1.0, "colsample_bytree": 1.0, "eta": 0.05, "reg_lambda": 10}),
    ),
)
def test_every_family_adapter_executes_one_checkpoint_group_fit(
    monkeypatch, family, base_id, checkpoints, hyperparameters,
) -> None:
    candidates = tuple(
        PredictiveCandidate(
            f"{family}_{index}", family, base_id, 120, hyperparameters,
            checkpoint, index,
        )
        for index, checkpoint in enumerate(checkpoints)
    )
    graph = _graph(candidates)
    calls = []

    def fake_fit(group, *args, **kwargs):
        calls.append(tuple(item.checkpoint for item in group))
        shared = _Predictor(3.0)
        return _group_result(group, {item.candidate_id: shared for item in group})

    monkeypatch.setattr("algobench.ml.boosting_execution.fit_checkpoint_group_result", fake_fit)
    outcome = execute_boosting_task_isolated(graph.tasks[0], _fit_data())
    assert outcome.status == "complete"
    assert calls == [checkpoints]
    assert len({id(item) for item in outcome.predictors.values()}) == 1


def test_hist_gbrt_snapshots_continue_the_same_warm_fit(monkeypatch) -> None:
    from sklearn.ensemble import HistGradientBoostingRegressor

    rng = np.random.default_rng(11)
    x = rng.normal(size=(300, 4))
    y = np.sin(x[:, 0]) + x[:, 1] ** 2 + rng.normal(scale=0.1, size=len(x))
    weight = np.linspace(0.5, 1.5, len(x))
    hp = {
        "max_depth": 2, "max_leaf_nodes": None, "min_samples_leaf": 20,
        "learning_rate": 0.1, "l2_regularization": 0,
    }
    candidates = tuple(
        PredictiveCandidate(f"hist_{checkpoint}", "hist_gbrt", "H01", 120, hp, checkpoint, order)
        for order, checkpoint in enumerate((5, 10, 20))
    )
    previous_iterations = []
    original_fit = HistGradientBoostingRegressor.fit

    def counted_fit(self, *args, **kwargs):
        previous_iterations.append(int(getattr(self, "n_iter_", 0)))
        return original_fit(self, *args, **kwargs)

    monkeypatch.setattr(HistGradientBoostingRegressor, "fit", counted_fit)
    predictors = fit_checkpoint_group(
        candidates, x, y, weight, row_dates=tuple(range(len(x))), seed=9,
        frozen_base_row={"id": "H01", **hp},
    )
    assert previous_iterations == [0, 5, 10]
    assert [predictors[item.candidate_id].max_iter for item in candidates] == [5, 10, 20]
    assert len({id(predictors[item.candidate_id]) for item in candidates}) == 3
    final = predictors[candidates[-1].candidate_id]
    for item in candidates[:-1]:
        snapshot = predictors[item.candidate_id]
        assert len(snapshot._predictors) == int(item.checkpoint)
        assert all(
            left is right
            for left, right in zip(
                snapshot._predictors,
                final._predictors[:int(item.checkpoint)],
                strict=True,
            )
        )


@pytest.mark.parametrize("family", ("lightgbm", "xgboost"))
def test_library_boosters_fit_only_the_maximum_checkpoint(monkeypatch, family) -> None:
    hp = {"marker": family}
    candidates = tuple(
        PredictiveCandidate(f"{family}_{checkpoint}", family, "B01", 120, hp, checkpoint, order)
        for order, checkpoint in enumerate((200, 500, 1000))
    )
    calls = []
    class SharedModel:
        def current_iteration(self) -> int:
            return 1000

    shared_model = SharedModel()

    def fake_fit(*args, rounds, **kwargs):
        calls.append(rounds)
        return shared_model

    monkeypatch.setattr(f"algobench.ml.model_adapters.fit_{family}", fake_fit)
    fit_data = _fit_data()
    predictors = fit_checkpoint_group(
        candidates, fit_data.x, fit_data.y, fit_data.sample_weight,
        row_dates=fit_data.row_dates, seed=20260804,
        frozen_base_row={"id": "B01", "marker": family},
    )
    assert calls == [1000]
    assert all(predictors[item.candidate_id].model is shared_model for item in candidates)


def test_lightgbm_terminal_model_retains_all_checkpoint_candidates(monkeypatch) -> None:
    candidates = tuple(
        PredictiveCandidate(
            f"lightgbm_{checkpoint}", "lightgbm", "L02", 120,
            {"marker": "lightgbm"}, checkpoint, order,
        )
        for order, checkpoint in enumerate((200, 500, 1000))
    )

    class TerminalModel:
        def current_iteration(self) -> int:
            return 999

    monkeypatch.setattr(
        "algobench.ml.model_adapters.fit_lightgbm",
        lambda *args, **kwargs: TerminalModel(),
    )
    fit_data = _fit_data()
    result = fit_checkpoint_group_result(
        candidates, fit_data.x, fit_data.y, fit_data.sample_weight,
        row_dates=fit_data.row_dates, seed=20260804,
        frozen_base_row={"id": "L02", "marker": "lightgbm"},
    )
    assert set(result.predictors) == {item.candidate_id for item in candidates}
    assert result.failures == ()
    assert result.diagnostics.reached_stage_count == 999
    assert result.diagnostics.reached_checkpoints == (200, 500, 1000)
    assert result.diagnostics.termination_reason == (
        "lightgbm_terminal_no_further_positive_gain"
    )


def test_library_booster_rendering_freezes_cuda_host_threads() -> None:
    lightgbm = render_lightgbm_config({
        "id": "L01", "num_leaves": 15, "max_depth": 6,
        "min_data_in_leaf": 500, "feature_fraction": 1.0,
        "bagging_fraction": 1.0, "learning_rate": 0.05,
        "lambda_l1": 0, "lambda_l2": 1,
    }, seed=20260804)
    xgboost = render_xgboost_config({
        "id": "X01", "max_depth": 3, "min_child_weight": 500,
        "subsample": 1.0, "colsample_bytree": 1.0, "eta": 0.05,
        "reg_lambda": 10,
    }, seed=20260804, base_score=0.0, device="cuda")
    assert lightgbm["num_threads"] == 8
    assert xgboost["nthread"] == 8


def test_partial_adaboost_group_retains_reached_candidate(monkeypatch) -> None:
    candidates = _candidates()

    def partial(group, *args, **kwargs):
        failures = tuple(CandidateFailure(
            item.candidate_id, item.family, item.checkpoint,
            "checkpoint_reachability", "FrozenCheckpointUnavailable",
            "test_early_stop", "unreachable",
        ) for item in group[1:])
        return _group_result(
            group, {group[0].candidate_id: _Predictor(1.0)}, failures,
        )

    monkeypatch.setattr(
        "algobench.ml.boosting_execution.fit_checkpoint_group_result", partial,
    )
    outcome = execute_boosting_task_isolated(_graph(candidates).tasks[0], _fit_data())
    assert outcome.status == "partial"
    assert tuple(outcome.predictors) == (candidates[0].candidate_id,)
    assert tuple(item.candidate_id for item in outcome.failures) == tuple(
        item.candidate_id for item in candidates[1:]
    )


def test_failed_adaboost_group_does_not_prevent_other_boosting_families(monkeypatch) -> None:
    families = ("adaboost", "hist_gbrt", "lightgbm", "xgboost")
    checkpoints = (100, 100, 200, 200)
    hyperparameters = (
        {"base_depth": 1, "learning_rate": 0.1},
        {"max_depth": 2, "max_leaf_nodes": None, "learning_rate": 0.1},
        {"num_leaves": 15, "learning_rate": 0.05},
        {"max_depth": 3, "eta": 0.05},
    )
    candidates = tuple(
        PredictiveCandidate(
            f"{family}_candidate", family, f"B{order}", 120,
            hyperparameters[order], checkpoints[order], order,
        )
        for order, family in enumerate(families)
    )
    graph = _graph(candidates)

    def fake_fit(group, *args, **kwargs):
        if group[0].family == "adaboost":
            raise RuntimeError("injected AdaBoost fit failure")
        return _group_result(group, {group[0].candidate_id: _Predictor(2.0)})

    monkeypatch.setattr(
        "algobench.ml.boosting_execution.fit_checkpoint_group_result", fake_fit,
    )
    outcomes = [execute_boosting_task_isolated(task, _fit_data()) for task in graph.tasks]
    assert [item.family for item in outcomes] == list(families)
    assert [item.status for item in outcomes] == ["failed", "complete", "complete", "complete"]


def test_failure_is_isolated_to_one_task_and_random_completion_reduces_in_inventory_order(monkeypatch) -> None:
    first_candidates = _candidates()
    second_candidates = tuple(replace(item, base_id="AB02", candidate_id=f"other_{item.checkpoint}", order=item.order + 3) for item in first_candidates)
    graph = _graph(first_candidates + second_candidates)

    def fake_fit(candidates, *args, **kwargs):
        if candidates[0].base_id == "AB01":
            raise RuntimeError("injected group failure")
        return _group_result(
            candidates, {item.candidate_id: _Predictor(2.0) for item in candidates},
        )

    monkeypatch.setattr("algobench.ml.boosting_execution.fit_checkpoint_group_result", fake_fit)
    completion = [
        execute_boosting_task_isolated(task, _fit_data())
        for task in reversed(graph.tasks)
    ]
    reduced = reduce_boosting_outcomes(graph, completion)
    assert [item.task_id for item in reduced] == list(graph.task_ids)
    assert [item.status for item in reduced] == ["failed", "complete"]
    assert tuple(item.candidate_id for item in reduced[0].failures) == tuple(
        item.candidate_id for item in first_candidates
    )
    assert set(reduced[1].predictors) == {item.candidate_id for item in second_candidates}


def test_serial_and_randomized_reduction_have_identical_prediction_hashes(monkeypatch) -> None:
    candidates = _candidates()
    graph = _graph(candidates, seeds=(20260804, 20260817, 20260831))

    def fake_fit(group, *args, seed, **kwargs):
        return _group_result(group, {
            item.candidate_id: _Predictor(seed + int(item.checkpoint)) for item in group
        })

    monkeypatch.setattr("algobench.ml.boosting_execution.fit_checkpoint_group_result", fake_fit)
    serial = [execute_boosting_task_isolated(task, _fit_data()) for task in graph.tasks]
    shuffled = list(serial)
    random.Random(20260813).shuffle(shuffled)
    serial_order = reduce_boosting_outcomes(graph, serial)
    random_order = reduce_boosting_outcomes(graph, shuffled)
    x = np.zeros((7, 3), dtype=np.float64)
    serial_hashes = [
        prediction_array_sha256(outcome.predictors[candidate.candidate_id].predict(x))
        for outcome in serial_order for candidate in candidates
    ]
    random_hashes = [
        prediction_array_sha256(outcome.predictors[candidate.candidate_id].predict(x))
        for outcome in random_order for candidate in candidates
    ]
    assert serial_hashes == random_hashes


def test_serial_and_parallel_execution_outputs_reduce_identically(monkeypatch) -> None:
    candidates = _candidates()
    graph = _graph(candidates, seeds=(20260804, 20260817, 20260831))

    def fake_fit(group, *args, seed, **kwargs):
        return _group_result(group, {
            item.candidate_id: _Predictor(float(seed + int(item.checkpoint)))
            for item in group
        })

    monkeypatch.setattr("algobench.ml.boosting_execution.fit_checkpoint_group_result", fake_fit)
    serial = [execute_boosting_task_isolated(task, _fit_data()) for task in graph.tasks]
    with ThreadPoolExecutor(max_workers=3) as executor:
        parallel = list(executor.map(
            lambda task: execute_boosting_task_isolated(task, _fit_data()),
            reversed(graph.tasks),
        ))
    serial = reduce_boosting_outcomes(graph, serial)
    parallel = reduce_boosting_outcomes(graph, parallel)
    x = np.zeros((11, 3), dtype=np.float64)
    assert [
        prediction_array_sha256(outcome.predictors[candidate.candidate_id].predict(x))
        for outcome in serial for candidate in candidates
    ] == [
        prediction_array_sha256(outcome.predictors[candidate.candidate_id].predict(x))
        for outcome in parallel for candidate in candidates
    ]


def test_serial_parallel_candidate_failures_and_prediction_hashes_are_identical(monkeypatch) -> None:
    candidates = _candidates()
    graph = _graph(candidates, seeds=(20260804, 20260817, 20260831))

    def partial(group, *args, seed, **kwargs):
        failure = CandidateFailure(
            group[2].candidate_id, group[2].family, group[2].checkpoint,
            "checkpoint_reachability", "FrozenCheckpointUnavailable",
            "test_early_stop", "unreachable",
        )
        return _group_result(group, {
            group[0].candidate_id: _Predictor(float(seed)),
            group[1].candidate_id: _FailingPredictor(),
        }, (failure,))

    monkeypatch.setattr(
        "algobench.ml.boosting_execution.fit_checkpoint_group_result", partial,
    )
    serial = [execute_boosting_task_isolated(task, _fit_data()) for task in graph.tasks]
    with ThreadPoolExecutor(max_workers=3) as executor:
        parallel = list(executor.map(
            lambda task: execute_boosting_task_isolated(task, _fit_data()),
            reversed(graph.tasks),
        ))
    x = np.zeros((11, 3), dtype=np.float64)

    def summarize(values):
        return [
            (
                item.task_id,
                materialized.completed_candidate_ids,
                materialized.failed_candidate_ids,
                tuple((failure.error_type, failure.reason) for failure in materialized.failures),
                dict(materialized.prediction_hashes),
            )
            for item in reduce_boosting_outcomes(graph, values)
            for materialized in (materialize_boosting_prediction_hashes(item, x),)
        ]

    assert summarize(serial) == summarize(parallel)


def _evaluation(candidate: PredictiveCandidate, fold: str, seed: int, quality: float) -> BoostingFoldEvaluation:
    target = np.linspace(-3.0, 3.0, 1000)
    dates = tuple(f"{fold}_day_{index:02d}" for index in range(20))
    targets = tuple(target.copy() for _ in dates)
    rng = np.random.default_rng(
        seed + 1009 * candidate.order + sum(ord(char) for char in fold)
    )
    scores = tuple(
        quality * target + (1.0 - quality) * rng.normal(scale=3.0, size=len(target))
        for _ in dates
    )
    return BoostingFoldEvaluation(
        candidate.candidate_id, candidate.order, fold, seed,
        dates, scores, targets,
    )


def test_selection_preserves_broad_promotion_seed_ensemble_and_one_se() -> None:
    candidates = tuple(
        PredictiveCandidate(f"c{index}", "adaboost", f"AB{index:02d}", 120,
                            {"base_depth": 1, "learning_rate": 0.1}, 600, index)
        for index in range(1, 7)
    )
    qualities = {candidate.candidate_id: 1.0 - candidate.order * 0.10 for candidate in candidates}
    broad = tuple(
        _evaluation(candidate, fold, 20260804, qualities[candidate.candidate_id])
        for fold in ("inner_01", "inner_02", "inner_03")
        for candidate in candidates
    )
    # Supply promoted-seed results for every candidate; the selector must still
    # consume only the frozen top-five union two-SE promotion set.
    promotion = tuple(
        _evaluation(candidate, fold, seed, qualities[candidate.candidate_id])
        for fold in ("inner_01", "inner_02", "inner_03")
        for candidate in candidates
        for seed in (20260817, 20260831)
    )
    first = select_boosting_candidate(candidates, broad, promotion)
    randomized = list(broad + promotion)
    random.Random(7).shuffle(randomized)
    second = select_boosting_candidate(candidates, randomized)
    assert first == second
    assert first["status"] == "selected"
    assert first["selected_candidate_id"] in first["final_acceptance_set"]
    assert len(first["promoted_candidate_ids"]) == 5
    assert "c6" not in first["promoted_candidate_ids"]


def test_selection_drops_failed_group_without_changing_sibling_order() -> None:
    candidates = _candidates("hist_gbrt")
    evaluations = tuple(
        _evaluation(candidate, fold, 20260804, 1.0 - 0.1 * candidate.order)
        for fold in ("inner_01", "inner_02", "inner_03")
        for candidate in candidates[1:]
    )
    selected = select_boosting_candidate(
        candidates, evaluations, failed_candidate_ids=(candidates[0].candidate_id,),
    )
    assert selected["status"] == "selected"
    assert candidates[0].candidate_id not in selected["promoted_candidate_ids"]


def test_prediction_hash_includes_dtype_shape_and_tolerance_is_explicit() -> None:
    base = np.asarray([1.0, 2.0, 3.0], dtype=np.float64)
    same = base.copy()
    close = base + np.asarray([0.0, 0.0, 5e-13])
    assert prediction_array_sha256(base) == prediction_array_sha256(same)
    assert prediction_array_sha256(base) != prediction_array_sha256(base.astype(np.float32))
    assert compare_prediction_arrays(base, same, atol=0.0, rtol=0.0)["exact"] is True
    assert compare_prediction_arrays(base, close, atol=1e-12, rtol=0.0)["within_tolerance"] is True
    with pytest.raises(ContractError, match="shape"):
        compare_prediction_arrays(base, base[:, None], atol=0.0, rtol=0.0)
