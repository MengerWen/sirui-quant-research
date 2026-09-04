#!/usr/bin/env python3
"""Run the Open5m nine-group structural calibration benchmark."""

from __future__ import annotations

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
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
SNAPSHOT_SRC = REPO_ROOT / "lv2_snapshot_workspace" / "src"
for runtime_path in (SRC, SNAPSHOT_SRC):
    runtime_text = str(runtime_path)
    if runtime_text in sys.path:
        sys.path.remove(runtime_text)
    sys.path.insert(0, runtime_text)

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
from algobench.ml.artifacts import atomic_write_json  # noqa: E402


PERIOD_START = date(2024, 1, 2)
PERIOD_END = date(2026, 6, 30)
RUN_SCHEMA_VERSION = "open5m-structural-calibration-run-v2"
DAY_PACK_SCHEMA_VERSION = "open5m-structural-calibration-day-pack-v2"
DAY_PACK_FILE_SCHEMA_VERSION = "open5m-structural-calibration-arrow-pack-v2"
RECEIPT_SCHEMA_VERSION = "open5m-structural-calibration-day-receipt-v3"
SINGLE_DAY_WALL_LIMIT_SECONDS = 60.0
CALIBRATION_MAX_TASKS_PER_WORKER = 4
CALIBRATION_HEAVY_STOCK_INPUT_ROWS_THRESHOLD = 250_000
CALIBRATION_HEAVY_STOCK_CONCURRENCY = 2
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
    if policy.get("prior_calibration_results") != "forbidden":
        raise ValueError("prior calibration results must be forbidden")
    section = config.get("structural_calibration")
    if not isinstance(section, Mapping):
        raise ValueError("structural_calibration config is required")
    if section.get("schema_version") != RUN_SCHEMA_VERSION:
        raise ValueError("structural calibration schema mismatch")
    if tuple(section.get("parameter_groups", ())) != PARAMETER_GROUP_IDS:
        raise ValueError("structural calibration requires the exact nine groups")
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
    value_array = np.ascontiguousarray(values, dtype="<f8")
    weight_array = np.ascontiguousarray(weights, dtype="<f8")
    digest = hashlib.sha256()
    digest.update(len(values).to_bytes(8, "little", signed=False))
    digest.update(memoryview(value_array).cast("B"))
    digest.update(memoryview(weight_array).cast("B"))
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
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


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
    pack: Mapping[str, object], *, output_root: Path, scratch_root: Path
) -> DailyArtifactPaths:
    day = str(pack["date"])
    paths = daily_artifact_paths(output_root, day)
    paths.pack_path.parent.mkdir(parents=True, exist_ok=True)
    pending_root = scratch_root / "pending"
    pending_root.mkdir(parents=True, exist_ok=True)
    temporary = pending_root / f"{day}-{os.getpid()}-{time.monotonic_ns()}.arrow"
    try:
        _write_day_pack_arrow(pack, temporary)
        digest = _sha256_file(temporary)
        size = temporary.stat().st_size
        os.replace(temporary, paths.pack_path)
    finally:
        temporary.unlink(missing_ok=True)
    if _sha256_file(paths.pack_path) != digest:
        raise RuntimeError("published day pack failed hash verification")
    receipt = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        **_resume_identity(pack),
        "pack_sha256": digest,
        "pack_bytes": size,
    }
    atomic_write_json(paths.receipt_path, receipt)
    return paths


def load_reusable_day_pack(
    pack_path: Path,
    receipt_path: Path,
    *,
    expected_identity: Mapping[str, object],
    materialize: bool = True,
) -> dict[str, object] | None:
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if receipt.get("schema_version") != RECEIPT_SCHEMA_VERSION:
            return None
        if _sha256_file(pack_path) != receipt.get("pack_sha256"):
            return None
        pack = _read_day_pack_arrow(pack_path, materialize=materialize)
        if any(receipt.get(key) != value for key, value in expected_identity.items()):
            return None
        if any(pack.get(key) != value for key, value in expected_identity.items()):
            return None
        return pack
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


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


def _write_progress(path: Path, **payload: object) -> None:
    atomic_write_json(path, {"updated_monotonic_ns": time.monotonic_ns(), **payload})


def _peak_rss_bytes() -> int:
    if resource is None:
        return 0
    value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return value if sys.platform == "darwin" else value * 1024


class CalibrationProcessPoolExecutor:
    """用持续补员的进程池限制每个定标 worker 的任务数。"""

    def __init__(self, *, max_workers: int) -> None:
        workers = int(max_workers)
        if workers <= 0:
            raise ValueError("max_workers must be positive")
        self.max_workers = workers
        self.start_method = "forkserver" if os.name == "posix" else "spawn"
        self.max_tasks_per_worker = CALIBRATION_MAX_TASKS_PER_WORKER
        self._context = multiprocessing.get_context(self.start_method)
        self._pool = self._context.Pool(
            processes=workers,
            maxtasksperchild=self.max_tasks_per_worker,
        )
        self._futures: set[Future] = set()
        self._shutdown = False

    def submit(self, fn, /, *args, **kwargs):
        if self._shutdown:
            raise RuntimeError("cannot schedule new futures after shutdown")
        future = Future()
        self._futures.add(future)

        def complete(value) -> None:
            if not future.cancelled():
                future.set_result(value)
            self._futures.discard(future)

        def fail(error) -> None:
            if not future.cancelled():
                future.set_exception(error)
            self._futures.discard(future)

        try:
            self._pool.apply_async(
                fn,
                args=args,
                kwds=kwargs,
                callback=complete,
                error_callback=fail,
            )
        except BaseException:
            self._futures.discard(future)
            raise
        return future

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        if cancel_futures:
            for future in tuple(self._futures):
                future.cancel()
            self._pool.terminate()
        else:
            self._pool.close()
        if wait:
            self._pool.join()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.shutdown(wait=True, cancel_futures=exc_type is not None)


def calibration_compute_executor_factory():
    return CalibrationProcessPoolExecutor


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
) -> dict[str, object]:
    ordered = sorted(payloads, key=lambda row: str(row["code"]))
    codes = [str(row["code"]).zfill(6) for row in ordered]
    if len(codes) != len(set(codes)):
        raise ValueError("worker payloads contain duplicate stock-days")
    support_runs = {
        support_id: tuple(
            _decode_support(row["supports"][support_id]) for row in ordered
        )
        for support_id in SUPPORT_IDS
    }
    grouped_runs: dict[str, dict[str, tuple[WeightedSupportRun, ...]]] = {}
    for support_id in GROUPED_SUPPORT_IDS:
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
        for support_id in SUPPORT_IDS
    }
    coverage: dict[str, object] = {}
    for support_id in SUPPORT_IDS:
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
        for support_id in GROUPED_SUPPORT_IDS
    }
    stock_supports: dict[str, dict[str, WeightedSupportRun]] = {}
    for support_id in GROUPED_SUPPORT_IDS:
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
                metadata = StockMetadata(
                    str(raw_metadata["exchange"]),
                    str(raw_metadata["board"]),
                    str(raw_metadata["liquidity"]),
                )
            else:
                grouped_keys = sorted(
                    {
                        str(key)
                        for support_id in GROUPED_SUPPORT_IDS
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
    return {
        "schema_version": DAY_PACK_SCHEMA_VERSION,
        **dict(identity),
        "date": day,
        "business_revision": identity["business_revision"],
        "parameter_groups": list(PARAMETER_GROUP_IDS),
        "supports": supports,
        "grouped_supports": grouped,
        "stock_supports": stock_supports,
        "stock_metadata": stock_metadata,
        "coverage": coverage,
        "stock_day_count": expected_stock_days,
        "evidence_stock_day_count": len(ordered),
        "no_evidence_codes": list(no_evidence_codes),
        "rows": row_totals,
    }


def _metadata(universe) -> dict[str, StockMetadata]:
    result: dict[str, StockMetadata] = {}
    for row in universe.to_dict("records"):
        code = str(row["code"]).zfill(6)
        board = str(row.get("board_type") or ("ChiNext" if code.startswith("3") else "Main"))
        bucket = str(row.get("liquidity_bucket") or "global")
        result[code] = StockMetadata(str(row.get("exchange") or "XSHE"), board, bucket)
    return result


def _run(args: argparse.Namespace, raw_config: Mapping[str, object], started: float) -> None:
    from algobench.config import load_config
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE, FORMAL_L2_TABLE_PARALLELISM
    from algobench.formal_real_data_calibration import StructuralCalibrationConsumer
    from algobench.formal_reference import load_formal_dates, load_formal_universe
    from algobench.paths import ensure_reuse_paths
    from snapshot.query_plan import QueryPlan
    from snapshot.scheduler import DailyScheduler, SchedulerSettings

    setup_started = time.perf_counter()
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
    config_hash = hashlib.sha256(args.config.read_bytes()).hexdigest()
    contract_hash = _sha256_json(
        {
            "schema_version": RUN_SCHEMA_VERSION,
            "parameter_groups": list(PARAMETER_GROUP_IDS),
            "supports": list(SUPPORT_IDS),
            "window": ["09:30:00", "09:35:00"],
            "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
        }
    )
    identity = {
        "business_revision": args.expected_revision,
        "calculation_contract_hash": contract_hash,
        "config_hash": config_hash,
        "universe_hash": universe_hash,
        "input_fingerprint": _sha256_json({"date": args.date, "codes": list(codes)}),
        "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
    }
    args.output_root.mkdir(parents=True, exist_ok=True)
    args.scratch_root.mkdir(parents=True, exist_ok=True)
    _write_progress(args.progress_path, phase="scheduler_start", stock_days=len(codes))

    section = raw_config["structural_calibration"]
    resources = section["resource"]
    settings = SchedulerSettings.from_env(
        extract_workers=int(resources["extract_workers"]),
        compute_workers=int(resources["compute_workers"]),
        compute_queue_depth=int(resources["compute_queue_depth"]),
        parser_threads_per_stream=int(resources["parser_threads_per_stream"]),
        materialized_day_limit=int(resources["materialized_day_limit"]),
        worker_internal_threads=int(resources["worker_internal_threads"]),
        heavy_stock_input_rows_threshold=int(
            resources.get(
                "heavy_stock_input_rows_threshold",
                CALIBRATION_HEAVY_STOCK_INPUT_ROWS_THRESHOLD,
            )
        ),
        heavy_stock_concurrency=int(
            resources.get(
                "heavy_stock_concurrency",
                CALIBRATION_HEAVY_STOCK_CONCURRENCY,
            )
        ),
    )
    kwargs: dict[str, object] = {
        "compute_executor_factory": calibration_compute_executor_factory()
    }
    scheduler = DailyScheduler(settings, **kwargs)
    spec_path = REPO_ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    window_spec = load_formal_evaluation_specs(spec_path).factor_windows["open5m_v1"]
    metadata_by_code = _metadata(universe)
    scheduler.register(
        "open5m_structural_calibration_v2",
        StructuralCalibrationConsumer(
            cfg=cfg,
            window_spec=window_spec,
            metadata_by_code=metadata_by_code,
        ),
    )
    plan = QueryPlan.create(
        args.date,
        codes,
        data_time_upper_bound=f"{args.date} 09:35:00",
        columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
        table_parallelism=FORMAL_L2_TABLE_PARALLELISM,
        order_by_code_only=True,
    )
    setup_seconds = time.perf_counter() - setup_started
    scheduler_started = time.perf_counter()
    hot_root = hot_progress_root(args.output_root, args.scratch_root)
    hot_root.mkdir(parents=True, exist_ok=False)
    run = scheduler.run(
        [plan],
        manifest_path=args.scratch_root / "scheduler_manifest.jsonl",
        progress_path=args.scratch_root / "scheduler_progress.jsonl",
        progress_hot_path=hot_root / "progress.jsonl",
        progress_checkpoint_interval_seconds=30.0,
    )
    cleanup_completed_scheduler_checkpoint(args.scratch_root)
    if any(hot_root.iterdir()):
        raise RuntimeError("scheduler left hot progress files behind")
    hot_root.rmdir()
    scheduler_seconds = time.perf_counter() - scheduler_started
    available, absent = partition_tasks(run.tasks, expected_codes_by_date={args.date: codes})
    payloads = [task.payload for task in available[args.date]]
    if any(not isinstance(payload, Mapping) for payload in payloads):
        raise ValueError("scheduler returned an invalid compact payload")

    merge_started = time.perf_counter()
    pack = merge_worker_payloads(
        payloads,
        day=args.date,
        identity=identity,
        expected_stock_days=len(codes),
        no_evidence_codes=absent[args.date],
        metadata_by_code=metadata_by_code,
    )
    paths = commit_day_pack(pack, output_root=args.output_root, scratch_root=args.scratch_root)
    merge_write_seconds = time.perf_counter() - merge_started
    receipt = json.loads(paths.receipt_path.read_text(encoding="utf-8"))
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
    atomic_write_json(args.output_root / "daily_supports/manifest.json", manifest)
    scratch = audit_scratch_files(args.scratch_root)
    atomic_write_json(args.output_root / "scratch_inventory.json", scratch)
    empty = [name for name, row in pack["coverage"].items() if row["empty_fail_closed"]]
    correctness = {
        "schema_version": "open5m-structural-calibration-correctness-v2",
        "passed": not empty and not scratch["orphan_files"],
        "checks": {
            "exact_nine_collectors": True,
            "all_stock_days_accounted": len(payloads) + len(absent[args.date]) == len(codes),
            "all_required_supports_nonempty": not empty,
            "day_pack_verified": True,
            "scratch_has_no_orphans": not scratch["orphan_files"],
            "labels_or_returns_read": False,
            "synthetic_data_used": False,
        },
        "empty_fail_closed_supports": empty,
    }
    atomic_write_json(args.output_root / "business_correctness.json", correctness)
    worker_seconds = sum(float(row["worker_seconds"]) for row in payloads)
    replay_seconds = sum(float(row["normalize_replay_seconds"]) for row in payloads)
    collect_seconds = sum(float(row["collect_seconds"]) for row in payloads)
    total = time.perf_counter() - started
    summary = {
        "schema_version": "open5m-structural-calibration-run-summary-v2",
        "status": "complete",
        "business_exit_code": 0,
        "business_revision": args.expected_revision,
        "dates": [args.date],
        "universe_hash": universe_hash,
        "stock_days": len(codes),
        "evidence_stock_days": len(payloads),
        "no_evidence_stock_days": len(absent[args.date]),
        "rows": pack["rows"],
        "stage_telemetry": {
            "setup_and_metadata_seconds": setup_seconds,
            "source_read_and_scheduler_seconds": scheduler_seconds,
            "normalize_and_replay_worker_seconds": replay_seconds,
            "structural_collection_worker_seconds": collect_seconds,
            "all_worker_seconds": worker_seconds,
            "date_merge_and_write_seconds": merge_write_seconds,
            "compute_process_start_method": (
                "forkserver" if os.name == "posix" else "spawn"
            ),
            "compute_pool_backend": "multiprocessing_pool",
            "compute_max_tasks_per_worker": CALIBRATION_MAX_TASKS_PER_WORKER,
            "heavy_stock_input_rows_threshold": (
                settings.heavy_stock_input_rows_threshold
            ),
            "heavy_stock_concurrency": settings.heavy_stock_concurrency,
            "max_heavy_stock_tasks_in_flight_observed": (
                run.max_heavy_stock_tasks_in_flight_observed
            ),
        },
        "business_command_wall_seconds": total,
        "single_day_wall_limit_seconds": SINGLE_DAY_WALL_LIMIT_SECONDS,
        "single_day_wall_pass": total <= SINGLE_DAY_WALL_LIMIT_SECONDS,
        "peak_rss_bytes": _peak_rss_bytes(),
        "return_labels_read": False,
        "synthetic_data_used": False,
    }
    atomic_write_json(args.output_root / "run_summary.json", summary)
    _write_progress(args.progress_path, phase="complete", business_command_wall_seconds=total)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--mode", choices=("single-day-benchmark",), required=True)
    parser.add_argument("--progress-path", type=Path)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    started = time.perf_counter()
    args = parse_args(argv)
    args.output_root = args.output_root.resolve()
    args.scratch_root = args.scratch_root.resolve()
    args.config = args.config.resolve()
    args.progress_path = (
        args.progress_path.resolve()
        if args.progress_path
        else args.output_root / "progress.json"
    )
    raw = _load_raw_config(args.config)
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
