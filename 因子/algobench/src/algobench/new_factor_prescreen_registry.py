"""Typed, label-free registry for the new-factor mechanism prescreen."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from types import MappingProxyType
from typing import Mapping

import yaml


SCHEMA_VERSION = "new-factor-mechanism-prescreen-v1"
EXPECTED_CANDIDATE_IDS = (
    "C1.1",
    "C1.2",
    "C1.3",
    "C1.4",
    "C2",
    "C3.1",
    "C3.2",
    "C3.3",
    "C3.4",
    "C4",
    "C5",
    "C6",
    "C7.1",
    "C7.2",
    "C7.3",
)
EXPECTED_ENABLED_CANDIDATE_IDS = (
    "C1.1",
    "C1.3",
    "C1.4",
    "C3.2",
    "C3.3",
    "C7.1",
)
FORBIDDEN_REGISTRY_KEYS = frozenset(
    {
        "forward_return_id",
        "forward_return",
        "returns",
        "return_threshold",
        "ic",
        "rank_ic",
        "rank ic",
        "group_return",
        "formal_factor_column",
        "formal_factor_columns",
        "auto_modify_formal_registry",
        "formal_registry_write",
    }
)
_ALLOWED_TOP_LEVEL_KEYS = frozenset(
    {
        "schema_version",
        "registry_id",
        "purpose",
        "label_access",
        "market",
        "dates",
        "window",
        "randomization",
        "selection",
        "candidates",
        "scales",
        "chart_coordinates",
        "report",
    }
)
_CANDIDATE_ID = re.compile(r"^C[1-7](?:\.[1-4])?$")


def canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def canonical_sha256(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PrescreenRegistry:
    schema_version: str
    registry_id: str
    market: str
    benchmark_date: str
    full_history: tuple[str, str]
    window: tuple[str, str]
    candidate_ids: tuple[str, ...]
    enabled_candidate_ids: tuple[str, ...]
    random_seed: int
    dev_replicates: int
    research_replicates: int
    scales: Mapping[str, tuple[object, ...]]
    chart_coordinates: Mapping[str, tuple[object, ...]]
    candidates: Mapping[str, Mapping[str, object]]
    canonical_hash: str
    source_path: Path
    raw: Mapping[str, object]

    def candidate(self, candidate_id: str) -> Mapping[str, object]:
        try:
            return self.candidates[str(candidate_id)]
        except KeyError as exc:
            raise KeyError(f"unknown prescreen candidate: {candidate_id}") from exc


def _mapping(value: object, *, name: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a mapping")
    return {str(key): item for key, item in value.items()}


def _forbidden_keys(value: object, *, path: tuple[str, ...] = ()) -> list[str]:
    failures: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            text = str(key).casefold().strip()
            if text in FORBIDDEN_REGISTRY_KEYS:
                failures.append(".".join((*path, str(key))))
            failures.extend(_forbidden_keys(item, path=(*path, str(key))))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            failures.extend(_forbidden_keys(item, path=(*path, str(index))))
    return failures


def _tuple_mapping(value: object, *, name: str) -> Mapping[str, tuple[object, ...]]:
    raw = _mapping(value, name=name)
    out: dict[str, tuple[object, ...]] = {}
    for key, items in raw.items():
        if not isinstance(items, list) or not items:
            raise ValueError(f"{name}.{key} must be a non-empty list")
        out[key] = tuple(items)
    return MappingProxyType(out)


def load_prescreen_registry(path: str | Path) -> PrescreenRegistry:
    source = Path(path).expanduser().resolve()
    raw = _mapping(
        yaml.safe_load(source.read_text(encoding="utf-8")),
        name="prescreen registry",
    )
    forbidden = _forbidden_keys(raw)
    if forbidden:
        raise ValueError(f"prescreen registry contains forbidden keys: {forbidden}")
    unknown_top = sorted(set(raw).difference(_ALLOWED_TOP_LEVEL_KEYS))
    if unknown_top:
        raise ValueError(f"prescreen registry contains unsupported keys: {unknown_top}")
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported prescreen registry schema")
    if raw.get("label_access") != "forbidden":
        raise ValueError("forward labels must be forbidden")
    if raw.get("market") != "mkt_szse":
        raise ValueError("prescreen market must be the frozen mkt_szse universe")

    dates = _mapping(raw.get("dates"), name="dates")
    history = _mapping(dates.get("full_history"), name="dates.full_history")
    if dates.get("benchmark") != "2026-04-01" or history != {
        "start": "2024-01-01",
        "end": "2026-06-30",
    }:
        raise ValueError("prescreen dates are not frozen")
    window = _mapping(raw.get("window"), name="window")
    if window != {
        "start_inclusive": "09:30:00",
        "end_exclusive": "09:35:00",
    }:
        raise ValueError("prescreen evidence window is not frozen")

    candidate_rows = raw.get("candidates")
    if not isinstance(candidate_rows, list):
        raise ValueError("candidates must be a list")
    candidates: dict[str, Mapping[str, object]] = {}
    enabled: list[str] = []
    for index, value in enumerate(candidate_rows):
        row = _mapping(value, name=f"candidates[{index}]")
        candidate_id = str(row.get("candidate_id", ""))
        if not _CANDIDATE_ID.fullmatch(candidate_id):
            raise ValueError(f"invalid C1-C7 diagnostic candidate id: {candidate_id!r}")
        if candidate_id in candidates:
            raise ValueError(f"duplicate candidate id: {candidate_id}")
        if row.get("output_role") != "diagnostic_sufficient_statistics":
            raise ValueError(f"candidate {candidate_id} is not diagnostic-only")
        if row.get("enabled") is True:
            enabled.append(candidate_id)
        candidates[candidate_id] = MappingProxyType(row)
    if tuple(candidates) != EXPECTED_CANDIDATE_IDS:
        raise ValueError("C1-C7 diagnostic inventory is not frozen")
    if tuple(enabled) != EXPECTED_ENABLED_CANDIDATE_IDS:
        raise ValueError("P0 enabled candidate inventory is not frozen")

    randomization = _mapping(raw.get("randomization"), name="randomization")
    seed = int(randomization.get("seed", -1))
    dev_replicates = int(randomization.get("dev_profile_replicates", -1))
    research_replicates = int(randomization.get("research_gate_replicates", -1))
    if seed != 20260902 or dev_replicates <= 0 or research_replicates < 199:
        raise ValueError("randomization contract is not frozen")

    selection = _mapping(raw.get("selection"), name="selection")
    if selection.get("repeat_in_each_null") is not True:
        raise ValueError("candidate selection must repeat in every null replicate")
    report = _mapping(raw.get("report"), name="report")
    if report.get("simultaneous_envelope") != 0.99:
        raise ValueError("report must use the 99% simultaneous null envelope")

    return PrescreenRegistry(
        schema_version=SCHEMA_VERSION,
        registry_id=str(raw["registry_id"]),
        market="mkt_szse",
        benchmark_date=str(dates["benchmark"]),
        full_history=(str(history["start"]), str(history["end"])),
        window=(str(window["start_inclusive"]), str(window["end_exclusive"])),
        candidate_ids=tuple(candidates),
        enabled_candidate_ids=tuple(enabled),
        random_seed=seed,
        dev_replicates=dev_replicates,
        research_replicates=research_replicates,
        scales=_tuple_mapping(raw.get("scales"), name="scales"),
        chart_coordinates=_tuple_mapping(
            raw.get("chart_coordinates"), name="chart_coordinates"
        ),
        candidates=MappingProxyType(candidates),
        canonical_hash=canonical_sha256(raw),
        source_path=source,
        raw=MappingProxyType(raw),
    )


__all__ = [
    "EXPECTED_CANDIDATE_IDS",
    "FORBIDDEN_REGISTRY_KEYS",
    "PrescreenRegistry",
    "canonical_json",
    "canonical_sha256",
    "load_prescreen_registry",
]
