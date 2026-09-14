#!/usr/bin/env python3
"""Inventory, migrate, and release raw-bank audit days without starting production."""

import argparse
import gzip
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.formal_audit_retention import (
    build_retention_inventory,
    release_factor_blocks,
    release_full_telemetry,
    retire_day,
)
from algobench.formal_day_buckets import formal_day_bucket_root
from algobench.formal_raw_bank_startup import file_identity
from algobench.ml.artifacts import atomic_write_json
from algobench.paths import formal_panel_telemetry_path
from algobench.prescreen_runtime import ObjectPublication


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


def run(args):
    args.outbox_root.mkdir(parents=True, exist_ok=True)
    filesystem = _persistent_filesystem(args.outbox_root)
    if filesystem not in {"ext4", "xfs", "btrfs", "zfs", "test-platform"}:
        raise ValueError("audit recovery receipts require a persistent local filesystem")
    identity = json.loads((args.run_root / "run_identity.json").read_text(encoding="utf-8"))
    dates = [str(day) for day in identity["dates"]]
    if args.start:
        dates = [day for day in dates if day >= args.start]
    if args.end:
        dates = [day for day in dates if day <= args.end]
    inventory = build_retention_inventory(
        args.run_root, dates, window_token=args.window_token,
        outbox_root=args.outbox_root,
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
    try:
        for day in dates:
            row = next(item for item in inventory["days"] if item["date"] == day)
            applicable = (
                args.mode == "all"
                or (args.mode == "migrate" and row["state"] == "legacy_migration_required")
                or (args.mode == "release" and row["state"] == "details_ready")
            )
            if not applicable:
                continue
            if _outbox_bytes(args.outbox_root) > args.outbox_hard_limit_bytes:
                raise RuntimeError("compact retention outbox exceeded its hard limit")
            state["current_date"] = day
            _write_status(args.status_path, state, phase="processing", status="running")
            started = time.perf_counter()
            manifest = _read_manifest(args.run_root, day, args.window_token)
            if manifest.get("pending_calibration_count", 0):
                raise ValueError(f"pending calibration status on {day}")
            receipt = retire_day(
                args.run_root, manifest, outbox_root=args.outbox_root,
                object_publication=publication, bootstrap=args.allow_pending_publication,
                workers=args.workers,
            )
            root = formal_day_bucket_root(args.run_root, day, window_token=args.window_token)
            progress = receipt.get("release_progress", {})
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
                "receipt": file_identity(root / "retention.json") if (root / "retention.json").is_file() else None,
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
            if post["publication_pending"]:
                state["pending_publication"].append(day)
            _write_status(args.status_path, state, phase="processing", status="running")
            print(json.dumps({"event": "retention_day_complete", **post}, ensure_ascii=False), flush=True)
            if args.limit and len(state["completed"]) >= args.limit:
                break
    except Exception as exc:
        _write_status(args.status_path, state, phase="failed", status="failed", error=exc)
        raise
    state["current_date"] = None
    final = "pending_publication" if state["pending_publication"] else "success"
    _write_status(args.status_path, state, phase="complete", status=final)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--outbox-root", type=Path, required=True)
    parser.add_argument("--inventory-path", type=Path, required=True)
    parser.add_argument("--status-path", type=Path, required=True)
    parser.add_argument("--mode", choices=("inventory", "migrate", "release", "all"), default="inventory")
    parser.add_argument("--object-publication-prefix")
    parser.add_argument("--object-publication-mount", type=Path)
    parser.add_argument("--allow-pending-publication", action="store_true")
    parser.add_argument("--release-long-term-artifacts", action="store_true")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--window-token", default="win_0930_0935")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--outbox-hard-limit-bytes", type=int, default=2 * 1024**3)
    args = parser.parse_args(argv)
    if args.mode != "inventory" and not (args.object_publication_prefix and args.object_publication_mount):
        parser.error("execution modes require object publication mapping")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
