"""Vectorized Open5m count/all-orders proxy-bank reduction."""

from __future__ import annotations

from dataclasses import dataclass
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
from .formal_preregister_loader import CountProxyRegistry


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
            "c01_periodic_c",
            "c02_fixed_c",
            "c03_volpart_c",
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
            "f01_cancel_c",
            "f02_cfrac_c",
            "f03_curg_hybrid_c",
            "f04_subhuman_50ms_c",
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

    def __post_init__(self) -> None:
        order_ids = np.asarray(self.order_ids, dtype=np.int64)
        family = np.asarray(self.family_values, dtype=np.float64)
        union = np.asarray(self.union, dtype=np.float64)
        if family.shape != (len(order_ids), len(self.family_ids)):
            raise ValueError("mechanism family matrix has invalid shape")
        if union.shape != order_ids.shape:
            raise ValueError("mechanism union must match the order axis")
        if not np.isfinite(family).all() or not np.isfinite(union).all():
            raise ValueError("mechanism evidence must be finite")
        if np.any((family < 0.0) | (family > 1.0)) or np.any(
            (union < 0.0) | (union > 1.0)
        ):
            raise ValueError("mechanism evidence must be inside [0, 1]")
        order_ids.setflags(write=False)
        family.setflags(write=False)
        union.setflags(write=False)
        object.__setattr__(self, "order_ids", order_ids)
        object.__setattr__(self, "family_values", family)
        object.__setattr__(self, "union", union)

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

    def __post_init__(self) -> None:
        values = dict(self.factor_values)
        expected = (*self.formal_factor_ids, *self.diagnostic_factor_ids)
        if tuple(values) != expected:
            raise ValueError("proxy-bank values must follow the registry order")
        if len(values) != 495 or len(self.formal_factor_ids) != 490:
            raise ValueError("proxy-bank result must contain 490+5 factors")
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
) -> MechanismEvidence:
    """Take the row-wise maximum inside L/P/C/R and then across families."""

    ids = np.asarray(order_ids, dtype=np.int64)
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
    )


def build_formal_proxy_bank(
    *,
    registry: CountProxyRegistry,
    aggregation_context: AggregationContext,
    scorer_scores: Mapping[str, object],
    order_contexts: ContextMatrixResult,
    window_states: WindowStateResult,
    purpose_values: Mapping[str, float],
    mechanisms: MechanismEvidence | None = None,
) -> ProxyBankResult:
    """Generate the complete 495-column bank from shared stock-day matrices."""

    if not isinstance(registry, CountProxyRegistry):
        raise TypeError("registry must be a CountProxyRegistry")
    if registry.projections != ("total", "buy", "sell", "net", "absnet"):
        raise ValueError("unsupported count proxy projection order")
    if not np.array_equal(aggregation_context.order_id, order_contexts.order_ids):
        raise ValueError("order context axis differs from aggregation context")

    formal_matrix = np.column_stack(
        [_aligned_scores(scorer_scores[name], aggregation_context.order_id) for name in registry.scorers]
    )
    mechanisms = mechanisms or build_mechanism_evidence(
        aggregation_context.order_id, scorer_scores
    )
    if not np.array_equal(mechanisms.order_ids, aggregation_context.order_id):
        raise ValueError("mechanism evidence differs from the aggregation order axis")
    values: dict[str, float] = {}

    ax = mechanisms.union[:, None] * order_contexts.values
    az = mechanisms.union[:, None] * window_states.values[None, :]
    joint_projection = reduce_count_directional_matrix(
        aggregation_context,
        np.column_stack((formal_matrix, ax, az)),
        minimum=-1.0,
        maximum=1.0,
    )
    base_stop = formal_matrix.shape[1]
    context_stop = base_stop + ax.shape[1]
    base_projection = _slice_projection(joint_projection, 0, base_stop)
    _append_projection_values(
        values,
        registry.formal_factor_ids[: len(registry.scorers) * len(registry.projections)],
        base_projection,
        item_count=len(registry.scorers),
        projections=registry.projections,
    )

    base_mask = aggregation_context.count_base_mask
    denominator = float(aggregation_context.window_count)
    sorted_families = np.sort(mechanisms.family_values, axis=1)[:, ::-1]
    if denominator:
        consensus = (
            float(np.sum(sorted_families[base_mask, 0]) / denominator),
            float(np.sum(mechanisms.family_values[base_mask]) / (4.0 * denominator)),
            float(np.sum(sorted_families[base_mask, 1]) / denominator),
            float(np.sum(sorted_families[base_mask, 2]) / denominator),
        )
    else:
        consensus = (math.nan,) * 4
    suffix = f"__den_all_orders__{registry.factor_window_token}"
    for factor_id, value in zip(
        registry.consensus_factor_ids, consensus, strict=True
    ):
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
    _append_projection_values(
        values,
        state_ids,
        state_projection,
        item_count=len(window_states.ids),
        projections=registry.projections,
    )

    for purpose_id, numbered_id in zip(
        registry.purposes, registry.purpose_factor_ids, strict=True
    ):
        factor_id = f"{numbered_id}{suffix}"
        raw_value = purpose_values.get(
            purpose_id,
            purpose_values.get(f"{purpose_id}{suffix}", math.nan),
        )
        value = float(raw_value)
        if denominator and not math.isfinite(value):
            raise ValueError(f"purpose factor {purpose_id} is missing or non-finite")
        values[factor_id] = value

    for alias, factor_id in zip(
        registry.diagnostics,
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
        "context_matrix_shape": list(order_contexts.values.shape),
        "window_state_shape": list(window_states.values.shape),
        "buy_sell_grouped_sum_passes": 1,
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
