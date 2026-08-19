from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pandas as pd

from algobench.ml.artifacts import atomic_write_json, sha256_file


ROOT = Path(__file__).resolve().parents[3]


def _controller():
    path = ROOT / "scripts/run_intraday_ml_full_lifecycle_controller.py"
    spec = importlib.util.spec_from_file_location("full_lifecycle_controller_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_design_schema_adapter_is_audited_as_operational_not_scientific() -> None:
    module = _controller()
    path = "scripts/build_intraday_ml_design_selection.py"
    assert path in module.OVERLAY_OPERATIONAL_SCHEMA_PATHS
    assert path not in module.OVERLAY_RELEVANT_SCIENTIFIC_PATHS


def test_controller_has_no_bridge_capability_execution_path() -> None:
    source = (ROOT / "scripts/run_intraday_ml_full_lifecycle_controller.py").read_text(
        encoding="utf-8"
    )
    assert 'role="bridge"' not in source
    assert '"bridge_features"' not in source
    assert '"bridge_labels"' not in source
    assert '"bridge_access_review"' not in source


def test_prelabel_final_evaluation_failure_can_be_recovered_once(tmp_path: Path) -> None:
    module = _controller()
    output = tmp_path / "run/output"
    output.mkdir(parents=True)
    failure = output / "LIFECYCLE_STAGE_FAILURE.json"
    atomic_write_json(failure, {"status": "failed"})
    assert module._assert_failed_final_evaluations_are_premetric(({
        "status": "failed", "result_path": str(failure),
    },)) == 0
    (output / "final_access_log.jsonl").write_text("{}\n", encoding="utf-8")
    assert module._assert_failed_final_evaluations_are_premetric(({
        "status": "failed", "result_path": str(failure),
    },)) == 1
    (output / "evaluation").mkdir()
    (output / "evaluation/FINAL_DAILY_RANKIC.parquet").write_bytes(b"metric")
    import pytest
    with pytest.raises(module.ContractError, match="metric output"):
        module._assert_failed_final_evaluations_are_premetric(({
            "status": "failed", "result_path": str(failure),
        },))


def test_prediction_audit_resolves_sandbox_paths_and_seals_complete_dates(
    tmp_path: Path,
) -> None:
    module = _controller()
    output = tmp_path / "run/output"
    predictions = output / "predictions"
    predictions.mkdir(parents=True)
    dates = [
        value.strftime("%Y-%m-%d")
        for value in pd.bdate_range("2026-04-01", "2026-06-30")[:55]
    ]
    accepted_dates = [
        value.strftime("%Y-%m-%d")
        for value in pd.bdate_range("2026-04-01", "2026-06-30")[:60]
    ]
    pipeline = pd.DataFrame({
        "date": dates, "code": ["000001"] * 55,
        "pipeline_id": ["p1"] * 55, "continuous_score": range(55),
        "prediction_valid": [True] * 55,
        "design_freeze_hash": ["f" * 64] * 55,
    })
    pipeline_path = predictions / "p1.parquet"
    pipeline.to_parquet(pipeline_path, index=False)
    factors_path = predictions / "SIGNED_SINGLE_FACTOR_SCORES.parquet"
    pd.DataFrame({
        "date": dates, "code": ["000001"] * 55, "factor": range(55),
    }).to_parquet(factors_path, index=False)
    freeze = tmp_path / "freeze.json"
    atomic_write_json(freeze, {
        "freeze_sha256": "f" * 64, "final_pipelines": ["p1"],
    })
    dataset = tmp_path / "dataset.json"
    atomic_write_json(dataset, {"accepted_dates": accepted_dates})
    atomic_write_json(output / "SEALED_PREDICTIONS.json", {
        "freeze_sha256": "f" * 64, "logical_sha256": "s" * 64,
        "pipelines": [{
            "pipeline_id": "p1", "path": "/work/output/predictions/p1.parquet",
            "sha256": sha256_file(pipeline_path),
        }],
        "auxiliary_artifacts": [{
            "role": "signed_single_factor_scores",
            "path": "/work/output/predictions/SIGNED_SINGLE_FACTOR_SCORES.parquet",
            "sha256": sha256_file(factors_path),
        }],
    })
    audit = output / "PREDICTION_IMMUTABILITY_AUDIT.json"
    sealed = module._audit_and_seal_predictions(
        output=output, freeze_path=freeze, dataset_manifest=dataset,
        audit_path=audit,
    )
    assert sealed["logical_sha256"] == "s" * 64
    payload = json.loads(audit.read_text(encoding="utf-8"))
    assert payload["status"] == "pass"
    assert payload["pipeline_count"] == 1
    assert payload["final_date_count"] == 55
    assert [item["row_count"] for item in payload["files"]] == [55, 55]
