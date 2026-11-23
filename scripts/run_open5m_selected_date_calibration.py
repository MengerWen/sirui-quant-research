#!/usr/bin/env python3
"""Run the authorized selected-date Open5m structural calibration."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import date, datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import threading
import subprocess
import sys
import tempfile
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
import build_open5m_selected_date_calibration_result as result_builder  # noqa: E402
import run_open5m_real_data_calibration as day_runner  # noqa: E402
from algobench.formal_calibration_scope import (  # noqa: E402
    FULL_DATES_SHA256, calibration_scope, validate_date_inventory,
)


SELECTED_MANIFEST_SCHEMA_VERSION = "open5m-structural-calibration-selected-daily-manifest-v1"
INPUT_RECEIPT_SCHEMA_VERSION = "open5m-structural-calibration-input-receipt-v1"
PROGRESS_SCHEMA_VERSION = "open5m-structural-calibration-selected-progress-v1"
RUN_SUMMARY_SCHEMA_VERSION = "open5m-structural-calibration-selected-run-summary-v1"
MODE = "selected-date-calibration"


def _sha256_file(path: Path) -> str:
    return day_runner._sha256_file(path)


def atomic_write_json(path, payload):
    return day_runner.atomic_write_json(path, payload)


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
        publication = day_runner._object_publication_for(path)
        value = (publication.read_json(path, optional=True) if publication is not None else
            json.loads(path.read_text(encoding="utf-8")))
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
    contract_hash = day_runner.calibration_contract_hash(day_runner._load_raw_config(config_path))
    identity = {
        "business_revision": revision,
        "date": day,
        "universe_hash": day_runner._sha256_json(records),
        "input_fingerprint": day_runner._sha256_json(
            {"date": day, "codes": list(codes)}
        ),
        "calculation_contract_hash": contract_hash,
        "config_hash": day_runner.calibration_config_identity(config_path),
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
    *, output_root: Path, day: str, date_root: Path, reason: str
) -> Path:
    path = output_root / "retries" / f"date={day}-invalid-published.json"
    atomic_write_json(
        path,
        {
            "schema_version": "open5m-structural-calibration-invalid-published-day-v1",
            "date": day,
            "reason": reason,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "inventory": _tree_inventory(date_root),
        },
    )
    return path


def _manifest_row(output_root: Path, day: str, *, validated_pack_sha256: str | None = None) -> dict[str, object]:
    date_root = output_root / "daily_supports" / f"date={day}"
    pack_path = date_root / "day_pack.arrow"
    receipt_path = date_root / "receipt.json"
    input_receipt_path = date_root / "input_receipt.json"
    receipt = _load_mapping(receipt_path, "day receipt")
    if validated_pack_sha256 is not None and receipt.get("pack_sha256") != validated_pack_sha256:
        raise ValueError("day receipt changed after pack validation")
    return {
        "date": day,
        "path": str(pack_path.absolute()),
        "receipt_path": str(receipt_path.absolute()),
        "input_receipt_path": str(input_receipt_path.absolute()),
        "sha256": validated_pack_sha256 if validated_pack_sha256 is not None else _sha256_file(pack_path),
        "bytes": receipt['pack_bytes'],
        "f40_archive_bytes": day_runner.artifact_size(date_root/'f40_sources.tar') if 'f40_sources_sha256' in receipt else 0,
        "cutoff_truncated_blocks": receipt.get('calibration_lineage', {}).get('cutoff_truncated_blocks', 0),
        "cutoff_unpublished_quantity": receipt.get('calibration_lineage', {}).get('cutoff_unpublished_quantity', 0),
        "data_source_gap_stock_days": receipt.get('calibration_lineage', {}).get('data_source_gap_stock_days', 0),
        "receipt_sha256": _sha256_file(receipt_path),
        "input_receipt_sha256": _sha256_file(input_receipt_path),
        "universe_hash": receipt["universe_hash"],
    }


def _validate_completed_day(
    *,
    output_root: Path,
    day: str,
    expected_identity: Mapping[str, object],
    selected_dates_sha256: str,
    read_only: bool = False,
    source_gap_registry=None,
    compatibility_declaration=None,
) -> dict[str, object] | None:
    date_root = output_root / "daily_supports" / f"date={day}"
    pack_path = date_root / "day_pack.arrow"
    receipt_path = date_root / "receipt.json"
    input_receipt_path = date_root / "input_receipt.json"
    day_summary_path = date_root / "day_summary.json"
    compatible_identity = {key: value for key, value in expected_identity.items() if key != "business_revision"}
    try:
        receipt = _load_mapping(receipt_path, "day receipt")
        input_receipt = _load_mapping(input_receipt_path, "input receipt")
        summary = _load_mapping(day_summary_path, "day summary")
        transition = {}
        if receipt.get('calculation_contract_hash') != compatible_identity.get('calculation_contract_hash'):
            from algobench.formal_calibration_compatibility import structural_compatibility
            from algobench.formal_calibration_lineage import scientific_code_identity
            from algobench.replay_options import ReplayOptions, CUTOFF_REPLAY
            transition = structural_compatibility(compatibility_declaration, receipt,
                target_scientific_code_sha256=scientific_code_identity()['content_sha256'],
                target_calculation_contract_hash=compatible_identity['calculation_contract_hash'],
                feature_scope_identity=receipt['calibration_lineage']['feature_scope_identity'],
                target_replay_options=ReplayOptions(CUTOFF_REPLAY, True).metadata())
            compatible_identity['calculation_contract_hash'] = receipt['calculation_contract_hash']
        if receipt.get("selected_dates_sha256") != selected_dates_sha256:
            return None
        if receipt.get("input_receipt_sha256") != _sha256_file(input_receipt_path):
            return None
        if any(input_receipt.get(key) != value for key, value in compatible_identity.items()):
            return None
        if summary.get("status") != "complete" or summary.get("business_revision") != receipt["business_revision"]:
            return None
        if "f40_sources_sha256" in receipt:
            if receipt["f40_sources_sha256"] != _sha256_file(date_root / "f40_sources.json"):
                return None
            from algobench.formal_f40_stages import validate_f40_sources
            if read_only:
                validate_f40_sources(date_root / "f40_sources.json", read_only=True)
            else:
                validate_f40_sources(date_root / "f40_sources.json")
        pack = day_runner.load_reusable_day_pack(
            pack_path,
            receipt_path,
            expected_identity=compatible_identity,
            materialize=False,
        )
        if pack is None:
            return None
        lineage = pack.get('calibration_lineage') or {}
        if transition and lineage != receipt.get('calibration_lineage'):
            return None
        if lineage.get('data_source_gap_stock_days', 0):
            from algobench.formal_calibration_lineage import validate_date_replay_lineage, scientific_code_identity
            from algobench.replay_options import ReplayOptions, CUTOFF_REPLAY
            validate_date_replay_lineage(lineage, feature_scope_identity=lineage['feature_scope_identity'],
                scientific_code_sha256=(transition.get('source_scientific_code_sha256')
                    or scientific_code_identity()['content_sha256']),
                replay_options=ReplayOptions(CUTOFF_REPLAY, True), source_gap_registry=source_gap_registry)
        return {**_manifest_row(output_root, day, validated_pack_sha256=receipt["pack_sha256"]), "source_business_revision": receipt["business_revision"],
            "compatible_for_business_revision": expected_identity["business_revision"],
            **({'scientific_compatibility': transition} if transition else {})}
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None


def _accepted_resume(args, dates, output_root):
    proof_path = getattr(args, 'accepted_resume_proof', None)
    expected_sha = getattr(args, 'expected_accepted_resume_sha256', None)
    if proof_path is None:
        return None
    if _sha256_file(proof_path) != expected_sha:
        raise ValueError('accepted resume proof SHA-256 differs')
    proof = _load_mapping(proof_path, 'accepted resume proof')
    if (proof.get('schema_version') != 'open5m-accepted-resume-v1'
            or proof.get('output_root') != str(output_root)
            or proof.get('selected_dates_sha256') != args.expected_dates_sha256
            or proof.get('config_sha256') != _sha256_file(args.config)
            or proof.get('kernel_sha256') != _sha256_file(args.kernel_bundle)):
        raise ValueError('accepted resume input identity differs')
    validator = REPO_ROOT/'因子/algobench/src/algobench/formal_runtime_corrected344.py'
    if proof.get('kernel_validator_sha256') != _sha256_file(validator):
        raise ValueError('accepted kernel validator differs')
    preflight = Path(proof['kernel_preflight_path'])
    if _sha256_file(preflight) != proof['kernel_preflight_sha256']:
        raise ValueError('accepted kernel preflight SHA-256 differs')
    check = _load_mapping(preflight, 'accepted kernel preflight')
    if (check.get('actual_kernel_complete_validation_passed') is not True
            or check.get('kernel_sha256') != proof['kernel_sha256']):
        raise ValueError('accepted kernel preflight is incomplete')
    manifest_path = output_root/'daily_supports/manifest.json'
    publication = day_runner._object_publication_for(manifest_path)
    if publication is not None:
        manifest, digest = publication.read_json(manifest_path, with_sha256=True)
    else:
        manifest, digest = _load_mapping(manifest_path, 'accepted manifest'), _sha256_file(manifest_path)
    rows = manifest['files']
    accepted_dates = [row['date'] for row in rows]
    if (digest != proof['manifest_sha256']
            or manifest.get('selected_dates_sha256') != args.expected_dates_sha256
            or len(rows) != proof['completed_date_count']
            or manifest.get('completed_date_count') != len(rows)
            or not rows or accepted_dates != list(dates[:len(rows)])):
        raise ValueError('accepted manifest identity or date coverage differs')
    def controls(row):
        day_root = output_root/'daily_supports'/('date='+row['date'])
        documents = []
        for name, field in (('receipt.json', 'receipt_sha256'), ('input_receipt.json', 'input_receipt_sha256')):
            path = day_root/name
            reader = day_runner._object_publication_for(path)
            if reader is not None:
                document, digest = reader.read_json(path, with_sha256=True)
            else:
                document, digest = _load_mapping(path, name), _sha256_file(path)
            if digest != row[field]:
                raise ValueError('accepted day control SHA-256 differs: '+row['date'])
            documents.append(document)
        receipt, inputs = documents
        if receipt.get('pack_sha256') != row['sha256'] or receipt.get('input_receipt_sha256') != row['input_receipt_sha256']:
            raise ValueError('accepted day artifact binding differs: '+row['date'])
        return row['date'], (row, receipt, inputs)
    with ThreadPoolExecutor(max_workers=16) as readers:
        return dict(readers.map(controls, rows))


def _accepted_day(row, receipt, inputs, identity, compatibility_declaration):
    from algobench.formal_calibration_compatibility import structural_compatibility
    from algobench.formal_calibration_lineage import scientific_code_identity
    from algobench.replay_options import ReplayOptions, CUTOFF_REPLAY
    transition = structural_compatibility(compatibility_declaration, receipt,
        target_scientific_code_sha256=scientific_code_identity()['content_sha256'],
        target_calculation_contract_hash=identity['calculation_contract_hash'],
        feature_scope_identity=receipt['calibration_lineage']['feature_scope_identity'],
        target_replay_options=ReplayOptions(CUTOFF_REPLAY, True).metadata())
    expected = {**identity, 'calculation_contract_hash': receipt['calculation_contract_hash']}
    if any(inputs.get(k) != v for k, v in expected.items() if k != 'business_revision'):
        raise ValueError('accepted day input contract differs: '+row['date'])
    result = {**row, 'source_business_revision': receipt['business_revision'],
        'compatible_for_business_revision': identity['business_revision']}
    if transition:
        result['scientific_compatibility'] = transition
    else:
        result.pop('scientific_compatibility', None)
    return result


def _write_manifest(
    *, output_root: Path, dates: Sequence[str], selected_dates_sha256: str, rows_by_date: Mapping[str, Mapping[str, object]], interval_scope=None
) -> dict[str, object]:
    completed = [day for day in dates if day in rows_by_date]
    manifest = {
        "schema_version": SELECTED_MANIFEST_SCHEMA_VERSION,
        "calibration_scope": interval_scope or calibration_scope(len(dates)),
        "selected_dates_sha256": selected_dates_sha256,
        "selected_date_count": len(dates),
        "completed_date_count": len(completed),
        "dates": completed,
        "files": [dict(rows_by_date[day]) for day in completed],
        "daily_universe_hashes": {
            day: rows_by_date[day]["universe_hash"] for day in completed
        },
    }
    immutable_roots = {str(row["immutable_source_root"]) for row in rows_by_date.values() if row.get("immutable_source_root")}
    if immutable_roots:
        if len(immutable_roots) != 1:
            raise ValueError("selected-date reuse requires one immutable source")
        manifest["immutable_source_root"] = immutable_roots.pop()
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
    publication_records=(),
) -> None:
    completed = [day for day in dates if day in rows_by_date]
    payload = {
        "schema_version": PROGRESS_SCHEMA_VERSION,
        "phase": phase,
        "active_date": active_date,
        "selected_date_count": len(dates),
        "completed_date_count": len(completed),
        "completed_dates": completed,
        "reused_date_count": len(reused_dates),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "published_pack_bytes": sum(int(rows_by_date[day]["bytes"]) for day in completed),
        "published_f40_fact_bytes": sum(int(rows_by_date[day].get('f40_archive_bytes', 0)) for day in completed),
        "cutoff_truncated_blocks": sum(int(rows_by_date[day].get('cutoff_truncated_blocks', 0)) for day in completed),
        "cutoff_unpublished_quantity": sum(int(rows_by_date[day].get('cutoff_unpublished_quantity', 0)) for day in completed),
        "data_source_gap_stock_days": sum(int(rows_by_date[day].get('data_source_gap_stock_days', 0)) for day in completed),
    }
    if publication_records:
        day_runner.publish_control_records([*publication_records, (path, payload)])
    else:
        atomic_write_json(path, payload)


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
    daily_output_root: Path | None = None,
    compress_progress: bool = False,
) -> dict[str, object]:
    summary = _load_mapping(child_root / "run_summary.json", "child run summary")
    correctness = _load_mapping(child_root / "business_correctness.json", "child correctness")
    scratch = _load_mapping(child_root / "scratch_inventory.json", "child scratch inventory")
    source_root = (daily_output_root or child_root) / "daily_supports" / f"date={day}"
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
        "data_source_gap_stock_days": int(summary.get('data_source_gap_stock_days', 0)),
        "data_source_gaps": summary.get('data_source_gaps', []),
        "calibration_lineage": summary.get('calibration_lineage'),
        "scheduler_manifest_sha256": _sha256_file(scheduler_manifest),
        "child_run_summary_sha256": _sha256_file(child_root / "run_summary.json"),
    }
    input_receipt_path = source_root / "input_receipt.json"
    input_receipt_sha256 = atomic_write_json(input_receipt_path, input_receipt)
    day_runner.publish_control_records([
        (receipt_path, {
            **receipt,
            "selected_dates_sha256": selected_dates_sha256,
            "input_receipt_sha256": input_receipt_sha256,
        }),
        (source_root / "day_summary.json", {
            **summary,
            "correctness": correctness,
            "scratch_before_cleanup": scratch,
            "input_receipt_sha256": input_receipt_sha256,
        }),
    ])
    if day_runner.load_reusable_day_pack(
        pack_path,
        receipt_path,
        expected_identity=expected_identity,
        materialize=False,
    ) is None:
        raise ValueError(f"published child receipt failed final verification: {day}")
    final_root = output_root / "daily_supports" / f"date={day}"
    if source_root != final_root:
        from algobench.artifact_io import publish_file, ObjectPublication
        publication = ObjectPublication.for_path(final_root / 'day_pack.arrow')
        occupied = publication.directory_has_entries(final_root) if publication else final_root.exists()
        if occupied:
            raise FileExistsError(f"selected day target already exists: {final_root}")
        if publication is None:
            final_root.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source_root, final_root)
        else:
            for name in ('day_pack.arrow', 'input_receipt.json', 'day_summary.json', 'receipt.json'):
                target = final_root / name
                publish_file(source_root / name, target,
                    object_publication=publication, prepare_parent=False)
            if day_runner.load_reusable_day_pack(final_root / 'day_pack.arrow',
                    final_root / 'receipt.json', expected_identity=expected_identity,
                    materialize=False) is None:
                raise ValueError(f'promoted daily pack failed complete readback: {day}')
    evidence_root = output_root / "daily_evidence" / f"date={day}"
    evidence_publication = day_runner._object_publication_for(evidence_root / 'scheduler_manifest.jsonl')
    if evidence_publication is None:
        evidence_root.mkdir(parents=True, exist_ok=False)
    elif evidence_publication.directory_has_entries(evidence_root):
        raise FileExistsError(f"day evidence already exists: {evidence_root}")
    evidence_sources = [source for source in sorted(scratch_day.glob('scheduler*')) if source.is_file()]
    if compress_progress:
        from _structural_progress_archive import publish_progress_archive
        progress_source = scratch_day / 'scheduler_progress.jsonl'
        publish_progress_archive(progress_source, evidence_root / progress_source.name)
        evidence_sources.remove(progress_source)
    if evidence_sources:
        with ThreadPoolExecutor(max_workers=min(4, len(evidence_sources))) as evidence_uploads:
            from algobench.artifact_io import publish_file, ObjectPublication
            futures = [evidence_uploads.submit(publish_file, source, evidence_root/source.name,
                object_publication=ObjectPublication.for_path(evidence_root/source.name), prepare_parent=False)
                for source in evidence_sources]
            for future in futures:
                future.result()
    _safe_remove_tree(child_root, allowed_root=(scratch_root if scratch_root.resolve() in child_root.resolve().parents else output_root))
    _safe_remove_tree(scratch_day, allowed_root=scratch_root)
    return _manifest_row(output_root, day)


def _priority_codes_from_completed(output_root, day, completed_dates):
    from algobench.formal_f40_stages import _archive_reader
    from calibrate_open5m_f40_stages import _artifact_exists
    costs = {}
    for prior in sorted({value for value in completed_dates if value < day})[-3:]:
        manifest = output_root / 'daily_evidence' / f'date={prior}' / 'scheduler_manifest.jsonl'
        receipt = output_root / 'daily_supports' / f'date={prior}' / 'input_receipt.json'
        if not _artifact_exists(manifest) or not result_builder._mapping_exists(receipt):
            continue
        expected = _load_mapping(receipt, 'priority source input receipt')['scheduler_manifest_sha256']
        with _archive_reader(manifest, expected_sha256=expected) as stream:
            data = stream.read()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f'priority source scheduler identity differs: {prior}')
        for line in data.splitlines():
            row = json.loads(line)
            if row.get('record_type') != 'task' or row.get('status') != 'done':
                continue
            code = str(row['code']).zfill(6)
            seconds = float(row['worker_execution'])
            if not math.isfinite(seconds) or seconds < 0:
                raise ValueError('priority source has an invalid measured worker duration')
            costs[code] = max(costs.get(code, 0.), seconds)
    measured = sorted(costs, key=lambda code: (-costs[code], code))[:4]
    fallback = [code for code in os.environ.get('SIRUI_STRUCTURAL_RANGE_PRIORITY_CODES', '').split(',') if code]
    return tuple(dict.fromkeys([*measured, *fallback]))


@contextmanager
def _child_log(target):
    from algobench.artifact_io import publish_file
    from calibrate_open5m_f40_stages import _artifact_exists
    publication = day_runner._object_publication_for(target)
    if publication is None:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as stream:
            yield stream
        return
    owned = Path(tempfile.mkdtemp(prefix="structural-child-log-", dir=os.environ.get("SIRUI_F40_TEMP_ROOT")))
    path = owned / target.name
    if _artifact_exists(target):
        publication.stage_verified(target, path, expected_sha256=publication.readback_sha256(target),
                                   maximum_bytes=max(1, publication.object_size(target)))
    try:
        with path.open("a", encoding="utf-8") as stream:
            yield stream
    finally:
        if path.is_file():
            publish_file(path, target, object_publication=publication, prepare_parent=False, remove_source=True)
            owned.rmdir()


def _run_child(
    *, config_path: Path, day: str, child_root: Path, scratch_day: Path, revision: str, log_path: Path, kernel_bundle=None, reuse_depth_root=None, daily_output_root=None, cancel_event=None, priority_codes=None, source_complete=None, bounded_kernel_sha256=None, structural_native_build=None, prepared_mysql=None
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
    if kernel_bundle is not None:
        command.extend(["--kernel-bundle", str(kernel_bundle)])
    if structural_native_build is not None:
        command.extend(["--structural-native-build", str(structural_native_build)])
    if prepared_mysql:
        command.extend(['--prepared-mysql',prepared_mysql['path'],'--prepared-mysql-sha256',prepared_mysql['sha256']])
    if bounded_kernel_sha256 is not None:
        command.extend(["--bounded-kernel-sha256", bounded_kernel_sha256])
    if reuse_depth_root is not None:
        command.extend(["--reuse-depth-root", str(reuse_depth_root)])
    if daily_output_root is not None:
        command.extend(["--daily-output-root", str(daily_output_root)])
    ready_path = child_root / 'source_ready.json'
    if source_complete is not None:
        if ready_path.exists() or cancel_event is None:
            raise ValueError('source handoff requires a fresh child and a cancellation owner')
        command.extend(['--source-ready-path', str(ready_path)])
    execution = {}
    if priority_codes is not None:
        child_env = os.environ.copy()
        child_env['SIRUI_STRUCTURAL_RANGE_PRIORITY_CODES'] = ','.join(priority_codes)
        execution['env'] = child_env
    started = time.perf_counter()
    with _child_log(log_path) as log:
        log.write(f"[{datetime.now(timezone.utc).isoformat()}] start attempt\n")
        log.flush()
        if cancel_event is None:
            result = subprocess.run(command, cwd=REPO_ROOT, stdout=log,
                                    stderr=subprocess.STDOUT, check=False, **execution)
            returncode = result.returncode
        else:
            notified = False
            with subprocess.Popen(command, cwd=REPO_ROOT, stdout=log,
                    stderr=subprocess.STDOUT, start_new_session=os.name == "posix", **execution) as process:
                try:
                    while process.poll() is None:
                        if source_complete is not None and not notified and ready_path.is_file():
                            ready = _load_mapping(ready_path, 'source handoff')
                            if ready != dict(date=day, native_source_complete=True):
                                raise ValueError('source handoff identity differs')
                            source_complete()
                            notified = True
                        if cancel_event.wait(.25):
                            raise RuntimeError(f"date collection cancelled after another date failed: {day}")
                finally:
                    if process.poll() is None:
                        if os.name == "posix":
                            os.killpg(process.pid, signal.SIGTERM)
                        else:
                            import psutil
                            for child in psutil.Process(process.pid).children(recursive=True):
                                child.kill()
                            process.kill()
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            if os.name == "posix":
                                os.killpg(process.pid, signal.SIGKILL)
                            else:
                                process.kill()
                            process.wait()
                returncode = process.returncode
        wall = time.perf_counter() - started
        log.write(
            f"[{datetime.now(timezone.utc).isoformat()}] exit={returncode} wall_seconds={wall:.9f}\n"
        )
    if returncode != 0:
        raise RuntimeError(f"single-day calibration exited {returncode}: {day}")
    return wall


def validate_collection_resources(config, concurrency):
    if concurrency not in (1, 2):
        raise ValueError("collection day concurrency must be one or two")
    resources = config["structural_calibration"]["resource"]
    if (concurrency == 1 and resources.get("shared_compute_slots") is None
            and not config["structural_calibration"].get("feature_scope_identity")):
        return
    computes = int(resources["compute_workers"]) * concurrency
    parsers = int(resources["parser_threads_per_stream"]) * concurrency
    shared_slots = resources.get("shared_compute_slots")
    slot_root = os.environ.get('SIRUI_STRUCTURAL_CPU_SLOT_ROOT')
    if config['structural_calibration'].get('feature_scope_identity') and slot_root:
        settings = day_runner.collection_scheduler_settings(resources)
        capacity = int(os.environ.get('SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY', '12'))
        parsers = settings.parser_threads_per_stream
        memory = int(os.environ.get('SIRUI_STRUCTURAL_DAY_MEMORY_BUDGET_BYTES',
            resources.get('streaming_memory_budget_bytes', 0)))
        if (os.name != 'posix' or 'hdd-store' in Path(slot_root).resolve().parts
                or not 1 <= parsers <= 4 or not parsers < capacity <= 16
                or settings.compute_workers + parsers > capacity
                or not settings.compute_workers <= settings.streaming_compute_workers_after_extraction <= 16
                or memory <= 0 or memory * concurrency > 64 * 1024**3
                or int(resources['extract_workers']) != 1
                or int(resources['worker_internal_threads']) != 1):
            raise ValueError('date pipeline exceeds its shared CPU or sixty-four-GiB input budget')
        return
    if shared_slots is not None:
        slot_root = os.environ.get("SIRUI_STRUCTURAL_CPU_SLOT_ROOT")
        capacity = int(os.environ.get("SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY", "12"))
        if (not 1 <= int(shared_slots) <= 16 or capacity != int(shared_slots) or os.name != "posix" or not slot_root
                or "hdd-store" in Path(slot_root).resolve().parts):
            raise ValueError("shared collection requires matching local Linux CPU slots")
        if int(resources["compute_workers"]) > int(shared_slots):
            raise ValueError("each shared collection pool is limited to the shared CPU slots")
        computes = int(shared_slots)
    if (shared_slots is None and computes > 12) or parsers > 4 or computes + parsers > 16:
        raise ValueError("overlapping collection exceeds 12 compute and 4 parser workers or the shared sixteen-core budget")
    if not int(resources['compute_workers']) <= int(resources.get('compute_workers_after_extraction', resources['compute_workers'])) <= 16:
        raise ValueError('post-extraction workers must fit the pure-compute sixteen-core budget')
    if int(resources["extract_workers"]) != 1 or int(resources["worker_internal_threads"]) != 1:
        raise ValueError("overlapping collection requires one extractor and one internal thread per day")


def validate_t1_collection(config, concurrency, stop_after_collection):
    if not stop_after_collection or concurrency not in (1, 2):
        raise ValueError('T1 collection requires structural-only freeze and at most two dates')
    if concurrency == 2 and (not day_runner.child_runs_in_scratch(config)
            or not config['structural_calibration'].get('preserve_failed_day')
            or not os.environ.get('SIRUI_STRUCTURAL_CPU_SLOT_ROOT')
            or int(os.environ.get('SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY', '0')) != 16):
        raise ValueError('T1 date overlap requires local children, retained failures and shared sixteen-core slots')
    validate_collection_resources(config, concurrency)


def _bounded_collection(dates, worker, concurrency):
    if concurrency == 1:
        for day in dates:
            yield day, worker(day)
        return
    cancelled = threading.Event()
    iterator = iter(dates)
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        pending = {}
        def submit_next():
            try:
                day = next(iterator)
            except StopIteration:
                return
            pending[executor.submit(worker, day, cancelled)] = day
        for _ in range(concurrency):
            submit_next()
        try:
            while pending:
                completed, _ = wait(pending, return_when=FIRST_COMPLETED)
                if any(future.exception() is not None for future in completed):
                    cancelled.set()
                    next(future for future in completed if future.exception() is not None).result()
                for future in completed:
                    yield pending.pop(future), future.result()
                    submit_next()
        finally:
            if pending:
                cancelled.set()
                for future in pending:
                    future.cancel()


def _ordered_t1_collection(dates, worker, *, state_path):
    from contextlib import closing
    from snapshot.day_pipeline import DayPipeline
    pipeline = DayPipeline(max_days=2)
    try:
        with closing(pipeline.map(dates,
                lambda day, source_complete: worker(day, pipeline.stopped, source_complete))) as results:
            for result in results:
                if result.error is not None:
                    raise result.error
                if pipeline.stopped.is_set():
                    raise RuntimeError('T1 date preparation failed; no further dates may be signed')
                yield result.item, result.value
    finally:
        atomic_write_json(state_path, dict(schema_version='open5m-t1-date-pipeline-v1',
            peak_days=pipeline.peak_days, dispatched=pipeline.dispatched,
            accepted=pipeline.delivered, unaccepted=pipeline.unaccepted,
            publication_contract='only the ordered parent writes persistent daily artifacts'))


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
    daily_source_root: Path | None = None,
    interval_scope=None,
) -> dict[str, object]:
    summaries = [
        _load_mapping(
            (daily_source_root or output_root) / "daily_supports" / f"date={day}" / "day_summary.json",
            "day summary",
        )
        for day in dates
    ]
    daily_walls = [float(row["business_command_wall_seconds"]) for row in summaries]
    publication = day_runner._object_publication_for(output_root/'retries'/'__listing__.json')
    retry_paths = (publication.json_paths(output_root/'retries') if publication is not None else
        sorted((output_root/'retries').glob('*.json')) if (output_root/'retries').is_dir() else [])
    retry_rows = [
        _load_mapping(path, "retry record")
        for path in retry_paths
    ]
    inventory = _tree_inventory(scratch_root)
    scratch_orphans = inventory["files"]
    summary = {
        "schema_version": RUN_SUMMARY_SCHEMA_VERSION,
        "status": "complete",
        "business_exit_code": 0,
        "business_revision": revision,
        "calibration_scope": interval_scope or calibration_scope(len(dates)),
        "selected_dates_sha256": selected_dates_sha256,
        "completed_date_count": len(dates),
        "completed_dates": list(dates),
        "reused_dates": list(reused_dates),
        "year_counts": dict(sorted(Counter(day[:4] for day in dates).items())),
        "month_counts": dict(sorted(Counter(day[:7] for day in dates).items())),
        "stock_days": sum(int(row["stock_days"]) for row in summaries),
        "evidence_stock_days": sum(int(row["evidence_stock_days"]) for row in summaries),
        "no_evidence_stock_days": sum(int(row["no_evidence_stock_days"]) for row in summaries),
        "data_source_gap_stock_days": sum(int(row.get('data_source_gap_stock_days', 0)) for row in summaries),
        "cutoff_truncated_blocks": sum(int((row.get('calibration_lineage') or {}).get('cutoff_truncated_blocks', 0)) for row in summaries),
        "cutoff_unpublished_quantity": sum(int((row.get('calibration_lineage') or {}).get('cutoff_unpublished_quantity', 0)) for row in summaries),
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
            day_runner.artifact_size((daily_source_root or output_root) / "daily_supports" / f"date={day}" / "day_pack.arrow")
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


def validate_bounded_destination(args):
    from _factor_speed_storage import SZSE_TRIAL
    root = Path("/home/wenjie/hdd-store/outputs/sirui") / SZSE_TRIAL
    output = args.output_root.resolve()
    kernel = args.kernel_bundle.resolve() if args.kernel_bundle else None
    if (kernel is None or root not in kernel.parents or root not in output.parents
            or kernel.parent == output or kernel.parent in output.parents or output in kernel.parents):
        raise ValueError("bounded structural collection needs its interval kernel and a separate trial output")
    from build_open5m_runtime_parameters import read_document
    stored = read_document(output / "run_identity.json", optional=True)
    previous = stored[0] if stored else None
    if previous is not None:
        expected = dict(timing_only=True, bounded_kernel_sha256=args.bounded_kernel_sha256,
                        business_revision=args.expected_revision, config_sha256=_sha256_file(args.config),
                        selected_dates_sha256=args.expected_dates_sha256)
        fixed_root = getattr(args, "fixed_v7_stage_root", None)
        expected["fixed_v7_stage_root"] = str(fixed_root.resolve()) if fixed_root else None
        native_build = getattr(args, "structural_native_build", None)
        expected["structural_native_build_sha256"] = _sha256_file(native_build) if native_build else None
        assignment_build = getattr(args, "f40_assignment_build", None)
        expected["f40_assignment_build_sha256"] = _sha256_file(assignment_build) if assignment_build else None
        from snapshot.native_doris_prepared import prepared_mysql_identity
        expected['prepared_mysql'] = prepared_mysql_identity(getattr(args,'prepared_mysql',None),
            expected_sha256=getattr(args,'prepared_mysql_sha256',None))
        if any(previous.get(k) != v for k, v in expected.items()):
            raise ValueError("bounded resume requires the original dates, configuration, kernel and revision")


def run(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    from snapshot.native_doris_prepared import prepared_mysql_identity
    prepared = prepared_mysql_identity(getattr(args,'prepared_mysql',None),
        expected_sha256=getattr(args,'prepared_mysql_sha256',None))
    output_root = args.output_root.resolve()
    immutable_source = getattr(args, "reuse_completed_root", None)
    if immutable_source is not None:
        immutable_source = immutable_source.resolve()
        if output_root == immutable_source or immutable_source in output_root.parents:
            raise ValueError("output must be outside the immutable completed source")
    f40_reuse_roots = tuple(Path(path).resolve(strict=True) for path in getattr(args, "reuse_f40_root", ()))
    if f40_reuse_roots and immutable_source is None:
        raise ValueError("additional F40 sources require an immutable completed day source")
    for prior in f40_reuse_roots:
        if not prior.is_dir() or output_root == prior or prior in output_root.parents or output_root in prior.parents:
            raise ValueError("output must be outside each immutable F40 source directory")
    scratch_root = args.scratch_root.resolve()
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
    bounded_kernel = None
    collection_date = getattr(args, "collection_only_date", None) or (
        tuple(args.collection_only_dates) if getattr(args, "collection_only_dates", None) else None)
    if getattr(args, "bounded_kernel_sha256", None):
        from algobench.formal_runtime_corrected344 import validate_trial_cohort
        validate_bounded_destination(args)
        if (getattr(args, "stop_after_collection", False) or immutable_source is not None
                or getattr(args, "accepted_resume_proof", None)):
            raise ValueError("bounded parameter freezing requires its own verified interval support files")
        bounded_kernel = _load_mapping(args.kernel_bundle, "bounded kernel")
        validate_trial_cohort(bounded_kernel, dates, args.expected_dates_sha256)
    else:
        validate_date_inventory(args.expected_date_count, args.expected_dates_sha256)
    from algobench.formal_runtime_corrected344 import BOUNDED_EVALUATION
    scope_kwargs = {"interval_scope": BOUNDED_EVALUATION} if bounded_kernel is not None else {}
    if collection_date is not None and (immutable_source is not None or f40_reuse_roots):
        raise ValueError("collection benchmark cannot reuse completed dates")
    run_dates = collection_dates(dates, collection_date, bounded=bounded_kernel is not None)
    if getattr(args, 'accepted_resume_proof', None) and (collection_date is not None or immutable_source is not None):
        raise ValueError('accepted resume requires the original full-period output root')
    accepted_rows = _accepted_resume(args, dates, output_root)
    if collection_date is not None:
        for path in (output_root / "daily_supports", output_root / ".day_runs", scratch_root):
            publisher = day_runner._object_publication_for(path / 'manifest.json')
            occupied = publisher.directory_has_entries(path) if publisher else path.exists() and any(path.iterdir())
            if occupied:
                raise ValueError("single-day collection requires fresh output and scratch")
    raw_config = day_runner._load_raw_config(config_path)
    assignment_build = getattr(args, "f40_assignment_build", None)
    assignment_identity = None
    if assignment_build is not None:
        from algobench.formal_calibration_assignment_native import load_calibration_assignment
        if not day_runner.uses_f40_sources(raw_config):
            raise ValueError("F40 assignment build requires a staged F40 calibration")
        assignment_build = str(assignment_build.resolve(strict=True))
        assignment_identity = load_calibration_assignment(assignment_build).identity
    from algobench.formal_calibration_scope import T1_STRUCTURAL_GROUPS, configured_parameter_groups
    storage_budget = None
    if configured_parameter_groups(raw_config) == T1_STRUCTURAL_GROUPS:
        validate_t1_collection(raw_config, getattr(args, 'collection_day_concurrency', 1),
            getattr(args, 'stop_after_collection', False) or collection_date is not None)
        from _open5m_t1_storage import T1StorageBudget
        storage_budget = T1StorageBudget(output_root=output_root, scratch_root=scratch_root,
            progress_path=args.progress_path.absolute())
    from algobench.formal_calibration_compatibility import load_compatibility_declaration, compatibility_reference
    declaration_path = getattr(args, 'compatibility_declaration', None)
    declaration_sha = getattr(args, 'expected_compatibility_sha256', None)
    if bool(declaration_path) != bool(declaration_sha):
        raise ValueError('structural compatibility requires a declaration and its SHA-256')
    compatibility_declaration = (load_compatibility_declaration(declaration_path, declaration_sha)
        if declaration_path is not None else None)
    from algobench.formal_calibration_source_gaps import calibration_replay_context
    replay_options, source_gap_registry = calibration_replay_context(json.dumps(raw_config, sort_keys=True))
    validate_collection_resources(raw_config, getattr(args, "collection_day_concurrency", 1))
    if getattr(args, "reuse_depth_root", None) is not None:
        day_runner.validate_depth_reuse_source(args.reuse_depth_root)
    stage_kernel = getattr(args, "kernel_bundle", None)
    fixed_sources = fixed_stages = None
    fixed_root = getattr(args, "fixed_v7_stage_root", None)
    if fixed_root is not None:
        from algobench.formal_runtime_corrected344 import fixed_v7_stage_sources, read_fixed_v7_stages
        fixed_sources = fixed_v7_stage_sources(fixed_root)
        fixed_stages = read_fixed_v7_stages(fixed_sources, dates)
        stage_kernel = Path(fixed_sources["kernel"]["path"])
    bounded_args = (dict(bounded_sha256=args.bounded_kernel_sha256, day=dates[0])
                    if bounded_kernel is not None and fixed_sources is None else {})
    initial_parameters, kernel_identity = day_runner.load_calibration_kernels(stage_kernel, **bounded_args)
    if kernel_identity and kernel_identity.get("parameter_table") and collection_date is None:
        if getattr(args, "r19_runtime", None) is None:
            raise ValueError("grouped full-period calibration requires the frozen R19 runtime")
        from algobench.formal_structural_binding import validate_runtime_parameters
        from build_open5m_runtime_parameters_v2 import R19_CONTENT_SHA256
        r19 = _load_mapping(args.r19_runtime, "R19 runtime")
        validate_runtime_parameters(r19)
        if r19["bundle_content_sha256"] != R19_CONTENT_SHA256:
            raise ValueError("R19 runtime differs from the authorized source")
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
    if raw_config["structural_calibration"].get("feature_scope_identity"):
        if kernel_identity is not None and kernel_identity.get("parameter_table"):
            raise ValueError("corrected 344 requires global shared kernels")
        if collection_date is None:
            if kernel_identity is None:
                raise ValueError("corrected 344 requires its current frozen six kernels")
            from algobench.formal_runtime_corrected344 import validate_replay_receipts
            if accepted_rows is None and bounded_kernel is None:
                validate_replay_receipts(_load_mapping(Path(args.kernel_bundle), "kernel calibration"))
    cfg, calendar = _load_context(config_path, dates)
    if not set(dates).issubset(calendar):
        raise AssertionError("selected date calendar validation drifted")
    publication = day_runner._object_publication_for(output_root / 'run_identity.json')
    if publication is None:
        output_root.mkdir(parents=True, exist_ok=True)
    scratch_root.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        output_root / "run_identity.json",
        {
            "schema_version": "open5m-structural-calibration-selected-run-identity-v1",
            "mode": MODE,
            "business_revision": args.expected_revision,
            "numerical_kernel_revision": args.expected_revision,
            "config_path": str(config_path),
            "config_sha256": _sha256_file(config_path),
            "selected_dates_path": str(dates_path),
            "selected_dates_sha256": args.expected_dates_sha256,
            "selected_dates": list(dates),
            "collection_only_date": collection_date,
            **({"structural_native_build_sha256": _sha256_file(args.structural_native_build)}
               if getattr(args, "structural_native_build", None) else {}),
            **({"f40_assignment_build_sha256": assignment_identity["build_manifest_sha256"]}
               if assignment_identity is not None else {}),
            **({'prepared_mysql': prepared} if prepared else {}),
            **({"fixed_v7_stage_root": str(fixed_root.resolve())} if fixed_root else {}),
            "execution_dates": list(run_dates),
            **({"bounded_kernel_sha256": args.bounded_kernel_sha256, "timing_only": True} if bounded_kernel is not None else {}),
            "immutable_source_root": str(immutable_source) if immutable_source is not None else None,
            "immutable_f40_reuse_roots": [str(path) for path in f40_reuse_roots],
            "formal_calendar_date_count_between_bounds": len(calendar),
            "resources": raw_config["structural_calibration"]["resource"],
            "replay_options": replay_options.metadata(),
            "source_gap_registry": (dict(path=source_gap_registry['path'], sha256=source_gap_registry['sha256'])
                if source_gap_registry else None),
            "collection_day_concurrency": getattr(args, "collection_day_concurrency", 1),
            "compatibility_declaration": (compatibility_reference(compatibility_declaration)
                if compatibility_declaration else None),
            "child_runs_in_scratch": day_runner.child_runs_in_scratch(raw_config),
        },
    )

    rows_by_date: dict[str, Mapping[str, object]] = {}
    expected_by_date: dict[str, tuple[dict[str, object], dict[str, object]]] = {}
    reused_dates: list[str] = []
    for day in run_dates:
        identity, metadata = _expected_day_identity(
            cfg=cfg,
            config_path=config_path,
            day=day,
            revision=args.expected_revision,
        )
        day_runner.bind_calibration_dependencies(identity, stage_kernel, getattr(args, "reuse_depth_root", None))
        expected_by_date[day] = (identity, metadata)
        if accepted_rows is not None and day in accepted_rows:
            row = _accepted_day(*accepted_rows[day], identity, compatibility_declaration)
            rows_by_date[day] = row
            reused_dates.append(day)
            continue
        row = _validate_completed_day(
            output_root=immutable_source or output_root,
            day=day,
            expected_identity=identity,
            selected_dates_sha256=args.expected_dates_sha256,
            source_gap_registry=source_gap_registry,
            compatibility_declaration=compatibility_declaration,
            **({"read_only": True} if immutable_source is not None else {}),
        )
        if immutable_source is not None:
            if row is None:
                raise ValueError(f"immutable completed day failed validation: {day}")
            row["immutable_source_root"] = str(immutable_source)
        if row is not None:
            rows_by_date[day] = row
            reused_dates.append(day)
            if len(reused_dates) % 16 == 0:
                _write_progress(path=args.progress_path.absolute(), dates=dates,
                    rows_by_date=rows_by_date, phase="validating_completed_dates",
                    active_date=day, reused_dates=reused_dates)
        else:
            date_root = output_root / "daily_supports" / f"date={day}"
            occupied = publication.directory_has_entries(date_root) if publication else date_root.exists()
            if occupied:
                if raw_config['structural_calibration'].get('preserve_failed_day', False):
                    raise ValueError(f'published date identity differs; retained for inspection: {day}')
                _invalid_published_day_record(
                    output_root=output_root,
                    day=day,
                    date_root=date_root,
                    reason="published day failed receipt, identity, content-hash, or completeness validation",
                )
                _safe_remove_tree(date_root, allowed_root=output_root)
    if rows_by_date:
        _write_manifest(output_root=output_root, dates=dates,
            selected_dates_sha256=args.expected_dates_sha256, rows_by_date=rows_by_date, **scope_kwargs)
        _write_progress(path=args.progress_path.absolute(), dates=dates,
            rows_by_date=rows_by_date, phase="resume_validation_complete", reused_dates=reused_dates)

    concurrency = getattr(args, "collection_day_concurrency", 1)
    staged_t1 = storage_budget is not None and concurrency == 2
    if storage_budget is not None:
        storage_budget.collection_day_concurrency = concurrency
        storage_budget.checkpoint(rows_by_date)
    child_owner = scratch_root if day_runner.child_runs_in_scratch(raw_config) else output_root
    workload_dates = list(rows_by_date)
    workload_lock = threading.Lock()
    def collect_day(day, cancel_event=None, source_complete=None):
        with workload_lock:
            priority_sources = tuple(workload_dates)
        priority_codes = _priority_codes_from_completed(output_root, day, priority_sources)
        identity, metadata = expected_by_date[day]
        child_root = child_owner / ".day_runs" / f"date={day}"
        scratch_day = scratch_root / f"date={day}"
        if child_root.exists() or scratch_day.exists():
            if staged_t1:
                raise ValueError(f'T1 unsigned local date retained for inspection: {day}')
            _retry_record(
                output_root=output_root,
                day=day,
                attempt=0,
                reason="stale unpublished state found during resume",
                child_root=child_root,
                scratch_day=scratch_day,
            )
            _safe_remove_tree(child_root, allowed_root=child_owner)
            _safe_remove_tree(scratch_day, allowed_root=scratch_root)
        for attempt in range(1, args.max_day_attempts + 1):
            log_name = f"date={day}-attempt={attempt:02d}.log"
            log_path = (child_root if staged_t1 else output_root / 'daily_logs') / log_name
            try:
                collection_started = time.perf_counter()
                child_command_seconds = _run_child(
                    config_path=config_path,
                    day=day,
                    child_root=child_root,
                    scratch_day=scratch_day,
                    revision=args.expected_revision,
                    log_path=log_path,
                    kernel_bundle=stage_kernel,
                    **({"structural_native_build": args.structural_native_build} if getattr(args,"structural_native_build",None) else {}),
                    **({'prepared_mysql': prepared} if prepared else {}),
                    reuse_depth_root=getattr(args, "reuse_depth_root", None),
                    daily_output_root=None if staged_t1 else output_root,
                    priority_codes=priority_codes,
                    **({"bounded_kernel_sha256": args.bounded_kernel_sha256} if bounded_args else {}),
                    **({"cancel_event": cancel_event} if cancel_event is not None else {}),
                    **({'source_complete': source_complete} if source_complete is not None else {}),
                )
                scratch_bytes = int(_tree_inventory(scratch_day)["total_bytes"])
                if staged_t1:
                    return (dict(child_root=child_root, scratch_day=scratch_day, log_path=log_path),
                        scratch_bytes, collection_started, child_command_seconds)
                row = _publish_child_day(
                    output_root=output_root,
                    scratch_root=scratch_root,
                    child_root=child_root,
                    scratch_day=scratch_day,
                    day=day,
                    expected_identity=identity,
                    expected_metadata=metadata,
                    selected_dates_sha256=args.expected_dates_sha256,
                    daily_output_root=output_root,
                    compress_progress=storage_budget is not None,
                )
                break
            except Exception as exc:
                if staged_t1:
                    raise
                _retry_record(
                    output_root=output_root,
                    day=day,
                    attempt=attempt,
                    reason=f"{type(exc).__name__}: {exc}",
                    child_root=child_root,
                    scratch_day=scratch_day,
                )
                if raw_config['structural_calibration'].get('preserve_failed_day', False):
                    raise
                _safe_remove_tree(child_root, allowed_root=child_owner)
                _safe_remove_tree(scratch_day, allowed_root=scratch_root)
                if attempt >= args.max_day_attempts:
                    raise
        with workload_lock:
            workload_dates.append(day)
        return row, scratch_bytes, collection_started, child_command_seconds
    scratch_peak = 0
    pending_dates = [day for day in run_dates if day not in rows_by_date]
    _write_progress(path=args.progress_path.absolute(), dates=dates,
        rows_by_date=rows_by_date, phase="computing_dates", reused_dates=reused_dates)
    collection = (_ordered_t1_collection(pending_dates, collect_day,
        state_path=args.progress_path.absolute().parent / 'date_pipeline.json') if staged_t1
        else _bounded_collection(pending_dates, collect_day, concurrency))
    from contextlib import closing
    with closing(collection):
        for day, (row, scratch_bytes, collection_started, child_command_seconds) in collection:
            if staged_t1:
                from algobench.artifact_io import publish_file, ObjectPublication
                from algobench.formal_parallel_structural_pairs import structural_cpu_slot
                identity, metadata = expected_by_date[day]
                with structural_cpu_slot(os.environ['SIRUI_STRUCTURAL_CPU_SLOT_ROOT'], capacity=16):
                    target = output_root / 'daily_logs' / row['log_path'].name
                    log_publication = ObjectPublication.for_path(target)
                    publish_file(row['log_path'], target, object_publication=log_publication,
                                 prepare_parent=log_publication is None)
                    row = _publish_child_day(output_root=output_root, scratch_root=scratch_root,
                        child_root=row['child_root'], scratch_day=row['scratch_day'], day=day,
                        expected_identity=identity, expected_metadata=metadata,
                        selected_dates_sha256=args.expected_dates_sha256, compress_progress=True)
                with workload_lock:
                    workload_dates.append(day)
            rows_by_date[day] = row
            scratch_peak = max(scratch_peak, scratch_bytes)
            _write_manifest(output_root=output_root, dates=dates,
                selected_dates_sha256=args.expected_dates_sha256, rows_by_date=rows_by_date, **scope_kwargs)
            atomic_write_json(output_root / "daily_evidence" / f"date={day}" / "collection_timing.json", {
                "date": day, "child_command_wall_seconds": child_command_seconds,
                "collection_and_publication_wall_seconds": time.perf_counter() - collection_started,
                "boundary": "before child launch through child exit, daily publication validation and manifest write",
                "collection_day_concurrency": concurrency,
            })
            _write_progress(path=args.progress_path.absolute(), dates=dates,
                rows_by_date=rows_by_date, phase="date_published", active_date=day, reused_dates=reused_dates)
            if storage_budget is not None:
                storage_budget.checkpoint(rows_by_date, day=day,
                    day_seconds=time.perf_counter() - collection_started)
            print(json.dumps({"date": day, "completed": len(rows_by_date), "selected": len(dates),
                              "pack_bytes": row["bytes"]}, ensure_ascii=False, sort_keys=True), flush=True)

    if collection_date is not None or getattr(args, 'stop_after_collection', False):
        verified = all(_validate_completed_day(output_root=output_root, day=day,
            expected_identity=expected_by_date[day][0],
            selected_dates_sha256=args.expected_dates_sha256, source_gap_registry=source_gap_registry,
            compatibility_declaration=compatibility_declaration) is not None for day in run_dates
            if accepted_rows is None or day not in accepted_rows)
        if not verified or (collection_date is not None and reused_dates) or set(rows_by_date) != set(run_dates):
            raise RuntimeError("collection publication validation failed")
        summary = _summarize_run(output_root=output_root, scratch_root=scratch_root,
            dates=run_dates, revision=args.expected_revision,
            selected_dates_sha256=args.expected_dates_sha256,
            wall_seconds=time.perf_counter() - started, reused_dates=())
        summary.update(calibration_scope="selected_date_collection_only",
            authorized_date_count=len(dates), scratch_peak_bytes=scratch_peak,
            excluded_stages=["f40_cross_date_episode_gates", "f40_search_gates",
                "f40_cost_scale", "f40_exact_matching", "f40_chain_length_scale",
                "structural_parameter_merge", "runtime_parameter_publication"])
        correctness = {
            "schema_version": "open5m-selected-collection-correctness-v1",
            "passed": not summary["scratch_orphan_files"],
            "date": collection_date if isinstance(collection_date, str) else None,
            "dates": list(run_dates), "published_day_verified": True,
            "authorized_date_count": len(dates), "completed_date_count": len(run_dates)}
        if summary["scratch_orphan_files"]:
            raise RuntimeError("single-day collection scratch contains orphan files")
        _write_progress(path=args.progress_path.absolute(), dates=dates,
            rows_by_date=rows_by_date, phase="collection_complete", publication_records=[
                (output_root / "run_summary.json", summary),
                (output_root / "business_correctness.json", correctness)])
        if collection_date is None:
            bundle, acceptance = result_builder.build_selected_date_bundle(output_root=output_root,
                expected_dates=dates, expected_revision=args.expected_revision,
                expected_dates_sha256=args.expected_dates_sha256,
                active_groups=tuple(raw_config['structural_calibration']['parameter_groups']), structural_only=True,
                compatibility_declaration=compatibility_declaration,
                target_calculation_contract_hash=next(iter(expected_by_date.values()))[0]['calculation_contract_hash'])
            atomic_write_json(output_root / 'FROZEN_STRUCTURAL_CORE_BUNDLE.json', bundle)
            atomic_write_json(output_root / 'STRUCTURAL_COLLECTION_COMPLETE.json', dict(
                status='complete', revision=args.expected_revision, date_count=len(dates),
                bundle_sha256=_sha256_file(output_root / 'FROZEN_STRUCTURAL_CORE_BUNDLE.json'),
                acceptance=acceptance))
        return 0
    if tuple(day for day in dates if day in rows_by_date) != tuple(dates):
        raise RuntimeError("selected-date run ended without all authorized dates")
    manifest = _write_manifest(
        output_root=output_root,
        dates=dates,
        selected_dates_sha256=args.expected_dates_sha256,
        rows_by_date=rows_by_date, **scope_kwargs,
    )
    if int(manifest["completed_date_count"]) != len(dates):
        raise RuntimeError("selected-date cumulative manifest is incomplete")
    _write_progress(
        path=args.progress_path.absolute(),
        dates=dates,
        rows_by_date=rows_by_date,
        phase="merging",
        reused_dates=reused_dates,
    )
    f40_started = time.perf_counter()
    if day_runner.uses_f40_sources(raw_config):
        from calibrate_open5m_f40_stages import calibrate_f40_stages
        stage_admission = None
        admission_root = getattr(args, 'f40_stage_admission_root', None)
        if admission_root is not None:
            from benchmark_open5m_calibration_v7 import DATES, admit_f40_stage
            def stage_admission(stage, parameters, theta_length, manifests):
                sources = {day: manifests[day] for day in DATES}
                root = admission_root / stage
                admit_f40_stage(output_root=root, sources=sources, stage=stage,
                    parameters=parameters, theta_length=theta_length, progress_path=args.progress_path.absolute())
                return root / 'workers-16'
        calibrate_f40_stages(output_root=output_root, dates=dates, revision=args.expected_revision,
            dates_sha256=args.expected_dates_sha256, workers=getattr(args, "f40_workers", 2),
            day_concurrency=getattr(args, "f40_day_concurrency", 1), progress_path=args.progress_path.absolute(),
            component_workers=getattr(args, "f40_component_workers", 1),
            initial_parameters=initial_parameters,
            source_root=immutable_source, reuse_root=immutable_source, reuse_roots=f40_reuse_roots,
            stage_admission=stage_admission, **({"fixed_stages": fixed_stages} if fixed_stages is not None else {}),
            **({"assignment_build": assignment_build} if assignment_build is not None else {}))
    f40_seconds = time.perf_counter() - f40_started
    merge_started = time.perf_counter()
    first_bundle, first_correctness = result_builder.build_selected_date_bundle(
        output_root=output_root,
        expected_dates=dates,
        expected_revision=args.expected_revision,
        expected_dates_sha256=args.expected_dates_sha256,
        compatibility_declaration=compatibility_declaration,
        target_calculation_contract_hash=next(iter(expected_by_date.values()))[0]['calculation_contract_hash'],
        **({"bounded_kernel": bounded_kernel} if bounded_kernel is not None else {}),
        **({"fixed_stage_sources": fixed_sources} if fixed_sources is not None else {}),
        r19_runtime=(args.r19_runtime if kernel_identity and kernel_identity.get("parameter_table") else None),
        active_groups=(tuple(raw_config["structural_calibration"]["parameter_groups"])
                       if raw_config["structural_calibration"].get("feature_scope_identity") else None),
    )
    first_bytes = result_builder.canonical_bytes(first_bundle)
    determinism = {
        "schema_version": "open5m-structural-calibration-merge-receipt-v2",
        "passed": True,
        "bundle_logical_sha256": hashlib.sha256(first_bytes).hexdigest(),
        "merge_repetitions": 1,
        "verification_scope": "single canonical merge; input-order and batch invariance covered by tests",
    }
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
        daily_source_root=immutable_source, **scope_kwargs,
    )
    summary["scratch_peak_bytes"] = scratch_peak
    summary["f40_stages_wall_seconds"] = f40_seconds
    summary["structural_merge_and_write_wall_seconds"] = time.perf_counter() - merge_started
    summary["final_bundle_sha256"] = _sha256_file(output_root / "calibration_bundle.json")
    atomic_write_json(output_root / "run_summary.json", summary)
    if summary["scratch_orphan_files"]:
        raise RuntimeError("selected-date scratch contains orphan files")
    _write_progress(
        path=args.progress_path.absolute(),
        dates=dates,
        rows_by_date=rows_by_date,
        phase="complete",
        reused_dates=reused_dates,
    )
    return 0


def collection_dates(dates: Sequence[str], selected: str | Sequence[str] | None, *, bounded: bool = False) -> tuple[str, ...]:
    if selected is None:
        return tuple(dates)
    requested = (selected,) if isinstance(selected, str) else tuple(selected)
    authorized_size = 1 <= len(dates) <= 5 if bounded else len(dates) in (200, 601)
    if (not authorized_size or not 1 <= len(requested) <= 2
            or len(set(requested)) != len(requested) or not set(requested).issubset(dates)):
        raise ValueError("collection date must belong to the complete authorized date list")
    return tuple(day for day in dates if day in requested)


def publish_runtime(args):
    if getattr(args, "bounded_kernel_sha256", None):
        from algobench.formal_evaluation_specs import load_formal_evaluation_specs
        from algobench.formal_runtime_corrected344 import build_runtime_parameters_corrected344
        from build_open5m_runtime_parameters import read_document
        kernel, digest = read_document(args.kernel_bundle)
        if digest != args.bounded_kernel_sha256:
            raise ValueError("frozen interval kernel changed after structural collection")
        path = args.output_root / "calibration_bundle.json"
        structural, structural_digest = read_document(path)
        sources = dict(kernel=dict(path=str(args.kernel_bundle.resolve()), sha256=digest),
                       structural=dict(path=str(path.resolve()), sha256=structural_digest))
        specs = load_formal_evaluation_specs(REPO_ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
        window = specs.factor_windows["open5m_v1"]
        runtime = build_runtime_parameters_corrected344(kernel, structural, source_files=sources,
                                                        window_spec=window, bounded=True)
        output = args.output_root / "BOUNDED_RUNTIME_PARAMETERS.json"
        existing = read_document(output, optional=True)
        if existing is None:
            atomic_write_json(output, runtime)
        elif existing[0] != runtime:
            raise ValueError("completed bounded runtime differs from the same run's frozen inputs")
        restored, runtime_sha = read_document(output)
        if runtime != restored:
            raise ValueError("bounded runtime persistent readback differs")
        from algobench.formal_engine import PreregisterCatalog, ScoreParameters
        from algobench.formal_structural_binding import resolve_stock_scales_batch
        from algobench.formal_corrected344_manifest import DEFAULT_SCOPE
        catalog = PreregisterCatalog.from_path(REPO_ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml",
            frozen_parameters_path=output, feature_manifest_path=DEFAULT_SCOPE, window_spec=window,
            bounded_runtime_sha256=runtime_sha)
        for spec in catalog.specifications:
            ScoreParameters.from_mapping(spec.parameters, registered_scale=spec.scale)
        binding = catalog._document["open5m_structural_parameters"]
        stocks = structural["parameter_groups"]["f85_depth_scale"]["values"]["stock_metadata"]
        resolve_stock_scales_batch(binding, ((code, None) for code in (*stocks, "000000", "300000")))
        atomic_write_json(args.output_root / "bounded_parameter_conformance.json", dict(
            timing_only=True, passed=True, runtime_file_sha256=runtime_sha,
            registered_specifications=len(catalog.specifications), known_stock_scales_checked=len(stocks),
            unseen_stock_fallback_checked=True, dates=kernel["dates"]))
        return output
    _, identity = day_runner.load_calibration_kernels(args.kernel_bundle)
    reference = identity.get("parameter_table") if identity else None
    if reference:
        from build_open5m_runtime_parameters_v2 import run as build_runtime, parse_args as runtime_args
        output = args.output_root / "runtime_parameters_v2.json"
        build_runtime(runtime_args(["--parameter-table", reference["directory"],
            "--parameter-table-manifest-sha256", reference["manifest_sha256"],
            "--parameter-pack-sha256", reference["parameter_pack_sha256"],
            "--r19-runtime", str(args.r19_runtime), "--expected-revision", args.expected_revision,
            "--structural-root", str(args.output_root), "--output", str(output)]))
    else:
        from build_open5m_runtime_parameters import main as build_runtime
        output = args.output_root / "runtime_parameters.json"
        build_runtime(["--kernel-bundle", str(args.kernel_bundle), "--structural-root", str(args.output_root),
                       "--output", str(output)])
    return output


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--kernel-bundle", type=Path)
    parser.add_argument("--bounded-kernel-sha256", help="run all eight structural groups for the exact signed kernel interval")
    parser.add_argument("--r19-runtime", type=Path, help="Hash-checked R19 source for grouped v2 parameter delivery")
    parser.add_argument("--reuse-depth-root", type=Path)
    parser.add_argument("--reuse-completed-root", type=Path, help="Read complete day packs and compatible F40 stages from an immutable source")
    parser.add_argument("--reuse-f40-root", type=Path, action="append", default=[], help="Additional immutable F40 stages and episode caches, searched before the completed day source")
    parser.add_argument('--compatibility-declaration', type=Path)
    parser.add_argument('--expected-compatibility-sha256')
    parser.add_argument("--structural-native-build", type=Path)
    parser.add_argument("--f40-assignment-build", type=Path)
    parser.add_argument("--prepared-mysql", type=Path)
    parser.add_argument("--prepared-mysql-sha256")
    parser.add_argument("--fixed-v7-stage-root", type=Path, help="signed 601-day six-kernel and F40 inputs for a single-day trial")
    parser.add_argument("--dates-file", type=Path, required=True)
    parser.add_argument("--expected-dates-sha256", required=True)
    parser.add_argument("--expected-date-count", type=int, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    parser.add_argument("--max-day-attempts", type=int, default=1)
    parser.add_argument('--accepted-resume-proof', type=Path)
    parser.add_argument('--expected-accepted-resume-sha256')
    parser.add_argument("--collection-day-concurrency", type=int, choices=(1, 2), default=1)
    parser.add_argument("--f40-workers", type=int, default=2)
    parser.add_argument("--f40-day-concurrency", type=int, default=1)
    parser.add_argument("--f40-component-workers", type=int, default=1)
    parser.add_argument('--f40-stage-admission-root', type=Path, help='Require complete ordinary/pressure 1/4/8/16 exact admission before each F40 dependency stage')
    collection = parser.add_mutually_exclusive_group()
    collection.add_argument("--collection-only-date", help="Collect one authorized date and stop before cross-date calibration")
    collection.add_argument("--collection-only-dates", nargs="+", help="Collect at most two authorized dates for a resource benchmark")
    collection.add_argument('--stop-after-collection', action='store_true', help='Freeze the six core structural groups before F40 admission')
    parser.add_argument("--mode", choices=(MODE,), required=True)
    args = parser.parse_args(argv)
    if bool(args.accepted_resume_proof) != bool(args.expected_accepted_resume_sha256):
        parser.error('accepted resume proof and its SHA-256 are required together')
    if args.f40_workers < 1 or args.f40_day_concurrency < 1:
        parser.error("F40 workers and day concurrency must be positive")
    if args.f40_component_workers < 1 or args.f40_workers * args.f40_component_workers > 16:
        parser.error("F40 workers times component workers must be between 1 and 16")
    if args.max_day_attempts < 1:
        parser.error("--max-day-attempts must be positive")
    if args.fixed_v7_stage_root and (not args.bounded_kernel_sha256 or args.expected_date_count != 1):
        parser.error("fixed v7 stages require a single-day bounded calibration")
    if args.bounded_kernel_sha256 is None:
        try:
            validate_date_inventory(args.expected_date_count, args.expected_dates_sha256)
        except ValueError as exc:
            parser.error(str(exc))
    elif args.kernel_bundle is None or not 1 <= args.expected_date_count <= 5:
        parser.error("bounded structural calibration requires its kernel file and one to five dates")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    started = time.perf_counter()
    collection_only = args.collection_only_date is not None or args.collection_only_dates is not None or args.stop_after_collection
    result = {"schema_version": "open5m-selected-collection-result-v1" if collection_only else "open5m-frozen-parameter-delivery-v1", "business_revision": args.expected_revision,
        "passed": False, "selected_date_count": args.expected_date_count}
    if args.bounded_kernel_sha256:
        validate_bounded_destination(args)
        from _factor_speed_storage import benchmark_storage, SZSE_TRIAL
        from algobench.durable_control import durable_json
        storage = benchmark_storage(args.scratch_root.absolute(), campaign=SZSE_TRIAL,
                                    structural_days=args.expected_date_count)
        scratch = args.scratch_root.absolute()
        while not scratch.exists():
            scratch = scratch.parent
        storage['hot_available_bytes'] = shutil.disk_usage(scratch).free
        durable_json(args.progress_path.absolute().parent / 'bounded-structural-storage.json', storage)
        if not storage['admitted'] or storage['hot_available_bytes'] < storage['hot_limit_bytes']:
            raise ValueError('bounded structural collection exceeds its storage budget')
        result.update(schema_version=("open5m-xshe-bounded-collection-v1" if collection_only
                                      else "open5m-xshe-bounded-delivery-v1"), timing_only=True)
    try:
        code = run(args)
        if args.kernel_bundle is not None and not collection_only:
            runtime_started = time.perf_counter()
            runtime_path = publish_runtime(args)
            result["runtime_publication_wall_seconds"] = time.perf_counter() - runtime_started
            result["runtime_parameters"] = str(runtime_path)
        result.update(passed=code == 0, collection_only_date=args.collection_only_date,
                      collection_only_dates=args.collection_only_dates)
        if not collection_only:
            result.update(structural_bundle=str(args.output_root / "calibration_bundle.json"))
        return code
    except Exception as exc:
        result.update(error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        result["wall_seconds"] = time.perf_counter() - started
        atomic_write_json(args.output_root / "result.json", result)


if __name__ == "__main__":
    raise SystemExit(main())
