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
import pyarrow as pa
import pyarrow.parquet as pq

from .formal_calibration_sufficient import (
    CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
    REAL_COLUMNS,
    CalibrationSufficientResult,
)
from .formal_placebo import (
    ANCHOR_COLUMNS,
    ORDER_COLUMNS,
    PLACEBO_SUFFICIENT_SCHEMA_VERSION,
    PlaceboSufficientArtifact,
)
from .historical_baselines import (
    HIST_OBSERVATION_PRIMITIVE_COLUMNS,
    HIST_OBSERVATION_PRIMITIVE_SCHEMA_VERSION,
    HistoricalObservationPrimitives,
)


DERIVED_FRAGMENT_SCHEMA_VERSION = "formal_derived_fragment_v1"
CALIBRATION_KIND = "calibration_sufficient"
PLACEBO_ANCHORS_KIND = "placebo_anchors"
PLACEBO_ORDERS_KIND = "placebo_orders"
HIST_ACTIVITY_KIND = "hist_activity_observations"
HIST_CANCEL_KIND = "hist_cancel_observations"
HIST_LIFETIME_KIND = "hist_lifetime_observations"
HIST_RESPONSE_KIND = "hist_response_observations"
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
DERIVED_FRAGMENT_KINDS = (
    CALIBRATION_KIND,
    PLACEBO_ANCHORS_KIND,
    PLACEBO_ORDERS_KIND,
    *HIST_OBSERVATION_FRAGMENT_KINDS,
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
            **dict(artifact_metadata or {}),
            "candidate_hash": result.candidate_hash,
            "training_rows_before_qty": result.training_rows_before_qty,
            "training_rows_after_qty": result.training_rows_after_qty,
            "dropped_nontraining_rows": result.dropped_nontraining_rows,
        },
    )


def write_placebo_fragments(
    scratch_root: str | Path,
    *,
    run_id: str,
    date: str,
    code: str,
    artifact: PlaceboSufficientArtifact,
    artifact_metadata: Mapping[str, object] | None = None,
) -> tuple[DerivedFragment, DerivedFragment]:
    metadata = {
        **dict(artifact_metadata or {}),
        "fingerprint": artifact.fingerprint,
        "return_labels_read": False,
    }
    return (
        write_derived_fragment(
            scratch_root,
            run_id=run_id,
            kind=PLACEBO_ANCHORS_KIND,
            date=date,
            code=code,
            table=pa.Table.from_pandas(
                artifact.anchors, preserve_index=False
            ),
            schema_version=PLACEBO_SUFFICIENT_SCHEMA_VERSION,
            logical_fingerprint=artifact.fingerprint,
            metadata=metadata,
        ),
        write_derived_fragment(
            scratch_root,
            run_id=run_id,
            kind=PLACEBO_ORDERS_KIND,
            date=date,
            code=code,
            table=pa.Table.from_pandas(artifact.orders, preserve_index=False),
            schema_version=PLACEBO_SUFFICIENT_SCHEMA_VERSION,
            logical_fingerprint=artifact.fingerprint,
            metadata=metadata,
        ),
    )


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
    target = (
        root
        / token
        / f"date={pd.Timestamp(date).date().isoformat()}"
        / f"code={normalised_code}"
        / f"{kind}.parquet"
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
        pq.write_table(
            table.replace_schema_metadata(schema_metadata),
            temporary,
            compression="snappy",
        )
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return descriptor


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
        PLACEBO_ANCHORS_KIND: tuple(ANCHOR_COLUMNS),
        PLACEBO_ORDERS_KIND: tuple(ORDER_COLUMNS),
        **{
            fragment_kind: tuple(
                HIST_OBSERVATION_PRIMITIVE_COLUMNS[frame_kind]
            )
            for fragment_kind, frame_kind in HIST_OBSERVATION_KIND_TO_FRAME.items()
        },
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
