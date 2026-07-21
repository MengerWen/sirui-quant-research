"""Exact bounded sufficient rows for formal pair-kernel calibration."""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
from pathlib import Path
import re
from typing import Any, Mapping

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .formal_artifact_commit import (
    ArtifactCommitTelemetry,
    ArtifactGeneration,
    ClosedArtifactComponent,
    close_artifact_component,
    resolve_artifact_components,
)
from .formal_pair_stream import PairCandidateSink
from .formal_pairing import (
    PAIR_CANDIDATE_ARROW_SCHEMA_V2,
    PAIR_CANDIDATE_FINGERPRINT_VERSION_V2,
    PAIR_CANDIDATE_SCHEMA_VERSION,
    PairCandidateBuildStats,
    PairCandidateStore,
    derive_pair_candidate_columns,
    update_pair_candidate_v2_fingerprint_digest,
)


CALIBRATION_SUFFICIENT_SCHEMA_VERSION = "calibration_pair_sufficient_v1"
CALIBRATION_TIE_BREAK_VERSION = "structural_local_best_v1"
CALIBRATION_TRAINING_INTERVAL_VERSION = "train_20200102_20221231_v1"
TRAIN_START = "2020-01-02"
TRAIN_END = "2022-12-31"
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


@dataclass
class CalibrationSelectionState:
    candidate_hasher: Any
    local_best: pd.DataFrame | None = None
    training_rows_before_qty: int = 0
    training_rows_after_qty: int = 0
    dropped_nontraining_rows: int = 0
    schema_version: str | None = None

    @classmethod
    def create(cls) -> "CalibrationSelectionState":
        return cls(candidate_hasher=hashlib.sha256())

    @property
    def candidate_hash(self) -> str:
        digest = self.candidate_hasher.hexdigest()
        if self.schema_version == PAIR_CANDIDATE_SCHEMA_VERSION:
            return f"{PAIR_CANDIDATE_FINGERPRINT_VERSION_V2}:{digest}"
        return digest


@dataclass(frozen=True)
class CalibrationSufficientResult:
    rows: pa.Table
    candidate_hash: str
    training_rows_before_qty: int
    training_rows_after_qty: int
    dropped_nontraining_rows: int
    stream_fingerprint: str | None = None
    selected_rows_fingerprint: str | None = None

    def retained_bytes(self) -> int:
        return int(
            self.rows.nbytes
            + sum(
                len(value.encode("utf-8"))
                for value in (
                    self.candidate_hash,
                    self.stream_fingerprint or "",
                    self.selected_rows_fingerprint or "",
                )
            )
        )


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
    state: CalibrationSelectionState, schema_version: str
) -> None:
    _set_schema(state, schema_version)


def update_calibration_selection(
    candidates: pd.DataFrame,
    state: CalibrationSelectionState,
    *,
    schema_version: str | None = None,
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
    _set_schema(state, resolved_schema)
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
    state.candidate_hasher.update(
        pd.util.hash_pandas_object(
            training.loc[:, list(hash_columns)], index=False
        ).to_numpy().tobytes()
    )
    batch_best = (
        training.sort_values(list(TIE_COLUMNS), kind="mergesort")
        .drop_duplicates(list(IDENTITY_COLUMNS), keep="first")
        .loc[:, [*REAL_COLUMNS, "replacement_submit_seq", "replacement_order_id"]]
        .reset_index(drop=True)
    )
    state.local_best = merge_structural_local_best(state.local_best, batch_best)
    return batch_best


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
    rows = pa.Table.from_pandas(selected, preserve_index=False)
    selected_digest = hashlib.sha256()
    selected_digest.update("\0".join(rows.column_names).encode("utf-8"))
    selected_digest.update(
        pd.util.hash_pandas_object(selected, index=False)
        .to_numpy(dtype="<u8")
        .tobytes()
    )
    return CalibrationSufficientResult(
        rows=rows,
        candidate_hash=state.candidate_hash,
        training_rows_before_qty=state.training_rows_before_qty,
        training_rows_after_qty=state.training_rows_after_qty,
        dropped_nontraining_rows=state.dropped_nontraining_rows,
        selected_rows_fingerprint=(
            f"calibration_selected_rows_v1:{selected_digest.hexdigest()}"
        ),
    )


class CalibrationSufficientSink(PairCandidateSink):
    """Keep at most one exact structural edge per cancellation anchor."""

    def __init__(self, *, audit_stream: bool = False) -> None:
        self._state = CalibrationSelectionState.create()
        self._metadata: dict[str, object] = {}
        self._begun = False
        self.result: CalibrationSufficientResult | None = None
        self._audit_stream = bool(audit_stream)
        self._stream_digest: Any | None = None

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        if self._begun:
            raise RuntimeError("calibration sufficient sink has already begun")
        missing = sorted(set(PAIR_CANDIDATE_ARROW_SCHEMA_V2.names) - set(schema.names))
        if missing:
            raise KeyError(f"pair stream is missing calibration base fields: {missing}")
        self._metadata = dict(metadata)
        if self._audit_stream:
            self._stream_digest = hashlib.sha256()
            self._stream_digest.update(
                f"{PAIR_CANDIDATE_FINGERPRINT_VERSION_V2}\0".encode("utf-8")
            )
        _set_schema(
            self._state,
            str(metadata.get("schema_version", PAIR_CANDIDATE_SCHEMA_VERSION)),
        )
        self._begun = True

    def consume(self, batch: pa.RecordBatch) -> None:
        if not self._begun:
            raise RuntimeError("calibration sufficient sink is not active")
        if self._stream_digest is not None:
            update_pair_candidate_v2_fingerprint_digest(
                self._stream_digest,
                batch,
                metadata={
                    "schema_version": str(self._metadata["schema_version"]),
                    "date": str(self._metadata["date"]),
                    "code": str(self._metadata["code"]),
                },
            )
        derived = derive_pair_candidate_columns(
            batch, columns=CALIBRATION_DERIVED_COLUMNS
        )
        values: dict[str, object] = {
            name: batch.column(batch.schema.get_field_index(name))
            for name in batch.schema.names
        }
        values.update(derived)
        frame = pa.Table.from_arrays(
            [values[name] for name in PAIR_CANDIDATE_ARROW_SCHEMA_V2.names],
            names=list(PAIR_CANDIDATE_ARROW_SCHEMA_V2.names),
        ).to_pandas()
        for name in CALIBRATION_DERIVED_COLUMNS:
            frame[name] = derived[name]
        frame["date"] = str(self._metadata.get("date", ""))
        frame["code"] = str(self._metadata.get("code", "")).zfill(6)
        frame["schema_version"] = str(
            self._metadata.get("schema_version", PAIR_CANDIDATE_SCHEMA_VERSION)
        )
        update_calibration_selection(
            frame,
            self._state,
            schema_version=str(frame["schema_version"].iloc[0]) if len(frame) else None,
        )

    def finish(self, *, stats: PairCandidateBuildStats, summary=None) -> object:
        del stats
        if not self._begun:
            raise RuntimeError("calibration sufficient sink is not active")
        self.result = finish_calibration_selection(self._state)
        if self._stream_digest is not None:
            stream_fingerprint = (
                f"{PAIR_CANDIDATE_FINGERPRINT_VERSION_V2}:"
                f"{self._stream_digest.hexdigest()}"
            )
            expected = getattr(summary, "logical_fingerprint", None)
            if expected is not None and stream_fingerprint != expected:
                raise ValueError("calibration stream fingerprint mismatch")
            self.result = replace(
                self.result,
                stream_fingerprint=stream_fingerprint,
            )
        self._state.local_best = None
        return self.result

    def abort(self, exc: BaseException) -> None:
        del exc
        self.result = None
        self._stream_digest = None

    def retained_bytes(self) -> int:
        if self.result is not None:
            return self.result.retained_bytes()
        if self._state.local_best is None:
            return 0
        return int(
            self._state.local_best.memory_usage(index=True, deep=True).sum()
        )


def calibration_sufficient_from_store(
    store: PairCandidateStore,
    *,
    batch_size: int | None = None,
) -> CalibrationSufficientResult:
    sink = CalibrationSufficientSink()
    sink.begin(
        schema=PAIR_CANDIDATE_ARROW_SCHEMA_V2,
        metadata={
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
) -> Path:
    component = generation.component_path("local_best.parquet")
    artifact_component = write_calibration_sufficient_component(
        component,
        result,
        relative_path=component.name,
        telemetry=generation.telemetry,
    )
    return generation.commit(
        artifact_schema_version=CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
        components=(artifact_component,),
        metadata={
            "candidate_hash": result.candidate_hash,
            "stream_fingerprint": result.stream_fingerprint,
            "selected_rows_fingerprint": result.selected_rows_fingerprint,
            "source_pair_schema_version": source_pair_schema_version,
            "training_rows_before_qty": result.training_rows_before_qty,
            "training_rows_after_qty": result.training_rows_after_qty,
            "dropped_nontraining_rows": result.dropped_nontraining_rows,
            "date": pd.Timestamp(date).date().isoformat(),
            "code": str(code).zfill(6),
            "tie_break_version": CALIBRATION_TIE_BREAK_VERSION,
            "training_interval_version": CALIBRATION_TRAINING_INTERVAL_VERSION,
        },
    )


def write_calibration_sufficient_component(
    component: str | Path,
    result: CalibrationSufficientResult,
    *,
    relative_path: str,
    telemetry: ArtifactCommitTelemetry | None = None,
) -> ClosedArtifactComponent:
    component = Path(component)
    pq.write_table(result.rows, component, compression="zstd")
    return close_artifact_component(
        component,
        name="local_best",
        relative_path=relative_path,
        row_count=result.rows.num_rows,
        logical_fingerprint=result.candidate_hash,
        schema_version=CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
        footer_validator=lambda path: pq.ParquetFile(path),
        telemetry=telemetry,
    )


def read_calibration_sufficient(
    artifact_root: str | Path,
) -> tuple[CalibrationSufficientResult, Mapping[str, object]]:
    requested = Path(artifact_root)
    root = requested.parent if requested.name == "manifest.json" else requested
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
    table = pq.read_table(components["local_best"])
    result = CalibrationSufficientResult(
        rows=table,
        candidate_hash=str(metadata["candidate_hash"]),
        training_rows_before_qty=int(metadata["training_rows_before_qty"]),
        training_rows_after_qty=int(metadata["training_rows_after_qty"]),
        dropped_nontraining_rows=int(metadata["dropped_nontraining_rows"]),
        stream_fingerprint=(
            str(metadata["stream_fingerprint"])
            if metadata.get("stream_fingerprint") is not None
            else None
        ),
        selected_rows_fingerprint=(
            str(metadata["selected_rows_fingerprint"])
            if metadata.get("selected_rows_fingerprint") is not None
            else None
        ),
    )
    if table.num_rows > result.training_rows_after_qty:
        raise ValueError("calibration sufficient rows exceed accepted training rows")
    return result, metadata


def _set_schema(state: CalibrationSelectionState, schema_version: str) -> None:
    value = str(schema_version)
    if state.schema_version is None:
        state.schema_version = value
        if value == PAIR_CANDIDATE_SCHEMA_VERSION:
            state.candidate_hasher.update(
                f"{PAIR_CANDIDATE_FINGERPRINT_VERSION_V2}\0".encode("utf-8")
            )
    elif state.schema_version != value:
        raise ValueError(
            "calibration candidate files mix schema versions: "
            f"{state.schema_version!r} and {value!r}"
        )


def _empty_selected_frame() -> pd.DataFrame:
    return pd.DataFrame(
        columns=[*REAL_COLUMNS, "replacement_submit_seq", "replacement_order_id"]
    )
