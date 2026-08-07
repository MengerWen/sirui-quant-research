"""Compact immutable stock context shared by pair and response scorers."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
import heapq
import math
import time
from types import MappingProxyType
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

try:  # Optional locally; installed in the formal server runtime.
    from numba import njit
except ImportError:  # pragma: no cover - no-Numba developer environments.
    njit = None

from .formal_impacts import (
    MARKET_IMPACT_COLUMNS,
    MARKET_IMPACT_SCHEMA_VERSION,
    MARKET_IMPACT_STRENGTH_COLUMNS,
)
from .formal_primitives import (
    EVIDENCE_END,
    EVIDENCE_START,
    sat,
)

if TYPE_CHECKING:
    from .formal_engine import SharedArtifacts


_MISSING = object()
RESPONSE_EXECUTION_MODES = frozenset(
    {"legacy", "fused_scan", "optimized"}
)
DEFAULT_RESPONSE_BLOCK_SIZE = 32
DEFAULT_RESPONSE_INDEX_BUDGET_BYTES = 64 * 1024 * 1024
_AUDIT_TOP_K = 8
_IMPACT_COMMON_NUMERIC_COLUMNS = (
    "normal_trade_qty",
    "visible_trade_depth",
    "short_volatility",
    "normal_volatility",
)
RESPONSE_EVALUATOR_IMPACT = "market_impact_exact_v1"
RESPONSE_EVALUATOR_QUEUE_LEGACY = "queue_dilution_legacy_v1"
RESPONSE_EVALUATOR_UNEXPECTED = "unexpected_response_v1"


def _ordered_prior_local_best_scores_impl(
    anchors: np.ndarray,
    candidate_scores: np.ndarray,
    eligible: np.ndarray,
    existing_scores: np.ndarray,
) -> np.ndarray:
    """Return exact prior maxima for an anchor-ordered candidate stream."""

    result = np.full(len(anchors), -math.inf, dtype=np.float64)
    previous_anchor = np.int64(-1)
    running = -math.inf
    for position in range(len(anchors)):
        if not eligible[position]:
            continue
        anchor = anchors[position]
        if anchor != previous_anchor:
            previous_anchor = anchor
            running = existing_scores[anchor]
        result[position] = running
        value = candidate_scores[position]
        if value > running:
            running = value
    return result


def _time_weighted_range_winners_impl(
    weighted: np.ndarray,
    sparse_levels: np.ndarray,
    left: np.ndarray,
    right: np.ndarray,
    side_positions: np.ndarray,
    rule_position: int,
    block_size: int,
    event_count: int,
) -> np.ndarray:
    """Resolve exact latest-on-tie weighted range winners without temporaries."""

    winners = np.full(len(left), -1, dtype=np.int64)
    size = int(block_size)
    events = int(event_count)
    rule = int(rule_position)
    for query in range(len(left)):
        query_left = int(left[query])
        query_right = int(right[query])
        side = int(side_positions[query])
        if query_right <= query_left or side < 0 or side > 1:
            continue
        full_left = (query_left + size - 1) // size
        full_right = query_right // size
        best_position = -1
        best_value = -math.inf
        full_length = full_right - full_left
        if full_length > 0:
            power = 0
            width = 1
            while (width << 1) <= full_length:
                width <<= 1
                power += 1
            first = int(
                sparse_levels[power, side, rule, full_left]
            )
            second = int(
                sparse_levels[
                    power,
                    side,
                    rule,
                    full_right - width,
                ]
            )
            if first >= 0:
                best_position = first
                best_value = weighted[side, rule, first]
            if second >= 0:
                value = weighted[side, rule, second]
                if value > best_value or (
                    value == best_value and second > best_position
                ):
                    best_position = second
                    best_value = value

        first_end = min(
            query_right,
            ((query_left + size - 1) // size) * size,
        )
        for position in range(query_left, first_end):
            if position >= events:
                break
            value = weighted[side, rule, position]
            if value > best_value or (
                value == best_value and position > best_position
            ):
                best_position = position
                best_value = value
        second_start = max(
            first_end,
            (query_right // size) * size,
        )
        for position in range(second_start, query_right):
            if position >= events:
                break
            value = weighted[side, rule, position]
            if value > best_value or (
                value == best_value and position > best_position
            ):
                best_position = position
                best_value = value
        if best_value > 0.0:
            winners[query] = best_position
    return winners


def _strongest_before_sorted_impl(
    event_times: np.ndarray,
    event_strength: np.ndarray,
    query_times: np.ndarray,
    query_order: np.ndarray,
    latency_ns: int,
) -> np.ndarray:
    """Sliding maximum for sorted events and stably ordered query times."""

    result = np.zeros(len(query_times), dtype=np.float64)
    deque = np.empty(len(event_times), dtype=np.int64)
    head = 0
    tail = 0
    available = 0
    missing_time = np.iinfo(np.int64).min
    for ordered_position in range(len(query_order)):
        query_position = int(query_order[ordered_position])
        query = int(query_times[query_position])
        if query == missing_time:
            continue
        while available < len(event_times) and event_times[available] < query:
            strength = event_strength[available]
            while tail > head and event_strength[deque[tail - 1]] <= strength:
                tail -= 1
            deque[tail] = available
            tail += 1
            available += 1
        minimum_time = query - int(latency_ns)
        while head < tail and event_times[deque[head]] < minimum_time:
            head += 1
        if head < tail:
            result[query_position] = event_strength[deque[head]]
        if head == tail:
            head = 0
            tail = 0
    return result


def _time_weighted_excluding_winners_impl(
    weighted_events: np.ndarray,
    left: np.ndarray,
    right: np.ndarray,
    side_positions: np.ndarray,
    cancel_ids: np.ndarray,
    replacement_ids: np.ndarray,
    trigger_offsets: np.ndarray,
    trigger_order_ids: np.ndarray,
    rule_position: int,
) -> np.ndarray:
    """Exact range winners after trigger-order exclusions for rejected edges."""

    winners = np.full(len(left), -1, dtype=np.int64)
    for edge_position in range(len(left)):
        best_position = -1
        best_value = 0.0
        side_position = int(side_positions[edge_position])
        cancel_id = int(cancel_ids[edge_position])
        replacement_id = int(replacement_ids[edge_position])
        for event_position in range(
            int(left[edge_position]), int(right[edge_position])
        ):
            value = weighted_events[
                side_position, int(rule_position), event_position
            ]
            if value < best_value or (
                value == best_value and event_position <= best_position
            ):
                continue
            excluded = False
            for trigger_position in range(
                int(trigger_offsets[event_position]),
                int(trigger_offsets[event_position + 1]),
            ):
                trigger_id = int(trigger_order_ids[trigger_position])
                if trigger_id == cancel_id or trigger_id == replacement_id:
                    excluded = True
                    break
            if not excluded and value > 0.0:
                best_position = event_position
                best_value = value
        winners[edge_position] = best_position
    return winners


def _response_group_scores_impl(
    raw_scores_0: np.ndarray,
    shock_sequences_0: np.ndarray,
    winners_0: np.ndarray,
    consistencies_0: np.ndarray,
    kind_code_0: int,
    raw_scores_1: np.ndarray,
    shock_sequences_1: np.ndarray,
    winners_1: np.ndarray,
    consistencies_1: np.ndarray,
    kind_code_1: int,
    rule_count: int,
    no_shock_code: int,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
]:
    """Fuse one/two-rule response selection without edge-sized temporaries."""

    count = len(raw_scores_0)
    zero_action = np.empty(count, dtype=np.bool_)
    upper_bound = np.empty(count, dtype=np.float64)
    group_scores = np.empty(count, dtype=np.float64)
    group_sequences = np.empty(count, dtype=np.int64)
    group_kinds = np.empty(count, dtype=np.int32)
    use_second = int(rule_count) == 2
    for position in range(count):
        consistency_0 = consistencies_0[position]
        consistency_1 = consistencies_1[position] if use_second else 0.0
        zero_action[position] = (
            consistency_0 == 0.0 and consistency_1 == 0.0
        )
        upper_bound[position] = (
            consistency_1
            if use_second and consistency_1 > consistency_0
            else consistency_0
        )
        best_score = -math.inf
        best_sequence = np.int64(-1)
        best_kind = np.int32(-1)
        if winners_0[position] >= 0 and consistency_0 != 0.0:
            score = raw_scores_0[position] * consistency_0
            if score < 0.0:
                score = 0.0
            elif score > 1.0:
                score = 1.0
            best_score = score
            best_sequence = shock_sequences_0[position]
            best_kind = np.int32(kind_code_0)
        if (
            use_second
            and winners_1[position] >= 0
            and consistency_1 != 0.0
        ):
            score = raw_scores_1[position] * consistency_1
            if score < 0.0:
                score = 0.0
            elif score > 1.0:
                score = 1.0
            sequence = shock_sequences_1[position]
            kind = np.int32(kind_code_1)
            if score > best_score or (
                score == best_score
                and (
                    sequence > best_sequence
                    or (
                        sequence == best_sequence
                        and kind > best_kind
                    )
                )
            ):
                best_score = score
                best_sequence = sequence
                best_kind = kind
        if best_score == -math.inf:
            best_score = 0.0
            best_kind = np.int32(no_shock_code)
        group_scores[position] = best_score
        group_sequences[position] = best_sequence
        group_kinds[position] = best_kind
    return (
        zero_action,
        upper_bound,
        group_scores,
        group_sequences,
        group_kinds,
    )


def _ordered_adaptive_pilot_mask_impl(
    anchors: np.ndarray,
    upper_bounds: np.ndarray,
    candidates: np.ndarray,
) -> np.ndarray:
    """Select the greatest upper bound once per ordered cancel anchor."""

    pilot = np.zeros(len(anchors), dtype=np.bool_)
    previous_anchor = np.int64(-1)
    best_position = -1
    best_upper = -math.inf
    for position in range(len(anchors)):
        if not candidates[position]:
            continue
        anchor = anchors[position]
        if anchor != previous_anchor:
            if best_position >= 0:
                pilot[best_position] = True
            previous_anchor = anchor
            best_position = position
            best_upper = upper_bounds[position]
        elif upper_bounds[position] > best_upper:
            best_position = position
            best_upper = upper_bounds[position]
    if best_position >= 0:
        pilot[best_position] = True
    return pilot


def _ordered_adaptive_pilot_mask_k_impl(
    anchors: np.ndarray,
    upper_bounds: np.ndarray,
    candidates: np.ndarray,
    maximum: int,
) -> np.ndarray:
    """Select the greatest ``maximum`` upper bounds per ordered anchor."""

    pilot = np.zeros(len(anchors), dtype=np.bool_)
    limit = max(int(maximum), 1)
    best_positions = np.full(limit, -1, dtype=np.int64)
    best_upper = np.full(limit, -math.inf, dtype=np.float64)
    previous_anchor = np.int64(-1)
    retained = 0
    for position in range(len(anchors)):
        if not candidates[position]:
            continue
        anchor = anchors[position]
        if anchor != previous_anchor:
            for offset in range(retained):
                pilot[best_positions[offset]] = True
            previous_anchor = anchor
            retained = 0
            for offset in range(limit):
                best_positions[offset] = -1
                best_upper[offset] = -math.inf
        value = upper_bounds[position]
        insert_at = retained
        for offset in range(retained):
            if value > best_upper[offset]:
                insert_at = offset
                break
        if retained >= limit and insert_at >= limit:
            continue
        output_count = min(retained + 1, limit)
        for offset in range(output_count - 1, insert_at, -1):
            best_positions[offset] = best_positions[offset - 1]
            best_upper[offset] = best_upper[offset - 1]
        best_positions[insert_at] = position
        best_upper[insert_at] = value
        retained = output_count
    for offset in range(retained):
        pilot[best_positions[offset]] = True
    return pilot


def _adaptive_refined_mask_impl(
    anchors: np.ndarray,
    upper_bounds: np.ndarray,
    initial: np.ndarray,
    lower_by_anchor: np.ndarray,
) -> np.ndarray:
    """Apply pilot lower bounds without edge-sized temporary arrays."""

    refined = np.zeros(len(anchors), dtype=np.bool_)
    for position in range(len(anchors)):
        if not initial[position]:
            continue
        anchor = anchors[position]
        if (
            anchor < 0
            or upper_bounds[position] >= lower_by_anchor[anchor]
        ):
            refined[position] = True
    return refined


if njit is not None:
    _ordered_prior_local_best_scores_numba = njit(cache=True)(
        _ordered_prior_local_best_scores_impl
    )
    _time_weighted_range_winners_numba = njit(cache=True)(
        _time_weighted_range_winners_impl
    )
    _strongest_before_sorted_numba = njit(cache=True)(
        _strongest_before_sorted_impl
    )
    _time_weighted_excluding_winners_numba = njit(cache=True)(
        _time_weighted_excluding_winners_impl
    )
    _response_group_scores_numba = njit(cache=True)(
        _response_group_scores_impl
    )
    _ordered_adaptive_pilot_mask_numba = njit(cache=True)(
        _ordered_adaptive_pilot_mask_impl
    )
    _ordered_adaptive_pilot_mask_k_numba = njit(cache=True)(
        _ordered_adaptive_pilot_mask_k_impl
    )
    _adaptive_refined_mask_numba = njit(cache=True)(
        _adaptive_refined_mask_impl
    )
else:  # pragma: no cover - optimized server runtime installs Numba.
    _ordered_prior_local_best_scores_numba = None
    _time_weighted_range_winners_numba = None
    _strongest_before_sorted_numba = None
    _time_weighted_excluding_winners_numba = None
    _response_group_scores_numba = None
    _ordered_adaptive_pilot_mask_numba = None
    _ordered_adaptive_pilot_mask_k_numba = None
    _adaptive_refined_mask_numba = None


@dataclass(frozen=True, order=True)
class ResponseKernelSignature:
    theta_wall_seconds: float
    theta_events: float
    p: float

    @classmethod
    def from_parameters(cls, params: object) -> "ResponseKernelSignature":
        return cls(
            theta_wall_seconds=float(
                getattr(params, "theta_wall_seconds")
            ),
            theta_events=float(getattr(params, "theta_events")),
            p=float(getattr(params, "p")),
        )


@dataclass(frozen=True, order=True)
class ResponseRuleSpec:
    strength_column: str
    action_mode: str
    response_kind: str


@dataclass(frozen=True, order=True)
class ResponseActionProfileSignature:
    semantics: str
    c_price: float = 0.0
    c_quantity_reduction: float = 0.0
    c_queue_improvement: float = 0.0
    calibration: str = ""


@dataclass(frozen=True, order=True)
class ResponseComputeGroup:
    base_logic: str
    evaluator: str
    pair_score_signature: tuple[object, ...]
    kernel_signature: ResponseKernelSignature
    action_profile_signature: ResponseActionProfileSignature
    rule_specs: tuple[ResponseRuleSpec, ...]


@dataclass(frozen=True, order=True)
class ResponseOutputSpec:
    output_identity: tuple[object, ...]
    base_logic: str
    registered_logic: str
    compute_group: ResponseComputeGroup


@dataclass(frozen=True)
class ResponseQueryCacheKey:
    context_identity: int
    response_lookback_seconds: float
    edge_identity: tuple[object, ...]
    pair_score_bits: int
    kernel_signature: ResponseKernelSignature
    action_profile_signature: ResponseActionProfileSignature
    rule_specs: tuple[ResponseRuleSpec, ...]


@dataclass(frozen=True)
class ResponseQueryResult:
    score: float
    shock_seq: int
    shock_ts: pd.Timestamp
    response_kind: str
    action_seq: int
    action_ts: pd.Timestamp


@dataclass(frozen=True)
class ResponseReductionPlan:
    kernel_signatures: tuple[ResponseKernelSignature, ...] = ()
    rule_specs: tuple[ResponseRuleSpec, ...] = ()
    compute_groups: tuple[ResponseComputeGroup, ...] = ()
    outputs: tuple[ResponseOutputSpec, ...] = ()

    @property
    def manifest(self) -> Mapping[str, object]:
        group_ids = {
            group: f"response_compute_group_{position:03d}"
            for position, group in enumerate(self.compute_groups)
        }
        output_rows = []
        output_to_group: dict[str, str] = {}
        for position, output in enumerate(self.outputs):
            output_id = (
                f"response_output_{position:03d}:"
                f"{output.base_logic}:{output.registered_logic}"
            )
            compute_group_id = group_ids[output.compute_group]
            output_rows.append(
                {
                    "output_id": output_id,
                    "base_logic": output.base_logic,
                    "registered_logic": output.registered_logic,
                    "output_identity": output.output_identity,
                    "compute_group_id": compute_group_id,
                }
            )
            output_to_group[output_id] = compute_group_id
        return {
            "response_output_count": len(self.outputs),
            "response_kernel_signature_count": len(
                self.kernel_signatures
            ),
            "response_rule_count": len(self.rule_specs),
            "response_compute_group_count": len(self.compute_groups),
            "outputs": output_rows,
            "output_to_compute_group": output_to_group,
        }


@dataclass(frozen=True)
class ResponseScoreBatch:
    cancel_order_id: np.ndarray
    replacement_order_id: np.ndarray
    edge_score: np.ndarray
    response_action_ts_ns: np.ndarray
    response_source_code: np.ndarray
    selected_mask: np.ndarray
    source_labels: tuple[str, ...]
    cancel_anchor_position: np.ndarray | None = None
    local_best_update_mask: np.ndarray | None = None
    source_edge_positions: np.ndarray | None = None

    def retained_bytes(self) -> int:
        return int(
            self.cancel_order_id.nbytes
            + self.replacement_order_id.nbytes
            + self.edge_score.nbytes
            + self.response_action_ts_ns.nbytes
            + self.response_source_code.nbytes
            + self.selected_mask.nbytes
            + (
                0
                if self.cancel_anchor_position is None
                else self.cancel_anchor_position.nbytes
            )
            + (
                0
                if self.local_best_update_mask is None
                else self.local_best_update_mask.nbytes
            )
            + (
                0
                if self.source_edge_positions is None
                else self.source_edge_positions.nbytes
            )
        )

    def to_frame(self, source: pd.DataFrame) -> pd.DataFrame:
        source_positions = (
            np.arange(len(source), dtype=np.int64)
            if self.source_edge_positions is None
            else np.asarray(self.source_edge_positions, dtype=np.int64)
        )
        if len(source_positions) != len(self.edge_score):
            raise ValueError("response batch/source row count mismatch")
        selected = np.asarray(self.selected_mask, dtype=bool)
        result = source.iloc[source_positions[selected]].copy()
        result["edge_score"] = self.edge_score[selected]
        result["response_action_ts"] = pd.to_datetime(
            self.response_action_ts_ns[selected],
            unit="ns",
        )
        result["response_source"] = [
            self.source_labels[int(code)]
            for code in self.response_source_code[selected]
        ]
        return result


@dataclass(frozen=True)
class ScoredPairArrays:
    columns: Mapping[str, np.ndarray]
    cancel_anchor_position: np.ndarray | None = None

    @property
    def num_rows(self) -> int:
        if not self.columns:
            return 0
        return int(len(next(iter(self.columns.values()))))

    def array(self, column: str) -> np.ndarray:
        try:
            return self.columns[str(column)]
        except KeyError as exc:
            raise KeyError(
                f"scored pair arrays missing column: {column}"
            ) from exc

    def retained_bytes(self) -> int:
        return int(
            sum(value.nbytes for value in self.columns.values())
            + (
                0
                if self.cancel_anchor_position is None
                else self.cancel_anchor_position.nbytes
            )
        )


def _ordered_group_local_best_offsets(
    anchors: np.ndarray,
    scores: np.ndarray,
    abs_delta_t_seconds: np.ndarray,
    replacement_submit_sequences: np.ndarray,
    replacement_order_ids: np.ndarray,
    *,
    prefer_last_exact_tie: bool,
) -> np.ndarray | None:
    """Select exact local-best rows in O(n) when anchors are ordered.

    Pair enumeration is cancel-major, so production batches normally arrive
    with nondecreasing cancel-anchor positions.  The previous implementation
    paid for a full lexicographic sort in every reducer even in that common
    case.  Returning ``None`` preserves the sort fallback for diagnostic or
    synthetic inputs that do not satisfy the stream-order contract.
    """

    anchor_values = np.asarray(anchors, dtype=np.int64)
    score_values = np.asarray(scores, dtype=np.float64)
    absolute_values = np.asarray(abs_delta_t_seconds, dtype=np.float64)
    sequence_values = np.asarray(
        replacement_submit_sequences, dtype=np.int64
    )
    order_id_values = np.asarray(replacement_order_ids, dtype=np.int64)
    if not (
        anchor_values.shape
        == score_values.shape
        == absolute_values.shape
        == sequence_values.shape
        == order_id_values.shape
    ):
        raise ValueError("local-best candidate arrays have different shapes")
    count = len(anchor_values)
    if count == 0:
        return np.empty(0, dtype=np.int64)
    if (
        np.any(anchor_values[1:] < anchor_values[:-1])
        or not np.all(np.isfinite(score_values))
        or not np.all(np.isfinite(absolute_values))
    ):
        return None

    starts = np.r_[
        0,
        np.flatnonzero(anchor_values[1:] != anchor_values[:-1]) + 1,
    ]
    ends = np.r_[starts[1:], count]
    group = np.repeat(
        np.arange(len(starts), dtype=np.int64),
        ends - starts,
    )

    best_scores = np.maximum.reduceat(score_values, starts)
    selected = score_values == best_scores[group]
    best_absolute = np.minimum.reduceat(
        np.where(selected, absolute_values, math.inf), starts
    )
    selected &= absolute_values == best_absolute[group]
    maximum_integer = np.iinfo(np.int64).max
    best_sequences = np.minimum.reduceat(
        np.where(selected, sequence_values, maximum_integer), starts
    )
    selected &= sequence_values == best_sequences[group]
    best_order_ids = np.minimum.reduceat(
        np.where(selected, order_id_values, maximum_integer), starts
    )
    selected &= order_id_values == best_order_ids[group]

    offsets = np.arange(count, dtype=np.int64)
    if prefer_last_exact_tie:
        return np.maximum.reduceat(np.where(selected, offsets, -1), starts)
    return np.minimum.reduceat(
        np.where(selected, offsets, maximum_integer), starts
    )


class ArrayLocalBestPairReducer:
    """Bounded local-best reducer that materializes only final winners."""

    def __init__(self) -> None:
        self._context: PairStockContext | None = None
        self._score = np.empty(0, dtype=np.float64)
        self._abs_delta_t = np.empty(0, dtype=np.float64)
        self._replacement_seq = np.empty(0, dtype=np.int64)
        self._replacement_id = np.empty(0, dtype=np.int64)
        self._populated = np.empty(0, dtype=bool)
        self._winner_columns: dict[str, np.ndarray] = {}
        self.result: pd.DataFrame | None = None
        self.bounded_output_dataframe_build_count = 0

    def bind_context(self, context: "PairStockContext") -> None:
        self._context = context
        count = len(context.cancel_prestate)
        self._score = np.full(count, -math.inf, dtype=np.float64)
        self._abs_delta_t = np.full(count, math.inf, dtype=np.float64)
        self._replacement_seq = np.full(
            count, np.iinfo(np.int64).max, dtype=np.int64
        )
        self._replacement_id = np.full(
            count, np.iinfo(np.int64).max, dtype=np.int64
        )
        self._populated = np.zeros(count, dtype=bool)
        self._winner_columns.clear()

    def begin(self, *, schema: object, metadata: Mapping[str, object]) -> None:
        del schema, metadata

    def consume_arrays(self, source: ScoredPairArrays) -> None:
        if self._context is None:
            raise RuntimeError(
                "array local-best reducer has no bound stock context"
            )
        if not self._winner_columns:
            anchor_count = len(self._score)
            self._winner_columns = {
                name: np.empty(anchor_count, dtype=values.dtype)
                for name, values in source.columns.items()
            }
        elif set(self._winner_columns) != set(source.columns):
            raise ValueError(
                "local-best source array columns changed across batches"
            )
        edge_scores = np.asarray(
            source.array("edge_score"), dtype=np.float64
        )
        finite = np.isfinite(edge_scores)
        if np.any(finite & ((edge_scores < 0.0) | (edge_scores > 1.0))):
            raise ValueError("edge scores must be inside [0, 1]")
        edge_positions = np.flatnonzero(finite)
        if not len(edge_positions):
            return

        cancel_ids = source.array("cancel_order_id")
        cancel_sequences = source.array("cancel_seq")
        replacement_ids = source.array("replacement_order_id")
        replacement_sequences = source.array(
            "replacement_submit_seq"
        )
        abs_delta_t = source.array("abs_delta_t_seconds")
        anchors = (
            self._context.cancel_prestate.positions(
                cancel_ids[edge_positions],
                cancel_sequences[edge_positions],
            )
            if source.cancel_anchor_position is None
            else np.asarray(
                source.cancel_anchor_position[edge_positions],
                dtype=np.int64,
            )
        )
        if np.any(anchors < 0):
            raise ValueError(
                "scored pair references a cancellation outside stock context"
            )

        candidate_scores = edge_scores[edge_positions]
        candidate_abs_delta_t = abs_delta_t[edge_positions]
        candidate_replacement_sequences = replacement_sequences[
            edge_positions
        ]
        candidate_replacement_ids = replacement_ids[edge_positions]
        winner_offsets = _ordered_group_local_best_offsets(
            anchors,
            candidate_scores,
            candidate_abs_delta_t,
            candidate_replacement_sequences,
            candidate_replacement_ids,
            prefer_last_exact_tie=False,
        )
        if winner_offsets is None:
            order = np.lexsort(
                (
                    edge_positions,
                    candidate_replacement_ids,
                    candidate_replacement_sequences,
                    candidate_abs_delta_t,
                    -candidate_scores,
                    anchors,
                )
            )
            ordered_anchors = anchors[order]
            first_for_anchor = np.r_[
                True,
                ordered_anchors[1:] != ordered_anchors[:-1],
            ]
            winner_offsets = order[first_for_anchor]
        winner_edges = edge_positions[winner_offsets]
        winner_anchors = anchors[winner_offsets]
        winner_scores = edge_scores[winner_edges]
        winner_abs_delta_t = abs_delta_t[winner_edges]
        winner_replacement_sequences = replacement_sequences[
            winner_edges
        ]
        winner_replacement_ids = replacement_ids[winner_edges]

        current_scores = self._score[winner_anchors]
        current_abs_delta_t = self._abs_delta_t[winner_anchors]
        current_replacement_sequences = self._replacement_seq[
            winner_anchors
        ]
        current_replacement_ids = self._replacement_id[winner_anchors]
        same_score = winner_scores == current_scores
        same_time = same_score & (
            winner_abs_delta_t == current_abs_delta_t
        )
        same_sequence = same_time & (
            winner_replacement_sequences
            == current_replacement_sequences
        )
        better = (
            (winner_scores > current_scores)
            | (
                same_score
                & (winner_abs_delta_t < current_abs_delta_t)
            )
            | (
                same_time
                & (
                    winner_replacement_sequences
                    < current_replacement_sequences
                )
            )
            | (
                same_sequence
                & (winner_replacement_ids < current_replacement_ids)
            )
        )
        if not np.any(better):
            return
        winner_edges = winner_edges[better]
        winner_anchors = winner_anchors[better]
        self._score[winner_anchors] = edge_scores[winner_edges]
        self._abs_delta_t[winner_anchors] = abs_delta_t[winner_edges]
        self._replacement_seq[winner_anchors] = replacement_sequences[
            winner_edges
        ]
        self._replacement_id[winner_anchors] = replacement_ids[
            winner_edges
        ]
        self._populated[winner_anchors] = True
        for name, values in source.columns.items():
            self._winner_columns[name][winner_anchors] = values[
                winner_edges
            ]

    def finish(self, *, stats: object) -> pd.DataFrame:
        del stats
        positions = np.flatnonzero(self._populated)
        if len(positions):
            order = np.lexsort(
                (
                    self._replacement_id[positions],
                    self._winner_columns["cancel_seq"][positions],
                    self._winner_columns["cancel_order_id"][positions],
                )
            )
            positions = positions[order]
        payload = {
            name: values[positions]
            for name, values in self._winner_columns.items()
        }
        if "edge_score" in payload:
            payload["edge_score"] = self._score[positions]
        self.result = pd.DataFrame(payload)
        self.bounded_output_dataframe_build_count += 1
        return self.result

    def abort(self, exc: BaseException) -> None:
        del exc
        self.result = None

    def retained_bytes(self) -> int:
        return int(
            self._score.nbytes
            + self._abs_delta_t.nbytes
            + self._replacement_seq.nbytes
            + self._replacement_id.nbytes
            + self._populated.nbytes
            + sum(value.nbytes for value in self._winner_columns.values())
        )


class ResponseArrayLocalBestReducer:
    """Bounded array reducer; only its final per-anchor winners materialize."""

    def __init__(self) -> None:
        self._context: PairStockContext | None = None
        self._score = np.empty(0, dtype=np.float64)
        self._abs_delta_t = np.empty(0, dtype=np.float64)
        self._replacement_seq = np.empty(0, dtype=np.int64)
        self._replacement_id = np.empty(0, dtype=np.int64)
        self._populated = np.empty(0, dtype=bool)
        self._winner_columns: dict[str, np.ndarray] = {}
        self._response_action_ts_ns = np.empty(0, dtype=np.int64)
        self._response_source_code = np.empty(0, dtype=np.int32)
        self._source_labels: tuple[str, ...] = ()
        self.result: pd.DataFrame | None = None
        self.bounded_output_dataframe_build_count = 0

    def bind_context(self, context: "PairStockContext") -> None:
        self._context = context
        count = len(context.cancel_prestate)
        self._score = np.full(count, -math.inf, dtype=np.float64)
        self._abs_delta_t = np.full(count, math.inf, dtype=np.float64)
        self._replacement_seq = np.full(
            count, np.iinfo(np.int64).max, dtype=np.int64
        )
        self._replacement_id = np.full(
            count, np.iinfo(np.int64).max, dtype=np.int64
        )
        self._populated = np.zeros(count, dtype=bool)
        self._response_action_ts_ns = np.full(
            count, np.iinfo(np.int64).min, dtype=np.int64
        )
        self._response_source_code = np.full(
            count, -1, dtype=np.int32
        )
        self._winner_columns.clear()

    def begin(self, *, schema: object, metadata: Mapping[str, object]) -> None:
        del schema, metadata

    def consume_response(
        self,
        source: ScoredPairArrays,
        response: ResponseScoreBatch,
    ) -> None:
        if self._context is None:
            raise RuntimeError(
                "response array reducer has no bound stock context"
            )
        source_positions = (
            np.arange(source.num_rows, dtype=np.int64)
            if response.source_edge_positions is None
            else np.asarray(
                response.source_edge_positions, dtype=np.int64
            )
        )
        if len(source_positions) != len(response.edge_score):
            raise ValueError("response/source arrays have different lengths")
        if np.any(
            (source_positions < 0)
            | (source_positions >= source.num_rows)
        ):
            raise ValueError("response source edge positions are out of bounds")
        if not self._winner_columns:
            anchor_count = len(self._score)
            self._winner_columns = {
                name: np.empty(anchor_count, dtype=values.dtype)
                for name, values in source.columns.items()
            }
        elif set(self._winner_columns) != set(source.columns):
            raise ValueError(
                "response source array columns changed across batches"
            )
        self._source_labels = response.source_labels
        cancel_ids = source.array("cancel_order_id")
        cancel_sequences = source.array("cancel_seq")
        replacement_ids = source.array("replacement_order_id")
        replacement_sequences = source.array(
            "replacement_submit_seq"
        )
        abs_delta_t = source.array("abs_delta_t_seconds")
        uses_update_mask = response.local_best_update_mask is not None
        edge_positions = np.flatnonzero(
            response.local_best_update_mask
            if uses_update_mask
            else response.selected_mask
        )
        if not len(edge_positions):
            return
        finite = np.isfinite(response.edge_score[edge_positions])
        edge_positions = edge_positions[finite]
        if not len(edge_positions):
            return
        source_edge_positions = source_positions[edge_positions]
        anchors = (
            np.asarray(
                response.cancel_anchor_position[edge_positions],
                dtype=np.int64,
            )
            if response.cancel_anchor_position is not None
            else self._context.cancel_prestate.positions(
                cancel_ids[source_edge_positions],
                cancel_sequences[source_edge_positions],
            )
        )
        available = anchors >= 0
        edge_positions = edge_positions[available]
        source_edge_positions = source_edge_positions[available]
        anchors = anchors[available]
        if not len(edge_positions):
            return

        if uses_update_mask:
            if len(np.unique(anchors)) != len(anchors):
                raise ValueError(
                    "response local-best update mask contains "
                    "duplicate anchors"
                )
            winner_edges = edge_positions
            winner_anchors = anchors
            winner_source_edges = source_edge_positions
        else:
            candidate_scores = response.edge_score[edge_positions]
            candidate_abs_delta_t = abs_delta_t[source_edge_positions]
            candidate_replacement_sequences = replacement_sequences[
                source_edge_positions
            ]
            candidate_replacement_ids = replacement_ids[
                source_edge_positions
            ]
            order = np.lexsort(
                (
                    edge_positions,
                    candidate_replacement_ids,
                    candidate_replacement_sequences,
                    candidate_abs_delta_t,
                    -candidate_scores,
                    anchors,
                )
            )
            ordered_anchors = anchors[order]
            first_for_anchor = np.r_[
                True,
                ordered_anchors[1:] != ordered_anchors[:-1],
            ]
            winner_offsets = order[first_for_anchor]
            winner_edges = edge_positions[winner_offsets]
            winner_anchors = anchors[winner_offsets]
            source_edge_positions = source_edge_positions[
                winner_offsets
            ]
            winner_source_edges = source_edge_positions
        winner_scores = response.edge_score[winner_edges]
        winner_abs_delta_t = abs_delta_t[winner_source_edges]
        winner_replacement_sequences = replacement_sequences[
            winner_source_edges
        ]
        winner_replacement_ids = replacement_ids[winner_source_edges]

        current_scores = self._score[winner_anchors]
        current_abs_delta_t = self._abs_delta_t[winner_anchors]
        current_replacement_sequences = self._replacement_seq[
            winner_anchors
        ]
        current_replacement_ids = self._replacement_id[winner_anchors]
        same_score = winner_scores == current_scores
        same_time = same_score & (
            winner_abs_delta_t == current_abs_delta_t
        )
        same_sequence = same_time & (
            winner_replacement_sequences
            == current_replacement_sequences
        )
        better = (
            (winner_scores > current_scores)
            | (
                same_score
                & (winner_abs_delta_t < current_abs_delta_t)
            )
            | (
                same_time
                & (
                    winner_replacement_sequences
                    < current_replacement_sequences
                )
            )
            | (
                same_sequence
                & (winner_replacement_ids < current_replacement_ids)
            )
        )
        if uses_update_mask and not np.all(better):
            raise ValueError(
                "response local-best update mask diverged from reducer state"
            )
        if not np.any(better):
            return
        winner_edges = winner_edges[better]
        winner_source_edges = winner_source_edges[better]
        winner_anchors = winner_anchors[better]
        self._score[winner_anchors] = response.edge_score[winner_edges]
        self._abs_delta_t[winner_anchors] = abs_delta_t[
            winner_source_edges
        ]
        self._replacement_seq[winner_anchors] = replacement_sequences[
            winner_source_edges
        ]
        self._replacement_id[winner_anchors] = replacement_ids[
            winner_source_edges
        ]
        self._populated[winner_anchors] = True
        self._response_action_ts_ns[winner_anchors] = (
            response.response_action_ts_ns[winner_edges]
        )
        self._response_source_code[winner_anchors] = (
            response.response_source_code[winner_edges]
        )
        for name, values in source.columns.items():
            self._winner_columns[name][winner_anchors] = values[
                winner_source_edges
            ]

    def finish(self, *, stats: object) -> pd.DataFrame:
        del stats
        positions = np.flatnonzero(self._populated)
        if len(positions):
            order = np.lexsort(
                (
                    self._replacement_id[positions],
                    self._winner_columns["cancel_seq"][positions],
                    self._winner_columns["cancel_order_id"][positions],
                )
            )
            positions = positions[order]
        payload = {
            name: values[positions]
            for name, values in self._winner_columns.items()
        }
        if "edge_score" in payload:
            payload["edge_score"] = self._score[positions]
        payload["response_action_ts"] = pd.to_datetime(
            self._response_action_ts_ns[positions],
            unit="ns",
        )
        payload["response_source"] = np.asarray(
            [
                self._source_labels[
                    int(self._response_source_code[position])
                ]
                for position in positions
            ],
            dtype=object,
        )
        self.result = pd.DataFrame(payload)
        self.bounded_output_dataframe_build_count += 1
        return self.result

    def abort(self, exc: BaseException) -> None:
        del exc
        self.result = None

    def retained_bytes(self) -> int:
        return int(
            self._score.nbytes
            + self._abs_delta_t.nbytes
            + self._replacement_seq.nbytes
            + self._replacement_id.nbytes
            + self._populated.nbytes
            + self._response_action_ts_ns.nbytes
            + self._response_source_code.nbytes
            + sum(value.nbytes for value in self._winner_columns.values())
        )


@dataclass
class ResponseCandidateState:
    """Bounded per-batch best impact state; no candidate objects are retained."""

    score: np.ndarray
    shock_seq: np.ndarray
    response_kind_code: np.ndarray

    @classmethod
    def allocate(
        cls,
        *,
        compute_group_count: int,
        edge_count: int,
    ) -> "ResponseCandidateState":
        shape = (int(compute_group_count), int(edge_count))
        return cls(
            score=np.full(shape, -math.inf, dtype=np.float64),
            shock_seq=np.full(shape, -1, dtype=np.int64),
            response_kind_code=np.full(shape, -1, dtype=np.int32),
        )

    @property
    def capacity(self) -> int:
        return int(self.score.size)

    def retained_bytes(self) -> int:
        return int(
            self.score.nbytes
            + self.shock_seq.nbytes
            + self.response_kind_code.nbytes
        )


def update_best_response(
    current: ResponseCandidateState,
    *,
    compute_group_position: int,
    edge_position: int,
    score: float,
    shock_seq: int,
    response_kind_code: int,
) -> None:
    """Apply the legacy max key: score, shock sequence, response-kind text."""

    group = int(compute_group_position)
    edge = int(edge_position)
    candidate = (
        float(score),
        int(shock_seq),
        int(response_kind_code),
    )
    existing = (
        float(current.score[group, edge]),
        int(current.shock_seq[group, edge]),
        int(current.response_kind_code[group, edge]),
    )
    if candidate > existing:
        current.score[group, edge] = candidate[0]
        current.shock_seq[group, edge] = candidate[1]
        current.response_kind_code[group, edge] = candidate[2]


@dataclass
class ResponseLocalBestState:
    score: np.ndarray
    abs_delta_t_seconds: np.ndarray
    replacement_submit_seq: np.ndarray
    replacement_order_id: np.ndarray

    @classmethod
    def allocate(
        cls,
        *,
        compute_group_count: int,
        cancel_anchor_count: int,
    ) -> "ResponseLocalBestState":
        shape = (int(compute_group_count), int(cancel_anchor_count))
        return cls(
            score=np.full(shape, -math.inf, dtype=np.float64),
            abs_delta_t_seconds=np.full(shape, math.inf, dtype=np.float64),
            replacement_submit_seq=np.full(
                shape, np.iinfo(np.int64).max, dtype=np.int64
            ),
            replacement_order_id=np.full(
                shape, np.iinfo(np.int64).max, dtype=np.int64
            ),
        )

    def update(
        self,
        *,
        compute_group_position: int,
        cancel_anchor_position: int,
        score: float,
        abs_delta_t_seconds: float,
        replacement_submit_seq: int,
        replacement_order_id: int,
    ) -> None:
        group = int(compute_group_position)
        anchor = int(cancel_anchor_position)
        candidate = (
            float(score),
            -float(abs_delta_t_seconds),
            -int(replacement_submit_seq),
            -int(replacement_order_id),
        )
        existing = (
            float(self.score[group, anchor]),
            -float(self.abs_delta_t_seconds[group, anchor]),
            -int(self.replacement_submit_seq[group, anchor]),
            -int(self.replacement_order_id[group, anchor]),
        )
        if candidate > existing:
            self.score[group, anchor] = float(score)
            self.abs_delta_t_seconds[group, anchor] = float(
                abs_delta_t_seconds
            )
            self.replacement_submit_seq[group, anchor] = int(
                replacement_submit_seq
            )
            self.replacement_order_id[group, anchor] = int(
                replacement_order_id
            )

    def update_batch(
        self,
        *,
        compute_group_position: int,
        cancel_anchor_positions: np.ndarray,
        scores: np.ndarray,
        abs_delta_t_seconds: np.ndarray,
        replacement_submit_sequences: np.ndarray,
        replacement_order_ids: np.ndarray,
    ) -> np.ndarray:
        """Apply the exact local-best key once per winning anchor."""

        anchors = np.asarray(cancel_anchor_positions, dtype=np.int64)
        candidate_scores = np.asarray(scores, dtype=np.float64)
        candidate_abs = np.asarray(
            abs_delta_t_seconds, dtype=np.float64
        )
        candidate_sequences = np.asarray(
            replacement_submit_sequences, dtype=np.int64
        )
        candidate_ids = np.asarray(
            replacement_order_ids, dtype=np.int64
        )
        if not (
            anchors.shape
            == candidate_scores.shape
            == candidate_abs.shape
            == candidate_sequences.shape
            == candidate_ids.shape
        ):
            raise ValueError(
                "response local-best batch arrays have different shapes"
            )
        eligible = (anchors >= 0) & np.isfinite(candidate_scores)
        if not np.any(eligible):
            return np.empty(0, dtype=np.int64)
        positions = np.flatnonzero(eligible)
        if not np.all(np.isfinite(candidate_abs[positions])):
            updated = []
            for position in positions:
                anchor = int(anchors[position])
                existing = (
                    float(self.score[compute_group_position, anchor]),
                    -float(
                        self.abs_delta_t_seconds[
                            compute_group_position, anchor
                        ]
                    ),
                    -int(
                        self.replacement_submit_seq[
                            compute_group_position, anchor
                        ]
                    ),
                    -int(
                        self.replacement_order_id[
                            compute_group_position, anchor
                        ]
                    ),
                )
                candidate = (
                    float(candidate_scores[position]),
                    -float(candidate_abs[position]),
                    -int(candidate_sequences[position]),
                    -int(candidate_ids[position]),
                )
                self.update(
                    compute_group_position=compute_group_position,
                    cancel_anchor_position=anchor,
                    score=float(candidate_scores[position]),
                    abs_delta_t_seconds=float(candidate_abs[position]),
                    replacement_submit_seq=int(
                        candidate_sequences[position]
                    ),
                    replacement_order_id=int(candidate_ids[position]),
                )
                if candidate > existing:
                    updated.append(int(position))
            return np.asarray(updated, dtype=np.int64)
        winner_offsets = _ordered_group_local_best_offsets(
            anchors[positions],
            candidate_scores[positions],
            candidate_abs[positions],
            candidate_sequences[positions],
            candidate_ids[positions],
            prefer_last_exact_tie=True,
        )
        if winner_offsets is None:
            order = positions[
                np.lexsort(
                    (
                        -candidate_ids[positions],
                        -candidate_sequences[positions],
                        -candidate_abs[positions],
                        candidate_scores[positions],
                        anchors[positions],
                    )
                )
            ]
            ordered_anchors = anchors[order]
            group_ends = np.r_[
                ordered_anchors[1:] != ordered_anchors[:-1],
                True,
            ]
            winners = order[group_ends]
        else:
            winners = positions[winner_offsets]
        winner_anchors = anchors[winners]
        group = int(compute_group_position)
        existing_scores = self.score[group, winner_anchors]
        existing_abs = self.abs_delta_t_seconds[
            group, winner_anchors
        ]
        existing_sequences = self.replacement_submit_seq[
            group, winner_anchors
        ]
        existing_ids = self.replacement_order_id[
            group, winner_anchors
        ]
        winner_scores = candidate_scores[winners]
        winner_abs = candidate_abs[winners]
        winner_sequences = candidate_sequences[winners]
        winner_ids = candidate_ids[winners]
        better = (winner_scores > existing_scores) | (
            (winner_scores == existing_scores)
            & (
                (winner_abs < existing_abs)
                | (
                    (winner_abs == existing_abs)
                    & (
                        (winner_sequences < existing_sequences)
                        | (
                            (
                                winner_sequences
                                == existing_sequences
                            )
                            & (winner_ids < existing_ids)
                        )
                    )
                )
            )
        )
        if not np.any(better):
            return np.empty(0, dtype=np.int64)
        winner_positions = winners[better]
        target_anchors = winner_anchors[better]
        self.score[group, target_anchors] = winner_scores[better]
        self.abs_delta_t_seconds[group, target_anchors] = winner_abs[
            better
        ]
        self.replacement_submit_seq[group, target_anchors] = (
            winner_sequences[better]
        )
        self.replacement_order_id[group, target_anchors] = winner_ids[
            better
        ]
        return winner_positions

    def retained_bytes(self) -> int:
        return int(
            self.score.nbytes
            + self.abs_delta_t_seconds.nbytes
            + self.replacement_submit_seq.nbytes
            + self.replacement_order_id.nbytes
        )


def should_prune_response_output(
    current_local_best_score: float,
    edge_output_upper_bound: float,
) -> bool:
    """Only a strict inequality proves that an edge cannot win a tie."""

    return float(current_local_best_score) > float(
        edge_output_upper_bound
    )


def response_reduction_semantics(
    base_logic: str,
    params: object,
) -> tuple[
    str,
    ResponseActionProfileSignature,
    tuple[ResponseRuleSpec, ...],
]:
    """Return only parameters and rules that affect response traversal."""

    logic = str(base_logic)
    registered_logic = str(getattr(params, "registered_logic", ""))
    if (
        logic == "queue_dilution_response"
        and registered_logic != "queue_dilution_response_formal"
    ):
        return (
            RESPONSE_EVALUATOR_QUEUE_LEGACY,
            ResponseActionProfileSignature(
                semantics=RESPONSE_EVALUATOR_QUEUE_LEGACY,
                c_queue_improvement=float(
                    getattr(params, "c_queue_improvement")
                ),
            ),
            (),
        )
    rules_by_logic: dict[str, tuple[tuple[str, str, str], ...]] = {
        "depletion_or_large_trade_response": (
            (
                "aggressive_trade_pressure_strength",
                "aggressive",
                "trade_pressure_aggressive",
            ),
            (
                "retreat_trade_pressure_strength",
                "retreat",
                "trade_pressure_retreat",
            ),
        ),
        "imbalance_flip_response": (
            (
                "aggressive_imbalance_flip_strength",
                "aggressive",
                "imbalance_flip_aggressive",
            ),
            (
                "retreat_imbalance_flip_strength",
                "retreat",
                "imbalance_flip_retreat",
            ),
        ),
        "volatility_jump_response": (
            ("volatility_jump_strength", "retreat", "volatility_jump"),
        ),
        "queue_dilution_response": (
            ("queue_dilution_strength", "queue", "queue_dilution"),
        ),
    }
    if logic == "best_quote_response":
        if registered_logic == "best_quote_response_own_bbo":
            raw_rules = (
                (
                    "own_bbo_aggressive_strength",
                    "aggressive",
                    "own_bbo_aggressive",
                ),
                (
                    "own_bbo_retreat_strength",
                    "retreat",
                    "own_bbo_retreat",
                ),
            )
        elif registered_logic == "best_quote_response_opposite_bbo":
            raw_rules = (
                (
                    "opponent_bbo_away_strength",
                    "aggressive",
                    "opponent_bbo_away",
                ),
                (
                    "opponent_bbo_toward_strength",
                    "retreat",
                    "opponent_bbo_toward",
                ),
            )
        else:
            raise ValueError(
                "best_quote_response requires own_bbo or opposite_bbo logic"
            )
    elif logic == "spread_regime_response":
        if registered_logic == "spread_narrowing_response":
            raw_rules = (
                (
                    "spread_narrowing_strength",
                    "aggressive",
                    "spread_narrowing",
                ),
            )
        elif registered_logic == "spread_widening_response":
            raw_rules = (
                (
                    "spread_widening_strength",
                    "retreat",
                    "spread_widening",
                ),
            )
        else:
            raise ValueError(
                "spread_regime_response requires narrowing or widening logic"
            )
    elif logic == "unexpected_response":
        raw_rules = (
            (
                "own_bbo_aggressive_strength",
                "aggressive",
                "own_bbo_aggressive",
            ),
            (
                "own_bbo_retreat_strength",
                "retreat",
                "own_bbo_retreat",
            ),
            (
                "opponent_bbo_away_strength",
                "aggressive",
                "opponent_bbo_away",
            ),
            (
                "opponent_bbo_toward_strength",
                "retreat",
                "opponent_bbo_toward",
            ),
            ("queue_dilution_strength", "queue", "queue_dilution"),
            *rules_by_logic["depletion_or_large_trade_response"],
            (
                "spread_narrowing_strength",
                "aggressive",
                "spread_narrowing",
            ),
            (
                "spread_widening_strength",
                "retreat",
                "spread_widening",
            ),
            *rules_by_logic["imbalance_flip_response"],
            *rules_by_logic["volatility_jump_response"],
        )
    elif logic in rules_by_logic:
        raw_rules = rules_by_logic[logic]
    else:
        raise ValueError(f"unsupported response reduction logic: {logic!r}")
    evaluator = (
        RESPONSE_EVALUATOR_UNEXPECTED
        if logic == "unexpected_response"
        else RESPONSE_EVALUATOR_IMPACT
    )
    return (
        evaluator,
        ResponseActionProfileSignature(
            semantics="replacement_action_profile_v1",
            c_price=float(getattr(params, "c_price")),
            c_quantity_reduction=float(
                getattr(params, "c_quantity_reduction")
            ),
            c_queue_improvement=float(
                getattr(params, "c_queue_improvement")
            ),
            calibration=(
                str(getattr(params, "calibration"))
                if evaluator == RESPONSE_EVALUATOR_UNEXPECTED
                else ""
            ),
        ),
        tuple(ResponseRuleSpec(*rule) for rule in raw_rules),
    )


def response_query_cache_key(
    context: object,
    edge: object,
    params: object,
    rules: tuple[tuple[str, str, str], ...],
) -> ResponseQueryCacheKey:
    """Identity for exact response primitives, independent of final scorer."""

    return ResponseQueryCacheKey(
        context_identity=id(context),
        response_lookback_seconds=float(
            getattr(
                getattr(context, "response", context),
                "response_lookback_seconds",
                1.0,
            )
        ),
        edge_identity=(
            int(getattr(edge, "cancel_order_id")),
            int(getattr(edge, "cancel_seq")),
            int(getattr(edge, "replacement_order_id")),
            int(getattr(edge, "replacement_submit_seq")),
            str(getattr(edge, "side")),
            str(getattr(edge, "sequence_mode")),
            _timestamp_identity(getattr(edge, "cancel_ts")),
            _timestamp_identity(getattr(edge, "replacement_submit_ts")),
            _float_identity(
                getattr(edge, "directed_price_change_ticks")
            ),
            _float_identity(
                getattr(edge, "cancel_remaining_before")
            ),
            _float_identity(
                getattr(edge, "replacement_submit_qty")
            ),
        ),
        pair_score_bits=_float_identity(getattr(edge, "edge_score")),
        kernel_signature=ResponseKernelSignature.from_parameters(params),
        action_profile_signature=ResponseActionProfileSignature(
            semantics="replacement_action_profile_v1",
            c_price=float(getattr(params, "c_price")),
            c_quantity_reduction=float(
                getattr(params, "c_quantity_reduction")
            ),
            c_queue_improvement=float(
                getattr(params, "c_queue_improvement")
            ),
        ),
        rule_specs=tuple(ResponseRuleSpec(*rule) for rule in rules),
    )


def _float_identity(value: object) -> int:
    try:
        number = np.float64(value)
    except (TypeError, ValueError):
        number = np.float64(np.nan)
    return int(number.view(np.uint64))


def _timestamp_identity(value: object) -> int:
    try:
        return int(pd.Timestamp(value).value)
    except (TypeError, ValueError):
        return int(pd.NaT.value)


def _readonly(values: np.ndarray) -> np.ndarray:
    array = np.ascontiguousarray(values)
    array.setflags(write=False)
    return array


def _series_array(series: pd.Series) -> np.ndarray:
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return _readonly(
            pd.to_datetime(series, errors="raise").to_numpy(
                dtype="datetime64[ns]",
                copy=True,
            )
        )
    return _readonly(series.to_numpy(copy=True))


@dataclass(frozen=True)
class ColumnarRow:
    lookup: "IntColumnarLookup | CancelColumnarLookup"
    position: int

    def get(self, name: str, default: object = None) -> object:
        values = self.lookup.columns.get(str(name))
        return default if values is None else values[self.position]

    def __getattr__(self, name: str) -> object:
        value = self.get(name, _MISSING)
        if value is _MISSING:
            raise AttributeError(name)
        return value


@dataclass(frozen=True)
class IntColumnarLookup(Mapping[int, ColumnarRow]):
    key_values: np.ndarray
    columns: Mapping[str, np.ndarray]
    position_by_key: Mapping[int, int]

    @classmethod
    def from_frame(
        cls,
        frame: pd.DataFrame,
        *,
        key_column: str | None = None,
    ) -> "IntColumnarLookup":
        if key_column is None:
            raw_keys = pd.to_numeric(
                pd.Series(frame.index, index=frame.index),
                errors="raise",
            ).to_numpy(dtype=np.int64)
        else:
            if key_column not in frame.columns:
                raise KeyError(f"columnar lookup missing key column: {key_column}")
            raw_keys = pd.to_numeric(
                frame[key_column], errors="raise"
            ).to_numpy(dtype=np.int64)
        order = np.argsort(raw_keys, kind="stable")
        keys = _readonly(raw_keys[order])
        if len(keys) > 1 and np.any(keys[1:] == keys[:-1]):
            raise ValueError("columnar lookup keys must be unique")
        columns = MappingProxyType(
            {
                str(name): _readonly(_series_array(frame[name])[order])
                for name in frame.columns
            }
        )
        return cls(
            key_values=keys,
            columns=columns,
            position_by_key=MappingProxyType(
                {
                    int(key): int(position)
                    for position, key in enumerate(keys)
                }
            ),
        )

    def position(self, key: int) -> int | None:
        return self.position_by_key.get(int(key))

    def positions(self, keys: np.ndarray) -> np.ndarray:
        """Return exact row positions for a vector of integer identities."""

        queries = np.asarray(keys, dtype=np.int64)
        flat_queries = queries.reshape(-1)
        if not len(flat_queries):
            return np.empty(queries.shape, dtype=np.int64)
        run_start = np.empty(len(flat_queries), dtype=bool)
        run_start[0] = True
        if len(flat_queries) > 1:
            run_start[1:] = flat_queries[1:] != flat_queries[:-1]
        run_queries = flat_queries[run_start]
        offsets = np.searchsorted(self.key_values, run_queries)
        run_result = np.full(run_queries.shape, -1, dtype=np.int64)
        available = offsets < len(self.key_values)
        if not np.any(available):
            return run_result[
                np.cumsum(run_start, dtype=np.int64) - 1
            ].reshape(queries.shape)
        available_positions = np.flatnonzero(available)
        available_offsets = offsets[available]
        matches = (
            self.key_values[available_offsets] == run_queries[available]
        )
        if np.any(matches):
            run_result[available_positions[matches]] = available_offsets[
                matches
            ]
        return run_result[
            np.cumsum(run_start, dtype=np.int64) - 1
        ].reshape(queries.shape)

    def get(self, key: int, default: object = None) -> ColumnarRow | object:
        position = self.position(int(key))
        return default if position is None else ColumnarRow(self, position)

    def __getitem__(self, key: int) -> ColumnarRow:
        value = self.get(key, _MISSING)
        if value is _MISSING:
            raise KeyError(key)
        assert isinstance(value, ColumnarRow)
        return value

    def __iter__(self) -> Iterator[int]:
        return (int(value) for value in self.key_values)

    def __len__(self) -> int:
        return int(len(self.key_values))

    def retained_bytes(self) -> int:
        return int(
            self.key_values.nbytes
            + sum(array.nbytes for array in self.columns.values())
            + len(self.position_by_key) * 32
        )


@dataclass(frozen=True)
class CancelColumnarLookup(Mapping[tuple[int, int], ColumnarRow]):
    order_ids: np.ndarray
    sequences: np.ndarray
    key_values: np.ndarray
    columns: Mapping[str, np.ndarray]
    position_by_key: Mapping[tuple[int, int], int]

    @classmethod
    def from_event_prestate(
        cls,
        frame: pd.DataFrame,
    ) -> "CancelColumnarLookup":
        required = {"event_leg", "action_order_id", "seq"}
        if frame.empty or not required.issubset(frame.columns):
            return cls(
                order_ids=_readonly(np.empty(0, dtype=np.int64)),
                sequences=_readonly(np.empty(0, dtype=np.int64)),
                key_values=_readonly(
                    np.empty(
                        0,
                        dtype=[
                            ("order_id", np.int64),
                            ("sequence", np.int64),
                        ],
                    )
                ),
                columns=MappingProxyType({}),
                position_by_key=MappingProxyType({}),
            )
        selected = frame.loc[
            frame["event_leg"].astype(str).eq("cancel")
        ].reset_index(drop=True)
        order_ids = pd.to_numeric(
            selected["action_order_id"], errors="raise"
        ).to_numpy(dtype=np.int64)
        sequences = pd.to_numeric(
            selected["seq"], errors="raise"
        ).to_numpy(dtype=np.int64)
        order = np.lexsort((sequences, order_ids))
        ordered_ids = _readonly(order_ids[order])
        ordered_sequences = _readonly(sequences[order])
        if len(order) > 1:
            duplicates = (
                (ordered_ids[1:] == ordered_ids[:-1])
                & (ordered_sequences[1:] == ordered_sequences[:-1])
            )
            if np.any(duplicates):
                raise ValueError("duplicate cancel event prestate rows")
        columns = MappingProxyType(
            {
                str(name): _readonly(_series_array(selected[name])[order])
                for name in selected.columns
            }
        )
        key_values = np.empty(
            len(order),
            dtype=[
                ("order_id", np.int64),
                ("sequence", np.int64),
            ],
        )
        key_values["order_id"] = ordered_ids
        key_values["sequence"] = ordered_sequences
        return cls(
            order_ids=ordered_ids,
            sequences=ordered_sequences,
            key_values=_readonly(key_values),
            columns=columns,
            position_by_key=MappingProxyType(
                {
                    (int(order_id), int(sequence)): int(position)
                    for position, (order_id, sequence) in enumerate(
                        zip(
                            ordered_ids,
                            ordered_sequences,
                            strict=True,
                        )
                    )
                }
            ),
        )

    def position(self, key: tuple[int, int]) -> int | None:
        return self.position_by_key.get((int(key[0]), int(key[1])))

    def positions(
        self,
        order_ids: np.ndarray,
        sequences: np.ndarray,
    ) -> np.ndarray:
        """Return exact row positions for vectorized cancel identities."""

        query_order_ids = np.asarray(order_ids, dtype=np.int64)
        query_sequences = np.asarray(sequences, dtype=np.int64)
        if query_order_ids.shape != query_sequences.shape:
            raise ValueError(
                "cancel order-id and sequence arrays have different shapes"
            )
        flat_order_ids = query_order_ids.reshape(-1)
        flat_sequences = query_sequences.reshape(-1)
        if not len(flat_order_ids):
            return np.empty(query_order_ids.shape, dtype=np.int64)
        run_start = np.empty(len(flat_order_ids), dtype=bool)
        run_start[0] = True
        if len(flat_order_ids) > 1:
            run_start[1:] = (
                (flat_order_ids[1:] != flat_order_ids[:-1])
                | (flat_sequences[1:] != flat_sequences[:-1])
            )
        queries = np.empty(
            int(np.count_nonzero(run_start)),
            dtype=self.key_values.dtype,
        )
        queries["order_id"] = flat_order_ids[run_start]
        queries["sequence"] = flat_sequences[run_start]
        offsets = np.searchsorted(self.key_values, queries)
        run_result = np.full(queries.shape, -1, dtype=np.int64)
        available = offsets < len(self.key_values)
        if not np.any(available):
            return run_result[
                np.cumsum(run_start, dtype=np.int64) - 1
            ].reshape(query_order_ids.shape)
        available_positions = np.flatnonzero(available)
        available_offsets = offsets[available]
        matches = (
            self.key_values[available_offsets]
            == queries[available]
        )
        if np.any(matches):
            run_result[available_positions[matches]] = available_offsets[
                matches
            ]
        return run_result[
            np.cumsum(run_start, dtype=np.int64) - 1
        ].reshape(query_order_ids.shape)

    def get(
        self,
        key: tuple[int, int],
        default: object = None,
    ) -> ColumnarRow | object:
        position = self.position(key)
        return default if position is None else ColumnarRow(self, position)

    def __getitem__(self, key: tuple[int, int]) -> ColumnarRow:
        value = self.get(key, _MISSING)
        if value is _MISSING:
            raise KeyError(key)
        assert isinstance(value, ColumnarRow)
        return value

    def __iter__(self) -> Iterator[tuple[int, int]]:
        return (
            (int(order_id), int(sequence))
            for order_id, sequence in zip(
                self.order_ids,
                self.sequences,
                strict=True,
            )
        )

    def __len__(self) -> int:
        return int(len(self.order_ids))

    def retained_bytes(self) -> int:
        return int(
            self.order_ids.nbytes
            + self.sequences.nbytes
            + self.key_values.nbytes
            + sum(array.nbytes for array in self.columns.values())
            + len(self.position_by_key) * 56
        )


@dataclass(frozen=True)
class StrengthColumn:
    """Float64 side-major values stored dense or at strict nonzero positions."""

    logical_length: int
    dense: np.ndarray | None
    sparse_positions: np.ndarray | None
    sparse_values: np.ndarray | None

    @classmethod
    def from_values(cls, values: np.ndarray) -> "StrengthColumn":
        dense = _readonly(np.asarray(values, dtype=np.float64).reshape(-1))
        nonzero = np.flatnonzero(dense != 0.0)
        index_dtype = (
            np.int32
            if len(dense) <= np.iinfo(np.int32).max
            else np.int64
        )
        positions = _readonly(nonzero.astype(index_dtype, copy=False))
        sparse_values = _readonly(dense[nonzero].astype(np.float64, copy=False))
        sparse_bytes = positions.nbytes + sparse_values.nbytes
        if sparse_bytes < dense.nbytes:
            return cls(
                logical_length=len(dense),
                dense=None,
                sparse_positions=positions,
                sparse_values=sparse_values,
            )
        return cls(
            logical_length=len(dense),
            dense=dense,
            sparse_positions=None,
            sparse_values=None,
        )

    @property
    def mode(self) -> str:
        return "dense" if self.dense is not None else "sparse"

    def value(self, position: int) -> float:
        index = int(position)
        if not 0 <= index < self.logical_length:
            raise IndexError(index)
        if self.dense is not None:
            return float(self.dense[index])
        assert self.sparse_positions is not None
        assert self.sparse_values is not None
        offset = int(np.searchsorted(self.sparse_positions, index))
        if (
            offset < len(self.sparse_positions)
            and int(self.sparse_positions[offset]) == index
        ):
            return float(self.sparse_values[offset])
        return 0.0

    def take(self, positions: np.ndarray) -> np.ndarray:
        indices = np.asarray(positions, dtype=np.int64)
        if np.any(indices < 0) or np.any(indices >= self.logical_length):
            raise IndexError("strength positions are outside logical storage")
        if self.dense is not None:
            return self.dense[indices]
        assert self.sparse_positions is not None
        assert self.sparse_values is not None
        result = np.zeros(len(indices), dtype=np.float64)
        offsets = np.searchsorted(self.sparse_positions, indices)
        available = offsets < len(self.sparse_positions)
        if not np.any(available):
            return result
        target_positions = np.flatnonzero(available)
        available_offsets = offsets[available]
        matches = (
            self.sparse_positions[available_offsets]
            == indices[available]
        )
        if np.any(matches):
            result[target_positions[matches]] = self.sparse_values[
                available_offsets[matches]
            ]
        return result

    def to_dense(self) -> np.ndarray:
        if self.dense is not None:
            return self.dense.copy()
        result = np.zeros(self.logical_length, dtype=np.float64)
        assert self.sparse_positions is not None
        assert self.sparse_values is not None
        result[self.sparse_positions] = self.sparse_values
        return result

    def max_range(self, start: int, end: int) -> float:
        left = max(int(start), 0)
        right = min(int(end), self.logical_length)
        if left >= right:
            return 0.0
        if self.dense is not None:
            return float(np.max(self.dense[left:right], initial=0.0))
        assert self.sparse_positions is not None
        assert self.sparse_values is not None
        sparse_left = int(
            np.searchsorted(self.sparse_positions, left, side="left")
        )
        sparse_right = int(
            np.searchsorted(self.sparse_positions, right, side="left")
        )
        if sparse_left >= sparse_right:
            return 0.0
        return float(
            np.max(
                self.sparse_values[sparse_left:sparse_right],
                initial=0.0,
            )
        )

    def block_maxima(
        self,
        *,
        event_count: int,
        block_size: int,
        block_count: int,
    ) -> np.ndarray:
        """Reduce both response sides into contiguous block maxima once."""

        events = int(event_count)
        size = int(block_size)
        blocks = int(block_count)
        if events < 0 or size <= 0 or blocks < 0:
            raise ValueError("response block dimensions are invalid")
        if self.logical_length != events * 2:
            raise ValueError(
                "strength storage must contain both response sides"
            )
        result = np.zeros((2, blocks), dtype=np.float64)
        if not events or not blocks:
            return result
        if self.dense is not None:
            starts = np.arange(0, events, size, dtype=np.int64)
            dense = self.dense.reshape(2, events)
            for side_position in (0, 1):
                result[side_position] = np.maximum.reduceat(
                    dense[side_position],
                    starts,
                )
            return result
        assert self.sparse_positions is not None
        assert self.sparse_values is not None
        if not len(self.sparse_positions):
            return result
        sides = self.sparse_positions // events
        within_side = self.sparse_positions % events
        block_positions = within_side // size
        np.maximum.at(
            result,
            (sides, block_positions),
            self.sparse_values,
        )
        return result

    def retained_bytes(self) -> int:
        return int(
            (0 if self.dense is None else self.dense.nbytes)
            + (
                0
                if self.sparse_positions is None
                else self.sparse_positions.nbytes
            )
            + (
                0
                if self.sparse_values is None
                else self.sparse_values.nbytes
            )
        )


@dataclass(frozen=True)
class ResponseImpactBlockIndex:
    block_size: int
    block_offsets: np.ndarray
    node_left_block: np.ndarray
    node_right_block: np.ndarray
    node_max_strength: np.ndarray
    node_argmax_source_position: np.ndarray
    rule_columns: tuple[str, ...]
    enabled: bool
    fallback_reason: str
    timestamp_monotonic: bool
    index_budget_bytes: int
    projected_topk_tree_bytes_int32: int
    projected_topk_tree_bytes_int64: int
    projected_block_tree_bytes: int
    actual_block_tree_bytes: int

    @classmethod
    def build(
        cls,
        *,
        shock_timestamps: np.ndarray,
        strengths: Mapping[str, StrengthColumn],
        block_size: int = DEFAULT_RESPONSE_BLOCK_SIZE,
        index_budget_bytes: int = DEFAULT_RESPONSE_INDEX_BUDGET_BYTES,
    ) -> "ResponseImpactBlockIndex":
        size = int(block_size)
        budget = int(index_budget_bytes)
        if size <= 0:
            raise ValueError("response block_size must be positive")
        if budget <= 0:
            raise ValueError(
                "response index_budget_bytes must be positive"
            )
        event_count = int(len(shock_timestamps))
        rule_columns = tuple(strengths)
        block_count = (
            (event_count + size - 1) // size
            if event_count
            else 0
        )
        block_offsets = _readonly(
            np.minimum(
                np.arange(block_count + 1, dtype=np.int64) * size,
                event_count,
            )
        )
        block_leaf_capacity = _next_power_of_two(max(block_count, 1))
        block_node_count = 2 * block_leaf_capacity - 1
        position_dtype = (
            np.int32
            if event_count <= np.iinfo(np.int32).max
            else np.int64
        )
        projected_block = int(
            2 * len(rule_columns) * block_node_count * 8
            + block_node_count * 2 * 4
            + (block_count + 1) * 8
        )
        impact_leaf_capacity = _next_power_of_two(max(event_count, 1))
        impact_node_count = 2 * impact_leaf_capacity - 1
        projected_topk_i32 = int(
            impact_node_count
            * 2
            * len(rule_columns)
            * _AUDIT_TOP_K
            * np.dtype(np.int32).itemsize
        )
        projected_topk_i64 = int(
            impact_node_count
            * 2
            * len(rule_columns)
            * _AUDIT_TOP_K
            * np.dtype(np.int64).itemsize
        )
        timestamps = np.asarray(
            shock_timestamps, dtype="datetime64[ns]"
        )
        timestamp_monotonic = bool(
            len(timestamps) < 2
            or np.all(timestamps[1:] >= timestamps[:-1])
        )
        fallback_reason = ""
        if event_count == 0:
            fallback_reason = "empty_response_context"
        elif not timestamp_monotonic:
            fallback_reason = "non_monotonic_timestamp"
        elif projected_block > budget:
            fallback_reason = "index_budget_fallback"
        elif not _strength_contract_safe(strengths):
            fallback_reason = "unsafe_strength_bound"
        if fallback_reason:
            return cls(
                block_size=size,
                block_offsets=block_offsets,
                node_left_block=_readonly(
                    np.empty(0, dtype=np.int32)
                ),
                node_right_block=_readonly(
                    np.empty(0, dtype=np.int32)
                ),
                node_max_strength=_readonly(
                    np.empty((2, len(rule_columns), 0), dtype=np.float64)
                ),
                node_argmax_source_position=_readonly(
                    np.empty(0, dtype=position_dtype)
                ),
                rule_columns=rule_columns,
                enabled=False,
                fallback_reason=fallback_reason,
                timestamp_monotonic=timestamp_monotonic,
                index_budget_bytes=budget,
                projected_topk_tree_bytes_int32=projected_topk_i32,
                projected_topk_tree_bytes_int64=projected_topk_i64,
                projected_block_tree_bytes=projected_block,
                actual_block_tree_bytes=int(block_offsets.nbytes),
            )
        left_blocks, right_blocks = _block_node_bounds(
            block_leaf_capacity
        )
        maxima = np.zeros(
            (2, len(rule_columns), block_node_count),
            dtype=np.float64,
        )
        leaf_start = block_leaf_capacity - 1
        for rule_position, column in enumerate(rule_columns):
            maxima[
                :,
                rule_position,
                leaf_start : leaf_start + block_count,
            ] = strengths[column].block_maxima(
                event_count=event_count,
                block_size=size,
                block_count=block_count,
            )
        for node in range(leaf_start - 1, -1, -1):
            left = node * 2 + 1
            right = left + 1
            maxima[:, :, node] = np.maximum(
                maxima[:, :, left],
                maxima[:, :, right],
            )
        left_blocks = _readonly(left_blocks)
        right_blocks = _readonly(right_blocks)
        maxima = _readonly(maxima)
        actual_bytes = int(
            block_offsets.nbytes
            + left_blocks.nbytes
            + right_blocks.nbytes
            + maxima.nbytes
        )
        if actual_bytes > budget:
            raise RuntimeError(
                "response block index exceeded its precomputed budget"
            )
        return cls(
            block_size=size,
            block_offsets=block_offsets,
            node_left_block=left_blocks,
            node_right_block=right_blocks,
            node_max_strength=maxima,
            node_argmax_source_position=_readonly(
                np.empty(0, dtype=position_dtype)
            ),
            rule_columns=rule_columns,
            enabled=True,
            fallback_reason="",
            timestamp_monotonic=True,
            index_budget_bytes=budget,
            projected_topk_tree_bytes_int32=projected_topk_i32,
            projected_topk_tree_bytes_int64=projected_topk_i64,
            projected_block_tree_bytes=projected_block,
            actual_block_tree_bytes=actual_bytes,
        )

    @property
    def block_count(self) -> int:
        return max(int(len(self.block_offsets)) - 1, 0)

    @property
    def node_count(self) -> int:
        return int(len(self.node_left_block))

    def retained_bytes(self) -> int:
        return int(
            self.block_offsets.nbytes
            + self.node_left_block.nbytes
            + self.node_right_block.nbytes
            + self.node_max_strength.nbytes
            + self.node_argmax_source_position.nbytes
        )

    def covering_nodes(
        self,
        left_block: int,
        right_block: int,
    ) -> tuple[int, ...]:
        if not self.enabled or left_block >= right_block:
            return ()
        selected: list[int] = []
        pending = [0]
        while pending:
            node = pending.pop()
            left = int(self.node_left_block[node])
            right = int(self.node_right_block[node])
            if right <= left_block or left >= right_block:
                continue
            if left_block <= left and right <= right_block:
                selected.append(node)
                continue
            child = node * 2 + 1
            if child < self.node_count:
                pending.extend((child + 1, child))
        return tuple(selected)


def upward_product_bound(*values: float) -> float:
    """Multiply non-negative bounds with directed rounding toward +infinity."""

    result = 1.0
    for value in values:
        number = float(value)
        if not math.isfinite(number) or number < 0.0:
            return math.nan
        result = math.nextafter(result * number, math.inf)
        if result >= 1.0:
            return 1.0
    return result


def upward_score_product_bound(*values: float) -> float:
    """Multiply arbitrary non-negative score bounds, clamping only at the end."""

    result = 1.0
    for value in values:
        number = float(value)
        if not math.isfinite(number) or number < 0.0:
            return math.nan
        result = math.nextafter(result * number, math.inf)
        if not math.isfinite(result):
            return 1.0
    return min(result, 1.0)


def _response_time_kernel_hybrid_exact(
    *,
    shock_ts_ns: int,
    action_ts_ns: int,
    shock_seq: int,
    action_seq: int,
    theta_wall_seconds: float,
    theta_events: float,
    p: float,
    boundary_start_ts_ns: int,
    boundary_end_ts_ns: int,
) -> float:
    """Match ``time_kernels(...).hybrid`` without per-impact Pandas objects."""

    shock_timestamp = int(shock_ts_ns)
    action_timestamp = int(action_ts_ns)
    boundary_start = int(boundary_start_ts_ns)
    boundary_end = int(boundary_end_ts_ns)
    if not (
        boundary_start <= shock_timestamp < boundary_end
        and boundary_start <= action_timestamp < boundary_end
    ):
        return 0.0
    wall_distance = (
        abs(action_timestamp - shock_timestamp) // 1_000
    ) / 1_000_000.0
    event_distance = float(
        max(abs(int(action_seq) - int(shock_seq)) - 1, 0)
    )
    wall = math.exp(
        -(
            (
                wall_distance / float(theta_wall_seconds)
            )
            ** float(p)
        )
    )
    event = math.exp(
        -(
            (
                event_distance / float(theta_events)
            )
            ** float(p)
        )
    )
    return math.sqrt(wall * event)


def _response_time_kernel_hybrid_exact_array(
    *,
    shock_timestamps_ns: np.ndarray,
    action_timestamps_ns: np.ndarray,
    shock_sequences: np.ndarray,
    action_sequences: np.ndarray,
    theta_wall_seconds: float,
    theta_events: float,
    p: float,
    boundary_start_ts_ns: int,
    boundary_end_ts_ns: int,
) -> np.ndarray:
    """Batch the exact scalar kernel without changing float operations."""

    shocks_ns = np.asarray(shock_timestamps_ns, dtype=np.int64)
    actions_ns = np.asarray(action_timestamps_ns, dtype=np.int64)
    shocks_seq = np.asarray(shock_sequences, dtype=np.int64)
    actions_seq = np.asarray(action_sequences, dtype=np.int64)
    if not (
        shocks_ns.shape
        == actions_ns.shape
        == shocks_seq.shape
        == actions_seq.shape
    ):
        raise ValueError("response kernel batch arrays have different shapes")
    result = np.zeros(shocks_ns.shape, dtype=np.float64)
    boundary_start = int(boundary_start_ts_ns)
    boundary_end = int(boundary_end_ts_ns)
    wall_scale = float(theta_wall_seconds)
    event_scale = float(theta_events)
    power = float(p)
    if power == 1.0:
        valid = (
            (shocks_ns >= boundary_start)
            & (shocks_ns < boundary_end)
            & (actions_ns >= boundary_start)
            & (actions_ns < boundary_end)
        )
        if not np.any(valid):
            return result
        wall_distance = (
            np.abs(actions_ns[valid] - shocks_ns[valid]) // 1_000
        ) / 1_000_000.0
        event_distance = np.maximum(
            np.abs(actions_seq[valid] - shocks_seq[valid]) - 1,
            0,
        ).astype(np.float64)
        wall = np.exp(-(wall_distance / wall_scale))
        event = np.exp(-(event_distance / event_scale))
        result[valid] = np.sqrt(wall * event)
        return result
    exp = math.exp
    sqrt = math.sqrt
    for position in range(len(result)):
        shock_timestamp = int(shocks_ns[position])
        action_timestamp = int(actions_ns[position])
        if not (
            boundary_start <= shock_timestamp < boundary_end
            and boundary_start <= action_timestamp < boundary_end
        ):
            continue
        wall_distance = (
            abs(action_timestamp - shock_timestamp) // 1_000
        ) / 1_000_000.0
        event_distance = float(
            max(
                abs(
                    int(actions_seq[position])
                    - int(shocks_seq[position])
                )
                - 1,
                0,
            )
        )
        wall = exp(-((wall_distance / wall_scale) ** power))
        event = exp(-((event_distance / event_scale) ** power))
        result[position] = sqrt(wall * event)
    return result


def _next_power_of_two(value: int) -> int:
    number = max(int(value), 1)
    return 1 << (number - 1).bit_length()


def _block_node_bounds(
    leaf_capacity: int,
) -> tuple[np.ndarray, np.ndarray]:
    leaves = int(leaf_capacity)
    node_count = 2 * leaves - 1
    left = np.empty(node_count, dtype=np.int32)
    right = np.empty(node_count, dtype=np.int32)
    leaf_start = leaves - 1
    for offset in range(leaves):
        node = leaf_start + offset
        left[node] = offset
        right[node] = offset + 1
    for node in range(leaf_start - 1, -1, -1):
        left_child = node * 2 + 1
        right_child = left_child + 1
        left[node] = left[left_child]
        right[node] = right[right_child]
    return left, right


def _strength_contract_safe(
    strengths: Mapping[str, StrengthColumn],
) -> bool:
    for storage in strengths.values():
        values = (
            storage.dense
            if storage.dense is not None
            else storage.sparse_values
        )
        if values is None:
            continue
        if np.any(~np.isfinite(values)) or np.any(values < 0.0) or np.any(
            values > 1.0
        ):
            return False
    return True


@dataclass(frozen=True)
class ResponseStockContext:
    code: str
    date: str
    channel_no: np.ndarray
    shock_sequences: np.ndarray
    shock_timestamps: np.ndarray
    shock_event_positions: np.ndarray
    shock_event_types: np.ndarray
    trigger_offsets: np.ndarray
    trigger_order_ids: np.ndarray
    strengths: Mapping[str, StrengthColumn]
    common_numeric: Mapping[str, np.ndarray]
    attrs: Mapping[str, object]
    source_order_proven: bool
    block_index: ResponseImpactBlockIndex
    response_lookback_seconds: float = 1.0
    evidence_start_ts_ns: int = np.iinfo(np.int64).min
    kernel_boundary_start_ts_ns: int = np.iinfo(np.int64).min
    kernel_boundary_end_ts_ns: int = np.iinfo(np.int64).max

    @property
    def event_count(self) -> int:
        return int(len(self.shock_sequences))

    def side_offset(self, side: str) -> int | None:
        if str(side) == "B":
            return 0
        if str(side) == "S":
            return self.event_count
        return None

    def before_action(
        self,
        side: str,
        *,
        action_seq: int,
        action_ts_ns: int,
        lookback_seconds: float,
        evidence_start_ts_ns: int,
    ) -> range:
        if self.side_offset(side) is None:
            return range(0)
        lookback_ns = round(float(lookback_seconds) * 1_000_000_000)
        if lookback_ns <= 0:
            raise ValueError("lookback_seconds must be positive")
        timestamps_ns = self.shock_timestamps.view(np.int64)
        lower_ts_ns = max(
            int(action_ts_ns) - lookback_ns,
            int(evidence_start_ts_ns),
        )
        left = int(
            np.searchsorted(
                timestamps_ns,
                lower_ts_ns,
                side="left",
            )
        )
        sequence_right = int(
            np.searchsorted(
                self.shock_sequences,
                int(action_seq),
                side="left",
            )
        )
        timestamp_right = int(
            np.searchsorted(
                timestamps_ns,
                int(action_ts_ns),
                side="right",
            )
        )
        right = min(sequence_right, timestamp_right)
        return range(left, right)

    def trigger_ids_at(self, event_position: int) -> np.ndarray:
        position = int(event_position)
        start = int(self.trigger_offsets[position])
        end = int(self.trigger_offsets[position + 1])
        return self.trigger_order_ids[start:end]

    def strength_at(
        self,
        column: str,
        side: str,
        event_position: int,
    ) -> float:
        offset = self.side_offset(side)
        if offset is None:
            return 0.0
        return self.strengths[str(column)].value(
            offset + int(event_position)
        )

    def retained_bytes(self) -> int:
        arrays = (
            self.channel_no,
            self.shock_sequences,
            self.shock_timestamps,
            self.shock_event_positions,
            self.shock_event_types,
            self.trigger_offsets,
            self.trigger_order_ids,
            *self.common_numeric.values(),
        )
        return int(
            sum(array.nbytes for array in arrays)
            + sum(value.retained_bytes() for value in self.strengths.values())
            + self.block_index.retained_bytes()
        )


@dataclass(frozen=True)
class PairStockContext:
    code: str
    date: str
    lifecycle: IntColumnarLookup
    order_prestate: IntColumnarLookup
    cancel_prestate: CancelColumnarLookup
    response: ResponseStockContext

    def retained_bytes(self) -> int:
        return int(
            self.lifecycle.retained_bytes()
            + self.order_prestate.retained_bytes()
            + self.cancel_prestate.retained_bytes()
            + self.response.retained_bytes()
        )


def build_pair_stock_context(
    artifacts: "SharedArtifacts",
    *,
    response_block_size: int = DEFAULT_RESPONSE_BLOCK_SIZE,
    response_index_budget_bytes: int = (
        DEFAULT_RESPONSE_INDEX_BUDGET_BYTES
    ),
) -> PairStockContext:
    """Build exactly one immutable lookup/response context for a stock-day."""

    response_lookback_seconds = float(
        getattr(artifacts, "response_lookback_seconds", 1.0)
    )
    if not math.isfinite(response_lookback_seconds) or (
        response_lookback_seconds <= 0
    ):
        raise ValueError("response_lookback_seconds must be positive")
    evidence_start_ts_ns = int(
        pd.Timestamp.combine(
            pd.Timestamp(str(artifacts.date)).date(),
            artifacts.factor_window_spec.evidence_start,
        ).value
    )
    kernel_boundary_start_ts_ns = int(
        pd.Timestamp.combine(
            pd.Timestamp(str(artifacts.date)).date(),
            EVIDENCE_START,
        ).value
    )
    kernel_boundary_end_ts_ns = int(
        pd.Timestamp.combine(
            pd.Timestamp(str(artifacts.date)).date(),
            EVIDENCE_END,
        ).value
    )
    lifecycle = IntColumnarLookup.from_frame(
        artifacts.lifecycle,
        key_column="order_id",
    )
    order_prestate = IntColumnarLookup.from_frame(
        artifacts.order_prestate,
        key_column=None,
    )
    cancel_prestate = CancelColumnarLookup.from_event_prestate(
        artifacts.event_prestate
    )
    response = _build_response_stock_context(
        artifacts.market_impacts,
        code=str(artifacts.code),
        date=str(artifacts.date),
        block_size=response_block_size,
        index_budget_bytes=response_index_budget_bytes,
        response_lookback_seconds=response_lookback_seconds,
        evidence_start_ts_ns=evidence_start_ts_ns,
        kernel_boundary_start_ts_ns=kernel_boundary_start_ts_ns,
        kernel_boundary_end_ts_ns=kernel_boundary_end_ts_ns,
    )
    return PairStockContext(
        code=str(artifacts.code),
        date=str(artifacts.date),
        lifecycle=lifecycle,
        order_prestate=order_prestate,
        cancel_prestate=cancel_prestate,
        response=response,
    )


def _build_response_stock_context(
    frame: pd.DataFrame,
    *,
    code: str,
    date: str,
    block_size: int,
    index_budget_bytes: int,
    response_lookback_seconds: float,
    evidence_start_ts_ns: int,
    kernel_boundary_start_ts_ns: int,
    kernel_boundary_end_ts_ns: int,
) -> ResponseStockContext:
    if frame.empty:
        empty_timestamps = _readonly(
            np.empty(0, dtype="datetime64[ns]")
        )
        empty_strengths = MappingProxyType(
            {
                column: StrengthColumn.from_values(
                    np.empty(0, dtype=np.float64)
                )
                for column in MARKET_IMPACT_STRENGTH_COLUMNS
            }
        )
        return ResponseStockContext(
            code=code,
            date=date,
            channel_no=_readonly(np.empty(0, dtype=np.int64)),
            shock_sequences=_readonly(np.empty(0, dtype=np.int64)),
            shock_timestamps=empty_timestamps,
            shock_event_positions=_readonly(np.empty(0, dtype=np.int64)),
            shock_event_types=_readonly(np.empty(0, dtype="<U1")),
            trigger_offsets=_readonly(np.zeros(1, dtype=np.int64)),
            trigger_order_ids=_readonly(np.empty(0, dtype=np.int64)),
            strengths=empty_strengths,
            common_numeric=MappingProxyType(
                {
                    column: _readonly(np.empty(0, dtype=np.float64))
                    for column in _IMPACT_COMMON_NUMERIC_COLUMNS
                }
            ),
            attrs=MappingProxyType(dict(frame.attrs)),
            source_order_proven=True,
            block_index=ResponseImpactBlockIndex.build(
                shock_timestamps=empty_timestamps,
                strengths=empty_strengths,
                block_size=block_size,
                index_budget_bytes=index_budget_bytes,
            ),
            response_lookback_seconds=response_lookback_seconds,
            evidence_start_ts_ns=evidence_start_ts_ns,
            kernel_boundary_start_ts_ns=kernel_boundary_start_ts_ns,
            kernel_boundary_end_ts_ns=kernel_boundary_end_ts_ns,
        )
    missing = sorted(set(MARKET_IMPACT_COLUMNS).difference(frame.columns))
    if missing:
        raise KeyError(f"market impacts missing response context columns: {missing}")
    if len(frame) % 2:
        raise ValueError("market impacts must contain paired B/S rows")
    sides = frame["response_side"].astype(str).to_numpy()
    expected_sides = np.tile(np.asarray(["B", "S"]), len(frame) // 2)
    if not np.array_equal(sides, expected_sides):
        raise ValueError("market impact source order must be B,S interleaved")
    buy = frame.iloc[0::2].reset_index(drop=True)
    sell = frame.iloc[1::2].reset_index(drop=True)
    for column in (
        "channel_no",
        "shock_seq",
        "shock_ts",
        "shock_event_pos",
        "shock_etype",
        "trigger_order_ids",
        *_IMPACT_COMMON_NUMERIC_COLUMNS,
    ):
        left = buy[column].tolist()
        right = sell[column].tolist()
        if left != right:
            raise ValueError(
                f"market impact B/S metadata differs for column {column}"
            )
    sequences = _readonly(
        pd.to_numeric(buy["shock_seq"], errors="raise").to_numpy(
            dtype=np.int64
        )
    )
    if len(sequences) > 1 and np.any(sequences[1:] <= sequences[:-1]):
        raise ValueError(
            "market impact source sequences must already be strictly ordered"
        )
    trigger_offsets = np.zeros(len(buy) + 1, dtype=np.int64)
    flattened_triggers: list[int] = []
    for position, value in enumerate(buy["trigger_order_ids"]):
        if isinstance(value, (tuple, list, set, frozenset, np.ndarray)):
            values = tuple(int(item) for item in value)
        elif value is None or pd.isna(value):
            values = ()
        else:
            values = (int(value),)
        flattened_triggers.extend(values)
        trigger_offsets[position + 1] = len(flattened_triggers)
    strengths = {}
    for column in MARKET_IMPACT_STRENGTH_COLUMNS:
        values = frame[column].to_numpy(dtype=np.float64).reshape(-1, 2).T
        strengths[column] = StrengthColumn.from_values(values.reshape(-1))
    shock_timestamps = _readonly(
        pd.to_datetime(buy["shock_ts"], errors="raise").to_numpy(
            dtype="datetime64[ns]"
        )
    )
    timestamps_ns = shock_timestamps.view(np.int64)
    if np.any(timestamps_ns == pd.NaT.value):
        raise ValueError("market impact shock timestamps must be finite")
    if len(timestamps_ns) > 1 and np.any(
        timestamps_ns[1:] < timestamps_ns[:-1]
    ):
        raise ValueError(
            "market impact shock timestamps must already be ordered"
        )
    strength_mapping = MappingProxyType(strengths)
    block_index = ResponseImpactBlockIndex.build(
        shock_timestamps=shock_timestamps,
        strengths=strength_mapping,
        block_size=block_size,
        index_budget_bytes=index_budget_bytes,
    )
    return ResponseStockContext(
        code=code,
        date=date,
        channel_no=_readonly(
            pd.to_numeric(buy["channel_no"], errors="raise").to_numpy(
                dtype=np.int64
            )
        ),
        shock_sequences=sequences,
        shock_timestamps=shock_timestamps,
        shock_event_positions=_readonly(
            pd.to_numeric(
                buy["shock_event_pos"], errors="raise"
            ).to_numpy(dtype=np.int64)
        ),
        shock_event_types=_readonly(
            buy["shock_etype"].astype(str).to_numpy(dtype=str)
        ),
        trigger_offsets=_readonly(trigger_offsets),
        trigger_order_ids=_readonly(
            np.asarray(flattened_triggers, dtype=np.int64)
        ),
        strengths=strength_mapping,
        common_numeric=MappingProxyType(
            {
                column: _readonly(
                    pd.to_numeric(
                        buy[column], errors="raise"
                    ).to_numpy(dtype=np.float64)
                )
                for column in _IMPACT_COMMON_NUMERIC_COLUMNS
            }
        ),
        attrs=MappingProxyType(dict(frame.attrs)),
        source_order_proven=True,
        block_index=block_index,
        response_lookback_seconds=response_lookback_seconds,
        evidence_start_ts_ns=evidence_start_ts_ns,
        kernel_boundary_start_ts_ns=kernel_boundary_start_ts_ns,
        kernel_boundary_end_ts_ns=kernel_boundary_end_ts_ns,
    )


class ResponseBatchEvaluator:
    """Fused exact impact scan with bounded best state across stream batches."""

    def __init__(
        self,
        *,
        context: PairStockContext,
        plan: ResponseReductionPlan,
        execution_mode: str = "legacy",
        enable_edge_pruning: bool = True,
        enable_adaptive_prelookup: bool = False,
        adaptive_prelookup_min_edges: int = 128,
        adaptive_pilot_edges_per_anchor: int = 4,
    ) -> None:
        mode = str(execution_mode).strip().lower()
        if mode not in RESPONSE_EXECUTION_MODES:
            raise ValueError(
                "response execution mode must be one of: "
                + ", ".join(sorted(RESPONSE_EXECUTION_MODES))
            )
        self.context = context
        self.plan = plan
        self.execution_mode = mode
        self.enable_edge_pruning = bool(enable_edge_pruning)
        self.enable_adaptive_prelookup = bool(
            enable_adaptive_prelookup
        )
        self.adaptive_prelookup_min_edges = max(
            int(adaptive_prelookup_min_edges), 1
        )
        self.adaptive_pilot_edges_per_anchor = max(
            int(adaptive_pilot_edges_per_anchor), 1
        )
        self.compute_groups = tuple(
            group
            for group in plan.compute_groups
            if group.evaluator == RESPONSE_EVALUATOR_IMPACT
        )
        self._group_positions = {
            group: position
            for position, group in enumerate(self.compute_groups)
        }
        kinds = sorted(
            {
                rule.response_kind
                for group in self.compute_groups
                for rule in group.rule_specs
            }
            | {"no_shock", "unavailable_action"}
        )
        self.source_labels = tuple(kinds)
        self._source_codes = {
            label: position
            for position, label in enumerate(self.source_labels)
        }
        self._local_best = ResponseLocalBestState.allocate(
            compute_group_count=len(self.compute_groups),
            cancel_anchor_count=len(context.cancel_prestate),
        )
        self._last_candidate_state: ResponseCandidateState | None = None
        index = context.response.block_index
        self._index_rule_positions = {
            column: position
            for position, column in enumerate(index.rule_columns)
        }
        (
            self._time_weighted_node_maxima,
            self._time_weighted_node_argmax,
            self._time_weighted_event_values,
            self._time_weighted_origins,
        ) = self._build_time_weighted_node_bounds()
        self._time_weighted_block_sparse_argmax = (
            self._build_time_weighted_block_sparse_argmax()
        )
        self._trigger_event_positions_by_order = (
            self._build_trigger_event_positions_by_order()
        )
        self._telemetry: dict[str, object] = {
            "response_execution_mode": mode,
            "response_adaptive_prelookup_enabled": (
                self.enable_adaptive_prelookup
            ),
            "response_adaptive_prelookup_min_edges": (
                self.adaptive_prelookup_min_edges
            ),
            "response_adaptive_pilot_edges_per_anchor": (
                self.adaptive_pilot_edges_per_anchor
            ),
            "response_code": context.code,
            "response_date": context.date,
            "response_current_output": "",
            "response_current_edge": "",
            "response_edges_seen": 0,
            "response_edges_unavailable": 0,
            "response_edges_zero_action_skipped": 0,
            "response_edge_output_upper_bound_pruned": 0,
            "response_queries_avoided": 0,
            "response_query_count": 0,
            "response_lookback_seconds": (
                context.response.response_lookback_seconds
            ),
            "response_selected_impact_rows": 0,
            "response_selected_impact_rows_max": 0,
            "response_outside_lookback_rejected_count": 0,
            "response_window_lower_bound_hits": 0,
            "response_fused_scan_seconds": 0.0,
            "response_block_query_seconds": 0.0,
            "response_block_nodes_pushed": 0,
            "response_block_nodes_pruned": 0,
            "response_block_leaf_scans": 0,
            "response_block_impacts_scanned": 0,
            "response_block_fused_fallbacks": 0,
            "response_block_fused_fallback_seconds": 0.0,
            "response_block_fallback_reasons": {},
            "response_exclusion_rejects": 0,
            "response_block_index_enabled": index.enabled,
            "response_block_index_fallback_reason": (
                index.fallback_reason
            ),
            "response_block_size": index.block_size,
            "response_block_count": index.block_count,
            "response_block_index_budget_bytes": (
                index.index_budget_bytes
            ),
            "response_block_index_projected_bytes": (
                index.projected_block_tree_bytes
            ),
            "response_block_index_actual_bytes": (
                index.actual_block_tree_bytes
            ),
            "response_topk_tree_projected_bytes_int32": (
                index.projected_topk_tree_bytes_int32
            ),
            "response_topk_tree_projected_bytes_int64": (
                index.projected_topk_tree_bytes_int64
            ),
            "response_time_weighted_bound_kernel_count": len(
                self._time_weighted_node_maxima
            ),
            "response_time_weighted_bound_bytes": int(
                sum(
                    values.nbytes
                    for values in self._time_weighted_node_maxima.values()
                )
                + sum(
                    values.nbytes
                    for values in self._time_weighted_node_argmax.values()
                )
                + sum(
                    values.nbytes
                    for values in self._time_weighted_event_values.values()
                )
            ),
            "response_time_weighted_argmax_leaf_scans": 0,
            "response_time_weighted_argmax_fallbacks": 0,
            "response_time_weighted_range_queries": 0,
            "response_time_weighted_range_fallbacks": 0,
            "response_time_weighted_range_positions": 0,
            "response_time_weighted_range_exclusion_retries": 0,
            "response_time_weighted_batch_queries": 0,
            "response_time_weighted_batch_edges": 0,
            "response_time_weighted_unique_ranges": 0,
            "response_time_weighted_range_dedup_saved": 0,
            "response_time_weighted_action_runs": 0,
            "response_time_weighted_action_dedup_saved": 0,
            "response_time_weighted_prelookup_edges_pruned": 0,
            "response_adaptive_pilot_batches": 0,
            "response_adaptive_pilot_edges": 0,
            "response_adaptive_final_edges": 0,
            "response_adaptive_edges_pruned": 0,
            "response_adaptive_pilot_seconds": 0.0,
            "response_adaptive_ordered_pilot_batches": 0,
            "response_adaptive_sort_fallback_batches": 0,
            "response_adaptive_tight_bound_batches": 0,
            "response_adaptive_tight_bound_edges": 0,
            "response_adaptive_tight_bound_final_edges": 0,
            "response_adaptive_tight_bound_seconds": 0.0,
            "response_time_weighted_batch_fallbacks": 0,
            "response_time_weighted_batch_fallback_reasons": {},
            "response_time_weighted_batch_seconds": 0.0,
            "response_batch_action_profile_seconds": 0.0,
            "response_batch_consistency_seconds": 0.0,
            "response_batch_reduce_seconds": 0.0,
            "response_prior_ordered_batches": 0,
            "response_prior_sort_fallbacks": 0,
            "response_time_weighted_batch_sparse_bytes": int(
                sum(
                    levels.nbytes
                    for levels in (
                        self._time_weighted_block_sparse_argmax.values()
                    )
                )
            ),
            "response_strength_nonzero_count_by_rule": {
                column: int(
                    (
                        storage.logical_length
                        if storage.dense is not None
                        else len(storage.sparse_values)
                    )
                )
                for column, storage in context.response.strengths.items()
            },
            "response_strength_density_by_rule": {
                column: (
                    0.0
                    if storage.logical_length == 0
                    else float(
                        (
                            np.count_nonzero(storage.dense)
                            if storage.dense is not None
                            else len(storage.sparse_values)
                        )
                        / storage.logical_length
                    )
                )
                for column, storage in context.response.strengths.items()
            },
            "response_strength_representation_by_rule": {
                column: storage.mode
                for column, storage in context.response.strengths.items()
            },
            "response_trigger_csr_bytes": int(
                context.response.trigger_offsets.nbytes
                + context.response.trigger_order_ids.nbytes
            ),
            "response_dense_strength_bytes": int(
                sum(
                    0 if storage.dense is None else storage.dense.nbytes
                    for storage in context.response.strengths.values()
                )
            ),
            "response_sparse_strength_bytes": int(
                sum(
                    (
                        0
                        if storage.sparse_positions is None
                        else storage.sparse_positions.nbytes
                    )
                    + (
                        0
                        if storage.sparse_values is None
                        else storage.sparse_values.nbytes
                    )
                    for storage in context.response.strengths.values()
                )
            ),
        }

    def _build_time_weighted_node_bounds(
        self,
    ) -> tuple[
        dict[ResponseKernelSignature, np.ndarray],
        dict[ResponseKernelSignature, np.ndarray],
        dict[ResponseKernelSignature, np.ndarray],
        dict[ResponseKernelSignature, tuple[int, int]],
    ]:
        """Build tight block bounds and exact aligned-time leaf winners."""

        response = self.context.response
        index = response.block_index
        if not index.enabled or response.event_count == 0:
            return {}, {}, {}, {}
        kernels = tuple(
            dict.fromkeys(
                group.kernel_signature
                for group in self.compute_groups
                if group.kernel_signature.p == 1.0
            )
        )
        if not kernels:
            return {}, {}, {}, {}
        timestamps_ns = response.shock_timestamps.view(np.int64)
        timestamps_us = (
            timestamps_ns // 1_000
        )
        timestamps_microsecond_aligned = bool(
            np.all(timestamps_ns % 1_000 == 0)
        )
        sequences = response.shock_sequences
        origin_us = int(timestamps_us[0])
        origin_seq = int(sequences[0])
        block_count = index.block_count
        leaf_capacity = (index.node_count + 1) // 2
        leaf_start = leaf_capacity - 1
        block_starts = index.block_offsets[:-1].astype(
            np.int64, copy=False
        )
        maxima_by_kernel: dict[
            ResponseKernelSignature, np.ndarray
        ] = {}
        argmax_by_kernel: dict[
            ResponseKernelSignature, np.ndarray
        ] = {}
        events_by_kernel: dict[
            ResponseKernelSignature, np.ndarray
        ] = {}
        origins: dict[ResponseKernelSignature, tuple[int, int]] = {}
        for kernel in kernels:
            shock_exponent = 0.5 * (
                (
                    (timestamps_us - origin_us).astype(np.float64)
                    * 1e-6
                    / kernel.theta_wall_seconds
                )
                + (
                    (sequences - origin_seq).astype(np.float64)
                    / kernel.theta_events
                )
            )
            shock_weight = np.exp(shock_exponent)
            if np.any(~np.isfinite(shock_weight)):
                continue
            maxima = np.zeros_like(index.node_max_strength)
            argmax = np.full(
                maxima.shape,
                -1,
                dtype=(
                    np.int32
                    if response.event_count <= np.iinfo(np.int32).max
                    else np.int64
                ),
            )
            weighted_events = np.zeros(
                (
                    2,
                    len(index.rule_columns),
                    response.event_count,
                ),
                dtype=np.float64,
            )
            for rule_position, column in enumerate(index.rule_columns):
                dense = response.strengths[column].to_dense()
                for side_position in (0, 1):
                    start = side_position * response.event_count
                    weighted = (
                        dense[
                            start : start + response.event_count
                        ]
                        * shock_weight
                    )
                    weighted_events[
                        side_position,
                        rule_position,
                    ] = weighted
                    block_maxima = np.maximum.reduceat(
                        weighted, block_starts
                    )
                    maxima[
                        side_position,
                        rule_position,
                        leaf_start : leaf_start + block_count,
                    ] = block_maxima
                    if timestamps_microsecond_aligned:
                        padded = np.full(
                            block_count * index.block_size,
                            -math.inf,
                            dtype=np.float64,
                        )
                        padded[: response.event_count] = weighted
                        block_values = padded.reshape(
                            block_count,
                            index.block_size,
                        )
                        # Reverse each block before argmax so an exact tie
                        # selects the latest strictly increasing shock seq.
                        local = (
                            index.block_size
                            - 1
                            - np.argmax(
                                block_values[:, ::-1],
                                axis=1,
                            )
                        )
                        valid = block_maxima > 0.0
                        leaf_positions = argmax[
                            side_position,
                            rule_position,
                            leaf_start : leaf_start + block_count,
                        ]
                        leaf_positions[valid] = (
                            block_starts[valid] + local[valid]
                        )
            for node in range(leaf_start - 1, -1, -1):
                left = node * 2 + 1
                right = left + 1
                left_values = maxima[:, :, left]
                right_values = maxima[:, :, right]
                choose_right = right_values >= left_values
                maxima[:, :, node] = np.where(
                    choose_right,
                    right_values,
                    left_values,
                )
                if timestamps_microsecond_aligned:
                    argmax[:, :, node] = np.where(
                        choose_right,
                        argmax[:, :, right],
                        argmax[:, :, left],
                    )
            maxima = np.nextafter(maxima, math.inf)
            maxima.setflags(write=False)
            argmax.setflags(write=False)
            weighted_events.setflags(write=False)
            maxima_by_kernel[kernel] = maxima
            if timestamps_microsecond_aligned:
                argmax_by_kernel[kernel] = argmax
                events_by_kernel[kernel] = weighted_events
            origins[kernel] = (origin_us, origin_seq)
        return (
            maxima_by_kernel,
            argmax_by_kernel,
            events_by_kernel,
            origins,
        )

    def _build_time_weighted_block_sparse_argmax(
        self,
    ) -> dict[ResponseKernelSignature, np.ndarray]:
        """Build compact block RMQ tables for vectorized exact range winners."""

        response = self.context.response
        index = response.block_index
        if not index.enabled or index.block_count == 0:
            return {}
        leaf_capacity = (index.node_count + 1) // 2
        leaf_start = leaf_capacity - 1
        result: dict[ResponseKernelSignature, np.ndarray] = {}
        for kernel, tree_argmax in self._time_weighted_node_argmax.items():
            weighted = self._time_weighted_event_values.get(kernel)
            if weighted is None:
                continue
            first_level = np.asarray(
                tree_argmax[
                    :,
                    :,
                    leaf_start : leaf_start + index.block_count,
                ]
            ).copy()
            level_count = int(math.floor(math.log2(index.block_count))) + 1
            levels = np.full(
                (
                    level_count,
                    first_level.shape[0],
                    first_level.shape[1],
                    index.block_count,
                ),
                -1,
                dtype=tree_argmax.dtype,
            )
            levels[0, :, :, : index.block_count] = first_level
            width = 1
            power = 1
            while width * 2 <= index.block_count:
                previous = levels[power - 1]
                output_width = index.block_count - (width * 2 - 1)
                left = previous[:, :, :output_width]
                right = previous[:, :, width : width + output_width]
                left_safe = np.maximum(left, 0)
                right_safe = np.maximum(right, 0)
                left_values = np.take_along_axis(
                    weighted, left_safe, axis=2
                )
                right_values = np.take_along_axis(
                    weighted, right_safe, axis=2
                )
                left_values = np.where(
                    left >= 0, left_values, -math.inf
                )
                right_values = np.where(
                    right >= 0, right_values, -math.inf
                )
                choose_right = (right_values > left_values) | (
                    (right_values == left_values) & (right > left)
                )
                level = np.where(choose_right, right, left).astype(
                    tree_argmax.dtype, copy=False
                )
                levels[power, :, :, :output_width] = level
                width *= 2
                power += 1
            levels.setflags(write=False)
            result[kernel] = levels
        return result

    def _build_trigger_event_positions_by_order(
        self,
    ) -> dict[int, set[int]]:
        """Index exact trigger exclusions without per-query CSR slicing."""

        response = self.context.response
        result: dict[int, set[int]] = {}
        for position in range(response.event_count):
            start = int(response.trigger_offsets[position])
            end = int(response.trigger_offsets[position + 1])
            for order_id in response.trigger_order_ids[start:end]:
                result.setdefault(int(order_id), set()).add(position)
        return result

    def _time_weighted_batch_rule_range_winners_no_exclusion(
        self,
        *,
        kernel: ResponseKernelSignature,
        rule_position: int,
        left: np.ndarray,
        right: np.ndarray,
        side_positions: np.ndarray,
        unique_positions: np.ndarray | None = None,
        unique_inverse: np.ndarray | None = None,
    ) -> np.ndarray | None:
        """Return exact p=1 rule winners without trigger-ID exclusions."""

        levels = self._time_weighted_block_sparse_argmax.get(kernel)
        weighted_all = self._time_weighted_event_values.get(kernel)
        if levels is None or weighted_all is None:
            return None
        index = self.context.response.block_index
        expand: np.ndarray | None = None
        if unique_positions is not None or unique_inverse is not None:
            if unique_positions is None or unique_inverse is None:
                raise ValueError(
                    "response shared range compression is incomplete"
                )
            selected = np.asarray(unique_positions, dtype=np.int64)
            expand = np.asarray(unique_inverse, dtype=np.int64)
            left = left[selected]
            right = right[selected]
            side_positions = side_positions[selected]
        elif len(left) > 1:
            event_base = int(self.context.response.event_count) + 1
            query_identity = (
                (
                    left.astype(np.int64, copy=False) * event_base
                    + right.astype(np.int64, copy=False)
                )
                * 2
                + side_positions.astype(np.int64, copy=False)
            )
            _, unique_positions, inverse = np.unique(
                query_identity,
                return_index=True,
                return_inverse=True,
            )
            if len(unique_positions) < len(left):
                left = left[unique_positions]
                right = right[unique_positions]
                side_positions = side_positions[unique_positions]
                expand = inverse
        if _time_weighted_range_winners_numba is not None:
            winner = _time_weighted_range_winners_numba(
                weighted_all,
                levels,
                np.asarray(left, dtype=np.int64),
                np.asarray(right, dtype=np.int64),
                np.asarray(side_positions, dtype=np.int8),
                int(rule_position),
                int(index.block_size),
                int(self.context.response.event_count),
            )
            return winner if expand is None else winner[expand]
        size = int(index.block_size)
        winner = np.full(len(left), -1, dtype=np.int64)
        for side_position in (0, 1):
            edge_positions = np.flatnonzero(
                (side_positions == side_position) & (right > left)
            )
            if not len(edge_positions):
                continue
            query_left = left[edge_positions]
            query_right = right[edge_positions]
            full_left = (query_left + size - 1) // size
            full_right = query_right // size
            full_length = full_right - full_left
            full_power = np.full(
                len(full_length),
                -1,
                dtype=np.int64,
            )
            has_full_blocks = full_length > 0
            full_power[has_full_blocks] = np.floor(
                np.log2(full_length[has_full_blocks])
            ).astype(np.int64)
            block_winner = np.full(
                len(edge_positions), -1, dtype=np.int64
            )
            for power in np.unique(full_power[has_full_blocks]):
                mask = full_power == power
                query_positions = np.flatnonzero(mask)
                width = 1 << int(power)
                level = levels[
                    int(power), side_position, int(rule_position)
                ]
                left_positions = level[
                    full_left[query_positions]
                ].astype(np.int64, copy=False)
                right_positions = level[
                    full_right[query_positions] - width
                ].astype(np.int64, copy=False)
                left_safe = np.maximum(left_positions, 0)
                right_safe = np.maximum(right_positions, 0)
                weighted = weighted_all[
                    side_position, int(rule_position)
                ]
                left_values = weighted[left_safe]
                right_values = weighted[right_safe]
                left_values = np.where(
                    left_positions >= 0, left_values, -math.inf
                )
                right_values = np.where(
                    right_positions >= 0,
                    right_values,
                    -math.inf,
                )
                choose_right = (right_values > left_values) | (
                    (right_values == left_values)
                    & (right_positions > left_positions)
                )
                block_winner[query_positions] = np.where(
                    choose_right, right_positions, left_positions
                )

            offsets = np.arange(size, dtype=np.int64)
            first_end = np.minimum(
                query_right,
                ((query_left + size - 1) // size) * size,
            )
            first_positions = query_left[:, None] + offsets[None, :]
            first_valid = first_positions < first_end[:, None]
            right_start = np.maximum(
                first_end,
                (query_right // size) * size,
            )
            second_positions = right_start[:, None] + offsets[None, :]
            second_valid = second_positions < query_right[:, None]
            boundary_positions = np.concatenate(
                (first_positions, second_positions), axis=1
            )
            boundary_valid = np.concatenate(
                (first_valid, second_valid), axis=1
            )
            safe_positions = np.minimum(
                boundary_positions,
                max(self.context.response.event_count - 1, 0),
            )
            boundary_values = weighted_all[
                side_position,
                int(rule_position),
                safe_positions,
            ]
            boundary_values = np.where(
                boundary_valid, boundary_values, -math.inf
            )
            boundary_max = np.max(boundary_values, axis=1)
            boundary_winner = np.max(
                np.where(
                    boundary_values == boundary_max[:, None],
                    boundary_positions,
                    -1,
                ),
                axis=1,
            )
            boundary_winner = np.where(
                boundary_max > 0.0, boundary_winner, -1
            )

            weighted = weighted_all[
                side_position, int(rule_position)
            ]
            block_safe = np.maximum(block_winner, 0)
            boundary_safe = np.maximum(boundary_winner, 0)
            block_values = np.where(
                block_winner >= 0,
                weighted[block_safe],
                -math.inf,
            )
            boundary_values = np.where(
                boundary_winner >= 0,
                weighted[boundary_safe],
                -math.inf,
            )
            choose_boundary = (boundary_values > block_values) | (
                (boundary_values == block_values)
                & (boundary_winner > block_winner)
            )
            selected = np.where(
                choose_boundary, boundary_winner, block_winner
            )
            winner[edge_positions] = selected

        return winner if expand is None else winner[expand]

    def _time_weighted_batch_rule_winner_positions(
        self,
        *,
        kernel: ResponseKernelSignature,
        rule_position: int,
        left: np.ndarray,
        right: np.ndarray,
        side_positions: np.ndarray,
        cancel_ids: np.ndarray,
        replacement_ids: np.ndarray,
        unique_positions: np.ndarray | None = None,
        unique_inverse: np.ndarray | None = None,
    ) -> np.ndarray | None:
        """Return exact p=1 winners with batched first exclusion retries."""

        winner = (
            self._time_weighted_batch_rule_range_winners_no_exclusion(
                kernel=kernel,
                rule_position=rule_position,
                left=left,
                right=right,
                side_positions=side_positions,
                unique_positions=unique_positions,
                unique_inverse=unique_inverse,
            )
        )
        if winner is None:
            return None

        rejected = np.flatnonzero(
            self._batch_trigger_excluded(
                selected_positions=winner,
                cancel_ids=cancel_ids,
                replacement_ids=replacement_ids,
            )
        )
        if not len(rejected):
            return winner
        self._telemetry["response_exclusion_rejects"] = int(
            self._telemetry["response_exclusion_rejects"]
        ) + len(rejected)

        if _time_weighted_excluding_winners_numba is not None:
            response = self.context.response
            winner[rejected] = _time_weighted_excluding_winners_numba(
                self._time_weighted_event_values[kernel],
                np.asarray(left[rejected], dtype=np.int64),
                np.asarray(right[rejected], dtype=np.int64),
                np.asarray(side_positions[rejected], dtype=np.int8),
                np.asarray(cancel_ids[rejected], dtype=np.int64),
                np.asarray(replacement_ids[rejected], dtype=np.int64),
                np.asarray(response.trigger_offsets, dtype=np.int64),
                np.asarray(response.trigger_order_ids, dtype=np.int64),
                int(rule_position),
            )
            self._telemetry[
                "response_time_weighted_range_exclusion_retries"
            ] = int(
                self._telemetry[
                    "response_time_weighted_range_exclusion_retries"
                ]
            ) + len(rejected)
            return winner

        rejected_winners = winner[rejected]
        split_left = np.concatenate(
            (left[rejected], rejected_winners + 1)
        )
        split_right = np.concatenate(
            (rejected_winners, right[rejected])
        )
        split_sides = np.concatenate(
            (side_positions[rejected], side_positions[rejected])
        )
        split_winners = (
            self._time_weighted_batch_rule_range_winners_no_exclusion(
                kernel=kernel,
                rule_position=rule_position,
                left=split_left,
                right=split_right,
                side_positions=split_sides,
            )
        )
        if split_winners is None:
            return None
        count = len(rejected)
        left_winners = split_winners[:count]
        right_winners = split_winners[count:]
        weighted = self._time_weighted_event_values[kernel]
        replacement_winners = np.full(count, -1, dtype=np.int64)
        for side_position in (0, 1):
            mask = side_positions[rejected] == side_position
            if not np.any(mask):
                continue
            left_positions = left_winners[mask]
            right_positions = right_winners[mask]
            left_safe = np.maximum(left_positions, 0)
            right_safe = np.maximum(right_positions, 0)
            left_values = np.where(
                left_positions >= 0,
                weighted[
                    side_position, rule_position, left_safe
                ],
                -math.inf,
            )
            right_values = np.where(
                right_positions >= 0,
                weighted[
                    side_position, rule_position, right_safe
                ],
                -math.inf,
            )
            choose_right = (right_values > left_values) | (
                (right_values == left_values)
                & (right_positions > left_positions)
            )
            replacement_winners[mask] = np.where(
                choose_right, right_positions, left_positions
            )
        winner[rejected] = replacement_winners
        self._telemetry[
            "response_time_weighted_range_exclusion_retries"
        ] = int(
            self._telemetry[
                "response_time_weighted_range_exclusion_retries"
            ]
        ) + len(rejected)

        retry_excluded = self._batch_trigger_excluded(
            selected_positions=winner[rejected],
            cancel_ids=cancel_ids[rejected],
            replacement_ids=replacement_ids[rejected],
        )
        for edge_position in rejected[retry_excluded]:
            selected = int(winner[edge_position])
            if selected < 0:
                continue
            replacement = self._time_weighted_rule_winner_excluding(
                kernel=kernel,
                side_position=int(side_positions[edge_position]),
                rule_position=int(rule_position),
                left=int(left[edge_position]),
                right=int(right[edge_position]),
                excluded_position=int(
                    rejected_winners[
                        np.searchsorted(rejected, edge_position)
                    ]
                ),
                cancel_id=int(cancel_ids[edge_position]),
                replacement_id=int(replacement_ids[edge_position]),
            )
            if replacement is None:
                cancel_positions = (
                    self._trigger_event_positions_by_order.get(
                        int(cancel_ids[edge_position]), set()
                    )
                )
                replacement_positions = (
                    self._trigger_event_positions_by_order.get(
                        int(replacement_ids[edge_position]), set()
                    )
                )
                positions = np.arange(
                    int(left[edge_position]),
                    int(right[edge_position]),
                    dtype=np.int64,
                )
                if len(positions):
                    allowed = np.fromiter(
                        (
                            int(position) not in cancel_positions
                            and int(position)
                            not in replacement_positions
                            for position in positions
                        ),
                        dtype=bool,
                        count=len(positions),
                    )
                    positions = positions[allowed]
                if not len(positions):
                    replacement = -1
                else:
                    values = self._time_weighted_event_values[
                        kernel
                    ][
                        int(side_positions[edge_position]),
                        int(rule_position),
                        positions,
                    ]
                    maximum = float(np.max(values))
                    replacement = (
                        -1
                        if maximum <= 0.0
                        else int(
                            np.max(positions[values == maximum])
                        )
                    )
                self._telemetry[
                    "response_time_weighted_range_fallbacks"
                ] = int(
                    self._telemetry[
                        "response_time_weighted_range_fallbacks"
                    ]
                ) + 1
            winner[edge_position] = replacement
        return winner

    def _batch_trigger_excluded(
        self,
        *,
        selected_positions: np.ndarray,
        cancel_ids: np.ndarray,
        replacement_ids: np.ndarray,
    ) -> np.ndarray:
        """Test exact trigger exclusions without one Python call per edge."""

        selected = np.asarray(selected_positions, dtype=np.int64)
        cancel = np.asarray(cancel_ids, dtype=np.int64)
        replacement = np.asarray(replacement_ids, dtype=np.int64)
        if not (
            selected.shape == cancel.shape == replacement.shape
        ):
            raise ValueError(
                "response trigger exclusion arrays have different shapes"
            )
        excluded = np.zeros(selected.shape, dtype=bool)
        available = selected >= 0
        if not np.any(available):
            return excluded
        response = self.context.response
        edge_positions = np.flatnonzero(available)
        selected_available = selected[available]
        starts = response.trigger_offsets[selected_available]
        counts = (
            response.trigger_offsets[selected_available + 1] - starts
        )
        if not len(counts):
            return excluded
        for offset in range(int(np.max(counts, initial=0))):
            active = counts > offset
            if not np.any(active):
                break
            active_edges = edge_positions[active]
            triggers = response.trigger_order_ids[
                starts[active] + offset
            ]
            excluded[active_edges] |= (
                (triggers == cancel[active_edges])
                | (triggers == replacement[active_edges])
            )
        return excluded

    def _time_weighted_batch_lookup(
        self,
        *,
        action_sequences: np.ndarray,
        action_timestamps_ns: np.ndarray,
        sides: np.ndarray,
        cancel_ids: np.ndarray,
        replacement_ids: np.ndarray,
        group_positions: tuple[int, ...],
        edge_mask: np.ndarray | None = None,
    ) -> tuple[
        np.ndarray,
        np.ndarray,
        dict[
            tuple[ResponseKernelSignature, int],
            tuple[np.ndarray, np.ndarray, np.ndarray],
        ],
    ] | None:
        """Vectorize exact window RMQ and time kernels across one pair batch."""

        response = self.context.response
        timestamps_ns = response.shock_timestamps.view(np.int64)
        if self.execution_mode != "optimized":
            self._record_time_weighted_batch_fallback(
                "execution_mode_not_optimized"
            )
            return None
        if not response.block_index.enabled:
            self._record_time_weighted_batch_fallback(
                "block_index_unavailable"
            )
            return None
        if not len(action_sequences):
            self._record_time_weighted_batch_fallback("empty_batch")
            return None
        if np.any(action_timestamps_ns % 1_000 != 0):
            self._record_time_weighted_batch_fallback(
                "action_timestamp_not_microsecond_aligned"
            )
            return None
        if np.any(timestamps_ns % 1_000 != 0):
            self._record_time_weighted_batch_fallback(
                "shock_timestamp_not_microsecond_aligned"
            )
            return None
        kernels = {
            self.compute_groups[position].kernel_signature
            for position in group_positions
        }
        if any(
            kernel.p != 1.0
            or kernel
            not in self._time_weighted_block_sparse_argmax
            for kernel in kernels
        ):
            self._record_time_weighted_batch_fallback(
                "unsupported_kernel_or_sparse_index"
            )
            return None
        lookback_ns = round(
            response.response_lookback_seconds * 1_000_000_000
        )
        lower_timestamps = np.maximum(
            action_timestamps_ns - lookback_ns,
            response.evidence_start_ts_ns,
        )
        left = np.searchsorted(
            timestamps_ns, lower_timestamps, side="left"
        ).astype(np.int64, copy=False)
        sequence_right = np.searchsorted(
            response.shock_sequences,
            action_sequences,
            side="left",
        )
        timestamp_right = np.searchsorted(
            timestamps_ns,
            action_timestamps_ns,
            side="right",
        )
        right = np.minimum(
            sequence_right, timestamp_right
        ).astype(np.int64, copy=False)
        side_positions = np.full(len(sides), -1, dtype=np.int8)
        side_positions[np.asarray(sides) == "B"] = 0
        side_positions[np.asarray(sides) == "S"] = 1
        if np.any(side_positions < 0):
            return None
        active = (
            np.ones(len(action_sequences), dtype=bool)
            if edge_mask is None
            else np.asarray(edge_mask, dtype=bool)
        )
        if active.shape != action_sequences.shape:
            raise ValueError("response prelookup edge mask has invalid shape")
        active_positions = np.flatnonzero(active)
        range_unique_positions: np.ndarray | None = None
        range_unique_inverse: np.ndarray | None = None
        if len(active_positions) > 1:
            event_base = int(response.event_count) + 1
            range_identity = (
                (
                    left[active_positions].astype(np.int64, copy=False)
                    * event_base
                    + right[active_positions].astype(np.int64, copy=False)
                )
                * 2
                + side_positions[active_positions].astype(
                    np.int64, copy=False
                )
            )
            _, range_unique_positions, range_unique_inverse = np.unique(
                range_identity,
                return_index=True,
                return_inverse=True,
            )
            self._telemetry["response_time_weighted_unique_ranges"] = int(
                self._telemetry["response_time_weighted_unique_ranges"]
            ) + len(range_unique_positions)
            self._telemetry[
                "response_time_weighted_range_dedup_saved"
            ] = int(
                self._telemetry[
                    "response_time_weighted_range_dedup_saved"
                ]
            ) + int(len(active_positions) - len(range_unique_positions))

        started = time.perf_counter()
        lookup: dict[
            tuple[ResponseKernelSignature, int],
            tuple[np.ndarray, np.ndarray, np.ndarray],
        ] = {}
        rule_keys = tuple(
            dict.fromkeys(
                (
                    self.compute_groups[group_position].kernel_signature,
                    int(
                        self._index_rule_positions[
                            rule.strength_column
                        ]
                    ),
                )
                for group_position in group_positions
                for rule in self.compute_groups[
                    group_position
                ].rule_specs
            )
        )
        for kernel, rule_position in rule_keys:
            active_winners = self._time_weighted_batch_rule_winner_positions(
                kernel=kernel,
                rule_position=rule_position,
                left=left[active_positions],
                right=right[active_positions],
                side_positions=side_positions[active_positions],
                cancel_ids=cancel_ids[active_positions],
                replacement_ids=replacement_ids[active_positions],
                unique_positions=range_unique_positions,
                unique_inverse=range_unique_inverse,
            )
            if active_winners is None:
                self._record_time_weighted_batch_fallback(
                    "rule_winner_unavailable"
                )
                return None
            winners = np.full(len(action_sequences), -1, dtype=np.int64)
            winners[active_positions] = active_winners
            raw_scores = np.zeros(len(action_sequences), dtype=np.float64)
            shock_sequences = np.full(
                len(action_sequences), -1, dtype=np.int64
            )
            valid = winners >= 0
            if np.any(valid):
                edge_positions = np.flatnonzero(valid)
                winner_positions = winners[edge_positions]
                shock_sequences[edge_positions] = response.shock_sequences[
                    winner_positions
                ]
                # Candidate enumeration is cancel-major, so many adjacent
                # replacement edges share the exact response action and RMQ
                # winner.  The time kernel and strength lookup are therefore
                # bit-identical within each run.  Evaluate one representative
                # per run and broadcast its already-rounded float instead of
                # repeating exp/sqrt work for every edge.  Winner changes are
                # part of the run key, preserving trigger-exclusion retries.
                action_seq = action_sequences[edge_positions]
                action_ts = action_timestamps_ns[edge_positions]
                action_side = side_positions[edge_positions]
                run_start = np.empty(len(edge_positions), dtype=bool)
                run_start[0] = True
                if len(edge_positions) > 1:
                    run_start[1:] = (
                        (action_seq[1:] != action_seq[:-1])
                        | (action_ts[1:] != action_ts[:-1])
                        | (action_side[1:] != action_side[:-1])
                        | (winner_positions[1:] != winner_positions[:-1])
                    )
                run_positions = np.flatnonzero(run_start)
                representative_edges = edge_positions[run_positions]
                representative_winners = winners[representative_edges]
                shock_timestamps = timestamps_ns[
                    representative_winners
                ]
                time_scores = _response_time_kernel_hybrid_exact_array(
                    shock_timestamps_ns=shock_timestamps,
                    action_timestamps_ns=action_timestamps_ns[
                        representative_edges
                    ],
                    shock_sequences=response.shock_sequences[
                        representative_winners
                    ],
                    action_sequences=action_sequences[
                        representative_edges
                    ],
                    theta_wall_seconds=kernel.theta_wall_seconds,
                    theta_events=kernel.theta_events,
                    p=kernel.p,
                    boundary_start_ts_ns=(
                        response.kernel_boundary_start_ts_ns
                    ),
                    boundary_end_ts_ns=(
                        response.kernel_boundary_end_ts_ns
                    ),
                )
                column = response.block_index.rule_columns[
                    rule_position
                ]
                strength_positions = (
                    side_positions[representative_edges].astype(np.int64)
                    * response.event_count
                    + representative_winners
                )
                strengths = response.strengths[column].take(
                    strength_positions
                )
                run_scores = np.multiply(strengths, time_scores)
                run_inverse = np.cumsum(run_start, dtype=np.int64) - 1
                raw_scores[edge_positions] = run_scores[run_inverse]
                self._telemetry[
                    "response_time_weighted_action_runs"
                ] = int(
                    self._telemetry[
                        "response_time_weighted_action_runs"
                    ]
                ) + len(run_positions)
                self._telemetry[
                    "response_time_weighted_action_dedup_saved"
                ] = int(
                    self._telemetry[
                        "response_time_weighted_action_dedup_saved"
                    ]
                ) + int(len(edge_positions) - len(run_positions))
            lookup[(kernel, rule_position)] = (
                raw_scores,
                shock_sequences,
                winners,
            )
        self._telemetry["response_time_weighted_batch_queries"] = int(
            self._telemetry["response_time_weighted_batch_queries"]
        ) + 1
        self._telemetry["response_time_weighted_batch_edges"] = int(
            self._telemetry["response_time_weighted_batch_edges"]
        ) + len(active_positions)
        self._telemetry[
            "response_time_weighted_prelookup_edges_pruned"
        ] = int(
            self._telemetry[
                "response_time_weighted_prelookup_edges_pruned"
            ]
        ) + int(len(action_sequences) - len(active_positions))
        self._telemetry["response_time_weighted_batch_seconds"] = float(
            self._telemetry["response_time_weighted_batch_seconds"]
        ) + (time.perf_counter() - started)
        return left, right, lookup

    def _record_time_weighted_batch_fallback(
        self, reason: str
    ) -> None:
        label = str(reason)
        self._telemetry[
            "response_time_weighted_batch_fallbacks"
        ] = int(
            self._telemetry[
                "response_time_weighted_batch_fallbacks"
            ]
        ) + 1
        reasons = dict(
            self._telemetry[
                "response_time_weighted_batch_fallback_reasons"
            ]
        )
        reasons[label] = int(reasons.get(label, 0)) + 1
        self._telemetry[
            "response_time_weighted_batch_fallback_reasons"
        ] = reasons

    def _adaptive_tight_group_upper_bounds(
        self,
        *,
        action_sequences: np.ndarray,
        action_timestamps_ns: np.ndarray,
        sides: np.ndarray,
        group_positions: tuple[int, ...],
        batch_consistencies: Mapping[int, tuple[np.ndarray, ...]],
        active_positions: np.ndarray,
    ) -> dict[int, np.ndarray] | None:
        """Bound loose-pilot survivors with exact p=1 range maxima."""

        started = time.perf_counter()
        response = self.context.response
        positions = np.asarray(active_positions, dtype=np.int64)
        timestamps_ns = response.shock_timestamps.view(np.int64)
        if (
            self.execution_mode != "optimized"
            or not response.block_index.enabled
            or not len(positions)
            or np.any(action_timestamps_ns[positions] % 1_000 != 0)
            or np.any(timestamps_ns % 1_000 != 0)
        ):
            return None
        kernels = {
            self.compute_groups[position].kernel_signature
            for position in group_positions
        }
        if any(
            kernel.p != 1.0
            or kernel not in self._time_weighted_block_sparse_argmax
            or kernel not in self._time_weighted_event_values
            for kernel in kernels
        ):
            return None

        active_sequences = action_sequences[positions]
        active_timestamps = action_timestamps_ns[positions]
        lookback_ns = round(
            response.response_lookback_seconds * 1_000_000_000
        )
        lower_timestamps = np.maximum(
            active_timestamps - lookback_ns,
            response.evidence_start_ts_ns,
        )
        left = np.searchsorted(
            timestamps_ns, lower_timestamps, side="left"
        ).astype(np.int64, copy=False)
        right = np.minimum(
            np.searchsorted(
                response.shock_sequences,
                active_sequences,
                side="left",
            ),
            np.searchsorted(
                timestamps_ns,
                active_timestamps,
                side="right",
            ),
        ).astype(np.int64, copy=False)
        active_sides = np.asarray(sides)[positions]
        side_positions = np.full(len(positions), -1, dtype=np.int8)
        side_positions[active_sides == "B"] = 0
        side_positions[active_sides == "S"] = 1
        if np.any(side_positions < 0):
            return None

        event_base = int(response.event_count) + 1
        range_identity = (
            (left * event_base + right) * 2
            + side_positions.astype(np.int64, copy=False)
        )
        _, unique_positions, unique_inverse = np.unique(
            range_identity,
            return_index=True,
            return_inverse=True,
        )
        unique_left = left[unique_positions]
        unique_right = right[unique_positions]
        unique_sides = side_positions[unique_positions]
        unique_count = len(unique_positions)
        identity = np.arange(unique_count, dtype=np.int64)

        group_bounds = {
            group_position: np.zeros(len(positions), dtype=np.float64)
            for group_position in group_positions
        }
        consumers: dict[
            tuple[ResponseKernelSignature, int],
            list[tuple[int, np.ndarray]],
        ] = {}
        for group_position in group_positions:
            group = self.compute_groups[group_position]
            for rule, consistency in zip(
                group.rule_specs,
                batch_consistencies[group_position],
                strict=True,
            ):
                rule_position = self._index_rule_positions.get(
                    rule.strength_column
                )
                if rule_position is None:
                    return None
                consumers.setdefault(
                    (group.kernel_signature, int(rule_position)), []
                ).append((group_position, consistency[positions]))

        action_upper_by_kernel: dict[
            ResponseKernelSignature, np.ndarray
        ] = {}
        for kernel in kernels:
            origin_us, origin_seq = self._time_weighted_origins[kernel]
            action_exponent = -0.5 * (
                (
                    (
                        active_timestamps // 1_000 - origin_us
                    ).astype(np.float64)
                    * 1e-6
                    / kernel.theta_wall_seconds
                )
                + (
                    (active_sequences - origin_seq).astype(np.float64)
                    / kernel.theta_events
                )
            )
            action_exponent += 0.5e-6 / kernel.theta_wall_seconds
            action_exponent += 0.5 / kernel.theta_events
            action_exponent += 1e-12
            with np.errstate(over="ignore", invalid="ignore"):
                action_upper_by_kernel[kernel] = np.nextafter(
                    np.exp(action_exponent), math.inf
                )

        for (kernel, rule_position), rule_consumers in consumers.items():
            winner = self._time_weighted_batch_rule_range_winners_no_exclusion(
                kernel=kernel,
                rule_position=rule_position,
                left=unique_left,
                right=unique_right,
                side_positions=unique_sides,
                unique_positions=identity,
                unique_inverse=identity,
            )
            if winner is None:
                return None
            valid = winner >= 0
            weighted_unique = np.zeros(unique_count, dtype=np.float64)
            if np.any(valid):
                weighted_unique[valid] = self._time_weighted_event_values[
                    kernel
                ][
                    unique_sides[valid].astype(np.int64, copy=False),
                    rule_position,
                    winner[valid],
                ]
            raw_bound = np.nextafter(
                weighted_unique[unique_inverse], math.inf
            )
            raw_bound = np.nextafter(
                raw_bound * action_upper_by_kernel[kernel], math.inf
            )
            invalid_raw = ~np.isfinite(raw_bound) | (raw_bound < 0.0)
            raw_bound[invalid_raw] = 1.0
            for group_position, consistency in rule_consumers:
                candidate = np.nextafter(
                    raw_bound * consistency, math.inf
                )
                candidate = np.minimum(candidate, 1.0)
                invalid = ~np.isfinite(candidate) | (candidate < 0.0)
                candidate[invalid] = 1.0
                np.maximum(
                    group_bounds[group_position],
                    candidate,
                    out=group_bounds[group_position],
                )

        self._telemetry["response_adaptive_tight_bound_batches"] = int(
            self._telemetry["response_adaptive_tight_bound_batches"]
        ) + 1
        self._telemetry["response_adaptive_tight_bound_edges"] = int(
            self._telemetry["response_adaptive_tight_bound_edges"]
        ) + len(positions)
        self._telemetry["response_adaptive_tight_bound_seconds"] = float(
            self._telemetry["response_adaptive_tight_bound_seconds"]
        ) + (time.perf_counter() - started)
        return group_bounds

    def _adaptive_prelookup_mask(
        self,
        *,
        action_sequences: np.ndarray,
        action_timestamps_ns: np.ndarray,
        sides: np.ndarray,
        cancel_ids: np.ndarray,
        cancel_sequences: np.ndarray,
        replacement_ids: np.ndarray,
        group_positions: tuple[int, ...],
        batch_consistencies: Mapping[int, tuple[np.ndarray, ...]],
        group_upper_bounds: Mapping[int, np.ndarray],
        group_initial_masks: Mapping[int, np.ndarray],
        cancel_anchor_positions: np.ndarray,
        initial_mask: np.ndarray,
        pilot_edges_per_anchor: int | None = None,
    ) -> tuple[np.ndarray, dict[int, np.ndarray]]:
        """Tighten the safe response mask with one exact pilot per cancel.

        A consistency value is an upper bound on the corresponding final
        response score because both impact strength and the time kernel are in
        ``[0, 1]``.  Querying the greatest-bound candidate for every
        cancel/group provides a real lower bound.  An unqueried edge is then
        removable only when that lower bound is *strictly* greater than its
        upper bound.  Equality remains queryable, preserving all score and
        replacement tie breakers.
        """

        started = time.perf_counter()
        initial = np.asarray(initial_mask, dtype=bool)
        anchors = np.asarray(cancel_anchor_positions, dtype=np.int64)
        if initial.shape != anchors.shape or not np.any(initial):
            return initial, {}

        valid_anchors = anchors >= 0
        pilot_edge_count = (
            self.adaptive_pilot_edges_per_anchor
            if pilot_edges_per_anchor is None
            else max(int(pilot_edges_per_anchor), 1)
        )
        group_pilots: dict[int, np.ndarray] = {}
        group_initials: dict[int, np.ndarray] = {}
        pilot_union = np.zeros(initial.shape, dtype=bool)
        ordered_fast_path = False
        if _ordered_adaptive_pilot_mask_numba is not None:
            ordered_anchors = anchors[valid_anchors]
            ordered_fast_path = bool(
                len(ordered_anchors) < 2
                or np.all(ordered_anchors[1:] >= ordered_anchors[:-1])
            )
        for group_position in group_positions:
            upper = group_upper_bounds[group_position]
            group_initial = group_initial_masks[group_position]
            group_initials[group_position] = group_initial
            candidates = group_initial & valid_anchors
            pilot = np.zeros(initial.shape, dtype=bool)
            if ordered_fast_path:
                pilot = (
                    _ordered_adaptive_pilot_mask_numba(
                        anchors,
                        upper,
                        candidates,
                    )
                    if pilot_edge_count == 1
                    else _ordered_adaptive_pilot_mask_k_numba(
                        anchors,
                        upper,
                        candidates,
                        pilot_edge_count,
                    )
                )
                if np.any(pilot):
                    self._telemetry[
                        "response_adaptive_ordered_pilot_batches"
                    ] = int(
                        self._telemetry[
                            "response_adaptive_ordered_pilot_batches"
                        ]
                    ) + 1
            else:
                positions = np.flatnonzero(candidates)
                if len(positions):
                    ordered = positions[
                        np.lexsort(
                            (
                                positions,
                                -upper[positions],
                                anchors[positions],
                            )
                        )
                    ]
                    ordered_anchors = anchors[ordered]
                    first = np.r_[
                        True,
                        ordered_anchors[1:] != ordered_anchors[:-1],
                    ]
                    starts = np.flatnonzero(first)
                    ends = np.r_[starts[1:], len(ordered)]
                    for start, end in zip(starts, ends, strict=True):
                        pilot[
                            ordered[
                                start : min(
                                    end,
                                    start
                                    + pilot_edge_count,
                                )
                            ]
                        ] = True
                    self._telemetry[
                        "response_adaptive_sort_fallback_batches"
                    ] = int(
                        self._telemetry[
                            "response_adaptive_sort_fallback_batches"
                        ]
                    ) + 1
            group_pilots[group_position] = pilot
            pilot_union |= pilot

        pilot_count = int(np.count_nonzero(pilot_union))
        if not pilot_count:
            return initial, {}
        pilot_union_positions = np.flatnonzero(pilot_union)
        pilot_lookup = self._time_weighted_batch_lookup(
            # The pilot contains only one edge per cancel/compute group.  A
            # masked full-batch lookup still allocates every rule result at
            # the original edge count, which made a ~55k-edge pilot pay the
            # memory-bandwidth cost of a 36m-edge day.  Materialize the exact
            # compact pilot instead; ``pilot_union_positions`` maps it back
            # to the source batch below.
            action_sequences=action_sequences[pilot_union_positions],
            action_timestamps_ns=action_timestamps_ns[
                pilot_union_positions
            ],
            sides=sides[pilot_union_positions],
            cancel_ids=cancel_ids[pilot_union_positions],
            replacement_ids=replacement_ids[pilot_union_positions],
            group_positions=group_positions,
        )
        if pilot_lookup is None:
            return initial, {}
        _, _, rule_lookup = pilot_lookup

        refined = np.zeros(initial.shape, dtype=bool)
        lower_bounds: dict[int, np.ndarray] = {}
        for group_position in group_positions:
            group = self.compute_groups[group_position]
            pilot = group_pilots[group_position]
            pilot_positions = np.flatnonzero(pilot)
            lower_by_anchor = self._local_best.score[
                group_position
            ].copy()
            if len(pilot_positions):
                pilot_offsets = np.searchsorted(
                    pilot_union_positions,
                    pilot_positions,
                )
                group_scores = np.full(
                    len(pilot_positions), -math.inf, dtype=np.float64
                )
                for rule, consistencies in zip(
                    group.rule_specs,
                    batch_consistencies[group_position],
                    strict=True,
                ):
                    rule_position = self._index_rule_positions[
                        rule.strength_column
                    ]
                    raw_scores, _, winners = rule_lookup[
                        (group.kernel_signature, rule_position)
                    ]
                    raw = raw_scores[pilot_offsets]
                    rule_scores = np.minimum(
                        np.maximum(
                            np.multiply(
                                raw,
                                consistencies[pilot_positions],
                            ),
                            0.0,
                        ),
                        1.0,
                    )
                    valid = winners[pilot_offsets] >= 0
                    group_scores = np.where(
                        valid & (rule_scores > group_scores),
                        rule_scores,
                        group_scores,
                    )
                group_scores[group_scores == -math.inf] = 0.0
                np.maximum.at(
                    lower_by_anchor,
                    anchors[pilot_positions],
                    group_scores,
                )
            lower_bounds[group_position] = lower_by_anchor
            upper = group_upper_bounds[group_position]
            if _adaptive_refined_mask_numba is not None:
                group_refined = _adaptive_refined_mask_numba(
                    anchors,
                    upper,
                    group_initials[group_position],
                    lower_by_anchor,
                )
            else:  # pragma: no cover - optimized runtime installs Numba.
                group_refined = group_initials[group_position].copy()
                if np.any(valid_anchors):
                    group_refined[valid_anchors] &= (
                        upper[valid_anchors]
                        >= lower_by_anchor[anchors[valid_anchors]]
                    )
            refined |= group_refined

        final_count = int(np.count_nonzero(refined))
        self._telemetry["response_adaptive_pilot_batches"] = int(
            self._telemetry["response_adaptive_pilot_batches"]
        ) + 1
        self._telemetry["response_adaptive_pilot_edges"] = int(
            self._telemetry["response_adaptive_pilot_edges"]
        ) + pilot_count
        self._telemetry["response_adaptive_final_edges"] = int(
            self._telemetry["response_adaptive_final_edges"]
        ) + final_count
        self._telemetry["response_adaptive_edges_pruned"] = int(
            self._telemetry["response_adaptive_edges_pruned"]
        ) + int(np.count_nonzero(initial) - final_count)
        self._telemetry["response_adaptive_pilot_seconds"] = float(
            self._telemetry["response_adaptive_pilot_seconds"]
        ) + (time.perf_counter() - started)
        return refined, lower_bounds

    def _batch_action_profiles(
        self,
        *,
        signatures: tuple[ResponseActionProfileSignature, ...],
        cancel_ids: np.ndarray,
        cancel_sequences: np.ndarray,
        replacement_ids: np.ndarray,
        directed_changes: np.ndarray,
        cancel_remaining: np.ndarray,
        replacement_quantities: np.ndarray,
        cancel_positions: np.ndarray | None = None,
    ) -> dict[
        ResponseActionProfileSignature,
        tuple[np.ndarray, np.ndarray, np.ndarray],
    ]:
        """Compute exact action profiles once per parameter tuple and batch."""

        edge_count = len(cancel_ids)
        cancel_positions = (
            self.context.cancel_prestate.positions(
                cancel_ids,
                cancel_sequences,
            )
            if cancel_positions is None
            else np.asarray(cancel_positions, dtype=np.int64)
        )
        replacement_positions = self.context.order_prestate.positions(
            replacement_ids
        )
        old_ahead = np.full(edge_count, np.nan, dtype=np.float64)
        new_ahead = np.full(edge_count, np.nan, dtype=np.float64)
        cancel_ahead = self.context.cancel_prestate.columns.get(
            "qty_ahead_pre"
        )
        replacement_ahead = self.context.order_prestate.columns.get(
            "qty_ahead_pre"
        )
        cancel_available = cancel_positions >= 0
        replacement_available = replacement_positions >= 0
        if cancel_ahead is not None and np.any(cancel_available):
            old_ahead[cancel_available] = np.asarray(
                cancel_ahead[cancel_positions[cancel_available]],
                dtype=np.float64,
            )
        if replacement_ahead is not None and np.any(
            replacement_available
        ):
            new_ahead[replacement_available] = np.asarray(
                replacement_ahead[
                    replacement_positions[replacement_available]
                ],
                dtype=np.float64,
            )
        queue_evidence = np.zeros(edge_count, dtype=np.float64)
        queue_available = (
            np.isfinite(old_ahead)
            & (old_ahead > 0.0)
            & np.isfinite(new_ahead)
            & (new_ahead >= 0.0)
        )
        queue_evidence[queue_available] = (
            np.maximum(
                old_ahead[queue_available]
                - new_ahead[queue_available],
                0.0,
            )
            / old_ahead[queue_available]
        )

        directed = np.asarray(directed_changes, dtype=np.float64)
        old_quantity = np.asarray(
            cancel_remaining, dtype=np.float64
        )
        new_quantity = np.asarray(
            replacement_quantities, dtype=np.float64
        )
        aggressive_evidence = np.where(
            np.isfinite(directed),
            np.maximum(directed, 0.0),
            0.0,
        )
        retreat_price_evidence = np.where(
            np.isfinite(directed),
            np.maximum(-directed, 0.0),
            0.0,
        )
        quantity_evidence = np.zeros(edge_count, dtype=np.float64)
        quantity_available = (
            np.isfinite(old_quantity)
            & (old_quantity > 0.0)
            & np.isfinite(new_quantity)
            & (new_quantity >= 0.0)
        )
        quantity_evidence[quantity_available] = (
            np.maximum(
                old_quantity[quantity_available]
                - new_quantity[quantity_available],
                0.0,
            )
            / old_quantity[quantity_available]
        )

        parameter_cache: dict[
            tuple[float, float, float],
            tuple[np.ndarray, np.ndarray, np.ndarray],
        ] = {}
        result: dict[
            ResponseActionProfileSignature,
            tuple[np.ndarray, np.ndarray, np.ndarray],
        ] = {}
        for signature in signatures:
            parameter_key = (
                signature.c_price,
                signature.c_quantity_reduction,
                signature.c_queue_improvement,
            )
            cached = parameter_cache.get(parameter_key)
            if cached is None:
                aggressive = 1.0 - np.exp(
                    -aggressive_evidence / signature.c_price
                )
                retreat_price = 1.0 - np.exp(
                    -retreat_price_evidence / signature.c_price
                )
                quantity_reduction = 1.0 - np.exp(
                    -quantity_evidence
                    / signature.c_quantity_reduction
                )
                retreat = np.maximum(
                    retreat_price, quantity_reduction
                )
                queue = 1.0 - np.exp(
                    -queue_evidence / signature.c_queue_improvement
                )
                cached = (aggressive, retreat, queue)
                parameter_cache[parameter_key] = cached
            result[signature] = cached
        return result

    def _evaluate_signature_frame_batched_compact(
        self,
        *,
        group_positions: tuple[int, ...],
        batch_lookup: tuple[
            np.ndarray,
            np.ndarray,
            dict[
                tuple[ResponseKernelSignature, int],
                tuple[np.ndarray, np.ndarray, np.ndarray],
            ],
        ],
        lookup_positions: np.ndarray,
        lookup_mask: np.ndarray,
        group_initial_masks: Mapping[int, np.ndarray],
        batch_consistencies: Mapping[int, tuple[np.ndarray, ...]],
        cancel_ids: np.ndarray,
        cancel_sequences: np.ndarray,
        replacement_ids: np.ndarray,
        replacement_sequences: np.ndarray,
        link_scores: np.ndarray,
        abs_delta_t: np.ndarray,
        anchors: np.ndarray,
        cancel_anchor_positions: np.ndarray,
    ) -> Mapping[ResponseComputeGroup, ResponseScoreBatch]:
        """Reduce an adaptively pruned lookup without full-edge outputs.

        The adaptive proof removes an edge only when a real pilot score is
        strictly greater than that edge's response upper bound.  Therefore
        the exact local best can be updated from zero-action edges plus the
        compact queried set.  Returning only those per-anchor updates avoids
        allocating one output array per response group at the raw edge count.
        """

        edge_count = len(cancel_ids)
        compact_count = len(lookup_positions)
        lookup_left, lookup_right, rule_lookup = batch_lookup
        if len(lookup_left) != compact_count or len(lookup_right) != compact_count:
            raise ValueError("compact response lookup has invalid length")
        lifecycle = self.context.lifecycle
        available = (
            (lifecycle.positions(cancel_ids) >= 0)
            & (lifecycle.positions(replacement_ids) >= 0)
            & np.isfinite(link_scores)
        )
        self._telemetry["response_edges_seen"] = int(
            self._telemetry["response_edges_seen"]
        ) + edge_count
        self._telemetry["response_edges_unavailable"] = int(
            self._telemetry["response_edges_unavailable"]
        ) + int(np.count_nonzero(~available))
        queried_union = np.zeros(compact_count, dtype=bool)
        scanned_winners = 0
        results: dict[ResponseComputeGroup, ResponseScoreBatch] = {}
        no_shock_code = self._source_codes["no_shock"]

        for group_position in group_positions:
            group = self.compute_groups[group_position]
            consistency_arrays = tuple(
                values[lookup_positions]
                for values in batch_consistencies[group_position]
            )
            if (
                _response_group_scores_numba is not None
                and 1 <= len(group.rule_specs) <= 2
            ):
                first_rule = group.rule_specs[0]
                first_position = self._index_rule_positions[
                    first_rule.strength_column
                ]
                first_lookup = rule_lookup[
                    (group.kernel_signature, first_position)
                ]
                if len(group.rule_specs) == 2:
                    second_rule = group.rule_specs[1]
                    second_position = self._index_rule_positions[
                        second_rule.strength_column
                    ]
                    second_lookup = rule_lookup[
                        (group.kernel_signature, second_position)
                    ]
                    second_consistencies = consistency_arrays[1]
                    second_kind = self._source_codes[
                        second_rule.response_kind
                    ]
                else:
                    second_lookup = first_lookup
                    second_consistencies = consistency_arrays[0]
                    second_kind = self._source_codes[
                        first_rule.response_kind
                    ]
                (
                    _,
                    _,
                    group_scores,
                    group_sequences,
                    group_kinds,
                ) = _response_group_scores_numba(
                    first_lookup[0],
                    first_lookup[1],
                    first_lookup[2],
                    consistency_arrays[0],
                    self._source_codes[first_rule.response_kind],
                    second_lookup[0],
                    second_lookup[1],
                    second_lookup[2],
                    second_consistencies,
                    second_kind,
                    len(group.rule_specs),
                    no_shock_code,
                )
            else:
                group_scores = np.full(
                    compact_count, -math.inf, dtype=np.float64
                )
                group_sequences = np.full(
                    compact_count, -1, dtype=np.int64
                )
                group_kinds = np.full(
                    compact_count, -1, dtype=np.int32
                )
                for rule, consistencies in zip(
                    group.rule_specs,
                    consistency_arrays,
                    strict=True,
                ):
                    rule_position = self._index_rule_positions[
                        rule.strength_column
                    ]
                    raw_scores, shock_sequences, winners = rule_lookup[
                        (group.kernel_signature, rule_position)
                    ]
                    rule_scores = np.minimum(
                        np.maximum(raw_scores * consistencies, 0.0),
                        1.0,
                    )
                    kind_code = self._source_codes[rule.response_kind]
                    valid = (winners >= 0) & (consistencies != 0.0)
                    better = valid & (
                        (rule_scores > group_scores)
                        | (
                            (rule_scores == group_scores)
                            & (
                                (shock_sequences > group_sequences)
                                | (
                                    (shock_sequences == group_sequences)
                                    & (kind_code > group_kinds)
                                )
                            )
                        )
                    )
                    group_scores[better] = rule_scores[better]
                    group_sequences[better] = shock_sequences[better]
                    group_kinds[better] = kind_code
                no_shock = group_scores == -math.inf
                group_scores[no_shock] = 0.0
                group_kinds[no_shock] = no_shock_code

            full_consistencies = batch_consistencies[group_position]
            zero_action = np.logical_and.reduce(
                tuple(values == 0.0 for values in full_consistencies)
            )
            zero_available = available & zero_action
            zero_count = int(np.count_nonzero(zero_available))
            self._telemetry[
                "response_edges_zero_action_skipped"
            ] = int(
                self._telemetry[
                    "response_edges_zero_action_skipped"
                ]
            ) + zero_count

            active_compact = (
                group_initial_masks[group_position][lookup_positions]
                & available[lookup_positions]
                & ~zero_action[lookup_positions]
            )
            active_offsets = np.flatnonzero(active_compact)
            active_positions = lookup_positions[active_offsets]
            queried_union[active_offsets] = True
            normal = available & ~zero_action
            active_global = group_initial_masks[group_position] & lookup_mask
            pruned_count = int(
                np.count_nonzero(normal & ~active_global)
            )
            self._telemetry[
                "response_edge_output_upper_bound_pruned"
            ] = int(
                self._telemetry[
                    "response_edge_output_upper_bound_pruned"
                ]
            ) + pruned_count

            candidate_mask = zero_available.copy()
            candidate_mask[active_positions] = True
            candidate_positions = np.flatnonzero(candidate_mask)
            candidate_scores = np.zeros(
                len(candidate_positions), dtype=np.float64
            )
            candidate_sources = np.full(
                len(candidate_positions), no_shock_code, dtype=np.int32
            )
            if len(active_positions):
                active_candidate_offsets = np.searchsorted(
                    candidate_positions, active_positions
                )
                candidate_scores[active_candidate_offsets] = group_scores[
                    active_offsets
                ]
                candidate_sources[active_candidate_offsets] = group_kinds[
                    active_offsets
                ]
            updated_offsets = self._local_best.update_batch(
                compute_group_position=group_position,
                cancel_anchor_positions=cancel_anchor_positions[
                    candidate_positions
                ],
                scores=candidate_scores,
                abs_delta_t_seconds=abs_delta_t[candidate_positions],
                replacement_submit_sequences=replacement_sequences[
                    candidate_positions
                ],
                replacement_order_ids=replacement_ids[
                    candidate_positions
                ],
            )
            winner_positions = candidate_positions[updated_offsets]
            winner_count = len(winner_positions)
            results[group] = ResponseScoreBatch(
                cancel_order_id=_readonly(
                    cancel_ids[winner_positions].copy()
                ),
                replacement_order_id=_readonly(
                    replacement_ids[winner_positions].copy()
                ),
                edge_score=_readonly(
                    candidate_scores[updated_offsets].copy()
                ),
                response_action_ts_ns=_readonly(
                    anchors[winner_positions].copy()
                ),
                response_source_code=_readonly(
                    candidate_sources[updated_offsets].copy()
                ),
                selected_mask=_readonly(
                    np.ones(winner_count, dtype=bool)
                ),
                source_labels=self.source_labels,
                cancel_anchor_position=_readonly(
                    cancel_anchor_positions[winner_positions].copy()
                ),
                local_best_update_mask=_readonly(
                    np.ones(winner_count, dtype=bool)
                ),
                source_edge_positions=_readonly(
                    winner_positions.copy()
                ),
            )
            for rule in group.rule_specs:
                rule_position = self._index_rule_positions[
                    rule.strength_column
                ]
                winners = rule_lookup[
                    (group.kernel_signature, rule_position)
                ][2]
                scanned_winners += int(
                    np.count_nonzero(active_compact & (winners >= 0))
                )

        available_not_queried = available.copy()
        if len(lookup_positions):
            available_not_queried[lookup_positions[queried_union]] = False
        self._telemetry["response_queries_avoided"] = int(
            self._telemetry["response_queries_avoided"]
        ) + int(np.count_nonzero(available_not_queried))
        query_count = int(np.count_nonzero(queried_union))
        self._telemetry["response_query_count"] = int(
            self._telemetry["response_query_count"]
        ) + query_count
        selected_rows = (
            lookup_right[queried_union] - lookup_left[queried_union]
        )
        self._telemetry["response_selected_impact_rows"] = int(
            self._telemetry["response_selected_impact_rows"]
        ) + int(np.sum(selected_rows, dtype=np.int64))
        if len(selected_rows):
            self._telemetry["response_selected_impact_rows_max"] = max(
                int(self._telemetry["response_selected_impact_rows_max"]),
                int(np.max(selected_rows)),
            )
        self._telemetry["response_time_weighted_range_queries"] = int(
            self._telemetry["response_time_weighted_range_queries"]
        ) + query_count
        self._telemetry["response_time_weighted_range_positions"] = int(
            self._telemetry["response_time_weighted_range_positions"]
        ) + scanned_winners
        self._telemetry["response_block_impacts_scanned"] = int(
            self._telemetry["response_block_impacts_scanned"]
        ) + scanned_winners
        if edge_count:
            self._telemetry["response_current_edge"] = (
                f"{int(cancel_ids[-1])}:"
                f"{int(cancel_sequences[-1])}:"
                f"{int(replacement_ids[-1])}"
            )
        self._last_candidate_state = ResponseCandidateState.allocate(
            compute_group_count=len(self.compute_groups), edge_count=0
        )
        return results

    def _evaluate_signature_frame_batched(
        self,
        *,
        group_positions: tuple[int, ...],
        batch_lookup: tuple[
            np.ndarray,
            np.ndarray,
            dict[
                tuple[ResponseKernelSignature, int],
                tuple[np.ndarray, np.ndarray, np.ndarray],
            ],
        ],
        batch_consistencies: Mapping[int, tuple[np.ndarray, ...]],
        cancel_ids: np.ndarray,
        cancel_sequences: np.ndarray,
        replacement_ids: np.ndarray,
        replacement_sequences: np.ndarray,
        link_scores: np.ndarray,
        abs_delta_t: np.ndarray,
        anchors: np.ndarray,
        scores: np.ndarray,
        sources: np.ndarray,
        selected: np.ndarray,
        candidate_state: ResponseCandidateState,
        cancel_anchor_positions: np.ndarray | None = None,
    ) -> Mapping[ResponseComputeGroup, ResponseScoreBatch]:
        """Reduce exact batch lookups without a Python loop over every rule."""

        edge_count = len(cancel_ids)
        lookup_left, lookup_right, rule_lookup = batch_lookup
        lifecycle = self.context.lifecycle
        cancel_anchor_positions = (
            self.context.cancel_prestate.positions(
                cancel_ids,
                cancel_sequences,
            )
            if cancel_anchor_positions is None
            else np.asarray(cancel_anchor_positions, dtype=np.int64)
        )
        available = (
            (lifecycle.positions(cancel_ids) >= 0)
            & (lifecycle.positions(replacement_ids) >= 0)
            & np.isfinite(link_scores)
        )
        self._telemetry["response_edges_seen"] = int(
            self._telemetry["response_edges_seen"]
        ) + edge_count
        self._telemetry["response_edges_unavailable"] = int(
            self._telemetry["response_edges_unavailable"]
        ) + int(np.count_nonzero(~available))
        queried = np.zeros(edge_count, dtype=bool)
        scanned_winners = 0
        local_best_update_masks: dict[int, np.ndarray] = {}

        for group_position in group_positions:
            group = self.compute_groups[group_position]
            consistency_arrays = batch_consistencies[group_position]
            compiled_group = None
            if (
                _response_group_scores_numba is not None
                and 1 <= len(group.rule_specs) <= 2
            ):
                first_rule = group.rule_specs[0]
                first_position = self._index_rule_positions[
                    first_rule.strength_column
                ]
                first_lookup = rule_lookup[
                    (group.kernel_signature, first_position)
                ]
                if len(group.rule_specs) == 2:
                    second_rule = group.rule_specs[1]
                    second_position = self._index_rule_positions[
                        second_rule.strength_column
                    ]
                    second_lookup = rule_lookup[
                        (group.kernel_signature, second_position)
                    ]
                    second_consistencies = consistency_arrays[1]
                    second_kind = self._source_codes[
                        second_rule.response_kind
                    ]
                else:
                    second_lookup = first_lookup
                    second_consistencies = consistency_arrays[0]
                    second_kind = self._source_codes[
                        first_rule.response_kind
                    ]
                compiled_group = _response_group_scores_numba(
                    first_lookup[0],
                    first_lookup[1],
                    first_lookup[2],
                    consistency_arrays[0],
                    self._source_codes[first_rule.response_kind],
                    second_lookup[0],
                    second_lookup[1],
                    second_lookup[2],
                    second_consistencies,
                    second_kind,
                    len(group.rule_specs),
                    self._source_codes["no_shock"],
                )
            if compiled_group is not None:
                (
                    zero_action,
                    upper_bound,
                    group_scores,
                    group_sequences,
                    group_kinds,
                ) = compiled_group
            else:
                zero_action = np.logical_and.reduce(
                    tuple(values == 0.0 for values in consistency_arrays)
                )
                upper_bound = np.maximum.reduce(consistency_arrays)
                group_scores = np.full(
                    edge_count, -math.inf, dtype=np.float64
                )
                group_sequences = np.full(
                    edge_count, -1, dtype=np.int64
                )
                group_kinds = np.full(edge_count, -1, dtype=np.int32)
                for rule, consistencies in zip(
                    group.rule_specs,
                    consistency_arrays,
                    strict=True,
                ):
                    rule_position = self._index_rule_positions[
                        rule.strength_column
                    ]
                    raw_scores, shock_sequences, winners = rule_lookup[
                        (group.kernel_signature, rule_position)
                    ]
                    rule_scores = np.minimum(
                        np.maximum(
                            np.multiply(raw_scores, consistencies),
                            0.0,
                        ),
                        1.0,
                    )
                    kind_code = self._source_codes[rule.response_kind]
                    valid = (winners >= 0) & (consistencies != 0.0)
                    better = valid & (
                        (rule_scores > group_scores)
                        | (
                            (rule_scores == group_scores)
                            & (
                                (shock_sequences > group_sequences)
                                | (
                                    (shock_sequences == group_sequences)
                                    & (kind_code > group_kinds)
                                )
                            )
                        )
                    )
                    group_scores[better] = rule_scores[better]
                    group_sequences[better] = shock_sequences[better]
                    group_kinds[better] = kind_code

                no_shock = group_scores == -math.inf
                group_scores[no_shock] = 0.0
                group_kinds[no_shock] = self._source_codes[
                    "no_shock"
                ]
            unavailable = ~available
            selected[group_position, unavailable] = True
            zero_available = available & zero_action
            selected[group_position, zero_available] = True
            scores[group_position, zero_available] = 0.0
            sources[group_position, zero_available] = self._source_codes[
                "no_shock"
            ]
            zero_count = int(np.count_nonzero(zero_available))
            self._telemetry[
                "response_edges_zero_action_skipped"
            ] = int(
                self._telemetry[
                    "response_edges_zero_action_skipped"
                ]
            ) + zero_count

            local_candidate_scores = np.where(
                zero_action, 0.0, group_scores
            )
            prior_best = self._batch_prior_local_best_scores(
                group_position=group_position,
                cancel_anchor_positions=cancel_anchor_positions,
                candidate_scores=local_candidate_scores,
                available=available,
            )
            normal = available & ~zero_action
            pruned = (
                normal
                & self.enable_edge_pruning
                & (prior_best > upper_bound)
            )
            pruned_count = int(np.count_nonzero(pruned))
            self._telemetry[
                "response_edge_output_upper_bound_pruned"
            ] = int(
                self._telemetry[
                    "response_edge_output_upper_bound_pruned"
                ]
            ) + pruned_count
            group_queried = normal & ~pruned
            queried |= group_queried
            selected[group_position, group_queried] = True
            scores[group_position, group_queried] = group_scores[
                group_queried
            ]
            sources[group_position, group_queried] = group_kinds[
                group_queried
            ]
            candidate_state.score[
                group_position, group_queried
            ] = group_scores[group_queried]
            candidate_state.shock_seq[
                group_position, group_queried
            ] = group_sequences[group_queried]
            candidate_state.response_kind_code[
                group_position, group_queried
            ] = group_kinds[group_queried]
            local_updates = zero_available | group_queried
            local_update_edges = np.flatnonzero(local_updates)
            updated_offsets = self._local_best.update_batch(
                compute_group_position=group_position,
                cancel_anchor_positions=cancel_anchor_positions[
                    local_updates
                ],
                scores=scores[group_position, local_updates],
                abs_delta_t_seconds=abs_delta_t[local_updates],
                replacement_submit_sequences=replacement_sequences[
                    local_updates
                ],
                replacement_order_ids=replacement_ids[local_updates],
            )
            update_mask = np.zeros(edge_count, dtype=bool)
            if len(updated_offsets):
                update_mask[
                    local_update_edges[updated_offsets]
                ] = True
            local_best_update_masks[group_position] = _readonly(
                update_mask
            )

        available_not_queried = available & ~queried
        self._telemetry["response_queries_avoided"] = int(
            self._telemetry["response_queries_avoided"]
        ) + int(np.count_nonzero(available_not_queried))
        query_count = int(np.count_nonzero(queried))
        self._telemetry["response_query_count"] = int(
            self._telemetry["response_query_count"]
        ) + query_count
        selected_rows = lookup_right[queried] - lookup_left[queried]
        self._telemetry["response_selected_impact_rows"] = int(
            self._telemetry["response_selected_impact_rows"]
        ) + int(np.sum(selected_rows, dtype=np.int64))
        if len(selected_rows):
            self._telemetry["response_selected_impact_rows_max"] = max(
                int(
                    self._telemetry[
                        "response_selected_impact_rows_max"
                    ]
                ),
                int(np.max(selected_rows)),
            )
        timestamps_ns = self.context.response.shock_timestamps.view(
            np.int64
        )
        evidence_left = int(
            np.searchsorted(
                timestamps_ns,
                self.context.response.evidence_start_ts_ns,
                side="left",
            )
        )
        self._telemetry[
            "response_outside_lookback_rejected_count"
        ] = int(
            self._telemetry[
                "response_outside_lookback_rejected_count"
            ]
        ) + int(
            np.sum(
                np.maximum(
                    np.minimum(
                        lookup_left[queried],
                        lookup_right[queried],
                    )
                    - evidence_left,
                    0,
                ),
                dtype=np.int64,
            )
        )
        if query_count:
            queried_positions = np.flatnonzero(queried)
            nonempty = (
                lookup_right[queried_positions]
                > lookup_left[queried_positions]
            )
            positions = queried_positions[nonempty]
            lower_timestamps = np.maximum(
                anchors[positions]
                - round(
                    self.context.response.response_lookback_seconds
                    * 1_000_000_000
                ),
                self.context.response.evidence_start_ts_ns,
            )
            lower_hits = (
                timestamps_ns[lookup_left[positions]]
                == lower_timestamps
            )
            self._telemetry[
                "response_window_lower_bound_hits"
            ] = int(
                self._telemetry[
                    "response_window_lower_bound_hits"
                ]
            ) + int(np.count_nonzero(lower_hits))
        for group_position in group_positions:
            for rule in self.compute_groups[
                group_position
            ].rule_specs:
                rule_position = self._index_rule_positions[
                    rule.strength_column
                ]
                winners = rule_lookup[
                    (
                        self.compute_groups[
                            group_position
                        ].kernel_signature,
                        rule_position,
                    )
                ][2]
                scanned_winners += int(
                    np.count_nonzero(queried & (winners >= 0))
                )
        self._telemetry[
            "response_time_weighted_range_queries"
        ] = int(
            self._telemetry[
                "response_time_weighted_range_queries"
            ]
        ) + query_count
        self._telemetry[
            "response_time_weighted_range_positions"
        ] = int(
            self._telemetry[
                "response_time_weighted_range_positions"
            ]
        ) + scanned_winners
        self._telemetry["response_block_impacts_scanned"] = int(
            self._telemetry["response_block_impacts_scanned"]
        ) + scanned_winners
        if edge_count:
            self._telemetry["response_current_edge"] = (
                f"{int(cancel_ids[-1])}:"
                f"{int(cancel_sequences[-1])}:"
                f"{int(replacement_ids[-1])}"
            )

        shared_anchor_positions = _readonly(
            cancel_anchor_positions.copy()
        )
        return {
            self.compute_groups[group_position]: ResponseScoreBatch(
                cancel_order_id=_readonly(cancel_ids.copy()),
                replacement_order_id=_readonly(
                    replacement_ids.copy()
                ),
                edge_score=_readonly(
                    scores[group_position].copy()
                ),
                response_action_ts_ns=_readonly(anchors.copy()),
                response_source_code=_readonly(
                    sources[group_position].copy()
                ),
                selected_mask=_readonly(
                    selected[group_position].copy()
                ),
                source_labels=self.source_labels,
                cancel_anchor_position=shared_anchor_positions,
                local_best_update_mask=local_best_update_masks[
                    group_position
                ],
            )
            for group_position in group_positions
        }

    def _batch_prior_local_best_scores(
        self,
        *,
        group_position: int,
        cancel_anchor_positions: np.ndarray,
        candidate_scores: np.ndarray,
        available: np.ndarray,
    ) -> np.ndarray:
        """Return the exact score visible immediately before each edge."""

        anchors = np.asarray(cancel_anchor_positions, dtype=np.int64)
        values = np.asarray(candidate_scores, dtype=np.float64)
        eligible = np.asarray(available, dtype=bool) & (anchors >= 0)
        prior = np.full(anchors.shape, -math.inf, dtype=np.float64)
        positions = np.flatnonzero(eligible)
        if not len(positions):
            return prior
        position_anchors = anchors[positions]
        if (
            _ordered_prior_local_best_scores_numba is not None
            and np.all(position_anchors[1:] >= position_anchors[:-1])
        ):
            self._telemetry["response_prior_ordered_batches"] = int(
                self._telemetry["response_prior_ordered_batches"]
            ) + 1
            return _ordered_prior_local_best_scores_numba(
                anchors,
                values,
                eligible,
                self._local_best.score[int(group_position)],
            )
        self._telemetry["response_prior_sort_fallbacks"] = int(
            self._telemetry["response_prior_sort_fallbacks"]
        ) + 1
        ordered = positions[
            np.lexsort((positions, anchors[positions]))
        ]
        ordered_anchors = anchors[ordered]
        starts = np.r_[
            0,
            np.flatnonzero(
                ordered_anchors[1:] != ordered_anchors[:-1]
            )
            + 1,
        ]
        ends = np.r_[starts[1:], len(ordered)]
        for start, end in zip(starts, ends, strict=True):
            anchor = int(ordered_anchors[start])
            group_edges = ordered[start:end]
            existing = float(
                self._local_best.score[group_position, anchor]
            )
            prior[group_edges[0]] = existing
            if len(group_edges) > 1:
                prior[group_edges[1:]] = np.maximum(
                    existing,
                    np.maximum.accumulate(values[group_edges[:-1]]),
                )
        return prior

    @property
    def local_best_scores(self) -> np.ndarray:
        return self._local_best.score

    @property
    def last_candidate_capacity(self) -> int:
        return (
            0
            if self._last_candidate_state is None
            else self._last_candidate_state.capacity
        )

    def telemetry(self) -> Mapping[str, object]:
        return {
            **self._telemetry,
            "response_evaluator_retained_bytes": self.retained_bytes(),
            "response_candidate_state_capacity": (
                self.last_candidate_capacity
            ),
        }

    def retained_bytes(self) -> int:
        return int(
            self._local_best.retained_bytes()
            + sum(
                values.nbytes
                for values in self._time_weighted_node_maxima.values()
            )
            + sum(
                values.nbytes
                for values in self._time_weighted_node_argmax.values()
            )
            + sum(
                values.nbytes
                for values in self._time_weighted_event_values.values()
            )
            + sum(
                levels.nbytes
                for levels in (
                    self._time_weighted_block_sparse_argmax.values()
                )
            )
            + sum(
                len(positions) * 16
                for positions in (
                    self._trigger_event_positions_by_order.values()
                )
            )
            + (
                0
                if self._last_candidate_state is None
                else self._last_candidate_state.retained_bytes()
            )
        )

    def evaluate(
        self,
        view: object,
        scored_by_signature: Mapping[
            object, ScoredPairArrays | pd.DataFrame
        ],
    ) -> Mapping[tuple[object, ...], ResponseScoreBatch]:
        del view
        if self.execution_mode == "legacy" or not self.compute_groups:
            return MappingProxyType({})
        started = time.perf_counter()
        by_cache_key = {
            tuple(getattr(signature, "cache_key", signature)): frame
            for signature, frame in scored_by_signature.items()
        }
        batches_by_group: dict[ResponseComputeGroup, ResponseScoreBatch] = {}
        signatures = tuple(
            dict.fromkeys(
                group.pair_score_signature
                for group in self.compute_groups
            )
        )
        for signature in signatures:
            frame = by_cache_key.get(tuple(signature))
            if frame is None:
                raise KeyError(
                    "response evaluator missing scored pair signature"
                )
            group_positions = tuple(
                self._group_positions[group]
                for group in self.compute_groups
                if group.pair_score_signature == signature
            )
            batches_by_group.update(
                self._evaluate_signature_frame(frame, group_positions)
            )
        result = {
            output.output_identity: batches_by_group[output.compute_group]
            for output in self.plan.outputs
            if output.compute_group in batches_by_group
        }
        self._telemetry["response_fused_scan_seconds"] = float(
            self._telemetry["response_fused_scan_seconds"]
        ) + (time.perf_counter() - started)
        return MappingProxyType(result)

    def _evaluate_signature_frame(
        self,
        frame: ScoredPairArrays | pd.DataFrame,
        group_positions: tuple[int, ...],
    ) -> Mapping[ResponseComputeGroup, ResponseScoreBatch]:
        edge_count = (
            frame.num_rows
            if isinstance(frame, ScoredPairArrays)
            else int(len(frame))
        )
        if isinstance(frame, ScoredPairArrays):
            cancel_ids = np.asarray(
                frame.array("cancel_order_id"), dtype=np.int64
            )
            cancel_sequences = np.asarray(
                frame.array("cancel_seq"), dtype=np.int64
            )
            cancel_timestamps = np.asarray(
                frame.array("cancel_ts")
            ).astype("datetime64[ns]").view(np.int64)
            replacement_ids = np.asarray(
                frame.array("replacement_order_id"), dtype=np.int64
            )
            replacement_sequences = np.asarray(
                frame.array("replacement_submit_seq"), dtype=np.int64
            )
            replacement_timestamps = np.asarray(
                frame.array("replacement_submit_ts")
            ).astype("datetime64[ns]").view(np.int64)
            directed_changes = np.asarray(
                frame.array("directed_price_change_ticks"),
                dtype=np.float64,
            )
            cancel_remaining = np.asarray(
                frame.array("cancel_remaining_before"),
                dtype=np.float64,
            )
            replacement_quantities = np.asarray(
                frame.array("replacement_submit_qty"),
                dtype=np.float64,
            )
            link_scores = np.asarray(
                frame.array("edge_score"), dtype=np.float64
            )
            abs_delta_t = np.asarray(
                frame.array("abs_delta_t_seconds"),
                dtype=np.float64,
            )
            sides = np.asarray(frame.array("side")).astype(str)
            cancel_anchor_positions = frame.cancel_anchor_position
        else:
            cancel_ids = pd.to_numeric(
                frame["cancel_order_id"], errors="raise"
            ).to_numpy(dtype=np.int64)
            cancel_sequences = pd.to_numeric(
                frame["cancel_seq"], errors="raise"
            ).to_numpy(dtype=np.int64)
            cancel_timestamps = pd.to_datetime(
                frame["cancel_ts"], errors="raise"
            ).astype("int64").to_numpy(dtype=np.int64)
            replacement_ids = pd.to_numeric(
                frame["replacement_order_id"], errors="raise"
            ).to_numpy(dtype=np.int64)
            replacement_sequences = pd.to_numeric(
                frame["replacement_submit_seq"], errors="raise"
            ).to_numpy(dtype=np.int64)
            replacement_timestamps = pd.to_datetime(
                frame["replacement_submit_ts"], errors="raise"
            ).astype("int64").to_numpy(dtype=np.int64)
            directed_changes = pd.to_numeric(
                frame["directed_price_change_ticks"], errors="coerce"
            ).to_numpy(dtype=np.float64)
            cancel_remaining = pd.to_numeric(
                frame["cancel_remaining_before"], errors="coerce"
            ).to_numpy(dtype=np.float64)
            replacement_quantities = pd.to_numeric(
                frame["replacement_submit_qty"], errors="coerce"
            ).to_numpy(dtype=np.float64)
            link_scores = pd.to_numeric(
                frame["edge_score"], errors="coerce"
            ).to_numpy(dtype=np.float64)
            abs_delta_t = pd.to_numeric(
                frame["abs_delta_t_seconds"], errors="coerce"
            ).to_numpy(dtype=np.float64)
            sides = frame["side"].astype(str).to_numpy()
            cancel_anchor_positions = None
        action_sequences = np.minimum(
            cancel_sequences, replacement_sequences
        )
        action_timestamps_ns = np.where(
            replacement_sequences < cancel_sequences,
            replacement_timestamps,
            cancel_timestamps,
        ).astype(np.int64, copy=False)
        anchors = action_timestamps_ns
        action_signatures = tuple(
            dict.fromkeys(
                self.compute_groups[
                    group_position
                ].action_profile_signature
                for group_position in group_positions
            )
        )
        action_profile_started = time.perf_counter()
        batch_profiles = self._batch_action_profiles(
            signatures=action_signatures,
            cancel_ids=cancel_ids,
            cancel_sequences=cancel_sequences,
            replacement_ids=replacement_ids,
            directed_changes=directed_changes,
            cancel_remaining=cancel_remaining,
            replacement_quantities=replacement_quantities,
            cancel_positions=cancel_anchor_positions,
        )
        self._telemetry["response_batch_action_profile_seconds"] = float(
            self._telemetry["response_batch_action_profile_seconds"]
        ) + (time.perf_counter() - action_profile_started)
        action_mode_positions = {
            "aggressive": 0,
            "retreat": 1,
            "queue": 2,
        }
        consistency_started = time.perf_counter()
        batch_consistencies: dict[int, tuple[np.ndarray, ...]] = {}
        for group_position in group_positions:
            group = self.compute_groups[group_position]
            profile_arrays = batch_profiles[
                group.action_profile_signature
            ]
            group_consistencies = []
            for rule in group.rule_specs:
                mode_position = action_mode_positions.get(
                    rule.action_mode
                )
                if mode_position is None:
                    raise ValueError(
                        "unknown response action mode: "
                        f"{rule.action_mode!r}"
                    )
                group_consistencies.append(
                    np.minimum(
                        np.maximum(
                            np.multiply(
                                link_scores,
                                profile_arrays[mode_position],
                            ),
                            0.0,
                        ),
                        1.0,
                    )
                )
            batch_consistencies[group_position] = tuple(
                group_consistencies
            )
        self._telemetry["response_batch_consistency_seconds"] = float(
            self._telemetry["response_batch_consistency_seconds"]
        ) + (time.perf_counter() - consistency_started)
        lookup_anchor_positions = (
            self.context.cancel_prestate.positions(
                cancel_ids,
                cancel_sequences,
            )
            if cancel_anchor_positions is None
            else np.asarray(cancel_anchor_positions, dtype=np.int64)
        )
        lookup_needed = np.zeros(edge_count, dtype=bool)
        valid_anchors = lookup_anchor_positions >= 0
        group_upper_bounds: dict[int, np.ndarray] = {}
        group_initial_masks: dict[int, np.ndarray] = {}
        for group_position in group_positions:
            consistencies = batch_consistencies[group_position]
            upper_bound = np.maximum.reduce(consistencies)
            group_upper_bounds[group_position] = upper_bound
            existing = np.full(edge_count, -math.inf, dtype=np.float64)
            if np.any(valid_anchors):
                existing[valid_anchors] = self._local_best.score[
                    group_position,
                    lookup_anchor_positions[valid_anchors],
                ]
            nonzero_action = np.logical_or.reduce(
                tuple(values != 0.0 for values in consistencies)
            )
            group_initial = nonzero_action & (upper_bound >= existing)
            group_initial_masks[group_position] = group_initial
            lookup_needed |= group_initial
        adaptive_compact = (
            self.enable_adaptive_prelookup
            and self.enable_edge_pruning
            and edge_count >= self.adaptive_prelookup_min_edges
            and np.any(lookup_needed)
        )
        if adaptive_compact:
            lookup_needed, pilot_lower_bounds = self._adaptive_prelookup_mask(
                action_sequences=action_sequences,
                action_timestamps_ns=action_timestamps_ns,
                sides=sides,
                cancel_ids=cancel_ids,
                cancel_sequences=cancel_sequences,
                replacement_ids=replacement_ids,
                group_positions=group_positions,
                batch_consistencies=batch_consistencies,
                group_upper_bounds=group_upper_bounds,
                group_initial_masks=group_initial_masks,
                cancel_anchor_positions=lookup_anchor_positions,
                initial_mask=lookup_needed,
            )
            loose_positions = np.flatnonzero(lookup_needed)
            tight_bounds = self._adaptive_tight_group_upper_bounds(
                action_sequences=action_sequences,
                action_timestamps_ns=action_timestamps_ns,
                sides=sides,
                group_positions=group_positions,
                batch_consistencies=batch_consistencies,
                active_positions=loose_positions,
            )
            if tight_bounds is not None and pilot_lower_bounds:
                loose_anchors = lookup_anchor_positions[loose_positions]
                valid_loose_anchors = loose_anchors >= 0
                tight_group_initials: dict[int, np.ndarray] = {}
                tight_initial = np.zeros(len(loose_positions), dtype=bool)
                for group_position in group_positions:
                    candidates = group_initial_masks[group_position][
                        loose_positions
                    ]
                    keep = candidates & ~valid_loose_anchors
                    if np.any(valid_loose_anchors):
                        lower = pilot_lower_bounds[group_position]
                        keep[valid_loose_anchors] |= (
                            candidates[valid_loose_anchors]
                            & (
                                tight_bounds[group_position][
                                    valid_loose_anchors
                                ]
                                >= lower[
                                    loose_anchors[valid_loose_anchors]
                                ]
                            )
                        )
                    tight_group_initials[group_position] = keep
                    tight_initial |= keep
                tight_consistencies = {
                    group_position: tuple(
                        values[loose_positions]
                        for values in batch_consistencies[group_position]
                    )
                    for group_position in group_positions
                }
                tight_refined, _ = self._adaptive_prelookup_mask(
                    action_sequences=action_sequences[loose_positions],
                    action_timestamps_ns=action_timestamps_ns[
                        loose_positions
                    ],
                    sides=sides[loose_positions],
                    cancel_ids=cancel_ids[loose_positions],
                    cancel_sequences=cancel_sequences[loose_positions],
                    replacement_ids=replacement_ids[loose_positions],
                    group_positions=group_positions,
                    batch_consistencies=tight_consistencies,
                    group_upper_bounds=tight_bounds,
                    group_initial_masks=tight_group_initials,
                    cancel_anchor_positions=loose_anchors,
                    initial_mask=tight_initial,
                    pilot_edges_per_anchor=1,
                )
                lookup_needed = np.zeros(edge_count, dtype=bool)
                lookup_needed[loose_positions[tight_refined]] = True
                self._telemetry[
                    "response_adaptive_tight_bound_final_edges"
                ] = int(
                    self._telemetry[
                        "response_adaptive_tight_bound_final_edges"
                    ]
                ) + int(np.count_nonzero(lookup_needed))
            lookup_positions = np.flatnonzero(lookup_needed)
            compact_lookup = self._time_weighted_batch_lookup(
                action_sequences=action_sequences[lookup_positions],
                action_timestamps_ns=action_timestamps_ns[
                    lookup_positions
                ],
                sides=sides[lookup_positions],
                cancel_ids=cancel_ids[lookup_positions],
                replacement_ids=replacement_ids[lookup_positions],
                group_positions=group_positions,
            )
            if compact_lookup is not None:
                self._telemetry[
                    "response_time_weighted_prelookup_edges_pruned"
                ] = int(
                    self._telemetry[
                        "response_time_weighted_prelookup_edges_pruned"
                    ]
                ) + int(edge_count - len(lookup_positions))
                batch_reduce_started = time.perf_counter()
                batch_result = (
                    self._evaluate_signature_frame_batched_compact(
                        group_positions=group_positions,
                        batch_lookup=compact_lookup,
                        lookup_positions=lookup_positions,
                        lookup_mask=lookup_needed,
                        group_initial_masks=group_initial_masks,
                        batch_consistencies=batch_consistencies,
                        cancel_ids=cancel_ids,
                        cancel_sequences=cancel_sequences,
                        replacement_ids=replacement_ids,
                        replacement_sequences=replacement_sequences,
                        link_scores=link_scores,
                        abs_delta_t=abs_delta_t,
                        anchors=anchors,
                        cancel_anchor_positions=(
                            lookup_anchor_positions
                        ),
                    )
                )
                self._telemetry["response_batch_reduce_seconds"] = float(
                    self._telemetry["response_batch_reduce_seconds"]
                ) + (time.perf_counter() - batch_reduce_started)
                return batch_result
        batch_lookup = self._time_weighted_batch_lookup(
            action_sequences=action_sequences,
            action_timestamps_ns=action_timestamps_ns,
            sides=sides,
            cancel_ids=cancel_ids,
            replacement_ids=replacement_ids,
            group_positions=group_positions,
            edge_mask=lookup_needed,
        )
        candidate_state = ResponseCandidateState.allocate(
            compute_group_count=len(self.compute_groups),
            edge_count=edge_count,
        )
        self._last_candidate_state = candidate_state
        scores = np.full(
            (len(self.compute_groups), edge_count),
            np.nan,
            dtype=np.float64,
        )
        sources = np.full(
            (len(self.compute_groups), edge_count),
            self._source_codes["unavailable_action"],
            dtype=np.int32,
        )
        selected = np.zeros(
            (len(self.compute_groups), edge_count),
            dtype=bool,
        )
        if batch_lookup is not None:
            batch_reduce_started = time.perf_counter()
            batch_result = self._evaluate_signature_frame_batched(
                group_positions=group_positions,
                batch_lookup=batch_lookup,
                batch_consistencies=batch_consistencies,
                cancel_ids=cancel_ids,
                cancel_sequences=cancel_sequences,
                replacement_ids=replacement_ids,
                replacement_sequences=replacement_sequences,
                link_scores=link_scores,
                abs_delta_t=abs_delta_t,
                anchors=anchors,
                scores=scores,
                sources=sources,
                selected=selected,
                candidate_state=candidate_state,
                cancel_anchor_positions=cancel_anchor_positions,
            )
            self._telemetry["response_batch_reduce_seconds"] = float(
                self._telemetry["response_batch_reduce_seconds"]
            ) + (time.perf_counter() - batch_reduce_started)
            return batch_result
        response = self.context.response
        timestamps_ns = response.shock_timestamps.view(np.int64)
        evidence_left = int(
            np.searchsorted(
                timestamps_ns,
                response.evidence_start_ts_ns,
                side="left",
            )
        )
        for edge_position in range(edge_count):
            cancel_id = int(cancel_ids[edge_position])
            cancel_seq = int(cancel_sequences[edge_position])
            replacement_id = int(replacement_ids[edge_position])
            replacement_seq = int(replacement_sequences[edge_position])
            self._telemetry["response_current_edge"] = (
                f"{cancel_id}:{cancel_seq}:{replacement_id}"
            )
            self._telemetry["response_edges_seen"] = int(
                self._telemetry["response_edges_seen"]
            ) + 1
            action_seq = int(action_sequences[edge_position])
            action_ts_ns = int(action_timestamps_ns[edge_position])
            old = self.context.lifecycle.get(cancel_id)
            replacement = self.context.lifecycle.get(replacement_id)
            link_score = float(link_scores[edge_position])
            if (
                old is None
                or replacement is None
                or not math.isfinite(link_score)
            ):
                for group_position in group_positions:
                    selected[group_position, edge_position] = True
                self._telemetry["response_edges_unavailable"] = int(
                    self._telemetry["response_edges_unavailable"]
                ) + 1
                continue
            cancel_anchor_position = self.context.cancel_prestate.position(
                (cancel_id, cancel_seq)
            )
            consistencies_by_group: dict[int, tuple[float, ...]] = {}
            query_groups: list[int] = []
            for group_position in group_positions:
                group = self.compute_groups[group_position]
                self._telemetry["response_current_output"] = (
                    f"{group.base_logic}:{group.evaluator}"
                )
                consistencies = tuple(
                    float(values[edge_position])
                    for values in batch_consistencies[group_position]
                )
                consistencies_by_group[group_position] = consistencies
                upper_bound = max(consistencies, default=0.0)
                if all(value == 0.0 for value in consistencies):
                    selected[group_position, edge_position] = True
                    scores[group_position, edge_position] = 0.0
                    sources[group_position, edge_position] = (
                        self._source_codes["no_shock"]
                    )
                    self._telemetry[
                        "response_edges_zero_action_skipped"
                    ] = int(
                        self._telemetry[
                            "response_edges_zero_action_skipped"
                        ]
                    ) + 1
                    self._update_local_best(
                        group_position=group_position,
                        cancel_anchor_position=cancel_anchor_position,
                        edge_position=edge_position,
                        score=0.0,
                        abs_delta_t_seconds=float(
                            abs_delta_t[edge_position]
                        ),
                        replacement_submit_seq=replacement_seq,
                        replacement_order_id=replacement_id,
                    )
                    continue
                current_best = (
                    -math.inf
                    if cancel_anchor_position is None
                    else float(
                        self._local_best.score[
                            group_position, cancel_anchor_position
                        ]
                    )
                )
                if self.enable_edge_pruning and should_prune_response_output(
                    current_best,
                    upper_bound,
                ):
                    self._telemetry[
                        "response_edge_output_upper_bound_pruned"
                    ] = int(
                        self._telemetry[
                            "response_edge_output_upper_bound_pruned"
                        ]
                    ) + 1
                    continue
                selected[group_position, edge_position] = True
                query_groups.append(group_position)
            if not query_groups:
                self._telemetry["response_queries_avoided"] = int(
                    self._telemetry["response_queries_avoided"]
                ) + 1
                continue
            if batch_lookup is None:
                impact_positions = response.before_action(
                    str(sides[edge_position]),
                    action_seq=action_seq,
                    action_ts_ns=action_ts_ns,
                    lookback_seconds=response.response_lookback_seconds,
                    evidence_start_ts_ns=response.evidence_start_ts_ns,
                )
            else:
                lookup_left, lookup_right, _ = batch_lookup
                impact_positions = range(
                    int(lookup_left[edge_position]),
                    int(lookup_right[edge_position]),
                )
            selected_impact_rows = len(impact_positions)
            lower_ts_ns = max(
                action_ts_ns
                - round(
                    response.response_lookback_seconds
                    * 1_000_000_000
                ),
                response.evidence_start_ts_ns,
            )
            rejected_before_window = max(
                0,
                min(impact_positions.start, impact_positions.stop)
                - evidence_left,
            )
            self._telemetry[
                "response_outside_lookback_rejected_count"
            ] = int(
                self._telemetry[
                    "response_outside_lookback_rejected_count"
                ]
            ) + rejected_before_window
            if (
                selected_impact_rows
                and int(timestamps_ns[impact_positions.start])
                == lower_ts_ns
            ):
                self._telemetry[
                    "response_window_lower_bound_hits"
                ] = int(
                    self._telemetry[
                        "response_window_lower_bound_hits"
                    ]
                ) + 1
            self._telemetry["response_query_count"] = int(
                self._telemetry["response_query_count"]
            ) + 1
            self._telemetry["response_selected_impact_rows"] = int(
                self._telemetry["response_selected_impact_rows"]
            ) + selected_impact_rows
            self._telemetry["response_selected_impact_rows_max"] = max(
                int(self._telemetry["response_selected_impact_rows_max"]),
                selected_impact_rows,
            )
            block_started = time.perf_counter()
            if batch_lookup is None:
                impact_chunks = self._impact_position_chunks(
                    impact_positions=impact_positions,
                    query_groups=tuple(query_groups),
                    consistencies_by_group=consistencies_by_group,
                    candidate_state=candidate_state,
                    edge_position=edge_position,
                    side=str(sides[edge_position]),
                    cancel_id=cancel_id,
                    replacement_id=replacement_id,
                    action_seq=action_seq,
                    action_ts_ns=action_ts_ns,
                )
                for impact_chunk in impact_chunks:
                    self._scan_impact_chunk(
                        impact_chunk=impact_chunk,
                        query_groups=tuple(query_groups),
                        consistencies_by_group=consistencies_by_group,
                        candidate_state=candidate_state,
                        edge_position=edge_position,
                        side=str(sides[edge_position]),
                        cancel_id=cancel_id,
                        replacement_id=replacement_id,
                        action_seq=action_seq,
                        action_ts_ns=action_ts_ns,
                        timestamps_ns=timestamps_ns,
                    )
            else:
                _, _, rule_lookup = batch_lookup
                selected_positions: set[int] = set()
                for group_position in query_groups:
                    group = self.compute_groups[group_position]
                    for rule, consistency in zip(
                        group.rule_specs,
                        consistencies_by_group[group_position],
                        strict=True,
                    ):
                        if consistency == 0.0:
                            continue
                        rule_position = self._index_rule_positions[
                            rule.strength_column
                        ]
                        raw_scores, shock_sequences, winners = (
                            rule_lookup[
                                (
                                    group.kernel_signature,
                                    rule_position,
                                )
                            ]
                        )
                        winner = int(winners[edge_position])
                        if winner < 0:
                            continue
                        selected_positions.add(winner)
                        score = float(
                            np.minimum(
                                np.maximum(
                                    raw_scores[edge_position]
                                    * float(consistency),
                                    0.0,
                                ),
                                1.0,
                            )
                        )
                        update_best_response(
                            candidate_state,
                            compute_group_position=group_position,
                            edge_position=edge_position,
                            score=score,
                            shock_seq=int(
                                shock_sequences[edge_position]
                            ),
                            response_kind_code=self._source_codes[
                                rule.response_kind
                            ],
                        )
                self._telemetry[
                    "response_time_weighted_range_queries"
                ] = int(
                    self._telemetry[
                        "response_time_weighted_range_queries"
                    ]
                ) + 1
                self._telemetry[
                    "response_time_weighted_range_positions"
                ] = int(
                    self._telemetry[
                        "response_time_weighted_range_positions"
                    ]
                ) + len(selected_positions)
                self._telemetry["response_block_impacts_scanned"] = int(
                    self._telemetry["response_block_impacts_scanned"]
                ) + len(selected_positions)
            self._telemetry["response_block_query_seconds"] = float(
                self._telemetry["response_block_query_seconds"]
            ) + (time.perf_counter() - block_started)
            for group_position in query_groups:
                best = float(
                    candidate_state.score[
                        group_position, edge_position
                    ]
                )
                if best == -math.inf:
                    best = 0.0
                    source_code = self._source_codes["no_shock"]
                else:
                    source_code = int(
                        candidate_state.response_kind_code[
                            group_position, edge_position
                        ]
                    )
                scores[group_position, edge_position] = best
                sources[group_position, edge_position] = source_code
                self._update_local_best(
                    group_position=group_position,
                    cancel_anchor_position=cancel_anchor_position,
                    edge_position=edge_position,
                    score=best,
                    abs_delta_t_seconds=float(
                        abs_delta_t[edge_position]
                    ),
                    replacement_submit_seq=replacement_seq,
                    replacement_order_id=replacement_id,
                )
        result: dict[ResponseComputeGroup, ResponseScoreBatch] = {}
        for group_position in group_positions:
            result[self.compute_groups[group_position]] = ResponseScoreBatch(
                cancel_order_id=_readonly(cancel_ids.copy()),
                replacement_order_id=_readonly(replacement_ids.copy()),
                edge_score=_readonly(scores[group_position].copy()),
                response_action_ts_ns=_readonly(anchors.copy()),
                response_source_code=_readonly(
                    sources[group_position].copy()
                ),
                selected_mask=_readonly(
                    selected[group_position].copy()
                ),
                source_labels=self.source_labels,
            )
        return result

    def _scan_impact_chunk(
        self,
        *,
        impact_chunk: range,
        query_groups: tuple[int, ...],
        consistencies_by_group: Mapping[int, tuple[float, ...]],
        candidate_state: ResponseCandidateState,
        edge_position: int,
        side: str,
        cancel_id: int,
        replacement_id: int,
        action_seq: int,
        action_ts_ns: int,
        timestamps_ns: np.ndarray,
    ) -> None:
        response = self.context.response
        positions = np.arange(
            impact_chunk.start,
            impact_chunk.stop,
            impact_chunk.step,
            dtype=np.int64,
        )
        if not len(positions):
            return
        self._telemetry["response_block_impacts_scanned"] = int(
            self._telemetry["response_block_impacts_scanned"]
        ) + len(positions)
        valid = np.ones(len(positions), dtype=bool)
        exclusion_count = 0
        for offset, impact_position in enumerate(positions):
            triggers = response.trigger_ids_at(int(impact_position))
            if np.any(triggers == cancel_id) or np.any(
                triggers == replacement_id
            ):
                valid[offset] = False
                exclusion_count += 1
        self._telemetry["response_exclusion_rejects"] = int(
            self._telemetry["response_exclusion_rejects"]
        ) + exclusion_count
        valid &= timestamps_ns[positions] <= int(action_ts_ns)
        positions = positions[valid]
        if not len(positions):
            return
        side_offset = response.side_offset(side)
        if side_offset is None:
            return
        shock_timestamps = timestamps_ns[positions]
        shock_sequences = response.shock_sequences[positions]
        time_by_kernel: dict[ResponseKernelSignature, np.ndarray] = {}
        for group_position in query_groups:
            group = self.compute_groups[group_position]
            kernel = group.kernel_signature
            time_scores = time_by_kernel.get(kernel)
            if time_scores is None:
                time_scores = np.fromiter(
                    (
                        _response_time_kernel_hybrid_exact(
                            shock_ts_ns=int(shock_timestamp),
                            action_ts_ns=action_ts_ns,
                            shock_seq=int(shock_sequence),
                            action_seq=action_seq,
                            theta_wall_seconds=(
                                kernel.theta_wall_seconds
                            ),
                            theta_events=kernel.theta_events,
                            p=kernel.p,
                            boundary_start_ts_ns=(
                                response.kernel_boundary_start_ts_ns
                            ),
                            boundary_end_ts_ns=(
                                response.kernel_boundary_end_ts_ns
                            ),
                        )
                        for shock_timestamp, shock_sequence in zip(
                            shock_timestamps,
                            shock_sequences,
                            strict=True,
                        )
                    ),
                    dtype=np.float64,
                    count=len(positions),
                )
                time_by_kernel[kernel] = time_scores
            for rule, consistency in zip(
                group.rule_specs,
                consistencies_by_group[group_position],
                strict=True,
            ):
                if consistency == 0.0:
                    continue
                strengths = response.strengths[
                    rule.strength_column
                ].take(int(side_offset) + positions)
                eligible = strengths > 0.0
                if not np.any(eligible):
                    continue
                scores = np.multiply(
                    strengths[eligible],
                    time_scores[eligible],
                )
                scores = np.multiply(scores, float(consistency))
                scores = np.maximum(scores, 0.0)
                scores = np.minimum(scores, 1.0)
                eligible_positions = np.flatnonzero(eligible)
                best_score = float(np.max(scores))
                tied = np.flatnonzero(scores == best_score)
                tied_positions = eligible_positions[tied]
                best_offset = int(
                    tied_positions[
                        np.argmax(shock_sequences[tied_positions])
                    ]
                )
                update_best_response(
                    candidate_state,
                    compute_group_position=group_position,
                    edge_position=edge_position,
                    score=best_score,
                    shock_seq=int(shock_sequences[best_offset]),
                    response_kind_code=self._source_codes[
                        rule.response_kind
                    ],
                )

    def _impact_position_chunks(
        self,
        *,
        impact_positions: range,
        query_groups: tuple[int, ...],
        consistencies_by_group: Mapping[int, tuple[float, ...]],
        candidate_state: ResponseCandidateState,
        edge_position: int,
        side: str,
        cancel_id: int,
        replacement_id: int,
        action_seq: int,
        action_ts_ns: int,
    ) -> Iterator[range]:
        if self.execution_mode != "optimized":
            if impact_positions:
                yield impact_positions
            return
        index = self.context.response.block_index
        if not index.enabled:
            self._record_block_fallback(
                index.fallback_reason or "index_unavailable"
            )
            fallback_started = time.perf_counter()
            if impact_positions:
                yield impact_positions
            self._telemetry[
                "response_block_fused_fallback_seconds"
            ] = float(
                self._telemetry[
                    "response_block_fused_fallback_seconds"
                ]
            ) + (time.perf_counter() - fallback_started)
            return
        left = int(impact_positions.start)
        right = int(impact_positions.stop)
        if left >= right:
            return
        side_position = 0 if side == "B" else 1 if side == "S" else -1
        if side_position >= 0:
            range_positions = self._time_weighted_range_positions(
                left=left,
                right=right,
                query_groups=query_groups,
                consistencies_by_group=consistencies_by_group,
                side_position=side_position,
                cancel_id=cancel_id,
                replacement_id=replacement_id,
                action_ts_ns=action_ts_ns,
            )
            if range_positions is not None:
                self._telemetry[
                    "response_time_weighted_range_queries"
                ] = int(
                    self._telemetry[
                        "response_time_weighted_range_queries"
                    ]
                ) + 1
                self._telemetry[
                    "response_time_weighted_range_positions"
                ] = int(
                    self._telemetry[
                        "response_time_weighted_range_positions"
                    ]
                ) + len(range_positions)
                for position in range_positions:
                    yield range(position, position + 1)
                return
            self._telemetry[
                "response_time_weighted_range_fallbacks"
            ] = int(
                self._telemetry[
                    "response_time_weighted_range_fallbacks"
                ]
            ) + 1
        size = index.block_size
        first_full_block = (left + size - 1) // size
        last_full_block = right // size
        left_partial_end = min(right, first_full_block * size)
        if left < left_partial_end:
            yield range(left, left_partial_end)
        right_partial_start = max(
            left_partial_end,
            last_full_block * size,
        )
        if right_partial_start < right:
            yield range(right_partial_start, right)
        if first_full_block >= last_full_block:
            return
        if side_position < 0:
            self._record_block_fallback("unsupported_side")
            fallback_started = time.perf_counter()
            if left_partial_end < right_partial_start:
                yield range(left_partial_end, right_partial_start)
            self._telemetry[
                "response_block_fused_fallback_seconds"
            ] = float(
                self._telemetry[
                    "response_block_fused_fallback_seconds"
                ]
            ) + (time.perf_counter() - fallback_started)
            return
        response = self.context.response
        causal_right = int(
            np.searchsorted(
                response.shock_timestamps.view(np.int64),
                int(action_ts_ns),
                side="right",
            )
        )
        group_upper_cache: dict[tuple[int, int], float] = {}
        time_upper_cache: dict[
            tuple[int, ResponseKernelSignature], float
        ] = {}
        heap: list[tuple[float, int]] = []
        for node in index.covering_nodes(
            first_full_block,
            last_full_block,
        ):
            upper = self._node_upper_bound(
                node=node,
                query_groups=query_groups,
                consistencies_by_group=consistencies_by_group,
                side_position=side_position,
                action_seq=action_seq,
                action_ts_ns=action_ts_ns,
                causal_right=causal_right,
                group_upper_cache=group_upper_cache,
                time_upper_cache=time_upper_cache,
            )
            if not math.isfinite(upper):
                self._record_block_fallback("unsafe_node_bound")
                fallback_started = time.perf_counter()
                if left_partial_end < right_partial_start:
                    yield range(
                        left_partial_end,
                        right_partial_start,
                    )
                self._telemetry[
                    "response_block_fused_fallback_seconds"
                ] = float(
                    self._telemetry[
                        "response_block_fused_fallback_seconds"
                    ]
                ) + (time.perf_counter() - fallback_started)
                return
            heapq.heappush(heap, (-upper, int(node)))
            self._telemetry["response_block_nodes_pushed"] = int(
                self._telemetry["response_block_nodes_pushed"]
            ) + 1
        while heap:
            _, node = heapq.heappop(heap)
            if self._node_is_prunable(
                node=node,
                query_groups=query_groups,
                consistencies_by_group=consistencies_by_group,
                candidate_state=candidate_state,
                edge_position=edge_position,
                side_position=side_position,
                action_seq=action_seq,
                action_ts_ns=action_ts_ns,
                causal_right=causal_right,
                group_upper_cache=group_upper_cache,
                time_upper_cache=time_upper_cache,
            ):
                self._telemetry["response_block_nodes_pruned"] = int(
                    self._telemetry["response_block_nodes_pruned"]
                ) + 1
                continue
            left_child = node * 2 + 1
            if left_child >= index.node_count:
                self._telemetry["response_block_leaf_scans"] = int(
                    self._telemetry["response_block_leaf_scans"]
                ) + 1
                block = int(index.node_left_block[node])
                if block < index.block_count:
                    leaf_positions = self._time_weighted_leaf_positions(
                        node=node,
                        query_groups=query_groups,
                        side_position=side_position,
                        cancel_id=cancel_id,
                        replacement_id=replacement_id,
                        action_ts_ns=action_ts_ns,
                    )
                    if leaf_positions is None:
                        self._telemetry[
                            "response_time_weighted_argmax_fallbacks"
                        ] = int(
                            self._telemetry[
                                "response_time_weighted_argmax_fallbacks"
                            ]
                        ) + 1
                        yield range(
                            int(index.block_offsets[block]),
                            int(index.block_offsets[block + 1]),
                        )
                    else:
                        self._telemetry[
                            "response_time_weighted_argmax_leaf_scans"
                        ] = int(
                            self._telemetry[
                                "response_time_weighted_argmax_leaf_scans"
                            ]
                        ) + 1
                        for position in leaf_positions:
                            yield range(position, position + 1)
                continue
            for child in (left_child, left_child + 1):
                if (
                    int(index.node_left_block[child])
                    >= index.block_count
                ):
                    continue
                upper = self._node_upper_bound(
                    node=child,
                    query_groups=query_groups,
                    consistencies_by_group=consistencies_by_group,
                    side_position=side_position,
                    action_seq=action_seq,
                    action_ts_ns=action_ts_ns,
                    causal_right=causal_right,
                    group_upper_cache=group_upper_cache,
                    time_upper_cache=time_upper_cache,
                )
                if not math.isfinite(upper):
                    self._record_block_fallback("unsafe_node_bound")
                    block_left = int(index.node_left_block[child])
                    block_right = min(
                        int(index.node_right_block[child]),
                        index.block_count,
                    )
                    fallback_started = time.perf_counter()
                    fallback_left = int(
                        index.block_offsets[block_left]
                    )
                    fallback_right = int(
                        index.block_offsets[block_right]
                    )
                    if fallback_left < fallback_right:
                        yield range(fallback_left, fallback_right)
                    self._telemetry[
                        "response_block_fused_fallback_seconds"
                    ] = float(
                        self._telemetry[
                            "response_block_fused_fallback_seconds"
                        ]
                    ) + (time.perf_counter() - fallback_started)
                    continue
                heapq.heappush(heap, (-upper, child))
                self._telemetry["response_block_nodes_pushed"] = int(
                    self._telemetry["response_block_nodes_pushed"]
                ) + 1

    def _time_weighted_range_positions(
        self,
        *,
        left: int,
        right: int,
        query_groups: tuple[int, ...],
        consistencies_by_group: Mapping[int, tuple[float, ...]],
        side_position: int,
        cancel_id: int,
        replacement_id: int,
        action_ts_ns: int,
    ) -> tuple[int, ...] | None:
        """Return each active rule's exact p=1 winner over one query range."""

        if int(action_ts_ns) % 1_000 != 0:
            return None
        response = self.context.response
        index = response.block_index
        size = index.block_size
        first_full_block = (int(left) + size - 1) // size
        last_full_block = int(right) // size
        left_partial_end = min(int(right), first_full_block * size)
        right_partial_start = max(
            left_partial_end,
            last_full_block * size,
        )
        partial_parts = []
        if int(left) < left_partial_end:
            partial_parts.append(
                np.arange(int(left), left_partial_end, dtype=np.int64)
            )
        if right_partial_start < int(right):
            partial_parts.append(
                np.arange(
                    right_partial_start,
                    int(right),
                    dtype=np.int64,
                )
            )
        partial_positions = (
            np.concatenate(partial_parts)
            if partial_parts
            else np.empty(0, dtype=np.int64)
        )
        nodes = np.asarray(
            index.covering_nodes(
                first_full_block,
                last_full_block,
            ),
            dtype=np.int64,
        )
        selected: set[int] = set()
        handled_rules: set[
            tuple[ResponseKernelSignature, int]
        ] = set()
        for group_position in query_groups:
            group = self.compute_groups[group_position]
            kernel = group.kernel_signature
            argmax = self._time_weighted_node_argmax.get(kernel)
            weighted_events = self._time_weighted_event_values.get(
                kernel
            )
            if argmax is None or weighted_events is None:
                return None
            for rule, consistency in zip(
                group.rule_specs,
                consistencies_by_group[group_position],
                strict=True,
            ):
                if consistency == 0.0:
                    continue
                rule_position = self._index_rule_positions.get(
                    rule.strength_column
                )
                if rule_position is None:
                    return None
                rule_key = (kernel, rule_position)
                if rule_key in handled_rules:
                    continue
                handled_rules.add(rule_key)
                candidates: list[int] = []
                if len(nodes):
                    node_positions = argmax[
                        side_position,
                        rule_position,
                        nodes,
                    ].astype(np.int64, copy=False)
                    node_positions = node_positions[
                        node_positions >= 0
                    ]
                    if len(node_positions):
                        values = weighted_events[
                            side_position,
                            rule_position,
                            node_positions,
                        ]
                        maximum = float(np.max(values))
                        tied = node_positions[values == maximum]
                        candidates.append(int(np.max(tied)))
                if len(partial_positions):
                    values = weighted_events[
                        side_position,
                        rule_position,
                        partial_positions,
                    ]
                    maximum = float(np.max(values))
                    if maximum > 0.0:
                        tied = partial_positions[values == maximum]
                        candidates.append(int(np.max(tied)))
                if not candidates:
                    continue
                candidate_positions = np.asarray(
                    candidates,
                    dtype=np.int64,
                )
                values = weighted_events[
                    side_position,
                    rule_position,
                    candidate_positions,
                ]
                maximum = float(np.max(values))
                tied = candidate_positions[values == maximum]
                position = int(np.max(tied))
                triggers = response.trigger_ids_at(position)
                if np.any(triggers == int(cancel_id)) or np.any(
                    triggers == int(replacement_id)
                ):
                    replacement = (
                        self._time_weighted_rule_winner_excluding(
                            kernel=kernel,
                            side_position=side_position,
                            rule_position=rule_position,
                            left=int(left),
                            right=int(right),
                            excluded_position=position,
                            cancel_id=int(cancel_id),
                            replacement_id=int(replacement_id),
                        )
                    )
                    if replacement is None:
                        return None
                    if replacement < 0:
                        continue
                    position = replacement
                selected.add(position)
        return tuple(sorted(selected))

    def _time_weighted_rule_winner_excluding(
        self,
        *,
        kernel: ResponseKernelSignature,
        side_position: int,
        rule_position: int,
        left: int,
        right: int,
        excluded_position: int,
        cancel_id: int,
        replacement_id: int,
    ) -> int | None:
        """Find the exact next range winner after trigger-ID exclusions."""

        weighted_events = self._time_weighted_event_values[kernel]
        pending: list[tuple[float, int, int, int]] = []

        def push(segment_left: int, segment_right: int) -> None:
            position = self._time_weighted_rule_range_winner(
                kernel=kernel,
                side_position=side_position,
                rule_position=rule_position,
                left=segment_left,
                right=segment_right,
            )
            if position < 0:
                return
            value = float(
                weighted_events[
                    side_position,
                    rule_position,
                    position,
                ]
            )
            heapq.heappush(
                pending,
                (-value, -position, segment_left, segment_right),
            )

        push(int(left), int(excluded_position))
        push(int(excluded_position) + 1, int(right))
        retries = 0
        response = self.context.response
        while pending:
            _, negative_position, segment_left, segment_right = (
                heapq.heappop(pending)
            )
            position = -int(negative_position)
            triggers = response.trigger_ids_at(position)
            if not (
                np.any(triggers == int(cancel_id))
                or np.any(triggers == int(replacement_id))
            ):
                self._telemetry[
                    "response_time_weighted_range_exclusion_retries"
                ] = int(
                    self._telemetry[
                        "response_time_weighted_range_exclusion_retries"
                    ]
                ) + retries + 1
                return position
            retries += 1
            if retries >= 64:
                return None
            push(segment_left, position)
            push(position + 1, segment_right)
        self._telemetry[
            "response_time_weighted_range_exclusion_retries"
        ] = int(
            self._telemetry[
                "response_time_weighted_range_exclusion_retries"
            ]
        ) + retries + 1
        return -1

    def _time_weighted_rule_range_winner(
        self,
        *,
        kernel: ResponseKernelSignature,
        side_position: int,
        rule_position: int,
        left: int,
        right: int,
    ) -> int:
        """Return the exact aligned-time rule winner in ``[left, right)``."""

        if int(left) >= int(right):
            return -1
        index = self.context.response.block_index
        weighted_events = self._time_weighted_event_values[kernel]
        argmax = self._time_weighted_node_argmax[kernel]
        size = index.block_size
        first_full_block = (int(left) + size - 1) // size
        last_full_block = int(right) // size
        left_partial_end = min(int(right), first_full_block * size)
        right_partial_start = max(
            left_partial_end,
            last_full_block * size,
        )
        candidates: list[int] = []
        nodes = np.asarray(
            index.covering_nodes(
                first_full_block,
                last_full_block,
            ),
            dtype=np.int64,
        )
        if len(nodes):
            positions = argmax[
                side_position,
                rule_position,
                nodes,
            ].astype(np.int64, copy=False)
            positions = positions[positions >= 0]
            if len(positions):
                values = weighted_events[
                    side_position,
                    rule_position,
                    positions,
                ]
                maximum = float(np.max(values))
                candidates.append(int(np.max(positions[values == maximum])))
        partial_parts = []
        if int(left) < left_partial_end:
            partial_parts.append(
                np.arange(int(left), left_partial_end, dtype=np.int64)
            )
        if right_partial_start < int(right):
            partial_parts.append(
                np.arange(
                    right_partial_start,
                    int(right),
                    dtype=np.int64,
                )
            )
        if partial_parts:
            positions = np.concatenate(partial_parts)
            values = weighted_events[
                side_position,
                rule_position,
                positions,
            ]
            maximum = float(np.max(values))
            if maximum > 0.0:
                candidates.append(int(np.max(positions[values == maximum])))
        if not candidates:
            return -1
        positions = np.asarray(candidates, dtype=np.int64)
        values = weighted_events[
            side_position,
            rule_position,
            positions,
        ]
        maximum = float(np.max(values))
        return int(np.max(positions[values == maximum]))

    def _time_weighted_leaf_positions(
        self,
        *,
        node: int,
        query_groups: tuple[int, ...],
        side_position: int,
        cancel_id: int,
        replacement_id: int,
        action_ts_ns: int,
    ) -> tuple[int, ...] | None:
        """Return exact p=1 block winners, or fail closed to a block scan."""

        if int(action_ts_ns) % 1_000 != 0:
            return None
        response = self.context.response
        positions: set[int] = set()
        for group_position in query_groups:
            group = self.compute_groups[group_position]
            argmax = self._time_weighted_node_argmax.get(
                group.kernel_signature
            )
            if argmax is None:
                return None
            for rule in group.rule_specs:
                rule_position = self._index_rule_positions.get(
                    rule.strength_column
                )
                if rule_position is None:
                    return None
                position = int(
                    argmax[
                        side_position,
                        rule_position,
                        int(node),
                    ]
                )
                if position < 0:
                    continue
                triggers = response.trigger_ids_at(position)
                if np.any(triggers == int(cancel_id)) or np.any(
                    triggers == int(replacement_id)
                ):
                    return None
                positions.add(position)
        # Scanning the union is exact because p=1 is separable when both
        # action and shock timestamps have microsecond precision. Each rule's
        # score differs from its stored weighted value only by one positive
        # action/consistency scalar.
        return tuple(sorted(positions))

    def _node_is_prunable(
        self,
        *,
        node: int,
        query_groups: tuple[int, ...],
        consistencies_by_group: Mapping[int, tuple[float, ...]],
        candidate_state: ResponseCandidateState,
        edge_position: int,
        side_position: int,
        action_seq: int,
        action_ts_ns: int,
        causal_right: int,
        group_upper_cache: dict[tuple[int, int], float],
        time_upper_cache: dict[
            tuple[int, ResponseKernelSignature], float
        ],
    ) -> bool:
        for group_position in query_groups:
            upper = self._node_group_upper_bound(
                node=node,
                group_position=group_position,
                consistencies=consistencies_by_group[group_position],
                side_position=side_position,
                action_seq=action_seq,
                action_ts_ns=action_ts_ns,
                causal_right=causal_right,
                group_upper_cache=group_upper_cache,
                time_upper_cache=time_upper_cache,
            )
            current = float(
                candidate_state.score[
                    group_position, edge_position
                ]
            )
            if not should_prune_response_output(current, upper):
                return False
        return True

    def _node_upper_bound(
        self,
        *,
        node: int,
        query_groups: tuple[int, ...],
        consistencies_by_group: Mapping[int, tuple[float, ...]],
        side_position: int,
        action_seq: int,
        action_ts_ns: int,
        causal_right: int,
        group_upper_cache: dict[tuple[int, int], float],
        time_upper_cache: dict[
            tuple[int, ResponseKernelSignature], float
        ],
    ) -> float:
        values = [
            self._node_group_upper_bound(
                node=node,
                group_position=group_position,
                consistencies=consistencies_by_group[group_position],
                side_position=side_position,
                action_seq=action_seq,
                action_ts_ns=action_ts_ns,
                causal_right=causal_right,
                group_upper_cache=group_upper_cache,
                time_upper_cache=time_upper_cache,
            )
            for group_position in query_groups
        ]
        return max(values, default=0.0)

    def _node_group_upper_bound(
        self,
        *,
        node: int,
        group_position: int,
        consistencies: tuple[float, ...],
        side_position: int,
        action_seq: int,
        action_ts_ns: int,
        causal_right: int,
        group_upper_cache: dict[tuple[int, int], float],
        time_upper_cache: dict[
            tuple[int, ResponseKernelSignature], float
        ],
    ) -> float:
        cache_key = (int(node), int(group_position))
        if cache_key in group_upper_cache:
            return group_upper_cache[cache_key]
        response = self.context.response
        index = response.block_index
        block_left = int(index.node_left_block[node])
        block_right = min(
            int(index.node_right_block[node]),
            index.block_count,
        )
        if block_left >= block_right:
            group_upper_cache[cache_key] = 0.0
            return 0.0
        event_left = int(index.block_offsets[block_left])
        event_right = int(index.block_offsets[block_right])
        timestamps_ns = response.shock_timestamps.view(np.int64)
        node_causal_right = min(event_right, int(causal_right))
        if node_causal_right <= event_left:
            group_upper_cache[cache_key] = 0.0
            return 0.0
        latest = node_causal_right - 1
        kernel = self.compute_groups[
            group_position
        ].kernel_signature
        weighted_maxima = self._time_weighted_node_maxima.get(kernel)
        if weighted_maxima is not None:
            origin_us, origin_seq = self._time_weighted_origins[kernel]
            action_exponent = -0.5 * (
                (
                    (
                        (int(action_ts_ns) // 1_000)
                        - origin_us
                    )
                    * 1e-6
                    / kernel.theta_wall_seconds
                )
                + (
                    (int(action_seq) - origin_seq)
                    / kernel.theta_events
                )
            )
            # ``Timedelta.total_seconds`` floors a positive ns distance to
            # microseconds. Relative timestamp floors can differ by one
            # microsecond, so this extra term is a conservative exact bound.
            action_exponent += (
                0.5e-6 / kernel.theta_wall_seconds
            )
            # Formal event distance is ``max(action_seq-shock_seq-1, 0)``.
            # Response windows only contain strictly earlier shock sequences.
            action_exponent += 0.5 / kernel.theta_events
            action_exponent += 1e-12
            action_upper = math.nextafter(
                math.exp(action_exponent), math.inf
            )
            best = 0.0
            group = self.compute_groups[group_position]
            for rule, consistency_upper in zip(
                group.rule_specs,
                consistencies,
                strict=True,
            ):
                rule_position = self._index_rule_positions.get(
                    rule.strength_column
                )
                if rule_position is None:
                    group_upper_cache[cache_key] = math.nan
                    return math.nan
                upper = upward_score_product_bound(
                    float(
                        weighted_maxima[
                            side_position,
                            rule_position,
                            node,
                        ]
                    ),
                    action_upper,
                    consistency_upper,
                )
                if not math.isfinite(upper):
                    group_upper_cache[cache_key] = math.nan
                    return math.nan
                best = max(best, upper)
            group_upper_cache[cache_key] = best
            return best
        time_cache_key = (int(node), kernel)
        time_upper = time_upper_cache.get(time_cache_key)
        if time_upper is None:
            time_upper = _response_time_kernel_hybrid_exact(
                shock_ts_ns=int(timestamps_ns[latest]),
                action_ts_ns=action_ts_ns,
                shock_seq=int(response.shock_sequences[latest]),
                action_seq=int(action_seq),
                theta_wall_seconds=kernel.theta_wall_seconds,
                theta_events=kernel.theta_events,
                p=kernel.p,
                boundary_start_ts_ns=(
                    response.kernel_boundary_start_ts_ns
                ),
                boundary_end_ts_ns=(
                    response.kernel_boundary_end_ts_ns
                ),
            )
            time_upper_cache[time_cache_key] = time_upper
        best = 0.0
        group = self.compute_groups[group_position]
        for rule, consistency_upper in zip(
            group.rule_specs,
            consistencies,
            strict=True,
        ):
            rule_position = self._index_rule_positions.get(
                rule.strength_column
            )
            if rule_position is None:
                group_upper_cache[cache_key] = math.nan
                return math.nan
            strength_upper = float(
                index.node_max_strength[
                    side_position,
                    rule_position,
                    node,
                ]
            )
            upper = upward_product_bound(
                strength_upper,
                time_upper,
                consistency_upper,
            )
            if not math.isfinite(upper):
                group_upper_cache[cache_key] = math.nan
                return math.nan
            best = max(best, upper)
        group_upper_cache[cache_key] = best
        return best

    def _record_block_fallback(self, reason: str) -> None:
        self._telemetry["response_block_fused_fallbacks"] = int(
            self._telemetry["response_block_fused_fallbacks"]
        ) + 1
        reasons = self._telemetry["response_block_fallback_reasons"]
        assert isinstance(reasons, dict)
        reasons[str(reason)] = int(reasons.get(str(reason), 0)) + 1

    def _update_local_best(
        self,
        *,
        group_position: int,
        cancel_anchor_position: int | None,
        edge_position: int,
        score: float,
        abs_delta_t_seconds: float,
        replacement_submit_seq: int,
        replacement_order_id: int,
    ) -> None:
        del edge_position
        if cancel_anchor_position is None or not math.isfinite(score):
            return
        self._local_best.update(
            compute_group_position=group_position,
            cancel_anchor_position=cancel_anchor_position,
            score=score,
            abs_delta_t_seconds=abs_delta_t_seconds,
            replacement_submit_seq=replacement_submit_seq,
            replacement_order_id=replacement_order_id,
        )


def compare_response_batches_exact(
    expected: ResponseScoreBatch,
    actual: ResponseScoreBatch,
    *,
    code: str,
    date: str,
    output_identity: object,
) -> None:
    """Fail closed on any real-stock legacy/fused intermediate mismatch."""

    comparisons = {
        "cancel_order_id": np.array_equal(
            expected.cancel_order_id, actual.cancel_order_id
        ),
        "replacement_order_id": np.array_equal(
            expected.replacement_order_id,
            actual.replacement_order_id,
        ),
        "edge_score": np.array_equal(
            expected.edge_score,
            actual.edge_score,
            equal_nan=True,
        ),
        "response_action_ts_ns": np.array_equal(
            expected.response_action_ts_ns,
            actual.response_action_ts_ns,
        ),
        "response_source_code": np.array_equal(
            expected.response_source_code,
            actual.response_source_code,
        ),
        "source_labels": expected.source_labels == actual.source_labels,
        "selected_mask": np.array_equal(
            expected.selected_mask,
            actual.selected_mask,
        ),
    }
    failed = tuple(
        name for name, matches in comparisons.items() if not matches
    )
    if not failed:
        return
    edge = "unavailable"
    count = min(
        len(expected.cancel_order_id),
        len(actual.cancel_order_id),
    )
    for position in range(count):
        if (
            int(expected.cancel_order_id[position])
            != int(actual.cancel_order_id[position])
            or int(expected.replacement_order_id[position])
            != int(actual.replacement_order_id[position])
            or not (
                (
                    math.isnan(float(expected.edge_score[position]))
                    and math.isnan(float(actual.edge_score[position]))
                )
                or float(expected.edge_score[position])
                == float(actual.edge_score[position])
            )
        ):
            edge = (
                f"{int(expected.cancel_order_id[position])}:"
                f"{int(expected.replacement_order_id[position])}"
            )
            break
    raise ValueError(
        "response exactness mismatch "
        f"code={code} date={date} output={output_identity!r} "
        f"edge={edge} fields={failed}"
    )


def _response_action_profile_values(
    context: PairStockContext,
    signature: ResponseActionProfileSignature,
    *,
    cancel_id: int,
    cancel_seq: int,
    replacement_id: int,
    directed_price_change: float,
    cancel_remaining_before: float,
    replacement_submit_qty: float,
) -> tuple[float, float, float]:
    cancel = context.cancel_prestate.get((cancel_id, cancel_seq))
    replacement = context.order_prestate.get(replacement_id)
    old_ahead = _finite_non_negative(
        None if cancel is None else cancel.get("qty_ahead_pre")
    )
    new_ahead = _finite_non_negative(
        None if replacement is None else replacement.get("qty_ahead_pre")
    )
    return response_action_profile_values(
        directed_price_change=directed_price_change,
        cancel_remaining_before=cancel_remaining_before,
        replacement_submit_qty=replacement_submit_qty,
        old_qty_ahead=old_ahead,
        new_qty_ahead=new_ahead,
        c_price=signature.c_price,
        c_quantity_reduction=signature.c_quantity_reduction,
        c_queue_improvement=signature.c_queue_improvement,
    )


def response_action_profile_values(
    *,
    directed_price_change: float,
    cancel_remaining_before: float,
    replacement_submit_qty: float,
    old_qty_ahead: float | None = None,
    new_qty_ahead: float | None = None,
    c_price: float = 1.0,
    c_quantity_reduction: float = 1.0,
    c_queue_improvement: float = 1.0,
) -> tuple[float, float, float]:
    """Public, side-effect-free aggressive/retreat/queue action profile."""

    directed = (
        float(directed_price_change)
        if math.isfinite(float(directed_price_change))
        else None
    )
    aggressive = (
        sat(max(directed, 0.0), c=c_price) if directed is not None else 0.0
    )
    retreat_price = (
        sat(max(-directed, 0.0), c=c_price) if directed is not None else 0.0
    )
    old_qty = (
        float(cancel_remaining_before)
        if math.isfinite(float(cancel_remaining_before))
        and float(cancel_remaining_before) > 0.0
        else None
    )
    new_qty = (
        float(replacement_submit_qty)
        if math.isfinite(float(replacement_submit_qty))
        and float(replacement_submit_qty) >= 0.0
        else None
    )
    quantity_reduction = (
        sat(
            max(old_qty - new_qty, 0.0) / old_qty,
            c=c_quantity_reduction,
        )
        if old_qty is not None and new_qty is not None
        else 0.0
    )
    old_ahead = _finite_non_negative(old_qty_ahead)
    new_ahead = _finite_non_negative(new_qty_ahead)
    if old_ahead is None or new_ahead is None or old_ahead <= 0.0:
        queue = 0.0
    else:
        queue = sat(
            max(old_ahead - new_ahead, 0.0) / old_ahead,
            c=c_queue_improvement,
        )
    return aggressive, max(retreat_price, quantity_reduction), queue


@dataclass(frozen=True)
class CausalTriggerIndex:
    """Side-aware impact index supporting linear-time batched latency queries."""

    times_by_side: Mapping[str, np.ndarray]
    strengths_by_side: Mapping[str, Mapping[str, np.ndarray]]
    event_count: int

    @classmethod
    def from_market_impacts(cls, frame: pd.DataFrame) -> "CausalTriggerIndex":
        virtual_columns = {
            "liquidity_shock": (
                "queue_dilution_strength",
                "aggressive_trade_pressure_strength",
                "own_bbo_retreat_strength",
                "spread_widening_strength",
            ),
            "directional_shock": (
                "aggressive_trade_pressure_strength",
                "aggressive_imbalance_flip_strength",
                "retreat_imbalance_flip_strength",
            ),
        }
        if frame.empty:
            empty = np.empty(0, dtype=np.int64)
            empty.setflags(write=False)
            strengths = MappingProxyType(
                {
                    side: MappingProxyType(
                        {
                            name: np.empty(0, dtype=np.float64)
                            for name in (*MARKET_IMPACT_STRENGTH_COLUMNS, *virtual_columns)
                        }
                    )
                    for side in ("B", "S")
                }
            )
            for mapping in strengths.values():
                for values in mapping.values():
                    values.setflags(write=False)
            return cls(
                times_by_side=MappingProxyType({"B": empty, "S": empty}),
                strengths_by_side=strengths,
                event_count=0,
            )
        required = {"shock_ts", "response_side", *MARKET_IMPACT_STRENGTH_COLUMNS}
        missing = sorted(required.difference(frame.columns))
        if missing:
            raise KeyError(f"market impacts are missing trigger columns: {missing}")
        times_by_side: dict[str, np.ndarray] = {}
        strengths_by_side: dict[str, Mapping[str, np.ndarray]] = {}
        for side in ("B", "S"):
            selected = frame.loc[
                frame["response_side"].astype("string").str.upper().eq(side)
            ].copy()
            selected["__shock_ns"] = pd.to_datetime(
                selected["shock_ts"], errors="raise"
            ).astype("int64")
            selected = selected.sort_values("__shock_ns", kind="mergesort")
            times = selected["__shock_ns"].to_numpy(dtype=np.int64, copy=True)
            mapping: dict[str, np.ndarray] = {}
            for column in MARKET_IMPACT_STRENGTH_COLUMNS:
                values = pd.to_numeric(selected[column], errors="coerce").fillna(0.0).to_numpy(
                    dtype=np.float64, copy=True
                )
                np.clip(values, 0.0, 1.0, out=values)
                values.setflags(write=False)
                mapping[column] = values
            for name, columns in virtual_columns.items():
                if len(selected):
                    values = np.max(
                        np.column_stack([mapping[column] for column in columns]),
                        axis=1,
                    )
                else:
                    values = np.empty(0, dtype=np.float64)
                values.setflags(write=False)
                mapping[name] = values
            times.setflags(write=False)
            times_by_side[side] = times
            strengths_by_side[side] = MappingProxyType(mapping)
        return cls(
            times_by_side=MappingProxyType(times_by_side),
            strengths_by_side=MappingProxyType(strengths_by_side),
            event_count=int(len(frame)),
        )

    def strongest_before(
        self,
        action_timestamps: pd.Series | np.ndarray,
        action_sides: pd.Series | np.ndarray,
        *,
        strength: str,
        max_latency_seconds: float,
        relation: str = "same",
    ) -> np.ndarray:
        """Return the strongest strictly-prior compatible trigger per action."""

        latency = float(max_latency_seconds)
        if not math.isfinite(latency) or latency <= 0.0:
            raise ValueError("max_latency_seconds must be finite and positive")
        relation_value = str(relation).strip().lower()
        if relation_value not in {"same", "opposite"}:
            raise ValueError("trigger relation must be same or opposite")
        query_times = pd.to_datetime(action_timestamps, errors="coerce").astype("int64").to_numpy(
            dtype=np.int64, copy=False
        ) if isinstance(action_timestamps, pd.Series) else pd.to_datetime(action_timestamps, errors="coerce").astype("int64")
        query_times = np.asarray(query_times, dtype=np.int64)
        sides = pd.Series(action_sides, copy=False).astype("string").str.upper().to_numpy()
        if sides.shape != query_times.shape:
            raise ValueError("action timestamps and sides must share one shape")
        result = np.zeros(len(query_times), dtype=np.float64)
        for action_side in ("B", "S"):
            target_side = action_side
            if relation_value == "opposite":
                target_side = "S" if action_side == "B" else "B"
            positions = np.flatnonzero(sides == action_side)
            if len(positions):
                result[positions] = self._strongest_for_side(
                    query_times[positions],
                    side=target_side,
                    strength=strength,
                    max_latency_seconds=latency,
                )
        result.setflags(write=False)
        return result

    def strongest_directional_before(
        self,
        action_timestamps: pd.Series | np.ndarray,
        *,
        max_latency_seconds: float,
    ) -> tuple[np.ndarray, np.ndarray]:
        query_times = pd.to_datetime(action_timestamps, errors="coerce").astype("int64").to_numpy(
            dtype=np.int64, copy=False
        ) if isinstance(action_timestamps, pd.Series) else np.asarray(
            pd.to_datetime(action_timestamps, errors="coerce").astype("int64"),
            dtype=np.int64,
        )
        buy = self._strongest_for_side(
            query_times,
            side="B",
            strength="directional_shock",
            max_latency_seconds=max_latency_seconds,
        )
        sell = self._strongest_for_side(
            query_times,
            side="S",
            strength="directional_shock",
            max_latency_seconds=max_latency_seconds,
        )
        strength = np.maximum(buy, sell)
        direction = np.where(
            strength > 0.0,
            np.where(buy >= sell, 1.0, -1.0),
            0.0,
        )
        strength.setflags(write=False)
        direction.setflags(write=False)
        return strength, direction

    def _strongest_for_side(
        self,
        query_times: np.ndarray,
        *,
        side: str,
        strength: str,
        max_latency_seconds: float,
    ) -> np.ndarray:
        event_times = self.times_by_side[side]
        mapping = self.strengths_by_side[side]
        if strength not in mapping:
            raise KeyError(f"unknown trigger strength: {strength}")
        event_strength = mapping[strength]
        result = np.zeros(len(query_times), dtype=np.float64)
        if not len(event_times) or not len(query_times):
            return result
        latency_ns = int(round(float(max_latency_seconds) * 1.0e9))
        order = np.argsort(query_times, kind="mergesort")
        if _strongest_before_sorted_numba is not None:
            return _strongest_before_sorted_numba(
                np.asarray(event_times, dtype=np.int64),
                np.asarray(event_strength, dtype=np.float64),
                np.asarray(query_times, dtype=np.int64),
                np.asarray(order, dtype=np.int64),
                latency_ns,
            )
        candidate_heap: list[tuple[float, int]] = []
        first_live = 0
        available = 0
        for query_position in order:
            query = int(query_times[query_position])
            while available < len(event_times) and int(event_times[available]) < query:
                heapq.heappush(
                    candidate_heap,
                    (-float(event_strength[available]), available),
                )
                available += 1
            minimum_time = query - latency_ns
            while first_live < available and int(event_times[first_live]) < minimum_time:
                first_live += 1
            while candidate_heap and candidate_heap[0][1] < first_live:
                heapq.heappop(candidate_heap)
            if candidate_heap:
                result[query_position] = -candidate_heap[0][0]
        return result


def _finite_non_negative(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0.0 else None


def _action_mode_value(
    profile: tuple[float, float, float],
    action_mode: str,
) -> float:
    position = {"aggressive": 0, "retreat": 1, "queue": 2}.get(
        str(action_mode)
    )
    if position is None:
        raise ValueError(f"unknown response action mode: {action_mode!r}")
    return float(profile[position])


def _response_consistency(link_score: float, action: float) -> float:
    return min(max(float(link_score) * float(action), 0.0), 1.0)


def market_impacts_from_response_context(
    context: ResponseStockContext,
) -> pd.DataFrame:
    """Legacy-only exact view adapter for real-stock shadow comparisons."""

    event_count = context.event_count
    repeat = lambda values: np.repeat(np.asarray(values), 2)
    triggers = [
        tuple(int(value) for value in context.trigger_ids_at(position))
        for position in range(event_count)
    ]
    trigger_objects = np.empty(event_count, dtype=object)
    trigger_objects[:] = triggers
    payload: dict[str, object] = {
        "schema_version": np.full(
            event_count * 2,
            MARKET_IMPACT_SCHEMA_VERSION,
            dtype=object,
        ),
        "date": np.full(event_count * 2, context.date, dtype=object),
        "code": np.full(event_count * 2, context.code, dtype=object),
        "channel_no": repeat(context.channel_no),
        "shock_seq": repeat(context.shock_sequences),
        "shock_ts": repeat(context.shock_timestamps),
        "shock_event_pos": repeat(context.shock_event_positions),
        "shock_etype": repeat(context.shock_event_types.astype(object)),
        "trigger_order_ids": repeat(trigger_objects),
        "response_side": np.tile(
            np.asarray(["B", "S"], dtype=object),
            event_count,
        ),
    }
    for column, storage in context.strengths.items():
        side_major = storage.to_dense().reshape(2, event_count)
        payload[column] = side_major.T.reshape(-1)
    for column, values in context.common_numeric.items():
        payload[column] = repeat(values)
    result = pd.DataFrame(payload, columns=MARKET_IMPACT_COLUMNS)
    result.attrs.update(context.attrs)
    return result
