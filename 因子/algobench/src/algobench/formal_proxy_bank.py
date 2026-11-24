"""Vectorized Open5m count/all-orders proxy-bank reduction."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np

from .formal_aggregation import (
    AggregationContext,
    CountDirectionalProjection,
    reduce_count_directional_matrix,
)
from .formal_contexts import ContextMatrixResult, WindowStateResult
from .formal_consensus import FrozenConsensusCalibration
from .formal_preregister_loader import CountProxyRegistry, COUNT_PROXY_RAW_BANK_SCHEMA_VERSION
from .cancel_phase_registry import render_cancel_phase_column

MECHANISM_FAMILY_ALIASES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "L": tuple(f"f{value:02d}" for value in range(1, 8)),
        "P": (
            "f10_repost_cf_c",
            "f10_repost_rf_c",
            "f10_repost_both_c",
            "f11_urgentrep_c",
            "f12_residrep_c",
            "f13_refresh_c",
            "f14_pricesave_c",
            "f15_aggrep_c",
            "f16_queueimp_c",
            "f17_split_c",
            "f18_merge_c",
            "f19_c2mkt_c",
            "f20_fillre_c",
            "f21_repburst_c",
            "f51_revcycle_c",
            "f52_costcycle_c",
        ),
        "C": (
            "f26_aggburst_c",
            "f27_childseq_c",
            "f28_liqswitch_c",
            "f29_softrun_c",
            "f30_longrun_c",
            "f31_hcrun_c",
            "f32_reprice_c",
            "f33_bbofollow_c",
            "f34_queueopt_c",
            "f35_costsave_c",
            "f36_escalate_c",
            "f37_complete_c",
            "f38_adaptive_c",
            "f40_iceberg_c",
            "f41_reactive_c",
        ),
        "R": (
            "f42_bq_own_c",
            "f42_bq_opp_c",
            "f43_qdformal_c",
            "f44_deplete_c",
            "f45_spread_nar_c",
            "f45_spread_wid_c",
            "f46_imbflip_c",
            "f47_voljump_c",
        ),
    }
)

# The lifecycle family has short registry aliases, unlike its equations in the
# preregistration text. Keep the explicit names here to make drift impossible.
MECHANISM_FAMILY_ALIASES = MappingProxyType(
    {
        **dict(MECHANISM_FAMILY_ALIASES),
        "L": (
            "f02_cfrac_c",
            "f03_curg_hybrid_c",
            "f04_fastcancel_1s_c",
            "f05_fleet_c",
            "f06_touchfleet_c",
            "f07_pfexit_c",
        ),
    }
)

@dataclass(frozen=True)
class MechanismEvidence:
    order_ids: np.ndarray
    family_ids: tuple[str, ...]
    family_values: np.ndarray
    union: np.ndarray
    observable: np.ndarray | None = None
    family_observable: np.ndarray | None = None
    active_family_count: np.ndarray | None = None
    effective_family_count: np.ndarray | None = None
    audit: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        order_ids = np.asarray(self.order_ids, dtype=np.int64)
        family = np.asarray(self.family_values, dtype=np.float64)
        union = np.asarray(self.union, dtype=np.float64)
        observable = (
            np.ones(len(order_ids), dtype=bool)
            if self.observable is None
            else np.asarray(self.observable, dtype=bool)
        )
        family_observable = (
            np.ones_like(family, dtype=bool)
            if self.family_observable is None
            else np.asarray(self.family_observable, dtype=bool)
        )
        active_family_count = (
            np.zeros(len(order_ids), dtype=np.float64)
            if self.active_family_count is None
            else np.asarray(self.active_family_count, dtype=np.float64)
        )
        effective_family_count = (
            np.zeros(len(order_ids), dtype=np.float64)
            if self.effective_family_count is None
            else np.asarray(self.effective_family_count, dtype=np.float64)
        )
        if family.shape != (len(order_ids), len(self.family_ids)):
            raise ValueError("mechanism family matrix has invalid shape")
        if union.shape != order_ids.shape:
            raise ValueError("mechanism union must match the order axis")
        if observable.shape != order_ids.shape:
            raise ValueError("mechanism observability must match the order axis")
        if family_observable.shape != family.shape:
            raise ValueError("mechanism family observability has invalid shape")
        if active_family_count.shape != order_ids.shape:
            raise ValueError("active family count must match the order axis")
        if effective_family_count.shape != order_ids.shape:
            raise ValueError("effective family count must match the order axis")
        if not np.isfinite(family).all() or not np.isfinite(union).all():
            raise ValueError("mechanism evidence must be finite")
        if np.any((family < 0.0) | (family > 1.0)) or np.any(
            (union < 0.0) | (union > 1.0)
        ):
            raise ValueError("mechanism evidence must be inside [0, 1]")
        if np.any((active_family_count < 0.0) | (active_family_count > 4.0)):
            raise ValueError("active family count must be inside [0, 4]")
        if np.any((effective_family_count < 0.0) | (effective_family_count > 4.0)):
            raise ValueError("effective family count must be inside [0, 4]")
        order_ids.setflags(write=False)
        family.setflags(write=False)
        union.setflags(write=False)
        observable.setflags(write=False)
        family_observable.setflags(write=False)
        active_family_count.setflags(write=False)
        effective_family_count.setflags(write=False)
        object.__setattr__(self, "order_ids", order_ids)
        object.__setattr__(self, "family_values", family)
        object.__setattr__(self, "union", union)
        object.__setattr__(self, "observable", observable)
        object.__setattr__(self, "family_observable", family_observable)
        object.__setattr__(self, "active_family_count", active_family_count)
        object.__setattr__(self, "effective_family_count", effective_family_count)
        object.__setattr__(self, "audit", MappingProxyType(dict(self.audit or {})))

    def family(self, family_id: str) -> np.ndarray:
        return self.family_values[:, self.family_ids.index(family_id)]


@dataclass(frozen=True)
class ProxyBankResult:
    registry_hash: str
    factor_values: Mapping[str, float]
    formal_factor_ids: tuple[str, ...]
    diagnostic_factor_ids: tuple[str, ...]
    mechanisms: MechanismEvidence
    telemetry: Mapping[str, object]
    order_audit: Mapping[str, np.ndarray] = field(default_factory=dict)

    def __post_init__(self) -> None:
        values = dict(self.factor_values)
        expected = (*self.formal_factor_ids, *self.diagnostic_factor_ids)
        if tuple(values) != expected:
            raise ValueError("proxy-bank values must follow the registry order")
        if len(values) != len(expected):
            raise ValueError("proxy-bank result inventory is inconsistent")
        object.__setattr__(self, "factor_values", MappingProxyType(values))
        object.__setattr__(self, "telemetry", MappingProxyType(dict(self.telemetry)))


@dataclass(frozen=True)
class ProxyFactorBlock:
    block_id: str
    factor_ids: tuple[str, ...]
    values: np.ndarray
    manifest: Mapping[str, object]

    def __post_init__(self) -> None:
        values = np.asarray(self.values, dtype=np.float64)
        if values.shape != (len(self.factor_ids),):
            raise ValueError("factor block values do not match factor ids")
        values.setflags(write=False)
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "manifest", MappingProxyType(dict(self.manifest)))


def build_mechanism_evidence(
    order_ids: np.ndarray,
    scorer_scores: Mapping[str, object],
    *,
    scorer_observable: Mapping[str, object] | None = None,
    calibration: FrozenConsensusCalibration | None = None,
    raw_member_contract: bool = False,
    union_a: bool = False,
) -> MechanismEvidence:
    """Build either the frozen legacy maximum or Scheme-B consensus evidence."""

    ids = np.asarray(order_ids, dtype=np.int64)
    if raw_member_contract:
        if calibration is not None:
            raise ValueError("raw member consensus does not accept a fitted calibration")
        return _build_raw_member_evidence(ids, scorer_scores, scorer_observable, union_a=union_a)
    if calibration is not None:
        return _build_calibrated_mechanism_evidence(
            ids,
            scorer_scores,
            scorer_observable=scorer_observable,
            calibration=calibration,
        )
    family_ids = tuple(MECHANISM_FAMILY_ALIASES)
    family_values = np.zeros((len(ids), len(family_ids)), dtype=np.float64)
    for family_position, family_id in enumerate(family_ids):
        members = MECHANISM_FAMILY_ALIASES[family_id]
        missing = [name for name in members if name not in scorer_scores]
        if missing:
            raise KeyError(f"mechanism family {family_id} is missing scorers: {missing}")
        matrix = np.column_stack(
            [_aligned_scores(scorer_scores[name], ids) for name in members]
        )
        family_values[:, family_position] = np.max(matrix, axis=1)
    union = np.max(family_values, axis=1)
    return MechanismEvidence(
        order_ids=ids,
        family_ids=family_ids,
        family_values=family_values,
        union=union,
        audit={"definition": "legacy_nested_max_v2"},
    )


def _build_raw_member_evidence(ids, scorer_scores, scorer_observable, *, union_a=False):
    from .formal_consensus import FORMAL_FAMILY_GROUPS, FORMAL_SCORER_MEMBER_ORDER
    if len(FORMAL_SCORER_MEMBER_ORDER) != 63:
        raise ValueError("raw consensus requires the frozen 63 members")
    family_ids = ("L", "P", "C", "R")
    values = np.zeros((len(ids), 4))
    observed = np.zeros_like(values, dtype=bool)
    winner_counts = {}
    from .formal_scoring_workspace import ScorerMatrix
    if isinstance(scorer_scores, ScorerMatrix):
        if not np.array_equal(ids, scorer_scores.order_ids):
            raise ValueError('scoring matrix order axis differs from mechanism context')
        groups = [tuple(member for group in FORMAL_FAMILY_GROUPS[family] for member in group.members)
                  for family in family_ids]
        if union_a:
            from .sse_visible_v3 import EXCLUDED_MEMBERS
            groups = [tuple(name for name in group if name not in EXCLUDED_MEMBERS) for group in groups]
        members = tuple(name for group in groups for name in group)
        positions = [scorer_scores.column_index[name] for name in members]
        masks = [_aligned_observable(scorer_observable[name], ids)
            if scorer_observable is not None and name in scorer_observable else None for name in members]
        offsets = np.cumsum([0, *map(len, groups)], dtype=np.int64)
        from .formal_array_native import current_array_native_execution, load_array_library
        settings = current_array_native_execution()
        reduced = (load_array_library(settings.build_manifest).score_family_maxima(
            scorer_scores.contributions, positions, offsets, masks) if settings.enabled else None)
        if reduced is None:
            matrix = scorer_scores.contributions[:, positions]
            mask = np.ones(matrix.shape, dtype=bool)
            if scorer_observable is not None:
                for position, available in enumerate(masks):
                    if available is not None:
                        mask[:, position] = available
                matrix = np.where(mask, matrix, 0.)
            values = np.maximum.reduceat(matrix, offsets[:-1], axis=1)
            observed = np.logical_or.reduceat(mask, offsets[:-1], axis=1)
            wins = np.empty(len(members), dtype=np.int64)
            for column, (start, end) in enumerate(zip(offsets[:-1], offsets[1:], strict=True)):
                winners = matrix[:, start:end].argmax(axis=1)
                wins[start:end] = np.bincount(winners[values[:, column] > 0.], minlength=end-start)
        else:
            values, observed, wins = reduced
        winner_counts = {name: int(count) for name, count in zip(members, wins, strict=True)}
        return MechanismEvidence(order_ids=ids, family_ids=family_ids, family_values=values,
            union=values.max(axis=1), observable=observed.any(axis=1), family_observable=observed,
            audit={'definition': 'sse-visible-v3' if union_a else 'raw_observable_nested_max_63_v1',
                'winner_counts': winner_counts, 'member_count': 57 if union_a else 63,
                'coverage': float(np.mean(observed.any(axis=1))) if len(ids) else 0.})
    for column, family in enumerate(family_ids):
        members = tuple(member for group in FORMAL_FAMILY_GROUPS[family] for member in group.members)
        if union_a:
            from .sse_visible_v3 import EXCLUDED_MEMBERS
            members = tuple(name for name in members if name not in EXCLUDED_MEMBERS)
        matrix, mask = [], []
        for name in members:
            raw = scorer_scores[name]
            raw = raw.reindex(ids).to_numpy(dtype=float) if hasattr(raw, "reindex") else np.asarray(raw, dtype=float)
            valid = np.isfinite(raw)
            if scorer_observable is not None and name in scorer_observable:
                given = scorer_observable[name]
                valid &= given.reindex(ids).fillna(False).to_numpy(dtype=bool) if hasattr(given, "reindex") else np.asarray(given, dtype=bool)
            if raw.shape != ids.shape or np.any(valid & ((raw < 0) | (raw > 1))):
                raise ValueError(f"invalid raw member values: {name}")
            matrix.append(np.where(valid, raw, 0.))
            mask.append(valid)
        matrix, mask = np.column_stack(matrix), np.column_stack(mask)
        values[:, column] = matrix.max(axis=1)
        observed[:, column] = mask.any(axis=1)
        winners = matrix.argmax(axis=1)
        positive = values[:, column] > 0
        winner_counts.update({name: int(np.count_nonzero(positive & (winners == j))) for j, name in enumerate(members)})
    return MechanismEvidence(order_ids=ids, family_ids=family_ids, family_values=values,
        union=values.max(axis=1), observable=observed.any(axis=1), family_observable=observed,
        audit={"definition": "sse-visible-v3" if union_a else "raw_observable_nested_max_63_v1", "winner_counts": winner_counts,
               "member_count": 57 if union_a else 63, "coverage": float(np.mean(observed.any(axis=1))) if len(ids) else 0.})


def _build_calibrated_mechanism_evidence(
    ids: np.ndarray,
    scorer_scores: Mapping[str, object],
    *,
    scorer_observable: Mapping[str, object] | None,
    calibration: FrozenConsensusCalibration,
) -> MechanismEvidence:
    family_ids = calibration.family_ids
    family_values = np.zeros((len(ids), len(family_ids)), dtype=np.float64)
    family_observable = np.zeros_like(family_values, dtype=bool)
    representative_counts: dict[str, int] = {}
    group_anchor_counts: dict[str, int] = {}
    family_anchor_counts = {family_id: 0 for family_id in family_ids}
    family_group_count: dict[str, int] = {}

    for family_position, family_id in enumerate(family_ids):
        groups = calibration.family_groups[family_id]
        group_values = np.zeros((len(ids), len(groups)), dtype=np.float64)
        group_observable = np.zeros_like(group_values, dtype=bool)
        for group_position, group in enumerate(groups):
            missing = [name for name in group.members if name not in scorer_scores]
            if missing:
                raise KeyError(
                    f"mechanism dependency group {group.group_id} is missing scorers: {missing}"
                )
            matrix = np.column_stack(
                [
                    calibration.calibrate_scorer(
                        _aligned_scores(scorer_scores[name], ids),
                        member_id=name,
                    )
                    for name in group.members
                ]
            )
            if scorer_observable is None:
                observed = np.ones_like(matrix, dtype=bool)
            else:
                observed = np.column_stack(
                    [
                        _aligned_observable(scorer_observable.get(name), ids)
                        for name in group.members
                    ]
                )
            complete = np.all(observed, axis=1)
            representative = np.max(matrix, axis=1)
            representative = np.where(complete, representative, 0.0)
            group_values[:, group_position] = representative
            group_observable[:, group_position] = complete
            positive = complete & (representative > 0.0)
            if np.any(positive):
                winners = np.argmax(matrix[positive], axis=1)
                for member_position, member in enumerate(group.members):
                    representative_counts[member] = representative_counts.get(member, 0) + int(
                        np.count_nonzero(winners == member_position)
                    )

        complete_family = np.all(group_observable, axis=1)
        order = np.argsort(group_values, axis=1, kind="stable")[:, ::-1]
        sorted_groups = np.take_along_axis(group_values, order, axis=1)
        discounts = calibration.rank_discounts(family_id, len(groups))
        family_raw = 1.0 - (1.0 - sorted_groups[:, 0]) * np.prod(
            1.0 - sorted_groups[:, 1:] * discounts[1:], axis=1
        )
        calibrated_family = calibration.calibrate_family(family_id, family_raw)
        family_values[:, family_position] = np.where(
            complete_family, calibrated_family, 0.0
        )
        family_observable[:, family_position] = complete_family
        positive_family = complete_family & (family_raw > 0.0)
        if np.any(positive_family):
            winning_groups = order[positive_family, 0]
            for group_position, group in enumerate(groups):
                key = f"{family_id}:{group.group_id}"
                group_anchor_counts[key] = int(
                    np.count_nonzero(winning_groups == group_position)
                )
        family_group_count[family_id] = len(groups)

    observable = np.all(family_observable, axis=1)
    family_order = np.argsort(family_values, axis=1, kind="stable")[:, ::-1]
    sorted_families = np.take_along_axis(family_values, family_order, axis=1)
    cross_discounts = calibration.cross_family_rank_discounts()
    union = 1.0 - (1.0 - sorted_families[:, 0]) * np.prod(
        1.0 - sorted_families[:, 1:] * cross_discounts[1:], axis=1
    )
    union = np.where(observable, union, 0.0)
    positive_union = observable & (union > 0.0)
    if np.any(positive_union):
        winners = family_order[positive_union, 0]
        for family_position, family_id in enumerate(family_ids):
            family_anchor_counts[family_id] = int(
                np.count_nonzero(winners == family_position)
            )

    thresholds = np.asarray(
        [calibration.family_threshold[family_id] for family_id in family_ids],
        dtype=np.float64,
    )
    active_matrix = (family_values > 0.0) & (
        family_values >= thresholds[None, :]
    )
    active = np.sum(active_matrix, axis=1).astype(np.float64)
    active = np.where(observable, active, 0.0)
    denominators = 1.0 - thresholds
    excess = np.zeros_like(family_values)
    regular = denominators > 0.0
    excess[:, regular] = np.maximum(
        (family_values[:, regular] - thresholds[None, regular])
        / denominators[None, regular],
        0.0,
    )
    terminal = ~regular
    if np.any(terminal):
        excess[:, terminal] = active_matrix[:, terminal].astype(np.float64)
    excess_sum = np.sum(excess, axis=1)
    excess_square_sum = np.sum(excess * excess, axis=1)
    effective = np.zeros(len(ids), dtype=np.float64)
    positive_excess = observable & (excess_sum > 0.0)
    effective[positive_excess] = (
        excess_sum[positive_excess] ** 2 / excess_square_sum[positive_excess]
    )

    active_combinations: dict[str, int] = {}
    for mask_value in range(1, 1 << len(family_ids)):
        expected = np.asarray(
            [bool(mask_value & (1 << index)) for index in range(len(family_ids))]
        )
        label = "+".join(
            family_id
            for index, family_id in enumerate(family_ids)
            if mask_value & (1 << index)
        )
        active_combinations[label] = int(
            np.count_nonzero(observable & np.all(active_matrix == expected, axis=1))
        )

    anchor = sorted_families[:, 0]
    increment = np.where(observable, union - anchor, 0.0)
    audit = {
        "schema_version": "open5m-consensus-audit-v1",
        "definition": "calibrated_dependency_adjusted_noisy_or",
        "calibration_id": calibration.calibration_id,
        "calibration_status": calibration.calibration_status,
        "calibration_sha256": calibration.bundle_hash,
        "unapproved_default": calibration.unapproved_default,
        "order_count": int(len(ids)),
        "consensus_observable_count": int(np.count_nonzero(observable)),
        "family_observable_count": {
            family_id: int(np.count_nonzero(family_observable[:, position]))
            for position, family_id in enumerate(family_ids)
        },
        "family_group_count": family_group_count,
        "scorer_representative_count": dict(sorted(representative_counts.items())),
        "group_family_anchor_count": dict(sorted(group_anchor_counts.items())),
        "family_union_anchor_count": family_anchor_counts,
        "active_family_combination_count": active_combinations,
        "positive_union_count": int(np.count_nonzero(positive_union)),
        "multi_family_increment_count": int(np.count_nonzero(increment > 1e-12)),
        "union_sum": float(np.sum(union)),
        "strongest_family_sum": float(np.sum(np.where(observable, anchor, 0.0))),
        "multi_family_increment_sum": float(np.sum(increment)),
        "active_family_count_sum": float(np.sum(active)),
        "effective_family_count_sum": float(np.sum(effective)),
    }
    return MechanismEvidence(
        order_ids=ids,
        family_ids=family_ids,
        family_values=family_values,
        union=union,
        observable=observable,
        family_observable=family_observable,
        active_family_count=active,
        effective_family_count=effective,
        audit=audit,
    )


def reduce_source_projections(*, registry, aggregation_context, scorer_scores):
    """Reduce an explicit subset of registered base scorers with the bank reducer."""
    aliases = tuple(name for name in registry.scorers if name in scorer_scores)
    if not aliases or set(aliases) != set(scorer_scores):
        raise ValueError('source projection requires a nonempty registered scorer subset')
    from .formal_scoring_workspace import ScorerMatrix
    if isinstance(scorer_scores, ScorerMatrix):
        if not np.array_equal(scorer_scores.order_ids, aggregation_context.order_id):
            raise ValueError('scoring matrix order axis differs from aggregation context')
        matrix = (scorer_scores.contributions if aliases == scorer_scores.names else
                  scorer_scores.contributions[:, [scorer_scores.column_index[name] for name in aliases]])
    else:
        matrix = np.column_stack([_aligned_scores(scorer_scores[name], aggregation_context.order_id)
                                  for name in aliases])
    projection = reduce_count_directional_matrix(aggregation_context, matrix, minimum=-1.0, maximum=1.0)
    registered = [str(item['factor_id']) for item in registry.manifest
                  if item.get('kind') == 'base_scorer_projection']
    values, position = {}, 0
    for name in registry.scorers:
        for direction in registry.source_projections[name]:
            column = registered[position]
            position += 1
            if name in aliases:
                values[column] = float(getattr(projection, direction)[aliases.index(name)])
    if position != len(registered):
        raise ValueError('base scorer projection inventory differs from registry')
    return values


def build_formal_proxy_bank(
    *,
    registry: CountProxyRegistry,
    aggregation_context: AggregationContext,
    scorer_scores: Mapping[str, object],
    order_contexts: ContextMatrixResult,
    window_states: WindowStateResult,
    purpose_values: Mapping[str, float],
    mechanisms: MechanismEvidence | None = None,
    scorer_observable: Mapping[str, object] | None = None,
    phase_values: Mapping[str, object] | None = None,
) -> ProxyBankResult:
    """Generate the complete versioned count-proxy bank."""

    if not isinstance(registry, CountProxyRegistry):
        raise TypeError("registry must be a CountProxyRegistry")
    raw_bank = registry.schema_version == COUNT_PROXY_RAW_BANK_SCHEMA_VERSION
    if registry.projections != (("buy", "sell") if raw_bank else ("total", "buy", "sell", "net", "absnet")):
        raise ValueError("unsupported count proxy projection order")
    if not np.array_equal(aggregation_context.order_id, order_contexts.order_ids):
        raise ValueError("order context axis differs from aggregation context")

    from .formal_scoring_workspace import ScorerMatrix
    if isinstance(scorer_scores, ScorerMatrix):
        count = len(registry.scorers)
        if (scorer_scores.names[:count] != tuple(registry.scorers)
                or not np.array_equal(scorer_scores.order_ids, aggregation_context.order_id)):
            raise ValueError('scoring matrix differs from the registered members or order axis')
        formal_matrix = scorer_scores.contributions[:, :count]
    else:
        formal_matrix = np.column_stack(
            [_aligned_scores(scorer_scores[name], aggregation_context.order_id) for name in registry.scorers]
        )
    mechanisms = mechanisms or build_mechanism_evidence(
        aggregation_context.order_id,
        scorer_scores,
        scorer_observable=scorer_observable,
        calibration=registry.consensus_calibration,
        raw_member_contract=raw_bank,
    )
    if not np.array_equal(mechanisms.order_ids, aggregation_context.order_id):
        raise ValueError("mechanism evidence differs from the aggregation order axis")
    values: dict[str, float] = {}

    ax = mechanisms.union[:, None] * order_contexts.values
    if raw_bank:
        ax = np.where(order_contexts.coverage & mechanisms.observable[:, None], ax, 0.0)
    # A window state is constant over orders; its directional mean factorizes.
    az = mechanisms.union[:, None] if raw_bank else mechanisms.union[:, None] * window_states.values[None, :]
    sorted_families = np.sort(mechanisms.family_values, axis=1)[:, ::-1]
    consensus_orders = np.column_stack((mechanisms.union, np.mean(mechanisms.family_values, axis=1), sorted_families[:, 1:3])) if raw_bank else np.empty((len(formal_matrix), 0))
    joint_projection = reduce_count_directional_matrix(
        aggregation_context,
        np.column_stack((formal_matrix, ax, az, consensus_orders)),
        minimum=-1.0,
        maximum=1.0,
    )
    base_stop = formal_matrix.shape[1]
    context_stop = base_stop + ax.shape[1]
    base_projection = _slice_projection(joint_projection, 0, base_stop)
    base_factor_ids = tuple(
        str(item["factor_id"])
        for item in registry.manifest
        if item.get("kind") == "base_scorer_projection"
    )
    expected_base_count = sum(
        len(registry.source_projections[scorer]) for scorer in registry.scorers
    )
    if len(base_factor_ids) != expected_base_count:
        raise ValueError("base scorer projection inventory differs from the registry")
    projection_arrays = {
        "total": base_projection.total,
        "buy": base_projection.buy,
        "sell": base_projection.sell,
        "net": base_projection.net,
        "absnet": base_projection.absnet,
    }
    factor_position = 0
    for scorer_position, scorer in enumerate(registry.scorers):
        for projection_id in registry.source_projections[scorer]:
            values[base_factor_ids[factor_position]] = float(
                projection_arrays[projection_id][scorer_position]
            )
            factor_position += 1

    base_mask = aggregation_context.count_base_mask
    denominator = float(aggregation_context.window_count)
    eligible = base_mask & mechanisms.observable
    mechanism_audit = dict(mechanisms.audit)
    order_audit_parts = []
    if raw_bank:
        from .formal_consensus import FORMAL_FAMILY_GROUPS, FORMAL_SCORER_MEMBER_ORDER
        from .formal_raw_consensus_audit import maximum_audit
        member_columns, member_observables = {}, {}
        for name in FORMAL_SCORER_MEMBER_ORDER:
            raw = scorer_scores[name]
            raw = raw.reindex(aggregation_context.order_id).to_numpy(dtype=float) if hasattr(raw, "reindex") else np.asarray(raw, dtype=float)
            member_columns[name] = raw
            member_observables[name] = np.isfinite(raw)
            if scorer_observable is not None and name in scorer_observable:
                member_observables[name] &= _aligned_observable(scorer_observable[name], aggregation_context.order_id)
        side_masks = {"buy": aggregation_context.buy_side_mask, "sell": aggregation_context.sell_side_mask,
            "unknown": aggregation_context.unknown_side_mask}
        groups = {"all": FORMAL_SCORER_MEMBER_ORDER, **{
            family: tuple(member for group in FORMAL_FAMILY_GROUPS[family] for member in group.members)
            for family in mechanisms.family_ids}}
        if mechanisms.audit.get('definition') == 'sse-visible-v3':
            from .sse_visible_v3 import union_inventory
            families = union_inventory()
            groups = {'all': tuple(member for members in families.values() for member in members), **families}
        directional = {}
        audit_order = np.argsort(aggregation_context.order_id[base_mask], kind="stable")
        for group_index, (group, members) in enumerate(groups.items()):
            def retain(columns):
                expected_values = mechanisms.union if group == "all" else mechanisms.family(group)
                expected_observed = mechanisms.observable if group == "all" else mechanisms.family_observable[:, mechanisms.family_ids.index(group)]
                expected_values = expected_values[base_mask][audit_order]
                expected_observed = expected_observed[base_mask][audit_order]
                if (not np.array_equal(columns["observed_member_count"] > 0, expected_observed)
                    or not np.array_equal(columns["maximum"][expected_observed], expected_values[expected_observed])):
                    raise ValueError(f"order maximum audit disagrees with scored mechanism: {group}")
                order_audit_parts.append({"mechanism_group": np.full(len(columns["order_id"]), group_index, dtype=np.int8), **columns})
            directional[group] = maximum_audit(aggregation_context.order_id, members, member_columns,
                member_observables, base_mask, side_masks, evidence_sink=retain)
        mechanism_audit["directional_maxima"] = directional
        mechanism_audit["order_audit_group_order"] = list(groups)
        mechanism_audit["audit_universe"] = "all_valid_deduplicated_new_orders_in_factor_window"
    if not raw_bank:
        if denominator:
            if registry.consensus_calibration is None:
                consensus = (
                    float(np.sum(sorted_families[base_mask, 0]) / denominator),
                    float(np.sum(mechanisms.family_values[base_mask]) / (4.0 * denominator)),
                    float(np.sum(sorted_families[base_mask, 1]) / denominator),
                    float(np.sum(sorted_families[base_mask, 2]) / denominator),
                )
            else:
                consensus = (
                    float(np.sum(mechanisms.union[eligible]) / denominator),
                    float(np.sum(mechanisms.active_family_count[eligible]) / (4.0 * denominator)),
                    float(np.sum(sorted_families[eligible, 1]) / denominator),
                    float(np.sum(sorted_families[eligible, 2]) / denominator),
                    float(np.sum(mechanisms.effective_family_count[eligible]) / denominator),
                )
        else:
            consensus = (math.nan,) * len(registry.consensus_factor_ids)
    suffix = f"__den_all_orders__{registry.factor_window_token}"
    if raw_bank:
        consensus_start = context_stop + az.shape[1]
        consensus_projection = _slice_projection(joint_projection, consensus_start, consensus_start + consensus_orders.shape[1])
        _append_projection_values(values,
            tuple(f"{factor_id}__side_{side}{suffix}" for factor_id in registry.consensus_factor_ids for side in registry.projections),
            consensus_projection, item_count=len(registry.consensus_factor_ids), projections=registry.projections)
    else:
        for factor_id, value in zip(registry.consensus_factor_ids, consensus, strict=True):
            values[f"{factor_id}{suffix}"] = value

    context_projection = _slice_projection(
        joint_projection, base_stop, context_stop
    )
    context_ids = tuple(
        f"{factor_id}__side_{projection}{suffix}"
        for factor_id in registry.context_factor_ids
        for projection in registry.projections
    )
    _append_projection_values(
        values,
        context_ids,
        context_projection,
        item_count=len(order_contexts.ids),
        projections=registry.projections,
    )

    state_projection = _slice_projection(
        joint_projection, context_stop, context_stop + az.shape[1]
    )
    state_ids = tuple(
        f"{factor_id}__side_{projection}{suffix}"
        for factor_id in registry.window_state_factor_ids
        for projection in registry.projections
    )
    if raw_bank:
        for position, factor_id in enumerate(registry.window_state_factor_ids):
            for side in registry.projections:
                attention = float(getattr(state_projection, side)[0])
                values[f"{factor_id}__side_{side}{suffix}"] = (
                    attention * float(window_states.values[position])
                    if window_states.coverage[position] else math.nan)
    else:
        _append_projection_values(values, state_ids, state_projection,
            item_count=len(window_states.ids), projections=registry.projections)

    for purpose_id, numbered_id in zip(
        registry.purposes, registry.purpose_factor_ids, strict=True
    ):
        if raw_bank:
            for side in registry.projections:
                key = f"{purpose_id}__side_{side}"
                if key not in purpose_values:
                    raise ValueError(f"purpose factor {key} is missing")
                value = float(purpose_values[key])
                if math.isinf(value) or (math.isfinite(value) and not -1.0 <= value <= 1.0):
                    raise ValueError(f"purpose factor {key} is outside [-1, 1]")
                output_id = f"{numbered_id}__side_{side}{suffix}"
                if output_id in registry.formal_factor_ids:
                    values[output_id] = value
            continue
        factor_id = f"{numbered_id}{suffix}"
        raw_value = purpose_values.get(
            purpose_id,
            purpose_values.get(f"{purpose_id}{suffix}", math.nan),
        )
        value = float(raw_value)
        if denominator and not math.isfinite(value):
            raise ValueError(f"purpose factor {purpose_id} is missing or non-finite")
        values[factor_id] = value

    expected_phase_ids = tuple(
        render_cancel_phase_column(spec) for spec in registry.cancel_phase_specs
    )
    supplied_phase = dict(phase_values or {})
    if set(supplied_phase) != set(expected_phase_ids):
        missing = sorted(set(expected_phase_ids).difference(supplied_phase))
        unexpected = sorted(set(supplied_phase).difference(expected_phase_ids))
        raise ValueError(
            f"phase values differ from registry: missing={missing} unexpected={unexpected}"
        )
    for factor_id in expected_phase_ids:
        raw_phase_value = np.asarray(supplied_phase[factor_id])
        if raw_phase_value.ndim != 0 or raw_phase_value.dtype.kind not in "iuf":
            raise ValueError(f"phase values must be numeric scalars: {factor_id}")
        phase_value = float(raw_phase_value)
        if math.isinf(phase_value):
            raise ValueError(f"phase values cannot be infinite: {factor_id}")
        values[factor_id] = phase_value

    for alias, factor_id in zip(
        registry.diagnostics if registry.diagnostic_factor_ids else (),
        registry.diagnostic_factor_ids,
        strict=True,
    ):
        diagnostic = _aligned_scores(scorer_scores[alias], aggregation_context.order_id)
        values[factor_id] = (
            float(np.sum(diagnostic[base_mask]) / denominator)
            if denominator
            else math.nan
        )

    expected = (*registry.formal_factor_ids, *registry.diagnostic_factor_ids)
    if set(values) != set(expected):
        missing = sorted(set(expected).difference(values))
        unexpected = sorted(set(values).difference(expected))
        raise ValueError(
            f"proxy bank differs from registry: missing={missing} unexpected={unexpected}"
        )
    ordered = {factor_id: float(values[factor_id]) for factor_id in expected}
    telemetry = {
        "schema_version": "open5m-count-proxy-bank-v2",
        "registry_hash": registry.registry_hash,
        "formal_candidates": len(registry.formal_factor_ids),
        "diagnostics": len(registry.diagnostic_factor_ids),
        "total_columns": len(expected),
        "all_order_denominator": denominator,
        "scorer_matrix_shape": list(formal_matrix.shape),
        "mechanism_matrix_shape": list(mechanisms.family_values.shape),
        "mechanism_consensus_observable_count": int(np.count_nonzero(eligible)),
        "mechanism_consensus_observable_share": (
            float(np.count_nonzero(eligible) / denominator) if denominator else math.nan
        ),
        "mechanism_audit": mechanism_audit,
        "context_matrix_shape": list(order_contexts.values.shape),
        "window_state_shape": list(window_states.values.shape),
        "window_state_attention": {side: float(getattr(state_projection, side)[0])
            for side in registry.projections} if raw_bank else {},
        "buy_sell_grouped_sum_passes": 2 if registry.schema_version == COUNT_PROXY_RAW_BANK_SCHEMA_VERSION else 1,
        "unknown_side_order_count": int(
            np.count_nonzero(
                aggregation_context.count_base_mask
                & aggregation_context.unknown_side_mask
            )
        ),
    }
    return ProxyBankResult(
        registry_hash=registry.registry_hash,
        factor_values=ordered,
        formal_factor_ids=registry.formal_factor_ids,
        diagnostic_factor_ids=registry.diagnostic_factor_ids,
        mechanisms=mechanisms,
        telemetry=telemetry,
        order_audit={name: np.concatenate([part[name] for part in order_audit_parts])
            for name in order_audit_parts[0]} if order_audit_parts else {},
    )


def factor_blocks(
    result: ProxyBankResult,
    *,
    block_columns: int = 64,
    window_hash: str = "",
    denominator_schema_hash: str = "",
    context_schema_hash: str = "",
) -> tuple[ProxyFactorBlock, ...]:
    """Split one result into independently identifiable fixed-width blocks."""

    width = int(block_columns)
    if width <= 0:
        raise ValueError("block_columns must be positive")
    factor_ids = (*result.formal_factor_ids, *result.diagnostic_factor_ids)
    raw_values = np.asarray(
        [result.factor_values[factor_id] for factor_id in factor_ids],
        dtype=np.float64,
    )
    blocks: list[ProxyFactorBlock] = []
    for start in range(0, len(factor_ids), width):
        ids = tuple(factor_ids[start : start + width])
        block_id = f"block_{start // width:03d}"
        identity = {
            "block_id": block_id,
            "registry_hash": result.registry_hash,
            "window_hash": str(window_hash),
            "denominator_schema_hash": str(denominator_schema_hash),
            "context_schema_hash": str(context_schema_hash),
            "factor_ids": list(ids),
        }
        identity["block_hash"] = hashlib.sha256(
            json.dumps(identity, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        blocks.append(
            ProxyFactorBlock(
                block_id=block_id,
                factor_ids=ids,
                values=raw_values[start : start + width],
                manifest=identity,
            )
        )
    return tuple(blocks)


def _append_projection_values(
    target: dict[str, float],
    factor_ids: Sequence[str],
    projection: CountDirectionalProjection,
    *,
    item_count: int,
    projections: Sequence[str],
) -> None:
    arrays = {
        "total": projection.total,
        "buy": projection.buy,
        "sell": projection.sell,
        "net": projection.net,
        "absnet": projection.absnet,
    }
    if len(factor_ids) != item_count * len(projections):
        raise ValueError("projection factor id inventory has invalid size")
    position = 0
    for item in range(item_count):
        for projection_id in projections:
            target[str(factor_ids[position])] = float(arrays[projection_id][item])
            position += 1


def _slice_projection(
    projection: CountDirectionalProjection,
    start: int,
    stop: int,
) -> CountDirectionalProjection:
    return CountDirectionalProjection(
        total=projection.total[start:stop],
        buy=projection.buy[start:stop],
        sell=projection.sell[start:stop],
        net=projection.net[start:stop],
        absnet=projection.absnet[start:stop],
        denominator=projection.denominator,
    )


def _aligned_scores(raw: object, order_ids: np.ndarray) -> np.ndarray:
    if isinstance(raw, np.ndarray):
        values = np.asarray(raw, dtype=np.float64)
        if values.shape != order_ids.shape:
            raise ValueError("scorer vector must match the order axis")
    else:
        try:
            import pandas as pd

            if isinstance(raw, pd.Series):
                values = pd.to_numeric(raw.reindex(order_ids), errors="coerce").to_numpy(
                    dtype=np.float64, copy=True
                )
            else:
                values = np.asarray(raw, dtype=np.float64)
        except (TypeError, ValueError) as exc:
            raise ValueError("scorer values must be an aligned array or indexed Series") from exc
        if values.shape != order_ids.shape:
            raise ValueError("scorer vector must match the order axis")
    observed = np.isfinite(values)
    if np.any(observed & ((values < 0.0) | (values > 1.0))):
        raise ValueError("scorer evidence must be inside [0, 1]")
    result = np.where(observed, values, 0.0).astype(np.float64, copy=False)
    result.setflags(write=False)
    return result


def _aligned_observable(raw: object, order_ids: np.ndarray) -> np.ndarray:
    if raw is None:
        return np.zeros(len(order_ids), dtype=bool)
    if isinstance(raw, np.ndarray):
        values = np.asarray(raw, dtype=bool)
    else:
        try:
            import pandas as pd

            if isinstance(raw, pd.Series):
                values = raw.reindex(order_ids, fill_value=False).to_numpy(
                    dtype=bool, copy=True
                )
            else:
                values = np.asarray(raw, dtype=bool)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "scorer observability must be an aligned array or indexed Series"
            ) from exc
    if values.shape != order_ids.shape:
        raise ValueError("scorer observability must match the order axis")
    result = values.astype(bool, copy=False)
    result.setflags(write=False)
    return result
