from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "summarize_intraday_feasibility_performance.py"


def _module():
    spec = importlib.util.spec_from_file_location("performance_summary", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fixture(tmp_path: Path, *, wall_seconds: float = 300.0) -> Path:
    output = tmp_path / "output"
    telemetry_path = (
        output
        / "algobench"
        / "panel_win0930_0933"
        / "shards"
        / "date=2026-03-25.telemetry.json"
    )
    telemetry_path.parent.mkdir(parents=True)
    stock_rows = [
        {
            "date": "2026-03-25",
            "code": "000001",
            "worker_total": 20.0,
            "raw_pair_count": 600,
            "accepted_pair_count": 150,
        },
        {
            "date": "2026-03-25",
            "code": "000002",
            "worker_total": 30.0,
            "raw_pair_count": 400,
            "accepted_pair_count": 100,
        },
    ]
    telemetry_path.write_text(
        json.dumps(
            {
                "status": "success",
                "date": "2026-03-25",
                "expected_codes": ["000001", "000002"],
                "available_codes": ["000001", "000002"],
                "no_evidence_codes": [],
                "expected_stock_count": 2,
                "available_stock_count": 2,
                "no_evidence_stock_count": 0,
                "stock_day_progress_count": 2,
                "stock_day_phase_rows": stock_rows,
                "top_slow_stocks": list(reversed(stock_rows)),
                "stock_day_phase_timing_seconds": {
                    "worker_total": {
                        "sum": 50.0,
                        "max": 30.0,
                    }
                },
                "pair_sink_telemetry": {
                    "calibration": {
                        "instance_count": 2,
                        "consume_rows": 250,
                    },
                    "gate_calibration": {
                        "instance_count": 2,
                        "consume_rows": 250,
                    },
                    "summary": {
                        "instance_count": 2,
                        "consume_rows": 250,
                    },
                },
                "stock_response_telemetry": [
                    {
                        "code": "000001",
                        "response_evaluator": {
                            "response_fused_scan_seconds": 12.0,
                            "response_block_query_seconds": 0.0,
                            "response_selected_impact_rows": 30,
                        },
                    },
                    {
                        "code": "000002",
                        "response_evaluator": {
                            "response_fused_scan_seconds": 8.0,
                            "response_block_query_seconds": 0.0,
                            "response_selected_impact_rows": 20,
                        },
                    },
                ],
                "return_labels_read": False,
            }
        ),
        encoding="utf-8",
    )
    resources = {
        "wall_seconds": wall_seconds,
        "cpu_usage_seconds": 1200.0,
        "memory_peak_bytes": 5_000_000_000,
        "swap_peak_bytes": 0,
        "io_read_bytes": 10_000,
        "io_write_bytes": 20_000,
        "io_read_operations": 30,
        "io_write_operations": 40,
        "cpu_throttled_seconds": 0.0,
    }
    guard = tmp_path / "guard.json"
    resource_evidence = {
        name: {"status": "observed", "source": "test_fixture"}
        for name in resources
    }
    guard.write_text(
        json.dumps(
            {
                "exit_code": 0,
                "killed_by_guard": False,
                "watchdog": {"enabled": True, "triggered": False},
                "scope": {
                    "events_delta": {
                        "oom": 0,
                        "oom_kill": 0,
                        "max": 0,
                    }
                },
                "parent_slice": {
                    "events_delta": {
                        "oom": 0,
                        "oom_kill": 0,
                        "max": 0,
                    }
                },
                "resource_usage": resources,
                "resource_evidence": resource_evidence,
            }
        ),
        encoding="utf-8",
    )
    result = {
        "schema_version": "intraday_feasibility_result_v1",
        "status": "completed",
        "business_status": "completed",
        "acceptance_status": "passed",
        "acceptance_failures": [],
        "task": "single_day_fixed_policy",
        "business_revision": "a" * 40,
        "guard": {
            "manifest": str(guard.resolve()),
            "manifest_sha256": _sha256(guard),
            "exit_code": 0,
            "killed_by_guard": False,
            "watchdog": {"enabled": True, "triggered": False},
        },
        "resource_usage": resources,
        "outputs": {
            "output": {"files": 20, "bytes": 2_000_000},
            "algobench": {"files": 15, "bytes": 1_500_000},
            "persistent_scratch": {"files": 2, "bytes": 300_000},
            "hot_scratch": {"files": 0, "bytes": 0},
        },
        "stock_day_progress": stock_rows,
        "sink_telemetry": {
            "calibration": {"instance_count": 2, "consume_rows": 250},
            "gate_calibration": {"instance_count": 2, "consume_rows": 250},
            "summary": {"instance_count": 2, "consume_rows": 250},
        },
        "pair_funnel": {
            "schema_version": "pair_candidate_funnel_v2",
            "contract": "fixed_policy_calibration_v1",
            "raw_enumerated_pair_count": 1000,
            "basic_rejected_count": 0,
            "segment_rejected_count": 0,
            "missing_segment_rejected_count": 0,
            "quantity_unobservable_rejected_count": 0,
            "quantity_distance_rejected_count": 500,
            "ordinary_price_unobservable_rejected_count": 200,
            "ordinary_price_distance_rejected_count": 0,
            "quantity_gate_rejected_count": 500,
            "limit_price_gate_rejected_count": 200,
            "special_price_unobservable_rejected_count": 50,
            "price_marketability_gate_rejected_count": 250,
            "gate_accepted_count": 250,
            "overlap_checked_count": 250,
            "overlap_rejected_count": 0,
            "candidate_accepted_count": 250,
            "candidate_rows": 250,
            "calibration_sink_consumed_rows": 250,
            "gate_calibration_sink_consumed_rows": 250,
            "summary_sink_consumed_rows": 250,
            "upstream_conserved": True,
            "candidate_conserved": True,
            "all_sink_rows_conserved": True,
            "pair_raw_time_window_count": 1000,
            "pair_candidate_basic_rejected_count": 0,
            "pair_candidate_segment_rejected_count": 0,
            "pair_candidate_missing_segment_rejected_count": 0,
            "pair_qty_gate_rejected_count": 500,
            "pair_limit_price_gate_rejected_count": 200,
            "pair_special_price_unobservable_rejected_count": 50,
            "pair_gate_accepted_count": 250,
            "pair_candidate_overlap_checked_count": 250,
            "pair_candidate_accepted_pair_count": 250,
            "pair_candidate_rows": 250,
        },
        "stock_universe": {
            "expected_stock_count": 2,
            "available_stock_count": 2,
            "no_evidence_stock_count": 0,
            "stock_day_progress_count": 2,
            "stock_day_progress_unique_count": 2,
        },
        "day_bucket_reconciliation": [
            {
                "date": "2026-03-25",
                "gate_candidate_row_count": 250,
                "candidate_rows": 250,
                "conserved": True,
            }
        ],
        "stage_seconds": {
            "pair_dispatch_total": 90.0,
            "pair_sink_finish": 10.0,
            "day_commit": 4.0,
        },
        "response_window": {
            "lookback_seconds": [1.0],
            "validated": True,
            "lower_inclusive": True,
            "upper_exclusive": True,
        },
        "no_label_audit": {
            "build_labels": False,
            "return_labels_read": False,
            "confirmed": True,
        },
        "placebo_absence": {
            "confirmed": True,
            "active_placebo_dependencies": 0,
            "active_calib_placebo_records": 0,
            "forbidden_paths": [],
            "forbidden_telemetry_fields": False,
        },
        "quote_tick_contract": {
            "status": "passed",
            "price_unit_semantics": "normalized_quote_tick_v1",
            "expected_stock_count": 2,
            "metadata_covered_count": 2,
            "metadata_missing_count": 0,
            "metadata_conflicting_count": 0,
            "rule_hit_count": 2,
            "rule_uncovered_count": 0,
            "alignment_failure_count": 0,
            "scalar_vector_mismatch_count": 0,
        },
        "rqdata_corroboration": {
            "rqdata_match_count": 2,
            "rqdata_mismatch_count": 0,
            "rqdata_invalid_tick_size_count": 0,
            "rqdata_unavailable_count": 0,
            "rqdatac_versions": ["3.5.3.1"],
            "rqdatac_basic_sha256": [
                "e4d7ecc7186fc7d16ce86e4365d1a9cb5fad854426bc893ba566f4e2a7cc3372"
            ],
        },
        "forbidden_path_absence": True,
        "validations": {
            "business_exit_zero": True,
            "guard_ok": True,
            "telemetry_present": True,
            "no_label_audit": True,
            "placebo_absence": True,
            "revision_match": True,
        },
    }
    result_path = output / "INTRADAY_FEASIBILITY_RESULT.json"
    result_path.write_text(json.dumps(result), encoding="utf-8")
    sample = output / "performance" / "resource_samples.jsonl"
    sample.parent.mkdir(parents=True)
    sample.write_text(json.dumps(resources) + "\n", encoding="utf-8")
    return output


def test_summary_reports_observed_gate_and_performance_evidence(
    tmp_path: Path,
) -> None:
    module = _module()
    output = _fixture(tmp_path)
    summary = module.summarize(output)

    assert summary["status"] == "passed"
    assert summary["decision"] == "proceed_five_day_kernel_calibration"
    assert summary["business_revision"] == "a" * 40
    assert summary["result_json_sha256"] == _sha256(
        output / "INTRADAY_FEASIBILITY_RESULT.json"
    )
    assert summary["guard_manifest_sha256"] == _sha256(tmp_path / "guard.json")
    assert summary["wall_seconds"] == pytest.approx(300.0)
    assert summary["cpu_seconds"] == pytest.approx(1200.0)
    assert summary["peak_rss_bytes"] == 5_000_000_000
    assert summary["swap_peak_bytes"] == 0
    assert summary["io_read_bytes"] == 10_000
    assert summary["io_write_bytes"] == 20_000
    assert summary["io_read_operations"] == 30
    assert summary["io_write_operations"] == 40
    assert summary["cpu_throttled_seconds"] == pytest.approx(0.0)
    assert summary["stock_count"] == 2
    assert summary["raw_time_window_pairs"] == 1000
    assert summary["gate_accepted_pairs"] == 250
    assert summary["gate_calibration_input_rows"] == 250
    assert summary["pair_reduction_ratio"] == pytest.approx(0.75)
    assert summary["pair_seconds"] == pytest.approx(100.0)
    assert summary["response_seconds"] == pytest.approx(20.0)
    assert summary["response_share"] == pytest.approx(0.2)
    assert summary["selected_impact_rows"] == 50
    assert summary["hottest_stock_wall_seconds"] == pytest.approx(30.0)
    assert summary["hottest_stock_candidate_count"] == 100
    assert summary["no_placebo_confirmed"] is True
    assert summary["forbidden_candidate_paths_absent"] is True
    assert summary["mechanical_extrapolations"]["five_day_wall_seconds"] == 1500.0
    assert summary["correctness_checks"]["pair_funnel_conserved"] is True
    assert summary["correctness_checks"]["gate_sink_rows_match_candidates"] is True
    assert summary["correctness_checks"]["stock_universe_conserved"] is True
    assert summary["business_status"] == "completed"
    assert summary["acceptance_status"] == "passed"


@pytest.mark.parametrize(
    "missing",
    ("result", "guard", "resource_samples", "stock_progress", "sink_telemetry"),
)
def test_summary_fails_closed_when_required_evidence_is_missing(
    tmp_path: Path,
    missing: str,
) -> None:
    module = _module()
    output = _fixture(tmp_path / missing)
    result_path = output / "INTRADAY_FEASIBILITY_RESULT.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    if missing == "result":
        result_path.unlink()
    elif missing == "guard":
        Path(result["guard"]["manifest"]).unlink()
    elif missing == "resource_samples":
        (output / "performance" / "resource_samples.jsonl").unlink()
    elif missing == "stock_progress":
        result["stock_day_progress"] = []
        result_path.write_text(json.dumps(result), encoding="utf-8")
    elif missing == "sink_telemetry":
        result["sink_telemetry"] = None
        result_path.write_text(json.dumps(result), encoding="utf-8")

    with pytest.raises((FileNotFoundError, ValueError)):
        module.summarize(output)


def test_fixed_policy_summary_reports_wall_without_time_gate(
    tmp_path: Path,
) -> None:
    module = _module()
    approval = module.summarize(
        _fixture(tmp_path / "approval", wall_seconds=4000.0)
    )
    assert approval["status"] == "passed"
    assert approval["decision"] == "proceed_five_day_kernel_calibration"

    hard_stop = module.summarize(
        _fixture(tmp_path / "hard-stop", wall_seconds=8000.0)
    )
    assert hard_stop["status"] == "passed"
    assert hard_stop["decision"] == "proceed_five_day_kernel_calibration"


def test_summary_hard_stops_on_nonconserved_pair_funnel(
    tmp_path: Path,
) -> None:
    module = _module()
    output = _fixture(tmp_path)
    result_path = output / "INTRADAY_FEASIBILITY_RESULT.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["pair_funnel"]["segment_rejected_count"] = 1
    result["pair_funnel"]["upstream_conserved"] = False
    result_path.write_text(json.dumps(result), encoding="utf-8")

    summary = module.summarize(output)

    assert summary["status"] == "failed"
    assert summary["decision"] == "hard_stop"
    assert summary["correctness_checks"]["pair_funnel_conserved"] is False


@pytest.mark.parametrize(
    "metric",
    (
        "io_read_bytes",
        "io_write_bytes",
        "io_read_operations",
        "io_write_operations",
        "cpu_throttled_seconds",
    ),
)
def test_summary_fails_closed_on_null_resource_evidence(
    tmp_path: Path,
    metric: str,
) -> None:
    module = _module()
    output = _fixture(tmp_path / metric)
    result_path = output / "INTRADAY_FEASIBILITY_RESULT.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    guard_path = Path(result["guard"]["manifest"])
    guard = json.loads(guard_path.read_text(encoding="utf-8"))
    guard["resource_usage"][metric] = None
    guard_path.write_text(json.dumps(guard), encoding="utf-8")
    result["guard"]["manifest_sha256"] = _sha256(guard_path)
    result_path.write_text(json.dumps(result), encoding="utf-8")

    with pytest.raises(ValueError, match=metric):
        module.summarize(output)


def test_summary_keeps_expected_and_available_universe_distinct(
    tmp_path: Path,
) -> None:
    module = _module()
    output = _fixture(tmp_path)
    result_path = output / "INTRADAY_FEASIBILITY_RESULT.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["stock_day_progress"].append(
        {
            "date": "2026-03-25",
            "code": "000003",
            "evidence_status": "no_evidence",
            "worker_total": 0.0,
        }
    )
    result["stock_universe"] = {
        "expected_stock_count": 3,
        "available_stock_count": 2,
        "no_evidence_stock_count": 1,
        "stock_day_progress_count": 3,
        "stock_day_progress_unique_count": 3,
    }
    result["task"] = "frozen_single_day"
    result["run_contract"] = {"phase": "evaluation"}
    result["pair_funnel"]["contract"] = "fixed_policy_evaluation_v1"
    result["sink_telemetry"] = {
        "score": {"instance_count": 2, "consume_rows": 250},
        "summary": {"instance_count": 3, "consume_rows": 250},
    }
    result["sink_reconciliation"] = {
        "all_sink_rows_conserved": True,
        "candidate_rows": 250,
        "required_sinks": ["score", "summary"],
    }
    result_path.write_text(json.dumps(result), encoding="utf-8")

    summary = module.summarize(output)

    assert summary["expected_stock_count"] == 3
    assert summary["available_stock_count"] == 2
    assert summary["no_evidence_stock_count"] == 1
    assert summary["stock_count"] == 3
    assert summary["correctness_checks"]["gate_sink_rows_match_candidates"] is True
