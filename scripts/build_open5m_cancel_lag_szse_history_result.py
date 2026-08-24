#!/usr/bin/env python3
"""Validate and publish the complete SZSE cancel-lag history result."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
from typing import Mapping

import pandas as pd


EXPECTED_DATE_COUNT = 601
EXPECTED_COMPUTED_DATE_COUNT = 485
EXPECTED_REUSED_DATE_COUNT = 116
QUALITY_FAILURE_FIELDS = (
    "negative_lag_count",
    "off_10ms_grid_count",
    "lag_ge_300s_count",
    "orphan_cancel_count",
    "duplicate_order_id_count",
)


def build_result(
    output_root: Path,
    *,
    business_revision: str,
    run_id: str,
    guard_manifest: Path,
    report_path: Path,
) -> dict[str, object]:
    manifest = _read_json(output_root / "RESEARCH_MANIFEST.json")
    business = _read_json(output_root / "BUSINESS_RUN_COMPLETE.json")
    guard, resolved_guard_manifest = _read_guard(guard_manifest)
    expected_dates = tuple(str(day) for day in manifest.get("accepted_dates", ()))
    computed_dates = tuple(str(day) for day in manifest.get("computed_dates", ()))
    reused_dates = tuple(str(day) for day in manifest.get("reused_dates", ()))
    completed_dates = tuple(
        path.stem.removeprefix("date=")
        for path in sorted((output_root / "daily/manifests").glob("date=*.json"))
    )

    provenance_counts: Counter[str] = Counter()
    for day in completed_dates:
        daily = _read_json(output_root / "daily/manifests" / f"date={day}.json")
        provenance = daily.get("provenance")
        mode = provenance.get("mode") if isinstance(provenance, dict) else None
        provenance_counts[str(mode)] += 1

    aggregate = pd.read_parquet(
        output_root / "aggregate/delta_t_szse_10ms.parquet"
    )
    grid_complete = (
        len(aggregate) == 30_000
        and aggregate["market"].astype(str).eq("szse").all()
        and aggregate["lag_bin_ms"].tolist() == list(range(0, 300_000, 10))
    )
    histogram_sum = int(aggregate["cancel_message_count"].sum())
    quality = pd.read_parquet(
        output_root / "quality/daily_quality_by_market.parquet"
    )
    quality_identity = (
        len(quality) == EXPECTED_DATE_COUNT
        and quality["date"].astype(str).tolist() == list(expected_dates)
        and quality["market"].astype(str).eq("szse").all()
        and quality["status"].astype(str).eq("complete").all()
    )
    quality_failure_counts = {
        field: int(pd.to_numeric(quality[field], errors="raise").sum())
        for field in QUALITY_FAILURE_FIELDS
    }
    histogram_conserved = histogram_sum == int(
        pd.to_numeric(quality["matched_cancel_messages"], errors="raise").sum()
    )

    query_dates = {table: set() for table in ("order", "trade", "cancel")}
    query_counts: Counter[str] = Counter()
    telemetry_path = output_root / "performance/query_telemetry.jsonl"
    for row in _read_jsonl(telemetry_path):
        table = str(row.get("table"))
        if table in query_dates:
            query_dates[table].add(str(row.get("date")))
            query_counts[table] += int(row.get("query_count", 1))
    query_coverage_complete = all(
        query_dates[table] == set(computed_dates)
        for table in ("order", "trade", "cancel")
    )

    resource = guard.get("resource_usage", guard)
    guard_exit_code = int(guard.get("exit_code", resource.get("exit_code", -1)))
    oom_kill_count = _oom_kill_count(guard)
    complete = all(
        (
            manifest.get("study_id")
            == "open5m_cancel_lag_szse_2024_2026q2_v1",
            manifest.get("markets") == ["szse"],
            len(expected_dates) == EXPECTED_DATE_COUNT,
            len(computed_dates) == EXPECTED_COMPUTED_DATE_COUNT,
            len(reused_dates) == EXPECTED_REUSED_DATE_COUNT,
            completed_dates == expected_dates,
            provenance_counts["computed"] == EXPECTED_COMPUTED_DATE_COUNT,
            provenance_counts["reused"] == EXPECTED_REUSED_DATE_COUNT,
            business.get("status") == "complete",
            int(business.get("completed_date_count", -1)) == EXPECTED_DATE_COUNT,
            int(business.get("computed_date_count", -1))
            == EXPECTED_COMPUTED_DATE_COUNT,
            int(business.get("reused_date_count", -1))
            == EXPECTED_REUSED_DATE_COUNT,
            grid_complete,
            quality_identity,
            not any(quality_failure_counts.values()),
            histogram_conserved,
            query_coverage_complete,
            guard_exit_code == 0,
            oom_kill_count == 0,
            report_path.is_file(),
        )
    )
    inventory = sorted(
        str(path.relative_to(output_root)).replace("\\", "/")
        for path in output_root.rglob("*")
        if path.is_file()
    )
    result = {
        "schema_version": "open5m-cancel-lag-szse-history-result-v1",
        "status": "complete" if complete else "stop_failed",
        "study_id": manifest.get("study_id"),
        "business_revision": business_revision,
        "server_head": _git_revision(),
        "run_id": run_id,
        "start": manifest.get("start"),
        "end": manifest.get("end"),
        "expected_date_count": len(expected_dates),
        "completed_date_count": len(completed_dates),
        "computed_date_count": len(computed_dates),
        "reused_date_count": len(reused_dates),
        "provenance_counts": dict(provenance_counts),
        "stock_day_count": manifest.get("stock_day_counts", {}).get("szse"),
        "histogram_sum": histogram_sum,
        "quality_failure_counts": quality_failure_counts,
        "query_counts_by_table": dict(query_counts),
        "wall_seconds": float(business.get("wall_seconds", 0.0)),
        "cpu_seconds": float(resource.get("cpu_usage_seconds", 0.0) or 0.0),
        "peak_rss_bytes": int(resource.get("memory_peak_bytes", 0) or 0),
        "guard_exit_code": guard_exit_code,
        "oom_kill_count": oom_kill_count,
        "config_hash": manifest.get("config_sha256"),
        "date_hash": manifest.get("accepted_dates_sha256"),
        "universe_hash": manifest.get("universe_sha256"),
        "reuse_evidence": manifest.get("reuse_evidence"),
        "report_path": str(report_path),
        "guard_manifest_path": str(resolved_guard_manifest),
        "output_inventory": inventory,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _atomic_write_json(output_root / "OPEN5M_CANCEL_LAG_SZSE_HISTORY_RESULT.json", result)
    return result


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--guard-manifest", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    return parser.parse_args()


def _read_json(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _read_jsonl(path: Path) -> list[dict[str, object]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _read_guard(pointer: Path) -> tuple[dict[str, object], Path]:
    text = pointer.read_text(encoding="utf-8").strip()
    try:
        direct = json.loads(text)
    except ValueError:
        direct = None
    if isinstance(direct, dict):
        return direct, pointer
    resolved = Path(text).expanduser()
    if not resolved.is_absolute():
        resolved = pointer.parent / resolved
    resolved = resolved.resolve()
    return _read_json(resolved), resolved


def _oom_kill_count(guard: Mapping[str, object]) -> int:
    total = 0
    for key in ("scope", "parent_slice"):
        section = guard.get(key)
        if not isinstance(section, Mapping):
            continue
        events = section.get("events_delta")
        if isinstance(events, Mapping):
            total += int(events.get("oom_kill", 0) or 0)
    return total


def _git_revision() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], text=True, encoding="utf-8"
    ).strip()


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> int:
    args = _parse_args()
    result = build_result(
        args.output_root.resolve(),
        business_revision=args.business_revision,
        run_id=args.run_id,
        guard_manifest=args.guard_manifest.resolve(),
        report_path=args.report.resolve(),
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
