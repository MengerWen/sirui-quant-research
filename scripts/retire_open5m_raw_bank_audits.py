#!/usr/bin/env python3
"""Inventory, migrate, and release raw-bank audit days without starting production."""

import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.formal_audit_retention import (
    build_retention_inventory,
    migrate_legacy_retention,
    _read_local_committed, LEGACY_SCHEMA, SCHEMA,
    QUALITY_TABLE_POLICY, retention_outbox_dir, retention_file_identity,
    _published_exists, _published_json,
    release_factor_blocks,
    release_full_telemetry,
    retire_day,
)
from algobench.formal_day_buckets import formal_day_bucket_root
from algobench.formal_raw_bank_startup import file_identity
from algobench.ml.artifacts import atomic_write_json
from algobench.paths import formal_panel_telemetry_path
from algobench.prescreen_runtime import ObjectPublication, publish_file


def _read_manifest(run_root: Path, day: str, window_token: str):
    plain = formal_panel_telemetry_path(run_root, day, window_token=window_token)
    for path in (plain, plain.with_suffix(plain.suffix + ".gz")):
        if path.is_file():
            payload = path.read_bytes()
            if path.suffix == ".gz":
                payload = gzip.decompress(payload)
            manifest = json.loads(payload)
            if manifest.get("date") != day:
                raise ValueError(f"day telemetry identity differs: {day}")
            return manifest
    receipt = formal_day_bucket_root(run_root, day, window_token=window_token) / "retention.json"
    if receipt.is_file():
        return json.loads(receipt.read_text(encoding="utf-8"))["day_commit"]
    raise FileNotFoundError(f"day telemetry is missing: {day}")


def _persistent_filesystem(path: Path) -> str:
    if sys.platform != "linux":
        return "test-platform"
    return subprocess.check_output(
        ["findmnt", "-T", str(path), "-n", "-o", "FSTYPE"], text=True
    ).strip()


def _outbox_bytes(path: Path) -> int:
    return sum(item.stat().st_size for item in path.glob("*/*") if item.is_file())


def _write_status(path: Path, payload, *, phase, status, error=None):
    atomic_write_json(path, {
        **payload, "phase": phase, "status": status,
        "updated_unix": time.time(),
        **({"error_type": type(error).__name__, "error": str(error)} if error else {}),
    })


def _configure_native(threads):
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                 "NUMEXPR_NUM_THREADS", "BLIS_NUM_THREADS", "NUMBA_NUM_THREADS"):
        os.environ[name] = str(threads)
    import pyarrow
    from threadpoolctl import threadpool_limits
    global _NATIVE_LIMIT
    _NATIVE_LIMIT = threadpool_limits(limits=threads)
    pyarrow.set_cpu_count(threads)
    pyarrow.set_io_thread_count(1)


def _prepare_legacy(run_root, day, window, outbox):
    started = time.perf_counter()
    manifest = _read_manifest(Path(run_root), day, window)
    receipt = migrate_legacy_retention(run_root, manifest, outbox_root=outbox)
    return {"date": day, "wall_seconds": time.perf_counter() - started,
            "factor_panel": receipt["factor_panel"]}


def _memory_current():
    if sys.platform != "linux":
        return 0
    for line in Path("/proc/self/cgroup").read_text().splitlines():
        if line.startswith("0::"):
            path = Path("/sys/fs/cgroup") / line[3:].lstrip("/") / "memory.current"
            return int(path.read_text())
    raise RuntimeError("cannot verify cgroup memory admission")


def _prepared_rows(args, rows):
    index = 0
    while index < len(rows):
        if args.stop_request and args.stop_request.exists():
            return
        row = rows[index]
        if row["state"] != "legacy_migration_required":
            yield row
            index += 1
            continue
        available = args.memory_admission_bytes - _memory_current()
        count = min(args.prepare_workers, max(0, available // args.prepare_memory_bytes))
        if count < 1 or _outbox_bytes(args.outbox_root) > args.outbox_hard_limit_bytes:
            raise RuntimeError("retention preparation memory or tmp admission exhausted")
        batch = []
        while index + len(batch) < len(rows) and len(batch) < count:
            candidate = rows[index + len(batch)]
            if candidate["state"] != "legacy_migration_required":
                break
            batch.append(candidate)
        print(json.dumps({"event": "retention_prepare_batch", "dates": [item["date"] for item in batch],
                          "workers": len(batch), "native_threads": args.native_threads,
                          "memory_current_bytes": _memory_current()}), flush=True)
        with ProcessPoolExecutor(max_workers=len(batch), mp_context=multiprocessing.get_context("spawn"),
                                 initializer=_configure_native, initargs=(args.native_threads,)) as pool:
            futures = [pool.submit(_prepare_legacy, args.run_root, item["date"], args.window_token,
                                   args.outbox_root) for item in batch]
            # 整批准备不释放源文件；全部成功才由主进程按日序发布和删除。
            for item, future in zip(batch, futures):
                item["preparation"] = future.result()
        for item in batch:
            yield item
        index += len(batch)


def _publish_control(args, publication, paths):
    if not args.control_publication_root:
        return
    for path in paths:
        sha = file_identity(path)["file_sha256"]
        target = args.control_publication_root / "generations" / sha / path.name
        publish_file(path, target, expected_sha256=sha, object_publication=publication,
                     prepare_parent=False)
        pointer = args.status_path.parent / (path.name + ".commit.json")
        atomic_write_json(pointer, {"path": str(target), "sha256": sha})
        publish_file(pointer, args.control_publication_root / pointer.name,
                     expected_sha256=file_identity(pointer)["file_sha256"],
                     object_publication=publication, prepare_parent=False)


def _selected_rows(inventory, mode):
    selectors = {
        "migrate": lambda row: row["state"] == "legacy_migration_required",
        "release": lambda row: row["state"] == "details_ready",
        "publish": lambda row: row["state"] == "local_v2_committed",
        # The run identity includes future production dates.  They have no
        # retention source yet and are outside the cleanup batch.
        "all": lambda row: row["state"] != "missing",
    }
    return [row for row in inventory["days"] if selectors[mode](row)]


def run(args):
    args.outbox_root.mkdir(parents=True, exist_ok=True)
    filesystem = _persistent_filesystem(args.outbox_root)
    if filesystem not in {"tmpfs", "ext4", "xfs", "btrfs", "zfs", "test-platform"}:
        raise ValueError("audit temporary storage filesystem is unsupported")
    if filesystem == "tmpfs" and args.allow_pending_publication:
        raise ValueError("tmpfs requires verified remote publication before source release")
    if max(args.workers, args.prepare_workers) * args.native_threads > 16:
        raise ValueError("process and native thread product exceeds the 16-core budget")
    _configure_native(args.native_threads)
    identity = json.loads((args.run_root / "run_identity.json").read_text(encoding="utf-8"))
    dates = [str(day) for day in identity["dates"]]
    if args.start:
        dates = [day for day in dates if day >= args.start]
    if args.end:
        dates = [day for day in dates if day <= args.end]
    if args.mode in {"publish", "migrate"}:
        schema = SCHEMA if args.mode == "publish" else LEGACY_SCHEMA
        committed_dates = set()
        for commit in args.outbox_root.glob("*/local_commit.json"):
            receipt, _ = _read_local_committed(commit.parent)
            if receipt.get("schema_version") == schema:
                committed_dates.add(receipt["date"])
        dates = [day for day in dates if day in committed_dates]
    _write_status(args.status_path, {"dates": dates, "inventory_completed": 0},
                  phase="inventory", status="running")
    inventory = build_retention_inventory(
        args.run_root, dates, window_token=args.window_token,
        outbox_root=args.outbox_root, io_workers=args.io_workers,
        progress=lambda done, total: _write_status(
            args.status_path, {"inventory_completed": done, "inventory_total": total},
            phase="inventory", status="running"),
    )
    inventory.update({
        "run_identity": file_identity(args.run_root / "run_identity.json"),
        "mode": args.mode, "filesystem": filesystem,
    })
    atomic_write_json(args.inventory_path, inventory)
    state = {
        "schema_version": "raw-bank-retention-controller-status-v1",
        "run_root": str(args.run_root.resolve()),
        "inventory": file_identity(args.inventory_path),
        "mode": args.mode, "dates": dates,
        "completed": [], "pending_publication": [],
        "released_files": 0, "released_bytes": 0,
        "current_date": None,
        "resources": {key: getattr(args, key) for key in (
            "workers", "prepare_workers", "native_threads", "io_workers",
            "memory_admission_bytes", "prepare_memory_bytes", "outbox_hard_limit_bytes")},
    }
    _write_status(args.status_path, state, phase="inventory", status="ready")
    if args.mode == "inventory":
        print(json.dumps({
            "event": "retention_inventory", "dates": len(dates),
            "files": inventory["estimated_delete_files"],
            "bytes": inventory["estimated_delete_bytes"],
            "long_term_files": inventory["estimated_long_term_delete_files"],
            "long_term_bytes": inventory["estimated_long_term_delete_bytes"],
            "path": str(args.inventory_path.resolve()),
        }, ensure_ascii=False), flush=True)
        return 0
    publication = ObjectPublication(
        str(args.object_publication_mount), args.object_publication_prefix
    )
    _publish_control(args, publication, [args.inventory_path, args.status_path])
    try:
        selected = _selected_rows(inventory, args.mode)
        if args.limit:
            selected = selected[:args.limit]
        for row in _prepared_rows(args, selected):
            if args.stop_request and args.stop_request.exists():
                break
            day = row["date"]
            if _outbox_bytes(args.outbox_root) > args.outbox_hard_limit_bytes:
                raise RuntimeError("compact retention outbox exceeded its hard limit")
            state["current_date"] = day
            _write_status(args.status_path, state, phase="processing", status="running")
            started = time.perf_counter()
            if args.prepare_only:
                state["completed"].append({"date": day, "preparation": row.get("preparation"),
                                           "source_released": False})
                continue
            root = formal_day_bucket_root(args.run_root, day, window_token=args.window_token)
            if _published_exists(root / "retention.json", publication):
                manifest = _published_json(root / "retention.json", publication)["day_commit"]
            else:
                try:
                    local, _ = _read_local_committed(retention_outbox_dir(args.outbox_root, root))
                except FileNotFoundError:
                    local = None
                manifest = (local["day_commit"] if local and local.get("schema_version") == SCHEMA
                            and local.get("quality_table_policy") == QUALITY_TABLE_POLICY
                            else _read_manifest(args.run_root, day, args.window_token))
            had_release = _published_exists(root / "release.json", publication)
            if manifest.get("pending_calibration_count", 0):
                raise ValueError(f"pending calibration status on {day}")
            receipt = retire_day(
                args.run_root, manifest, outbox_root=args.outbox_root,
                object_publication=publication, bootstrap=args.allow_pending_publication,
                workers=args.workers,
            )
            root = formal_day_bucket_root(args.run_root, day, window_token=args.window_token)
            progress = receipt.get("release_progress", {})
            if not had_release and _published_exists(root / "release.json", publication):
                progress = _published_json(root / "release.json", publication)
            actual_files = int(progress.get("released_files", 0))
            actual_bytes = int(progress.get("released_bytes", 0))
            if row["state"] == "legacy_migration_required":
                archives = [
                    item for item in row["delete_targets"]
                    if item["kind"] == "replaced_legacy_manifest_archive"
                ]
                actual_files += len(archives)
                actual_bytes += sum(item["bytes"] for item in archives)
            post = {
                "date": day, "source_state": row["state"],
                "receipt": None if receipt.get("publication_pending") else retention_file_identity(root / "retention.json", publication),
                "publication_pending": bool(receipt.get("publication_pending")),
                "verified_scope_files": len(receipt["components"]) + 1,
                "verified_scope_bytes": sum(item["byte_size"] for item in receipt["components"])
                    + int(receipt["original_manifest"].get("file_bytes", 0)),
                "released_files": actual_files,
                "released_bytes": actual_bytes,
                "protected": {"factor_panel": receipt["factor_panel"], "l2_availability": receipt.get("l2_availability")},
                "wall_seconds": time.perf_counter() - started,
            }
            if args.release_long_term_artifacts and not post["publication_pending"]:
                telemetry_release = release_full_telemetry(
                    args.run_root, manifest, receipt, outbox_root=args.outbox_root,
                    object_publication=publication,
                )
                block_release = release_factor_blocks(
                    args.run_root, manifest, receipt, outbox_root=args.outbox_root,
                    object_publication=publication,
                )
                post["telemetry_release"] = telemetry_release
                post["factor_block_release"] = block_release
                post["released_bytes"] += int(telemetry_release.get("released_bytes", 0))
                post["released_bytes"] += int(block_release.get("released_bytes", 0))
                post["released_files"] += int(bool(telemetry_release.get("released")))
                post["released_files"] += int(block_release.get("released_files", 0))
            state["completed"].append(post)
            state["released_files"] += post["released_files"]
            state["released_bytes"] += post["released_bytes"]
            post["preparation"] = row.get("preparation")
            if post["publication_pending"]:
                state["pending_publication"].append(day)
            _write_status(args.status_path, state, phase="processing", status="running")
            _publish_control(args, publication, [args.status_path])
            print(json.dumps({"event": "retention_day_complete", **post}, ensure_ascii=False), flush=True)
            if args.limit and len(state["completed"]) >= args.limit:
                break
    except Exception as exc:
        _write_status(args.status_path, state, phase="failed", status="failed", error=exc)
        try:
            _publish_control(args, publication, [args.status_path])
        except (OSError, RuntimeError):
            pass
        raise
    state["current_date"] = None
    final = "pending_publication" if state["pending_publication"] else "success"
    if args.stop_request and args.stop_request.exists():
        final = "paused_by_user"
    _write_status(args.status_path, state, phase="complete", status=final)
    _publish_control(args, publication, [args.status_path])
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--outbox-root", type=Path, required=True)
    parser.add_argument("--inventory-path", type=Path, required=True)
    parser.add_argument("--status-path", type=Path, required=True)
    parser.add_argument("--mode", choices=("inventory", "publish", "migrate", "release", "all"), default="inventory")
    parser.add_argument("--object-publication-prefix")
    parser.add_argument("--object-publication-mount", type=Path)
    parser.add_argument("--allow-pending-publication", action="store_true")
    parser.add_argument("--release-long-term-artifacts", action="store_true")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--window-token", default="win_0930_0935")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, choices=range(1, 17), default=8)
    parser.add_argument("--prepare-workers", type=int, choices=range(1, 17), default=4)
    parser.add_argument("--native-threads", type=int, choices=range(1, 5), default=1)
    parser.add_argument("--io-workers", type=int, choices=range(1, 17), default=8)
    parser.add_argument("--stop-request", type=Path)
    parser.add_argument("--control-publication-root", type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--memory-admission-bytes", type=int, default=92 * 1024**3)
    parser.add_argument("--prepare-memory-bytes", type=int, default=4 * 1024**3)
    parser.add_argument("--outbox-hard-limit-bytes", type=int, default=16 * 1024**3)
    args = parser.parse_args(argv)
    if args.mode != "inventory" and not (args.object_publication_prefix and args.object_publication_mount):
        parser.error("execution modes require object publication mapping")
    if args.prepare_only and args.mode != "migrate":
        parser.error("prepare-only requires migrate mode")
    if min(args.memory_admission_bytes, args.prepare_memory_bytes, args.outbox_hard_limit_bytes) <= 0:
        parser.error("memory and tmp admission budgets must be positive")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
