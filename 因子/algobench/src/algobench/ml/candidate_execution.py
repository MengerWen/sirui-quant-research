"""Family-local candidate outcomes and completion-order-independent reduction."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

from .contracts import ContractError
from .model_adapters import PredictiveCandidate


@dataclass(frozen=True)
class CandidateExecutionOutcome:
    """Exactly one successful predictor or one isolated candidate failure."""

    candidate_id: str
    family: str
    order: int
    predictor: Any | None
    error_type: str | None
    error: str | None

    @classmethod
    def success(
        cls, candidate: PredictiveCandidate, *, predictor: Any,
    ) -> "CandidateExecutionOutcome":
        return cls(
            candidate.candidate_id, candidate.family, candidate.order,
            predictor, None, None,
        )

    @classmethod
    def failure(
        cls, candidate: PredictiveCandidate, error: BaseException,
    ) -> "CandidateExecutionOutcome":
        return cls(
            candidate.candidate_id, candidate.family, candidate.order, None,
            type(error).__name__, str(error),
        )

    @property
    def succeeded(self) -> bool:
        return self.error_type is None


@dataclass(frozen=True)
class CandidateExecutionResult:
    outcomes: tuple[CandidateExecutionOutcome, ...]
    reuse_counts: Mapping[str, int]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "reuse_counts", MappingProxyType(dict(self.reuse_counts)),
        )


def candidate_inventory(
    candidates: Sequence[PredictiveCandidate],
) -> tuple[PredictiveCandidate, ...]:
    """Validate and freeze the reducer order independently of dispatch order."""

    inventory = tuple(sorted(candidates, key=lambda item: (item.order, item.candidate_id)))
    if not inventory:
        raise ContractError("candidate execution inventory is empty")
    if len({item.candidate_id for item in inventory}) != len(inventory):
        raise ContractError("candidate execution inventory IDs are not unique")
    if len({item.order for item in inventory}) != len(inventory):
        raise ContractError("candidate execution inventory order is not unique")
    return inventory


def reduce_candidate_outcomes(
    candidates: Sequence[PredictiveCandidate],
    completed: Iterable[CandidateExecutionOutcome],
) -> tuple[CandidateExecutionOutcome, ...]:
    """Reduce arbitrary completion order to the immutable candidate inventory."""

    inventory = candidate_inventory(candidates)
    by_id: dict[str, CandidateExecutionOutcome] = {}
    for outcome in completed:
        if outcome.candidate_id in by_id:
            raise ContractError(
                f"candidate completed more than once: {outcome.candidate_id}"
            )
        by_id[outcome.candidate_id] = outcome
    expected = {item.candidate_id for item in inventory}
    if set(by_id) != expected:
        missing = sorted(expected - set(by_id))
        extra = sorted(set(by_id) - expected)
        raise ContractError(
            f"candidate reduction identity differs: missing={missing}, extra={extra}"
        )
    ordered: list[CandidateExecutionOutcome] = []
    for candidate in inventory:
        outcome = by_id[candidate.candidate_id]
        if outcome.family != candidate.family or outcome.order != candidate.order:
            raise ContractError("candidate outcome identity differs from inventory")
        if outcome.succeeded == (outcome.predictor is None):
            raise ContractError("candidate outcome success/failure payload is invalid")
        ordered.append(outcome)
    return tuple(ordered)
