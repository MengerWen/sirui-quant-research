from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import yaml


ALLOWED_CLAIMED_CLASSES = frozenset({"noise", "passive", "active", "generic"})
ALLOWED_SCALES = frozenset({"order", "bucket", "stock_day"})
ALLOWED_DIRECTIONS = frozenset({"high_is_more", "low_is_more"})
ALLOWED_COST_TIERS = frozenset({"lite", "deep"})
ALLOWED_FEATURES_USED = frozenset(
    {
        "clock_periodicity",
        "interarrival_time",
        "response_latency",
        "burst_intensity",
        "cancel_lifetime",
        "similar_order_chain",
        "order_size",
        "trade_aggressiveness",
        "quote_change",
        "fade_pattern",
    }
)
REQUIRED_FIELDS = (
    "name",
    "method_family",
    "claimed_class",
    "claimed_mechanism",
    "scale",
    "direction",
    "features_used",
    "cost_tier",
)


class RegistryValidationError(ValueError):
    pass


@dataclass(frozen=True)
class FactorEntry:
    name: str
    method_family: str
    claimed_class: str
    claimed_mechanism: str
    scale: str
    direction: str
    features_used: tuple[str, ...]
    cost_tier: str
    notes: str = ""

    @classmethod
    def from_mapping(cls, data: dict[str, Any], *, index: int) -> "FactorEntry":
        missing = [field for field in REQUIRED_FIELDS if field not in data]
        if missing:
            raise RegistryValidationError(f"factor entry {index} missing required fields: {', '.join(missing)}")
        features = data.get("features_used")
        if not isinstance(features, list) or not all(isinstance(item, str) for item in features):
            raise RegistryValidationError(f"factor entry {index} features_used must be a list of strings")
        return cls(
            name=str(data["name"]),
            method_family=str(data["method_family"]),
            claimed_class=str(data["claimed_class"]),
            claimed_mechanism=str(data["claimed_mechanism"]),
            scale=str(data["scale"]),
            direction=str(data["direction"]),
            features_used=tuple(features),
            cost_tier=str(data["cost_tier"]),
            notes=str(data.get("notes", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "method_family": self.method_family,
            "claimed_class": self.claimed_class,
            "claimed_mechanism": self.claimed_mechanism,
            "scale": self.scale,
            "direction": self.direction,
            "features_used": list(self.features_used),
            "cost_tier": self.cost_tier,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class ValidationResult:
    missing_columns: tuple[str, ...] = ()

    @property
    def valid(self) -> bool:
        return not self.missing_columns


@dataclass(frozen=True)
class Registry:
    entries: tuple[FactorEntry, ...]
    consequence_vars: tuple[str, ...] = ()
    path: Path | None = None

    @classmethod
    def load(cls, path: str | Path) -> "Registry":
        registry_path = Path(path)
        raw = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
        factors, consequence_vars = _split_registry_payload(raw)
        entries = tuple(FactorEntry.from_mapping(item, index=i) for i, item in enumerate(factors))
        registry = cls(entries=entries, consequence_vars=tuple(str(item) for item in consequence_vars), path=registry_path)
        registry._validate_schema()
        return registry

    def factor_names(self) -> list[str]:
        return [entry.name for entry in self.entries]

    def get(self, name: str) -> FactorEntry:
        for entry in self.entries:
            if entry.name == name:
                return entry
        raise KeyError(name)

    def validate(self, panel_columns: Iterable[str] | None = None) -> ValidationResult:
        self._validate_schema()
        missing_columns: tuple[str, ...] = ()
        if panel_columns is not None:
            columns = {str(col) for col in panel_columns}
            missing_columns = tuple(name for name in self.factor_names() if name not in columns)
        return ValidationResult(missing_columns=missing_columns)

    def _validate_schema(self) -> None:
        errors: list[str] = []
        names = self.factor_names()
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            errors.append(f"duplicate factor names: {', '.join(duplicates)}")
        for entry in self.entries:
            if entry.claimed_class not in ALLOWED_CLAIMED_CLASSES:
                errors.append(f"{entry.name}: invalid claimed_class {entry.claimed_class!r}")
            if entry.scale not in ALLOWED_SCALES:
                errors.append(f"{entry.name}: invalid scale {entry.scale!r}")
            if entry.direction not in ALLOWED_DIRECTIONS:
                errors.append(f"{entry.name}: invalid direction {entry.direction!r}")
            if entry.cost_tier not in ALLOWED_COST_TIERS:
                errors.append(f"{entry.name}: invalid cost_tier {entry.cost_tier!r}")
            illegal_features = sorted(set(entry.features_used) - ALLOWED_FEATURES_USED)
            if illegal_features:
                errors.append(f"{entry.name}: invalid features_used {', '.join(illegal_features)}")
        if errors:
            raise RegistryValidationError("; ".join(errors))


def _split_registry_payload(raw: Any) -> tuple[list[dict[str, Any]], list[str]]:
    if isinstance(raw, list):
        return _require_factor_mappings(raw), []
    if not isinstance(raw, dict):
        raise RegistryValidationError("registry YAML must be a list or a mapping with factors")
    factors = raw.get("factors")
    if factors is None:
        raise RegistryValidationError("registry mapping missing factors")
    consequence_vars = raw.get("consequence_vars", [])
    if not isinstance(consequence_vars, list) or not all(isinstance(item, str) for item in consequence_vars):
        raise RegistryValidationError("consequence_vars must be a list of strings")
    return _require_factor_mappings(factors), consequence_vars


def _require_factor_mappings(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        raise RegistryValidationError("factors must be a list")
    bad = [i for i, item in enumerate(items) if not isinstance(item, dict)]
    if bad:
        raise RegistryValidationError(f"factor entries must be mappings; bad indexes: {bad}")
    return items
