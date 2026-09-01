"""Frozen, dependency-aware consensus calibration for the Open5m proxy bank."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np


CONSENSUS_CALIBRATION_SCHEMA_VERSION = "open5m-consensus-calibration-v1"


@dataclass(frozen=True)
class DependencyGroup:
    group_id: str
    members: tuple[str, ...]

    def __post_init__(self) -> None:
        group_id = str(self.group_id).strip()
        members = tuple(str(value).strip() for value in self.members)
        if not group_id or not members or any(not value for value in members):
            raise ValueError("consensus dependency groups require non-empty ids and members")
        if len(members) != len(set(members)):
            raise ValueError(f"consensus dependency group {group_id} repeats a member")
        object.__setattr__(self, "group_id", group_id)
        object.__setattr__(self, "members", members)


@dataclass(frozen=True)
class FrozenConsensusCalibration:
    """Validated behavior-only parameters for the Scheme-B consensus reducer."""

    calibration_id: str
    calibration_status: str
    training_start: str
    training_end: str
    return_labels_read: bool
    scorer_transform: str
    family_groups: Mapping[str, tuple[DependencyGroup, ...]]
    within_family_increment_budget: Mapping[str, float]
    family_power: Mapping[str, float]
    family_threshold: Mapping[str, float]
    cross_family_increment_budget: float
    unapproved_default: bool
    bundle_hash: str

    @classmethod
    def from_mapping(
        cls,
        raw: Mapping[str, object],
        *,
        available_scorers: Sequence[str],
    ) -> "FrozenConsensusCalibration":
        if str(raw.get("schema_version", "")) != CONSENSUS_CALIBRATION_SCHEMA_VERSION:
            raise ValueError(
                "consensus calibration schema must be "
                f"{CONSENSUS_CALIBRATION_SCHEMA_VERSION}"
            )
        calibration_id = _required_string(raw, "calibration_id")
        calibration_status = _required_string(raw, "calibration_status")
        training = _required_mapping(raw, "training_period")
        training_start = _required_string(training, "start")
        training_end = _required_string(training, "end")
        if training_start > training_end:
            raise ValueError("consensus calibration training period is reversed")
        if raw.get("return_labels_read") is not False:
            raise ValueError("consensus calibration must not read forward-return labels")
        scorer_transform = _required_string(raw, "scorer_transform")
        if scorer_transform != "identity_v1":
            raise ValueError("unsupported consensus scorer transform")

        membership = _required_mapping(raw, "dependency_groups")
        families = ("L", "P", "C", "R")
        if set(membership) != set(families):
            raise ValueError("consensus dependency groups must define exactly L/P/C/R")
        available = set(str(value) for value in available_scorers)
        family_groups: dict[str, tuple[DependencyGroup, ...]] = {}
        all_members: list[str] = []
        for family_id in families:
            rows = membership[family_id]
            if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
                raise ValueError(f"consensus family {family_id} groups must be a list")
            groups: list[DependencyGroup] = []
            for row in rows:
                if not isinstance(row, Mapping):
                    raise ValueError("consensus dependency group entries must be mappings")
                members_raw = row.get("members")
                if not isinstance(members_raw, Sequence) or isinstance(
                    members_raw, (str, bytes)
                ):
                    raise ValueError("consensus dependency group members must be a list")
                group = DependencyGroup(
                    group_id=_required_string(row, "id"),
                    members=tuple(str(value) for value in members_raw),
                )
                unknown = sorted(set(group.members).difference(available))
                if unknown:
                    raise ValueError(
                        f"consensus family {family_id} references unknown scorers: {unknown}"
                    )
                groups.append(group)
                all_members.extend(group.members)
            if not groups or len({group.group_id for group in groups}) != len(groups):
                raise ValueError(f"consensus family {family_id} group ids must be unique")
            family_groups[family_id] = tuple(groups)
        if len(all_members) != len(set(all_members)):
            raise ValueError("a scorer cannot belong to multiple consensus dependency groups")

        within = _family_float_mapping(
            raw, "within_family_increment_budget", minimum=0.0, maximum=None
        )
        power = _family_float_mapping(raw, "family_power", minimum=0.0, maximum=None)
        if any(value == 0.0 for value in power.values()):
            raise ValueError("consensus family powers must be positive")
        threshold = _family_float_mapping(
            raw, "family_threshold", minimum=0.0, maximum=1.0
        )
        if any(value >= 1.0 for value in threshold.values()):
            raise ValueError("consensus family thresholds must be below one")
        cross_budget = _bounded_float(
            raw.get("cross_family_increment_budget"),
            "cross_family_increment_budget",
            minimum=0.0,
            maximum=None,
        )
        unapproved_default = raw.get("unapproved_default")
        if not isinstance(unapproved_default, bool):
            raise ValueError("consensus calibration unapproved_default must be boolean")

        canonical = json.dumps(
            raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return cls(
            calibration_id=calibration_id,
            calibration_status=calibration_status,
            training_start=training_start,
            training_end=training_end,
            return_labels_read=False,
            scorer_transform=scorer_transform,
            family_groups=MappingProxyType(family_groups),
            within_family_increment_budget=MappingProxyType(within),
            family_power=MappingProxyType(power),
            family_threshold=MappingProxyType(threshold),
            cross_family_increment_budget=cross_budget,
            unapproved_default=unapproved_default,
            bundle_hash=hashlib.sha256(canonical).hexdigest(),
        )

    @property
    def family_ids(self) -> tuple[str, ...]:
        return tuple(self.family_groups)

    def rank_discounts(self, family_id: str, group_count: int) -> np.ndarray:
        return _rank_discounts(
            group_count,
            self.within_family_increment_budget[family_id],
        )

    def cross_family_rank_discounts(self) -> np.ndarray:
        return _rank_discounts(len(self.family_ids), self.cross_family_increment_budget)

    def calibrate_scorer(self, values: np.ndarray) -> np.ndarray:
        if self.scorer_transform != "identity_v1":  # pragma: no cover - fail closed
            raise ValueError("unsupported consensus scorer transform")
        return np.asarray(values, dtype=np.float64)

    def calibrate_family(self, family_id: str, values: np.ndarray) -> np.ndarray:
        power = self.family_power[family_id]
        return 1.0 - np.power(1.0 - np.asarray(values, dtype=np.float64), power)


def _rank_discounts(count: int, budget: float) -> np.ndarray:
    if count <= 0:
        raise ValueError("consensus rank discount count must be positive")
    result = np.ones(count, dtype=np.float64)
    if count > 1:
        result[1:] = min(1.0, float(budget) / float(count - 1))
    result.setflags(write=False)
    return result


def _family_float_mapping(
    raw: Mapping[str, object],
    key: str,
    *,
    minimum: float,
    maximum: float | None,
) -> dict[str, float]:
    values = _required_mapping(raw, key)
    families = ("L", "P", "C", "R")
    if set(values) != set(families):
        raise ValueError(f"{key} must define exactly L/P/C/R")
    return {
        family_id: _bounded_float(
            values[family_id],
            f"{key}.{family_id}",
            minimum=minimum,
            maximum=maximum,
        )
        for family_id in families
    }


def _bounded_float(
    value: object,
    label: str,
    *,
    minimum: float,
    maximum: float | None,
) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be numeric")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be numeric") from exc
    if not np.isfinite(parsed) or parsed < minimum or (
        maximum is not None and parsed > maximum
    ):
        raise ValueError(f"{label} is outside its allowed range")
    return parsed


def _required_mapping(raw: Mapping[str, object], key: str) -> Mapping[str, object]:
    value = raw.get(key)
    if not isinstance(value, Mapping):
        raise ValueError(f"{key} must be a mapping")
    return value


def _required_string(raw: Mapping[str, object], key: str) -> str:
    value = str(raw.get(key, "")).strip()
    if not value:
        raise ValueError(f"{key} must be a non-empty string")
    return value
