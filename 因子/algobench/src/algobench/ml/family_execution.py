"""Unified, single-scheduler execution for every predictive ML family.

Family modules own scientific task construction and one-task execution.  This
module owns the only process scheduler, the complete immutable inventory,
deterministic reduction, and fail-closed publication.  In particular, an
adapter registered here must never start another scheduler or process pool.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import pickle
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping, Sequence

from .artifacts import atomic_write_json, sha256_file
from .contracts import ContractError, logical_hash
from .deterministic_reducer import DeterministicReducer
from .execution_contracts import TaskSpec, family_resource_policy
from .resource_scheduler import ResourceScheduler, ScheduledResult, ScheduledTask
from .task_graph import TaskGraph


FROZEN_PREDICTIVE_FAMILIES = (
    "raw_ridge", "raw_lasso", "raw_elastic_net",
    "pcr_ridge", "weighted_pls",
    "regression_tree", "random_forest", "adaboost", "hist_gbrt",
    "pspline_gam", "lightgbm", "xgboost",
    "adaptive_lasso", "sparse_group_lasso",
    "ae_ridge", "raw_plus_ae_ridge",
)


@dataclass(frozen=True)
class FamilyAdapterRegistration:
    """Auditable registration of one family-local executor."""

    family: str
    batch: str
    implementation: str
    api_version: str
    scheduler_owner: str = "shared_resource_scheduler"
    nested_scheduler: bool = False
    atomic_publish: bool = True
    restricted_label_roles_opened: tuple[str, ...] = ()

    def _resource_policy(self):
        try:
            return family_resource_policy(self.family)
        except ContractError as exc:
            if (
                self.family in {"random_forest", "adaboost"}
                and str(exc)
                == f"calibrated resource policy is absent for {self.family}"
            ):
                # The user-exclusion contract keeps legacy adapters importable
                # for terminated-study audit, but deliberately gives them no
                # dispatch policy.  Any attempted RF task still fails when it
                # requests a scheduler policy.
                return None
            raise

    def validate(self) -> None:
        if (
            not self.family
            or not self.batch
            or not self.implementation
            or not self.api_version
            or self.scheduler_owner != "shared_resource_scheduler"
            or self.nested_scheduler
            or not self.atomic_publish
            or self.restricted_label_roles_opened
        ):
            raise ContractError("family adapter registration is unsafe or incomplete")
        policy = self._resource_policy()
        if policy is not None:
            policy.validate()

    def to_dict(self) -> dict[str, Any]:
        policy = self._resource_policy()
        return {
            "family": self.family,
            "batch": self.batch,
            "implementation": self.implementation,
            "api_version": self.api_version,
            "scheduler_owner": self.scheduler_owner,
            "nested_scheduler": self.nested_scheduler,
            "atomic_publish": self.atomic_publish,
            "restricted_label_roles_opened": [],
            "resource_request": (
                None if policy is None else policy.request.to_dict()
            ),
            "max_concurrency": 0 if policy is None else policy.max_concurrency,
        }


def _registration(
    family: str, batch: str, implementation: str, api_version: str,
) -> FamilyAdapterRegistration:
    value = FamilyAdapterRegistration(family, batch, implementation, api_version)
    value.validate()
    return value


_REGISTRATIONS = tuple([
    *(
        _registration(
            family, "raw_linear", "algobench.ml.raw_linear_tasks.execute_raw_linear_task",
            "intraday_ml_raw_linear_worker_v1",
        )
        for family in ("raw_ridge", "raw_lasso", "raw_elastic_net")
    ),
    *(
        _registration(
            family, "structural_predictive", "algobench.ml.algebra_execution.execute_algebra_candidates",
            "intraday_ml_algebra_adapter_v1",
        )
        for family in ("pcr_ridge", "weighted_pls")
    ),
    _registration(
        "regression_tree", "nonlinear",
        "algobench.ml.boosting_execution.BoostingExecutionAdapter",
        "intraday_ml_boosting_adapter_v2",
    ),
    _registration(
        "random_forest", "nonlinear",
        "algobench.ml.random_forest_execution.RandomForestExecutionAdapter",
        "intraday_ml_family_adapter_v1",
    ),
    *(
        _registration(
            family, "nonlinear", "algobench.ml.boosting_execution.BoostingExecutionAdapter",
            "intraday_ml_boosting_adapter_v2",
        )
        for family in ("adaboost", "hist_gbrt")
    ),
    _registration(
        "pspline_gam", "nonlinear", "algobench.ml.pspline_execution.execute_pspline_candidates",
        "intraday_ml_pspline_adapter_v1",
    ),
    *(
        _registration(
            family, "nonlinear", "algobench.ml.boosting_execution.BoostingExecutionAdapter",
            "intraday_ml_boosting_adapter_v2",
        )
        for family in ("lightgbm", "xgboost")
    ),
    *(
        _registration(
            family, "advanced_sparse", "algobench.ml.sparse_execution.execute_sparse_candidates",
            "intraday_ml_sparse_adapter_v1",
        )
        for family in ("adaptive_lasso", "sparse_group_lasso")
    ),
    *(
        _registration(
            family, "autoencoder", "algobench.ml.gpu_execution.fit_ae_head_task",
            "intraday_ml_ae_gpu_adapter_v1",
        )
        for family in ("ae_ridge", "raw_plus_ae_ridge")
    ),
])

FAMILY_ADAPTER_REGISTRY: Mapping[str, FamilyAdapterRegistration] = MappingProxyType({
    item.family: item for item in _REGISTRATIONS
})
if tuple(FAMILY_ADAPTER_REGISTRY) != FROZEN_PREDICTIVE_FAMILIES:
    raise ContractError("family adapter registry differs from the frozen predictive inventory")


def registered_family_adapters() -> tuple[FamilyAdapterRegistration, ...]:
    return tuple(FAMILY_ADAPTER_REGISTRY[family] for family in FROZEN_PREDICTIVE_FAMILIES)


def family_adapter_registry_record() -> dict[str, Any]:
    rows = [item.to_dict() for item in registered_family_adapters()]
    return {
        "schema_version": "intraday_ml_family_adapter_registry_v1",
        "static": True,
        "scheduler_count": 1,
        "family_count": len(rows),
        "families": rows,
        "registry_logical_hash": logical_hash(rows),
    }


@dataclass(frozen=True)
class TaskInvocation:
    """One scheduler-ready invocation with no authority to dispatch children."""

    task: TaskSpec
    function: Callable[..., Any]
    args: tuple[Any, ...] = ()
    kwargs: Mapping[str, Any] | None = None
    adapter_api_version: str = ""
    uses_nested_scheduler: bool = False

    def validate(self) -> None:
        registration = FAMILY_ADAPTER_REGISTRY.get(self.task.family)
        if registration is None:
            raise ContractError(f"task family is not registered: {self.task.family}")
        if not callable(self.function) or self.uses_nested_scheduler:
            raise ContractError("family task invocation must be a scheduler-free callable")
        if self.adapter_api_version != registration.api_version:
            raise ContractError("family task invocation API version differs from registration")


@dataclass(frozen=True)
class UnifiedExecutionPlan:
    """Complete static task inventory and its one-to-one invocations."""

    graph: TaskGraph
    invocations: Mapping[str, TaskInvocation]
    expected_families: tuple[str, ...]

    def __post_init__(self) -> None:
        frozen = MappingProxyType(dict(self.invocations))
        object.__setattr__(self, "invocations", frozen)
        object.__setattr__(self, "expected_families", tuple(self.expected_families))
        if set(frozen) != set(self.graph.task_ids):
            raise ContractError("unified invocation inventory differs from task DAG")
        if tuple(task.order for task in self.graph.tasks) != tuple(range(self.graph.total_units)):
            raise ContractError("unified task inventory order must be dense and static")
        actual_families = tuple(dict.fromkeys(task.family for task in self.graph.tasks))
        if actual_families != self.expected_families:
            raise ContractError("unified task family inventory/order differs")
        if any(family not in FAMILY_ADAPTER_REGISTRY for family in self.expected_families):
            raise ContractError("unified task plan contains an unregistered family")
        for task_id, invocation in frozen.items():
            if invocation.task != self.graph.task(task_id):
                raise ContractError("unified invocation TaskSpec differs from DAG")
            invocation.validate()

    def inventory_record(self) -> dict[str, Any]:
        return {
            "schema_version": "intraday_ml_unified_task_inventory_v1",
            "static": True,
            "scheduler_count": 1,
            "family_order": list(self.expected_families),
            "family_registry_logical_hash": family_adapter_registry_record()["registry_logical_hash"],
            "task_graph": self.graph.inventory_record(),
        }


def build_unified_execution_plan(
    invocations: Sequence[TaskInvocation],
    *,
    expected_families: Sequence[str] = FROZEN_PREDICTIVE_FAMILIES,
) -> UnifiedExecutionPlan:
    """Reindex family-local inventories once, before launching any worker."""

    supplied = tuple(invocations)
    if not supplied:
        raise ContractError("unified task invocation inventory is empty")
    expected = tuple(str(item) for item in expected_families)
    if len(set(expected)) != len(expected):
        raise ContractError("expected family inventory is duplicated")
    order = {family: index for index, family in enumerate(expected)}
    if any(item.task.family not in order for item in supplied):
        raise ContractError("unified task invocation family is unexpected")
    grouped = sorted(
        enumerate(supplied),
        key=lambda item: (order[item[1].task.family], item[1].task.order, item[0]),
    )
    normalized: list[TaskInvocation] = []
    for dense_order, (_, invocation) in enumerate(grouped):
        invocation.validate()
        task = replace(invocation.task, order=dense_order)
        normalized.append(replace(invocation, task=task))
    graph = TaskGraph(tuple(item.task for item in normalized))
    return UnifiedExecutionPlan(
        graph,
        {item.task.task_id: item for item in normalized},
        expected,
    )


def _result_declares_failure(value: Any) -> bool:
    status = value.get("status") if isinstance(value, Mapping) else getattr(value, "status", None)
    return status is not None and str(status).lower() in {
        "fail", "failed", "error", "oom", "terminated", "incomplete",
    }


def _value_sha256(value: Any) -> str:
    return hashlib.sha256(pickle.dumps(value, protocol=5)).hexdigest()


def _publish_family(
    output_root: Path,
    family: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    business_revision: str,
) -> dict[str, Any]:
    family_root = output_root / "families" / family
    result_path = family_root / "FAMILY_RESULT.json"
    if result_path.exists():
        raise ContractError(f"family result already exists: {family}")
    payload = {
        "schema_version": "intraday_ml_family_result_v1",
        "status": "complete",
        "family": family,
        "business_run_revision": business_revision,
        "task_count": len(rows),
        "tasks": list(rows),
        "restricted_label_roles_opened": [],
        "eligible_as_parent": False,
        "parent_eligibility": "pending_unified_validator",
        "atomic_publish": True,
    }
    digest = atomic_write_json(result_path, payload)
    return {
        "family": family,
        "path": str(result_path.resolve()),
        "sha256": digest,
        "task_count": len(rows),
    }


@dataclass(frozen=True)
class UnifiedExecutionResult:
    status: str
    business_revision: str
    task_count: int
    family_results: tuple[Mapping[str, Any], ...]
    inventory_path: Path
    result_path: Path
    scheduler_contract: Mapping[str, Any]
    scheduler_events: tuple[Mapping[str, Any], ...]
    task_values: Mapping[str, Any]


def run_unified_family_execution(
    plan: UnifiedExecutionPlan,
    stage_contract: Mapping[str, Any],
    *,
    output_root: Path,
    scratch_root: Path,
    business_revision: str,
    retry_limit: int = 1,
    event_callback: Callable[[str, ScheduledTask, Mapping[str, Any]], None] | None = None,
) -> UnifiedExecutionResult:
    """Run the full plan once and publish Development only after every family."""

    output_root = Path(output_root)
    scratch_root = Path(scratch_root)
    policy = stage_contract.get("family_policy", {})
    if isinstance(policy, Mapping) and policy.get("excluded_families"):
        excluded = set(str(item) for item in policy["excluded_families"])
        unexpected = [task.task_id for task in plan.graph.tasks if task.family in excluded]
        if unexpected:
            raise ContractError(
                f"excluded-family tasks reached unified publication: {unexpected}"
            )
    if output_root.exists() or scratch_root.exists():
        raise ContractError("unified output and scratch roots must both be absent")
    if not business_revision:
        raise ContractError("unified execution business revision is empty")
    output_root.mkdir(parents=True)
    scratch_root.mkdir(parents=True)
    inventory_path = output_root / "UNIFIED_TASK_INVENTORY.json"
    atomic_write_json(inventory_path, plan.inventory_record())
    scheduler = ResourceScheduler(stage_contract, retry_limit=retry_limit)
    scheduled = tuple(
        ScheduledTask(
            task_id=task.task_id,
            family=task.family,
            request=task.resource_request,
            function=plan.invocations[task.task_id].function,
            args=plan.invocations[task.task_id].args,
            kwargs=plan.invocations[task.task_id].kwargs,
            estimated_cost=task.estimated_cost,
            dependencies=task.dependencies,
            max_concurrency=task.max_concurrency,
            task_spec=task,
        )
        for task in plan.graph.tasks
    )
    published: list[dict[str, Any]] = []
    try:
        completed = scheduler.run(scheduled, event_callback=event_callback)
        failed = [item.task_id for item in completed if _result_declares_failure(item.value)]
        if failed:
            raise ContractError(f"family tasks returned terminal failure outcomes: {failed}")
        reducer: DeterministicReducer[ScheduledResult] = DeterministicReducer(plan.graph)
        for item in completed:
            reducer.add(item.task_id, item, shard_sha256=_value_sha256(item.value))
        ordered = reducer.ordered_items()
        for family in plan.expected_families:
            family_rows = [
                {
                    "task_id": task.task_id,
                    "attempts": item.attempts,
                    "wall_seconds": item.wall_seconds,
                    "value_sha256": _value_sha256(item.value),
                }
                for task, item in ordered if task.family == family
            ]
            expected_ids = [task.task_id for task in plan.graph.tasks if task.family == family]
            if [item["task_id"] for item in family_rows] != expected_ids:
                raise ContractError(f"family completion inventory differs: {family}")
            published.append(_publish_family(
                output_root, family, family_rows,
                business_revision=business_revision,
            ))
        result_path = output_root / "DEVELOPMENT_RESULT.json"
        result = {
            "schema_version": "intraday_ml_unified_development_result_v1",
            "status": "complete",
            "development_complete": True,
            "business_run_revision": business_revision,
            "task_count": plan.graph.total_units,
            "family_count": len(published),
            "family_order": list(plan.expected_families),
            "family_results": published,
            "task_inventory_path": str(inventory_path.resolve()),
            "task_inventory_sha256": sha256_file(inventory_path),
            "deterministic_reduction": reducer.provenance_record(),
            "resource_scheduler": scheduler.contract_record(),
            "restricted_label_roles_opened": [],
            "validator_passed": False,
            "eligible_as_parent": False,
            "parent_eligibility": "pending_external_validator",
            "partial_completion_is_development_complete": False,
        }
        atomic_write_json(result_path, result)
        return UnifiedExecutionResult(
            "complete", business_revision, plan.graph.total_units,
            tuple(published), inventory_path, result_path,
            scheduler.contract_record(), tuple(scheduler.events),
            {item.task_id: item.value for item in completed},
        )
    except BaseException as exc:
        failure_path = output_root / "DEVELOPMENT_FAILURE.json"
        atomic_write_json(failure_path, {
            "schema_version": "intraday_ml_unified_development_failure_v1",
            "status": "failed",
            "development_complete": False,
            "eligible_as_parent": False,
            "business_run_revision": business_revision,
            "error_type": type(exc).__name__,
            "error": str(exc),
            "task_inventory_path": str(inventory_path.resolve()),
            "task_inventory_sha256": sha256_file(inventory_path),
            "family_results_published": published,
            "restricted_label_roles_opened": [],
        })
        raise
