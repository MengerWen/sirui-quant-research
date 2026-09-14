#!/usr/bin/env python3
"""Execute the manifest-scoped historical factor retention migration.

The command never expands a directory or wildcard into deletion targets. Every
removed object must be present in the reviewed candidate manifest and must
still match its recorded size and ETag immediately before deletion.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_SRC = str(REPO_ROOT / "因子" / "algobench" / "src")
if ALGOBENCH_SRC not in sys.path:
    sys.path.insert(0, ALGOBENCH_SRC)

from algobench.historical_factor_retention import (  # noqa: E402
    aggregate_context_quality,
    compact_telemetry_document,
    logical_hash,
    read_factor_block_day,
    sha256_file,
)


GROUP_ORDER = (
    "A1_scheduler",
    "A2_archive",
    "A3_calibration_buckets",
    "A4_calibration_archives",
    "A5_ml_cache",
    "A6_calibration_medians",
    "B_failure_duplicates",
    "C_telemetry_conversion",
    "D_wide_panel_replacement",
)
DELETE_GROUPS = set(GROUP_ORDER)
DATE_TELEMETRY_RE = re.compile(r"date=(\d{4}-\d{2}-\d{2})\.telemetry\.json$")
DATE_PANEL_RE = re.compile(r"date=(\d{4}-\d{2}-\d{2})\.parquet$")
OPEN5M_495_TOKEN = (
    "outputs/sirui/open5m_count_proxy_bank/"
    "open5m_full_history_20250102_20260630_20260808T205904CST_f80a443/"
)
CALIBRATION_PROCESS_ROOTS = (
    "outputs/sirui/open3m-continuous-feasibility/"
    "open3m_five_day_kernel_calibration_20260729T192958Z_41036155",
    "outputs/sirui/open5m-calibration/"
    "open5m_calibration_20260323_20260327_20260806T190000Z_493ee169",
)


class CleanupContractError(RuntimeError):
    """Raised before mutation when cleanup evidence is incomplete or changed."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: str | Path) -> dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise CleanupContractError(f"JSON root must be an object: {path}")
    return value


def _write_json(path: str | Path, payload: Mapping[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)


def _candidate_rows(
    manifest: Mapping[str, Any], groups: Sequence[str] | None = None
) -> list[dict[str, Any]]:
    selected = tuple(groups or GROUP_ORDER)
    unknown = sorted(set(selected) - DELETE_GROUPS)
    if unknown:
        raise CleanupContractError(f"unknown candidate groups: {unknown}")
    rows: list[dict[str, Any]] = []
    for group in selected:
        payload = manifest["groups"][group]
        for raw in payload["objects_to_review"]:
            row = dict(raw)
            row["group"] = group
            rows.append(row)
    keys = [str(row["key"]) for row in rows]
    if len(keys) != len(set(keys)):
        raise CleanupContractError("candidate groups contain duplicate keys")
    return rows


def _load_candidate_manifest(path: str | Path) -> tuple[dict[str, Any], str]:
    manifest = _read_json(path)
    if manifest.get("planning_only") is not True or manifest.get("executed") is not False:
        raise CleanupContractError("candidate manifest is not the reviewed planning snapshot")
    groups = manifest.get("groups")
    if not isinstance(groups, dict) or set(groups) != set(GROUP_ORDER):
        raise CleanupContractError("candidate manifest group inventory differs")
    _candidate_rows(manifest)
    return manifest, sha256_file(path)


def _safe_local_path(base_root: str | Path, key: str) -> Path:
    pure = PurePosixPath(key)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise CleanupContractError(f"unsafe object key: {key}")
    base = Path(base_root).resolve()
    target = base.joinpath(*pure.parts)
    resolved_parent = target.parent.resolve()
    if base != resolved_parent and base not in resolved_parent.parents:
        raise CleanupContractError(f"object key escapes base root: {key}")
    return target


def _read_object_payload(
    base_root: str | Path, row: Mapping[str, Any]
) -> tuple[bytes | None, dict[str, str]]:
    """Read an object without confusing an S3FS symlink body with its target."""

    path = _safe_local_path(base_root, str(row["key"]))
    source_metadata: dict[str, str] = {}
    if path.is_symlink():
        link_target = os.readlink(path)
        link_payload = link_target.encode("utf-8")
        if len(link_payload) != int(row["size"]):
            raise CleanupContractError(f"telemetry symlink size changed: {row['key']}")
        if hashlib.md5(link_payload).hexdigest() != _normalize_etag(row["etag"]):
            raise CleanupContractError(f"telemetry symlink ETag changed: {row['key']}")
        target = Path(link_target)
        base = Path(base_root).resolve()
        resolved = target.resolve()
        if base != resolved and base not in resolved.parents:
            raise CleanupContractError(f"telemetry symlink escapes base root: {row['key']}")
        source_metadata = {
            "source_link_target": link_target,
            "source_sha256": hashlib.sha256(link_payload).hexdigest(),
        }
        if not resolved.is_file():
            source_metadata["source_link_state"] = "dangling_before_migration"
            return None, source_metadata
        payload = resolved.read_bytes()
        source_metadata["source_link_state"] = "resolved"
        source_metadata["resolved_source_sha256"] = hashlib.sha256(payload).hexdigest()
        return payload, source_metadata

    payload = path.read_bytes()
    if len(payload) != int(row["size"]):
        raise CleanupContractError(f"telemetry size changed: {row['key']}")
    source_metadata["source_sha256"] = hashlib.sha256(payload).hexdigest()
    return payload, source_metadata


def _normalize_etag(value: object) -> str:
    return str(value or "").strip().strip('"')


def _mc_stat(alias_root: str, row: Mapping[str, Any]) -> dict[str, Any]:
    key = str(row["key"])
    if int(row["size"]) == 0 and key.endswith("/"):
        return {
            "key": key,
            "status": "directory_marker",
            "expected_size": 0,
            "expected_etag": _normalize_etag(row["etag"]),
        }
    target = f"{alias_root.rstrip('/')}/{key}"
    result = subprocess.run(
        ["mc", "stat", "--json", target],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return {
            "key": key,
            "status": "missing_or_error",
            "returncode": result.returncode,
            "stderr": result.stderr.strip()[:1000],
        }
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        return {"key": key, "status": "invalid_stat_output"}
    payload = json.loads(lines[-1])
    observed_size = int(payload.get("size", -1))
    observed_etag = _normalize_etag(payload.get("etag"))
    expected_size = int(row["size"])
    expected_etag = _normalize_etag(row["etag"])
    return {
        "key": key,
        "status": (
            "match"
            if observed_size == expected_size and observed_etag == expected_etag
            else "identity_mismatch"
        ),
        "expected_size": expected_size,
        "observed_size": observed_size,
        "expected_etag": expected_etag,
        "observed_etag": observed_etag,
        "last_modified": payload.get("lastModified"),
    }


def _active_candidate_processes(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    anchors = sorted(
        {
            "/".join(str(row["key"]).split("/")[:4])
            for row in rows
            if len(str(row["key"]).split("/")) >= 4
        }
    )
    own = {os.getpid(), os.getppid()}
    matches = []
    proc = Path("/proc")
    if not proc.is_dir():
        return matches
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) in own:
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(
                "utf-8", errors="replace"
            )
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
        found = [anchor for anchor in anchors if anchor in cmdline]
        if found:
            matches.append(
                {"pid": int(entry.name), "anchors": found, "cmdline": cmdline[:4000]}
            )
    return matches


def preflight(args: argparse.Namespace) -> int:
    manifest, manifest_sha256 = _load_candidate_manifest(args.candidates)
    rows = _candidate_rows(manifest, args.group)
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(_mc_stat, args.alias_root, row) for row in rows]
        for future in as_completed(futures):
            results.append(future.result())
    results.sort(key=lambda item: item["key"])
    mismatches = [
        item for item in results if item["status"] not in {"match", "directory_marker"}
    ]
    marker_count = sum(item["status"] == "directory_marker" for item in results)
    processes = _active_candidate_processes(rows)
    payload = {
        "schema_version": "historical_factor_cleanup_preflight_v1",
        "observed_at": _utc_now(),
        "candidate_manifest": str(Path(args.candidates).resolve()),
        "candidate_manifest_sha256": manifest_sha256,
        "groups": list(args.group or GROUP_ORDER),
        "object_count": len(results),
        "object_bytes": sum(int(row["size"]) for row in rows),
        "matched_object_count": len(results) - len(mismatches) - marker_count,
        "directory_marker_count": marker_count,
        "mismatches": mismatches,
        "active_candidate_processes": processes,
        "passed": not mismatches and not processes,
    }
    _write_json(args.output, payload)
    print(
        json.dumps(
            {
                key: payload[key]
                for key in (
                    "passed",
                    "object_count",
                    "matched_object_count",
                    "directory_marker_count",
                )
            }
        )
    )
    return 0 if payload["passed"] else 2


def verify_absence(args: argparse.Namespace) -> int:
    manifest, manifest_sha256 = _load_candidate_manifest(args.candidates)
    rows_by_key = {
        str(row["key"]): row
        for row in _candidate_rows(manifest)
        if not (int(row["size"]) == 0 and str(row["key"]).endswith("/"))
    }
    receipt_hashes = []
    for path in args.deletion_receipt:
        receipt = _read_json(path)
        if receipt.get("status") != "complete":
            raise CleanupContractError(f"deletion receipt is incomplete: {path}")
        receipt_hashes.append({"path": str(Path(path).resolve()), "sha256": sha256_file(path)})
        for item in receipt.get("deleted", ()):
            key = str(item["key"])
            row = {
                "key": key,
                "size": int(item["bytes"]),
                "etag": str(item["etag"]),
            }
            existing = rows_by_key.get(key)
            if existing is not None and (
                int(existing["size"]) != row["size"]
                or _normalize_etag(existing["etag"]) != _normalize_etag(row["etag"])
            ):
                raise CleanupContractError(f"receipt identity differs for {key}")
            rows_by_key[key] = row

    observed = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [
            pool.submit(_mc_stat, args.alias_root, row) for row in rows_by_key.values()
        ]
        for future in as_completed(futures):
            observed.append(future.result())
    remaining = [item for item in observed if item["status"] != "missing_or_error"]
    payload = {
        "schema_version": "historical_factor_cleanup_absence_verification_v1",
        "verified_at": _utc_now(),
        "candidate_manifest_sha256": manifest_sha256,
        "deletion_receipts": receipt_hashes,
        "expected_absent_count": len(rows_by_key),
        "expected_absent_bytes": sum(int(row["size"]) for row in rows_by_key.values()),
        "observed_absent_count": len(observed) - len(remaining),
        "remaining": sorted(remaining, key=lambda item: item["key"]),
        "passed": not remaining,
    }
    _write_json(args.output, payload)
    print(
        json.dumps(
            {
                "passed": payload["passed"],
                "expected_absent_count": payload["expected_absent_count"],
                "observed_absent_count": payload["observed_absent_count"],
            }
        )
    )
    return 0 if payload["passed"] else 2


def verify_retained_state(args: argparse.Namespace) -> int:
    checks: dict[str, Any] = {}

    parameter = _read_json(args.parameter_receipt)
    parameter_rows = []
    for item in parameter.get("retained_parameters", ()):
        path = Path(str(item["path"]))
        digest = sha256_file(path) if path.is_file() else None
        parameter_rows.append(
            {"path": str(path), "expected_sha256": item["sha256"], "sha256": digest}
        )
    checks["frozen_parameters"] = {
        "count": len(parameter_rows),
        "passed": bool(parameter_rows)
        and all(row["sha256"] == row["expected_sha256"] for row in parameter_rows),
        "items": parameter_rows,
    }

    duplicate = _read_json(args.duplicate_verification)
    canonical_rows = []
    for group in duplicate.get("groups", ()):
        item = group["canonical"]
        path = _safe_local_path(args.base_root, str(item["key"]))
        digest = sha256_file(path) if path.is_file() else None
        canonical_rows.append({**item, "observed_sha256": digest})
    checks["failure_evidence_canonical"] = {
        "count": len(canonical_rows),
        "passed": bool(canonical_rows)
        and all(row["sha256"] == row["observed_sha256"] for row in canonical_rows),
        "items": canonical_rows,
    }

    supplementary = _read_json(args.supplementary_verification)
    supplementary_rows = []
    for group in supplementary.get("groups", ()):
        path = _safe_local_path(args.base_root, str(group["canonical_key"]))
        digest = sha256_file(path) if path.is_file() else None
        supplementary_rows.append(
            {
                "category": group["category"],
                "key": group["canonical_key"],
                "expected_sha256": group["canonical_sha256"],
                "sha256": digest,
            }
        )
    checks["supplementary_canonical"] = {
        "count": len(supplementary_rows),
        "passed": bool(supplementary_rows)
        and all(row["sha256"] == row["expected_sha256"] for row in supplementary_rows),
        "items": supplementary_rows,
    }

    calibration = _read_json(args.calibration_plan)
    calibration_rows = calibration.get("retained_objects", ())
    calibration_stats = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [
            pool.submit(_mc_stat, args.alias_root, row) for row in calibration_rows
        ]
        for future in as_completed(futures):
            calibration_stats.append(future.result())
    checks["calibration_final_objects"] = {
        "count": len(calibration_stats),
        "passed": bool(calibration_stats)
        and all(
            item["status"] in {"match", "directory_marker"}
            for item in calibration_stats
        ),
        "items": sorted(calibration_stats, key=lambda item: item["key"]),
    }

    wide = _read_json(args.wide_verification)
    block_rows = []
    for item in wide.get("days", ()):
        path = Path(str(item["factor_block_manifest"]))
        digest = sha256_file(path) if path.is_file() else None
        block_rows.append(
            {
                "date": item["date"],
                "path": str(path),
                "expected_sha256": item["factor_block_manifest_sha256"],
                "sha256": digest,
            }
        )
    checks["factor_block_manifests"] = {
        "count": len(block_rows),
        "passed": len(block_rows) == 354
        and all(row["sha256"] == row["expected_sha256"] for row in block_rows),
        "items": block_rows,
    }

    telemetry = _read_json(args.telemetry_migration)
    summary_path = Path(str(telemetry["summary_path"]))
    summary = pd.read_parquet(summary_path)
    quality_paths = sorted(
        Path(str(telemetry["context_quality_root"])).glob(
            "date=*/context_quality.parquet"
        )
    )
    quality_items = []
    quality_rows = 0
    for path in quality_paths:
        frame = pd.read_parquet(path)
        day = path.parent.name.removeprefix("date=")
        valid = (
            len([column for column in frame if column.startswith("missing__")]) == 28
            and frame["date"].astype(str).eq(day).all()
            and not frame.duplicated(["date", "code"]).any()
        )
        quality_rows += len(frame)
        quality_items.append(
            {
                "date": day,
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
                "valid": bool(valid),
            }
        )
    checks["telemetry_retention"] = {
        "summary_path": str(summary_path),
        "summary_sha256": sha256_file(summary_path),
        "summary_rows": len(summary),
        "context_quality_days": len(quality_items),
        "context_quality_rows": quality_rows,
        "context_quality_bytes": sum(item["bytes"] for item in quality_items),
        "context_quality_tree_sha256": logical_hash(quality_items),
        "passed": (
            sha256_file(summary_path) == telemetry["summary_sha256"]
            and len(summary) == telemetry["source_object_count"]
            and len(quality_items) == telemetry["context_quality_days"] == 354
            and quality_rows == telemetry["context_quality_rows"]
            and all(item["valid"] for item in quality_items)
        ),
    }

    passed = all(bool(check["passed"]) for check in checks.values())
    payload = {
        "schema_version": "historical_factor_retained_state_verification_v1",
        "verified_at": _utc_now(),
        "checks": checks,
        "passed": passed,
    }
    _write_json(args.output, payload)
    print(
        json.dumps(
            {
                "passed": passed,
                "frozen_parameters": len(parameter_rows),
                "canonical_duplicates": len(canonical_rows) + len(supplementary_rows),
                "factor_block_days": len(block_rows),
                "context_quality_days": len(quality_items),
            }
        )
    )
    return 0 if passed else 2


def parameter_receipt(args: argparse.Namespace) -> int:
    manifest, manifest_sha256 = _load_candidate_manifest(args.candidates)
    retained = []
    for value in args.retained_parameter:
        path = Path(value).resolve()
        if not path.is_file():
            raise CleanupContractError(f"retained parameter is missing: {path}")
        retained.append(
            {"path": str(path), "bytes": path.stat().st_size, "sha256": sha256_file(path)}
        )
    if not retained:
        raise CleanupContractError("at least one retained parameter is required")
    payload = {
        "schema_version": "historical_factor_frozen_parameter_retention_v1",
        "created_at": _utc_now(),
        "candidate_manifest_sha256": manifest_sha256,
        "removed_groups": [
            "A3_calibration_buckets",
            "A4_calibration_archives",
            "A6_calibration_medians",
        ],
        "retained_parameters": retained,
        "retained_parameter_set_sha256": logical_hash(retained),
        "runtime_rule": (
            "Historical scoring loads frozen parameters only; calibration buckets, "
            "candidate archives and median intermediates are not runtime inputs."
        ),
        "candidate_group_bytes": sum(
            int(manifest["groups"][name]["bytes"])
            for name in (
                "A3_calibration_buckets",
                "A4_calibration_archives",
                "A6_calibration_medians",
            )
        ),
    }
    _write_json(args.output, payload)
    print(json.dumps({"retained_parameters": len(retained), "output": str(args.output)}))
    return 0


def verify_duplicates(args: argparse.Namespace) -> int:
    manifest, manifest_sha256 = _load_candidate_manifest(args.candidates)
    candidates = _candidate_rows(manifest, ["B_failure_duplicates"])
    candidate_keys = {str(row["key"]) for row in candidates}
    identities = {(int(row["size"]), _normalize_etag(row["etag"])) for row in candidates}
    all_rows: dict[tuple[int, str], list[dict[str, Any]]] = {
        identity: [] for identity in identities
    }
    with gzip.open(args.full_inventory, "rt", encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            identity = (int(row.get("size", -1)), _normalize_etag(row.get("etag")))
            if identity in all_rows:
                all_rows[identity].append(row)

    groups = []
    for identity in sorted(identities):
        rows = all_rows[identity]
        canonical_rows = [row for row in rows if str(row["key"]) not in candidate_keys]
        duplicate_rows = [row for row in rows if str(row["key"]) in candidate_keys]
        if len(canonical_rows) != 1 or not duplicate_rows:
            raise CleanupContractError(
                f"duplicate identity lacks one canonical object: {identity}"
            )
        canonical = canonical_rows[0]
        canonical_path = _safe_local_path(args.base_root, str(canonical["key"]))
        canonical_sha256 = sha256_file(canonical_path)
        duplicates = []
        for row in sorted(duplicate_rows, key=lambda item: str(item["key"])):
            path = _safe_local_path(args.base_root, str(row["key"]))
            digest = sha256_file(path)
            if digest != canonical_sha256:
                raise CleanupContractError(
                    f"SHA-256 mismatch for duplicate candidate: {row['key']}"
                )
            duplicates.append(
                {"key": row["key"], "bytes": int(row["size"]), "sha256": digest}
            )
        groups.append(
            {
                "identity": {"bytes": identity[0], "etag": identity[1]},
                "canonical": {
                    "key": canonical["key"],
                    "bytes": int(canonical["size"]),
                    "sha256": canonical_sha256,
                },
                "duplicates": duplicates,
            }
        )
    verified_keys = {
        item["key"] for group in groups for item in group["duplicates"]
    }
    if verified_keys != candidate_keys:
        raise CleanupContractError("verified duplicate keys differ from candidate manifest")
    payload = {
        "schema_version": "historical_factor_duplicate_retention_v1",
        "created_at": _utc_now(),
        "candidate_manifest_sha256": manifest_sha256,
        "groups": groups,
        "verified_duplicate_count": len(verified_keys),
        "verified_duplicate_bytes": sum(
            item["bytes"] for group in groups for item in group["duplicates"]
        ),
        "passed": True,
    }
    _write_json(args.output, payload)
    print(json.dumps({"passed": True, "verified_duplicate_count": len(verified_keys)}))
    return 0


def _supplementary_duplicate_groups(
    review: Mapping[str, Any], categories: Sequence[str]
) -> list[dict[str, Any]]:
    selected = set(categories)
    allowed = {"ml_cae", "research_tables"}
    if not selected or selected - allowed:
        raise CleanupContractError(f"invalid supplementary categories: {sorted(selected)}")
    groups = []
    table_names = {
        "orders.parquet",
        "pca_loadings.csv",
        "liquidity_group_2026q2_dates_v1.parquet",
    }
    for raw in review.get("duplicate_etag_candidates", ()):
        keys = [str(key) for key in raw.get("keys", ())]
        if len(keys) < 2:
            continue
        names = {PurePosixPath(key).name for key in keys}
        category = None
        canonical = None
        if (
            "ml_cae" in selected
            and len(names) == 1
            and re.fullmatch(r"CAE_K\d+_SEED\d+\.npz", next(iter(names)))
        ):
            category = "ml_cae"
            formal = [key for key in keys if "/ml-no-rf-development/" in key]
            if len(formal) != 1:
                raise CleanupContractError("CAE group lacks one formal-result copy")
            canonical = formal[0]
        elif "research_tables" in selected and len(names) == 1 and names <= table_names:
            category = "research_tables"
            name = next(iter(names))
            if name == "orders.parquet":
                preferred = [key for key in keys if "/generations/" in key]
            elif name == "liquidity_group_2026q2_dates_v1.parquet":
                preferred = [key for key in keys if "_405cfc8c/" in key]
            else:
                preferred = [max(keys)]
            if len(preferred) != 1:
                raise CleanupContractError(f"table group lacks one canonical copy: {name}")
            canonical = preferred[0]
        if category is None or canonical is None:
            continue
        groups.append(
            {
                "category": category,
                "bytes_each": int(raw["size"]),
                "etag": _normalize_etag(raw["etag"]),
                "canonical_key": canonical,
                "duplicate_keys": sorted(key for key in keys if key != canonical),
            }
        )
    return sorted(groups, key=lambda item: (item["category"], item["canonical_key"]))


def verify_supplementary_duplicates(args: argparse.Namespace) -> int:
    review = _read_json(args.review_inventory)
    review_sha256 = sha256_file(args.review_inventory)
    groups = _supplementary_duplicate_groups(review, args.category)
    verified = []
    for group in groups:
        canonical_path = _safe_local_path(args.base_root, group["canonical_key"])
        canonical_sha256 = sha256_file(canonical_path)
        duplicate_rows = []
        for key in group["duplicate_keys"]:
            digest = sha256_file(_safe_local_path(args.base_root, key))
            if digest != canonical_sha256:
                raise CleanupContractError(f"supplementary duplicate SHA-256 differs: {key}")
            duplicate_rows.append(
                {"key": key, "bytes": group["bytes_each"], "sha256": digest}
            )
        verified.append(
            {
                **group,
                "canonical_sha256": canonical_sha256,
                "duplicates": duplicate_rows,
            }
        )
    counts = {
        category: sum(group["category"] == category for group in verified)
        for category in args.category
    }
    expected = {"ml_cae": 18, "research_tables": 3}
    for category, count in counts.items():
        if count != expected[category]:
            raise CleanupContractError(
                f"supplementary group count differs for {category}: {count}"
            )
    payload = {
        "schema_version": "historical_factor_supplementary_duplicate_retention_v1",
        "created_at": _utc_now(),
        "review_inventory_sha256": review_sha256,
        "categories": list(args.category),
        "category_group_counts": counts,
        "groups": verified,
        "verified_duplicate_count": sum(len(group["duplicates"]) for group in verified),
        "verified_duplicate_bytes": sum(
            item["bytes"] for group in verified for item in group["duplicates"]
        ),
        "passed": True,
    }
    _write_json(args.output, payload)
    print(
        json.dumps(
            {
                "passed": True,
                "verified_duplicate_count": payload["verified_duplicate_count"],
            }
        )
    )
    return 0


def _is_calibration_process_residual(key: str) -> bool:
    relative = next(
        (key[len(root) :] for root in CALIBRATION_PROCESS_ROOTS if key.startswith(root)),
        None,
    )
    if relative is None:
        return False
    return (
        relative == "/INTRADAY_FEASIBILITY_RESULT.json"
        or relative == "/logs/formal.log"
        or relative == "/performance/resource_samples.jsonl"
        or (
            "/algobench/panel_win0930_093" in relative
            and "/shards/date=" in relative
            and relative.endswith(".parquet")
        )
        or "/algobench/panel_win0930_093" in relative
        and "/l2_availability/" in relative
        or relative.startswith("/algobench/calibration/liquidity/")
        or relative.startswith("/algobench/performance/")
        or (
            "/algobench/formal_multiwindow/formal_multiwindow_runner_v2/scheduler/"
            in relative
            and relative.endswith(".progress.checkpoint.json")
        )
    )


def plan_calibration_residual(args: argparse.Namespace) -> int:
    scoped, scoped_sha256 = _load_candidate_manifest(args.candidates)
    scoped_keys = {str(row["key"]) for row in _candidate_rows(scoped)}
    candidates = []
    retained = []
    with gzip.open(args.full_inventory, "rt", encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            key = str(row.get("key", ""))
            if not any(key.startswith(root) for root in CALIBRATION_PROCESS_ROOTS):
                continue
            if key in scoped_keys:
                continue
            record = {
                "key": key,
                "size": int(row.get("size", 0)),
                "etag": str(row.get("etag", "")),
                "modified": row.get("modified"),
            }
            if _is_calibration_process_residual(key):
                candidates.append(record)
            else:
                retained.append(record)
    data_candidates = [
        row
        for row in candidates
        if not (row["size"] == 0 and row["key"].endswith("/"))
    ]
    if not data_candidates or not all(
        any(row["key"].startswith(root) for row in data_candidates)
        for root in CALIBRATION_PROCESS_ROOTS
    ):
        raise CleanupContractError("calibration residual inventory is incomplete")
    payload = {
        "schema_version": "historical_factor_calibration_residual_plan_v1",
        "created_at": _utc_now(),
        "full_inventory_sha256": sha256_file(args.full_inventory),
        "scoped_candidate_manifest_sha256": scoped_sha256,
        "roots": list(CALIBRATION_PROCESS_ROOTS),
        "selection_rule": (
            "Delete calibration process results, logs, sample panels, availability, "
            "liquidity intermediates, performance telemetry and checkpoints; retain "
            "frozen parameters and compact final manifests/reports."
        ),
        "objects_to_delete": sorted(candidates, key=lambda row: row["key"]),
        "delete_object_count": len(candidates),
        "delete_bytes": sum(row["size"] for row in candidates),
        "retained_object_count": len(retained),
        "retained_bytes": sum(row["size"] for row in retained),
        "retained_objects": sorted(retained, key=lambda row: row["key"]),
    }
    _write_json(args.output, payload)
    print(
        json.dumps(
            {
                "delete_object_count": payload["delete_object_count"],
                "delete_bytes": payload["delete_bytes"],
                "retained_object_count": payload["retained_object_count"],
            }
        )
    )
    return 0


def _accumulate_quality(
    total: dict[str, np.ndarray | int] | None,
    current: Mapping[str, np.ndarray | int],
) -> dict[str, np.ndarray | int]:
    if total is None:
        return {
            key: value.copy() if isinstance(value, np.ndarray) else int(value)
            for key, value in current.items()
        }
    for key, value in current.items():
        if key == "minimum":
            total[key] = np.minimum(total[key], value)  # type: ignore[arg-type]
        else:
            total[key] = total[key] + value  # type: ignore[operator]
    return total


def _validate_l3_coverage(
    aggregate: Mapping[str, np.ndarray | int],
    context_ids: Sequence[str],
    expected_path: str | Path,
) -> dict[str, Any]:
    expected = pd.read_csv(expected_path).set_index("context_id").loc[list(context_ids)]
    order_total = np.asarray(aggregate["order_total"], dtype=np.int64)
    observed_total = np.asarray(aggregate["observed_total"], dtype=np.int64)
    stock_days = np.asarray(aggregate["stock_days"], dtype=np.int64)
    actual = pd.DataFrame(
        {
            "context_id": context_ids,
            "order_count": order_total,
            "observed_order_count": observed_total,
            "missing_order_count": order_total - observed_total,
            "order_weighted_coverage": observed_total / order_total,
            "stock_day_count": stock_days,
            "complete_stock_day_share": np.asarray(aggregate["complete"]) / stock_days,
            "stock_day_below_99pct_share": np.asarray(aggregate["below_99"]) / stock_days,
            "stock_day_below_90pct_share": np.asarray(aggregate["below_90"]) / stock_days,
            "zero_coverage_stock_day_share": np.asarray(aggregate["zero"]) / stock_days,
            "minimum_stock_day_coverage": np.asarray(aggregate["minimum"]),
        }
    ).set_index("context_id")
    integer_columns = (
        "order_count",
        "observed_order_count",
        "missing_order_count",
        "stock_day_count",
    )
    for column in integer_columns:
        if not np.array_equal(
            actual[column].to_numpy(np.int64), expected[column].to_numpy(np.int64)
        ):
            raise CleanupContractError(f"L3 coverage integer drift: {column}")
    float_columns = [column for column in actual.columns if column not in integer_columns]
    max_error = 0.0
    for column in float_columns:
        error = float(
            np.max(
                np.abs(
                    actual[column].to_numpy(np.float64)
                    - expected[column].to_numpy(np.float64)
                )
            )
        )
        max_error = max(max_error, error)
        if error > 1.0e-12:
            raise CleanupContractError(f"L3 coverage float drift: {column}={error}")
    return {
        "expected_path": str(Path(expected_path).resolve()),
        "expected_sha256": sha256_file(expected_path),
        "context_count": len(context_ids),
        "maximum_absolute_error": max_error,
        "passed": True,
    }


def convert_telemetry(args: argparse.Namespace) -> int:
    manifest, manifest_sha256 = _load_candidate_manifest(args.candidates)
    rows = _candidate_rows(manifest, ["C_telemetry_conversion"])
    work_root = Path(args.work_root).resolve()
    if work_root.exists() and any(work_root.iterdir()):
        raise CleanupContractError(f"work root is not empty: {work_root}")
    work_root.mkdir(parents=True, exist_ok=True)
    summaries = []
    quality_total: dict[str, np.ndarray | int] | None = None
    context_ids: tuple[str, ...] | None = None
    quality_days = 0
    quality_rows = 0
    dangling_symlinks = 0
    for position, row in enumerate(sorted(rows, key=lambda item: str(item["key"])), 1):
        key = str(row["key"])
        match = DATE_TELEMETRY_RE.search(key)
        if match is None:
            raise CleanupContractError(f"telemetry candidate has invalid name: {key}")
        payload_bytes, source_metadata = _read_object_payload(args.base_root, row)
        if payload_bytes is None:
            document = {}
            dangling_symlinks += 1
        else:
            document = json.loads(payload_bytes)
            if not isinstance(document, dict):
                raise CleanupContractError(f"telemetry root is not an object: {key}")
        include_quality = key.startswith(OPEN5M_495_TOKEN)
        summary, quality = compact_telemetry_document(
            document,
            date=match.group(1),
            source_key=key,
            source_size=int(row["size"]),
            source_etag=str(row["etag"]),
            source_sha256=source_metadata["source_sha256"],
            include_context_quality=include_quality,
        )
        summary.update(source_metadata)
        summary["candidate_manifest_sha256"] = manifest_sha256
        summaries.append(summary)
        if include_quality:
            if quality is None:
                raise CleanupContractError(f"495 telemetry lacks context quality: {key}")
            target = (
                work_root
                / "context_quality"
                / f"date={match.group(1)}"
                / "context_quality.parquet"
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            quality.to_parquet(target, index=False, compression="zstd")
            reread = pd.read_parquet(target)
            if not quality.equals(reread):
                raise CleanupContractError(f"context quality round-trip drift: {key}")
            current_ids = tuple(
                column[len("missing__") :]
                for column in quality.columns
                if column.startswith("missing__")
            )
            if context_ids is None:
                context_ids = current_ids
            elif context_ids != current_ids:
                raise CleanupContractError(f"context inventory changed: {key}")
            quality_total = _accumulate_quality(
                quality_total, aggregate_context_quality(quality, current_ids)
            )
            quality_days += 1
            quality_rows += len(quality)
        del payload_bytes, document, quality
        if position % 25 == 0 or position == len(rows):
            _write_json(
                work_root / "progress.json",
                {
                    "status": "running",
                    "processed": position,
                    "total": len(rows),
                    "last_key": key,
                    "updated_at": _utc_now(),
                },
            )

    summary_path = work_root / "telemetry_day_summaries.parquet"
    pd.DataFrame(summaries).to_parquet(summary_path, index=False, compression="zstd")
    summary_roundtrip = pd.read_parquet(summary_path)
    if len(summary_roundtrip) != len(rows) or summary_roundtrip["source_key"].duplicated().any():
        raise CleanupContractError("telemetry day summary round-trip failed")
    if quality_total is None or context_ids is None:
        raise CleanupContractError("495 context quality was not produced")
    l3_validation = _validate_l3_coverage(
        quality_total, context_ids, args.l3_context_coverage
    )
    migration = {
        "schema_version": "historical_factor_telemetry_migration_v1",
        "created_at": _utc_now(),
        "candidate_manifest_sha256": manifest_sha256,
        "source_object_count": len(rows),
        "source_bytes": sum(int(row["size"]) for row in rows),
        "summary_path": str(summary_path),
        "summary_bytes": summary_path.stat().st_size,
        "summary_sha256": sha256_file(summary_path),
        "context_quality_root": str(work_root / "context_quality"),
        "context_quality_days": quality_days,
        "context_quality_rows": quality_rows,
        "dangling_symlink_count": dangling_symlinks,
        "context_ids": list(context_ids),
        "l3_coverage_reproduction": l3_validation,
        "passed": True,
    }
    _write_json(work_root / "TELEMETRY_MIGRATION_RESULT.json", migration)
    _write_json(
        work_root / "progress.json",
        {"status": "complete", "processed": len(rows), "updated_at": _utc_now()},
    )
    print(
        json.dumps(
            {
                "passed": True,
                "source_object_count": len(rows),
                "context_quality_days": quality_days,
            }
        )
    )
    return 0


def verify_wide_panels(args: argparse.Namespace) -> int:
    manifest, manifest_sha256 = _load_candidate_manifest(args.candidates)
    rows = _candidate_rows(manifest, ["D_wide_panel_replacement"])
    receipts = []
    for position, row in enumerate(sorted(rows, key=lambda item: str(item["key"])), 1):
        key = str(row["key"])
        match = DATE_PANEL_RE.search(key)
        if match is None or "/shards/" not in key:
            raise CleanupContractError(f"wide panel candidate has invalid name: {key}")
        day = match.group(1)
        wide_path = _safe_local_path(args.base_root, key)
        if wide_path.stat().st_size != int(row["size"]):
            raise CleanupContractError(f"wide panel size changed: {key}")
        panel_root = wide_path.parent.parent
        factor_block_root = panel_root / "factor_blocks"
        block_manifest = _read_json(factor_block_root / f"date={day}" / "manifest.json")
        factor_ids = [
            str(factor_id)
            for block in block_manifest["metadata"]["blocks"]
            for factor_id in block["factor_ids"]
        ]
        if len(factor_ids) != 495 or len(factor_ids) != len(set(factor_ids)):
            raise CleanupContractError(f"factor block inventory differs on {day}")
        wide = pd.read_parquet(wide_path, columns=["date", "code", *factor_ids])
        blocks = read_factor_block_day(factor_block_root, day, factor_ids)
        wide["code"] = wide["code"].astype(str).str.zfill(6)
        blocks["code"] = blocks["code"].astype(str).str.zfill(6)
        wide = wide.sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)
        blocks = blocks.sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)
        if not wide[["date", "code"]].equals(blocks[["date", "code"]]):
            raise CleanupContractError(f"wide/block key drift on {day}")
        left = wide[factor_ids].to_numpy(np.float64)
        right = blocks[factor_ids].to_numpy(np.float64)
        if not np.array_equal(left, right, equal_nan=True):
            different = ~(np.isclose(left, right, rtol=0.0, atol=0.0, equal_nan=True))
            raise CleanupContractError(
                f"wide/block value drift on {day}: cells={int(different.sum())}"
            )
        receipts.append(
            {
                "date": day,
                "wide_key": key,
                "wide_bytes": int(row["size"]),
                "wide_etag": _normalize_etag(row["etag"]),
                "rows": len(wide),
                "factor_count": len(factor_ids),
                "factor_ids_sha256": logical_hash(factor_ids),
                "factor_block_manifest": str(
                    factor_block_root / f"date={day}" / "manifest.json"
                ),
                "factor_block_manifest_sha256": sha256_file(
                    factor_block_root / f"date={day}" / "manifest.json"
                ),
                "equal": True,
            }
        )
        if position % 25 == 0 or position == len(rows):
            _write_json(
                args.progress,
                {
                    "status": "running",
                    "processed": position,
                    "total": len(rows),
                    "last_key": key,
                    "updated_at": _utc_now(),
                },
            )
    payload = {
        "schema_version": "historical_factor_wide_block_equivalence_v1",
        "created_at": _utc_now(),
        "candidate_manifest_sha256": manifest_sha256,
        "verified_days": len(receipts),
        "verified_wide_bytes": sum(item["wide_bytes"] for item in receipts),
        "days": receipts,
        "passed": len(receipts) == 354,
    }
    if not payload["passed"]:
        raise CleanupContractError(f"expected 354 wide panels, got {len(receipts)}")
    _write_json(args.output, payload)
    _write_json(
        args.progress,
        {"status": "complete", "processed": len(receipts), "updated_at": _utc_now()},
    )
    print(json.dumps({"passed": True, "verified_days": len(receipts)}))
    return 0


def _verified_keys(receipt: Mapping[str, Any], group: str) -> set[str]:
    if group == "B_failure_duplicates":
        return {
            str(item["key"])
            for duplicate_group in receipt.get("groups", ())
            for item in duplicate_group.get("duplicates", ())
        }
    if group == "C_telemetry_conversion":
        summary = pd.read_parquet(receipt["summary_path"])
        return set(summary["source_key"].astype(str))
    if group == "D_wide_panel_replacement":
        return {str(item["wide_key"]) for item in receipt.get("days", ())}
    return set()


def _delete_one(alias_root: str, row: Mapping[str, Any]) -> dict[str, Any]:
    stat = _mc_stat(alias_root, row)
    if stat["status"] != "match":
        raise CleanupContractError(f"pre-delete identity check failed: {stat}")
    target = f"{alias_root.rstrip('/')}/{row['key']}"
    result = subprocess.run(
        ["mc", "rm", "--force", "--json", target],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise CleanupContractError(
            f"object deletion failed: {row['key']}: {result.stderr.strip()}"
        )
    after = subprocess.run(
        ["mc", "stat", "--json", target],
        check=False,
        capture_output=True,
        text=True,
    )
    if after.returncode == 0:
        raise CleanupContractError(f"object remains visible after deletion: {row['key']}")
    return {
        "key": row["key"],
        "bytes": int(row["size"]),
        "etag": _normalize_etag(row["etag"]),
        "deleted_at": _utc_now(),
    }


def delete_supplementary_duplicates(args: argparse.Namespace) -> int:
    review = _read_json(args.review_inventory)
    review_sha256 = sha256_file(args.review_inventory)
    receipt = _read_json(args.verification_receipt)
    if receipt.get("review_inventory_sha256") != review_sha256 or not receipt.get(
        "passed"
    ):
        raise CleanupContractError("supplementary receipt is not bound to the review inventory")
    categories = [str(value) for value in receipt.get("categories", ())]
    expected_groups = _supplementary_duplicate_groups(review, categories)
    expected_keys = {
        key for group in expected_groups for key in group["duplicate_keys"]
    }
    verified_keys = {
        str(item["key"])
        for group in receipt.get("groups", ())
        for item in group.get("duplicates", ())
    }
    if verified_keys != expected_keys:
        raise CleanupContractError("supplementary receipt keys differ from reviewed candidates")
    identity_by_key = {
        key: {"key": key, "size": group["bytes_each"], "etag": group["etag"]}
        for group in expected_groups
        for key in group["duplicate_keys"]
    }
    deleted = []
    rows = [identity_by_key[key] for key in sorted(expected_keys)]
    batch_size = max(args.workers * 4, 1)
    for start in range(0, len(rows), batch_size):
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [
                pool.submit(_delete_one, args.alias_root, row)
                for row in rows[start : start + batch_size]
            ]
            for future in as_completed(futures):
                deleted.append(future.result())
        _write_json(
            args.output,
            {
                "schema_version": "historical_factor_supplementary_deletion_v1",
                "status": "running",
                "review_inventory_sha256": review_sha256,
                "deleted": sorted(deleted, key=lambda item: item["key"]),
            },
        )
    payload = {
        "schema_version": "historical_factor_supplementary_deletion_v1",
        "status": "complete",
        "review_inventory_sha256": review_sha256,
        "categories": categories,
        "deleted_count": len(deleted),
        "deleted_bytes": sum(item["bytes"] for item in deleted),
        "deleted": sorted(deleted, key=lambda item: item["key"]),
        "completed_at": _utc_now(),
    }
    _write_json(args.output, payload)
    print(json.dumps({"deleted_count": len(deleted), "deleted_bytes": payload["deleted_bytes"]}))
    return 0


def delete_calibration_residual(args: argparse.Namespace) -> int:
    plan = _read_json(args.plan)
    plan_sha256 = sha256_file(args.plan)
    if plan_sha256 != args.expected_plan_sha256:
        raise CleanupContractError("calibration residual plan hash differs")
    if plan.get("schema_version") != "historical_factor_calibration_residual_plan_v1":
        raise CleanupContractError("calibration residual plan schema differs")
    parameter = _read_json(args.parameter_receipt)
    if not parameter.get("retained_parameters"):
        raise CleanupContractError("frozen-parameter receipt is incomplete")
    rows = [dict(row) for row in plan.get("objects_to_delete", ())]
    if not rows or any(not _is_calibration_process_residual(str(row["key"])) for row in rows):
        raise CleanupContractError("calibration residual plan contains an invalid target")
    deleted = []
    directory_markers = []
    data_rows = []
    for row in rows:
        if int(row["size"]) == 0 and str(row["key"]).endswith("/"):
            directory_markers.append(str(row["key"]))
        else:
            data_rows.append(row)
    batch_size = max(args.workers * 4, 1)
    for start in range(0, len(data_rows), batch_size):
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [
                pool.submit(_delete_one, args.alias_root, row)
                for row in data_rows[start : start + batch_size]
            ]
            for future in as_completed(futures):
                deleted.append(future.result())
        _write_json(
            args.output,
            {
                "schema_version": "historical_factor_calibration_residual_deletion_v1",
                "status": "running",
                "plan_sha256": plan_sha256,
                "deleted": sorted(deleted, key=lambda item: item["key"]),
            },
        )
    payload = {
        "schema_version": "historical_factor_calibration_residual_deletion_v1",
        "status": "complete",
        "plan_sha256": plan_sha256,
        "deleted_count": len(deleted),
        "deleted_bytes": sum(item["bytes"] for item in deleted),
        "directory_marker_count": len(directory_markers),
        "directory_markers": sorted(directory_markers),
        "deleted": sorted(deleted, key=lambda item: item["key"]),
        "completed_at": _utc_now(),
    }
    _write_json(args.output, payload)
    print(json.dumps({"deleted_count": len(deleted), "deleted_bytes": payload["deleted_bytes"]}))
    return 0


def delete_group(args: argparse.Namespace) -> int:
    if args.group not in DELETE_GROUPS:
        raise CleanupContractError(f"unknown group: {args.group}")
    manifest, manifest_sha256 = _load_candidate_manifest(args.candidates)
    if manifest_sha256 != args.expected_manifest_sha256:
        raise CleanupContractError("candidate manifest hash differs from explicit execution hash")
    rows = _candidate_rows(manifest, [args.group])
    if args.group in {"B_failure_duplicates", "C_telemetry_conversion", "D_wide_panel_replacement"}:
        if args.verification_receipt is None:
            raise CleanupContractError(f"{args.group} requires a verification receipt")
        receipt = _read_json(args.verification_receipt)
        if receipt.get("candidate_manifest_sha256") != manifest_sha256 or not receipt.get(
            "passed"
        ):
            raise CleanupContractError("verification receipt is not bound to the candidate manifest")
        verified = _verified_keys(receipt, args.group)
        expected = {str(row["key"]) for row in rows}
        if verified != expected:
            raise CleanupContractError("verification receipt keys differ from deletion candidates")
    if args.group in {
        "A3_calibration_buckets",
        "A4_calibration_archives",
        "A6_calibration_medians",
    }:
        if args.parameter_receipt is None:
            raise CleanupContractError(f"{args.group} requires a frozen-parameter receipt")
        parameter = _read_json(args.parameter_receipt)
        if parameter.get("candidate_manifest_sha256") != manifest_sha256:
            raise CleanupContractError("parameter receipt is not bound to the candidate manifest")

    deleted = []
    directory_markers = []
    data_rows = []
    for row in sorted(rows, key=lambda item: str(item["key"]), reverse=True):
        if int(row["size"]) == 0 and str(row["key"]).endswith("/"):
            directory_markers.append(str(row["key"]))
            continue
        data_rows.append(row)
    batch_size = max(args.workers * 4, 1)
    for start in range(0, len(data_rows), batch_size):
        batch = data_rows[start : start + batch_size]
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(_delete_one, args.alias_root, row) for row in batch]
            for future in as_completed(futures):
                deleted.append(future.result())
        deleted.sort(key=lambda item: str(item["key"]))
        if deleted:
            _write_json(
                args.output,
                {
                    "schema_version": "historical_factor_deletion_receipt_v1",
                    "status": "running",
                    "candidate_manifest_sha256": manifest_sha256,
                    "group": args.group,
                    "deleted": deleted,
                },
            )
    payload = {
        "schema_version": "historical_factor_deletion_receipt_v1",
        "status": "complete",
        "candidate_manifest_sha256": manifest_sha256,
        "group": args.group,
        "deleted_count": len(deleted),
        "deleted_bytes": sum(item["bytes"] for item in deleted),
        "directory_marker_count": len(directory_markers),
        "directory_markers": directory_markers,
        "deleted": deleted,
        "completed_at": _utc_now(),
    }
    _write_json(args.output, payload)
    print(json.dumps({"group": args.group, "deleted_count": len(deleted)}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--candidates", required=True, type=Path)

    command = subparsers.add_parser("preflight", parents=[shared])
    command.add_argument("--alias-root", default="quota/wenjie")
    command.add_argument("--group", action="append", choices=GROUP_ORDER)
    command.add_argument("--workers", type=int, default=24)
    command.add_argument("--output", required=True, type=Path)
    command.set_defaults(handler=preflight)

    command = subparsers.add_parser("parameter-receipt", parents=[shared])
    command.add_argument("--retained-parameter", action="append", required=True)
    command.add_argument("--output", required=True, type=Path)
    command.set_defaults(handler=parameter_receipt)

    command = subparsers.add_parser("verify-absence", parents=[shared])
    command.add_argument("--deletion-receipt", action="append", required=True, type=Path)
    command.add_argument("--alias-root", default="quota/wenjie")
    command.add_argument("--workers", type=int, default=32)
    command.add_argument("--output", required=True, type=Path)
    command.set_defaults(handler=verify_absence)

    command = subparsers.add_parser("verify-duplicates", parents=[shared])
    command.add_argument("--full-inventory", required=True, type=Path)
    command.add_argument("--base-root", default="/home/wenjie/hdd-store")
    command.add_argument("--output", required=True, type=Path)
    command.set_defaults(handler=verify_duplicates)

    command = subparsers.add_parser("verify-retained-state")
    command.add_argument("--parameter-receipt", required=True, type=Path)
    command.add_argument("--duplicate-verification", required=True, type=Path)
    command.add_argument("--supplementary-verification", required=True, type=Path)
    command.add_argument("--calibration-plan", required=True, type=Path)
    command.add_argument("--wide-verification", required=True, type=Path)
    command.add_argument("--telemetry-migration", required=True, type=Path)
    command.add_argument("--base-root", default="/home/wenjie/hdd-store")
    command.add_argument("--alias-root", default="quota/wenjie")
    command.add_argument("--workers", type=int, default=16)
    command.add_argument("--output", required=True, type=Path)
    command.set_defaults(handler=verify_retained_state)

    command = subparsers.add_parser("verify-supplementary-duplicates")
    command.add_argument("--review-inventory", required=True, type=Path)
    command.add_argument(
        "--category",
        action="append",
        required=True,
        choices=("ml_cae", "research_tables"),
    )
    command.add_argument("--base-root", default="/home/wenjie/hdd-store")
    command.add_argument("--output", required=True, type=Path)
    command.set_defaults(handler=verify_supplementary_duplicates)

    command = subparsers.add_parser("convert-telemetry", parents=[shared])
    command.add_argument("--base-root", default="/home/wenjie/hdd-store")
    command.add_argument("--work-root", required=True, type=Path)
    command.add_argument("--l3-context-coverage", required=True, type=Path)
    command.set_defaults(handler=convert_telemetry)

    command = subparsers.add_parser("plan-calibration-residual", parents=[shared])
    command.add_argument("--full-inventory", required=True, type=Path)
    command.add_argument("--output", required=True, type=Path)
    command.set_defaults(handler=plan_calibration_residual)

    command = subparsers.add_parser("verify-wide-panels", parents=[shared])
    command.add_argument("--base-root", default="/home/wenjie/hdd-store")
    command.add_argument("--output", required=True, type=Path)
    command.add_argument("--progress", required=True, type=Path)
    command.set_defaults(handler=verify_wide_panels)

    command = subparsers.add_parser("delete-group", parents=[shared])
    command.add_argument("--group", required=True, choices=GROUP_ORDER)
    command.add_argument("--alias-root", default="quota/wenjie")
    command.add_argument("--expected-manifest-sha256", required=True)
    command.add_argument("--verification-receipt", type=Path)
    command.add_argument("--parameter-receipt", type=Path)
    command.add_argument("--workers", type=int, default=16)
    command.add_argument("--output", required=True, type=Path)
    command.set_defaults(handler=delete_group)

    command = subparsers.add_parser("delete-supplementary-duplicates")
    command.add_argument("--review-inventory", required=True, type=Path)
    command.add_argument("--verification-receipt", required=True, type=Path)
    command.add_argument("--alias-root", default="quota/wenjie")
    command.add_argument("--workers", type=int, default=16)
    command.add_argument("--output", required=True, type=Path)
    command.set_defaults(handler=delete_supplementary_duplicates)

    command = subparsers.add_parser("delete-calibration-residual")
    command.add_argument("--plan", required=True, type=Path)
    command.add_argument("--expected-plan-sha256", required=True)
    command.add_argument("--parameter-receipt", required=True, type=Path)
    command.add_argument("--alias-root", default="quota/wenjie")
    command.add_argument("--workers", type=int, default=16)
    command.add_argument("--output", required=True, type=Path)
    command.set_defaults(handler=delete_calibration_residual)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        return int(args.handler(args))
    except CleanupContractError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
