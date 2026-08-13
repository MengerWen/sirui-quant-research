"""Static immutable task inventories and deterministic DAG operations."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

from .contracts import ContractError, logical_hash
from .execution_contracts import TaskSpec


@dataclass(frozen=True)
class TaskGraph:
    """A validated DAG whose task count and reduction order cannot grow."""

    tasks: tuple[TaskSpec, ...]
    _by_id: Mapping[str, TaskSpec] = field(init=False, repr=False, compare=False)
    _topological_ids: tuple[str, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        tasks = tuple(self.tasks)
        object.__setattr__(self, "tasks", tasks)
        if not tasks:
            raise ContractError("task inventory must be nonempty")
        by_id = {task.task_id: task for task in tasks}
        if len(by_id) != len(tasks):
            raise ContractError("task inventory IDs must be unique")
        orders = [task.order for task in tasks]
        if len(set(orders)) != len(orders):
            raise ContractError("task inventory order must be unique")
        missing = {
            dependency
            for task in tasks
            for dependency in task.dependencies
            if dependency not in by_id
        }
        if missing:
            raise ContractError(f"task dependency is absent from inventory: {sorted(missing)}")
        object.__setattr__(self, "_by_id", MappingProxyType(by_id))
        object.__setattr__(self, "_topological_ids", self._topological_order())

    def _topological_order(self) -> tuple[str, ...]:
        indegree = {task.task_id: len(task.dependencies) for task in self.tasks}
        children: dict[str, list[str]] = {task.task_id: [] for task in self.tasks}
        for task in self.tasks:
            for dependency in task.dependencies:
                children[dependency].append(task.task_id)
        ready = sorted(
            (task for task in self.tasks if indegree[task.task_id] == 0),
            key=lambda task: (task.order, task.task_id),
        )
        ordered: list[str] = []
        while ready:
            task = ready.pop(0)
            ordered.append(task.task_id)
            for child_id in children[task.task_id]:
                indegree[child_id] -= 1
                if indegree[child_id] == 0:
                    ready.append(self._by_id[child_id])
            ready.sort(key=lambda item: (item.order, item.task_id))
        if len(ordered) != len(self.tasks):
            raise ContractError("task dependency graph contains a cycle")
        return tuple(ordered)

    @property
    def total_units(self) -> int:
        return len(self.tasks)

    @property
    def total_estimated_cost(self) -> float:
        return float(sum(task.estimated_cost for task in self.tasks))

    @property
    def task_ids(self) -> tuple[str, ...]:
        return tuple(task.task_id for task in sorted(self.tasks, key=lambda item: item.order))

    def task(self, task_id: str) -> TaskSpec:
        try:
            return self._by_id[task_id]
        except KeyError as exc:
            raise ContractError(f"unknown task identity: {task_id}") from exc

    def topological(self) -> tuple[TaskSpec, ...]:
        return tuple(self._by_id[task_id] for task_id in self._topological_ids)

    def ready(
        self,
        completed: Iterable[str],
        active: Iterable[str] = (),
        failed: Iterable[str] = (),
    ) -> tuple[TaskSpec, ...]:
        """Return dispatchable tasks in deterministic LPT/cost priority."""

        completed_ids, active_ids, failed_ids = set(completed), set(active), set(failed)
        unknown = (completed_ids | active_ids | failed_ids) - set(self._by_id)
        if unknown:
            raise ContractError(f"unknown task state identity: {sorted(unknown)}")
        ready = [
            task for task in self.tasks
            if task.task_id not in completed_ids | active_ids | failed_ids
            and set(task.dependencies).issubset(completed_ids)
        ]
        return tuple(sorted(ready, key=lambda task: (-task.estimated_cost, task.order, task.task_id)))

    def inventory_record(self) -> dict[str, Any]:
        ordered = [task.to_dict() for task in sorted(self.tasks, key=lambda item: item.order)]
        return {
            "schema_version": "intraday_ml_task_inventory_v1",
            "static": True,
            "total_units": self.total_units,
            "total_estimated_cost": self.total_estimated_cost,
            "tasks": ordered,
            "inventory_logical_hash": logical_hash(ordered),
        }


def build_task_graph(tasks: Sequence[TaskSpec]) -> TaskGraph:
    """Freeze a one-shot sequence into a validated task graph."""

    return TaskGraph(tuple(tasks))
