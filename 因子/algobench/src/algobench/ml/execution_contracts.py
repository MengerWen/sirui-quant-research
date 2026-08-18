"""Immutable contracts shared by every intraday ML execution stage.

The objects in this module describe work; they never execute a model.  Keeping
the description separate from dispatch is what makes retries, scheduling and
reduction unable to change the scientific identity of a task.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, ClassVar, Mapping, Protocol, Sequence, runtime_checkable

from .contracts import ContractError, logical_hash


class FrozenMapping(Mapping[str, Any]):
    """Small immutable mapping that remains safe to send to process workers."""

    def __init__(self, values: Mapping[str, Any]) -> None:
        self._values = dict(values)

    def __getitem__(self, key: str) -> Any:
        return self._values[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __reduce__(self):
        return (type(self), (self._values,))


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return FrozenMapping({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, set):
        return tuple(sorted((_freeze(item) for item in value), key=repr))
    return value


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


@dataclass(frozen=True)
class ResourceRequest:
    """Three independent token requests consumed by exactly one scheduler."""

    cpu_tokens: int
    memory_bytes: int
    gpu_tokens: int = 0

    def validate(self) -> None:
        if (
            not isinstance(self.cpu_tokens, int) or isinstance(self.cpu_tokens, bool)
            or not isinstance(self.memory_bytes, int) or isinstance(self.memory_bytes, bool)
            or not isinstance(self.gpu_tokens, int) or isinstance(self.gpu_tokens, bool)
            or self.cpu_tokens <= 0 or self.memory_bytes <= 0 or self.gpu_tokens not in {0, 1}
        ):
            raise ContractError("scheduler resource request is invalid")

    def to_dict(self) -> dict[str, int]:
        return {
            "cpu_tokens": self.cpu_tokens,
            "memory_bytes": self.memory_bytes,
            "gpu_tokens": self.gpu_tokens,
        }


@dataclass(frozen=True)
class FamilyResourcePolicy:
    """Frozen per-family dispatch class, including its concurrency ceiling."""

    request: ResourceRequest
    max_concurrency: int
    estimated_cost: float
    shared_matrix_seconds: float = 0.0
    shared_incremental_seconds_per_base: float = 0.0
    shared_group_base_count: int = 0
    ae_dimension_seconds: tuple[tuple[int, float], ...] = ()
    shared_binary_load_seconds: float = 0.0

    def validate(self) -> None:
        self.request.validate()
        if (
            not isinstance(self.max_concurrency, int)
            or isinstance(self.max_concurrency, bool)
            or self.max_concurrency <= 0
            or not math.isfinite(self.estimated_cost)
            or self.estimated_cost <= 0
            or not math.isfinite(self.shared_matrix_seconds)
            or self.shared_matrix_seconds < 0
            or not math.isfinite(self.shared_incremental_seconds_per_base)
            or self.shared_incremental_seconds_per_base < 0
            or not isinstance(self.shared_group_base_count, int)
            or isinstance(self.shared_group_base_count, bool)
            or self.shared_group_base_count < 0
            or bool(self.shared_group_base_count)
            != bool(
                self.shared_matrix_seconds
                and self.shared_incremental_seconds_per_base
            )
            or any(
                dimension not in {5, 10, 20, 40}
                or not math.isfinite(seconds) or seconds <= 0
                for dimension, seconds in self.ae_dimension_seconds
            )
            or len({dimension for dimension, _ in self.ae_dimension_seconds})
            != len(self.ae_dimension_seconds)
            or not math.isfinite(self.shared_binary_load_seconds)
            or self.shared_binary_load_seconds < 0
        ):
            raise ContractError("family resource policy is invalid")


_LEGACY_DEFAULT_POLICY = FamilyResourcePolicy(ResourceRequest(1, 4 * 1024**3), 12, 4.0)
LEGACY_FAMILY_RESOURCE_POLICIES: Mapping[str, FamilyResourcePolicy] = MappingProxyType({
    "raw_ridge": FamilyResourcePolicy(ResourceRequest(1, 4 * 1024**3), 10, 4.0),
    "raw_lasso": FamilyResourcePolicy(ResourceRequest(1, 4 * 1024**3), 10, 4.0),
    "raw_elastic_net": FamilyResourcePolicy(ResourceRequest(1, 4 * 1024**3), 10, 4.0),
    "pspline_gam": FamilyResourcePolicy(ResourceRequest(1, 16 * 1024**3), 1, 16.0),
    "ae_ridge": FamilyResourcePolicy(ResourceRequest(1, 8 * 1024**3), 1, 14.0),
    "raw_plus_ae_ridge": FamilyResourcePolicy(ResourceRequest(1, 8 * 1024**3), 1, 14.0),
    "random_forest": FamilyResourcePolicy(ResourceRequest(1, 6 * 1024**3), 12, 10.0),
    "lightgbm": FamilyResourcePolicy(ResourceRequest(1, 6 * 1024**3), 4, 9.0),
    "xgboost": FamilyResourcePolicy(ResourceRequest(1, 6 * 1024**3), 4, 9.0),
})

RESOURCE_CALIBRATION_ENV = "ALGOBENCH_ML_RESOURCE_CALIBRATION"
RESOURCE_CALIBRATION_SHA256_ENV = "ALGOBENCH_ML_RESOURCE_CALIBRATION_SHA256"


@lru_cache(maxsize=4)
def _load_calibrated_resource_policies(
    path_text: str, expected_sha256: str,
) -> Mapping[str, FamilyResourcePolicy]:
    path = Path(path_text).resolve()
    raw = path.read_bytes()
    observed_sha256 = hashlib.sha256(raw).hexdigest()
    if expected_sha256 and observed_sha256 != expected_sha256:
        raise ContractError("resource-calibration artifact hash differs")
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ContractError("resource-calibration artifact is invalid JSON") from exc
    if (
        not isinstance(document, Mapping)
        or document.get("schema_version") != "intraday_ml_resource_calibration_v2"
        or document.get("status") != "pass"
        or document.get("synthetic_or_sampled_data_used") is not False
    ):
        raise ContractError("resource calibration is not an admitted real-data artifact")
    rows = document.get("families")
    if not isinstance(rows, Mapping):
        raise ContractError("resource calibration has no family policy mapping")
    policies: dict[str, FamilyResourcePolicy] = {}
    for family, row in rows.items():
        if not isinstance(row, Mapping):
            raise ContractError("resource calibration family row is malformed")
        try:
            policy = FamilyResourcePolicy(
                ResourceRequest(
                    int(row["cpu_tokens"]), int(row["memory_token_bytes"]),
                    int(row["gpu_tokens"]),
                ),
                int(row["max_concurrency"]),
                float(row["measured_heaviest_unit_seconds"]),
                float(row.get("shared_matrix_seconds", 0.0)),
                float(row.get("shared_incremental_seconds_per_base", 0.0)),
                int(row.get("shared_group_base_count", 0)),
                tuple(sorted(
                    (int(dimension), float(seconds))
                    for dimension, seconds in row.get(
                        "measured_seconds_by_latent_dimension", {}
                    ).items()
                )),
                float(row.get("shared_binary_load_seconds", 0.0)),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ContractError("resource calibration family fields are incomplete") from exc
        policy.validate()
        policies[str(family)] = policy
    return MappingProxyType(policies)


def _active_resource_policies() -> Mapping[str, FamilyResourcePolicy] | None:
    path = os.environ.get(RESOURCE_CALIBRATION_ENV, "")
    if not path:
        return None
    return _load_calibrated_resource_policies(
        path, os.environ.get(RESOURCE_CALIBRATION_SHA256_ENV, ""),
    )


def family_resource_policy(family: str) -> FamilyResourcePolicy:
    calibrated = _active_resource_policies()
    if calibrated is None:
        # Retained only for terminated-study audit compatibility and unit tests.
        policy = LEGACY_FAMILY_RESOURCE_POLICIES.get(family, _LEGACY_DEFAULT_POLICY)
    else:
        if family not in calibrated:
            raise ContractError(f"calibrated resource policy is absent for {family}")
        policy = calibrated[family]
    policy.validate()
    return policy


def resource_policy_source_record() -> Mapping[str, Any]:
    path = os.environ.get(RESOURCE_CALIBRATION_ENV, "")
    return {
        "source": "real_data_calibration_v2" if path else "legacy_v1_audit_default",
        "path": str(Path(path).resolve()) if path else None,
        "sha256": os.environ.get(RESOURCE_CALIBRATION_SHA256_ENV) if path else None,
    }


def cohort_resource_policy(families: Sequence[str]) -> FamilyResourcePolicy:
    """Return the strictest immutable policy for a cache-sharing family cohort."""

    if not families:
        raise ContractError("family cohort is empty")
    policies = tuple(family_resource_policy(str(family)) for family in families)
    request = ResourceRequest(
        max(item.request.cpu_tokens for item in policies),
        max(item.request.memory_bytes for item in policies),
        max(item.request.gpu_tokens for item in policies),
    )
    return FamilyResourcePolicy(
        request=request,
        max_concurrency=min(item.max_concurrency for item in policies),
        estimated_cost=max(item.estimated_cost for item in policies),
        shared_matrix_seconds=max(item.shared_matrix_seconds for item in policies),
        shared_incremental_seconds_per_base=max(
            item.shared_incremental_seconds_per_base for item in policies
        ),
        shared_group_base_count=max(item.shared_group_base_count for item in policies),
        ae_dimension_seconds=max(
            (item.ae_dimension_seconds for item in policies), key=len,
        ),
        shared_binary_load_seconds=max(
            item.shared_binary_load_seconds for item in policies
        ),
    )


@dataclass(frozen=True)
class TaskSpec:
    """Complete immutable identity and resource description of one task.

    ``task_id`` and ``order`` are assigned while building the inventory.  A
    retry receives the same instance, so it cannot alter identity, seed or
    reduction order.
    """

    task_id: str
    stage: str
    family: str
    selection_context: Any
    outer_fold: str | None
    inner_fold: str | None
    H: int | None
    base_config: Any
    base_config_path: str | None
    seed: int
    checkpoint_group: str | None
    input_hashes: Mapping[str, str]
    dependencies: tuple[str, ...]
    resource_request: ResourceRequest
    estimated_cost: float
    producer_revision: str
    candidate: str = ""
    order: int = 0
    max_concurrency: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "selection_context", _freeze(self.selection_context))
        object.__setattr__(self, "base_config", _freeze(self.base_config))
        object.__setattr__(
            self, "input_hashes",
            FrozenMapping({str(key): str(value) for key, value in self.input_hashes.items()}),
        )
        object.__setattr__(self, "dependencies", tuple(str(item) for item in self.dependencies))
        self.validate()

    @property
    def candidate_id(self) -> str:
        return self.candidate

    @property
    def half_life_H(self) -> int | None:
        return self.H

    def validate(self) -> None:
        if not self.task_id or not self.stage or not self.family or not self.producer_revision:
            raise ContractError("task identity is incomplete")
        if not isinstance(self.seed, int) or isinstance(self.seed, bool):
            raise ContractError("task seed is invalid")
        if self.H is not None and (
            not isinstance(self.H, int) or isinstance(self.H, bool) or self.H <= 0
        ):
            raise ContractError("task H is invalid")
        if self.task_id in self.dependencies or len(set(self.dependencies)) != len(self.dependencies):
            raise ContractError("task dependencies are invalid")
        if not self.input_hashes or any(not key or not value for key, value in self.input_hashes.items()):
            raise ContractError("task input hashes are incomplete")
        if not math.isfinite(self.estimated_cost) or self.estimated_cost <= 0:
            raise ContractError("task estimated cost is invalid")
        if not isinstance(self.order, int) or isinstance(self.order, bool) or self.order < 0:
            raise ContractError("task inventory order is invalid")
        if self.max_concurrency is not None and (
            not isinstance(self.max_concurrency, int)
            or isinstance(self.max_concurrency, bool)
            or self.max_concurrency <= 0
        ):
            raise ContractError("task family max concurrency is invalid")
        self.resource_request.validate()

    def identity_payload(self) -> dict[str, Any]:
        """Return all scientific identity fields, excluding dispatch metadata."""

        return {
            "stage": self.stage,
            "family": self.family,
            "selection_context": _plain(self.selection_context),
            "outer_fold": self.outer_fold,
            "inner_fold": self.inner_fold,
            "H": self.H,
            "base_config": _plain(self.base_config),
            "base_config_path": self.base_config_path,
            "seed": self.seed,
            "checkpoint_group": self.checkpoint_group,
            "input_hashes": dict(self.input_hashes),
            "dependencies": list(self.dependencies),
            "producer_revision": self.producer_revision,
            "candidate": self.candidate,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            **self.identity_payload(),
            "resource_request": self.resource_request.to_dict(),
            "estimated_cost": self.estimated_cost,
            "order": self.order,
            "max_concurrency": self.max_concurrency,
        }


def make_task_spec(*, order: int, **fields: Any) -> TaskSpec:
    """Build a TaskSpec whose ID is a hash of its immutable scientific fields."""

    identity = {
        key: _plain(value)
        for key, value in fields.items()
        if key not in {"resource_request", "estimated_cost", "max_concurrency"}
    }
    task_id = logical_hash(identity)
    return TaskSpec(task_id=task_id, order=order, **fields)


@dataclass(frozen=True)
class ExecutionContext:
    """Stable, adapter-facing paths and read-only stage metadata."""

    output_root: Path
    scratch_root: Path
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadata", _freeze(self.metadata))


@runtime_checkable
class FamilyAdapter(Protocol):
    """Versioned API implemented by family-specific execution adapters."""

    API_VERSION: ClassVar[str]
    family: str

    def execute(self, task: TaskSpec, context: ExecutionContext) -> Any:
        ...


@dataclass(frozen=True)
class FunctionFamilyAdapter:
    """Small stable adapter for existing top-level worker callables."""

    family: str
    function: Callable[[TaskSpec, ExecutionContext], Any]
    API_VERSION: ClassVar[str] = "intraday_ml_family_adapter_v1"

    def execute(self, task: TaskSpec, context: ExecutionContext) -> Any:
        if task.family != self.family:
            raise ContractError("family adapter/task identity differs")
        return self.function(task, context)
