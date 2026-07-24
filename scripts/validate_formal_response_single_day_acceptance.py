#!/usr/bin/env python3
"""Validate one full-universe optimized response day and emit compact evidence."""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Mapping, Sequence
from uuid import uuid4

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.paths import (  # noqa: E402
    formal_panel_shard_path,
    formal_panel_telemetry_path,
)


SCHEMA_VERSION = "formal_response_single_day_acceptance_v1"
EXPECTED_DATE = "2026-04-01"
WINDOW_TOKEN = "win_0930_0933"
EXPECTED_EVALUATION = "intraday_open3m_vwap0944_0945_v1"
TABLES = ("order", "trade", "cancel")
TARGET_PREFIXES = (
    "f38_",
    "f41_",
    "f42_",
    "f43_",
    "f44_",
    "f45_",
    "f46_",
    "f47_",
    "f51_",
)
RESOURCE_CONFIGURATION = {
    "extract_workers": 2,
    "compute_workers": 16,
    "compute_queue_depth": 18,
    "parser_threads_per_stream": 4,
    "materialized_day_limit": 1,
    "worker_internal_threads": 1,
}
RESOURCE_USAGE_FIELDS = (
    "wall_seconds",
    "cpu_usage_seconds",
    "cpu_user_seconds",
    "cpu_system_seconds",
    "cpu_throttled_seconds",
    "average_effective_cores",
    "io_read_bytes",
    "io_write_bytes",
    "io_read_operations",
    "io_write_operations",
    "memory_peak_bytes",
    "memory_current_end_bytes",
)
REQUIRED_RESOURCE_USAGE_FIELDS = (
    "wall_seconds",
    "cpu_usage_seconds",
    "cpu_user_seconds",
    "cpu_system_seconds",
    "average_effective_cores",
    "memory_peak_bytes",
    "memory_current_end_bytes",
)
RESPONSE_COUNTER_FIELDS = (
    "response_edges_zero_action_skipped",
    "response_edge_output_upper_bound_pruned",
    "response_block_nodes_pushed",
    "response_block_nodes_pruned",
    "response_block_leaf_scans",
    "response_block_impacts_scanned",
    "response_block_fused_fallbacks",
)
RESPONSE_TIMING_FIELDS = (
    "response_fused_scan_seconds",
    "response_block_query_seconds",
    "response_block_fused_fallback_seconds",
)


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_revision() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return completed.stdout.strip()


def _json_object(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value


def _jsonl_objects(paths: Sequence[Path]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for path in paths:
        for line_number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(),
            start=1,
        ):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(
                    f"JSONL object required: {path}:{line_number}"
                )
            rows.append(value)
    return rows


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _filesystem_type(path: Path) -> str:
    completed = subprocess.run(
        ["findmnt", "-n", "-o", "FSTYPE", "-T", str(path)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return completed.stdout.strip()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _runtime_artifact(
    runtime_root: Path,
    manifest: Mapping[str, object],
    name: str,
) -> tuple[Path, str]:
    entry = manifest.get(name)
    _require(isinstance(entry, Mapping), f"runtime {name} entry missing")
    relative = Path(str(entry.get("relative_path", "")))
    _require(
        not relative.is_absolute()
        and bool(relative.parts)
        and all(part not in {"", ".", ".."} for part in relative.parts),
        f"runtime {name} path is unsafe",
    )
    path = runtime_root / relative
    expected_hash = str(entry.get("sha256", ""))
    _require(path.is_file(), f"runtime {name} file missing")
    _require(
        len(expected_hash) == 64 and file_sha256(path) == expected_hash,
        f"runtime {name} hash mismatch",
    )
    return path, expected_hash


def _validate_runtime(
    runtime_root: Path,
    *,
    revision: str,
    preflight: Mapping[str, object],
) -> dict[str, object]:
    manifest_path = runtime_root / "RUNTIME_BUNDLE.json"
    manifest = _json_object(manifest_path)
    _require(manifest.get("status") == "complete", "runtime is incomplete")
    _require(manifest.get("target_revision") == revision, "runtime revision mismatch")
    _require(
        manifest.get("pending_parameter_set_count") == 0
        and manifest.get("pending_calibration_specification_count") == 0,
        "runtime contains pending calibration",
    )
    for name, expected in (
        ("contains_raw_l2_rows", False),
        ("copied_source_day_bucket_files", 0),
        ("contains_derived_day_buckets", False),
        ("contains_placebo", False),
    ):
        _require(manifest.get(name) == expected, f"runtime {name} mismatch")
    parameter, parameter_hash = _runtime_artifact(
        runtime_root, manifest, "params_frozen"
    )
    parameter_manifest, parameter_manifest_hash = _runtime_artifact(
        runtime_root, manifest, "parameter_manifest"
    )
    baseline_manifest, baseline_hash = _runtime_artifact(
        runtime_root, manifest, "baseline_manifest"
    )
    manifest_hash = file_sha256(manifest_path)
    _require(
        preflight.get("runtime_manifest_sha256") == manifest_hash
        and preflight.get("params_frozen_sha256") == parameter_hash
        and preflight.get("baseline_manifest_sha256") == baseline_hash,
        "preflight runtime hashes mismatch",
    )
    return {
        "root": str(runtime_root),
        "manifest_path": str(manifest_path),
        "manifest_sha256": manifest_hash,
        "params_frozen_path": str(parameter),
        "params_frozen_sha256": parameter_hash,
        "parameter_manifest_path": str(parameter_manifest),
        "parameter_manifest_sha256": parameter_manifest_hash,
        "baseline_manifest_path": str(baseline_manifest),
        "baseline_manifest_sha256": baseline_hash,
        "factor_window_spec_hash": manifest.get("factor_window_spec_hash"),
        "pending_parameter_set_count": 0,
    }


def _validate_guard(pointer: Path, *, revision: str) -> dict[str, object]:
    _require(pointer.is_file(), "guard pointer missing")
    manifest_path = Path(pointer.read_text(encoding="utf-8").strip())
    _require(manifest_path.is_file(), "guard manifest missing")
    guard = _json_object(manifest_path)
    watchdog = guard.get("watchdog")
    resource = guard.get("resource_usage")
    scope = guard.get("scope")
    parent = guard.get("parent_slice")
    _require(guard.get("git_revision") == revision, "guard revision mismatch")
    _require(
        guard.get("exit_code") == 0
        and guard.get("killed_by_guard") is False
        and guard.get("termination_reason") is None
        and guard.get("guard_error") is None,
        "guard did not finish normally",
    )
    _require(
        isinstance(watchdog, Mapping)
        and watchdog.get("enabled") is True
        and watchdog.get("triggered") is False,
        "guard watchdog mismatch",
    )
    _require(isinstance(resource, Mapping), "guard resource usage missing")
    for name in RESOURCE_USAGE_FIELDS:
        _require(name in resource, f"guard resource field missing: {name}")
        value = resource.get(name)
        if value is None and name not in REQUIRED_RESOURCE_USAGE_FIELDS:
            continue
        _require(
            isinstance(value, (int, float)) and not isinstance(value, bool),
            f"guard resource field missing: {name}",
        )
        _require(float(value) >= 0, f"guard resource field negative: {name}")
    wall = float(resource["wall_seconds"])
    cpu = float(resource["cpu_usage_seconds"])
    average = float(resource["average_effective_cores"])
    if wall > 0:
        _require(
            abs(average - cpu / wall) <= max(1e-6, abs(average) * 1e-6),
            "guard average effective cores mismatch",
        )
    for label, value in (("scope", scope), ("parent", parent)):
        _require(isinstance(value, Mapping), f"guard {label} evidence missing")
        events = value.get("events_delta")
        _require(isinstance(events, Mapping), f"guard {label} events missing")
        for name in ("oom_kill",):
            _require(int(events.get(name, 0)) == 0, f"guard {label} OOM event")
        if label == "scope":
            for name in ("oom", "max"):
                _require(int(events.get(name, 0)) == 0, f"guard scope {name} event")
    return {
        "pointer": str(pointer),
        "manifest_path": str(manifest_path),
        "manifest_sha256": file_sha256(manifest_path),
        "exit_code": 0,
        "watchdog_enabled": True,
        "watchdog_triggered": False,
        "memory_max": guard.get("memory_max"),
        "resource_usage": dict(resource),
        "scope_events_delta": dict(scope["events_delta"]),
        "parent_events_delta": dict(parent["events_delta"]),
    }


def _validate_logs(root: Path, *, expected_codes: Sequence[str]) -> dict[str, object]:
    progress_paths = sorted(root.rglob("*.progress.jsonl"))
    failure_paths = sorted(root.rglob("*.failures.jsonl"))
    progress = _jsonl_objects(progress_paths)
    failures = _jsonl_objects(failure_paths)
    _require(bool(progress_paths) and bool(progress), "progress JSONL is empty")
    _require(bool(failure_paths), "failure JSONL inventory missing")
    _require(not failures, "failure JSONL is non-empty")
    events: dict[str, int] = {}
    codes: set[str] = set()
    pids: set[int] = set()
    for row in progress:
        event = str(row.get("event_type", ""))
        events[event] = events.get(event, 0) + 1
        code = str(row.get("code", ""))
        if code:
            codes.add(code)
        pid = row.get("pid")
        if isinstance(pid, int):
            pids.add(pid)
    for event in ("consumer_start", "consumer_complete", "response_progress"):
        _require(events.get(event, 0) > 0, f"missing progress event: {event}")
    _require(
        set(codes).issubset(set(expected_codes)),
        "progress inventory contains unexpected codes",
    )
    return {
        "progress_paths": [
            path.relative_to(root).as_posix() for path in progress_paths
        ],
        "failure_paths": [
            path.relative_to(root).as_posix() for path in failure_paths
        ],
        "progress_row_count": len(progress),
        "failure_row_count": 0,
        "event_counts": dict(sorted(events.items())),
        "codes": sorted(codes),
        "worker_pids": sorted(pids),
    }


def _distribution(values: Sequence[float]) -> dict[str, object]:
    series = pd.Series(tuple(values), dtype=float)
    if series.empty:
        return {
            "count": 0,
            "sum": 0.0,
            "p50": 0.0,
            "p90": 0.0,
            "p95": 0.0,
            "max": 0.0,
        }
    return {
        "count": int(len(series)),
        "sum": float(series.sum()),
        "p50": float(series.quantile(0.50)),
        "p90": float(series.quantile(0.90)),
        "p95": float(series.quantile(0.95)),
        "max": float(series.max()),
    }


def _validate_response(
    telemetry: Mapping[str, object],
    *,
    completed_codes: Sequence[str],
    expected_codes: Sequence[str],
) -> dict[str, object]:
    raw_rows = telemetry.get("stock_response_telemetry")
    _require(isinstance(raw_rows, list), "stock response telemetry missing")
    rows: dict[str, Mapping[str, object]] = {}
    metric_values: dict[str, list[float]] = {
        name: [] for name in (*RESPONSE_COUNTER_FIELDS, *RESPONSE_TIMING_FIELDS)
    }
    context_bytes: list[float] = []
    index_bytes: list[float] = []
    fallback_reasons: dict[str, int] = {}
    for raw in raw_rows:
        _require(isinstance(raw, Mapping), "invalid stock response row")
        code = str(raw.get("code", ""))
        _require(code and code not in rows, "duplicate stock response code")
        _require(
            raw.get("response_execution_mode") == "optimized",
            f"non-optimized response row: {code}",
        )
        for name in (
            "response_dataframe_build_count",
            "response_dataframe_copy_count",
            "response_candidate_dict_count",
            "response_candidate_list_count",
            "market_impacts_dataframe_retained_bytes",
        ):
            _require(int(raw.get(name, -1)) == 0, f"response object invariant: {name}")
        evaluator = raw.get("response_evaluator")
        _require(isinstance(evaluator, Mapping), "response evaluator missing")
        actual = evaluator.get("response_block_index_actual_bytes")
        budget = evaluator.get("response_block_index_budget_bytes")
        _require(
            isinstance(actual, (int, float))
            and isinstance(budget, (int, float))
            and float(actual) >= 0
            and float(actual) <= float(budget),
            "response block index budget exceeded",
        )
        index_bytes.append(float(actual))
        context = float(raw.get("response_stock_context_retained_bytes", -1))
        market_index = float(raw.get("market_impact_index_retained_bytes", -1))
        _require(context >= 0 and market_index >= 0, "response context bytes missing")
        context_bytes.append(context + market_index)
        for name in metric_values:
            value = evaluator.get(name)
            _require(
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and float(value) >= 0,
                f"response telemetry missing or negative: {name}",
            )
            metric_values[name].append(float(value))
        reasons = evaluator.get("response_block_fallback_reasons")
        _require(isinstance(reasons, Mapping), "response fallback reasons missing")
        for reason, count in reasons.items():
            _require(int(count) >= 0, "negative response fallback reason count")
            fallback_reasons[str(reason)] = fallback_reasons.get(
                str(reason), 0
            ) + int(count)
        rows[code] = raw
    _require(
        sorted(rows) == sorted(completed_codes),
        "stock response telemetry coverage mismatch",
    )
    key_code = "001257"
    key_timing = None
    if key_code in expected_codes:
        _require(
            key_code in completed_codes or key_code in set(expected_codes).difference(
                completed_codes
            ),
            "001257 missing from processing inventory",
        )
        if key_code in rows:
            evaluator = rows[key_code]["response_evaluator"]
            key_timing = {
                name: evaluator[name] for name in RESPONSE_TIMING_FIELDS
            }
    return {
        "mode": "optimized",
        "completed_stock_count": len(rows),
        "metric_distributions": {
            name: _distribution(values)
            for name, values in sorted(metric_values.items())
        },
        "context_bytes_distribution": _distribution(context_bytes),
        "block_index_bytes_distribution": _distribution(index_bytes),
        "fused_fallback_reasons": dict(sorted(fallback_reasons.items())),
        "001257_response_timing": key_timing,
    }


def _logical_output_inventory(root: Path) -> dict[str, int]:
    files = [
        path
        for path in root.rglob("*")
        if path.is_file() and not path.name.startswith(".atomic-")
    ]
    return {
        "file_count": len(files),
        "logical_bytes": sum(int(path.stat().st_size) for path in files),
    }


def _forbidden_output_state(root: Path, date: str) -> dict[str, object]:
    day_bucket = (
        root
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / WINDOW_TOKEN
        / f"date={date}"
    )
    forbidden_roots = (
        root / "intraday_labels",
        root / "labels",
        day_bucket,
    )
    partials = [
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.name.endswith((".tmp", ".partial"))
        or path.name.startswith(".atomic-")
    ]
    training_artifacts = [
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if any(
            token in path.parts
            for token in (
                "calibration_sufficient",
                "placebo_anchors",
                "placebo_orders",
            )
        )
    ]
    return {
        "evaluation_training_artifacts_present": (
            any(path.exists() for path in forbidden_roots)
            or bool(training_artifacts)
        ),
        "evaluation_day_bucket_exists": day_bucket.exists(),
        "label_roots_present": [
            str(path) for path in forbidden_roots[:2] if path.exists()
        ],
        "training_artifact_paths": training_artifacts[:20],
        "partial_or_tmp_paths": partials[:20],
    }


def validate_acceptance(
    *,
    output_root: str | Path,
    runtime_bundle: str | Path,
    guard_pointer: str | Path,
    date: str,
) -> dict[str, object]:
    _require(date == EXPECTED_DATE, "acceptance date must be 2026-04-01")
    root = Path(output_root).expanduser().resolve()
    runtime_root = Path(runtime_bundle).expanduser().resolve()
    pointer = Path(guard_pointer).expanduser().resolve()
    _require(root.is_dir(), "output root missing")
    _require(runtime_root.is_dir(), "runtime bundle missing")
    preflight_path = root.parent / "PREFLIGHT.json"
    preflight = _json_object(preflight_path)
    revision = git_revision()
    _require(
        preflight.get("status") == "complete"
        and preflight.get("revision") == revision
        and preflight.get("date") == date
        and preflight.get("response_execution_mode") == "optimized"
        and preflight.get("explicit_code_whitelist") is False,
        "preflight identity mismatch",
    )
    _require(
        Path(str(preflight.get("output_root", ""))).resolve() == root
        and Path(str(preflight.get("runtime_bundle_root", ""))).resolve()
        == runtime_root,
        "preflight path identity mismatch",
    )
    output_filesystem = _filesystem_type(root)
    runtime_filesystem = _filesystem_type(runtime_root)
    _require(
        output_filesystem == "fuse.s3fs"
        and runtime_filesystem == "fuse.s3fs"
        and preflight.get("output_filesystem") == output_filesystem
        and preflight.get("runtime_filesystem") == runtime_filesystem
        and preflight.get("scratch_filesystem") == "tmpfs",
        "formal storage filesystem contract mismatch",
    )
    runtime = _validate_runtime(
        runtime_root,
        revision=revision,
        preflight=preflight,
    )
    guard = _validate_guard(pointer, revision=revision)
    _require(guard.get("memory_max") == "100G", "guard memory max mismatch")

    panel_path = formal_panel_shard_path(
        root, date, window_token=WINDOW_TOKEN
    )
    telemetry_path = formal_panel_telemetry_path(
        root, date, window_token=WINDOW_TOKEN
    )
    _require(panel_path.is_file(), "formal panel shard missing")
    telemetry = _json_object(telemetry_path)
    panel = pd.read_parquet(panel_path)
    complete_path = (
        root
        / "formal_multiwindow"
        / "formal_multiwindow_runner_v1"
        / f"complete_{date}_{date}.json"
    )
    complete = _json_object(complete_path)
    _require(
        complete.get("status") == "success"
        and complete.get("dates") == [date]
        and complete.get("evaluation_ids") == [EXPECTED_EVALUATION],
        "multiwindow completion identity mismatch",
    )
    _require(
        complete.get("evaluation_config_hash")
        == preflight.get("evaluation_config_hash")
        and telemetry.get("registry_hash") == preflight.get("registry_hash")
        and telemetry.get("scorer_registry_hash")
        == preflight.get("scorer_registry_hash"),
        "config, registry, or scorer hash mismatch",
    )
    for column, expected in (
        ("registry_hash", preflight.get("registry_hash")),
        ("scorer_registry_hash", preflight.get("scorer_registry_hash")),
    ):
        _require(
            column in panel
            and set(panel[column].astype(str)) == {str(expected)},
            f"panel {column} mismatch",
        )
    _require(
        telemetry.get("phase") == "evaluation"
        and telemetry.get("engine_phase") == "score"
        and telemetry.get("response_execution_mode") == "optimized"
        and telemetry.get("event_replay_mode") == "fused"
        and telemetry.get("pair_scoring_mode") == "stream"
        and telemetry.get("train_artifact_mode") == "sufficient",
        "formal score-only mode mismatch",
    )
    pair_plan = telemetry.get("pair_execution_plan")
    if isinstance(pair_plan, Mapping):
        _require(
            pair_plan.get("create_parquet_sink") is False
            and pair_plan.get("create_calibration_sink") is False
            and pair_plan.get("persist_full_pairs") is False
            and pair_plan.get("require_exact_shadow_compare") is False,
            "score-only pair execution plan mismatch",
        )
    resources = telemetry.get("resource_configuration")
    _require(
        isinstance(resources, Mapping)
        and all(resources.get(name) == value for name, value in RESOURCE_CONFIGURATION.items())
        and isinstance(preflight.get("resources"), Mapping)
        and all(
            preflight["resources"].get(name) == value
            for name, value in RESOURCE_CONFIGURATION.items()
        )
        and preflight["resources"].get("memory_max") == "100G",
        "resource configuration mismatch",
    )

    expected_codes = list(map(str, telemetry.get("expected_codes", ())))
    available_codes = list(map(str, telemetry.get("available_codes", ())))
    no_evidence_codes = list(
        map(str, telemetry.get("no_evidence_codes", ()))
    )
    _require(
        bool(expected_codes)
        and expected_codes == sorted(set(expected_codes))
        and sorted(available_codes + no_evidence_codes) == expected_codes
        and not set(available_codes).intersection(no_evidence_codes),
        "dynamic universe accounting mismatch",
    )
    _require(
        not panel.duplicated(["date", "code"]).any()
        and panel["date"].astype(str).eq(date).all()
        and panel["code"].astype(str).tolist() == expected_codes,
        "panel universe mismatch",
    )
    logs = _validate_logs(root, expected_codes=expected_codes)
    processing_inventory = sorted(set(logs["codes"]) | set(no_evidence_codes))
    _require(
        set(available_codes).issubset(processing_inventory),
        "available codes missing from processing inventory",
    )
    if "001257" in expected_codes:
        _require(
            "001257" in processing_inventory,
            "001257 missing from processing inventory",
        )

    formal_columns = list(map(str, telemetry.get("formal_columns", ())))
    statuses = telemetry.get("factor_status_counts")
    _require(isinstance(statuses, Mapping), "factor status inventory missing")
    active_specs = sorted(map(str, statuses))
    _require(len(active_specs) == 58, "active specification count mismatch")
    _require(len(formal_columns) == 174, "formal column count mismatch")
    _require(
        all(column in panel.columns for column in formal_columns),
        "formal panel columns missing",
    )
    _require(
        all(any(spec.startswith(prefix) for spec in active_specs) for prefix in TARGET_PREFIXES),
        "target response specification missing",
    )
    _require(
        telemetry.get("pending_calibration_specification_count") == 0
        and int(telemetry.get("computed_specification_count", 0)) > 0,
        "pending or empty specification execution",
    )
    hidden_failures = sum(
        int(count)
        for values in statuses.values()
        if isinstance(values, Mapping)
        for status, count in values.items()
        if str(status).lower() in {"failed", "failure", "error"}
    )
    _require(hidden_failures == 0, "hidden factor failures present")

    queries = telemetry.get("l2_queries_per_table")
    intervals = telemetry.get("l2_data_time_intervals")
    fingerprints = telemetry.get("l2_data_time_interval_fingerprints")
    read_rows = telemetry.get("l2_query_read_rows")
    retained_rows = telemetry.get("l2_query_retained_rows")
    discarded_rows = telemetry.get("l2_query_discarded_rows")
    for value, label in (
        (queries, "query counts"),
        (intervals, "query intervals"),
        (fingerprints, "query fingerprints"),
        (read_rows, "query read rows"),
        (retained_rows, "query retained rows"),
        (discarded_rows, "query discarded rows"),
    ):
        _require(isinstance(value, Mapping), f"L2 {label} missing")
    cutoff = datetime.fromisoformat(f"{date} 09:33:00")
    for table in TABLES:
        _require(queries.get(table) == 1, f"{table} query count mismatch")
        rows = intervals.get(table)
        _require(isinstance(rows, list) and len(rows) == 1, f"{table} interval mismatch")
        end = datetime.fromisoformat(str(rows[0].get("end_exclusive")))
        _require(end <= cutoff, f"{table} query crosses 09:33")
        _require(bool(fingerprints.get(table)), f"{table} interval fingerprint missing")
        read = int(read_rows.get(table, -1))
        retained = int(retained_rows.get(table, -1))
        discarded = int(discarded_rows.get(table, -1))
        _require(
            min(read, retained, discarded) >= 0
            and read == retained + discarded,
            f"{table} row accounting mismatch",
        )

    response = _validate_response(
        telemetry,
        completed_codes=available_codes,
        expected_codes=expected_codes,
    )
    _require(
        telemetry.get("stock_day_exactness_evidence") == [],
        "exactness evidence present in formal full-day run",
    )
    cleanup = _forbidden_output_state(root, date)
    _require(
        cleanup["evaluation_training_artifacts_present"] is False
        and not cleanup["partial_or_tmp_paths"]
        and int(telemetry.get("derived_scratch_orphan_files", 0)) == 0,
        "evaluation training, partial, or orphan artifacts present",
    )
    logical_output = _logical_output_inventory(root)
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "date": date,
        "revision": revision,
        "q2_started": False,
        "output_root": str(root),
        "filesystems": {
            "output": output_filesystem,
            "runtime": runtime_filesystem,
            "scratch": preflight.get("scratch_filesystem"),
        },
        "identity": {
            "evaluation_config_hash": complete.get("evaluation_config_hash"),
            "registry_hash": telemetry.get("registry_hash"),
            "scorer_registry_hash": telemetry.get("scorer_registry_hash"),
            "runtime": runtime,
        },
        "universe": {
            "expected_code_count": len(expected_codes),
            "available_code_count": len(available_codes),
            "no_evidence_code_count": len(no_evidence_codes),
            "expected_codes_sha256": hashlib.sha256(
                "\n".join(expected_codes).encode("utf-8")
            ).hexdigest(),
            "001257_expected": "001257" in expected_codes,
            "001257_processed": "001257" in processing_inventory,
        },
        "inputs": {
            "queries_per_table": dict(queries),
            "intervals": dict(intervals),
            "interval_fingerprints": dict(fingerprints),
            "read_rows": dict(read_rows),
            "retained_rows": dict(retained_rows),
            "discarded_rows": dict(discarded_rows),
        },
        "schema": {
            "active_specification_count": len(active_specs),
            "formal_column_count": len(formal_columns),
            "computed_specification_count": telemetry.get(
                "computed_specification_count"
            ),
            "skipped_specification_count": telemetry.get(
                "skipped_specification_count"
            ),
            "pending_calibration_specification_count": 0,
            "hidden_factor_failure_count": hidden_failures,
        },
        "logs": logs,
        "response": response,
        "performance": {
            "guard_resource_usage": guard["resource_usage"],
            "timing_seconds": telemetry.get("timing_seconds"),
            "stock_day_factor_timing_seconds": telemetry.get(
                "stock_day_factor_timing_seconds"
            ),
            "stock_day_phase_timing_seconds": telemetry.get(
                "stock_day_phase_timing_seconds"
            ),
            "scheduler_phase_timing_seconds": telemetry.get(
                "scheduler_phase_timing_seconds"
            ),
            "top_slow_stocks": telemetry.get("top_slow_stocks"),
            "pair_reduction_telemetry": telemetry.get(
                "pair_reduction_telemetry"
            ),
            "max_compute_tasks_in_flight_observed": telemetry.get(
                "max_compute_tasks_in_flight_observed"
            ),
            "max_busy_workers_observed": telemetry.get(
                "max_busy_workers_observed"
            ),
            "logical_output": logical_output,
            "measurement_notes": {
                "authoritative_elapsed_metric": "guard_resource_usage.wall_seconds",
                "cgroup_io_scope": (
                    "physical cgroup I/O; FUSE/S3 network traffic may not be "
                    "fully represented"
                ),
                "unavailable_cgroup_counters": [
                    name
                    for name in (
                        "cpu_throttled_seconds",
                        "io_read_bytes",
                        "io_write_bytes",
                        "io_read_operations",
                        "io_write_operations",
                    )
                    if guard["resource_usage"].get(name) is None
                ],
                "logical_output_scope": "S3FS-visible files and logical bytes",
            },
        },
        "guard": guard,
        "cleanup": cleanup,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--runtime-bundle", type=Path, required=True)
    parser.add_argument("--guard-pointer", type=Path, required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        summary = validate_acceptance(
            output_root=args.output_root,
            runtime_bundle=args.runtime_bundle,
            guard_pointer=args.guard_pointer,
            date=args.date,
        )
        _atomic_write_json(args.json_output, summary)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"single-day acceptance validation failed: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "status": summary["status"],
                "date": summary["date"],
                "wall_seconds": summary["guard"]["resource_usage"][
                    "wall_seconds"
                ],
                "json_output": str(args.json_output.resolve()),
            },
            ensure_ascii=True,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
