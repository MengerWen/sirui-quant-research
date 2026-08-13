"""Frozen RandomForest candidate tasks and the family-local execution DAG.

This module only describes RF work.  It deliberately does not register tasks
with the shared scheduler or development runner; the integration revision owns
that wiring.  Every fit is a separate process-sized task so one candidate can
fail without taking a base-config group with it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .contracts import ContractError
from .execution_contracts import ResourceRequest, TaskSpec, make_task_spec
from .model_adapters import PredictiveCandidate, render_predictive_candidates
from .task_graph import TaskGraph


RF_FAMILY = "random_forest"
RF_N_ESTIMATORS = 500
RF_PRODUCTION_N_JOBS = 1
RF_BASE_CONFIG_COUNT = 18
RF_HALF_LIVES = (120, 60, 40, 20)
RF_SEEDS = (20260804, 20260817, 20260831)
RF_BROAD_SEED = RF_SEEDS[0]
RF_CANDIDATE_WORKER_LADDER = (1, 2, 4, 8, 12)
RF_TREE_N_JOBS_RESEARCH_LADDER = (1, 2, 4, 8)

RF_INNER_BROAD_FIT = "rf_inner_broad_fit"
RF_BROAD_SELECTION = "rf_broad_selection"
RF_PROMOTED_SEED_REFIT = "rf_promoted_seed_refit"
RF_FINAL_ENSEMBLE_SELECTION = "rf_final_ensemble_selection"
RF_OUTER_OOF_REFIT = "rf_outer_oof_refit"
RF_FULL_DEVELOPMENT_SELECTION = "rf_full_development_selection"

RF_FIT_STAGES = frozenset({
    RF_INNER_BROAD_FIT,
    RF_PROMOTED_SEED_REFIT,
    RF_OUTER_OOF_REFIT,
})
RF_SELECTION_STAGES = frozenset({
    RF_BROAD_SELECTION,
    RF_FINAL_ENSEMBLE_SELECTION,
    RF_FULL_DEVELOPMENT_SELECTION,
})

_RF_REQUEST = ResourceRequest(cpu_tokens=1, memory_bytes=6 * 1024**3)
_RF_MAX_CANDIDATE_CONCURRENCY = max(RF_CANDIDATE_WORKER_LADDER)
_FROZEN_FIXED_PARAMETERS = {
    "n_estimators": RF_N_ESTIMATORS,
    "criterion": "squared_error",
    "bootstrap": True,
    "max_samples": 1.0,
    "oob_score": True,
    "n_jobs": RF_PRODUCTION_N_JOBS,
}


@dataclass(frozen=True)
class RandomForestSelectionContext:
    """One nested-selection context and its immutable inner-fold inventory."""

    context_id: str
    kind: str
    inner_folds: tuple[str, ...]
    outer_fold: str | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "inner_folds", tuple(str(item) for item in self.inner_folds))
        if not self.context_id or self.kind not in {"outer_oof", "full_development"}:
            raise ContractError("RF selection context identity is invalid")
        if not self.inner_folds or len(set(self.inner_folds)) != len(self.inner_folds):
            raise ContractError("RF selection context inner folds are invalid")
        if self.kind == "outer_oof" and not self.outer_fold:
            raise ContractError("RF outer selection context needs an outer fold")
        if self.kind == "full_development" and self.outer_fold is not None:
            raise ContractError("RF full-Development context cannot have an outer fold")


def _rf_table(candidate_table: Mapping[str, Any]) -> Mapping[str, Any]:
    families = candidate_table.get("families")
    if not isinstance(families, Sequence):
        raise ContractError("RF frozen candidate table families are absent")
    matches = [item for item in families if item.get("family_slug") == RF_FAMILY]
    if len(matches) != 1:
        raise ContractError("RF frozen candidate table is missing or duplicated")
    table = matches[0]
    if table.get("status") != "eligible":
        raise ContractError("RF frozen candidate table is ineligible")
    if table.get("fixed_parameters") != _FROZEN_FIXED_PARAMETERS:
        raise ContractError("RF fixed estimator parameters differ from the research contract")
    if tuple(table.get("half_life_H", ())) != RF_HALF_LIVES:
        raise ContractError("RF half-life ordering differs from the research contract")
    base_configs = table.get("base_configs")
    if not isinstance(base_configs, Sequence) or len(base_configs) != RF_BASE_CONFIG_COUNT:
        raise ContractError("RF base-config count differs from 18")
    expected_ids = tuple(f"RF{index:02d}" for index in range(1, RF_BASE_CONFIG_COUNT + 1))
    if tuple(item.get("id") for item in base_configs) != expected_ids:
        raise ContractError("RF base-config ordering differs from the research contract")
    expected_grid = {
        (depth, leaf, features)
        for depth in (6, 10, None)
        for leaf in (0.003, 0.001)
        for features in ("sqrt", 0.3, 0.7)
    }
    observed_grid = {
        (item.get("max_depth"), item.get("min_weight_fraction_leaf"), item.get("max_features"))
        for item in base_configs
    }
    if observed_grid != expected_grid or any(
        set(item) != {"id", "max_depth", "min_weight_fraction_leaf", "max_features"}
        for item in base_configs
    ):
        raise ContractError("RF base-config grid differs from the research contract")
    return table


def frozen_random_forest_candidates(
    candidate_table: Mapping[str, Any], *, feature_hash: str,
) -> tuple[PredictiveCandidate, ...]:
    """Render and validate the exact frozen 18 x 4 RF candidate inventory."""

    _rf_table(candidate_table)
    candidates = render_predictive_candidates(
        candidate_table, (RF_FAMILY,), feature_hash=feature_hash,
    )
    if len(candidates) != RF_BASE_CONFIG_COUNT * len(RF_HALF_LIVES):
        raise ContractError("RF rendered candidate count differs from 72")
    if tuple(dict.fromkeys(item.half_life for item in candidates)) != RF_HALF_LIVES:
        raise ContractError("RF rendered half-life ordering differs")
    if len({item.candidate_id for item in candidates}) != len(candidates):
        raise ContractError("RF rendered candidate identities are not unique")
    return candidates


def random_forest_fit_signature(task: TaskSpec) -> tuple[str, str | None, int, str, int]:
    """Return the required `(context, inner_fold, H, base_config, seed)` key."""

    if task.family != RF_FAMILY or task.stage not in RF_FIT_STAGES:
        raise ContractError("task is not an RF fit task")
    if task.H is None or not task.candidate or not isinstance(task.base_config, Mapping):
        raise ContractError("RF fit task identity is incomplete")
    return (
        str(task.selection_context["context_id"]),
        task.inner_fold,
        task.H,
        str(task.base_config["id"]),
        task.seed,
    )


def estimate_random_forest_fit_cost(candidate: PredictiveCandidate, *, oob: bool) -> float:
    """A deterministic relative LPT cost, never a scientific model setting."""

    depth = candidate.hyperparameters["max_depth"]
    depth_factor = {6: 1.0, 10: 1.55, None: 2.35}[depth]
    features = candidate.hyperparameters["max_features"]
    feature_factor = {"sqrt": 0.75, 0.3: 1.0, 0.7: 1.8}[features]
    leaf_factor = {0.003: 1.0, 0.001: 1.2}[
        float(candidate.hyperparameters["min_weight_fraction_leaf"])
    ]
    return float(depth_factor * feature_factor * leaf_factor * (1.08 if oob else 1.0))


def _base_row(candidate: PredictiveCandidate) -> dict[str, Any]:
    return {"id": candidate.base_id, **dict(candidate.hyperparameters)}


def _validate_rendered_candidates(candidates: Sequence[PredictiveCandidate]) -> None:
    """Fail closed if a caller constructs a non-frozen 72-row lookalike."""

    expected_grid = {
        (depth, leaf, features)
        for depth in (6, 10, None)
        for leaf in (0.003, 0.001)
        for features in ("sqrt", 0.3, 0.7)
    }
    by_base: dict[str, list[PredictiveCandidate]] = {}
    for candidate in candidates:
        by_base.setdefault(candidate.base_id, []).append(candidate)
        if (
            candidate.family != RF_FAMILY
            or candidate.checkpoint is not None
            or set(candidate.hyperparameters)
            != {"max_depth", "min_weight_fraction_leaf", "max_features"}
        ):
            raise ContractError("RF DAG candidate schema differs from the frozen table")
    if tuple(by_base) != tuple(f"RF{index:02d}" for index in range(1, 19)):
        raise ContractError("RF DAG base-config order differs from the frozen table")
    observed_grid = {
        (
            rows[0].hyperparameters["max_depth"],
            float(rows[0].hyperparameters["min_weight_fraction_leaf"]),
            rows[0].hyperparameters["max_features"],
        )
        for rows in by_base.values()
    }
    if observed_grid != expected_grid or any(
        tuple(item.half_life for item in rows) != RF_HALF_LIVES
        or any(item.hyperparameters != rows[0].hyperparameters for item in rows)
        for rows in by_base.values()
    ):
        raise ContractError("RF DAG candidate grid differs from the frozen 18 x 4 table")


def _make_fit_task(
    *,
    order: int,
    stage: str,
    context: RandomForestSelectionContext,
    inner_fold: str | None,
    candidate: PredictiveCandidate,
    seed: int,
    dependencies: Sequence[str],
    input_hashes: Mapping[str, str],
    producer_revision: str,
    base_config_path: str,
    compute_oob_diagnostic: bool,
) -> TaskSpec:
    if seed not in RF_SEEDS:
        raise ContractError("RF task seed differs from the frozen seed inventory")
    if stage == RF_OUTER_OOF_REFIT and not compute_oob_diagnostic:
        raise ContractError("RF selected outer refit must retain OOB diagnostic")
    if stage != RF_OUTER_OOF_REFIT and compute_oob_diagnostic:
        raise ContractError("RF broad/promotion fit cannot compute unused OOB diagnostic")
    return make_task_spec(
        order=order,
        stage=stage,
        family=RF_FAMILY,
        selection_context={
            "kind": context.kind,
            "context_id": context.context_id,
            "compute_oob_diagnostic": compute_oob_diagnostic,
            "n_estimators": RF_N_ESTIMATORS,
            "n_jobs": RF_PRODUCTION_N_JOBS,
            "candidate_process_boundary": True,
        },
        outer_fold=context.outer_fold,
        inner_fold=inner_fold,
        H=candidate.half_life,
        base_config=_base_row(candidate),
        base_config_path=base_config_path,
        seed=seed,
        checkpoint_group=None,
        input_hashes=input_hashes,
        dependencies=tuple(dependencies),
        resource_request=_RF_REQUEST,
        estimated_cost=estimate_random_forest_fit_cost(
            candidate, oob=compute_oob_diagnostic,
        ),
        producer_revision=producer_revision,
        candidate=candidate.candidate_id,
        max_concurrency=_RF_MAX_CANDIDATE_CONCURRENCY,
    )


def _make_selection_task(
    *,
    order: int,
    stage: str,
    context: RandomForestSelectionContext,
    candidate: str,
    base_config: Mapping[str, Any],
    dependencies: Sequence[str],
    input_hashes: Mapping[str, str],
    producer_revision: str,
    base_config_path: str,
) -> TaskSpec:
    return make_task_spec(
        order=order,
        stage=stage,
        family=RF_FAMILY,
        selection_context={
            "kind": context.kind,
            "context_id": context.context_id,
            "deterministic_reducer": True,
            "rankic_only": True,
        },
        outer_fold=context.outer_fold,
        inner_fold=None,
        H=None,
        base_config=dict(base_config),
        base_config_path=base_config_path,
        seed=RF_BROAD_SEED,
        checkpoint_group=None,
        input_hashes=input_hashes,
        dependencies=tuple(dependencies),
        resource_request=ResourceRequest(1, 64 * 1024**2),
        estimated_cost=0.01,
        producer_revision=producer_revision,
        candidate=candidate,
        max_concurrency=1,
    )


def build_random_forest_task_graph(
    contexts: Sequence[RandomForestSelectionContext],
    candidates: Sequence[PredictiveCandidate],
    *,
    promoted_candidate_ids: Mapping[str, Sequence[str]],
    selected_candidate_ids: Mapping[str, str],
    input_hashes: Mapping[str, str],
    producer_revision: str,
    base_config_path: str,
) -> TaskGraph:
    """Build all six RF stages after deterministic promotion outcomes exist.

    Promotion and selected IDs are reducer outputs from earlier phases.  They
    are inputs to this immutable inventory so non-promoted refits never become
    runnable placeholder tasks.
    """

    contexts = tuple(contexts)
    candidates = tuple(candidates)
    if not contexts or len({item.context_id for item in contexts}) != len(contexts):
        raise ContractError("RF selection contexts are absent or duplicated")
    if sum(item.kind == "full_development" for item in contexts) != 1:
        raise ContractError("RF DAG needs exactly one full-Development selection context")
    if len(candidates) != RF_BASE_CONFIG_COUNT * len(RF_HALF_LIVES):
        raise ContractError("RF DAG candidate inventory differs from 72")
    if tuple(item.order for item in candidates) != tuple(range(len(candidates))):
        raise ContractError("RF DAG candidate order differs from the frozen order")
    _validate_rendered_candidates(candidates)
    candidate_by_id = {item.candidate_id: item for item in candidates}
    if len(candidate_by_id) != len(candidates):
        raise ContractError("RF DAG candidate identities are duplicated")
    context_ids = {item.context_id for item in contexts}
    if set(promoted_candidate_ids) != context_ids or set(selected_candidate_ids) != context_ids:
        raise ContractError("RF promotion/selection contexts are incomplete")

    tasks: list[TaskSpec] = []
    for context in contexts:
        promoted_ids = tuple(str(item) for item in promoted_candidate_ids[context.context_id])
        if not promoted_ids or len(set(promoted_ids)) != len(promoted_ids):
            raise ContractError("RF promoted candidate inventory is absent or duplicated")
        if any(item not in candidate_by_id for item in promoted_ids):
            raise ContractError("RF promoted candidate is outside the frozen inventory")
        promoted_ids = tuple(
            item.candidate_id for item in candidates if item.candidate_id in set(promoted_ids)
        )
        selected_id = str(selected_candidate_ids[context.context_id])
        if selected_id not in promoted_ids:
            raise ContractError("selected RF candidate was not promoted")

        broad_ids: list[str] = []
        for inner_fold in context.inner_folds:
            for candidate in candidates:
                task = _make_fit_task(
                    order=len(tasks), stage=RF_INNER_BROAD_FIT, context=context,
                    inner_fold=inner_fold, candidate=candidate, seed=RF_BROAD_SEED,
                    dependencies=(), input_hashes=input_hashes,
                    producer_revision=producer_revision, base_config_path=base_config_path,
                    compute_oob_diagnostic=False,
                )
                tasks.append(task)
                broad_ids.append(task.task_id)

        broad_selection = _make_selection_task(
            order=len(tasks), stage=RF_BROAD_SELECTION, context=context,
            candidate="__rf_broad_selection__",
            base_config={"candidate_order": [item.candidate_id for item in candidates]},
            dependencies=broad_ids, input_hashes=input_hashes,
            producer_revision=producer_revision, base_config_path=base_config_path,
        )
        tasks.append(broad_selection)

        promoted_refit_ids: list[str] = []
        for inner_fold in context.inner_folds:
            for candidate_id in promoted_ids:
                candidate = candidate_by_id[candidate_id]
                for seed in RF_SEEDS[1:]:
                    task = _make_fit_task(
                        order=len(tasks), stage=RF_PROMOTED_SEED_REFIT, context=context,
                        inner_fold=inner_fold, candidate=candidate, seed=seed,
                        dependencies=(broad_selection.task_id,), input_hashes=input_hashes,
                        producer_revision=producer_revision, base_config_path=base_config_path,
                        compute_oob_diagnostic=False,
                    )
                    tasks.append(task)
                    promoted_refit_ids.append(task.task_id)

        selection_stage = (
            RF_FINAL_ENSEMBLE_SELECTION
            if context.kind == "outer_oof"
            else RF_FULL_DEVELOPMENT_SELECTION
        )
        final_selection = _make_selection_task(
            order=len(tasks), stage=selection_stage, context=context,
            candidate=selected_id,
            base_config={
                "promoted_candidate_ids": list(promoted_ids),
                "selected_candidate_id": selected_id,
                "seed_order": list(RF_SEEDS),
            },
            dependencies=(broad_selection.task_id, *promoted_refit_ids),
            input_hashes=input_hashes, producer_revision=producer_revision,
            base_config_path=base_config_path,
        )
        tasks.append(final_selection)

        if context.kind == "outer_oof":
            selected = candidate_by_id[selected_id]
            for seed in RF_SEEDS:
                tasks.append(_make_fit_task(
                    order=len(tasks), stage=RF_OUTER_OOF_REFIT, context=context,
                    inner_fold=None, candidate=selected, seed=seed,
                    dependencies=(final_selection.task_id,), input_hashes=input_hashes,
                    producer_revision=producer_revision, base_config_path=base_config_path,
                    compute_oob_diagnostic=True,
                ))

    return TaskGraph(tuple(tasks))


def random_forest_task_counts(graph: TaskGraph) -> dict[str, int]:
    counts = {stage: 0 for stage in (
        RF_INNER_BROAD_FIT, RF_BROAD_SELECTION, RF_PROMOTED_SEED_REFIT,
        RF_FINAL_ENSEMBLE_SELECTION, RF_OUTER_OOF_REFIT,
        RF_FULL_DEVELOPMENT_SELECTION,
    )}
    for task in graph.tasks:
        if task.family != RF_FAMILY or task.stage not in counts:
            raise ContractError("non-RF task entered the RF DAG")
        counts[task.stage] += 1
    return counts
