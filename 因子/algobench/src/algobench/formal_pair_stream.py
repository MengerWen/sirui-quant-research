"""Bounded accepted-pair stream and independent consumers.

Candidate enumeration remains implemented by :mod:`formal_pairing`; this
module owns orchestration and fan-out so persistence and exact reducers can
consume the same immutable accepted batches.
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, fields, replace
import hashlib
import math
from pathlib import Path
import re
import time
from types import MappingProxyType
from typing import Mapping, Protocol, Sequence

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from . import formal_pairing as pairing
from .formal_pair_native import submit_pair_task
from .formal_price_units import (
    PRICE_UNIT_SEMANTICS,
    QuoteTickMetadata,
    resolve_quote_tick_metadata,
)
from .formal_price_tick_telemetry import raw_distance_bin_names


PAIR_STREAM_TELEMETRY_PHASES = (
    "pair_stream_prepare",
    "pair_window_enumeration",
    "pair_overlap_lookup",
    "pair_arrow_encode",
    "pair_dispatch_total",
    "pair_dispatch_remainder",
    "pair_parquet_consume",
    "pair_summary_consume",
    "pair_calibration_derive",
    "pair_calibration_hash",
    "pair_calibration_reduce",
    "pair_score_derive",
    "pair_score_reduce",
    "pair_sink_finish",
    "pair_fingerprint",
)
PAIR_STREAM_TOP_LEVEL_PHASES = (
    "pair_stream_prepare",
    "pair_window_enumeration",
    "pair_overlap_lookup",
    "pair_arrow_encode",
    "pair_dispatch_total",
    "pair_sink_finish",
    "pair_fingerprint",
)


@dataclass(frozen=True)
class PairStreamTelemetry:
    enabled: bool
    phase_seconds: Mapping[str, float]
    sinks: Mapping[str, Mapping[str, int | float]]
    price_tick_telemetry: Mapping[str, object]

    def __post_init__(self) -> None:
        phases = {
            name: float(self.phase_seconds.get(name, 0.0))
            for name in PAIR_STREAM_TELEMETRY_PHASES
        }
        for name, value in phases.items():
            if not math.isfinite(value) or value < 0.0:
                raise ValueError(
                    f"pair stream telemetry phase {name} must be finite and non-negative"
                )
        sinks = {
            str(name): MappingProxyType(dict(values))
            for name, values in self.sinks.items()
        }
        object.__setattr__(self, "phase_seconds", MappingProxyType(phases))
        object.__setattr__(self, "sinks", MappingProxyType(sinks))
        object.__setattr__(
            self,
            "price_tick_telemetry",
            MappingProxyType(dict(self.price_tick_telemetry)),
        )

    def as_payload(self) -> dict[str, object]:
        return {
            "enabled": bool(self.enabled),
            "phase_seconds": dict(self.phase_seconds),
            "sinks": {
                name: dict(values) for name, values in self.sinks.items()
            },
            "price_tick_telemetry": dict(self.price_tick_telemetry),
        }


class PairCandidateSink(Protocol):
    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None: ...

    def consume(self, batch: pa.RecordBatch) -> None: ...

    def finish(self, *, stats: pairing.PairCandidateBuildStats) -> object: ...

    def abort(self, exc: BaseException) -> None: ...


@dataclass(frozen=True)
class PairCandidateStreamResult:
    stats: pairing.PairCandidateBuildStats
    sink_results: tuple[object, ...]
    telemetry: PairStreamTelemetry


@dataclass(frozen=True)
class PreparedPairCandidateInputs:
    """Compact replay output consumed directly by pair enumeration."""

    orders: pairing._OrderColumns
    cancels: pairing._CancelColumns
    child_csr: pairing._ChildEventCSR


@dataclass(frozen=True)
class ReplayedPairChildren:
    """Pair child axes produced by a qualified lifecycle replay."""

    order_id: np.ndarray
    submit_seq: np.ndarray
    submit_qty: np.ndarray
    quantity_total: int
    window_spec_hash: str
    cancels: pairing._CancelColumns
    child_csr: pairing._ChildEventCSR

    def bind(self, orders: pairing._OrderColumns) -> PreparedPairCandidateInputs | None:
        if (not np.array_equal(orders.order_id, self.order_id)
                or not np.array_equal(orders.submit_seq, self.submit_seq)
                or not np.array_equal(orders.submit_qty, self.submit_qty)):
            return None
        return PreparedPairCandidateInputs(orders, self.cancels, self.child_csr)


@dataclass(frozen=True)
class PairStreamSummary:
    stats: pairing.PairCandidateBuildStats
    replacement_order_ids: np.ndarray
    logical_fingerprint: str | None

    def __post_init__(self) -> None:
        identities = np.asarray(
            self.replacement_order_ids,
            dtype=np.int64,
        ).copy()
        if identities.size and not np.array_equal(
            identities,
            np.unique(identities),
        ):
            raise ValueError(
                "pair stream replacement_order_ids must be sorted and unique"
            )
        identities.flags.writeable = False
        object.__setattr__(self, "replacement_order_ids", identities)


@dataclass
class ReducedPairCandidateSource:
    """Small pair result that deliberately has no materialized row source."""

    summary: PairStreamSummary
    _pair_scoring_mode: str
    _pair_reduction_result: object | None = None
    _stream_telemetry: Mapping[str, object] | None = None
    schema_version: str = pairing.PAIR_CANDIDATE_SCHEMA_VERSION
    date: str = ""
    code: str = ""
    batch_size: int = 250_000

    @property
    def stats(self) -> pairing.PairCandidateBuildStats:
        return self.summary.stats

    @property
    def empty(self) -> bool:
        return self.stats.candidate_row_count == 0

    @property
    def logical_fingerprint(self) -> str | None:
        return self.summary.logical_fingerprint

    @property
    def stream_telemetry(self) -> Mapping[str, object]:
        return MappingProxyType(dict(self._stream_telemetry or {}))

    def replacement_order_ids(self) -> np.ndarray:
        return self.summary.replacement_order_ids.copy()

    def iter_record_batches(self, *args, **kwargs):
        del args, kwargs
        raise RuntimeError("non-materialized pair source has no record batches")

    def iter_frames(self, *args, **kwargs):
        del args, kwargs
        raise RuntimeError("non-materialized pair source has no record batches")

    def to_frame(self, *args, **kwargs):
        del args, kwargs
        raise RuntimeError("non-materialized pair source has no record batches")

    def close(self, *, remove_owned_staging: bool = True) -> None:
        del remove_owned_staging


class PairStreamSummarySink:
    """Retain exact stream evidence without writing candidate rows."""

    _pair_sink_kind = "summary"

    def __init__(
        self,
        *,
        compute_logical_fingerprint: bool = True,
        collect_replacement_order_ids: bool = True,
    ) -> None:
        self._metadata: dict[str, object] = {}
        self._replacement_order_ids = np.empty(0, dtype=np.int64)
        self._fingerprint_hasher: object | None = None
        self._compute_logical_fingerprint = bool(compute_logical_fingerprint)
        self._collect_replacement_order_ids = bool(
            collect_replacement_order_ids
        )
        self._begun = False
        self._telemetry_enabled = True
        self._fingerprint_seconds = 0.0
        self.result: PairStreamSummary | None = None

    def set_telemetry_enabled(self, enabled: bool) -> None:
        self._telemetry_enabled = bool(enabled)

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        if self._begun:
            raise RuntimeError("pair stream summary sink has already begun")
        required_fields = set()
        if self._compute_logical_fingerprint:
            required_fields.update(pairing.PAIR_CANDIDATE_ARROW_SCHEMA_V5.names)
        if self._collect_replacement_order_ids:
            required_fields.add("replacement_order_id")
        missing = sorted(
            required_fields - set(schema.names)
        )
        if missing:
            raise KeyError(f"pair stream is missing summary fields: {missing}")
        schema_version = str(metadata.get("schema_version", ""))
        if schema_version != pairing.PAIR_CANDIDATE_SCHEMA_VERSION:
            raise ValueError(
                f"pair stream summary requires "
                f"{pairing.PAIR_CANDIDATE_SCHEMA_VERSION} batches"
            )
        self._metadata = dict(metadata)
        self._fingerprint_hasher = (
            hashlib.sha256() if self._compute_logical_fingerprint else None
        )
        if self._fingerprint_hasher is not None:
            self._fingerprint_hasher.update(
                f"{pairing.PAIR_CANDIDATE_FINGERPRINT_VERSION_V5}\0".encode(
                    "utf-8"
                )
            )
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
            if key not in self._metadata:
                raise ValueError(
                    f"pair stream fingerprint metadata is missing {key!r}"
                )
            if self._fingerprint_hasher is not None:
                self._fingerprint_hasher.update(
                    f"{key}={self._metadata[key]}\0".encode("utf-8")
                )
        self._begun = True

    def consume(self, batch: pa.RecordBatch) -> None:
        self.consume_view(
            pairing.PairCandidateBatchView.create(
                batch,
                metadata=self._metadata,
            )
        )

    def consume_view(self, view: pairing.PairCandidateBatchView) -> None:
        if not self._begun:
            raise RuntimeError("pair stream summary sink is not active")
        if self._collect_replacement_order_ids:
            replacement = view.array("replacement_order_id")
            self._replacement_order_ids = pairing._merge_sorted_unique_int64(
                self._replacement_order_ids,
                replacement,
            )
        if self._fingerprint_hasher is not None:
            fingerprint_started = (
                time.perf_counter() if self._telemetry_enabled else None
            )
            self._fingerprint_hasher.update(
                view.pandas_row_hash_bytes(
                    pairing.PAIR_CANDIDATE_CANONICAL_COLUMNS
                )
            )
            if fingerprint_started is not None:
                self._fingerprint_seconds += (
                    time.perf_counter() - fingerprint_started
                )

    def finish(self, *, stats: pairing.PairCandidateBuildStats) -> object:
        if not self._begun:
            raise RuntimeError("pair stream summary sink is not active")
        self.result = PairStreamSummary(
            stats=replace(
                stats,
                fingerprint_seconds=self._fingerprint_seconds,
            ),
            replacement_order_ids=self._replacement_order_ids,
            logical_fingerprint=(
                f"{pairing.PAIR_CANDIDATE_FINGERPRINT_VERSION_V5}:"
                f"{self._fingerprint_hasher.hexdigest()}"
                if self._fingerprint_hasher is not None
                else None
            ),
        )
        self._replacement_order_ids = np.empty(0, dtype=np.int64)
        return self.result

    def abort(self, exc: BaseException) -> None:
        del exc
        self._metadata.clear()
        self._replacement_order_ids = np.empty(0, dtype=np.int64)
        self._fingerprint_hasher = None
        self._begun = False
        self._fingerprint_seconds = 0.0
        self.result = None

    def telemetry_phase_seconds(self) -> Mapping[str, float]:
        return {"pair_fingerprint": self._fingerprint_seconds}

    def retained_bytes(self) -> int:
        identities = (
            self.result.replacement_order_ids
            if self.result is not None
            else self._replacement_order_ids
        )
        return int(identities.nbytes)


def _sink_kind(sink: PairCandidateSink) -> str:
    explicit = getattr(sink, "_pair_sink_kind", None)
    if explicit:
        return str(explicit)
    name = type(sink).__name__.lstrip("_")
    for suffix in ("PairCandidateSink", "Sink"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower() or "unknown"


class _PairSinkDispatcher:
    def __init__(
        self,
        sinks: Sequence[PairCandidateSink],
        *,
        telemetry_enabled: bool,
    ) -> None:
        if not sinks:
            raise ValueError("at least one pair candidate sink is required")
        self._sinks = tuple(sinks)
        self._started: list[PairCandidateSink] = []
        self._telemetry_enabled = bool(telemetry_enabled)
        self._metadata: Mapping[str, object] = MappingProxyType({})
        self._observations = [
            {
                "kind": _sink_kind(sink),
                "consume_calls": 0,
                "consume_rows": 0,
                "consume_seconds": 0.0,
                "finish_seconds": 0.0,
            }
            for sink in self._sinks
        ]
        for sink in self._sinks:
            setter = getattr(sink, "set_telemetry_enabled", None)
            if callable(setter):
                setter(self._telemetry_enabled)

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        self._metadata = MappingProxyType(dict(metadata))
        for sink in self._sinks:
            self._started.append(sink)
            sink.begin(
                schema=schema,
                metadata=MappingProxyType(dict(metadata)),
            )

    @property
    def accepts_array_views(self) -> bool:
        return all(
            callable(getattr(sink, "consume_view", None))
            for sink in self._sinks
        )

    def consume(self, batch: pa.RecordBatch) -> float:
        # Arrow arrays are immutable.  A distinct RecordBatch view also keeps
        # sink-local Python object mutation from affecting the next consumer.
        return self.consume_view(
            pairing.PairCandidateBatchView.create(
                batch,
                metadata=self._metadata,
            )
        )

    def consume_view(self, view: pairing.PairCandidateBatchView) -> float:
        dispatch_started = (
            time.perf_counter() if self._telemetry_enabled else None
        )
        for index, sink in enumerate(self._started):
            sink_started = (
                time.perf_counter() if self._telemetry_enabled else None
            )
            consume_view = getattr(sink, "consume_view", None)
            if callable(consume_view):
                consume_view(view)
            else:
                if view.batch is None:
                    raise RuntimeError(
                        "pair sink requires Arrow but received an array view"
                    )
                sink.consume(view.batch.slice(0, view.batch.num_rows))
            if sink_started is not None:
                observation = self._observations[index]
                observation["consume_calls"] = int(
                    observation["consume_calls"]
                ) + 1
                observation["consume_rows"] = int(
                    observation["consume_rows"]
                ) + int(view.num_rows)
                observation["consume_seconds"] = float(
                    observation["consume_seconds"]
                ) + (time.perf_counter() - sink_started)
        return (
            0.0
            if dispatch_started is None
            else time.perf_counter() - dispatch_started
        )

    def finish(
        self, *, stats: pairing.PairCandidateBuildStats
    ) -> tuple[tuple[object, ...], float]:
        results: list[object | None] = [None] * len(self._started)
        # Complete purely in-memory reducers before any sink that publishes a
        # visible artifact.  Therefore a reducer finish failure cannot expose
        # a partial multi-sink result.
        order = sorted(
            range(len(self._started)),
            key=lambda index: bool(
                getattr(self._started[index], "_publishes_on_finish", False)
            ),
        )
        finish_started = (
            time.perf_counter() if self._telemetry_enabled else None
        )
        for index in order:
            sink_started = (
                time.perf_counter() if self._telemetry_enabled else None
            )
            results[index] = self._started[index].finish(stats=stats)
            if sink_started is not None:
                self._observations[index]["finish_seconds"] = (
                    time.perf_counter() - sink_started
                )
        return (
            tuple(results),
            0.0
            if finish_started is None
            else time.perf_counter() - finish_started,
        )

    def telemetry(self) -> Mapping[str, Mapping[str, int | float]]:
        if not self._telemetry_enabled:
            return MappingProxyType({})
        aggregated: dict[str, dict[str, int | float]] = {}
        for sink, observation in zip(self._started, self._observations):
            kind = str(observation["kind"])
            target = aggregated.setdefault(
                kind,
                {
                    "instance_count": 0,
                    "consume_calls": 0,
                    "consume_rows": 0,
                    "consume_seconds": 0.0,
                    "finish_seconds": 0.0,
                    "retained_bytes": 0,
                },
            )
            target["instance_count"] = int(target["instance_count"]) + 1
            for name in ("consume_calls", "consume_rows"):
                target[name] = int(target[name]) + int(observation[name])
            for name in ("consume_seconds", "finish_seconds"):
                target[name] = float(target[name]) + float(observation[name])
            retained = getattr(sink, "retained_bytes", None)
            target["retained_bytes"] = int(target["retained_bytes"]) + (
                max(0, int(retained())) if callable(retained) else 0
            )
            phases = getattr(sink, "telemetry_phase_seconds", None)
            if callable(phases):
                for name, value in phases().items():
                    target[str(name)] = float(target.get(str(name), 0.0)) + float(
                        value
                    )
        return MappingProxyType(
            {name: MappingProxyType(values) for name, values in aggregated.items()}
        )

    def abort(self, exc: BaseException) -> None:
        for sink in reversed(self._started):
            try:
                sink.abort(exc)
            except BaseException:
                # Preserve the producer/sink failure that triggered rollback.
                pass


class ParquetPairCandidateSink:
    """Production sink that writes the active gated pair artifact."""

    _publishes_on_finish = True
    _pair_sink_kind = "parquet"

    def __init__(
        self,
        *,
        target: Path | pairing.PairCandidateBuildTarget,
        batch_config: pairing.PairCandidateBatchConfig,
    ) -> None:
        self._build_target = (
            target
            if isinstance(target, pairing.PairCandidateBuildTarget)
            else pairing.PairCandidateBuildTarget(
                path=Path(target), is_uncommitted_unique_component=False
            )
        )
        self._batch_config = batch_config
        self._temporary: Path | None = None
        self._writer: pq.ParquetWriter | None = None
        self._metadata: dict[str, object] = {}
        self._replacement_order_ids = np.empty(0, dtype=np.int64)
        self._writer_open_seconds = 0.0
        self._parquet_write_seconds = 0.0
        self._published = False

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        if self._writer is not None:
            raise RuntimeError("pair parquet sink has already begun")
        target = self._build_target.path
        target.parent.mkdir(parents=True, exist_ok=True)
        self._temporary = (
            target
            if self._build_target.is_uncommitted_unique_component
            else pairing._unique_staging_path(target)
        )
        missing = sorted(
            set(pairing.PAIR_CANDIDATE_V4_REQUIRED_METADATA_KEYS)
            - set(metadata)
        )
        if missing:
            raise KeyError(
                f"{pairing.PAIR_CANDIDATE_SCHEMA_VERSION} stream metadata "
                f"is missing: {missing}"
            )
        self._metadata = dict(metadata)
        writer_schema = schema.with_metadata(
            pairing._pair_metadata_bytes(self._metadata)
        )
        started = time.perf_counter()
        self._writer = pq.ParquetWriter(
            self._temporary, writer_schema, compression="zstd"
        )
        self._writer_open_seconds = time.perf_counter() - started

    def consume(self, batch: pa.RecordBatch) -> None:
        if self._writer is None:
            raise RuntimeError("pair parquet sink is not active")
        started = time.perf_counter()
        self._writer.write_batch(
            batch,
            row_group_size=self._batch_config.parquet_row_group_rows,
        )
        self._parquet_write_seconds += time.perf_counter() - started
        replacement = batch.column(
            batch.schema.get_field_index("replacement_order_id")
        ).to_numpy(zero_copy_only=False)
        self._replacement_order_ids = pairing._merge_sorted_unique_int64(
            self._replacement_order_ids,
            replacement,
        )

    def finish(self, *, stats: pairing.PairCandidateBuildStats) -> object:
        if self._writer is None or self._temporary is None:
            raise RuntimeError("pair parquet sink is not active")
        with_writer = replace(
            stats,
            parquet_write_seconds=self._parquet_write_seconds,
            writer_open_seconds=self._writer_open_seconds,
        )
        close_started = time.perf_counter()
        self._writer.add_key_value_metadata(
            pairing._pair_metadata_bytes(
                {
                    **self._metadata,
                    **{
                        field.name: getattr(with_writer, field.name)
                        for field in fields(pairing.PairCandidateBuildStats)
                    },
                }
            )
        )
        self._writer.close()
        self._writer = None
        close_seconds = time.perf_counter() - close_started
        target = self._build_target.path
        if self._build_target.is_uncommitted_unique_component:
            finalize_seconds = 0.0
        else:
            finalize_started = time.perf_counter()
            self._temporary.replace(target)
            finalize_seconds = time.perf_counter() - finalize_started
        self._published = True
        final_stats = replace(
            with_writer,
            writer_close_seconds=close_seconds,
            internal_finalize_seconds=finalize_seconds,
        )
        generation_root = (
            target.parent
            if self._build_target.is_uncommitted_unique_component
            and target.parent.parent.name == "generations"
            else None
        )
        return pairing.PairCandidateStore(
            path=target,
            stats=final_stats,
            schema_version=pairing.PAIR_CANDIDATE_SCHEMA_VERSION,
            date=str(self._metadata["date"]),
            code=str(self._metadata["code"]),
            batch_size=self._batch_config.max_pairs_per_batch,
            _replacement_order_ids=self._replacement_order_ids.copy(),
            _owns_path=True,
            _artifact_root=(
                generation_root.parent.parent
                if generation_root is not None
                else None
            ),
            _generation_id=(
                generation_root.name if generation_root is not None else None
            ),
            _metadata=MappingProxyType(dict(self._metadata)),
        )

    def abort(self, exc: BaseException) -> None:
        del exc
        if self._writer is not None:
            self._writer.close()
            self._writer = None
        if self._temporary is not None and not self._published:
            self._temporary.unlink(missing_ok=True)
        self._replacement_order_ids = np.empty(0, dtype=np.int64)

    def retained_bytes(self) -> int:
        return int(self._replacement_order_ids.nbytes)


def _new_price_tick_accumulator(
    metadata: Mapping[str, object],
) -> dict[str, object]:
    bins = {
        name: 0
        for name in ("0", "1", "2", "3", "4", "5", "6-10", "11+")
    }
    raw_bins = {
        name: 0
        for name in raw_distance_bin_names(
            int(metadata["raw_units_per_tick"])
        )
    }

    def lane(name: str) -> dict[str, object]:
        return {
            "schema_version": "formal_price_tick_telemetry_v1",
            "price_unit_semantics": metadata["price_unit_semantics"],
            "lane": name,
            "checked_rows": 0,
            "observable_rows": 0,
            "unobservable_rows": 0,
            "alignment_failure_count": 0,
            "raw_distance_sum": 0,
            "raw_distance_max": 0,
            "raw_price_distance_histogram": dict(raw_bins),
            "normalized_tick_distance_histogram": dict(bins),
            "marketability_underflow_count": 0,
            "scalar_vector_reconciliation_count": 0,
            "scalar_vector_mismatch_count": 0,
            "quote_metadata_hash": metadata["quote_metadata_hash"],
            "quote_rule_sha256": metadata["quote_rule_sha256"],
        }

    return {
        "schema_version": "formal_pair_price_tick_telemetry_v1",
        "price_unit_semantics": metadata["price_unit_semantics"],
        "quote_metadata_schema_version": metadata[
            "quote_metadata_schema_version"
        ],
        "quote_metadata_hash": metadata["quote_metadata_hash"],
        "quote_rule_sha256": metadata["quote_rule_sha256"],
        "raw_units_per_tick": int(metadata["raw_units_per_tick"]),
        "ordinary_lane_count": 0,
        "special_or_marketable_lane_count": 0,
        "unclassified_lane_count": 0,
        "ordinary": lane("ordinary_limit"),
        "special_or_marketable": lane("special_or_marketable"),
        "scalar_vector_reconciliation_count": 0,
        "scalar_vector_mismatch_count": 0,
    }


def _merge_price_tick_accumulator(
    target: dict[str, object],
    source: Mapping[str, object],
) -> None:
    identity_keys = (
        "schema_version",
        "price_unit_semantics",
        "quote_metadata_schema_version",
        "quote_metadata_hash",
        "quote_rule_sha256",
        "raw_units_per_tick",
    )
    if any(target.get(key) != source.get(key) for key in identity_keys):
        raise ValueError("price tick telemetry identity mismatch")
    for name in (
        "ordinary_lane_count",
        "special_or_marketable_lane_count",
        "unclassified_lane_count",
        "scalar_vector_reconciliation_count",
        "scalar_vector_mismatch_count",
    ):
        target[name] = int(target[name]) + int(source.get(name, 0))
    scalar_fields = (
        "checked_rows",
        "observable_rows",
        "unobservable_rows",
        "alignment_failure_count",
        "raw_distance_sum",
        "marketability_underflow_count",
        "scalar_vector_reconciliation_count",
        "scalar_vector_mismatch_count",
    )
    histogram_fields = (
        "raw_price_distance_histogram",
        "normalized_tick_distance_histogram",
    )
    for lane_name in ("ordinary", "special_or_marketable"):
        target_lane = target[lane_name]
        source_lane = source.get(lane_name)
        if not isinstance(target_lane, dict) or not isinstance(
            source_lane, Mapping
        ):
            raise ValueError("price tick lane telemetry is missing")
        for name in scalar_fields:
            target_lane[name] = int(target_lane[name]) + int(
                source_lane.get(name, 0)
            )
        target_lane["raw_distance_max"] = max(
            int(target_lane["raw_distance_max"]),
            int(source_lane.get("raw_distance_max", 0)),
        )
        for histogram_name in histogram_fields:
            target_histogram = target_lane[histogram_name]
            source_histogram = source_lane.get(histogram_name)
            if not isinstance(target_histogram, dict) or not isinstance(
                source_histogram, Mapping
            ):
                raise ValueError("price tick histogram is missing")
            for name in target_histogram:
                target_histogram[name] = int(target_histogram[name]) + int(
                    source_histogram.get(name, 0)
                )


def produce_pair_candidate_stream(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    sinks: Sequence[PairCandidateSink],
    source_events: pd.DataFrame | None = None,
    max_wall_seconds: float = 3.0,
    max_event_count: int | None = None,
    candidate_gate_config: pairing.CandidateGateConfig | None = None,
    batch_config: pairing.PairCandidateBatchConfig = pairing.PairCandidateBatchConfig(),
    date: str | None = None,
    code: str | None = None,
    quote_tick_metadata: QuoteTickMetadata | None = None,
    telemetry_enabled: bool = True,
    projected_columns: Sequence[str] | None = None,
    full_enumeration_audit: bool = True,
    candidate_batch_workers: int = 1,
    candidate_batch_queue_depth: int | None = None,
    cancel_shard_index: int = 0,
    cancel_shard_count: int = 1,
    cancel_shard_mode: str = "contiguous",
    prepared_inputs: PreparedPairCandidateInputs | None = None,
) -> PairCandidateStreamResult:
    """Enumerate accepted candidates once and fan out bounded Arrow batches."""

    started = time.perf_counter()
    wall_limit = pairing._positive(max_wall_seconds, "max_wall_seconds")
    event_limit = (
        None
        if max_event_count is None
        else pairing._positive_integer(max_event_count, "max_event_count")
    )
    gate_config = candidate_gate_config or pairing.CandidateGateConfig(
        pair_horizon_seconds=wall_limit,
        event_horizon=event_limit,
    )
    if not isinstance(gate_config, pairing.CandidateGateConfig):
        raise TypeError(
            "candidate_gate_config must be a CandidateGateConfig or None"
        )
    if (
        gate_config.pair_horizon_seconds != wall_limit
        or gate_config.event_horizon != event_limit
    ):
        raise ValueError(
            "candidate gate horizon does not match pair enumeration window"
        )
    if not isinstance(batch_config, pairing.PairCandidateBatchConfig):
        raise TypeError("batch_config must be PairCandidateBatchConfig")
    if (
        isinstance(candidate_batch_workers, bool)
        or int(candidate_batch_workers) != candidate_batch_workers
        or int(candidate_batch_workers) <= 0
    ):
        raise ValueError("candidate_batch_workers must be a positive integer")
    candidate_workers = int(candidate_batch_workers)
    candidate_queue_depth = (
        candidate_workers * 2
        if candidate_batch_queue_depth is None
        else int(candidate_batch_queue_depth)
    )
    if candidate_queue_depth < candidate_workers:
        raise ValueError(
            "candidate_batch_queue_depth must be at least candidate_batch_workers"
        )
    if prepared_inputs is None:
        orders = pairing._prepare_order_columns(lifecycle)
        cancels = pairing._flatten_cancel_columns(orders)
        csr = pairing._build_child_event_csr(orders)
    else:
        if not isinstance(prepared_inputs, PreparedPairCandidateInputs):
            raise TypeError(
                "prepared_inputs must be PreparedPairCandidateInputs or None"
            )
        orders = prepared_inputs.orders
        cancels = prepared_inputs.cancels
        csr = prepared_inputs.child_csr
    artifact_date = orders.date or (
        pd.Timestamp(date).date().isoformat() if date is not None else ""
    )
    artifact_code = orders.code or (str(code).zfill(6) if code is not None else "")
    if (
        date is not None
        and orders.date
        and artifact_date != pd.Timestamp(date).date().isoformat()
    ):
        raise ValueError("pair candidate lifecycle date does not match requested date")
    if code is not None and orders.code and artifact_code != str(code).zfill(6):
        raise ValueError("pair candidate lifecycle code does not match requested code")
    quote_metadata = quote_tick_metadata or resolve_quote_tick_metadata(
        date=artifact_date,
        code=artifact_code,
    )
    if (
        quote_metadata.date != artifact_date
        or quote_metadata.code != artifact_code
    ):
        raise ValueError(
            "quote tick metadata identity does not match pair candidate stock-day"
        )
    spread_lookup = pairing._prepare_spread_lookup(event_prestate)
    segment_lookup = pairing._encode_segments(source_events)
    child_lookup = pairing._build_child_event_lookup(csr)
    cancel_segments = segment_lookup.lookup(cancels.cancel_seq)
    order_segments = segment_lookup.lookup(orders.submit_seq)
    cancel_spreads = spread_lookup.lookup(
        cancels.cancel_seq,
        orders.order_id[cancels.cancel_old_position],
    )
    tick_projection=pairing._prepare_pair_tick_projection(orders,cancel_spreads,quote_metadata)
    metadata = {
        "schema_version": pairing.PAIR_CANDIDATE_SCHEMA_VERSION,
        "date": artifact_date,
        "code": artifact_code,
        "pair_candidate_window_seconds": wall_limit,
        "pair_candidate_window_events": event_limit,
        "quantity_gate_fraction": gate_config.quantity_gate_fraction,
        "quantity_reference": "best_of_cancelled_or_residual",
        "limit_price_gate_ticks": gate_config.limit_price_gate_ticks,
        "ordinary_price_hard_gate": (
            gate_config.limit_price_gate_ticks is not None
        ),
        "price_distance_threshold": gate_config.limit_price_gate_ticks,
        "price_distance_threshold_unit": (
            "quote_ticks"
            if gate_config.limit_price_gate_ticks is not None
            else "not_applicable"
        ),
        "response_lookback_seconds": gate_config.response_lookback_seconds,
        "factor_window_id": str(
            lifecycle.attrs.get("factor_window_id", "")
        ),
        "factor_window_spec_hash": str(
            lifecycle.attrs.get("factor_window_spec_hash", "")
        ),
        "candidate_gate_config_hash": gate_config.config_hash,
        "candidate_policy_schema_version": (
            pairing.FIXED_CANDIDATE_POLICY_SCHEMA_VERSION
            if gate_config.quantity_gate_fraction
            == pairing.FIXED_CANDIDATE_POLICY.quantity_gate_fraction
            and gate_config.limit_price_gate_ticks is None
            else "diagnostic_candidate_gate_v2"
        ),
        "candidate_policy_hash": (
            pairing.FIXED_CANDIDATE_POLICY.policy_hash
            if gate_config.quantity_gate_fraction
            == pairing.FIXED_CANDIDATE_POLICY.quantity_gate_fraction
            and gate_config.limit_price_gate_ticks is None
            else gate_config.config_hash
        ),
        "price_semantics_version": (
            pairing.PRICE_SEMANTICS_VERSION
            if gate_config.limit_price_gate_ticks is None
            else "diagnostic_limit_tick_gate_v2"
        ),
        "price_unit_semantics": PRICE_UNIT_SEMANTICS,
        "quote_metadata_schema_version": quote_metadata.schema_version,
        "quote_metadata_hash": quote_metadata.metadata_hash,
        "quote_rule_sha256": quote_metadata.source_sha256,
        "raw_units_per_tick": quote_metadata.raw_units_per_tick,
        "pair_candidate_fingerprint_version": (
            pairing.PAIR_CANDIDATE_FINGERPRINT_VERSION_V5
        ),
        "pair_enumeration_audit_scope": (
            "full_window_v1"
            if full_enumeration_audit
            else "group_prefiltered_v1"
        ),
        "pair_candidate_batch_workers": candidate_workers,
        "pair_candidate_batch_queue_depth": candidate_queue_depth,
        "pair_cancel_shard_index": int(cancel_shard_index),
        "pair_cancel_shard_count": int(cancel_shard_count),
        "pair_cancel_shard_mode": str(cancel_shard_mode),
    }
    dispatcher = _PairSinkDispatcher(
        sinks,
        telemetry_enabled=telemetry_enabled,
    )
    stream_columns = (
        tuple(pairing.PAIR_CANDIDATE_ARROW_SCHEMA_V5.names)
        if projected_columns is None
        else tuple(dict.fromkeys(str(value) for value in projected_columns))
    )
    unknown_stream_columns = sorted(
        set(stream_columns)
        - set(pairing.PAIR_CANDIDATE_ARROW_SCHEMA_V5.names)
    )
    if unknown_stream_columns:
        raise ValueError(
            "pair stream projection contains unknown columns: "
            f"{unknown_stream_columns}"
        )
    if not stream_columns:
        raise ValueError("pair stream projection must not be empty")
    stream_schema = pa.schema(
        [
            pairing.PAIR_CANDIDATE_ARROW_SCHEMA_V5.field(column)
            for column in stream_columns
        ]
    )

    from .formal_pair_native import current_pair_native_execution
    native_settings = current_pair_native_execution()
    from .formal_sse_pair_dispatch import current_sse_stock_stream
    sse_stock_stream = current_sse_stock_stream()
    if sse_stock_stream is not None or native_settings.enabled and native_settings.fused_stock:
        from .formal_pair_native_stream import produce_native_pair_stream
        if cancel_shard_count != 1 or cancel_shard_index != 0:
            raise ValueError('native stock fusion owns cancel partitioning; external shards must be disabled')
        native_arguments = dict(child_lookup=child_lookup, order_segments=order_segments,
            cancel_segments=cancel_segments, cancel_spreads=cancel_spreads, tick_projection=tick_projection,
            config=gate_config, metadata=metadata, quote=quote_metadata, schema=stream_schema,
            dispatcher=dispatcher, started=started, telemetry_enabled=telemetry_enabled)
        if sse_stock_stream is not None:
            from .formal_pair_native import pair_native_execution
            from .formal_pair_native_bbo import frozen_bbo_math
            from .formal_pair_native_stock import frozen_score_math
            with pair_native_execution(sse_stock_stream), frozen_score_math(True), \
                    frozen_bbo_math(window_exp=True, action_amplitudes=True):
                return produce_native_pair_stream(orders,cancels,csr,**native_arguments)
        return produce_native_pair_stream(orders,cancels,csr,**native_arguments)

    prepare_native_score_codes = bool(native_settings.enabled and native_settings.production_algorithms
        and any(getattr(getattr(sink, 'plan', None), 'signatures', ()) for sink in dispatcher._sinks))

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
    qty_gate_rejected_count = 0
    quantity_unobservable_rejected_count = 0
    quantity_distance_rejected_count = 0
    ordinary_price_unobservable_rejected_count = 0
    limit_price_gate_rejected_count = 0
    special_price_unobservable_rejected_count = 0
    gate_accepted_count = 0
    gate_seconds = 0.0
    window_enumeration_seconds = 0.0
    overlap_lookup_seconds = 0.0
    arrow_encode_seconds = 0.0
    dispatch_seconds = 0.0
    enumeration_raw_pair_count = 0
    enumeration_basic_rejected_count = 0
    enumeration_segment_rejected_count = 0
    enumeration_missing_segment_rejected_count = 0
    enumeration_quantity_unobservable_rejected_count = 0
    enumeration_quantity_distance_rejected_count = 0
    enumeration_qty_gate_rejected_count = 0
    price_tick_telemetry = _new_price_tick_accumulator(metadata)

    def collect_enumeration_audit(audit: pairing._PairEnumerationAudit) -> None:
        nonlocal enumeration_raw_pair_count
        nonlocal enumeration_basic_rejected_count
        nonlocal enumeration_segment_rejected_count
        nonlocal enumeration_missing_segment_rejected_count
        nonlocal enumeration_quantity_unobservable_rejected_count
        nonlocal enumeration_quantity_distance_rejected_count
        nonlocal enumeration_qty_gate_rejected_count
        enumeration_raw_pair_count += audit.raw_pair_count
        enumeration_basic_rejected_count += audit.basic_rejected_count
        enumeration_segment_rejected_count += audit.segment_rejected_count
        enumeration_missing_segment_rejected_count += audit.missing_segment_rejected_count
        enumeration_quantity_unobservable_rejected_count += (
            audit.quantity_unobservable_rejected_count
        )
        enumeration_quantity_distance_rejected_count += (
            audit.quantity_distance_rejected_count
        )
        enumeration_qty_gate_rejected_count += audit.qty_gate_rejected_count

    output_anchor_by_key: dict[tuple[int, int], int] = {}

    def build_candidate_batch(
        cancel_positions: np.ndarray,
        replacement_positions: np.ndarray,
        wall_limit_ns: int,
    ) -> pairing._CandidateBatchResult:
        return pairing._candidate_record_batch(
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
            candidate_gate_config=gate_config,
            quote_tick_metadata=quote_metadata,
            indices_prefiltered=True,
            projected_columns=stream_columns,
            encode_arrow=not dispatcher.accepts_array_views,
            tick_projection=tick_projection,
            prepare_native_score_codes=prepare_native_score_codes,
        )

    def consume_candidate_batch(candidate: pairing._CandidateBatchResult) -> None:
        nonlocal basic_rejected_count
        nonlocal segment_rejected_count
        nonlocal missing_segment_rejected_count
        nonlocal qty_gate_rejected_count
        nonlocal quantity_unobservable_rejected_count
        nonlocal quantity_distance_rejected_count
        nonlocal ordinary_price_unobservable_rejected_count
        nonlocal limit_price_gate_rejected_count
        nonlocal special_price_unobservable_rejected_count
        nonlocal gate_accepted_count
        nonlocal overlap_checked_count
        nonlocal overlap_lookup_seconds
        nonlocal gate_seconds
        nonlocal arrow_encode_seconds
        nonlocal dispatch_seconds
        nonlocal candidate_row_count
        nonlocal batch_count
        nonlocal max_output_batch_rows
        nonlocal arrow_bytes
        nonlocal replace_first_live_count
        nonlocal replace_first_traded_count
        _merge_price_tick_accumulator(
            price_tick_telemetry,
            candidate.price_tick_telemetry,
        )
        basic_rejected_count += candidate.basic_rejected_count
        segment_rejected_count += candidate.segment_rejected_count
        missing_segment_rejected_count += candidate.missing_segment_rejected_count
        qty_gate_rejected_count += candidate.qty_gate_rejected_count
        quantity_unobservable_rejected_count += (
            candidate.quantity_unobservable_rejected_count
        )
        quantity_distance_rejected_count += (
            candidate.quantity_distance_rejected_count
        )
        ordinary_price_unobservable_rejected_count += (
            candidate.ordinary_price_unobservable_rejected_count
        )
        limit_price_gate_rejected_count += candidate.limit_price_gate_rejected_count
        special_price_unobservable_rejected_count += (
            candidate.special_price_unobservable_rejected_count
        )
        gate_accepted_count += candidate.gate_accepted_count
        overlap_checked_count += candidate.overlap_checked_count
        overlap_lookup_seconds += candidate.overlap_lookup_seconds
        gate_seconds += candidate.gate_seconds
        arrow_encode_seconds += candidate.arrow_encode_seconds
        row_count = len(candidate.accepted_cancel_positions)
        if row_count == 0:
            return
        for cancel_position in np.unique(candidate.accepted_cancel_positions):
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
        if candidate.view_arrays is not None:
            view = pairing.PairCandidateBatchView.from_arrays(
                candidate.view_arrays,
                metadata=metadata,
                _native_score_codes=candidate.native_score_codes,
            )
            dispatch_seconds += dispatcher.consume_view(view)
            batch_bytes = int(
                sum(values.nbytes for values in candidate.view_arrays.values())
            )
        else:
            batch = candidate.batch
            dispatch_seconds += dispatcher.consume(batch)
            batch_bytes = int(batch.nbytes)
        candidate_row_count += row_count
        batch_count += 1
        max_output_batch_rows = max(max_output_batch_rows, row_count)
        arrow_bytes += batch_bytes
        replace_first_live_count += candidate.replace_first_live_count
        replace_first_traded_count += candidate.replace_first_traded_count

    try:
        dispatcher.begin(
            schema=stream_schema,
            metadata=metadata,
        )
        prepare_seconds = time.perf_counter() - started
        if not segment_lookup.suspended:
            wall_limit_ns = int(math.floor(wall_limit * 1_000_000_000.0))
            windows = iter(
                pairing._iter_candidate_pair_windows(
                    orders,
                    cancels,
                    wall_limit_ns=wall_limit_ns,
                    event_limit=event_limit,
                    batch_config=batch_config,
                    cancel_segments=cancel_segments,
                    order_segments=order_segments,
                    quantity_gate_fraction=gate_config.quantity_gate_fraction,
                    audit_sink=collect_enumeration_audit,
                    full_enumeration_audit=full_enumeration_audit,
                    cancel_shard_index=cancel_shard_index,
                    cancel_shard_count=cancel_shard_count,
                    cancel_shard_mode=cancel_shard_mode,
                )
            )
            executor = (
                ThreadPoolExecutor(
                    max_workers=candidate_workers,
                    thread_name_prefix="pair-candidate",
                )
                if candidate_workers > 1
                else None
            )
            pending: deque[Future[pairing._CandidateBatchResult]] = deque()
            try:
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
                    max_raw_pair_count = max(
                        max_raw_pair_count,
                        len(cancel_positions),
                    )
                    if executor is None:
                        consume_candidate_batch(
                            build_candidate_batch(
                                cancel_positions,
                                replacement_positions,
                                wall_limit_ns,
                            )
                        )
                    else:
                        pending.append(
                            submit_pair_task(executor,
                                build_candidate_batch,
                                cancel_positions,
                                replacement_positions,
                                wall_limit_ns,
                            )
                        )
                        if len(pending) >= candidate_queue_depth:
                            consume_candidate_batch(pending.popleft().result())
                while pending:
                    consume_candidate_batch(pending.popleft().result())
            finally:
                if executor is not None:
                    executor.shutdown(wait=True, cancel_futures=True)
        basic_rejected_count += enumeration_basic_rejected_count
        segment_rejected_count += enumeration_segment_rejected_count
        missing_segment_rejected_count += enumeration_missing_segment_rejected_count
        quantity_unobservable_rejected_count += (
            enumeration_quantity_unobservable_rejected_count
        )
        quantity_distance_rejected_count += (
            enumeration_quantity_distance_rejected_count
        )
        qty_gate_rejected_count += enumeration_qty_gate_rejected_count
        stats = pairing.PairCandidateBuildStats(
            order_count=len(orders),
            valid_cancel_count=len(cancels),
            raw_pair_count=enumeration_raw_pair_count,
            basic_rejected_count=basic_rejected_count,
            overlap_checked_count=overlap_checked_count,
            accepted_pair_count=candidate_row_count,
            candidate_row_count=candidate_row_count,
            batch_count=batch_count,
            max_raw_pair_count=max_raw_pair_count,
            max_output_batch_rows=max_output_batch_rows,
            arrow_bytes=arrow_bytes,
            build_seconds=time.perf_counter() - started,
            prepare_seconds=prepare_seconds,
            window_enumeration_seconds=window_enumeration_seconds,
            overlap_lookup_seconds=overlap_lookup_seconds,
            arrow_encode_seconds=arrow_encode_seconds,
            parquet_write_seconds=0.0,
            writer_open_seconds=0.0,
            writer_close_seconds=0.0,
            internal_finalize_seconds=0.0,
            pair_gate_seconds=gate_seconds,
            replace_first_live_count=replace_first_live_count,
            replace_first_traded_count=replace_first_traded_count,
            segment_rejected_count=segment_rejected_count,
            missing_segment_rejected_count=missing_segment_rejected_count,
            pair_qty_gate_rejected_count=qty_gate_rejected_count,
            pair_limit_price_gate_rejected_count=(
                limit_price_gate_rejected_count
            ),
            pair_special_price_unobservable_rejected_count=(
                special_price_unobservable_rejected_count
            ),
            pair_gate_accepted_count=gate_accepted_count,
            pair_quantity_unobservable_rejected_count=(
                quantity_unobservable_rejected_count
            ),
            pair_quantity_distance_rejected_count=(
                quantity_distance_rejected_count
            ),
            pair_ordinary_price_unobservable_rejected_count=(
                ordinary_price_unobservable_rejected_count
            ),
            pair_ordinary_price_distance_rejected_count=(
                limit_price_gate_rejected_count
            ),
            dispatch_seconds=dispatch_seconds,
        )
        results, sink_finish_seconds = dispatcher.finish(stats=stats)
        sink_telemetry = dispatcher.telemetry()
        phase_seconds = {
            name: 0.0 for name in PAIR_STREAM_TELEMETRY_PHASES
        }
        if telemetry_enabled:
            phase_seconds.update(
                {
                    "pair_stream_prepare": prepare_seconds,
                    "pair_window_enumeration": window_enumeration_seconds,
                    "pair_overlap_lookup": overlap_lookup_seconds,
                    "pair_arrow_encode": arrow_encode_seconds,
                    "pair_dispatch_total": dispatch_seconds,
                    "pair_sink_finish": sink_finish_seconds,
                }
            )
            phase_seconds["pair_parquet_consume"] = float(
                sink_telemetry.get("parquet", {}).get("consume_seconds", 0.0)
            )
            summary_consume_seconds = float(
                sink_telemetry.get("summary", {}).get("consume_seconds", 0.0)
            )
            for name in (
                "pair_calibration_derive",
                "pair_calibration_hash",
                "pair_calibration_reduce",
            ):
                phase_seconds[name] = float(
                    sink_telemetry.get("calibration", {}).get(name, 0.0)
                )
            for name in ("pair_score_derive", "pair_score_reduce"):
                phase_seconds[name] = float(
                    sink_telemetry.get("score", {}).get(name, 0.0)
                )
            phase_seconds["pair_fingerprint"] = float(
                sink_telemetry.get("summary", {}).get(
                    "pair_fingerprint", 0.0
                )
            )
            phase_seconds["pair_summary_consume"] = max(
                0.0,
                summary_consume_seconds
                - phase_seconds["pair_fingerprint"],
            )
            dispatch_children = sum(
                phase_seconds[name]
                for name in (
                    "pair_parquet_consume",
                    "pair_summary_consume",
                    "pair_calibration_derive",
                    "pair_calibration_hash",
                    "pair_calibration_reduce",
                    "pair_score_derive",
                    "pair_score_reduce",
                    "pair_fingerprint",
                )
            )
            phase_seconds["pair_dispatch_remainder"] = max(
                0.0,
                dispatch_seconds - dispatch_children,
            )
        final_build_seconds = time.perf_counter() - started
        final_stats = replace(
            stats,
            build_seconds=final_build_seconds,
            sink_finish_seconds=sink_finish_seconds,
        )
        telemetry = PairStreamTelemetry(
            enabled=telemetry_enabled,
            phase_seconds=phase_seconds,
            sinks=sink_telemetry,
            price_tick_telemetry=price_tick_telemetry,
        )
        result_stats = next(
            (
                result.stats
                for result in results
                if isinstance(result, pairing.PairCandidateStore)
            ),
            final_stats,
        )
        result_stats = replace(
            result_stats,
            build_seconds=final_build_seconds,
            dispatch_seconds=dispatch_seconds,
            sink_finish_seconds=sink_finish_seconds,
            fingerprint_seconds=phase_seconds["pair_fingerprint"],
        )
        normalized_results: list[object] = []
        for result in results:
            if isinstance(result, pairing.PairCandidateStore):
                result.stats = result_stats
                result._stream_telemetry = telemetry.as_payload()
                normalized_results.append(result)
            elif isinstance(result, PairStreamSummary):
                normalized_results.append(replace(result, stats=result_stats))
            else:
                normalized_results.append(result)
        results = tuple(normalized_results)
        for sink, result in zip(sinks, results):
            if isinstance(sink, PairStreamSummarySink):
                assert isinstance(result, PairStreamSummary)
                sink.result = result
        return PairCandidateStreamResult(
            stats=result_stats,
            sink_results=results,
            telemetry=telemetry,
        )
    except BaseException as exc:
        dispatcher.abort(exc)
        raise
