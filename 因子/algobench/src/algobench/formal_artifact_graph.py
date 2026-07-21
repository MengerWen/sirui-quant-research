"""Explicit, stock-day-local dependency graph for formal shared artifacts."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from enum import Enum
from types import MappingProxyType
from typing import Any


class Artifact(str, Enum):
    PRESTATE = "prestate"
    LIFECYCLE = "lifecycle"
    ORDER_PRESTATE = "order_prestate"
    PAIRS = "pairs"
    IMPACTS = "impacts"
    PLACEBO = "placebo"


# ``Artifact.PAIRS`` resolves to the stream outcome, not necessarily a
# persisted pair store.  Dependencies that need only counts, replacement IDs,
# funnel counters, or the logical hash must consume its summary.


DEPENDENCIES: Mapping[Artifact, frozenset[Artifact]] = MappingProxyType(
    {
        Artifact.PRESTATE: frozenset(),
        Artifact.LIFECYCLE: frozenset({Artifact.PRESTATE}),
        Artifact.ORDER_PRESTATE: frozenset({Artifact.PRESTATE}),
        Artifact.PAIRS: frozenset({Artifact.PRESTATE, Artifact.LIFECYCLE}),
        Artifact.IMPACTS: frozenset({Artifact.PRESTATE}),
        Artifact.PLACEBO: frozenset(
            {Artifact.PRESTATE, Artifact.LIFECYCLE, Artifact.PAIRS}
        ),
    }
)

ALL_ARTIFACTS = frozenset(Artifact)
_PHASE_PERSISTED = MappingProxyType(
    {
        "train": frozenset({Artifact.PAIRS, Artifact.PLACEBO}),
        "score": frozenset(),
        # ``all`` remains backwards compatible with the original combined run.
        "all": frozenset({Artifact.PAIRS, Artifact.PLACEBO}),
    }
)


def dependency_closure(artifacts: Iterable[Artifact | str]) -> frozenset[Artifact]:
    """Return the transitive dependency closure of ``artifacts``."""

    pending = [Artifact(value) for value in artifacts]
    resolved: set[Artifact] = set()
    while pending:
        artifact = pending.pop()
        if artifact in resolved:
            continue
        resolved.add(artifact)
        pending.extend(DEPENDENCIES[artifact])
    return frozenset(resolved)


def persisted_artifacts(phase: str) -> frozenset[Artifact]:
    """Artifacts whose durable output is part of a formal phase contract."""

    token = str(phase).strip().lower()
    if token not in _PHASE_PERSISTED:
        raise ValueError(f"unsupported formal artifact phase: {phase!r}")
    return _PHASE_PERSISTED[token]


class ArtifactGraph:
    """Resolve every artifact at most once within one stock-day invocation."""

    def __init__(
        self,
        builders: Mapping[Artifact, Callable[["ArtifactGraph"], Any]],
    ) -> None:
        missing = sorted(
            artifact.value for artifact in Artifact if artifact not in builders
        )
        if missing:
            raise ValueError(f"artifact graph missing builders: {missing}")
        self._builders = dict(builders)
        self._values: dict[Artifact, Any] = {}
        self._building: set[Artifact] = set()

    def get(self, artifact: Artifact | str) -> Any:
        key = Artifact(artifact)
        if key in self._values:
            return self._values[key]
        if key in self._building:
            raise RuntimeError(f"cyclic formal artifact dependency at {key.value}")
        self._building.add(key)
        try:
            for dependency in DEPENDENCIES[key]:
                self.get(dependency)
            value = self._builders[key](self)
            self._values[key] = value
            return value
        finally:
            self._building.remove(key)

    def build(self, artifacts: Iterable[Artifact | str]) -> None:
        selected = dependency_closure(artifacts)
        for artifact in Artifact:
            if artifact in selected:
                self.get(artifact)

    def built(self, artifact: Artifact | str) -> bool:
        return Artifact(artifact) in self._values

    def peek(self, artifact: Artifact | str, default: Any = None) -> Any:
        return self._values.get(Artifact(artifact), default)
