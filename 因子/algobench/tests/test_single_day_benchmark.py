from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "single_day_benchmark.py"
RUNNER = REPO_ROOT / "scripts" / "run_single_day_benchmark.sh"
BASELINE_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "formal_perf_baseline_20200102.json"
)
GENERATION_BASELINE_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "formal_perf_generation_full_20200102.json"
)


def test_formal_performance_baseline_fixture_contract() -> None:
    baseline = json.loads(BASELINE_FIXTURE.read_text(encoding="utf-8"))

    assert baseline["schema_version"] == "formal_perf_baseline_v1"
    assert baseline["revision"] == (
        "72ff7d27d0878f8259937241e430bf202e717084"
    )
    assert baseline["date"] == "2020-01-02"
    assert baseline["universe_hash"]
    assert baseline["config_hash"]
    assert {
        "wall_seconds",
        "peak_memory_gib",
        "average_cores",
        "output_gib",
        "accepted_pair_rows",
    } <= baseline.keys()
    assert set(baseline["phase_worker_seconds"]) == {
        "pair_parquet_write",
        "pair_finalize_write",
        "placebo_write",
        "worker_total",
    }


def test_compare_to_baseline_reports_named_deltas_ratios_and_gates() -> None:
    module = _load_module()
    baseline = json.loads(BASELINE_FIXTURE.read_text(encoding="utf-8"))
    current = {
        **baseline,
        "revision": "f" * 40,
        "wall_seconds": 1100.0,
        "peak_memory_gib": 23.0,
        "average_cores": 0.0,
        "output_gib": 4.0,
        "accepted_pair_rows": 660181415,
        "phase_worker_seconds": {
            "worker_total": 9000.0,
            "placebo_write": 2500.0,
            "pair_finalize_write": 500.0,
            "pair_parquet_write": 3000.0,
        },
    }
    baseline_snapshot = json.loads(json.dumps(baseline))
    current_snapshot = json.loads(json.dumps(current))

    comparison = module.compare_to_baseline(current, baseline)

    assert comparison["baseline_revision"] == baseline["revision"]
    assert comparison["current_revision"] == current["revision"]
    wall = comparison["metrics"]["wall_seconds"]
    assert wall == {
        "baseline": 1559.0,
        "current": 1100.0,
        "delta": -459.0,
        "ratio": pytest.approx(1100.0 / 1559.0),
    }
    assert comparison["phase_worker_seconds"]["placebo_write"] == {
        "baseline": 5306.629,
        "current": 2500.0,
        "delta": pytest.approx(-2806.629),
        "ratio": pytest.approx(2500.0 / 5306.629),
    }
    assert comparison["gates"] == {
        "write_worker_seconds_reduction_at_least_40_percent": True,
        "wall_seconds_at_most_1200_or_reduction_at_least_25_percent": True,
        "output_gib_not_above_baseline": True,
        "peak_memory_gib_at_most_24": True,
    }
    assert "validations" not in comparison
    assert baseline == baseline_snapshot
    assert current == current_snapshot


def test_compare_to_baseline_explains_zero_denominator() -> None:
    module = _load_module()
    baseline = json.loads(BASELINE_FIXTURE.read_text(encoding="utf-8"))
    baseline["average_cores"] = 0.0
    current = {**baseline, "revision": "e" * 40, "average_cores": 1.0}

    comparison = module.compare_to_baseline(current, baseline)

    assert comparison["metrics"]["average_cores"] == {
        "baseline": 0.0,
        "current": 1.0,
        "delta": 1.0,
        "ratio": None,
        "ratio_unavailable_reason": "baseline_is_zero",
    }


def test_formal_generation_performance_baseline_fixture_contract() -> None:
    baseline = json.loads(
        GENERATION_BASELINE_FIXTURE.read_text(encoding="utf-8")
    )

    assert baseline["schema_version"] == "formal_perf_generation_baseline_v1"
    assert baseline["revision"] == (
        "7878bea1a7beedad57cea15b4b88ab8dedb4266f"
    )
    assert baseline["date"] == "2020-01-02"
    assert baseline["stock_days"] == 2_196
    assert {
        "wall_seconds",
        "peak_memory_gib",
        "output_gib",
        "output_files",
        "accepted_pair_rows",
        "phase_worker_seconds",
        "derived",
    } <= baseline.keys()
    assert set(baseline["phase_worker_seconds"]) == {
        "pair_writer_open",
        "pair_batch_write",
        "pair_writer_close",
        "pair_internal_finalize",
        "pair_external_finalize",
        "placebo_anchor_encode",
        "placebo_anchor_write",
        "placebo_order_encode",
        "placebo_order_write",
        "placebo_manifest_write",
        "placebo_write",
    }
    assert baseline["derived"] == {
        "placebo_unattributed_seconds": 1761.173,
        "added_files": 6588,
    }


def test_compare_generation_baseline_reports_control_and_data_write_gates() -> None:
    module = _load_module()
    baseline = json.loads(
        GENERATION_BASELINE_FIXTURE.read_text(encoding="utf-8")
    )
    current = {
        **baseline,
        "revision": "f" * 40,
        "wall_seconds": 1_000.0,
        "peak_memory_gib": 20.0,
        "output_gib": 4.0,
        "output_files": 6_600,
        "phase_worker_seconds": {
            **baseline["phase_worker_seconds"],
            "pair_writer_open": 10.0,
            "pair_batch_write": 4_000.0,
            "pair_writer_close": 30.0,
            "pair_internal_finalize": 0.0,
            "pair_external_finalize": 100.0,
            "placebo_anchor_write": 700.0,
            "placebo_order_write": 1_000.0,
            "placebo_manifest_write": 100.0,
        },
    }

    comparison = module.compare_generation_baseline(current, baseline)

    assert comparison["baseline_schema_version"] == (
        "formal_perf_generation_baseline_v1"
    )
    assert comparison["metrics"]["output_files"] == {
        "baseline": 15_378.0,
        "current": 6_600.0,
        "delta": -8_778.0,
        "ratio": pytest.approx(6_600 / 15_378),
    }
    assert comparison["phase_worker_seconds"]["pair_writer_open"][
        "current"
    ] == 10.0
    control = comparison["control_plane_worker_seconds"]
    assert control["baseline"] == pytest.approx(
        95.65716934128432
        + 303.15229784866096
        + 0.0
        + 1810.4363245866261
        + 1493.0409570967895
    )
    assert control["current"] == 240.0
    data_write = comparison["data_write_worker_seconds"]
    assert data_write["baseline"] == pytest.approx(
        4209.946154387784 + 743.4216629421571 + 1065.250803499599
    )
    assert data_write["current"] == 5_700.0
    assert comparison["gates"] == {
        "accepted_pair_rows_equal": True,
        "control_plane_worker_seconds_reduction_at_least_80_percent": True,
        "output_files_at_most_6700": True,
        "output_gib_not_above_baseline": True,
        "peak_memory_gib_not_above_baseline": True,
        "wall_seconds_at_most_1200_or_reduction_at_least_25_percent": True,
    }


def test_exclusive_phase_residual_is_non_negative_and_rejects_invalid_values() -> None:
    module = _load_module()

    assert module.exclusive_phase_residual(10.0, {"first": 3.0, "second": 2.0}) == 5.0
    assert module.exclusive_phase_residual(5.0, {"rounding": 5.0 + 1e-12}) == 0.0
    with pytest.raises(ValueError, match="total_seconds"):
        module.exclusive_phase_residual(-1.0, {})
    with pytest.raises(ValueError, match="subphase"):
        module.exclusive_phase_residual(1.0, {"bad": -0.1})


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "single_day_benchmark",
        SCRIPT,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def test_parse_io_stat_aggregates_devices() -> None:
    module = _load_module()

    parsed = module.parse_io_stat(
        "\n".join(
            [
                "8:0 rbytes=100 wbytes=20 rios=3 wios=4",
                "8:16 rbytes=7 wbytes=9 rios=1 wios=2 dbytes=5",
            ]
        )
    )

    assert parsed["totals"] == {
        "rbytes": 107,
        "wbytes": 29,
        "rios": 4,
        "wios": 6,
        "dbytes": 5,
        "dios": 0,
    }
    assert parsed["devices"]["8:0"]["rbytes"] == 100


def test_resource_summary_reports_delta_and_average_cores() -> None:
    module = _load_module()
    start = {
        "memory": {"current_bytes": 10, "peak_bytes": 10},
        "memory_events": {"oom": 1, "oom_kill": 0},
        "cpu_stat": {
            "usage_usec": 1_000_000,
            "user_usec": 800_000,
            "system_usec": 200_000,
        },
        "io_stat": {
            "totals": {"rbytes": 100, "wbytes": 200, "rios": 1, "wios": 2}
        },
        "pids": {"peak": 2},
    }
    end = {
        "memory": {
            "current_bytes": 20,
            "peak_bytes": 500,
            "swap_peak_bytes": 0,
        },
        "memory_events": {"oom": 1, "oom_kill": 0},
        "memory_stat": {"anon": 12},
        "cpu_stat": {
            "usage_usec": 11_000_000,
            "user_usec": 7_800_000,
            "system_usec": 3_200_000,
            "throttled_usec": 500_000,
        },
        "io_stat": {
            "totals": {
                "rbytes": 1_100,
                "wbytes": 2_200,
                "rios": 11,
                "wios": 22,
            }
        },
        "pids": {"peak": 9},
        "pressure": {"memory": "some avg10=0.00"},
    }

    result = module.summarize_resource_usage(
        start,
        end,
        sampled_memory_current_peak_bytes=450,
        wall_seconds=5,
    )

    assert result["memory_peak_bytes"] == 500
    assert result["memory_events_delta"] == {"oom": 0, "oom_kill": 0}
    assert result["cpu_usage_seconds"] == 10
    assert result["average_cpu_cores"] == 2
    assert result["io_read_bytes"] == 1_000
    assert result["io_write_bytes"] == 2_000
    assert result["pids_peak"] == 9


def test_tree_stats_does_not_follow_symlink(tmp_path: Path) -> None:
    module = _load_module()
    canonical = tmp_path / "canonical"
    canonical.mkdir()
    (canonical / "large.bin").write_bytes(b"x" * 1_000)
    output = tmp_path / "output"
    output.mkdir()
    (output / "generated.bin").write_bytes(b"abc")
    try:
        (output / "hist_baselines").symlink_to(
            canonical,
            target_is_directory=True,
        )
    except OSError:
        pytest.skip("symlink creation is unavailable")

    result = module.tree_stats(output)

    assert result["bytes"] == 3
    assert result["files"] == 1
    assert result["symlinks"] == 1


def _summary_args(tmp_path: Path) -> argparse.Namespace:
    day = "2020-01-02"
    output = tmp_path / "output"
    run = tmp_path / "run"
    run.mkdir(parents=True)
    shards = output / "panel_win0930_1030" / "shards"
    scheduler = output / "panel_win0930_1030" / "scheduler"
    shards.mkdir(parents=True)
    scheduler.mkdir(parents=True)
    (shards / f"date={day}.parquet").write_bytes(b"panel")
    _write_json(
        shards / f"date={day}.telemetry.json",
        {
            "status": "success",
            "date": day,
            "phase": "train",
            "universe_fingerprint": "universe-hash",
            "engine_config_hash": "config-hash",
            "registry_hash": "registry-hash",
            "scorer_registry_hash": "scorer-registry-hash",
            "train_artifact_mode": "full",
            "train_artifact_schema": "pair_candidates_v2",
            "train_artifact_approval_status": "safe_default_full",
            "train_artifact_approval_id": "",
            "pair_scoring_mode": "store",
            "artifact_commit_schema": "formal_artifact_commit_v1",
            "expected_codes": 2_196,
            "pair_candidate_raw_pair_count": 2_000_000,
            "pair_candidate_basic_rejected_count": 500_000,
            "pair_candidate_overlap_checked_count": 1_400_000,
            "pair_candidate_accepted_pair_count": 1_234_567,
            "pair_candidate_rows": 1_234_567,
            "pair_candidate_batches": 42,
            "pair_candidate_arrow_bytes": 98_765_432,
            "pair_candidate_schema_version": "pair_candidates_v2",
            "pair_candidate_persisted_column_count": 15,
            "pair_candidate_derived_column_count": 6,
            "pair_candidate_max_stock_rows": 12_345,
            "pair_candidate_max_stock_arrow_bytes": 987_654,
            "pair_candidate_max_output_batch_rows": 249_999,
            "pair_candidate_batch_bound_respected": True,
            "pair_candidate_fingerprint": "candidate-fingerprint",
            "p1_artifact_equivalence_pass": True,
            "p2_calibration_equivalence_pass": True,
            "p3_reducer_equivalence_pass": True,
            "orphan_visibility_audit_pass": True,
            "raw_l2_artifact_audit_pass": True,
            "pair_candidate_segment_rejected_count": 321,
            "pair_candidate_missing_segment_rejected_count": 12,
            "pair_candidate_replace_first_live_count": 88,
            "pair_candidate_replace_first_traded_count": 7,
            "pair_candidate_top_20_heavy_stocks": [
                {
                    "code": "000001",
                    "rows": 12_345,
                    "arrow_bytes": 987_654,
                    "batches": 3,
                    "max_output_batch_rows": 10_000,
                }
            ],
            "resource_configuration": {
                "cpu_quota": 16,
                "extract_workers": 2,
                "compute_workers": 16,
                "compute_queue_depth": 32,
                "parser_threads_per_stream": 4,
                "materialized_day_limit": 2,
                "worker_internal_threads": 1,
            },
            "max_compute_tasks_in_flight_observed": 32,
            "max_busy_workers_observed": 16,
            "stock_day_phase_timing_seconds": {
                "worker_total": {
                    "sum": 30.0,
                    "mean": 15.0,
                    "p50": 15.0,
                    "p90": 19.0,
                    "p95": 19.5,
                    "max": 20.0,
                },
                **{
                    phase: {
                        "count": 2_196,
                        "sum": 1.0,
                        "mean": 0.5,
                        "p50": 0.5,
                        "p90": 0.9,
                        "p95": 0.95,
                        "max": 1.0,
                    }
                    for phase in (
                        "pair_writer_open",
                        "pair_batch_encode",
                        "pair_batch_write",
                        "pair_writer_close",
                        "pair_internal_finalize",
                        "pair_external_finalize",
                        "placebo_anchor_encode",
                        "placebo_anchor_write",
                        "placebo_order_encode",
                        "placebo_order_write",
                        "placebo_manifest_write",
                        "placebo_data_finalize",
                        "pair_replacement_id_collect",
                        "pair_commit_generation_begin_seconds",
                        "pair_commit_component_path_prepare_seconds",
                        "pair_commit_parent_prepare_seconds",
                        "pair_commit_component_stat_seconds",
                        "pair_commit_manifest_json_encode_seconds",
                        "pair_commit_manifest_temp_write_seconds",
                        "pair_commit_manifest_publish_seconds",
                        "pair_commit_committed_marker_write_seconds",
                        "pair_commit_resolve_after_commit_seconds",
                        "pair_commit_footer_validation_seconds",
                        "placebo_identity_build",
                        "placebo_generation_prepare",
                        "placebo_post_write_cleanup",
                        "placebo_commit_generation_begin_seconds",
                        "placebo_commit_component_path_prepare_seconds",
                        "placebo_commit_parent_prepare_seconds",
                        "placebo_commit_component_stat_seconds",
                        "placebo_commit_manifest_json_encode_seconds",
                        "placebo_commit_manifest_temp_write_seconds",
                        "placebo_commit_manifest_publish_seconds",
                        "placebo_commit_committed_marker_write_seconds",
                        "placebo_commit_resolve_after_commit_seconds",
                        "placebo_commit_footer_validation_seconds",
                        "placebo_manifest_commit_generation_begin_seconds",
                        "placebo_manifest_commit_component_path_prepare_seconds",
                        "placebo_manifest_commit_parent_prepare_seconds",
                        "placebo_manifest_commit_component_stat_seconds",
                        "placebo_manifest_commit_manifest_json_encode_seconds",
                        "placebo_manifest_commit_manifest_temp_write_seconds",
                        "placebo_manifest_commit_manifest_publish_seconds",
                        "placebo_manifest_commit_committed_marker_write_seconds",
                        "placebo_manifest_commit_resolve_after_commit_seconds",
                        "placebo_manifest_commit_footer_validation_seconds",
                        "pair_external_finalize_residual_ratio",
                        "placebo_manifest_write_residual_ratio",
                        "placebo_write_residual_ratio",
                    )
                },
            },
            "exclusive_phase_residual_top_20": [],
            "telemetry_overhead_ratio": 1.01,
            "scheduler_phase_timing_seconds": {
                "queue_wait": {
                    "sum": 4.0,
                    "mean": 2.0,
                    "p50": 2.0,
                    "p90": 2.8,
                    "p95": 2.9,
                    "max": 3.0,
                }
            },
            "scorer_phase_seconds": {"pair_score": 3.5},
            "cache_counts": {
                "pair_score_cache_hit": 11,
                "pair_score_cache_miss": 2,
            },
            "cache_retained_bytes": {"matching": 2048, "pair_score": 0},
            "artifact_retained_bytes": {
                "pair_stream_summary_bytes": 128,
                "compaction_buffer_bytes": 0,
            },
            "top_cache_retained_stocks": [
                {"code": "000001", "total_bytes": 2048}
            ],
            "pair_reduction_counts": {
                "pair_reduction_signature_count": 0,
                "pair_reduction_group_count": 0,
                "pair_reduction_burst_count": 0,
            },
            "top_slow_stocks": [
                {
                    "code": "000001",
                    "worker_total": 20.0,
                    "shared_artifact_build_total": 8.0,
                    "scorer_total": 9.0,
                    "aggregation_total": 2.0,
                }
            ],
            "pending_calibration_specification_count": 5,
            "computed_specification_count": 100,
            "skipped_specification_count": 7,
            "timing_seconds": {
                "daily_extraction": 100.0,
                "daily_compute": 3000.0,
                "shard_write": 30.0,
                "day_preflight": 1.0,
                "day_universe_prepare": 2.0,
                "day_result_validation": 3.0,
                "day_manifest_finalize": 4.0,
                "day_cleanup": 0.5,
            },
        },
    )
    scheduler_manifest = scheduler / f"scheduler_{day}_{day}.jsonl"
    scheduler_manifest.write_text(
        json.dumps(
            {
                "record_type": "run",
                "resource_quota": {
                    "cpu_cores": 16,
                    "memory_gb": 100,
                },
                "extract_workers": 2,
                "compute_workers": 16,
                "compute_queue_depth": 32,
                "parser_threads_per_stream": 4,
                "materialized_day_limit": 2,
                "worker_internal_threads": 1,
                "max_materialized_days_observed": 1,
                "max_compute_tasks_in_flight_observed": 32,
                "max_busy_workers_observed": 16,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    candidates = output / "pair_candidates" / "code=000001" / f"date={day}"
    candidates.mkdir(parents=True)
    (candidates / "components.parquet").write_bytes(b"candidate")

    metrics = run / "process_metrics.json"
    _write_json(
        metrics,
        {
            "started_at_utc": "2026-07-19T00:00:00Z",
            "ended_at_utc": "2026-07-19T01:00:00Z",
            "wall_seconds": 3_600,
            "exit_code": 0,
            "command": [
                "python",
                "-u",
                "scripts/run_formal_panel.py",
                "--start",
                day,
                "--end",
                day,
                "--phase",
                "train",
                "--workers",
                "2",
                "--compute-workers",
                "16",
                "--compute-queue-depth",
                "32",
                "--parser-threads",
                "4",
                "--materialized-day-limit",
                "2",
                "--worker-internal-threads",
                "1",
                "--output-root",
                str(output),
            ],
            "resource_usage": {
                "memory_peak_bytes": 80 * 1024**3,
                "memory_swap_peak_bytes": 0,
                "memory_events_delta": {"oom": 0, "oom_kill": 0},
                "cpu_usage_seconds": 14_400,
                "average_cpu_cores": 4,
                "cpu_throttled_seconds": 0.0,
                "io_read_bytes": 100,
                "io_write_bytes": 200,
                "io_read_operations": 3,
                "io_write_operations": 4,
            },
        },
    )
    samples = run / "resource_samples.jsonl"
    samples.write_text("{}\n", encoding="utf-8")
    guard_manifest = run / "guard.json"
    _write_json(
        guard_manifest,
        {
            "start_ts": "2026-07-19T00:00:00Z",
            "end_ts": "2026-07-19T01:00:01Z",
            "exit_code": 0,
            "killed_by_guard": False,
            "termination_reason": None,
            "scope_memory_peak_bytes": 90 * 1024**3,
            "scope": {
                "events_delta": {"max": 0, "oom": 0, "oom_kill": 0}
            },
            "parent_slice": {"events_delta": {"oom_kill": 0}},
        },
    )
    guard_pointer = run / "guard.manifest_path"
    guard_pointer.write_text(str(guard_manifest), encoding="utf-8")
    formal_log = run / "formal.log"
    formal_log.write_text(
        "formal-panel dates=1 processed=1 skipped=0 failed=0\n",
        encoding="utf-8",
    )
    return argparse.Namespace(
        date=day,
        revision="a" * 40,
        memory_max="100G",
        output_root=output,
        run_dir=run,
        guard_returncode=0,
        metrics_json=metrics,
        samples_jsonl=samples,
        guard_pointer=guard_pointer,
        formal_log=formal_log,
        scheduler_manifest=scheduler_manifest,
        result_json=run / "single_day_benchmark_result.json",
        summary_md=run / "SUMMARY.md",
        commit_layout="day-v2",
    )


def test_summarize_builds_pass_report_and_projection(tmp_path: Path) -> None:
    module = _load_module()
    args = _summary_args(tmp_path)

    assert module._summarize(args) == 0

    report = json.loads(args.result_json.read_text(encoding="utf-8"))
    assert report["schema_version"] == 2
    assert report["status"] == "PASS"
    assert report["final_release_gate"]["status"] == "FAIL"
    assert report["final_release_gate"]["evidence_complete"] is True
    assert report["artifact_comparison_summary"][
        "candidate_fingerprint"
    ] == "candidate-fingerprint"
    assert report["artifact_comparison_summary"][
        "orphan_visibility_audit_pass"
    ] is True
    assert report["artifact_comparison_summary"][
        "raw_l2_artifact_audit_pass"
    ] is True
    assert report["execution_observability"]["artifact_retained_bytes"] == {
        "pair_stream_summary_bytes": 128,
        "compaction_buffer_bytes": 0,
    }
    assert set(report["performance_comparisons"]) == {
        "original_baseline",
        "generation_baseline",
    }
    assert report["performance_comparisons"]["original_baseline"][
        "baseline_revision"
    ] == "72ff7d27d0878f8259937241e430bf202e717084"
    assert report["performance_comparisons"]["generation_baseline"][
        "baseline_revision"
    ] == "7878bea1a7beedad57cea15b4b88ab8dedb4266f"
    assert report["baseline_revision"] == (
        "0f96bd77649760e0342e39482f830a0b57d08179"
    )
    assert report["benchmark_date"] == "2020-01-02"
    assert report["phase"] == "train"
    assert report["universe_hash"] == "universe-hash"
    assert report["config_hash"] == "config-hash"
    assert report["registry_hash"] == "registry-hash"
    assert report["scorer_registry_hash"] == "scorer-registry-hash"
    assert report["performance_samples"]["heavy_stock_codes"] == [
        "000725",
        "300059",
        "000955",
    ]
    assert report["artifact_comparison_summary"]["panel"]["sha256"]
    assert all(report["validations"].values())
    assert report["validations"]["telemetry_phase_contract"] is True
    assert report["telemetry_completeness"]["status"] == "PASS"
    assert report["telemetry_completeness"]["expected_phase_count"] == 2_196
    assert report["telemetry_completeness"]["residual_top_20"] == []
    assert report["telemetry_completeness"]["gates"] == {
        "all_phase_counts_equal_expected": True,
        "exclusive_residual_ratio_at_most_2_percent": True,
        "telemetry_overhead_ratio_at_most_1_02": True,
    }
    assert report["resource_usage"]["memory_peak_bytes"] == 90 * 1024**3
    assert report["resource_usage"]["memory_limit_utilization"] == 0.9
    assert (
        report["naive_linear_projection"]["training_728_wall_seconds"]
        == 3_600 * 728
    )
    assert report["pair_candidates"]["rows"] == 1_234_567
    assert report["pair_candidates"]["raw_pair_count"] == 2_000_000
    assert report["pair_candidates"]["overlap_checked_count"] == 1_400_000
    assert report["pair_candidates"]["accepted_pair_count"] == 1_234_567
    assert report["pair_candidates"]["schema_version"] == "pair_candidates_v2"
    assert report["pair_candidates"]["persisted_column_count"] == 15
    assert report["pair_candidates"]["derived_column_count"] == 6
    assert report["pair_candidates"]["largest_stock"]["code"] == "000001"
    assert report["pair_candidates"]["max_output_batch_rows"] == 249_999
    assert report["pair_candidates"]["batch_bound_respected"] is True
    execution = report["execution_observability"]
    assert execution["resource_configuration"]["compute_workers"] == 16
    assert execution["max_compute_tasks_in_flight_observed"] == 32
    assert execution["max_busy_workers_observed"] == 16
    assert execution["cache_counts"]["pair_score_cache_hit"] == 11
    assert execution["specification_counts"] == {
        "pending_calibration": 5,
        "computed": 100,
        "skipped": 7,
    }
    assert execution["top_slow_stocks"][0]["code"] == "000001"
    summary = args.summary_md.read_text(encoding="utf-8")
    assert "Original performance baseline" in summary
    assert "Generation failure baseline" in summary
    assert "Telemetry completeness gate: PASS" in summary
    assert "free server memory" in summary
    assert "not forecasts" in summary
    assert "Pair candidate rows: 1,234,567" in summary
    assert (
        "Pair funnel raw / overlap checked / accepted: "
        "2,000,000 / 1,400,000 / 1,234,567"
    ) in summary
    assert "Batch bound respected: PASS" in summary
    assert "Final release gate: **FAIL**" in summary
    assert (
        "Compute queue depth / peak in-flight / peak busy workers: "
        "32 / 32 / 16"
    ) in summary
    assert "`pair_score`: 3.500" in summary
    assert "`pair_score_cache_hit`: 11" in summary
    assert "`000001`: total=20.000s" in summary


def test_summarize_fails_when_pair_candidate_batch_bound_is_breached(
    tmp_path: Path,
) -> None:
    module = _load_module()
    args = _summary_args(tmp_path)
    telemetry_path = (
        args.output_root
        / "panel_win0930_1030"
        / "shards"
        / f"date={args.date}.telemetry.json"
    )
    telemetry = json.loads(telemetry_path.read_text(encoding="utf-8"))
    telemetry["pair_candidate_batch_bound_respected"] = False
    _write_json(telemetry_path, telemetry)

    assert module._summarize(args) == 0
    report = json.loads(args.result_json.read_text(encoding="utf-8"))
    assert report["status"] == "FAIL"
    assert report["validations"]["pair_candidate_batch_bound"] is False


def test_summarize_still_writes_failure_evidence_when_guard_has_no_manifest(
    tmp_path: Path,
) -> None:
    module = _load_module()
    args = _summary_args(tmp_path)
    args.guard_pointer.unlink()
    args.metrics_json.unlink()
    args.guard_returncode = 4

    assert module._summarize(args) == 0

    report = json.loads(args.result_json.read_text(encoding="utf-8"))
    assert report["status"] == "FAIL"
    assert report["validations"]["guard"] is False
    assert report["validations"]["monitor"] is False
    assert args.summary_md.is_file()


def test_server_runner_is_isolated_fixed_and_non_resuming() -> None:
    script = RUNNER.read_text(encoding="utf-8")

    assert 'BENCHMARK_DATE="${BENCHMARK_DATE:-2020-01-02}"' in script
    assert (
        'BENCHMARK_BASELINE_REVISION="${BENCHMARK_BASELINE_REVISION:-'
        '0f96bd77649760e0342e39482f830a0b57d08179}"'
    ) in script
    assert 'BENCHMARK_MEMORY_MAX="${BENCHMARK_MEMORY_MAX:-100G}"' in script
    assert 'test ! -e "$BENCHMARK_BASE"' in script
    assert '--workers "$SIRUI_EXTRACT_WORKERS" \\\n' in script
    assert '--compute-workers "$SIRUI_COMPUTE_WORKERS" \\\n' in script
    assert '--compute-queue-depth "$SIRUI_COMPUTE_QUEUE_DEPTH" \\\n' in script
    assert '--parser-threads "$SIRUI_PARSER_THREADS_PER_STREAM" \\\n' in script
    assert '--materialized-day-limit "$SIRUI_MATERIALIZED_DAY_LIMIT" \\\n' in script
    assert '--worker-internal-threads "$SIRUI_WORKER_INTERNAL_THREADS" \\\n' in script
    assert 'BENCHMARK_TRAIN_ARTIFACT_MODE="${BENCHMARK_TRAIN_ARTIFACT_MODE:-full}"' in script
    assert 'BENCHMARK_PAIR_SCORING_MODE="${BENCHMARK_PAIR_SCORING_MODE:-store}"' in script
    assert 'BENCHMARK_COMMIT_LAYOUT="${BENCHMARK_COMMIT_LAYOUT:-day-v2}"' in script
    assert '--train-artifact-approval-id "$BENCHMARK_TRAIN_ARTIFACT_APPROVAL_ID" \\\n' in script
    assert '--commit-layout "$BENCHMARK_COMMIT_LAYOUT"' in script
    assert "--resume" not in script
    assert "scripts/single_day_benchmark.py monitor" in script
    assert "scripts/single_day_benchmark.py summarize" in script
    assert "single_day_benchmark_evidence.tar.gz" in script
    assert "BENCHMARK_ALLOW_DIRTY" in script
    assert "hist_baselines" not in script
    assert "df " not in script


def _matrix_report(
    mode: str,
    scoring: str,
    layout: str,
    *,
    wall_seconds: float,
) -> dict[str, object]:
    is_shadow = mode == "shadow"
    is_sufficient = mode == "sufficient"
    return {
        "schema_version": 2,
        "status": "PASS",
        "date": "2020-01-02",
        "revision": "a" * 40,
        "benchmark_date": "2020-01-02",
        "universe_hash": "universe-hash",
        "config_hash": f"config-{mode}-{scoring}-{layout}",
        "registry_hash": "registry-hash",
        "scorer_registry_hash": "scorer-registry-hash",
        "baseline_revision": "b" * 40,
        "train_artifact_mode": mode,
        "train_artifact_approval_status": (
            "explicit_nondefault_approved"
            if is_sufficient
            else "explicit_nondefault_pending_default_approval"
            if is_shadow
            else "safe_default_full"
        ),
        "train_artifact_approval_id": (
            "gate-c-approved-20260721" if is_sufficient else ""
        ),
        "pair_scoring_mode": scoring,
        "commit_layout": layout,
        "wall_seconds": wall_seconds,
        "resource_usage": {
            "memory_peak_bytes": 10 * 1024**3,
            "memory_swap_peak_bytes": 0,
            "memory_events_delta": {"oom": 0, "oom_kill": 0},
            "cpu_throttled_seconds": 0.0,
        },
        "outputs": {"total": {"files": 100, "bytes": 0.25 * 1024**3}},
        "execution_observability": {
            "artifact_retained_bytes": {"pair_stream_summary_bytes": 256}
        },
        "artifact_comparison_summary": {
            "candidate_fingerprint": "same-candidate-fingerprint",
            "orphan_visibility_audit_pass": True,
            "raw_l2_artifact_audit_pass": True,
        },
        "final_release_gate": {
            "equivalence": {
                "p1_artifact_equivalence": not is_sufficient,
                "p2_calibration_equivalence": is_shadow,
                "p3_reducer_equivalence": is_shadow,
            }
        },
    }


def test_aggregate_benchmark_matrix_keeps_raw_repeats_and_applies_gate_d(
    tmp_path: Path,
) -> None:
    module = _load_module()
    paths = []
    configurations = (
        ("full", "store", "day-v2"),
        ("shadow", "shadow", "day-v2"),
        ("sufficient", "stream", "compacted-day-v2"),
    )
    for mode, scoring, layout in configurations:
        for repeat, wall in enumerate((600.0, 700.0, 800.0), start=1):
            path = tmp_path / f"{mode}-{repeat}.json"
            _write_json(
                path,
                _matrix_report(
                    mode,
                    scoring,
                    layout,
                    wall_seconds=wall,
                ),
            )
            paths.append(path)

    payload = module.aggregate_benchmark_matrix(paths)

    assert payload["status"] == "PASS"
    assert all(payload["equivalence"].values())
    assert all(payload["gates"].values())
    sufficient = payload["configurations"][
        "sufficient/stream/compacted-day-v2"
    ]
    assert len(sufficient["raw_repeats"]) == 3
    assert sufficient["median"]["wall_seconds"] == 700.0

    output_json = tmp_path / "matrix.json"
    output_md = tmp_path / "matrix.md"
    args = argparse.Namespace(
        result=paths,
        output_json=output_json,
        output_md=output_md,
    )
    assert module._aggregate(args) == 0
    assert "Status: **PASS**" in output_md.read_text(encoding="utf-8")


def test_aggregate_benchmark_matrix_rejects_missing_repeat(
    tmp_path: Path,
) -> None:
    module = _load_module()
    path = tmp_path / "only-one.json"
    _write_json(path, _matrix_report("full", "store", "day-v2", wall_seconds=1.0))

    with pytest.raises(ValueError, match="three repeats"):
        module.aggregate_benchmark_matrix((path,))
