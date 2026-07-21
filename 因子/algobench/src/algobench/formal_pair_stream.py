"""Bounded accepted-pair stream and independent consumers.

Candidate enumeration remains implemented by :mod:`formal_pairing`; this
module owns orchestration and fan-out so persistence and exact reducers can
consume the same immutable accepted batches.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
import hashlib
import math
from pathlib import Path
import time
from types import MappingProxyType
from typing import Mapping, Protocol, Sequence

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from . import formal_pairing as pairing


class PairCandidateSink(Protocol):
    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None: ...

    def consume(self, batch: pa.RecordBatch) -> None: ...

    def finish(
        self,
        *,
        stats: pairing.PairCandidateBuildStats,
        summary: PairCandidateStreamSummary,
    ) -> object: ...

    def abort(self, exc: BaseException) -> None: ...


@dataclass(frozen=True)
class PairCandidateStreamSummary:
    stats: pairing.PairCandidateBuildStats
    replacement_order_ids: np.ndarray
    logical_fingerprint: str

    def __post_init__(self) -> None:
        replacement_order_ids = np.asarray(
            self.replacement_order_ids,
            dtype=np.int64,
        ).copy()
        replacement_order_ids.setflags(write=False)
        object.__setattr__(self, "replacement_order_ids", replacement_order_ids)

    def retained_bytes(self) -> int:
        return int(
            self.replacement_order_ids.nbytes
            + len(self.logical_fingerprint.encode("utf-8"))
        )


@dataclass(frozen=True)
class PairCandidateStreamOutcome:
    summary: PairCandidateStreamSummary
    sink_results: tuple[object, ...]
    store: pairing.PairCandidateStore | None

    @property
    def stats(self) -> pairing.PairCandidateBuildStats:
        return self.summary.stats


# Kept as a source-compatible import during the stream rollout.  New code
# should use the outcome name because a persisted store is deliberately
# optional.
PairCandidateStreamResult = PairCandidateStreamOutcome


class _PairSinkDispatcher:
    def __init__(self, sinks: Sequence[PairCandidateSink]) -> None:
        self._sinks = tuple(sinks)
        self._started: list[PairCandidateSink] = []

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        for sink in self._sinks:
            self._started.append(sink)
            sink.begin(
                schema=schema,
                metadata=MappingProxyType(dict(metadata)),
            )

    def consume(self, batch: pa.RecordBatch) -> None:
        # Arrow arrays are immutable.  A distinct RecordBatch view also keeps
        # sink-local Python object mutation from affecting the next consumer.
        for sink in self._started:
            sink.consume(batch.slice(0, batch.num_rows))

    def finish(self, *, summary: PairCandidateStreamSummary) -> tuple[object, ...]:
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
        for index in order:
            results[index] = self._started[index].finish(
                stats=summary.stats,
                summary=summary,
            )
        return tuple(results)

    def abort(self, exc: BaseException) -> None:
        for sink in reversed(self._started):
            try:
                sink.abort(exc)
            except BaseException:
                # Preserve the producer/sink failure that triggered rollback.
                pass


class ParquetPairCandidateSink:
    """Production sink that writes the existing pair_candidates_v2 artifact."""

    _publishes_on_finish = True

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
        self._metadata = {
            "schema_version": str(metadata["schema_version"]),
            "date": str(metadata["date"]),
            "code": str(metadata["code"]),
        }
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
    def finish(
        self,
        *,
        stats: pairing.PairCandidateBuildStats,
        summary: PairCandidateStreamSummary,
    ) -> object:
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
        receipt = pairing._close_pair_candidate_component(
            target,
            stats=final_stats,
            date=str(self._metadata["date"]),
            code=str(self._metadata["code"]),
            logical_fingerprint=summary.logical_fingerprint,
            telemetry=self._build_target.artifact_commit_telemetry,
        )
        return pairing.PairCandidateStore(
            path=target,
            stats=final_stats,
            schema_version=pairing.PAIR_CANDIDATE_SCHEMA_VERSION,
            date=str(self._metadata["date"]),
            code=str(self._metadata["code"]),
            batch_size=self._batch_config.max_pairs_per_batch,
            _replacement_order_ids=summary.replacement_order_ids,
            _owns_path=True,
            _artifact_root=(
                generation_root.parent.parent
                if generation_root is not None
                else None
            ),
            _generation_id=(
                generation_root.name if generation_root is not None else None
            ),
            _logical_fingerprint=summary.logical_fingerprint,
            _closed_component=receipt,
        )

    def abort(self, exc: BaseException) -> None:
        del exc
        if self._writer is not None:
            self._writer.close()
            self._writer = None
        if self._temporary is not None and not self._published:
            self._temporary.unlink(missing_ok=True)

    def retained_bytes(self) -> int:
        # Accepted Arrow batches are never retained by this sink.  Parquet's
        # native writer buffers are intentionally outside the Python ownership
        # contract reported here.
        return sum(
            len(str(key).encode("utf-8")) + len(str(value).encode("utf-8"))
            for key, value in self._metadata.items()
        )


def produce_pair_candidate_stream(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    sinks: Sequence[PairCandidateSink],
    source_events: pd.DataFrame | None = None,
    max_wall_seconds: float = 300.0,
    max_event_count: int = 100_000,
    batch_config: pairing.PairCandidateBatchConfig = pairing.PairCandidateBatchConfig(),
    date: str | None = None,
    code: str | None = None,
) -> PairCandidateStreamOutcome:
    """Enumerate accepted candidates once and fan out bounded Arrow batches."""

    started = time.perf_counter()
    wall_limit = pairing._positive(max_wall_seconds, "max_wall_seconds")
    event_limit = pairing._positive_integer(max_event_count, "max_event_count")
    if not isinstance(batch_config, pairing.PairCandidateBatchConfig):
        raise TypeError("batch_config must be PairCandidateBatchConfig")
    orders = pairing._prepare_order_columns(lifecycle)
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
    spread_lookup = pairing._prepare_spread_lookup(event_prestate)
    segment_lookup = pairing._encode_segments(source_events)
    cancels = pairing._flatten_cancel_columns(orders)
    csr = pairing._build_child_event_csr(orders)
    child_lookup = pairing._build_child_event_lookup(csr)
    cancel_segments = segment_lookup.lookup(cancels.cancel_seq)
    order_segments = segment_lookup.lookup(orders.submit_seq)
    cancel_spreads = spread_lookup.lookup(
        cancels.cancel_seq,
        orders.order_id[cancels.cancel_old_position],
    )
    metadata = {
        "schema_version": pairing.PAIR_CANDIDATE_SCHEMA_VERSION,
        "date": artifact_date,
        "code": artifact_code,
    }
    prepare_seconds = time.perf_counter() - started
    dispatcher = _PairSinkDispatcher(sinks)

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
    enumeration_raw_pair_count = 0
    enumeration_basic_rejected_count = 0
    enumeration_segment_rejected_count = 0
    enumeration_missing_segment_rejected_count = 0
    observed_replacement = np.zeros(len(orders), dtype=np.bool_)
    replacement_id_collect_seconds = 0.0
    fingerprint_digest = hashlib.sha256()
    fingerprint_digest.update(
        f"{pairing.PAIR_CANDIDATE_FINGERPRINT_VERSION_V2}\0".encode("utf-8")
    )

    def collect_enumeration_audit(audit: pairing._PairEnumerationAudit) -> None:
        nonlocal enumeration_raw_pair_count
        nonlocal enumeration_basic_rejected_count
        nonlocal enumeration_segment_rejected_count
        nonlocal enumeration_missing_segment_rejected_count
        enumeration_raw_pair_count += audit.raw_pair_count
        enumeration_basic_rejected_count += audit.basic_rejected_count
        enumeration_segment_rejected_count += audit.segment_rejected_count
        enumeration_missing_segment_rejected_count += audit.missing_segment_rejected_count

    output_anchor_by_key: dict[tuple[int, int], int] = {}
    try:
        dispatcher.begin(schema=pairing.PAIR_CANDIDATE_ARROW_SCHEMA_V2, metadata=metadata)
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
                    audit_sink=collect_enumeration_audit,
                )
            )
            while True:
                enumeration_started = time.perf_counter()
                try:
                    cancel_positions, replacement_positions = next(windows)
                except StopIteration:
                    window_enumeration_seconds += time.perf_counter() - enumeration_started
                    break
                window_enumeration_seconds += time.perf_counter() - enumeration_started
                max_raw_pair_count = max(max_raw_pair_count, len(cancel_positions))
                candidate = pairing._candidate_record_batch(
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
                missing_segment_rejected_count += candidate.missing_segment_rejected_count
                overlap_checked_count += candidate.overlap_checked_count
                overlap_lookup_seconds += candidate.overlap_lookup_seconds
                arrow_encode_seconds += candidate.arrow_encode_seconds
                batch = candidate.batch
                if batch.num_rows == 0:
                    continue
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
                collect_started = time.perf_counter()
                observed_replacement[
                    candidate.accepted_replacement_positions
                ] = True
                replacement_id_collect_seconds += (
                    time.perf_counter() - collect_started
                )
                pairing.update_pair_candidate_v2_fingerprint_digest(
                    fingerprint_digest,
                    batch,
                    metadata={
                        "schema_version": str(metadata["schema_version"]),
                        "date": str(metadata["date"]),
                        "code": str(metadata["code"]),
                    },
                )
                dispatcher.consume(batch)
                candidate_row_count += batch.num_rows
                batch_count += 1
                max_output_batch_rows = max(max_output_batch_rows, batch.num_rows)
                arrow_bytes += int(batch.nbytes)
                replace_first_live_count += candidate.replace_first_live_count
                replace_first_traded_count += candidate.replace_first_traded_count
                del batch, candidate
        basic_rejected_count += enumeration_basic_rejected_count
        segment_rejected_count += enumeration_segment_rejected_count
        missing_segment_rejected_count += enumeration_missing_segment_rejected_count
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
            replace_first_live_count=replace_first_live_count,
            replace_first_traded_count=replace_first_traded_count,
            segment_rejected_count=segment_rejected_count,
            missing_segment_rejected_count=missing_segment_rejected_count,
            replacement_id_collect_seconds=replacement_id_collect_seconds,
        )
        summary = PairCandidateStreamSummary(
            stats=stats,
            replacement_order_ids=np.sort(
                orders.order_id[observed_replacement]
            ).astype(np.int64, copy=False),
            logical_fingerprint=(
                f"{pairing.PAIR_CANDIDATE_FINGERPRINT_VERSION_V2}:"
                f"{fingerprint_digest.hexdigest()}"
            ),
        )
        results = dispatcher.finish(summary=summary)
        result_stats = next(
            (
                result.stats
                for result in results
                if isinstance(result, pairing.PairCandidateStore)
            ),
            stats,
        )
        if result_stats is not stats:
            summary = replace(summary, stats=result_stats)
        store = next(
            (
                result
                for result in results
                if isinstance(result, pairing.PairCandidateStore)
            ),
            None,
        )
        return PairCandidateStreamOutcome(
            summary=summary,
            sink_results=results,
            store=store,
        )
    except BaseException as exc:
        dispatcher.abort(exc)
        raise
