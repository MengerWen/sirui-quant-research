from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "compare_formal_response_canaries.py"
DATE = "2026-04-01"
WINDOW = "win_0930_0933"
CODE = "002528"


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "compare_formal_response_canaries",
        SCRIPT,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


comparison = _load_module()


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _resource_usage() -> dict[str, object]:
    return {
        "wall_seconds": 5.0,
        "cpu_usage_seconds": 10.0,
        "cpu_user_seconds": 8.0,
        "cpu_system_seconds": 2.0,
        "cpu_throttled_seconds": None,
        "average_effective_cores": 2.0,
        "io_read_bytes": None,
        "io_write_bytes": None,
        "io_read_operations": None,
        "io_write_operations": None,
        "memory_peak_bytes": 1024,
        "memory_current_end_bytes": 128,
    }


def _runtime_manifest() -> dict[str, object]:
    return {
        "schema_version": "formal_response_runtime_bundle_v1",
        "status": "complete",
        "source_run_id": "source",
        "source_revision": "c" * 40,
        "target_revision": "a" * 40,
        "factor_window_id": "open3m_v1",
        "factor_window_token": WINDOW,
        "factor_window_spec_hash": "f" * 64,
        "pending_parameter_set_count": 0,
        "params_frozen": {
            "relative_path": "calibration/open3m_v1/parameters/params_frozen.yaml",
            "sha256": "1" * 64,
        },
        "parameter_manifest": {
            "relative_path": (
                "calibration/open3m_v1/parameters/PARAMETER_MANIFEST.json"
            ),
            "sha256": "2" * 64,
        },
        "baseline_manifest": {
            "relative_path": (
                "hist_baselines/hist_baseline_v1/"
                f"{WINDOW}/frozen/MANIFEST.json"
            ),
            "sha256": "3" * 64,
        },
    }


def _telemetry(mode: str) -> dict[str, object]:
    response = {
        "code": CODE,
        "response_execution_mode": mode,
        "response_dataframe_build_count": 0,
        "response_dataframe_copy_count": 0,
        "response_candidate_dict_count": 0,
        "response_candidate_list_count": 0,
        "market_impacts_dataframe_retained_bytes": 0,
        "response_evaluator": {
            "response_block_index_actual_bytes": 1,
            "response_block_index_budget_bytes": 2,
            "zero_action_count": 0,
            "leaf_impacts_scanned": 1,
        },
    }
    exactness = {
        "code": CODE,
        "input_tables": {"order": {"rows": 1}},
        "input_tables_sha256": "4" * 64,
        "factor_events": {"rows": 1},
        "shared_artifacts": {"sha256": "5" * 64},
        "factor_telemetry_sha256": "6" * 64,
        "response_winners": {"rows": 1},
        "response_winners_sha256": "7" * 64,
    }
    return {
        "phase": "evaluation",
        "engine_phase": "score",
        "formal_columns": ["f38_value"],
        "formal_columns_hash": "8" * 64,
        "factor_status_counts": {"f38_test": {"computed": 1}},
        "stock_day_exactness_evidence": [exactness],
        "stock_response_telemetry": [response],
        "l2_data_time_upper_bound": "2026-04-01 09:33:00",
        "l2_data_time_intervals": {
            table: [
                {
                    "start_inclusive": None,
                    "end_exclusive": "2026-04-01 09:33:00",
                }
            ]
            for table in ("order", "trade", "cancel")
        },
        "l2_data_time_interval_fingerprints": {
            table: "9" * 64 for table in ("order", "trade", "cancel")
        },
        "l2_queries_per_table": {
            table: 1 for table in ("order", "trade", "cancel")
        },
        "l2_query_count": 3,
        "table_rows": {
            table: {"read_rows": 1, "retained_rows": 1, "discarded_rows": 0}
            for table in ("order", "trade", "cancel")
        },
        "pending_calibration_specification_count": 0,
        "computed_specification_count": 1,
        "skipped_specification_count": 0,
        "timing_seconds": {"daily_compute": 1.0},
        "stock_day_factor_timing_seconds": {"p50": 1.0},
        "stock_day_phase_timing_seconds": {},
        "scheduler_phase_timing_seconds": {},
        "resource_configuration": {
            "extract_workers": 2,
            "compute_workers": 16,
        },
        "max_compute_tasks_in_flight_observed": 1,
        "max_busy_workers_observed": 1,
    }


def _write_canary(root: Path, *, mode: str) -> None:
    panel_path = comparison.formal_panel_shard_path(
        root,
        DATE,
        window_token=WINDOW,
    )
    panel_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "date": [DATE],
            "code": [CODE],
            "engine_schema_version": ["engine-v1"],
            "registry_hash": ["registry"],
            "scorer_registry_hash": ["scorer"],
            "f38_value": [1.25],
            "diag__value": [2.5],
        }
    ).to_parquet(panel_path, index=False)
    _write_json(
        comparison.formal_panel_telemetry_path(
            root,
            DATE,
            window_token=WINDOW,
        ),
        _telemetry(mode),
    )
    _write_json(root / "RUNTIME_BUNDLE.json", _runtime_manifest())

    log_root = root / "formal_multiwindow"
    log_root.mkdir(parents=True, exist_ok=True)
    (log_root / "panel.progress.jsonl").write_text(
        "\n".join(
            json.dumps(
                {
                    "event_type": event,
                    "pid": 123,
                    "code": CODE,
                }
            )
            for event in (
                "consumer_start",
                "response_progress",
                "consumer_complete",
            )
        )
        + "\n",
        encoding="utf-8",
    )
    (log_root / "panel.failures.jsonl").write_text("", encoding="utf-8")

    guard_manifest = root.parent / "guards" / "panel.json"
    _write_json(
        guard_manifest,
        {
            "exit_code": 0,
            "killed_by_guard": False,
            "termination_reason": None,
            "guard_error": None,
            "watchdog": {"enabled": True, "triggered": False},
            "resource_usage": _resource_usage(),
        },
    )
    pointer = root.parent / "guards" / "panel.manifest_path"
    pointer.write_text(str(guard_manifest), encoding="utf-8")


def test_comparator_requires_shared_runtime_real_compute_and_guard_usage(
    tmp_path,
) -> None:
    legacy = tmp_path / "legacy" / "algobench"
    optimized = tmp_path / "optimized" / "algobench"
    _write_canary(legacy, mode="legacy")
    _write_canary(optimized, mode="optimized")

    report = comparison.compare_response_canaries(
        legacy,
        optimized,
        date=DATE,
    )

    assert report["status"] == "exact"
    assert report["correctness_difference_count"] == 0
    assert report["failed_invariants"] == []
    assert all(
        all(values.values())
        for values in report["common_invariants"].values()
    )


def test_comparator_fails_closed_on_runtime_phase_bucket_or_resource_drift(
    tmp_path,
) -> None:
    legacy = tmp_path / "legacy" / "algobench"
    optimized = tmp_path / "optimized" / "algobench"
    _write_canary(legacy, mode="legacy")
    _write_canary(optimized, mode="optimized")

    runtime = _runtime_manifest()
    runtime["params_frozen"]["sha256"] = "0" * 64
    _write_json(optimized / "RUNTIME_BUNDLE.json", runtime)
    telemetry_path = comparison.formal_panel_telemetry_path(
        optimized,
        DATE,
        window_token=WINDOW,
    )
    telemetry = _telemetry("optimized")
    telemetry.update(
        {
            "engine_phase": "train",
            "pending_calibration_specification_count": 1,
            "computed_specification_count": 0,
            "skipped_specification_count": 1,
        }
    )
    _write_json(telemetry_path, telemetry)
    (
        optimized
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / WINDOW
        / f"date={DATE}"
    ).mkdir(parents=True)
    guard_path = optimized.parent / "guards" / "panel.json"
    guard = json.loads(guard_path.read_text(encoding="utf-8"))
    guard["resource_usage"]["cpu_usage_seconds"] = None
    _write_json(guard_path, guard)

    report = comparison.compare_response_canaries(
        legacy,
        optimized,
        date=DATE,
    )

    assert report["status"] == "failed"
    assert "runtime_bundle_identity" in report["mismatches"]
    failures = set(report["failed_invariants"])
    assert "optimized:common:pending_calibration_zero" in failures
    assert "optimized:common:computed_specifications_positive" in failures
    assert "optimized:common:evaluation_engine_phase_score" in failures
    assert "optimized:common:evaluation_day_bucket_absent" in failures
    assert "optimized:common:guard_resource_usage_complete" in failures
