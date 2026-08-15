"""RandomForest family adapter and completion-order-independent reducers."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
import hashlib
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from .bootstrap import paired_one_se, promotion_set
from .contracts import ContractError, logical_hash
from .execution_contracts import ExecutionContext, TaskSpec
from .random_forest_tasks import (
    RF_BROAD_SELECTION,
    RF_CANDIDATE_WORKER_LADDER,
    RF_FAMILY,
    RF_FINAL_ENSEMBLE_SELECTION,
    RF_FIT_STAGES,
    RF_FULL_DEVELOPMENT_SELECTION,
    RF_N_ESTIMATORS,
    RF_OUTER_OOF_REFIT,
    RF_PROXY_SCREENING_FIT,
    RF_PRODUCTION_N_JOBS,
    RF_SCREENING_SELECTION,
    RF_SCREENING_ADVANCE_COUNT,
    RF_SCREENING_CANDIDATE_COUNT,
    RF_SCREENING_N_ESTIMATORS,
    RF_SEEDS,
    random_forest_fit_signature,
)
from .tree_models import fit_random_forest


def random_forest_prediction_hash(values: np.ndarray) -> str:
    """Hash a finite prediction vector with a stable little-endian encoding."""

    array = np.asarray(values, dtype="<f8")
    if array.ndim != 1 or not np.isfinite(array).all():
        raise ContractError("RF prediction hash input is not a finite vector")
    digest = hashlib.sha256()
    digest.update(np.asarray(array.shape, dtype="<i8").tobytes())
    digest.update(array.tobytes(order="C"))
    return digest.hexdigest()


def random_forest_tree_structure_hash(model: Any) -> str:
    """Hash every fitted tree array without relying on pickle serialization."""

    estimators = getattr(model, "estimators_", None)
    if not isinstance(estimators, (list, tuple)) or not estimators:
        raise ContractError("RF tree structure hash requires a fitted forest")
    digest = hashlib.sha256()
    digest.update(np.asarray([len(estimators)], dtype="<i8").tobytes())
    for estimator in estimators:
        tree = getattr(estimator, "tree_", None)
        if tree is None:
            raise ContractError("RF tree structure is absent")
        for values, dtype in (
            (tree.children_left, "<i8"),
            (tree.children_right, "<i8"),
            (tree.feature, "<i8"),
            (tree.threshold, "<f8"),
            (tree.value, "<f8"),
            (tree.n_node_samples, "<i8"),
            (tree.weighted_n_node_samples, "<f8"),
        ):
            array = np.asarray(values, dtype=dtype)
            digest.update(np.asarray(array.shape, dtype="<i8").tobytes())
            digest.update(array.tobytes(order="C"))
    return digest.hexdigest()


@dataclass(frozen=True)
class RandomForestFitInput:
    x: np.ndarray
    y: np.ndarray
    sample_weight: np.ndarray
    predict_x: np.ndarray

    def validated(self) -> "RandomForestFitInput":
        x = np.asarray(self.x, dtype=np.float64)
        y = np.asarray(self.y, dtype=np.float64)
        weight = np.asarray(self.sample_weight, dtype=np.float64)
        predict_x = np.asarray(self.predict_x, dtype=np.float64)
        if (
            x.ndim != 2
            or y.shape != (len(x),)
            or weight.shape != y.shape
            or predict_x.ndim != 2
            or predict_x.shape[1] != x.shape[1]
            or not np.isfinite(x).all()
            or not np.isfinite(y).all()
            or not np.isfinite(weight).all()
            or not np.isfinite(predict_x).all()
            or np.any(weight < 0)
            or weight.sum() <= 0
        ):
            raise ContractError("RF fit input is non-finite, unaligned, or non-positively weighted")
        return RandomForestFitInput(x, y, weight, predict_x)


@dataclass(frozen=True)
class RandomForestFitResult:
    task_id: str
    fit_signature: tuple[str, str | None, int, str, int]
    prediction: np.ndarray
    oob_prediction: np.ndarray | None


@dataclass(frozen=True)
class RandomForestSelectionInput:
    daily_rankic: Mapping[str, Sequence[float]]
    candidate_order: tuple[str, ...]


@dataclass(frozen=True)
class RandomForestTaskOutcome:
    task: TaskSpec
    succeeded: bool
    value: Any = None
    error_type: str | None = None
    error: str | None = None

    @classmethod
    def success(cls, task: TaskSpec, value: Any) -> "RandomForestTaskOutcome":
        return cls(task=task, succeeded=True, value=value)

    @classmethod
    def failure(cls, task: TaskSpec, error: BaseException) -> "RandomForestTaskOutcome":
        return cls(
            task=task, succeeded=False, error_type=type(error).__name__, error=str(error),
        )


@dataclass(frozen=True)
class RandomForestReducedOutcomes:
    successes: tuple[RandomForestTaskOutcome, ...]
    failures: tuple[RandomForestTaskOutcome, ...]
    completion_order: tuple[str, ...]


def reduce_random_forest_outcomes(
    tasks: Sequence[TaskSpec], outcomes: Sequence[RandomForestTaskOutcome],
) -> RandomForestReducedOutcomes:
    """Reduce arbitrary process completion order in frozen inventory order."""

    tasks = tuple(tasks)
    outcomes = tuple(outcomes)
    task_by_id = {task.task_id: task for task in tasks}
    if len(task_by_id) != len(tasks):
        raise ContractError("RF reduction task inventory contains duplicate IDs")
    outcome_by_id: dict[str, RandomForestTaskOutcome] = {}
    completion_order: list[str] = []
    for outcome in outcomes:
        task_id = outcome.task.task_id
        if task_id not in task_by_id:
            raise ContractError("RF outcome is outside the task inventory")
        if task_id in outcome_by_id:
            raise ContractError("RF task completed more than once")
        if outcome.task != task_by_id[task_id]:
            raise ContractError("RF outcome task identity differs from the inventory")
        outcome_by_id[task_id] = outcome
        completion_order.append(task_id)
    missing = set(task_by_id) - set(outcome_by_id)
    if missing:
        raise ContractError(f"RF deterministic reduction is missing tasks: {sorted(missing)}")
    ordered = tuple(
        outcome_by_id[task.task_id]
        for task in sorted(tasks, key=lambda item: (item.order, item.task_id))
    )
    return RandomForestReducedOutcomes(
        successes=tuple(item for item in ordered if item.succeeded),
        failures=tuple(item for item in ordered if not item.succeeded),
        completion_order=tuple(completion_order),
    )


def validate_random_forest_screening_outcomes(
    tasks: Sequence[TaskSpec], outcomes: Sequence[RandomForestTaskOutcome],
) -> dict[str, Any]:
    """Fail the whole screening case on any missing or unsuccessful proxy fit."""

    tasks = tuple(tasks)
    if not tasks or any(task.stage != RF_PROXY_SCREENING_FIT for task in tasks):
        raise ContractError("RF screening outcome inventory contains non-proxy tasks")
    reduced = reduce_random_forest_outcomes(tasks, outcomes)
    if reduced.failures:
        raise ContractError(
            "RF screening task failure makes the case ineligible: "
            + ",".join(item.task.task_id for item in reduced.failures)
        )
    by_fold: dict[tuple[str, str], list[TaskSpec]] = {}
    for task in tasks:
        key = (str(task.selection_context["context_id"]), str(task.inner_fold))
        by_fold.setdefault(key, []).append(task)
    if any(
        len(rows) != RF_SCREENING_CANDIDATE_COUNT
        or len({item.candidate_id for item in rows}) != RF_SCREENING_CANDIDATE_COUNT
        for rows in by_fold.values()
    ):
        raise ContractError("RF screening candidate inventory drifted within a fold")
    completion_rows = [
        {"task_id": item.task.task_id, "succeeded": item.succeeded}
        for item in reduced.successes
    ]
    return {
        "completed_count": len(reduced.successes),
        "failed_count": 0,
        "completion_hash": logical_hash(completion_rows),
        "failure_hash": logical_hash([]),
        "completion_order_hash": logical_hash(list(reduced.completion_order)),
    }


def rank_random_forest_screening(
    daily_rankic: Mapping[str, Sequence[float]],
    candidate_order: Sequence[str],
    *,
    selection_context: Mapping[str, Any],
    fold_inventory_hash: str,
    screening_contract_hash: str,
    input_hashes: Mapping[str, str],
) -> dict[str, Any]:
    """Rank all 72 proxy candidates and deterministically advance exactly 18."""

    order = tuple(str(item) for item in candidate_order)
    if (
        len(order) != RF_SCREENING_CANDIDATE_COUNT
        or len(set(order)) != RF_SCREENING_CANDIDATE_COUNT
        or set(daily_rankic) != set(order)
    ):
        raise ContractError("RF screening requires the exact 72-candidate inventory")
    values: dict[str, list[float]] = {}
    for candidate_id in order:
        array = np.asarray(daily_rankic[candidate_id], dtype=np.float64)
        if array.ndim != 1 or not len(array) or not np.isfinite(array).all():
            raise ContractError("RF screening score is empty, non-vector, or non-finite")
        values[candidate_id] = [float(item) for item in array]
    if len({len(item) for item in values.values()}) != 1:
        raise ContractError("RF screening candidate scores are not fold/date aligned")
    table_order = {candidate_id: index for index, candidate_id in enumerate(order)}
    means = {candidate_id: float(np.mean(values[candidate_id])) for candidate_id in order}
    ranked = sorted(
        order,
        key=lambda candidate_id: (
            -means[candidate_id], table_order[candidate_id], candidate_id,
        ),
    )
    advanced = ranked[:RF_SCREENING_ADVANCE_COUNT]
    rejected = [item for item in order if item not in set(advanced)]
    if len(advanced) != RF_SCREENING_ADVANCE_COUNT or len(rejected) != 54:
        raise ContractError("RF screening could not form an exact 18-candidate advance set")
    result = {
        "schema_version": "intraday_ml_rf_screening_decision_v1",
        "status": "complete",
        "selection_context": dict(selection_context),
        "fold_inventory_hash": str(fold_inventory_hash),
        "screening_contract_hash": str(screening_contract_hash),
        "input_hashes": dict(sorted(input_hashes.items())),
        "candidate_count": RF_SCREENING_CANDIDATE_COUNT,
        "advance_count": RF_SCREENING_ADVANCE_COUNT,
        "seed": RF_SEEDS[0],
        "n_estimators": RF_SCREENING_N_ESTIMATORS,
        "metric": "mean_daily_rankic",
        "tie_break": ["candidate_table_order", "candidate_id_lexical"],
        "candidate_order": list(order),
        "candidate_means": means,
        "ranked_candidate_ids": ranked,
        "advanced_candidate_ids": advanced,
        "rejected_candidate_ids": rejected,
        "score_hash": logical_hash(values),
        "ranking_hash": logical_hash(ranked),
        "promotion_hash": logical_hash(advanced),
        "failure_hash": logical_hash([]),
    }
    result["screening_decision_hash"] = logical_hash(result)
    return result


def select_broad_candidates(
    daily_rankic: Mapping[str, Sequence[float]], candidate_order: Sequence[str],
) -> tuple[str, ...]:
    """Frozen single-seed top-five union within-two-paired-SE promotion."""

    return promotion_set(daily_rankic, tuple(candidate_order))


def select_final_candidate(
    daily_rankic: Mapping[str, Sequence[float]], candidate_order: Sequence[str],
) -> dict[str, Any]:
    """Run the unchanged final paired one-SE selector and fixed-order tie break."""

    result = paired_one_se(daily_rankic, tuple(candidate_order), multiplier=1.0)
    acceptance = tuple(result["acceptance_set"])
    if not acceptance:
        raise ContractError("RF final one-SE acceptance set is empty")
    return {
        "selected_candidate_id": acceptance[0],
        "observed_best": result["observed_best"],
        "acceptance_set": acceptance,
        "diagnostics": result["diagnostics"],
        "selection_seed": result["seed"],
        "indices_sha256": result["indices_sha256"],
        "parsimony_heuristic": True,
    }


def mean_seed_predictions(
    predictions_by_seed: Mapping[int, Mapping[str, np.ndarray]],
) -> dict[str, np.ndarray]:
    """Average the three frozen seed scores in frozen seed order."""

    if set(predictions_by_seed) != set(RF_SEEDS):
        raise ContractError("RF seed prediction inventory differs from the frozen three seeds")
    date_keys = tuple(predictions_by_seed[RF_SEEDS[0]])
    if not date_keys or any(
        tuple(predictions_by_seed[seed]) != date_keys for seed in RF_SEEDS
    ):
        raise ContractError("RF seed prediction date maps are absent or unaligned")
    output: dict[str, np.ndarray] = {}
    for date_key in date_keys:
        arrays = [
            np.asarray(predictions_by_seed[seed][date_key], dtype=np.float64)
            for seed in RF_SEEDS
        ]
        if (
            len({item.shape for item in arrays}) != 1
            or not all(np.isfinite(item).all() for item in arrays)
        ):
            raise ContractError("RF seed predictions are non-finite or unaligned")
        output[date_key] = np.mean(arrays, axis=0)
    return output


def fit_random_forest_task(
    task: TaskSpec, fit_input: RandomForestFitInput,
) -> RandomForestFitResult:
    """Execute exactly one frozen RF candidate task with sklearn `n_jobs=1`."""

    signature = random_forest_fit_signature(task)
    context = task.selection_context
    expected_n_estimators = (
        RF_SCREENING_N_ESTIMATORS
        if task.stage == RF_PROXY_SCREENING_FIT
        else RF_N_ESTIMATORS
    )
    if (
        context.get("n_estimators") != expected_n_estimators
        or context.get("n_jobs") != RF_PRODUCTION_N_JOBS
        or context.get("candidate_process_boundary") is not True
    ):
        raise ContractError("RF production task changed tree count, n_jobs, or failure boundary")
    compute_oob = context.get("compute_oob_diagnostic")
    if not isinstance(compute_oob, bool) or compute_oob != (task.stage == RF_OUTER_OOF_REFIT):
        raise ContractError("RF task OOB semantic differs from its DAG stage")
    values = fit_input.validated()
    base = task.base_config
    if set(base) != {"id", "max_depth", "min_weight_fraction_leaf", "max_features"}:
        raise ContractError("RF task base config differs from the frozen schema")
    model = fit_random_forest(
        values.x,
        values.y,
        values.sample_weight,
        max_depth=base["max_depth"],
        min_weight_fraction_leaf=float(base["min_weight_fraction_leaf"]),
        max_features=base["max_features"],
        seed32=task.seed,
        n_estimators=expected_n_estimators,
        compute_oob_diagnostic=compute_oob,
        n_jobs=RF_PRODUCTION_N_JOBS,
    )
    prediction = np.asarray(model.predict(values.predict_x), dtype=np.float64)
    oob_prediction = None
    if compute_oob:
        if not hasattr(model, "oob_prediction_"):
            raise ContractError("RF selected outer refit did not produce OOB prediction")
        oob_prediction = np.asarray(model.oob_prediction_, dtype=np.float64).copy()
    elif hasattr(model, "oob_prediction_"):
        raise ContractError("RF broad/promotion fit silently computed an OOB diagnostic")
    return RandomForestFitResult(
        task_id=task.task_id,
        fit_signature=signature,
        prediction=prediction,
        oob_prediction=oob_prediction,
    )


def fit_random_forest_task_isolated(
    task: TaskSpec, fit_input: RandomForestFitInput,
) -> RandomForestTaskOutcome:
    """Convert one candidate exception into a terminal, reducible outcome."""

    try:
        return RandomForestTaskOutcome.success(
            task, fit_random_forest_task(task, fit_input),
        )
    except Exception as exc:
        return RandomForestTaskOutcome.failure(task, exc)


class RandomForestExecutionAdapter:
    """FamilyAdapter-compatible RF executor with separate fit/reducer loaders."""

    API_VERSION = "intraday_ml_family_adapter_v1"
    family = RF_FAMILY

    def __init__(
        self,
        fit_input_loader: Callable[[TaskSpec, ExecutionContext], RandomForestFitInput],
        selection_input_loader: Callable[[TaskSpec, ExecutionContext], RandomForestSelectionInput]
        | None = None,
    ) -> None:
        self._fit_input_loader = fit_input_loader
        self._selection_input_loader = selection_input_loader

    def execute(self, task: TaskSpec, context: ExecutionContext) -> Any:
        if task.family != self.family:
            raise ContractError("RF family adapter/task identity differs")
        if task.stage in RF_FIT_STAGES:
            return fit_random_forest_task(task, self._fit_input_loader(task, context))
        if task.stage not in {
            RF_SCREENING_SELECTION, RF_BROAD_SELECTION, RF_FINAL_ENSEMBLE_SELECTION,
            RF_FULL_DEVELOPMENT_SELECTION,
        }:
            raise ContractError("RF adapter received an unknown DAG stage")
        if self._selection_input_loader is None:
            raise ContractError("RF selection input loader is absent")
        selection_input = self._selection_input_loader(task, context)
        if task.stage == RF_SCREENING_SELECTION:
            return rank_random_forest_screening(
                selection_input.daily_rankic,
                selection_input.candidate_order,
                selection_context={
                    key: task.selection_context[key]
                    for key in ("context_id", "kind", "outer_fold", "inner_folds")
                    if key in task.selection_context
                },
                fold_inventory_hash=str(task.selection_context["fold_inventory_hash"]),
                screening_contract_hash=str(
                    task.selection_context["screening_contract_hash"]
                ),
                input_hashes=task.input_hashes,
            )
        if task.stage == RF_BROAD_SELECTION:
            return select_broad_candidates(
                selection_input.daily_rankic, selection_input.candidate_order,
            )
        return select_final_candidate(
            selection_input.daily_rankic, selection_input.candidate_order,
        )

    def execute_isolated(
        self, task: TaskSpec, context: ExecutionContext,
    ) -> RandomForestTaskOutcome:
        """Scheduler-facing candidate boundary whose failure remains terminal."""

        try:
            return RandomForestTaskOutcome.success(task, self.execute(task, context))
        except Exception as exc:
            return RandomForestTaskOutcome.failure(task, exc)


def run_random_forest_candidate_processes(
    tasks: Sequence[TaskSpec],
    fit_inputs: Mapping[str, RandomForestFitInput],
    *,
    max_workers: int,
) -> RandomForestReducedOutcomes:
    """Run one independent fit per process; shared DAG scheduling stays external.

    This helper executes one dependency-ready wave and is used by the RF
    benchmark/canary.  Production integration should submit the same TaskSpecs
    to the existing shared scheduler, not create a second scheduler.
    """

    tasks = tuple(tasks)
    if max_workers not in RF_CANDIDATE_WORKER_LADDER:
        raise ContractError("RF candidate worker count is outside the benchmark ladder")
    if not tasks or any(task.stage not in RF_FIT_STAGES for task in tasks):
        raise ContractError("RF candidate process wave must contain fit tasks only")
    if set(fit_inputs) != {task.task_id for task in tasks}:
        raise ContractError("RF candidate process inputs differ from the task wave")
    outcomes: list[RandomForestTaskOutcome] = []
    with ProcessPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(
                fit_random_forest_task_isolated, task, fit_inputs[task.task_id],
            ): task
            for task in tasks
        }
        for future in as_completed(futures):
            task = futures[future]
            try:
                outcomes.append(future.result())
            except BaseException as exc:  # candidate boundary: siblings continue
                outcomes.append(RandomForestTaskOutcome.failure(task, exc))
    return reduce_random_forest_outcomes(tasks, outcomes)
