from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[3]
RUNNER = REPO_ROOT / "scripts" / "run_formal_response_single_day_acceptance.sh"
VALIDATOR = (
    REPO_ROOT / "scripts" / "validate_formal_response_single_day_acceptance.py"
)
DATE = "2026-04-01"
WINDOW = "win_0930_0933"
CODE = "001257"


def _load_validator():
    spec = importlib.util.spec_from_file_location(
        "validate_formal_response_single_day_acceptance",
        VALIDATOR,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {VALIDATOR}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def test_launcher_is_one_optimized_formal_storage_run() -> None:
    text = RUNNER.read_text(encoding="utf-8")

    for variable in (
        "SIRUI_SINGLE_DAY_STUDY_ROOT",
        "SIRUI_SINGLE_DAY_SCRATCH_ROOT",
        "SIRUI_RUNTIME_BUNDLE_ROOT",
        "SIRUI_EXPECTED_REVISION",
    ):
        assert variable in text
    assert 'DATE="2026-04-01"' in text
    assert 'RESPONSE_MODE="optimized"' in text
    assert '[[ "$STUDY_ROOT" == /home/wenjie/hdd-store/* ]]' in text
    assert '[[ "$SCRATCH_ROOT" == /tmp/* ]]' in text
    assert 'test "$OUTPUT_FILESYSTEM" = "fuse.s3fs"' in text
    assert 'test "$RUNTIME_FILESYSTEM" = "fuse.s3fs"' in text
    assert "findmnt -n -o FSTYPE -T" in text
    assert "stat -f -c %T" not in text
    assert "--memory-max 100G" in text
    assert "--workers 2" in text
    assert "--compute-workers 16" in text
    assert "--compute-queue-depth 18" in text
    assert "--parser-threads 4" in text
    assert "--materialized-day-limit 1" in text
    assert "--worker-internal-threads 1" in text
    assert "--phase evaluation" in text
    assert "--response-execution-mode \"$RESPONSE_MODE\"" in text
    assert "--no-build-labels" in text
    assert "--frozen-parameters-root \"$RUNTIME_ROOT\"" in text
    assert "--codes" not in text
    assert "legacy" not in text
    assert "shadow" not in text
    assert "capture-exactness-evidence" not in text
    assert "import_intraday_calibration_handoff" not in text
    assert "single_day_benchmark.py" not in text
    assert "build_labels" not in text
    assert "build_factor" not in text
    assert "notebook" not in text
    assert 'ln -s "$REFERENCE_ROOT" "$ROOT/anchors/raw/reference"' in text
    assert ".source_reference.artifacts" in text


def _resource_usage() -> dict[str, object]:
    return {
        "wall_seconds": 12.0,
        "cpu_usage_seconds": 24.0,
        "cpu_user_seconds": 20.0,
        "cpu_system_seconds": 4.0,
        "cpu_throttled_seconds": None,
        "average_effective_cores": 2.0,
        "io_read_bytes": None,
        "io_write_bytes": None,
        "io_read_operations": None,
        "io_write_operations": None,
        "memory_peak_bytes": 4096,
        "memory_current_end_bytes": 128,
    }


def _write_runtime(root: Path, validator) -> None:
    parameter = (
        root
        / "calibration"
        / "open3m_v1"
        / "parameters"
        / "params_frozen.yaml"
    )
    parameter_manifest = parameter.parent / "PARAMETER_MANIFEST.json"
    baseline_manifest = (
        root
        / "hist_baselines"
        / "hist_baseline_v1"
        / WINDOW
        / "frozen"
        / "MANIFEST.json"
    )
    parameter.parent.mkdir(parents=True)
    parameter.write_text("parameter_sets: {}\n", encoding="utf-8")
    _write_json(parameter_manifest, {"status": "complete"})
    _write_json(baseline_manifest, {"status": "complete"})
    _write_json(
        root / "RUNTIME_BUNDLE.json",
        {
            "schema_version": "formal_response_runtime_bundle_v1",
            "status": "complete",
            "target_revision": "a" * 40,
            "factor_window_id": "open3m_v1",
            "factor_window_token": WINDOW,
            "factor_window_spec_hash": "f" * 64,
            "pending_parameter_set_count": 0,
            "pending_calibration_specification_count": 0,
            "contains_raw_l2_rows": False,
            "copied_source_day_bucket_files": 0,
            "contains_derived_day_buckets": False,
            "contains_placebo": False,
            "params_frozen": {
                "relative_path": parameter.relative_to(root).as_posix(),
                "sha256": validator.file_sha256(parameter),
            },
            "parameter_manifest": {
                "relative_path": parameter_manifest.relative_to(root).as_posix(),
                "sha256": validator.file_sha256(parameter_manifest),
            },
            "baseline_manifest": {
                "relative_path": baseline_manifest.relative_to(root).as_posix(),
                "sha256": validator.file_sha256(baseline_manifest),
            },
        },
    )


def _specification_ids() -> list[str]:
    targets = [
        "f38_test",
        "f41_test",
        "f42_test",
        "f43_test",
        "f44_test",
        "f45_test",
        "f46_test",
        "f47_test",
        "f51_test",
    ]
    return targets + [f"f{100 + index}_test" for index in range(49)]


def _response_row() -> dict[str, object]:
    return {
        "code": CODE,
        "response_execution_mode": "optimized",
        "response_dataframe_build_count": 0,
        "response_dataframe_copy_count": 0,
        "response_candidate_dict_count": 0,
        "response_candidate_list_count": 0,
        "market_impacts_dataframe_retained_bytes": 0,
        "response_stock_context_retained_bytes": 1024,
        "market_impact_index_retained_bytes": 2048,
        "response_evaluator": {
            "response_edges_zero_action_skipped": 1,
            "response_edge_output_upper_bound_pruned": 2,
            "response_block_nodes_pushed": 3,
            "response_block_nodes_pruned": 1,
            "response_block_leaf_scans": 2,
            "response_block_impacts_scanned": 4,
            "response_block_fused_fallbacks": 0,
            "response_block_fallback_reasons": {},
            "response_block_index_budget_bytes": 4096,
            "response_block_index_actual_bytes": 2048,
            "response_fused_scan_seconds": 1.0,
            "response_block_query_seconds": 0.5,
            "response_block_fused_fallback_seconds": 0.0,
        },
    }


def _write_output(root: Path, validator) -> None:
    specs = _specification_ids()
    formal_columns = [
        f"{spec}__record_{record}"
        for spec in specs
        for record in range(3)
    ]
    panel_path = validator.formal_panel_shard_path(
        root,
        DATE,
        window_token=WINDOW,
    )
    panel_path.parent.mkdir(parents=True, exist_ok=True)
    panel = {
        "date": [DATE],
        "code": [CODE],
        "engine_schema_version": ["engine-v1"],
        "registry_hash": ["registry-hash"],
        "scorer_registry_hash": ["scorer-hash"],
    }
    panel.update({column: [1.0] for column in formal_columns})
    pd.DataFrame(panel).to_parquet(panel_path, index=False)
    telemetry = {
        "schema_version": "formal-panel-runner-v1",
        "status": "success",
        "date": DATE,
        "phase": "evaluation",
        "engine_phase": "score",
        "response_execution_mode": "optimized",
        "event_replay_mode": "fused",
        "pair_scoring_mode": "stream",
        "train_artifact_mode": "sufficient",
        "registry_hash": "registry-hash",
        "scorer_registry_hash": "scorer-hash",
        "formal_columns": formal_columns,
        "expected_codes": [CODE],
        "available_codes": [CODE],
        "no_evidence_codes": [],
        "output_rows": 1,
        "factor_status_counts": {
            spec: {"computed": 1} for spec in specs
        },
        "pending_calibration_specification_count": 0,
        "computed_specification_count": len(specs),
        "skipped_specification_count": 0,
        "l2_queries_per_table": {
            table: 1 for table in ("order", "trade", "cancel")
        },
        "l2_query_count": 3,
        "l2_data_time_intervals": {
            table: [
                {
                    "start_inclusive": None,
                    "end_exclusive": f"{DATE} 09:33:00",
                }
            ]
            for table in ("order", "trade", "cancel")
        },
        "l2_data_time_interval_fingerprints": {
            table: table * 8 for table in ("order", "trade", "cancel")
        },
        "l2_query_read_rows": {
            table: 10 for table in ("order", "trade", "cancel")
        },
        "l2_query_retained_rows": {
            table: 8 for table in ("order", "trade", "cancel")
        },
        "l2_query_discarded_rows": {
            table: 2 for table in ("order", "trade", "cancel")
        },
        "stock_response_telemetry": [_response_row()],
        "stock_day_exactness_evidence": [],
        "resource_configuration": {
            "extract_workers": 2,
            "compute_workers": 16,
            "compute_queue_depth": 18,
            "parser_threads_per_stream": 4,
            "materialized_day_limit": 1,
            "worker_internal_threads": 1,
        },
        "stock_day_factor_timing_seconds": {
            "count": 1,
            "p50": 5.0,
            "p90": 5.0,
            "p95": 5.0,
            "max": 5.0,
        },
        "stock_day_phase_timing_seconds": {
            "response": {
                "count": 1,
                "p50": 1.0,
                "p90": 1.0,
                "p95": 1.0,
                "max": 1.0,
                "top_slow_stocks": [{"code": CODE, "seconds": 1.0}],
            }
        },
        "scheduler_phase_timing_seconds": {},
        "top_slow_stocks": [{"code": CODE, "worker_total": 5.0}],
        "timing_seconds": {"daily_extraction": 1.0, "daily_compute": 5.0},
        "pair_reduction_telemetry": {"scalars": {}},
        "max_compute_tasks_in_flight_observed": 1,
        "max_busy_workers_observed": 1,
        "derived_scratch_orphan_files": 0,
    }
    _write_json(
        validator.formal_panel_telemetry_path(
            root,
            DATE,
            window_token=WINDOW,
        ),
        telemetry,
    )
    logs = root / "formal_multiwindow"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "panel.progress.jsonl").write_text(
        "\n".join(
            json.dumps(
                {"event_type": event, "code": CODE, "pid": 123}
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
    (logs / "panel.failures.jsonl").write_text("", encoding="utf-8")


def test_validator_emits_compact_complete_summary(tmp_path, monkeypatch) -> None:
    validator = _load_validator()
    output = tmp_path / "study" / "algobench"
    runtime = tmp_path / "runtime"
    _write_runtime(runtime, validator)
    _write_output(output, validator)
    runtime_manifest = json.loads(
        (runtime / "RUNTIME_BUNDLE.json").read_text(encoding="utf-8")
    )
    preflight = {
        "status": "complete",
        "revision": "a" * 40,
        "date": DATE,
        "response_execution_mode": "optimized",
        "explicit_code_whitelist": False,
        "output_root": str(output),
        "output_filesystem": "fuse.s3fs",
        "scratch_filesystem": "tmpfs",
        "runtime_bundle_root": str(runtime),
        "runtime_filesystem": "fuse.s3fs",
        "runtime_manifest_sha256": validator.file_sha256(
            runtime / "RUNTIME_BUNDLE.json"
        ),
        "params_frozen_sha256": runtime_manifest["params_frozen"]["sha256"],
        "baseline_manifest_sha256": runtime_manifest["baseline_manifest"][
            "sha256"
        ],
        "evaluation_config_hash": "evaluation-hash",
        "registry_hash": "registry-hash",
        "scorer_registry_hash": "scorer-hash",
        "resources": {
            "memory_max": "100G",
            "extract_workers": 2,
            "compute_workers": 16,
            "compute_queue_depth": 18,
            "parser_threads_per_stream": 4,
            "materialized_day_limit": 1,
            "worker_internal_threads": 1,
        },
    }
    _write_json(output.parent / "PREFLIGHT.json", preflight)
    complete = (
        output
        / "formal_multiwindow"
        / "formal_multiwindow_runner_v1"
        / f"complete_{DATE}_{DATE}.json"
    )
    _write_json(
        complete,
        {
            "status": "success",
            "evaluation_config_hash": "evaluation-hash",
            "evaluation_ids": ["intraday_open3m_vwap0944_0945_v1"],
            "dates": [DATE],
        },
    )
    guard = output.parent / "guards" / "panel.json"
    _write_json(
        guard,
        {
            "git_revision": "a" * 40,
            "exit_code": 0,
            "killed_by_guard": False,
            "termination_reason": None,
            "guard_error": None,
            "memory_max": "100G",
            "scope": {"events_delta": {"max": 0, "oom": 0, "oom_kill": 0}},
            "parent_slice": {"events_delta": {"oom_kill": 0}},
            "watchdog": {"enabled": True, "triggered": False},
            "resource_usage": _resource_usage(),
        },
    )
    pointer = output.parent / "guards" / "panel.manifest_path"
    pointer.write_text(str(guard), encoding="utf-8")
    monkeypatch.setattr(validator, "git_revision", lambda: "a" * 40)
    monkeypatch.setattr(
        validator,
        "_filesystem_type",
        lambda path: "tmpfs" if str(path).endswith("scratch") else "fuse.s3fs",
    )

    summary = validator.validate_acceptance(
        output_root=output,
        runtime_bundle=runtime,
        guard_pointer=pointer,
        date=DATE,
    )

    assert summary["status"] == "complete"
    assert summary["date"] == DATE
    assert summary["universe"]["expected_code_count"] == 1
    assert summary["schema"]["active_specification_count"] == 58
    assert summary["schema"]["formal_column_count"] == 174
    assert summary["guard"]["resource_usage"]["wall_seconds"] == 12.0
    assert summary["response"]["mode"] == "optimized"
    assert summary["cleanup"]["evaluation_training_artifacts_present"] is False
    assert "stock_response_telemetry" not in summary
