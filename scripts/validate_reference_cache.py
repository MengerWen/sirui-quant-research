#!/usr/bin/env python3
"""Validate the local formal L1 cache without accessing Doris or RQData."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any

import pandas as pd
import pyarrow.parquet as pq


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_ROOT = REPO_ROOT / "因子" / "algobench"
SRC = ALGOBENCH_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.anchors.rqdata_fetch import SCHEMAS  # noqa: E402
from algobench.config import load_config  # noqa: E402
from algobench.paths import (  # noqa: E402
    attention_adjusted_price_manifest_path,
    attention_adjusted_price_root,
    rqdata_batch_manifest_path,
    rqdata_raw_path,
)


PROVIDER = "DorisL1"
FORMAL_RAW_DATASETS = (
    "trading_calendar",
    "instruments",
    "daily_price",
    "st_status",
)
FORMAL_ADJUSTED_DATASETS = ("daily_price_adjusted",)
EXPECTED_SCHEMA_VERSIONS = {
    **{dataset: "l1-v1" for dataset in FORMAL_RAW_DATASETS},
    "daily_price_adjusted": "attention-price-v1",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _latest_records(path: Path) -> tuple[dict[tuple[str, str], dict[str, Any]], list[str]]:
    if not path.exists():
        return {}, [f"manifest missing: {path}"]
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    issues: list[str] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            key = (str(record["dataset"]), str(record["batch_key"]))
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            issues.append(f"invalid manifest line {path}:{line_number}: {exc}")
            continue
        latest[key] = record
    return latest, issues


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def validate_reference_cache(output_root: str | Path) -> dict[str, Any]:
    output_root = Path(output_root).resolve()
    reference_root = rqdata_raw_path(output_root).resolve()
    adjusted_root = attention_adjusted_price_root(output_root).resolve()
    raw_manifest = rqdata_batch_manifest_path(output_root).resolve()
    adjusted_manifest = attention_adjusted_price_manifest_path(output_root).resolve()

    raw_latest, issues = _latest_records(raw_manifest)
    adjusted_latest, adjusted_issues = _latest_records(adjusted_manifest)
    issues.extend(adjusted_issues)
    selected: list[tuple[dict[str, Any], Path]] = []
    dataset_summary: dict[str, dict[str, Any]] = {}

    for dataset, latest, expected_root in (
        *((dataset, raw_latest, reference_root) for dataset in FORMAL_RAW_DATASETS),
        *((dataset, adjusted_latest, adjusted_root) for dataset in FORMAL_ADJUSTED_DATASETS),
    ):
        records = [record for (name, _), record in latest.items() if name == dataset]
        if not records:
            issues.append(f"formal dataset missing from latest manifest: {dataset}")
            dataset_summary[dataset] = {
                "batches": 0,
                "rows": 0,
                "date_min": "",
                "date_max": "",
            }
            continue
        date_mins = [str(record.get("date_min", "")) for record in records if record.get("date_min")]
        date_maxs = [str(record.get("date_max", "")) for record in records if record.get("date_max")]
        dataset_summary[dataset] = {
            "batches": len(records),
            "rows": sum(int(record.get("rows", 0)) for record in records),
            "date_min": min(date_mins, default=""),
            "date_max": max(date_maxs, default=""),
        }
        for record in records:
            path = Path(str(record.get("path", "")))
            if not path.is_absolute():
                path = expected_root / path
            if not _inside(path, expected_root):
                issues.append(f"formal shard escapes expected root: {dataset}: {path}")
                continue
            selected.append((record, path))

    timestamps: set[str] = set()
    providers: set[str] = set()
    for record, path in selected:
        dataset = str(record.get("dataset", ""))
        batch_key = str(record.get("batch_key", ""))
        identity = f"{dataset}/{batch_key}"
        if record.get("status") == "failed":
            issues.append(f"failed formal batch: {identity}: {record.get('error', '')}")
        if int(record.get("duplicate_primary_keys", 0)):
            issues.append(f"duplicate primary keys: {identity}")
        if int(record.get("abnormal_values", 0)):
            issues.append(f"abnormal values: {identity}")
        if str(record.get("provider", "")) != PROVIDER:
            issues.append(
                f"manifest provider mismatch: {identity}: {record.get('provider', '')!r}"
            )
        expected_version = EXPECTED_SCHEMA_VERSIONS[dataset]
        if str(record.get("schema_version", "")) != expected_version:
            issues.append(
                f"manifest schema version mismatch: {identity}: "
                f"{record.get('schema_version', '')!r} != {expected_version!r}"
            )
        if not path.exists():
            issues.append(f"formal shard missing: {identity}: {path}")
            continue
        expected_hash = str(record.get("content_sha256", ""))
        actual_hash = _sha256(path)
        if not expected_hash or actual_hash != expected_hash:
            issues.append(f"manifest hash mismatch: {identity}: {path}")
        names = pq.ParquetFile(path).schema_arrow.names
        expected_columns = list(SCHEMAS[dataset].columns)
        if names != expected_columns:
            issues.append(
                f"schema columns mismatch: {identity}: got={names!r} expected={expected_columns!r}"
            )
            continue
        provenance = pd.read_parquet(
            path, columns=["provider", "fetched_at", "schema_version"]
        )
        content_providers = set(provenance["provider"].dropna().astype(str).unique())
        providers.update(content_providers)
        if content_providers != {PROVIDER}:
            issues.append(
                f"content provider mismatch: {identity}: {sorted(content_providers)!r}"
            )
        content_versions = set(
            provenance["schema_version"].dropna().astype(str).unique()
        )
        if content_versions != {expected_version}:
            issues.append(
                f"content schema version mismatch: {identity}: {sorted(content_versions)!r}"
            )
        parsed = pd.to_datetime(provenance["fetched_at"], errors="coerce", utc=True)
        if parsed.isna().any() or parsed.empty:
            issues.append(f"invalid or empty fetched_at: {identity}")
        timestamps.update(value.isoformat() for value in parsed.dropna().unique())

    if len(timestamps) != 1:
        issues.append(
            f"formal cache has {len(timestamps)} exact fetched_at generations; expected 1"
        )
    if providers != {PROVIDER}:
        issues.append(f"formal cache content providers are {sorted(providers)!r}")

    ordered_timestamps = sorted(timestamps)
    return {
        "passed": not issues,
        "output_root": str(output_root),
        "reference_root": str(reference_root),
        "adjusted_root": str(adjusted_root),
        "raw_manifest": str(raw_manifest),
        "adjusted_manifest": str(adjusted_manifest),
        "formal_batches": len(selected),
        "datasets": dataset_summary,
        "providers": sorted(providers),
        "generation_count": len(ordered_timestamps),
        "generation": ordered_timestamps[0] if len(ordered_timestamps) == 1 else "",
        "generation_min": ordered_timestamps[0] if ordered_timestamps else "",
        "generation_max": ordered_timestamps[-1] if ordered_timestamps else "",
        "issues": issues,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate the five formal DorisL1 cache datasets and provenance."
    )
    parser.add_argument(
        "--config",
        default=str(ALGOBENCH_ROOT / "configs" / "default.yaml"),
    )
    parser.add_argument("--output-root", help="override config output_root")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--json-output")
    args = parser.parse_args(argv)
    output_root = (
        Path(args.output_root)
        if args.output_root
        else load_config(args.config).output_root
    )
    report = validate_reference_cache(output_root)
    if args.json_output:
        target = Path(args.json_output).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise FileExistsError(target)
        temporary = target.with_name(f".{target.name}.tmp")
        temporary.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, target)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        state = "passed" if report["passed"] else "FAILED"
        print(
            f"reference-cache validation {state}: batches={report['formal_batches']} "
            f"generations={report['generation_count']} providers={report['providers']}"
        )
        for issue in report["issues"]:
            print(f"- {issue}")
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
