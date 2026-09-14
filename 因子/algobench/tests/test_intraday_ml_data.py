from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.formal_preregister_loader import load_count_proxy_registry
from algobench.ml.contracts import ContractError
from algobench.ml.data import (
    LABEL_FAMILY,
    RETURN_COLUMN,
    build_raw_development_dataset,
    join_development_day,
    preflight_source,
    read_development_label_day,
    read_factor_day,
    read_raw_bank_factor_day,
    validate_unique_keys,
)


REPO = Path(__file__).resolve().parents[3]
REGISTRY_PATH = REPO / "PLAN/factor_preregister_intraday_open5m_count_proxy_v2.yaml"
RAW_BANK_REGISTRY_PATH = REPO / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _source_fixture(root: Path) -> Path:
    registry = load_count_proxy_registry(REGISTRY_PATH)
    validations = {key: True for key in (
        "date_contract_matches", "evaluation_complete", "evaluation_guard_success",
        "factor_contract_matches", "factor_ids_match_registry", "fixed_10pct_quantity_gate_bound",
        "forbidden_pair_artifacts_absent", "formal_guard_success", "frozen_gate_bundle_hash_matches",
        "oom_events_clear", "quantity_gate_observed_rejecting_pairs", "registry_hash_matches",
        "revision_matches", "watchdogs_clear",
    )}
    _write_json(root / "FORMAL_STUDY_RESULT.json", {
        "schema_version": "open5m-count-proxy-study-result-v3", "status": "complete",
        "revision": "1" * 40, "start": "2025-01-02", "end": "2026-06-30",
        "factor_contract": {"formal_candidates": 490, "diagnostics": 5, "total_columns": 495},
        "validations": validations,
    })
    dates = ["2026-03-20", "2026-03-30"]
    _write_json(root / "run/history_contract/INTERVAL_CONTRACT.json", {
        "status": "accepted", "requested_start": "2025-01-02", "requested_end": "2026-06-30",
        "calibration_exclusion": {"start": "2026-03-23", "end": "2026-03-27"},
        "trading_dates": dates, "trading_date_count": 2,
        "registry": {"sha256": _sha(REGISTRY_PATH)},
    })
    blocks = [registry.factor_ids[index:index + 64] for index in range(0, 495, 64)]
    for value in dates:
        date_root = root / f"output/panel_win0930_0935/factor_blocks/date={value}"
        generation = "fixturegen001"
        components = []
        metadata_blocks = []
        codes = ["000001", "000002"]
        for index, factor_ids in enumerate(blocks):
            frame = pd.DataFrame({"date": [value, value], "code": codes})
            for offset, factor_id in enumerate(factor_ids):
                frame[factor_id] = [float(index + offset), float(index + offset + 1)]
            name = f"block_{index:03d}.parquet"
            path = date_root / "generations" / generation / name
            path.parent.mkdir(parents=True, exist_ok=True)
            frame.to_parquet(path, index=False)
            components.append({"name": f"block_{index:03d}", "relative_path": name, "row_count": 2, "byte_size": path.stat().st_size, "logical_fingerprint": "x"})
            metadata_blocks.append({"block_id": f"block_{index:03d}", "factor_count": len(factor_ids), "factor_ids": list(factor_ids), "sha256": "x"})
        _write_json(date_root / "manifest.json", {
            "artifact_schema_version": "open5m_factor_blocks_v2", "commit_schema_version": "formal_artifact_commit_v1",
            "generation_id": generation, "metadata": {"block_count": 8, "blocks": metadata_blocks},
            "components": components,
        })
        label_root = root / f"output/intraday_labels/{LABEL_FAMILY}/shards"
        label_root.mkdir(parents=True, exist_ok=True)
        labels = pd.DataFrame({"date": [value, value], "code": codes, RETURN_COLUMN: [0.01, -0.02]})
        parquet_path = label_root / f"date={value}.parquet"
        labels.to_parquet(parquet_path, index=False)
        _write_json(label_root / f"date={value}.manifest.json", {
            "status": "success", "label_family_id": LABEL_FAMILY, "return_columns": [RETURN_COLUMN],
            "output_rows": 2, "parquet_sha256": _sha(parquet_path),
        })
    return root


def test_source_preflight_and_total127_projection(tmp_path: Path) -> None:
    root = _source_fixture(tmp_path / "source")
    evidence = preflight_source(root, REGISTRY_PATH, expected_date_count=2)
    assert len(evidence.selected_factor_ids) == 127
    assert evidence.accepted_dates == ("2026-03-20", "2026-03-30")
    assert evidence.label_rows_by_development_date == {"2026-03-20": 2}
    day = read_factor_day(root, "2026-03-20", evidence.selected_factor_ids)
    assert list(day.columns[2:]) == list(evidence.selected_factor_ids)
    assert day.shape == (2, 129)


def test_raw_bank_reader_uses_wide_panel_without_weakening_legacy_protocol(tmp_path: Path) -> None:
    from algobench.paths import formal_panel_shard_path

    registry = load_count_proxy_registry(RAW_BANK_REGISTRY_PATH)
    selected = (*registry.formal_factor_ids[:2], *registry.diagnostic_factor_ids)
    path = formal_panel_shard_path(tmp_path, "2024-01-02")
    path.parent.mkdir(parents=True)
    frame = pd.DataFrame({
        "date": ["2024-01-02", "2024-01-02"], "code": ["000001", "000002"],
        **{
            factor_id: [float(index), np.nan if index == 0 else float(index + 1)]
            for index, factor_id in enumerate(selected)
        },
    })
    frame.to_parquet(path, index=False)
    observed = read_raw_bank_factor_day(
        tmp_path, "2024-01-02", selected,
        registry_path=RAW_BANK_REGISTRY_PATH,
        expected_panel_sha256=_sha(path),
    )
    pd.testing.assert_frame_equal(observed, frame, check_exact=True)
    with pytest.raises(ContractError, match="hash differs"):
        read_raw_bank_factor_day(
            tmp_path, "2024-01-02", selected,
            registry_path=RAW_BANK_REGISTRY_PATH,
            expected_panel_sha256="0" * 64,
        )


def test_preflight_rejects_incomplete_and_inventory_drift(tmp_path: Path) -> None:
    root = _source_fixture(tmp_path / "source")
    result_path = root / "FORMAL_STUDY_RESULT.json"
    result = json.loads(result_path.read_text())
    result["status"] = "failed"
    _write_json(result_path, result)
    with pytest.raises(ContractError, match="not complete"):
        preflight_source(root, REGISTRY_PATH, expected_date_count=2)
    result["status"] = "complete"
    _write_json(result_path, result)
    manifest_path = root / "output/panel_win0930_0935/factor_blocks/date=2026-03-20/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["metadata"]["blocks"][0]["factor_ids"][0] = "drift"
    _write_json(manifest_path, manifest)
    with pytest.raises(ContractError, match="495 factor order"):
        preflight_source(root, REGISTRY_PATH, expected_date_count=2)


def test_duplicate_key_and_join_mismatch_fail(tmp_path: Path) -> None:
    frame = pd.DataFrame({"date": ["2026-03-20", "2026-03-20"], "code": ["1", "1"]})
    with pytest.raises(ContractError, match="duplicate"):
        validate_unique_keys(frame, expected_date="2026-03-20")
    features = pd.DataFrame({"date": ["2026-03-20"], "code": ["1"], "x": [1.0]})
    labels = pd.DataFrame({"date": ["2026-03-20"], "code": ["2"], "raw_return": [0.1]})
    with pytest.raises(ContractError, match="join mismatch"):
        join_development_day(features, labels, value="2026-03-20")


def test_development_builder_cannot_open_bridge_or_final(tmp_path: Path) -> None:
    root = _source_fixture(tmp_path / "source")
    with pytest.raises(ContractError, match="cannot open"):
        read_development_label_day(root, "2026-03-30")
    with pytest.raises(ContractError, match="cannot open"):
        read_development_label_day(root, "2026-04-01")


def test_build_separates_x_development_and_sealed_pointer(tmp_path: Path) -> None:
    root = _source_fixture(tmp_path / "source")
    evidence = preflight_source(root, REGISTRY_PATH, expected_date_count=2)
    output = tmp_path / "output"
    manifest = build_raw_development_dataset(evidence, output)
    assert manifest["final_label_values_materialized"] is False
    assert manifest["raw_feature_payload_materialized"] is False
    assert len(manifest["feature_source_references"]) == 2
    assert not (output / "dataset/features_raw").exists()
    assert (output / "dataset/features_same_day_robust_z_clip10/date=2026-03-30.parquet").is_file()
    assert (output / "dataset/labels_development/date=2026-03-20.parquet").is_file()
    assert not (output / "dataset/labels_development/date=2026-03-30.parquet").exists()
    pointer = json.loads((output / "dataset/sealed_final_label_pointer_manifest.json").read_text())
    assert pointer["contains_label_values"] is False
    transformed = pd.read_parquet(output / "dataset/features_same_day_robust_z_clip10/date=2026-03-20.parquet")
    labels = pd.read_parquet(output / "dataset/labels_development/date=2026-03-20.parquet")
    assert list(transformed.columns[2:129]) == manifest["feature_ids"]
    assert {"alpha_feature_valid_count", "all_alpha_features_missing", "feature_cross_section_valid"}.issubset(transformed)
    assert {"raw_return", "target_mad_z", "label_valid", "target_cross_section_valid"}.issubset(labels)
    assert manifest["feature_transform_telemetry"]["rows"] == 2 * 127
    assert manifest["target_transform_telemetry"]["rows"] == 1
