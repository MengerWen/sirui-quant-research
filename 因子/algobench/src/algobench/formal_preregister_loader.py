"""Resolve an immutable formal preregister or a study-specific overlay."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Mapping

import yaml


STUDY_ACTIVE_STATUSES = frozenset({"preregistered", "running", "retained"})


@dataclass(frozen=True)
class StudyRegistrySelection:
    """Deterministic base/study inventory split for one preregister overlay."""

    base_active_records: tuple[dict[str, object], ...]
    active_records: tuple[dict[str, object], ...]
    excluded_records: tuple[dict[str, object], ...]
    excluded_base_factor_ids: tuple[str, ...]
    excluded_record_ids: tuple[str, ...]
    exclusion_reason: str
    expected_base_active_records: int
    expected_study_active_records: int

    @property
    def expected_excluded_records(self) -> int:
        return self.expected_base_active_records - self.expected_study_active_records

    @property
    def active_parameter_set_ids(self) -> tuple[str, ...]:
        return tuple(
            sorted({str(row["params_set_id"]) for row in self.active_records})
        )

    @property
    def active_specification_ids(self) -> tuple[str, ...]:
        return tuple(
            sorted({str(row["specification_id"]) for row in self.active_records})
        )


def load_preregister_document(path: str | Path) -> dict[str, object]:
    return _load(Path(path).expanduser().resolve(), seen=frozenset())


def select_study_registry(document: Mapping[str, object]) -> StudyRegistrySelection:
    """Apply a study exclusion overlay without mutating the base registry."""

    rows = document.get("records")
    if not isinstance(rows, list) or not rows:
        raise ValueError("formal preregister records must be a non-empty list")
    records: list[dict[str, object]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("formal preregister record must be a mapping")
        copied = deepcopy(dict(row))
        for key in ("record_id", "base_factor_id", "specification_id", "params_set_id", "status"):
            if not str(copied.get(key, "")).strip():
                raise ValueError(f"formal preregister record is missing {key}")
        records.append(copied)
    record_ids = [str(row["record_id"]) for row in records]
    if len(record_ids) != len(set(record_ids)):
        raise ValueError("formal preregister record_id values must be unique")

    exclusion = document.get("study_exclusions", {})
    if exclusion is None:
        exclusion = {}
    if not isinstance(exclusion, Mapping):
        raise ValueError("study_exclusions must be a mapping")
    base_ids_value = exclusion.get("base_factor_ids", ())
    if not isinstance(base_ids_value, list) or any(
        not isinstance(value, str) or not value.strip() for value in base_ids_value
    ):
        raise ValueError("study_exclusions.base_factor_ids must be a string list")
    excluded_base_ids = tuple(sorted({value.strip() for value in base_ids_value}))
    base_active = tuple(
        row for row in records if str(row["status"]) in STUDY_ACTIVE_STATUSES
    )
    excluded = tuple(
        row
        for row in base_active
        if str(row["base_factor_id"]) in excluded_base_ids
    )
    active = tuple(
        row
        for row in base_active
        if str(row["base_factor_id"]) not in excluded_base_ids
    )
    expected_base = _expected_count(
        exclusion, "expected_base_active_records", len(base_active)
    )
    expected_excluded = _expected_count(
        exclusion, "expected_excluded_records", len(excluded)
    )
    expected_active = _expected_count(
        exclusion, "expected_study_active_records", len(active)
    )
    if len(base_active) != expected_base:
        raise ValueError(
            f"base active registry count mismatch: {len(base_active)} != {expected_base}"
        )
    if len(excluded) != expected_excluded:
        raise ValueError(
            f"study excluded registry count mismatch: {len(excluded)} != {expected_excluded}"
        )
    if len(active) != expected_active:
        raise ValueError(
            f"study active registry count mismatch: {len(active)} != {expected_active}"
        )
    if expected_base - expected_excluded != expected_active:
        raise ValueError("study registry expected counts are internally inconsistent")
    reason = str(exclusion.get("reason", "")).strip()
    if excluded_base_ids and not reason:
        raise ValueError("study exclusion reason must be non-empty")
    return StudyRegistrySelection(
        base_active_records=base_active,
        active_records=active,
        excluded_records=excluded,
        excluded_base_factor_ids=excluded_base_ids,
        excluded_record_ids=tuple(sorted(str(row["record_id"]) for row in excluded)),
        exclusion_reason=reason,
        expected_base_active_records=expected_base,
        expected_study_active_records=expected_active,
    )


def apply_study_exclusions(document: Mapping[str, object]) -> dict[str, object]:
    """Return the Q2-consumer document with excluded records/processors removed."""

    selection = select_study_registry(document)
    excluded_base_ids = set(selection.excluded_base_factor_ids)
    excluded_specification_ids = {
        str(row["specification_id"]) for row in selection.excluded_records
    }
    filtered = deepcopy(dict(document))
    filtered["records"] = [
        row
        for row in filtered["records"]
        if str(row["status"]) in STUDY_ACTIVE_STATUSES
        and str(row["base_factor_id"]) not in excluded_base_ids
    ]
    referenced_parameter_sets = {
        str(row["params_set_id"]) for row in filtered["records"]
    }
    parameter_sets = filtered.get("parameter_sets")
    if isinstance(parameter_sets, Mapping):
        filtered["parameter_sets"] = {
            key: value
            for key, value in parameter_sets.items()
            if str(key) in referenced_parameter_sets
        }
    processors = filtered.get("stage2_processor_registry")
    if isinstance(processors, Mapping):
        retained_processors: dict[str, object] = {}
        for processor_id, declaration in processors.items():
            if not isinstance(declaration, Mapping):
                raise ValueError("stage-2 processor declaration must be a mapping")
            specification_ids = [
                str(value)
                for value in declaration.get("specification_ids", ())
                if str(value) not in excluded_specification_ids
            ]
            if not specification_ids:
                continue
            copied = deepcopy(dict(declaration))
            copied["specification_ids"] = specification_ids
            retained_processors[str(processor_id)] = copied
        filtered["stage2_processor_registry"] = retained_processors
    filtered["study_selection"] = {
        "expected_base_active_records": selection.expected_base_active_records,
        "expected_study_active_records": selection.expected_study_active_records,
        "expected_excluded_records": selection.expected_excluded_records,
        "excluded_base_factor_ids": list(selection.excluded_base_factor_ids),
        "excluded_record_ids": list(selection.excluded_record_ids),
        "reason": selection.exclusion_reason,
    }
    return filtered


def _load(path: Path, *, seen: frozenset[Path]) -> dict[str, object]:
    if path in seen:
        raise ValueError(f"formal preregister overlay cycle: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("formal preregister root must be a mapping")
    overlay = deepcopy(dict(raw))
    base_value = overlay.pop("base_registry", None)
    if base_value is None:
        return overlay
    if not isinstance(base_value, str) or not base_value.strip():
        raise ValueError("base_registry must be a non-empty relative path")
    base_path = Path(base_value)
    if base_path.is_absolute():
        raise ValueError("base_registry must be relative to the overlay")
    resolved_base = (path.parent / base_path).resolve()
    base = _load(resolved_base, seen=seen | {path})
    protected = {"records", "parameter_sets", "stage2_processor_registry"}
    overlap = protected.intersection(overlay)
    if overlap:
        raise ValueError(
            "study preregister overlay cannot replace frozen inventory: "
            + ", ".join(sorted(overlap))
        )
    return {
        **base,
        **overlay,
        "base_registry_source": base_value,
        "base_registry_sha256": hashlib.sha256(resolved_base.read_bytes()).hexdigest(),
    }


def _expected_count(mapping: Mapping[str, object], key: str, default: int) -> int:
    value = mapping.get(key, default)
    if isinstance(value, bool):
        raise ValueError(f"{key} must be a non-negative integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} must be a non-negative integer") from exc
    if parsed < 0 or parsed != value:
        raise ValueError(f"{key} must be a non-negative integer")
    return parsed
