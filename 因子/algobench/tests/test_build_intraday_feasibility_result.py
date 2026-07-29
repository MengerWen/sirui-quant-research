from __future__ import annotations

import json
import importlib.util
from pathlib import Path
import subprocess
import sys

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "build_intraday_feasibility_result.py"
STUDY = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_feasibility_2026q2_v2.yaml"
)


def _module():
    spec = importlib.util.spec_from_file_location(
        "build_intraday_feasibility_result",
        SCRIPT,
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _calibration_telemetry() -> list[dict[str, object]]:
    row: dict[str, object] = {
            "date": "2026-03-25",
            "expected_codes": ["000001", "000002", "000003"],
            "available_codes": ["000001", "000002"],
            "no_evidence_codes": ["000003"],
            "stock_day_phase_rows": [
                {"code": "000001", "evidence_status": "available"},
                {"code": "000002", "evidence_status": "available"},
                {"code": "000003", "evidence_status": "no_evidence"},
            ],
            "pair_candidate_raw_pair_count": 1000,
            "pair_candidate_basic_rejected_count": 100,
            "pair_candidate_segment_rejected_count": 50,
            "pair_candidate_missing_segment_rejected_count": 25,
            "pair_qty_gate_rejected_count": 300,
            "pair_limit_price_gate_rejected_count": 0,
            "pair_quantity_unobservable_rejected_count": 50,
            "pair_quantity_distance_rejected_count": 250,
            "pair_ordinary_price_unobservable_rejected_count": 200,
            "pair_ordinary_price_distance_rejected_count": 0,
            "pair_special_price_unobservable_rejected_count": 75,
            "pair_gate_accepted_count": 250,
            "pair_candidate_overlap_checked_count": 250,
            "pair_candidate_accepted_pair_count": 240,
            "pair_candidate_rows": 240,
            "pair_sink_telemetry": {
                name: {"instance_count": 3, "consume_rows": 240}
                for name in ("calibration", "gate_calibration", "summary")
            },
        }
    row["pair_candidate_funnel"] = {
        "schema_version": "pair_candidate_funnel_v2",
        "contract": "fixed_policy_calibration_v1",
        "raw_enumerated_pair_count": 1000,
        "basic_rejected_count": 100,
        "segment_rejected_count": 50,
        "missing_segment_rejected_count": 25,
        "quantity_unobservable_rejected_count": 50,
        "quantity_distance_rejected_count": 250,
        "ordinary_price_unobservable_rejected_count": 200,
        "ordinary_price_distance_rejected_count": 0,
        "special_price_unobservable_rejected_count": 75,
        "gate_accepted_count": 250,
        "overlap_checked_count": 250,
        "overlap_rejected_count": 10,
        "candidate_accepted_count": 240,
        "candidate_rows": 240,
        "required_sinks": [
            "calibration",
            "gate_calibration",
            "summary",
        ],
        "sink_consumed_rows": {
            name: 240
            for name in ("calibration", "gate_calibration", "summary")
        },
        "upstream_conserved": True,
        "candidate_conserved": True,
        "all_sink_rows_conserved": True,
    }
    return [row]


def _write_candidate_gate_report(root: Path) -> Path:
    report_root = (
        root
        / "candidate_gate_calibration"
        / "candidate_gate_calibration_v2"
    )
    report_root.mkdir(parents=True)
    quantities = [0.05, 0.10, 0.20, 0.30, 0.50, 1.00]
    prices = [0, 1, 2, 3, 5, 10]
    rows = []
    for quantity_index, quantity in enumerate(quantities):
        for price_index, price in enumerate(prices):
            accepted = 10 * quantity_index + price_index
            rows.append(
                {
                    "quantity_gate_fraction": quantity,
                    "limit_price_gate_ticks": price,
                    "accepted_edge_count": accepted,
                    "candidate_coverage": accepted / 100.0,
                    "stability_accepted_edge_count": accepted + 1,
                    "stability_candidate_coverage": (accepted + 1) / 100.0,
                }
            )
    pd.DataFrame(rows).to_parquet(
        report_root / "candidate_gate_matrix.parquet",
        index=False,
    )
    candidate_hash = "a" * 64
    summary = {
        "schema_version": "candidate_gate_calibration_v2",
        "recommendation_status": "freezable",
        "quantity_grid": quantities,
        "price_grid": prices,
        "grid_cell_count": 36,
        "stability_checks": {"stable": True},
        "candidate_hash": candidate_hash,
        "quote_metadata_hashes": ["b" * 64],
        "quote_tick_source_identities": [
            {
                "quote_metadata_hash": "b" * 64,
                "quote_metadata_schema_version": (
                    "formal_quote_tick_metadata_v1"
                ),
                "quote_rule_sha256": "c" * 64,
                "raw_units_per_tick": "100",
                "price_unit_semantics": "normalized_quote_tick_v1",
                "source_pair_schema_version": "pair_candidates_v4",
                "source_pair_fingerprint_version": (
                    "pair_candidate_fingerprint_v4"
                ),
                "pair_candidate_fingerprint_version": (
                    "pair_candidate_fingerprint_v4"
                ),
            }
        ],
        "recommended_quantity_gate_fraction": 0.20,
        "recommended_limit_price_gate_ticks": 2,
        "price_cage_stratification": {
            "schema_version": "price_cage_stratification_v1",
            "status": "complete",
            "all_strata_conserved": True,
            "replacement_old_tick_distance_histogram": {"1": 5},
            "strata": [{"conserved": True}],
        },
    }
    report_root.joinpath("candidate_gate_summary.json").write_text(
        json.dumps(summary),
        encoding="utf-8",
    )
    report_root.joinpath("candidate_gate_report.md").write_text(
        "# report\n",
        encoding="utf-8",
    )
    report_root.joinpath("kernel_scale_summary.json").write_text(
        json.dumps(
            {
                "schema_version": "formal_kernel_scales_intraday_gate_v2",
                "candidate_hash": candidate_hash,
                "quantity_gate_fraction": 0.20,
                "limit_price_gate_ticks": 2,
            }
        ),
        encoding="utf-8",
    )
    report_root.joinpath("kernel_scale_report.md").write_text(
        "# scales\n",
        encoding="utf-8",
    )
    return report_root


def test_candidate_gate_report_evidence_requires_complete_freezable_grid(
    tmp_path: Path,
) -> None:
    module = _module()
    report_root = _write_candidate_gate_report(tmp_path)

    evidence, failures = module._candidate_gate_report_evidence(tmp_path)

    assert failures == []
    assert evidence["status"] == "passed"
    assert evidence["matrix_grid_cell_count"] == 36
    assert evidence["price_cage_stratification"]["status"] == "complete"

    summary_path = report_root / "candidate_gate_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary["price_cage_stratification"][
        "replacement_old_tick_distance_histogram"
    ]["1"] = 0
    summary_path.write_text(json.dumps(summary), encoding="utf-8")

    evidence, failures = module._candidate_gate_report_evidence(tmp_path)

    assert evidence["status"] == "failed"
    assert "candidate_gate_one_tick_candidate_missing" in failures


def test_calibration_v3_funnel_uses_real_upstream_counters() -> None:
    module = _module()
    telemetry = _calibration_telemetry()
    sinks = module._aggregate_sink_telemetry(telemetry)

    funnel, failures = module._calibration_v3_funnel(telemetry, sinks)

    assert failures == []
    assert funnel["contract"] == "fixed_policy_calibration_v1"
    assert funnel["raw_enumerated_pair_count"] == 1000
    assert funnel["overlap_checked_count"] == 250
    assert funnel["overlap_rejected_count"] == 10
    assert funnel["candidate_accepted_count"] == 240
    assert funnel["gate_calibration_sink_consumed_rows"] == 240
    assert funnel["calibration_sink_consumed_rows"] == 240
    assert funnel["summary_sink_consumed_rows"] == 240
    assert funnel["upstream_conserved"] is True
    assert funnel["candidate_conserved"] is True
    assert funnel["all_sink_rows_conserved"] is True


def test_nonzero_candidates_cannot_have_zero_calibration_funnel() -> None:
    module = _module()
    telemetry = _calibration_telemetry()
    telemetry[0]["pair_candidate_raw_pair_count"] = 0
    sinks = module._aggregate_sink_telemetry(telemetry)

    funnel, failures = module._calibration_v3_funnel(telemetry, sinks)

    assert funnel["candidate_rows"] == 240
    assert funnel["raw_enumerated_pair_count"] == 0
    assert "nonzero_candidates_with_zero_raw_funnel" in failures


def test_evaluation_funnel_uses_reported_sink_inventory() -> None:
    module = _module()
    telemetry = _calibration_telemetry()
    row = telemetry[0]
    row["pair_sink_telemetry"] = {
        "summary": {"instance_count": 3, "consume_rows": 240}
    }
    row["pair_candidate_funnel"]["contract"] = "fixed_policy_evaluation_v1"
    row["pair_candidate_funnel"]["required_sinks"] = ["summary"]
    row["pair_candidate_funnel"]["sink_consumed_rows"] = {"summary": 240}
    sinks = module._aggregate_sink_telemetry(telemetry)

    funnel, failures = module._calibration_v3_funnel(
        telemetry,
        sinks,
        calibration_sweep_only=False,
    )

    assert failures == []
    assert funnel["contract"] == "fixed_policy_evaluation_v1"
    assert funnel["required_sinks"] == ["summary"]
    assert funnel["sink_consumed_rows"] == {"summary": 240}


def test_expected_available_and_no_evidence_universe_contract() -> None:
    module = _module()
    telemetry = _calibration_telemetry()
    progress = [
        {"date": "2026-03-25", **row}
        for row in telemetry[0]["stock_day_phase_rows"]
    ]

    universe, failures = module._stock_universe_contract(
        telemetry,
        progress,
    )

    assert failures == []
    assert universe == {
        "expected_stock_count": 3,
        "available_stock_count": 2,
        "no_evidence_stock_count": 1,
        "stock_day_progress_count": 3,
        "stock_day_progress_unique_count": 3,
    }


def test_full_expected_universe_keeps_five_no_evidence_stocks() -> None:
    module = _module()
    no_evidence = {"000908", "002231", "300344", "300992", "301309"}
    available = [
        f"{value:06d}"
        for value in range(1, 2881)
        if f"{value:06d}" not in no_evidence
    ]
    while len(available) < 2880:
        candidate = f"{400000 + len(available):06d}"
        if candidate not in no_evidence:
            available.append(candidate)
    expected = sorted([*available, *no_evidence])
    telemetry = [
        {
            "date": "2026-03-25",
            "expected_codes": expected,
            "available_codes": available,
            "no_evidence_codes": sorted(no_evidence),
            "expected_stock_count": 2885,
            "available_stock_count": 2880,
            "no_evidence_stock_count": 5,
            "stock_day_progress_count": 2885,
        }
    ]
    progress = [
        {"date": "2026-03-25", "code": code}
        for code in expected
    ]

    universe, failures = module._stock_universe_contract(
        telemetry,
        progress,
    )

    assert failures == []
    assert universe == {
        "expected_stock_count": 2885,
        "available_stock_count": 2880,
        "no_evidence_stock_count": 5,
        "stock_day_progress_count": 2885,
        "stock_day_progress_unique_count": 2885,
    }


def test_stock_progress_duplicate_identity_fails_closed() -> None:
    module = _module()
    telemetry = _calibration_telemetry()
    progress = [
        {"date": "2026-03-25", **row}
        for row in telemetry[0]["stock_day_phase_rows"]
    ]
    progress.append(dict(progress[0]))

    _universe, failures = module._stock_universe_contract(
        telemetry,
        progress,
    )

    assert "stock_progress_identity_not_unique" in failures


def test_day_bucket_gate_rows_reconcile_with_candidate_rows(
    tmp_path: Path,
) -> None:
    module = _module()
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "components": [
                    {
                        "name": "gate_calibration_candidates__000",
                        "row_count": 100,
                    },
                    {
                        "name": "gate_calibration_candidates__001",
                        "row_count": 140,
                    },
                    {
                        "name": "calibration_sufficient__000",
                        "row_count": 12,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    telemetry = [
        {
            "date": "2026-03-25",
            "pair_candidate_rows": 240,
            "derived_bucket_count": 2,
            "derived_day_bucket_manifest": str(manifest_path),
            "derived_day_bucket_component_count": 3,
            "derived_day_bucket_row_count": 252,
        }
    ]

    evidence, failures = module._day_bucket_reconciliation(telemetry)

    assert failures == []
    assert evidence[0]["gate_candidate_row_count"] == 240
    assert evidence[0]["candidate_rows"] == 240
    assert evidence[0]["conserved"] is True


def test_candidate_and_replacement_identity_hashes_are_recomputed() -> None:
    module = _module()
    fingerprints = {"000001": "abc", "000002": "def"}
    replacement_ids = {
        "000001": {"count": 2, "hash": "123"},
        "000002": {"count": 0, "hash": "456"},
    }
    telemetry = [
        {
            "date": "2026-03-25",
            "pair_candidate_logical_fingerprints": fingerprints,
            "pair_candidate_logical_fingerprints_hash": (
                module._canonical_sha256(fingerprints)
            ),
            "pair_candidate_replacement_order_ids": replacement_ids,
            "pair_candidate_replacement_order_ids_hash": (
                module._canonical_sha256(replacement_ids)
            ),
        }
    ]

    assert module._candidate_identity_failures(telemetry) == []
    telemetry[0]["pair_candidate_replacement_order_ids_hash"] = "0" * 64
    assert module._candidate_identity_failures(telemetry) == [
        "replacement_id_hash_mismatch:2026-03-25"
    ]


def test_candidate_hash_validation_requires_sha256_not_git_sha() -> None:
    module = _module()

    assert module.SHA_PATTERN.fullmatch("a" * 40)
    assert not module.SHA_PATTERN.fullmatch("a" * 64)
    assert module.SHA256_PATTERN.fullmatch("a" * 64)
    assert not module.SHA256_PATTERN.fullmatch("a" * 40)
    assert not module.SHA256_PATTERN.fullmatch("g" * 64)


def test_empty_hot_scratch_directories_are_not_reported_as_empty(
    tmp_path: Path,
) -> None:
    module = _module()
    hot = tmp_path / "hot"
    (hot / "derived" / "scheduler-progress").mkdir(parents=True)

    assert module._tree_usage(hot) == {"files": 0, "bytes": 0}
    assert module._tree_is_empty(hot) is False


def _common(tmp_path: Path) -> tuple[list[str], Path]:
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    output = tmp_path / "output"
    output.mkdir()
    (output / ".launcher-owned").write_text(revision + "\n", encoding="utf-8")
    persistent = tmp_path / "persistent"
    hot = tmp_path / "hot"
    persistent.mkdir()
    hot.mkdir()
    argv = [
        "bash",
        "scripts/run_intraday_feasibility_server_task.sh",
        "--no-resume",
    ]
    common = [
        "--task",
        "canary_select",
        "--business-revision",
        revision,
        "--output-root",
        str(output),
        "--persistent-scratch-root",
        str(persistent),
        "--hot-scratch-root",
        str(hot),
        "--study-config",
        str(STUDY),
        "--start",
        "2026-03-25",
        "--end",
        "2026-03-25",
        "--mode",
        "sufficient_stream",
        "--build-labels",
        "false",
        "--canary-manifest",
        "",
        "--frozen-parameters-root",
        "",
        "--task-argv-json",
        json.dumps(argv),
    ]
    return common, output


def test_run_manifest_records_version_bound_runtime_cache(
    tmp_path: Path,
) -> None:
    common, output = _common(tmp_path)
    revision = common[common.index("--business-revision") + 1]
    runtime_cache = tmp_path / "runtime-cache"
    (runtime_cache / "repo").mkdir(parents=True)
    (runtime_cache / "site-packages").mkdir()
    (runtime_cache / "REVISION").write_text(
        revision + "\n",
        encoding="utf-8",
    )
    (runtime_cache / "TREE").write_text("f" * 40 + "\n", encoding="utf-8")
    (runtime_cache / "READY").write_text("ready\n", encoding="utf-8")
    run_manifest = output / "RUN_MANIFEST.json"

    subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--write-run-manifest",
            *common,
            "--runtime-cache-root",
            str(runtime_cache),
            "--json-output",
            str(run_manifest),
        ],
        cwd=REPO_ROOT,
        check=True,
    )

    payload = json.loads(run_manifest.read_text(encoding="utf-8"))
    assert payload["runtime_cache"]["root"] == str(runtime_cache.resolve())
    assert payload["runtime_cache"]["revision"] == revision
    assert payload["runtime_cache"]["tree"] == "f" * 40
    assert payload["runtime_cache"]["ready"] is True


def test_result_builder_is_fail_closed_and_records_guard_resources(
    tmp_path: Path,
) -> None:
    common, output = _common(tmp_path)
    run_manifest = output / "RUN_MANIFEST.json"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--write-run-manifest",
            *common,
            "--json-output",
            str(run_manifest),
        ],
        cwd=REPO_ROOT,
        check=True,
    )
    guard_manifest = tmp_path / "guard.json"
    guard_manifest.write_text(
        json.dumps(
            {
                "exit_code": 0,
                "killed_by_guard": False,
                "watchdog": {"triggered": False, "enabled": True},
                "scope": {"events_delta": {"oom": 0, "oom_kill": 0}},
                "parent_slice": {"events_delta": {"oom_kill": 0}},
                "resource_usage": {
                    "wall_seconds": 12.5,
                    "cpu_usage_seconds": 20.0,
                    "memory_peak_bytes": 1234,
                    "swap_peak_bytes": 0,
                    "io_read_bytes": 50,
                    "io_write_bytes": 60,
                },
            }
        ),
        encoding="utf-8",
    )
    pointer = output / "guards" / "formal.manifest_path"
    pointer.parent.mkdir()
    pointer.write_text(str(guard_manifest), encoding="utf-8")
    result = output / "INTRADAY_FEASIBILITY_RESULT.json"
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--finalize",
            *common,
            "--guard-pointer",
            str(pointer),
            "--business-exit-code",
            "0",
            "--start-epoch",
            "1",
            "--json-output",
            str(result),
        ],
        cwd=REPO_ROOT,
    )
    assert completed.returncode == 0
    payload = json.loads(result.read_text(encoding="utf-8"))
    assert payload["status"] == "completed"
    assert payload["business_status"] == "completed"
    assert payload["acceptance_status"] == "passed"
    assert payload["acceptance_failures"] == []
    assert payload["resource_usage"]["memory_peak_bytes"] == 1234
    assert payload["guard"]["manifest_sha256"]
    assert payload["run_contract"]["pair_candidate_window_events"] is None
    assert payload["pair_funnel"]["pair_candidate_segment_rejected_count"] == 0
    assert (
        payload["pair_funnel"]["pair_candidate_missing_segment_rejected_count"]
        == 0
    )
    assert payload["placebo_absence"]["confirmed"] is True
    assert (output / "performance" / "resource_samples.jsonl").is_file()

    failed = output / "FAILED.json"
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--finalize",
            *common,
            "--guard-pointer",
            str(pointer),
            "--business-exit-code",
            "7",
            "--start-epoch",
            "1",
            "--json-output",
            str(failed),
        ],
        cwd=REPO_ROOT,
    )
    assert completed.returncode == 1
    assert json.loads(failed.read_text(encoding="utf-8"))["status"] == "failed"
