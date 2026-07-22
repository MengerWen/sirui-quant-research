"""Resolve an immutable formal preregister or a study-specific overlay."""

from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path
from typing import Mapping

import yaml


def load_preregister_document(path: str | Path) -> dict[str, object]:
    return _load(Path(path).expanduser().resolve(), seen=frozenset())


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
