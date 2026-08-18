from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import joblib

from algobench.ml.model_adapters import PredictiveCandidate
from algobench.ml.predictive_execution_v2 import (
    TASK_PHASES, _batched_ae_predictions, _candidate_local_rankic_columns,
    _execution_devices,
    _dump_outer_refit_models, _fit_dates, _fit_shared_ae_candidates,
    _phase_record, _ranking, _signature,
)
from algobench.ml.predictive_tasks_v2 import build_fine_predictive_task_graph_v2


def _dates(count: int = 292) -> list[str]:
    start = date(2025, 1, 2)
    return [(start + timedelta(days=index)).isoformat() for index in range(count)]


def _folds() -> dict[str, object]:
    values = _dates()
    return {
        "outer_folds": [{
            "fold_id": "outer_01", "train_dates": values[:180],
            "validation_dates": values[180:200],
        }],
        "inner_folds": [{
            "fold_id": f"inner_{index + 1:02d}", "outer_fold_id": "outer_01",
            "train_dates": values[:120 + index * 20],
            "validation_dates": values[120 + index * 20:140 + index * 20],
        } for index in range(3)],
    }


def _boosting_candidates() -> tuple[PredictiveCandidate, ...]:
    rows = []
    order = 0
    for base in ("X01", "X02"):
        for checkpoint in (200, 500, 1000):
            for half_life in (120, 20):
                rows.append(PredictiveCandidate(
                    f"{base}-{checkpoint}-{half_life}", "xgboost", base,
                    half_life, {"max_depth": 9}, checkpoint, order,
                ))
                order += 1
    return tuple(rows)


def test_fine_executor_fits_one_ae_and_two_statistics_for_all_shared_heads(
    monkeypatch,
) -> None:
    import numpy as np
    import pytest

    torch = pytest.importorskip("torch")
    import algobench.ml.predictive_execution_v2 as execution

    class FakeAutoencoder(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.encoder = torch.nn.Linear(127, 5, bias=False)
            torch.nn.init.constant_(self.encoder.weight, 0.01)

    fit_calls = 0
    statistics_calls = 0

    def fake_fit(*args, **kwargs):
        nonlocal fit_calls
        fit_calls += 1
        assert args[0].dtype == np.float32
        return FakeAutoencoder().to(kwargs["device"]), {"selected_epoch": 1}

    original_statistics = execution.prepare_weighted_sufficient_statistics

    def counted_statistics(*args, **kwargs):
        nonlocal statistics_calls
        statistics_calls += 1
        return original_statistics(*args, **kwargs)

    monkeypatch.setattr(execution, "fit_autoencoder", fake_fit)
    monkeypatch.setattr(
        execution, "prepare_weighted_sufficient_statistics", counted_statistics,
    )
    candidates = tuple(
        PredictiveCandidate(
            f"{family}-{value}", family, f"{family}-{value}", 120,
            {"dimension": 5, "normalized_lambda": value}, None, order,
        )
        for order, (family, value) in enumerate((
            ("ae_ridge", 1.0), ("ae_ridge", 0.1),
            ("raw_plus_ae_ridge", 1.0),
            ("raw_plus_ae_ridge", 0.1),
        ))
    )
    rng = np.random.default_rng(20260818)
    x = rng.normal(size=(48, 127))
    y = rng.normal(size=48)
    weight = np.linspace(0.5, 1.5, 48)
    predictors, diagnostics, solve_seconds, statistics_seconds = (
        _fit_shared_ae_candidates(
            candidates, {120: (x, y, weight, np.arange(48))},
            seed=20260804, fit_context_id="outer_01:inner_01", device="cpu",
        )
    )

    assert fit_calls == 1
    assert statistics_calls == 2
    assert set(predictors) == {item.candidate_id for item in candidates}
    assert len({id(item.autoencoder) for item in predictors.values()}) == 1
    assert len(diagnostics) == len(candidates)
    assert solve_seconds >= 0.0
    assert statistics_seconds >= 0.0

    from types import SimpleNamespace

    day = SimpleNamespace(
        features=x[:13], prediction_mask=np.ones(13, dtype=bool),
    )
    batched = _batched_ae_predictions(
        candidates, predictors, {"2025-01-02": day}, ("2025-01-02",),
    )
    for candidate in candidates:
        expected = predictors[candidate.candidate_id].predict(x[:13])
        np.testing.assert_allclose(
            batched[(candidate.candidate_id, "2025-01-02")],
            expected, rtol=1e-14, atol=1e-14,
        )


def test_fine_graph_has_context_inner_h_configuration_fit_units_and_reducers() -> None:
    graph = build_fine_predictive_task_graph_v2(
        stage="nonlinear", dataset_manifest={"development_dates": _dates()},
        fold_manifest=_folds(), candidates=_boosting_candidates(),
        input_hashes={"dataset": "a" * 64}, producer_revision="b" * 40,
        base_config_path="candidate_table.yaml",
    )
    phases = [str(task.selection_context["phase"]) for task in graph.tasks]
    broad = [
        task for task in graph.tasks
        if task.selection_context["phase"] == "inner_broad_fit"
    ]
    assert broad
    assert all(task.inner_fold is not None and task.H in {20, 120} for task in broad)
    assert all(task.candidate != "family_cohort" for task in graph.tasks)
    assert "broad_selection_reducer" in phases
    assert "promoted_seed_fit" in phases
    assert "final_selection_reducer" in phases
    assert "outer_refit" in phases
    assert "outer_oof_reducer" in phases
    assert graph.total_estimated_cost > 0
    assert graph.topological()
    assert all(
        task.selection_context["context_fold"] == "shared_exact_inner_fold"
        and "exact_fold_dates" in task.selection_context
        for task in broad
    )
    promotion = [
        task for task in graph.tasks
        if task.selection_context["phase"] == "promoted_seed_fit"
    ]
    assert promotion
    assert all(
        task.selection_context["promotion_artifact_dependencies"]
        for task in promotion
    )
    assert all(
        set(task.selection_context["promotion_artifact_dependencies"])
        <= set(task.dependencies)
        for task in promotion
    )


def test_exact_duplicate_inner_dates_share_one_broad_fit_shard() -> None:
    folds = _folds()
    folds["outer_folds"].append({
        **folds["outer_folds"][0], "fold_id": "outer_02",
    })
    folds["inner_folds"].extend([
        {**item, "fold_id": f"duplicate_{index}", "outer_fold_id": "outer_02"}
        for index, item in enumerate(tuple(folds["inner_folds"]), start=1)
    ])
    graph = build_fine_predictive_task_graph_v2(
        stage="nonlinear", dataset_manifest={"development_dates": _dates()},
        fold_manifest=folds, candidates=_boosting_candidates(),
        input_hashes={"dataset": "a" * 64}, producer_revision="b" * 40,
        base_config_path="candidate_table.yaml",
    )
    broad_reducers = [
        task for task in graph.tasks
        if task.selection_context["phase"] == "broad_selection_reducer"
        and task.selection_context["context_fold"] in {"outer_01", "outer_02"}
    ]
    dependency_use = Counter(
        dependency for reducer in broad_reducers for dependency in reducer.dependencies
    )
    assert max(dependency_use.values()) == 2
    final_reducers = [
        task for task in graph.tasks
        if task.selection_context["phase"] == "final_selection_reducer"
        and task.selection_context["context_fold"] in {"outer_01", "outer_02"}
    ]
    promoted_use = Counter(
        dependency
        for reducer in final_reducers
        for dependency in reducer.dependencies[1:]
    )
    assert promoted_use and max(promoted_use.values()) == 2
    promotion_specs = {
        task.task_id: task for task in graph.tasks
        if task.selection_context["phase"] == "promoted_seed_fit"
    }
    shared_ids = [
        task_id for task_id, use_count in promoted_use.items()
        if use_count == 2
    ]
    assert shared_ids
    assert all(
        len(promotion_specs[task_id].selection_context[
            "promotion_artifact_dependencies"
        ]) == 2
        for task_id in shared_ids
    )


def test_boosting_coarse_screen_is_a_global_parent_of_full_grid_tasks() -> None:
    graph = build_fine_predictive_task_graph_v2(
        stage="nonlinear", dataset_manifest={"development_dates": _dates()},
        fold_manifest=_folds(), candidates=_boosting_candidates(),
        input_hashes={"dataset": "a" * 64}, producer_revision="b" * 40,
        base_config_path="candidate_table.yaml",
    )
    reducers = [
        task for task in graph.tasks
        if task.selection_context["phase"] == "coarse_screen_reducer"
    ]
    assert len(reducers) == 1
    reducer = reducers[0]
    coarse = [
        task for task in graph.tasks
        if task.selection_context["phase"] == "coarse_screen_fit"
    ]
    assert coarse and all(task.H == 120 for task in coarse)
    assert set(reducer.dependencies) == {task.task_id for task in coarse}
    broad = [
        task for task in graph.tasks
        if task.selection_context["phase"] == "inner_broad_fit"
    ]
    assert broad and all(reducer.task_id in task.dependencies for task in broad)
    assert all(task.selection_context["execute_if_coarse_promoted"] for task in broad)
    assert len(coarse) == 1
    assert len(tuple(coarse[0].selection_context["candidate_ids"])) == 6


def test_autoencoder_heads_share_each_fold_h_dimension_seed_fit_unit() -> None:
    candidates = []
    order = 0
    for family, prefix in (("ae_ridge", "AE"), ("raw_plus_ae_ridge", "RAE")):
        for normalized_lambda in (10_000.0, 1.0):
            candidates.append(PredictiveCandidate(
                f"{prefix}-{normalized_lambda}", family, f"{prefix}04", 20,
                {"dimension": 40, "normalized_lambda": normalized_lambda},
                None, order,
            ))
            order += 1
    graph = build_fine_predictive_task_graph_v2(
        stage="autoencoder", dataset_manifest={"development_dates": _dates()},
        fold_manifest=_folds(), candidates=tuple(candidates),
        input_hashes={"dataset": "a" * 64}, producer_revision="b" * 40,
        base_config_path="candidate_table.yaml",
    )
    broad = [
        task for task in graph.tasks
        if task.selection_context["phase"] == "inner_broad_fit"
    ]
    assert broad
    assert all(task.family == "ae_ridge" for task in broad)
    assert all(
        tuple(task.selection_context["shared_head_families"])
        == ("ae_ridge", "raw_plus_ae_ridge")
        for task in broad
    )
    assert all(len(tuple(task.selection_context["candidate_ids"])) == 4 for task in broad)


def test_fine_executor_uses_checkpoint_signature_and_frozen_order_ties() -> None:
    candidates = _boosting_candidates()
    assert _signature(candidates[0]) == "X01|200"
    order = (candidates[0].candidate_id, candidates[1].candidate_id)
    assert _ranking({order[0]: [0.1, 0.2], order[1]: [0.1, 0.2]}, order) == list(order)


def test_batched_rankic_keeps_invalid_scores_as_candidate_local_failures() -> None:
    import numpy as np

    returns = np.linspace(-2.0, 2.0, 1000)
    scores = np.column_stack((
        returns[::-1],
        np.ones(1000, dtype=np.float64),
        np.r_[returns[:-1], np.nan],
    ))

    values = _candidate_local_rankic_columns(scores, returns)

    assert values[0] == -1.0
    assert np.isnan(values[1])
    assert np.isnan(values[2])


def test_fine_executor_passes_frozen_cuda_backend_to_boosters(monkeypatch) -> None:
    monkeypatch.setattr(
        "algobench.ml.predictive_execution_v2.family_backend",
        lambda family: "cuda" if family == "xgboost" else "cpu",
    )
    assert _execution_devices(_boosting_candidates()) == ("cpu", "cuda")


def test_fine_executor_preserves_frozen_native_cpu_backend(monkeypatch) -> None:
    monkeypatch.setattr(
        "algobench.ml.predictive_execution_v2.family_backend",
        lambda _family: "native_cpu",
    )
    assert _execution_devices(_boosting_candidates()) == ("cpu", "native_cpu")


def test_fine_executor_emits_the_seven_frozen_phase_timings() -> None:
    phases = _phase_record({"solve": 1.25, "predict": 0.5})
    assert tuple(phases) == TASK_PHASES
    assert phases["solve"] == 1.25
    assert phases["predict"] == 0.5
    assert all(value == 0.0 for key, value in phases.items() if key not in {"solve", "predict"})


def test_outer_refit_model_bundle_creates_task_shard_directory(tmp_path: Path) -> None:
    task_root = tmp_path / "nested" / "outer_refit_task"
    predictors = {"candidate": {"coefficient": [1.0, -2.0]}}

    model_path = _dump_outer_refit_models(task_root, predictors)

    assert model_path == task_root / "OUTER_REFIT_MODELS.joblib"
    assert model_path.is_file()
    assert joblib.load(model_path) == predictors


def test_outer_refit_exact_dates_keep_outer_context_as_score_key() -> None:
    folds = _folds()
    manifest = {"development_dates": _dates()}
    graph = build_fine_predictive_task_graph_v2(
        stage="nonlinear", dataset_manifest=manifest,
        fold_manifest=folds, candidates=_boosting_candidates(),
        input_hashes={"dataset": "a" * 64}, producer_revision="b" * 40,
        base_config_path="candidate_table.yaml",
    )
    outer_refit = next(
        task for task in graph.tasks
        if task.selection_context["phase"] == "outer_refit"
    )

    train_dates, validation_dates, score_fold_id = _fit_dates(
        outer_refit, manifest, folds,
    )

    assert train_dates == tuple(folds["outer_folds"][0]["train_dates"])
    assert validation_dates == tuple(folds["outer_folds"][0]["validation_dates"])
    assert score_fold_id == outer_refit.outer_fold == "outer_01"
