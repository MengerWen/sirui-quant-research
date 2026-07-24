#!/usr/bin/env python3
"""Fail-closed exact comparison of two real-stock response canary outputs."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Mapping, Sequence

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_exactness import (  # noqa: E402
    frame_exactness_identity,
    identities_sha256,
)
from algobench.paths import (  # noqa: E402
    formal_panel_shard_path,
    formal_panel_telemetry_path,
)


SCHEMA_VERSION = "formal-response-canary-comparison-v1"
EXPECTED_FACTOR_INTERVALS = {
    table: [
        {
            "start_inclusive": None,
            "end_exclusive": "2026-04-01 09:33:00",
        }
    ]
    for table in ("order", "trade", "cancel")
}
TARGET_SPECIFICATION_PREFIXES = (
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


def compare_response_canaries(
    legacy_root: str | Path,
    optimized_root: str | Path,
    *,
    date: str,
    window_token: str = "win_0930_0933",
    selection_manifest: str | Path | None = None,
) -> dict[str, object]:
    legacy = _collect(
        Path(legacy_root), date=date, window_token=window_token
    )
    optimized = _collect(
        Path(optimized_root), date=date, window_token=window_token
    )
    compared = {
        name: {
            "legacy": legacy[name],
            "optimized": optimized[name],
            "exact": legacy[name] == optimized[name],
        }
        for name in (
            "codes",
            "panel_schema",
            "formal_values",
            "formal_nan_masks",
            "diagnostic_values",
            "diagnostic_nan_masks",
            "factor_status_counts",
            "active_specification_ids",
            "target_specification_ids",
            "pair_candidate_identity",
            "input_identity",
            "shared_artifact_identity",
            "factor_telemetry_identity",
            "response_winner_identity",
            "query_interval_identity",
            "runtime_bundle_identity",
        )
    }
    mismatches = [
        name
        for name, evidence in compared.items()
        if not bool(evidence["exact"])
    ]
    optimized_invariants = _optimized_invariants(optimized)
    legacy_invariants = _legacy_invariants(legacy)
    common_invariants = {
        "legacy": _common_invariants(legacy),
        "optimized": _common_invariants(optimized),
    }
    log_invariants = {
        "legacy": _log_invariants(legacy["logs"]),
        "optimized": _log_invariants(optimized["logs"]),
    }
    failed_invariants = [
        *[
            f"optimized:{name}"
            for name, passed in optimized_invariants.items()
            if not passed
        ],
        *[
            f"legacy:{name}"
            for name, passed in legacy_invariants.items()
            if not passed
        ],
        *[
            f"{mode}:common:{name}"
            for mode, values in common_invariants.items()
            for name, passed in values.items()
            if not passed
        ],
        *[
            f"{mode}:logs:{name}"
            for mode, values in log_invariants.items()
            for name, passed in values.items()
            if not passed
        ],
    ]
    interval_projection = (
        _interval_projection_comparison(
            _json_object(Path(selection_manifest)),
            legacy=legacy,
            optimized=optimized,
        )
        if selection_manifest is not None
        else {
            "status": "not_requested",
            "mismatches": [],
        }
    )
    projection_mismatches = [
        f"interval_projection:{value}"
        for value in interval_projection["mismatches"]
    ]
    mismatches.extend(projection_mismatches)
    return {
        "schema_version": SCHEMA_VERSION,
        "date": date,
        "window_token": window_token,
        "legacy_root": str(Path(legacy_root).resolve()),
        "optimized_root": str(Path(optimized_root).resolve()),
        "comparisons": compared,
        "mismatches": mismatches,
        "correctness_difference_count": len(mismatches),
        "legacy_invariants": legacy_invariants,
        "optimized_invariants": optimized_invariants,
        "common_invariants": common_invariants,
        "log_invariants": log_invariants,
        "failed_invariants": failed_invariants,
        "interval_projection": interval_projection,
        "status": (
            "exact"
            if not mismatches and not failed_invariants
            else "failed"
        ),
        "performance_observations": {
            "legacy": legacy["performance_observations"],
            "optimized": optimized["performance_observations"],
        },
        "response_telemetry": {
            "legacy": legacy["response_telemetry"],
            "optimized": optimized["response_telemetry"],
        },
        "logs": {
            "legacy": legacy["logs"],
            "optimized": optimized["logs"],
        },
        "guards": {
            "legacy": legacy["guard"],
            "optimized": optimized["guard"],
        },
    }


def _collect(
    root: Path,
    *,
    date: str,
    window_token: str,
) -> dict[str, object]:
    resolved = root.expanduser().resolve()
    panel_path = formal_panel_shard_path(
        resolved, date, window_token=window_token
    )
    telemetry_path = formal_panel_telemetry_path(
        resolved, date, window_token=window_token
    )
    panel = pd.read_parquet(panel_path)
    telemetry = _json_object(telemetry_path)
    panel = panel.sort_values(
        ["date", "code"], kind="mergesort"
    ).reset_index(drop=True)
    codes = panel["code"].astype(str).tolist()
    if panel.duplicated(["date", "code"]).any():
        raise ValueError(f"duplicate code/date rows: {panel_path}")
    if codes != sorted(codes):
        raise ValueError(f"panel codes are not sorted: {panel_path}")
    formal_columns = [
        str(value) for value in telemetry.get("formal_columns", ())
    ]
    missing_formal = sorted(set(formal_columns).difference(panel.columns))
    if missing_formal:
        raise ValueError(
            f"formal panel columns are missing: {missing_formal[:10]}"
        )
    diagnostic_columns = [
        str(column)
        for column in panel.columns
        if str(column).startswith("diag__")
    ]
    statuses = telemetry.get("factor_status_counts", {})
    if not isinstance(statuses, Mapping):
        raise ValueError("factor_status_counts must be a mapping")
    active_specs = sorted(str(value) for value in statuses)
    stock_exactness = _stock_mapping(
        telemetry.get("stock_day_exactness_evidence", ()),
        name="stock_day_exactness_evidence",
    )
    stock_response = _stock_mapping(
        telemetry.get("stock_response_telemetry", ()),
        name="stock_response_telemetry",
    )
    if sorted(stock_exactness) != codes:
        raise ValueError(
            "exactness evidence code set differs from panel code set"
        )
    if sorted(stock_response) != codes:
        raise ValueError(
            "response telemetry code set differs from panel code set"
        )
    query_intervals = telemetry.get("l2_data_time_intervals", {})
    execution_contract = {
        "phase": telemetry.get("phase"),
        "engine_phase": telemetry.get("engine_phase"),
        "pending_calibration_specification_count": telemetry.get(
            "pending_calibration_specification_count"
        ),
        "computed_specification_count": telemetry.get(
            "computed_specification_count"
        ),
        "skipped_specification_count": telemetry.get(
            "skipped_specification_count"
        ),
        "evaluation_day_bucket_exists": (
            resolved
            / "derived_day_buckets"
            / "formal_derived_day_buckets_v1"
            / window_token
            / f"date={date}"
        ).exists(),
    }
    return {
        "codes": codes,
        "panel_schema": {
            "columns": list(panel.columns),
            "formal_columns": formal_columns,
            "formal_columns_hash": telemetry.get("formal_columns_hash"),
            "engine_schema_versions": sorted(
                panel["engine_schema_version"].astype(str).unique()
            ),
            "registry_hashes": sorted(
                panel["registry_hash"].astype(str).unique()
            ),
            "scorer_registry_hashes": sorted(
                panel["scorer_registry_hash"].astype(str).unique()
            ),
        },
        "formal_values": frame_exactness_identity(
            panel.loc[:, ["date", "code", *formal_columns]]
        ),
        "formal_nan_masks": _null_mask_identity(
            panel.loc[:, formal_columns]
        ),
        "diagnostic_values": frame_exactness_identity(
            panel.loc[:, ["date", "code", *diagnostic_columns]]
        ),
        "diagnostic_nan_masks": _null_mask_identity(
            panel.loc[:, diagnostic_columns]
        ),
        "factor_status_counts": _canonical(statuses),
        "active_specification_ids": active_specs,
        "target_specification_ids": [
            value
            for value in active_specs
            if value.startswith(TARGET_SPECIFICATION_PREFIXES)
        ],
        "pair_candidate_identity": {
            "logical_fingerprints": telemetry.get(
                "pair_candidate_logical_fingerprints", {}
            ),
            "replacement_order_ids": telemetry.get(
                "pair_candidate_replacement_order_ids", {}
            ),
            "candidate_rows": telemetry.get("pair_candidate_rows"),
            "accepted_pair_count": telemetry.get(
                "pair_candidate_accepted_pair_count"
            ),
        },
        "input_identity": {
            code: {
                "input_tables": value.get("input_tables"),
                "input_tables_sha256": value.get(
                    "input_tables_sha256"
                ),
                "factor_events": value.get("factor_events"),
            }
            for code, value in stock_exactness.items()
        },
        "shared_artifact_identity": {
            code: value.get("shared_artifacts")
            for code, value in stock_exactness.items()
        },
        "factor_telemetry_identity": {
            code: value.get("factor_telemetry_sha256")
            for code, value in stock_exactness.items()
        },
        "response_winner_identity": {
            code: {
                "evidence": value.get("response_winners"),
                "sha256": value.get("response_winners_sha256"),
            }
            for code, value in stock_exactness.items()
        },
        "query_interval_identity": {
            "upper_bound": telemetry.get("l2_data_time_upper_bound"),
            "intervals": query_intervals,
            "interval_fingerprints": telemetry.get(
                "l2_data_time_interval_fingerprints", {}
            ),
            "queries_per_table": telemetry.get(
                "l2_queries_per_table", {}
            ),
            "query_count": telemetry.get("l2_query_count"),
            "table_rows": telemetry.get("table_rows", {}),
        },
        "runtime_bundle_identity": _runtime_bundle_identity(resolved),
        "execution_contract": execution_contract,
        "guard": _guard_evidence(resolved),
        "response_telemetry": stock_response,
        "performance_observations": {
            "timing_seconds": telemetry.get("timing_seconds", {}),
            "stock_day_factor_timing_seconds": telemetry.get(
                "stock_day_factor_timing_seconds", {}
            ),
            "stock_day_phase_timing_seconds": telemetry.get(
                "stock_day_phase_timing_seconds", {}
            ),
            "scheduler_phase_timing_seconds": telemetry.get(
                "scheduler_phase_timing_seconds", {}
            ),
            "resource_configuration": telemetry.get(
                "resource_configuration", {}
            ),
            "max_compute_tasks_in_flight_observed": telemetry.get(
                "max_compute_tasks_in_flight_observed"
            ),
            "max_busy_workers_observed": telemetry.get(
                "max_busy_workers_observed"
            ),
        },
        "logs": _collect_logs(resolved),
    }


def _optimized_invariants(
    evidence: Mapping[str, object],
) -> dict[str, bool]:
    rows = evidence["response_telemetry"]
    assert isinstance(rows, Mapping)
    checks = {
        "mode_is_optimized": True,
        "response_dataframe_build_count_zero": True,
        "response_dataframe_copy_count_zero": True,
        "response_candidate_dict_count_zero": True,
        "response_candidate_list_count_zero": True,
        "market_impacts_dataframe_released": True,
        "block_index_within_budget": True,
        "response_counts_nonnegative": True,
    }
    for value in rows.values():
        if not isinstance(value, Mapping):
            return {name: False for name in checks}
        checks["mode_is_optimized"] &= (
            value.get("response_execution_mode") == "optimized"
        )
        for name in (
            "response_dataframe_build_count",
            "response_dataframe_copy_count",
            "response_candidate_dict_count",
            "response_candidate_list_count",
        ):
            checks[f"{name}_zero"] &= int(value.get(name, -1)) == 0
        checks["market_impacts_dataframe_released"] &= (
            int(
                value.get(
                    "market_impacts_dataframe_retained_bytes", -1
                )
            )
            == 0
        )
        evaluator = value.get("response_evaluator", {})
        if not isinstance(evaluator, Mapping):
            checks["block_index_within_budget"] = False
            checks["response_counts_nonnegative"] = False
            continue
        actual = int(
            evaluator.get("response_block_index_actual_bytes", 0)
        )
        budget = int(
            evaluator.get("response_block_index_budget_bytes", -1)
        )
        checks["block_index_within_budget"] &= (
            budget >= 0 and actual <= budget
        )
        checks["response_counts_nonnegative"] &= all(
            float(item) >= 0
            for name, item in evaluator.items()
            if (
                isinstance(item, (int, float))
                and not isinstance(item, bool)
                and (
                    name.endswith("_count")
                    or name.endswith("_rows")
                    or name.endswith("_scanned")
                    or name.endswith("_pruned")
                    or name.endswith("_skipped")
                    or name.endswith("_queries_avoided")
                    or name.endswith("_fallbacks")
                )
            )
        )
    return checks


def _common_invariants(
    evidence: Mapping[str, object],
) -> dict[str, bool]:
    runtime = evidence.get("runtime_bundle_identity")
    execution = evidence.get("execution_contract")
    guard = evidence.get("guard")
    runtime = runtime if isinstance(runtime, Mapping) else {}
    execution = execution if isinstance(execution, Mapping) else {}
    guard = guard if isinstance(guard, Mapping) else {}
    resource = guard.get("resource_usage")
    resource = resource if isinstance(resource, Mapping) else {}
    required_resource_fields = (
        "wall_seconds",
        "cpu_usage_seconds",
        "cpu_user_seconds",
        "cpu_system_seconds",
        "average_effective_cores",
        "memory_peak_bytes",
        "memory_current_end_bytes",
    )
    optional_resource_fields = (
        "cpu_throttled_seconds",
        "io_read_bytes",
        "io_write_bytes",
        "io_read_operations",
        "io_write_operations",
    )
    computed = execution.get("computed_specification_count")
    skipped = execution.get("skipped_specification_count")
    return {
        "runtime_complete": runtime.get("status") == "complete",
        "runtime_pending_parameters_zero": (
            runtime.get("pending_parameter_set_count") == 0
        ),
        "pending_calibration_zero": (
            execution.get("pending_calibration_specification_count") == 0
        ),
        "computed_specifications_positive": (
            isinstance(computed, int)
            and not isinstance(computed, bool)
            and computed > 0
        ),
        "not_all_skipped": (
            isinstance(computed, int)
            and not isinstance(computed, bool)
            and computed > 0
            and isinstance(skipped, int)
            and not isinstance(skipped, bool)
            and skipped >= 0
        ),
        "evaluation_engine_phase_score": (
            execution.get("phase") == "evaluation"
            and execution.get("engine_phase") == "score"
        ),
        "evaluation_day_bucket_absent": (
            execution.get("evaluation_day_bucket_exists") is False
        ),
        "guard_normal": (
            guard.get("exit_code") == 0
            and guard.get("killed_by_guard") is False
            and guard.get("termination_reason") is None
            and guard.get("guard_error") is None
            and guard.get("watchdog_triggered") is False
        ),
        "guard_resource_usage_complete": all(
            name in resource and resource[name] is not None
            for name in required_resource_fields
        )
        and all(name in resource for name in optional_resource_fields),
    }


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _runtime_bundle_identity(root: Path) -> dict[str, object]:
    path = root / "RUNTIME_BUNDLE.json"
    payload = _json_object(path)
    return {
        "schema_version": payload.get("schema_version"),
        "status": payload.get("status"),
        "manifest_sha256": _file_sha256(path),
        "source_run_id": payload.get("source_run_id"),
        "source_revision": payload.get("source_revision"),
        "target_revision": payload.get("target_revision"),
        "factor_window_id": payload.get("factor_window_id"),
        "factor_window_token": payload.get("factor_window_token"),
        "factor_window_spec_hash": payload.get(
            "factor_window_spec_hash"
        ),
        "pending_parameter_set_count": payload.get(
            "pending_parameter_set_count"
        ),
        "params_frozen": payload.get("params_frozen"),
        "parameter_manifest": payload.get("parameter_manifest"),
        "baseline_manifest": payload.get("baseline_manifest"),
    }


def _guard_evidence(root: Path) -> dict[str, object]:
    pointer = root.parent / "guards" / "panel.manifest_path"
    manifest_path = Path(pointer.read_text(encoding="utf-8").strip())
    payload = _json_object(manifest_path)
    watchdog = payload.get("watchdog")
    watchdog = watchdog if isinstance(watchdog, Mapping) else {}
    return {
        "pointer": str(pointer),
        "manifest": str(manifest_path),
        "manifest_sha256": _file_sha256(manifest_path),
        "exit_code": payload.get("exit_code"),
        "killed_by_guard": payload.get("killed_by_guard"),
        "termination_reason": payload.get("termination_reason"),
        "guard_error": payload.get("guard_error"),
        "watchdog_enabled": watchdog.get("enabled"),
        "watchdog_triggered": watchdog.get("triggered"),
        "resource_usage": payload.get("resource_usage"),
    }


def _interval_projection_comparison(
    selection: Mapping[str, object],
    *,
    legacy: Mapping[str, object],
    optimized: Mapping[str, object],
) -> dict[str, object]:
    raw_selected = selection.get("selected", ())
    if not isinstance(raw_selected, list):
        raise ValueError("selection manifest selected must be a list")
    selected = {
        str(row["code"]): row
        for row in raw_selected
        if isinstance(row, Mapping) and "code" in row
    }
    codes = selection.get("selected_codes")
    if not isinstance(codes, list) or sorted(map(str, codes)) != sorted(
        selected
    ):
        raise ValueError("selection manifest code identity mismatch")
    mismatches: list[str] = []
    comparisons: dict[str, object] = {}
    for mode, evidence in (
        ("legacy", legacy),
        ("optimized", optimized),
    ):
        input_identity = evidence["input_identity"]
        shared_identity = evidence["shared_artifact_identity"]
        if not isinstance(input_identity, Mapping) or not isinstance(
            shared_identity, Mapping
        ):
            raise ValueError("canary exactness identity must be a mapping")
        mode_rows: dict[str, object] = {}
        for code in sorted(selected):
            projected = selected[code]
            direct_input = input_identity.get(code)
            direct_shared = shared_identity.get(code)
            if not isinstance(direct_input, Mapping):
                mismatches.append(f"{mode}:{code}:missing_input")
                continue
            input_tables_exact = (
                direct_input.get("input_tables")
                == projected.get("projected_input_tables")
            )
            events_exact = (
                direct_input.get("factor_events")
                == projected.get("projected_factor_events")
            )
            shared_exact = (
                direct_shared
                == projected.get("projected_shared_artifacts")
            )
            mode_rows[code] = {
                "input_tables_exact": input_tables_exact,
                "factor_events_exact": events_exact,
                "shared_artifacts_exact": shared_exact,
                "old_read_total_rows": projected.get(
                    "old_read_total_rows"
                ),
                "new_retained_total_rows": projected.get(
                    "new_retained_total_rows"
                ),
                "new_discarded_total_rows": projected.get(
                    "new_discarded_total_rows"
                ),
                "projected_factor_event_rows": projected.get(
                    "projected_factor_event_rows"
                ),
            }
            for name, exact in (
                ("input_tables", input_tables_exact),
                ("factor_events", events_exact),
                ("shared_artifacts", shared_exact),
            ):
                if not exact:
                    mismatches.append(f"{mode}:{code}:{name}")
        comparisons[mode] = mode_rows
    return {
        "status": "exact" if not mismatches else "failed",
        "selection_schema_version": selection.get("schema_version"),
        "selection_status": selection.get("status"),
        "selected_codes": list(map(str, codes)),
        "comparisons": comparisons,
        "mismatches": mismatches,
    }


def _legacy_invariants(
    evidence: Mapping[str, object],
) -> dict[str, bool]:
    rows = evidence["response_telemetry"]
    assert isinstance(rows, Mapping)
    return {
        "mode_is_legacy": all(
            isinstance(value, Mapping)
            and value.get("response_execution_mode") == "legacy"
            for value in rows.values()
        )
    }


def _collect_logs(root: Path) -> dict[str, object]:
    progress_paths = sorted(root.rglob("*.progress.jsonl"))
    failure_paths = sorted(root.rglob("*.failures.jsonl"))
    progress_rows = [
        row
        for path in progress_paths
        for row in _jsonl_objects(path)
    ]
    failure_rows = [
        row
        for path in failure_paths
        for row in _jsonl_objects(path)
    ]
    event_counts: dict[str, int] = {}
    worker_pids: set[int] = set()
    codes: set[str] = set()
    for row in progress_rows:
        event = str(row.get("event_type", ""))
        event_counts[event] = event_counts.get(event, 0) + 1
        pid = row.get("pid")
        if isinstance(pid, int):
            worker_pids.add(pid)
        code = str(row.get("code", ""))
        if code:
            codes.add(code)
    return {
        "progress_paths": [
            path.relative_to(root).as_posix()
            for path in progress_paths
        ],
        "failure_paths": [
            path.relative_to(root).as_posix()
            for path in failure_paths
        ],
        "progress_row_count": len(progress_rows),
        "failure_row_count": len(failure_rows),
        "progress_event_counts": dict(sorted(event_counts.items())),
        "worker_pids": sorted(worker_pids),
        "codes": sorted(codes),
    }


def _log_invariants(logs: object) -> dict[str, bool]:
    if not isinstance(logs, Mapping):
        return {"progress_present": False, "no_failures": False}
    counts = logs.get("progress_event_counts", {})
    if not isinstance(counts, Mapping):
        counts = {}
    return {
        "progress_present": int(logs.get("progress_row_count", 0)) > 0,
        "worker_started": int(counts.get("consumer_start", 0)) > 0,
        "worker_completed": int(counts.get("consumer_complete", 0)) > 0,
        "response_progress": int(counts.get("response_progress", 0)) > 0,
        "worker_pid_present": bool(logs.get("worker_pids")),
        "no_failures": int(logs.get("failure_row_count", -1)) == 0,
    }


def _stock_mapping(value: object, *, name: str) -> dict[str, dict[str, object]]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    result: dict[str, dict[str, object]] = {}
    for row in value:
        if not isinstance(row, Mapping):
            raise ValueError(f"{name} contains a non-object row")
        code = str(row.get("code", ""))
        if not code or code in result:
            raise ValueError(f"{name} contains invalid code identity")
        result[code] = dict(row)
    return result


def _null_mask_identity(frame: pd.DataFrame) -> str:
    return identities_sha256(
        frame_exactness_identity(frame.isna())
    )


def _canonical(value: object) -> object:
    if isinstance(value, Mapping):
        return {
            str(key): _canonical(item)
            for key, item in sorted(value.items())
        }
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    return value


def _json_object(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return value


def _jsonl_objects(path: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"JSONL row must be an object: {path}")
        rows.append(value)
    return rows


def _atomic_write_json(value: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(
            value,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy-root", type=Path, required=True)
    parser.add_argument("--optimized-root", type=Path, required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--window-token", default="win_0930_0933")
    parser.add_argument("--json-output", type=Path, required=True)
    parser.add_argument("--selection-manifest", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = compare_response_canaries(
        args.legacy_root,
        args.optimized_root,
        date=args.date,
        window_token=args.window_token,
        selection_manifest=args.selection_manifest,
    )
    _atomic_write_json(report, args.json_output)
    print(
        json.dumps(
            {
                "status": report["status"],
                "correctness_difference_count": report[
                    "correctness_difference_count"
                ],
                "failed_invariants": report["failed_invariants"],
                "json_output": str(args.json_output.resolve()),
            },
            ensure_ascii=True,
            sort_keys=True,
        )
    )
    return int(report["status"] != "exact")


if __name__ == "__main__":
    raise SystemExit(main())
