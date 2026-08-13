from __future__ import annotations

from pathlib import Path

import yaml

from algobench.ml.boosting_tasks import (
    BOOSTING_FAMILIES,
    BoostingTaskContext,
    build_boosting_task_graph,
    group_boosting_candidates,
)
from algobench.ml.model_adapters import PredictiveCandidate, render_predictive_candidates


CONFIG = Path(__file__).parents[1] / "configs" / "intraday_ml_candidate_tables_v1.yaml"


def _candidate(
    family: str, base: str, half_life: int, checkpoint: int | None, order: int,
    **hyperparameters,
) -> PredictiveCandidate:
    suffix = "single" if checkpoint is None else str(checkpoint)
    return PredictiveCandidate(
        f"{family}_{base}_{half_life}_{suffix}", family, base, half_life,
        hyperparameters, checkpoint, order,
    )


def test_checkpoint_groups_preserve_candidate_order_and_exact_identity() -> None:
    candidates = (
        _candidate("adaboost", "AB01", 120, 100, 0, base_depth=1, learning_rate=0.1),
        _candidate("adaboost", "AB01", 120, 300, 1, base_depth=1, learning_rate=0.1),
        _candidate("adaboost", "AB01", 120, 600, 2, base_depth=1, learning_rate=0.1),
        _candidate("adaboost", "AB01", 60, 100, 3, base_depth=1, learning_rate=0.1),
        _candidate("regression_tree", "T01", 120, None, 4, max_depth=2, min_weight_fraction_leaf=0.01),
    )
    groups = group_boosting_candidates(candidates)
    assert [[item.candidate_id for item in group] for group in groups] == [
        ["adaboost_AB01_120_100", "adaboost_AB01_120_300", "adaboost_AB01_120_600"],
        ["adaboost_AB01_60_100"],
        ["regression_tree_T01_120_single"],
    ]
    assert all(item.family in BOOSTING_FAMILIES for group in groups for item in group)


def test_task_graph_granularity_hashes_and_lpt_cost_are_deterministic() -> None:
    contexts = (
        BoostingTaskContext(
            "outer_01", "inner_01", {"kind": "inner_broad"},
            {"dataset": "a" * 64, "folds": "b" * 64}, estimated_rows=100,
        ),
    )
    candidates = (
        _candidate("xgboost", "X01", 120, 200, 0, max_depth=3, min_child_weight=500, subsample=1.0, colsample_bytree=1.0, eta=0.05, reg_lambda=10),
        _candidate("xgboost", "X01", 120, 500, 1, max_depth=3, min_child_weight=500, subsample=1.0, colsample_bytree=1.0, eta=0.05, reg_lambda=10),
        _candidate("xgboost", "X01", 120, 1000, 2, max_depth=3, min_child_weight=500, subsample=1.0, colsample_bytree=1.0, eta=0.05, reg_lambda=10),
        _candidate("regression_tree", "T01", 120, None, 3, max_depth=2, min_weight_fraction_leaf=0.01),
    )
    first = build_boosting_task_graph(
        contexts, candidates, seeds=(20260804,),
        base_config_path="/config/candidates.yaml", producer_revision="c" * 40,
    )
    repeated = build_boosting_task_graph(
        contexts, candidates, seeds=(20260804,),
        base_config_path="/config/candidates.yaml", producer_revision="c" * 40,
    )
    assert first.inventory_record() == repeated.inventory_record()
    assert first.total_units == 2
    xgb = next(task for task in first.tasks if task.family == "xgboost")
    tree = next(task for task in first.tasks if task.family == "regression_tree")
    assert (xgb.outer_fold, xgb.inner_fold, xgb.H, xgb.seed) == (
        "outer_01", "inner_01", 120, 20260804,
    )
    assert xgb.selection_context["checkpoint_candidate_ids"] == (
        "xgboost_X01_120_200", "xgboost_X01_120_500", "xgboost_X01_120_1000",
    )
    assert xgb.base_config["id"] == "X01"
    assert xgb.estimated_cost > tree.estimated_cost
    assert [task.task_id for task in first.ready(())] == [xgb.task_id, tree.task_id]


def test_promotion_inventory_contains_only_requested_candidates_and_seeds() -> None:
    context = BoostingTaskContext(
        "outer_02", "inner_03", {"kind": "inner_seed_promotion"},
        {"dataset": "d" * 64},
    )
    candidates = tuple(
        _candidate("lightgbm", base, 40, checkpoint, order, num_leaves=15, max_depth=6, min_data_in_leaf=500, feature_fraction=1.0, bagging_fraction=1.0, learning_rate=0.05, lambda_l1=0, lambda_l2=1)
        for order, (base, checkpoint) in enumerate((
            ("L01", 200), ("L01", 500), ("L01", 1000), ("L02", 200),
        ))
    )
    promoted = candidates[:3]
    graph = build_boosting_task_graph(
        (context,), promoted, seeds=(20260817, 20260831),
        base_config_path="/config/candidates.yaml", producer_revision="e" * 40,
    )
    assert graph.total_units == 2
    assert {task.seed for task in graph.tasks} == {20260817, 20260831}
    assert all(tuple(task.selection_context["checkpoint_candidate_ids"]) == tuple(
        item.candidate_id for item in promoted
    ) for task in graph.tasks)
    assert all("L02" not in task.candidate for task in graph.tasks)


def test_frozen_table_renders_exact_family_candidate_and_group_counts() -> None:
    table = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    candidates = render_predictive_candidates(
        table, BOOSTING_FAMILIES, feature_hash="f" * 64,
    )
    by_family = {
        family: tuple(item for item in candidates if item.family == family)
        for family in BOOSTING_FAMILIES
    }
    assert {family: len(items) for family, items in by_family.items()} == {
        "regression_tree": 48,
        "adaboost": 48,
        "hist_gbrt": 128,
        "lightgbm": 192,
        "xgboost": 192,
    }
    assert {family: len(group_boosting_candidates(items)) for family, items in by_family.items()} == {
        "regression_tree": 48,
        "adaboost": 16,
        "hist_gbrt": 32,
        "lightgbm": 64,
        "xgboost": 64,
    }
    assert {item.half_life for item in candidates} == {120, 60, 40, 20}
