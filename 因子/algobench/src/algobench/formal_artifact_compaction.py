"""Bounded daily compaction for formal sufficient-statistic scratch files."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import shutil
from typing import Sequence

import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from .formal_artifact_commit import (
    ClosedArtifactComponent,
    close_artifact_component,
    validate_artifact_relative_path,
)
from .formal_day_artifacts import DayArtifactGeneration, PendingArtifactDescriptor
from .formal_day_artifacts import resolve_day_artifact_paths


DAILY_BUCKET_SCHEMA_VERSION = "formal_daily_bucket_v1"
DEFAULT_ARTIFACT_BUCKET_COUNT = 64
COMPACTABLE_ARTIFACTS = frozenset(
    {"calibration_sufficient", "placebo_anchors", "placebo_orders"}
)


def artifact_bucket(code: str, *, bucket_count: int = 64) -> int:
    canonical = str(code).strip()
    if len(canonical) != 6 or not canonical.isdigit():
        raise ValueError("artifact bucket code must be canonical six-digit text")
    count = int(bucket_count)
    if count <= 0:
        raise ValueError("artifact bucket_count must be positive")
    digest = hashlib.sha256(canonical.encode("ascii")).digest()
    return int.from_bytes(digest[:8], "big") % count


def read_daily_bucket_artifact(
    artifact_root: str | Path,
    *,
    artifact: str,
    code: str,
    columns: Sequence[str] | None = None,
) -> pa.Table:
    """Read one stock by Parquet predicate and optional column projection."""

    canonical = str(code).zfill(6)
    path = resolve_day_artifact_paths(artifact_root).get((str(artifact), canonical))
    if path is None:
        raise KeyError(f"day artifact has no {artifact} rows for {canonical}")
    dataset = ds.dataset(path, format="parquet", partitioning=None)
    return dataset.to_table(
        columns=(list(columns) if columns is not None else None),
        filter=ds.field("code") == canonical,
    )


class DailyArtifactCompactor:
    """Stream per-stock derived scratch into deterministic daily bucket shards."""

    def __init__(
        self,
        generation: DayArtifactGeneration,
        *,
        bucket_count: int = DEFAULT_ARTIFACT_BUCKET_COUNT,
        max_open_writers: int = 8,
        batch_size: int = 65_536,
    ) -> None:
        if not isinstance(generation, DayArtifactGeneration):
            raise TypeError("generation must be DayArtifactGeneration")
        self.generation = generation
        self.bucket_count = int(bucket_count)
        self.max_open_writers = int(max_open_writers)
        self.batch_size = int(batch_size)
        if self.bucket_count <= 0 or self.max_open_writers <= 0 or self.batch_size <= 0:
            raise ValueError("compactor bounds must be positive")
        self._descriptors: list[PendingArtifactDescriptor] = []
        self._pending: tuple[PendingArtifactDescriptor, ...] = ()
        self._finished = False
        self._aborted = False
        self._retained_bytes = 0

    @property
    def pending_descriptors(self) -> tuple[PendingArtifactDescriptor, ...]:
        if not self._finished:
            raise RuntimeError("compactor has not finished")
        return self._pending

    def retained_bytes(self) -> int:
        return int(self._retained_bytes)

    def add(self, descriptor: PendingArtifactDescriptor) -> None:
        if self._finished or self._aborted:
            raise RuntimeError("compactor is not accepting descriptors")
        if not isinstance(descriptor, PendingArtifactDescriptor):
            raise TypeError("compactor descriptor must be PendingArtifactDescriptor")
        if descriptor.artifact not in COMPACTABLE_ARTIFACTS:
            raise ValueError(f"artifact is not authorized derived scratch: {descriptor.artifact}")
        if not descriptor.is_scratch:
            raise ValueError("compactor accepts only explicit scratch descriptors")
        if descriptor.contains_raw_l2_rows:
            raise ValueError("derived compaction scratch may not contain raw L2 rows")
        if descriptor.code is None or descriptor.codes or descriptor.bucket is not None:
            raise ValueError("scratch descriptor must identify exactly one stock")
        if descriptor.date != self.generation.date:
            raise ValueError("scratch descriptor date mismatch")
        if descriptor.generation_id != self.generation.generation_id:
            raise ValueError("scratch descriptor generation mismatch")
        self._scratch_path(descriptor)
        self._descriptors.append(descriptor)

    def finish(self) -> tuple[ClosedArtifactComponent, ...]:
        if self._finished or self._aborted:
            raise RuntimeError("compactor cannot finish twice")
        groups: dict[tuple[str, int], list[PendingArtifactDescriptor]] = defaultdict(list)
        seen: set[tuple[str, str]] = set()
        for descriptor in self._descriptors:
            assert descriptor.code is not None
            key = (descriptor.artifact, descriptor.code)
            if key in seen:
                raise ValueError(f"duplicate scratch descriptor: {key}")
            seen.add(key)
            groups[(descriptor.artifact, artifact_bucket(
                descriptor.code, bucket_count=self.bucket_count
            ))].append(descriptor)

        closed: list[ClosedArtifactComponent] = []
        pending: list[PendingArtifactDescriptor] = []
        try:
            for (artifact, bucket), descriptors in sorted(groups.items()):
                ordered = tuple(sorted(descriptors, key=lambda value: value.code or ""))
                relative_path = (
                    f"compacted/{artifact}/bucket={bucket:02d}.parquet"
                )
                relative = validate_artifact_relative_path(relative_path)
                output_path = self.generation.generation_root.joinpath(*relative.parts)
                writer: pq.ParquetWriter | None = None
                row_count = 0
                digest = hashlib.sha256()
                digest.update(f"{DAILY_BUCKET_SCHEMA_VERSION}\0{artifact}\0{bucket}\0".encode("utf-8"))
                try:
                    for descriptor in ordered:
                        assert descriptor.code is not None
                        source = self._scratch_path(descriptor)
                        source_stat = source.stat()
                        if int(source_stat.st_size) != descriptor.byte_size:
                            raise ValueError("scratch descriptor byte size mismatch")
                        parquet = pq.ParquetFile(source)
                        wrote_batch = False
                        for batch in parquet.iter_batches(batch_size=self.batch_size):
                            table = self._with_identity(
                                pa.Table.from_batches([batch]),
                                code=descriptor.code,
                            )
                            self._retained_bytes = max(
                                self._retained_bytes, int(table.nbytes)
                            )
                            if writer is None:
                                writer = pq.ParquetWriter(
                                    output_path, table.schema, compression="zstd"
                                )
                            writer.write_table(table, row_group_size=self.batch_size)
                            row_count += table.num_rows
                            wrote_batch = True
                            del table, batch
                        if not wrote_batch and writer is None:
                            empty = self._with_identity(
                                pa.Table.from_batches([], schema=parquet.schema_arrow),
                                code=descriptor.code,
                            )
                            writer = pq.ParquetWriter(
                                output_path, empty.schema, compression="zstd"
                            )
                            del empty
                        digest.update(
                            f"{descriptor.code}\0{descriptor.logical_fingerprint or ''}\0"
                            .encode("utf-8")
                        )
                finally:
                    if writer is not None:
                        writer.close()
                if writer is None:
                    continue
                fingerprint = f"daily_bucket_v1:{digest.hexdigest()}"
                receipt = close_artifact_component(
                    output_path,
                    name=f"{artifact}__bucket_{bucket:02d}",
                    relative_path=relative_path,
                    row_count=row_count,
                    logical_fingerprint=fingerprint,
                    schema_version=DAILY_BUCKET_SCHEMA_VERSION,
                    footer_validator=lambda path: pq.ParquetFile(path),
                    telemetry=self.generation.telemetry,
                )
                closed.append(receipt)
                pending.append(
                    PendingArtifactDescriptor(
                        artifact=artifact,
                        date=self.generation.date,
                        code=None,
                        generation_id=self.generation.generation_id,
                        relative_path=relative_path,
                        row_count=row_count,
                        byte_size=receipt.byte_size,
                        logical_fingerprint=fingerprint,
                        schema_version=DAILY_BUCKET_SCHEMA_VERSION,
                        footer_validated=receipt.footer_validated,
                        bucket=bucket,
                        codes=tuple(
                            descriptor.code
                            for descriptor in ordered
                            if descriptor.code is not None
                        ),
                    )
                )
        except BaseException as exc:
            self.abort(exc)
            raise
        self._pending = tuple(pending)
        self._finished = True
        return tuple(closed)

    def abort(self, exc: BaseException) -> None:
        del exc
        self._aborted = True

    def cleanup_scratch(self) -> None:
        if not self._finished:
            raise RuntimeError("scratch cleanup requires completed compaction")
        manifest_path = self.generation.artifact_root / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                "scratch cleanup requires a published day manifest"
            ) from exc
        if manifest.get("generation_id") != self.generation.generation_id:
            raise RuntimeError("scratch cleanup requires the current visible generation")
        scratch = self.generation.scratch_root.resolve()
        expected_parent = (
            self.generation.artifact_root.resolve() / ".derived-scratch"
        )
        if scratch.parent != expected_parent:
            raise ValueError("scratch cleanup target is outside the current run root")
        if scratch.name != self.generation.generation_id:
            raise ValueError("scratch cleanup generation mismatch")
        if scratch.exists():
            shutil.rmtree(scratch)

    def _scratch_path(self, descriptor: PendingArtifactDescriptor) -> Path:
        relative = validate_artifact_relative_path(
            descriptor.relative_path, label="scratch relative_path"
        )
        scratch = self.generation.scratch_root.resolve()
        path = self.generation.scratch_root.joinpath(*relative.parts).resolve()
        if not path.is_relative_to(scratch):
            raise ValueError("scratch descriptor escapes the current run scratch")
        if not path.is_file():
            raise FileNotFoundError(path)
        return path

    def _with_identity(self, table: pa.Table, *, code: str) -> pa.Table:
        for name, value in (("date", self.generation.date), ("code", code)):
            values = pa.array([value] * table.num_rows, type=pa.string())
            if name in table.column_names:
                table = table.set_column(
                    table.schema.get_field_index(name), name, values
                )
            else:
                table = table.append_column(name, values)
        return table
