from __future__ import annotations

import importlib.util
import gzip
import hashlib
import json
from pathlib import Path
import sys

import pandas as pd
import pytest

from algobench.paths import (
    formal_label_shard_manifest_path,
    formal_label_shard_path,
    formal_panel_shard_path,
    formal_panel_telemetry_path,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
DAY = "2024-01-02"
WINDOW_TOKEN = "win_0930_1030"
FACTOR_COLUMN = (
    "synthetic__mkt_szse__win_0930_1030__clock_na__scale_na__seq_na__"
    "match_na__calib_na__decomp_raw__params_set01__score_v1__count"
)
EXCLUDED_COLUMN = (
    "nonrandom_repost__mkt_szse__win_0930_1030__clock_hybrid__scale_mid__"
    "seq_both__match_local_best__calib_placebo__decomp_raw__params_set48__"
    "score_v1__count"
)


def _load_script():
    path = REPO_ROOT / "scripts" / "compare_formal_window_outputs.py"
    spec = importlib.util.spec_from_file_location(
        "compare_formal_window_outputs_test", path
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_day_bucket_scientific_inventory_preserves_stock_content_across_storage_layouts(tmp_path):
    from test_formal_day_buckets import _fragments
    from algobench.formal_day_buckets import merge_day_fragments, formal_day_bucket_root
    module = _load_script()
    evidence = []
    for count in (1, 2):
        root, scratch = tmp_path / str(count), tmp_path / (str(count)+"-scratch")
        fragments = [fragment for code in ("000001", "000002")
            for fragment in _fragments(scratch, "scientific", code)]
        merge_day_fragments(fragments, output_root=root, scratch_root=scratch,
            date=DAY, bucket_count=count, window_token=WINDOW_TOKEN)
        path = formal_day_bucket_root(root, DAY, window_token=WINDOW_TOKEN) / "manifest.json"
        payload = json.loads(path.read_text())
        artifact = module._artifact_evidence(root, date=DAY, window_token=WINDOW_TOKEN,
            directory_names=("derived_day_buckets",), kind_tokens=("calibration",))
        path.unlink()
        direct = module._artifact_evidence(root, date=DAY, window_token=WINDOW_TOKEN,
            directory_names=("derived_day_buckets",), kind_tokens=("calibration",),
            explicit_manifests=(path,), manifest_reader=lambda requested: payload)
        assert direct == artifact
        evidence.append(direct)
        payload["metadata"]["entries"]["calibration_sufficient"]["000001"]["logical_fingerprint"] = "changed"
        assert module._artifact_evidence(root, date=DAY, window_token=WINDOW_TOKEN,
            directory_names=("derived_day_buckets",), kind_tokens=("calibration",),
            explicit_manifests=(path,), manifest_reader=lambda requested: payload) != direct
    assert evidence[0] == evidence[1]


def test_raw_bank_inventory_compares_all_registered_columns():
    module = _load_script()
    registry = REPO_ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"
    inventory = module.study_exclusion_inventory(registry, window_token="win_0930_0935")
    assert inventory["formal_columns"] == []
    assert len(inventory["expected_factor_columns"]) == 288


def test_evidence_uses_verified_panel_reader_when_mount_metadata_is_absent(tmp_path):
    import pandas as pd
    module = _load_script()
    _write_fixture(tmp_path)
    expected = module.collect_evidence(tmp_path, date=DAY, window_token=WINDOW_TOKEN)
    path = formal_panel_shard_path(tmp_path, DAY, window_token=WINDOW_TOKEN)
    frame = pd.read_parquet(path)
    path.unlink()
    calls = []
    def read_panel(requested):
        assert requested == path
        calls.append(requested)
        return frame
    actual = module.collect_evidence(tmp_path, date=DAY, window_token=WINDOW_TOKEN, panel_reader=read_panel)
    assert calls == [path]
    for key in ("exactness", "candidate_hash", "replacement_ids", "calibration", "label_boundary_counts"):
        assert actual[key] == expected[key]
    telemetry = json.loads(formal_panel_telemetry_path(tmp_path, DAY, window_token=WINDOW_TOKEN).read_text())
    stocks = module.collect_stock_evidence(tmp_path, date=DAY, window_token=WINDOW_TOKEN, telemetry=telemetry)
    assert stocks == {key: expected[key] for key in ("exactness", "calibration")}


def test_evidence_reads_hash_bound_compressed_day_manifest(tmp_path: Path):
    module = _load_script()
    _write_fixture(tmp_path)
    expected = module.collect_evidence(tmp_path, date=DAY, window_token=WINDOW_TOKEN)
    plain = formal_panel_telemetry_path(tmp_path, DAY, window_token=WINDOW_TOKEN)
    compressed = plain.with_suffix(".json.gz")
    compressed.write_bytes(gzip.compress(plain.read_bytes()))
    plain.unlink()
    record = {"date": DAY, "manifest_reference": {
        "path": str(compressed), "compression": "gzip",
        "sha256": hashlib.sha256(compressed.read_bytes()).hexdigest(),
    }}
    actual = module.collect_evidence(tmp_path, date=DAY, window_token=WINDOW_TOKEN,
                                     telemetry_record=record)
    for key in ("exactness", "candidate_hash", "replacement_ids", "calibration", "label_boundary_counts"):
        assert actual[key] == expected[key]
    compressed.write_bytes(gzip.compress(json.dumps({"date": DAY}).encode()))
    with pytest.raises(ValueError, match="manifest hash"):
        module.collect_evidence(tmp_path, date=DAY, window_token=WINDOW_TOKEN,
                                telemetry_record=record)


def test_evidence_requires_the_requested_day_manifest(tmp_path: Path):
    module = _load_script()
    _write_fixture(tmp_path)
    with pytest.raises(ValueError, match="requested date"):
        module.collect_evidence(tmp_path, date=DAY, window_token=WINDOW_TOKEN,
                                telemetry_record={"date": "2024-01-03"})


def test_staged_manifest_retains_its_durable_path_structure(tmp_path: Path):
    from algobench.formal_panel import resolve_day_manifest
    module = _load_script()
    root = tmp_path / "durable"
    _write_fixture(root)
    path = formal_panel_telemetry_path(root, DAY, window_token=WINDOW_TOKEN)
    record = {"date": DAY, "manifest_reference": {
        "path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}}
    expected = module.collect_evidence(root, date=DAY, window_token=WINDOW_TOKEN, telemetry_record=record)
    staged = tmp_path / "local-staged.json"
    staged.write_bytes(path.read_bytes())
    path.unlink()
    def reader(bound):
        return resolve_day_manifest({**bound, "manifest_reference": {**bound["manifest_reference"], "path": str(staged)}})
    actual = module.collect_evidence(root, date=DAY, window_token=WINDOW_TOKEN,
        telemetry_record=record, manifest_reader=reader)
    assert actual == expected
    staged.write_text("{}")
    with pytest.raises(ValueError, match="manifest hash"):
        module.collect_evidence(root, date=DAY, window_token=WINDOW_TOKEN,
            telemetry_record=record, manifest_reader=reader)


def _write_fixture(
    root: Path,
    *,
    factor_value: float = 0.5,
    excluded_value: float = 0.5,
    daily_compute_seconds: float = 1.0,
) -> None:
    panel = pd.DataFrame(
        {
            "date": [DAY, DAY],
            "code": ["000001", "300001"],
            FACTOR_COLUMN: [factor_value, 0.25],
            EXCLUDED_COLUMN: [excluded_value, 0.75],
            "factor_window_id": ["open1h_v1", "open1h_v1"],
            "factor_window_token": [WINDOW_TOKEN, WINDOW_TOKEN],
            "factor_window_spec_hash": ["new-metadata", "new-metadata"],
        }
    )
    panel_path = formal_panel_shard_path(root, DAY, window_token=WINDOW_TOKEN)
    panel_path.parent.mkdir(parents=True, exist_ok=True)
    panel.to_parquet(panel_path, index=False)
    telemetry = {
        "date": DAY,
        "factor_status_counts": {
            "synthetic": {"computed": 2},
            "f48_default_v1": {"computed": 2},
        },
        "computed_specification_count": 4,
        "skipped_specification_count": 0,
        "pending_calibration_specification_count": 0,
        "formal_columns": [FACTOR_COLUMN, EXCLUDED_COLUMN],
        "pair_candidate_rows": 4,
        "pair_candidate_raw_pair_count": 8,
        "pair_candidate_basic_rejected_count": 2,
        "pair_candidate_overlap_checked_count": 6,
        "pair_candidate_accepted_pair_count": 4,
        "pair_candidate_replacement_order_id_count": 2,
        "pair_candidate_replacement_order_ids": [
            {"code": "000001", "count": 1, "hash": "ids-a"},
            {"code": "300001", "count": 1, "hash": "ids-b"},
        ],
        "pair_candidate_replacement_order_ids_hash": "ids-all",
        "provider": "Apache Doris",
        "database": "l2",
        "source_gateway": "lv2_snapshot_workspace/src/snapshot/io.py",
        "l2_query_status": "success",
        "l2_queries_per_table": {"order": 1, "trade": 1, "cancel": 1},
        "l2_query_count": 3,
        "l2_data_time_upper_bound": f"{DAY} 10:30:00",
        "l2_table_parallelism": 3,
        "l2_replay_count": 0,
        "timing_seconds": {"daily_compute": daily_compute_seconds},
        "resource_configuration": {"compute_workers": 2},
        "max_compute_tasks_in_flight_observed": 2,
        "max_busy_workers_observed": 2,
        "stock_day_factor_timing_seconds": {},
        "stock_day_phase_timing_seconds": {},
        "scheduler_phase_timing_seconds": {},
    }
    telemetry_path = formal_panel_telemetry_path(
        root, DAY, window_token=WINDOW_TOKEN
    )
    telemetry_path.write_text(json.dumps(telemetry), encoding="utf-8")

    manifests = {
        root
        / "pair_candidates"
        / "pair_candidates_v2"
        / WINDOW_TOKEN
        / "code=000001"
        / f"date={DAY}"
        / "manifest.json": {
            "artifact_schema_version": "pair_candidates_v2",
            "metadata": {"date": DAY, "code": "000001"},
        },
        root
        / "calibration_pair_sufficient"
        / "calibration_pair_sufficient_v1"
        / WINDOW_TOKEN
        / "code=000001"
        / f"date={DAY}"
        / "manifest.json": {
            "artifact_schema_version": "calibration_pair_sufficient_v1",
            "metadata": {
                "date": DAY,
                "code": "000001",
                "candidate_hash": "candidate-hash",
                "training_rows_before_qty": 4,
                "training_rows_after_qty": 3,
                "dropped_nontraining_rows": 0,
            },
        },
        root
        / "placebo_sufficient"
        / "placebo_sufficient_v1"
        / WINDOW_TOKEN
        / "code=000001"
        / f"date={DAY}"
        / "manifest.json": {
            "artifact_schema_version": "placebo_sufficient_v1",
            "metadata": {
                "date": DAY,
                "code": "000001",
                "fingerprint": "placebo-hash",
                "anchor_rows": 2,
                "order_rows": 3,
                "return_labels_read": False,
            },
        },
    }
    for path, payload in manifests.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    label_path = formal_label_shard_path(root, DAY)
    label_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "date": [DAY, DAY],
            "code": ["000001", "300001"],
            "ret_d2_open_from_d1_1030_close": [0.1, 0.2],
        }
    ).to_parquet(label_path, index=False)
    formal_label_shard_manifest_path(root, DAY).write_text(
        json.dumps(
            {
                "date": DAY,
                "label_family_id": "formal9_d1_1030_v1",
                "output_rows": 2,
                "valid_label_counts": {"ret_d2_open_from_d1_1030_close": 2},
            }
        ),
        encoding="utf-8",
    )


def test_comparison_reports_every_required_correctness_category(tmp_path: Path):
    module = _load_script()
    legacy = tmp_path / "legacy"
    candidate = tmp_path / "candidate"
    _write_fixture(legacy, daily_compute_seconds=1.0)
    _write_fixture(
        candidate,
        excluded_value=0.99,
        daily_compute_seconds=9.0,
    )

    report = module.compare_outputs(legacy, candidate, date=DAY)

    assert report["correctness_difference_count"] == 0
    for name in (
        "panel_values",
        "funnel",
        "candidate_hash",
        "replacement_ids",
        "calibration",
        "query_identity",
        "path_structure",
        "label_boundary_counts",
    ):
        assert report[name]["difference_count"] == 0
    assert (
        report["performance_observations"]["legacy"]
        != report["performance_observations"]["candidate"]
    )
    assert "status" not in report["performance_observations"]
    assert report["study_exclusions"]["base_factor_ids"] == [
        "f08",
        "f09",
        "f48",
        "f49",
        "f50",
        "f53",
    ]
    assert len(report["study_exclusions"]["record_ids"]) == 12
    assert EXCLUDED_COLUMN not in report["panel_values"]["legacy"][
        "business_columns"
    ]
    assert "f48_default_v1" not in report["funnel"]["legacy"][
        "factor_status_counts"
    ]


def test_comparison_returns_nonzero_for_a_business_value_change(tmp_path: Path):
    module = _load_script()
    legacy = tmp_path / "legacy"
    candidate = tmp_path / "candidate"
    report_path = tmp_path / "comparison.json"
    _write_fixture(legacy, factor_value=0.5)
    _write_fixture(candidate, factor_value=0.75)

    exit_code = module.main(
        [
            "--legacy-root",
            str(legacy),
            "--candidate-root",
            str(candidate),
            "--date",
            DAY,
            "--json-output",
            str(report_path),
        ]
    )

    assert exit_code == 1
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["correctness_difference_count"] == 1
    assert report["panel_values"]["difference_count"] == 1
