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
REVERTED_FULL_BASELINE_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "formal_perf_reverted_full_20200102.json"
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


def test_generation_failure_baseline_fixture_contract() -> None:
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
    } <= baseline.keys()


def test_reverted_full_baseline_fixture_contract() -> None:
    baseline = json.loads(
        REVERTED_FULL_BASELINE_FIXTURE.read_text(encoding="utf-8")
    )

    assert baseline["schema_version"] == (
        "formal_perf_reverted_full_baseline_v1"
    )
    assert baseline["revision"] == (
        "da8adc571ebf5f7e186d261822ed98345b343568"
    )
    assert baseline["date"] == "2020-01-02"
    assert baseline["phase"] == "train"
    assert baseline["train_artifact_mode"] == "full"
    assert baseline["pair_scoring_mode"] == "store"
    assert baseline["execution_pass"] is True
    assert baseline["correctness_gate_pass"] is True
    assert baseline["parquet_sink_instance_count"] == 2_196
    assert baseline["durable_pair_file_count"] == 6_588
    assert baseline["raw_pair_count"] == 1_531_997_551
    assert baseline["overlap_checked_pair_count"] == 678_339_937
    assert baseline["accepted_pair_rows"] == 660_181_415
    assert baseline["max_output_batch_rows"] <= 250_000
    assert baseline["hashes"]["evidence_archive_sha256"] == (
        "016928ce43b1e9e71ca2d23883fb328ea418ba1b43b03d4e9344c4bee1bff40e"
    )


def test_compare_to_baseline_reports_values_without_performance_gates() -> None:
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
    assert "gates" not in comparison
    assert "performance_gate_pass" not in comparison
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
            "pair_scoring_mode": "store",
            "event_replay_mode": "legacy",
            "l2_data_time_upper_bound": f"{day} 10:30:00",
            "l2_table_parallelism": 3,
            "derived_scratch_peak_bytes": 4096,
            "derived_scratch_peak_files": 3,
            "derived_scratch_orphan_files": 0,
            "artifact_commit_schema": "formal_artifact_commit_v1",
            "expected_codes": 2_196,
            "pair_candidate_raw_pair_count": 2_000_000,
            "pair_candidate_basic_rejected_count": 500_000,
            "pair_candidate_overlap_checked_count": 1_400_000,
            "pair_candidate_accepted_pair_count": 1_234_567,
            "pair_candidate_rows": 1_234_567,
            "pair_candidate_batches": 42,
            "pair_candidate_arrow_bytes": 98_765_432,
            "pair_candidate_store_mode": "parquet",
            "pair_candidate_enumerated_stock_count": 2_196,
            "pair_candidate_materialized_stock_count": 2_196,
            "pair_candidate_logical_fingerprints": {
                "000001": "candidate-logical-hash"
            },
            "pair_candidate_logical_fingerprints_hash": "logical-map-hash",
            "pair_candidate_replacement_order_ids": {
                "000001": {"count": 3, "hash": "replacement-hash"}
            },
            "pair_candidate_replacement_order_ids_hash": "replacement-map-hash",
            "pair_candidate_schema_version": "pair_candidates_v2",
            "pair_candidate_persisted_column_count": 15,
            "pair_candidate_derived_column_count": 6,
            "pair_candidate_max_stock_rows": 12_345,
            "pair_candidate_max_stock_arrow_bytes": 987_654,
            "pair_candidate_max_output_batch_rows": 249_999,
            "pair_candidate_batch_bound_respected": True,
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
                        "sum": 1.0,
                        "mean": 0.5,
                        "p50": 0.5,
                        "p90": 0.9,
                        "p95": 0.95,
                        "max": 1.0,
                    }
                    for phase in (
                        "pair_stream_prepare",
                        "pair_window_enumeration",
                        "pair_overlap_lookup",
                        "pair_arrow_encode",
                        "pair_dispatch_total",
                        "pair_dispatch_remainder",
                        "pair_parquet_consume",
                        "pair_summary_consume",
                        "pair_calibration_derive",
                        "pair_calibration_hash",
                        "pair_calibration_reduce",
                        "pair_score_derive",
                        "pair_score_reduce",
                        "pair_sink_finish",
                        "pair_fingerprint",
                        "shared_artifact_unattributed",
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
                    )
                },
            },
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
            "top_cache_retained_stocks": [
                {"code": "000001", "total_bytes": 2048}
            ],
            "pair_reduction_counts": {
                "pair_reduction_signature_count": 0,
                "pair_reduction_group_count": 0,
                "pair_reduction_burst_count": 0,
            },
            "pair_sink_telemetry": {
                "parquet": {
                    "instance_count": 2,
                    "consume_calls": 42,
                    "consume_rows": 1_234_567,
                    "consume_seconds": 1.0,
                    "finish_seconds": 0.2,
                    "retained_bytes": 0,
                }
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
    performance = output / "performance"
    performance.mkdir(parents=True)
    (performance / "query_telemetry.jsonl").write_text(
        "".join(
            json.dumps(
                {
                    "date": day,
                    "table": table,
                    "rows": rows,
                    "bytes_read": rows * 10,
                    "first_row_seconds": 0.1,
                    "elapsed_seconds": elapsed,
                    "peak_rss_bytes": 1024,
                    "data_time_upper_bound": f"{day} 10:30:00",
                    "table_parallelism": 3,
                }
            )
            + "\n"
            for table, rows, elapsed in (
                ("order", 100, 8.0),
                ("trade", 80, 6.0),
                ("cancel", 20, 2.0),
            )
        ),
        encoding="utf-8",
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
                "cpu_usage_seconds": 14_400,
                "average_cpu_cores": 4,
                "io_read_bytes": 100,
                "io_write_bytes": 200,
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
    )


def test_summarize_builds_pass_report_and_projection(tmp_path: Path) -> None:
    module = _load_module()
    args = _summary_args(tmp_path)

    assert module._summarize(args) == 0

    report = json.loads(args.result_json.read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["execution_pass"] is True
    assert report["correctness_gate_pass"] is True
    assert "performance_gate_pass" not in report
    assert report["baseline_revision"] == (
        "72ff7d27d0878f8259937241e430bf202e717084"
    )
    assert report["failed_generation_revision"] == (
        "7878bea1a7beedad57cea15b4b88ab8dedb4266f"
    )
    assert report["current_revision"] == "a" * 40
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
    assert report["validations"]["requested_phase_contract"] is True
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
    assert report["pair_candidates"]["store_mode"] == "parquet"
    assert report["pair_candidates"]["enumerated_stock_count"] == 2_196
    assert report["pair_candidates"]["materialized_stock_count"] == 2_196
    assert report["pair_candidates"]["logical_fingerprints_hash"] == (
        "logical-map-hash"
    )
    assert report["pair_candidates"]["replacement_order_ids_hash"] == (
        "replacement-map-hash"
    )
    assert report["pair_candidates"]["schema_version"] == "pair_candidates_v2"
    assert report["pair_candidates"]["persisted_column_count"] == 15
    assert report["pair_candidates"]["derived_column_count"] == 6
    assert report["pair_candidates"]["largest_stock"]["code"] == "000001"
    assert report["pair_candidates"]["max_output_batch_rows"] == 249_999
    assert report["pair_candidates"]["batch_bound_respected"] is True
    assert report["train_artifact_mode"] == "full"
    assert report["pair_scoring_mode"] == "store"
    assert report["event_replay_mode"] == "legacy"
    assert report["parquet_sink_instance_count"] == 1
    assert report["durable_pair_file_count"] == 1
    assert report["pair_staging_file_count"] == 0
    assert report["validations"]["zero_pair_persistence_contract"] is True
    assert set(report["performance_comparisons"]) == {
        "original_baseline",
        "failed_generation_baseline",
        "reverted_full_baseline",
    }
    for comparison in report["performance_comparisons"].values():
        assert "gates" not in comparison
        assert "performance_gate_pass" not in comparison
    execution = report["execution_observability"]
    assert execution["resource_configuration"]["compute_workers"] == 16
    assert execution["max_compute_tasks_in_flight_observed"] == 32
    assert execution["max_busy_workers_observed"] == 16
    assert execution["cache_counts"]["pair_score_cache_hit"] == 11
    assert execution["pair_sink_telemetry"]["parquet"][
        "instance_count"
    ] == 2
    assert execution["specification_counts"] == {
        "pending_calibration": 5,
        "computed": 100,
        "skipped": 7,
    }
    assert execution["l2_query"] == {
        "data_time_upper_bound": "2020-01-02 10:30:00",
        "table_parallelism": 3,
        "query_count": 3,
        "total_rows": 200,
        "total_bytes_read": 2000,
        "critical_path_seconds": 8.0,
        "tables": {
            "cancel": {
                "rows": 20,
                "bytes_read": 200,
                "first_row_seconds": 0.1,
                "elapsed_seconds": 2.0,
                "peak_rss_bytes": 1024,
            },
            "order": {
                "rows": 100,
                "bytes_read": 1000,
                "first_row_seconds": 0.1,
                "elapsed_seconds": 8.0,
                "peak_rss_bytes": 1024,
            },
            "trade": {
                "rows": 80,
                "bytes_read": 800,
                "first_row_seconds": 0.1,
                "elapsed_seconds": 6.0,
                "peak_rss_bytes": 1024,
            },
        },
    }
    assert execution["derived_scratch"] == {
        "peak_bytes": 4096,
        "peak_files": 3,
        "orphan_files": 0,
    }
    assert execution["top_slow_stocks"][0]["code"] == "000001"
    summary = args.summary_md.read_text(encoding="utf-8")
    assert "Performance comparisons (observational only)" in summary
    assert "Implementation-start reverted full baseline" in summary
    assert "No performance threshold or PASS/FAIL is applied." in summary
    assert "Original formal baseline" in summary
    assert "Failed generation baseline" in summary
    assert "free server memory" in summary
    assert "not forecasts" in summary
    assert "Pair candidate rows: 1,234,567" in summary
    assert (
        "Pair funnel raw / overlap checked / accepted: "
        "2,000,000 / 1,400,000 / 1,234,567"
    ) in summary
    assert "Batch bound respected: PASS" in summary
    assert (
        "Compute queue depth / peak in-flight / peak busy workers: "
        "32 / 32 / 16"
    ) in summary
    assert "`pair_score`: 3.500" in summary
    assert "`pair_score_cache_hit`: 11" in summary
    assert "`000001`: total=20.000s" in summary
    assert "L2 upper bound / table parallelism" in summary
    assert "Derived scratch peak / orphan files: 4.00 KiB in 3 files / 0" in summary
    assert (
        "L2 rows / bytes / query critical path: 200 / 1.95 KiB / 0m 08.0s"
        in summary
    )


def test_sufficient_stream_requires_zero_pair_and_staging_files(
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
    telemetry.update(
        {
            "train_artifact_mode": "sufficient",
            "train_artifact_schema": "calibration_pair_sufficient_v1",
            "pair_scoring_mode": "stream",
            "pair_candidate_store_mode": "summary",
            "pair_candidate_materialized_stock_count": 0,
            "parquet_sink_instance_count": 0,
        }
    )
    _write_json(telemetry_path, telemetry)
    pair_root = args.output_root / "pair_candidates"
    for candidate in sorted(pair_root.rglob("*"), reverse=True):
        if candidate.is_file():
            candidate.unlink()
        elif candidate.is_dir():
            candidate.rmdir()
    pair_root.rmdir()

    assert module._summarize(args) == 0
    report = json.loads(args.result_json.read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["durable_pair_file_count"] == 0
    assert report["pair_staging_file_count"] == 0
    assert report["validations"]["zero_pair_persistence_contract"] is True

    staging = args.output_root / ".pair-candidate-staging"
    staging.mkdir(parents=True)
    (staging / "orphan.parquet").write_bytes(b"partial")
    assert module._summarize(args) == 0
    failed = json.loads(args.result_json.read_text(encoding="utf-8"))
    assert failed["status"] == "FAIL"
    assert failed["validations"]["zero_pair_persistence_contract"] is False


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
        '72ff7d27d0878f8259937241e430bf202e717084}"'
    ) in script
    assert 'BENCHMARK_MEMORY_MAX="${BENCHMARK_MEMORY_MAX:-100G}"' in script
    assert (
        'BENCHMARK_TRAIN_ARTIFACT_MODE="${BENCHMARK_TRAIN_ARTIFACT_MODE:-full}"'
        in script
    )
    assert (
        'BENCHMARK_PAIR_SCORING_MODE="${BENCHMARK_PAIR_SCORING_MODE:-store}"'
        in script
    )
    assert (
        'BENCHMARK_EVENT_REPLAY_MODE="${BENCHMARK_EVENT_REPLAY_MODE:-legacy}"'
        in script
    )
    assert 'test ! -e "$BENCHMARK_BASE"' in script
    assert '--workers "$SIRUI_EXTRACT_WORKERS" \\\n' in script
    assert '--compute-workers "$SIRUI_COMPUTE_WORKERS" \\\n' in script
    assert '--compute-queue-depth "$SIRUI_COMPUTE_QUEUE_DEPTH" \\\n' in script
    assert '--parser-threads "$SIRUI_PARSER_THREADS_PER_STREAM" \\\n' in script
    assert '--materialized-day-limit "$SIRUI_MATERIALIZED_DAY_LIMIT" \\\n' in script
    assert '--worker-internal-threads "$SIRUI_WORKER_INTERNAL_THREADS" \\\n' in script
    assert '--train-artifact-mode "$BENCHMARK_TRAIN_ARTIFACT_MODE" \\\n' in script
    assert '--pair-scoring-mode "$BENCHMARK_PAIR_SCORING_MODE" \\\n' in script
    assert '--event-replay-mode "$BENCHMARK_EVENT_REPLAY_MODE" \\\n' in script
    assert "--resume" not in script
    assert "scripts/single_day_benchmark.py monitor" in script
    assert "scripts/single_day_benchmark.py summarize" in script
    assert "single_day_benchmark_evidence.tar.gz" in script
    assert "BENCHMARK_ALLOW_DIRTY" in script
    assert 'path !~ /\\/algobench\\/src\\/algobench\\/formal_panel.py$/' in script
    assert (
        "formal_perf_generation_full_20200102.json$/" in script
    )
    assert "formal_perf_baseline_20200102.json" in script
    assert "formal_perf_generation_full_20200102.json" in script
    assert "hist_baselines" not in script
    assert "df " not in script
