"""Scale-free PLAN §3.8 cancel/replacement candidates and matching solvers.

Candidate construction is deliberately independent of calibrated kernel
scales.  The wide wall/event limits are computational crop guards only;
economic scales and weights are applied later by formal scorers.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
import hashlib
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import MappingProxyType
from typing import Callable, Iterator, Mapping, Sequence
from uuid import uuid4

import numpy as np
import pandas as pd
from .formal_datetime import to_datetime
import pyarrow as pa
import pyarrow.parquet as pq
try:
    from numba import njit
except ImportError:
    njit = None

from .formal_artifact_commit import (
    ArtifactComponent,
    ArtifactGeneration,
    resolve_artifact_components,
)
from .formal_candidate_gates import (
    CandidateGateConfig,
    evaluate_price_gate,
    seconds_to_nanoseconds,
)
from .formal_fixed_candidate_policy import (
    FIXED_CANDIDATE_POLICY,
    FIXED_CANDIDATE_POLICY_SCHEMA_VERSION,
    PRICE_SEMANTICS_VERSION,
)
from .formal_pair_observability import calibration_observability_mask
from .formal_pair_counts import complete_enumeration_counts
from .formal_pair_native import current_pair_native_execution, filter_window
from .formal_price_tick_telemetry import PriceTickTelemetry
from .formal_primitives import positive_exponential_decay_array, _ragged_window_pairs

from .formal_price_units import (
    PRICE_UNIT_SEMANTICS,
    QUOTE_METADATA_SCHEMA_VERSION,
    QuoteTickMetadata,
    raw_gaps_to_ticks,
    raw_prices_to_ticks,
)

SPECIAL_LANE_SIMILARITY_CONTRACT = "special_lane_similarity_theta_mkt_v1"
PAIR_CANDIDATE_SCHEMA_VERSION_V1 = "pair_candidates_v1"
PAIR_CANDIDATE_SCHEMA_VERSION_V2 = "pair_candidates_v2"
PAIR_CANDIDATE_SCHEMA_VERSION_V3 = "pair_candidates_v3"
PAIR_CANDIDATE_SCHEMA_VERSION_V4 = "pair_candidates_v4"
PAIR_CANDIDATE_SCHEMA_VERSION = "pair_candidates_v5"
PAIR_CANDIDATE_FINGERPRINT_VERSION_V2 = "pair_candidate_fingerprint_v2"
PAIR_CANDIDATE_FINGERPRINT_VERSION_V3 = "pair_candidate_fingerprint_v3"
PAIR_CANDIDATE_FINGERPRINT_VERSION_V4 = "pair_candidate_fingerprint_v4"
PAIR_CANDIDATE_FINGERPRINT_VERSION_V5 = "pair_candidate_fingerprint_v5"
DEFAULT_SEGMENT_ID = "continuous_0930_1030"
PAIR_CANDIDATE_COLUMNS_V1 = (
    "schema_version",
    "date",
    "code",
    "channel_no",
    "cancel_order_id",
    "cancel_seq",
    "cancel_ts",
    "replacement_order_id",
    "replacement_submit_seq",
    "replacement_submit_ts",
    "side",
    "sequence_mode",
    "cancel_segment_id",
    "replacement_segment_id",
    "delta_t_seconds",
    "delta_event_count",
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "cancel_event_qty",
    "cancel_remaining_before",
    "cancel_remaining_after",
    "replacement_submit_qty",
    "abs_log_qty_ratio_cancelled",
    "abs_log_qty_ratio_residual",
    "old_price_tick",
    "new_price_tick",
    "price_change_ticks",
    "directed_price_change_ticks",
    "abs_price_diff_ticks",
    "cancel_spread_ticks_pre",
    "price_distance_spread_units",
    "replace_live_at_cancel",
    "replace_traded_before_cancel",
)
PAIR_CANDIDATE_COLUMNS = PAIR_CANDIDATE_COLUMNS_V1
PAIR_CANDIDATE_BASE_COLUMNS_V2 = (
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
)
PAIR_CANDIDATE_GATE_COLUMNS = (
    "cancel_ord_type",
    "replacement_ord_type",
    "replacement_best_opponent_tick_pre",
    "replacement_effective_price_tick_pre",
    "qty_gate_distance_fraction",
    "qty_log_distance_best",
    "qty_reference_selected",
    "price_gate_lane",
    "price_gate_distance_ticks",
    "replacement_marketability",
    "candidate_gate_config_hash",
)
PAIR_CANDIDATE_BASE_COLUMNS_V4 = (
    *PAIR_CANDIDATE_BASE_COLUMNS_V2,
    *PAIR_CANDIDATE_GATE_COLUMNS,
)
PAIR_CANDIDATE_FIXED_POLICY_COLUMNS = (
    "candidate_policy_schema_version",
    "candidate_policy_hash",
    "quantity_gate_fraction",
    "quantity_distance_fraction",
    "quantity_selected_source",
    "ordinary_price_distance_ticks",
    "bbo_distance_ticks",
    "special_marketability_tick_gap",
    "price_hard_gate_applied",
    "quote_tick_rule_hash",
    "candidate_accepted_before_overlap",
    "overlap_accepted",
)
PAIR_CANDIDATE_BASE_COLUMNS = (
    *PAIR_CANDIDATE_BASE_COLUMNS_V4,
    *PAIR_CANDIDATE_FIXED_POLICY_COLUMNS,
)
PAIR_CANDIDATE_DERIVED_COLUMNS = (
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "abs_log_qty_ratio_cancelled",
    "abs_log_qty_ratio_residual",
    "abs_price_diff_ticks",
    "price_distance_spread_units",
)
PAIR_CANDIDATE_FILE_METADATA_KEYS = ("schema_version", "date", "code")
PAIR_CANDIDATE_CANONICAL_COLUMNS = (
    *PAIR_CANDIDATE_BASE_COLUMNS,
    *PAIR_CANDIDATE_DERIVED_COLUMNS,
    *PAIR_CANDIDATE_FILE_METADATA_KEYS,
)
PAIR_CANDIDATE_CANONICAL_COLUMNS_V4 = (
    *PAIR_CANDIDATE_BASE_COLUMNS_V4,
    *PAIR_CANDIDATE_DERIVED_COLUMNS,
    *PAIR_CANDIDATE_FILE_METADATA_KEYS,
)

_V1_INTEGER_COLUMNS = (
    "channel_no",
    "cancel_order_id",
    "cancel_seq",
    "replacement_order_id",
    "replacement_submit_seq",
)
_V1_FLOAT_COLUMNS = (
    "delta_t_seconds",
    "delta_event_count",
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "cancel_event_qty",
    "cancel_remaining_before",
    "cancel_remaining_after",
    "replacement_submit_qty",
    "abs_log_qty_ratio_cancelled",
    "abs_log_qty_ratio_residual",
    "old_price_tick",
    "new_price_tick",
    "price_change_ticks",
    "directed_price_change_ticks",
    "abs_price_diff_ticks",
    "cancel_spread_ticks_pre",
    "price_distance_spread_units",
    "replacement_best_opponent_tick_pre",
    "replacement_effective_price_tick_pre",
    "qty_gate_distance_fraction",
    "qty_log_distance_best",
    "price_gate_distance_ticks",
    "replacement_marketability",
    "quantity_gate_fraction",
    "quantity_distance_fraction",
    "ordinary_price_distance_ticks",
    "bbo_distance_ticks",
    "special_marketability_tick_gap",
)


def _arrow_field_for_pair_column(column: str) -> pa.Field:
    if column in _V1_INTEGER_COLUMNS:
        return pa.field(column, pa.int64(), nullable=False)
    if column in ("cancel_ts", "replacement_submit_ts"):
        return pa.field(column, pa.timestamp("ns"), nullable=False)
    if column in (
        "replace_live_at_cancel",
        "replace_traded_before_cancel",
        "price_hard_gate_applied",
        "candidate_accepted_before_overlap",
        "overlap_accepted",
    ):
        return pa.field(column, pa.bool_(), nullable=False)
    if column in _V1_FLOAT_COLUMNS:
        return pa.field(column, pa.float64(), nullable=True)
    return pa.field(column, pa.string(), nullable=False)


PAIR_CANDIDATE_ARROW_SCHEMA_V1 = pa.schema(
    [_arrow_field_for_pair_column(column) for column in PAIR_CANDIDATE_COLUMNS_V1]
)
PAIR_CANDIDATE_ARROW_SCHEMA_V2 = pa.schema(
    [_arrow_field_for_pair_column(column) for column in PAIR_CANDIDATE_BASE_COLUMNS_V2]
)
PAIR_CANDIDATE_ARROW_SCHEMA_V3 = pa.schema(
    [
        _arrow_field_for_pair_column(column)
        for column in PAIR_CANDIDATE_BASE_COLUMNS_V4
    ]
)
PAIR_CANDIDATE_ARROW_SCHEMA_V4 = PAIR_CANDIDATE_ARROW_SCHEMA_V3
PAIR_CANDIDATE_ARROW_SCHEMA_V5 = pa.schema(
    [_arrow_field_for_pair_column(column) for column in PAIR_CANDIDATE_BASE_COLUMNS]
)
_DERIVED_DEPENDENCIES = {
    "abs_delta_t_seconds": ("cancel_ts", "replacement_submit_ts"),
    "abs_delta_event_count": ("cancel_seq", "replacement_submit_seq"),
    "abs_log_qty_ratio_cancelled": ("cancel_event_qty", "replacement_submit_qty"),
    "abs_log_qty_ratio_residual": (
        "cancel_remaining_before",
        "replacement_submit_qty",
    ),
    "abs_price_diff_ticks": ("directed_price_change_ticks",),
    "price_distance_spread_units": (
        "directed_price_change_ticks",
        "cancel_spread_ticks_pre",
    ),
}

_AUDIT_METADATA_KEYS = (
    "replace_first_live_count",
    "replace_first_traded_count",
    "segment_rejected_count",
    "missing_segment_rejected_count",
    "pair_qty_gate_rejected_count",
    "pair_limit_price_gate_rejected_count",
    "pair_special_price_unobservable_rejected_count",
    "pair_gate_accepted_count",
    "pair_quantity_unobservable_rejected_count",
    "pair_quantity_distance_rejected_count",
    "pair_ordinary_price_unobservable_rejected_count",
    "pair_ordinary_price_distance_rejected_count",
)
_STATS_METADATA_KEYS = (
    "order_count",
    "valid_cancel_count",
    "raw_pair_count",
    "basic_rejected_count",
    "overlap_checked_count",
    "accepted_pair_count",
    "candidate_row_count",
    "batch_count",
    "max_raw_pair_count",
    "max_output_batch_rows",
    "arrow_bytes",
    "build_seconds",
    "prepare_seconds",
    "window_enumeration_seconds",
    "overlap_lookup_seconds",
    "arrow_encode_seconds",
    "parquet_write_seconds",
    "writer_open_seconds",
    "writer_close_seconds",
    "internal_finalize_seconds",
    "pair_gate_seconds",
    *_AUDIT_METADATA_KEYS,
)
PAIR_CANDIDATE_V4_REQUIRED_METADATA_KEYS = (
    "schema_version",
    "date",
    "code",
    "pair_candidate_window_seconds",
    "pair_candidate_window_events",
    "quantity_gate_fraction",
    "limit_price_gate_ticks",
    "response_lookback_seconds",
    "factor_window_id",
    "factor_window_spec_hash",
    "candidate_gate_config_hash",
    "price_unit_semantics",
    "quote_metadata_schema_version",
    "quote_metadata_hash",
    "quote_rule_sha256",
    "raw_units_per_tick",
    "pair_candidate_fingerprint_version",
)
PAIR_CANDIDATE_V5_REQUIRED_METADATA_KEYS = (
    "schema_version",
    "date",
    "code",
    "pair_candidate_window_seconds",
    "pair_candidate_window_events",
    "quantity_gate_fraction",
    "quantity_reference",
    "ordinary_price_hard_gate",
    "price_distance_threshold",
    "price_distance_threshold_unit",
    "response_lookback_seconds",
    "factor_window_id",
    "factor_window_spec_hash",
    "candidate_gate_config_hash",
    "candidate_policy_schema_version",
    "candidate_policy_hash",
    "price_semantics_version",
    "price_unit_semantics",
    "quote_metadata_schema_version",
    "quote_metadata_hash",
    "quote_rule_sha256",
    "raw_units_per_tick",
    "pair_candidate_fingerprint_version",
)
PAIR_CANDIDATE_V3_REQUIRED_METADATA_KEYS = (
    "schema_version",
    "date",
    "code",
    "pair_candidate_window_seconds",
    "pair_candidate_window_events",
    "quantity_gate_fraction",
    "limit_price_gate_ticks",
    "response_lookback_seconds",
    "factor_window_id",
    "factor_window_spec_hash",
    "candidate_gate_config_hash",
)
_PAIR_METADATA_PREFIX = "algobench.pair_candidates."


@dataclass(frozen=True)
class PairCandidateBatchConfig:
    # The hard row bound below, rather than a small cancel block, is the
    # memory-safety contract.  Larger cancel blocks avoid flushing thousands
    # of tiny post-gate batches into every downstream reducer.
    cancel_batch_size: int = 8192
    max_pairs_per_batch: int = 2_000_000
    parquet_row_group_rows: int = 250_000

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or value <= 0:
                raise ValueError(f"{field.name} must be a positive integer")


@dataclass(frozen=True)
class PairCandidateBuildTarget:
    path: Path
    is_uncommitted_unique_component: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", Path(self.path))


def _merge_sorted_unique_int64(
    current: np.ndarray,
    values: np.ndarray,
) -> np.ndarray:
    """Merge bounded order identities without per-edge Python objects."""

    left = np.asarray(current, dtype=np.int64)
    right = np.unique(np.asarray(values, dtype=np.int64))
    if left.size == 0:
        return right.copy()
    if right.size == 0:
        return left.copy()
    return np.union1d(left, right).astype(np.int64, copy=False)


@dataclass(frozen=True)
class PairCandidateBuildStats:
    order_count: int
    valid_cancel_count: int
    raw_pair_count: int
    basic_rejected_count: int
    overlap_checked_count: int
    accepted_pair_count: int
    candidate_row_count: int
    batch_count: int
    max_raw_pair_count: int
    max_output_batch_rows: int
    arrow_bytes: int
    build_seconds: float
    prepare_seconds: float
    window_enumeration_seconds: float
    overlap_lookup_seconds: float
    arrow_encode_seconds: float
    parquet_write_seconds: float
    writer_open_seconds: float
    writer_close_seconds: float
    internal_finalize_seconds: float
    pair_gate_seconds: float
    replace_first_live_count: int
    replace_first_traded_count: int
    segment_rejected_count: int
    missing_segment_rejected_count: int
    pair_qty_gate_rejected_count: int
    pair_limit_price_gate_rejected_count: int
    pair_special_price_unobservable_rejected_count: int
    pair_gate_accepted_count: int
    pair_quantity_unobservable_rejected_count: int = 0
    pair_quantity_distance_rejected_count: int = 0
    pair_ordinary_price_unobservable_rejected_count: int = 0
    pair_ordinary_price_distance_rejected_count: int = 0
    dispatch_seconds: float = 0.0
    sink_finish_seconds: float = 0.0
    fingerprint_seconds: float = 0.0

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name.endswith("_seconds"):
                if not math.isfinite(float(value)) or float(value) < 0:
                    raise ValueError(
                        f"{field.name} must be finite and non-negative"
                    )
            elif isinstance(value, bool) or int(value) != value or int(value) < 0:
                raise ValueError(f"{field.name} must be a non-negative integer")
        if self.accepted_pair_count != self.candidate_row_count:
            raise ValueError(
                "accepted_pair_count must equal candidate_row_count"
            )
        fixed_policy_counters_reconcile = (
            self.pair_qty_gate_rejected_count
            == self.pair_quantity_unobservable_rejected_count
            + self.pair_quantity_distance_rejected_count
            and self.pair_limit_price_gate_rejected_count
            == self.pair_ordinary_price_distance_rejected_count
        )
        early_rejected = (
            self.basic_rejected_count
            + self.segment_rejected_count
            + self.missing_segment_rejected_count
            + (
                self.pair_quantity_unobservable_rejected_count
                + self.pair_quantity_distance_rejected_count
                + self.pair_ordinary_price_unobservable_rejected_count
                + self.pair_ordinary_price_distance_rejected_count
                if fixed_policy_counters_reconcile
                else self.pair_qty_gate_rejected_count
                + self.pair_limit_price_gate_rejected_count
            )
            + self.pair_special_price_unobservable_rejected_count
        )
        if self.raw_pair_count != early_rejected + self.overlap_checked_count:
            raise ValueError(
                "raw pair funnel must equal early rejects plus overlap checks"
            )
        if self.pair_gate_accepted_count != self.overlap_checked_count:
            raise ValueError(
                "pair_gate_accepted_count must equal overlap_checked_count"
            )


@dataclass
class PairCandidateStore:
    path: Path
    stats: PairCandidateBuildStats
    schema_version: str = PAIR_CANDIDATE_SCHEMA_VERSION
    date: str = ""
    code: str = ""
    batch_size: int = 250_000
    _replacement_order_ids: np.ndarray | None = None
    _owns_path: bool = False
    _closed: bool = False
    _artifact_root: Path | None = None
    _generation_id: str | None = None
    _logical_fingerprint: str | None = None
    _pair_reduction_result: object | None = None
    _pair_scoring_mode: str = "store"
    _stream_telemetry: Mapping[str, object] = field(default_factory=dict)
    _metadata: Mapping[str, object] = field(default_factory=dict)

    @property
    def stream_telemetry(self) -> Mapping[str, object]:
        return MappingProxyType(dict(self._stream_telemetry))

    def __post_init__(self) -> None:
        self.path = Path(self.path)
        if self.schema_version not in {
            PAIR_CANDIDATE_SCHEMA_VERSION_V1,
            PAIR_CANDIDATE_SCHEMA_VERSION_V2,
            PAIR_CANDIDATE_SCHEMA_VERSION_V3,
            PAIR_CANDIDATE_SCHEMA_VERSION_V4,
            PAIR_CANDIDATE_SCHEMA_VERSION,
        }:
            raise ValueError(f"unsupported pair candidate schema: {self.schema_version!r}")
        if self.batch_size <= 0:
            raise ValueError("batch_size must be positive")
        _validate_pair_candidate_store(self)

    @property
    def empty(self) -> bool:
        return self.stats.candidate_row_count == 0

    def iter_record_batches(
        self,
        *,
        columns: Sequence[str] | None = None,
        batch_size: int | None = None,
        phase_sink: Callable[[str, float], None] | None = None,
    ) -> Iterator[pa.RecordBatch]:
        self._ensure_open()
        default_columns = (
            PAIR_CANDIDATE_BASE_COLUMNS_V2
            if self.schema_version == PAIR_CANDIDATE_SCHEMA_VERSION_V2
            else PAIR_CANDIDATE_BASE_COLUMNS_V4
            if self.schema_version
            in {
                PAIR_CANDIDATE_SCHEMA_VERSION_V3,
                PAIR_CANDIDATE_SCHEMA_VERSION_V4,
            }
            else PAIR_CANDIDATE_BASE_COLUMNS
        )
        requested = tuple(columns) if columns is not None else default_columns
        allowed_columns = (
            (
                *PAIR_CANDIDATE_BASE_COLUMNS_V2,
                *PAIR_CANDIDATE_DERIVED_COLUMNS,
                *PAIR_CANDIDATE_FILE_METADATA_KEYS,
            )
            if self.schema_version == PAIR_CANDIDATE_SCHEMA_VERSION_V2
            else PAIR_CANDIDATE_CANONICAL_COLUMNS_V4
            if self.schema_version
            in {
                PAIR_CANDIDATE_SCHEMA_VERSION_V3,
                PAIR_CANDIDATE_SCHEMA_VERSION_V4,
            }
            else PAIR_CANDIDATE_CANONICAL_COLUMNS
        )
        unknown = sorted(set(requested) - set(allowed_columns))
        if unknown:
            raise KeyError(
                f"{self.schema_version} does not provide pair candidate "
                f"columns: {unknown}"
            )
        size = self.batch_size if batch_size is None else _positive_integer(
            batch_size, "batch_size"
        )
        needs_derived = tuple(
            column for column in requested if column in PAIR_CANDIDATE_DERIVED_COLUMNS
        )
        needs_metadata = tuple(
            column for column in requested if column in PAIR_CANDIDATE_FILE_METADATA_KEYS
        )
        physical = set(requested) - set(needs_metadata)
        if self.schema_version in {
            PAIR_CANDIDATE_SCHEMA_VERSION_V2,
            PAIR_CANDIDATE_SCHEMA_VERSION_V3,
            PAIR_CANDIDATE_SCHEMA_VERSION_V4,
            PAIR_CANDIDATE_SCHEMA_VERSION,
        }:
            physical -= set(needs_derived)
            for column in needs_derived:
                physical.update(_DERIVED_DEPENDENCIES[column])
        physical_order = tuple(
            column
            for column in (
                PAIR_CANDIDATE_BASE_COLUMNS
                if self.schema_version
                in {
                    PAIR_CANDIDATE_SCHEMA_VERSION,
                }
                else PAIR_CANDIDATE_BASE_COLUMNS_V4
                if self.schema_version
                in {
                    PAIR_CANDIDATE_SCHEMA_VERSION_V3,
                    PAIR_CANDIDATE_SCHEMA_VERSION_V4,
                }
                else PAIR_CANDIDATE_BASE_COLUMNS_V2
                if self.schema_version == PAIR_CANDIDATE_SCHEMA_VERSION_V2
                else PAIR_CANDIDATE_COLUMNS_V1
            )
            if column in physical
        )
        parquet = pq.ParquetFile(self.path)
        batches = iter(
            parquet.iter_batches(
                batch_size=size,
                columns=list(physical_order),
            )
        )
        while True:
            read_started = time.perf_counter()
            try:
                batch = next(batches)
            except StopIteration:
                break
            if phase_sink is not None:
                phase_sink(
                    "pair_batch_read",
                    time.perf_counter() - read_started,
                )
            derive_started = time.perf_counter()
            if self.schema_version in {
                PAIR_CANDIDATE_SCHEMA_VERSION_V2,
                PAIR_CANDIDATE_SCHEMA_VERSION_V3,
                PAIR_CANDIDATE_SCHEMA_VERSION_V4,
                PAIR_CANDIDATE_SCHEMA_VERSION,
            }:
                derived = (
                    derive_pair_candidate_columns(batch, columns=needs_derived)
                    if needs_derived
                    else {}
                )
                projected = _project_v2_record_batch(
                    batch,
                    requested=requested,
                    derived=derived,
                    metadata={
                        "schema_version": self.schema_version,
                        "date": self.date,
                        "code": self.code,
                    },
                )
                if phase_sink is not None:
                    phase_sink(
                        "pair_column_derive",
                        time.perf_counter() - derive_started,
                    )
                yield projected
                continue
            projected = _project_v1_record_batch(
                batch,
                requested=requested,
                metadata={
                    "schema_version": self.schema_version,
                    "date": self.date,
                    "code": self.code,
                },
            )
            if phase_sink is not None:
                phase_sink(
                    "pair_column_derive",
                    time.perf_counter() - derive_started,
                )
            yield projected

    def iter_frames(
        self,
        *,
        columns: Sequence[str] | None = None,
        sequence: str = "both",
        include_derived: bool = False,
        include_file_metadata: bool = False,
        batch_size: int | None = None,
        phase_sink: Callable[[str, float], None] | None = None,
    ) -> Iterator[pd.DataFrame]:
        requested = (
            list(columns)
            if columns is not None
            else list(
                PAIR_CANDIDATE_BASE_COLUMNS_V2
                if self.schema_version == PAIR_CANDIDATE_SCHEMA_VERSION_V2
                else PAIR_CANDIDATE_BASE_COLUMNS_V4
                if self.schema_version
                in {
                    PAIR_CANDIDATE_SCHEMA_VERSION_V3,
                    PAIR_CANDIDATE_SCHEMA_VERSION_V4,
                }
                else PAIR_CANDIDATE_BASE_COLUMNS
            )
        )
        if include_derived:
            requested.extend(
                column
                for column in PAIR_CANDIDATE_DERIVED_COLUMNS
                if column not in requested
            )
        if include_file_metadata:
            requested.extend(
                column
                for column in PAIR_CANDIDATE_FILE_METADATA_KEYS
                if column not in requested
            )
        sequence_column_added = "sequence_mode" not in requested
        physical_request = [*requested]
        if sequence_column_added:
            physical_request.append("sequence_mode")
        for batch in self.iter_record_batches(
            columns=physical_request,
            batch_size=batch_size,
            phase_sink=phase_sink,
        ):
            derive_started = time.perf_counter()
            frame = batch.to_pandas()
            frame = filter_candidate_sequence(frame, sequence)
            if sequence_column_added:
                frame = frame.drop(columns=["sequence_mode"])
            projected = _normalise_canonical_frame(
                frame.loc[:, requested],
                columns=requested,
            )
            if phase_sink is not None:
                phase_sink(
                    "pair_column_derive",
                    time.perf_counter() - derive_started,
                )
            yield projected

    def replacement_order_ids(self) -> np.ndarray:
        if self._replacement_order_ids is not None:
            return np.asarray(
                self._replacement_order_ids,
                dtype=np.int64,
            ).copy()
        observed: set[int] = set()
        for batch in self.iter_record_batches(columns=["replacement_order_id"]):
            observed.update(
                np.asarray(batch.column(0), dtype=np.int64).tolist()
            )
        return np.asarray(sorted(observed), dtype=np.int64)

    def to_frame(
        self,
        *,
        include_derived: bool = False,
        include_file_metadata: bool = False,
    ) -> pd.DataFrame:
        """Materialize a compatibility/testing view; never use in production."""

        columns = list(
            PAIR_CANDIDATE_BASE_COLUMNS_V2
            if self.schema_version == PAIR_CANDIDATE_SCHEMA_VERSION_V2
            else PAIR_CANDIDATE_BASE_COLUMNS_V4
            if self.schema_version
            in {
                PAIR_CANDIDATE_SCHEMA_VERSION_V3,
                PAIR_CANDIDATE_SCHEMA_VERSION_V4,
            }
            else PAIR_CANDIDATE_BASE_COLUMNS
        )
        if include_derived:
            columns.extend(PAIR_CANDIDATE_DERIVED_COLUMNS)
        if include_file_metadata:
            columns.extend(PAIR_CANDIDATE_FILE_METADATA_KEYS)
        frames = [
            _normalise_canonical_frame(
                batch.to_pandas(),
                columns=columns,
            )
            for batch in self.iter_record_batches(columns=columns)
        ]
        if frames:
            result = _normalise_canonical_frame(
                pd.concat(frames, ignore_index=True),
                columns=columns,
            )
        else:
            result = _empty_canonical_frame(columns)
        result.attrs.update(
            {
                f"pair_candidate_{key}": value
                for key, value in self._metadata.items()
            }
        )
        result.attrs["pair_candidate_schema_version"] = self.schema_version
        return result

    def close(self, *, remove_owned_staging: bool = True) -> None:
        if self._closed:
            return
        if remove_owned_staging and self._owns_path:
            self.path.unlink(missing_ok=True)
            if self._artifact_root is not None and self._generation_id is not None:
                generation_root = (
                    self._artifact_root / "generations" / self._generation_id
                )
                try:
                    generation_root.rmdir()
                except OSError:
                    pass
                try:
                    (self._artifact_root / "generations").rmdir()
                except OSError:
                    pass
        self._closed = True

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("pair candidate store is closed")


def _project_v2_record_batch(
    batch: pa.RecordBatch,
    *,
    requested: Sequence[str],
    derived: Mapping[str, np.ndarray],
    metadata: Mapping[str, str],
) -> pa.RecordBatch:
    """Project a v2 batch without routing physical columns through Pandas."""

    arrays: list[pa.Array] = []
    for column in requested:
        index = batch.schema.get_field_index(column)
        if index >= 0:
            arrays.append(batch.column(index))
        elif column in derived:
            arrays.append(
                pa.array(
                    derived[column],
                    type=_arrow_field_for_pair_column(column).type,
                    from_pandas=True,
                )
            )
        else:
            field = _arrow_field_for_pair_column(column)
            arrays.append(
                pa.repeat(
                    pa.scalar(metadata[column], type=field.type),
                    batch.num_rows,
                )
            )
    return pa.RecordBatch.from_arrays(arrays, names=list(requested))


def _project_v1_record_batch(
    batch: pa.RecordBatch,
    *,
    requested: Sequence[str],
    metadata: Mapping[str, str],
) -> pa.RecordBatch:
    """Preserve the historical DataFrame-backed v1 compatibility path."""

    frame = batch.to_pandas()
    for column in requested:
        if column not in frame and column in metadata:
            frame[column] = metadata[column]
    return pa.RecordBatch.from_pandas(
        frame.loc[:, list(requested)],
        preserve_index=False,
    )


@dataclass(frozen=True)
class _OrderColumns:
    date: str
    code: str
    order_id: np.ndarray
    submit_seq: np.ndarray
    submit_ts_ns: np.ndarray
    side_code: np.ndarray
    ord_type_code: np.ndarray
    submit_price_tick: np.ndarray
    pre_best_bid_tick: np.ndarray
    pre_best_ask_tick: np.ndarray
    effective_price_tick_pre: np.ndarray
    submit_qty: np.ndarray
    channel_no: np.ndarray
    canonical_position: np.ndarray
    trade_events: np.ndarray
    cancel_events: np.ndarray

    def __len__(self) -> int:
        return len(self.order_id)


@dataclass(frozen=True)
class _CancelColumns:
    cancel_old_position: np.ndarray
    cancel_original_ordinal: np.ndarray
    cancel_seq: np.ndarray
    cancel_ts_ns: np.ndarray
    remaining_before: np.ndarray
    cancel_event_qty: np.ndarray

    def __len__(self) -> int:
        return len(self.cancel_seq)


@dataclass(frozen=True)
class _ChildEventCSR:
    child_offsets: np.ndarray
    child_seq: np.ndarray
    child_cum_consumed: np.ndarray
    child_cum_trade_count: np.ndarray


_CHILD_EVENT_KEY_DTYPE = np.dtype(
    [
        ("replacement_position", "<i8"),
        ("child_seq", "<i8"),
    ]
)


@dataclass(frozen=True)
class _ChildEventLookup:
    keys: np.ndarray
    cumulative_consumed: np.ndarray
    cumulative_trade_count: np.ndarray
    _packed_keys: np.ndarray | None = field(
        init=False,
        repr=False,
        default=None,
    )
    _packed_seq_min: int = field(init=False, repr=False, default=0)
    _packed_width: int = field(init=False, repr=False, default=0)

    def __post_init__(self) -> None:
        keys = np.asarray(self.keys)
        if keys.dtype != _CHILD_EVENT_KEY_DTYPE:
            raise TypeError(
                "child-event keys must use the fixed composite dtype"
            )
        if (
            len(self.cumulative_consumed) != len(keys)
            or len(self.cumulative_trade_count) != len(keys)
        ):
            raise ValueError("child-event cumulative arrays must align")
        if keys.size == 0:
            return
        seq_min = int(keys["child_seq"].min())
        seq_max = int(keys["child_seq"].max())
        width = seq_max - seq_min + 2
        max_position = int(keys["replacement_position"].max())
        if (
            width <= 0
            or max_position < 0
            or max_position
            > (np.iinfo(np.int64).max - (width - 1)) // width
        ):
            return
        packed = (
            keys["replacement_position"].astype(np.int64, copy=False)
            * width
            + (keys["child_seq"] - seq_min)
            + 1
        )
        object.__setattr__(self, "_packed_keys", packed)
        object.__setattr__(self, "_packed_seq_min", seq_min)
        object.__setattr__(self, "_packed_width", width)

    def predecessor(
        self,
        replacement_positions: np.ndarray,
        cancel_seq: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray]:
        positions = np.asarray(replacement_positions, dtype=np.int64)
        sequences = np.asarray(cancel_seq, dtype=np.int64)
        if positions.shape != sequences.shape:
            raise ValueError(
                "child-event query arrays must have the same shape"
            )
        consumed = np.zeros(positions.shape, dtype=np.float64)
        trade_count = np.zeros(positions.shape, dtype=np.int64)
        if self.keys.size == 0 or positions.size == 0:
            return consumed, trade_count
        if self._packed_keys is not None and np.all(positions >= 0):
            components = np.empty(sequences.shape, dtype=np.int64)
            below = sequences < self._packed_seq_min
            above = sequences > (
                self._packed_seq_min + self._packed_width - 2
            )
            middle = ~(below | above)
            components[below] = 0
            components[above] = self._packed_width - 1
            components[middle] = (
                sequences[middle] - self._packed_seq_min + 1
            )
            query_keys = (
                positions * self._packed_width + components
            )
            predecessors = np.searchsorted(
                self._packed_keys,
                query_keys,
                side="right",
            ) - 1
        else:
            query = np.empty(
                positions.shape,
                dtype=_CHILD_EVENT_KEY_DTYPE,
            )
            query["replacement_position"] = positions
            query["child_seq"] = sequences
            predecessors = np.searchsorted(
                self.keys,
                query,
                side="right",
            ) - 1
        valid = predecessors >= 0
        clipped = np.maximum(predecessors, 0)
        valid &= (
            self.keys["replacement_position"][clipped] == positions
        )
        consumed[valid] = self.cumulative_consumed[clipped[valid]]
        trade_count[valid] = self.cumulative_trade_count[clipped[valid]]
        return consumed, trade_count


@dataclass(frozen=True)
class _CandidateBatchResult:
    batch: pa.RecordBatch
    accepted_cancel_positions: np.ndarray
    accepted_replacement_positions: np.ndarray
    basic_rejected_count: int
    segment_rejected_count: int
    missing_segment_rejected_count: int
    quantity_unobservable_rejected_count: int
    quantity_distance_rejected_count: int
    ordinary_price_unobservable_rejected_count: int
    qty_gate_rejected_count: int
    limit_price_gate_rejected_count: int
    special_price_unobservable_rejected_count: int
    gate_accepted_count: int
    overlap_checked_count: int
    replace_first_live_count: int
    replace_first_traded_count: int
    overlap_lookup_seconds: float
    gate_seconds: float
    arrow_encode_seconds: float
    price_tick_telemetry: Mapping[str, object]
    view_arrays: Mapping[str, np.ndarray] | None = None
    native_score_codes: tuple[np.ndarray, np.ndarray] | None = None


@dataclass(frozen=True)
class _SegmentLookup:
    seq: np.ndarray
    code: np.ndarray
    labels: tuple[str, ...]
    explicit: bool
    suspended: bool

    def lookup(self, query_seq: np.ndarray) -> np.ndarray:
        query = np.asarray(query_seq, dtype=np.int64)
        if not self.explicit:
            return np.zeros(query.shape, dtype=np.int32)
        if self.seq.size == 0:
            return np.full(query.shape, -1, dtype=np.int32)
        positions = np.searchsorted(self.seq, query, side="left")
        valid = positions < self.seq.size
        clipped = np.minimum(positions, self.seq.size - 1)
        valid &= self.seq[clipped] == query
        result = np.full(query.shape, -1, dtype=np.int32)
        result[valid] = self.code[clipped[valid]]
        return result


@dataclass(frozen=True)
class _SpreadLookup:
    keys: np.ndarray
    values: np.ndarray

    def lookup(self, seq: np.ndarray, order_id: np.ndarray) -> np.ndarray:
        query = _structured_pair_keys(seq, order_id)
        return _lookup_structured_keys(self.keys, self.values, query, missing=np.nan)


_PAIR_KEY_DTYPE = np.dtype([("seq", "<i8"), ("order_id", "<i8")])


def _prepare_order_columns(lifecycle: pd.DataFrame) -> _OrderColumns:
    _require_columns(
        lifecycle,
        {
            "date",
            "code",
            "channel_no",
            "order_id",
            "submit_seq",
            "submit_ts",
            "side",
            "submit_price_tick",
            "submit_qty",
            "trade_events",
            "cancel_events",
        },
        "lifecycle",
    )
    work = lifecycle.copy()
    work["submit_ts"] = to_datetime(work["submit_ts"], errors="coerce")
    work["submit_seq"] = pd.to_numeric(work["submit_seq"], errors="coerce")
    work["order_id"] = pd.to_numeric(work["order_id"], errors="coerce")
    work["channel_no"] = pd.to_numeric(work["channel_no"], errors="coerce")
    if work[["submit_ts", "submit_seq", "order_id"]].isna().any().any():
        raise ValueError("lifecycle contains invalid submit identity fields")
    if work["channel_no"].isna().any():
        raise ValueError("lifecycle contains invalid channel_no")
    for column in ("submit_seq", "order_id", "channel_no"):
        numbers = work[column].to_numpy(dtype=np.float64, copy=False)
        if not np.equal(numbers, np.floor(numbers)).all():
            raise ValueError(f"lifecycle contains non-integral {column}")
    if work["order_id"].duplicated().any():
        raise ValueError("pair candidate lifecycle requires unique order_id")
    work = work.sort_values("submit_seq", kind="mergesort").reset_index(drop=True)
    dates = work["date"].dropna().astype(str).unique().tolist()
    codes = work["code"].dropna().astype(str).unique().tolist()
    if len(dates) > 1 or len(codes) > 1:
        raise ValueError("pair candidate lifecycle must contain one date/code")
    side_code = np.fromiter(
        (1 if _side(value) == "B" else -1 if _side(value) == "S" else 0 for value in work["side"]),
        dtype=np.int8,
        count=len(work),
    )
    ord_type_values = (
        work["ord_type"]
        if "ord_type" in work
        else pd.Series("", index=work.index)
    )
    ord_type_code = np.fromiter(
        (
            1
            if str(value).strip().upper() == "L"
            else 2
            if str(value).strip().upper() == "M"
            else 3
            if str(value).strip().upper() == "U"
            else 4
            if str(value).strip().upper() == "V"
            else 0
            for value in ord_type_values
        ),
        dtype=np.int8,
        count=len(work),
    )
    submit_price_tick = pd.to_numeric(
        work["submit_price_tick"], errors="coerce"
    ).to_numpy(dtype=np.float64, copy=True)
    pre_best_bid_tick = pd.to_numeric(
        work.get(
            "pre_best_bid_tick",
            pd.Series(np.nan, index=work.index),
        ),
        errors="coerce",
    ).to_numpy(dtype=np.float64, copy=True)
    pre_best_ask_tick = pd.to_numeric(
        work.get(
            "pre_best_ask_tick",
            pd.Series(np.nan, index=work.index),
        ),
        errors="coerce",
    ).to_numpy(dtype=np.float64, copy=True)
    effective_price_tick_pre = pd.to_numeric(
        work.get(
            "effective_price_tick_pre",
            work.get(
                "amount_reference_price_tick_pre",
                pd.Series(np.nan, index=work.index),
            ),
        ),
        errors="coerce",
    ).to_numpy(dtype=np.float64, copy=True)
    effective_price_tick_pre[
        (ord_type_code == 1)
        & (
            ~np.isfinite(effective_price_tick_pre)
            | (effective_price_tick_pre <= 0)
        )
    ] = submit_price_tick[
        (ord_type_code == 1)
        & (
            ~np.isfinite(effective_price_tick_pre)
            | (effective_price_tick_pre <= 0)
        )
    ]
    return _OrderColumns(
        date=dates[0] if dates else "",
        code=codes[0] if codes else "",
        order_id=work["order_id"].to_numpy(dtype=np.int64, copy=True),
        submit_seq=work["submit_seq"].to_numpy(dtype=np.int64, copy=True),
        submit_ts_ns=work["submit_ts"].to_numpy(dtype="datetime64[ns]").astype(np.int64),
        side_code=side_code,
        ord_type_code=ord_type_code,
        submit_price_tick=submit_price_tick,
        pre_best_bid_tick=pre_best_bid_tick,
        pre_best_ask_tick=pre_best_ask_tick,
        effective_price_tick_pre=effective_price_tick_pre,
        submit_qty=pd.to_numeric(work["submit_qty"], errors="coerce").to_numpy(
            dtype=np.float64, copy=True
        ),
        channel_no=work["channel_no"].to_numpy(dtype=np.int64, copy=True),
        canonical_position=np.arange(len(work), dtype=np.int64),
        trade_events=work["trade_events"].to_numpy(dtype=object, copy=True),
        cancel_events=work["cancel_events"].to_numpy(dtype=object, copy=True),
    )


def _flatten_cancel_columns(orders: _OrderColumns) -> _CancelColumns:
    old_positions: list[int] = []
    ordinals: list[int] = []
    sequences: list[int] = []
    timestamps: list[int] = []
    before_values: list[float] = []
    quantities: list[float] = []
    for old_position in range(len(orders)):
        if orders.side_code[old_position] == 0:
            continue
        for ordinal, event in enumerate(_event_dicts(orders.cancel_events[old_position])):
            seq = _optional_integer(event.get("seq"))
            timestamp = _optional_timestamp(event.get("ts"))
            before = _optional_non_negative(event.get("remaining_before"))
            after = _optional_non_negative(event.get("remaining_after"))
            if (
                seq is None
                or timestamp is None
                or before is None
                or after is None
                or after > before
            ):
                continue
            quantity = before - after
            if quantity <= 0:
                continue
            old_positions.append(old_position)
            ordinals.append(ordinal)
            sequences.append(seq)
            timestamps.append(int(timestamp.value))
            before_values.append(float(before))
            quantities.append(float(quantity))
    return _CancelColumns(
        cancel_old_position=np.asarray(old_positions, dtype=np.int64),
        cancel_original_ordinal=np.asarray(ordinals, dtype=np.int64),
        cancel_seq=np.asarray(sequences, dtype=np.int64),
        cancel_ts_ns=np.asarray(timestamps, dtype=np.int64),
        remaining_before=np.asarray(before_values, dtype=np.float64),
        cancel_event_qty=np.asarray(quantities, dtype=np.float64),
    )


def _build_child_event_csr(orders: _OrderColumns) -> _ChildEventCSR:
    offsets = np.zeros(len(orders) + 1, dtype=np.int64)
    child_sequences: list[int] = []
    cumulative_consumed: list[float] = []
    cumulative_trade_count: list[int] = []
    for position in range(len(orders)):
        children: list[tuple[int, str, float]] = []
        for event in _event_dicts(orders.trade_events[position]):
            seq = _optional_integer(event.get("seq"))
            qty = _optional_non_negative(event.get("qty"))
            if seq is not None and qty is not None:
                children.append((seq, "trade", qty))
        for event in _event_dicts(orders.cancel_events[position]):
            seq = _optional_integer(event.get("seq"))
            if seq is None:
                continue
            before = _optional_non_negative(event.get("remaining_before"))
            after = _optional_non_negative(event.get("remaining_after"))
            qty = (
                before - after
                if before is not None and after is not None
                else _optional_non_negative(event.get("qty"))
            )
            if qty is not None:
                children.append((seq, "cancel", qty))
        consumed = 0.0
        trade_count = 0
        for seq, kind, qty in sorted(children):
            consumed += qty
            trade_count += int(kind == "trade" and qty > 0)
            child_sequences.append(seq)
            cumulative_consumed.append(consumed)
            cumulative_trade_count.append(trade_count)
        offsets[position + 1] = len(child_sequences)
    return _ChildEventCSR(
        child_offsets=offsets,
        child_seq=np.asarray(child_sequences, dtype=np.int64),
        child_cum_consumed=np.asarray(cumulative_consumed, dtype=np.float64),
        child_cum_trade_count=np.asarray(cumulative_trade_count, dtype=np.int64),
    )


def _build_child_event_lookup(csr: _ChildEventCSR) -> _ChildEventLookup:
    counts = np.diff(csr.child_offsets)
    replacement_positions = np.repeat(
        np.arange(len(counts), dtype=np.int64),
        counts,
    )
    keys = np.empty(len(csr.child_seq), dtype=_CHILD_EVENT_KEY_DTYPE)
    keys["replacement_position"] = replacement_positions
    keys["child_seq"] = csr.child_seq
    return _ChildEventLookup(
        keys=keys,
        cumulative_consumed=csr.child_cum_consumed,
        cumulative_trade_count=csr.child_cum_trade_count,
    )


def _overlap_from_csr(
    orders: _OrderColumns,
    csr: _ChildEventCSR | _ChildEventLookup,
    *,
    replacement_positions: np.ndarray,
    cancel_seq: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    positions = np.asarray(replacement_positions, dtype=np.int64)
    lookup = (
        csr
        if isinstance(csr, _ChildEventLookup)
        else _build_child_event_lookup(csr)
    )
    consumed, trade_count = lookup.predecessor(
        positions,
        np.asarray(cancel_seq, dtype=np.int64),
    )
    remaining = orders.submit_qty[positions] - consumed
    return remaining > 0, trade_count > 0


def _encode_segments(source_events: pd.DataFrame | None) -> _SegmentLookup:
    if source_events is None:
        return _SegmentLookup(
            seq=np.empty(0, dtype=np.int64),
            code=np.empty(0, dtype=np.int32),
            labels=(DEFAULT_SEGMENT_ID,),
            explicit=False,
            suspended=False,
        )
    if "is_suspended" in source_events.columns:
        suspended = source_events["is_suspended"].astype("boolean").fillna(False)
        if bool(suspended.any()):
            return _SegmentLookup(
                seq=np.empty(0, dtype=np.int64),
                code=np.empty(0, dtype=np.int32),
                labels=(),
                explicit=True,
                suspended=True,
            )
    segment_column = next(
        (
            column
            for column in ("trading_segment_id", "segment_id", "phase")
            if column in source_events.columns
        ),
        None,
    )
    if segment_column is None:
        return _SegmentLookup(
            seq=np.empty(0, dtype=np.int64),
            code=np.empty(0, dtype=np.int32),
            labels=(DEFAULT_SEGMENT_ID,),
            explicit=False,
            suspended=False,
        )
    if "seq" not in source_events.columns:
        raise ValueError("source_events with explicit segments must contain seq")
    raw_sequence=source_events['seq'].to_numpy()
    if (raw_sequence.dtype.kind in 'iu' and
            np.all(raw_sequence>=-2**53) and np.all(raw_sequence<=2**53)):
        sequence=raw_sequence.astype(np.int64,copy=False)
        positions,distinct=pd.factorize(source_events[segment_column],sort=False)
        normalized=[str(value).strip() for value in distinct]
        labels=tuple(sorted({name for name in normalized if name}))
        label_codes={label:index for index,label in enumerate(labels)}
        codes=np.asarray([label_codes.get(name,-1) for name in normalized],dtype=np.int32)
        retained=np.flatnonzero(positions>=0)
        if len(retained):
            retained=retained[codes[positions[retained]]>=0]
            order=np.argsort(sequence[retained],kind='stable')
            seq=sequence[retained[order]]
            code=codes[positions[retained[order]]]
            repeated=seq[1:]==seq[:-1]
            conflict=repeated & (code[1:]!=code[:-1])
            if conflict.any():
                raise ValueError(f'conflicting trading segment for seq={seq[1:][conflict][0]}')
            keep=np.r_[True,~repeated]
            return _SegmentLookup(seq=seq[keep],code=code[keep],labels=labels,explicit=True,suspended=False)
        return _SegmentLookup(seq=np.empty(0,dtype=np.int64),code=np.empty(0,dtype=np.int32),
            labels=labels,explicit=True,suspended=False)
    pairs: list[tuple[int, str]] = []
    for raw_seq, raw_segment in source_events[["seq", segment_column]].itertuples(
        index=False, name=None
    ):
        seq = _optional_integer(raw_seq)
        segment = str(raw_segment).strip() if not pd.isna(raw_segment) else ""
        if seq is not None and segment:
            pairs.append((seq, segment))
    pairs.sort()
    unique_pairs: list[tuple[int, str]] = []
    for seq, segment in pairs:
        if unique_pairs and unique_pairs[-1][0] == seq:
            if unique_pairs[-1][1] != segment:
                raise ValueError(f"conflicting trading segment for seq={seq}")
            continue
        unique_pairs.append((seq, segment))
    labels = tuple(sorted({segment for _, segment in unique_pairs}))
    codes = {label: index for index, label in enumerate(labels)}
    return _SegmentLookup(
        seq=np.asarray([seq for seq, _ in unique_pairs], dtype=np.int64),
        code=np.asarray([codes[segment] for _, segment in unique_pairs], dtype=np.int32),
        labels=labels,
        explicit=True,
        suspended=False,
    )


def _structured_pair_keys(seq: np.ndarray, order_id: np.ndarray) -> np.ndarray:
    sequences = np.asarray(seq, dtype=np.int64)
    order_ids = np.asarray(order_id, dtype=np.int64)
    if sequences.shape != order_ids.shape:
        raise ValueError("structured pair key arrays must have the same shape")
    keys = np.empty(sequences.shape, dtype=_PAIR_KEY_DTYPE)
    keys["seq"] = sequences
    keys["order_id"] = order_ids
    return keys


def _lookup_structured_keys(
    sorted_keys: np.ndarray,
    values: np.ndarray,
    query_keys: np.ndarray,
    *,
    missing: float,
) -> np.ndarray:
    result = np.full(query_keys.shape, missing, dtype=np.asarray(values).dtype)
    if sorted_keys.size == 0:
        return result
    positions = np.searchsorted(sorted_keys, query_keys, side="left")
    valid = positions < sorted_keys.size
    clipped = np.minimum(positions, sorted_keys.size - 1)
    valid &= (
        (sorted_keys["seq"][clipped] == query_keys["seq"])
        & (sorted_keys["order_id"][clipped] == query_keys["order_id"])
    )
    result[valid] = values[clipped[valid]]
    return result


def _prepare_spread_lookup(event_prestate: pd.DataFrame) -> _SpreadLookup:
    _require_columns(
        event_prestate,
        {"seq", "event_leg", "action_order_id", "spread_ticks_pre"},
        "event_prestate",
    )
    cancel = event_prestate.loc[
        event_prestate["event_leg"].astype(str).eq("cancel")
    ]
    sequences: list[int] = []
    order_ids: list[int] = []
    spreads: list[float] = []
    for raw_seq, raw_order_id, raw_spread in cancel[
        ["seq", "action_order_id", "spread_ticks_pre"]
    ].itertuples(index=False, name=None):
        seq = _optional_integer(raw_seq)
        order_id = _optional_integer(raw_order_id)
        spread = _optional_non_negative(raw_spread)
        if seq is None or order_id is None:
            continue
        sequences.append(seq)
        order_ids.append(order_id)
        spreads.append(float(spread) if spread is not None else math.nan)
    keys = _structured_pair_keys(
        np.asarray(sequences, dtype=np.int64),
        np.asarray(order_ids, dtype=np.int64),
    )
    if keys.size:
        order = np.argsort(keys, kind="stable")
        keys = keys[order]
        values = np.asarray(spreads, dtype=np.float64)[order]
        duplicate = (
            (keys["seq"][1:] == keys["seq"][:-1])
            & (keys["order_id"][1:] == keys["order_id"][:-1])
        )
        if duplicate.any():
            first = int(np.flatnonzero(duplicate)[0])
            key = (int(keys["seq"][first]), int(keys["order_id"][first]))
            raise ValueError(f"duplicate cancellation pre-state row: {key}")
    else:
        values = np.empty(0, dtype=np.float64)
    return _SpreadLookup(keys=keys, values=values)


@dataclass(frozen=True)
class _OrderGroup:
    canonical_positions: np.ndarray
    seq_sorted_positions: np.ndarray | None
    time_sorted_positions: np.ndarray
    time_values: np.ndarray
    seq_values: np.ndarray | None
    seq_order_is_canonical: bool
    time_order_is_canonical: bool


@dataclass(frozen=True)
class _GroupedOrderIndex:
    groups: Mapping[tuple[int, int], _OrderGroup]

    def window(
        self,
        orders: _OrderColumns,
        *,
        side_code: int,
        segment_code: int,
        cancel_seq: int,
        cancel_ts_ns: int,
        wall_limit_ns: int,
        event_radius: int | None,
    ) -> np.ndarray:
        group = self.groups.get((int(side_code), int(segment_code)))
        if group is None:
            return np.empty(0, dtype=np.int64)
        time_positions = group.time_sorted_positions
        time_values = group.time_values
        time_left = int(
            np.searchsorted(
                time_values,
                cancel_ts_ns - wall_limit_ns,
                side="left",
            )
        )
        time_right = int(
            np.searchsorted(
                time_values,
                cancel_ts_ns + wall_limit_ns,
                side="right",
            )
        )
        if event_radius is None:
            candidates = time_positions[time_left:time_right]
            canonical_ordered = group.time_order_is_canonical
        else:
            seq_positions = group.seq_sorted_positions
            if seq_positions is None:
                raise RuntimeError("event-bounded order group lacks a seq index")
            seq_values = group.seq_values
            seq_left = int(
                np.searchsorted(
                    seq_values,
                    cancel_seq - event_radius,
                    side="left",
                )
            )
            seq_right = int(
                np.searchsorted(
                    seq_values,
                    cancel_seq + event_radius,
                    side="right",
                )
            )
            if seq_right - seq_left <= time_right - time_left:
                candidates = seq_positions[seq_left:seq_right]
                values = orders.submit_ts_ns[candidates]
                candidates = candidates[
                    (values >= cancel_ts_ns - wall_limit_ns)
                    & (values <= cancel_ts_ns + wall_limit_ns)
                ]
                canonical_ordered = group.seq_order_is_canonical
            else:
                candidates = time_positions[time_left:time_right]
                values = orders.submit_seq[candidates]
                candidates = candidates[
                    (values >= cancel_seq - event_radius)
                    & (values <= cancel_seq + event_radius)
                ]
                canonical_ordered = group.time_order_is_canonical
        if canonical_ordered:
            return candidates.astype(np.int64, copy=False)
        return np.sort(
            candidates.astype(np.int64, copy=False),
            kind="stable",
        )


@dataclass(frozen=True)
class _PairEnumerationAudit:
    raw_pair_count: int
    basic_rejected_count: int
    segment_rejected_count: int
    missing_segment_rejected_count: int
    quantity_unobservable_rejected_count: int = 0
    quantity_distance_rejected_count: int = 0
    qty_gate_rejected_count: int = 0


def _build_grouped_order_index(
    orders: _OrderColumns,
    order_segments: np.ndarray,
    *,
    include_event_index: bool = True,
) -> _GroupedOrderIndex:
    segment_codes = np.asarray(order_segments, dtype=np.int32)
    if segment_codes.shape != orders.side_code.shape:
        raise ValueError("order segment codes must align with orders")
    groups: dict[tuple[int, int], _OrderGroup] = {}
    keys = sorted(
        {
            (int(side), int(segment))
            for side, segment in zip(
                orders.side_code.tolist(),
                segment_codes.tolist(),
                strict=True,
            )
            if int(side) != 0 and int(segment) >= 0
        }
    )
    for key in keys:
        side, segment = key
        positions = np.flatnonzero(
            (orders.side_code == side) & (segment_codes == segment)
        ).astype(np.int64, copy=False)
        seq_sorted_positions = (
            positions[
                np.argsort(orders.submit_seq[positions], kind="stable")
            ]
            if include_event_index
            else None
        )
        time_sorted_positions = positions[
            np.argsort(orders.submit_ts_ns[positions], kind="stable")
        ]
        time_values = orders.submit_ts_ns[time_sorted_positions]
        time_values.setflags(write=False)
        seq_values = orders.submit_seq[seq_sorted_positions] if seq_sorted_positions is not None else None
        if seq_values is not None:
            seq_values.setflags(write=False)
        groups[key] = _OrderGroup(
            canonical_positions=positions,
            seq_sorted_positions=seq_sorted_positions,
            time_sorted_positions=time_sorted_positions,
            time_values=time_values,
            seq_values=seq_values,
            seq_order_is_canonical=(
                seq_sorted_positions is None
                or np.array_equal(seq_sorted_positions, positions)
            ),
            time_order_is_canonical=np.array_equal(
                time_sorted_positions, positions
            ),
        )
    return _GroupedOrderIndex(groups=MappingProxyType(groups))


def _filter_time_pair_window_chunk(starts, stops, axis, positions, old_positions,
        order_ids, submit_seq, submit_ts, quantity, cancelled, residual,
        cursor, offset, quantity_limit, raw_bound):
    left, right = np.empty(raw_bound, np.int64), np.empty(raw_bound, np.int64)
    count = scanned = basic = missing = distance = 0
    while cursor < len(positions) and scanned < raw_bound:
        if offset < starts[cursor]:
            offset = starts[cursor]
        if offset >= stops[cursor]:
            cursor += 1
            offset = 0
            continue
        cancel = positions[cursor]
        old, replacement = old_positions[cancel], axis[offset]
        offset += 1
        scanned += 1
        if (order_ids[replacement] == order_ids[old]
                or submit_seq[replacement] <= submit_seq[old]
                or submit_ts[replacement] < submit_ts[old]):
            basic += 1
            continue
        qty, first, second = quantity[replacement], cancelled[cancel], residual[cancel]
        first_valid = np.isfinite(first) and first > 0
        second_valid = np.isfinite(second) and second > 0
        if not (np.isfinite(qty) and qty > 0 and (first_valid or second_valid)):
            missing += 1
            continue
        accepted = ((first_valid and max(qty, first) <= min(qty, first) * quantity_limit)
            or (second_valid and max(qty, second) <= min(qty, second) * quantity_limit))
        if not accepted:
            distance += 1
            continue
        left[count], right[count] = cancel, replacement
        count += 1
    return left[:count], right[:count], cursor, offset, basic, missing, distance


_filter_time_pair_window_chunk = (njit(cache=True, nogil=True)(_filter_time_pair_window_chunk)
    if njit else _filter_time_pair_window_chunk)


def prepare_pair_window_kernel():
    if njit is None:
        return
    from numba import types
    integer = types.Array(types.int64, 1, "A", readonly=True)
    floating = types.Array(types.float64, 1, "A", readonly=True)
    signature = (integer,) * 8 + (floating,) * 3 + (types.int64, types.int64,
        types.float64, types.int64)
    if signature not in _filter_time_pair_window_chunk.overloads:
        _filter_time_pair_window_chunk.compile(signature)
    _filter_time_pair_window_chunk.disable_compile()


def _iter_grouped_time_pair_windows(orders, cancels, grouped_index, cancel_segments,
        shard_positions, wall_limit_ns, batch_config, quantity_gate_fraction, audit_sink):
    groups, axes, offset = [], [], 0
    for (side, segment), group in grouped_index.groups.items():
        groups.append((side, segment, offset, group))
        axes.append(group.time_sorted_positions)
        offset += len(group.time_sorted_positions)
    axis = np.concatenate(axes) if axes else np.empty(0, dtype=np.int64)
    for begin in range(0, len(shard_positions), batch_config.cancel_batch_size):
        positions = np.asarray(shard_positions[begin:begin+batch_config.cancel_batch_size], dtype=np.int64)
        old = cancels.cancel_old_position[positions]
        starts, stops = (np.zeros(len(positions), dtype=np.int64) for _ in range(2))
        lower = cancels.cancel_ts_ns[positions] - wall_limit_ns
        upper = cancels.cancel_ts_ns[positions] + wall_limit_ns
        raw = 0
        for side, segment, offset, group in groups:
            selected = (orders.side_code[old] == side) & (cancel_segments[positions] == segment)
            starts[selected] = offset + np.searchsorted(group.time_values, lower[selected], side='left')
            stops[selected] = offset + np.searchsorted(group.time_values, upper[selected], side='right')
            raw += int(np.sum(stops[selected] - starts[selected]))
            sequence_start = offset + np.searchsorted(orders.submit_seq[group.time_sorted_positions],
                orders.submit_seq[old[selected]], side='right')
            time_start = offset + np.searchsorted(group.time_values, orders.submit_ts_ns[old[selected]], side='left')
            starts[selected] = np.minimum(stops[selected], np.maximum(starts[selected], np.maximum(sequence_start, time_start)))
        basic_rejected = raw - int(np.sum(stops - starts))
        unobservable = distance_rejected = 0
        if quantity_gate_fraction is not None:
            cursor = offset = 0
            window_filter = filter_window if current_pair_native_execution().enabled else _filter_time_pair_window_chunk
            raw_bound = max(1, min(batch_config.max_pairs_per_batch, int(np.sum(stops - starts))))
            while cursor < len(positions):
                (cancel_index, replacement, cursor, offset, basic, missing,
                    distance) = window_filter(starts, stops, axis,
                    positions, cancels.cancel_old_position, orders.order_id,
                    orders.submit_seq, orders.submit_ts_ns, orders.submit_qty,
                    cancels.cancel_event_qty, cancels.remaining_before, cursor, offset,
                    1. + float(quantity_gate_fraction), raw_bound)
                basic_rejected += basic
                unobservable += missing
                distance_rejected += distance
                if len(replacement):
                    yield cancel_index, replacement
            if audit_sink is not None:
                audit_sink(_PairEnumerationAudit(raw, basic_rejected, 0, 0,
                    unobservable, distance_rejected, unobservable + distance_rejected))
            continue
        for local, replacement_position in _ragged_window_pairs(starts, stops,
                max_pairs=batch_config.max_pairs_per_batch):
            cancel_index = positions[local]
            replacement = axis[replacement_position]
            old_position = cancels.cancel_old_position[cancel_index]
            eligible = ((orders.order_id[replacement] != orders.order_id[old_position])
                & (orders.submit_seq[replacement] > orders.submit_seq[old_position])
                & (orders.submit_ts_ns[replacement] >= orders.submit_ts_ns[old_position]))
            basic_rejected += int(np.count_nonzero(~eligible))
            cancel_index, replacement = cancel_index[eligible], replacement[eligible]
            if len(replacement):
                yield cancel_index, replacement
        if audit_sink is not None:
            audit_sink(_PairEnumerationAudit(raw, basic_rejected, 0, 0,
                unobservable, distance_rejected, unobservable + distance_rejected))


def _iter_candidate_pair_windows(
    orders: _OrderColumns,
    cancels: _CancelColumns,
    *,
    wall_limit_ns: int,
    event_limit: int | None,
    batch_config: PairCandidateBatchConfig,
    cancel_segments: np.ndarray | None = None,
    order_segments: np.ndarray | None = None,
    quantity_gate_fraction: float | None = None,
    audit_sink: Callable[[_PairEnumerationAudit], None] | None = None,
    full_enumeration_audit: bool = True,
    cancel_shard_index: int = 0,
    cancel_shard_count: int = 1,
    cancel_shard_mode: str = "contiguous",
    _vectorized: bool = True,
) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """Yield bounded ragged pair indices from intersected seq/time windows."""

    if wall_limit_ns < 0 or (
        event_limit is not None and event_limit < 0
    ):
        raise ValueError("candidate window limits must be non-negative")
    if (
        isinstance(cancel_shard_count, bool)
        or int(cancel_shard_count) != cancel_shard_count
        or int(cancel_shard_count) <= 0
    ):
        raise ValueError("cancel_shard_count must be a positive integer")
    if (
        isinstance(cancel_shard_index, bool)
        or int(cancel_shard_index) != cancel_shard_index
        or not 0 <= int(cancel_shard_index) < int(cancel_shard_count)
    ):
        raise ValueError("cancel_shard_index must identify one cancel shard")
    shard_count = int(cancel_shard_count)
    shard_index = int(cancel_shard_index)
    shard_mode = str(cancel_shard_mode).strip().lower()
    if shard_mode not in {"contiguous", "interleaved"}:
        raise ValueError("cancel_shard_mode must be contiguous or interleaved")
    if not len(orders) or not len(cancels):
        return
    if shard_mode == "interleaved":
        shard_positions = range(shard_index, len(cancels), shard_count)
    else:
        shard_start = len(cancels) * shard_index // shard_count
        shard_stop = len(cancels) * (shard_index + 1) // shard_count
        shard_positions = range(shard_start, shard_stop)
    time_sorted_positions = np.argsort(orders.submit_ts_ns, kind="stable")
    time_values = orders.submit_ts_ns[time_sorted_positions]
    if event_limit is None:
        seq_sorted_positions = None
        seq_values = None
        event_radius = None
    else:
        seq_sorted_positions = np.argsort(orders.submit_seq, kind="stable")
        seq_values = orders.submit_seq[seq_sorted_positions]
        event_radius = int(event_limit) + 1
    bound = batch_config.max_pairs_per_batch
    grouped_index = (
        _build_grouped_order_index(
            orders,
            order_segments,
            include_event_index=event_limit is not None,
        )
        if order_segments is not None
        else None
    )
    if (cancel_segments is None) != (order_segments is None):
        raise ValueError(
            "cancel_segments and order_segments must be supplied together"
        )
    if cancel_segments is not None and len(cancel_segments) != len(cancels):
        raise ValueError("cancel segment codes must align with cancels")
    if quantity_gate_fraction is not None and quantity_gate_fraction < 0.0:
        raise ValueError("quantity gate fraction must be non-negative")
    if quantity_gate_fraction is not None and grouped_index is None:
        raise ValueError("quantity prefilter requires grouped segment indexes")

    if (_vectorized and grouped_index is not None and not full_enumeration_audit
            and event_radius is None
            and np.all(orders.submit_seq[1:] >= orders.submit_seq[:-1])
            and all(group.time_order_is_canonical for group in grouped_index.groups.values())
            and int(cancels.cancel_ts_ns.min()) - wall_limit_ns >= np.iinfo(np.int64).min
            and int(cancels.cancel_ts_ns.max()) + wall_limit_ns <= np.iinfo(np.int64).max):
        yield from _iter_grouped_time_pair_windows(orders, cancels, grouped_index,
            cancel_segments, shard_positions, wall_limit_ns, batch_config,
            quantity_gate_fraction, audit_sink)
        return

    enumeration_counts = (complete_enumeration_counts(orders, cancels, order_segments,
        cancel_segments, grouped_index, wall_limit_ns, event_radius)
        if grouped_index is not None and full_enumeration_audit else None)

    for batch_start in range(0, len(shard_positions), batch_config.cancel_batch_size):
        batch_stop = min(
            batch_start + batch_config.cancel_batch_size,
            len(shard_positions),
        )
        pending_cancel: list[np.ndarray] = []
        pending_replacement: list[np.ndarray] = []
        pending_count = 0
        for cancel_position in shard_positions[batch_start:batch_stop]:
            cancel_seq = int(cancels.cancel_seq[cancel_position])
            cancel_ts = int(cancels.cancel_ts_ns[cancel_position])
            if grouped_index is None or (full_enumeration_audit and enumeration_counts is None):
                time_left = int(
                    np.searchsorted(
                        time_values,
                        cancel_ts - wall_limit_ns,
                        side="left",
                    )
                )
                time_right = int(
                    np.searchsorted(
                        time_values,
                        cancel_ts + wall_limit_ns,
                        side="right",
                    )
                )
                if event_radius is None:
                    candidates = time_sorted_positions[time_left:time_right]
                else:
                    if seq_sorted_positions is None or seq_values is None:
                        raise RuntimeError(
                            "event-bounded enumeration lacks a seq index"
                        )
                    seq_left = int(
                        np.searchsorted(
                            seq_values,
                            cancel_seq - event_radius,
                            side="left",
                        )
                    )
                    seq_right = int(
                        np.searchsorted(
                            seq_values,
                            cancel_seq + event_radius,
                            side="right",
                        )
                    )
                    if seq_right - seq_left <= time_right - time_left:
                        candidates = seq_sorted_positions[seq_left:seq_right]
                        values = orders.submit_ts_ns[candidates]
                        candidates = candidates[
                            (values >= cancel_ts - wall_limit_ns)
                            & (values <= cancel_ts + wall_limit_ns)
                        ]
                    else:
                        candidates = time_sorted_positions[time_left:time_right]
                        values = orders.submit_seq[candidates]
                        candidates = candidates[
                            (values >= cancel_seq - event_radius)
                            & (values <= cancel_seq + event_radius)
                        ]
                candidates = np.sort(
                    candidates.astype(np.int64, copy=False),
                    kind="stable",
                )
                raw_pair_count = len(candidates)
            else:
                candidates = np.empty(0, dtype=np.int64)
                raw_pair_count = (0 if enumeration_counts is None
                    else int(enumeration_counts[0, cancel_position]))
            basic_rejected_count = 0
            segment_rejected_count = 0
            missing_segment_rejected_count = 0
            quantity_unobservable_rejected_count = 0
            quantity_distance_rejected_count = 0
            qty_gate_rejected_count = 0
            if grouped_index is not None:
                old_position = int(
                    cancels.cancel_old_position[cancel_position]
                )
                old_side = int(orders.side_code[old_position])
                cancel_segment = int(cancel_segments[cancel_position])
                if enumeration_counts is not None:
                    basic_rejected_count = int(enumeration_counts[1, cancel_position])
                    segment_rejected_count = int(enumeration_counts[2, cancel_position])
                    missing_segment_rejected_count = int(enumeration_counts[3, cancel_position])
                elif full_enumeration_audit:
                    basic = (
                        (
                            orders.order_id[candidates]
                            != orders.order_id[old_position]
                        )
                        & (orders.side_code[candidates] == old_side)
                        & (old_side != 0)
                        & (
                            orders.submit_seq[candidates]
                            > orders.submit_seq[old_position]
                        )
                        & (
                            orders.submit_ts_ns[candidates]
                            >= orders.submit_ts_ns[old_position]
                        )
                    )
                    replacement_segments = order_segments[candidates]
                    missing_segment = basic & (
                        (cancel_segment < 0) | (replacement_segments < 0)
                    )
                    segment_mismatch = (
                        basic
                        & ~missing_segment
                        & (replacement_segments != cancel_segment)
                    )
                    basic_rejected_count = int(
                        len(candidates) - np.count_nonzero(basic)
                    )
                    segment_rejected_count = int(
                        np.count_nonzero(segment_mismatch)
                    )
                    missing_segment_rejected_count = int(
                        np.count_nonzero(missing_segment)
                    )
                if old_side == 0 or cancel_segment < 0:
                    candidates = np.empty(0, dtype=np.int64)
                else:
                    candidates = grouped_index.window(
                        orders,
                        side_code=old_side,
                        segment_code=cancel_segment,
                        cancel_seq=cancel_seq,
                        cancel_ts_ns=cancel_ts,
                        wall_limit_ns=wall_limit_ns,
                        event_radius=event_radius,
                    )
                    eligible = (
                        (orders.order_id[candidates] != orders.order_id[old_position])
                        & (
                            orders.submit_seq[candidates]
                            > orders.submit_seq[old_position]
                        )
                        & (
                            orders.submit_ts_ns[candidates]
                            >= orders.submit_ts_ns[old_position]
                        )
                    )
                    if not full_enumeration_audit:
                        raw_pair_count = len(candidates)
                        basic_rejected_count = int(
                            len(candidates) - np.count_nonzero(eligible)
                        )
                    candidates = candidates[eligible]
                    if quantity_gate_fraction is not None and len(candidates):
                        replacement_qty = orders.submit_qty[candidates].astype(
                            np.float64,
                            copy=False,
                        )
                        cancel_qty = float(
                            cancels.cancel_event_qty[cancel_position]
                        )
                        residual_qty = float(
                            cancels.remaining_before[cancel_position]
                        )
                        replacement_valid = (
                            np.isfinite(replacement_qty)
                            & (replacement_qty > 0.0)
                        )
                        cancel_valid = math.isfinite(cancel_qty) and cancel_qty > 0.0
                        residual_valid = (
                            math.isfinite(residual_qty) and residual_qty > 0.0
                        )
                        quantity_observable = replacement_valid & (
                            cancel_valid | residual_valid
                        )
                        quantity_accepted = np.zeros(
                            len(candidates),
                            dtype=np.bool_,
                        )
                        limit = 1.0 + float(quantity_gate_fraction)
                        if cancel_valid:
                            quantity_accepted |= quantity_observable & (
                                np.maximum(replacement_qty, cancel_qty)
                                <= np.minimum(replacement_qty, cancel_qty) * limit
                            )
                        if residual_valid:
                            quantity_accepted |= quantity_observable & (
                                np.maximum(replacement_qty, residual_qty)
                                <= np.minimum(replacement_qty, residual_qty) * limit
                            )
                        quantity_unobservable_rejected_count = int(
                            np.count_nonzero(~quantity_observable)
                        )
                        quantity_distance_rejected_count = int(
                            np.count_nonzero(
                                quantity_observable & ~quantity_accepted
                            )
                        )
                        qty_gate_rejected_count = (
                            quantity_unobservable_rejected_count
                            + quantity_distance_rejected_count
                        )
                        candidates = candidates[quantity_accepted]
            if audit_sink is not None:
                audit_sink(
                    _PairEnumerationAudit(
                        raw_pair_count=raw_pair_count,
                        basic_rejected_count=basic_rejected_count,
                        segment_rejected_count=segment_rejected_count,
                        missing_segment_rejected_count=(
                            missing_segment_rejected_count
                        ),
                        quantity_unobservable_rejected_count=(
                            quantity_unobservable_rejected_count
                        ),
                        quantity_distance_rejected_count=(
                            quantity_distance_rejected_count
                        ),
                        qty_gate_rejected_count=qty_gate_rejected_count,
                    )
                )
            offset = 0
            while offset < len(candidates):
                available = bound - pending_count
                take = min(available, len(candidates) - offset)
                replacement_slice = candidates[offset : offset + take]
                pending_replacement.append(replacement_slice)
                pending_cancel.append(
                    np.full(take, cancel_position, dtype=np.int64)
                )
                pending_count += take
                offset += take
                if pending_count == bound:
                    yield (
                        np.concatenate(pending_cancel),
                        np.concatenate(pending_replacement),
                    )
                    pending_cancel = []
                    pending_replacement = []
                    pending_count = 0
        if pending_count:
            yield (
                np.concatenate(pending_cancel),
                np.concatenate(pending_replacement),
            )

_INTEGER_COLUMNS = (
    "channel_no",
    "cancel_order_id",
    "cancel_seq",
    "replacement_order_id",
    "replacement_submit_seq",
)
_FLOAT_COLUMNS = (
    "delta_t_seconds",
    "delta_event_count",
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "cancel_event_qty",
    "cancel_remaining_before",
    "cancel_remaining_after",
    "replacement_submit_qty",
    "abs_log_qty_ratio_cancelled",
    "abs_log_qty_ratio_residual",
    "old_price_tick",
    "new_price_tick",
    "price_change_ticks",
    "directed_price_change_ticks",
    "abs_price_diff_ticks",
    "cancel_spread_ticks_pre",
    "price_distance_spread_units",
)
_BOOLEAN_COLUMNS = ("replace_live_at_cancel", "replace_traded_before_cancel")
_EDGE_KEY = ("cancel_order_id", "cancel_seq", "replacement_order_id")


def build_pair_candidates(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    source_events: pd.DataFrame | None = None,
    max_wall_seconds: float = 3.0,
    max_event_count: int | None = None,
    candidate_gate_config: CandidateGateConfig | None = None,
) -> pd.DataFrame:
    """Materialize the canonical v3 view for tests and small inputs."""

    with TemporaryDirectory(prefix="algobench-pair-candidates-") as temporary:
        store = build_pair_candidate_store(
            lifecycle,
            event_prestate,
            staging_path=Path(temporary) / "pairs.parquet",
            source_events=source_events,
            max_wall_seconds=max_wall_seconds,
            max_event_count=max_event_count,
            candidate_gate_config=candidate_gate_config,
        )
        try:
            return store.to_frame(
                include_derived=True,
                include_file_metadata=True,
            )
        finally:
            store.close()


def filter_candidate_sequence(candidates: pd.DataFrame, sequence: str) -> pd.DataFrame:
    """Return candidates allowed by one formal sequence version."""

    value = str(sequence).strip().lower()
    if value.startswith("seq_"):
        value = value.removeprefix("seq_")
    if value == "both":
        allowed = {"cancel_first", "replace_first"}
    elif value in {"cancel_first", "replace_first"}:
        allowed = {value}
    else:
        raise ValueError(f"unsupported sequence mode: {sequence!r}")
    return candidates.loc[candidates["sequence_mode"].isin(allowed)].copy()


def resolve_pair_quantity_contract(params, requested):
    """按目标 scorer 选择数量基准，独立于共享候选全集的宽门。"""
    if getattr(params, "contract_version", 1) != 2:
        return requested, -1.0
    logic = getattr(params, "registered_logic", "")
    if logic in {"soft_repost", "urgent_repost"}:
        return "cancelled", .1
    if logic in {"residual_size_repost", "same_level_refresh", "price_saving_repost", "aggressive_repost", "queueimp_same", "priceprio", "frontkeep", "priorityworse", "cancel_to_marketable", "best_quote_response_own_bbo", "best_quote_response_opposite_bbo"} or requested == "residual":
        return "residual", .1
    return requested, -1.0


def require_marketability_scale(value: object) -> float:
    """Validate the explicitly supplied scale when special-lane prices are consumed."""
    return _positive(value, "theta_marketability_ticks (explicit finite positive value required)")


def score_candidate_components(
    candidates: pd.DataFrame,
    *,
    theta_wall_seconds: float,
    theta_events: float,
    theta_qty: float,
    theta_price: float | None = None,
    theta_price_ticks: float | None = None,
    theta_marketability_ticks: float | None = None,
    p: float = 1.0,
    w_t: float = 1.0,
    w_q: float = 1.0,
    w_p: float = 1.0,
    quantity_component: str = "best_of_cancelled_or_residual",
    include_price: bool = True,
    quantity_gate_fraction: float = -1.0,
) -> pd.DataFrame:
    """Apply calibrated kernels with vectorized NumPy operations."""

    quantity_column = {
        "cancelled": "abs_log_qty_ratio_cancelled",
        "residual": "abs_log_qty_ratio_residual",
        "best_of_cancelled_or_residual": "qty_log_distance_best",
    }.get(str(quantity_component))
    if quantity_column is None:
        raise ValueError(f"unsupported quantity component: {quantity_component!r}")
    required = {
        "abs_delta_t_seconds",
        "abs_delta_event_count",
        quantity_column,
    }
    lane_columns = {
        "price_gate_lane",
        "price_gate_distance_ticks",
        "replacement_marketability",
    }
    has_lane_price = bool(lane_columns.intersection(candidates.columns))
    if include_price:
        if has_lane_price:
            required.update(lane_columns)
        else:
            required.add("price_distance_spread_units")
    _require_columns(candidates, required, "candidates")
    wall_scale = _positive(theta_wall_seconds, "theta_wall_seconds")
    event_scale = _positive(theta_events, "theta_events")
    qty_scale = _positive(theta_qty, "theta_qty")
    price_scale = math.nan
    if include_price:
        price_scale_value = (
            theta_price_ticks if has_lane_price else theta_price
        )
        if price_scale_value is None:
            price_scale_value = theta_price
        price_scale_name = (
            "theta_price_ticks" if has_lane_price else "theta_price"
        )
        price_scale = _positive(price_scale_value, price_scale_name)
    power = _positive(p, "p")
    for value, name in ((w_t, "w_t"), (w_q, "w_q"), (w_p, "w_p")):
        if float(value) < 0:
            raise ValueError(f"{name} must be non-negative")
    result = candidates.copy()
    wall_distance = pd.to_numeric(
        result["abs_delta_t_seconds"], errors="coerce"
    ).to_numpy(dtype=np.float64)
    event_distance = pd.to_numeric(
        result["abs_delta_event_count"], errors="coerce"
    ).to_numpy(dtype=np.float64)
    quantity_distance = pd.to_numeric(
        result[quantity_column], errors="coerce"
    ).to_numpy(dtype=np.float64)
    for values, name in (
        (wall_distance, "abs_delta_t_seconds"),
        (event_distance, "abs_delta_event_count"),
        (quantity_distance, quantity_column),
    ):
        if np.any(np.isfinite(values) & (values < 0)):
            raise ValueError(f"{name} must be non-negative")
    with np.errstate(over="ignore", invalid="ignore"):
        wall = np.exp(-np.power(wall_distance / wall_scale, power))
        event = np.exp(-np.power(event_distance / event_scale, power))
        time_similarity = np.sqrt(wall * event)
        quantity_similarity = np.exp(-quantity_distance / qty_scale)
    if include_price and has_lane_price:
        lane = result["price_gate_lane"].astype("string").to_numpy(dtype=object)
        limit_mask = lane == "limit_tick"
        special_mask = lane == "special_or_marketable"
        if np.any(~(limit_mask | special_mask)):
            invalid_lanes = sorted(
                {
                    str(value)
                    for value in lane[~(limit_mask | special_mask)]
                }
            )
            raise ValueError(
                "price_gate_lane contains unsupported values: "
                f"{invalid_lanes}"
            )
        tick_distance = pd.to_numeric(
            result["price_gate_distance_ticks"], errors="coerce"
        ).to_numpy(dtype=np.float64)
        marketability = pd.to_numeric(
            result["replacement_marketability"], errors="coerce"
        ).to_numpy(dtype=np.float64)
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
                "limit_tick price component must have finite non-negative "
                "price_gate_distance_ticks"
            )
        if np.any(invalid_special):
            raise ValueError(
                "special_or_marketable price component must have finite "
                "replacement_marketability in (0, 1]"
            )
        price_similarity = np.full(len(result), np.nan, dtype=np.float64)
        with np.errstate(over="ignore", invalid="ignore"):
            price_similarity[limit_mask] = np.exp(
                -tick_distance[limit_mask] / price_scale
            )
        if special_mask.any():
            _require_columns(result, {"special_marketability_tick_gap"}, "special-lane candidates")
            price_similarity[special_mask] = positive_exponential_decay_array(
                pd.to_numeric(result["special_marketability_tick_gap"], errors="coerce")
                .to_numpy(dtype=np.float64)[special_mask],
                theta=require_marketability_scale(theta_marketability_ticks),
            )
        if np.any(~np.isfinite(price_similarity)):
            raise ValueError(
                "gated pair edge has an unobservable price component"
            )
    elif include_price:
        price_distance = pd.to_numeric(
            result["price_distance_spread_units"], errors="coerce"
        ).to_numpy(dtype=np.float64)
        if np.any(np.isfinite(price_distance) & (price_distance < 0)):
            raise ValueError("price_distance_spread_units must be non-negative")
        with np.errstate(over="ignore", invalid="ignore"):
            price_similarity = np.exp(-price_distance / price_scale)
    else:
        price_similarity = np.full(len(result), np.nan, dtype=np.float64)
    edge_score = np.full(len(result), np.nan, dtype=np.float64)
    valid = np.isfinite(time_similarity) & np.isfinite(quantity_similarity)
    if quantity_gate_fraction >= 0:
        valid &= quantity_distance <= math.log1p(quantity_gate_fraction)
    if include_price:
        valid &= np.isfinite(price_similarity)
    with np.errstate(invalid="ignore"):
        edge_score[valid] = (
            np.power(time_similarity[valid], float(w_t))
            * np.power(quantity_similarity[valid], float(w_q))
        )
        if include_price:
            edge_score[valid] *= np.power(price_similarity[valid], float(w_p))
    result["time_similarity"] = time_similarity
    result["quantity_similarity"] = quantity_similarity
    result["price_similarity"] = price_similarity
    result["edge_score"] = edge_score
    return result


def iter_scored_pair_frames(
    store: PairCandidateStore,
    *,
    sequence: str,
    theta_wall_seconds: float,
    theta_events: float,
    theta_qty: float,
    theta_price: float | None = None,
    theta_price_ticks: float | None = None,
    theta_marketability_ticks: float | None = None,
    p: float = 1.0,
    w_t: float = 1.0,
    w_q: float = 1.0,
    w_p: float = 1.0,
    quantity_component: str = "best_of_cancelled_or_residual",
    include_price: bool = True,
    quantity_gate_fraction: float = -1.0,
    columns: Sequence[str] | None = None,
    phase_sink: Callable[[str, float], None] | None = None,
) -> Iterator[pd.DataFrame]:
    """Yield scored compatibility frames without exceeding the store batch bound."""

    if not isinstance(store, PairCandidateStore):
        raise TypeError("store must be PairCandidateStore")
    quantity_column = {
        "cancelled": "abs_log_qty_ratio_cancelled",
        "residual": "abs_log_qty_ratio_residual",
        "best_of_cancelled_or_residual": "qty_log_distance_best",
    }.get(str(quantity_component))
    if quantity_column is None:
        raise ValueError(f"unsupported quantity component: {quantity_component!r}")
    derived = [
        "abs_delta_t_seconds",
        "abs_delta_event_count",
        quantity_column,
    ]
    if include_price and store.schema_version != PAIR_CANDIDATE_SCHEMA_VERSION:
        derived.append("price_distance_spread_units")
    requested = list(dict.fromkeys((*PAIR_CANDIDATE_BASE_COLUMNS, *derived)))
    for frame in store.iter_frames(
        columns=requested,
        sequence=sequence,
        batch_size=store.batch_size,
        phase_sink=phase_sink,
    ):
        score_started = time.perf_counter()
        scored = score_candidate_components(
            frame,
            theta_wall_seconds=theta_wall_seconds,
            theta_events=theta_events,
            theta_qty=theta_qty,
            theta_marketability_ticks=theta_marketability_ticks,
            theta_price=theta_price,
            theta_price_ticks=(
                theta_price_ticks
                if theta_price_ticks is not None
                else theta_price
            ),
            p=p,
            w_t=w_t,
            w_q=w_q,
            w_p=w_p,
            quantity_component=quantity_component,
            include_price=include_price,
            quantity_gate_fraction=quantity_gate_fraction,
        )
        if phase_sink is not None:
            phase_sink("pair_score", time.perf_counter() - score_started)
        if columns is not None:
            missing = sorted(set(columns) - set(scored.columns))
            if missing:
                raise KeyError(f"scored pair frame is missing columns: {missing}")
            scored = scored.loc[:, list(columns)].copy()
        yield scored


def match_candidate_edges(
    scored_edges: pd.DataFrame,
    *,
    mode: str,
    score_column: str = "edge_score",
) -> pd.DataFrame:
    """Select deterministic local, mutual, or maximum-weight 1:1 edges."""

    _require_columns(
        scored_edges,
        {
            "cancel_order_id",
            "cancel_seq",
            "replacement_order_id",
            "replacement_submit_seq",
            "abs_delta_t_seconds",
            score_column,
        },
        "scored_edges",
    )
    if scored_edges.empty:
        return scored_edges.copy()
    frame = scored_edges.copy()
    frame[score_column] = pd.to_numeric(frame[score_column], errors="coerce")
    frame = frame.loc[frame[score_column].notna()].copy()
    invalid = ~frame[score_column].between(0.0, 1.0, inclusive="both")
    if invalid.any():
        raise ValueError("edge scores must be inside [0, 1]")
    if frame.duplicated(list(_EDGE_KEY)).any():
        raise ValueError("scored edge keys must be unique")
    if frame.empty:
        return frame

    value = str(mode).strip().lower()
    if value.startswith("match_"):
        value = value.removeprefix("match_")
    ordered = _ordered_edges(frame, score_column)
    left_key = ["cancel_order_id", "cancel_seq"]
    if value == "local_best":
        selected = ordered.drop_duplicates(left_key, keep="first")
    elif value == "mutual_best":
        left_best = ordered.drop_duplicates(left_key, keep="first")
        right_best = ordered.drop_duplicates(["replacement_order_id"], keep="first")
        selected_keys = set(map(tuple, right_best[list(_EDGE_KEY)].itertuples(index=False, name=None)))
        selected = left_best.loc[
            [tuple(row) in selected_keys for row in left_best[list(_EDGE_KEY)].itertuples(index=False, name=None)]
        ]
    elif value == "global1to1":
        selected = _global_one_to_one(ordered, score_column)
    else:
        raise ValueError(f"unsupported matching mode: {mode!r}")
    return selected.sort_values(
        ["cancel_order_id", "cancel_seq", "replacement_order_id"], kind="mergesort"
    ).reset_index(drop=True)


def reduce_local_best(
    current_best: pd.DataFrame | None,
    scored_batch: pd.DataFrame,
    *,
    score_column: str = "edge_score",
) -> pd.DataFrame:
    """Combine a scored batch into exact bounded per-cancellation best state."""

    batch_best = match_candidate_edges(
        scored_batch,
        mode="local_best",
        score_column=score_column,
    )
    if current_best is None or current_best.empty:
        return batch_best
    if batch_best.empty:
        return current_best.copy()
    return match_candidate_edges(
        pd.concat([current_best, batch_best], ignore_index=True),
        mode="local_best",
        score_column=score_column,
    )


@dataclass
class PairCandidateBatchView:
    """One immutable typed-array projection shared by stream reducers."""

    batch: pa.RecordBatch | None
    metadata: Mapping[str, object]
    _arrays: dict[str, np.ndarray] = field(default_factory=dict)
    _num_rows: int | None = None
    _native_score_codes: tuple[np.ndarray, np.ndarray] | None = field(default=None, repr=False, compare=False)

    @classmethod
    def create(
        cls,
        batch: pa.RecordBatch,
        *,
        metadata: Mapping[str, object],
    ) -> "PairCandidateBatchView":
        return cls(
            batch=batch,
            metadata=MappingProxyType(dict(metadata)),
        )

    @classmethod
    def from_arrays(
        cls,
        arrays: Mapping[str, np.ndarray],
        *,
        metadata: Mapping[str, object],
        _native_score_codes: tuple[np.ndarray, np.ndarray] | None = None,
    ) -> "PairCandidateBatchView":
        projected = {
            str(name): np.asarray(values) for name, values in arrays.items()
        }
        lengths = {len(values) for values in projected.values()}
        if len(lengths) != 1:
            raise ValueError("pair candidate arrays have different lengths")
        if _native_score_codes is not None:
            if len(_native_score_codes) != 2:
                raise ValueError('native score codes require sequence and price lanes')
            _native_score_codes = tuple(np.asarray(value) for value in _native_score_codes)
            if any(value.dtype != np.int8 or value.shape != (next(iter(lengths)),)
                    or not value.flags.c_contiguous for value in _native_score_codes):
                raise ValueError('native score codes must follow the contiguous int8 batch row axis')
            for value in _native_score_codes:
                value.setflags(write=False)
        for values in projected.values():
            try:
                values.setflags(write=False)
            except ValueError:
                pass
        return cls(
            batch=None,
            metadata=MappingProxyType(dict(metadata)),
            _arrays=projected,
            _num_rows=(next(iter(lengths)) if lengths else 0),
            _native_score_codes=_native_score_codes,
        )

    @property
    def num_rows(self) -> int:
        return int(
            self.batch.num_rows if self.batch is not None else self._num_rows or 0
        )

    @property
    def column_names(self) -> tuple[str, ...]:
        return (
            tuple(self.batch.schema.names)
            if self.batch is not None
            else tuple(self._arrays)
        )

    def array(self, column: str) -> np.ndarray:
        cached = self._arrays.get(column)
        if cached is not None:
            return cached
        if column in PAIR_CANDIDATE_DERIVED_COLUMNS:
            dependencies = {
                dependency: self.array(dependency)
                for dependency in _DERIVED_DEPENDENCIES[column]
            }
            value = np.asarray(
                derive_pair_candidate_columns(dependencies, columns=(column,))[column]
            )
        elif column in PAIR_CANDIDATE_FILE_METADATA_KEYS:
            value = np.broadcast_to(np.asarray(str(self.metadata.get(column, "")), dtype=object),
                (self.num_rows,))
        else:
            if self.batch is None:
                raise KeyError(
                    f"pair candidate array projection is missing column: {column}"
                )
            value = np.asarray(_pair_batch_numpy(self.batch, column))
        try:
            value.setflags(write=False)
        except ValueError:
            pass
        self._arrays[column] = value
        return value

    def arrays(self, columns: Sequence[str]) -> Mapping[str, np.ndarray]:
        return MappingProxyType({column: self.array(column) for column in columns})

    def select(self, mask: np.ndarray) -> "PairCandidateBatchView":
        selected = np.asarray(mask, dtype=bool)
        if selected.shape != (self.num_rows,):
            raise ValueError("pair candidate selection mask has invalid shape")
        if self.batch is not None:
            return PairCandidateBatchView.create(
                self.batch.filter(pa.array(selected)),
                metadata=self.metadata,
            )
        return PairCandidateBatchView.from_arrays(
            {
                column: self.array(column)[selected]
                for column in self.column_names
            },
            metadata=self.metadata,
            _native_score_codes=None if self._native_score_codes is None else tuple(
                value[selected] for value in self._native_score_codes),
        )

    def slice(self, offset: int, length: int) -> "PairCandidateBatchView":
        """按原行序借用连续区间，保留 Arrow buffer 与已有惰性列。"""
        if (type(offset) is not int or type(length) is not int or offset < 0
                or length < 0 or offset + length > self.num_rows):
            raise ValueError("pair candidate slice is outside the row axis")
        arrays = {name: values[offset:offset+length] for name, values in self._arrays.items()}
        return PairCandidateBatchView(
            batch=None if self.batch is None else self.batch.slice(offset, length),
            metadata=self.metadata, _arrays=arrays, _num_rows=length,
            _native_score_codes=None if self._native_score_codes is None else tuple(
                value[offset:offset+length] for value in self._native_score_codes),
        )

    def pandas_row_hash_bytes(
        self,
        columns: Sequence[str],
        *,
        mask: np.ndarray | None = None,
    ) -> bytes:
        """Reproduce ``hash_pandas_object(..., index=False)`` without a frame."""

        requested = tuple(columns)
        if not requested:
            return b""
        selected = None if mask is None else np.asarray(mask, dtype=bool)
        if selected is not None and selected.shape != (self.num_rows,):
            raise ValueError("pair candidate hash mask has invalid shape")
        if selected is not None and selected.all():
            selected = None
        from .formal_numeric_hash import ConstantObjectArray, combined_array_hashes
        row_count = self.num_rows if selected is None else int(selected.sum())
        arrays = (ConstantObjectArray(str(self.metadata.get(column, "")), row_count)
            if column in PAIR_CANDIDATE_FILE_METADATA_KEYS and column not in self._arrays
            else self.array(column) if selected is None else self.array(column)[selected]
            for column in requested)
        combined = combined_array_hashes(arrays, len(requested))
        return combined.astype("<u8", copy=False).tobytes()


class CalibrationObservabilitySink:
    """Filter a calibration sink without changing the shared candidate stream."""

    def __init__(
        self,
        downstream: object,
        *,
        evidence_start_ns: int,
        evidence_end_exclusive_ns: int,
        candidate_window_ns: int,
    ) -> None:
        kind = str(getattr(downstream, "_pair_sink_kind", ""))
        if kind not in {"calibration", "gate_calibration"}:
            raise TypeError("observability filtering is restricted to calibration sinks")
        self._downstream = downstream
        self._evidence_start_ns = int(evidence_start_ns)
        self._evidence_end_exclusive_ns = int(evidence_end_exclusive_ns)
        self._candidate_window_ns = int(candidate_window_ns)
        self._pair_sink_kind = kind
        self._publishes_on_finish = bool(
            getattr(downstream, "_publishes_on_finish", False)
        )

    def set_telemetry_enabled(self, enabled: bool) -> None:
        setter = getattr(self._downstream, "set_telemetry_enabled", None)
        if callable(setter):
            setter(enabled)

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        self._downstream.begin(schema=schema, metadata=metadata)

    def consume(self, batch: pa.RecordBatch) -> None:
        self.consume_view(
            PairCandidateBatchView.create(batch, metadata={})
        )

    def consume_view(self, view: PairCandidateBatchView) -> None:
        cancel_ts_ns = np.asarray(view.array("cancel_ts")).astype(
            "datetime64[ns]"
        ).astype(np.int64)
        mask = calibration_observability_mask(
            cancel_ts_ns,
            view.array("sequence_mode"),
            evidence_start_ns=self._evidence_start_ns,
            evidence_end_exclusive_ns=self._evidence_end_exclusive_ns,
            candidate_window_ns=self._candidate_window_ns,
        )
        self._downstream.consume_view(view.select(mask))

    def finish(self, *, stats: PairCandidateBuildStats) -> object:
        return self._downstream.finish(stats=stats)

    def abort(self, exc: BaseException) -> None:
        self._downstream.abort(exc)

    def retained_bytes(self) -> int:
        retained = getattr(self._downstream, "retained_bytes", None)
        return max(0, int(retained())) if callable(retained) else 0

    def telemetry_phase_seconds(self) -> Mapping[str, float]:
        phases = getattr(self._downstream, "telemetry_phase_seconds", None)
        return phases() if callable(phases) else MappingProxyType({})

    @property
    def result(self) -> object | None:
        return getattr(self._downstream, "result", None)


def derive_pair_candidate_columns(
    base_batch: pa.RecordBatch | Mapping[str, np.ndarray] | pd.DataFrame,
    *,
    columns: Sequence[str] = PAIR_CANDIDATE_DERIVED_COLUMNS,
) -> Mapping[str, np.ndarray]:
    """Derive requested scoring columns from one bounded canonical base batch."""

    requested = tuple(columns)
    unknown = sorted(set(requested) - set(PAIR_CANDIDATE_DERIVED_COLUMNS))
    if unknown:
        raise KeyError(f"unknown derived pair candidate columns: {unknown}")
    dependencies = {
        dependency
        for column in requested
        for dependency in _DERIVED_DEPENDENCIES[column]
    }
    arrays = {
        column: _pair_batch_numpy(base_batch, column)
        for column in dependencies
    }
    result: dict[str, np.ndarray] = {}
    if "abs_delta_t_seconds" in requested:
        cancel_ns = arrays["cancel_ts"].astype("datetime64[ns]").astype(np.int64)
        replacement_ns = (
            arrays["replacement_submit_ts"].astype("datetime64[ns]").astype(np.int64)
        )
        result["abs_delta_t_seconds"] = _timedelta_total_seconds_abs(
            replacement_ns - cancel_ns
        )
    if "abs_delta_event_count" in requested:
        delta = (
            arrays["replacement_submit_seq"].astype(np.int64)
            - arrays["cancel_seq"].astype(np.int64)
        )
        result["abs_delta_event_count"] = np.maximum(
            np.abs(delta) - 1,
            0,
        ).astype(np.float64)
    if "abs_log_qty_ratio_cancelled" in requested:
        with np.errstate(divide="ignore", invalid="ignore"):
            result["abs_log_qty_ratio_cancelled"] = np.abs(
                np.log(
                    (arrays["replacement_submit_qty"].astype(np.float64) + 1e-12)
                    / (arrays["cancel_event_qty"].astype(np.float64) + 1e-12)
                )
            )
    if "abs_log_qty_ratio_residual" in requested:
        with np.errstate(divide="ignore", invalid="ignore"):
            result["abs_log_qty_ratio_residual"] = np.abs(
                np.log(
                    (arrays["replacement_submit_qty"].astype(np.float64) + 1e-12)
                    / (
                        arrays["cancel_remaining_before"].astype(np.float64)
                        + 1e-12
                    )
                )
            )
    if "abs_price_diff_ticks" in requested:
        result["abs_price_diff_ticks"] = np.abs(
            arrays["directed_price_change_ticks"].astype(np.float64)
        )
    if "price_distance_spread_units" in requested:
        directed = arrays["directed_price_change_ticks"].astype(np.float64)
        spread = arrays["cancel_spread_ticks_pre"].astype(np.float64)
        denominator = np.maximum(1.0, spread)
        with np.errstate(divide="ignore", invalid="ignore"):
            distance = np.abs(directed) / denominator
        distance[~np.isfinite(spread)] = np.nan
        result["price_distance_spread_units"] = distance
    return {column: result[column] for column in requested}


def _timedelta_total_seconds_abs(delta_ns: np.ndarray) -> np.ndarray:
    """Vectorize ``abs(pd.Timedelta(...).total_seconds())`` bit-for-bit."""

    values = np.asarray(delta_ns, dtype=np.int64)
    day_ns = 86_400_000_000_000
    days = values // day_ns
    remainder = values % day_ns
    seconds = remainder // 1_000_000_000
    subsecond = remainder % 1_000_000_000
    microseconds = subsecond // 1_000
    nanoseconds = subsecond % 1_000
    return np.abs(
        days.astype(np.float64) * 86_400.0
        + seconds.astype(np.float64)
        + microseconds.astype(np.float64) / 1_000_000.0
        + nanoseconds.astype(np.float64) / 1_000_000_000.0
    )


@dataclass(frozen=True)
class _CandidateGateArrays:
    accepted: np.ndarray
    qty_gate_distance_fraction: np.ndarray
    qty_log_distance_best: np.ndarray
    qty_reference_selected: np.ndarray
    price_gate_lane: np.ndarray
    price_gate_distance_ticks: np.ndarray
    bbo_distance_ticks: np.ndarray
    special_marketability_tick_gap: np.ndarray
    replacement_marketability: np.ndarray
    quantity_unobservable_rejected_count: int
    quantity_distance_rejected_count: int
    ordinary_price_unobservable_rejected_count: int
    qty_rejected_count: int
    limit_price_rejected_count: int
    special_price_unobservable_rejected_count: int
    price_tick_telemetry: Mapping[str, object]


def _prepare_pair_tick_projection(orders, cancel_spreads, quote):
    from .formal_price_units import QuoteTickContractError
    projection={'raw_units_per_tick':quote.raw_units_per_tick}
    sources={name:getattr(orders,name) for name in ('submit_price_tick',
        'pre_best_bid_tick','pre_best_ask_tick','effective_price_tick_pre')}
    sources['cancel_spreads']=cancel_spreads
    try:
        for name,raw in sources.items():
            raw=np.asarray(raw)
            applicable=(np.isfinite(raw)&(raw>=0)) if name=='cancel_spreads' else raw>0
            converted=np.full(len(raw),np.nan)
            converted[applicable]=(raw_gaps_to_ticks(raw[applicable],quote.raw_units_per_tick)
                if name=='cancel_spreads' else raw_prices_to_ticks(raw[applicable],quote.raw_units_per_tick))
            converted.setflags(write=False)
            projection[name]=converted
    except (QuoteTickContractError,ValueError,TypeError,OverflowError):
        return None
    return projection


def _evaluate_candidate_gates_vectorized(
    orders: _OrderColumns,
    cancels: _CancelColumns,
    *,
    cancel_index: np.ndarray,
    old: np.ndarray,
    replacement: np.ndarray,
    config: CandidateGateConfig,
    quote_tick_metadata: QuoteTickMetadata,
    tick_projection=None,
) -> _CandidateGateArrays:
    """共用既有输入与遥测合同，按执行配置选择门槛数值内核。"""
    if not current_pair_native_execution().enabled:
        return _evaluate_candidate_gates_numpy(orders, cancels, cancel_index=cancel_index,
            old=old, replacement=replacement, config=config,
            quote_tick_metadata=quote_tick_metadata, tick_projection=tick_projection)
    from .formal_pair_native import gate_many
    replacement_qty = orders.submit_qty[replacement].astype(
        np.float64, copy=False
    )
    cancel_qty = cancels.cancel_event_qty[cancel_index].astype(
        np.float64, copy=False
    )
    residual_qty = cancels.remaining_before[cancel_index].astype(
        np.float64, copy=False
    )
    side_code = orders.side_code[old]
    old_kind = orders.ord_type_code[old]
    new_kind = orders.ord_type_code[replacement]
    recognised = (
        (side_code != 0)
        & np.isin(old_kind, (1, 2, 3))
        & np.isin(new_kind, (1, 2, 3, 4))
    )
    raw_units_per_tick = quote_tick_metadata.raw_units_per_tick
    replacement_price_raw = orders.submit_price_tick[replacement]
    old_price_raw = orders.submit_price_tick[old]
    opponent_raw = np.where(
        side_code == 1,
        orders.pre_best_ask_tick[replacement],
        orders.pre_best_bid_tick[replacement],
    )
    effective_raw = np.where(
        new_kind == 1,
        replacement_price_raw,
        orders.effective_price_tick_pre[replacement],
    )
    # V is a public certificate of M_i=1, not an inferred native market type.
    market_order = np.isin(new_kind, (2, 4))
    replacement_price = np.full(
        replacement_price_raw.shape, np.nan, dtype=np.float64
    )
    old_price = np.full(old_price_raw.shape, np.nan, dtype=np.float64)
    opponent = np.full(opponent_raw.shape, np.nan, dtype=np.float64)
    effective = np.full(effective_raw.shape, np.nan, dtype=np.float64)
    if tick_projection is not None and tick_projection['raw_units_per_tick']!=raw_units_per_tick:
        raise ValueError('pair tick projection differs from quote units')
    projected_sources=(
        tick_projection['submit_price_tick'][replacement],tick_projection['submit_price_tick'][old],
        np.where(side_code==1,tick_projection['pre_best_ask_tick'][replacement],
            tick_projection['pre_best_bid_tick'][replacement]),
        np.where(new_kind==1,tick_projection['submit_price_tick'][replacement],
            tick_projection['effective_price_tick_pre'][replacement])) if tick_projection is not None else ()
    if tick_projection is not None:
        replacement_price,old_price,opponent,effective=projected_sources
    for position,(raw, output, applicable) in enumerate((
        (replacement_price_raw, replacement_price, new_kind == 1),
        (
            old_price_raw,
            old_price,
            (old_kind == 1) & (new_kind == 1),
        ),
        (opponent_raw, opponent, ~market_order),
        (effective_raw, effective, ~market_order),
    )):
        positive = applicable & (np.asarray(raw) > 0)
        if tick_projection is not None:
            output[~positive]=np.nan
        elif np.any(positive):
            output[positive] = raw_prices_to_ticks(
                np.asarray(raw)[positive],
                raw_units_per_tick,
            )
    values, flags = gate_many((replacement_qty, cancel_qty, residual_qty, old_price,
        replacement_price, opponent, effective), side_code, old_kind, new_kind,
        quantity_fraction=config.quantity_gate_fraction, price_limit=config.limit_price_gate_ticks)
    qty_distance, qty_log_distance, limit_distance, marketability, adverse_gap = values
    (choose_cancelled, quantity_observable, quantity_accepted, recognised, market_order,
     special_lane, limit_lane, limit_observable, limit_accepted, special_non_market,
     price_accepted, accepted, ordinary_unobservable, limit_rejected, special_unobservable) = (
        (flags & (1 << bit)) != 0 for bit in range(15))
    qty_reference = np.where(choose_cancelled, np.asarray("cancelled", dtype=object),
                             np.asarray("residual", dtype=object))
    qty_reference[~np.isfinite(qty_distance)] = ""
    price_lane = np.full(len(old), "", dtype=object)
    price_lane[limit_lane] = "limit_tick"
    price_lane[special_lane] = "special_or_marketable"
    quantity_unobservable = ~quantity_observable
    quantity_distance_rejected = quantity_observable & ~quantity_accepted
    quantity_rejected = quantity_unobservable | quantity_distance_rejected
    opponent_valid = np.isfinite(opponent) & (opponent > 0)
    effective_valid = np.isfinite(effective) & (effective > 0)
    return _finish_candidate_gates(locals())


def _evaluate_candidate_gates_numpy(
    orders: _OrderColumns,
    cancels: _CancelColumns,
    *,
    cancel_index: np.ndarray,
    old: np.ndarray,
    replacement: np.ndarray,
    config: CandidateGateConfig,
    quote_tick_metadata: QuoteTickMetadata,
    tick_projection=None,
) -> _CandidateGateArrays:
    """Evaluate the causal quantity/price lanes without per-edge objects."""

    replacement_qty = orders.submit_qty[replacement].astype(
        np.float64, copy=False
    )
    cancel_qty = cancels.cancel_event_qty[cancel_index].astype(
        np.float64, copy=False
    )
    residual_qty = cancels.remaining_before[cancel_index].astype(
        np.float64, copy=False
    )
    replacement_valid = np.isfinite(replacement_qty) & (replacement_qty > 0)

    def ratio_distance(reference: np.ndarray) -> np.ndarray:
        valid = replacement_valid & np.isfinite(reference) & (reference > 0)
        result = np.full(reference.shape, np.inf, dtype=np.float64)
        result[valid] = (
            np.maximum(replacement_qty[valid], reference[valid])
            / np.minimum(replacement_qty[valid], reference[valid])
            - 1.0
        )
        return result

    cancelled_distance = ratio_distance(cancel_qty)
    residual_distance = ratio_distance(residual_qty)
    choose_cancelled = cancelled_distance <= residual_distance
    qty_distance = np.minimum(cancelled_distance, residual_distance)
    selected_reference = np.where(
        choose_cancelled,
        cancel_qty,
        residual_qty,
    )
    qty_reference = np.where(
        choose_cancelled,
        np.asarray("cancelled", dtype=object),
        np.asarray("residual", dtype=object),
    )
    qty_reference[~np.isfinite(qty_distance)] = ""
    qty_log_distance = np.full(qty_distance.shape, np.inf, dtype=np.float64)
    quantity_observable = (
        np.isfinite(qty_distance)
        & np.isfinite(selected_reference)
        & (selected_reference > 0)
    )
    with np.errstate(divide="ignore", invalid="ignore"):
        qty_log_distance[quantity_observable] = np.abs(
            np.log(
                replacement_qty[quantity_observable]
                / selected_reference[quantity_observable]
            )
        )
    quantity_accepted = quantity_observable.copy()
    if config.quantity_gate_fraction is not None:
        quantity_accepted &= (
            np.maximum(replacement_qty, selected_reference)
            <= np.minimum(replacement_qty, selected_reference)
            * (1.0 + config.quantity_gate_fraction)
        )

    side_code = orders.side_code[old]
    old_kind = orders.ord_type_code[old]
    new_kind = orders.ord_type_code[replacement]
    recognised = (
        (side_code != 0)
        & np.isin(old_kind, (1, 2, 3))
        & np.isin(new_kind, (1, 2, 3, 4))
    )
    raw_units_per_tick = quote_tick_metadata.raw_units_per_tick
    replacement_price_raw = orders.submit_price_tick[replacement]
    old_price_raw = orders.submit_price_tick[old]
    opponent_raw = np.where(
        side_code == 1,
        orders.pre_best_ask_tick[replacement],
        orders.pre_best_bid_tick[replacement],
    )
    effective_raw = np.where(
        new_kind == 1,
        replacement_price_raw,
        orders.effective_price_tick_pre[replacement],
    )
    # V is a public certificate of M_i=1, not an inferred native market type.
    market_order = np.isin(new_kind, (2, 4))
    replacement_price = np.full(
        replacement_price_raw.shape, np.nan, dtype=np.float64
    )
    old_price = np.full(old_price_raw.shape, np.nan, dtype=np.float64)
    opponent = np.full(opponent_raw.shape, np.nan, dtype=np.float64)
    effective = np.full(effective_raw.shape, np.nan, dtype=np.float64)
    if tick_projection is not None and tick_projection['raw_units_per_tick']!=raw_units_per_tick:
        raise ValueError('pair tick projection differs from quote units')
    projected_sources=(
        tick_projection['submit_price_tick'][replacement],tick_projection['submit_price_tick'][old],
        np.where(side_code==1,tick_projection['pre_best_ask_tick'][replacement],
            tick_projection['pre_best_bid_tick'][replacement]),
        np.where(new_kind==1,tick_projection['submit_price_tick'][replacement],
            tick_projection['effective_price_tick_pre'][replacement])) if tick_projection is not None else ()
    if tick_projection is not None:
        replacement_price,old_price,opponent,effective=projected_sources
    for position,(raw, output, applicable) in enumerate((
        (replacement_price_raw, replacement_price, new_kind == 1),
        (
            old_price_raw,
            old_price,
            (old_kind == 1) & (new_kind == 1),
        ),
        (opponent_raw, opponent, ~market_order),
        (effective_raw, effective, ~market_order),
    )):
        positive = applicable & (np.asarray(raw) > 0)
        if tick_projection is not None:
            output[~positive]=np.nan
        elif np.any(positive):
            output[positive] = raw_prices_to_ticks(
                np.asarray(raw)[positive],
                raw_units_per_tick,
            )
    opponent_valid = np.isfinite(opponent) & (opponent > 0)
    effective_valid = np.isfinite(effective) & (effective > 0)
    non_market_observable = opponent_valid & effective_valid
    immediately_marketable = non_market_observable & np.where(
        side_code == 1,
        effective >= opponent,
        effective <= opponent,
    )
    special_lane = recognised & (
        market_order
        | (old_kind != new_kind)
        | (new_kind == 3)
        | immediately_marketable
    )
    limit_lane = (
        recognised
        & (old_kind == 1)
        & (new_kind == 1)
        & non_market_observable
        & ~immediately_marketable
    )

    old_price_valid = np.isfinite(old_price) & (old_price > 0)
    replacement_price_valid = (
        np.isfinite(replacement_price) & (replacement_price > 0)
    )
    limit_distance = np.full(old_price.shape, np.nan, dtype=np.float64)
    limit_observable = limit_lane & old_price_valid & replacement_price_valid
    limit_distance[limit_observable] = np.abs(
        replacement_price[limit_observable]
        - old_price[limit_observable]
    )
    limit_accepted = limit_observable.copy()
    if config.limit_price_gate_ticks is not None:
        limit_accepted &= (
            limit_distance <= config.limit_price_gate_ticks
        )

    marketability = np.full(old_price.shape, np.nan, dtype=np.float64)
    marketability[market_order & recognised] = 1.0
    special_non_market = (
        special_lane & ~market_order & non_market_observable
    )
    adverse_gap = np.where(
        side_code == 1,
        np.maximum(opponent - effective, 0.0),
        np.maximum(effective - opponent, 0.0),
    )
    marketability[special_non_market] = positive_exponential_decay_array(
        adverse_gap[special_non_market],
        theta=1.0,
    )
    special_accepted = (
        special_lane
        & np.isfinite(marketability)
        & (marketability > 0.0)
        & (marketability <= 1.0)
    )
    price_accepted = limit_accepted | special_accepted
    accepted = quantity_accepted & price_accepted
    price_lane = np.full(old_price.shape, "", dtype=object)
    price_lane[limit_lane] = "limit_tick"
    price_lane[special_lane] = "special_or_marketable"

    quantity_unobservable = ~quantity_observable
    quantity_distance_rejected = quantity_observable & ~quantity_accepted
    quantity_rejected = (
        quantity_unobservable | quantity_distance_rejected
    )
    ordinary_unobservable = (
        quantity_accepted & limit_lane & ~limit_observable
    )
    limit_rejected = (
        quantity_accepted
        & limit_lane
        & limit_observable
        & ~limit_accepted
    )
    special_unobservable = (
        quantity_accepted
        & ~ordinary_unobservable
        & ~limit_rejected
        & ~price_accepted
    )
    return _finish_candidate_gates(locals())


_GATE_FINISH_FIELDS = (
    'accepted', 'adverse_gap', 'config', 'effective',
    'effective_raw', 'effective_valid', 'limit_accepted', 'limit_distance',
    'limit_lane', 'limit_observable', 'limit_rejected', 'market_order',
    'marketability', 'new_kind', 'old', 'old_kind',
    'old_price', 'old_price_raw', 'opponent', 'opponent_raw',
    'opponent_valid', 'ordinary_unobservable', 'price_accepted', 'price_lane',
    'qty_distance', 'qty_log_distance', 'qty_reference', 'quantity_accepted',
    'quantity_distance_rejected', 'quantity_rejected', 'quantity_unobservable', 'quote_tick_metadata',
    'raw_units_per_tick', 'recognised', 'replacement_price_raw', 'side_code',
    'special_lane', 'special_non_market', 'special_unobservable',
)


def _finish_candidate_gates(state):
    """两条数值路径共用计数、价格遥测和标量核对。"""
    (accepted, adverse_gap, config, effective,
     effective_raw, effective_valid, limit_accepted, limit_distance,
     limit_lane, limit_observable, limit_rejected, market_order,
     marketability, new_kind, old, old_kind,
     old_price, old_price_raw, opponent, opponent_raw,
     opponent_valid, ordinary_unobservable, price_accepted, price_lane,
     qty_distance, qty_log_distance, qty_reference, quantity_accepted,
     quantity_distance_rejected, quantity_rejected, quantity_unobservable, quote_tick_metadata,
     raw_units_per_tick, recognised, replacement_price_raw, side_code,
     special_lane, special_non_market, special_unobservable) = (state[name] for name in _GATE_FINISH_FIELDS)
    ordinary_telemetry = PriceTickTelemetry()
    ordinary_raw_gap = np.abs(
        np.asarray(replacement_price_raw, dtype=np.int64)
        - np.asarray(old_price_raw, dtype=np.int64)
    )
    ordinary_telemetry.consume_raw_gaps(
        ordinary_raw_gap[limit_observable],
        raw_units_per_tick=raw_units_per_tick,
        unobservable_count=int(
            np.count_nonzero(limit_lane & ~limit_observable)
        ),
    )
    special_telemetry = PriceTickTelemetry()
    special_raw_observable = (
        np.isfinite(opponent_raw) & np.isfinite(effective_raw)
    )
    opponent_raw_integer = np.zeros(old_price.shape, dtype=np.int64)
    effective_raw_integer = np.zeros(old_price.shape, dtype=np.int64)
    opponent_raw_integer[special_raw_observable] = np.asarray(
        opponent_raw[special_raw_observable],
        dtype=np.int64,
    )
    effective_raw_integer[special_raw_observable] = np.asarray(
        effective_raw[special_raw_observable],
        dtype=np.int64,
    )
    adverse_raw_gap = np.where(
        side_code == 1,
        np.maximum(
            opponent_raw_integer - effective_raw_integer,
            0,
        ),
        np.maximum(
            effective_raw_integer - opponent_raw_integer,
            0,
        ),
    )
    special_non_market_distance_observable = (
        special_non_market
        & np.isfinite(marketability)
        & special_raw_observable
    )
    market_distance_observable = market_order & recognised
    special_raw_gaps = np.concatenate(
        (
            adverse_raw_gap[special_non_market_distance_observable],
            np.zeros(
                int(np.count_nonzero(market_distance_observable)),
                dtype=np.int64,
            ),
        )
    )
    special_telemetry.consume_raw_gaps(
        special_raw_gaps,
        raw_units_per_tick=raw_units_per_tick,
        unobservable_count=int(
            np.count_nonzero(
                special_lane
                & ~market_order
                & ~special_non_market_distance_observable
            )
        ),
    )
    special_telemetry.marketability_underflow_count = int(
        np.count_nonzero(
            special_non_market
            & np.isfinite(adverse_gap)
            & (marketability == 0.0)
        )
    )
    reconcile_count = min(len(old), 64)
    reconcile_mismatch = 0
    ordinary_reconcile_count = 0
    ordinary_reconcile_mismatch = 0
    special_reconcile_count = 0
    special_reconcile_mismatch = 0
    # The scalar reconciliation uses the M_i=1 branch for a V certificate.
    order_types = np.asarray(("", "L", "M", "U", "M"), dtype=object)
    side_names = np.asarray(("", "B", "S"), dtype=object)
    for index in range(reconcile_count):
        scalar = evaluate_price_gate(
            side=side_names[int(side_code[index])],
            cancel_ord_type=order_types[int(old_kind[index])],
            replacement_ord_type=order_types[int(new_kind[index])],
            cancel_price_tick=old_price_raw[index],
            replacement_price_tick=replacement_price_raw[index],
            replacement_best_opponent_tick_pre=opponent_raw[index],
            replacement_effective_price_tick_pre=effective_raw[index],
            limit_price_gate_ticks=config.limit_price_gate_ticks,
            raw_units_per_tick=raw_units_per_tick,
        )
        vector_lane = str(price_lane[index]) or None
        mismatch = scalar.lane != vector_lane
        mismatch = mismatch or bool(scalar.accepted) != bool(
            price_accepted[index]
        )
        if (
            scalar.lane == "limit_tick"
            and math.isfinite(scalar.distance_ticks)
        ):
            mismatch = mismatch or not math.isclose(
                scalar.distance_ticks,
                float(limit_distance[index]),
                rel_tol=0.0,
                abs_tol=0.0,
            )
        if (
            scalar.lane == "special_or_marketable"
            and math.isfinite(scalar.marketability)
        ):
            mismatch = mismatch or not math.isclose(
                scalar.marketability,
                float(marketability[index]),
                rel_tol=1e-15,
                abs_tol=1e-15,
            )
        reconcile_mismatch += int(mismatch)
        if scalar.lane == "limit_tick":
            ordinary_reconcile_count += 1
            ordinary_reconcile_mismatch += int(mismatch)
        elif scalar.lane == "special_or_marketable":
            special_reconcile_count += 1
            special_reconcile_mismatch += int(mismatch)
    ordinary_telemetry.scalar_vector_reconciliation_count = (
        ordinary_reconcile_count
    )
    ordinary_telemetry.scalar_vector_mismatch_count = (
        ordinary_reconcile_mismatch
    )
    special_telemetry.scalar_vector_reconciliation_count = (
        special_reconcile_count
    )
    special_telemetry.scalar_vector_mismatch_count = (
        special_reconcile_mismatch
    )
    price_tick_telemetry = {
        "schema_version": "formal_pair_price_tick_telemetry_v1",
        "price_unit_semantics": PRICE_UNIT_SEMANTICS,
        "quote_metadata_schema_version": quote_tick_metadata.schema_version,
        "quote_metadata_hash": quote_tick_metadata.metadata_hash,
        "quote_rule_sha256": quote_tick_metadata.source_sha256,
        "raw_units_per_tick": raw_units_per_tick,
        "ordinary_lane_count": int(np.count_nonzero(limit_lane)),
        "special_or_marketable_lane_count": int(
            np.count_nonzero(special_lane)
        ),
        "unclassified_lane_count": int(
            len(price_lane)
            - np.count_nonzero(limit_lane)
            - np.count_nonzero(special_lane)
        ),
        "ordinary": ordinary_telemetry.as_payload(
            quote_metadata_hash=quote_tick_metadata.metadata_hash,
            quote_rule_sha256=quote_tick_metadata.source_sha256,
            lane="ordinary_limit",
        ),
        "special_or_marketable": special_telemetry.as_payload(
            quote_metadata_hash=quote_tick_metadata.metadata_hash,
            quote_rule_sha256=quote_tick_metadata.source_sha256,
            lane="special_or_marketable",
        ),
        "scalar_vector_reconciliation_count": reconcile_count,
        "scalar_vector_mismatch_count": reconcile_mismatch,
        "ordinary_price_distance_gt_10_retained_count": int(
            np.count_nonzero(
                quantity_accepted
                & limit_accepted
                & np.isfinite(limit_distance)
                & (limit_distance > 10.0)
            )
        ),
        "ordinary_price_distance_rejected_count": int(
            np.count_nonzero(limit_rejected)
        ),
        "ordinary_price_hard_gate_applied": (
            config.limit_price_gate_ticks is not None
        ),
    }
    bbo_distance = np.full(old_price.shape, np.nan, dtype=np.float64)
    bbo_observable = opponent_valid & effective_valid
    bbo_distance[bbo_observable] = np.abs(
        effective[bbo_observable] - opponent[bbo_observable]
    )
    special_tick_gap = np.full(old_price.shape, np.nan, dtype=np.float64)
    special_tick_gap[special_lane & bbo_observable] = adverse_gap[
        special_lane & bbo_observable
    ]
    special_tick_gap[market_order & recognised] = 0.0
    return _CandidateGateArrays(
        accepted=accepted,
        qty_gate_distance_fraction=qty_distance,
        qty_log_distance_best=qty_log_distance,
        qty_reference_selected=qty_reference,
        price_gate_lane=price_lane,
        price_gate_distance_ticks=limit_distance,
        bbo_distance_ticks=bbo_distance,
        special_marketability_tick_gap=special_tick_gap,
        replacement_marketability=marketability,
        quantity_unobservable_rejected_count=int(
            np.count_nonzero(quantity_unobservable)
        ),
        quantity_distance_rejected_count=int(
            np.count_nonzero(quantity_distance_rejected)
        ),
        ordinary_price_unobservable_rejected_count=int(
            np.count_nonzero(ordinary_unobservable)
        ),
        qty_rejected_count=int(np.count_nonzero(quantity_rejected)),
        limit_price_rejected_count=int(np.count_nonzero(limit_rejected)),
        special_price_unobservable_rejected_count=int(
            np.count_nonzero(special_unobservable)
        ),
        price_tick_telemetry=price_tick_telemetry,
    )



def _candidate_record_batch(
    orders: _OrderColumns,
    cancels: _CancelColumns,
    csr: _ChildEventCSR | _ChildEventLookup,
    *,
    cancel_positions: np.ndarray,
    replacement_positions: np.ndarray,
    cancel_segments: np.ndarray,
    order_segments: np.ndarray,
    cancel_spreads: np.ndarray,
    wall_limit_ns: int,
    event_limit: int | None,
    candidate_gate_config: CandidateGateConfig,
    quote_tick_metadata: QuoteTickMetadata,
    indices_prefiltered: bool = False,
    projected_columns: Sequence[str] | None = None,
    encode_arrow: bool = True,
    tick_projection=None,
    prepare_native_score_codes: bool = False,
) -> _CandidateBatchResult:
    output_columns = (
        tuple(PAIR_CANDIDATE_ARROW_SCHEMA_V5.names)
        if projected_columns is None
        else tuple(dict.fromkeys(str(value) for value in projected_columns))
    )
    unknown_output_columns = sorted(
        set(output_columns) - set(PAIR_CANDIDATE_ARROW_SCHEMA_V5.names)
    )
    if unknown_output_columns:
        raise ValueError(
            "pair candidate projection contains unknown columns: "
            f"{unknown_output_columns}"
        )
    if not output_columns:
        raise ValueError("pair candidate projection must not be empty")
    cancel_index = np.asarray(cancel_positions, dtype=np.int64)
    replacement = np.asarray(replacement_positions, dtype=np.int64)
    if cancel_index.shape != replacement.shape:
        raise ValueError("candidate pair index arrays must have the same shape")
    old = cancels.cancel_old_position[cancel_index]
    if indices_prefiltered:
        # ``_iter_candidate_pair_windows`` has already enforced the basic,
        # segment, wall-time, and optional event-distance gates while also
        # recording their rejects in its enumeration audit.  Repeating those
        # wide vector operations here used to rescan every surviving raw pair.
        basic_rejected = 0
        segment_rejected = 0
        missing_segment_rejected = 0
        eligible_positions = np.arange(len(cancel_index), dtype=np.int64)
    else:
        raw_seq_delta = (
            orders.submit_seq[replacement]
            - cancels.cancel_seq[cancel_index]
        )
        event_distance = np.maximum(np.abs(raw_seq_delta) - 1, 0)
        delta_ns = (
            orders.submit_ts_ns[replacement]
            - cancels.cancel_ts_ns[cancel_index]
        )
        event_eligible = (
            np.ones(event_distance.shape, dtype=np.bool_)
            if event_limit is None
            else event_distance <= event_limit
        )
        basic = (
            (orders.order_id[replacement] != orders.order_id[old])
            & (orders.side_code[replacement] == orders.side_code[old])
            & (orders.side_code[old] != 0)
            & (
                orders.submit_seq[replacement]
                > orders.submit_seq[old]
            )
            & (
                orders.submit_ts_ns[replacement]
                >= orders.submit_ts_ns[old]
            )
            & (np.abs(delta_ns) <= wall_limit_ns)
            & event_eligible
        )
        basic_rejected = int(
            len(cancel_index) - np.count_nonzero(basic)
        )
        cancel_segment = cancel_segments[cancel_index]
        replacement_segment = order_segments[replacement]
        missing_segment = basic & (
            (cancel_segment < 0) | (replacement_segment < 0)
        )
        segment_mismatch = (
            basic
            & ~missing_segment
            & (cancel_segment != replacement_segment)
        )
        segment_rejected = int(np.count_nonzero(segment_mismatch))
        missing_segment_rejected = int(np.count_nonzero(missing_segment))
        eligible_positions = np.flatnonzero(
            basic & ~missing_segment & ~segment_mismatch
        )
    if not len(eligible_positions):
        return _CandidateBatchResult(
            batch=_empty_v3_record_batch(),
            accepted_cancel_positions=np.empty(0, dtype=np.int64),
            accepted_replacement_positions=np.empty(0, dtype=np.int64),
            basic_rejected_count=basic_rejected,
            segment_rejected_count=segment_rejected,
            missing_segment_rejected_count=missing_segment_rejected,
            quantity_unobservable_rejected_count=0,
            quantity_distance_rejected_count=0,
            ordinary_price_unobservable_rejected_count=0,
            qty_gate_rejected_count=0,
            limit_price_gate_rejected_count=0,
            special_price_unobservable_rejected_count=0,
            gate_accepted_count=0,
            overlap_checked_count=0,
            replace_first_live_count=0,
            replace_first_traded_count=0,
            overlap_lookup_seconds=0.0,
            gate_seconds=0.0,
            arrow_encode_seconds=0.0,
            price_tick_telemetry=_empty_price_tick_telemetry(
                quote_tick_metadata
            ),
        )

    if not indices_prefiltered:
        cancel_index = cancel_index[eligible_positions]
        replacement = replacement[eligible_positions]
        old = old[eligible_positions]
    gate_started = time.perf_counter()
    gates = _evaluate_candidate_gates_vectorized(
        orders,
        cancels,
        cancel_index=cancel_index,
        old=old,
        replacement=replacement,
        config=candidate_gate_config,
        quote_tick_metadata=quote_tick_metadata,
        tick_projection=tick_projection,
    )
    gate_seconds = time.perf_counter() - gate_started
    gate_positions = np.flatnonzero(gates.accepted)
    gate_accepted_count = int(len(gate_positions))
    if not gate_accepted_count:
        return _CandidateBatchResult(
            batch=_empty_v3_record_batch(),
            accepted_cancel_positions=np.empty(0, dtype=np.int64),
            accepted_replacement_positions=np.empty(0, dtype=np.int64),
            basic_rejected_count=basic_rejected,
            segment_rejected_count=segment_rejected,
            missing_segment_rejected_count=missing_segment_rejected,
            quantity_unobservable_rejected_count=(
                gates.quantity_unobservable_rejected_count
            ),
            quantity_distance_rejected_count=(
                gates.quantity_distance_rejected_count
            ),
            ordinary_price_unobservable_rejected_count=(
                gates.ordinary_price_unobservable_rejected_count
            ),
            qty_gate_rejected_count=gates.qty_rejected_count,
            limit_price_gate_rejected_count=(
                gates.limit_price_rejected_count
            ),
            special_price_unobservable_rejected_count=(
                gates.special_price_unobservable_rejected_count
            ),
            gate_accepted_count=0,
            overlap_checked_count=0,
            replace_first_live_count=0,
            replace_first_traded_count=0,
            overlap_lookup_seconds=0.0,
            gate_seconds=gate_seconds,
            arrow_encode_seconds=0.0,
            price_tick_telemetry=gates.price_tick_telemetry,
        )

    if gate_accepted_count==len(cancel_index):
        gate_positions=slice(None)
    cancel_index = cancel_index[gate_positions]
    replacement = replacement[gate_positions]
    old = old[gate_positions]
    qty_gate_distance = gates.qty_gate_distance_fraction[gate_positions]
    qty_log_distance = gates.qty_log_distance_best[gate_positions]
    qty_reference = gates.qty_reference_selected[gate_positions]
    price_gate_lane = gates.price_gate_lane[gate_positions]
    price_gate_distance = gates.price_gate_distance_ticks[gate_positions]
    bbo_distance = gates.bbo_distance_ticks[gate_positions]
    special_marketability_tick_gap = (
        gates.special_marketability_tick_gap[gate_positions]
    )
    replacement_marketability = gates.replacement_marketability[
        gate_positions
    ]
    overlap_checked_count = gate_accepted_count
    overlap_started = time.perf_counter()
    live, traded = _overlap_from_csr(
        orders,
        csr,
        replacement_positions=replacement,
        cancel_seq=cancels.cancel_seq[cancel_index],
    )
    overlap_seconds = time.perf_counter() - overlap_started
    cancel_first = (
        (orders.submit_seq[replacement] > cancels.cancel_seq[cancel_index])
        & (
            orders.submit_ts_ns[replacement]
            >= cancels.cancel_ts_ns[cancel_index]
        )
    )
    replace_first = (
        (orders.submit_seq[replacement] > orders.submit_seq[old])
        & (orders.submit_seq[replacement] < cancels.cancel_seq[cancel_index])
        & (orders.submit_ts_ns[replacement] >= orders.submit_ts_ns[old])
        & (
            orders.submit_ts_ns[replacement]
            <= cancels.cancel_ts_ns[cancel_index]
        )
        & (live | traded)
    )
    accepted = cancel_first | replace_first
    accepted_positions = np.flatnonzero(accepted)
    if not len(accepted_positions):
        return _CandidateBatchResult(
            batch=_empty_v3_record_batch(),
            accepted_cancel_positions=np.empty(0, dtype=np.int64),
            accepted_replacement_positions=np.empty(0, dtype=np.int64),
            basic_rejected_count=basic_rejected,
            segment_rejected_count=segment_rejected,
            missing_segment_rejected_count=missing_segment_rejected,
            quantity_unobservable_rejected_count=(
                gates.quantity_unobservable_rejected_count
            ),
            quantity_distance_rejected_count=(
                gates.quantity_distance_rejected_count
            ),
            ordinary_price_unobservable_rejected_count=(
                gates.ordinary_price_unobservable_rejected_count
            ),
            qty_gate_rejected_count=gates.qty_rejected_count,
            limit_price_gate_rejected_count=(
                gates.limit_price_rejected_count
            ),
            special_price_unobservable_rejected_count=(
                gates.special_price_unobservable_rejected_count
            ),
            gate_accepted_count=gate_accepted_count,
            overlap_checked_count=overlap_checked_count,
            replace_first_live_count=0,
            replace_first_traded_count=0,
            overlap_lookup_seconds=overlap_seconds,
            gate_seconds=gate_seconds,
            arrow_encode_seconds=0.0,
            price_tick_telemetry=gates.price_tick_telemetry,
        )
    encode_started = time.perf_counter()
    if len(accepted_positions)==len(cancel_index):
        accepted_positions=slice(None)
    cancel_index = cancel_index[accepted_positions]
    replacement = replacement[accepted_positions]
    old = old[accepted_positions]
    cancel_first = cancel_first[accepted_positions]
    replace_first = replace_first[accepted_positions]
    live = live[accepted_positions]
    traded = traded[accepted_positions]
    qty_gate_distance = qty_gate_distance[accepted_positions]
    qty_log_distance = qty_log_distance[accepted_positions]
    qty_reference = qty_reference[accepted_positions]
    price_gate_lane = price_gate_lane[accepted_positions]
    price_gate_distance = price_gate_distance[accepted_positions]
    bbo_distance = bbo_distance[accepted_positions]
    special_marketability_tick_gap = special_marketability_tick_gap[
        accepted_positions
    ]
    replacement_marketability = replacement_marketability[
        accepted_positions
    ]

    requested = set(output_columns)
    price_context_columns = {
        "old_price_tick",
        "directed_price_change_ticks",
        "cancel_spread_ticks_pre",
    }
    if requested & price_context_columns:
        raw_units_per_tick = quote_tick_metadata.raw_units_per_tick
        old_price_raw = orders.submit_price_tick[old]
        new_price_raw = orders.submit_price_tick[replacement]
        old_kind = orders.ord_type_code[old]
        new_kind = orders.ord_type_code[replacement]
        old_price = np.full(old_price_raw.shape, np.nan, dtype=np.float64)
        new_price = np.full(new_price_raw.shape, np.nan, dtype=np.float64)
        valid_old_limit_price = (
            (old_kind == 1)
            & np.isfinite(old_price_raw)
            & (old_price_raw > 0)
        )
        valid_new_limit_price = (
            (new_kind == 1)
            & np.isfinite(new_price_raw)
            & (new_price_raw > 0)
        )
        old_price[valid_old_limit_price] = (tick_projection['submit_price_tick'][old[valid_old_limit_price]]
            if tick_projection is not None else raw_prices_to_ticks(
            old_price_raw[valid_old_limit_price],
            raw_units_per_tick,
        ))
        new_price[valid_new_limit_price] = (tick_projection['submit_price_tick'][replacement[valid_new_limit_price]]
            if tick_projection is not None else raw_prices_to_ticks(
            new_price_raw[valid_new_limit_price],
            raw_units_per_tick,
        ))
        valid_prices = valid_old_limit_price & valid_new_limit_price
        change = new_price - old_price
        directed = np.where(orders.side_code[old] == 1, change, -change)
        selected_cancel_spreads = np.asarray(
            cancel_spreads[cancel_index], dtype=np.float64
        )
        normalised_cancel_spreads = np.full(
            selected_cancel_spreads.shape, np.nan, dtype=np.float64
        )
        observable_spread = np.isfinite(selected_cancel_spreads) & (
            selected_cancel_spreads >= 0
        )
        if np.any(observable_spread):
            normalised_cancel_spreads[observable_spread] = (tick_projection['cancel_spreads'][cancel_index[observable_spread]]
                if tick_projection is not None else raw_gaps_to_ticks(
                selected_cancel_spreads[observable_spread],
                raw_units_per_tick,
                absolute=True,
            ))
        directed = directed.astype(np.float64, copy=False)
        directed[~valid_prices] = np.nan
    if "side" in requested:
        side = np.where(orders.side_code[old] == 1, "B", "S")
    sequence_mode = np.where(cancel_first, np.asarray("cancel_first", dtype=object), np.asarray("replace_first", dtype=object))
    if "replacement_best_opponent_tick_pre" in requested:
        replacement_best_opponent = np.where(
            orders.side_code[replacement] == 1,
            orders.pre_best_ask_tick[replacement],
            orders.pre_best_bid_tick[replacement],
        ).astype(np.float64, copy=False)
    if "replacement_effective_price_tick_pre" in requested:
        replacement_effective_price = orders.effective_price_tick_pre[
            replacement
        ].astype(np.float64, copy=False)
    if requested & {"candidate_policy_schema_version", "candidate_policy_hash"}:
        fixed_policy = (
            candidate_gate_config.quantity_gate_fraction
            == FIXED_CANDIDATE_POLICY.quantity_gate_fraction
            and candidate_gate_config.limit_price_gate_ticks is None
        )
        candidate_policy_schema_version = (
            FIXED_CANDIDATE_POLICY_SCHEMA_VERSION
            if fixed_policy
            else "diagnostic_candidate_gate_v2"
        )
        candidate_policy_hash = (
            FIXED_CANDIDATE_POLICY.policy_hash
            if fixed_policy
            else candidate_gate_config.config_hash
        )

    if requested & {"cancel_ord_type", "replacement_ord_type"}:
        ord_type_labels = np.asarray(("", "L", "M", "U", "V"), dtype=object)
    constant_true = lambda: np.ones(len(cancel_index), dtype=bool)
    factories: Mapping[str, Callable[[], np.ndarray]] = {
        "channel_no": lambda: orders.channel_no[old],
        "cancel_order_id": lambda: orders.order_id[old],
        "cancel_seq": lambda: cancels.cancel_seq[cancel_index],
        "cancel_ts": lambda: cancels.cancel_ts_ns[cancel_index].astype(
            "datetime64[ns]"
        ),
        "replacement_order_id": lambda: orders.order_id[replacement],
        "replacement_submit_seq": lambda: orders.submit_seq[replacement],
        "replacement_submit_ts": lambda: orders.submit_ts_ns[
            replacement
        ].astype("datetime64[ns]"),
        "side": lambda: side,
        "sequence_mode": lambda: sequence_mode,
        "cancel_event_qty": lambda: cancels.cancel_event_qty[cancel_index],
        "cancel_remaining_before": lambda: cancels.remaining_before[
            cancel_index
        ],
        "replacement_submit_qty": lambda: orders.submit_qty[replacement],
        "old_price_tick": lambda: old_price,
        "directed_price_change_ticks": lambda: directed,
        "cancel_spread_ticks_pre": lambda: normalised_cancel_spreads,
        "cancel_ord_type": lambda: ord_type_labels[orders.ord_type_code[old]],
        "replacement_ord_type": lambda: ord_type_labels[
            orders.ord_type_code[replacement]
        ],
        "replacement_best_opponent_tick_pre": lambda: replacement_best_opponent,
        "replacement_effective_price_tick_pre": lambda: replacement_effective_price,
        "qty_gate_distance_fraction": lambda: qty_gate_distance,
        "qty_log_distance_best": lambda: qty_log_distance,
        "qty_reference_selected": lambda: qty_reference,
        "price_gate_lane": lambda: price_gate_lane,
        "price_gate_distance_ticks": lambda: price_gate_distance,
        "replacement_marketability": lambda: replacement_marketability,
        "candidate_gate_config_hash": lambda: np.broadcast_to(
            np.asarray(candidate_gate_config.config_hash), (len(cancel_index),)),
        "candidate_policy_schema_version": lambda: np.broadcast_to(
            np.asarray(candidate_policy_schema_version), (len(cancel_index),)),
        "candidate_policy_hash": lambda: np.broadcast_to(
            np.asarray(candidate_policy_hash), (len(cancel_index),)),
        "quantity_gate_fraction": lambda: np.repeat(
            candidate_gate_config.quantity_gate_fraction, len(cancel_index)
        ),
        "quantity_distance_fraction": lambda: qty_gate_distance,
        "quantity_selected_source": lambda: qty_reference,
        "ordinary_price_distance_ticks": lambda: price_gate_distance,
        "bbo_distance_ticks": lambda: bbo_distance,
        "special_marketability_tick_gap": lambda: special_marketability_tick_gap,
        "price_hard_gate_applied": lambda: np.repeat(
            candidate_gate_config.limit_price_gate_ticks is not None,
            len(cancel_index),
        ),
        "quote_tick_rule_hash": lambda: np.broadcast_to(
            np.asarray(quote_tick_metadata.source_sha256), (len(cancel_index),)),
        "candidate_accepted_before_overlap": constant_true,
        "overlap_accepted": constant_true,
    }
    output_schema = pa.schema(
        [PAIR_CANDIDATE_ARROW_SCHEMA_V5.field(name) for name in output_columns]
    )
    nullable_from_pandas = {
        "replacement_best_opponent_tick_pre",
        "replacement_effective_price_tick_pre",
        "price_gate_distance_ticks",
        "replacement_marketability",
        "ordinary_price_distance_ticks",
        "bbo_distance_ticks",
        "special_marketability_tick_gap",
    }
    view_arrays = MappingProxyType(
        {name: np.asarray(factories[name]()) for name in output_columns}
    )
    native_score_codes = None
    if encode_arrow:
        arrays = [
            pa.array(
                view_arrays[name],
                type=output_schema.field(name).type,
                from_pandas=(name in nullable_from_pandas),
            )
            for name in output_columns
        ]
        batch = pa.RecordBatch.from_arrays(
            [_record_batch_array(value) for value in arrays],
            schema=output_schema,
        )
        retained_view_arrays = None
    else:
        batch = _empty_v3_record_batch()
        retained_view_arrays = view_arrays
        if prepare_native_score_codes:
            # Accepted rows already have a valid lane; auxiliary codes share their row axis.
            native_score_codes = (
                np.where(cancel_first, np.int8(1), np.int8(2)),
                np.where(price_gate_lane == 'limit_tick', np.int8(1), np.int8(2)),
            )
    return _CandidateBatchResult(
        batch=batch,
        accepted_cancel_positions=cancel_index,
        accepted_replacement_positions=replacement,
        basic_rejected_count=basic_rejected,
        segment_rejected_count=segment_rejected,
        missing_segment_rejected_count=missing_segment_rejected,
        quantity_unobservable_rejected_count=(
            gates.quantity_unobservable_rejected_count
        ),
        quantity_distance_rejected_count=(
            gates.quantity_distance_rejected_count
        ),
        ordinary_price_unobservable_rejected_count=(
            gates.ordinary_price_unobservable_rejected_count
        ),
        qty_gate_rejected_count=gates.qty_rejected_count,
        limit_price_gate_rejected_count=(
            gates.limit_price_rejected_count
        ),
        special_price_unobservable_rejected_count=(
            gates.special_price_unobservable_rejected_count
        ),
        gate_accepted_count=gate_accepted_count,
        overlap_checked_count=overlap_checked_count,
        replace_first_live_count=int(np.count_nonzero(replace_first & live)),
        replace_first_traded_count=int(np.count_nonzero(replace_first & traded)),
        overlap_lookup_seconds=overlap_seconds,
        gate_seconds=gate_seconds,
        arrow_encode_seconds=time.perf_counter() - encode_started,
        price_tick_telemetry=gates.price_tick_telemetry,
        view_arrays=retained_view_arrays,
        native_score_codes=native_score_codes,
    )


def _empty_price_tick_telemetry(
    metadata: QuoteTickMetadata,
) -> dict[str, object]:
    empty = PriceTickTelemetry(
        raw_units_per_tick=metadata.raw_units_per_tick
    )
    return {
        "schema_version": "formal_pair_price_tick_telemetry_v1",
        "price_unit_semantics": PRICE_UNIT_SEMANTICS,
        "quote_metadata_schema_version": metadata.schema_version,
        "quote_metadata_hash": metadata.metadata_hash,
        "quote_rule_sha256": metadata.source_sha256,
        "raw_units_per_tick": metadata.raw_units_per_tick,
        "ordinary_lane_count": 0,
        "special_or_marketable_lane_count": 0,
        "unclassified_lane_count": 0,
        "ordinary": empty.as_payload(
            quote_metadata_hash=metadata.metadata_hash,
            quote_rule_sha256=metadata.source_sha256,
            lane="ordinary_limit",
        ),
        "special_or_marketable": empty.as_payload(
            quote_metadata_hash=metadata.metadata_hash,
            quote_rule_sha256=metadata.source_sha256,
            lane="special_or_marketable",
        ),
        "scalar_vector_reconciliation_count": 0,
        "scalar_vector_mismatch_count": 0,
    }


def _empty_v3_record_batch() -> pa.RecordBatch:
    return pa.RecordBatch.from_arrays(
        [pa.array([], type=field.type) for field in PAIR_CANDIDATE_ARROW_SCHEMA_V5],
        schema=PAIR_CANDIDATE_ARROW_SCHEMA_V5,
    )


def _record_batch_array(
    value: pa.Array | pa.ChunkedArray,
) -> pa.Array:
    """Collapse Arrow-backed pandas results before RecordBatch construction."""

    if isinstance(value, pa.ChunkedArray):
        value = value.combine_chunks()
    if not isinstance(value, pa.Array):
        raise TypeError(
            "pair candidate encoding did not produce an Arrow Array"
        )
    return value


def build_pair_candidate_store(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    staging_path: Path | PairCandidateBuildTarget,
    source_events: pd.DataFrame | None = None,
    max_wall_seconds: float = 3.0,
    max_event_count: int | None = None,
    candidate_gate_config: CandidateGateConfig | None = None,
    batch_config: PairCandidateBatchConfig = PairCandidateBatchConfig(),
    date: str | None = None,
    code: str | None = None,
    quote_tick_metadata: QuoteTickMetadata | None = None,
    additional_sinks: Sequence[object] = (),
) -> PairCandidateStore:
    """Build legal gated candidates with bounded NumPy v4 batches."""

    # Imported lazily to keep the public pairing types available to the stream
    # module while it orchestrates the existing enumeration primitives.
    from .formal_pair_stream import (
        ParquetPairCandidateSink,
        produce_pair_candidate_stream,
    )

    gate_config = candidate_gate_config or CandidateGateConfig(
        pair_horizon_seconds=max_wall_seconds,
        event_horizon=max_event_count,
    )
    if gate_config.pair_horizon_nanoseconds != seconds_to_nanoseconds(
        max_wall_seconds
    ):
        raise ValueError(
            "candidate gate horizon does not match pair enumeration window"
        )
    outcome = produce_pair_candidate_stream(
        lifecycle,
        event_prestate,
        sinks=(
            ParquetPairCandidateSink(
                target=staging_path,
                batch_config=batch_config,
            ),
            *additional_sinks,
        ),
        source_events=source_events,
        max_wall_seconds=(
            gate_config.pair_horizon_nanoseconds / 1_000_000_000
        ),
        max_event_count=max_event_count,
        candidate_gate_config=gate_config,
        batch_config=batch_config,
        date=date,
        code=code,
        quote_tick_metadata=quote_tick_metadata,
    )
    store = outcome.sink_results[0]
    if not isinstance(store, PairCandidateStore):
        raise TypeError("ParquetPairCandidateSink did not return a pair store")
    for sink_result in outcome.sink_results[1:]:
        if type(sink_result).__name__ == "PairReductionResult":
            store._pair_reduction_result = sink_result
    return store

    # The implementation below is retained temporarily as a frozen audit
    # reference during the stream-shadow rollout.  It is unreachable from the
    # public wrapper and must not be used by new consumers.

    started = time.perf_counter()
    wall_limit = _positive(max_wall_seconds, "max_wall_seconds")
    event_limit = (
        None
        if max_event_count is None
        else _positive_integer(max_event_count, "max_event_count")
    )
    if not isinstance(batch_config, PairCandidateBatchConfig):
        raise TypeError("batch_config must be PairCandidateBatchConfig")
    orders = _prepare_order_columns(lifecycle)
    artifact_date = orders.date or (
        pd.Timestamp(date).date().isoformat() if date is not None else ""
    )
    artifact_code = orders.code or (str(code).zfill(6) if code is not None else "")
    if date is not None and orders.date and artifact_date != pd.Timestamp(date).date().isoformat():
        raise ValueError("pair candidate lifecycle date does not match requested date")
    if code is not None and orders.code and artifact_code != str(code).zfill(6):
        raise ValueError("pair candidate lifecycle code does not match requested code")
    spread_lookup = _prepare_spread_lookup(event_prestate)
    segment_lookup = _encode_segments(source_events)
    cancels = _flatten_cancel_columns(orders)
    csr = _build_child_event_csr(orders)
    child_lookup = _build_child_event_lookup(csr)
    cancel_segments = segment_lookup.lookup(cancels.cancel_seq)
    order_segments = segment_lookup.lookup(orders.submit_seq)
    cancel_spreads = spread_lookup.lookup(
        cancels.cancel_seq,
        orders.order_id[cancels.cancel_old_position],
    )
    build_target = (
        staging_path
        if isinstance(staging_path, PairCandidateBuildTarget)
        else PairCandidateBuildTarget(
            path=Path(staging_path),
            is_uncommitted_unique_component=False,
        )
    )
    target = build_target.path
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = (
        target
        if build_target.is_uncommitted_unique_component
        else _unique_staging_path(target)
    )

    metadata_seed = {
        "schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
        "date": artifact_date,
        "code": artifact_code,
    }
    writer_schema = PAIR_CANDIDATE_ARROW_SCHEMA_V2.with_metadata(
        _pair_metadata_bytes(metadata_seed)
    )
    prepare_seconds = time.perf_counter() - started
    writer: pq.ParquetWriter | None = None
    raw_pair_count = 0
    basic_rejected_count = 0
    overlap_checked_count = 0
    candidate_row_count = 0
    batch_count = 0
    max_raw_pair_count = 0
    max_output_batch_rows = 0
    arrow_bytes = 0
    replace_first_live_count = 0
    replace_first_traded_count = 0
    segment_rejected_count = 0
    missing_segment_rejected_count = 0
    window_enumeration_seconds = 0.0
    overlap_lookup_seconds = 0.0
    arrow_encode_seconds = 0.0
    parquet_write_seconds = 0.0
    writer_open_seconds = 0.0
    writer_close_seconds = 0.0
    internal_finalize_seconds = 0.0
    observed_replacement = np.zeros(len(orders), dtype=np.bool_)
    enumeration_raw_pair_count = 0
    enumeration_basic_rejected_count = 0
    enumeration_segment_rejected_count = 0
    enumeration_missing_segment_rejected_count = 0

    def collect_enumeration_audit(audit: _PairEnumerationAudit) -> None:
        nonlocal enumeration_raw_pair_count
        nonlocal enumeration_basic_rejected_count
        nonlocal enumeration_segment_rejected_count
        nonlocal enumeration_missing_segment_rejected_count
        enumeration_raw_pair_count += audit.raw_pair_count
        enumeration_basic_rejected_count += audit.basic_rejected_count
        enumeration_segment_rejected_count += audit.segment_rejected_count
        enumeration_missing_segment_rejected_count += (
            audit.missing_segment_rejected_count
        )

    output_anchor_by_key: dict[tuple[int, int], int] = {}
    try:
        writer_open_started = time.perf_counter()
        writer = pq.ParquetWriter(
            temporary,
            writer_schema,
            compression="zstd",
        )
        writer_open_seconds = time.perf_counter() - writer_open_started
        if not segment_lookup.suspended:
            wall_limit_ns = seconds_to_nanoseconds(wall_limit)
            windows = iter(
                _iter_candidate_pair_windows(
                    orders,
                    cancels,
                    wall_limit_ns=wall_limit_ns,
                    event_limit=event_limit,
                    batch_config=batch_config,
                    cancel_segments=cancel_segments,
                    order_segments=order_segments,
                    audit_sink=collect_enumeration_audit,
                )
            )
            while True:
                enumeration_started = time.perf_counter()
                try:
                    cancel_positions, replacement_positions = next(windows)
                except StopIteration:
                    window_enumeration_seconds += (
                        time.perf_counter() - enumeration_started
                    )
                    break
                window_enumeration_seconds += (
                    time.perf_counter() - enumeration_started
                )
                max_raw_pair_count = max(max_raw_pair_count, len(cancel_positions))
                candidate = _candidate_record_batch(
                    orders,
                    cancels,
                    child_lookup,
                    cancel_positions=cancel_positions,
                    replacement_positions=replacement_positions,
                    cancel_segments=cancel_segments,
                    order_segments=order_segments,
                    cancel_spreads=cancel_spreads,
                    wall_limit_ns=wall_limit_ns,
                    event_limit=event_limit,
                )
                basic_rejected_count += candidate.basic_rejected_count
                segment_rejected_count += candidate.segment_rejected_count
                missing_segment_rejected_count += (
                    candidate.missing_segment_rejected_count
                )
                overlap_checked_count += candidate.overlap_checked_count
                overlap_lookup_seconds += candidate.overlap_lookup_seconds
                arrow_encode_seconds += candidate.arrow_encode_seconds
                batch = candidate.batch
                if batch.num_rows == 0:
                    continue
                for cancel_position in np.unique(
                    candidate.accepted_cancel_positions
                ):
                    old_position = int(cancels.cancel_old_position[cancel_position])
                    key = (
                        int(orders.order_id[old_position]),
                        int(cancels.cancel_seq[cancel_position]),
                    )
                    previous = output_anchor_by_key.setdefault(key, int(cancel_position))
                    if previous != int(cancel_position):
                        raise ValueError(
                            "pair candidate construction produced duplicate edge keys"
                        )
                observed_replacement[
                    candidate.accepted_replacement_positions
                ] = True
                write_started = time.perf_counter()
                writer.write_batch(
                    batch,
                    row_group_size=batch_config.parquet_row_group_rows,
                )
                parquet_write_seconds += time.perf_counter() - write_started
                candidate_row_count += batch.num_rows
                batch_count += 1
                max_output_batch_rows = max(max_output_batch_rows, batch.num_rows)
                arrow_bytes += int(batch.nbytes)
                replace_first_live_count += candidate.replace_first_live_count
                replace_first_traded_count += (
                    candidate.replace_first_traded_count
                )
                del batch
            raw_pair_count += enumeration_raw_pair_count
            basic_rejected_count += enumeration_basic_rejected_count
            segment_rejected_count += enumeration_segment_rejected_count
            missing_segment_rejected_count += (
                enumeration_missing_segment_rejected_count
            )
        elapsed = time.perf_counter() - started
        stats = PairCandidateBuildStats(
            order_count=len(orders),
            valid_cancel_count=len(cancels),
            raw_pair_count=raw_pair_count,
            basic_rejected_count=basic_rejected_count,
            overlap_checked_count=overlap_checked_count,
            accepted_pair_count=candidate_row_count,
            candidate_row_count=candidate_row_count,
            batch_count=batch_count,
            max_raw_pair_count=max_raw_pair_count,
            max_output_batch_rows=max_output_batch_rows,
            arrow_bytes=arrow_bytes,
            build_seconds=elapsed,
            prepare_seconds=prepare_seconds,
            window_enumeration_seconds=window_enumeration_seconds,
            overlap_lookup_seconds=overlap_lookup_seconds,
            arrow_encode_seconds=arrow_encode_seconds,
            parquet_write_seconds=parquet_write_seconds,
            writer_open_seconds=writer_open_seconds,
            writer_close_seconds=0.0,
            internal_finalize_seconds=0.0,
            replace_first_live_count=replace_first_live_count,
            replace_first_traded_count=replace_first_traded_count,
            segment_rejected_count=segment_rejected_count,
            missing_segment_rejected_count=missing_segment_rejected_count,
        )
        writer_close_started = time.perf_counter()
        writer.add_key_value_metadata(
            _pair_metadata_bytes(
                {
                    **metadata_seed,
                    **{
                        field.name: getattr(stats, field.name)
                        for field in fields(PairCandidateBuildStats)
                    },
                }
            )
        )
        writer.close()
        writer_close_seconds = time.perf_counter() - writer_close_started
        writer = None
        if build_target.is_uncommitted_unique_component:
            internal_finalize_seconds = 0.0
        else:
            internal_finalize_started = time.perf_counter()
            temporary.replace(target)
            internal_finalize_seconds = (
                time.perf_counter() - internal_finalize_started
            )
        stats = replace(
            stats,
            writer_close_seconds=writer_close_seconds,
            internal_finalize_seconds=internal_finalize_seconds,
        )
        generation_root = (
            target.parent
            if build_target.is_uncommitted_unique_component
            and target.parent.parent.name == "generations"
            else None
        )
        return PairCandidateStore(
            path=target,
            stats=stats,
            schema_version=PAIR_CANDIDATE_SCHEMA_VERSION,
            date=artifact_date,
            code=artifact_code,
            batch_size=batch_config.max_pairs_per_batch,
            _replacement_order_ids=np.sort(
                orders.order_id[observed_replacement]
            ).astype(np.int64, copy=False),
            _owns_path=True,
            _artifact_root=(
                generation_root.parent.parent
                if generation_root is not None
                else None
            ),
            _generation_id=(
                generation_root.name if generation_root is not None else None
            ),
        )
    except BaseException:
        if writer is not None:
            writer.close()
        if not build_target.is_uncommitted_unique_component:
            temporary.unlink(missing_ok=True)
        raise


def write_pair_candidates(
    frame: pd.DataFrame | PairCandidateStore,
    path: str | Path,
    *,
    artifact_metadata: Mapping[str, object] | None = None,
) -> Path:
    """Persist audit frames or finalize an active gated pair store."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(frame, PairCandidateStore):
        frame._ensure_open()
        if frame.schema_version != PAIR_CANDIDATE_SCHEMA_VERSION:
            raise ValueError(
                f"only {PAIR_CANDIDATE_SCHEMA_VERSION} stores may be finalized"
            )
        if frame._artifact_root is not None:
            artifact_root = frame._artifact_root.resolve()
            accepted_targets = {
                artifact_root,
                (artifact_root / "manifest.json").resolve(),
            }
            if target.resolve() not in accepted_targets:
                raise ValueError(
                    "generation-backed pair store must be committed to its artifact root"
                )
            if frame._generation_id is None:
                raise ValueError("generation-backed pair store is missing generation_id")
            generation = ArtifactGeneration(
                artifact_root=artifact_root,
                generation_id=frame._generation_id,
                generation_root=frame.path.parent,
            )
            component = ArtifactComponent(
                name="components",
                relative_path=frame.path.name,
                row_count=int(frame.stats.candidate_row_count),
                byte_size=int(frame.path.stat().st_size),
                logical_fingerprint=frame._logical_fingerprint,
            )
            metadata = dict(artifact_metadata or {})
            manifest = generation.commit(
                artifact_schema_version=PAIR_CANDIDATE_SCHEMA_VERSION,
                components=[component],
                metadata={
                    **metadata,
                    "date": frame.date,
                    "code": frame.code,
                    "batch_size": int(frame.batch_size),
                    "stats": {
                        field.name: getattr(frame.stats, field.name)
                        for field in fields(PairCandidateBuildStats)
                    },
                },
            )
            resolved = resolve_artifact_components(
                artifact_root,
                expected_artifact_schema=PAIR_CANDIDATE_SCHEMA_VERSION,
            )
            if resolved.get("components") != frame.path.resolve():
                raise ValueError("committed pair component did not resolve exactly")
            frame._owns_path = False
            _validate_pair_candidate_store(frame)
            return manifest
        if frame.path.resolve() != target.resolve():
            frame.path.replace(target)
            frame.path = target
        frame._owns_path = False
        _validate_pair_candidate_store(frame)
        return target

    if set(PAIR_CANDIDATE_COLUMNS_V1) == set(frame.columns):
        normalised = _normalise_pair_candidates(frame)
        versions = normalised["schema_version"].dropna().unique().tolist()
        if versions not in ([], [PAIR_CANDIDATE_SCHEMA_VERSION_V1]):
            raise ValueError(f"unsupported v1 schema versions: {versions}")
        temporary = _unique_staging_path(target)
        try:
            normalised.to_parquet(temporary, index=False)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        return target

    version = _single_file_value(frame, "schema_version")
    if not version:
        version = str(
            frame.attrs.get(
                "pair_candidate_schema_version",
                PAIR_CANDIDATE_SCHEMA_VERSION,
            )
        )
    if version == PAIR_CANDIDATE_SCHEMA_VERSION_V2:
        base_columns = PAIR_CANDIDATE_BASE_COLUMNS_V2
        schema = PAIR_CANDIDATE_ARROW_SCHEMA_V2
    elif version in {
        PAIR_CANDIDATE_SCHEMA_VERSION_V3,
        PAIR_CANDIDATE_SCHEMA_VERSION_V4,
    }:
        base_columns = PAIR_CANDIDATE_BASE_COLUMNS_V4
        schema = (
            PAIR_CANDIDATE_ARROW_SCHEMA_V4
            if version == PAIR_CANDIDATE_SCHEMA_VERSION_V4
            else PAIR_CANDIDATE_ARROW_SCHEMA_V3
        )
    elif version == PAIR_CANDIDATE_SCHEMA_VERSION:
        base_columns = PAIR_CANDIDATE_BASE_COLUMNS
        schema = PAIR_CANDIDATE_ARROW_SCHEMA_V5
    else:
        raise ValueError(
            f"columnar pair frame has unsupported schema version: {version!r}"
        )
    missing = sorted(set(base_columns) - set(frame.columns))
    if missing:
        raise ValueError(
            f"pair candidate {version} frame is missing base columns: {missing}"
        )
    date = _single_file_value(frame, "date")
    code = _single_file_value(frame, "code")
    metadata = {
        key: frame.attrs.get(f"pair_candidate_{key}")
        for key in (
            PAIR_CANDIDATE_V5_REQUIRED_METADATA_KEYS
            if version == PAIR_CANDIDATE_SCHEMA_VERSION
            else PAIR_CANDIDATE_V4_REQUIRED_METADATA_KEYS
            if version == PAIR_CANDIDATE_SCHEMA_VERSION_V4
            else PAIR_CANDIDATE_V3_REQUIRED_METADATA_KEYS
        )
        if f"pair_candidate_{key}" in frame.attrs
    }
    metadata.update(dict(artifact_metadata or {}))
    _write_columnar_frame(
        frame,
        target,
        schema_version=version,
        base_columns=base_columns,
        arrow_schema=schema,
        date=date,
        code=code,
        batch_config=PairCandidateBatchConfig(),
        artifact_metadata=metadata,
    )
    return target


def read_pair_candidate_store(path: str | Path) -> PairCandidateStore:
    """Open an explicitly versioned pair artifact without schema promotion."""

    requested = Path(path)
    artifact_root: Path | None = None
    generation_id: str | None = None
    if requested.is_dir() or requested.name == "manifest.json":
        artifact_root = (
            requested.parent if requested.name == "manifest.json" else requested
        ).resolve()
        components = resolve_artifact_components(
            artifact_root,
            expected_artifact_schema=PAIR_CANDIDATE_SCHEMA_VERSION,
        )
        source = components.get("components")
        if source is None:
            raise ValueError("pair artifact manifest is missing components")
        generation_id = source.parent.name
    else:
        source = requested
    if not source.is_file():
        raise FileNotFoundError(source)
    parquet = pq.ParquetFile(source)
    names = tuple(parquet.schema_arrow.names)
    metadata = _decoded_parquet_metadata(parquet)
    if names == PAIR_CANDIDATE_BASE_COLUMNS:
        version = metadata.get("schema_version", "")
        if version != PAIR_CANDIDATE_SCHEMA_VERSION:
            raise ValueError(
                "columnar pair candidate metadata must declare "
                f"{PAIR_CANDIDATE_SCHEMA_VERSION!r}; got {version!r}"
            )
        _validate_columnar_pair_metadata(
            metadata,
            schema_version=version,
            parquet=parquet,
        )
        date = metadata.get("date", "")
        code = metadata.get("code", "")
    elif names == PAIR_CANDIDATE_BASE_COLUMNS_V4:
        version = metadata.get("schema_version", "")
        if version not in {
            PAIR_CANDIDATE_SCHEMA_VERSION_V3,
            PAIR_CANDIDATE_SCHEMA_VERSION_V4,
        }:
            raise ValueError(
                "legacy columnar pair candidate metadata must declare "
                f"{PAIR_CANDIDATE_SCHEMA_VERSION_V3!r} or "
                f"{PAIR_CANDIDATE_SCHEMA_VERSION_V4!r}; got {version!r}"
            )
        _validate_columnar_pair_metadata(
            metadata,
            schema_version=version,
            parquet=parquet,
        )
        date = metadata.get("date", "")
        code = metadata.get("code", "")
    elif names == PAIR_CANDIDATE_BASE_COLUMNS_V2:
        version = metadata.get("schema_version", "")
        if version != PAIR_CANDIDATE_SCHEMA_VERSION_V2:
            raise ValueError(
                "v2 pair candidate metadata must declare "
                f"{PAIR_CANDIDATE_SCHEMA_VERSION_V2!r}; got {version!r}"
            )
        date = metadata.get("date", "")
        code = metadata.get("code", "")
    elif names == PAIR_CANDIDATE_COLUMNS_V1:
        version = PAIR_CANDIDATE_SCHEMA_VERSION_V1
        date, code, row_versions = _read_v1_file_constants(parquet)
        if row_versions not in (set(), {PAIR_CANDIDATE_SCHEMA_VERSION_V1}):
            raise ValueError(f"unsupported v1 row schema versions: {sorted(row_versions)}")
    else:
        raise ValueError(f"unsupported pair candidate Parquet columns: {names}")

    row_count = int(parquet.metadata.num_rows)
    segment_rejected = _metadata_int(metadata, "segment_rejected_count")
    missing_segment_rejected = _metadata_int(
        metadata, "missing_segment_rejected_count"
    )
    basic_rejected = _metadata_int(metadata, "basic_rejected_count")
    overlap_checked = _metadata_int(
        metadata,
        "overlap_checked_count",
        default=row_count,
    )
    qty_rejected = _metadata_int(
        metadata, "pair_qty_gate_rejected_count"
    )
    limit_rejected = _metadata_int(
        metadata, "pair_limit_price_gate_rejected_count"
    )
    special_rejected = _metadata_int(
        metadata,
        "pair_special_price_unobservable_rejected_count",
    )
    stats = PairCandidateBuildStats(
        order_count=_metadata_int(metadata, "order_count"),
        valid_cancel_count=_metadata_int(metadata, "valid_cancel_count"),
        raw_pair_count=_metadata_int(
            metadata,
            "raw_pair_count",
            default=(
                basic_rejected
                + segment_rejected
                + missing_segment_rejected
                + qty_rejected
                + limit_rejected
                + special_rejected
                + overlap_checked
            ),
        ),
        basic_rejected_count=basic_rejected,
        overlap_checked_count=overlap_checked,
        accepted_pair_count=_metadata_int(
            metadata,
            "accepted_pair_count",
            default=row_count,
        ),
        candidate_row_count=row_count,
        batch_count=_metadata_int(
            metadata,
            "batch_count",
            default=int(parquet.metadata.num_row_groups),
        ),
        max_raw_pair_count=_metadata_int(metadata, "max_raw_pair_count"),
        max_output_batch_rows=_metadata_int(metadata, "max_output_batch_rows"),
        arrow_bytes=int(source.stat().st_size),
        build_seconds=_metadata_float(metadata, "build_seconds"),
        prepare_seconds=_metadata_float(metadata, "prepare_seconds"),
        window_enumeration_seconds=_metadata_float(
            metadata, "window_enumeration_seconds"
        ),
        overlap_lookup_seconds=_metadata_float(
            metadata, "overlap_lookup_seconds"
        ),
        arrow_encode_seconds=_metadata_float(
            metadata, "arrow_encode_seconds"
        ),
        parquet_write_seconds=_metadata_float(
            metadata, "parquet_write_seconds"
        ),
        writer_open_seconds=_metadata_float(
            metadata, "writer_open_seconds"
        ),
        writer_close_seconds=_metadata_float(
            metadata, "writer_close_seconds"
        ),
        internal_finalize_seconds=_metadata_float(
            metadata, "internal_finalize_seconds"
        ),
        pair_gate_seconds=_metadata_float(
            metadata, "pair_gate_seconds"
        ),
        replace_first_live_count=_metadata_int(
            metadata, "replace_first_live_count"
        ),
        replace_first_traded_count=_metadata_int(
            metadata, "replace_first_traded_count"
        ),
        segment_rejected_count=segment_rejected,
        missing_segment_rejected_count=missing_segment_rejected,
        pair_qty_gate_rejected_count=qty_rejected,
        pair_limit_price_gate_rejected_count=limit_rejected,
        pair_special_price_unobservable_rejected_count=special_rejected,
        pair_gate_accepted_count=_metadata_int(
            metadata,
            "pair_gate_accepted_count",
            default=overlap_checked,
        ),
        pair_quantity_unobservable_rejected_count=_metadata_int(
            metadata,
            "pair_quantity_unobservable_rejected_count",
        ),
        pair_quantity_distance_rejected_count=_metadata_int(
            metadata,
            "pair_quantity_distance_rejected_count",
            default=qty_rejected,
        ),
        pair_ordinary_price_unobservable_rejected_count=_metadata_int(
            metadata,
            "pair_ordinary_price_unobservable_rejected_count",
        ),
        pair_ordinary_price_distance_rejected_count=_metadata_int(
            metadata,
            "pair_ordinary_price_distance_rejected_count",
            default=limit_rejected,
        ),
    )
    return PairCandidateStore(
        path=source,
        stats=stats,
        schema_version=version,
        date=date,
        code=code,
        batch_size=250_000,
        _artifact_root=artifact_root,
        _generation_id=generation_id,
        _metadata=MappingProxyType(dict(metadata)),
    )


def iter_pair_candidate_batches(
    path: str | Path,
    *,
    columns: Sequence[str] | None = None,
    batch_size: int = 250_000,
) -> Iterator[pa.RecordBatch]:
    """Yield bounded canonical batches from either persisted schema version."""

    store = read_pair_candidate_store(path)
    try:
        yield from store.iter_record_batches(columns=columns, batch_size=batch_size)
    finally:
        store.close(remove_owned_staging=False)


def pair_candidate_fingerprint(
    source: str | Path | PairCandidateStore | pd.DataFrame,
    *,
    batch_size: int = 250_000,
) -> str:
    """Hash pair content under its declared immutable schema contract."""

    schema_version = _pair_candidate_source_schema(source)
    if schema_version == PAIR_CANDIDATE_SCHEMA_VERSION_V1:
        frame = (
            read_pair_candidates(source, view="legacy_v1")
            if isinstance(source, (str, Path))
            else _normalise_pair_candidates(pd.read_parquet(source.path))
            if isinstance(source, PairCandidateStore)
            else source
        )
        digest = hashlib.sha256()
        digest.update(
            pd.util.hash_pandas_object(frame, index=False)
            .to_numpy(dtype="<u8")
            .tobytes()
        )
        return digest.hexdigest()

    fingerprint_version = {
        PAIR_CANDIDATE_SCHEMA_VERSION_V2: (
            PAIR_CANDIDATE_FINGERPRINT_VERSION_V2
        ),
        PAIR_CANDIDATE_SCHEMA_VERSION_V3: (
            PAIR_CANDIDATE_FINGERPRINT_VERSION_V3
        ),
        PAIR_CANDIDATE_SCHEMA_VERSION_V4: (
            PAIR_CANDIDATE_FINGERPRINT_VERSION_V4
        ),
        PAIR_CANDIDATE_SCHEMA_VERSION: (
            PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
        ),
    }[schema_version]
    canonical_columns = _canonical_columns_for_schema(schema_version)
    digest = hashlib.sha256()
    digest.update(f"{fingerprint_version}\0".encode("utf-8"))
    if schema_version == PAIR_CANDIDATE_SCHEMA_VERSION:
        metadata = _pair_candidate_source_metadata(source)
        for key in (
            "price_unit_semantics",
            "quote_metadata_schema_version",
            "quote_metadata_hash",
            "quote_rule_sha256",
            "raw_units_per_tick",
            "candidate_policy_schema_version",
            "candidate_policy_hash",
            "price_semantics_version",
        ):
            if key not in metadata:
                raise ValueError(
                    f"{schema_version} fingerprint metadata is missing {key!r}"
                )
            digest.update(
                f"{key}={metadata[key]}\0".encode("utf-8")
            )
    for frame in _iter_pair_candidate_fingerprint_frames(
        source,
        batch_size=batch_size,
    ):
        digest.update(
            pd.util.hash_pandas_object(
                frame.loc[:, list(canonical_columns)],
                index=False,
            )
            .to_numpy(dtype="<u8")
            .tobytes()
        )
    return f"{fingerprint_version}:{digest.hexdigest()}"


def update_pair_candidate_fingerprint(
    digest: object,
    source: str | Path | PairCandidateStore | pd.DataFrame,
    *,
    batch_size: int = 250_000,
) -> str:
    """Update a composite digest while preserving the historical v1 branch."""

    schema_version = _pair_candidate_source_schema(source)
    if schema_version == PAIR_CANDIDATE_SCHEMA_VERSION_V1:
        frame = (
            read_pair_candidates(source, view="legacy_v1")
            if isinstance(source, (str, Path))
            else _normalise_pair_candidates(pd.read_parquet(source.path))
            if isinstance(source, PairCandidateStore)
            else source
        )
        digest.update(
            pd.util.hash_pandas_object(frame, index=False)
            .to_numpy(dtype="<u8")
            .tobytes()
        )
        return schema_version
    digest.update(
        pair_candidate_fingerprint(source, batch_size=batch_size).encode("utf-8")
    )
    return schema_version


def _pair_candidate_source_schema(
    source: str | Path | PairCandidateStore | pd.DataFrame,
) -> str:
    if isinstance(source, PairCandidateStore):
        return source.schema_version
    if isinstance(source, (str, Path)):
        store = read_pair_candidate_store(source)
        try:
            return store.schema_version
        finally:
            store.close(remove_owned_staging=False)
    if not isinstance(source, pd.DataFrame):
        raise TypeError("pair candidate source must be a path, store, or DataFrame")
    versions = source.get(
        "schema_version",
        pd.Series(dtype="object"),
    ).dropna().astype(str).unique().tolist()
    if not versions:
        declared = source.attrs.get("pair_candidate_schema_version")
        if declared in {
            PAIR_CANDIDATE_SCHEMA_VERSION_V1,
            PAIR_CANDIDATE_SCHEMA_VERSION_V2,
            PAIR_CANDIDATE_SCHEMA_VERSION_V3,
            PAIR_CANDIDATE_SCHEMA_VERSION_V4,
            PAIR_CANDIDATE_SCHEMA_VERSION,
        }:
            return str(declared)
    if versions == [PAIR_CANDIDATE_SCHEMA_VERSION]:
        return PAIR_CANDIDATE_SCHEMA_VERSION
    if versions == [PAIR_CANDIDATE_SCHEMA_VERSION_V3]:
        return PAIR_CANDIDATE_SCHEMA_VERSION_V3
    if versions == [PAIR_CANDIDATE_SCHEMA_VERSION_V4]:
        return PAIR_CANDIDATE_SCHEMA_VERSION_V4
    if versions == [PAIR_CANDIDATE_SCHEMA_VERSION_V2]:
        return PAIR_CANDIDATE_SCHEMA_VERSION_V2
    if versions in ([], [PAIR_CANDIDATE_SCHEMA_VERSION_V1]):
        return PAIR_CANDIDATE_SCHEMA_VERSION_V1
    raise ValueError(f"unsupported pair candidate schema versions: {versions}")


def _iter_pair_candidate_fingerprint_frames(
    source: str | Path | PairCandidateStore | pd.DataFrame,
    *,
    batch_size: int,
) -> Iterator[pd.DataFrame]:
    schema_version = _pair_candidate_source_schema(source)
    canonical_columns = _canonical_columns_for_schema(schema_version)
    if isinstance(source, pd.DataFrame):
        missing = sorted(
            set(canonical_columns).difference(source.columns)
        )
        if missing:
            raise KeyError(
                f"{schema_version} pair candidate fingerprint missing "
                f"columns: {missing}"
            )
        size = _positive_integer(batch_size, "batch_size")
        for start in range(0, len(source), size):
            yield source.iloc[start : start + size].loc[
                :, list(canonical_columns)
            ]
        return
    owns_store = not isinstance(source, PairCandidateStore)
    store = (
        read_pair_candidate_store(source)
        if owns_store
        else source
    )
    assert isinstance(store, PairCandidateStore)
    try:
        yield from store.iter_frames(
            columns=canonical_columns,
            batch_size=batch_size,
        )
    finally:
        if owns_store:
            store.close(remove_owned_staging=False)


def _canonical_columns_for_schema(
    schema_version: str,
) -> tuple[str, ...]:
    if schema_version in {
        PAIR_CANDIDATE_SCHEMA_VERSION_V3,
        PAIR_CANDIDATE_SCHEMA_VERSION_V4,
    }:
        return PAIR_CANDIDATE_CANONICAL_COLUMNS_V4
    if schema_version == PAIR_CANDIDATE_SCHEMA_VERSION:
        return PAIR_CANDIDATE_CANONICAL_COLUMNS
    if schema_version == PAIR_CANDIDATE_SCHEMA_VERSION_V2:
        return (
            *PAIR_CANDIDATE_BASE_COLUMNS_V2,
            *PAIR_CANDIDATE_DERIVED_COLUMNS,
            *PAIR_CANDIDATE_FILE_METADATA_KEYS,
        )
    raise ValueError(
        f"schema {schema_version!r} has no columnar canonical contract"
    )


def _pair_candidate_source_metadata(
    source: str | Path | PairCandidateStore | pd.DataFrame,
) -> Mapping[str, object]:
    if isinstance(source, PairCandidateStore):
        return source._metadata
    if isinstance(source, (str, Path)):
        store = read_pair_candidate_store(source)
        try:
            return dict(store._metadata)
        finally:
            store.close(remove_owned_staging=False)
    return {
        str(key).removeprefix("pair_candidate_"): value
        for key, value in source.attrs.items()
        if str(key).startswith("pair_candidate_")
        and key != "pair_candidate_schema_version"
    }


def read_pair_candidates(
    path: str | Path,
    *,
    view: str = "canonical",
    include_derived: bool = True,
    include_file_metadata: bool = True,
) -> pd.DataFrame:
    """Read a compatibility frame while preserving bounded reader APIs."""

    store = read_pair_candidate_store(path)
    try:
        if view == "legacy_v1":
            if store.schema_version != PAIR_CANDIDATE_SCHEMA_VERSION_V1:
                raise ValueError("legacy_v1 view is unavailable for v2 artifacts")
            return _normalise_pair_candidates(pd.read_parquet(store.path))
        if view != "canonical":
            raise ValueError(f"unsupported pair candidate view: {view!r}")
        return store.to_frame(
            include_derived=include_derived,
            include_file_metadata=include_file_metadata,
        )
    finally:
        store.close(remove_owned_staging=False)


def _global_one_to_one(ordered: pd.DataFrame, score_column: str) -> pd.DataFrame:
    from scipy.optimize import linear_sum_assignment

    left_nodes = sorted(
        set(
            zip(
                ordered["cancel_order_id"].astype(int),
                ordered["cancel_seq"].astype(int),
            )
        )
    )
    right_nodes = sorted(ordered["replacement_order_id"].astype(int).unique().tolist())
    left_index = {node: idx for idx, node in enumerate(left_nodes)}
    right_index = {node: idx for idx, node in enumerate(right_nodes)}
    # One private dummy column per left node permits every cancellation to stay unmatched.
    weights = np.zeros((len(left_nodes), len(right_nodes) + len(left_nodes)), dtype="float64")
    row_lookup: dict[tuple[int, int], int] = {}
    for preference_rank, (row_index, row) in enumerate(ordered.iterrows()):
        left = left_index[(int(row["cancel_order_id"]), int(row["cancel_seq"]))]
        right = right_index[int(row["replacement_order_id"])]
        tie_bonus = 1e-12 / float(preference_rank + 1)
        weight = float(row[score_column]) + tie_bonus
        if weight > weights[left, right]:
            weights[left, right] = weight
            row_lookup[(left, right)] = int(row_index)
    assigned_left, assigned_right = linear_sum_assignment(weights, maximize=True)
    indices = [
        row_lookup[(left, right)]
        for left, right in zip(assigned_left, assigned_right)
        if right < len(right_nodes) and (left, right) in row_lookup and weights[left, right] > 0
    ]
    return ordered.loc[indices].copy()


def _ordered_edges(frame: pd.DataFrame, score_column: str) -> pd.DataFrame:
    return frame.sort_values(
        [
            score_column,
            "abs_delta_t_seconds",
            "replacement_submit_seq",
            "replacement_order_id",
            "cancel_order_id",
            "cancel_seq",
        ],
        ascending=[False, True, True, True, True, True],
        kind="mergesort",
    )


def _replacement_overlap_state(replacement: object, cancel_seq: int) -> tuple[bool, bool]:
    remaining = _optional_non_negative(getattr(replacement, "submit_qty", None))
    if remaining is None:
        return False, False
    traded = False
    children: list[tuple[int, str, float]] = []
    for event in _event_dicts(getattr(replacement, "trade_events", [])):
        seq = _optional_integer(event.get("seq"))
        qty = _optional_non_negative(event.get("qty"))
        if seq is not None and qty is not None and seq <= cancel_seq:
            children.append((seq, "trade", qty))
    for event in _event_dicts(getattr(replacement, "cancel_events", [])):
        seq = _optional_integer(event.get("seq"))
        if seq is None or seq > cancel_seq:
            continue
        before = _optional_non_negative(event.get("remaining_before"))
        after = _optional_non_negative(event.get("remaining_after"))
        qty = before - after if before is not None and after is not None else _optional_non_negative(event.get("qty"))
        if qty is not None:
            children.append((seq, "cancel", qty))
    for _, kind, qty in sorted(children):
        remaining -= qty
        traded |= kind == "trade" and qty > 0
    return remaining > 0, traded


def _cancel_spread_map(event_prestate: pd.DataFrame) -> dict[tuple[int, int], float]:
    cancel = event_prestate.loc[event_prestate["event_leg"].astype(str).eq("cancel")].copy()
    values: dict[tuple[int, int], float] = {}
    for row in cancel.itertuples(index=False):
        seq = _optional_integer(row.seq)
        order_id = _optional_integer(row.action_order_id)
        spread = _optional_non_negative(row.spread_ticks_pre)
        if seq is None or order_id is None:
            continue
        key = (seq, order_id)
        if key in values:
            raise ValueError(f"duplicate cancellation pre-state row: {key}")
        values[key] = float(spread) if spread is not None else math.nan
    return values


def _segment_map(
    source_events: pd.DataFrame | None,
) -> tuple[Mapping[int, str], bool, bool]:
    if source_events is None:
        return {}, False, False
    if "is_suspended" in source_events.columns:
        suspended = source_events["is_suspended"].astype("boolean").fillna(False)
        if bool(suspended.any()):
            return {}, True, True
    segment_column = next(
        (
            column
            for column in ("trading_segment_id", "segment_id", "phase")
            if column in source_events.columns
        ),
        None,
    )
    if segment_column is None:
        return {}, False, False
    if "seq" not in source_events.columns:
        raise ValueError("source_events with explicit segments must contain seq")
    values: dict[int, str] = {}
    for row in source_events[["seq", segment_column]].itertuples(index=False, name=None):
        seq = _optional_integer(row[0])
        segment = str(row[1]).strip() if not pd.isna(row[1]) else ""
        if seq is None or not segment:
            continue
        previous = values.get(seq)
        if previous is not None and previous != segment:
            raise ValueError(f"conflicting trading segment for seq={seq}")
        values[seq] = segment
    return values, True, False


def _segment_for(
    seq: int, *, segment_by_seq: Mapping[int, str], explicit: bool
) -> str | None:
    return segment_by_seq.get(seq) if explicit else DEFAULT_SEGMENT_ID


def _price_components(
    side: str,
    old_price: float | None,
    new_price: float | None,
    spread: float,
) -> dict[str, float]:
    if old_price is None or new_price is None:
        return {
            "old_price_tick": math.nan,
            "new_price_tick": math.nan,
            "price_change_ticks": math.nan,
            "directed_price_change_ticks": math.nan,
            "abs_price_diff_ticks": math.nan,
            "cancel_spread_ticks_pre": float(spread),
            "price_distance_spread_units": math.nan,
        }
    change = new_price - old_price
    directed = change if side == "B" else -change
    distance = abs(change)
    denominator = max(1.0, float(spread)) if math.isfinite(float(spread)) else math.nan
    return {
        "old_price_tick": float(old_price),
        "new_price_tick": float(new_price),
        "price_change_ticks": float(change),
        "directed_price_change_ticks": float(directed),
        "abs_price_diff_ticks": float(distance),
        "cancel_spread_ticks_pre": float(spread),
        "price_distance_spread_units": float(distance / denominator)
        if math.isfinite(denominator)
        else math.nan,
    }


def _pair_batch_numpy(
    batch: pa.RecordBatch | Mapping[str, np.ndarray] | pd.DataFrame,
    column: str,
) -> np.ndarray:
    if isinstance(batch, pa.RecordBatch):
        index = batch.schema.get_field_index(column)
        if index < 0:
            raise KeyError(f"pair candidate batch is missing column: {column}")
        return batch.column(index).to_numpy(zero_copy_only=False)
    if isinstance(batch, pd.DataFrame):
        if column not in batch:
            raise KeyError(f"pair candidate batch is missing column: {column}")
        return batch[column].to_numpy(copy=False)
    try:
        return np.asarray(batch[column])
    except KeyError as exc:
        raise KeyError(f"pair candidate batch is missing column: {column}") from exc


def _normalise_canonical_frame(
    frame: pd.DataFrame,
    *,
    columns: Sequence[str],
) -> pd.DataFrame:
    requested = tuple(columns)
    missing = sorted(set(requested) - set(frame.columns))
    unknown = sorted(set(requested) - set(PAIR_CANDIDATE_CANONICAL_COLUMNS))
    if missing or unknown:
        raise ValueError(
            f"canonical pair candidate columns mismatch; missing={missing} unknown={unknown}"
        )
    result = frame.loc[:, list(requested)].copy()
    for column in _V1_INTEGER_COLUMNS:
        if column in result:
            result[column] = pd.to_numeric(result[column], errors="raise").astype("int64")
    for column in (
        *PAIR_CANDIDATE_DERIVED_COLUMNS,
        "cancel_event_qty",
        "cancel_remaining_before",
        "replacement_submit_qty",
        "old_price_tick",
        "directed_price_change_ticks",
        "cancel_spread_ticks_pre",
        "replacement_best_opponent_tick_pre",
        "replacement_effective_price_tick_pre",
        "qty_gate_distance_fraction",
        "qty_log_distance_best",
        "price_gate_distance_ticks",
        "replacement_marketability",
    ):
        if column in result:
            result[column] = pd.to_numeric(result[column], errors="coerce").astype(
                "float64"
            )
    for column in ("cancel_ts", "replacement_submit_ts"):
        if column in result:
            result[column] = to_datetime(result[column], errors="raise")
    for column in (
        "side",
        "sequence_mode",
        "cancel_ord_type",
        "replacement_ord_type",
        "qty_reference_selected",
        "price_gate_lane",
        "candidate_gate_config_hash",
        *PAIR_CANDIDATE_FILE_METADATA_KEYS,
    ):
        if column in result:
            result[column] = result[column].astype("object")
    result.attrs["pair_candidate_schema_version"] = (
        str(result["schema_version"].iloc[0])
        if "schema_version" in result and not result.empty
        else PAIR_CANDIDATE_SCHEMA_VERSION
    )
    return result.reset_index(drop=True)


def _empty_canonical_frame(columns: Sequence[str]) -> pd.DataFrame:
    raw: dict[str, pd.Series] = {}
    for column in columns:
        field = _arrow_field_for_pair_column(column)
        if pa.types.is_integer(field.type):
            dtype = "int64"
        elif pa.types.is_floating(field.type):
            dtype = "float64"
        elif pa.types.is_timestamp(field.type):
            dtype = "datetime64[ns]"
        else:
            dtype = "object"
        raw[column] = pd.Series(dtype=dtype)
    return _normalise_canonical_frame(pd.DataFrame(raw), columns=columns)


def _single_file_value(frame: pd.DataFrame, column: str) -> str:
    if column in frame:
        values = frame[column].dropna().astype(str).unique().tolist()
        if len(values) > 1:
            raise ValueError(f"pair candidate {column} must be constant per file")
        if values:
            return values[0]
    attr_name = f"pair_candidate_{column}"
    value = frame.attrs.get(attr_name, frame.attrs.get(column, ""))
    return str(value) if value is not None else ""


def _pair_metadata_bytes(values: Mapping[str, object]) -> dict[bytes, bytes]:
    return {
        f"{_PAIR_METADATA_PREFIX}{key}".encode("utf-8"): str(value).encode("utf-8")
        for key, value in values.items()
    }


def _decoded_parquet_metadata(parquet: pq.ParquetFile) -> dict[str, str]:
    raw = parquet.schema_arrow.metadata or {}
    values: dict[str, str] = {}
    for key, value in raw.items():
        text = key.decode("utf-8", errors="replace")
        if text.startswith(_PAIR_METADATA_PREFIX):
            values[text.removeprefix(_PAIR_METADATA_PREFIX)] = value.decode(
                "utf-8", errors="replace"
            )
    return values


def _validate_columnar_pair_metadata(
    metadata: Mapping[str, object],
    *,
    schema_version: str,
    parquet: pq.ParquetFile | None = None,
) -> None:
    if schema_version not in {
        PAIR_CANDIDATE_SCHEMA_VERSION_V3,
        PAIR_CANDIDATE_SCHEMA_VERSION_V4,
        PAIR_CANDIDATE_SCHEMA_VERSION,
    }:
        raise ValueError(
            f"unsupported columnar pair metadata schema: {schema_version!r}"
        )
    required = (
        PAIR_CANDIDATE_V5_REQUIRED_METADATA_KEYS
        if schema_version == PAIR_CANDIDATE_SCHEMA_VERSION
        else PAIR_CANDIDATE_V4_REQUIRED_METADATA_KEYS
        if schema_version == PAIR_CANDIDATE_SCHEMA_VERSION_V4
        else PAIR_CANDIDATE_V3_REQUIRED_METADATA_KEYS
    )
    missing = sorted(
        set(required) - set(metadata)
    )
    if missing:
        raise ValueError(
            f"{schema_version} metadata is missing required keys: {missing}"
        )
    if str(metadata["schema_version"]) != schema_version:
        raise ValueError(
            f"{schema_version} metadata schema version mismatch"
        )
    try:
        event_horizon = _optional_metadata_integer(
            metadata["pair_candidate_window_events"],
            "pair_candidate_window_events",
        )
        quantity_gate = _optional_metadata_float(
            metadata["quantity_gate_fraction"],
            "quantity_gate_fraction",
        )
        price_gate = _optional_metadata_integer(
            (
                metadata["price_distance_threshold"]
                if schema_version == PAIR_CANDIDATE_SCHEMA_VERSION
                else metadata["limit_price_gate_ticks"]
            ),
            "price_distance_threshold",
        )
        config = CandidateGateConfig(
            pair_horizon_seconds=float(
                metadata["pair_candidate_window_seconds"]
            ),
            event_horizon=event_horizon,
            quantity_gate_fraction=quantity_gate,
            limit_price_gate_ticks=price_gate,
            response_lookback_seconds=float(
                metadata["response_lookback_seconds"]
            ),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{schema_version} metadata contains an invalid gate config"
        ) from exc
    declared = str(metadata["candidate_gate_config_hash"])
    if declared != config.config_hash:
        raise ValueError(
            f"{schema_version} candidate_gate_config_hash mismatch"
        )
    if schema_version in {
        PAIR_CANDIDATE_SCHEMA_VERSION_V4,
        PAIR_CANDIDATE_SCHEMA_VERSION,
    }:
        if str(metadata["price_unit_semantics"]) != PRICE_UNIT_SEMANTICS:
            raise ValueError(
                f"{schema_version} price_unit_semantics mismatch"
            )
        if (
            str(metadata["quote_metadata_schema_version"])
            != QUOTE_METADATA_SCHEMA_VERSION
        ):
            raise ValueError(
                f"{schema_version} quote metadata schema mismatch"
            )
        for key in ("quote_metadata_hash", "quote_rule_sha256"):
            value = str(metadata[key]).lower()
            if len(value) != 64 or any(
                character not in "0123456789abcdef" for character in value
            ):
                raise ValueError(
                    f"{schema_version} {key} must be SHA-256"
                )
        raw_units = _optional_metadata_integer(
            metadata["raw_units_per_tick"],
            "raw_units_per_tick",
        )
        if raw_units is None or raw_units <= 0:
            raise ValueError(
                f"{schema_version} raw_units_per_tick must be positive"
            )
        expected_fingerprint = (
            PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
            if schema_version == PAIR_CANDIDATE_SCHEMA_VERSION
            else PAIR_CANDIDATE_FINGERPRINT_VERSION_V4
        )
        if str(metadata["pair_candidate_fingerprint_version"]) != (
            expected_fingerprint
        ):
            raise ValueError(
                f"{schema_version} fingerprint version mismatch"
            )
    if schema_version == PAIR_CANDIDATE_SCHEMA_VERSION:
        hard_gate = str(metadata["ordinary_price_hard_gate"]).lower()
        expected_hard_gate = "true" if price_gate is not None else "false"
        if hard_gate != expected_hard_gate:
            raise ValueError(
                f"{schema_version} ordinary price hard-gate metadata mismatch"
            )
        expected_unit = (
            "quote_ticks" if price_gate is not None else "not_applicable"
        )
        if str(metadata["price_distance_threshold_unit"]) != expected_unit:
            raise ValueError(
                f"{schema_version} price threshold unit mismatch"
            )
        fixed_policy = (
            quantity_gate == FIXED_CANDIDATE_POLICY.quantity_gate_fraction
            and price_gate is None
        )
        expected_policy_schema = (
            FIXED_CANDIDATE_POLICY_SCHEMA_VERSION
            if fixed_policy
            else "diagnostic_candidate_gate_v2"
        )
        expected_policy_hash = (
            FIXED_CANDIDATE_POLICY.policy_hash
            if fixed_policy
            else config.config_hash
        )
        if (
            str(metadata["candidate_policy_schema_version"])
            != expected_policy_schema
            or str(metadata["candidate_policy_hash"])
            != expected_policy_hash
        ):
            raise ValueError(
                f"{schema_version} candidate policy identity mismatch"
            )
        expected_price_semantics = (
            PRICE_SEMANTICS_VERSION
            if price_gate is None
            else "diagnostic_limit_tick_gate_v2"
        )
        if str(metadata["price_semantics_version"]) != (
            expected_price_semantics
        ):
            raise ValueError(
                f"{schema_version} price semantics mismatch"
            )
    if parquet is not None and parquet.metadata.num_rows:
        observed: set[str] = set()
        for batch in parquet.iter_batches(
            batch_size=250_000,
            columns=["candidate_gate_config_hash"],
        ):
            observed.update(
                str(value)
                for value in batch.column(0).to_pylist()
                if value is not None
            )
            if len(observed) > 1:
                break
        if observed != {declared}:
            raise ValueError(
                f"{schema_version} row candidate gate hash does not "
                "match file metadata"
            )


def _optional_metadata_float(value: object, name: str) -> float | None:
    if value is None or str(value).strip().lower() in {
        "",
        "none",
        "null",
    }:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric or null") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite or null")
    return number


def _optional_metadata_integer(value: object, name: str) -> int | None:
    number = _optional_metadata_float(value, name)
    if number is None:
        return None
    if not number.is_integer():
        raise ValueError(f"{name} must be an integer or null")
    return int(number)


def _metadata_int(
    metadata: Mapping[str, str],
    key: str,
    *,
    default: int = 0,
) -> int:
    raw = metadata.get(key)
    if raw in (None, ""):
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid pair candidate metadata integer {key}={raw!r}") from exc
    if value < 0:
        raise ValueError(f"pair candidate metadata {key} must be non-negative")
    return value


def _metadata_float(
    metadata: Mapping[str, str],
    key: str,
    *,
    default: float = 0.0,
) -> float:
    raw = metadata.get(key)
    if raw in (None, ""):
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid pair candidate metadata float {key}={raw!r}") from exc
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"pair candidate metadata {key} must be finite and non-negative")
    return value


def _unique_staging_path(target: Path) -> Path:
    return target.with_name(f".pair-{os.getpid()}-{uuid4().hex[:12]}.tmp")


def _write_columnar_frame(
    frame: pd.DataFrame,
    target: Path,
    *,
    schema_version: str,
    base_columns: Sequence[str],
    arrow_schema: pa.Schema,
    date: str,
    code: str,
    batch_config: PairCandidateBatchConfig,
    artifact_metadata: Mapping[str, object] | None = None,
) -> None:
    base = _normalise_canonical_frame(
        frame,
        columns=base_columns,
    )
    table = pa.Table.from_pandas(
        base,
        schema=arrow_schema,
        preserve_index=False,
        safe=True,
    )
    metadata_values: dict[str, object] = {
        **dict(artifact_metadata or {}),
        "schema_version": schema_version,
        "date": date,
        "code": code,
        "order_count": 0,
        "valid_cancel_count": 0,
        "raw_pair_count": len(base),
        "basic_rejected_count": 0,
        "overlap_checked_count": len(base),
        "accepted_pair_count": len(base),
        "candidate_row_count": len(base),
        "batch_count": 1 if len(base) else 0,
        "max_raw_pair_count": len(base),
        "max_output_batch_rows": len(base),
        "arrow_bytes": int(table.nbytes),
        "build_seconds": 0.0,
        "prepare_seconds": 0.0,
        "window_enumeration_seconds": 0.0,
        "overlap_lookup_seconds": 0.0,
        "arrow_encode_seconds": 0.0,
        "parquet_write_seconds": 0.0,
        "writer_open_seconds": 0.0,
        "writer_close_seconds": 0.0,
        "internal_finalize_seconds": 0.0,
        "pair_gate_seconds": 0.0,
        **{key: 0 for key in _AUDIT_METADATA_KEYS},
        "pair_gate_accepted_count": len(base),
    }
    if schema_version in {
        PAIR_CANDIDATE_SCHEMA_VERSION_V3,
        PAIR_CANDIDATE_SCHEMA_VERSION_V4,
        PAIR_CANDIDATE_SCHEMA_VERSION,
    }:
        _validate_columnar_pair_metadata(
            metadata_values,
            schema_version=schema_version,
        )
    table = table.replace_schema_metadata(_pair_metadata_bytes(metadata_values))
    temporary = _unique_staging_path(target)
    try:
        pq.write_table(
            table,
            temporary,
            compression="zstd",
            row_group_size=batch_config.parquet_row_group_rows,
        )
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def _read_v1_file_constants(
    parquet: pq.ParquetFile,
) -> tuple[str, str, set[str]]:
    dates: set[str] = set()
    codes: set[str] = set()
    versions: set[str] = set()
    for batch in parquet.iter_batches(
        batch_size=250_000,
        columns=["schema_version", "date", "code"],
    ):
        frame = batch.to_pandas()
        versions.update(frame["schema_version"].dropna().astype(str).unique().tolist())
        dates.update(frame["date"].dropna().astype(str).unique().tolist())
        codes.update(frame["code"].dropna().astype(str).unique().tolist())
        if len(versions) > 1 or len(dates) > 1 or len(codes) > 1:
            raise ValueError("v1 pair candidate file constants are not unique")
    return (
        next(iter(dates), ""),
        next(iter(codes), ""),
        versions,
    )


def _partition_value(path: Path, key: str) -> str | None:
    prefix = f"{key}="
    for parent in (path.parent, *path.parents):
        if parent.name.startswith(prefix):
            return parent.name.removeprefix(prefix)
    return None


def _validate_pair_candidate_store(store: PairCandidateStore) -> None:
    if not store.path.is_file():
        raise FileNotFoundError(store.path)
    parquet = pq.ParquetFile(store.path)
    names = tuple(parquet.schema_arrow.names)
    expected = (
        PAIR_CANDIDATE_BASE_COLUMNS
        if store.schema_version == PAIR_CANDIDATE_SCHEMA_VERSION
        else PAIR_CANDIDATE_BASE_COLUMNS_V4
        if store.schema_version in {
            PAIR_CANDIDATE_SCHEMA_VERSION_V3,
            PAIR_CANDIDATE_SCHEMA_VERSION_V4,
        }
        else PAIR_CANDIDATE_BASE_COLUMNS_V2
        if store.schema_version == PAIR_CANDIDATE_SCHEMA_VERSION_V2
        else PAIR_CANDIDATE_COLUMNS_V1
    )
    if names != expected:
        raise ValueError(
            f"pair candidate schema mismatch; expected={expected} actual={names}"
        )
    if int(parquet.metadata.num_rows) != store.stats.candidate_row_count:
        raise ValueError("pair candidate stats row count does not match Parquet metadata")
    if store.schema_version in {
        PAIR_CANDIDATE_SCHEMA_VERSION_V3,
        PAIR_CANDIDATE_SCHEMA_VERSION_V4,
        PAIR_CANDIDATE_SCHEMA_VERSION,
    }:
        metadata = _decoded_parquet_metadata(parquet)
        if metadata.get("schema_version") != store.schema_version:
            raise ValueError("pair candidate metadata schema version mismatch")
        _validate_columnar_pair_metadata(
            metadata,
            schema_version=store.schema_version,
            parquet=parquet,
        )
        if metadata.get("date", "") != store.date or metadata.get("code", "") != store.code:
            raise ValueError("pair candidate file metadata date/code mismatch")
        for key, value in (("date", store.date), ("code", store.code)):
            partition = _partition_value(store.path, key)
            if partition is not None and partition != value:
                raise ValueError(
                    f"pair candidate {key} partition {partition!r} "
                    f"does not match metadata {value!r}"
                )


def _normalise_pair_candidates(frame: pd.DataFrame) -> pd.DataFrame:
    missing = sorted(set(PAIR_CANDIDATE_COLUMNS) - set(frame.columns))
    extra = sorted(set(frame.columns) - set(PAIR_CANDIDATE_COLUMNS))
    if missing or extra:
        raise ValueError(f"pair candidate columns mismatch; missing={missing} extra={extra}")
    result = frame.loc[:, PAIR_CANDIDATE_COLUMNS].copy()
    for column in _INTEGER_COLUMNS:
        result[column] = pd.to_numeric(result[column], errors="raise").astype("int64")
    for column in _FLOAT_COLUMNS:
        result[column] = pd.to_numeric(result[column], errors="coerce").astype("float64")
    for column in _BOOLEAN_COLUMNS:
        result[column] = result[column].astype("boolean").fillna(False).astype(bool)
    for column in ("cancel_ts", "replacement_submit_ts"):
        result[column] = to_datetime(result[column], errors="raise")
    for column in (
        "schema_version",
        "date",
        "code",
        "side",
        "sequence_mode",
        "cancel_segment_id",
        "replacement_segment_id",
    ):
        result[column] = result[column].astype("object")
    result.attrs["pair_candidate_schema_version"] = PAIR_CANDIDATE_SCHEMA_VERSION_V1
    return result.reset_index(drop=True)


def _empty_pair_candidates() -> pd.DataFrame:
    raw = pd.DataFrame({column: pd.Series(dtype="object") for column in PAIR_CANDIDATE_COLUMNS})
    return _normalise_pair_candidates(raw)


def _abs_log_ratio(numerator: float, denominator: float, epsilon: float = 1e-12) -> float:
    return abs(math.log((float(numerator) + epsilon) / (float(denominator) + epsilon)))


def _event_dicts(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [event for event in value if isinstance(event, dict)]


def _side(value: object) -> str | None:
    text = str(value).strip().upper()
    return text if text in {"B", "S"} else None


def _optional_timestamp(value: object) -> pd.Timestamp | None:
    timestamp = pd.Timestamp(value)
    return None if pd.isna(timestamp) else timestamp


def _optional_integer(value: object) -> int | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if math.isfinite(number) and number.is_integer() else None


def _optional_non_negative(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _optional_positive(value: object) -> float | None:
    number = _optional_non_negative(value)
    return number if number is not None and number > 0 else None


def _positive(value: object, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be positive") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be positive")
    return number


def _positive_integer(value: object, name: str) -> int:
    number = _positive(value, name)
    if not number.is_integer():
        raise ValueError(f"{name} must be an integer")
    return int(number)


def _require_columns(frame: pd.DataFrame, required: set[str], name: str) -> None:
    missing = sorted(required - set(frame.columns))
    if missing:
        raise KeyError(f"{name} is missing required columns: {missing}")
