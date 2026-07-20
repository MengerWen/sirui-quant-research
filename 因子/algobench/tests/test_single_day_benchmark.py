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
            "expected_codes": 2_196,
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
        },
    )
    scheduler_manifest = scheduler / f"scheduler_{day}_{day}.jsonl"
    scheduler_manifest.write_text(
        json.dumps(
            {
                "record_type": "run",
                "extract_workers": 4,
                "compute_workers": 8,
                "parser_threads_per_stream": 8,
                "materialized_day_limit": 1,
                "max_materialized_days_observed": 1,
                "max_compute_tasks_in_flight_observed": 8,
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
                "4",
                "--compute-workers",
                "8",
                "--parser-threads",
                "8",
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
    assert all(report["validations"].values())
    assert report["resource_usage"]["memory_peak_bytes"] == 90 * 1024**3
    assert report["resource_usage"]["memory_limit_utilization"] == 0.9
    assert (
        report["naive_linear_projection"]["training_728_wall_seconds"]
        == 3_600 * 728
    )
    assert report["pair_candidates"]["rows"] == 1_234_567
    assert report["pair_candidates"]["schema_version"] == "pair_candidates_v2"
    assert report["pair_candidates"]["persisted_column_count"] == 15
    assert report["pair_candidates"]["derived_column_count"] == 6
    assert report["pair_candidates"]["largest_stock"]["code"] == "000001"
    assert report["pair_candidates"]["max_output_batch_rows"] == 249_999
    assert report["pair_candidates"]["batch_bound_respected"] is True
    summary = args.summary_md.read_text(encoding="utf-8")
    assert "free server memory" in summary
    assert "not forecasts" in summary
    assert "Pair candidate rows: 1,234,567" in summary
    assert "Batch bound respected: PASS" in summary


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
    assert 'BENCHMARK_MEMORY_MAX="${BENCHMARK_MEMORY_MAX:-100G}"' in script
    assert 'test ! -e "$BENCHMARK_BASE"' in script
    assert '--workers 4 \\\n' in script
    assert '--compute-workers 8 \\\n' in script
    assert '--parser-threads 8 \\\n' in script
    assert "--resume" not in script
    assert "scripts/single_day_benchmark.py monitor" in script
    assert "scripts/single_day_benchmark.py summarize" in script
    assert "single_day_benchmark_evidence.tar.gz" in script
    assert "BENCHMARK_ALLOW_DIRTY" in script
    assert "hist_baselines" not in script
    assert "df " not in script
