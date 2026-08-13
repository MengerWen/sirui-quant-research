"""Fail-closed Open5m total-only machine-learning research domain."""

from .contracts import (
    ContractError,
    StepReview,
    canonical_json_bytes,
    logical_hash,
    load_contract_bundle,
)
from .deterministic_reducer import DeterministicReducer, TaskShard
from .execution_contracts import (
    ExecutionContext,
    FamilyAdapter,
    FamilyResourcePolicy,
    ResourceRequest,
    TaskSpec,
)
from .task_graph import TaskGraph

__all__ = [
    "ContractError",
    "StepReview",
    "canonical_json_bytes",
    "logical_hash",
    "load_contract_bundle",
    "DeterministicReducer",
    "ExecutionContext",
    "FamilyAdapter",
    "FamilyResourcePolicy",
    "ResourceRequest",
    "TaskGraph",
    "TaskShard",
    "TaskSpec",
]
