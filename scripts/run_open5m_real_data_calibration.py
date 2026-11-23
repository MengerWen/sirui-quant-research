#!/usr/bin/env python3
"""Run the Open5m nine-group structural calibration benchmark."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import asdict
from datetime import date
from functools import partial
import errno
import hashlib
import json
import multiprocessing
import re
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Mapping, NamedTuple, Sequence

import numpy as np
import pyarrow as pa
import pyarrow.ipc as pa_ipc
import yaml

try:
    import resource
except ImportError:  # pragma: no cover - Windows has no resource module
    resource = None


def _repo_root() -> Path:
    configured = os.environ.get("SIRUI_REPO_ROOT")
    return Path(configured).resolve() if configured else Path(__file__).resolve().parents[1]


REPO_ROOT = _repo_root()
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_calibration_quantiles import (  # noqa: E402
    WeightedSupportRun,
    merge_equal_stock_days,
)
from algobench.formal_calibration_statistics import (  # noqa: E402
    BENCHMARK_RESULT_SCHEMA_VERSION,
    PARAMETER_GROUP_IDS,
    STATISTICS_SCHEMA_VERSION,
)
from algobench.formal_structural_calibration import (  # noqa: E402
    GROUPED_SUPPORT_IDS,
    SUPPORT_IDS,
    StockMetadata,
)
from algobench.ml.artifacts import atomic_write_json as _atomic_write_json  # noqa: E402
from algobench.artifact_io import ObjectPublication, publish_file  # noqa: E402


def _object_publication_for(path):
    return ObjectPublication.for_path(path)


def atomic_write_json(path, payload):
    publication = _object_publication_for(path)
    if publication is None:
        return _atomic_write_json(path, payload)
    with tempfile.TemporaryDirectory(prefix="structural-control-publication-") as staging:
        local = Path(staging) / Path(path).name
        digest = _atomic_write_json(local, payload)
        publish_file(local, path, expected_sha256=digest, object_publication=publication, prepare_parent=False)
        return digest


def read_artifact_json(path):
    publication = _object_publication_for(path)
    return (publication.read_json(path) if publication is not None
            else json.loads(Path(path).read_text(encoding="utf-8")))


def artifact_size(path):
    publication = _object_publication_for(path)
    return publication.object_size(path) if publication is not None else Path(path).stat().st_size


def publish_control_records(records):
    with ThreadPoolExecutor(max_workers=min(4, len(records))) as publication:
        futures = [publication.submit(atomic_write_json, path, payload) for path, payload in records]
        for future in futures:
            future.result()


PERIOD_START = date(2024, 1, 2)
PERIOD_END = date(2026, 6, 30)
RUN_SCHEMA_VERSION = "open5m-structural-calibration-run-v2"
DAY_PACK_SCHEMA_VERSION = "open5m-structural-calibration-day-pack-v2"
DAY_PACK_FILE_SCHEMA_VERSION = "open5m-structural-calibration-arrow-pack-v2"
RECEIPT_SCHEMA_VERSION = "open5m-structural-calibration-day-receipt-v3"
SINGLE_DAY_WALL_LIMIT_SECONDS = 60.0
DONE_STATUSES = frozenset({"done", "success"})
NO_EVIDENCE_STATUSES = frozenset({"no_evidence", "skipped_no_data"})
RESUME_IDENTITY_FIELDS = (
    "business_revision",
    "date",
    "universe_hash",
    "input_fingerprint",
    "calculation_contract_hash",
    "config_hash",
    "statistics_schema_version",
)


class DailyArtifactPaths(NamedTuple):
    pack_path: Path
    receipt_path: Path


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha256_json(value: object) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _contains_synthetic(value: object) -> bool:
    if isinstance(value, Mapping):
        return any(
            str(key).lower() == "synthetic_data_used" and bool(child)
            or str(key).lower() == "mode" and str(child).lower() == "synthetic"
            or _contains_synthetic(child)
            for key, child in value.items()
        )
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return any(_contains_synthetic(child) for child in value)
    return False


def validate_run_contract(
    *,
    start_date: str,
    end_date: str,
    output_root: Path,
    scratch_root: Path,
    requested_revision: str,
    actual_revision: str,
    config: Mapping[str, object],
    mode: str = "single-day-benchmark",
) -> None:
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    if start > end:
        raise ValueError("calibration period is reversed")
    if start < PERIOD_START or end > PERIOD_END:
        raise ValueError("calibration period is outside the frozen range")
    if mode != "single-day-benchmark" or start != end:
        raise ValueError("this authorized entrypoint accepts exactly one benchmark date")
    if requested_revision != actual_revision:
        raise ValueError("requested revision does not match the checkout revision")
    if output_root.resolve() == scratch_root.resolve():
        raise ValueError("output and scratch roots must be distinct")
    if "formal-results" in {part.lower() for part in output_root.resolve().parts}:
        raise ValueError("benchmark output must not be written under formal-results")
    if _contains_synthetic(config):
        raise ValueError("synthetic inputs are forbidden")
    policy = config.get("input_policy")
    if not isinstance(policy, Mapping) or policy.get("labels_and_returns") != "forbidden":
        raise ValueError("labels and returns must be forbidden")
    if policy.get("prior_calibration_results") not in {"forbidden", "validated_dependencies_only"}:
        raise ValueError("prior calibration results must be forbidden")
    section = config.get("structural_calibration")
    if not isinstance(section, Mapping):
        raise ValueError("structural_calibration config is required")
    from algobench.formal_calibration_scope import CORRECTED344_RUN_SCHEMA, T1_STRUCTURAL_RUN_SCHEMA, configured_parameter_groups, corrected344_scope_identity
    if section.get("schema_version") not in (RUN_SCHEMA_VERSION, CORRECTED344_RUN_SCHEMA, T1_STRUCTURAL_RUN_SCHEMA):
        raise ValueError("structural calibration schema mismatch")
    configured_parameter_groups(config)
    corrected344_scope_identity(config)
    if section.get("quantile_mode") != "exact_sorted_runs":
        raise ValueError("exact sorted supports are required")


def partition_tasks(tasks, *, expected_codes_by_date: Mapping[str, Sequence[str]]):
    available = {day: [] for day in expected_codes_by_date}
    missing = {day: [] for day in expected_codes_by_date}
    seen: set[tuple[str, str]] = set()
    for task in tasks:
        day, code = str(task.date), str(task.code).zfill(6)
        key = (day, code)
        if day not in available or code not in expected_codes_by_date[day]:
            raise RuntimeError(f"unexpected scheduler task: {day}/{code}")
        if key in seen:
            raise RuntimeError(f"duplicate scheduler task: {day}/{code}")
        seen.add(key)
        if task.status in DONE_STATUSES:
            available[day].append(task)
        elif task.status in NO_EVIDENCE_STATUSES:
            missing[day].append(code)
        else:
            raise RuntimeError(f"structural collection failed for {day}/{code}: {task.error}")
    expected = {
        (day, str(code).zfill(6))
        for day, codes in expected_codes_by_date.items()
        for code in codes
    }
    absent = sorted(expected.difference(seen))
    if absent:
        raise RuntimeError(f"scheduler omitted {len(absent)} stock-days")
    return available, {day: tuple(sorted(codes)) for day, codes in missing.items()}


def daily_artifact_paths(output_root: Path, day: str) -> DailyArtifactPaths:
    root = output_root / "daily_supports" / f"date={day}"
    return DailyArtifactPaths(root / "day_pack.arrow", root / "receipt.json")


def _resume_identity(pack: Mapping[str, object]) -> dict[str, object]:
    return {field: pack[field] for field in RESUME_IDENTITY_FIELDS}


def _support_array_sha256(values: np.ndarray, weights: np.ndarray) -> str:
    value_bytes = np.asarray(values, dtype="<f8").tobytes(order="C")
    weight_bytes = np.asarray(weights, dtype="<f8").tobytes(order="C")
    digest = hashlib.sha256()
    digest.update(len(values).to_bytes(8, "little", signed=False))
    digest.update(value_bytes)
    digest.update(weight_bytes)
    return digest.hexdigest()


def _day_pack_entries(pack: Mapping[str, object]):
    supports = pack.get("supports")
    grouped = pack.get("grouped_supports")
    if not isinstance(supports, Mapping) or not isinstance(grouped, Mapping):
        raise ValueError("day pack support mappings are required")
    for name in sorted(supports):
        yield "support", str(name), "", supports[name]
    for name in sorted(grouped):
        groups = grouped[name]
        if not isinstance(groups, Mapping):
            raise ValueError("grouped day pack support must be a mapping")
        for group in sorted(groups):
            yield "grouped", str(name), str(group), groups[group]
    stock_supports = pack.get("stock_supports", {})
    if not isinstance(stock_supports, Mapping):
        raise ValueError("stock day pack supports must be a mapping")
    for name in sorted(stock_supports):
        stocks = stock_supports[name]
        if not isinstance(stocks, Mapping):
            raise ValueError("stock day pack support must be a mapping")
        for stock_key in sorted(stocks):
            yield "stock", str(name), str(stock_key), stocks[stock_key]


def _write_day_pack_arrow(pack: Mapping[str, object], path: Path) -> None:
    descriptors: list[dict[str, object]] = []
    blocks: list[list[tuple[np.ndarray, np.ndarray]]] = []
    block_keys: list[tuple[str, str]] = []
    block_offsets: list[int] = []
    for kind, name, group, artifact in _day_pack_entries(pack):
        if isinstance(artifact, WeightedSupportRun):
            run = artifact
            artifact_core = {
                "schema_version": "open5m-calibration-weighted-support-v2",
                "dtype": "float64",
                "sort_order": "ascending",
                "weight_level": "equal_stock_day_within_date",
                "eligible_observations": run.eligible_observations,
            }
        elif isinstance(artifact, Mapping):
            run = WeightedSupportRun.from_artifact(artifact)
            artifact_core = {
                key: value
                for key, value in artifact.items()
                if key not in {"values", "weights"}
            }
        else:
            raise ValueError("day pack support must be a weighted run or artifact mapping")
        block_key = (kind, name)
        if not block_keys or block_keys[-1] != block_key:
            block_keys.append(block_key)
            blocks.append([])
            block_offsets.append(0)
        batch_index = len(blocks) - 1
        offset = block_offsets[batch_index]
        descriptors.append(
            {
                "kind": kind,
                "name": name,
                "group": group,
                "artifact": artifact_core,
                "array_sha256": _support_array_sha256(run.values, run.weights),
                "offset": offset,
                "length": len(run.values),
                "batch_index": batch_index,
            }
        )
        blocks[batch_index].append((run.values, run.weights))
        block_offsets[batch_index] += len(run.values)
    metadata_pack = {
        key: value
        for key, value in pack.items()
        if key not in {"supports", "grouped_supports", "stock_supports"}
    }
    schema = pa.schema(
        (("values", pa.float64()), ("weights", pa.float64())),
        metadata={
            b"day_pack_file_schema_version": DAY_PACK_FILE_SCHEMA_VERSION.encode(),
            b"day_pack_metadata": _canonical_bytes(metadata_pack),
            b"support_descriptors": _canonical_bytes(descriptors),
        },
    )
    options = pa_ipc.IpcWriteOptions(compression="zstd", use_threads=True)
    with pa.OSFile(str(path), "wb") as sink:
        with pa_ipc.new_file(sink, schema, options=options) as writer:
            for arrays in blocks:
                values = (
                    np.concatenate([item[0] for item in arrays])
                    if arrays
                    else np.empty(0, dtype=np.float64)
                )
                weights = (
                    np.concatenate([item[1] for item in arrays])
                    if arrays
                    else np.empty(0, dtype=np.float64)
                )
                writer.write_batch(
                    pa.record_batch(
                        [pa.array(values), pa.array(weights)], schema=schema
                    )
                )


def _sha256_file(path: Path) -> str:
    publication = _object_publication_for(path)
    if publication is not None:
        return publication.readback_sha256(path)
    from algobench.formal_f40_stages import file_sha256
    return file_sha256(path, release_cache=path.stat().st_size >= 8 * 1024**2)


def _read_day_pack_arrow(path: Path, *, materialize: bool) -> dict[str, object]:
    with pa.memory_map(str(path), "r") as source:
        reader = pa_ipc.open_file(source)
        metadata = reader.schema.metadata or {}
        if metadata.get(b"day_pack_file_schema_version", b"").decode() != DAY_PACK_FILE_SCHEMA_VERSION:
            raise ValueError("day pack file schema mismatch")
        pack = json.loads(metadata[b"day_pack_metadata"])
        descriptors = json.loads(metadata[b"support_descriptors"])
        expected_batches = 1 + max(
            (int(descriptor["batch_index"]) for descriptor in descriptors),
            default=-1,
        )
        if reader.num_record_batches != expected_batches:
            raise ValueError("day pack support block count mismatch")
        supports: dict[str, object] = {}
        grouped: dict[str, dict[str, object]] = {}
        stock_supports: dict[str, dict[str, object]] = {}
        cursors = [0] * expected_batches
        batches: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        for descriptor in descriptors:
            batch_index = int(descriptor["batch_index"])
            if not 0 <= batch_index < expected_batches:
                raise ValueError("day pack support batch index is invalid")
            if batch_index not in batches:
                batch = reader.get_batch(batch_index)
                batches[batch_index] = (
                    batch.column(0).to_numpy(zero_copy_only=False),
                    batch.column(1).to_numpy(zero_copy_only=False),
                )
            packed_values, packed_weights = batches[batch_index]
            offset = int(descriptor["offset"])
            length = int(descriptor["length"])
            if (
                offset != cursors[batch_index]
                or length < 0
                or offset + length > len(packed_values)
            ):
                raise ValueError("day pack support offsets are invalid")
            values = packed_values[offset : offset + length]
            weights = packed_weights[offset : offset + length]
            cursors[batch_index] += length
            if _support_array_sha256(values, weights) != descriptor["array_sha256"]:
                raise ValueError("day pack support array hash mismatch")
            artifact_core = descriptor["artifact"]
            eligible = int(artifact_core["eligible_observations"])
            WeightedSupportRun(values, weights, eligible)
            if not materialize:
                continue
            if "content_sha256" in artifact_core:
                artifact = {
                    **artifact_core,
                    "values": values.tolist(),
                    "weights": weights.tolist(),
                }
                WeightedSupportRun.from_artifact(artifact)
            else:
                artifact = WeightedSupportRun(
                    values, weights, eligible
                ).to_artifact(weight_level=str(artifact_core["weight_level"]))
            name = str(descriptor["name"])
            if descriptor["kind"] == "support":
                supports[name] = artifact
            elif descriptor["kind"] == "grouped":
                grouped.setdefault(name, {})[str(descriptor["group"])] = artifact
            elif descriptor["kind"] == "stock":
                stock_supports.setdefault(name, {})[
                    str(descriptor["group"])
                ] = artifact
            else:
                raise ValueError("unknown day pack support kind")
        if any(
            cursors[index] != len(values) or len(values) != len(weights)
            for index, (values, weights) in batches.items()
        ):
            raise ValueError("day pack contains unclaimed packed support values")
    if materialize:
        pack["supports"] = supports
        pack["grouped_supports"] = grouped
        pack["stock_supports"] = stock_supports
    return pack


def commit_day_pack(
    pack: Mapping[str, object], *, output_root: Path, scratch_root: Path,
    f40_sources_future=None, timings=None,
) -> DailyArtifactPaths:
    day = str(pack["date"])
    paths = daily_artifact_paths(output_root, day)
    publication = _object_publication_for(paths.pack_path)
    if publication is None:
        paths.pack_path.parent.mkdir(parents=True, exist_ok=True)
    pending_root = scratch_root / "pending"
    pending_root.mkdir(parents=True, exist_ok=True)
    temporary = pending_root / f"{day}-{os.getpid()}-{time.monotonic_ns()}.arrow"
    published_pending = paths.pack_path.with_name(f".{temporary.name}.pending")
    try:
        _write_day_pack_arrow(pack, temporary)
        digest = _sha256_file(temporary)
        size = temporary.stat().st_size
        if publication is not None:
            publish_file(temporary, paths.pack_path, expected_sha256=digest,
                object_publication=publication, prepare_parent=False)
        else:
            try:
                os.replace(temporary, paths.pack_path)
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
                with temporary.open("rb") as source, published_pending.open("xb") as target:
                    shutil.copyfileobj(source, target, length=1024 * 1024)
                    target.flush()
                    os.fsync(target.fileno())
                if published_pending.stat().st_size != size or _sha256_file(published_pending) != digest:
                    raise RuntimeError("staged day pack failed hash verification")
                os.replace(published_pending, paths.pack_path)
    finally:
        temporary.unlink(missing_ok=True)
        if publication is None:
            published_pending.unlink(missing_ok=True)
    if publication is None and _sha256_file(paths.pack_path) != digest:
        raise RuntimeError("published day pack failed hash verification")
    receipt = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        **_resume_identity(pack),
        "pack_sha256": digest,
        "pack_bytes": size,
    }
    if pack.get('calibration_lineage'):
        receipt['calibration_lineage'] = pack['calibration_lineage']
    if f40_sources_future is not None:
        waiting = time.perf_counter()
        source_hash = f40_sources_future.result()
        if not isinstance(source_hash, str) or not re.fullmatch(r'[0-9a-f]{64}', source_hash):
            raise ValueError('F40 publication must provide its verified manifest SHA-256')
        receipt['f40_sources_sha256'] = source_hash
        if timings is not None:
            timings['f40_publication_remaining_wait_seconds'] = time.perf_counter() - waiting
    binding = time.perf_counter()
    atomic_write_json(paths.receipt_path, receipt)
    if timings is not None:
        timings['receipt_bind_seconds'] = time.perf_counter() - binding
    return paths


def load_reusable_day_pack(
    pack_path: Path,
    receipt_path: Path,
    *,
    expected_identity: Mapping[str, object],
    materialize: bool = True,
) -> dict[str, object] | None:
    from algobench.formal_artifact_retirement import require_historical_artifact
    require_historical_artifact(pack_path)
    try:
        publication = _object_publication_for(pack_path)
        receipt = (publication.read_json(receipt_path) if publication is not None
                   else json.loads(receipt_path.read_text(encoding="utf-8")))
        if receipt.get("schema_version") != RECEIPT_SCHEMA_VERSION:
            return None
        if publication is not None:
            with tempfile.TemporaryDirectory(prefix="structural-pack-read-") as staging:
                local = Path(staging) / "day_pack.arrow"
                publication.stage_verified(pack_path, local,
                    expected_sha256=receipt.get("pack_sha256"), maximum_bytes=512 * 1024**2)
                pack = _read_day_pack_arrow(local, materialize=materialize)
        else:
            if _sha256_file(pack_path) != receipt.get("pack_sha256"):
                return None
            from algobench.formal_f40_stages import _archive_reader
            with _archive_reader(pack_path):
                pack = _read_day_pack_arrow(pack_path, materialize=materialize)
        if any(receipt.get(key) != value for key, value in expected_identity.items()):
            return None
        if any(pack.get(key) != value for key, value in expected_identity.items()):
            return None
        return pack
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def _prepare_f40_day_sources(source_root: Path, manifest_path: Path, manifest: Mapping[str, object], *, streaming_archive=None) -> Path:
    from algobench.formal_f40_stages import archive_f40_sources, validate_f40_sources
    archive = (streaming_archive.finish(manifest['sources']) if streaming_archive is not None else
        archive_f40_sources(source_root, manifest_path.with_name("f40_sources.tar"), manifest["sources"], compression="zstd"))
    atomic_write_json(manifest_path, {**manifest, "archive": archive})
    if streaming_archive is not None:
        from algobench.formal_f40_stages import SOURCE_SCHEMA
        atomic_write_json(manifest_path.with_name('f40_source_validation.json'), dict(
            schema_version=SOURCE_SCHEMA, manifest_sha256=_sha256_file(manifest_path), content_validated=True))
    validate_f40_sources(manifest_path, validation_workers=8)
    if streaming_archive is not None:
        streaming_archive.cleanup_sources()
    return manifest_path


def _persist_f40_day_sources(local_manifest: Path, manifest_path: Path, *, prepublished_archive=False) -> str:
    from algobench.formal_f40_stages import SOURCE_SCHEMA, validate_f40_sources
    manifest = json.loads(local_manifest.read_text(encoding="utf-8"))
    validation = json.loads(local_manifest.with_name("f40_source_validation.json").read_text(encoding="utf-8"))
    source_hash = _sha256_file(local_manifest)
    if validation != {"schema_version": SOURCE_SCHEMA, "manifest_sha256": source_hash, "content_validated": True}:
        raise ValueError("F40 local publication proof differs from its manifest")
    source = local_manifest.with_name(manifest["archive"]["file"])
    archive = manifest_path.with_name("f40_sources.tar")
    pending = archive.with_suffix(".pending")
    publication = _object_publication_for(archive)
    try:
        if publication is not None:
            components = (
                (source, archive, manifest["archive"]["sha256"]),
                (local_manifest, manifest_path, source_hash),
                (local_manifest.with_name("f40_source_validation.json"),
                 manifest_path.with_name("f40_source_validation.json"),
                 _sha256_file(local_manifest.with_name("f40_source_validation.json"))),
            )
            with ThreadPoolExecutor(max_workers=len(components)) as uploads:
                if prepublished_archive:
                    def verify_archive():
                        if publication.readback_sha256(archive) != manifest['archive']['sha256']:
                            raise ValueError('streamed F40 archive persistent readback differs')
                    verification = uploads.submit(verify_archive)
                    components = components[1:]
                else:
                    verification = None
                futures = [uploads.submit(publish_file, original, target, expected_sha256=digest,
                    object_publication=publication, prepare_parent=False) for original, target, digest in components]
                for future in futures:
                    future.result()
                if verification is not None:
                    verification.result()
        else:
            if prepublished_archive:
                raise ValueError('streamed F40 publication requires an object publisher')
            shutil.copyfile(source, pending)
            if pending.stat().st_size != manifest["archive"]["bytes"] or _sha256_file(pending) != manifest["archive"]["sha256"]:
                raise ValueError("persisted F40 archive hash mismatch")
            os.replace(pending, archive)
            atomic_write_json(manifest_path, manifest)
            if _sha256_file(manifest_path) != source_hash:
                raise ValueError("persisted F40 manifest hash mismatch")
            atomic_write_json(manifest_path.with_name("f40_source_validation.json"), validation)
            validate_f40_sources(manifest_path)
    finally:
        if publication is None:
            pending.unlink(missing_ok=True)
    for path in (source, local_manifest, local_manifest.with_name("f40_source_validation.json")):
        path.unlink()
    local_manifest.parent.rmdir()
    return source_hash


def commit_day_artifacts(pack_factory, *, output_root: Path, scratch_root: Path,
                         f40_source_root: Path | None = None, f40_manifest=None, timings=None, streaming_archive=None):
    """Prepare independent day artifacts concurrently and publish verified bytes."""
    measured = {} if timings is None else timings
    with ThreadPoolExecutor(max_workers=1) as preparation:
        future = None
        if f40_source_root is not None:
            manifest_path = daily_artifact_paths(output_root, str(f40_manifest["date"])).pack_path.with_name("f40_sources.json")
            if _object_publication_for(manifest_path) is None:
                manifest_path.parent.mkdir(parents=True, exist_ok=True)
            local_manifest = f40_source_root.parent / "f40_publication" / "f40_sources.json"
            if (streaming_archive is not None and streaming_archive.publication is not None
                    and Path(streaming_archive.target) != manifest_path.with_name('f40_sources.tar')):
                raise ValueError('streamed F40 target differs from its owning day')
            def publish_facts():
                mark = time.perf_counter()
                options = dict(streaming_archive=streaming_archive) if streaming_archive is not None else {}
                prepared = _prepare_f40_day_sources(f40_source_root, local_manifest, f40_manifest, **options)
                measured["f40_prepare_seconds"] = time.perf_counter() - mark
                if streaming_archive is not None:
                    measured.update(streaming_archive.telemetry)
                mark = time.perf_counter()
                source_hash = _persist_f40_day_sources(prepared, manifest_path,
                    prepublished_archive=streaming_archive is not None and streaming_archive.publication is not None)
                measured["f40_persistent_commit_seconds"] = time.perf_counter() - mark
                return source_hash
            future = preparation.submit(publish_facts)
        mark = time.perf_counter()
        pack = pack_factory()
        measured["support_merge_seconds"] = time.perf_counter() - mark
        mark = time.perf_counter()
        paths = commit_day_pack(pack, output_root=output_root, scratch_root=scratch_root,
            f40_sources_future=future, timings=measured)
        measured["day_pack_commit_seconds"] = time.perf_counter() - mark
    return pack, paths


def audit_scratch_files(scratch_root: Path) -> dict[str, object]:
    root = scratch_root.resolve()
    rows = [
        {"path": str(path.relative_to(root)), "bytes": path.stat().st_size}
        for path in sorted(root.rglob("*"))
        if path.is_file()
    ]
    allowed = {
        "scheduler_manifest.jsonl",
        "scheduler_manifest.failures.jsonl",
        "scheduler_progress.jsonl",
        ".scheduler_manifest.jsonl.lock",
        ".scheduler_manifest.failures.jsonl.lock",
        ".scheduler_progress.jsonl.lock",
    }
    orphans = [row["path"] for row in rows if Path(str(row["path"])).name not in allowed]
    return {
        "schema_version": "open5m-structural-calibration-scratch-inventory-v2",
        "scratch_root": str(root),
        "file_count": len(rows),
        "total_bytes": sum(int(row["bytes"]) for row in rows),
        "orphan_files": orphans,
        "files": rows,
    }


def cleanup_completed_scheduler_checkpoint(scratch_root: Path) -> None:
    (scratch_root.resolve() / "scheduler_progress.checkpoint.json").unlink(
        missing_ok=True
    )


def _git_revision() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
    ).strip()


def _load_raw_config(path: Path) -> Mapping[str, object]:
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise ValueError("configuration root must be a mapping")
    return value


def calibration_config_identity(path):
    """Bind scientific settings independently of the separately pinned gap registry."""
    raw = _load_raw_config(Path(path))
    from algobench.replay_options import CUTOFF_REPLAY
    if raw.get('structural_calibration', {}).get('replay_version') != CUTOFF_REPLAY:
        return _sha256_file(Path(path))
    section = dict(raw['structural_calibration'])
    section.pop('source_gap_registry', None)
    section.pop('bbo_whole_day_actions', None)
    return _sha256_json({**raw, 'structural_calibration': section})


def uses_f40_sources(config):
    section = config["structural_calibration"]
    groups = section.get("parameter_groups")
    return bool(section.get("f40_staged_calibration") and
                (groups is None or {"f40_matching_gates", "lambda40"}.intersection(groups)))


def collection_scheduler_settings(resources):
    from snapshot.scheduler import SchedulerSettings
    memory_budget = int(os.environ.get('SIRUI_STRUCTURAL_DAY_MEMORY_BUDGET_BYTES',
        resources.get('streaming_memory_budget_bytes', 0)))
    parser_threads = int(os.environ.get('SIRUI_STRUCTURAL_PARSER_THREADS',
        resources['parser_threads_per_stream']))
    compute_workers = int(resources['compute_workers'])
    if 'SIRUI_STRUCTURAL_PARSER_THREADS' in os.environ:
        capacity = int(os.environ.get('SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY', '16'))
        if (not os.environ.get('SIRUI_STRUCTURAL_CPU_SLOT_ROOT')
                or not 1 <= parser_threads <= 4 or not parser_threads < capacity <= 16):
            raise ValueError('parser allocation requires shared slots within the sixteen-core budget')
        compute_workers = capacity - parser_threads
    return SchedulerSettings.from_env(
        extract_workers=int(resources['extract_workers']),
        compute_workers=compute_workers,
        compute_queue_depth=int(resources['compute_queue_depth']),
        parser_threads_per_stream=parser_threads,
        materialized_day_limit=int(resources['materialized_day_limit']),
        worker_internal_threads=int(resources['worker_internal_threads']),
        streaming_compute_workers_after_extraction=int(resources.get('compute_workers_after_extraction', resources['compute_workers'])),
        streaming_memory_budget_bytes=memory_budget,
        streaming_memory_bytes_per_input_row=int(resources.get('streaming_memory_bytes_per_input_row', 0)))


def _write_progress(path: Path, **payload: object) -> None:
    atomic_write_json(path, {"updated_monotonic_ns": time.monotonic_ns(), **payload})


def _peak_rss_bytes() -> int:
    if resource is None:
        return 0
    value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return value if sys.platform == "darwin" else value * 1024


def hot_progress_root(output_root: Path, scratch_root: Path) -> Path:
    identity = hashlib.sha256(
        f"{output_root.resolve()}\0{scratch_root.resolve()}".encode("utf-8")
    ).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / "sirui-open5m-structural-calibration" / identity


def _decode_support(value: object) -> WeightedSupportRun:
    if isinstance(value, WeightedSupportRun):
        return value
    if not isinstance(value, Mapping):
        raise ValueError("worker support must be a weighted run or artifact mapping")
    return WeightedSupportRun.from_artifact(value)


def merge_worker_payloads(
    payloads: Sequence[Mapping[str, object]],
    *,
    day: str,
    identity: Mapping[str, object],
    expected_stock_days: int,
    no_evidence_codes: Sequence[str],
    metadata_by_code: Mapping[str, StockMetadata] | None = None,
    active_groups: Sequence[str] | None = None,
    feature_scope_identity: Mapping[str, str] | None = None,
    replay_options=None,
    source_gap_registry=None,
) -> dict[str, object]:
    from algobench.formal_calibration_scope import validated_parameter_groups, PARAMETER_SUPPORTS
    groups = validated_parameter_groups(active_groups)
    all_ordered = sorted(payloads, key=lambda row: str(row["code"]))
    gap_rows = [row for row in all_ordered if row.get('status') == 'data_source_gap_unavailable']
    ordered = [row for row in all_ordered if row.get('status') != 'data_source_gap_unavailable']
    codes = [str(row["code"]).zfill(6) for row in ordered]
    if len(codes) != len(set(codes)):
        raise ValueError("worker payloads contain duplicate stock-days")
    support_ids = tuple(name for name in SUPPORT_IDS if ordered and name in ordered[0]["supports"])
    if any(set(row["supports"]) != set(support_ids) for row in ordered):
        raise ValueError("worker support inventories differ")
    worker_lineage = None
    if active_groups is not None:
        from algobench.replay_options import DEFAULT_REPLAY_OPTIONS
        replay_options = replay_options or DEFAULT_REPLAY_OPTIONS
        from algobench.formal_structural_calibration import F40_STAGED_SUPPORT_IDS
        allowed = {support for group in groups for support in PARAMETER_SUPPORTS[group]}
        if set(support_ids) not in (allowed, allowed - set(F40_STAGED_SUPPORT_IDS),
                                  (allowed - set(F40_STAGED_SUPPORT_IDS)) | {"f40.episode_gap_seconds", "f40.episode_gap_events"}):
            raise ValueError("worker supports differ from active groups")
        if not feature_scope_identity:
            raise ValueError("worker lineage requires a frozen feature scope")
        worker_lineage = []
        for row in ordered:
            lineage = row.get("calibration_lineage", {})
            if (lineage.get("replay_options") != replay_options.metadata()
                    or lineage.get("trade_price_source") != "execution-v1"
                    or lineage.get("active_groups") != list(groups)
                    or lineage.get("evidence_window") != "[09:30:00,09:35:00)"):
                raise ValueError("worker current replay calibration provenance differs")
            worker_lineage.append({"code": str(row["code"]).zfill(6), **lineage})
        worker_lineage.extend({'code': str(row['code']).zfill(6), **row['calibration_lineage']} for row in gap_rows)
    elif gap_rows:
        raise ValueError('source gaps require explicit corrected calibration provenance')
    all_codes = [str(row['code']).zfill(6) for row in all_ordered] + list(no_evidence_codes)
    if len(set(all_codes)) != len(all_codes) or len(all_codes) != expected_stock_days:
        raise ValueError('structural worker population is incomplete or overlaps')
    support_runs = {
        support_id: tuple(
            _decode_support(row["supports"][support_id]) for row in ordered
        )
        for support_id in support_ids
    }
    grouped_ids = tuple(name for name in GROUPED_SUPPORT_IDS if name in support_ids)
    grouped_runs: dict[str, dict[str, tuple[WeightedSupportRun, ...]]] = {}
    for support_id in grouped_ids:
        by_group: dict[str, list[WeightedSupportRun]] = {}
        for row in ordered:
            raw = row.get("grouped_supports", {}).get(support_id, {})
            for key, artifact in raw.items():
                by_group.setdefault(str(key), []).append(_decode_support(artifact))
        grouped_runs[support_id] = {
            key: tuple(runs) for key, runs in sorted(by_group.items())
        }

    jobs = [
        ("support", support_id, "", runs)
        for support_id, runs in support_runs.items()
    ] + [
        ("grouped", support_id, key, runs)
        for support_id, by_group in grouped_runs.items()
        for key, runs in by_group.items()
    ]

    def merge_job(job):
        kind, support_id, key, runs = job
        return kind, support_id, key, merge_equal_stock_days(runs)

    merge_workers = min(8, max(1, len(jobs)))
    with ThreadPoolExecutor(max_workers=merge_workers) as executor:
        merged_jobs = list(executor.map(merge_job, jobs))
    merged_by_key = {
        (kind, support_id, key): run
        for kind, support_id, key, run in merged_jobs
    }
    supports: dict[str, object] = {
        support_id: merged_by_key[("support", support_id, "")]
        for support_id in support_ids
    }
    coverage: dict[str, object] = {}
    for support_id in support_ids:
        runs = support_runs[support_id]
        merged = supports[support_id]
        coverage[support_id] = {
            "collector_status": "complete",
            "eligible_stock_days": sum(run.eligible_observations > 0 for run in runs),
            "eligible_observations": sum(run.eligible_observations for run in runs),
            "missing_stock_days": expected_stock_days
            - sum(run.eligible_observations > 0 for run in runs),
            "empty_fail_closed": merged.eligible_observations == 0,
        }
    grouped: dict[str, object] = {
        support_id: {
            key: merged_by_key[("grouped", support_id, key)]
            for key in grouped_runs[support_id]
        }
        for support_id in grouped_ids
    }
    stock_supports: dict[str, dict[str, WeightedSupportRun]] = {}
    for support_id in grouped_ids:
        stocks: dict[str, WeightedSupportRun] = {}
        for row in ordered:
            run = _decode_support(row["supports"][support_id])
            if run.eligible_observations > 0:
                stocks[str(row["code"]).zfill(6)] = run
        stock_supports[support_id] = stocks
    if metadata_by_code is not None:
        metadata_source = metadata_by_code
    else:
        metadata_source: dict[str, StockMetadata] = {}
        for row in ordered:
            raw_metadata = row.get("metadata")
            if isinstance(raw_metadata, Mapping):
                if str(row['code']).zfill(6).startswith('6') and (
                    raw_metadata.get('exchange') != 'XSHG'
                    or raw_metadata.get('board') not in ('Main','STAR')
                    or raw_metadata.get('liquidity') != 'global'
                ):
                    raise ValueError('XSHG structural metadata exchange/board/liquidity contract differs')
                metadata = StockMetadata(
                    str(raw_metadata["exchange"]),
                    str(raw_metadata["board"]),
                    str(raw_metadata["liquidity"]),
                )
            else:
                if str(row['code']).zfill(6).startswith('6'):
                    raise ValueError('XSHG structural input requires explicit stock metadata')
                grouped_keys = sorted(
                    {
                        str(key)
                        for support_id in grouped_ids
                        for key in row.get("grouped_supports", {})
                        .get(support_id, {})
                    }
                )
                parts = grouped_keys[0].split("|") if grouped_keys else []
                metadata = (
                    StockMetadata(*parts)
                    if len(parts) == 3
                    else StockMetadata("XSHE", "unknown", "global")
                )
            metadata_source[str(row["code"]).zfill(6)] = metadata
    stock_metadata = {
        str(code).zfill(6): {
            "exchange": metadata.exchange,
            "board": metadata.board,
            "liquidity": metadata.liquidity,
        }
        for code, metadata in sorted(metadata_source.items())
    }
    row_totals = {
        name: sum(int(row["rows"][name]) for row in ordered)
        for name in ("order", "trade", "cancel", "events")
    }
    result = {
        "schema_version": DAY_PACK_SCHEMA_VERSION,
        **dict(identity),
        "date": day,
        "business_revision": identity["business_revision"],
        "parameter_groups": list(groups),
        "supports": supports,
        "grouped_supports": grouped,
        "stock_supports": stock_supports,
        "stock_metadata": stock_metadata,
        "coverage": coverage,
        "stock_day_count": expected_stock_days,
        "evidence_stock_day_count": len(ordered),
        "no_evidence_codes": list(no_evidence_codes),
        "data_source_gap_stock_days": len(gap_rows),
        "data_source_gaps": [row['source_gap'] for row in gap_rows],
        "rows": row_totals,
    }
    if worker_lineage is not None:
        from algobench.formal_calibration_lineage import reduce_worker_replay_lineages
        summary = reduce_worker_replay_lineages(worker_lineage, feature_scope_identity=dict(feature_scope_identity), active_groups=groups,
            replay_options=replay_options, source_gap_registry=source_gap_registry)
        if replay_options.cutoff_truncation is not None:
            from run_open5m_kernel_campaign import validate_v7_date_exceptions
            validate_v7_date_exceptions(day, summary)
        result.update(calibration_lineage={"schema_version": "corrected-344-worker-lineage-v1", **summary},
                      active_parameter_groups=list(groups))
        repaired = [row['registered_source_gap_strict_validation'] for row in ordered
                    if row.get('registered_source_gap_strict_validation')]
        if repaired:
            result['registered_source_gap_strict_validations'] = repaired
    return result


def _metadata(universe) -> dict[str, StockMetadata]:
    result: dict[str, StockMetadata] = {}
    for row in universe.to_dict("records"):
        code = str(row["code"]).zfill(6)
        if code.startswith('6') or row.get('exchange') == 'XSHG':
            from algobench.sse_stage1_metadata import strict_xshg_fields
            value = StockMetadata(*strict_xshg_fields(row))
            if code in result and result[code] != value:
                raise ValueError('XSHG board history requires date-specific metadata')
            result[code] = value
            continue
        board = str(row.get("board_type") or ("ChiNext" if code.startswith("3") else "Main"))
        bucket = str(row.get("liquidity_bucket") or "global")
        result[code] = StockMetadata(str(row.get("exchange") or "XSHE"), board, bucket)
    return result


def load_calibration_kernels(path, *, bounded_sha256=None, day=None):
    from algobench.formal_grouped_kernel_parameters import TABLE_REFERENCE_SCHEMA, table_from_reference
    from algobench.formal_structural_binding import validate_kernel_bundle
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    if path is None:
        if bounded_sha256 is not None:
            raise ValueError("bounded kernel requires its file")
        return StructuralCalibrationParameters(), None
    path = Path(path).resolve()
    publication = _object_publication_for(path)
    if publication is None:
        raw = path.read_bytes()
        document, digest = json.loads(raw), hashlib.sha256(raw).hexdigest()
    else:
        document, digest = publication.read_json(path, with_sha256=True)
    identity = {"path": str(path), "sha256": digest}
    if bounded_sha256 is not None:
        from algobench.formal_runtime_corrected344 import validate_bounded_kernel
        if bounded_sha256 != digest or day not in document.get("dates", []):
            raise ValueError("bounded kernel file hash or requested date differs")
        scales = validate_bounded_kernel(document)
        identity["timing_only"] = True
    elif document.get("schema_version") == TABLE_REFERENCE_SCHEMA:
        table_from_reference(document)
        return StructuralCalibrationParameters(), {**identity, "parameter_table": document}
    else:
        scales = validate_kernel_bundle(document)
    return StructuralCalibrationParameters(**scales), identity


def bind_calibration_dependencies(identity, kernel_path=None, reuse_root=None):
    dependencies = {}
    if kernel_path is not None:
        dependencies["kernel_sha256"] = _sha256_file(Path(kernel_path))
    if reuse_root is not None:
        dependencies["depth_bundle_sha256"] = _sha256_file(Path(reuse_root) / "calibration_bundle.json")
    if dependencies:
        identity["calculation_contract_hash"] = _sha256_json({"collector": identity["calculation_contract_hash"], **dependencies})
    return identity


def calibration_contract_hash(config=None):
    from algobench.formal_parameter_contracts import PARAMETER_CONTRACTS, PARAMETER_EXECUTION_CONTRACT
    contract = {"schema_version": RUN_SCHEMA_VERSION, "parameter_groups": list(PARAMETER_GROUP_IDS),
        "supports": list(SUPPORT_IDS), "window": ["09:30:00", "09:35:00"],
        "statistics_schema_version": STATISTICS_SCHEMA_VERSION, "parameter_contracts": PARAMETER_CONTRACTS,
        "execution_contract": PARAMETER_EXECUTION_CONTRACT}
    if config is not None:
        from algobench.formal_calibration_scope import configured_parameter_groups, corrected344_scope_identity, PARAMETER_SUPPORTS
        groups = configured_parameter_groups(config)
        scope = corrected344_scope_identity(config)
        if scope is not None:
            from algobench.formal_calibration_source_gaps import calibration_replay_context
            replay_options, registry = calibration_replay_context(json.dumps(config, sort_keys=True))
            from algobench.formal_calibration_lineage import scientific_code_identity
            contract.update(schema_version=config["structural_calibration"]["schema_version"],
                            parameter_groups=list(groups), feature_scope_identity=scope,
                            supports=[support for group in groups for support in PARAMETER_SUPPORTS[group]],
                            parameter_contracts={group: PARAMETER_CONTRACTS[group] for group in groups},
                            scientific_code_sha256=scientific_code_identity()["content_sha256"],
                            replay_options=replay_options.metadata())
    return _sha256_json(contract)


def structural_query_plan(day, codes, columns_by_table):
    from snapshot.query_plan import QueryPlan
    from snapshot.io import validate_codes
    requested = os.environ.get('SIRUI_STRUCTURAL_RANGE_PRIORITY_CODES', '')
    priorities = validate_codes(tuple(requested.split(','))) if requested else ()

    return QueryPlan.for_research(
        day, codes, tables=("order", "trade", "cancel"),
        data_time_upper_bound=f"{day} 09:35:00",
        columns_by_table=columns_by_table,
        range_priority_codes=tuple(code for code in priorities if code in codes),
    )


def structural_streaming_loader(plan, *, on_source_complete=None, **kwargs):
    from contextlib import ExitStack
    from snapshot.replay.inputs import iter_channel_closed_inputs
    root = os.environ.get('SIRUI_STRUCTURAL_CPU_SLOT_ROOT')
    from algobench.formal_parallel_structural_pairs import structural_extraction_slots
    capacity = int(os.environ.get('SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY', '12'))
    early_limit = int(os.environ.get('SIRUI_STRUCTURAL_EARLY_ROW_LIMIT', '3000001'))
    with ExitStack() as admission:
        admission.enter_context(structural_extraction_slots(root, capacity=capacity,
            parser_threads=int(kwargs.get('arrow_threads') or 4)))
        def source_complete(day):
            if on_source_complete is not None:
                admission.close()
                on_source_complete(day)
        yield from iter_channel_closed_inputs(plan, overlap_preparation=True, early_row_limit=early_limit,
            early_witness_policy='observed', on_source_complete=source_complete, **kwargs)


def validate_depth_reuse_source(root):
    root = Path(root).resolve()
    bundle_path = root / "calibration_bundle.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    acceptance = json.loads((root / "final_acceptance.json").read_text(encoding="utf-8"))
    from algobench.formal_structural_binding import SELECTED_DATES_SHA256
    if acceptance.get("passed") is not True or bundle.get("selected_dates_sha256") != SELECTED_DATES_SHA256:
        raise ValueError("depth reuse requires the accepted authorized 200-date source")
    numerical_revision = bundle.get("numerical_kernel_revision", bundle.get("r29_numerical_kernel_revision"))
    if numerical_revision != "f983496e0f60ae4045495ee386692ae54a0fae06":
        raise ValueError("depth source observation implementation has not been audited")
    if acceptance.get("bundle_sha256") != _sha256_file(bundle_path):
        raise ValueError("depth source accepted bundle hash mismatch")
    return bundle, numerical_revision


def reuse_depth_day_supports(pack, root):
    """Reuse audited depth observations without replaying their collectors."""
    from build_open5m_selected_date_calibration_result import _selected_runs
    root = Path(root).resolve()
    bundle_path = root / "calibration_bundle.json"
    bundle, numerical_revision = validate_depth_reuse_source(root)
    manifest_path = root / "daily_supports/manifest.json"
    if bundle["daily_manifest_sha256"] != _sha256_file(manifest_path):
        raise ValueError("depth source manifest hash mismatch")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entry = next(row for row in manifest["files"] if row["date"] == pack["date"])
    source_path = root / "daily_supports" / f"date={pack['date']}" / "day_pack.arrow"
    if _sha256_file(source_path) != entry["sha256"]:
        raise ValueError("depth source pack hash mismatch")
    reused_ids = ("z12.bid_top5_depth", "z12.ask_top5_depth")
    for name in reused_ids:
        old, runs = _selected_runs(source_path, name, kinds=("support", "grouped", "stock"))
        for key in ("date", "universe_hash", "stock_metadata", "stock_day_count", "evidence_stock_day_count", "rows"):
            if old[key] != pack[key]:
                raise ValueError(f"depth reuse input identity differs: {key}")
        if sorted(old["no_evidence_codes"]) != sorted(pack["no_evidence_codes"]):
            raise ValueError("depth reuse evidence coverage differs")
        selected = [run for kind, _, run in runs if kind == "support"]
        if len(selected) != 1 or selected[0].eligible_observations <= 0:
            raise ValueError("depth source support is incomplete")
        pack["supports"][name] = selected[0]
        pack["grouped_supports"][name] = {group: run for kind, group, run in runs if kind == "grouped"}
        pack["stock_supports"][name] = {group: run for kind, group, run in runs if kind == "stock"}
        pack["coverage"][name] = old["coverage"][name]
    pack["reused_supports"] = {"support_ids": list(reused_ids), "source_revision": old["business_revision"],
        "source_numerical_revision": numerical_revision, "source_path": str(source_path),
        "source_sha256": entry["sha256"], "bundle_sha256": _sha256_file(bundle_path),
        "observation_contract": "causal_prestate_positive_depth_equal_stock_day_v1"}


def _run(args: argparse.Namespace, raw_config: Mapping[str, object], started: float, *, streaming_loader=None) -> None:
    if ("shared_compute_slots" in raw_config["structural_calibration"]["resource"]
            or raw_config["structural_calibration"].get("feature_scope_identity")):
        from run_open5m_selected_date_calibration import validate_collection_resources
        validate_collection_resources(raw_config, 1)
    from algobench.config import load_config
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE
    from algobench.formal_real_data_calibration import (
        StructuralCalibrationConsumer,
        StructuralCalibrationWorker,
        initialize_structural_calibration_worker,
    )
    from algobench.formal_reference import load_formal_dates, load_formal_universe
    from algobench.paths import ensure_reuse_paths
    from snapshot.scheduler import DailyScheduler, SchedulerSettings

    setup_started = time.perf_counter()
    daily_output_root = getattr(args, "daily_output_root", None) or args.output_root
    cfg = load_config(args.config)
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    dates = tuple(load_formal_dates(cfg, start_date=args.date, end_date=args.date))
    if dates != (args.date,):
        raise ValueError("benchmark date is absent from the accepted trading calendar")
    universe = load_formal_universe(cfg, dates).copy()
    universe["date"] = universe["date"].astype(str)
    universe["code"] = universe["code"].astype(str).str.zfill(6)
    codes = tuple(sorted(universe["code"].unique()))
    if not codes:
        raise ValueError("benchmark universe is empty")
    universe_records = universe.sort_values(["date", "code"], kind="mergesort").to_dict("records")
    universe_hash = _sha256_json(universe_records)
    config_hash = calibration_config_identity(args.config)
    contract_hash = calibration_contract_hash(raw_config)
    identity = {
        "business_revision": args.expected_revision,
        "calculation_contract_hash": contract_hash,
        "config_hash": config_hash,
        "universe_hash": universe_hash,
        "input_fingerprint": _sha256_json({"date": args.date, "codes": list(codes)}),
        "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
    }
    bind_calibration_dependencies(identity, getattr(args, "kernel_bundle", None), getattr(args, "reuse_depth_root", None))
    args.output_root.mkdir(parents=True, exist_ok=True)
    args.scratch_root.mkdir(parents=True, exist_ok=True)
    _write_progress(args.progress_path, phase="scheduler_start", stock_days=len(codes))

    section = raw_config["structural_calibration"]
    capture_f40 = uses_f40_sources(raw_config)
    from algobench.formal_calibration_source_gaps import calibration_replay_context
    replay_options, source_gap_registry = calibration_replay_context(json.dumps(raw_config, sort_keys=True))
    resources = section["resource"]
    settings = collection_scheduler_settings(resources)
    kwargs: dict[str, object] = {}
    if os.name == "posix":
        import run_open5m_kernel_calibration_szse_history  # noqa: F401
    replay_kernel_compile_seconds = 0.0
    query_telemetry = []
    spec_path = REPO_ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    window_spec = load_formal_evaluation_specs(spec_path).factor_windows["open5m_v1"]
    metadata_by_code = _metadata(universe)
    parameters, kernel_identity = load_calibration_kernels(getattr(args, "kernel_bundle", None),
        bounded_sha256=getattr(args, "bounded_kernel_sha256", None), day=args.date)
    reuse_root = getattr(args, "reuse_depth_root", None)
    if reuse_root is not None:
        validate_depth_reuse_source(reuse_root)
    if section.get("frozen_kernel_required") and kernel_identity is None:
        raise ValueError("selected-date calibration requires an explicit frozen kernel bundle")
    pair_workers = int(os.environ.get('SIRUI_STRUCTURAL_PAIR_WORKERS', section.get('pair_cancel_workers', 1)))
    overlap_min_rows = int(os.environ.get('SIRUI_STRUCTURAL_OVERLAP_MIN_ROWS', '0'))
    if pair_workers > 1 and not os.environ.get("SIRUI_STRUCTURAL_CPU_SLOT_ROOT"):
        raise ValueError("parallel structural pairs require one shared CPU slot root across date runners")
    pair_build = getattr(args, "structural_native_build", None)
    if pair_build is not None:
        if not section.get("feature_scope_identity"):
            raise ValueError("native structural scoring requires a corrected 344 configuration")
        from algobench.formal_pair_native import current_native_library
        from run_open5m_kernel_calibration_szse_history import kernel_pair_execution
        pair_build = str(pair_build.resolve(strict=True))
        with kernel_pair_execution(pair_build):
            current_native_library()
    consumer = StructuralCalibrationConsumer(
        pair_native_build=pair_build,
        cfg=cfg,
        window_spec=window_spec,
        metadata_by_code=metadata_by_code,
        parameters=parameters,
        kernel_parameter_table=kernel_identity.get("parameter_table") if kernel_identity else None,
        reuse_depth_supports=reuse_root is not None,
        skip_r19_only_supports=bool(section.get("skip_r19_only_supports", False)),
        active_groups=(tuple(section["parameter_groups"]) if section.get("feature_scope_identity") else None),
        bbo_whole_day_actions=bool(section.get("bbo_whole_day_actions", False)),
        bbo_record_action_diagnostics=bool(section.get("bbo_record_action_diagnostics", False)),
        pair_cancel_workers=pair_workers,
        pair_overlap_min_rows=overlap_min_rows,
        pair_parallel_min_rows=int(os.environ.get('SIRUI_STRUCTURAL_PAIR_MIN_ROWS',
            section.get("pair_parallel_min_rows", 1_000_000))),
        pair_cpu_slot_root=(Path(os.environ["SIRUI_STRUCTURAL_CPU_SLOT_ROOT"]) if os.environ.get("SIRUI_STRUCTURAL_CPU_SLOT_ROOT") else None),
        f40_source_root=(hot_progress_root(args.output_root, args.scratch_root) / "f40_sources") if capture_f40 else None,
    )
    if os.name == "posix":
        kwargs["compute_executor_factory"] = partial(
            ProcessPoolExecutor,
            mp_context=multiprocessing.get_context("fork"),
            initializer=initialize_structural_calibration_worker,
            initargs=(consumer,),
        )
        handler = StructuralCalibrationWorker()
    else:
        handler = consumer
    from snapshot.native_doris_prepared import prepared_mysql_factory, prepared_mysql_identity
    prepared = prepared_mysql_identity(getattr(args,'prepared_mysql',None),
        expected_sha256=getattr(args,'prepared_mysql_sha256',None))
    transport = {}
    if prepared:
        if not section.get('feature_scope_identity'):
            raise ValueError('prepared Doris calibration requires the corrected bounded stock-page contract')
        transport['popen_factory'] = prepared_mysql_factory(prepared['path'],expected_sha256=prepared['sha256'])
    if section.get("feature_scope_identity"):
        kwargs["streaming_loader"] = partial(streaming_loader or structural_streaming_loader, **transport)
        ready_path = getattr(args, 'source_ready_path', None)
        if ready_path is not None:
            if streaming_loader is not None:
                raise ValueError('source-ready handoff requires the certified structural loader')
            def source_complete(day):
                if day != args.date:
                    raise ValueError('source-ready handoff date differs')
                atomic_write_json(ready_path, dict(date=day, native_source_complete=True))
            kwargs['streaming_loader'] = partial(structural_streaming_loader,
                on_source_complete=source_complete,**transport)
    scheduler = DailyScheduler(settings, telemetry_sink=lambda row: query_telemetry.append(asdict(row)), **kwargs)
    scheduler.register("open5m_structural_calibration_v2", handler)
    plan = structural_query_plan(args.date, codes, FORMAL_L2_COLUMNS_BY_TABLE)
    setup_seconds = time.perf_counter() - setup_started
    scheduler_started = time.perf_counter()
    hot_root = hot_progress_root(args.output_root, args.scratch_root)
    hot_root.mkdir(parents=True, exist_ok=False)
    streaming_archive = None
    if capture_f40 and os.environ.get('SIRUI_STRUCTURAL_STREAM_F40') == '1':
        from algobench.formal_f40_stages import StreamingF40Archive
        target = daily_artifact_paths(daily_output_root, args.date).pack_path.with_name('f40_sources.tar')
        publication = _object_publication_for(target)
        if (not section.get('f40_staged_calibration') or publication is None or consumer.pair_cpu_slot_root is None
                or int(os.environ.get('SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY','12')) < 2):
            raise ValueError('streaming F40 requires compact facts, object publication and shared CPU slots')
        streaming_archive = StreamingF40Archive(consumer.f40_source_root,
            hot_root / 'f40_publication' / 'f40_sources.tar', publication=publication,
            target=target, cpu_slots=consumer.pair_cpu_slot_root)
    try:
        run = scheduler.run(
            [plan],
            manifest_path=args.scratch_root / "scheduler_manifest.jsonl",
            progress_path=args.scratch_root / "scheduler_progress.jsonl",
            progress_hot_path=hot_root / "progress.jsonl",
            progress_checkpoint_interval_seconds=30.0,
        )
    finally:
        if streaming_archive is not None:
            streaming_archive.stop()
    cleanup_completed_scheduler_checkpoint(args.scratch_root)
    scheduler_seconds = time.perf_counter() - scheduler_started
    available, absent = partition_tasks(run.tasks, expected_codes_by_date={args.date: codes})
    payloads = [task.payload for task in available[args.date]]
    if any(not isinstance(payload, Mapping) for payload in payloads):
        raise ValueError("scheduler returned an invalid compact payload")

    f40_manifest = None
    if capture_f40:
        sources = [row["f40_source"] for row in payloads if row.get('status') != 'data_source_gap_unavailable']
        if any(source is None for source in sources):
            raise RuntimeError("F40 compact facts are missing for an evidence stock-day")
        f40_manifest = {
            "schema_version": "open5m-f40-daily-sources-v1", "business_revision": args.expected_revision,
            "date": args.date, "universe_hash": universe_hash, "expected_stock_days": len(codes),
            "no_evidence_codes": sorted(absent[args.date]), "sources": sorted(sources, key=lambda row: row["code"]),
        }
        if section.get("feature_scope_identity"):
            f40_manifest["calibration_identity"] = dict(calculation_contract_hash=contract_hash,
                kernel_source=kernel_identity, feature_scope_identity=section["feature_scope_identity"],
                replay_options=replay_options.metadata())
            from algobench.formal_calibration_lineage import reduce_worker_replay_lineages
            f40_manifest['calibration_lineage'] = reduce_worker_replay_lineages(
                [dict(code=row['code'], **row['calibration_lineage']) for row in payloads],
                feature_scope_identity=section['feature_scope_identity'], active_groups=consumer.active_groups,
                replay_options=replay_options, source_gap_registry=source_gap_registry)
            if source_gap_registry is not None:
                f40_manifest['source_gap_registry'] = dict(path=source_gap_registry['path'], sha256=source_gap_registry['sha256'])
                f40_manifest['data_source_gaps'] = [row['source_gap'] for row in payloads if row.get('status') == 'data_source_gap_unavailable']
                if f40_manifest['data_source_gaps']:
                    f40_manifest['calibration_identity']['source_gap_registry_sha256'] = source_gap_registry['sha256']
    def build_pack():
        pack = merge_worker_payloads(payloads, day=args.date, identity=identity,
            expected_stock_days=len(codes), no_evidence_codes=absent[args.date], metadata_by_code=metadata_by_code,
            active_groups=consumer.active_groups, feature_scope_identity=section.get("feature_scope_identity"),
            replay_options=replay_options, source_gap_registry=source_gap_registry)
        pack["kernel_source"] = kernel_identity
        if reuse_root is not None:
            reuse_depth_day_supports(pack, reuse_root)
        return pack
    merge_started = time.perf_counter()
    publication_steps = {}
    pack, paths = commit_day_artifacts(build_pack, output_root=daily_output_root, scratch_root=args.scratch_root,
        f40_source_root=(hot_root / "f40_sources") if f40_manifest is not None else None,
        f40_manifest=f40_manifest, timings=publication_steps, streaming_archive=streaming_archive)
    if any(hot_root.iterdir()):
        raise RuntimeError("scheduler left hot progress files behind")
    hot_root.rmdir()
    merge_write_seconds = time.perf_counter() - merge_started
    receipt = read_artifact_json(paths.receipt_path)
    if load_reusable_day_pack(
        paths.pack_path,
        paths.receipt_path,
        expected_identity={key: receipt[key] for key in RESUME_IDENTITY_FIELDS},
        materialize=False,
    ) is None:
        raise RuntimeError("day pack reread verification failed")
    manifest = {
        "schema_version": "open5m-structural-calibration-daily-manifest-v2",
        "dates": [args.date],
        "files": [
            {
                "date": args.date,
                "path": str(paths.pack_path),
                "receipt_path": str(paths.receipt_path),
                "sha256": receipt["pack_sha256"],
                "bytes": receipt["pack_bytes"],
            }
        ],
    }
    scratch = audit_scratch_files(args.scratch_root)
    empty = [name for name, row in pack["coverage"].items() if row["empty_fail_closed"]]
    correctness = {
        "schema_version": "open5m-structural-calibration-correctness-v2",
        "passed": not empty and not scratch["orphan_files"],
        "checks": {
            "collected_support_inventory": list(pack["supports"]),
            "f40_source_capture": capture_f40,
            "all_stock_days_accounted": len(payloads) + len(absent[args.date]) == len(codes),
            "all_required_supports_nonempty": not empty,
            "day_pack_verified": True,
            "scratch_has_no_orphans": not scratch["orphan_files"],
            "labels_or_returns_read": False,
            "synthetic_data_used": False,
        },
        "empty_fail_closed_supports": empty,
    }
    publish_control_records(((args.output_root / "daily_supports/manifest.json", manifest),
        (args.output_root / "scratch_inventory.json", scratch),
        (args.output_root / "business_correctness.json", correctness)))
    worker_seconds = sum(float(row["worker_seconds"]) for row in payloads)
    replay_seconds = sum(float(row["normalize_replay_seconds"]) for row in payloads)
    collect_seconds = sum(float(row["collect_seconds"]) for row in payloads)
    total = time.perf_counter() - started
    wall_limit = None if section.get("feature_scope_identity") else SINGLE_DAY_WALL_LIMIT_SECONDS
    summary = {
        "schema_version": "open5m-structural-calibration-run-summary-v2",
        "publication_step_seconds": publication_steps,
        "status": "complete",
        "business_exit_code": 0,
        "business_revision": args.expected_revision,
        "dates": [args.date],
        "universe_hash": universe_hash,
        "stock_days": len(codes),
        "evidence_stock_days": len(payloads) - pack.get('data_source_gap_stock_days', 0),
        "no_evidence_stock_days": len(absent[args.date]),
        "data_source_gap_stock_days": pack.get('data_source_gap_stock_days', 0),
        "data_source_gaps": pack.get('data_source_gaps', []),
        "calibration_lineage": pack.get('calibration_lineage'),
        "rows": pack["rows"],
        "execution_settings": dict(compute_workers=settings.compute_workers,
            streaming_compute_workers_after_extraction=settings.streaming_compute_workers_after_extraction,
            parser_threads=settings.parser_threads_per_stream,
            pair_cancel_workers=consumer.pair_cancel_workers,
            pair_parallel_min_rows=consumer.pair_parallel_min_rows,
            pair_overlap_min_rows=consumer.pair_overlap_min_rows,
            structural_cpu_slot_capacity=int(os.environ.get('SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY', '12')),
            range_priority_codes=list(plan.range_priority_codes),
            streaming_f40_archive=streaming_archive is not None,
            bbo_whole_day_actions=bool(section.get('bbo_whole_day_actions', False))),
        "stage_telemetry": {
            "setup_and_metadata_seconds": setup_seconds,
            "source_read_and_scheduler_seconds": scheduler_seconds,
            "replay_kernel_compile_seconds": replay_kernel_compile_seconds,
            "normalize_and_replay_worker_seconds": replay_seconds,
            "structural_collection_worker_seconds": collect_seconds,
            "all_worker_seconds": worker_seconds,
            "date_merge_and_write_seconds": merge_write_seconds,
        },
        "query_telemetry": query_telemetry,
        "business_command_wall_seconds": total,
        "single_day_wall_limit_seconds": wall_limit,
        "single_day_wall_pass": total <= wall_limit if wall_limit is not None else None,
        "peak_rss_bytes": _peak_rss_bytes(),
        "return_labels_read": False,
        "synthetic_data_used": False,
    }
    atomic_write_json(args.output_root / "run_summary.json", summary)
    _write_progress(args.progress_path, phase="complete", business_command_wall_seconds=total)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--kernel-bundle", type=Path)
    parser.add_argument("--structural-native-build", type=Path)
    parser.add_argument("--prepared-mysql", type=Path)
    parser.add_argument("--prepared-mysql-sha256")
    parser.add_argument("--bounded-kernel-sha256", help="read a verified interval kernel for this trial date")
    parser.add_argument("--reuse-depth-root", type=Path)
    parser.add_argument("--date", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--daily-output-root", type=Path, help="Store the validated daily package in its owning selected run")
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--mode", choices=("single-day-benchmark",), required=True)
    parser.add_argument("--progress-path", type=Path)
    parser.add_argument("--source-ready-path", type=Path)
    return parser.parse_args(argv)


def validate_daily_output_owner(args: argparse.Namespace, config: Mapping[str, object]) -> None:
    if args.daily_output_root is None:
        return
    owner = args.daily_output_root
    if child_runs_in_scratch(config):
        owner = args.scratch_root.parent
    expected = owner / ".day_runs" / f"date={args.date}"
    if args.output_root != expected or args.scratch_root.name != f"date={args.date}":
        raise ValueError("daily output root must own this selected-run child directory")


def child_runs_in_scratch(config):
    override = os.environ.get('SIRUI_STRUCTURAL_CHILD_RUNS_IN_SCRATCH')
    if override is None:
        return bool(config['structural_calibration']['resource'].get('child_runs_in_scratch', False))
    if override not in ('0', '1'):
        raise ValueError('child control placement must be explicitly zero or one')
    return override == '1'


def main(argv: Sequence[str] | None = None) -> int:
    started = time.perf_counter()
    args = parse_args(argv)
    args.output_root = args.output_root.resolve()
    if args.daily_output_root is not None:
        args.daily_output_root = args.daily_output_root.resolve()
    args.scratch_root = args.scratch_root.resolve()
    args.config = args.config.resolve()
    args.progress_path = (
        args.progress_path.resolve()
        if args.progress_path
        else args.output_root / "progress.json"
    )
    raw = _load_raw_config(args.config)
    if args.source_ready_path is not None:
        from algobench.formal_calibration_scope import T1_STRUCTURAL_GROUPS, configured_parameter_groups
        args.source_ready_path = args.source_ready_path.resolve()
        if (configured_parameter_groups(raw) != T1_STRUCTURAL_GROUPS
                or args.source_ready_path != args.output_root / 'source_ready.json'
                or 'hdd-store' in args.output_root.parts or args.source_ready_path.exists()):
            raise ValueError('T1 source-ready handoff requires a fresh marker in its local child root')
    if args.bounded_kernel_sha256 is not None:
        from _factor_speed_storage import SZSE_TRIAL
        trial_root = Path("/home/wenjie/hdd-store/outputs/sirui") / SZSE_TRIAL
        destination = args.daily_output_root or args.output_root
        if not destination.is_relative_to(trial_root) or not args.kernel_bundle or not args.kernel_bundle.resolve().is_relative_to(trial_root):
            raise ValueError("bounded structural collection requires its registered trial inputs and output")
    validate_daily_output_owner(args, raw)
    validate_run_contract(
        start_date=args.date,
        end_date=args.date,
        output_root=args.output_root,
        scratch_root=args.scratch_root,
        requested_revision=args.expected_revision,
        actual_revision=_git_revision(),
        config=raw,
        mode=args.mode,
    )
    _run(args, raw, started)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
