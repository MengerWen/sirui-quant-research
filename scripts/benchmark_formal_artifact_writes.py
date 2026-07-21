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
from algobench.formal_day_artifacts import resolve_day_artifact_paths  # noqa: E402
from algobench.formal_placebo import (  # noqa: E402
    PlaceboSufficientArtifact,
    read_placebo_sufficient,
    sufficient_fingerprint,
)


RESULT_SCHEMA_VERSION = "formal_artifact_write_benchmark_v2"
CODECS = ("zstd", "snappy", "lz4")
COMMIT_LAYOUTS = ("stock-v1", "stock-v2", "day-v2")


def _positive_int(raw: str) -> int:
    value = int(raw)
    if value <= 0:
        raise argparse.ArgumentTypeError("value must be a positive integer")
    return value


def _atomic_write_json(
    path: Path,
    payload: Mapping[str, object],
) -> dict[str, float]:
    parent_started = time.perf_counter()
    path.parent.mkdir(parents=True, exist_ok=True)
    parent_seconds = time.perf_counter() - parent_started
    temporary = path.with_name(f".{path.stem}.tmp")
    encode_started = time.perf_counter()
    encoded = (
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n"
    )
    encode_seconds = time.perf_counter() - encode_started
    try:
        write_started = time.perf_counter()
        temporary.write_text(encoded, encoding="utf-8")
        write_seconds = time.perf_counter() - write_started
        publish_started = time.perf_counter()
        os.replace(temporary, path)
        publish_seconds = time.perf_counter() - publish_started
    finally:
        temporary.unlink(missing_ok=True)
    return {
        "manifest_parent_prepare_seconds": parent_seconds,
        "manifest_json_encode_seconds": encode_seconds,
        "manifest_temp_write_seconds": write_seconds,
        "manifest_publish_seconds": publish_seconds,
    }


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
        if str(manifest.get("commit_schema_version", "")).startswith(
            "formal_artifact_commit_v"
        ):
            metadata = manifest.get("metadata")
            if not isinstance(metadata, dict):
                raise ValueError("placebo commit metadata must be an object")
            manifest = metadata
    except (OSError, TypeError, ValueError):
        try:
            components = resolve_day_artifact_paths(placebo_root)
            anchors = pd.read_parquet(
                components[("placebo_anchors", pair_store.code)]
            )
            orders = pd.read_parquet(
                components[("placebo_orders", pair_store.code)]
            )
            placebo = PlaceboSufficientArtifact(
                anchors=anchors,
                orders=orders,
                fingerprint=sufficient_fingerprint(anchors, orders),
            )
            manifest = {
                "schema_version": placebo.schema_version,
                "fingerprint": placebo.fingerprint,
                "date": placebo.date,
                "code": placebo.code,
                "channel_nos": list(placebo.channel_nos),
                "anchor_rows": len(placebo.anchors),
                "order_rows": len(placebo.orders),
                "contains_raw_l2_rows": False,
            }
        except (KeyError, OSError, TypeError, ValueError) as exc:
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


def _run_layout_repeat(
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
    commit_layout: str,
) -> dict[str, object]:
    if commit_layout not in COMMIT_LAYOUTS:
        raise ValueError(f"unsupported commit layout: {commit_layout!r}")
    repeat_root = destination_root / (
        f"{commit_layout}-repeat-{repeat_index:03d}-{uuid4().hex[:8]}"
    )
    if repeat_root.exists():
        raise FileExistsError(f"benchmark target already exists: {repeat_root}")
    repeat_root.mkdir(parents=True)
    generation_id = uuid4().hex[:12]
    code = str(pair_store.code or placebo.code or "000000").zfill(6)
    if commit_layout in {"stock-v1", "stock-v2"}:
        pair_generation = repeat_root / "pair" / "generations" / generation_id
        placebo_generation = (
            repeat_root / "placebo" / "generations" / generation_id
        )
        pair_target = pair_generation / "components.parquet"
        anchors_target = placebo_generation / "anchors.parquet"
        orders_target = placebo_generation / "orders.parquet"
    else:
        day_generation = repeat_root / "day" / "generations" / generation_id
        pair_target = day_generation / "pairs" / f"code={code}.parquet"
        anchors_target = (
            day_generation / "placebo" / "anchors" / f"code={code}.parquet"
        )
        orders_target = (
            day_generation / "placebo" / "orders" / f"code={code}.parquet"
        )

    wall_started = time.perf_counter()
    cpu_started = time.process_time()
    jobs = (
        ("pair_candidates", _write_pair_component, (pair_store, pair_target)),
        (
            "placebo_anchors",
            _write_frame_component,
            ("placebo_anchors", placebo.anchors, anchors_target),
        ),
        (
            "placebo_orders",
            _write_frame_component,
            ("placebo_orders", placebo.orders, orders_target),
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

    component_rows = [
        {
            "name": name,
            "relative_path": Path(str(component["path"]))
            .relative_to(
                pair_generation
                if name == "pair_candidates" and commit_layout != "day-v2"
                else placebo_generation
                if commit_layout != "day-v2"
                else day_generation
            )
            .as_posix(),
            "row_count": int(component["rows"]),
            "byte_size": int(component["bytes"]),
        }
        for name, component in sorted(components.items())
    ]
    commit_schema = (
        "formal_artifact_commit_v1"
        if commit_layout == "stock-v1"
        else "formal_artifact_commit_v2"
    )
    manifests: list[tuple[Path, Mapping[str, object]]] = []
    marker_paths: list[Path] = []
    if commit_layout in {"stock-v1", "stock-v2"}:
        pair_row = {
            **next(
                row
                for row in component_rows
                if row["name"] == "pair_candidates"
            ),
            "name": "components",
        }
        placebo_rows = [
            {
                **row,
                "name": (
                    "anchors"
                    if row["name"] == "placebo_anchors"
                    else "orders"
                ),
            }
            for row in component_rows
            if row["name"] != "pair_candidates"
        ]
        manifests.extend(
            (
                (
                    repeat_root / "pair" / "manifest.json",
                    {
                        "commit_schema_version": commit_schema,
                        "artifact_schema_version": pair_store.schema_version,
                        "generation_id": generation_id,
                        "components": [pair_row],
                        "metadata": {"date": pair_store.date, "code": code},
                    },
                ),
                (
                    repeat_root / "placebo" / "manifest.json",
                    {
                        "commit_schema_version": commit_schema,
                        "artifact_schema_version": placebo.schema_version,
                        "generation_id": generation_id,
                        "components": placebo_rows,
                        "metadata": dict(placebo_manifest),
                    },
                ),
            )
        )
        if commit_layout == "stock-v1":
            marker_paths.extend(
                (
                    pair_generation / ".committed",
                    placebo_generation / ".committed",
                )
            )
    else:
        manifests.append(
            (
                repeat_root / "day" / "manifest.json",
                {
                    "commit_schema_version": commit_schema,
                    "artifact_schema_version": "formal_day_artifacts_v2",
                    "generation_id": generation_id,
                    "components": [
                        {**row, "name": f"{row['name']}__{code}"}
                        for row in component_rows
                    ],
                    "metadata": {
                        "date": pair_store.date or placebo.date,
                        "code": code,
                        "contains_raw_l2_rows": False,
                    },
                },
            )
        )

    manifest_phases = {
        "manifest_parent_prepare_seconds": 0.0,
        "manifest_json_encode_seconds": 0.0,
        "manifest_temp_write_seconds": 0.0,
        "manifest_publish_seconds": 0.0,
    }
    for manifest_path, payload in manifests:
        for name, seconds in _atomic_write_json(manifest_path, payload).items():
            manifest_phases[name] += float(seconds)
    marker_seconds = 0.0
    if marker_paths:
        marker_started = time.perf_counter()
        for marker_path in marker_paths:
            marker_path.write_text(generation_id + "\n", encoding="utf-8")
        marker_seconds = time.perf_counter() - marker_started

    readback_started = time.perf_counter()
    restored_pair = read_pair_candidate_store(pair_target)
    try:
        pair_validation = {
            "schema_version_equal": restored_pair.schema_version
            == pair_store.schema_version,
            "row_count_equal": restored_pair.stats.candidate_row_count
            == pair_store.stats.candidate_row_count,
            "metadata_equal": restored_pair.date == pair_store.date
            and restored_pair.code == pair_store.code,
            "logical_fingerprint_equal": pair_candidate_fingerprint(restored_pair)
            == source_pair_fingerprint,
        }
    finally:
        restored_pair.close(remove_owned_staging=False)
    restored_anchors = pd.read_parquet(anchors_target)
    restored_orders = pd.read_parquet(orders_target)
    placebo_validation = {
        "anchor_rows_equal": len(restored_anchors) == len(placebo.anchors),
        "order_rows_equal": len(restored_orders) == len(placebo.orders),
        "logical_fingerprint_equal": sufficient_fingerprint(
            restored_anchors,
            restored_orders,
        )
        == placebo.fingerprint,
    }
    readback_seconds = time.perf_counter() - readback_started
    validations = {
        **pair_validation,
        **{f"placebo_{name}": value for name, value in placebo_validation.items()},
    }
    if not all(validations.values()):
        failed = sorted(name for name, passed in validations.items() if not passed)
        raise ValueError(f"derived artifact replay validation failed: {failed}")

    final_file_count, final_bytes = _tree_stats(repeat_root)
    data_bytes = sum(int(component["bytes"]) for component in components.values())
    phase_seconds = {
        "data_encode_seconds": sum(
            float(component["encode_seconds"]) for component in components.values()
        ),
        "writer_open_seconds": sum(
            float(component["writer_open_seconds"])
            for component in components.values()
        ),
        "data_write_seconds": sum(
            float(component["write_seconds"]) for component in components.values()
        ),
        "writer_close_seconds": sum(
            float(component["writer_close_seconds"])
            for component in components.values()
        ),
        "data_finalize_seconds": sum(
            float(component["finalize_seconds"])
            for component in components.values()
        ),
        **manifest_phases,
        "marker_write_seconds": marker_seconds,
        "readback_validation_seconds": readback_seconds,
    }
    elapsed = time.perf_counter() - wall_started
    phase_seconds["control_residual_seconds"] = max(
        0.0,
        elapsed - sum(phase_seconds.values()),
    )
    system_call_counts = {
        "mkdir": 1 + len(components) + len(manifests),
        "replace": len(components) + len(manifests),
        "stat": len(components) + final_file_count,
        "manifest_publish": len(manifests),
        "marker_write": len(marker_paths),
        "footer_validation": len(components),
    }
    return {
        "repeat": repeat_index,
        "commit_layout": commit_layout,
        "root": str(repeat_root),
        "wall_seconds": elapsed,
        "cpu_seconds": time.process_time() - cpu_started,
        "data_bytes": data_bytes,
        "final_bytes": final_bytes,
        "final_files": final_file_count,
        "system_call_counts": system_call_counts,
        "phase_seconds": phase_seconds,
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
            _run_layout_repeat(
                index,
                pair_store=pair_store,
                placebo=placebo,
                placebo_manifest=placebo_manifest,
                destination_root=destination_root,
                codec=args.codec,
                zstd_level=args.zstd_level,
                writer_concurrency=args.writer_concurrency,
                source_pair_fingerprint=source_pair_fingerprint,
                commit_layout=args.commit_layout,
            )
            for index in range(1, args.repeat + 1)
        ]
    finally:
        pair_store.close(remove_owned_staging=False)
    summary: dict[str, object] = {
        name: median(float(row[name]) for row in repeats)
        for name in (
            "wall_seconds",
            "cpu_seconds",
            "data_bytes",
            "final_bytes",
            "final_files",
        )
    }
    summary["phase_seconds"] = {
        name: median(float(row["phase_seconds"][name]) for row in repeats)
        for name in repeats[0]["phase_seconds"]
    }
    summary["system_call_counts"] = {
        name: median(float(row["system_call_counts"][name]) for row in repeats)
        for name in repeats[0]["system_call_counts"]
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
            "commit_layout": args.commit_layout,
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
    parser.add_argument("--commit-layout", choices=COMMIT_LAYOUTS, required=True)
    parser.add_argument("--repeat", type=_positive_int, default=3)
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
