#!/usr/bin/env python3
"""Run the authorized selected-date Open5m structural calibration."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Mapping, Sequence

import numpy as np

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
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from algobench.formal_calibration_statistics import (  # noqa: E402
    PARAMETER_GROUP_IDS,
    STATISTICS_SCHEMA_VERSION,
)
from algobench.formal_structural_calibration import SUPPORT_IDS  # noqa: E402
from algobench.ml.artifacts import atomic_write_json  # noqa: E402
import build_open5m_selected_date_calibration_result as result_builder  # noqa: E402
import run_open5m_real_data_calibration as day_runner  # noqa: E402


SELECTED_MANIFEST_SCHEMA_VERSION = "open5m-structural-calibration-selected-daily-manifest-v1"
INPUT_RECEIPT_SCHEMA_VERSION = "open5m-structural-calibration-input-receipt-v1"
PROGRESS_SCHEMA_VERSION = "open5m-structural-calibration-selected-progress-v1"
RUN_SUMMARY_SCHEMA_VERSION = "open5m-structural-calibration-selected-run-summary-v1"
MODE = "selected-date-calibration"


def _sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _discard_file_cache(path: Path) -> bool:
    if not hasattr(os, "posix_fadvise") or not hasattr(os, "POSIX_FADV_DONTNEED"):
        return False
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.posix_fadvise(descriptor, 0, 0, os.POSIX_FADV_DONTNEED)
    except OSError:
        return False
    finally:
        os.close(descriptor)
    return True


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _load_mapping(path: Path, label: str) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read {label}: {path}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def read_selected_dates(
    path: Path, *, expected_sha256: str, expected_count: int
) -> tuple[str, ...]:
    resolved = path.resolve()
    if _sha256_file(resolved) != expected_sha256.lower():
        raise ValueError("selected date file SHA-256 mismatch")
    lines = tuple(
        line.strip()
        for line in resolved.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )
    if len(lines) != expected_count or len(set(lines)) != expected_count:
        raise ValueError("selected date file count or uniqueness mismatch")
    parsed = tuple(date.fromisoformat(value) for value in lines)
    if tuple(sorted(parsed)) != parsed:
        raise ValueError("selected dates must be strictly increasing")
    if parsed[0] < day_runner.PERIOD_START or parsed[-1] > day_runner.PERIOD_END:
        raise ValueError("selected dates are outside the frozen source period")
    return lines


def _load_context(config_path: Path, selected_dates: Sequence[str]):
    from algobench.config import load_config
    from algobench.formal_reference import load_formal_dates
    from algobench.paths import ensure_reuse_paths

    cfg = load_config(config_path)
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    calendar = tuple(
        load_formal_dates(
            cfg, start_date=selected_dates[0], end_date=selected_dates[-1]
        )
    )
    missing = sorted(set(selected_dates).difference(calendar))
    if missing:
        raise ValueError(f"selected dates are absent from the formal trading calendar: {missing[:10]}")
    return cfg, calendar


def _expected_day_identity(
    *, cfg: object, config_path: Path, day: str, revision: str
) -> tuple[dict[str, object], dict[str, object]]:
    from algobench.formal_reference import load_formal_universe

    universe = load_formal_universe(cfg, (day,)).copy()
    universe["date"] = universe["date"].astype(str)
    universe["code"] = universe["code"].astype(str).str.zfill(6)
    records = universe.sort_values(["date", "code"], kind="mergesort").to_dict("records")
    codes = tuple(sorted(universe["code"].unique()))
    if not codes or universe.duplicated(["date", "code"]).any():
        raise ValueError(f"formal universe is empty or duplicated: {day}")
    contract_hash = day_runner._sha256_json(
        {
            "schema_version": day_runner.RUN_SCHEMA_VERSION,
            "parameter_groups": list(PARAMETER_GROUP_IDS),
            "supports": list(SUPPORT_IDS),
            "window": ["09:30:00", "09:35:00"],
            "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
        }
    )
    identity = {
        "business_revision": revision,
        "date": day,
        "universe_hash": day_runner._sha256_json(records),
        "input_fingerprint": day_runner._sha256_json(
            {"date": day, "codes": list(codes)}
        ),
        "calculation_contract_hash": contract_hash,
        "config_hash": _sha256_file(config_path),
        "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
    }
    metadata = {
        "stock_days": len(codes),
        "codes_sha256": day_runner._sha256_json(list(codes)),
    }
    return identity, metadata


def _safe_remove_tree(path: Path, *, allowed_root: Path) -> None:
    root = allowed_root.resolve()
    target = path.resolve()
    if target == root or root not in target.parents:
        raise ValueError(f"cleanup target escapes the authorized run root: {target}")
    if target.is_symlink():
        raise ValueError(f"cleanup target may not be a symlink: {target}")
    if target.is_dir():
        shutil.rmtree(target)
    elif target.exists():
        raise ValueError(f"cleanup target is not a directory: {target}")


def _tree_inventory(path: Path) -> dict[str, object]:
    root = path.resolve()
    files = [item for item in sorted(root.rglob("*")) if item.is_file()] if root.is_dir() else []
    return {
        "root": str(root),
        "file_count": len(files),
        "total_bytes": sum(item.stat().st_size for item in files),
        "files": [
            {"path": str(item.relative_to(root)), "bytes": item.stat().st_size}
            for item in files
        ],
    }


def _retry_record(
    *, output_root: Path, day: str, attempt: int, reason: str, child_root: Path, scratch_day: Path
) -> Path:
    path = output_root / "retries" / f"date={day}-attempt={attempt:02d}.json"
    atomic_write_json(
        path,
        {
            "schema_version": "open5m-structural-calibration-retry-v1",
            "date": day,
            "attempt": attempt,
            "reason": reason,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "child_inventory": _tree_inventory(child_root),
            "scratch_inventory": _tree_inventory(scratch_day),
        },
    )
    return path


def _invalid_published_day_record(
    *, output_root: Path, day: str, quarantine_root: Path, reason: str
) -> Path:
    path = output_root / "retries" / f"date={day}-invalid-published.json"
    atomic_write_json(
        path,
        {
            "schema_version": "open5m-structural-calibration-invalid-published-day-v1",
            "date": day,
            "reason": reason,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "quarantine_root": str(quarantine_root.resolve()),
            "inventory": _tree_inventory(quarantine_root),
        },
    )
    return path


def _quarantine_published_day(
    *, output_root: Path, day: str, date_root: Path, reason: str
) -> Path:
    root = output_root.resolve()
    source = Path(date_root)
    expected_source = root / "daily_supports" / f"date={day}"
    if source.absolute() != expected_source.absolute():
        raise ValueError(f"published day path is not the expected date root: {source}")
    if source.is_symlink() or not source.is_dir():
        raise ValueError(f"published day quarantine source is invalid: {source}")
    resolved_source = source.resolve(strict=True)
    if (
        resolved_source != expected_source.resolve(strict=True)
        or root not in resolved_source.parents
    ):
        raise ValueError(
            f"published day path escapes the authorized run root: {resolved_source}"
        )
    quarantine_root = root / "quarantine"
    target_parent = quarantine_root / "daily_supports"
    for component in (quarantine_root, target_parent):
        if component.is_symlink():
            raise ValueError(
                f"published day quarantine path may not be a symlink: {component}"
            )
        if component.exists() and not component.is_dir():
            raise ValueError(
                f"published day quarantine path is not a directory: {component}"
            )
        if component.exists() and root not in component.resolve(strict=True).parents:
            raise ValueError(
                f"published day quarantine path escapes run root: {component}"
            )
    target_parent.mkdir(parents=True, exist_ok=True)
    resolved_target_parent = target_parent.resolve(strict=True)
    if root not in resolved_target_parent.parents:
        raise ValueError(
            "published day quarantine parent escapes run root: "
            f"{resolved_target_parent}"
        )
    target = resolved_target_parent / f"date={day}"
    if root not in target.parents or target == root:
        raise ValueError(f"published day quarantine target escapes run root: {target}")
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"published day quarantine target already exists: {target}")
    os.replace(source, target)
    _invalid_published_day_record(
        output_root=root,
        day=day,
        quarantine_root=target,
        reason=reason,
    )
    return target


def _manifest_row(output_root: Path, day: str) -> dict[str, object]:
    date_root = output_root / "daily_supports" / f"date={day}"
    pack_path = date_root / "day_pack.arrow"
    receipt_path = date_root / "receipt.json"
    input_receipt_path = date_root / "input_receipt.json"
    receipt = _load_mapping(receipt_path, "day receipt")
    return {
        "date": day,
        "path": str(pack_path.resolve()),
        "receipt_path": str(receipt_path.resolve()),
        "input_receipt_path": str(input_receipt_path.resolve()),
        "sha256": receipt["pack_sha256"],
        "bytes": receipt["pack_bytes"],
        "receipt_sha256": _sha256_file(receipt_path),
        "input_receipt_sha256": _sha256_file(input_receipt_path),
        "universe_hash": receipt["universe_hash"],
        "source_business_revision": receipt["business_revision"],
    }


def validate_completed_day(
    *,
    output_root: Path,
    day: str,
    expected_identity: Mapping[str, object],
    selected_dates_sha256: str,
    compatible_day_pack_revisions: Sequence[str] = (),
) -> dict[str, object] | None:
    date_root = output_root / "daily_supports" / f"date={day}"
    pack_path = date_root / "day_pack.arrow"
    receipt_path = date_root / "receipt.json"
    input_receipt_path = date_root / "input_receipt.json"
    day_summary_path = date_root / "day_summary.json"
    try:
        receipt = _load_mapping(receipt_path, "day receipt")
        input_receipt = _load_mapping(input_receipt_path, "input receipt")
        summary = _load_mapping(day_summary_path, "day summary")
        source_revision = receipt.get("business_revision")
        if source_revision not in {
            expected_identity["business_revision"],
            *compatible_day_pack_revisions,
        }:
            return None
        source_identity = {
            **expected_identity,
            "business_revision": source_revision,
        }
        if receipt.get("selected_dates_sha256") != selected_dates_sha256:
            return None
        if receipt.get("input_receipt_sha256") != _sha256_file(input_receipt_path):
            return None
        if any(input_receipt.get(key) != value for key, value in source_identity.items()):
            return None
        if summary.get("status") != "complete" or summary.get("business_revision") != source_revision:
            return None
        if day_runner.load_reusable_day_pack(
            pack_path,
            receipt_path,
            expected_identity=source_identity,
            materialize=False,
        ) is None:
            return None
        _discard_file_cache(pack_path)
        return _manifest_row(output_root, day)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None


def validate_resume_inventory(
    *,
    output_root: Path,
    dates: Sequence[str],
    expected_by_date: Mapping[
        str, tuple[Mapping[str, object], Mapping[str, object]]
    ],
    selected_dates_sha256: str,
    compatible_day_pack_revisions: Sequence[str],
    required_reuse_count: int,
) -> tuple[
    dict[str, Mapping[str, object]],
    list[str],
    list[tuple[str, Path]],
]:
    rows_by_date: dict[str, Mapping[str, object]] = {}
    reused_dates: list[str] = []
    invalid_published: list[tuple[str, Path]] = []
    for day in dates:
        identity, _ = expected_by_date[day]
        row = validate_completed_day(
            output_root=output_root,
            day=day,
            expected_identity=identity,
            selected_dates_sha256=selected_dates_sha256,
            compatible_day_pack_revisions=compatible_day_pack_revisions,
        )
        if row is not None:
            rows_by_date[day] = row
            reused_dates.append(day)
            continue
        date_root = output_root / "daily_supports" / f"date={day}"
        if date_root.exists() or date_root.is_symlink():
            invalid_published.append((day, date_root))
    if len(reused_dates) < required_reuse_count:
        raise RuntimeError(
            "validated reusable day-pack count is below the required minimum: "
            f"{len(reused_dates)} < {required_reuse_count}"
        )
    return rows_by_date, reused_dates, invalid_published


def _write_manifest(
    *, output_root: Path, dates: Sequence[str], selected_dates_sha256: str, rows_by_date: Mapping[str, Mapping[str, object]]
) -> dict[str, object]:
    completed = [day for day in dates if day in rows_by_date]
    manifest = {
        "schema_version": SELECTED_MANIFEST_SCHEMA_VERSION,
        "calibration_scope": "L1_market_regime_selected_200_dates",
        "selected_dates_sha256": selected_dates_sha256,
        "selected_date_count": len(dates),
        "completed_date_count": len(completed),
        "dates": completed,
        "files": [dict(rows_by_date[day]) for day in completed],
        "daily_universe_hashes": {
            day: rows_by_date[day]["universe_hash"] for day in completed
        },
        "source_business_revision_by_date": {
            day: rows_by_date[day]["source_business_revision"] for day in completed
        },
        "source_business_revision_counts": dict(
            sorted(
                Counter(
                    str(rows_by_date[day]["source_business_revision"])
                    for day in completed
                ).items()
            )
        ),
    }
    atomic_write_json(output_root / "daily_supports" / "manifest.json", manifest)
    return manifest


def _write_progress(
    *,
    path: Path,
    dates: Sequence[str],
    rows_by_date: Mapping[str, Mapping[str, object]],
    phase: str,
    active_date: str | None = None,
    reused_dates: Sequence[str] = (),
    merge_progress: Mapping[str, object] | None = None,
) -> None:
    completed = [day for day in dates if day in rows_by_date]
    payload: dict[str, object] = {
        "schema_version": PROGRESS_SCHEMA_VERSION,
        "phase": phase,
        "active_date": active_date,
        "selected_date_count": len(dates),
        "completed_date_count": len(completed),
        "completed_dates": completed,
        "reused_date_count": len(reused_dates),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "published_pack_bytes": sum(
            int(rows_by_date[day]["bytes"]) for day in completed
        ),
    }
    if merge_progress is not None:
        payload["merge_progress"] = dict(merge_progress)
    atomic_write_json(
        path,
        payload,
    )


def _publish_child_day(
    *,
    output_root: Path,
    scratch_root: Path,
    child_root: Path,
    scratch_day: Path,
    day: str,
    expected_identity: Mapping[str, object],
    expected_metadata: Mapping[str, object],
    selected_dates_sha256: str,
) -> dict[str, object]:
    summary = _load_mapping(child_root / "run_summary.json", "child run summary")
    correctness = _load_mapping(child_root / "business_correctness.json", "child correctness")
    scratch = _load_mapping(child_root / "scratch_inventory.json", "child scratch inventory")
    source_root = child_root / "daily_supports" / f"date={day}"
    pack_path = source_root / "day_pack.arrow"
    receipt_path = source_root / "receipt.json"
    receipt = _load_mapping(receipt_path, "child day receipt")
    if summary.get("status") != "complete" or int(summary.get("business_exit_code", 1)) != 0:
        raise ValueError(f"child run is incomplete: {day}")
    if correctness.get("passed") is not True or scratch.get("orphan_files"):
        raise ValueError(f"child correctness or scratch audit failed: {day}")
    if any(receipt.get(key) != value for key, value in expected_identity.items()):
        raise ValueError(f"child day identity mismatch: {day}")
    if day_runner.load_reusable_day_pack(
        pack_path,
        receipt_path,
        expected_identity=expected_identity,
        materialize=False,
    ) is None:
        raise ValueError(f"child day pack failed verification: {day}")
    scheduler_manifest = scratch_day / "scheduler_manifest.jsonl"
    input_receipt = {
        "schema_version": INPUT_RECEIPT_SCHEMA_VERSION,
        **dict(expected_identity),
        **dict(expected_metadata),
        "selected_dates_sha256": selected_dates_sha256,
        "query_contract": {
            "tables": ["order", "trade", "cancel"],
            "end_exclusive": "09:35:00",
            "order_by_code_only": True,
            "raw_rows_persisted": False,
        },
        "rows": dict(summary["rows"]),
        "evidence_stock_days": int(summary["evidence_stock_days"]),
        "no_evidence_stock_days": int(summary["no_evidence_stock_days"]),
        "scheduler_manifest_sha256": _sha256_file(scheduler_manifest),
        "child_run_summary_sha256": _sha256_file(child_root / "run_summary.json"),
    }
    input_receipt_path = source_root / "input_receipt.json"
    atomic_write_json(input_receipt_path, input_receipt)
    input_receipt_sha256 = _sha256_file(input_receipt_path)
    atomic_write_json(
        receipt_path,
        {
            **receipt,
            "selected_dates_sha256": selected_dates_sha256,
            "input_receipt_sha256": input_receipt_sha256,
        },
    )
    atomic_write_json(
        source_root / "day_summary.json",
        {
            **summary,
            "correctness": correctness,
            "scratch_before_cleanup": scratch,
            "input_receipt_sha256": input_receipt_sha256,
        },
    )
    if day_runner.load_reusable_day_pack(
        pack_path,
        receipt_path,
        expected_identity=expected_identity,
        materialize=False,
    ) is None:
        raise ValueError(f"published child receipt failed final verification: {day}")
    final_root = output_root / "daily_supports" / f"date={day}"
    if final_root.exists():
        raise FileExistsError(f"selected day target already exists: {final_root}")
    final_root.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source_root, final_root)
    _safe_remove_tree(child_root, allowed_root=output_root)
    _safe_remove_tree(scratch_day, allowed_root=scratch_root)
    return _manifest_row(output_root, day)


def _run_child(
    *, config_path: Path, day: str, child_root: Path, scratch_day: Path, revision: str, log_path: Path
) -> float:
    command = [
        sys.executable,
        str(REPO_ROOT / "scripts" / "run_open5m_real_data_calibration.py"),
        "--config",
        str(config_path),
        "--date",
        day,
        "--output-root",
        str(child_root),
        "--scratch-root",
        str(scratch_day),
        "--expected-revision",
        revision,
        "--mode",
        "single-day-benchmark",
        "--progress-path",
        str(child_root / "progress.json"),
    ]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"[{datetime.now(timezone.utc).isoformat()}] start attempt\n")
        log.flush()
        result = subprocess.run(
            command,
            cwd=REPO_ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
        wall = time.perf_counter() - started
        log.write(
            f"[{datetime.now(timezone.utc).isoformat()}] exit={result.returncode} wall_seconds={wall:.9f}\n"
        )
    if result.returncode != 0:
        raise RuntimeError(f"single-day calibration exited {result.returncode}: {day}")
    return wall


def _peak_rss_bytes() -> int:
    if resource is None:
        return 0
    value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return value if sys.platform == "darwin" else value * 1024


def _percentile(values: Sequence[float], probability: float) -> float:
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return 0.0
    return ordered[max(0, math.ceil(probability * len(ordered)) - 1)]


def _summarize_run(
    *,
    output_root: Path,
    scratch_root: Path,
    dates: Sequence[str],
    revision: str,
    selected_dates_sha256: str,
    wall_seconds: float,
    reused_dates: Sequence[str],
) -> dict[str, object]:
    summaries = [
        _load_mapping(
            output_root / "daily_supports" / f"date={day}" / "day_summary.json",
            "day summary",
        )
        for day in dates
    ]
    daily_walls = [float(row["business_command_wall_seconds"]) for row in summaries]
    retry_rows = [
        _load_mapping(path, "retry record")
        for path in sorted((output_root / "retries").glob("*.json"))
    ] if (output_root / "retries").is_dir() else []
    inventory = _tree_inventory(scratch_root)
    scratch_orphans = inventory["files"]
    summary = {
        "schema_version": RUN_SUMMARY_SCHEMA_VERSION,
        "status": "complete",
        "business_exit_code": 0,
        "business_revision": revision,
        "source_day_pack_revision_counts": dict(
            sorted(Counter(str(row["business_revision"]) for row in summaries).items())
        ),
        "source_day_pack_revision_by_date": {
            day: str(row["business_revision"])
            for day, row in zip(dates, summaries, strict=True)
        },
        "calibration_scope": "L1_market_regime_selected_200_dates",
        "selected_dates_sha256": selected_dates_sha256,
        "completed_date_count": len(dates),
        "completed_dates": list(dates),
        "reused_dates": list(reused_dates),
        "year_counts": dict(sorted(Counter(day[:4] for day in dates).items())),
        "month_counts": dict(sorted(Counter(day[:7] for day in dates).items())),
        "stock_days": sum(int(row["stock_days"]) for row in summaries),
        "evidence_stock_days": sum(int(row["evidence_stock_days"]) for row in summaries),
        "no_evidence_stock_days": sum(int(row["no_evidence_stock_days"]) for row in summaries),
        "rows": {
            name: sum(int(row["rows"][name]) for row in summaries)
            for name in ("order", "trade", "cancel", "events")
        },
        "business_command_wall_seconds": wall_seconds,
        "daily_wall_seconds": {
            "count": len(daily_walls),
            "min": min(daily_walls),
            "p50": _percentile(daily_walls, 0.5),
            "p90": _percentile(daily_walls, 0.9),
            "p95": _percentile(daily_walls, 0.95),
            "max": max(daily_walls),
            "mean": float(np.mean(daily_walls)),
        },
        "peak_parent_rss_bytes": _peak_rss_bytes(),
        "peak_day_rss_bytes": max(int(row["peak_rss_bytes"]) for row in summaries),
        "published_pack_bytes": sum(
            (output_root / "daily_supports" / f"date={day}" / "day_pack.arrow").stat().st_size
            for day in dates
        ),
        "scratch_inventory": inventory,
        "scratch_orphan_files": scratch_orphans,
        "retry_dates": sorted({str(row["date"]) for row in retry_rows}),
        "retry_records": retry_rows,
        "return_labels_read": False,
        "future_information_read": False,
        "synthetic_data_used": False,
    }
    return summary


def run(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    output_root = args.output_root.resolve()
    scratch_root = args.scratch_root.resolve()
    merge_scratch = getattr(args, "merge_scratch_root", None)
    merge_root = merge_scratch.resolve() if merge_scratch is not None else scratch_root
    if (
        merge_root == output_root
        or merge_root in output_root.parents
        or output_root in merge_root.parents
    ):
        raise ValueError("merge scratch and output roots must not overlap")
    config_path = args.config.resolve()
    dates_path = args.dates_file.resolve()
    if output_root == scratch_root:
        raise ValueError("output and scratch roots must be distinct")
    if "formal-results" in {part.lower() for part in output_root.parts}:
        raise ValueError("selected-date calculation must use a unique run root")
    if day_runner._git_revision() != args.expected_revision:
        raise ValueError("requested revision does not match the checkout revision")
    dates = read_selected_dates(
        dates_path,
        expected_sha256=args.expected_dates_sha256,
        expected_count=args.expected_date_count,
    )
    raw_config = day_runner._load_raw_config(config_path)
    day_runner.validate_run_contract(
        start_date=dates[0],
        end_date=dates[0],
        output_root=output_root,
        scratch_root=scratch_root,
        requested_revision=args.expected_revision,
        actual_revision=args.expected_revision,
        config=raw_config,
        mode="single-day-benchmark",
    )
    cfg, calendar = _load_context(config_path, dates)
    if not set(dates).issubset(calendar):
        raise AssertionError("selected date calendar validation drifted")
    output_root.mkdir(parents=True, exist_ok=True)
    scratch_root.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        output_root / "run_identity.json",
        {
            "schema_version": "open5m-structural-calibration-selected-run-identity-v1",
            "mode": MODE,
            "business_revision": args.expected_revision,
            "authorized_compatible_day_pack_revisions": sorted(
                set(args.compatible_day_pack_revision)
            ),
            "required_reuse_count": args.required_reuse_count,
            "merge_scratch_root": str(merge_root),
            "r29_numerical_kernel_revision": "f983496e0f60ae4045495ee386692ae54a0fae06",
            "config_path": str(config_path),
            "config_sha256": _sha256_file(config_path),
            "selected_dates_path": str(dates_path),
            "selected_dates_sha256": args.expected_dates_sha256,
            "selected_dates": list(dates),
            "formal_calendar_date_count_between_bounds": len(calendar),
            "resources": raw_config["structural_calibration"]["resource"],
        },
    )

    expected_by_date: dict[str, tuple[dict[str, object], dict[str, object]]] = {}
    for day in dates:
        identity, metadata = _expected_day_identity(
            cfg=cfg,
            config_path=config_path,
            day=day,
            revision=args.expected_revision,
        )
        expected_by_date[day] = (identity, metadata)
    rows_by_date, reused_dates, invalid_published = validate_resume_inventory(
        output_root=output_root,
        dates=dates,
        expected_by_date=expected_by_date,
        selected_dates_sha256=args.expected_dates_sha256,
        compatible_day_pack_revisions=args.compatible_day_pack_revision,
        required_reuse_count=args.required_reuse_count,
    )
    for day, date_root in invalid_published:
        _quarantine_published_day(
            output_root=output_root,
            day=day,
            date_root=date_root,
            reason=(
                "published day failed receipt, identity, content-hash, "
                "or completeness validation"
            ),
        )
    _write_manifest(
        output_root=output_root,
        dates=dates,
        selected_dates_sha256=args.expected_dates_sha256,
        rows_by_date=rows_by_date,
    )
    _write_progress(
        path=args.progress_path.resolve(),
        dates=dates,
        rows_by_date=rows_by_date,
        phase="resume_validation_complete",
        reused_dates=reused_dates,
    )

    scratch_peak = 0
    for position, day in enumerate(dates, start=1):
        if day in rows_by_date:
            continue
        identity, metadata = expected_by_date[day]
        child_root = output_root / ".day_runs" / f"date={day}"
        scratch_day = scratch_root / f"date={day}"
        if child_root.exists() or scratch_day.exists():
            _retry_record(
                output_root=output_root,
                day=day,
                attempt=0,
                reason="stale unpublished state found during resume",
                child_root=child_root,
                scratch_day=scratch_day,
            )
            _safe_remove_tree(child_root, allowed_root=output_root)
            _safe_remove_tree(scratch_day, allowed_root=scratch_root)
        for attempt in range(1, args.max_day_attempts + 1):
            _write_progress(
                path=args.progress_path.resolve(),
                dates=dates,
                rows_by_date=rows_by_date,
                phase="computing_date",
                active_date=day,
                reused_dates=reused_dates,
            )
            log_path = output_root / "daily_logs" / f"date={day}-attempt={attempt:02d}.log"
            try:
                _run_child(
                    config_path=config_path,
                    day=day,
                    child_root=child_root,
                    scratch_day=scratch_day,
                    revision=args.expected_revision,
                    log_path=log_path,
                )
                scratch_peak = max(
                    scratch_peak, int(_tree_inventory(scratch_day)["total_bytes"])
                )
                rows_by_date[day] = _publish_child_day(
                    output_root=output_root,
                    scratch_root=scratch_root,
                    child_root=child_root,
                    scratch_day=scratch_day,
                    day=day,
                    expected_identity=identity,
                    expected_metadata=metadata,
                    selected_dates_sha256=args.expected_dates_sha256,
                )
                _write_manifest(
                    output_root=output_root,
                    dates=dates,
                    selected_dates_sha256=args.expected_dates_sha256,
                    rows_by_date=rows_by_date,
                )
                break
            except Exception as exc:
                _retry_record(
                    output_root=output_root,
                    day=day,
                    attempt=attempt,
                    reason=f"{type(exc).__name__}: {exc}",
                    child_root=child_root,
                    scratch_day=scratch_day,
                )
                _safe_remove_tree(child_root, allowed_root=output_root)
                _safe_remove_tree(scratch_day, allowed_root=scratch_root)
                if attempt >= args.max_day_attempts:
                    raise
        _write_progress(
            path=args.progress_path.resolve(),
            dates=dates,
            rows_by_date=rows_by_date,
            phase="date_published",
            active_date=day,
            reused_dates=reused_dates,
        )
        print(
            json.dumps(
                {
                    "date": day,
                    "position": position,
                    "completed": len(rows_by_date),
                    "selected": len(dates),
                    "pack_bytes": rows_by_date[day]["bytes"],
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            flush=True,
        )

    if tuple(day for day in dates if day in rows_by_date) != tuple(dates):
        raise RuntimeError("selected-date run ended without all authorized dates")
    manifest = _write_manifest(
        output_root=output_root,
        dates=dates,
        selected_dates_sha256=args.expected_dates_sha256,
        rows_by_date=rows_by_date,
    )
    if int(manifest["completed_date_count"]) != len(dates):
        raise RuntimeError("selected-date cumulative manifest is incomplete")
    _write_progress(
        path=args.progress_path.resolve(),
        dates=dates,
        rows_by_date=rows_by_date,
        phase="merging",
        reused_dates=reused_dates,
    )
    merge_workspaces = (merge_root / "merge-first", merge_root / "merge-second")
    for workspace in merge_workspaces:
        _safe_remove_tree(workspace, allowed_root=merge_root)
    last_merge_progress_at = 0.0
    last_merge_stage: tuple[str, str] | None = None

    def merge_progress_callback(repetition: str):
        def write(stage: str, completed: int, total: int) -> None:
            nonlocal last_merge_progress_at, last_merge_stage
            now = time.monotonic()
            stage_identity = (repetition, stage)
            if (
                stage_identity != last_merge_stage
                or completed == total
                or now - last_merge_progress_at >= 30.0
            ):
                _write_progress(
                    path=args.progress_path.resolve(),
                    dates=dates,
                    rows_by_date=rows_by_date,
                    phase="merging",
                    reused_dates=reused_dates,
                    merge_progress={
                        "repetition": repetition,
                        "stage": stage,
                        "completed_units": completed,
                        "total_units": total,
                    },
                )
                last_merge_progress_at = now
                last_merge_stage = stage_identity

        return write

    try:
        first_bundle, first_correctness = result_builder.build_selected_date_bundle(
            output_root=output_root,
            expected_dates=dates,
            expected_revision=args.expected_revision,
            expected_dates_sha256=args.expected_dates_sha256,
            compatible_day_pack_revisions=args.compatible_day_pack_revision,
            merge_workspace=merge_workspaces[0],
            progress_callback=merge_progress_callback("first"),
        )
        second_bundle, second_correctness = result_builder.build_selected_date_bundle(
            output_root=output_root,
            expected_dates=dates,
            expected_revision=args.expected_revision,
            expected_dates_sha256=args.expected_dates_sha256,
            compatible_day_pack_revisions=args.compatible_day_pack_revision,
            merge_workspace=merge_workspaces[1],
            progress_callback=merge_progress_callback("second"),
        )
    finally:
        for workspace in merge_workspaces:
            _safe_remove_tree(workspace, allowed_root=merge_root)
    first_bytes = result_builder.canonical_bytes(first_bundle)
    second_bytes = result_builder.canonical_bytes(second_bundle)
    determinism = {
        "schema_version": "open5m-structural-calibration-determinism-v1",
        "passed": first_bytes == second_bytes and first_correctness == second_correctness,
        "first_bundle_logical_sha256": hashlib.sha256(first_bytes).hexdigest(),
        "second_bundle_logical_sha256": hashlib.sha256(second_bytes).hexdigest(),
        "merge_repetitions": 2,
    }
    if determinism["passed"] is not True:
        raise RuntimeError("repeated selected-date merge is not deterministic")
    atomic_write_json(output_root / "calibration_bundle.json", first_bundle)
    atomic_write_json(output_root / "business_correctness.json", first_correctness)
    atomic_write_json(output_root / "determinism_check.json", determinism)
    wall_seconds = time.perf_counter() - started
    summary = _summarize_run(
        output_root=output_root,
        scratch_root=scratch_root,
        dates=dates,
        revision=args.expected_revision,
        selected_dates_sha256=args.expected_dates_sha256,
        wall_seconds=wall_seconds,
        reused_dates=reused_dates,
    )
    summary["scratch_peak_bytes"] = scratch_peak
    summary["merge_scratch_root"] = str(merge_root)
    summary["merge_scratch_inventory"] = _tree_inventory(merge_root)
    summary["final_bundle_sha256"] = _sha256_file(output_root / "calibration_bundle.json")
    atomic_write_json(output_root / "run_summary.json", summary)
    if summary["scratch_orphan_files"] or summary["merge_scratch_inventory"]["files"]:
        raise RuntimeError("selected-date scratch contains orphan files")
    _write_progress(
        path=args.progress_path.resolve(),
        dates=dates,
        rows_by_date=rows_by_date,
        phase="complete",
        reused_dates=reused_dates,
    )
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--dates-file", type=Path, required=True)
    parser.add_argument("--expected-dates-sha256", required=True)
    parser.add_argument("--expected-date-count", type=int, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument(
        "--merge-scratch-root", type=Path,
        help="本次运行专用的合并暂存目录；省略时沿用 scratch-root，仍受原 guard 约束",
    )
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument(
        "--compatible-day-pack-revision",
        action="append",
        default=[],
        help="explicitly authorize a prior revision as a verified day-pack source",
    )
    parser.add_argument("--progress-path", type=Path, required=True)
    parser.add_argument(
        "--required-reuse-count",
        type=int,
        default=0,
        help=(
            "fail before quarantining any published day unless at least this "
            "many day packs validate for reuse"
        ),
    )
    parser.add_argument("--max-day-attempts", type=int, default=2)
    parser.add_argument("--mode", choices=(MODE,), required=True)
    args = parser.parse_args(argv)
    if args.max_day_attempts < 1:
        parser.error("--max-day-attempts must be positive")
    if args.required_reuse_count < 0:
        parser.error("--required-reuse-count must be non-negative")
    if args.required_reuse_count > args.expected_date_count:
        parser.error("--required-reuse-count cannot exceed --expected-date-count")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
