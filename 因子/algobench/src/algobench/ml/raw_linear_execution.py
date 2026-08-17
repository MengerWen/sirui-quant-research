"""Deterministic multiprocessing adapter for frozen raw-linear paths."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
from pathlib import Path
import time
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from .contracts import ContractError, logical_hash
from .deterministic_reducer import DeterministicReducer
from .execution_contracts import FrozenMapping, TaskSpec, family_resource_policy, make_task_spec
from .linear_models import (
    ELASTIC_L1_RATIOS,
    LinearFit,
)
from .raw_linear_tasks import (
    RAW_LINEAR_FAMILIES,
    RawLinearCandidateSpec,
    RawLinearContextInput,
    RawLinearTaskOutput,
    RawLinearTaskPayload,
    RawLinearTaskPlan,
    LazyStoredCoordinatePrecompute,
    StoredCoordinatePrecompute,
    StoredRawLinearValidationDay,
    execute_raw_linear_task,
    store_read_only_array,
    validate_full_candidate_axes,
)
from .resource_scheduler import ResourceScheduler, ScheduledTask
from .task_graph import TaskGraph
from .weights import HALF_LIVES


SelectionFunction = Callable[
    [Sequence[Any], Mapping[str, Sequence[float]], Mapping[str, Sequence[int]]],
    tuple[Any, Mapping[str, Any]],
]


def _plan_array_ref(
    cache: dict[tuple[Any, ...], Any], root: Path, values: np.ndarray,
):
    array = np.asarray(values)
    if isinstance(values, np.memmap) and getattr(values, "filename", None):
        key = (
            "memmap", str(Path(str(values.filename)).resolve()),
            int(getattr(values, "offset", 0)), array.dtype.str,
            tuple(array.shape), tuple(array.strides),
        )
    else:
        key = ("object", id(values), array.dtype.str, tuple(array.shape), tuple(array.strides))
    reference = cache.get(key)
    if reference is None:
        reference = store_read_only_array(root, values)
        cache[key] = reference
    return reference


@dataclass(frozen=True)
class RawLinearRecordedFailure:
    context_id: str
    inner_fold: str
    candidate_id: str
    error_type: str
    error: str


@dataclass(frozen=True)
class RawLinearContextScores:
    context_id: str
    kind: str
    outer_fold: str | None
    daily: Mapping[str, tuple[float, ...]]
    nonzero: Mapping[str, tuple[int, ...]]
    failed_candidate_ids: tuple[str, ...]
    failures: tuple[RawLinearRecordedFailure, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "daily", FrozenMapping(dict(self.daily)))
        object.__setattr__(self, "nonzero", FrozenMapping(dict(self.nonzero)))


@dataclass(frozen=True)
class RawLinearScores:
    contexts: tuple[RawLinearContextScores, ...]
    reduction_provenance: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "contexts", tuple(self.contexts))
        object.__setattr__(self, "reduction_provenance", FrozenMapping(dict(self.reduction_provenance)))


@dataclass(frozen=True)
class RawLinearSelectedContext:
    context_id: str
    kind: str
    outer_fold: str | None
    selected: tuple[RawLinearCandidateSpec, ...]
    selected_candidate_ids: Mapping[str, str]
    records: tuple[Mapping[str, Any], ...]
    selection_logical_hash: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "selected", tuple(self.selected))
        object.__setattr__(self, "selected_candidate_ids", FrozenMapping(dict(self.selected_candidate_ids)))
        object.__setattr__(self, "records", tuple(FrozenMapping(dict(item)) for item in self.records))


@dataclass(frozen=True)
class RawLinearSelections:
    contexts: tuple[RawLinearSelectedContext, ...]


@dataclass(frozen=True)
class RawLinearRefitInput:
    context_id: str
    outer_fold: str
    x: np.ndarray
    y: np.ndarray
    weights: Mapping[int, np.ndarray]
    selection: RawLinearSelectedContext

    def __post_init__(self) -> None:
        x, y = np.asarray(self.x), np.asarray(self.y)
        weights = {
            int(key): value if isinstance(value, np.ndarray) else np.asarray(value)
            for key, value in self.weights.items()
        }
        if (
            not self.context_id or not self.outer_fold or x.ndim != 2
            or y.shape != (x.shape[0],) or not weights
            or self.selection.kind != "outer_oof"
            or self.selection.outer_fold != self.outer_fold
            or set(item.half_life for item in self.selection.selected) - set(weights)
        ):
            raise ContractError("raw-linear outer refit input differs from completed selection")
        if any(H not in HALF_LIVES or value.shape != y.shape for H, value in weights.items()):
            raise ContractError("raw-linear outer refit weights do not align")
        object.__setattr__(self, "weights", FrozenMapping(weights))


@dataclass(frozen=True)
class RawLinearExecutionRun:
    outputs: tuple[RawLinearTaskOutput, ...]
    attempts: Mapping[str, int]
    inventory: Mapping[str, Any]
    scheduler_events: tuple[Mapping[str, Any], ...]
    library_threads: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "outputs", tuple(self.outputs))
        object.__setattr__(self, "attempts", FrozenMapping(dict(self.attempts)))
        object.__setattr__(self, "inventory", FrozenMapping(dict(self.inventory)))
        object.__setattr__(self, "scheduler_events", tuple(FrozenMapping(dict(item)) for item in self.scheduler_events))


@dataclass(frozen=True)
class RawLinearRefitResult:
    fits: Mapping[str, Mapping[str, LinearFit]]
    reduction_provenance: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "fits", FrozenMapping({key: FrozenMapping(dict(value)) for key, value in self.fits.items()}),
        )
        object.__setattr__(self, "reduction_provenance", FrozenMapping(dict(self.reduction_provenance)))


def _candidate_specs(candidates: Sequence[Any]) -> tuple[RawLinearCandidateSpec, ...]:
    specs = tuple(
        item if isinstance(item, RawLinearCandidateSpec) else RawLinearCandidateSpec.from_candidate(item)
        for item in candidates
    )
    return tuple(sorted(specs, key=lambda item: item.order))


def _precompute_for_ratio(
    statistics: LazyStoredCoordinatePrecompute,
    *,
    l1_ratio: float,
) -> LazyStoredCoordinatePrecompute:
    return LazyStoredCoordinatePrecompute(
        statistics.x, statistics.y, statistics.weight,
        statistics.array_root, l1_ratio,
    )


def _plain_candidate(item: RawLinearCandidateSpec) -> dict[str, Any]:
    return {
        "candidate_id": item.candidate_id, "family": item.family,
        "base_id": item.base_id, "half_life_H": item.half_life,
        "hyperparameters": dict(item.hyperparameters), "order": item.order,
    }


def _path_candidates(
    candidates: Sequence[RawLinearCandidateSpec], family: str, H: int, ratio: float | None,
) -> tuple[RawLinearCandidateSpec, ...]:
    subset = [item for item in candidates if item.family == family and item.half_life == H]
    if ratio is not None:
        subset = [item for item in subset if float(item.hyperparameters["l1_ratio"]) == ratio]
    key = "normalized_lambda" if family == "raw_ridge" else "lambda_max_fraction"
    return tuple(sorted(subset, key=lambda item: float(item.hyperparameters[key]), reverse=True))


def _make_task(
    *, order: int, context_id: str, kind: str, outer_fold: str | None,
    inner_fold: str | None, family: str, H: int, candidates: tuple[RawLinearCandidateSpec, ...],
    ratio: float | None, x_ref, y_ref, weight_ref, producer_revision: str,
    input_hashes: Mapping[str, str], base_config_path: str | None,
    selection_hash: str | None = None,
    prepares_statistics: bool = False,
) -> TaskSpec:
    policy = family_resource_policy(family)
    hashes = {
        **{str(key): str(value) for key, value in input_hashes.items()},
        "fit_x": x_ref.sha256, "fit_y": y_ref.sha256, "fit_weight": weight_ref.sha256,
    }
    if selection_hash is not None:
        hashes["selection"] = selection_hash
    path_name = f"{family}:{context_id}:{inner_fold or 'refit'}:H{H}"
    if ratio is not None:
        path_name += f":rho{ratio}"
    statistics_cost = (
        float(x_ref.shape[0]) * float(x_ref.shape[1]) ** 2 / 1.0e9
        if prepares_statistics else 0.0
    )
    solver_cost = (
        0.2 if family == "raw_ridge"
        else 1.0 if family == "raw_lasso"
        else 1.0 + 2.0 * (1.0 - float(ratio))
    )
    return make_task_spec(
        order=order, stage="raw_linear", family=family,
        selection_context={
            "kind": kind, "context_id": context_id, "l1_ratio": ratio,
            "selection_logical_hash": selection_hash,
        },
        outer_fold=outer_fold, inner_fold=inner_fold, H=H,
        base_config={"path_candidates": [_plain_candidate(item) for item in candidates]},
        base_config_path=base_config_path, seed=0, checkpoint_group=path_name,
        input_hashes=hashes, dependencies=(), resource_request=policy.request,
        estimated_cost=max(policy.estimated_cost, solver_cost) + statistics_cost,
        producer_revision=producer_revision,
        candidate=path_name, max_concurrency=policy.max_concurrency,
    )


def build_raw_linear_selection_plan(
    contexts: Sequence[RawLinearContextInput], candidates: Sequence[Any], *,
    array_root: Path, producer_revision: str, input_hashes: Mapping[str, str],
    base_config_path: str | None = None,
) -> RawLinearTaskPlan:
    """Materialize one immutable real task inventory before any worker is launched."""

    context_tuple = tuple(contexts)
    if not context_tuple or len({item.context_id for item in context_tuple}) != len(context_tuple):
        raise ContractError("raw-linear selection contexts must be nonempty and unique")
    specs = _candidate_specs(candidates)
    expected_H = tuple(int(H) for H in context_tuple[0].folds[0].weights)
    if any(tuple(int(H) for H in fold.weights) != expected_H for context in context_tuple for fold in context.folds):
        raise ContractError("raw-linear selection contexts use different H inventories")
    validate_full_candidate_axes(specs, expected_H)
    array_root = Path(array_root)
    tasks: list[TaskSpec] = []
    payloads: dict[str, RawLinearTaskPayload] = {}
    statistics_hashes: list[str] = []
    statistics_cache: dict[tuple[str, str, str], LazyStoredCoordinatePrecompute] = {}
    array_ref_cache: dict[tuple[Any, ...], Any] = {}

    for context in context_tuple:
        for fold in context.folds:
            raw_root = array_root / "fit-arrays"
            x_ref = _plan_array_ref(array_ref_cache, raw_root, fold.x)
            y_ref = _plan_array_ref(array_ref_cache, raw_root, fold.y)
            validation_days = tuple(
                StoredRawLinearValidationDay(
                    day.value,
                    _plan_array_ref(array_ref_cache, array_root / "validation-arrays", day.features),
                    _plan_array_ref(array_ref_cache, array_root / "validation-arrays", day.raw_return),
                    _plan_array_ref(array_ref_cache, array_root / "validation-arrays", day.evaluation_mask),
                    bool(day.data_valid),
                ) for day in fold.validation_days
            )
            for family in RAW_LINEAR_FAMILIES:
                for H in expected_H:
                    weight = fold.weights[H]
                    weight_ref = _plan_array_ref(array_ref_cache, raw_root, weight)
                    ratios: tuple[float | None, ...] = (
                        tuple(float(item) for item in ELASTIC_L1_RATIOS)
                        if family == "raw_elastic_net" else (None,)
                    )
                    for ratio in ratios:
                        path = _path_candidates(specs, family, H, ratio)
                        statistics_key = (x_ref.sha256, y_ref.sha256, weight_ref.sha256)
                        statistics = statistics_cache.get(statistics_key)
                        prepares_statistics = statistics is None
                        if statistics is None:
                            statistics = LazyStoredCoordinatePrecompute(
                                x_ref, y_ref, weight_ref, array_root.resolve(), 1.0,
                            )
                            statistics_cache[statistics_key] = statistics
                        precomputed = _precompute_for_ratio(
                            statistics,
                            l1_ratio=(float(ratio) if ratio is not None else 1.0),
                        )
                        statistics_hashes.append(precomputed.statistics_key)
                        task = _make_task(
                            order=len(tasks), context_id=context.context_id, kind=context.kind,
                            outer_fold=context.outer_fold, inner_fold=fold.inner_fold,
                            family=family, H=H, candidates=path, ratio=ratio,
                            x_ref=x_ref, y_ref=y_ref, weight_ref=weight_ref,
                            producer_revision=producer_revision, input_hashes=input_hashes,
                            base_config_path=base_config_path,
                            prepares_statistics=prepares_statistics,
                        )
                        tasks.append(task)
                        payloads[task.task_id] = RawLinearTaskPayload(
                            task, path, x_ref, y_ref, weight_ref, validation_days,
                            precomputed, ratio, "selection", array_root.resolve(),
                        )
    graph = TaskGraph(tuple(tasks))
    return RawLinearTaskPlan(
        graph, payloads, specs, tuple(item.context_id for item in context_tuple),
        "selection", array_root.resolve(), {
            "reuse_rule": "exact_dtype_shape_order_and_bytes",
            "solver_path_count": len(statistics_hashes),
            "unique_sufficient_statistics_count": len(set(statistics_hashes)),
            "transformed_design_materialization_count": 0,
        },
    )


def build_raw_linear_refit_plan(
    refits: Sequence[RawLinearRefitInput], *, array_root: Path,
    producer_revision: str, input_hashes: Mapping[str, str],
    base_config_path: str | None = None,
) -> RawLinearTaskPlan:
    """Build outer refits only after a completed selection hash exists."""

    refit_tuple = tuple(refits)
    if not refit_tuple or len({item.context_id for item in refit_tuple}) != len(refit_tuple):
        raise ContractError("raw-linear refit contexts must be nonempty and unique")
    array_root = Path(array_root)
    tasks: list[TaskSpec] = []
    payloads: dict[str, RawLinearTaskPayload] = {}
    candidates: list[RawLinearCandidateSpec] = []
    statistics_hashes: list[str] = []
    statistics_cache: dict[tuple[str, str, str], LazyStoredCoordinatePrecompute] = {}
    array_ref_cache: dict[tuple[Any, ...], Any] = {}
    for refit in refit_tuple:
        raw_root = array_root / "fit-arrays"
        x_ref = _plan_array_ref(array_ref_cache, raw_root, refit.x)
        y_ref = _plan_array_ref(array_ref_cache, raw_root, refit.y)
        selected = {item.family: item for item in refit.selection.selected}
        if set(selected) != set(RAW_LINEAR_FAMILIES):
            raise ContractError("raw-linear refit selection must contain all three families")
        for family in RAW_LINEAR_FAMILIES:
            candidate = selected[family]
            weight = refit.weights[candidate.half_life]
            weight_ref = _plan_array_ref(array_ref_cache, raw_root, weight)
            ratio = (
                float(candidate.hyperparameters["l1_ratio"])
                if family == "raw_elastic_net" else None
            )
            statistics_key = (x_ref.sha256, y_ref.sha256, weight_ref.sha256)
            statistics = statistics_cache.get(statistics_key)
            prepares_statistics = statistics is None
            if statistics is None:
                statistics = LazyStoredCoordinatePrecompute(
                    x_ref, y_ref, weight_ref, array_root.resolve(), 1.0,
                )
                statistics_cache[statistics_key] = statistics
            precomputed = _precompute_for_ratio(
                statistics, l1_ratio=(ratio if ratio is not None else 1.0),
            )
            statistics_hashes.append(precomputed.statistics_key)
            task = _make_task(
                order=len(tasks), context_id=refit.context_id, kind="outer_refit",
                outer_fold=refit.outer_fold, inner_fold=None, family=family,
                H=candidate.half_life, candidates=(candidate,), ratio=ratio,
                x_ref=x_ref, y_ref=y_ref, weight_ref=weight_ref,
                producer_revision=producer_revision, input_hashes=input_hashes,
                base_config_path=base_config_path,
                selection_hash=refit.selection.selection_logical_hash,
                prepares_statistics=prepares_statistics,
            )
            tasks.append(task)
            payloads[task.task_id] = RawLinearTaskPayload(
                task, (candidate,), x_ref, y_ref, weight_ref, (), precomputed,
                ratio, "refit", array_root.resolve(),
            )
            candidates.append(candidate)
    return RawLinearTaskPlan(
        TaskGraph(tuple(tasks)), payloads, tuple(candidates),
        tuple(item.context_id for item in refit_tuple), "refit", array_root.resolve(), {
            "reuse_rule": "exact_dtype_shape_order_and_bytes",
            "solver_path_count": len(statistics_hashes),
            "unique_sufficient_statistics_count": len(set(statistics_hashes)),
            "transformed_design_materialization_count": 0,
        },
    )


def _output_digest(output: RawLinearTaskOutput) -> str:
    digest = hashlib.sha256(output.task_id.encode("utf-8"))
    for evaluation in output.evaluations:
        fit = evaluation.fit
        digest.update(evaluation.candidate_id.encode("utf-8"))
        digest.update(np.asarray(fit.coefficient, dtype=np.float64).tobytes())
        digest.update(repr((
            fit.intercept, fit.normalized_lambda, fit.raw_alpha, fit.iterations,
            fit.dual_gap, fit.residual, fit.nonzero_count, evaluation.daily_rankic,
        )).encode("ascii"))
    for failure in output.failures:
        digest.update(repr((failure.candidate_ids, failure.error_type, failure.error)).encode("utf-8"))
    return digest.hexdigest()


def _plan_array_paths(plan: RawLinearTaskPlan) -> tuple[Path, ...]:
    paths: set[Path] = set()
    for payload in plan.payloads.values():
        paths.update((payload.x.path, payload.y.path, payload.weight.path))
        for day in payload.validation_days:
            paths.update((day.features.path, day.raw_return.path, day.evaluation_mask.path))
        if isinstance(payload.precomputed, StoredCoordinatePrecompute):
            paths.update((
                payload.precomputed.x_mean.path,
                payload.precomputed.gram.path,
                payload.precomputed.rhs.path,
            ))
    return tuple(sorted(paths, key=lambda item: str(item)))


def _open_read_only_with_retry(
    path: Path, *, retry_limit: int, retry_backoff_seconds: float,
    events: list[dict[str, Any]],
):
    for attempt in range(1, retry_limit + 2):
        try:
            return path.open("rb")
        except OSError:
            if attempt > retry_limit:
                raise
            events.append({
                "event": "array_pin_retry", "artifact_id": path.stem,
                "attempt": attempt + 1,
                "backoff_seconds": retry_backoff_seconds,
            })
            time.sleep(retry_backoff_seconds)
    raise AssertionError("unreachable")


def _ordered_outputs(
    plan: RawLinearTaskPlan, outputs: Sequence[RawLinearTaskOutput],
) -> tuple[tuple[TaskSpec, RawLinearTaskOutput], ...]:
    reducer: DeterministicReducer[RawLinearTaskOutput] = DeterministicReducer(plan.graph)
    for output in outputs:
        if output.task_id not in plan.payloads:
            raise ContractError("raw-linear output task identity is absent from the plan")
        reducer.add(output.task_id, output, shard_sha256=_output_digest(output))
    return reducer.ordered_items()


def reduce_raw_linear_outputs(
    plan: RawLinearTaskPlan, outputs: Sequence[RawLinearTaskOutput],
) -> RawLinearScores:
    if plan.mode != "selection":
        raise ContractError("selection reduction requires a raw-linear selection plan")
    ordered = _ordered_outputs(plan, outputs)
    candidate_order = [item.candidate_id for item in plan.candidates]
    state = {
        context_id: {
            "daily": {candidate_id: [] for candidate_id in candidate_order},
            "nonzero": {candidate_id: [] for candidate_id in candidate_order},
            "failed": set(), "failures": [], "kind": None, "outer_fold": None,
        } for context_id in plan.context_ids
    }
    for task, output in ordered:
        if output.task_id != task.task_id:
            raise ContractError("raw-linear output differs from deterministic task identity")
        context_id = str(task.selection_context["context_id"])
        current = state[context_id]
        current["kind"] = str(task.selection_context["kind"])
        current["outer_fold"] = task.outer_fold
        for failure in output.failures:
            for candidate_id in failure.candidate_ids:
                if candidate_id in current["failed"]:
                    continue
                current["failed"].add(candidate_id)
                current["failures"].append(RawLinearRecordedFailure(
                    context_id, str(task.inner_fold), candidate_id,
                    failure.error_type, failure.error,
                ))
        for evaluation in output.evaluations:
            if evaluation.candidate_id in current["failed"]:
                continue
            current["daily"][evaluation.candidate_id].extend(evaluation.daily_rankic)
            current["nonzero"][evaluation.candidate_id].append(evaluation.fit.nonzero_count)
    contexts = tuple(
        RawLinearContextScores(
            context_id=context_id, kind=str(state[context_id]["kind"]),
            outer_fold=state[context_id]["outer_fold"],
            daily={key: tuple(value) for key, value in state[context_id]["daily"].items()},
            nonzero={key: tuple(value) for key, value in state[context_id]["nonzero"].items()},
            failed_candidate_ids=tuple(
                candidate_id for candidate_id in candidate_order
                if candidate_id in state[context_id]["failed"]
            ),
            failures=tuple(state[context_id]["failures"]),
        ) for context_id in plan.context_ids
    )
    reducer: DeterministicReducer[RawLinearTaskOutput] = DeterministicReducer(plan.graph)
    for output in outputs:
        reducer.add(output.task_id, output, shard_sha256=_output_digest(output))
    return RawLinearScores(contexts, reducer.provenance_record())


def select_raw_linear_scores(
    scores: RawLinearScores, candidates: Sequence[Any], selector: SelectionFunction,
) -> RawLinearSelections:
    """Adapt deterministic scores to the unchanged legacy one-SE selector."""

    source = tuple(sorted(candidates, key=lambda item: int(item.order)))
    snapshots = {item.candidate_id: RawLinearCandidateSpec.from_candidate(item) for item in source}
    contexts: list[RawLinearSelectedContext] = []
    for context in scores.contexts:
        failed = set(context.failed_candidate_ids)
        selected: list[RawLinearCandidateSpec] = []
        records: list[Mapping[str, Any]] = []
        selected_ids: dict[str, str] = {}
        for family in RAW_LINEAR_FAMILIES:
            family_candidates = [item for item in source if item.family == family]
            eligible = [
                item for item in family_candidates
                if item.candidate_id not in failed and context.daily[item.candidate_id]
            ]
            lengths = {len(context.daily[item.candidate_id]) for item in eligible}
            if eligible and len(lengths) != 1:
                raise ContractError(f"{family} raw inner candidate RankIC is not aligned")
            chosen, record = selector(
                family_candidates,
                {item.candidate_id: context.daily[item.candidate_id] for item in eligible},
                context.nonzero,
            )
            snapshot = snapshots[chosen.candidate_id]
            selected.append(snapshot)
            selected_ids[family] = snapshot.candidate_id
            records.append({"family": family, **dict(record)})
        selection_payload = {
            "context_id": context.context_id, "kind": context.kind,
            "outer_fold": context.outer_fold, "selected_candidate_ids": selected_ids,
            "records": [dict(item) for item in records],
        }
        contexts.append(RawLinearSelectedContext(
            context.context_id, context.kind, context.outer_fold, tuple(selected),
            selected_ids, tuple(records), logical_hash(selection_payload),
        ))
    return RawLinearSelections(tuple(contexts))


def reduce_raw_linear_refits(
    plan: RawLinearTaskPlan, outputs: Sequence[RawLinearTaskOutput],
) -> RawLinearRefitResult:
    if plan.mode != "refit":
        raise ContractError("refit reduction requires a raw-linear refit plan")
    ordered = _ordered_outputs(plan, outputs)
    fits: dict[str, dict[str, LinearFit]] = {context_id: {} for context_id in plan.context_ids}
    for task, output in ordered:
        if output.failures or len(output.evaluations) != 1:
            error = output.failures[0].error if output.failures else "refit produced no exact candidate"
            raise ContractError(f"raw-linear outer refit failed: {error}")
        context_id = str(task.selection_context["context_id"])
        fits[context_id][task.family] = output.evaluations[0].fit
    reducer: DeterministicReducer[RawLinearTaskOutput] = DeterministicReducer(plan.graph)
    for output in outputs:
        reducer.add(output.task_id, output, shard_sha256=_output_digest(output))
    return RawLinearRefitResult(fits, reducer.provenance_record())


class RawLinearExecutionAdapter:
    """Family adapter that delegates process scheduling and retry to the common scheduler."""

    API_VERSION = "intraday_ml_raw_linear_execution_adapter_v1"

    def __init__(
        self, stage_contract: Mapping[str, Any], *, worker_count: int,
        retry_limit: int = 1, retry_backoff_seconds: float = 0.0,
    ) -> None:
        supplied = deepcopy(dict(stage_contract))
        contract = supplied if "runtime_compute" in supplied else {"runtime_compute": supplied}
        runtime = contract["runtime_compute"]
        frozen_slots = int(runtime["cpu"]["dispatch_slots"])
        if (
            not isinstance(worker_count, int) or isinstance(worker_count, bool)
            or worker_count <= 0 or worker_count > frozen_slots
        ):
            raise ContractError("raw-linear worker count must be a downward runtime setting")
        if int(runtime["cpu"]["per_model_library_threads"]) != 1:
            raise ContractError("raw-linear requires per-model library threads equal to one")
        runtime["cpu"] = {**dict(runtime["cpu"]), "dispatch_slots": worker_count}
        self.stage_contract = contract
        self.worker_count = worker_count
        self.retry_limit = retry_limit
        self.retry_backoff_seconds = retry_backoff_seconds

    def execute(
        self, plan: RawLinearTaskPlan, *,
        worker: Callable[[RawLinearTaskPayload], RawLinearTaskOutput] = execute_raw_linear_task,
        event_callback: Callable[[str, ScheduledTask, Mapping[str, Any]], None] | None = None,
    ) -> RawLinearExecutionRun:
        scheduler = ResourceScheduler(
            self.stage_contract, retry_limit=self.retry_limit,
            retry_backoff_seconds=self.retry_backoff_seconds,
        )
        scheduled = tuple(
            ScheduledTask(
                task_id=task.task_id, family=task.family,
                request=task.resource_request, function=worker,
                args=(plan.payloads[task.task_id],), estimated_cost=task.estimated_cost,
                dependencies=task.dependencies, max_concurrency=task.max_concurrency,
                task_spec=task,
            ) for task in plan.graph.tasks
        )
        # Validate every immutable array before dispatch, but close each file
        # immediately.  Keeping the complete inventory open exhausts the file
        # descriptor budget for full Development plans.  Stage-owned scratch
        # remains immutable for the run; workers mmap only their task-scoped
        # references and the scheduler preserves task identity across retries.
        pin_events: list[dict[str, Any]] = []
        array_paths = _plan_array_paths(plan)
        for path in array_paths:
            with _open_read_only_with_retry(
                path, retry_limit=self.retry_limit,
                retry_backoff_seconds=self.retry_backoff_seconds,
                events=pin_events,
            ):
                pass
        results = scheduler.run(scheduled, event_callback=event_callback)
        outputs: list[RawLinearTaskOutput] = []
        for result in results:
            if not isinstance(result.value, RawLinearTaskOutput) or result.value.task_id != result.task_id:
                raise ContractError("raw-linear worker returned a mismatched task result")
            outputs.append(result.value)
        return RawLinearExecutionRun(
            tuple(outputs), {item.task_id: item.attempts for item in results},
            {
                **plan.inventory_record(),
                "array_access_contract": "sequential_preflight_then_worker_scoped_mmap",
                "array_preflight_count": len(array_paths),
                "array_preflight_max_parent_fds": 1,
            },
            tuple((*pin_events, *scheduler.events)), 1,
        )
