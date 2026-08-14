"""Independent execution and reduction for tree/boosting checkpoint tasks."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from typing import Any, Callable, ClassVar, Mapping, Sequence

import numpy as np

from .bootstrap import paired_one_se
from .boosting_tasks import BOOSTING_FAMILIES
from .contracts import ContractError, logical_hash
from .deterministic_reducer import DeterministicReducer
from .execution_contracts import ExecutionContext, FrozenMapping, TaskSpec
from .metrics import daily_rankic
from .model_adapters import (
    CandidateFailure, CheckpointGroupDiagnostics, PredictiveCandidate, Predictor,
    fit_checkpoint_group_result,
)
from .task_graph import TaskGraph


BROAD_SEED = 20260804
PROMOTION_SEEDS = (20260817, 20260831)
STOCHASTIC_BOOSTING_FAMILIES = {"adaboost", "lightgbm", "xgboost"}


@dataclass(frozen=True)
class BoostingFitData:
    x: np.ndarray
    y: np.ndarray
    sample_weight: np.ndarray
    row_dates: Sequence[object]

    def __post_init__(self) -> None:
        x = np.asarray(self.x, dtype=np.float64)
        y = np.asarray(self.y, dtype=np.float64)
        weight = np.asarray(self.sample_weight, dtype=np.float64)
        dates = tuple(self.row_dates)
        if (
            x.ndim != 2
            or y.shape != (len(x),)
            or weight.shape != y.shape
            or len(dates) != len(x)
            or not np.isfinite(x).all()
            or not np.isfinite(y).all()
            or not np.isfinite(weight).all()
            or float(weight.sum()) <= 0.0
        ):
            raise ContractError("boosting fit data are nonfinite or unaligned")
        object.__setattr__(self, "x", x)
        object.__setattr__(self, "y", y)
        object.__setattr__(self, "sample_weight", weight)
        object.__setattr__(self, "row_dates", dates)


@dataclass(frozen=True)
class BoostingTaskOutcome:
    task_id: str
    family: str
    candidate_ids: tuple[str, ...]
    status: str
    predictors: Mapping[str, Predictor] = field(default_factory=dict)
    failures: tuple[CandidateFailure, ...] = ()
    diagnostics: CheckpointGroupDiagnostics | None = None

    def __post_init__(self) -> None:
        predictors = dict(self.predictors)
        failures = tuple(self.failures)
        object.__setattr__(self, "predictors", FrozenMapping(predictors))
        object.__setattr__(self, "failures", failures)
        successful = tuple(item for item in self.candidate_ids if item in predictors)
        failed = tuple(item.candidate_id for item in failures)
        if len(set(failed)) != len(failed) or set(successful) & set(failed):
            raise ContractError("boosting outcome candidate states overlap or duplicate")
        if set(predictors) | set(failed) != set(self.candidate_ids):
            raise ContractError("boosting outcome does not classify every candidate")
        if self.status == "complete":
            if failures or tuple(predictors) != self.candidate_ids:
                raise ContractError("complete boosting outcome identity differs")
        elif self.status == "partial":
            if not predictors or not failures:
                raise ContractError("partial boosting outcome is malformed")
        elif self.status == "failed":
            if not failures or predictors:
                raise ContractError("failed boosting outcome is malformed")
        else:
            raise ContractError("boosting outcome status is invalid")


def _task_candidates(task: TaskSpec) -> tuple[PredictiveCandidate, ...]:
    if task.family not in BOOSTING_FAMILIES or task.H is None:
        raise ContractError("task is outside the boosting adapter scope")
    context = task.selection_context
    try:
        ids = tuple(str(item) for item in context["checkpoint_candidate_ids"])
        checkpoints = tuple(context["checkpoint_values"])
        orders = tuple(int(item) for item in context["checkpoint_candidate_orders"])
        base_id = str(task.base_config["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ContractError("boosting task checkpoint identity is absent") from exc
    if not ids or len(ids) != len(checkpoints) or len(ids) != len(orders):
        raise ContractError("boosting task checkpoint identity is unaligned")
    if task.candidate != "|".join(ids):
        raise ContractError("boosting task candidate group differs")
    hyperparameters = {key: value for key, value in task.base_config.items() if key != "id"}
    return tuple(
        PredictiveCandidate(
            candidate_id, task.family, base_id, int(task.H), hyperparameters,
            None if checkpoint is None else int(checkpoint), order,
        )
        for candidate_id, checkpoint, order in zip(ids, checkpoints, orders, strict=True)
    )


def execute_boosting_task(task: TaskSpec, fit_data: BoostingFitData) -> BoostingTaskOutcome:
    """Execute one fit and retain every candidate that reached its checkpoint."""

    candidates = _task_candidates(task)
    result = fit_checkpoint_group_result(
        candidates,
        fit_data.x,
        fit_data.y,
        fit_data.sample_weight,
        row_dates=fit_data.row_dates,
        seed=task.seed,
        frozen_base_row=dict(task.base_config),
        fit_context_id=str(task.selection_context["context_id"]),
        compute_rf_oob_diagnostic=False,
    )
    candidate_ids = tuple(item.candidate_id for item in candidates)
    classified = set(result.predictors) | {item.candidate_id for item in result.failures}
    if classified != set(candidate_ids):
        raise ContractError("boosting checkpoint fit returned different candidates")
    status = "complete" if not result.failures else ("partial" if result.predictors else "failed")
    return BoostingTaskOutcome(
        task.task_id, task.family, candidate_ids, status, result.predictors,
        result.failures, result.diagnostics,
    )


def execute_boosting_task_isolated(
    task: TaskSpec, fit_data: BoostingFitData,
) -> BoostingTaskOutcome:
    """Turn one exhausted task failure into a group-local reducer value."""

    try:
        return execute_boosting_task(task, fit_data)
    except Exception as exc:
        try:
            candidate_ids = tuple(item.candidate_id for item in _task_candidates(task))
        except Exception:
            candidate_ids = tuple(filter(None, task.candidate.split("|")))
        failures = tuple(
            CandidateFailure(
                candidate_id, task.family, None, "task", type(exc).__name__,
                "boosting_task_execution_failed", str(exc),
            )
            for candidate_id in candidate_ids
        )
        return BoostingTaskOutcome(
            task.task_id, task.family, candidate_ids, "failed", failures=failures,
        )


@dataclass(frozen=True)
class BoostingExecutionAdapter:
    """Versioned family adapter for an integration-provided fit-data loader."""

    family: str
    fit_data_loader: Callable[[TaskSpec, ExecutionContext], BoostingFitData]
    API_VERSION: ClassVar[str] = "intraday_ml_boosting_adapter_v2"

    def __post_init__(self) -> None:
        if self.family not in BOOSTING_FAMILIES:
            raise ContractError("boosting adapter family is unsupported")

    def execute(self, task: TaskSpec, context: ExecutionContext) -> BoostingTaskOutcome:
        if task.family != self.family:
            raise ContractError("boosting adapter/task family differs")
        return execute_boosting_task(task, self.fit_data_loader(task, context))


def reduce_boosting_outcomes(
    graph: TaskGraph,
    completion_order: Sequence[BoostingTaskOutcome],
) -> tuple[BoostingTaskOutcome, ...]:
    """Reduce arbitrary completion order in immutable task inventory order."""

    reducer: DeterministicReducer[BoostingTaskOutcome] = DeterministicReducer(graph)
    for outcome in completion_order:
        reducer.add(
            outcome.task_id,
            outcome,
            shard_sha256=logical_hash({
                "task_id": outcome.task_id,
                "family": outcome.family,
                "candidate_ids": outcome.candidate_ids,
                "status": outcome.status,
                "failures": [item.to_dict() for item in outcome.failures],
                "diagnostics": (
                    None if outcome.diagnostics is None else outcome.diagnostics.to_dict()
                ),
            }),
        )
    return tuple(value for _, value in reducer.ordered_items())


def prediction_array_sha256(values: np.ndarray) -> str:
    array = np.ascontiguousarray(np.asarray(values))
    digest = hashlib.sha256()
    digest.update(array.dtype.str.encode("ascii"))
    digest.update(str(array.shape).encode("ascii"))
    digest.update(array.view(np.uint8))
    return digest.hexdigest()


@dataclass(frozen=True)
class BoostingPredictionOutcome:
    completed_candidate_ids: tuple[str, ...]
    failed_candidate_ids: tuple[str, ...]
    prediction_hashes: Mapping[str, str]
    failures: tuple[CandidateFailure, ...]


def materialize_boosting_prediction_hashes(
    outcome: BoostingTaskOutcome,
    x: np.ndarray,
    *,
    hash_function: Callable[[np.ndarray], str] = prediction_array_sha256,
) -> BoostingPredictionOutcome:
    """Hash predictions with a candidate-local late-prediction boundary."""

    hashes: dict[str, str] = {}
    failures = list(outcome.failures)
    already_failed = {item.candidate_id for item in failures}
    requested = () if outcome.diagnostics is None else outcome.diagnostics.requested_checkpoints
    checkpoint_by_id = (
        dict(zip(outcome.candidate_ids, requested, strict=True))
        if len(requested) == len(outcome.candidate_ids) else {}
    )
    for candidate_id in outcome.candidate_ids:
        if candidate_id in already_failed:
            continue
        predictor = outcome.predictors[candidate_id]
        try:
            hashes[candidate_id] = hash_function(predictor.predict(x))
        except Exception as exc:
            failures.append(CandidateFailure(
                candidate_id, outcome.family, checkpoint_by_id.get(candidate_id),
                "predict", type(exc).__name__,
                "candidate_prediction_failed", str(exc),
            ))
    failed_ids = {item.candidate_id for item in failures}
    failure_order = {item: index for index, item in enumerate(outcome.candidate_ids)}
    ordered_failures = tuple(sorted(
        failures, key=lambda item: failure_order[item.candidate_id],
    ))
    return BoostingPredictionOutcome(
        tuple(item for item in outcome.candidate_ids if item in hashes),
        tuple(item for item in outcome.candidate_ids if item in failed_ids),
        FrozenMapping(hashes), ordered_failures,
    )


def compare_prediction_arrays(
    reference: np.ndarray,
    candidate: np.ndarray,
    *,
    atol: float,
    rtol: float,
) -> dict[str, Any]:
    left, right = np.asarray(reference), np.asarray(candidate)
    if left.shape != right.shape:
        raise ContractError("prediction array shape differs")
    if atol < 0 or rtol < 0 or not np.isfinite(left).all() or not np.isfinite(right).all():
        raise ContractError("prediction comparison contract is invalid")
    difference = np.abs(left.astype(np.float64) - right.astype(np.float64))
    return {
        "reference_sha256": prediction_array_sha256(left),
        "candidate_sha256": prediction_array_sha256(right),
        "exact": bool(np.array_equal(left, right)),
        "within_tolerance": bool(np.allclose(left, right, atol=atol, rtol=rtol)),
        "max_abs_difference": float(difference.max(initial=0.0)),
        "atol": float(atol),
        "rtol": float(rtol),
    }


@dataclass(frozen=True)
class BoostingFoldEvaluation:
    """In-memory Development validation scores for one task candidate."""

    candidate_id: str
    candidate_order: int
    inner_fold: str
    seed: int
    dates: tuple[str, ...]
    daily_scores: tuple[np.ndarray, ...]
    daily_targets: tuple[np.ndarray, ...]

    def __post_init__(self) -> None:
        dates = tuple(str(item) for item in self.dates)
        scores = tuple(np.asarray(item, dtype=np.float64) for item in self.daily_scores)
        targets = tuple(np.asarray(item, dtype=np.float64) for item in self.daily_targets)
        if (
            not self.candidate_id
            or not self.inner_fold
            or len(dates) == 0
            or len(dates) != len(scores)
            or len(dates) != len(targets)
            or len(set(dates)) != len(dates)
            or any(
                score.ndim != 1
                or score.shape != target.shape
                or score.size < 1000
                or not np.isfinite(score).all()
                or not np.isfinite(target).all()
                for score, target in zip(scores, targets, strict=True)
            )
        ):
            raise ContractError("boosting fold evaluation is nonfinite or unaligned")
        object.__setattr__(self, "dates", dates)
        object.__setattr__(self, "daily_scores", scores)
        object.__setattr__(self, "daily_targets", targets)

    def rankics(self) -> tuple[float, ...]:
        return tuple(
            daily_rankic(score, target)
            for score, target in zip(self.daily_scores, self.daily_targets, strict=True)
        )


def _unavailable_record(family: str, status: str) -> dict[str, Any]:
    return {
        "family": family,
        "status": status,
        "broad_observed_best": None,
        "promoted_candidate_ids": [],
        "selected_candidate_id": None,
        "final_observed_best": None,
        "final_acceptance_set": [],
        "selection_indices_sha256": None,
    }


def select_boosting_candidate(
    candidates: Sequence[PredictiveCandidate],
    broad_evaluations: Sequence[BoostingFoldEvaluation],
    promotion_evaluations: Sequence[BoostingFoldEvaluation] = (),
    *,
    failed_candidate_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """Apply the frozen broad promotion and paired one-SE selection rules."""

    if not candidates:
        raise ContractError("boosting selection candidate inventory is empty")
    family = candidates[0].family
    if family not in BOOSTING_FAMILIES or any(item.family != family for item in candidates):
        raise ContractError("boosting selection must contain exactly one family")
    ordered = sorted(candidates, key=lambda item: item.order)
    candidate_ids = [item.candidate_id for item in ordered]
    if len(set(candidate_ids)) != len(candidate_ids):
        raise ContractError("boosting selection candidate ids are duplicated")
    failed = set(str(item) for item in failed_candidate_ids)
    if failed - set(candidate_ids):
        raise ContractError("boosting failure refers to an unknown candidate")

    evaluations = tuple(broad_evaluations) + tuple(promotion_evaluations)
    by_key: dict[tuple[str, str, int], BoostingFoldEvaluation] = {}
    for evaluation in evaluations:
        if evaluation.candidate_id not in candidate_ids:
            raise ContractError("boosting evaluation refers to an unknown candidate")
        expected_order = ordered[candidate_ids.index(evaluation.candidate_id)].order
        if evaluation.candidate_order != expected_order:
            raise ContractError("boosting evaluation candidate order differs")
        key = (evaluation.candidate_id, evaluation.inner_fold, evaluation.seed)
        if key in by_key:
            raise ContractError("boosting evaluation identity is duplicated")
        by_key[key] = evaluation

    folds = sorted({
        evaluation.inner_fold
        for evaluation in evaluations
        if evaluation.seed == BROAD_SEED and evaluation.candidate_id not in failed
    })
    broad: dict[str, list[float]] = {}
    for candidate_id in candidate_ids:
        if candidate_id in failed:
            continue
        records = [by_key.get((candidate_id, fold, BROAD_SEED)) for fold in folds]
        if not folds or any(record is None for record in records):
            failed.add(candidate_id)
            continue
        broad[candidate_id] = [
            value for record in records if record is not None for value in record.rankics()
        ]
    if not broad:
        return _unavailable_record(family, "unavailable_all_candidates_failed")
    if len({len(values) for values in broad.values()}) != 1:
        raise ContractError(f"{family} broad candidate RankIC is not aligned")

    broad_order = [candidate_id for candidate_id in candidate_ids if candidate_id in broad]
    broad_selector = paired_one_se(broad, broad_order, multiplier=2.0)
    means = {candidate_id: float(np.mean(values)) for candidate_id, values in broad.items()}
    top_five = sorted(
        broad_order, key=lambda candidate_id: (-means[candidate_id], broad_order.index(candidate_id)),
    )[:5]
    promoted_set = set(top_five) | set(broad_selector["acceptance_set"])
    promoted_ids = [candidate_id for candidate_id in candidate_ids if candidate_id in promoted_set]

    final_daily: dict[str, list[float]] = {}
    if family in STOCHASTIC_BOOSTING_FAMILIES:
        for candidate_id in promoted_ids:
            candidate_values: list[float] = []
            complete = True
            for fold in folds:
                records = [
                    by_key.get((candidate_id, fold, seed))
                    for seed in (BROAD_SEED, *PROMOTION_SEEDS)
                ]
                if any(record is None for record in records):
                    complete = False
                    break
                assert all(record is not None for record in records)
                reference = records[0]
                if any(
                    record.dates != reference.dates
                    or any(
                        not np.array_equal(left, right)
                        for left, right in zip(
                            record.daily_targets, reference.daily_targets, strict=True,
                        )
                    )
                    for record in records[1:]
                ):
                    raise ContractError("boosting seed evaluation dates or targets differ")
                for index, target in enumerate(reference.daily_targets):
                    ensemble = np.mean(
                        [record.daily_scores[index] for record in records], axis=0,
                    )
                    candidate_values.append(daily_rankic(ensemble, target))
            if complete:
                final_daily[candidate_id] = candidate_values
    else:
        final_daily = {candidate_id: broad[candidate_id] for candidate_id in promoted_ids}

    final_order = [candidate_id for candidate_id in promoted_ids if candidate_id in final_daily]
    if not final_order:
        record = _unavailable_record(
            family, "unavailable_all_promoted_candidates_failed",
        )
        record["broad_observed_best"] = broad_selector["observed_best"]
        record["promoted_candidate_ids"] = promoted_ids
        return record
    if len({len(final_daily[candidate_id]) for candidate_id in final_order}) != 1:
        raise ContractError(f"{family} promoted candidate RankIC is not aligned")
    selector = paired_one_se(final_daily, final_order)
    return {
        "family": family,
        "status": "selected",
        "broad_observed_best": broad_selector["observed_best"],
        "promoted_candidate_ids": promoted_ids,
        "selected_candidate_id": selector["acceptance_set"][0],
        "final_observed_best": selector["observed_best"],
        "final_acceptance_set": list(selector["acceptance_set"]),
        "selection_indices_sha256": selector["indices_sha256"],
    }
