"""Deterministic daily bucket publication for small formal artifacts."""

from __future__ import annotations

from dataclasses import dataclass, replace
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
from functools import partial
from multiprocessing import get_context
import sys
import hashlib
import json
from pathlib import Path
from time import perf_counter
from typing import Iterable, Mapping, Sequence

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from .formal_artifact_commit import (
    ArtifactComponent,
    begin_artifact_generation,
    resolve_artifact_components,
)
from .formal_derived_fragments import (
    RAW_BANK_AUDIT_SCHEMAS,
    CALIBRATION_KIND,
    DERIVED_FRAGMENT_KINDS,
    GATE_CALIBRATION_KIND,
    DerivedFragment,
    read_derived_fragment,
    remove_owned_fragment,
    validate_derived_scratch_root,
)
from .paths import DEFAULT_FORMAL_WINDOW_TOKEN, formal_derived_day_bucket_root
from .prescreen_runtime import publish_file


DEFAULT_DERIVED_BUCKET_COUNT = 64
DAY_BUCKET_SCHEMA_VERSION = "formal_derived_day_buckets_v1"
ENTRY_METADATA_ENCODING = "sha256-deduplicated-v1"


def _publish_day_component(job, *, generation, staged_root, fail_after_components):
    started = perf_counter()
    index, ((kind, bucket), values) = job
    if fail_after_components is not None and index > int(fail_after_components):
        raise RuntimeError("synthetic day bucket write failure")
    tables = [read_derived_fragment(value.path, dictionary_strings=kind in RAW_BANK_AUDIT_SCHEMAS)
        for value in values]
    table = pa.concat_tables(tables, promote_options="default") if tables else pa.table({})
    if table.num_rows != sum(value.row_count for value in values):
        raise ValueError(f"fragment row count mismatch for {kind}/{bucket}")
    if kind in RAW_BANK_AUDIT_SCHEMAS:
        table = table.replace_schema_metadata({b"raw_bank_audit_schema": f"{kind}_v1".encode()})
    read_finished = perf_counter()
    relative = f"{kind}/bucket={bucket:03d}.parquet"
    target = generation.component_path(relative, new_object=generation.object_publication is not None)
    if kind == GATE_CALIBRATION_KIND:
        source_identities = {value.code: dict(value.metadata or {}) for value in values}
        table = table.replace_schema_metadata({**dict(table.schema.metadata or {}),
            b"sirui_gate_source_identities": json.dumps(source_identities, ensure_ascii=False,
                sort_keys=True, separators=(",", ":")).encode("utf-8")})
    staged = staged_root / relative
    staged.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, staged, compression="zstd", store_schema=kind not in RAW_BANK_AUDIT_SCHEMAS)
    encoded_bytes = staged.stat().st_size
    encoded = perf_counter()
    timings = dict(fragment_read_concat_seconds=read_finished-started,
        encode_seconds=encoded-read_finished)
    digest = publish_file(staged, target, prepare_parent=False, timings=timings,
        object_publication=generation.object_publication)
    logical_fingerprint = hashlib.sha256(json.dumps([
        dict(code=value.code, fingerprint=value.logical_fingerprint, rows=value.row_count)
        for value in values], sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    component = ArtifactComponent(name=f"{kind}__{bucket:03d}", relative_path=relative,
        row_count=table.num_rows, byte_size=encoded_bytes, logical_fingerprint=logical_fingerprint)
    timings.update(rows=table.num_rows, bytes=component.byte_size, total_seconds=perf_counter()-started)
    # 完整回读后释放组件暂存；全部日桶提交前保留原片段。
    staged.unlink()
    return component, digest, staged, timings


def _metadata_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode("utf-8")).hexdigest()


def _pack_entry_metadata(entries):
    pool = {}
    packed = {}
    for kind, rows in entries.items():
        packed[kind] = {}
        for code, row in rows.items():
            value = row["metadata"]
            digest = _metadata_digest(value)
            pool.setdefault(digest, value)
            packed[kind][code] = {key: item for key, item in row.items() if key != "metadata"}
            packed[kind][code]["metadata_ref"] = digest
    return packed, pool


def restore_day_bucket_entry(metadata, entry):
    encoding = metadata.get("entry_metadata_encoding")
    if encoding is None:
        return entry
    if encoding != ENTRY_METADATA_ENCODING:
        raise ValueError("unsupported day bucket entry metadata encoding")
    digest = entry.get("metadata_ref")
    value = metadata.get("entry_metadata_pool", {}).get(digest)
    if not isinstance(value, dict) or _metadata_digest(value) != digest:
        raise ValueError("day bucket entry metadata reference/hash differs")
    return {**{key: item for key, item in entry.items() if key != "metadata_ref"},
        "metadata": deepcopy(value)}


@dataclass(frozen=True)
class DayBucketCommit:
    date: str
    manifest_path: Path
    component_count: int
    row_count: int
    bucket_count: int
    scratch_fragment_count: int
    scratch_fragment_bytes: int


def artifact_bucket(
    code: str,
    *,
    bucket_count: int = DEFAULT_DERIVED_BUCKET_COUNT,
) -> int:
    count = int(bucket_count)
    if count <= 0:
        raise ValueError("bucket_count must be positive")
    token = str(code).zfill(6)
    if len(token) != 6 or not token.isdigit():
        raise ValueError("artifact bucket code must be a six-digit string")
    digest = hashlib.sha256(token.encode("ascii")).digest()
    return int.from_bytes(digest[:8], "big") % count


def projected_day_component_count(
    codes: Iterable[str],
    *,
    kinds: Sequence[str] = DERIVED_FRAGMENT_KINDS,
    bucket_count: int = DEFAULT_DERIVED_BUCKET_COUNT,
) -> int:
    selected_kinds = tuple(kinds)
    if any(kind not in DERIVED_FRAGMENT_KINDS for kind in selected_kinds):
        raise ValueError("projected day components contain an unsupported kind")
    occupied = {
        artifact_bucket(code, bucket_count=bucket_count) for code in codes
    }
    return len(occupied) * len(selected_kinds)


def formal_day_bucket_root(
    output_root: str | Path,
    date: str,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    return formal_derived_day_bucket_root(
        output_root,
        pd.Timestamp(date).date().isoformat(),
        window_token=window_token,
    )


def stock_root_identity(
    root: str | Path,
    *,
    artifact_directory: str,
) -> tuple[Path, str, str]:
    """Resolve output/date/code from a legacy per-stock artifact root."""

    source = Path(root).expanduser().resolve()
    if not source.name.startswith("date=") or not source.parent.name.startswith(
        "code="
    ):
        raise ValueError("artifact root has no code/date stock identity")
    code = source.parent.name.removeprefix("code=")
    day = source.name.removeprefix("date=")
    matches = [
        index
        for index, part in enumerate(source.parts)
        if part == artifact_directory
    ]
    if not matches:
        raise ValueError(
            f"artifact root is not below {artifact_directory!r}"
        )
    output_root = Path(*source.parts[: matches[-1]])
    return output_root, day, code


def stock_root_window_token(
    root: str | Path,
    *,
    artifact_directory: str,
) -> str:
    """Recover the explicit window partition from a logical stock root."""

    source = Path(root).expanduser().resolve()
    matches = [
        index
        for index, part in enumerate(source.parts)
        if part == artifact_directory
    ]
    if not matches:
        raise ValueError(f"artifact root is not below {artifact_directory!r}")
    suffix = source.parts[matches[-1] + 1 :]
    tokens = [part for part in suffix if part.startswith("win_")]
    if len(tokens) != 1:
        raise ValueError("artifact root has no unique factor window token")
    return tokens[0]


class DayBucketPipeline:
    """完整股票成批发布；日末核对覆盖后由原入口提交清单。"""
    def __init__(self, *, output_root, scratch_root, date, bucket_count, target_bytes,
                 scratch_hard_limit_bytes, window_token=DEFAULT_FORMAL_WINDOW_TOKEN,
                 object_publication=None):
        if type(target_bytes) is not int or not 0 < target_bytes <= 512 * 1024**2:
            raise ValueError("pipeline target bytes must be within 512 MiB")
        if type(bucket_count) is not int or not 1 <= bucket_count <= 256:
            raise ValueError("pipeline bucket count must be between one and 256")
        if type(scratch_hard_limit_bytes) is not int or scratch_hard_limit_bytes <= 0:
            raise ValueError("pipeline requires a positive hot scratch byte limit")
        self.day = pd.Timestamp(date).date().isoformat()
        self.scratch = validate_derived_scratch_root(scratch_root, output_root=output_root)
        self.root = formal_day_bucket_root(output_root, self.day, window_token=window_token)
        self.publisher, self.bucket_count = object_publication, bucket_count
        self.target_bytes, self.hard_limit = target_bytes, scratch_hard_limit_bytes
        self.generation = begin_artifact_generation(self.root, object_publication=object_publication,
            staging_root=self.scratch / "day-bucket-publication" if object_publication else None)
        self.staged_root = self.scratch / "day-bucket-publication" / self.generation.generation_id
        self.assignment, self.fragments, self.buffer, self.futures, self.ready = {}, {}, [], [], []
        self.buffer_bytes = self.total_bytes = self.next_bucket = 0
        self.executor = None
        self.extraction_finished = self.closed = False
        self.started = perf_counter()
        self.first_submit = None

    def observe(self, fragments, executor, *, extraction_finished):
        if self.closed:
            raise ValueError("day bucket pipeline is already closed")
        if self.executor is not None and self.executor is not executor:
            raise ValueError("day bucket pipeline changed compute executor")
        self.executor = executor
        self.extraction_finished = self.extraction_finished or bool(extraction_finished)
        if self.extraction_finished:
            self._submit_ready()
        values = tuple(fragments)
        if not values:
            return
        codes = {value.code for value in values}
        if len(codes) != 1 or any(code in self.assignment for code in codes):
            raise ValueError("day bucket pipeline requires each complete stock exactly once")
        measured = {}
        for value in values:
            if value.date != self.day or value.kind not in DERIVED_FRAGMENT_KINDS:
                raise ValueError("day bucket pipeline fragment date or kind differs")
            path = Path(value.path).resolve()
            path.relative_to((self.scratch / value.run_id).resolve())
            if not path.is_file() or (value.kind, value.code) in measured:
                raise ValueError("day bucket pipeline fragment is missing or duplicated")
            measured[(value.kind, value.code)] = path.stat().st_size
        size = sum(measured.values())
        if self.total_bytes + size > self.hard_limit:
            raise ValueError("derived scratch peak exceeds configured hot scratch hard limit")
        if self.buffer and self.buffer_bytes + size > self.target_bytes:
            self._close_buffer()
        if self.next_bucket >= self.bucket_count:
            raise ValueError("day bucket pipeline exceeds its bucket count limit")
        code = next(iter(codes))
        self.assignment[code] = self.next_bucket
        self.fragments.update({(value.kind, value.code): value for value in values})
        self.buffer.extend(values)
        self.buffer_bytes += size
        self.total_bytes += size
        if self.buffer_bytes >= self.target_bytes:
            self._close_buffer()
        for future in self.futures:
            if future.done():
                future.result()

    def _close_buffer(self):
        grouped = {}
        for value in self.buffer:
            # 非 gate 编码器不消费 metadata，避免重复传输逐股科学证据。
            item = value if value.kind == GATE_CALIBRATION_KIND else replace(value, metadata={})
            grouped.setdefault((value.kind, self.next_bucket), []).append(item)
        self.ready.extend(sorted(grouped.items()))
        self.buffer, self.buffer_bytes = [], 0
        self.next_bucket += 1
        if self.extraction_finished:
            self._submit_ready()

    def _submit_ready(self):
        if not self.extraction_finished or self.executor is None:
            raise ValueError("day bucket publication must follow completed extraction")
        for key, values in self.ready:
            job = (len(self.futures) + 1, (key, sorted(values, key=lambda item: (item.code, item.path))))
            if self.first_submit is None:
                self.first_submit = perf_counter()
            self.futures.append(self.executor.submit(_publish_day_component, job,
                generation=self.generation, staged_root=self.staged_root, fail_after_components=None))
        self.ready = []

    def validate_context(self, root, scratch, day, count, publisher):
        if (root != self.root or scratch != self.scratch or day != self.day
                or count != self.bucket_count or publisher != self.publisher or self.closed):
            raise ValueError("day bucket pipeline differs from the final publication context")

    def finish(self, fragments):
        if self.closed or self.executor is None:
            raise ValueError("day bucket pipeline has no live compute executor")
        expected = {(value.kind, value.code): value for value in fragments}
        if expected != self.fragments or len(expected) != len(fragments):
            raise ValueError("day bucket pipeline differs from the final complete fragment inventory")
        self.extraction_finished = True
        if self.buffer:
            self._close_buffer()
        self._submit_ready()
        published = [future.result() for future in self.futures]
        self.closed = True
        return published

    def complete_inventory(self, fragments):
        """日末生成的无证据股票空片段也须进入同一完整清单。"""
        expected = {(value.kind, value.code): value for value in fragments}
        if len(expected) != len(fragments) or any(expected.get(key) != value for key, value in self.fragments.items()):
            raise ValueError("day bucket pipeline fragment inventory changed")
        missing = {}
        for key, value in expected.items():
            if key not in self.fragments:
                missing.setdefault(value.code, []).append(value)
        for code, values in sorted(missing.items()):
            self.observe(values, self.executor, extraction_finished=True)

    def metadata(self):
        return dict(bucket_assignment="completed-stocks-byte-bounded-v1",
            bucket_target_bytes=self.target_bytes, occupied_buckets=self.next_bucket,
            publication_first_submit_seconds=None if self.first_submit is None else self.first_submit-self.started,
            publication_executor_shared_with_scoring=True, publication_after_extraction=True)


def merge_day_fragments(
    fragments: Iterable[DerivedFragment],
    *,
    output_root: str | Path,
    scratch_root: str | Path,
    date: str,
    bucket_count: int = DEFAULT_DERIVED_BUCKET_COUNT,
    fail_after_components: int | None = None,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
    window_id: str | None = None,
    window_spec_hash: str | None = None,
    publication_workers: int = 1,
    publication_executor: str = "thread",
    object_publication=None,
    scratch_hard_limit_bytes: int | None = None,
    publication_pipeline=None,
) -> DayBucketCommit:
    day = pd.Timestamp(date).date().isoformat()
    count = int(bucket_count)
    if count <= 0:
        raise ValueError("bucket_count must be positive")
    workers = int(publication_workers)
    if workers < 1 or workers > 16:
        raise ValueError("publication_workers must be between one and sixteen")
    if publication_executor not in ("thread", "process"):
        raise ValueError("publication_executor must be thread or process")
    scratch = validate_derived_scratch_root(
        scratch_root, output_root=output_root
    )
    ordered = sorted(
        tuple(fragments), key=lambda item: (item.kind, item.code, item.path)
    )
    if any(fragment.date != day for fragment in ordered):
        raise ValueError("day bucket fragments mix dates")
    if len({(item.kind, item.code) for item in ordered}) != len(ordered):
        raise ValueError("day bucket fragments contain duplicate kind/code")
    for fragment in ordered:
        if fragment.kind not in DERIVED_FRAGMENT_KINDS:
            raise ValueError(f"unsupported fragment kind: {fragment.kind!r}")
        path = Path(fragment.path).resolve()
        try:
            path.relative_to((scratch / fragment.run_id).resolve())
        except ValueError as exc:
            raise ValueError("fragment path is outside owned scratch") from exc
        if not path.is_file():
            raise FileNotFoundError(path)

    fragment_bytes = {fragment.path: int(Path(fragment.path).stat().st_size) for fragment in ordered}
    scratch_fragment_bytes = sum(fragment_bytes.values())
    if scratch_hard_limit_bytes is not None and scratch_fragment_bytes > int(scratch_hard_limit_bytes):
        raise ValueError("derived scratch peak exceeds configured hot scratch hard limit")
    root = formal_day_bucket_root(
        output_root,
        day,
        window_token=window_token,
    )
    if publication_pipeline is None:
        generation = begin_artifact_generation(root, object_publication=object_publication,
            staging_root=scratch / "day-bucket-publication" if object_publication else None)
    else:
        publication_pipeline.validate_context(root, scratch, day, count, object_publication)
        publication_pipeline.complete_inventory(ordered)
        generation = publication_pipeline.generation
    components: list[ArtifactComponent] = []
    selected_kinds = tuple(sorted({fragment.kind for fragment in ordered}))
    entries: dict[str, dict[str, object]] = {
        kind: {} for kind in selected_kinds
    }
    total_rows = 0
    grouped: dict[tuple[str, int], list[DerivedFragment]] = {}
    for fragment in ordered:
        bucket = (publication_pipeline.assignment[fragment.code] if publication_pipeline is not None
            else artifact_bucket(fragment.code, bucket_count=count))
        grouped.setdefault((fragment.kind, bucket), []).append(fragment)
        entries[fragment.kind][fragment.code] = {
            "bucket": bucket,
            "row_count": int(fragment.row_count),
            "logical_fingerprint": fragment.logical_fingerprint,
            "schema_version": fragment.schema_version,
            "metadata": dict(fragment.metadata or {}),
        }

    staged_root = scratch / "day-bucket-publication" / generation.generation_id
    publish_component = partial(_publish_day_component, generation=generation,
        staged_root=staged_root, fail_after_components=fail_after_components)

    try:
        jobs = list(enumerate(sorted(grouped.items(), key=lambda item:
            (-sum(fragment_bytes[value.path] for value in item[1]), item[0])), start=1))
        if publication_pipeline is not None:
            published = publication_pipeline.finish(ordered)
            publication_executor = "shared_compute_pool"
        elif publication_executor == "process":
            # 非 gate 组件不消费 entry metadata；完整内容只在主进程清单中保留。
            jobs = [(index, (key, [replace(value, metadata={}) if key[0] != GATE_CALIBRATION_KIND
                else value for value in values])) for index, (key, values) in jobs]
            pool_factory = partial(ProcessPoolExecutor,
                mp_context=get_context("forkserver" if sys.platform == "linux" else "spawn"))
        else:
            pool_factory = ThreadPoolExecutor
        if publication_pipeline is None:
            with pool_factory(max_workers=workers) as pool:
                published = list(pool.map(publish_component, jobs))
        components = sorted((row[0] for row in published), key=lambda item: item.name)
        publication_timings = {component.name: timings for component, _, _, timings in published}
        total_rows = sum(component.row_count for component in components)
        packed_entries, metadata_pool = _pack_entry_metadata(entries)
        manifest = generation.commit(
            artifact_schema_version=DAY_BUCKET_SCHEMA_VERSION,
            components=components,
            metadata={
                "date": day,
                "factor_window_token": window_token,
                **(
                    {"factor_window_id": str(window_id)}
                    if window_id is not None
                    else {}
                ),
                **(
                    {"factor_window_spec_hash": str(window_spec_hash)}
                    if window_spec_hash is not None
                    else {}
                ),
                "return_labels_read": False,
                "bucket_count": count,
                "contains_raw_l2_rows": False,
                "kinds": list(selected_kinds),
                "source_fragment_count": len(ordered),
                "source_fragment_bytes": scratch_fragment_bytes,
                "publication_workers": workers,
                "publication_executor": publication_executor,
                **(publication_pipeline.metadata() if publication_pipeline is not None else {}),
                "publication_component_timings": publication_timings,
                "component_file_sha256": {component.name: digest
                    for component, digest, _, _ in published},
                "entries": packed_entries,
                "entry_metadata_encoding": ENTRY_METADATA_ENCODING,
                "entry_metadata_pool": metadata_pool,
            },
            verified_components={component.name: dict(byte_size=component.byte_size, sha256=digest)
                for component, digest, _, _ in published} if object_publication else None,
        )
    except BaseException:
        # Preserve the exact owned generation and all fragments for diagnosis.
        raise

    for _, _, staged, _ in published:
        staged.unlink(missing_ok=True)
    for directory in sorted({row[2].parent for row in published}):
        directory.rmdir()
    if published:
        staged_root.rmdir()
    for fragment in ordered:
        remove_owned_fragment(fragment, scratch_root=scratch)
    return DayBucketCommit(
        date=day,
        manifest_path=manifest,
        component_count=len(components),
        row_count=total_rows,
        bucket_count=count,
        scratch_fragment_count=len(ordered),
        scratch_fragment_bytes=scratch_fragment_bytes,
    )


def read_day_bucket_table(
    output_root: str | Path,
    *,
    kind: str,
    date: str,
    code: str,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> tuple[pa.Table, Mapping[str, object]]:
    if kind not in DERIVED_FRAGMENT_KINDS:
        raise ValueError(f"unsupported day bucket kind: {kind!r}")
    day = pd.Timestamp(date).date().isoformat()
    token = str(code).zfill(6)
    root = formal_day_bucket_root(
        output_root,
        day,
        window_token=window_token,
    )
    from .formal_order_audit_retention import require_order_audits
    if kind in RAW_BANK_AUDIT_SCHEMAS:
        require_order_audits(root)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("artifact_schema_version") != DAY_BUCKET_SCHEMA_VERSION:
        raise ValueError("unsupported formal day bucket schema")
    metadata = manifest.get("metadata")
    if not isinstance(metadata, dict):
        raise ValueError("formal day bucket metadata is missing")
    if metadata.get("contains_raw_l2_rows") is not False:
        raise ValueError("formal day bucket raw-L2 audit failed")
    if metadata.get("factor_window_token") != window_token:
        raise ValueError("formal day bucket window identity mismatch")
    entries = metadata.get("entries")
    if not isinstance(entries, dict):
        raise ValueError("formal day bucket entries are missing")
    kind_entries = entries.get(kind)
    if not isinstance(kind_entries, dict) or token not in kind_entries:
        raise FileNotFoundError(f"no {kind} rows for {token}/{day}")
    entry = kind_entries[token]
    if not isinstance(entry, dict):
        raise ValueError("formal day bucket entry is invalid")
    entry = restore_day_bucket_entry(metadata, entry)
    bucket = int(entry["bucket"])
    components = resolve_artifact_components(
        root, expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION
    )
    component = components.get(f"{kind}__{bucket:03d}")
    if component is None:
        raise ValueError("formal day bucket component is missing")
    table = pq.ParquetFile(component).read()
    if "code" not in table.column_names:
        raise ValueError("formal day bucket component has no code column")
    table = table.filter(pc.equal(table["code"], token))
    if table.num_rows != int(entry["row_count"]):
        raise ValueError("formal day bucket filtered row count mismatch")
    return table, entry


def day_bucket_committed(
    output_root: str | Path,
    *,
    date: str,
    codes: Sequence[str],
    required_kinds: Sequence[str],
    bucket_count: int,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
    object_publication=None,
) -> bool:
    try:
        root = formal_day_bucket_root(
            output_root,
            date,
            window_token=window_token,
        )
        manifest = (object_publication.read_json(root / "manifest.json") if object_publication else
            json.loads((root / "manifest.json").read_text(encoding="utf-8")))
        metadata = manifest["metadata"]
        if (
            manifest.get("artifact_schema_version")
            != DAY_BUCKET_SCHEMA_VERSION
            or int(metadata.get("bucket_count", -1)) != int(bucket_count)
            or metadata.get("contains_raw_l2_rows") is not False
            or metadata.get("factor_window_token") != window_token
        ):
            return False
        entries = metadata["entries"]
        expected = {str(code).zfill(6) for code in codes}
        for kind in required_kinds:
            if set(entries.get(kind, {})) != expected:
                return False
        resolve_artifact_components(
            root, expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION, object_publication=object_publication
        )
    except (FileNotFoundError, KeyError, OSError, TypeError, ValueError):
        return False
    return True
