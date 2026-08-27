"""Exact bounded sufficient rows for formal pair-kernel calibration."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import re
import time
from typing import Any, Mapping

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .formal_artifact_commit import (
    ArtifactComponent,
    ArtifactGeneration,
    resolve_artifact_components,
)
from .formal_evaluation_specs import FactorWindowSpec
from .formal_pair_stream import PairCandidateSink
from .formal_pairing import (
    PAIR_CANDIDATE_ARROW_SCHEMA_V2,
    PAIR_CANDIDATE_FINGERPRINT_VERSION_V5,
    PAIR_CANDIDATE_SCHEMA_VERSION,
    PairCandidateBuildStats,
    PairCandidateBatchView,
    PairCandidateStore,
)


CALIBRATION_SUFFICIENT_SCHEMA_VERSION = "calibration_pair_sufficient_v2"
CALIBRATION_TIE_BREAK_VERSION = "structural_local_best_v1"
CALIBRATION_TRAINING_INTERVAL_VERSION = "train_20260323_20260327_v1"
TRAIN_START = "2026-03-23"
TRAIN_END = "2026-03-27"
CALIBRATION_BASE_COLUMNS = (
    "date",
    "code",
    "side",
    "cancel_order_id",
    "cancel_seq",
    "cancel_ts",
    "replacement_order_id",
    "replacement_submit_seq",
    "replacement_submit_ts",
    "cancel_event_qty",
    "replacement_submit_qty",
    "cancel_spread_ticks_pre",
)
CALIBRATION_DERIVED_COLUMNS = (
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "abs_log_qty_ratio_cancelled",
    "abs_price_diff_ticks",
    "price_distance_spread_units",
)
REQUIRED_COLUMNS = frozenset(
    (*CALIBRATION_BASE_COLUMNS, *CALIBRATION_DERIVED_COLUMNS)
)
REAL_COLUMNS = (
    "date",
    "code",
    "side",
    "cancel_order_id",
    "cancel_seq",
    "cancel_event_qty",
    "replacement_submit_qty",
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "abs_log_qty_ratio_cancelled",
    "price_distance_spread_units",
    "cancel_spread_ticks_pre",
    "cancel_ts",
)
TIE_COLUMNS = (
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "replacement_submit_seq",
    "replacement_order_id",
)
IDENTITY_COLUMNS = ("date", "code", "cancel_order_id", "cancel_seq")
_FORBIDDEN_COLUMN = re.compile(
    r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))", re.IGNORECASE
)
FIXED_POLICY_KERNEL_COLUMNS = (
    "date",
    "code",
    "candidate_policy_schema_version",
    "candidate_policy_hash",
    "quantity_gate_fraction",
    "price_hard_gate_applied",
    "quote_tick_rule_hash",
    "cancel_order_id",
    "cancel_seq",
    "replacement_order_id",
    "replacement_submit_seq",
    "sequence_mode",
    "quantity_distance_fraction",
    "quantity_selected_source",
    "ordinary_price_distance_ticks",
    "bbo_distance_ticks",
    "special_marketability_tick_gap",
    "candidate_accepted_before_overlap",
    "overlap_accepted",
    "abs_delta_t_seconds",
    "abs_delta_event_count",
)
FIXED_POLICY_KERNEL_OPTIONAL_COLUMNS = (
    "liquidity_group",
    "cancel_ts",
    "replacement_submit_ts",
    "side",
    "old_price_tick",
    "replacement_best_opponent_tick_pre",
    "replacement_effective_price_tick_pre",
)
FIXED_POLICY_KERNEL_SUFFICIENT_SCHEMA_VERSION = (
    "fixed_policy_kernel_sufficient_v1"
)
OPEN5M_KERNEL_CALIBRATION_SUFFICIENT_SCHEMA_VERSION = (
    "open5m_kernel_calibration_candidates_v1"
)
OPEN5M_KERNEL_CALIBRATION_COLUMNS = (
    "date",
    "code",
    "cancel_order_id",
    "cancel_seq",
    "cancel_ts",
    "replacement_order_id",
    "replacement_submit_seq",
    "replacement_submit_ts",
    "sequence_mode",
    "price_gate_lane",
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "quantity_distance_fraction",
    "ordinary_price_distance_ticks",
    "bbo_distance_ticks",
    "special_marketability_tick_gap",
)
GATE_CALIBRATION_COLUMNS = (
    "date",
    "code",
    "cancel_order_id",
    "cancel_seq",
    "replacement_order_id",
    "replacement_submit_seq",
    "sequence_mode",
    "qty_gate_distance_fraction",
    "qty_reference_selected",
    "price_gate_lane",
    "price_gate_distance_ticks",
    "abs_delta_t_seconds",
    "abs_delta_event_count",
)
GATE_CALIBRATION_OPTIONAL_COLUMNS = (
    "liquidity_group",
    "cancel_ts",
    "replacement_submit_ts",
    "replacement_marketability",
    "side",
    "old_price_tick",
    "replacement_best_opponent_tick_pre",
    "replacement_effective_price_tick_pre",
)
GATE_CALIBRATION_SUFFICIENT_SCHEMA_VERSION = "candidate_gate_sufficient_v2"
FORMAL_PRICE_IDENTITY_KEYS = (
    "price_unit_semantics",
    "quote_metadata_schema_version",
    "quote_metadata_hash",
    "quote_rule_sha256",
    "raw_units_per_tick",
    "pair_candidate_fingerprint_version",
    "candidate_policy_schema_version",
    "candidate_policy_hash",
    "price_semantics_version",
)
FIXED_POLICY_KERNEL_PERSISTED_COLUMNS = (
    *FIXED_POLICY_KERNEL_COLUMNS,
    "cancel_ts",
    "replacement_submit_ts",
    "side",
    "old_price_tick",
    "replacement_best_opponent_tick_pre",
    "replacement_effective_price_tick_pre",
)
GATE_CALIBRATION_PERSISTED_COLUMNS = (
    *GATE_CALIBRATION_COLUMNS,
    "cancel_ts",
    "replacement_submit_ts",
    "replacement_marketability",
    "side",
    "old_price_tick",
    "replacement_best_opponent_tick_pre",
    "replacement_effective_price_tick_pre",
)
_GATE_CALIBRATION_INTEGER_COLUMNS = frozenset(
    {
        "cancel_order_id",
        "cancel_seq",
        "replacement_order_id",
        "replacement_submit_seq",
    }
)
_GATE_CALIBRATION_TIMESTAMP_COLUMNS = frozenset(
    {"cancel_ts", "replacement_submit_ts"}
)
_GATE_CALIBRATION_FLOAT_COLUMNS = frozenset(
    {
        "quantity_gate_fraction",
        "quantity_distance_fraction",
        "ordinary_price_distance_ticks",
        "bbo_distance_ticks",
        "special_marketability_tick_gap",
        "qty_gate_distance_fraction",
        "price_gate_distance_ticks",
        "replacement_marketability",
        "abs_delta_t_seconds",
        "abs_delta_event_count",
        "old_price_tick",
        "replacement_best_opponent_tick_pre",
        "replacement_effective_price_tick_pre",
    }
)
_GATE_CALIBRATION_BOOLEAN_COLUMNS = frozenset(
    {
        "price_hard_gate_applied",
        "candidate_accepted_before_overlap",
        "overlap_accepted",
    }
)


def _gate_calibration_arrow_field(column: str) -> pa.Field:
    if column in _GATE_CALIBRATION_INTEGER_COLUMNS:
        return pa.field(column, pa.int64(), nullable=False)
    if column in _GATE_CALIBRATION_TIMESTAMP_COLUMNS:
        return pa.field(column, pa.timestamp("ns"), nullable=False)
    if column in _GATE_CALIBRATION_FLOAT_COLUMNS:
        return pa.field(column, pa.float64(), nullable=True)
    if column in _GATE_CALIBRATION_BOOLEAN_COLUMNS:
        return pa.field(column, pa.bool_(), nullable=False)
    return pa.field(column, pa.string(), nullable=False)


GATE_CALIBRATION_ARROW_SCHEMA = pa.schema(
    [
        _gate_calibration_arrow_field(column)
        for column in GATE_CALIBRATION_PERSISTED_COLUMNS
    ]
)
FIXED_POLICY_KERNEL_ARROW_SCHEMA = pa.schema(
    [
        _gate_calibration_arrow_field(column)
        for column in FIXED_POLICY_KERNEL_PERSISTED_COLUMNS
    ]
)
OPEN5M_KERNEL_CALIBRATION_ARROW_SCHEMA = pa.schema(
    [
        _gate_calibration_arrow_field(column)
        for column in OPEN5M_KERNEL_CALIBRATION_COLUMNS
    ]
)


def _validate_candidate_columns(
    columns: Mapping[str, object] | Any,
    *,
    required: tuple[str, ...],
    label: str,
) -> None:
    if isinstance(columns, (pd.Index, list, tuple, set, frozenset)):
        source = columns
    else:
        source = getattr(columns, "names", columns)
    names = tuple(str(value) for value in source)
    forbidden = sorted(name for name in names if _FORBIDDEN_COLUMN.search(name))
    if forbidden:
        raise ValueError(f"forbidden label/return/target/IC columns: {forbidden}")
    missing = sorted(set(required) - set(names))
    if missing:
        raise KeyError(f"candidate table is missing {label} columns: {missing}")


def validate_gate_calibration_columns(columns: Mapping[str, object] | Any) -> None:
    """Validate legacy candidate-gate diagnostics without making them formal."""

    _validate_candidate_columns(
        columns,
        required=GATE_CALIBRATION_COLUMNS,
        label="gate calibration",
    )


def validate_fixed_policy_kernel_columns(
    columns: Mapping[str, object] | Any,
) -> None:
    """Validate the v5 fixed-policy kernel calibration projection."""

    _validate_candidate_columns(
        columns,
        required=FIXED_POLICY_KERNEL_COLUMNS,
        label="fixed-policy kernel",
    )


@dataclass
class CalibrationSelectionState:
    candidate_hasher: Any
    real_parts: list[pd.DataFrame] | None = None
    local_best: pd.DataFrame | None = None
    training_rows_before_qty: int = 0
    training_rows_after_qty: int = 0
    dropped_nontraining_rows: int = 0
    schema_version: str | None = None
    source_metadata: dict[str, object] = field(default_factory=dict)

    @classmethod
    def create(cls) -> "CalibrationSelectionState":
        return cls(candidate_hasher=hashlib.sha256(), real_parts=[])

    @property
    def candidate_hash(self) -> str:
        digest = self.candidate_hasher.hexdigest()
        if self.schema_version == PAIR_CANDIDATE_SCHEMA_VERSION:
            return f"{PAIR_CANDIDATE_FINGERPRINT_VERSION_V5}:{digest}"
        return digest


@dataclass(frozen=True)
class CalibrationSufficientResult:
    rows: pa.Table
    candidate_hash: str
    training_rows_before_qty: int
    training_rows_after_qty: int
    dropped_nontraining_rows: int
    source_metadata: Mapping[str, object] = field(default_factory=dict)


def validate_calibration_columns(candidates: pd.DataFrame) -> None:
    forbidden = sorted(
        column
        for column in candidates.columns
        if _FORBIDDEN_COLUMN.search(str(column))
    )
    if forbidden:
        raise ValueError(f"forbidden label/return/target/IC columns: {forbidden}")
    missing = sorted(REQUIRED_COLUMNS - set(candidates.columns))
    if missing:
        raise KeyError(f"candidate table is missing calibration columns: {missing}")


def set_calibration_schema(
    state: CalibrationSelectionState,
    schema_version: str,
    *,
    metadata: Mapping[str, object] | None = None,
) -> None:
    _set_schema(state, schema_version, metadata=metadata)


def update_calibration_selection(
    candidates: pd.DataFrame,
    state: CalibrationSelectionState,
    *,
    schema_version: str | None = None,
    metadata: Mapping[str, object] | None = None,
    telemetry: dict[str, float] | None = None,
) -> pd.DataFrame:
    """Update the exact hash/count/local-best state with one ordered batch."""

    validate_calibration_columns(candidates)
    versions = (
        candidates["schema_version"].dropna().astype(str).unique().tolist()
        if "schema_version" in candidates
        else []
    )
    if len(versions) > 1:
        raise ValueError(f"candidate table mixes schema versions: {versions}")
    resolved_schema = (
        versions[0]
        if versions
        else schema_version or state.schema_version or "pair_candidates_v1"
    )
    _set_schema(state, resolved_schema, metadata=metadata)
    work = candidates.copy()
    dates = pd.to_datetime(work["date"], errors="coerce", format="mixed")
    if dates.isna().any():
        raise ValueError("candidate table contains invalid dates")
    train_mask = dates.between(pd.Timestamp(TRAIN_START), pd.Timestamp(TRAIN_END))
    state.dropped_nontraining_rows += int((~train_mask).sum())
    training = work.loc[train_mask].copy()
    state.training_rows_before_qty += int(len(training))
    if training.empty:
        return _empty_selected_frame()
    numeric_columns = (
        "abs_delta_t_seconds",
        "abs_delta_event_count",
        "cancel_event_qty",
        "replacement_submit_qty",
        "abs_log_qty_ratio_cancelled",
        "abs_price_diff_ticks",
        "price_distance_spread_units",
        "cancel_spread_ticks_pre",
    )
    for column in numeric_columns:
        training[column] = pd.to_numeric(training[column], errors="coerce")
    invalid_qty = (
        training["cancel_event_qty"].isna()
        | training["replacement_submit_qty"].isna()
        | training["cancel_event_qty"].le(0)
        | training["replacement_submit_qty"].le(0)
    )
    training = training.loc[~invalid_qty].copy()
    state.training_rows_after_qty += int(len(training))
    if training.empty:
        return _empty_selected_frame()
    hash_columns = (
        (*CALIBRATION_BASE_COLUMNS, *CALIBRATION_DERIVED_COLUMNS)
        if state.schema_version == PAIR_CANDIDATE_SCHEMA_VERSION
        else tuple(sorted(REQUIRED_COLUMNS))
    )
    hash_started = time.perf_counter() if telemetry is not None else None
    state.candidate_hasher.update(
        pd.util.hash_pandas_object(
            training.loc[:, list(hash_columns)], index=False
        ).to_numpy().tobytes()
    )
    if hash_started is not None:
        telemetry["pair_calibration_hash"] = float(
            telemetry.get("pair_calibration_hash", 0.0)
        ) + (time.perf_counter() - hash_started)
    reduce_started = time.perf_counter() if telemetry is not None else None
    batch_best = (
        training.sort_values(list(TIE_COLUMNS), kind="mergesort")
        .drop_duplicates(list(IDENTITY_COLUMNS), keep="first")
        .loc[:, [*REAL_COLUMNS, "replacement_submit_seq", "replacement_order_id"]]
        .reset_index(drop=True)
    )
    state.local_best = merge_structural_local_best(state.local_best, batch_best)
    if reduce_started is not None:
        telemetry["pair_calibration_reduce"] = float(
            telemetry.get("pair_calibration_reduce", 0.0)
        ) + (time.perf_counter() - reduce_started)
    return batch_best


def update_calibration_selection_view(
    view: PairCandidateBatchView,
    state: CalibrationSelectionState,
    *,
    telemetry: dict[str, float] | None = None,
) -> pd.DataFrame:
    """Update calibration state directly from one shared typed batch view."""

    resolved_schema = str(
        view.metadata.get("schema_version", PAIR_CANDIDATE_SCHEMA_VERSION)
    )
    _set_schema(state, resolved_schema, metadata=view.metadata)
    date_values = view.array("date")
    dates = pd.to_datetime(date_values, errors="coerce", format="mixed")
    if bool(pd.isna(dates).any()):
        raise ValueError("candidate table contains invalid dates")
    train_mask = np.asarray(
        (dates >= pd.Timestamp(TRAIN_START)) & (dates <= pd.Timestamp(TRAIN_END)),
        dtype=bool,
    )
    state.dropped_nontraining_rows += int((~train_mask).sum())
    state.training_rows_before_qty += int(train_mask.sum())
    if not bool(train_mask.any()):
        return _empty_selected_frame()

    cancel_qty = np.asarray(view.array("cancel_event_qty"), dtype=np.float64)
    replacement_qty = np.asarray(
        view.array("replacement_submit_qty"), dtype=np.float64
    )
    valid_mask = (
        train_mask
        & ~np.isnan(cancel_qty)
        & ~np.isnan(replacement_qty)
        & (cancel_qty > 0.0)
        & (replacement_qty > 0.0)
    )
    state.training_rows_after_qty += int(valid_mask.sum())
    if not bool(valid_mask.any()):
        return _empty_selected_frame()

    hash_columns = (
        (*CALIBRATION_BASE_COLUMNS, *CALIBRATION_DERIVED_COLUMNS)
        if state.schema_version == PAIR_CANDIDATE_SCHEMA_VERSION
        else tuple(sorted(REQUIRED_COLUMNS))
    )
    hash_started = time.perf_counter() if telemetry is not None else None
    state.candidate_hasher.update(
        view.pandas_row_hash_bytes(hash_columns, mask=valid_mask)
    )
    if hash_started is not None:
        telemetry["pair_calibration_hash"] = float(
            telemetry.get("pair_calibration_hash", 0.0)
        ) + (time.perf_counter() - hash_started)

    reduce_started = time.perf_counter() if telemetry is not None else None
    arrays = view.arrays(
        tuple(dict.fromkeys((*REAL_COLUMNS, *TIE_COLUMNS, *IDENTITY_COLUMNS)))
    )
    selected_indices = _lexicographic_local_best_indices(arrays, valid_mask)
    batch_best = pd.DataFrame(
        {
            column: np.asarray(arrays[column])[selected_indices]
            for column in (
                *REAL_COLUMNS,
                "replacement_submit_seq",
                "replacement_order_id",
            )
        }
    ).reset_index(drop=True)
    state.local_best = merge_structural_local_best(state.local_best, batch_best)
    if reduce_started is not None:
        telemetry["pair_calibration_reduce"] = float(
            telemetry.get("pair_calibration_reduce", 0.0)
        ) + (time.perf_counter() - reduce_started)
    return batch_best


def _lexicographic_local_best_indices(
    arrays: Mapping[str, np.ndarray],
    mask: np.ndarray,
) -> np.ndarray:
    eligible = np.flatnonzero(np.asarray(mask, dtype=bool))
    if eligible.size == 0:
        return eligible
    position = np.arange(eligible.size, dtype=np.int64)
    cancel_order_id = np.asarray(arrays["cancel_order_id"], dtype=np.int64)[eligible]
    cancel_seq = np.asarray(arrays["cancel_seq"], dtype=np.int64)[eligible]
    replacement_order_id = np.asarray(
        arrays["replacement_order_id"], dtype=np.int64
    )[eligible]
    replacement_submit_seq = np.asarray(
        arrays["replacement_submit_seq"], dtype=np.int64
    )[eligible]
    event_distance = np.asarray(
        arrays["abs_delta_event_count"], dtype=np.float64
    )[eligible]
    wall_distance = np.asarray(
        arrays["abs_delta_t_seconds"], dtype=np.float64
    )[eligible]
    grouped = np.lexsort(
        (
            position,
            replacement_order_id,
            replacement_submit_seq,
            event_distance,
            wall_distance,
            cancel_seq,
            cancel_order_id,
        )
    )
    first = np.ones(len(grouped), dtype=bool)
    first[1:] = (
        cancel_order_id[grouped[1:]] != cancel_order_id[grouped[:-1]]
    ) | (
        cancel_seq[grouped[1:]] != cancel_seq[grouped[:-1]]
    )
    chosen_positions = grouped[first]
    final_order = np.lexsort(
        (
            position[chosen_positions],
            replacement_order_id[chosen_positions],
            replacement_submit_seq[chosen_positions],
            event_distance[chosen_positions],
            wall_distance[chosen_positions],
        )
    )
    return eligible[chosen_positions[final_order]]


def merge_structural_local_best(
    current: pd.DataFrame | None, batch: pd.DataFrame
) -> pd.DataFrame:
    if current is None or current.empty:
        return batch.copy()
    if batch.empty:
        return current
    return (
        pd.concat([current, batch], ignore_index=True)
        .sort_values(list(TIE_COLUMNS), kind="mergesort")
        .drop_duplicates(list(IDENTITY_COLUMNS), keep="first")
        .reset_index(drop=True)
    )


def finish_calibration_selection(
    state: CalibrationSelectionState,
) -> CalibrationSufficientResult:
    selected = (
        _empty_selected_frame().loc[:, REAL_COLUMNS]
        if state.local_best is None
        else state.local_best.loc[:, REAL_COLUMNS]
    )
    if not selected.empty:
        selected = selected.sort_values(
            ["date", "code", "side", "cancel_order_id", "cancel_seq"],
            kind="mergesort",
        ).reset_index(drop=True)
    return CalibrationSufficientResult(
        rows=pa.Table.from_pandas(selected, preserve_index=False),
        candidate_hash=state.candidate_hash,
        training_rows_before_qty=state.training_rows_before_qty,
        training_rows_after_qty=state.training_rows_after_qty,
        dropped_nontraining_rows=state.dropped_nontraining_rows,
        source_metadata=dict(state.source_metadata),
    )


class CalibrationSufficientSink(PairCandidateSink):
    """Keep at most one exact structural edge per cancellation anchor."""

    _pair_sink_kind = "calibration"

    def __init__(self) -> None:
        self._state = CalibrationSelectionState.create()
        self._metadata: dict[str, object] = {}
        self._begun = False
        self._telemetry_enabled = True
        self._phase_seconds = {
            "pair_calibration_derive": 0.0,
            "pair_calibration_hash": 0.0,
            "pair_calibration_reduce": 0.0,
        }
        self.result: CalibrationSufficientResult | None = None

    def set_telemetry_enabled(self, enabled: bool) -> None:
        self._telemetry_enabled = bool(enabled)

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        if self._begun:
            raise RuntimeError("calibration sufficient sink has already begun")
        missing = sorted(set(PAIR_CANDIDATE_ARROW_SCHEMA_V2.names) - set(schema.names))
        if missing:
            raise KeyError(f"pair stream is missing calibration base fields: {missing}")
        if str(metadata.get("schema_version", "")) != PAIR_CANDIDATE_SCHEMA_VERSION:
            raise ValueError(
                "formal calibration sufficient sink requires "
                f"{PAIR_CANDIDATE_SCHEMA_VERSION}"
            )
        missing_metadata = sorted(
            set(FORMAL_PRICE_IDENTITY_KEYS) - set(metadata)
        )
        if missing_metadata:
            raise ValueError(
                "formal calibration sufficient metadata is missing "
                f"{missing_metadata}"
            )
        if metadata.get("pair_candidate_fingerprint_version") != (
            PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
        ):
            raise ValueError(
                "formal calibration sufficient fingerprint version mismatch"
            )
        self._metadata = dict(metadata)
        _set_schema(
            self._state,
            str(metadata.get("schema_version", PAIR_CANDIDATE_SCHEMA_VERSION)),
            metadata=metadata,
        )
        self._begun = True

    def consume(self, batch: pa.RecordBatch) -> None:
        self.consume_view(
            PairCandidateBatchView.create(batch, metadata=self._metadata)
        )

    def consume_view(self, view: PairCandidateBatchView) -> None:
        if not self._begun:
            raise RuntimeError("calibration sufficient sink is not active")
        derive_started = (
            time.perf_counter() if self._telemetry_enabled else None
        )
        for column in CALIBRATION_DERIVED_COLUMNS:
            view.array(column)
        if derive_started is not None:
            self._phase_seconds["pair_calibration_derive"] += (
                time.perf_counter() - derive_started
            )
        update_calibration_selection_view(
            view,
            self._state,
            telemetry=(self._phase_seconds if self._telemetry_enabled else None),
        )

    def finish(self, *, stats: PairCandidateBuildStats) -> object:
        del stats
        if not self._begun:
            raise RuntimeError("calibration sufficient sink is not active")
        self.result = finish_calibration_selection(self._state)
        return self.result

    def abort(self, exc: BaseException) -> None:
        del exc
        self.result = None

    def telemetry_phase_seconds(self) -> Mapping[str, float]:
        return dict(self._phase_seconds)

    def retained_bytes(self) -> int:
        retained = 0
        if self._state.local_best is not None:
            retained += int(
                self._state.local_best.memory_usage(index=True, deep=True).sum()
            )
        if self.result is not None:
            retained += int(self.result.rows.nbytes)
        return retained


def calibration_sufficient_from_store(
    store: PairCandidateStore,
    *,
    batch_size: int | None = None,
) -> CalibrationSufficientResult:
    sink = CalibrationSufficientSink()
    sink.begin(
        schema=PAIR_CANDIDATE_ARROW_SCHEMA_V2,
        metadata={
            **dict(store._metadata),
            "schema_version": store.schema_version,
            "date": store.date,
            "code": store.code,
        },
    )
    for batch in store.iter_record_batches(
        columns=PAIR_CANDIDATE_ARROW_SCHEMA_V2.names,
        batch_size=batch_size,
    ):
        sink.consume(batch)
    result = sink.finish(stats=store.stats)
    assert isinstance(result, CalibrationSufficientResult)
    return result


def write_calibration_sufficient(
    generation: ArtifactGeneration,
    result: CalibrationSufficientResult,
    *,
    date: str,
    code: str,
    source_pair_schema_version: str = PAIR_CANDIDATE_SCHEMA_VERSION,
    artifact_metadata: Mapping[str, object] | None = None,
) -> Path:
    component = generation.component_path("local_best.parquet")
    pq.write_table(result.rows, component, compression="zstd")
    artifact_component = ArtifactComponent(
        name="local_best",
        relative_path=component.name,
        row_count=result.rows.num_rows,
        byte_size=component.stat().st_size,
        logical_fingerprint=result.candidate_hash,
    )
    source_metadata = {
        **dict(result.source_metadata),
        **dict(artifact_metadata or {}),
    }
    _validate_source_identity(
        {
            **source_metadata,
            "source_pair_schema_version": source_pair_schema_version,
            "source_pair_fingerprint_version": (
                PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
            ),
        }
    )
    return generation.commit(
        artifact_schema_version=CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
        components=(artifact_component,),
        metadata={
            **source_metadata,
            "candidate_hash": result.candidate_hash,
            "source_pair_schema_version": source_pair_schema_version,
            "source_pair_fingerprint_version": (
                PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
            ),
            "training_rows_before_qty": result.training_rows_before_qty,
            "training_rows_after_qty": result.training_rows_after_qty,
            "dropped_nontraining_rows": result.dropped_nontraining_rows,
            "date": pd.Timestamp(date).date().isoformat(),
            "code": str(code).zfill(6),
            "tie_break_version": CALIBRATION_TIE_BREAK_VERSION,
            "training_interval_version": CALIBRATION_TRAINING_INTERVAL_VERSION,
        },
    )


def read_calibration_sufficient(
    artifact_root: str | Path,
    *,
    window_spec: FactorWindowSpec | None = None,
) -> tuple[CalibrationSufficientResult, Mapping[str, object]]:
    requested = Path(artifact_root)
    root = requested.parent if requested.name == "manifest.json" else requested
    if not (root / "manifest.json").is_file():
        from .formal_day_buckets import (
            read_day_bucket_table,
            stock_root_identity,
            stock_root_window_token,
        )
        from .formal_derived_fragments import CALIBRATION_KIND

        output_root, day, code = stock_root_identity(
            root,
            artifact_directory="calibration_pair_sufficient",
        )
        window_token = stock_root_window_token(
            root,
            artifact_directory="calibration_pair_sufficient",
        )
        table, entry = read_day_bucket_table(
            output_root,
            kind=CALIBRATION_KIND,
            date=day,
            code=code,
            window_token=window_token,
        )
        entry_metadata = entry.get("metadata")
        if not isinstance(entry_metadata, dict):
            raise ValueError("calibration day-bucket metadata is missing")
        metadata = {
            **entry_metadata,
            "date": day,
            "code": code,
            "source_pair_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
            "source_pair_fingerprint_version": (
                PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
            ),
            "tie_break_version": CALIBRATION_TIE_BREAK_VERSION,
            "training_interval_version": (
                CALIBRATION_TRAINING_INTERVAL_VERSION
            ),
        }
        _validate_source_identity(metadata)
        if window_spec is not None:
            _validate_window_metadata(metadata, window_spec)
        result = CalibrationSufficientResult(
            rows=table,
            candidate_hash=str(metadata["candidate_hash"]),
            training_rows_before_qty=int(
                metadata["training_rows_before_qty"]
            ),
            training_rows_after_qty=int(
                metadata["training_rows_after_qty"]
            ),
            dropped_nontraining_rows=int(
                metadata["dropped_nontraining_rows"]
            ),
            source_metadata={
                key: metadata[key] for key in FORMAL_PRICE_IDENTITY_KEYS
            },
        )
        if table.num_rows > result.training_rows_after_qty:
            raise ValueError(
                "calibration sufficient rows exceed accepted training rows"
            )
        return result, metadata
    components = resolve_artifact_components(
        root,
        expected_artifact_schema=CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
    )
    if set(components) != {"local_best"}:
        raise ValueError("calibration sufficient artifact has unexpected components")
    manifest_path = root / "manifest.json"
    import json

    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict):
        raise ValueError("calibration sufficient manifest metadata is missing")
    _validate_source_identity(metadata)
    if window_spec is not None:
        _validate_window_metadata(metadata, window_spec)
    table = pq.read_table(components["local_best"])
    result = CalibrationSufficientResult(
        rows=table,
        candidate_hash=str(metadata["candidate_hash"]),
        training_rows_before_qty=int(metadata["training_rows_before_qty"]),
        training_rows_after_qty=int(metadata["training_rows_after_qty"]),
        dropped_nontraining_rows=int(metadata["dropped_nontraining_rows"]),
        source_metadata={
            key: metadata[key] for key in FORMAL_PRICE_IDENTITY_KEYS
        },
    )
    if table.num_rows > result.training_rows_after_qty:
        raise ValueError("calibration sufficient rows exceed accepted training rows")
    return result, metadata


def _set_schema(
    state: CalibrationSelectionState,
    schema_version: str,
    *,
    metadata: Mapping[str, object] | None = None,
) -> None:
    value = str(schema_version)
    if state.schema_version is None:
        state.schema_version = value
        if value == PAIR_CANDIDATE_SCHEMA_VERSION:
            state.candidate_hasher.update(
                f"{PAIR_CANDIDATE_FINGERPRINT_VERSION_V5}\0".encode("utf-8")
            )
    elif state.schema_version != value:
        raise ValueError(
            "calibration candidate files mix schema versions: "
            f"{state.schema_version!r} and {value!r}"
        )
    if value == PAIR_CANDIDATE_SCHEMA_VERSION and metadata is not None:
        available = {
            key: metadata[key]
            for key in FORMAL_PRICE_IDENTITY_KEYS
            if key in metadata
        }
        if available and len(available) != len(FORMAL_PRICE_IDENTITY_KEYS):
            missing = sorted(set(FORMAL_PRICE_IDENTITY_KEYS) - set(available))
            raise ValueError(
                f"calibration fingerprint metadata is incomplete: {missing}"
            )
        if available:
            if available["pair_candidate_fingerprint_version"] != (
                PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
            ):
                raise ValueError("calibration source fingerprint version mismatch")
            if state.source_metadata and state.source_metadata != available:
                raise ValueError(
                    "calibration candidate files mix quote metadata identities"
                )
            if not state.source_metadata:
                state.source_metadata = dict(available)
                for key in FORMAL_PRICE_IDENTITY_KEYS:
                    state.candidate_hasher.update(
                        f"{key}={available[key]}\0".encode("utf-8")
                    )


def _validate_source_identity(metadata: Mapping[str, object]) -> None:
    expected = {
        "source_pair_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
        "source_pair_fingerprint_version": (
            PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
        ),
    }
    if any(metadata.get(key) != value for key, value in expected.items()):
        raise ValueError("calibration sufficient source schema/fingerprint mismatch")
    missing = sorted(set(FORMAL_PRICE_IDENTITY_KEYS) - set(metadata))
    if missing:
        raise ValueError(
            f"calibration sufficient quote identity is missing: {missing}"
        )
    if metadata.get("pair_candidate_fingerprint_version") != (
        PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
    ):
        raise ValueError("calibration sufficient quote fingerprint mismatch")


def _empty_selected_frame() -> pd.DataFrame:
    return pd.DataFrame(
        columns=[*REAL_COLUMNS, "replacement_submit_seq", "replacement_order_id"]
    )


def _validate_window_metadata(
    metadata: Mapping[str, object],
    window_spec: FactorWindowSpec,
) -> None:
    expected = {
        "factor_window_id": window_spec.window_id,
        "factor_window_token": window_spec.output_token,
        "factor_window_spec_hash": window_spec.spec_hash,
        "return_labels_read": False,
    }
    if any(metadata.get(key) != value for key, value in expected.items()):
        raise ValueError("calibration sufficient window identity mismatch")
