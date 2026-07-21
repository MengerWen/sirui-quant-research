#!/usr/bin/env python3
"""Replay recognized formal derived artifacts without opening raw L2 or a DB."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import platform
from statistics import median
import sys
import time
from typing import Any, Mapping, Sequence
from uuid import uuid4

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(ALGOBENCH_SRC) not in sys.path:
    sys.path.insert(0, str(ALGOBENCH_SRC))

from algobench.formal_pairing import (  # noqa: E402
    PairCandidateStore,
    pair_candidate_fingerprint,
    read_pair_candidate_store,
)
from algobench.formal_placebo import (  # noqa: E402
    PlaceboSufficientArtifact,
    read_placebo_sufficient,
)


RESULT_SCHEMA_VERSION = "formal_artifact_write_benchmark_v1"
CODECS = ("zstd", "snappy", "lz4")


def _positive_int(raw: str) -> int:
    value = int(raw)
    if value <= 0:
        raise argparse.ArgumentTypeError("value must be a positive integer")
    return value


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.stem}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _writer_options(codec: str, zstd_level: int) -> dict[str, object]:
    options: dict[str, object] = {"compression": codec}
    if codec == "zstd":
        options["compression_level"] = int(zstd_level)
    return options


def _write_pair_component(
    store: PairCandidateStore,
    target: Path,
    *,
    codec: str,
    zstd_level: int,
) -> dict[str, object]:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.stem}.tmp")
    source_schema = pq.ParquetFile(store.path).schema_arrow
    options = _writer_options(codec, zstd_level)
    writer: pq.ParquetWriter | None = None
    rows = 0
    batches = 0
    max_batch_rows = 0
    encode_seconds = 0.0
    write_seconds = 0.0
    open_started = time.perf_counter()
    try:
        writer = pq.ParquetWriter(temporary, source_schema, **options)
        open_seconds = time.perf_counter() - open_started
        iterator = iter(
            store.iter_record_batches(
                columns=source_schema.names,
                batch_size=store.batch_size,
            )
        )
        while True:
            encode_started = time.perf_counter()
            try:
                batch = next(iterator)
            except StopIteration:
                encode_seconds += time.perf_counter() - encode_started
                break
            batch = pa.RecordBatch.from_arrays(
                batch.columns,
                schema=source_schema.remove_metadata(),
            )
            encode_seconds += time.perf_counter() - encode_started
            write_started = time.perf_counter()
            writer.write_batch(batch, row_group_size=store.batch_size)
            write_seconds += time.perf_counter() - write_started
            rows += int(batch.num_rows)
            batches += 1
            max_batch_rows = max(max_batch_rows, int(batch.num_rows))
        close_started = time.perf_counter()
        writer.close()
        writer = None
        close_seconds = time.perf_counter() - close_started
        finalize_started = time.perf_counter()
        os.replace(temporary, target)
        finalize_seconds = time.perf_counter() - finalize_started
    finally:
        if writer is not None:
            writer.close()
        temporary.unlink(missing_ok=True)
    return {
        "name": "pair_candidates",
        "path": str(target),
        "rows": rows,
        "batches": batches,
        "max_batch_rows": max_batch_rows,
        "row_group_limit": int(store.batch_size),
        "schema": [str(field) for field in source_schema],
        "encode_seconds": encode_seconds,
        "writer_open_seconds": open_seconds,
        "write_seconds": write_seconds,
        "writer_close_seconds": close_seconds,
        "finalize_seconds": finalize_seconds,
        "bytes": int(target.stat().st_size),
    }


def _write_frame_component(
    name: str,
    frame: pd.DataFrame,
    target: Path,
    *,
    codec: str,
    zstd_level: int,
) -> dict[str, object]:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.stem}.tmp")
    encode_started = time.perf_counter()
    table = pa.Table.from_pandas(frame, preserve_index=False)
    encode_seconds = time.perf_counter() - encode_started
    options = _writer_options(codec, zstd_level)
    writer: pq.ParquetWriter | None = None
    open_started = time.perf_counter()
    try:
        writer = pq.ParquetWriter(temporary, table.schema, **options)
        open_seconds = time.perf_counter() - open_started
        write_started = time.perf_counter()
        writer.write_table(table, row_group_size=max(1, min(len(frame), 250_000)))
        write_seconds = time.perf_counter() - write_started
        close_started = time.perf_counter()
        writer.close()
        writer = None
        close_seconds = time.perf_counter() - close_started
        finalize_started = time.perf_counter()
        os.replace(temporary, target)
        finalize_seconds = time.perf_counter() - finalize_started
    finally:
        if writer is not None:
            writer.close()
        temporary.unlink(missing_ok=True)
    return {
        "name": name,
        "path": str(target),
        "rows": int(len(frame)),
        "batches": 1 if len(frame) else 0,
        "max_batch_rows": int(len(frame)),
        "row_group_limit": 250_000,
        "schema": [str(field) for field in table.schema],
        "encode_seconds": encode_seconds,
        "writer_open_seconds": open_seconds,
        "write_seconds": write_seconds,
        "writer_close_seconds": close_seconds,
        "finalize_seconds": finalize_seconds,
        "bytes": int(target.stat().st_size),
    }


def _load_inputs(
    pair_path: Path,
    placebo_root: Path,
) -> tuple[PairCandidateStore, PlaceboSufficientArtifact, dict[str, object]]:
    try:
        pair_store = read_pair_candidate_store(pair_path)
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(
            f"--pair-store is not a recognized derived pair store: {pair_path}"
        ) from exc
    try:
        placebo = read_placebo_sufficient(placebo_root)
        manifest = json.loads(
            (placebo_root / "manifest.json").read_text(encoding="utf-8")
        )
        if not isinstance(manifest, dict):
            raise ValueError("placebo manifest must be an object")
        if manifest.get("commit_schema_version") == "formal_artifact_commit_v1":
            metadata = manifest.get("metadata")
            if not isinstance(metadata, dict):
                raise ValueError("placebo commit metadata must be an object")
            manifest = metadata
    except (OSError, TypeError, ValueError) as exc:
        pair_store.close(remove_owned_staging=False)
        raise ValueError(
            f"--placebo-root is not a recognized derived placebo artifact: "
            f"{placebo_root}"
        ) from exc
    return pair_store, placebo, manifest


def _filesystem_metadata(path: Path) -> dict[str, object]:
    resolved = path.resolve()
    return {
        "platform": platform.system(),
        "path": str(resolved),
        "anchor": resolved.anchor,
        "drive": resolved.drive,
        "mount_metadata_available": False,
    }


def _tree_stats(path: Path) -> tuple[int, int]:
    files = [candidate for candidate in path.rglob("*") if candidate.is_file()]
    return len(files), sum(int(candidate.stat().st_size) for candidate in files)


def _run_repeat(
    repeat_index: int,
    *,
    pair_store: PairCandidateStore,
    placebo: PlaceboSufficientArtifact,
    placebo_manifest: Mapping[str, object],
    destination_root: Path,
    codec: str,
    zstd_level: int,
    writer_concurrency: int,
    source_pair_fingerprint: str,
) -> dict[str, object]:
    repeat_root = destination_root / (
        f"repeat-{repeat_index:03d}-{uuid4().hex[:8]}"
    )
    if repeat_root.exists():
        raise FileExistsError(f"benchmark target already exists: {repeat_root}")
    repeat_root.mkdir(parents=True)
    pair_target = repeat_root / "pair_candidates.parquet"
    placebo_target = repeat_root / "placebo_sufficient"
    placebo_target.mkdir()
    wall_started = time.perf_counter()
    cpu_started = time.process_time()
    jobs = (
        (
            "pair_candidates",
            _write_pair_component,
            (pair_store, pair_target),
        ),
        (
            "placebo_anchors",
            _write_frame_component,
            ("placebo_anchors", placebo.anchors, placebo_target / "anchors.parquet"),
        ),
        (
            "placebo_orders",
            _write_frame_component,
            ("placebo_orders", placebo.orders, placebo_target / "orders.parquet"),
        ),
    )
    components: dict[str, dict[str, object]] = {}
    with ThreadPoolExecutor(max_workers=writer_concurrency) as executor:
        futures = {
            name: executor.submit(
                function,
                *arguments,
                codec=codec,
                zstd_level=zstd_level,
            )
            for name, function, arguments in jobs
        }
        for name, future in futures.items():
            components[name] = future.result()

    manifest_started = time.perf_counter()
    _atomic_write_json(placebo_target / "manifest.json", placebo_manifest)
    manifest_seconds = time.perf_counter() - manifest_started

    readback_started = time.perf_counter()
    restored_pair = read_pair_candidate_store(pair_target)
    try:
        pair_fingerprint = pair_candidate_fingerprint(restored_pair)
        pair_validation = {
            "schema_version_equal": (
                restored_pair.schema_version == pair_store.schema_version
            ),
            "row_count_equal": (
                restored_pair.stats.candidate_row_count
                == pair_store.stats.candidate_row_count
            ),
            "metadata_equal": (
                restored_pair.date == pair_store.date
                and restored_pair.code == pair_store.code
            ),
            "logical_fingerprint_equal": (
                pair_fingerprint == source_pair_fingerprint
            ),
        }
    finally:
        restored_pair.close(remove_owned_staging=False)
    restored_placebo = read_placebo_sufficient(placebo_target)
    placebo_validation = {
        "anchor_rows_equal": len(restored_placebo.anchors) == len(placebo.anchors),
        "order_rows_equal": len(restored_placebo.orders) == len(placebo.orders),
        "logical_fingerprint_equal": restored_placebo.fingerprint == placebo.fingerprint,
        "anchor_schema_equal": tuple(restored_placebo.anchors.dtypes.astype(str))
        == tuple(placebo.anchors.dtypes.astype(str)),
        "order_schema_equal": tuple(restored_placebo.orders.dtypes.astype(str))
        == tuple(placebo.orders.dtypes.astype(str)),
    }
    readback_seconds = time.perf_counter() - readback_started
    validations = {**pair_validation, **{
        f"placebo_{name}": value for name, value in placebo_validation.items()
    }}
    if not all(validations.values()):
        failed = sorted(name for name, passed in validations.items() if not passed)
        raise ValueError(f"derived artifact replay validation failed: {failed}")
    file_count, byte_size = _tree_stats(repeat_root)
    return {
        "repeat": repeat_index,
        "root": str(repeat_root),
        "wall_seconds": time.perf_counter() - wall_started,
        "cpu_seconds": time.process_time() - cpu_started,
        "readback_seconds": readback_seconds,
        "manifest_write_seconds": manifest_seconds,
        "bytes": byte_size,
        "files": file_count,
        "components": components,
        "validations": validations,
    }


def run_benchmark(args: argparse.Namespace) -> dict[str, object]:
    pair_path = Path(args.pair_store).expanduser().resolve()
    placebo_root = Path(args.placebo_root).expanduser().resolve()
    destination_root = Path(args.destination_root).expanduser().resolve()
    result_json = Path(args.result_json).expanduser().resolve()
    pair_store, placebo, placebo_manifest = _load_inputs(
        pair_path,
        placebo_root,
    )
    try:
        source_pair_fingerprint = pair_candidate_fingerprint(pair_store)
        destination_root.mkdir(parents=True, exist_ok=True)
        repeats = [
            _run_repeat(
                index,
                pair_store=pair_store,
                placebo=placebo,
                placebo_manifest=placebo_manifest,
                destination_root=destination_root,
                codec=args.codec,
                zstd_level=args.zstd_level,
                writer_concurrency=args.writer_concurrency,
                source_pair_fingerprint=source_pair_fingerprint,
            )
            for index in range(1, args.repeat + 1)
        ]
    finally:
        pair_store.close(remove_owned_staging=False)
    summary = {
        name: median(float(row[name]) for row in repeats)
        for name in (
            "wall_seconds",
            "cpu_seconds",
            "readback_seconds",
            "bytes",
            "files",
        )
    }
    payload: dict[str, object] = {
        "schema_version": RESULT_SCHEMA_VERSION,
        "inputs": {
            "pair_schema_version": pair_store.schema_version,
            "pair_rows": int(pair_store.stats.candidate_row_count),
            "pair_fingerprint": source_pair_fingerprint,
            "placebo_fingerprint": placebo.fingerprint,
            "placebo_anchor_rows": int(len(placebo.anchors)),
            "placebo_order_rows": int(len(placebo.orders)),
        },
        "configuration": {
            "codec": args.codec,
            "zstd_level": int(args.zstd_level),
            "writer_concurrency": int(args.writer_concurrency),
            "repeat": int(args.repeat),
        },
        "filesystem": _filesystem_metadata(destination_root),
        "median": summary,
        "repeats": repeats,
    }
    _atomic_write_json(result_json, payload)
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Replay recognized formal derived artifacts only",
    )
    parser.add_argument("--pair-store", type=Path, required=True)
    parser.add_argument("--placebo-root", type=Path, required=True)
    parser.add_argument("--destination-root", type=Path, required=True)
    parser.add_argument("--codec", choices=CODECS, required=True)
    parser.add_argument("--zstd-level", type=int, default=3)
    parser.add_argument("--writer-concurrency", type=_positive_int, default=1)
    parser.add_argument("--repeat", type=_positive_int, default=1)
    parser.add_argument("--result-json", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        run_benchmark(args)
    except (OSError, TypeError, ValueError) as exc:
        print(f"formal artifact write benchmark error: {exc}", file=sys.stderr)
        return 2
    print(f"FORMAL_ARTIFACT_WRITE_BENCHMARK_RESULT={Path(args.result_json).resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
