#!/usr/bin/env python3
"""Validate a cancel-lag run and publish OPEN5M_CANCEL_LAG_RESULT.json."""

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
    expected_dates = tuple(str(value) for value in manifest.get("accepted_dates", []))
    quality_path = output_root / "quality/daily_quality_by_market.parquet"
    quality = pd.read_parquet(quality_path)
    required_markets = {"szse", "sse", "combined"}
    completed_dates = sorted(
        path.stem.removeprefix("date=")
        for path in (output_root / "daily/manifests").glob("date=*.json")
    )
    market_date_counts = {
        market: int(quality["market"].eq(market).sum()) for market in required_markets
    }
    histogram_sums: dict[str, int] = {}
    grid_complete = True
    additive = True
    aggregates: dict[str, pd.DataFrame] = {}
    for market in sorted(required_markets):
        frame = pd.read_parquet(
            output_root / f"aggregate/delta_t_{market}_10ms.parquet"
        )
        aggregates[market] = frame
        grid_complete &= (
            len(frame) == 30_000
            and frame["lag_bin_ms"].tolist() == list(range(0, 300_000, 10))
        )
        histogram_sums[market] = int(frame["cancel_message_count"].sum())
    additive = aggregates["combined"]["cancel_message_count"].equals(
        aggregates["szse"]["cancel_message_count"]
        + aggregates["sse"]["cancel_message_count"]
    )
    failure_fields = (
        "negative_lag_count",
        "off_10ms_grid_count",
        "lag_ge_300s_count",
        "orphan_cancel_count",
        "duplicate_order_id_count",
    )
    quality_failure_counts = {
        field: int(pd.to_numeric(quality[field], errors="raise").sum())
        for field in failure_fields
    }
    query_counts = Counter()
    query_dates: dict[str, set[str]] = {
        table: set() for table in ("order", "trade", "cancel")
    }
    telemetry_path = output_root / "performance/query_telemetry.jsonl"
    if telemetry_path.is_file():
        for line in telemetry_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                table = str(row["table"])
                query_counts[table] += 1
                if table in query_dates:
                    query_dates[table].add(str(row.get("date", "")))
    resource = guard.get("resource_usage", guard)
    guard_exit_code = int(guard.get("exit_code", resource.get("exit_code", -1)))
    oom_kill_count = _oom_kill_count(guard)
    query_coverage_complete = all(
        query_dates[table] == set(expected_dates)
        for table in ("order", "trade", "cancel")
    )
    histogram_quality_conserved = all(
        histogram_sums[market]
        == int(
            quality.loc[
                quality["market"].eq(market), "matched_cancel_messages"
            ].sum()
        )
        for market in required_markets
    )
    complete = all(
        (
            business.get("status") == "complete",
            len(expected_dates) == int(manifest.get("selected_date_count", -1)),
            completed_dates == list(expected_dates),
            all(value == len(expected_dates) for value in market_date_counts.values()),
            not any(quality_failure_counts.values()),
            grid_complete,
            additive,
            histogram_quality_conserved,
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
        "schema_version": "open5m-cancel-lag-result-v1",
        "status": "complete" if complete else "stop_failed",
        "business_revision": business_revision,
        "server_head": _git_revision(),
        "run_id": run_id,
        "start": manifest.get("start"),
        "end": manifest.get("end"),
        "expected_date_count": len(expected_dates),
        "completed_date_count": len(completed_dates),
        "market_date_counts": market_date_counts,
        "stock_day_counts": manifest.get("stock_day_counts", {}),
        "histogram_sums": histogram_sums,
        "quality_failure_counts": quality_failure_counts,
        "query_counts_by_table": dict(query_counts),
        "wall_seconds": float(business.get("wall_seconds", 0.0)),
        "cpu_seconds": float(resource.get("cpu_usage_seconds", 0.0) or 0.0),
        "peak_rss_bytes": int(resource.get("memory_peak_bytes", 0) or 0),
        "guard_exit_code": guard_exit_code,
        "oom_kill_count": oom_kill_count,
        "output_inventory": inventory,
        "config_hash": manifest.get("config_sha256"),
        "date_hash": manifest.get("accepted_dates_sha256"),
        "universe_hash": manifest.get("universe_sha256"),
        "report_path": str(report_path),
        "guard_manifest_path": str(resolved_guard_manifest),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _atomic_write_json(output_root / "OPEN5M_CANCEL_LAG_RESULT.json", result)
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


def _read_guard(pointer: Path) -> tuple[dict[str, object], Path]:
    """Resolve run_guarded.py's manifest pointer and load the actual JSON."""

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
