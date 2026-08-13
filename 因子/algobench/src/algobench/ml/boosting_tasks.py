"""Family-local immutable tasks for tree and boosting checkpoint groups.

This module deliberately stops at the shared scheduler boundary.  It describes
one scientific fit unit and attaches LPT metadata; it does not dispatch work or
register anything in the Development entrypoint.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Sequence

from .contracts import ContractError, logical_hash
from .execution_contracts import family_resource_policy, make_task_spec
from .model_adapters import PredictiveCandidate, checkpoint_group_key
from .task_graph import TaskGraph


BOOSTING_FAMILIES = (
    "regression_tree", "adaboost", "hist_gbrt", "lightgbm", "xgboost",
)

_FROZEN_CHECKPOINTS: Mapping[str, tuple[int | None, ...]] = {
    "regression_tree": (None,),
    "adaboost": (100, 300, 600),
    "hist_gbrt": (100, 300, 600, 1000),
    "lightgbm": (200, 500, 1000),
    "xgboost": (200, 500, 1000),
}


@dataclass(frozen=True)
class BoostingTaskContext:
    """Read-only identity and dispatch sizing for one fit context/fold."""

    context_id: str
    inner_fold: str | None
    selection_context: Mapping[str, Any]
    input_hashes: Mapping[str, str]
    estimated_rows: int = 1

    def __post_init__(self) -> None:
        if not self.context_id:
            raise ContractError("boosting task context id is empty")
        if self.inner_fold is not None and not self.inner_fold:
            raise ContractError("boosting inner fold id is empty")
        if not self.input_hashes or any(
            not str(key) or not str(value) for key, value in self.input_hashes.items()
        ):
            raise ContractError("boosting task context input hashes are incomplete")
        if (
            not isinstance(self.estimated_rows, int)
            or isinstance(self.estimated_rows, bool)
            or self.estimated_rows <= 0
        ):
            raise ContractError("boosting task estimated row count is invalid")


def _validate_candidate(candidate: PredictiveCandidate) -> None:
    if candidate.family not in BOOSTING_FAMILIES:
        raise ContractError(f"candidate is outside boosting adapter scope: {candidate.family}")
    if candidate.checkpoint not in _FROZEN_CHECKPOINTS[candidate.family]:
        raise ContractError(
            f"candidate checkpoint is outside the frozen {candidate.family} table"
        )
    if candidate.half_life <= 0 or not candidate.base_id or not candidate.candidate_id:
        raise ContractError("boosting candidate identity is incomplete")


def group_boosting_candidates(
    candidates: Sequence[PredictiveCandidate],
) -> tuple[tuple[PredictiveCandidate, ...], ...]:
    """Group only candidates that differ by a preregistered checkpoint.

    Dict insertion order retains the frozen candidate inventory order.  Within
    a group, checkpoint order must also match candidate order so a later
    reducer cannot silently reorder candidate identity.
    """

    if not candidates:
        raise ContractError("boosting candidate inventory is empty")
    grouped: dict[tuple[object, ...], list[PredictiveCandidate]] = {}
    ids: set[str] = set()
    orders: set[int] = set()
    for candidate in candidates:
        _validate_candidate(candidate)
        if candidate.candidate_id in ids or candidate.order in orders:
            raise ContractError("boosting candidate ids and orders must be unique")
        ids.add(candidate.candidate_id)
        orders.add(candidate.order)
        grouped.setdefault(checkpoint_group_key(candidate), []).append(candidate)
    output = tuple(tuple(group) for group in grouped.values())
    for group in output:
        if [item.order for item in group] != sorted(item.order for item in group):
            raise ContractError("checkpoint candidates differ from frozen inventory order")
        checkpoints = [item.checkpoint for item in group]
        ordered = [item for item in _FROZEN_CHECKPOINTS[group[0].family] if item in checkpoints]
        if checkpoints != ordered:
            raise ContractError("checkpoint candidates differ from frozen checkpoint order")
    return output


def boosting_estimated_cost(
    family: str,
    base_config: Mapping[str, Any],
    checkpoints: Sequence[int | None],
    *,
    estimated_rows: int,
) -> float:
    """Return a deterministic relative LPT cost without scientific meaning."""

    if family not in BOOSTING_FAMILIES or not checkpoints or estimated_rows <= 0:
        raise ContractError("boosting LPT cost inputs are invalid")
    maximum = max((int(item) for item in checkpoints if item is not None), default=1)
    if family == "regression_tree":
        complexity = 1.0 + float(base_config["max_depth"]) / 10.0
    elif family == "adaboost":
        complexity = maximum * float(base_config["base_depth"]) / 100.0
    elif family == "hist_gbrt":
        leaves = base_config.get("max_leaf_nodes")
        width = float(leaves if leaves is not None else 2 ** int(base_config["max_depth"]))
        complexity = maximum * width / 500.0
    elif family == "lightgbm":
        complexity = maximum * float(base_config["num_leaves"]) / 1000.0
    else:
        complexity = maximum * float(base_config["max_depth"]) / 100.0
    row_scale = max(float(estimated_rows) / 100_000.0, 1.0)
    cost = float(complexity * row_scale)
    if not math.isfinite(cost) or cost <= 0:
        raise ContractError("boosting LPT cost is nonfinite")
    return cost


def build_boosting_task_graph(
    contexts: Sequence[BoostingTaskContext],
    candidates: Sequence[PredictiveCandidate],
    *,
    seeds: Sequence[int],
    base_config_path: str,
    producer_revision: str,
    stage: str = "boosting_checkpoint_fit",
) -> TaskGraph:
    """Build one immutable task per context/fold/family/H/base/seed tuple."""

    if not contexts or not seeds or not base_config_path or not producer_revision:
        raise ContractError("boosting task inventory inputs are incomplete")
    if len(set(seeds)) != len(seeds) or any(
        not isinstance(seed, int) or isinstance(seed, bool) for seed in seeds
    ):
        raise ContractError("boosting task seeds are invalid or duplicated")
    groups = group_boosting_candidates(candidates)
    tasks = []
    order = 0
    for context in contexts:
        for group in groups:
            representative = group[0]
            candidate_ids = tuple(item.candidate_id for item in group)
            checkpoints = tuple(item.checkpoint for item in group)
            candidate_orders = tuple(item.order for item in group)
            base_config = {"id": representative.base_id, **dict(representative.hyperparameters)}
            checkpoint_group = logical_hash({
                "family": representative.family,
                "base_id": representative.base_id,
                "H": representative.half_life,
                "candidate_ids": candidate_ids,
                "checkpoints": checkpoints,
            })
            selection_context = {
                **dict(context.selection_context),
                "context_id": context.context_id,
                "checkpoint_candidate_ids": candidate_ids,
                "checkpoint_values": checkpoints,
                "checkpoint_candidate_orders": candidate_orders,
            }
            policy = family_resource_policy(representative.family)
            estimated_cost = boosting_estimated_cost(
                representative.family, base_config, checkpoints,
                estimated_rows=context.estimated_rows,
            )
            for seed in seeds:
                tasks.append(make_task_spec(
                    order=order,
                    stage=stage,
                    family=representative.family,
                    selection_context=selection_context,
                    outer_fold=context.context_id,
                    inner_fold=context.inner_fold,
                    H=representative.half_life,
                    base_config=base_config,
                    base_config_path=base_config_path,
                    seed=int(seed),
                    checkpoint_group=checkpoint_group,
                    input_hashes=context.input_hashes,
                    dependencies=(),
                    resource_request=policy.request,
                    estimated_cost=estimated_cost,
                    producer_revision=producer_revision,
                    candidate="|".join(candidate_ids),
                    max_concurrency=policy.max_concurrency,
                ))
                order += 1
    return TaskGraph(tuple(tasks))
