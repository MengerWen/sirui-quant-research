from __future__ import annotations

from collections import Counter
from pathlib import Path
import random

import numpy as np
import pytest
import yaml

from algobench.ml.contracts import ContractError
from algobench.ml.random_forest_execution import (
    RandomForestTaskOutcome,
    mean_seed_predictions,
    rank_random_forest_screening,
    reduce_random_forest_outcomes,
    select_broad_candidates,
    select_final_candidate,
)
from algobench.ml.random_forest_tasks import (
    RF_BROAD_SEED,
    RF_N_ESTIMATORS,
    RF_PRODUCTION_N_JOBS,
    RF_SEEDS,
    RandomForestSelectionContext,
    build_random_forest_task_graph,
    frozen_random_forest_candidates,
)


CONFIG = Path(__file__).parents[1] / "configs" / "intraday_ml_candidate_tables_v2.yaml"


def _candidates():
    table = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    return frozen_random_forest_candidates(table, feature_hash="f" * 64)


def _graph():
    candidates = _candidates()
    contexts = (
        RandomForestSelectionContext("outer_01", "outer_oof", ("i01", "i02"), "outer_01"),
        RandomForestSelectionContext("outer_02", "outer_oof", ("i01", "i02"), "outer_02"),
        RandomForestSelectionContext(
            "full_development", "full_development", ("f01", "f02", "f03"), None,
        ),
    )
    promoted = {context.context_id: tuple(item.candidate_id for item in candidates[:6]) for context in contexts}
    selected = {context.context_id: candidates[0].candidate_id for context in contexts}
    order = tuple(item.candidate_id for item in candidates)
    daily = {
        candidate_id: [float(len(order) - index)] * 3
        for index, candidate_id in enumerate(order)
    }
    decisions = {
        context.context_id: rank_random_forest_screening(
            daily, order,
            selection_context=context.to_identity(),
            fold_inventory_hash=context.fold_inventory_hash,
            screening_contract_hash="e" * 64,
            input_hashes={"dataset": "a" * 64, "folds": "b" * 64, "candidates": "c" * 64},
        )
        for context in contexts
    }
    graph = build_random_forest_task_graph(
        contexts,
        candidates,
        screening_decisions=decisions,
        promoted_candidate_ids=promoted,
        selected_candidate_ids=selected,
        input_hashes={"dataset": "a" * 64, "folds": "b" * 64, "candidates": "c" * 64},
        screening_contract_hash="e" * 64,
        study_identity="f" * 64,
        producer_revision="d" * 40,
        base_config_path=str(CONFIG),
    )
    return graph, candidates, contexts


def test_rf_frozen_inventory_has_18_configs_four_h_and_eight_stage_task_count() -> None:
    graph, candidates, _ = _graph()
    assert len(candidates) == 18 * 4
    assert {item.base_id for item in candidates} == {f"RF{index:02d}" for index in range(1, 19)}
    assert tuple(dict.fromkeys(item.half_life for item in candidates)) == (120, 60, 40, 20)

    # Proxy: 7*72=504; exact broad: 7*18=126; promoted refits: 7*6*2=84.
    counts = Counter(task.stage for task in graph.tasks)
    assert counts == {
        "rf_proxy_screening_fit": 504,
        "rf_screening_selection": 3,
        "rf_inner_broad_fit": 126,
        "rf_broad_selection": 3,
        "rf_promoted_seed_refit": 84,
        "rf_final_ensemble_selection": 2,
        "rf_outer_oof_refit": 6,
        "rf_full_development_selection": 1,
    }
    assert graph.total_units == 729


def test_rf_seed_promotion_dependencies_and_oob_semantics_are_explicit() -> None:
    graph, candidates, contexts = _graph()
    candidate_ids = {item.candidate_id for item in candidates}
    proxy = [task for task in graph.tasks if task.stage == "rf_proxy_screening_fit"]
    broad = [task for task in graph.tasks if task.stage == "rf_inner_broad_fit"]
    promoted = [task for task in graph.tasks if task.stage == "rf_promoted_seed_refit"]
    outer = [task for task in graph.tasks if task.stage == "rf_outer_oof_refit"]

    assert {task.seed for task in proxy} == {RF_BROAD_SEED}
    assert {task.seed for task in broad} == {RF_BROAD_SEED}
    assert {task.seed for task in promoted} == set(RF_SEEDS[1:])
    assert {task.seed for task in outer} == set(RF_SEEDS)
    assert {task.candidate_id for task in proxy} == candidate_ids
    assert {task.candidate_id for task in broad} == {
        item.candidate_id for item in candidates[:18]
    }
    assert {task.candidate_id for task in promoted} == {
        item.candidate_id for item in candidates[:6]
    }
    assert all(task.dependencies and not task.selection_context["compute_oob_diagnostic"] for task in promoted)
    assert all(not task.selection_context["compute_oob_diagnostic"] for task in proxy + broad)
    assert all(task.selection_context["compute_oob_diagnostic"] for task in outer)
    assert all(task.selection_context["n_estimators"] == 100 for task in proxy)
    assert all(task.selection_context["n_estimators"] == RF_N_ESTIMATORS for task in broad + promoted + outer)
    assert all(task.selection_context["n_jobs"] == RF_PRODUCTION_N_JOBS == 1 for task in proxy + broad + promoted + outer)
    assert all(task.outer_fold in {context.outer_fold for context in contexts} for task in outer)
    assert all(
        graph.task(task.dependencies[0]).stage == "rf_broad_selection"
        for task in promoted
    )
    assert all(
        graph.task(task.dependencies[0]).stage == "rf_final_ensemble_selection"
        for task in outer
    )


def test_rf_ready_queue_has_real_lpt_cost_metadata() -> None:
    graph, _, _ = _graph()
    ready = graph.ready(())
    assert ready
    assert all(task.stage == "rf_proxy_screening_fit" for task in ready)
    assert [task.estimated_cost for task in ready] == sorted(
        (task.estimated_cost for task in ready), reverse=True,
    )
    assert len({task.estimated_cost for task in ready}) > 1


def test_rf_candidate_failure_is_isolated_and_completion_order_does_not_change_reduction() -> None:
    graph, _, _ = _graph()
    tasks = tuple(task for task in graph.tasks if task.stage == "rf_proxy_screening_fit")[:8]
    outcomes = [
        RandomForestTaskOutcome.success(task, {"rankic": task.order / 1000.0})
        for task in tasks
    ]
    outcomes[3] = RandomForestTaskOutcome.failure(tasks[3], RuntimeError("injected"))
    first = list(outcomes)
    second = list(outcomes)
    random.Random(7).shuffle(first)
    random.Random(11).shuffle(second)

    left = reduce_random_forest_outcomes(tasks, first)
    right = reduce_random_forest_outcomes(tasks, second)
    assert [item.task.task_id for item in left.successes] == [
        item.task.task_id for item in right.successes
    ]
    assert [item.task.task_id for item in left.failures] == [tasks[3].task_id]
    assert len(left.successes) == 7
    assert left.completion_order != right.completion_order


def test_rf_serial_parallel_completion_preserves_promotion_ensemble_and_selection() -> None:
    candidates = _candidates()[:8]
    order = [item.candidate_id for item in candidates]
    days = np.arange(20, dtype=np.float64)
    daily = {
        candidate_id: (days * 0.0 + (len(order) - index) / 100.0).tolist()
        for index, candidate_id in enumerate(order)
    }
    shuffled = dict(reversed(tuple(daily.items())))
    assert select_broad_candidates(daily, order) == select_broad_candidates(shuffled, order)

    predictions = {
        seed: {"2026-01-01": np.array([seed / 1e8, 2.0], dtype=np.float64)}
        for seed in reversed(RF_SEEDS)
    }
    ensemble = mean_seed_predictions(predictions)
    expected = np.mean(
        [predictions[seed]["2026-01-01"] for seed in RF_SEEDS], axis=0,
    )
    assert np.array_equal(ensemble["2026-01-01"], expected)
    assert select_final_candidate(daily, order) == select_final_candidate(shuffled, order)


def test_rf_graph_rejects_non_frozen_seed_or_non_promoted_outer_selection() -> None:
    _, candidates, contexts = _graph()
    order = tuple(item.candidate_id for item in candidates)
    decisions = {
        context.context_id: rank_random_forest_screening(
            {item.candidate_id: [float(72 - item.order)] for item in candidates},
            order,
            selection_context=context.to_identity(),
            fold_inventory_hash=context.fold_inventory_hash,
            screening_contract_hash="e" * 64,
            input_hashes={"dataset": "a" * 64},
        )
        for context in contexts
    }
    promoted = {context.context_id: (candidates[0].candidate_id,) for context in contexts}
    selected = {context.context_id: candidates[1].candidate_id for context in contexts}
    with pytest.raises(ContractError, match="selected RF candidate was not promoted"):
        build_random_forest_task_graph(
            contexts,
            candidates,
            screening_decisions=decisions,
            promoted_candidate_ids=promoted,
            selected_candidate_ids=selected,
            input_hashes={"dataset": "a" * 64}, producer_revision="d" * 40,
            screening_contract_hash="e" * 64,
            study_identity="f" * 64,
            base_config_path=str(CONFIG),
        )
