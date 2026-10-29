"""Exact bounded reducers fused into the accepted pair-candidate stream."""

from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass, replace
from concurrent.futures import ThreadPoolExecutor
import hashlib
import math
import time
from types import MappingProxyType
from typing import Callable, Iterable, Mapping

import numpy as np
import pandas as pd
import pyarrow as pa

try:  # Optional locally; installed in the formal server runtime.
    from numba import njit
except ImportError:  # pragma: no cover - no-Numba developer environments.
    njit = None

from .formal_exactness import frame_exactness_identity, frame_exactness_identities, identities_sha256
from .formal_pair_batch_execution import current_pair_batch_execution, parallel_batch_slot
from .formal_pair_native import (current_pair_native_execution, current_native_library,
    score_many, score_workspace_bytes, submit_pair_task, group_update, burst_union)
from .formal_pairing import (
    PAIR_CANDIDATE_BASE_COLUMNS,
    PAIR_CANDIDATE_DERIVED_COLUMNS,
    PairCandidateBatchView,
    PairCandidateBuildStats,
    filter_candidate_sequence,
    reduce_local_best,
    score_candidate_components,
    resolve_pair_quantity_contract,
    SPECIAL_LANE_SIMILARITY_CONTRACT,
)
from .formal_primitives import positive_exponential_decay_array
from .formal_response_engine import (
    ArrayLocalBestPairReducer,
    PairStockContext,
    RESPONSE_EVALUATOR_IMPACT,
    RESPONSE_EXECUTION_MODES,
    ResponseBatchEvaluator,
    ResponseArrayLocalBestReducer,
    ResponseComputeGroup,
    ResponseKernelSignature,
    ResponseOutputSpec,
    ResponseReductionPlan,
    ScoredPairArrays,
    response_reduction_semantics,
)


# 评分与变换扫描这些公共流字段；完整候选 schema 还为赢家科学证据保留其他字段。
PAIR_REDUCER_STREAM_COLUMNS = (
    "channel_no",
    "cancel_order_id",
    "cancel_seq",
    "cancel_ts",
    "replacement_order_id",
    "replacement_submit_seq",
    "replacement_submit_ts",
    "side",
    "sequence_mode",
    "cancel_event_qty",
    "cancel_remaining_before",
    "replacement_submit_qty",
    "old_price_tick",
    "directed_price_change_ticks",
    "cancel_spread_ticks_pre",
    "qty_log_distance_best",
    "price_gate_lane",
    "price_gate_distance_ticks",
    "replacement_marketability",
    "special_marketability_tick_gap",
)


def _stream_scored_columns(signature: "PairScoreSignature") -> tuple[str, ...]:
    quantity_column = {
        "cancelled": "abs_log_qty_ratio_cancelled",
        "residual": "abs_log_qty_ratio_residual",
        "best_of_cancelled_or_residual": "qty_log_distance_best",
    }[signature.quantity_component]
    return tuple(
        dict.fromkeys(
            (
                *PAIR_REDUCER_STREAM_COLUMNS,
                "abs_delta_t_seconds",
                "abs_delta_event_count",
                quantity_column,
                "time_similarity",
                "quantity_similarity",
                "price_similarity",
                "edge_score",
            )
        )
    )


def _parameter_sort_key(value):
    """Keep optional parameter identities ordered without converting missing scales."""
    if value is None:
        return (0,)
    if is_dataclass(value):
        return (1,tuple(_parameter_sort_key(getattr(value,f.name)) for f in fields(value) if f.compare))
    if isinstance(value,tuple):
        return (1,tuple(_parameter_sort_key(item) for item in value))
    return (1,value)


class _ProjectedPairColumns(Mapping[str, np.ndarray]):
    """完整候选 schema 的只读投影；未参与评分的字段只收集赢家行。"""

    def __init__(self, view, columns, positions):
        self.view, self._keys, self.positions = view, tuple(columns), positions
        self._cache = {}
        self.row_count = view.num_rows if positions is None else len(positions)

    def __iter__(self):
        return iter(self._keys)

    def __len__(self):
        return len(self._keys)

    def __getitem__(self, name):
        if name not in self._keys:
            raise KeyError(name)
        if name not in self._cache:
            values = self.view.array(name)
            self._cache[name] = _readonly_array(values if self.positions is None else values[self.positions])
        return self._cache[name]

    def column_dtype(self, name):
        if name not in self._keys:
            raise KeyError(name)
        return self.view.array(name).dtype

    def take_rows(self, name, positions):
        if name not in self._keys:
            raise KeyError(name)
        if name in self._cache:
            return self._cache[name][positions]
        original = positions if self.positions is None else self.positions[positions]
        return self.view.array(name)[original]

    def retained_bytes(self):
        return sum(value.nbytes for value in self._cache.values()) + (0 if self.positions is None else self.positions.nbytes)


class _ScoredPairColumns(Mapping[str, np.ndarray]):
    """只读评分覆盖层，复用基础投影的字段类型和赢家收集。"""

    def __init__(self, source, values=None, excluded=()):
        self.source, self._values, self.excluded = source, MappingProxyType(dict(values or {})), frozenset(excluded)
        self._keys = tuple(name for name in source if name not in self.excluded)
        self._keys += tuple(name for name in self._values if name not in source and name not in self.excluded)

    def __iter__(self):
        return iter(self._keys)

    def __len__(self):
        return len(self._keys)

    @property
    def row_count(self):
        count = getattr(self.source, "row_count", None)
        return count if count is not None else (len(self[self._keys[0]]) if self._keys else 0)

    def __getitem__(self, name):
        if name not in self._keys:
            raise KeyError(name)
        return self._values[name] if name in self._values else self.source[name]

    def column_dtype(self, name):
        if name not in self._keys:
            raise KeyError(name)
        if name in self._values:
            return self._values[name].dtype
        getter = getattr(self.source, "column_dtype", None)
        return getter(name) if getter is not None else self.source[name].dtype

    def take_rows(self, name, positions):
        if name not in self._keys:
            raise KeyError(name)
        if name in self._values:
            return self._values[name][positions]
        getter = getattr(self.source, "take_rows", None)
        return getter(name, positions) if getter is not None else self.source[name][positions]

    def retained_bytes(self):
        getter = getattr(self.source, "retained_bytes", None)
        return (getter() if getter is not None else sum(value.nbytes for value in self.source.values())) + sum(value.nbytes for value in self._values.values())


GROUP_PAIR_LOGICS = frozenset(
    {"split_reallocation", "merge_reallocation", "fill_then_reallocate"}
)
BURST_PAIR_LOGICS = frozenset({"cancel_repost_burst"})
TRANSFORM_PAIR_LOGICS = frozenset(
    {
        "urgent_repost",
        "same_level_refresh",
        "price_saving_repost",
        "aggressive_repost",
        "queue_improving_repost",
        "cancel_to_marketable",
        "queue_dilution_response",
        "best_quote_response",
        "depletion_or_large_trade_response",
        "spread_regime_response",
        "imbalance_flip_response",
        "volatility_jump_response",
        "unexpected_response",
    }
)

BOUNDED_GROUP_COLUMNS = (
    "cancel_order_id",
    "cancel_seq",
    "cancel_ts",
    "cancel_event_qty",
    "replacement_order_id",
    "replacement_submit_seq",
    "replacement_submit_qty",
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "time_similarity",
    "price_similarity",
)


def _pair_source_num_rows(
    source: pd.DataFrame | ScoredPairArrays,
) -> int:
    return (
        source.num_rows
        if isinstance(source, ScoredPairArrays)
        else int(len(source))
    )


def _pair_source_array(
    source: pd.DataFrame | ScoredPairArrays,
    column: str,
    *,
    dtype: object | None = None,
) -> np.ndarray:
    values = (
        source.array(column)
        if isinstance(source, ScoredPairArrays)
        else source[column].to_numpy(copy=False)
    )
    return np.asarray(values, dtype=dtype)


@dataclass(frozen=True, order=True)
class PairScoreSignature:
    sequence: str
    theta_wall_seconds: float
    theta_events: float
    theta_qty: float
    theta_price: float
    p: float
    w_t: float
    w_q: float
    w_p: float
    quantity_component: str = "best_of_cancelled_or_residual"
    include_price: bool = True
    quantity_gate_fraction: float = -1.0
    display_only: bool = False
    theta_marketability_ticks: float | None = None

    @classmethod
    def from_parameters(
        cls,
        params: object,
        *,
        quantity_component: str = "best_of_cancelled_or_residual",
        include_price: bool = True,
    ) -> "PairScoreSignature":
        quantity_component, quantity_gate = resolve_pair_quantity_contract(params, quantity_component)
        return cls(
            sequence=str(getattr(params, "sequence")),
            theta_wall_seconds=float(getattr(params, "theta_wall_seconds")),
            theta_events=float(getattr(params, "theta_events")),
            theta_qty=float(getattr(params, "theta_qty")),
            theta_price=float(
                getattr(
                    params,
                    "theta_price_ticks",
                    getattr(params, "theta_price"),
                )
            ),
            p=float(getattr(params, "p")),
            w_t=float(getattr(params, "w_t")),
            w_q=float(getattr(params, "w_q")),
            w_p=float(getattr(params, "w_p")),
            quantity_component=str(quantity_component),
            include_price=bool(include_price),
            quantity_gate_fraction=quantity_gate,
            display_only=bool(getattr(params, 'display_only', False)),
            theta_marketability_ticks=getattr(params, "theta_marketability_ticks", None),
        )

    @property
    def cache_key(self) -> tuple[object, ...]:
        return (
            self.sequence,
            self.theta_wall_seconds,
            self.theta_events,
            self.theta_qty,
            self.theta_price,
            self.p,
            self.w_t,
            self.w_q,
            self.w_p,
            self.quantity_component,
            self.include_price,
            self.quantity_gate_fraction,
            self.theta_marketability_ticks,
            SPECIAL_LANE_SIMILARITY_CONTRACT,
            *(("display_only",) if self.display_only else ()),
        )


@dataclass(frozen=True, order=True)
class GroupReductionSpec:
    signature: PairScoreSignature
    group_max_orders: int


@dataclass(frozen=True, order=True)
class BurstReductionSpec:
    signature: PairScoreSignature


@dataclass(frozen=True, order=True)
class TransformReductionSpec:
    identity: tuple[object, ...]
    base_logic: str
    signature: PairScoreSignature
    params: object = field(compare=False, hash=False, repr=False)


def pair_transform_identity(
    base_logic: str, params: object
) -> tuple[object, ...]:
    if not is_dataclass(params):
        raise TypeError("pair transform parameters must be a dataclass")
    return (
        str(base_logic),
        tuple((item.name, getattr(params, item.name)) for item in fields(params)),
    )


@dataclass(frozen=True)
class PairReductionPlan:
    signatures: tuple[PairScoreSignature, ...]
    group_specs: tuple[GroupReductionSpec, ...] = ()
    burst_specs: tuple[BurstReductionSpec, ...] = ()
    transform_specs: tuple[TransformReductionSpec, ...] = ()
    bbo_specs: tuple[TransformReductionSpec, ...] = ()
    bbo_support_only: bool = False
    bbo_record_action_diagnostics: bool = False
    bbo_whole_day_actions: bool = False
    response_plan: ResponseReductionPlan = field(
        default_factory=ResponseReductionPlan
    )

    @classmethod
    def from_parameter_specs(
        cls, values: Iterable[tuple[str, object]]
    ) -> "PairReductionPlan":
        signatures: set[PairScoreSignature] = set()
        groups: set[GroupReductionSpec] = set()
        bursts: set[BurstReductionSpec] = set()
        transforms: set[TransformReductionSpec] = set()
        bbo_specs: set[TransformReductionSpec] = set()
        for base_logic, params in values:
            if str(getattr(params, "matching", "match_na")) == "match_na":
                continue
            if base_logic == "best_quote_response" and getattr(params, "contract_version", 1) == 2:
                signature = PairScoreSignature.from_parameters(params, quantity_component="residual", include_price=False)
                signatures.add(signature)
                bbo_specs.add(TransformReductionSpec(pair_transform_identity(base_logic, params), base_logic, signature, params))
                continue
            transform_logic = base_logic in TRANSFORM_PAIR_LOGICS
            if base_logic in {"response_template", "queue_priority_component"}:
                common = PairScoreSignature.from_parameters(
                    params,
                    quantity_component="residual" if base_logic == "response_template" else "best_of_cancelled_or_residual",
                    include_price=False,
                )
            else:
                common = PairScoreSignature.from_parameters(
                    params,
                    include_price=(
                        base_logic == "urgent_repost" or not transform_logic
                    ),
                )
            signatures.add(common)
            if transform_logic:
                transforms.add(
                    TransformReductionSpec(
                        identity=pair_transform_identity(base_logic, params),
                        base_logic=base_logic,
                        signature=common,
                        params=params,
                    )
                )
            if base_logic == "residual_size_repost":
                signatures.add(common)
            if base_logic in GROUP_PAIR_LOGICS:
                groups.add(
                    GroupReductionSpec(
                        signature=common,
                        group_max_orders=int(getattr(params, "group_max_orders")),
                    )
                )
            if base_logic in BURST_PAIR_LOGICS:
                bursts.add(
                    BurstReductionSpec(
                        signature=common,
                    )
                )
        ordered_transforms = tuple(sorted(transforms,key=_parameter_sort_key))
        response_outputs: list[ResponseOutputSpec] = []
        for transform in ordered_transforms:
            if not _is_response_logic(transform.base_logic):
                continue
            evaluator, action_profile, rules = response_reduction_semantics(
                transform.base_logic,
                transform.params,
            )
            kernel = ResponseKernelSignature.from_parameters(transform.params)
            compute_group = ResponseComputeGroup(
                base_logic=transform.base_logic,
                evaluator=evaluator,
                pair_score_signature=transform.signature.cache_key,
                kernel_signature=kernel,
                action_profile_signature=action_profile,
                rule_specs=rules,
            )
            response_outputs.append(
                ResponseOutputSpec(
                    output_identity=transform.identity,
                    base_logic=transform.base_logic,
                    registered_logic=str(
                        getattr(transform.params, "registered_logic", "")
                    ),
                    compute_group=compute_group,
                )
            )
        response_outputs_tuple = tuple(sorted(response_outputs,key=_parameter_sort_key))
        response_plan = ResponseReductionPlan(
            kernel_signatures=tuple(
                sorted(
                    {
                        output.compute_group.kernel_signature
                        for output in response_outputs_tuple
                    }
                )
            ),
            rule_specs=tuple(
                sorted(
                    {
                        rule
                        for output in response_outputs_tuple
                        for rule in output.compute_group.rule_specs
                    }
                )
            ),
            compute_groups=tuple(
                sorted(
                    {
                        output.compute_group
                        for output in response_outputs_tuple
                    },key=_parameter_sort_key,
                )
            ),
            outputs=response_outputs_tuple,
        )
        return cls(
            signatures=tuple(sorted(signatures,key=_parameter_sort_key)),
            group_specs=tuple(sorted(groups,key=_parameter_sort_key)),
            burst_specs=tuple(sorted(bursts,key=_parameter_sort_key)),
            transform_specs=ordered_transforms,
            bbo_specs=tuple(sorted(bbo_specs,key=_parameter_sort_key)),
            response_plan=response_plan,
        )

    @property
    def telemetry_counts(self) -> Mapping[str, int]:
        return MappingProxyType(
            {
                "pair_reduction_signature_count": len(self.signatures),
                "pair_reduction_group_count": len(self.group_specs),
                "pair_reduction_burst_count": len(self.burst_specs),
                "pair_reduction_transform_count": len(self.transform_specs),
                "bbo_global_matching_spec_count": len(self.bbo_specs),
                **{
                    name: int(value)
                    for name, value in self.response_plan.manifest.items()
                    if name.endswith("_count")
                },
            }
        )


class _BoundedGroupView(
    Mapping[tuple[int, ...], pd.DataFrame]
):
    """Immutable lazy group slices over one bounded columnar frame."""

    def __init__(
        self,
        frame: pd.DataFrame | None,
        *,
        group_columns: tuple[str, ...],
        ordinal_column: str,
    ) -> None:
        self._frame = frame
        self._group_columns = group_columns
        self._ordinal_column = ordinal_column
        locations: dict[tuple[int, ...], tuple[int, int]] = {}
        if frame is not None and not frame.empty:
            boundary = np.zeros(len(frame), dtype=bool)
            boundary[0] = True
            for column in group_columns:
                values = frame[column].to_numpy()
                boundary[1:] |= values[1:] != values[:-1]
            starts = np.flatnonzero(boundary)
            ends = np.r_[starts[1:], len(frame)]
            for start, end in zip(starts, ends, strict=True):
                key = tuple(
                    int(frame[column].iat[int(start)])
                    for column in group_columns
                )
                locations[key] = (int(start), int(end))
        self._locations = MappingProxyType(locations)

    def __getitem__(self, key: tuple[int, ...]) -> pd.DataFrame:
        start, end = self._locations[tuple(key)]
        assert self._frame is not None
        return (
            self._frame.iloc[start:end]
            .drop(columns=[self._ordinal_column])
            .reset_index(drop=True)
        )

    def __iter__(self):
        return iter(self._locations)

    def __len__(self) -> int:
        return len(self._locations)

    def array(self, column: str) -> np.ndarray:
        if self._frame is None:
            return np.empty(0)
        return self._frame[str(column)].to_numpy()

    def iter_slices(
        self,
    ) -> Iterable[tuple[tuple[int, ...], int, int]]:
        return (
            (key, start, end)
            for key, (start, end) in self._locations.items()
        )

    def retained_bytes(self) -> int:
        return (
            0
            if self._frame is None
            else int(
                self._frame.memory_usage(
                    index=True, deep=True
                ).sum()
            )
        )


@dataclass(frozen=True)
class PairReductionResult:
    local_best: Mapping[PairScoreSignature, pd.DataFrame]
    split_groups: Mapping[GroupReductionSpec, Mapping[tuple[int, ...], pd.DataFrame]]
    merge_groups: Mapping[GroupReductionSpec, Mapping[tuple[int, ...], pd.DataFrame]]
    burst_evidence: Mapping[
        BurstReductionSpec,
        tuple[tuple[tuple[int, ...], float, pd.Timestamp, str], ...],
    ]
    transformed_local_best: Mapping[tuple[object, ...], pd.DataFrame]
    transform_errors: Mapping[tuple[object, ...], Exception]
    telemetry_counts: Mapping[str, int]
    telemetry_details: Mapping[str, object] = field(default_factory=dict)
    bbo_results: Mapping[tuple[object, ...], object] = field(default_factory=dict)

    def retained_bytes(self) -> int:
        frames = list(self.local_best.values())
        frames.extend(self.transformed_local_best.values())
        frames.extend(result.matches for result in self.bbo_results.values())
        group_bytes = 0
        for groups in (*self.split_groups.values(), *self.merge_groups.values()):
            if isinstance(groups, _BoundedGroupView):
                group_bytes += groups.retained_bytes()
            else:
                frames.extend(groups.values())
        return group_bytes + sum(
            int(frame.memory_usage(index=True, deep=True).sum()) for frame in frames
        )


class LocalBestPairReducer:
    def __init__(self, signature: PairScoreSignature) -> None:
        self.signature = signature
        self._current: pd.DataFrame | None = None
        self.result: pd.DataFrame | None = None

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        del schema, metadata

    def consume(self, batch: pa.RecordBatch) -> None:
        self.consume_scored(_score_record_batch(batch, self.signature))

    def consume_scored(self, frame: pd.DataFrame) -> None:
        self._current = reduce_local_best(self._current, frame)

    def finish(self, *, stats: PairCandidateBuildStats) -> object:
        del stats
        self.result = (
            self._current.reset_index(drop=True)
            if self._current is not None
            else pd.DataFrame(
                columns=[
                    *PAIR_CANDIDATE_BASE_COLUMNS,
                    *PAIR_CANDIDATE_DERIVED_COLUMNS,
                    "time_similarity",
                    "quantity_similarity",
                    "price_similarity",
                    "edge_score",
                ]
            )
        )
        return self.result

    def abort(self, exc: BaseException) -> None:
        del exc
        self._current = None
        self.result = None

    def retained_bytes(self) -> int:
        return (
            0
            if self._current is None
            else int(self._current.memory_usage(index=True, deep=True).sum())
        )


def _bounded_split_offsets_impl(
    cancel_ids: np.ndarray,
    cancel_sequences: np.ndarray,
    replacement_ids: np.ndarray,
    maximum: int,
) -> np.ndarray:
    size = len(cancel_ids)
    selected = np.empty(size, dtype=np.int64)
    retained_ids = np.empty(maximum, dtype=np.int64)
    output_count = 0
    retained_count = 0
    previous_id = np.int64(0)
    previous_sequence = np.int64(0)
    for position in range(size):
        cancel_id = cancel_ids[position]
        cancel_sequence = cancel_sequences[position]
        if (
            position == 0
            or cancel_id != previous_id
            or cancel_sequence != previous_sequence
        ):
            retained_count = 0
            previous_id = cancel_id
            previous_sequence = cancel_sequence
        if retained_count >= maximum:
            continue
        replacement_id = replacement_ids[position]
        duplicate = False
        for retained_position in range(retained_count):
            if retained_ids[retained_position] == replacement_id:
                duplicate = True
                break
        if duplicate:
            continue
        selected[output_count] = position
        output_count += 1
        retained_ids[retained_count] = replacement_id
        retained_count += 1
    return selected[:output_count]


def _bounded_merge_offsets_impl(
    replacement_ids: np.ndarray,
    cancel_ids: np.ndarray,
    cancel_sequences: np.ndarray,
    maximum: int,
) -> np.ndarray:
    size = len(replacement_ids)
    selected = np.empty(size, dtype=np.int64)
    retained_ids = np.empty(maximum, dtype=np.int64)
    retained_sequences = np.empty(maximum, dtype=np.int64)
    output_count = 0
    retained_count = 0
    previous_replacement = np.int64(0)
    for position in range(size):
        replacement_id = replacement_ids[position]
        if position == 0 or replacement_id != previous_replacement:
            retained_count = 0
            previous_replacement = replacement_id
        if retained_count >= maximum:
            continue
        cancel_id = cancel_ids[position]
        cancel_sequence = cancel_sequences[position]
        duplicate = False
        for retained_position in range(retained_count):
            if (
                retained_ids[retained_position] == cancel_id
                and retained_sequences[retained_position] == cancel_sequence
            ):
                duplicate = True
                break
        if duplicate:
            continue
        selected[output_count] = position
        output_count += 1
        retained_ids[retained_count] = cancel_id
        retained_sequences[retained_count] = cancel_sequence
        retained_count += 1
    return selected[:output_count]


def _bounded_state_update_impl(
    group_positions: np.ndarray,
    cancel_ids: np.ndarray,
    cancel_sequences: np.ndarray,
    cancel_timestamps_ns: np.ndarray,
    replacement_ids: np.ndarray,
    replacement_sequences: np.ndarray,
    cancel_quantities: np.ndarray,
    replacement_quantities: np.ndarray,
    delta_times: np.ndarray,
    delta_events: np.ndarray,
    time_similarities: np.ndarray,
    price_similarities: np.ndarray,
    ordinal_start: int,
    counts: np.ndarray,
    state_integers: np.ndarray,
    state_floats: np.ndarray,
    maximum: int,
    merge_mode: bool,
) -> None:
    """Maintain exact top-k group rows in fixed per-group slots."""

    for row_position in range(len(group_positions)):
        group_position = int(group_positions[row_position])
        if group_position < 0:
            continue
        count = int(counts[group_position])
        duplicate = -1
        for slot in range(count):
            if merge_mode:
                same = (
                    state_integers[group_position, slot, 0]
                    == cancel_ids[row_position]
                    and state_integers[group_position, slot, 1]
                    == cancel_sequences[row_position]
                )
            else:
                same = (
                    state_integers[group_position, slot, 3]
                    == replacement_ids[row_position]
                )
            if same:
                duplicate = slot
                break

        insert_at = count
        for slot in range(count):
            left_first = delta_times[row_position]
            right_first = state_floats[group_position, slot, 2]
            left_second = delta_events[row_position]
            right_second = state_floats[group_position, slot, 3]
            left_third = (
                cancel_sequences[row_position]
                if merge_mode
                else replacement_sequences[row_position]
            )
            right_third = state_integers[
                group_position, slot, 1 if merge_mode else 4
            ]
            left_ordinal = ordinal_start + row_position
            right_ordinal = state_integers[group_position, slot, 5]
            less = False
            if np.isnan(right_first):
                less = not np.isnan(left_first)
            elif not np.isnan(left_first):
                if left_first < right_first:
                    less = True
                elif left_first == right_first:
                    if np.isnan(right_second):
                        less = not np.isnan(left_second)
                    elif not np.isnan(left_second):
                        if left_second < right_second:
                            less = True
                        elif left_second == right_second:
                            if left_third < right_third:
                                less = True
                            elif (
                                left_third == right_third
                                and left_ordinal < right_ordinal
                            ):
                                less = True
            if less:
                insert_at = slot
                break

        if duplicate >= 0:
            if insert_at > duplicate:
                # The retained duplicate sorts before or equal to the new row.
                continue
            for slot in range(duplicate, count - 1):
                state_integers[group_position, slot, :] = state_integers[
                    group_position, slot + 1, :
                ]
                state_floats[group_position, slot, :] = state_floats[
                    group_position, slot + 1, :
                ]
            count -= 1
            if insert_at > duplicate:
                insert_at -= 1
        if count >= maximum and insert_at >= maximum:
            continue
        output_count = min(count + 1, maximum)
        for slot in range(output_count - 1, insert_at, -1):
            state_integers[group_position, slot, :] = state_integers[
                group_position, slot - 1, :
            ]
            state_floats[group_position, slot, :] = state_floats[
                group_position, slot - 1, :
            ]
        state_integers[group_position, insert_at, 0] = cancel_ids[
            row_position
        ]
        state_integers[group_position, insert_at, 1] = cancel_sequences[
            row_position
        ]
        state_integers[group_position, insert_at, 2] = cancel_timestamps_ns[
            row_position
        ]
        state_integers[group_position, insert_at, 3] = replacement_ids[
            row_position
        ]
        state_integers[group_position, insert_at, 4] = (
            replacement_sequences[row_position]
        )
        state_integers[group_position, insert_at, 5] = (
            ordinal_start + row_position
        )
        state_floats[group_position, insert_at, 0] = cancel_quantities[
            row_position
        ]
        state_floats[group_position, insert_at, 1] = replacement_quantities[
            row_position
        ]
        state_floats[group_position, insert_at, 2] = delta_times[
            row_position
        ]
        state_floats[group_position, insert_at, 3] = delta_events[
            row_position
        ]
        state_floats[group_position, insert_at, 4] = time_similarities[
            row_position
        ]
        state_floats[group_position, insert_at, 5] = price_similarities[
            row_position
        ]
        counts[group_position] = output_count


if njit is not None:
    _bounded_split_offsets = njit(cache=True)(_bounded_split_offsets_impl)
    _bounded_merge_offsets = njit(cache=True)(_bounded_merge_offsets_impl)
    _bounded_state_update = njit(cache=True)(_bounded_state_update_impl)
else:  # pragma: no cover - exercised by developer environments without Numba.
    _bounded_split_offsets = None
    _bounded_merge_offsets = None
    _bounded_state_update = None


def _bounded_group_frame(selected_integers, selected_floats, ordinal_column):
    if selected_integers.shape[1] == 0:
        return pd.DataFrame(columns=[*BOUNDED_GROUP_COLUMNS, ordinal_column])
    return pd.DataFrame(
        {
            "cancel_order_id": selected_integers[0],
            "cancel_seq": selected_integers[1],
            "cancel_ts": pd.to_datetime(selected_integers[2], unit="ns"),
            "cancel_event_qty": selected_floats[0],
            "replacement_order_id": selected_integers[3],
            "replacement_submit_seq": selected_integers[4],
            "replacement_submit_qty": selected_floats[1],
            "abs_delta_t_seconds": selected_floats[2],
            "abs_delta_event_count": selected_floats[3],
            "time_similarity": selected_floats[4],
            "price_similarity": selected_floats[5],
            ordinal_column: selected_integers[5],
        },
        columns=[*BOUNDED_GROUP_COLUMNS, ordinal_column],
    )


class _BoundedGroupReducer:
    _ORDINAL_COLUMN = "__group_reducer_ordinal"

    def __init__(self, maximum: int) -> None:
        self.maximum = int(maximum)
        self._split_frame: pd.DataFrame | None = None
        self._merge_frame: pd.DataFrame | None = None
        self._next_ordinal = 0
        self._context: PairStockContext | None = None
        self._split_counts: np.ndarray | None = None
        self._merge_counts: np.ndarray | None = None
        self._split_integers: np.ndarray | None = None
        self._merge_integers: np.ndarray | None = None
        self._split_floats: np.ndarray | None = None
        self._merge_floats: np.ndarray | None = None

    def bind_context(self, context: PairStockContext) -> None:
        self._context = context
        if _bounded_state_update is None:
            return
        self._split_counts = np.zeros(
            len(context.cancel_prestate), dtype=np.int8
        )
        self._merge_counts = np.zeros(len(context.lifecycle), dtype=np.int8)
        self._split_integers = np.zeros(
            (len(context.cancel_prestate), self.maximum, 6), dtype=np.int64
        )
        self._merge_integers = np.zeros(
            (len(context.lifecycle), self.maximum, 6), dtype=np.int64
        )
        self._split_floats = np.zeros(
            (len(context.cancel_prestate), self.maximum, 6), dtype=np.float64
        )
        self._merge_floats = np.zeros(
            (len(context.lifecycle), self.maximum, 6), dtype=np.float64
        )

    def consume(
        self, frame: pd.DataFrame | ScoredPairArrays
    ) -> None:
        if not _pair_source_num_rows(frame):
            return
        missing = sorted(set(BOUNDED_GROUP_COLUMNS) - set(frame.columns))
        if missing:
            raise KeyError(
                f"bounded pair group frame missing columns: {missing}"
            )
        ordinal_start = self._next_ordinal
        self._next_ordinal += _pair_source_num_rows(frame)
        if self._context is not None and _bounded_state_update is not None:
            cancel_ids = _pair_source_array(
                frame, "cancel_order_id", dtype=np.int64
            )
            cancel_sequences = _pair_source_array(
                frame, "cancel_seq", dtype=np.int64
            )
            cancel_timestamps_ns = _pair_source_array(
                frame, "cancel_ts", dtype="datetime64[ns]"
            ).view(np.int64)
            replacement_ids = _pair_source_array(
                frame, "replacement_order_id", dtype=np.int64
            )
            replacement_sequences = _pair_source_array(
                frame, "replacement_submit_seq", dtype=np.int64
            )
            cancel_quantities = _pair_source_array(
                frame, "cancel_event_qty", dtype=np.float64
            )
            replacement_quantities = _pair_source_array(
                frame, "replacement_submit_qty", dtype=np.float64
            )
            delta_times = _pair_source_array(
                frame, "abs_delta_t_seconds", dtype=np.float64
            )
            delta_events = _pair_source_array(
                frame, "abs_delta_event_count", dtype=np.float64
            )
            time_similarities = _pair_source_array(
                frame, "time_similarity", dtype=np.float64
            )
            price_similarities = _pair_source_array(
                frame, "price_similarity", dtype=np.float64
            )
            split_positions = self._context.cancel_prestate.positions(
                cancel_ids, cancel_sequences
            )
            merge_positions = self._context.lifecycle.positions(
                replacement_ids
            )
            assert self._split_counts is not None
            assert self._merge_counts is not None
            assert self._split_integers is not None
            assert self._merge_integers is not None
            assert self._split_floats is not None
            assert self._merge_floats is not None
            update = group_update if current_pair_native_execution().enabled else _bounded_state_update
            update(
                split_positions,
                cancel_ids,
                cancel_sequences,
                cancel_timestamps_ns,
                replacement_ids,
                replacement_sequences,
                cancel_quantities,
                replacement_quantities,
                delta_times,
                delta_events,
                time_similarities,
                price_similarities,
                ordinal_start,
                self._split_counts,
                self._split_integers,
                self._split_floats,
                self.maximum,
                False,
            )
            update(
                merge_positions,
                cancel_ids,
                cancel_sequences,
                cancel_timestamps_ns,
                replacement_ids,
                replacement_sequences,
                cancel_quantities,
                replacement_quantities,
                delta_times,
                delta_events,
                time_similarities,
                price_similarities,
                ordinal_start,
                self._merge_counts,
                self._merge_integers,
                self._merge_floats,
                self.maximum,
                True,
            )
            self._split_frame = None
            self._merge_frame = None
            return
        if isinstance(frame, ScoredPairArrays):
            frame = pd.DataFrame(
                {
                    column: frame.array(column)
                    for column in BOUNDED_GROUP_COLUMNS
                }
            )
        with_ordinal = frame.loc[:, BOUNDED_GROUP_COLUMNS].copy()
        with_ordinal[self._ORDINAL_COLUMN] = np.arange(
            ordinal_start,
            ordinal_start + _pair_source_num_rows(frame),
            dtype=np.int64,
        )
        self._split_frame = self._update(
            self._split_frame,
            with_ordinal,
            group_columns=("cancel_order_id", "cancel_seq"),
            sort_columns=(
                "abs_delta_t_seconds",
                "abs_delta_event_count",
                "replacement_submit_seq",
            ),
            deduplicate_columns=("replacement_order_id",),
        )
        self._merge_frame = self._update(
            self._merge_frame,
            with_ordinal,
            group_columns=("replacement_order_id",),
            sort_columns=(
                "abs_delta_t_seconds",
                "abs_delta_event_count",
                "cancel_seq",
            ),
            deduplicate_columns=("cancel_order_id", "cancel_seq"),
        )

    def _update(
        self,
        current: pd.DataFrame | None,
        frame: pd.DataFrame,
        *,
        group_columns: tuple[str, ...],
        sort_columns: tuple[str, ...],
        deduplicate_columns: tuple[str, ...],
    ) -> pd.DataFrame:
        combined = (
            frame
            if current is None
            else pd.concat([current, frame], ignore_index=True)
        )
        ordering_columns = (
            *group_columns,
            *sort_columns,
            self._ORDINAL_COLUMN,
        )
        order = np.lexsort(
            tuple(
                combined[column].to_numpy(copy=False)
                for column in reversed(ordering_columns)
            )
        )
        if (
            _bounded_split_offsets is not None
            and group_columns == ("cancel_order_id", "cancel_seq")
            and deduplicate_columns == ("replacement_order_id",)
        ):
            offsets = _bounded_split_offsets(
                combined["cancel_order_id"].to_numpy(
                    dtype=np.int64, copy=False
                )[order],
                combined["cancel_seq"].to_numpy(
                    dtype=np.int64, copy=False
                )[order],
                combined["replacement_order_id"].to_numpy(
                    dtype=np.int64, copy=False
                )[order],
                self.maximum,
            )
            return combined.iloc[order[offsets]].reset_index(drop=True)
        if (
            _bounded_merge_offsets is not None
            and group_columns == ("replacement_order_id",)
            and deduplicate_columns == ("cancel_order_id", "cancel_seq")
        ):
            offsets = _bounded_merge_offsets(
                combined["replacement_order_id"].to_numpy(
                    dtype=np.int64, copy=False
                )[order],
                combined["cancel_order_id"].to_numpy(
                    dtype=np.int64, copy=False
                )[order],
                combined["cancel_seq"].to_numpy(
                    dtype=np.int64, copy=False
                )[order],
                self.maximum,
            )
            return combined.iloc[order[offsets]].reset_index(drop=True)
        ordered = combined.iloc[order]
        unique_positions = np.flatnonzero(
            ~ordered.duplicated(
                [*group_columns, *deduplicate_columns],
                keep="first",
            ).to_numpy()
        )
        if not len(unique_positions):
            return ordered.iloc[:0].reset_index(drop=True)
        group_boundary = np.zeros(len(unique_positions), dtype=bool)
        group_boundary[0] = True
        for column in group_columns:
            values = ordered[column].to_numpy(copy=False)[
                unique_positions
            ]
            group_boundary[1:] |= values[1:] != values[:-1]
        group_starts = np.maximum.accumulate(
            np.where(
                group_boundary,
                np.arange(len(unique_positions), dtype=np.int64),
                0,
            )
        )
        within_group = (
            np.arange(len(unique_positions), dtype=np.int64)
            - group_starts
        )
        selected = unique_positions[within_group < self.maximum]
        return ordered.iloc[selected].reset_index(drop=True)

    @property
    def split(self) -> Mapping[tuple[int, ...], pd.DataFrame]:
        if self._split_counts is not None:
            self._split_frame = self._materialize_state(
                self._split_counts,
                self._split_integers,
                self._split_floats,
            )
        return _BoundedGroupView(
            self._split_frame,
            group_columns=("cancel_order_id", "cancel_seq"),
            ordinal_column=self._ORDINAL_COLUMN,
        )

    @property
    def merge(self) -> Mapping[tuple[int, ...], pd.DataFrame]:
        if self._merge_counts is not None:
            self._merge_frame = self._materialize_state(
                self._merge_counts,
                self._merge_integers,
                self._merge_floats,
            )
        return _BoundedGroupView(
            self._merge_frame,
            group_columns=("replacement_order_id",),
            ordinal_column=self._ORDINAL_COLUMN,
        )

    def retained_bytes(self) -> int:
        state_arrays = (
            self._split_counts,
            self._merge_counts,
            self._split_integers,
            self._merge_integers,
            self._split_floats,
            self._merge_floats,
        )
        if any(value is not None for value in state_arrays):
            return int(
                sum(value.nbytes for value in state_arrays if value is not None)
            )
        return int(
            sum(
                frame.memory_usage(index=True, deep=True).sum()
                for frame in (
                    self._split_frame,
                    self._merge_frame,
                )
                if frame is not None
            )
        )

    def _materialize_state(
        self,
        counts: np.ndarray,
        integers: np.ndarray | None,
        floats: np.ndarray | None,
    ) -> pd.DataFrame:
        if integers is None or floats is None:
            raise RuntimeError("bounded group array state is incomplete")
        group_positions = np.repeat(
            np.arange(len(counts), dtype=np.int64), counts.astype(np.int64)
        )
        if not len(group_positions):
            return pd.DataFrame(
                columns=[*BOUNDED_GROUP_COLUMNS, self._ORDINAL_COLUMN]
            )
        slots = np.concatenate(
            [np.arange(int(count), dtype=np.int64) for count in counts if count]
        )
        selected_integers = integers[group_positions, slots, :].T
        selected_floats = floats[group_positions, slots, :].T
        return _bounded_group_frame(selected_integers, selected_floats, self._ORDINAL_COLUMN)


def _new_component_state(first_seen: int) -> dict[str, object]:
    return {
        "first_seen": first_seen,
        "time_count": 0,
        "time_log_sum": 0.0,
        "time_zero": False,
        "time_invalid": False,
        "price_count": 0,
        "price_log_sum": 0.0,
        "price_zero": False,
        "price_invalid": False,
        "cancels": {},
        "replacements": {},
    }


class _BurstReducer:
    def __init__(self, spec: BurstReductionSpec) -> None:
        self.spec = spec
        self.parent: list[int] = []
        self.cancel_nodes: dict[tuple[int, int], int] = {}
        self.replacement_nodes: dict[int, int] = {}
        self.states: dict[int, dict[str, object]] = {}
        self.edge_number = 0

    def _new_node(self) -> int:
        node = len(self.parent)
        self.parent.append(node)
        self.states[node] = _new_component_state(self.edge_number)
        return node

    def _find(self, node: int) -> int:
        while self.parent[node] != node:
            self.parent[node] = self.parent[self.parent[node]]
            node = self.parent[node]
        return node

    def _union(
        self, left: int, right: int
    ) -> int:
        roots = self._find(left), self._find(right)
        if roots[0] == roots[1]:
            return roots[0]
        keep, drop = min(roots), max(roots)
        self.parent[drop] = keep
        target, source = self.states[keep], self.states.pop(drop)
        target["first_seen"] = min(
            int(target["first_seen"]), int(source["first_seen"])
        )
        for prefix in ("time", "price"):
            target[f"{prefix}_count"] = int(target[f"{prefix}_count"]) + int(
                source[f"{prefix}_count"]
            )
            target[f"{prefix}_log_sum"] = float(
                target[f"{prefix}_log_sum"]
            ) + float(source[f"{prefix}_log_sum"])
            target[f"{prefix}_zero"] = bool(target[f"{prefix}_zero"]) or bool(
                source[f"{prefix}_zero"]
            )
            target[f"{prefix}_invalid"] = bool(
                target[f"{prefix}_invalid"]
            ) or bool(source[f"{prefix}_invalid"])
        for name in ("cancels", "replacements"):
            left_values = target[name]
            right_values = source[name]
            assert isinstance(left_values, dict) and isinstance(right_values, dict)
            for key, value in right_values.items():
                left_values.setdefault(key, value)
        return keep

    def consume(
        self, frame: pd.DataFrame | ScoredPairArrays
    ) -> None:
        horizon_multiplier = (-math.log(0.01)) ** (1.0 / self.spec.signature.p)
        delta_time = _pair_source_array(
            frame, "abs_delta_t_seconds", dtype=np.float64
        )
        delta_events = _pair_source_array(
            frame, "abs_delta_event_count", dtype=np.float64
        )
        positions = np.flatnonzero(
            (delta_time <= self.spec.signature.theta_wall_seconds * horizon_multiplier)
            & (
                delta_events
                <= self.spec.signature.theta_events * horizon_multiplier
            )
        )
        if not len(positions):
            return
        cancel_ids = _pair_source_array(
            frame, "cancel_order_id", dtype=np.int64
        )
        cancel_sequences = _pair_source_array(
            frame, "cancel_seq", dtype=np.int64
        )
        replacement_ids = _pair_source_array(
            frame, "replacement_order_id", dtype=np.int64
        )
        time_similarity = _pair_source_array(
            frame, "time_similarity", dtype=np.float64
        )
        price_similarity = _pair_source_array(
            frame, "price_similarity", dtype=np.float64
        )
        cancel_quantities = _pair_source_array(
            frame, "cancel_event_qty", dtype=np.float64
        )
        replacement_quantities = _pair_source_array(
            frame, "replacement_submit_qty", dtype=np.float64
        )
        cancel_timestamps = _pair_source_array(frame, "cancel_ts")
        cancel_nodes = self.cancel_nodes
        replacement_nodes = self.replacement_nodes
        states = self.states
        find = self._find
        union = self._union
        log = math.log
        isfinite = math.isfinite
        position_number = 0
        while position_number < len(positions):
            first_position = int(positions[position_number])
            cancel_id = int(cancel_ids[first_position])
            cancel_seq = int(cancel_sequences[first_position])
            group_stop = position_number + 1
            while (
                group_stop < len(positions)
                and int(cancel_sequences[positions[group_stop]])
                == cancel_seq
                and int(cancel_ids[positions[group_stop]]) == cancel_id
            ):
                group_stop += 1
            cancel_key = (cancel_id, cancel_seq)
            root = cancel_nodes.get(cancel_key)
            new_cancel = root is None
            if root is None:
                first_replacement_id = int(
                    replacement_ids[first_position]
                )
                first_replacement_root = replacement_nodes.get(
                    first_replacement_id
                )
                root = (
                    self._new_node()
                    if first_replacement_root is None
                    else find(first_replacement_root)
                )
                cancel_nodes[cancel_key] = root
            for raw_position in positions[position_number:group_stop]:
                position = int(raw_position)
                replacement_id = int(replacement_ids[position])
                replacement_root = replacement_nodes.get(replacement_id)
                if replacement_root is None:
                    root = find(root)
                    replacement_nodes[replacement_id] = root
                    state = states[root]
                    replacements = state["replacements"]
                    assert isinstance(replacements, dict)
                    replacements[replacement_id] = (
                        self.edge_number,
                        float(replacement_quantities[position]),
                    )
                else:
                    root = union(root, replacement_root)
                    state = states[root]
                if new_cancel:
                    cancels = state["cancels"]
                    assert isinstance(cancels, dict)
                    cancels[cancel_key] = (
                        self.edge_number,
                        cancel_id,
                        float(cancel_quantities[position]),
                        pd.Timestamp(cancel_timestamps[position]),
                    )
                    new_cancel = False
                time_value = float(time_similarity[position])
                state["time_count"] = int(state["time_count"]) + 1
                if not isfinite(time_value) or time_value < 0.0:
                    state["time_invalid"] = True
                elif time_value == 0.0:
                    state["time_zero"] = True
                else:
                    state["time_log_sum"] = float(state["time_log_sum"]) + log(
                        time_value
                    )
                price_value = float(price_similarity[position])
                state["price_count"] = int(state["price_count"]) + 1
                if not isfinite(price_value) or price_value < 0.0:
                    state["price_invalid"] = True
                elif price_value == 0.0:
                    state["price_zero"] = True
                else:
                    state["price_log_sum"] = float(state["price_log_sum"]) + log(
                        price_value
                    )
                self.edge_number += 1
            cancel_nodes[cancel_key] = root
            position_number = group_stop

    def finish(
        self,
    ) -> tuple[tuple[tuple[int, ...], float, pd.Timestamp, str], ...]:
        evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]] = []
        states = sorted(self.states.values(), key=lambda value: int(value["first_seen"]))
        for number, state in enumerate(states, start=1):
            cancels, replacements = state["cancels"], state["replacements"]
            assert isinstance(cancels, dict) and isinstance(replacements, dict)
            if len(cancels) < 2 or len(replacements) < 2:
                continue
            cancel_values = sorted(cancels.values(), key=lambda value: value[0])
            replacement_values = sorted(
                replacements.items(), key=lambda value: value[1][0]
            )
            total_cancel = sum(float(value[2]) for value in cancel_values)
            total_new = sum(float(value[1][1]) for value in replacement_values)
            quantity = math.exp(
                -abs(math.log((total_new + 1e-12) / (total_cancel + 1e-12)))
                / self.spec.signature.theta_qty
            )
            score = _geometric_mean(
                (
                    _finish_geometric(state, "time"),
                    quantity,
                    _finish_geometric(state, "price"),
                )
            )
            order_ids = (
                *(int(value[1]) for value in cancel_values),
                *(int(value[0]) for value in replacement_values),
            )
            evidence.append(
                (
                    tuple(dict.fromkeys(order_ids)),
                    score,
                    max(pd.Timestamp(value[3]) for value in cancel_values),
                    f"burst_component:{number}",
                )
            )
        return tuple(evidence)


if njit is not None:

    @njit(cache=True)
    def _burst_find_roots(parent: np.ndarray, nodes: np.ndarray) -> np.ndarray:
        roots = np.empty(len(nodes), dtype=np.int64)
        for offset in range(len(nodes)):
            node = int(nodes[offset])
            root = node
            while parent[root] != root:
                root = int(parent[root])
            while parent[node] != node:
                next_node = int(parent[node])
                parent[node] = root
                node = next_node
            roots[offset] = root
        return roots


    @njit(cache=True)
    def _burst_union_batch(
        parent: np.ndarray,
        first_seen: np.ndarray,
        time_count: np.ndarray,
        time_log_sum: np.ndarray,
        time_zero: np.ndarray,
        time_invalid: np.ndarray,
        price_count: np.ndarray,
        price_log_sum: np.ndarray,
        price_zero: np.ndarray,
        price_invalid: np.ndarray,
        cancel_nodes: np.ndarray,
        replacement_nodes: np.ndarray,
        time_similarity: np.ndarray,
        price_similarity: np.ndarray,
    ) -> None:
        for edge in range(len(cancel_nodes)):
            left = int(cancel_nodes[edge])
            while parent[left] != left:
                parent[left] = parent[parent[left]]
                left = int(parent[left])
            right = int(replacement_nodes[edge])
            while parent[right] != right:
                parent[right] = parent[parent[right]]
                right = int(parent[right])
            if left != right:
                keep = min(left, right)
                drop = max(left, right)
                parent[drop] = keep
                first_seen[keep] = min(first_seen[keep], first_seen[drop])
                time_count[keep] += time_count[drop]
                time_log_sum[keep] += time_log_sum[drop]
                time_zero[keep] = time_zero[keep] or time_zero[drop]
                time_invalid[keep] = time_invalid[keep] or time_invalid[drop]
                price_count[keep] += price_count[drop]
                price_log_sum[keep] += price_log_sum[drop]
                price_zero[keep] = price_zero[keep] or price_zero[drop]
                price_invalid[keep] = price_invalid[keep] or price_invalid[drop]
                root = keep
            else:
                root = left
            time_value = float(time_similarity[edge])
            time_count[root] += 1
            if not math.isfinite(time_value) or time_value < 0.0:
                time_invalid[root] = True
            elif time_value == 0.0:
                time_zero[root] = True
            else:
                time_log_sum[root] += math.log(time_value)
            price_value = float(price_similarity[edge])
            price_count[root] += 1
            if not math.isfinite(price_value) or price_value < 0.0:
                price_invalid[root] = True
            elif price_value == 0.0:
                price_zero[root] = True
            else:
                price_log_sum[root] += math.log(price_value)

else:  # pragma: no cover - selected only without the optional accelerator.
    _burst_find_roots = None
    _burst_union_batch = None


class _ArrayBurstReducer:
    """Exact burst connected components with one compiled pass per batch."""

    def __init__(self, spec: BurstReductionSpec) -> None:
        self.spec = spec
        self.capacity = 1024
        self.node_count = 0
        self.edge_number = 0
        self.parent = np.full(self.capacity, -1, dtype=np.int64)
        self.first_seen = np.full(
            self.capacity, np.iinfo(np.int64).max, dtype=np.int64
        )
        self.time_count = np.zeros(self.capacity, dtype=np.int64)
        self.time_log_sum = np.zeros(self.capacity, dtype=np.float64)
        self.time_zero = np.zeros(self.capacity, dtype=bool)
        self.time_invalid = np.zeros(self.capacity, dtype=bool)
        self.price_count = np.zeros(self.capacity, dtype=np.int64)
        self.price_log_sum = np.zeros(self.capacity, dtype=np.float64)
        self.price_zero = np.zeros(self.capacity, dtype=bool)
        self.price_invalid = np.zeros(self.capacity, dtype=bool)
        self.cancel_nodes: dict[tuple[int, int], int] = {}
        self.replacement_nodes: dict[int, int] = {}
        self.node_kind = np.zeros(self.capacity, dtype=np.int8)
        self.node_identity = np.zeros(self.capacity, dtype=np.int64)
        self.node_sequence = np.zeros(self.capacity, dtype=np.int64)
        self.node_quantity = np.zeros(self.capacity, dtype=np.float64)
        self.node_timestamp_ns = np.zeros(self.capacity, dtype=np.int64)
        self.member_first_seen = np.full(
            self.capacity, np.iinfo(np.int64).max, dtype=np.int64
        )

    def _grow(self, needed: int) -> None:
        if needed <= self.capacity:
            return
        new_capacity = self.capacity
        while new_capacity < needed:
            new_capacity *= 2
        for name, fill in (
            ("parent", -1),
            ("first_seen", np.iinfo(np.int64).max),
            ("time_count", 0),
            ("time_log_sum", 0.0),
            ("time_zero", False),
            ("time_invalid", False),
            ("price_count", 0),
            ("price_log_sum", 0.0),
            ("price_zero", False),
            ("price_invalid", False),
            ("node_kind", 0),
            ("node_identity", 0),
            ("node_sequence", 0),
            ("node_quantity", 0.0),
            ("node_timestamp_ns", 0),
            ("member_first_seen", np.iinfo(np.int64).max),
        ):
            current = getattr(self, name)
            grown = np.full(new_capacity, fill, dtype=current.dtype)
            grown[: self.node_count] = current[: self.node_count]
            setattr(self, name, grown)
        self.capacity = new_capacity

    def _new_node(
        self,
        *,
        kind: int,
        identity: int,
        sequence: int,
        quantity: float,
        timestamp_ns: int,
        edge_number: int,
    ) -> int:
        node = self.node_count
        self._grow(node + 1)
        self.node_count += 1
        self.parent[node] = node
        self.first_seen[node] = edge_number
        self.node_kind[node] = kind
        self.node_identity[node] = identity
        self.node_sequence[node] = sequence
        self.node_quantity[node] = quantity
        self.node_timestamp_ns[node] = timestamp_ns
        self.member_first_seen[node] = edge_number
        return node

    def consume(
        self, frame: pd.DataFrame | ScoredPairArrays
    ) -> None:
        horizon_multiplier = (-math.log(0.01)) ** (1.0 / self.spec.signature.p)
        delta_time = _pair_source_array(
            frame, "abs_delta_t_seconds", dtype=np.float64
        )
        delta_events = _pair_source_array(
            frame, "abs_delta_event_count", dtype=np.float64
        )
        positions = np.flatnonzero(
            (delta_time <= self.spec.signature.theta_wall_seconds * horizon_multiplier)
            & (delta_events <= self.spec.signature.theta_events * horizon_multiplier)
        )
        if not len(positions):
            return
        cancel_ids = _pair_source_array(
            frame, "cancel_order_id", dtype=np.int64
        )[positions]
        cancel_sequences = _pair_source_array(
            frame, "cancel_seq", dtype=np.int64
        )[positions]
        replacement_ids = _pair_source_array(
            frame, "replacement_order_id", dtype=np.int64
        )[positions]
        time_similarity = _pair_source_array(
            frame, "time_similarity", dtype=np.float64
        )[positions]
        price_similarity = _pair_source_array(
            frame, "price_similarity", dtype=np.float64
        )[positions]
        cancel_quantities = _pair_source_array(
            frame, "cancel_event_qty", dtype=np.float64
        )[positions]
        replacement_quantities = _pair_source_array(
            frame, "replacement_submit_qty", dtype=np.float64
        )[positions]
        cancel_timestamps = _pair_source_array(
            frame, "cancel_ts", dtype="datetime64[ns]"
        ).astype(np.int64, copy=False)[positions]
        edge_numbers = self.edge_number + np.arange(len(positions), dtype=np.int64)

        cancel_keys = np.rec.fromarrays(
            (cancel_ids, cancel_sequences), names=("order_id", "sequence")
        )
        unique_cancel, cancel_first, cancel_inverse = np.unique(
            cancel_keys, return_index=True, return_inverse=True
        )
        cancel_node_lookup = np.empty(len(unique_cancel), dtype=np.int64)
        for offset, key in enumerate(unique_cancel):
            identity = (int(key.order_id), int(key.sequence))
            node = self.cancel_nodes.get(identity)
            if node is None:
                first = int(cancel_first[offset])
                node = self._new_node(
                    kind=1,
                    identity=identity[0],
                    sequence=identity[1],
                    quantity=float(cancel_quantities[first]),
                    timestamp_ns=int(cancel_timestamps[first]),
                    edge_number=int(edge_numbers[first]),
                )
                self.cancel_nodes[identity] = node
            cancel_node_lookup[offset] = node

        unique_replacement, replacement_first, replacement_inverse = np.unique(
            replacement_ids, return_index=True, return_inverse=True
        )
        replacement_node_lookup = np.empty(len(unique_replacement), dtype=np.int64)
        for offset, identity_value in enumerate(unique_replacement):
            identity = int(identity_value)
            node = self.replacement_nodes.get(identity)
            if node is None:
                first = int(replacement_first[offset])
                node = self._new_node(
                    kind=2,
                    identity=identity,
                    sequence=0,
                    quantity=float(replacement_quantities[first]),
                    timestamp_ns=0,
                    edge_number=int(edge_numbers[first]),
                )
                self.replacement_nodes[identity] = node
            replacement_node_lookup[offset] = node

        if _burst_union_batch is None:
            raise RuntimeError("compiled burst reducer is unavailable")
        union = burst_union if current_pair_native_execution().enabled else _burst_union_batch
        union(
            self.parent,
            self.first_seen,
            self.time_count,
            self.time_log_sum,
            self.time_zero,
            self.time_invalid,
            self.price_count,
            self.price_log_sum,
            self.price_zero,
            self.price_invalid,
            cancel_node_lookup[cancel_inverse],
            replacement_node_lookup[replacement_inverse],
            time_similarity,
            price_similarity,
        )
        self.edge_number += len(positions)

    def finish(
        self,
    ) -> tuple[tuple[tuple[int, ...], float, pd.Timestamp, str], ...]:
        if self.node_count == 0:
            return ()
        if _burst_find_roots is None:
            raise RuntimeError("compiled burst reducer is unavailable")
        nodes = np.arange(self.node_count, dtype=np.int64)
        roots = _burst_find_roots(self.parent, nodes)
        component_roots = sorted(
            set(int(root) for root in roots),
            key=lambda root: int(self.first_seen[root]),
        )
        members_by_root: dict[int, list[int]] = {root: [] for root in component_roots}
        for node, root in enumerate(roots):
            members_by_root[int(root)].append(node)
        evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]] = []
        for number, root in enumerate(component_roots, start=1):
            members = members_by_root[root]
            cancels = sorted(
                (node for node in members if self.node_kind[node] == 1),
                key=lambda node: int(self.member_first_seen[node]),
            )
            replacements = sorted(
                (node for node in members if self.node_kind[node] == 2),
                key=lambda node: int(self.member_first_seen[node]),
            )
            if len(cancels) < 2 or len(replacements) < 2:
                continue
            total_cancel = sum(float(self.node_quantity[node]) for node in cancels)
            total_new = sum(float(self.node_quantity[node]) for node in replacements)
            quantity = math.exp(
                -abs(math.log((total_new + 1e-12) / (total_cancel + 1e-12)))
                / self.spec.signature.theta_qty
            )
            time_value = _finish_array_geometric(
                int(self.time_count[root]),
                float(self.time_log_sum[root]),
                bool(self.time_zero[root]),
                bool(self.time_invalid[root]),
            )
            price_value = _finish_array_geometric(
                int(self.price_count[root]),
                float(self.price_log_sum[root]),
                bool(self.price_zero[root]),
                bool(self.price_invalid[root]),
            )
            score = _geometric_mean((time_value, quantity, price_value))
            order_ids = (
                *(int(self.node_identity[node]) for node in cancels),
                *(int(self.node_identity[node]) for node in replacements),
            )
            evidence.append(
                (
                    tuple(dict.fromkeys(order_ids)),
                    score,
                    pd.Timestamp(
                        max(int(self.node_timestamp_ns[node]) for node in cancels)
                    ),
                    f"burst_component:{number}",
                )
            )
        return tuple(evidence)

    def retained_bytes(self) -> int:
        return int(
            sum(
                getattr(self, name).nbytes
                for name in (
                    "parent",
                    "first_seen",
                    "time_count",
                    "time_log_sum",
                    "time_zero",
                    "time_invalid",
                    "price_count",
                    "price_log_sum",
                    "price_zero",
                    "price_invalid",
                    "node_kind",
                    "node_identity",
                    "node_sequence",
                    "node_quantity",
                    "node_timestamp_ns",
                    "member_first_seen",
                )
            )
        )


def _finish_array_geometric(
    count: int,
    log_sum: float,
    zero: bool,
    invalid: bool,
) -> float:
    if count == 0 or invalid:
        return math.nan
    if zero:
        return 0.0
    return math.exp(log_sum / count)


class PairReducerSink:
    """Score each unique signature once and feed all exact bounded reducers."""

    _pair_sink_kind = "score"

    def __init__(
        self,
        plan: PairReductionPlan,
        *,
        response_execution_mode: str = "legacy",
        capture_exactness_evidence: bool = False,
        enable_adaptive_response_prelookup: bool = False,
    ) -> None:
        response_mode = str(response_execution_mode).strip().lower()
        if response_mode not in RESPONSE_EXECUTION_MODES:
            raise ValueError(
                "response_execution_mode must be one of: "
                + ", ".join(sorted(RESPONSE_EXECUTION_MODES))
            )
        self.plan = plan
        self.response_execution_mode = response_mode
        self.capture_exactness_evidence = bool(
            capture_exactness_evidence
        )
        self.enable_adaptive_response_prelookup = bool(
            enable_adaptive_response_prelookup
        )
        self.locals = {
            signature: (
                ArrayLocalBestPairReducer(
                    empty_columns=_stream_scored_columns(signature)
                )
                if response_mode != "legacy"
                else LocalBestPairReducer(signature)
            )
            for signature in plan.signatures
        }
        self.groups = {
            spec: _BoundedGroupReducer(spec.group_max_orders)
            for spec in plan.group_specs
        }
        self.bursts = {
            spec: (
                _ArrayBurstReducer(spec)
                if _burst_union_batch is not None
                else _BurstReducer(spec)
            )
            for spec in plan.burst_specs
        }
        self._array_response_identities = {
            output.output_identity
            for output in plan.response_plan.outputs
            if output.compute_group.evaluator
            == RESPONSE_EVALUATOR_IMPACT
        } if response_mode != "legacy" else set()
        self.transform_reducers = {
            spec: (
                ResponseArrayLocalBestReducer()
                if spec.identity in self._array_response_identities
                else (
                    ArrayLocalBestPairReducer()
                    if response_mode != "legacy"
                    else LocalBestPairReducer(spec.signature)
                )
            )
            for spec in plan.transform_specs
        }
        self._transforms: dict[
            TransformReductionSpec, Callable[[pd.DataFrame], pd.DataFrame]
        ] = {}
        self._array_transforms: dict[
            TransformReductionSpec,
            Callable[[ScoredPairArrays], np.ndarray],
        ] = {}
        self._transform_errors: dict[TransformReductionSpec, Exception] = {}
        self._telemetry_enabled = True
        self._phase_seconds = {
            "pair_score_derive": 0.0,
            "pair_score_reduce": 0.0,
        }
        self._accepted_batch_count = 0
        self._accepted_pair_rows = 0
        self._special_gap_audited_rows = 0
        self._special_positive_gap_edges = 0
        self._arrow_to_pandas_count = 0
        self._pandas_dataframe_build_count = 0
        self._pandas_dataframe_copy_count = 0
        self._pandas_dataframe_copy_estimated_bytes = 0
        self._response_dataframe_build_count = 0
        self._response_dataframe_copy_count = 0
        self._response_dataframe_copy_bytes = 0
        self._response_candidate_dict_count = 0
        self._response_candidate_list_count = 0
        self._base_projection_seconds = 0.0
        self._market_impact_index_retained_bytes = 0
        self._pair_stock_context: object | None = None
        self._response_evaluator: ResponseBatchEvaluator | None = None
        self._pair_stock_context_retained_bytes = 0
        self._response_stock_context_retained_bytes = 0
        self._market_impacts_dataframe_retained_bytes = 0
        self._signature_metrics = {
            signature: {
                "derive_seconds": 0.0,
                "score_seconds": 0.0,
                "local_best_seconds": 0.0,
                "group_seconds": 0.0,
                "burst_seconds": 0.0,
                "transform_seconds": 0.0,
                "response_seconds": 0.0,
            }
            for signature in plan.signatures
        }
        self._transform_metrics = {
            spec: {
                "calls": 0,
                "edges": 0,
                "seconds": 0.0,
                "errors": 0,
            }
            for spec in plan.transform_specs
        }
        self._bbo_collectors = {}
        self._bbo_inputs = None
        self._native_score_seconds = 0.0
        self._native_score_calls = 0
        self._native_score_producer_calls = 0
        self._native_identity = None
        self.result: PairReductionResult | None = None

    def set_telemetry_enabled(self, enabled: bool) -> None:
        self._telemetry_enabled = bool(enabled)

    @property
    def pair_stock_context(self) -> object | None:
        return self._pair_stock_context

    def bind_context(self, artifacts: object) -> None:
        from .formal_response_engine import (
            PairStockContext,
            build_pair_stock_context,
        )
        from .formal_scorers import (
            build_pair_stream_array_transform,
            build_pair_stream_transform,
        )
        from .formal_scoring_workspace import ScoringWorkspace

        if is_dataclass(artifacts) and hasattr(artifacts, "pair_stock_context"):
            context = getattr(artifacts, "pair_stock_context", None)
            if not isinstance(context, PairStockContext):
                context = build_pair_stock_context(artifacts)
            self._pair_stock_context = context
            self._pair_stock_context_retained_bytes = int(
                context.retained_bytes()
            )
            self._response_stock_context_retained_bytes = int(
                context.response.retained_bytes()
            )
            market_impacts = getattr(
                artifacts, "market_impacts", pd.DataFrame()
            )
            self._market_impacts_dataframe_retained_bytes = (
                int(
                    market_impacts.memory_usage(
                        index=True, deep=True
                    ).sum()
                )
                if (
                    isinstance(market_impacts, pd.DataFrame)
                    and not market_impacts.empty
                )
                else 0
            )
            artifacts = replace(
                artifacts,
                pair_stock_context=context,
            )
            if self.response_execution_mode != "legacy" and self.plan.response_plan.outputs:
                self._response_evaluator = ResponseBatchEvaluator(
                    context=context,
                    plan=self.plan.response_plan,
                    execution_mode=self.response_execution_mode,
                    enable_adaptive_prelookup=(
                        self.enable_adaptive_response_prelookup
                    ),
                    adaptive_prelookup_min_edges=262_144,
                )
            for reducer in (
                *self.locals.values(),
                *self.transform_reducers.values(),
            ):
                if isinstance(
                    reducer,
                    (
                        ArrayLocalBestPairReducer,
                        ResponseArrayLocalBestReducer,
                    ),
                ):
                    reducer.bind_context(context)
            for reducer in self.groups.values():
                reducer.bind_context(context)

        self._native_artifacts = artifacts
        from .formal_bbo_matching import BboResponseCollector, BboResponseInputs
        self._bbo_inputs = BboResponseInputs(artifacts) if self.plan.bbo_specs else None
        self._bbo_collectors = {spec: BboResponseCollector(artifacts, spec.params,
            support_only=self.plan.bbo_support_only, inputs=self._bbo_inputs,
            whole_day_actions=self.plan.bbo_whole_day_actions,
            record_action_diagnostics=self.plan.bbo_record_action_diagnostics) for spec in self.plan.bbo_specs}
        projection_started = time.perf_counter()
        projection_workspace = ScoringWorkspace()
        with projection_workspace.activate():
            self._array_transforms = {
                spec: transform
                for spec in self.plan.transform_specs
                if spec.identity not in self._array_response_identities
                and (
                    transform := build_pair_stream_array_transform(
                        artifacts,
                        spec.params,
                        base_logic=spec.base_logic,
                    )
                )
                is not None
            }
            self._transforms = {
                spec: build_pair_stream_transform(
                    artifacts,
                    spec.params,
                    base_logic=spec.base_logic,
                )
                for spec in self.plan.transform_specs
                if spec.identity not in self._array_response_identities
                and spec not in self._array_transforms
            }
        self._base_projection_seconds += (
            time.perf_counter() - projection_started
        )

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        for reducer in self.locals.values():
            reducer.begin(schema=schema, metadata=metadata)

    def consume(self, batch: pa.RecordBatch) -> None:
        self.consume_view(PairCandidateBatchView.create(batch, metadata={}))

    def consume_view(self, view: PairCandidateBatchView) -> None:
        settings = current_pair_native_execution()
        if settings.enabled and self.plan.signatures:
            tile_rows = settings.maximum_workspace_bytes // score_workspace_bytes(1, len(self.plan.signatures),
                production_algorithms=settings.production_algorithms)
            if tile_rows < 1:
                if settings.production_algorithms:
                    raise MemoryError('native workspace cannot preserve the production pair batch boundary')
                raise MemoryError("native pair score cannot fit one row in the configured workspace")
            if view.num_rows > tile_rows:
                if settings.production_algorithms:
                    raise MemoryError('native workspace cannot preserve the production pair batch boundary')
                # 内部切分保持输入批计数，状态更新仍按原候选顺序。
                self._accepted_batch_count += 1
                self._native_score_subtiles = True
                try:
                    for offset in range(0, view.num_rows, tile_rows):
                        self.consume_view(view.slice(offset, min(tile_rows, view.num_rows-offset)))
                finally:
                    self._native_score_subtiles = False
                return
        expected_dataframe_transforms = (
            len(self.plan.transform_specs)
            - len(self._array_response_identities)
        )
        if (
            len(self._transforms) + len(self._array_transforms)
            != expected_dataframe_transforms
        ):
            raise RuntimeError("pair transform reducers have no bound artifact context")
        if not getattr(self, '_native_score_subtiles', False):
            self._accepted_batch_count += 1
        self._accepted_pair_rows += int(view.num_rows)
        if {"price_gate_lane", "special_marketability_tick_gap"}.issubset(view.column_names):
            lane = np.asarray(view.array("price_gate_lane"))
            gap = np.asarray(view.array("special_marketability_tick_gap"), dtype=np.float64)
            self._special_gap_audited_rows += int(view.num_rows)
            self._special_positive_gap_edges += int(np.count_nonzero(
                (lane == "special_or_marketable") & (gap > 0)
            ))
        response_outputs = tuple(
            _transform_label(spec)
            for spec in self.plan.transform_specs
            if _is_response_logic(spec.base_logic)
        )
        if response_outputs:
            _emit_pair_progress(
                immediate=False,
                phase="response",
                batch_index=self._accepted_batch_count,
                batch_count_if_known=None,
                accepted_pairs_batch=int(view.num_rows),
                accepted_pairs_total=int(self._accepted_pair_rows),
                response_output_identities=response_outputs,
            )
        derive_started = (
            time.perf_counter() if self._telemetry_enabled else None
        )
        scored_arrays_by_signature: dict[
            PairScoreSignature,
            ScoredPairArrays,
        ] = {}
        projected_by_sequence: dict[
            str,
            Mapping[str, np.ndarray],
        ] = {}
        anchor_positions_by_sequence: dict[str, np.ndarray] = {}
        score_component_cache: dict[
            tuple[object, ...],
            np.ndarray,
        ] = {}
        base_cancel_anchor_positions: np.ndarray | None = None
        base_sequence_values: np.ndarray | None = None
        frame_signatures = {
            signature
            for signature, reducer in self.locals.items()
            if isinstance(reducer, LocalBestPairReducer)
        }
        frame_signatures.update(spec.signature for spec in self._transforms)
        native_scores = None
        if current_pair_native_execution().enabled:
            native_started = time.perf_counter()
            producer_codes = getattr(view, '_native_score_codes', None)
            native_scores = score_many(self._project_view_sequence(view, 'seq_both'), self.plan.signatures,
                _producer_codes=producer_codes)
            self._native_score_seconds += time.perf_counter() - native_started
            self._native_score_calls += 1
            self._native_score_producer_calls += int(producer_codes is not None)
            self._native_identity = current_native_library().identity
        if isinstance(self._pair_stock_context, PairStockContext):
            base_cancel_anchor_positions = _readonly_array(
                self._pair_stock_context.cancel_prestate.positions(
                    view.array("cancel_order_id"),
                    view.array("cancel_seq"),
                )
            )
            base_sequence_values = np.asarray(
                view.array("sequence_mode")
            )
        for signature in self.plan.signatures:
            started = time.perf_counter()
            projection = projected_by_sequence.get(
                signature.sequence
            )
            if projection is None:
                projection = self._project_view_sequence(
                    view,
                    signature.sequence,
                )
                projected_by_sequence[signature.sequence] = projection
            arrays = self._score_view_signature_arrays(
                view,
                signature,
                projected_columns=projection,
                component_cache=score_component_cache,
                native_components=None if native_scores is None else native_scores[signature],
            )
            if isinstance(self._pair_stock_context, PairStockContext):
                cancel_anchor_positions = (
                    anchor_positions_by_sequence.get(
                        signature.sequence
                    )
                )
                if cancel_anchor_positions is None:
                    if (
                        base_cancel_anchor_positions is None
                        or base_sequence_values is None
                    ):
                        raise RuntimeError(
                            "pair anchor projection has no base positions"
                        )
                    sequence = signature.sequence.removeprefix("seq_")
                    if sequence == "both":
                        cancel_anchor_positions = (
                            base_cancel_anchor_positions
                        )
                    else:
                        cancel_anchor_positions = _readonly_array(
                            base_cancel_anchor_positions[
                                base_sequence_values == sequence
                            ]
                        )
                    anchor_positions_by_sequence[
                        signature.sequence
                    ] = cancel_anchor_positions
                arrays = ScoredPairArrays(
                    columns=arrays.columns,
                    cancel_anchor_position=cancel_anchor_positions,
                )
            if signature.display_only:
                from .formal_factor_input import lookup_column
                context = self._pair_stock_context
                positions = context.order_prestate.positions(arrays.array('replacement_order_id'))
                displayed = lookup_column(context.order_prestate, 'visible_has_add', positions, default=0.) > 0
                score = np.asarray(arrays.array('edge_score'), dtype=float).copy()
                score[~displayed] = np.nan
                arrays = ScoredPairArrays(columns=_ScoredPairColumns(arrays.columns, {'edge_score':score}),
                    cancel_anchor_position=arrays.cancel_anchor_position)
            scored_arrays_by_signature[signature] = arrays
            self._signature_metrics[signature]["derive_seconds"] += (
                time.perf_counter() - started
            )
        for spec, collector in self._bbo_collectors.items():
            _emit_pair_progress(immediate=False, phase="bbo_response",
                batch_index=self._accepted_batch_count,
                accepted_pairs_total=int(self._accepted_pair_rows),
                registered_logic=collector.params.registered_logic,
                completed_response_seconds=collector.elapsed,
                traversal_diagnostics=dict(collector.traversal_diagnostics))
        scored_by_signature = {
            signature: _scored_pair_arrays_frame(
                scored_arrays_by_signature[signature],
                signature,
            )
            for signature in frame_signatures
        }
        self._pandas_dataframe_build_count += len(
            scored_by_signature
        )
        array_response_signatures = {
            spec.signature
            for spec in self.plan.transform_specs
            if spec.identity in self._array_response_identities
        }
        response_scored_arrays = {
            signature: scored_arrays_by_signature[signature]
            for signature in array_response_signatures
        }
        response_batches = self._consume_response_sources(view, scored_arrays_by_signature, response_scored_arrays)
        if (
            response_outputs
            and self._response_evaluator is not None
            and (
                self._accepted_batch_count == 1
                or self._accepted_batch_count % 32 == 0
            )
        ):
            response_telemetry = self._response_evaluator.telemetry()
            _emit_pair_progress(
                immediate=False,
                phase="response_evaluator",
                batch_index=self._accepted_batch_count,
                accepted_pairs_total=int(self._accepted_pair_rows),
                response_time_weighted_batch_queries=int(
                    response_telemetry[
                        "response_time_weighted_batch_queries"
                    ]
                ),
                response_time_weighted_batch_edges=int(
                    response_telemetry[
                        "response_time_weighted_batch_edges"
                    ]
                ),
                response_time_weighted_batch_fallbacks=int(
                    response_telemetry[
                        "response_time_weighted_batch_fallbacks"
                    ]
                ),
                response_time_weighted_batch_seconds=float(
                    response_telemetry[
                        "response_time_weighted_batch_seconds"
                    ]
                ),
                response_batch_action_profile_seconds=float(
                    response_telemetry[
                        "response_batch_action_profile_seconds"
                    ]
                ),
                response_batch_consistency_seconds=float(
                    response_telemetry[
                        "response_batch_consistency_seconds"
                    ]
                ),
                response_batch_reduce_seconds=float(
                    response_telemetry[
                        "response_batch_reduce_seconds"
                    ]
                ),
                response_time_weighted_batch_fallback_reasons=dict(
                    response_telemetry[
                        "response_time_weighted_batch_fallback_reasons"
                    ]
                ),
                response_time_weighted_range_fallbacks=int(
                    response_telemetry[
                        "response_time_weighted_range_fallbacks"
                    ]
                ),
            )
        if derive_started is not None:
            self._phase_seconds["pair_score_derive"] += (
                time.perf_counter() - derive_started
            )
        reduce_started = (
            time.perf_counter() if self._telemetry_enabled else None
        )
        for signature, reducer in self.locals.items():
            started = time.perf_counter()
            if isinstance(reducer, ArrayLocalBestPairReducer):
                reducer.consume_arrays(
                    scored_arrays_by_signature[signature]
                )
            else:
                reducer.consume_scored(
                    scored_by_signature[signature]
                )
            self._signature_metrics[signature]["local_best_seconds"] += (
                time.perf_counter() - started
            )
        for spec, reducer in self.groups.items():
            started = time.perf_counter()
            reducer.consume(scored_arrays_by_signature[spec.signature])
            self._signature_metrics[spec.signature]["group_seconds"] += (
                time.perf_counter() - started
            )
        for spec, reducer in self.bursts.items():
            started = time.perf_counter()
            reducer.consume(scored_arrays_by_signature[spec.signature])
            self._signature_metrics[spec.signature]["burst_seconds"] += (
                time.perf_counter() - started
            )
        for spec, reducer in self.transform_reducers.items():
            if spec in self._transform_errors:
                continue
            transform_label = _transform_label(spec)
            is_response = _is_response_logic(spec.base_logic)
            if is_response:
                _emit_pair_progress(
                    immediate=False,
                    phase="response",
                    batch_index=self._accepted_batch_count,
                    accepted_pairs_total=int(self._accepted_pair_rows),
                    transform_output_identity=transform_label,
                )
            try:
                started = time.perf_counter()
                response_batch = response_batches.get(spec.identity)
                if response_batch is not None:
                    transform_input = response_scored_arrays[
                        spec.signature
                    ]
                    if not isinstance(
                        reducer,
                        ResponseArrayLocalBestReducer,
                    ):
                        raise TypeError(
                            "response batch requires an array reducer"
                        )
                    reducer.consume_response(
                        transform_input,
                        response_batch,
                    )
                    transform_edge_count = transform_input.num_rows
                elif spec in self._array_transforms:
                    transform_input = scored_arrays_by_signature[
                        spec.signature
                    ]
                    transformed_scores = _readonly_array(
                        self._array_transforms[spec](transform_input)
                    )
                    if isinstance(
                        reducer,
                        ArrayLocalBestPairReducer,
                    ):
                        reducer.consume_arrays(
                            ScoredPairArrays(
                                columns=_ScoredPairColumns(transform_input.columns, {"edge_score": transformed_scores}),
                                cancel_anchor_position=(
                                    transform_input.cancel_anchor_position
                                ),
                            )
                        )
                    elif isinstance(reducer, LocalBestPairReducer):
                        transformed = scored_by_signature[
                            spec.signature
                        ].copy(deep=False)
                        transformed["edge_score"] = transformed_scores
                        reducer.consume_scored(transformed)
                    else:
                        raise TypeError(
                            "pair array transform requires a local-best reducer"
                        )
                    transform_edge_count = transform_input.num_rows
                else:
                    transform = self._transforms[spec]
                    transform_input_frame = scored_by_signature[
                        spec.signature
                    ]
                    self._record_dataframe_copy(
                        transform_input_frame
                    )
                    transformed = transform(
                        transform_input_frame.copy()
                    )
                    if not isinstance(reducer, LocalBestPairReducer):
                        raise TypeError(
                            "legacy transform requires a dataframe reducer"
                        )
                    reducer.consume_scored(transformed)
                    transform_edge_count = len(transform_input_frame)
                elapsed = time.perf_counter() - started
                self._signature_metrics[spec.signature]["transform_seconds"] += elapsed
                self._transform_metrics[spec]["calls"] += 1
                self._transform_metrics[spec]["edges"] += int(
                    transform_edge_count
                )
                self._transform_metrics[spec]["seconds"] += elapsed
                if is_response:
                    self._signature_metrics[spec.signature]["response_seconds"] += elapsed
            except Exception as exc:
                # A factor-specific blocked condition must not abort production
                # for unrelated signatures.  The scorer re-raises it later.
                self._transform_errors[spec] = exc
                self._transform_metrics[spec]["errors"] += 1
        if (
            response_outputs
            and (
                self._accepted_batch_count == 1
                or self._accepted_batch_count % 32 == 0
            )
        ):
            response_specs = tuple(
                spec
                for spec in self.transform_reducers
                if _is_response_logic(spec.base_logic)
            )
            _emit_pair_progress(
                immediate=False,
                phase="response_reducers",
                batch_index=self._accepted_batch_count,
                accepted_pairs_total=int(self._accepted_pair_rows),
                response_transform_seconds=float(
                    sum(
                        float(
                            self._transform_metrics[spec]["seconds"]
                        )
                        for spec in response_specs
                    )
                ),
                response_transform_edges=int(
                    sum(
                        int(self._transform_metrics[spec]["edges"])
                        for spec in response_specs
                    )
                ),
                response_transform_errors=int(
                    sum(
                        int(self._transform_metrics[spec]["errors"])
                        for spec in response_specs
                    )
                ),
                pair_score_derive_seconds=float(
                    self._phase_seconds["pair_score_derive"]
                ),
                pair_score_reduce_seconds=float(
                    self._phase_seconds["pair_score_reduce"]
                    + (
                        0.0
                        if reduce_started is None
                        else time.perf_counter() - reduce_started
                    )
                ),
                base_projection_seconds=float(
                    self._base_projection_seconds
                ),
                signature_derive_seconds=float(
                    sum(
                        float(metrics["derive_seconds"])
                        for metrics in self._signature_metrics.values()
                    )
                ),
                signature_score_seconds=float(
                    sum(
                        float(metrics["score_seconds"])
                        for metrics in self._signature_metrics.values()
                    )
                ),
                signature_local_best_seconds=float(
                    sum(
                        float(metrics["local_best_seconds"])
                        for metrics in self._signature_metrics.values()
                    )
                ),
                signature_group_seconds=float(
                    sum(
                        float(metrics["group_seconds"])
                        for metrics in self._signature_metrics.values()
                    )
                ),
                signature_burst_seconds=float(
                    sum(
                        float(metrics["burst_seconds"])
                        for metrics in self._signature_metrics.values()
                    )
                ),
            )
        if reduce_started is not None:
            self._phase_seconds["pair_score_reduce"] += (
                time.perf_counter() - reduce_started
            )

    def _consume_response_sources(self, view, scored_arrays, response_arrays):
        settings = current_pair_batch_execution()
        collectors = [(collector, scored_arrays[spec.signature]) for spec, collector in self._bbo_collectors.items()]
        compatible = (settings.workers == 3 and self.response_execution_mode == "optimized"
            and len(collectors) == 2 and self._response_evaluator is not None
            and collectors[0][0] is not collectors[1][0]
            and collectors[0][1] is collectors[1][1] and self._bbo_inputs is not None
            and all(collector.inputs is self._bbo_inputs and not collector._owns_inputs and not collector.support_only
                and not collector.record_action_diagnostics
                and getattr(collector._accumulator, "prefer_direct_ranges", False) for collector, _ in collectors)
            and (collectors[0][0].params.c_price, collectors[0][0].params.c_quantity_reduction)
                == (collectors[1][0].params.c_price, collectors[1][0].params.c_quantity_reduction))
        try:
            if compatible:
                with parallel_batch_slot(settings, view.num_rows) as acquired:
                    if acquired:
                        prepared = self._bbo_inputs.prepare_pairs(collectors[0][1], collectors[0][0].params)
                        if prepared is not None:
                            self._bbo_inputs.prepare_support(prepared)
                            for arrays in {id(value): value for value in response_arrays.values()}.values():
                                for name in ("cancel_order_id", "cancel_seq", "cancel_ts", "replacement_order_id",
                                    "replacement_submit_seq", "replacement_submit_ts", "directed_price_change_ticks",
                                    "cancel_remaining_before", "replacement_submit_qty", "edge_score", "abs_delta_t_seconds", "side"):
                                    if name in arrays.columns:
                                        arrays.array(name)
                            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="pair-batch") as pool:
                                futures = [submit_pair_task(pool, collector.consume, arrays) for collector, arrays in collectors]
                                response_error = None
                                try:
                                    response = self._response_evaluator.evaluate(view, response_arrays)
                                except Exception as error:
                                    response_error = error
                                for future in futures:
                                    future.result()
                                if response_error is not None:
                                    raise response_error
                            return response
            for collector, arrays in collectors:
                collector.consume(arrays)
            return self._response_evaluator.evaluate(view, response_arrays) if self._response_evaluator is not None else {}
        finally:
            if self._bbo_inputs is not None:
                self._bbo_inputs.clear_batch()

    def finish(self, *, stats: PairCandidateBuildStats) -> object:
        if hasattr(self, "_native_result"):
            self.result = self._native_result
            return self.result
        local = {
            signature: reducer.finish(stats=stats)
            for signature, reducer in self.locals.items()
        }
        self.result = PairReductionResult(
            local_best=MappingProxyType(local),
            split_groups=MappingProxyType(
                {
                    spec: reducer.split
                    for spec, reducer in self.groups.items()
                }
            ),
            merge_groups=MappingProxyType(
                {
                    spec: reducer.merge
                    for spec, reducer in self.groups.items()
                }
            ),
            burst_evidence=MappingProxyType(
                {spec: reducer.finish() for spec, reducer in self.bursts.items()}
            ),
            transformed_local_best=MappingProxyType(
                {
                    spec.identity: reducer.finish(stats=stats)
                    for spec, reducer in self.transform_reducers.items()
                }
            ),
            transform_errors=MappingProxyType(
                {spec.identity: exc for spec, exc in self._transform_errors.items()}
            ),
            bbo_results=MappingProxyType(self._finish_bbo_results()),
            telemetry_counts=self.plan.telemetry_counts,
            telemetry_details=MappingProxyType(self.telemetry_details()),
        )
        if self._response_evaluator is not None and self._accepted_pair_rows:
            _emit_pair_progress(
                immediate=True,
                phase="response_complete",
                batch_count=int(self._accepted_batch_count),
                accepted_pairs_total=int(self._accepted_pair_rows),
                response_output_identities=tuple(
                    _transform_label(spec)
                    for spec in self.plan.transform_specs
                    if _is_response_logic(spec.base_logic)
                ),
            )
        return self.result

    def _finish_bbo_results(self):
        return {spec.identity: collector.finish() for spec, collector in self._bbo_collectors.items()}

    def abort(self, exc: BaseException) -> None:
        for reducer in self.locals.values():
            reducer.abort(exc)
        for reducer in self.transform_reducers.values():
            reducer.abort(exc)
        self._transform_errors.clear()
        self.result = None

    def retained_bytes(self) -> int:
        return (
            sum(collector.retained_bytes() for collector in self._bbo_collectors.values())
            + sum(
                reducer.retained_bytes()
                for reducer in (
                    *self.locals.values(),
                    *self.transform_reducers.values(),
                )
            )
            + sum(
                reducer.retained_bytes()
                for reducer in self.groups.values()
            )
            + sum(
                (
                    reducer.retained_bytes()
                    if isinstance(reducer, _ArrayBurstReducer)
                    else 0
                )
                for reducer in self.bursts.values()
            )
            + (
                0
                if self._response_evaluator is None
                else self._response_evaluator.retained_bytes()
            )
        )

    def telemetry_phase_seconds(self) -> Mapping[str, float]:
        return dict(self._phase_seconds)

    def telemetry_details(self) -> dict[str, object]:
        details: dict[str, object] = {
            **({'native_pair_engine': dict(identity=self._native_identity,
                score_calls=self._native_score_calls, score_seconds=self._native_score_seconds,
                producer_code_calls=self._native_score_producer_calls)}
               if self._native_identity is not None else {}),
            **({'production_pair_admission':dict(self._production_shard_admission)}
               if hasattr(self, '_production_shard_admission') else {}),
            "accepted_batch_count": int(self._accepted_batch_count),
            "accepted_pair_rows": int(self._accepted_pair_rows),
            "special_gap_audited_rows": int(self._special_gap_audited_rows),
            "special_positive_gap_edges": (int(self._special_positive_gap_edges)
                if self._special_gap_audited_rows == self._accepted_pair_rows else None),
            "arrow_to_pandas_count": int(self._arrow_to_pandas_count),
            "pandas_dataframe_build_count": int(
                self._pandas_dataframe_build_count
            ),
            "pandas_dataframe_copy_count": int(
                self._pandas_dataframe_copy_count
            ),
            "pandas_dataframe_copy_estimated_bytes": int(
                self._pandas_dataframe_copy_estimated_bytes
            ),
            "response_dataframe_build_count": int(
                self._response_dataframe_build_count
            ),
            "response_dataframe_copy_count": int(
                self._response_dataframe_copy_count
            ),
            "response_dataframe_copy_bytes": int(
                self._response_dataframe_copy_bytes
            ),
            "response_candidate_dict_count": int(
                self._response_candidate_dict_count
            ),
            "response_candidate_list_count": int(
                self._response_candidate_list_count
            ),
            "response_object_counter_scope": (
                "fused_array_execution"
                if self.response_execution_mode != "legacy"
                else "legacy_not_instrumented"
            ),
            "response_bounded_output_dataframe_build_count": int(
                sum(
                    reducer.bounded_output_dataframe_build_count
                    for reducer in self.transform_reducers.values()
                    if isinstance(
                        reducer,
                        ResponseArrayLocalBestReducer,
                    )
                )
            ),
            "local_array_reduction_count": int(
                sum(
                    isinstance(
                        reducer,
                        ArrayLocalBestPairReducer,
                    )
                    for reducer in self.locals.values()
                )
            ),
            "base_projection_seconds": float(self._base_projection_seconds),
            "retained_bytes": int(self.retained_bytes()),
            "market_impact_index_retained_bytes": int(
                self._market_impact_index_retained_bytes
            ),
            "pair_stock_context_retained_bytes": int(
                self._pair_stock_context_retained_bytes
            ),
            "response_stock_context_retained_bytes": int(
                self._response_stock_context_retained_bytes
            ),
            "market_impacts_dataframe_retained_bytes": int(
                self._market_impacts_dataframe_retained_bytes
            ),
            "pair_response_simultaneous_retained_bytes": int(
                self._pair_stock_context_retained_bytes
                + self._market_impacts_dataframe_retained_bytes
            ),
            "pair_stock_context_identity": (
                id(self._pair_stock_context)
                if self._pair_stock_context is not None
                else 0
            ),
            "response_plan": dict(self.plan.response_plan.manifest),
            "response_execution_mode": self.response_execution_mode,
            "response_evaluator": (
                {}
                if self._response_evaluator is None
                else dict(self._response_evaluator.telemetry())
            ),
            "signatures": {
                _signature_label(signature): {
                    **{name: float(value) for name, value in metrics.items()},
                    "retained_bytes": int(self.locals[signature].retained_bytes()),
                    "cache_key": list(signature.cache_key),
                }
                for signature, metrics in self._signature_metrics.items()
            },
            "transforms": {
                _transform_label(spec): {
                    "base_logic": spec.base_logic,
                    "response": _is_response_logic(spec.base_logic),
                    "array_reduction": isinstance(
                        self.transform_reducers[spec],
                        (
                            ArrayLocalBestPairReducer,
                            ResponseArrayLocalBestReducer,
                        ),
                    ),
                    "array_transform": (
                        spec in self._array_transforms
                        or spec.identity in self._array_response_identities
                    ),
                    "calls": int(metrics["calls"]),
                    "edges": int(metrics["edges"]),
                    "seconds": float(metrics["seconds"]),
                    "errors": int(metrics["errors"]),
                }
                for spec, metrics in self._transform_metrics.items()
            },
        }
        if self.capture_exactness_evidence:
            winner_evidence = {
                _transform_label(spec): _response_winner_exactness_evidence(
                    reducer.result
                )
                for spec, reducer in self.transform_reducers.items()
                if _is_response_logic(spec.base_logic)
                and reducer.result is not None
            }
            details["response_winner_exactness_evidence"] = (
                winner_evidence
            )
            details["response_winner_exactness_sha256"] = (
                identities_sha256(winner_evidence)
            )
        return details

    def _record_dataframe_copy(self, frame: pd.DataFrame) -> None:
        self._pandas_dataframe_copy_count += 1
        self._pandas_dataframe_copy_estimated_bytes += int(
            frame.memory_usage(index=True, deep=True).sum()
        )

    def _score_view_signature(
        self,
        view: PairCandidateBatchView,
        base_frame: pd.DataFrame,
        signature: PairScoreSignature,
    ) -> pd.DataFrame:
        quantity_column = {
            "cancelled": "abs_log_qty_ratio_cancelled",
            "residual": "abs_log_qty_ratio_residual",
            "best_of_cancelled_or_residual": "qty_log_distance_best",
        }.get(signature.quantity_component)
        if quantity_column is None:
            raise ValueError(
                "unsupported quantity component: "
                f"{signature.quantity_component!r}"
            )
        requested = [
            "abs_delta_t_seconds",
            "abs_delta_event_count",
            quantity_column,
        ]
        started = time.perf_counter()
        self._record_dataframe_copy(base_frame)
        frame = base_frame.copy()
        for column in requested:
            frame[column] = view.array(column)
        filtered = filter_candidate_sequence(frame, signature.sequence)
        self._record_dataframe_copy(filtered)
        self._signature_metrics[signature]["derive_seconds"] += (
            time.perf_counter() - started
        )
        started = time.perf_counter()
        scored = score_candidate_components(
            filtered,
            theta_wall_seconds=signature.theta_wall_seconds,
            theta_events=signature.theta_events,
            theta_qty=signature.theta_qty,
            theta_price_ticks=signature.theta_price,
            theta_marketability_ticks=signature.theta_marketability_ticks,
            p=signature.p,
            w_t=signature.w_t,
            w_q=signature.w_q,
            w_p=signature.w_p,
            quantity_component=signature.quantity_component,
            include_price=signature.include_price,
            quantity_gate_fraction=signature.quantity_gate_fraction,
        )
        self._record_dataframe_copy(scored)
        self._signature_metrics[signature]["score_seconds"] += (
            time.perf_counter() - started
        )
        return scored

    def _score_view_signature_arrays(
        self,
        view: PairCandidateBatchView,
        signature: PairScoreSignature,
        *,
        projected_columns: Mapping[str, np.ndarray] | None = None,
        component_cache: dict[
            tuple[object, ...],
            np.ndarray,
        ] | None = None,
        native_components: Mapping[str, np.ndarray] | None = None,
    ) -> ScoredPairArrays:
        quantity_column = {
            "cancelled": "abs_log_qty_ratio_cancelled",
            "residual": "abs_log_qty_ratio_residual",
            "best_of_cancelled_or_residual": "qty_log_distance_best",
        }.get(signature.quantity_component)
        if quantity_column is None:
            raise ValueError(
                "unsupported quantity component: "
                f"{signature.quantity_component!r}"
            )
        projection = (
            self._project_view_sequence(
                view,
                signature.sequence,
            )
            if projected_columns is None
            else projected_columns
        )
        columns = _ScoredPairColumns(projection, excluded={
            name for name in ("abs_log_qty_ratio_cancelled", "abs_log_qty_ratio_residual") if name != quantity_column
        })
        if native_components is not None:
            positions = getattr(projection, 'positions', None)
            selected = slice(None) if positions is None else positions
            return ScoredPairArrays(columns=_ScoredPairColumns(columns,
                {name: _readonly_array(values[selected]) for name, values in native_components.items()}))
        # Each score signature retains its selected quantity distance, matching
        # the materialized scorer schema. The shared projection keeps both.
        wall_distance = np.asarray(
            columns["abs_delta_t_seconds"], dtype=np.float64
        )
        event_distance = np.asarray(
            columns["abs_delta_event_count"], dtype=np.float64
        )
        quantity_distance = np.asarray(
            columns[quantity_column], dtype=np.float64
        )
        cache = (
            {}
            if component_cache is None
            else component_cache
        )
        time_key = (
            "time",
            signature.sequence,
            signature.theta_wall_seconds,
            signature.theta_events,
            signature.p,
        )
        time_similarity = cache.get(time_key)
        if time_similarity is None:
            with np.errstate(over="ignore", invalid="ignore"):
                wall=wall_distance/signature.theta_wall_seconds
                event=event_distance/signature.theta_events
                if signature.p!=1.:
                    np.power(wall,signature.p,out=wall)
                    np.power(event,signature.p,out=event)
                np.negative(wall,out=wall)
                np.negative(event,out=event)
                np.exp(wall,out=wall)
                np.exp(event,out=event)
                np.multiply(wall,event,out=wall)
                np.sqrt(wall,out=wall)
                time_similarity = _readonly_array(wall)
            cache[time_key] = time_similarity
        quantity_key = (
            "quantity",
            signature.sequence,
            quantity_column,
            signature.theta_qty,
        )
        quantity_similarity = cache.get(quantity_key)
        if quantity_similarity is None:
            with np.errstate(over="ignore", invalid="ignore"):
                quantity_similarity = _readonly_array(
                    np.exp(
                        -quantity_distance / signature.theta_qty
                    )
                )
            cache[quantity_key] = quantity_similarity
        if signature.include_price:
            price_key = (
                "price",
                signature.sequence,
                signature.theta_price,
                signature.theta_marketability_ticks,
                SPECIAL_LANE_SIMILARITY_CONTRACT,
            )
            price_similarity = cache.get(price_key)
            if price_similarity is None:
                lane = np.asarray(
                    columns["price_gate_lane"], dtype=object
                )
                limit_mask = lane == "limit_tick"
                special_mask = lane == "special_or_marketable"
                if np.any(~(limit_mask | special_mask)):
                    invalid_lanes = sorted(
                        {
                            str(value)
                            for value in lane[
                                ~(limit_mask | special_mask)
                            ]
                        }
                    )
                    raise ValueError(
                        "price_gate_lane contains unsupported values: "
                        f"{invalid_lanes}"
                    )
                tick_distance = np.asarray(
                    columns["price_gate_distance_ticks"],
                    dtype=np.float64,
                )
                marketability = np.asarray(
                    columns["replacement_marketability"],
                    dtype=np.float64,
                )
                invalid_limit = limit_mask & (
                    ~np.isfinite(tick_distance) | (tick_distance < 0)
                )
                invalid_special = special_mask & (
                    ~np.isfinite(marketability)
                    | (marketability <= 0)
                    | (marketability > 1)
                )
                if np.any(invalid_limit):
                    raise ValueError(
                        "limit_tick price component must have finite "
                        "non-negative price_gate_distance_ticks"
                    )
                if np.any(invalid_special):
                    raise ValueError(
                        "special_or_marketable price component must have "
                        "finite replacement_marketability in (0, 1]"
                    )
                mutable_price_similarity = np.full(
                    len(wall_distance), np.nan, dtype=np.float64
                )
                with np.errstate(over="ignore", invalid="ignore"):
                    mutable_price_similarity[limit_mask] = np.exp(
                        -tick_distance[limit_mask]
                        / signature.theta_price
                    )
                if special_mask.any():
                    from .formal_pairing import require_marketability_scale
                    mutable_price_similarity[special_mask] = positive_exponential_decay_array(
                        np.asarray(columns["special_marketability_tick_gap"], dtype=np.float64)[special_mask],
                        theta=require_marketability_scale(signature.theta_marketability_ticks),
                    )
                if np.any(~np.isfinite(mutable_price_similarity)):
                    raise ValueError(
                        "gated pair edge has an unobservable price component"
                    )
                price_similarity = _readonly_array(
                    mutable_price_similarity
                )
                cache[price_key] = price_similarity
        else:
            price_similarity = np.full(
                len(wall_distance), np.nan, dtype=np.float64
            )
        edge_score = np.full(
            len(wall_distance), np.nan, dtype=np.float64
        )
        valid = np.isfinite(time_similarity) & np.isfinite(
            quantity_similarity
        )
        if signature.quantity_gate_fraction >= 0:
            valid &= quantity_distance <= math.log1p(signature.quantity_gate_fraction)
        if signature.include_price:
            valid &= np.isfinite(price_similarity)
        with np.errstate(invalid="ignore"):
            selected=slice(None) if valid.all() else valid
            time_component=time_similarity[selected]
            quantity_component=quantity_similarity[selected]
            if signature.w_t!=1.:
                time_component=np.power(time_component,signature.w_t)
            if signature.w_q!=1.:
                quantity_component=np.power(quantity_component,signature.w_q)
            if isinstance(selected,slice):
                np.multiply(time_component,quantity_component,out=edge_score)
                if signature.include_price:
                    price_component=price_similarity if signature.w_p==1. else np.power(price_similarity,signature.w_p)
                    np.multiply(edge_score,price_component,out=edge_score)
            else:
                edge_score[valid]=time_component*quantity_component
                if signature.include_price:
                    price_component=price_similarity[valid]
                    if signature.w_p!=1.:
                        price_component=np.power(price_component,signature.w_p)
                    edge_score[valid]*=price_component
        columns = _ScoredPairColumns(columns, {
                "time_similarity": _readonly_array(time_similarity),
                "quantity_similarity": _readonly_array(
                    quantity_similarity
                ),
                "price_similarity": _readonly_array(price_similarity),
                "edge_score": _readonly_array(edge_score),
            })
        return ScoredPairArrays(
            columns=columns
        )

    def _project_view_sequence(
        self,
        view: PairCandidateBatchView,
        sequence_name: str,
    ) -> Mapping[str, np.ndarray]:
        sequence = sequence_name.removeprefix("seq_")
        allowed = (
            {"cancel_first", "replace_first"}
            if sequence == "both"
            else {sequence}
        )
        if not allowed.issubset({"cancel_first", "replace_first"}):
            raise ValueError(
                f"unsupported sequence mode: {sequence_name!r}"
            )
        sequence_values = np.asarray(
            view.array("sequence_mode")
        )
        mask = np.isin(
            sequence_values,
            tuple(sorted(allowed)),
        )
        select_all = bool(np.all(mask))
        base_columns = (
            PAIR_CANDIDATE_BASE_COLUMNS
            if set(PAIR_CANDIDATE_BASE_COLUMNS).issubset(
                view.column_names
            )
            else PAIR_REDUCER_STREAM_COLUMNS
        )
        requested = tuple(
            dict.fromkeys(
                (
                    *base_columns,
                    "abs_delta_t_seconds",
                    "abs_delta_event_count",
                    "abs_log_qty_ratio_cancelled",
                    "abs_log_qty_ratio_residual",
                    "qty_log_distance_best",
                )
            )
        )
        return _ProjectedPairColumns(view, requested, None if select_all else np.flatnonzero(mask))


def _scored_pair_arrays_frame(
    arrays: ScoredPairArrays,
    signature: PairScoreSignature,
) -> pd.DataFrame:
    quantity_column = {
        "cancelled": "abs_log_qty_ratio_cancelled",
        "residual": "abs_log_qty_ratio_residual",
        "best_of_cancelled_or_residual": "qty_log_distance_best",
    }.get(signature.quantity_component)
    if quantity_column is None:
        raise ValueError(
            "unsupported quantity component: "
            f"{signature.quantity_component!r}"
        )
    columns = tuple(
        dict.fromkeys(
            (
                *(
                    column
                    for column in PAIR_CANDIDATE_BASE_COLUMNS
                    if column in arrays.columns
                ),
                "abs_delta_t_seconds",
                "abs_delta_event_count",
                quantity_column,
                "time_similarity",
                "quantity_similarity",
                "price_similarity",
                "edge_score",
            )
        )
    )
    return pd.DataFrame(
        {column: arrays.array(column) for column in columns},
        columns=columns,
    )


def _score_record_batch(
    batch: pa.RecordBatch, signature: PairScoreSignature
) -> pd.DataFrame:
    sink = PairReducerSink(PairReductionPlan(signatures=(signature,)))
    view = PairCandidateBatchView.create(batch, metadata={})
    base = pd.DataFrame(
        {column: view.array(column) for column in PAIR_CANDIDATE_BASE_COLUMNS}
    )
    return sink._score_view_signature(view, base, signature)


def _signature_label(signature: PairScoreSignature) -> str:
    digest = hashlib.sha256(repr(signature.cache_key).encode("utf-8")).hexdigest()[:12]
    return f"signature_{digest}"


def _transform_label(spec: TransformReductionSpec) -> str:
    digest = hashlib.sha256(repr(spec.identity).encode("utf-8")).hexdigest()[:12]
    return f"{spec.base_logic}_{digest}"


def _response_winner_exactness_evidence(
    frame: pd.DataFrame,
) -> dict[str, object]:
    identity_columns = [
        column
        for column in (
            "channel_no",
            "cancel_order_id",
            "cancel_seq",
            "replacement_order_id",
            "replacement_submit_seq",
            "sequence_mode",
        )
        if column in frame.columns
    ]
    response_columns = [
        column
        for column in (
            *identity_columns,
            "edge_score",
            "response_action_ts",
            "response_source",
        )
        if column in frame.columns
    ]
    projections = {"all_winner_values": tuple(frame.columns),
        "local_best_identity": tuple(identity_columns),
        "response_source_anchor_score": tuple(response_columns)}
    if all(tuple(column for column in frame.columns if column in selected) == selected
        for selected in projections.values()):
        return frame_exactness_identities(frame, projections)
    return {
        "all_winner_values": frame_exactness_identity(frame),
        "local_best_identity": frame_exactness_identity(
            frame.loc[:, identity_columns]
        ),
        "response_source_anchor_score": frame_exactness_identity(
            frame.loc[:, response_columns]
        ),
    }


def _readonly_array(values: np.ndarray) -> np.ndarray:
    result = np.ascontiguousarray(values)
    result.setflags(write=False)
    return result


def _emit_pair_progress(*, immediate: bool, **details: object) -> None:
    try:
        from snapshot.scheduler import update_worker_progress
    except ImportError:
        return
    update_worker_progress(
        event_type="response_progress",
        immediate=immediate,
        **details,
    )


def _is_response_logic(base_logic: str) -> bool:
    return str(base_logic) in {
        "queue_dilution_response",
        "best_quote_response",
        "depletion_or_large_trade_response",
        "spread_regime_response",
        "imbalance_flip_response",
        "volatility_jump_response",
        "unexpected_response",
    }


def _update_geometric(state: dict[str, object], prefix: str, value: object) -> None:
    number = float(value)
    state[f"{prefix}_count"] = int(state[f"{prefix}_count"]) + 1
    if not math.isfinite(number) or number < 0:
        state[f"{prefix}_invalid"] = True
    elif number == 0:
        state[f"{prefix}_zero"] = True
    else:
        state[f"{prefix}_log_sum"] = float(state[f"{prefix}_log_sum"]) + math.log(
            number
        )


def _finish_geometric(state: dict[str, object], prefix: str) -> float:
    count = int(state[f"{prefix}_count"])
    if count == 0 or bool(state[f"{prefix}_invalid"]):
        return math.nan
    if bool(state[f"{prefix}_zero"]):
        return 0.0
    return math.exp(float(state[f"{prefix}_log_sum"]) / count)


def _geometric_mean(values: Iterable[float]) -> float:
    numbers = [float(value) for value in values]
    if not numbers or any(not math.isfinite(value) or value < 0 for value in numbers):
        return math.nan
    if any(value == 0 for value in numbers):
        return 0.0
    return math.exp(sum(math.log(value) for value in numbers) / len(numbers))
