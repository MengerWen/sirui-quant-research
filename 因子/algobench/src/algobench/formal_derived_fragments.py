"""Owned local fragments for bounded formal day-bucket publication."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Mapping
from uuid import uuid4

import pandas as pd
import numpy as np
import pyarrow as pa
import pyarrow.ipc as ipc
import pyarrow.parquet as pq

from .formal_calibration_sufficient import (
    CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
    FORMAL_PRICE_IDENTITY_KEYS,
    FIXED_POLICY_KERNEL_ARROW_SCHEMA,
    FIXED_POLICY_KERNEL_PERSISTED_COLUMNS,
    FIXED_POLICY_KERNEL_SUFFICIENT_SCHEMA_VERSION,
    OPEN5M_KERNEL_CALIBRATION_ARROW_SCHEMA,
    OPEN5M_KERNEL_CALIBRATION_COLUMNS,
    OPEN5M_KERNEL_CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
    REAL_COLUMNS,
    CalibrationSufficientResult,
)
from .formal_pair_stream import PairCandidateSink
from .formal_response_audit import RESPONSE_WINNER_SCHEMA
from .formal_pairing import (
    PAIR_CANDIDATE_ARROW_SCHEMA_V5,
    PAIR_CANDIDATE_FINGERPRINT_VERSION_V5,
    PAIR_CANDIDATE_SCHEMA_VERSION,
    PairCandidateBatchView,
    PairCandidateBuildStats,
)
from .historical_baselines import (
    HIST_OBSERVATION_PRIMITIVE_COLUMNS,
    HIST_OBSERVATION_PRIMITIVE_SCHEMA_VERSION,
    HistoricalObservationPrimitives,
)


DERIVED_FRAGMENT_SCHEMA_VERSION = "formal_derived_fragment_v1"
CALIBRATION_KIND = "calibration_sufficient"
GATE_CALIBRATION_KIND = "gate_calibration_candidates"
OPEN5M_KERNEL_CALIBRATION_KIND = "open5m_kernel_calibration_candidates"
HIST_ACTIVITY_KIND = "hist_activity_observations"
HIST_CANCEL_KIND = "hist_cancel_observations"
HIST_LIFETIME_KIND = "hist_lifetime_observations"
HIST_RESPONSE_KIND = "hist_response_observations"
RAW_BANK_AUDIT_SCHEMAS = {
    "response_template_winners": RESPONSE_WINNER_SCHEMA,
    "raw_consensus_orders": pa.schema([
        ("date", pa.string()), ("code", pa.string()),
        ("mechanism_group", pa.int8()), ("order_id", pa.int64()), ("side_code", pa.int8()),
        ("tied_member_bits", pa.uint64()), ("maximum", pa.float64()),
        ("runner_up", pa.float64()), ("observed_member_count", pa.int16())]),
    "f40_matching_edges": pa.schema([
        ("date", pa.string()), ("code", pa.string()),
        ("episode_id", pa.int64()), ("replacement_order_id", pa.int64()), ("W", pa.float64()),
        ("episode_end_seq", pa.int64()), ("replacement_submit_seq", pa.int64()),
        ("source_order_id", pa.int64())]),
    "f63_scale_comparison": pa.schema([
        ("date", pa.string()), ("code", pa.string()),
        ("order_id", pa.int64()), ("side_code", pa.int8()),
        ("old_context", pa.float64()), ("new_context", pa.float64()),
        ("old_marketability", pa.float64()), ("new_marketability", pa.float64()),
        ("old_coverage", pa.bool_()), ("new_coverage", pa.bool_()), ("near_touch", pa.bool_()),
        ("signed_gap_ticks", pa.float64()), ("order_type_code", pa.int8()),
        ("mechanism", pa.float64()), ("mechanism_observed", pa.bool_()),
        ("old_contribution", pa.float64()), ("new_contribution", pa.float64())]),
}
HIST_OBSERVATION_FRAGMENT_KINDS = (
    HIST_ACTIVITY_KIND,
    HIST_CANCEL_KIND,
    HIST_LIFETIME_KIND,
    HIST_RESPONSE_KIND,
)
HIST_OBSERVATION_KIND_TO_FRAME = {
    HIST_ACTIVITY_KIND: "activity",
    HIST_CANCEL_KIND: "cancel_intensity",
    HIST_LIFETIME_KIND: "lifetime",
    HIST_RESPONSE_KIND: "response_latency",
}
HIST_OBSERVATION_FRAME_TO_KIND = {
    frame_kind: fragment_kind
    for fragment_kind, frame_kind in HIST_OBSERVATION_KIND_TO_FRAME.items()
}
ORDER_AUDIT_SUMMARY_KIND = 'order_audit_summary'
ORDER_AUDIT_SUMMARY_SCHEMA = pa.schema([
    ('date', pa.string()), ('code', pa.string()), ('verification_json', pa.string())])
DERIVED_FRAGMENT_KINDS = (
    CALIBRATION_KIND,
    GATE_CALIBRATION_KIND,
    OPEN5M_KERNEL_CALIBRATION_KIND,
    *HIST_OBSERVATION_FRAGMENT_KINDS,
    *RAW_BANK_AUDIT_SCHEMAS,
    ORDER_AUDIT_SUMMARY_KIND,
)
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_RAW_L2_COLUMNS = frozenset(
    {
        "etype",
        "seq",
        "ts",
        "order_id",
        "bid_id",
        "ask_id",
        "price",
        "qty",
        "ord_type",
    }
)


@dataclass(frozen=True)
class DerivedFragment:
    kind: str
    date: str
    code: str
    schema_version: str
    path: str
    row_count: int
    logical_fingerprint: str
    run_id: str
    contains_raw_l2_rows: bool = False
    metadata: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        if self.kind not in DERIVED_FRAGMENT_KINDS:
            raise ValueError(f"unsupported derived fragment kind: {self.kind!r}")
        if not _RUN_ID.fullmatch(str(self.run_id)):
            raise ValueError("derived fragment run_id is invalid")
        if str(self.code).zfill(6) != str(self.code) or not str(self.code).isdigit():
            raise ValueError("derived fragment code must be a six-digit string")
        if int(self.row_count) < 0:
            raise ValueError("derived fragment row_count must be non-negative")
        if self.contains_raw_l2_rows:
            raise ValueError("derived fragments may not contain raw L2 rows")

    def as_payload(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_payload(cls, value: Mapping[str, object]) -> "DerivedFragment":
        return cls(**dict(value))


def validate_derived_scratch_root(
    value: str | Path,
    *,
    output_root: str | Path | None = None,
) -> Path:
    raw = str(value).strip()
    if not raw:
        raise ValueError("derived scratch root must be explicitly configured")
    root = Path(raw).expanduser().resolve()
    anchor = Path(root.anchor).resolve() if root.anchor else None
    if anchor is not None and root == anchor:
        raise ValueError("derived scratch root may not be a filesystem root")
    home = Path.home().resolve()
    if root == home:
        raise ValueError("derived scratch root may not be the home directory")
    if output_root is not None and root == Path(output_root).expanduser().resolve():
        raise ValueError("derived scratch root must differ from output root")
    return root


@dataclass(frozen=True)
class OwnedRawBankAuditInput:
    """Audit buffers constructed from private gathers, with no mutable source aliases."""

    kind: str
    table: pa.Table
    column_hashes: Mapping[str, np.ndarray] | None = None


@dataclass(frozen=True)
class PreparedRawBankAudit:
    """Owned Arrow snapshot and its complete persisted-value identity."""

    kind: str
    date: str
    code: str
    table: pa.Table
    logical_fingerprint: str


def _validate_owned_audit(kind, frame, schema):
    evidence_schema = pa.schema([field for field in schema if field.name not in ("date", "code")])
    if frame.kind != kind or not frame.table.schema.equals(evidence_schema, check_metadata=False):
        raise ValueError("owned raw-bank audit kind or schema differs")


def persisted_raw_bank_audit_fingerprint(kind, frame: OwnedRawBankAuditInput, *, date, code, numeric_hash=None):
    """Hash the persisted audit columns without expanding the owned partition strings."""
    from .formal_exactness import identities_sha256, primitive_arrow_exactness_identity

    schema = RAW_BANK_AUDIT_SCHEMAS[kind]
    _validate_owned_audit(kind, frame, schema)
    if not frame.column_hashes and schema.names[:2] == ["date", "code"]:
        identity = primitive_arrow_exactness_identity(frame.table, numeric_hash=numeric_hash,
            leading_strings={"date": str(date), "code": str(code).zfill(6)})
        if identity is not None:
            return identities_sha256(identity)
    prepared, _, _ = prepare_raw_bank_audit(kind, frame, date=date, code=code,
                                           persisted_only=True, numeric_hash=numeric_hash)
    return prepared.logical_fingerprint


def prepare_raw_bank_audit(kind, frame, *, date, code, persisted_only=False, numeric_hash=None):
    from .formal_exactness import (table_exactness_identities, identities_sha256, constant_string_column_hashes,
        primitive_arrow_exactness_identity)
    schema = RAW_BANK_AUDIT_SCHEMAS[kind]
    if isinstance(frame, OwnedRawBankAuditInput):
        _validate_owned_audit(kind, frame, schema)
        columns = {name: frame.table[name] for name in frame.table.column_names}
        columns.update(date=pa.repeat(str(date), len(frame.table)), code=pa.repeat(str(code).zfill(6), len(frame.table)))
        table = pa.Table.from_pydict(columns, schema=schema)
    else:
        # 隔离外部 DataFrame 的可变数值缓冲区；Arrow 自有输入已在构造时隔离。
        owned = frame.copy(deep=True).assign(date=str(date), code=str(code).zfill(6))
        table = pa.Table.from_pandas(owned.loc[:, schema.names], schema=schema, preserve_index=False)
    evidence_columns = tuple(name for name in schema.names if name not in ("date", "code"))
    column_hashes = dict(frame.column_hashes or {}) if isinstance(frame, OwnedRawBankAuditInput) else {}
    if persisted_only and isinstance(frame, OwnedRawBankAuditInput) and not column_hashes:
        identity = primitive_arrow_exactness_identity(table, numeric_hash=numeric_hash)
        if identity is not None:
            prepared = PreparedRawBankAudit(kind, str(date), str(code).zfill(6), table, identities_sha256(identity))
            return prepared, None, None
    column_hashes.update(date=constant_string_column_hashes(str(date), len(table)),
        code=constant_string_column_hashes(str(code).zfill(6), len(table)))
    projections = {"persisted": tuple(schema.names)}
    if not persisted_only:
        projections["evidence"] = evidence_columns
    canonical, identities = table_exactness_identities(table, projections,
        column_hashes=column_hashes, arrow_int64_lists=kind == "response_template_winners", arrow_strings=True)
    prepared = PreparedRawBankAudit(kind, str(date), str(code).zfill(6), table,
                                    identities_sha256(identities["persisted"]))
    if persisted_only:
        return prepared, None, None
    return prepared, canonical.loc[:, evidence_columns], identities["evidence"]


def write_raw_bank_audit_fragments(scratch_root, *, run_id, date, code, tables, metadata):
    """Publish narrow derived evidence through the existing daily bucket path."""
    from .formal_exactness import table_exactness_identities, identities_sha256, constant_string_column_hashes
    fragments = []
    for kind, schema in RAW_BANK_AUDIT_SCHEMAS.items():
        frame = tables.get(kind)
        if isinstance(frame, PreparedRawBankAudit):
            if (frame.kind, frame.date, frame.code) != (kind, str(date), str(code).zfill(6)) or not frame.table.schema.equals(schema, check_metadata=False):
                raise ValueError("prepared raw-bank audit partition or schema differs")
            table, fingerprint = frame.table, frame.logical_fingerprint
        else:
            table = pa.Table.from_pylist([], schema=schema) if frame is None else pa.Table.from_pandas(
                frame.assign(date=str(date), code=str(code).zfill(6)).loc[:, schema.names],
                schema=schema, preserve_index=False)
            _, identities = table_exactness_identities(table, {"persisted": tuple(table.column_names)},
                column_hashes=dict(date=constant_string_column_hashes(str(date), len(table)),
                    code=constant_string_column_hashes(str(code).zfill(6), len(table))))
            fingerprint = identities_sha256(identities["persisted"])
        fragments.append(write_derived_fragment(scratch_root, run_id=run_id, kind=kind,
            date=date, code=code, table=table, schema_version=f"{kind}_v1",
            logical_fingerprint=fingerprint, metadata=metadata))
    return tuple(fragments)


def write_calibration_fragment(
    scratch_root: str | Path,
    *,
    run_id: str,
    date: str,
    code: str,
    result: CalibrationSufficientResult,
    artifact_metadata: Mapping[str, object] | None = None,
) -> DerivedFragment:
    return write_derived_fragment(
        scratch_root,
        run_id=run_id,
        kind=CALIBRATION_KIND,
        date=date,
        code=code,
        table=result.rows,
        schema_version=CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
        logical_fingerprint=result.candidate_hash,
        metadata={
            **dict(result.source_metadata),
            **dict(artifact_metadata or {}),
            "candidate_hash": result.candidate_hash,
            "source_pair_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
            "source_pair_fingerprint_version": (
                PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
            ),
            "training_rows_before_qty": result.training_rows_before_qty,
            "training_rows_after_qty": result.training_rows_after_qty,
            "dropped_nontraining_rows": result.dropped_nontraining_rows,
        },
    )


class GateCalibrationCandidateSink(PairCandidateSink):
    """Stream only the causal columns needed by the candidate-gate study."""

    _publishes_on_finish = True
    _pair_sink_kind = "gate_calibration"
    _fragment_kind = GATE_CALIBRATION_KIND
    _fragment_schema_version = FIXED_POLICY_KERNEL_SUFFICIENT_SCHEMA_VERSION
    _persisted_columns = FIXED_POLICY_KERNEL_PERSISTED_COLUMNS
    _arrow_schema = FIXED_POLICY_KERNEL_ARROW_SCHEMA

    def __init__(
        self,
        scratch_root: str | Path,
        *,
        run_id: str,
        date: str,
        code: str,
        artifact_metadata: Mapping[str, object] | None = None,
    ) -> None:
        self._scratch_root = validate_derived_scratch_root(scratch_root)
        self._run_id = str(run_id)
        self._date = pd.Timestamp(date).date().isoformat()
        self._code = str(code).zfill(6)
        self._artifact_metadata = dict(artifact_metadata or {})
        self._target: Path | None = None
        self._temporary: Path | None = None
        self._writer: pq.ParquetWriter | None = None
        self._stream_metadata: dict[str, object] = {}
        self._hasher = hashlib.sha256()
        self._hasher.update(
            f"{self._fragment_schema_version}\0".encode(
                "utf-8"
            )
        )
        self._row_count = 0
        self.result: DerivedFragment | None = None

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        if self._writer is not None or self._target is not None:
            raise RuntimeError("gate calibration sink has already begun")
        if str(metadata.get("schema_version", "")) != PAIR_CANDIDATE_SCHEMA_VERSION:
            raise ValueError(
                f"gate calibration sink requires "
                f"{PAIR_CANDIDATE_SCHEMA_VERSION} batches"
            )
        missing_identity = sorted(set(FORMAL_PRICE_IDENTITY_KEYS) - set(metadata))
        if missing_identity:
            raise ValueError(
                f"gate calibration quote identity is missing: {missing_identity}"
            )
        if metadata.get("pair_candidate_fingerprint_version") != (
            PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
        ):
            raise ValueError("gate calibration fingerprint version mismatch")
        missing = sorted(set(PAIR_CANDIDATE_ARROW_SCHEMA_V5.names) - set(schema.names))
        if missing:
            raise KeyError(f"pair stream is missing gate calibration fields: {missing}")
        if str(metadata.get("date", "")) != self._date:
            raise ValueError("gate calibration sink date does not match stream metadata")
        if str(metadata.get("code", "")).zfill(6) != self._code:
            raise ValueError("gate calibration sink code does not match stream metadata")
        if not _RUN_ID.fullmatch(self._run_id):
            raise ValueError("derived fragment run_id is invalid")
        target = (
            self._scratch_root
            / self._run_id
            / f"date={self._date}"
            / f"code={self._code}"
            / f"{self._fragment_kind}.parquet"
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise FileExistsError(f"derived fragment already exists: {target}")
        temporary = target.parent / f".fragment-{uuid4().hex[:12]}.tmp"
        self._target = target
        self._temporary = temporary
        self._stream_metadata = dict(metadata)
        self._writer = pq.ParquetWriter(
            temporary,
            self._arrow_schema,
            compression="snappy",
        )

    def consume(self, batch: pa.RecordBatch) -> None:
        self.consume_view(
            PairCandidateBatchView.create(
                batch,
                metadata=self._stream_metadata,
            )
        )

    def consume_view(self, view: PairCandidateBatchView) -> None:
        if self._writer is None:
            raise RuntimeError("gate calibration sink is not active")
        arrays: list[pa.Array] = []
        for field in self._arrow_schema:
            try:
                values = view.array(field.name)
                arrays.append(
                    _gate_projected_array(values, field.type)
                )
            except Exception as exc:
                raise TypeError(
                    "gate calibration projection failed for "
                    f"column={field.name!r}"
                ) from exc
        projected = pa.RecordBatch.from_arrays(
            arrays,
            schema=self._arrow_schema,
        )
        self._writer.write_batch(projected)
        self._hasher.update(
            view.pandas_row_hash_bytes(
                self._persisted_columns
            )
        )
        self._row_count += projected.num_rows

    def finish(self, *, stats: PairCandidateBuildStats) -> object:
        del stats
        if self._writer is None or self._temporary is None or self._target is None:
            raise RuntimeError("gate calibration sink is not active")
        descriptor = DerivedFragment(
            kind=self._fragment_kind,
            date=self._date,
            code=self._code,
            schema_version=self._fragment_schema_version,
            path=str(self._target),
            row_count=self._row_count,
            logical_fingerprint=self._hasher.hexdigest(),
            run_id=self._run_id,
            metadata={
                **{
                    key: self._stream_metadata[key]
                    for key in FORMAL_PRICE_IDENTITY_KEYS
                },
                **self._artifact_metadata,
                "date": self._date,
                "code": self._code,
                "return_labels_read": False,
                "source_pair_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
                "source_pair_fingerprint_version": (
                    PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
                ),
                "persisted_columns": list(
                    self._persisted_columns
                ),
                "candidate_stage": "fixed_structure_and_overlap_before_scoring",
                "matching_applied": False,
            },
        )
        self._writer.add_key_value_metadata(
            {
                b"sirui_derived_fragment": json.dumps(
                    descriptor.as_payload(),
                    ensure_ascii=False,
                    sort_keys=True,
                    default=str,
                ).encode("utf-8")
            }
        )
        self._writer.close()
        self._writer = None
        os.replace(self._temporary, self._target)
        self._temporary = None
        self.result = descriptor
        return descriptor

    def abort(self, exc: BaseException) -> None:
        del exc
        if self._writer is not None:
            self._writer.close()
            self._writer = None
        if self._temporary is not None:
            self._temporary.unlink(missing_ok=True)
            self._temporary = None
        self._stream_metadata.clear()
        self.result = None

    def retained_bytes(self) -> int:
        return 0


class Open5mKernelCalibrationSink(GateCalibrationCandidateSink):
    """Persist every eligible edge needed by the full-period scale estimator."""

    _pair_sink_kind = "calibration"
    _fragment_kind = OPEN5M_KERNEL_CALIBRATION_KIND
    _fragment_schema_version = (
        OPEN5M_KERNEL_CALIBRATION_SUFFICIENT_SCHEMA_VERSION
    )
    _persisted_columns = OPEN5M_KERNEL_CALIBRATION_COLUMNS
    _arrow_schema = OPEN5M_KERNEL_CALIBRATION_ARROW_SCHEMA


def _gate_projected_array(
    values: object,
    target_type: pa.DataType,
) -> pa.Array:
    """Normalize both Array and ChunkedArray inputs for RecordBatch writes."""

    if isinstance(values, pa.ChunkedArray):
        values = values.combine_chunks()
    if isinstance(values, pa.Array):
        return (
            values
            if values.type == target_type
            else values.cast(target_type, safe=True)
        )
    projected = pa.array(values, type=target_type)
    if isinstance(projected, pa.ChunkedArray):
        projected = projected.combine_chunks()
    if not isinstance(projected, pa.Array):
        raise TypeError(
            "gate calibration projection did not produce an Arrow Array"
        )
    return projected


def write_hist_observation_fragments(
    scratch_root: str | Path,
    *,
    run_id: str,
    date: str,
    code: str,
    primitives: HistoricalObservationPrimitives,
    artifact_metadata: Mapping[str, object] | None = None,
) -> tuple[DerivedFragment, ...]:
    """Persist compact observation rows from the shared stock-day replay."""

    if not isinstance(primitives, HistoricalObservationPrimitives):
        raise TypeError("primitives must be HistoricalObservationPrimitives")
    frames = primitives.frames()
    fragments: list[DerivedFragment] = []
    for frame_kind, frame in frames.items():
        fragment_kind = HIST_OBSERVATION_FRAME_TO_KIND[frame_kind]
        fragments.append(
            write_derived_fragment(
                scratch_root,
                run_id=run_id,
                kind=fragment_kind,
                date=date,
                code=code,
                table=pa.Table.from_pandas(frame, preserve_index=False),
                schema_version=HIST_OBSERVATION_PRIMITIVE_SCHEMA_VERSION,
                logical_fingerprint=_primitive_fingerprint(frame),
                metadata={
                    **dict(artifact_metadata or {}),
                    "observation_kind": frame_kind,
                    "return_labels_read": False,
                },
            )
        )
    return tuple(fragments)


def write_derived_fragment(
    scratch_root: str | Path,
    *,
    run_id: str,
    kind: str,
    date: str,
    code: str,
    table: pa.Table,
    schema_version: str,
    logical_fingerprint: str,
    metadata: Mapping[str, object] | None = None,
) -> DerivedFragment:
    root = validate_derived_scratch_root(scratch_root)
    token = str(run_id)
    if not _RUN_ID.fullmatch(token):
        raise ValueError("derived fragment run_id is invalid")
    if kind not in DERIVED_FRAGMENT_KINDS:
        raise ValueError(f"unsupported derived fragment kind: {kind!r}")
    normalised_code = str(code).zfill(6)
    _validate_fragment_schema(kind, table.schema)
    suffix = ".arrow" if kind in RAW_BANK_AUDIT_SCHEMAS else ".parquet"
    target = (
        root
        / token
        / f"date={pd.Timestamp(date).date().isoformat()}"
        / f"code={normalised_code}"
        / f"{kind}{suffix}"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"derived fragment already exists: {target}")
    descriptor = DerivedFragment(
        kind=kind,
        date=pd.Timestamp(date).date().isoformat(),
        code=normalised_code,
        schema_version=str(schema_version),
        path=str(target),
        row_count=table.num_rows,
        logical_fingerprint=str(logical_fingerprint),
        run_id=token,
        metadata=dict(metadata or {}),
    )
    schema_metadata = dict(table.schema.metadata or {})
    schema_metadata[b"sirui_derived_fragment"] = json.dumps(
        descriptor.as_payload(),
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    ).encode("utf-8")
    temporary = target.parent / f".fragment-{uuid4().hex[:12]}.tmp"
    try:
        persisted = table.replace_schema_metadata(schema_metadata)
        if suffix == ".arrow":
            persisted = _audit_string_dictionaries(persisted).unify_dictionaries()
            # 日桶才做 Parquet 编码；中间文件保留完整 Arrow 列和空值位图。
            options = ipc.IpcWriteOptions(compression=pa.Codec("zstd", compression_level=1), use_threads=False)
            with pa.OSFile(str(temporary), "wb") as stream:
                with ipc.new_file(stream, persisted.schema, options=options) as writer:
                    writer.write_table(persisted, max_chunksize=65536)
        else:
            pq.write_table(persisted, temporary, compression="snappy")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return descriptor


def _audit_string_dictionaries(table):
    for position, field in enumerate(table.schema):
        if pa.types.is_string(field.type) or pa.types.is_large_string(field.type):
            encoded = table.column(position).dictionary_encode()
            table = table.set_column(position, pa.field(field.name, encoded.type,
                nullable=field.nullable, metadata=field.metadata), encoded)
    return table


def read_derived_fragment(path: str | Path, *, dictionary_strings=False) -> pa.Table:
    """Read complete owned IPC fragments and compatible Parquet fragments."""
    source = Path(path)
    if source.suffix == ".arrow":
        with pa.OSFile(str(source), "rb") as stream:
            table = ipc.open_file(stream, options=ipc.IpcReadOptions(use_threads=False)).read_all()
    elif source.suffix == ".parquet":
        table = pq.ParquetFile(source).read(use_threads=False)
    else:
        raise ValueError(f"unsupported derived fragment format: {source.suffix!r}")
    if dictionary_strings:
        return _audit_string_dictionaries(table)
    fields = [pa.field(field.name, field.type.value_type if pa.types.is_dictionary(field.type) else field.type,
                       nullable=field.nullable, metadata=field.metadata) for field in table.schema]
    return table.cast(pa.schema(fields, metadata=table.schema.metadata))


def remove_owned_fragment(
    fragment: DerivedFragment,
    *,
    scratch_root: str | Path,
) -> None:
    root = validate_derived_scratch_root(scratch_root)
    path = Path(fragment.path).expanduser().resolve()
    owned_root = (root / fragment.run_id).resolve()
    try:
        path.relative_to(owned_root)
    except ValueError as exc:
        raise ValueError("fragment path is outside its owned run root") from exc
    path.unlink(missing_ok=True)
    current = path.parent
    while current != owned_root.parent:
        try:
            current.rmdir()
        except OSError:
            break
        if current == owned_root:
            break
        current = current.parent


def _validate_fragment_schema(kind: str, schema: pa.Schema) -> None:
    expected = {
        CALIBRATION_KIND: tuple(REAL_COLUMNS),
        GATE_CALIBRATION_KIND: tuple(
            FIXED_POLICY_KERNEL_PERSISTED_COLUMNS
        ),
        OPEN5M_KERNEL_CALIBRATION_KIND: tuple(
            OPEN5M_KERNEL_CALIBRATION_COLUMNS
        ),
        **{
            fragment_kind: tuple(
                HIST_OBSERVATION_PRIMITIVE_COLUMNS[frame_kind]
            )
            for fragment_kind, frame_kind in HIST_OBSERVATION_KIND_TO_FRAME.items()
        },
        **{kind: tuple(schema.names) for kind, schema in RAW_BANK_AUDIT_SCHEMAS.items()},
        ORDER_AUDIT_SUMMARY_KIND: tuple(ORDER_AUDIT_SUMMARY_SCHEMA.names),
    }[kind]
    observed = tuple(schema.names)
    if observed != expected:
        raise ValueError(
            f"derived fragment {kind} schema mismatch; "
            f"expected={expected} observed={observed}"
        )
    forbidden = sorted(_RAW_L2_COLUMNS.intersection(observed))
    # Some derived schemas intentionally retain a semantic identity named
    # order_id.  Reject the raw-table signature, not that isolated identity.
    raw_signature = {"seq", "ts", "bid_id", "ask_id", "ord_type"}
    if raw_signature.intersection(observed):
        raise ValueError(
            f"derived fragment contains raw L2 columns: {forbidden}"
        )


def _primitive_fingerprint(frame: pd.DataFrame) -> str:
    digest = hashlib.sha256()
    digest.update(HIST_OBSERVATION_PRIMITIVE_SCHEMA_VERSION.encode("utf-8"))
    digest.update("\x1f".join(str(column) for column in frame.columns).encode("utf-8"))
    digest.update(
        pd.util.hash_pandas_object(frame, index=False).to_numpy(dtype="uint64").tobytes()
    )
    return digest.hexdigest()
