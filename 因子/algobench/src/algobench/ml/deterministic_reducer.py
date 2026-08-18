"""Atomic task shards and completion-order-independent reduction."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Generic, Mapping, TypeVar

from .artifacts import atomic_write_json, sha256_file
from .contracts import ContractError, logical_hash
from .execution_contracts import TaskSpec
from .task_graph import TaskGraph


T = TypeVar("T")
R = TypeVar("R")


@dataclass(frozen=True)
class TaskShard:
    task_id: str
    root: Path
    manifest_path: Path
    manifest_sha256: str
    files: Mapping[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "files", MappingProxyType(dict(self.files)))


def _task_spec_hash(task: TaskSpec) -> str:
    return logical_hash(task.to_dict())


def commit_task_shard(
    root: Path,
    task: TaskSpec,
    *,
    result: Mapping[str, Any] | None = None,
) -> TaskShard:
    """Publish a shard atomically by writing its completion manifest last.

    Files may be produced incrementally inside ``root``.  They are invisible to
    reducers until the atomically replaced ``SHARD_COMPLETE.json`` exists and
    every declared hash verifies.  A killed worker therefore leaves only an
    interrupted, ineligible directory.
    """

    root = Path(root)
    if not root.is_dir():
        raise ContractError(f"task shard root is absent: {root}")
    manifest_path = root / "SHARD_COMPLETE.json"
    files = {
        path.relative_to(root).as_posix(): sha256_file(path)
        for path in sorted(root.rglob("*"), key=lambda item: item.as_posix())
        if path.is_file()
        and path != manifest_path
        and not path.name.startswith(".")
        and not path.name.endswith(".tmp")
    }
    if not files:
        raise ContractError("task shard has no completed files")
    payload = {
        "schema_version": "intraday_ml_task_shard_v1",
        "status": "complete",
        "eligible_for_reduction": True,
        "task_id": task.task_id,
        "task_spec_logical_hash": _task_spec_hash(task),
        "producer_revision": task.producer_revision,
        "files": files,
        "result": dict(result or {}),
    }
    digest = atomic_write_json(manifest_path, payload)
    return TaskShard(task.task_id, root, manifest_path, digest, files)


def load_task_shard(
    root: Path, task: TaskSpec, *, required_files: tuple[str, ...] | None = None,
) -> TaskShard:
    """Load a complete identity-matching shard and verify consumed files.

    ``required_files=None`` retains the full audit verification.  Reducers that
    consume only metadata may name that metadata file and avoid re-reading a
    large score payload that a later OOF reducer will verify before use.
    """

    import json

    root = Path(root)
    manifest_path = root / "SHARD_COMPLETE.json"
    if not manifest_path.is_file():
        raise ContractError("interrupted task shard is not eligible for reduction or parent use")
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ContractError("task shard completion manifest is unreadable") from exc
    required = {
        "schema_version", "status", "eligible_for_reduction", "task_id",
        "task_spec_logical_hash", "producer_revision", "files", "result",
    }
    if (
        not isinstance(payload, Mapping)
        or set(payload) != required
        or payload["schema_version"] != "intraday_ml_task_shard_v1"
        or payload["status"] != "complete"
        or payload["eligible_for_reduction"] is not True
        or payload["task_id"] != task.task_id
        or payload["task_spec_logical_hash"] != _task_spec_hash(task)
        or payload["producer_revision"] != task.producer_revision
        or not isinstance(payload["files"], Mapping)
        or not payload["files"]
    ):
        raise ContractError("task shard completion identity differs")
    files = {str(name): str(digest) for name, digest in payload["files"].items()}
    selected = files if required_files is None else {
        relative: files[relative] for relative in required_files
        if relative in files
    }
    if required_files is not None and set(selected) != set(required_files):
        raise ContractError("required task shard file is absent")
    for relative, digest in selected.items():
        path = root / relative
        try:
            path.resolve().relative_to(root.resolve())
        except ValueError as exc:
            raise ContractError("task shard contains an escaping path") from exc
        if not path.is_file() or sha256_file(path) != digest:
            raise ContractError(f"task shard file hash differs: {relative}")
    return TaskShard(task.task_id, root, manifest_path, sha256_file(manifest_path), files)


def write_json_task_shard(root: Path, task: TaskSpec, payload: Mapping[str, Any]) -> TaskShard:
    """Convenience helper for a one-file atomic JSON task shard."""

    root.mkdir(parents=True, exist_ok=True)
    atomic_write_json(root / "payload.json", dict(payload))
    return commit_task_shard(root, task, result={"payload": "payload.json"})


class DeterministicReducer(Generic[T]):
    """Collect arbitrary completion order, expose immutable inventory order."""

    def __init__(self, graph: TaskGraph) -> None:
        self.graph = graph
        self._values: dict[str, T] = {}
        self._hashes: dict[str, str] = {}

    def add(self, task_id: str, value: T, *, shard_sha256: str) -> None:
        self.graph.task(task_id)
        if task_id in self._values:
            raise ContractError(f"task result was completed more than once: {task_id}")
        if not shard_sha256:
            raise ContractError("task result shard hash is absent")
        self._values[task_id] = value
        self._hashes[task_id] = str(shard_sha256)

    @property
    def complete(self) -> bool:
        return set(self._values) == set(self.graph.task_ids)

    def ordered_items(self) -> tuple[tuple[TaskSpec, T], ...]:
        missing = set(self.graph.task_ids) - set(self._values)
        if missing:
            raise ContractError(f"deterministic reduction is missing tasks: {sorted(missing)}")
        return tuple(
            (self.graph.task(task_id), self._values[task_id])
            for task_id in self.graph.task_ids
        )

    def reduce(self, reducer: Callable[[tuple[tuple[TaskSpec, T], ...]], R]) -> R:
        return reducer(self.ordered_items())

    def provenance_record(self) -> dict[str, Any]:
        self.ordered_items()
        ordered = [
            {"task_id": task_id, "shard_sha256": self._hashes[task_id]}
            for task_id in self.graph.task_ids
        ]
        return {
            "schema_version": "intraday_ml_deterministic_reduction_v1",
            "inventory_logical_hash": self.graph.inventory_record()["inventory_logical_hash"],
            "ordered_shards": ordered,
            "ordered_shards_logical_hash": logical_hash(ordered),
        }
