"""Frozen, dependency-aware consensus calibration for the Open5m proxy bank."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np


CONSENSUS_CALIBRATION_SCHEMA_VERSION = "open5m-consensus-calibration-v1"
REAL_DATA_CONSENSUS_CALIBRATION_SCHEMA_VERSION = (
    "open5m-real-data-consensus-calibration-v2"
)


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


FORMAL_FAMILY_GROUPS = MappingProxyType(
    {
        "L": (
            DependencyGroup("cancel_urgency", ("f03_curg_hybrid_c",)),
            DependencyGroup("fast_cancel_1s", ("f04_fastcancel_1s_c",)),
            DependencyGroup("cancel_fleet", ("f05_fleet_c",)),
            DependencyGroup("touch_cancel_fleet", ("f06_touchfleet_c",)),
            DependencyGroup("partial_fill_exit", ("f07_pfexit_c",)),
        ),
        "P": (
            DependencyGroup(
                "repost_variants",
                ("f10_repost_cf_c", "f10_repost_rf_c", "f10_repost_both_c"),
            ),
            DependencyGroup("urgent_repost", ("f11_urgentrep_c",)),
            DependencyGroup("residual_repost", ("f12_residrep_c",)),
            DependencyGroup("refresh", ("f13_refresh_c",)),
            DependencyGroup("price_action", ("f14_pricesave_c", "f15_aggrep_c")),
            DependencyGroup(
                "priority_components",
                (
                    "f16_queueimp_same_c",
                    "f16_priceprio_c",
                    "f16_frontkeep_c",
                    "f16_priorityworse_c",
                ),
            ),
            DependencyGroup("cancel_to_market", ("f19_c2mkt_c",)),
            DependencyGroup("reverse_cycle", ("f51_revcycle_c",)),
        ),
        "C": (
            DependencyGroup("burst_sequence", ("f26_aggburst_c", "f27_childseq_c")),
            DependencyGroup("liquidity_switch", ("f28_liqswitch_c",)),
            DependencyGroup(
                "run_structure",
                ("f29_softrun_c", "f30_longrun_c", "f31_hcrun_c"),
            ),
            DependencyGroup("reprice", ("f32_reprice_c",)),
            DependencyGroup("bbo_follow", ("f33_bbofollow_c",)),
            DependencyGroup("queue_optimize", ("f34_queueopt_c",)),
            DependencyGroup("cost_save", ("f35_costsave_c",)),
            DependencyGroup("escalate", ("f36_escalate_c",)),
            DependencyGroup("completion", ("f37_complete_c",)),
            DependencyGroup("adaptive", ("f38_adaptive_c",)),
            DependencyGroup("iceberg_refill", ("f40_iceberg_c",)),
            DependencyGroup("reactive", ("f41_reactive_c",)),
        ),
        "R": (
            DependencyGroup(
                "best_quote_response",
                (
                    "f42_bq_own_c",
                    "f42_bq_opp_c",
                    "f42_bq_own_eventmatch_c",
                    "f42_bq_opp_eventmatch_c",
                    "f42_bq_own_targetrepair_c",
                    "f42_bq_opp_targetrepair_c",
                ),
            ),
            DependencyGroup(
                "queue_dilution",
                ("f43_qdformal_c", "f43_qdformal_eventmatch_c"),
            ),
            DependencyGroup(
                "depletion", ("f44_deplete_c", "f44_deplete_eventmatch_c")
            ),
            DependencyGroup(
                "spread_response",
                (
                    "f45_spread_nar_c",
                    "f45_spread_wid_c",
                    "f45_spread_nar_eventmatch_c",
                    "f45_spread_wid_eventmatch_c",
                ),
            ),
            DependencyGroup(
                "imbalance_flip", ("f46_imbflip_c", "f46_imbflip_eventmatch_c")
            ),
            DependencyGroup(
                "volatility_jump",
                (
                    "f47_voljump_c",
                    "f47_voljump_eventmatch_c",
                    "f81_algo_recent_jump_eventmatch_c",
                ),
            ),
            DependencyGroup(
                "ofi_state",
                (
                    "f66_algo_ofi8_align_eventmatch_c",
                    "f67_algo_ofi8_oppose_eventmatch_c",
                    "f68_algo_ofi32_align_eventmatch_c",
                    "f69_algo_ofi32_oppose_eventmatch_c",
                ),
            ),
            DependencyGroup(
                "tradeflow_state",
                (
                    "f70_algo_tradeflow8_align_eventmatch_c",
                    "f71_algo_tradeflow8_oppose_eventmatch_c",
                ),
            ),
            DependencyGroup(
                "trend_state",
                (
                    "f76_algo_trend8_align_eventmatch_c",
                    "f77_algo_trend8_oppose_eventmatch_c",
                    "f78_algo_trend32_align_eventmatch_c",
                    "f79_algo_trend32_oppose_eventmatch_c",
                ),
            ),
        ),
    }
)
FORMAL_SCORER_MEMBER_ORDER = tuple(
    member
    for family_id in ("L", "P", "C", "R")
    for group in FORMAL_FAMILY_GROUPS[family_id]
    for member in group.members
)


@dataclass(frozen=True)
class FrozenEmpiricalCdf:
    method_id: str
    support: tuple[float, ...]
    cumulative_weight: tuple[float, ...]
    zero_mass: float
    positive_mass: float
    coverage: Mapping[str, object]
    input_identity: Mapping[str, object]

    @classmethod
    def from_mapping(
        cls, raw: Mapping[str, object], *, expected_method_id: str
    ) -> "FrozenEmpiricalCdf":
        if _required_string(raw, "method_id") != expected_method_id:
            raise ValueError(f"CDF method must be {expected_method_id}")
        support_raw = raw.get("support")
        cumulative_raw = raw.get("cumulative_weight")
        if not isinstance(support_raw, Sequence) or isinstance(support_raw, (str, bytes)):
            raise ValueError("CDF support must be a list")
        if not isinstance(cumulative_raw, Sequence) or isinstance(
            cumulative_raw, (str, bytes)
        ):
            raise ValueError("CDF cumulative_weight must be a list")
        support = tuple(float(value) for value in support_raw)
        cumulative = tuple(float(value) for value in cumulative_raw)
        if (
            not support
            or len(support) != len(cumulative)
            or not np.isfinite(support).all()
            or not np.isfinite(cumulative).all()
            or any(value <= 0.0 for value in support)
            or any(right <= left for left, right in zip(support, support[1:]))
            or any(value < 0.0 or value > 1.0 for value in cumulative)
            or any(right < left for left, right in zip(cumulative, cumulative[1:]))
            or cumulative[-1] != 1.0
        ):
            raise ValueError("CDF support/cumulative_weight contract is invalid")
        zero_mass = _bounded_float(
            raw.get("zero_mass"), "zero_mass", minimum=0.0, maximum=1.0
        )
        positive_mass = _bounded_float(
            raw.get("positive_mass"), "positive_mass", minimum=0.0, maximum=1.0
        )
        if positive_mass <= 0.0 or not np.isclose(zero_mass + positive_mass, 1.0):
            raise ValueError("CDF zero/positive mass contract is invalid")
        return cls(
            method_id=expected_method_id,
            support=support,
            cumulative_weight=cumulative,
            zero_mass=zero_mass,
            positive_mass=positive_mass,
            coverage=MappingProxyType(dict(_required_mapping(raw, "coverage"))),
            input_identity=MappingProxyType(
                dict(_required_mapping(raw, "input_identity"))
            ),
        )

    def transform(self, values: np.ndarray) -> np.ndarray:
        query = np.asarray(values, dtype=np.float64)
        if not np.isfinite(query).all() or np.any((query < 0.0) | (query > 1.0)):
            raise ValueError("consensus CDF input must be finite and in [0, 1]")
        support = np.asarray(self.support, dtype=np.float64)
        cumulative = np.asarray(self.cumulative_weight, dtype=np.float64)
        positions = np.searchsorted(support, query, side="right") - 1
        result = np.zeros(query.shape, dtype=np.float64)
        present = positions >= 0
        result[present] = cumulative[positions[present]]
        result[query == 0.0] = 0.0
        return result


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
    scorer_member_order: tuple[str, ...] = ()
    scorer_cdfs: Mapping[str, FrozenEmpiricalCdf] = field(default_factory=dict)
    within_family_beta: Mapping[str, float] = field(default_factory=dict)
    family_cdfs: Mapping[str, FrozenEmpiricalCdf] = field(default_factory=dict)
    cross_family_alpha: float | None = None
    bundle_identity: Mapping[str, object] = field(default_factory=dict)

    @classmethod
    def from_mapping(
        cls,
        raw: Mapping[str, object],
        *,
        available_scorers: Sequence[str],
    ) -> "FrozenConsensusCalibration":
        schema_version = str(raw.get("schema_version", ""))
        if schema_version == REAL_DATA_CONSENSUS_CALIBRATION_SCHEMA_VERSION:
            return cls._from_real_data_mapping(
                raw, available_scorers=available_scorers
            )
        if schema_version != CONSENSUS_CALIBRATION_SCHEMA_VERSION:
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

    @classmethod
    def _from_real_data_mapping(
        cls,
        raw: Mapping[str, object],
        *,
        available_scorers: Sequence[str],
    ) -> "FrozenConsensusCalibration":
        if _required_string(raw, "calibration_status") != "approved":
            raise ValueError("real-data consensus calibration must be approved")
        if raw.get("unapproved_default") is not False:
            raise ValueError("real-data consensus calibration cannot be an unapproved_default")
        if raw.get("return_labels_read") is not False:
            raise ValueError("consensus calibration must not read forward-return labels")
        if _required_string(raw, "weighting_contract") != "equal_date_stock_day_order_v1":
            raise ValueError("consensus calibration weighting contract mismatch")
        training = _required_mapping(raw, "training_period")
        training_start = _required_string(training, "start")
        training_end = _required_string(training, "end")
        if (training_start, training_end) != ("2024-01-02", "2026-06-30"):
            raise ValueError("real-data consensus calibration period mismatch")
        member_order_raw = raw.get("scorer_member_order")
        if not isinstance(member_order_raw, Sequence) or isinstance(
            member_order_raw, (str, bytes)
        ):
            raise ValueError("scorer_member_order must be a list")
        member_order = tuple(str(value) for value in member_order_raw)
        if member_order != FORMAL_SCORER_MEMBER_ORDER:
            raise ValueError("scorer_member_order differs from the formal member set")
        missing_available = sorted(set(member_order).difference(available_scorers))
        if missing_available:
            raise ValueError(f"formal consensus scorers are unavailable: {missing_available}")

        groups = _parse_dependency_groups(raw, available_scorers=member_order)
        if groups != dict(FORMAL_FAMILY_GROUPS):
            raise ValueError("dependency_groups differ from the formal structure")

        scorer_cdf_raw = _required_mapping(raw, "scorer_cdfs")
        if set(scorer_cdf_raw) != set(member_order):
            raise ValueError("scorer_cdfs must define every formal scorer exactly once")
        scorer_cdfs = {
            member: FrozenEmpiricalCdf.from_mapping(
                _required_mapping(scorer_cdf_raw, member),
                expected_method_id="weighted_positive_conditional_right_continuous_v1",
            )
            for member in member_order
        }

        within_raw = _required_mapping(raw, "within_family")
        if set(within_raw) != {"L", "P", "C", "R"}:
            raise ValueError("within_family must define exactly L/P/C/R")
        beta: dict[str, float] = {}
        for family_id in ("L", "P", "C", "R"):
            values = _required_mapping(within_raw, family_id)
            _bounded_float(
                values.get("m_eff"),
                f"within_family.{family_id}.m_eff",
                minimum=1.0,
                maximum=float(len(groups[family_id])),
            )
            beta[family_id] = _bounded_float(
                values.get("beta"),
                f"within_family.{family_id}.beta",
                minimum=0.0,
                maximum=1.0,
            )

        family_cdf_raw = _required_mapping(raw, "family_cdfs")
        if set(family_cdf_raw) != {"L", "P", "C", "R"}:
            raise ValueError("family_cdfs must define exactly L/P/C/R")
        family_cdfs = {
            family_id: FrozenEmpiricalCdf.from_mapping(
                _required_mapping(family_cdf_raw, family_id),
                expected_method_id="weighted_full_distribution_right_continuous_v1",
            )
            for family_id in ("L", "P", "C", "R")
        }
        cross = _required_mapping(raw, "cross_family")
        _bounded_float(
            cross.get("m_eff"), "cross_family.m_eff", minimum=1.0, maximum=4.0
        )
        alpha = _bounded_float(
            cross.get("alpha"), "cross_family.alpha", minimum=0.0, maximum=1.0
        )
        threshold = _family_float_mapping(
            raw, "family_threshold", minimum=0.0, maximum=1.0
        )
        identity_keys = (
            "business_revision",
            "calculation_contract_hash",
            "config_hash",
            "kernel_bundle_hash",
            "scorer_member_set_hash",
            "estimator_id",
        )
        identity = {key: _required_string(raw, key) for key in identity_keys}
        for key in identity_keys[1:5]:
            if len(identity[key]) != 64 or any(
                character not in "0123456789abcdef" for character in identity[key]
            ):
                raise ValueError(f"{key} must be a lowercase SHA-256")
        input_hashes = _required_mapping(raw, "input_hashes")
        if not input_hashes:
            raise ValueError("input_hashes must not be empty")
        identity["input_hashes"] = dict(input_hashes)
        canonical = json.dumps(
            raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return cls(
            calibration_id=_required_string(raw, "calibration_id"),
            calibration_status="approved",
            training_start=training_start,
            training_end=training_end,
            return_labels_read=False,
            scorer_transform="weighted_positive_conditional_right_continuous_v1",
            family_groups=MappingProxyType(groups),
            within_family_increment_budget=MappingProxyType(
                {
                    family_id: beta[family_id] * (len(groups[family_id]) - 1)
                    for family_id in ("L", "P", "C", "R")
                }
            ),
            family_power=MappingProxyType({family_id: 1.0 for family_id in "LPCR"}),
            family_threshold=MappingProxyType(threshold),
            cross_family_increment_budget=alpha * 3.0,
            unapproved_default=False,
            bundle_hash=hashlib.sha256(canonical).hexdigest(),
            scorer_member_order=member_order,
            scorer_cdfs=MappingProxyType(scorer_cdfs),
            within_family_beta=MappingProxyType(beta),
            family_cdfs=MappingProxyType(family_cdfs),
            cross_family_alpha=alpha,
            bundle_identity=MappingProxyType(identity),
        )

    @property
    def family_ids(self) -> tuple[str, ...]:
        return tuple(self.family_groups)

    def family_members(self, family_id: str) -> tuple[str, ...]:
        return tuple(
            member for group in self.family_groups[family_id] for member in group.members
        )

    def rank_discounts(self, family_id: str, group_count: int) -> np.ndarray:
        if self.within_family_beta:
            result = np.ones(group_count, dtype=np.float64)
            if group_count > 1:
                result[1:] = self.within_family_beta[family_id]
            result.setflags(write=False)
            return result
        return _rank_discounts(
            group_count,
            self.within_family_increment_budget[family_id],
        )

    def cross_family_rank_discounts(self) -> np.ndarray:
        if self.cross_family_alpha is not None:
            result = np.ones(len(self.family_ids), dtype=np.float64)
            result[1:] = self.cross_family_alpha
            result.setflags(write=False)
            return result
        return _rank_discounts(len(self.family_ids), self.cross_family_increment_budget)

    def calibrate_scorer(
        self, values: np.ndarray, *, member_id: str | None = None
    ) -> np.ndarray:
        if self.scorer_cdfs:
            if member_id is None or member_id not in self.scorer_cdfs:
                raise ValueError("formal scorer calibration requires a frozen member id")
            return self.scorer_cdfs[member_id].transform(values)
        if self.scorer_transform != "identity_v1":  # pragma: no cover - fail closed
            raise ValueError("unsupported consensus scorer transform")
        return np.asarray(values, dtype=np.float64)

    def calibrate_family(self, family_id: str, values: np.ndarray) -> np.ndarray:
        if self.family_cdfs:
            return self.family_cdfs[family_id].transform(values)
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


def _parse_dependency_groups(
    raw: Mapping[str, object], *, available_scorers: Sequence[str]
) -> dict[str, tuple[DependencyGroup, ...]]:
    membership = _required_mapping(raw, "dependency_groups")
    families = ("L", "P", "C", "R")
    if set(membership) != set(families):
        raise ValueError("consensus dependency groups must define exactly L/P/C/R")
    available = set(str(value) for value in available_scorers)
    result: dict[str, tuple[DependencyGroup, ...]] = {}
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
        result[family_id] = tuple(groups)
    if len(all_members) != len(set(all_members)):
        raise ValueError("a scorer cannot belong to multiple consensus dependency groups")
    return result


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
