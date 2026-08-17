"""Fail-closed Open5m total-only machine-learning research domain."""

from .contracts import (
    ContractError,
    StepReview,
    canonical_json_bytes,
    logical_hash,
    load_contract_bundle,
    load_no_rf_contract_bundle,
    load_no_rf_runtime_contract_bundle,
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
from .family_execution import (
    FAMILY_ADAPTER_REGISTRY,
    FROZEN_PREDICTIVE_FAMILIES,
    TaskInvocation,
    UnifiedExecutionPlan,
    build_unified_execution_plan,
    run_unified_family_execution,
)

__all__ = [
    "ContractError",
    "StepReview",
    "canonical_json_bytes",
    "logical_hash",
    "load_contract_bundle",
    "load_no_rf_contract_bundle",
    "load_no_rf_runtime_contract_bundle",
    "DeterministicReducer",
    "ExecutionContext",
    "FamilyAdapter",
    "FamilyResourcePolicy",
    "ResourceRequest",
    "TaskGraph",
    "TaskShard",
    "TaskSpec",
    "FAMILY_ADAPTER_REGISTRY",
    "FROZEN_PREDICTIVE_FAMILIES",
    "TaskInvocation",
    "UnifiedExecutionPlan",
    "build_unified_execution_plan",
    "run_unified_family_execution",
]
