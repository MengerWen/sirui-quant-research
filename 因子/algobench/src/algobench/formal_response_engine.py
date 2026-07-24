"""Compact immutable stock context shared by pair and response scorers."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
import math
import time
from types import MappingProxyType
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from .formal_impacts import (
    MARKET_IMPACT_COLUMNS,
    MARKET_IMPACT_SCHEMA_VERSION,
    MARKET_IMPACT_STRENGTH_COLUMNS,
)
from .formal_primitives import sat, time_kernels

if TYPE_CHECKING:
    from .formal_engine import SharedArtifacts


_MISSING = object()
RESPONSE_EXECUTION_MODES = frozenset(
    {"legacy", "fused_scan", "optimized"}
)
_IMPACT_COMMON_NUMERIC_COLUMNS = (
    "normal_trade_qty",
    "visible_trade_depth",
    "short_volatility",
    "normal_volatility",
)
RESPONSE_EVALUATOR_IMPACT = "market_impact_exact_v1"
RESPONSE_EVALUATOR_QUEUE_LEGACY = "queue_dilution_legacy_v1"
RESPONSE_EVALUATOR_UNEXPECTED = "unexpected_response_v1"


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

    def retained_bytes(self) -> int:
        return int(
            self.cancel_order_id.nbytes
            + self.replacement_order_id.nbytes
            + self.edge_score.nbytes
            + self.response_action_ts_ns.nbytes
            + self.response_source_code.nbytes
            + self.selected_mask.nbytes
        )

    def to_frame(self, source: pd.DataFrame) -> pd.DataFrame:
        if len(source) != len(self.edge_score):
            raise ValueError("response batch/source row count mismatch")
        selected = np.asarray(self.selected_mask, dtype=bool)
        result = source.loc[selected].copy()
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
        return cls(key_values=keys, columns=columns)

    def position(self, key: int) -> int | None:
        value = int(key)
        position = int(np.searchsorted(self.key_values, value))
        if (
            position >= len(self.key_values)
            or int(self.key_values[position]) != value
        ):
            return None
        return position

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
        )


@dataclass(frozen=True)
class CancelColumnarLookup(Mapping[tuple[int, int], ColumnarRow]):
    order_ids: np.ndarray
    sequences: np.ndarray
    columns: Mapping[str, np.ndarray]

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
                columns=MappingProxyType({}),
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
        return cls(
            order_ids=ordered_ids,
            sequences=ordered_sequences,
            columns=columns,
        )

    def position(self, key: tuple[int, int]) -> int | None:
        order_id, sequence = int(key[0]), int(key[1])
        left = int(np.searchsorted(self.order_ids, order_id, side="left"))
        right = int(np.searchsorted(self.order_ids, order_id, side="right"))
        if left >= right:
            return None
        offset = int(
            np.searchsorted(
                self.sequences[left:right],
                sequence,
                side="left",
            )
        )
        position = left + offset
        if position >= right or int(self.sequences[position]) != sequence:
            return None
        return position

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
            + sum(array.nbytes for array in self.columns.values())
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

    def to_dense(self) -> np.ndarray:
        if self.dense is not None:
            return self.dense.copy()
        result = np.zeros(self.logical_length, dtype=np.float64)
        assert self.sparse_positions is not None
        assert self.sparse_values is not None
        result[self.sparse_positions] = self.sparse_values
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

    @property
    def event_count(self) -> int:
        return int(len(self.shock_sequences))

    def side_offset(self, side: str) -> int | None:
        if str(side) == "B":
            return 0
        if str(side) == "S":
            return self.event_count
        return None

    def between(
        self,
        side: str,
        *,
        lower_exclusive: int,
        upper_exclusive: int,
    ) -> range:
        if self.side_offset(side) is None or upper_exclusive <= lower_exclusive:
            return range(0)
        left = int(
            np.searchsorted(
                self.shock_sequences,
                int(lower_exclusive),
                side="right",
            )
        )
        right = int(
            np.searchsorted(
                self.shock_sequences,
                int(upper_exclusive),
                side="left",
            )
        )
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
) -> PairStockContext:
    """Build exactly one immutable lookup/response context for a stock-day."""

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
) -> ResponseStockContext:
    if frame.empty:
        return ResponseStockContext(
            code=code,
            date=date,
            channel_no=_readonly(np.empty(0, dtype=np.int64)),
            shock_sequences=_readonly(np.empty(0, dtype=np.int64)),
            shock_timestamps=_readonly(np.empty(0, dtype="datetime64[ns]")),
            shock_event_positions=_readonly(np.empty(0, dtype=np.int64)),
            shock_event_types=_readonly(np.empty(0, dtype="<U1")),
            trigger_offsets=_readonly(np.zeros(1, dtype=np.int64)),
            trigger_order_ids=_readonly(np.empty(0, dtype=np.int64)),
            strengths=MappingProxyType(
                {
                    column: StrengthColumn.from_values(
                        np.empty(0, dtype=np.float64)
                    )
                    for column in MARKET_IMPACT_STRENGTH_COLUMNS
                }
            ),
            common_numeric=MappingProxyType(
                {
                    column: _readonly(np.empty(0, dtype=np.float64))
                    for column in _IMPACT_COMMON_NUMERIC_COLUMNS
                }
            ),
            attrs=MappingProxyType(dict(frame.attrs)),
            source_order_proven=True,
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
    return ResponseStockContext(
        code=code,
        date=date,
        channel_no=_readonly(
            pd.to_numeric(buy["channel_no"], errors="raise").to_numpy(
                dtype=np.int64
            )
        ),
        shock_sequences=sequences,
        shock_timestamps=_readonly(
            pd.to_datetime(buy["shock_ts"], errors="raise").to_numpy(
                dtype="datetime64[ns]"
            )
        ),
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
        strengths=MappingProxyType(strengths),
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
        self._telemetry: dict[str, object] = {
            "response_execution_mode": mode,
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
            "response_selected_impact_rows": 0,
            "response_selected_impact_rows_max": 0,
            "response_fused_scan_seconds": 0.0,
        }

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
            + (
                0
                if self._last_candidate_state is None
                else self._last_candidate_state.retained_bytes()
            )
        )

    def evaluate(
        self,
        view: object,
        scored_by_signature: Mapping[object, pd.DataFrame],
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
        frame: pd.DataFrame,
        group_positions: tuple[int, ...],
    ) -> Mapping[ResponseComputeGroup, ResponseScoreBatch]:
        edge_count = int(len(frame))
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
        anchors = np.full(
            edge_count,
            np.iinfo(np.int64).min,
            dtype=np.int64,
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
        response = self.context.response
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
            action_seq = min(cancel_seq, replacement_seq)
            action_ts_ns = (
                int(replacement_timestamps[edge_position])
                if replacement_seq < cancel_seq
                else int(cancel_timestamps[edge_position])
            )
            anchors[edge_position] = action_ts_ns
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
            profile_cache: dict[
                ResponseActionProfileSignature,
                tuple[float, float, float],
            ] = {}
            profiles: dict[int, tuple[float, float, float]] = {}
            query_groups: list[int] = []
            for group_position in group_positions:
                group = self.compute_groups[group_position]
                self._telemetry["response_current_output"] = (
                    f"{group.base_logic}:{group.evaluator}"
                )
                action_signature = group.action_profile_signature
                profile = profile_cache.get(action_signature)
                if profile is None:
                    profile = _response_action_profile_values(
                        self.context,
                        action_signature,
                        cancel_id=cancel_id,
                        cancel_seq=cancel_seq,
                        replacement_id=replacement_id,
                        directed_price_change=float(
                            directed_changes[edge_position]
                        ),
                        cancel_remaining_before=float(
                            cancel_remaining[edge_position]
                        ),
                        replacement_submit_qty=float(
                            replacement_quantities[edge_position]
                        ),
                    )
                    profile_cache[action_signature] = profile
                profiles[group_position] = profile
                consistencies = tuple(
                    _response_consistency(
                        link_score,
                        _action_mode_value(profile, rule.action_mode),
                    )
                    for rule in group.rule_specs
                )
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
            impact_positions = response.between(
                str(sides[edge_position]),
                lower_exclusive=int(old.submit_seq),
                upper_exclusive=action_seq,
            )
            selected_impact_rows = len(impact_positions)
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
            for impact_position in impact_positions:
                triggers = response.trigger_ids_at(impact_position)
                if np.any(triggers == cancel_id) or np.any(
                    triggers == replacement_id
                ):
                    continue
                shock_ts_ns = int(
                    response.shock_timestamps[impact_position].astype(
                        "datetime64[ns]"
                    ).astype(np.int64)
                )
                if shock_ts_ns > action_ts_ns:
                    continue
                time_by_kernel: dict[ResponseKernelSignature, float] = {}
                for group_position in query_groups:
                    group = self.compute_groups[group_position]
                    kernel = group.kernel_signature
                    time_score = time_by_kernel.get(kernel)
                    if time_score is None:
                        time_score = time_kernels(
                            pd.Timestamp(shock_ts_ns, unit="ns"),
                            pd.Timestamp(action_ts_ns, unit="ns"),
                            int(
                                response.shock_sequences[
                                    impact_position
                                ]
                            ),
                            action_seq,
                            theta_wall_seconds=(
                                kernel.theta_wall_seconds
                            ),
                            theta_events=kernel.theta_events,
                            p=kernel.p,
                        ).hybrid
                        time_by_kernel[kernel] = time_score
                    profile = profiles[group_position]
                    for rule in group.rule_specs:
                        action = _action_mode_value(
                            profile, rule.action_mode
                        )
                        if action == 0.0:
                            continue
                        strength = response.strength_at(
                            rule.strength_column,
                            str(sides[edge_position]),
                            impact_position,
                        )
                        if strength <= 0.0:
                            continue
                        consistency = _response_consistency(
                            link_score, action
                        )
                        score = min(
                            max(
                                strength
                                * time_score
                                * consistency,
                                0.0,
                            ),
                            1.0,
                        )
                        update_best_response(
                            candidate_state,
                            compute_group_position=group_position,
                            edge_position=edge_position,
                            score=score,
                            shock_seq=int(
                                response.shock_sequences[
                                    impact_position
                                ]
                            ),
                            response_kind_code=self._source_codes[
                                rule.response_kind
                            ],
                        )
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
    directed = (
        directed_price_change
        if math.isfinite(directed_price_change)
        else None
    )
    aggressive = (
        sat(max(directed, 0.0), c=signature.c_price)
        if directed is not None
        else 0.0
    )
    retreat_price = (
        sat(max(-directed, 0.0), c=signature.c_price)
        if directed is not None
        else 0.0
    )
    old_qty = (
        cancel_remaining_before
        if math.isfinite(cancel_remaining_before)
        and cancel_remaining_before > 0.0
        else None
    )
    new_qty = (
        replacement_submit_qty
        if math.isfinite(replacement_submit_qty)
        and replacement_submit_qty >= 0.0
        else None
    )
    quantity_reduction = (
        sat(
            max(old_qty - new_qty, 0.0) / old_qty,
            c=signature.c_quantity_reduction,
        )
        if old_qty is not None and new_qty is not None
        else 0.0
    )
    cancel = context.cancel_prestate.get((cancel_id, cancel_seq))
    replacement = context.order_prestate.get(replacement_id)
    old_ahead = _finite_non_negative(
        None if cancel is None else cancel.get("qty_ahead_pre")
    )
    new_ahead = _finite_non_negative(
        None if replacement is None else replacement.get("qty_ahead_pre")
    )
    if old_ahead is None or new_ahead is None or old_ahead <= 0.0:
        queue = 0.0
    else:
        queue = sat(
            max(old_ahead - new_ahead, 0.0) / old_ahead,
            c=signature.c_queue_improvement,
        )
    return aggressive, max(retreat_price, quantity_reduction), queue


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
