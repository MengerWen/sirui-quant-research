from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest
import yaml

from algobench.ml.contracts import (
    ContractError,
    StepReview,
    candidate_identity,
    derive_total127_inventory,
    load_contract_bundle,
    logical_hash,
    validate_date_roles,
    validate_representation_role,
    validate_source_review,
)


REPO = Path(__file__).resolve().parents[3]
CONFIGS = REPO / "因子/algobench/configs"
REGISTRY = REPO / "PLAN/factor_preregister_intraday_open5m_count_proxy_v2.yaml"


def test_bundle_is_typed_and_stable() -> None:
    first = load_contract_bundle(CONFIGS)
    second = load_contract_bundle(CONFIGS)
    assert first.logical_hashes == second.logical_hashes
    assert len(first.logical_hashes) == 5
    assert all(len(value) == 64 for value in first.logical_hashes.values())
    assert first.numerical["numerical_contract"]["pspline_chunked_gram"] == {
        "activation": "required",
        "row_block_size": 50_000,
        "linear_system_relative_jitter": 1.0e-6,
        "prediction_compare": {"atol": 1.0e-10, "rtol": 1.0e-8},
        "coefficient_compare": {"atol": 1.0e-8, "rtol": 1.0e-7},
        "edf_compare": {"atol": 1.0e-8, "rtol": 1.0e-8},
    }


def test_unknown_root_field_and_nonfinite_fail(tmp_path: Path) -> None:
    for name in (
        "intraday_ml_open5m_total127_v1.yaml",
        "intraday_ml_candidate_tables_v2.yaml",
        "intraday_ml_numerical_algorithms_v1.yaml",
        "intraday_ml_stage_contracts_v2.yaml",
        "RF_SCREENING_CONTRACT.json",
    ):
        (tmp_path / name).write_bytes((CONFIGS / name).read_bytes())
    main = yaml.safe_load((tmp_path / "intraday_ml_open5m_total127_v1.yaml").read_text(encoding="utf-8"))
    main["surprise"] = 1
    (tmp_path / "intraday_ml_open5m_total127_v1.yaml").write_text(yaml.safe_dump(main), encoding="utf-8")
    with pytest.raises(ContractError, match="extra"):
        load_contract_bundle(tmp_path)


def test_loader_derives_only_total127() -> None:
    inventory = derive_total127_inventory(REGISTRY)
    assert len(inventory) == 127
    assert {row["projection"] for row in inventory} == {"total", "purpose_specific"}
    assert not any(str(row["logical_factor_id"]).startswith("ctrl") for row in inventory)
    counts = {layer: sum(row["layer"] == layer for row in inventory) for layer in ("L1", "L2", "L3", "L4", "L5")}
    assert counts == {"L1": 47, "L2": 4, "L3": 28, "L4": 12, "L5": 36}


def test_dates_and_representation_fail_closed() -> None:
    with pytest.raises(ContractError, match="blackout"):
        validate_date_roles(["2026-03-24"], ["train"])
    with pytest.raises(ContractError, match="request end"):
        validate_date_roles(["2026-07-01"], ["final"])
    with pytest.raises(ContractError, match="crosses roles"):
        validate_date_roles(["2026-01-02", "2026-01-02"], ["train", "validation"])
    with pytest.raises(ContractError, match="return-conditioned"):
        validate_representation_role("weighted_pls", "predictive", reads_same_day_return=True)
    with pytest.raises(ContractError, match="historical reconstruction"):
        validate_representation_role("ipca", "predictive", reads_same_day_return=True)


def _valid_review() -> dict:
    return {
        "schema_version": "intraday_ml_step_review_v1",
        "study_id": None,
        "step_id": "task_0",
        "run_id": None,
        "reviewer": "codex",
        "revision": "1" * 40,
        "input_artifacts": [{"role": "plan", "path": "PLAN/x", "sha256_or_logical_hash": "2" * 64}],
        "commands": [{"argv": ["pytest"], "exit_code": 0, "stdout_path": "out", "stderr_path": "err"}],
        "acceptance_checks": [{"check_id": "tests", "status": "pass", "evidence": "out"}],
        "unresolved_findings": [],
        "verdict": "advance",
        "reviewed_at_utc": "2026-08-11T00:00:00Z",
    }


def test_step_review_advance_and_overwrite_gate(tmp_path: Path) -> None:
    review = StepReview.from_mapping(_valid_review())
    target = tmp_path / "STEP_REVIEW.json"
    digest = review.write_new(target)
    assert len(digest) == 64
    assert StepReview.load(target).verdict == "advance"
    with pytest.raises(ContractError, match="overwrite"):
        review.write_new(target)
    invalid = _valid_review()
    invalid["acceptance_checks"][0]["status"] = "fail"
    with pytest.raises(ContractError, match="advance"):
        StepReview.from_mapping(invalid)


def test_source_review_sidecar_and_no_self_hash(tmp_path: Path) -> None:
    payload = {
        "schema_version": "intraday_ml_source_review_v1",
        "source_run_root": "/source",
        "formal_study_result_sha256": "1" * 64,
        "interval_contract_sha256": "2" * 64,
        "source_business_revision": "3" * 40,
        "source_schema_version": "open5m_factor_blocks_v2",
        "registry_sha256": "8e801248ca9fc013e2afa2c0902051bc1c038356f549e51a7a06c6e6dd2e0f01",
        "factor_manifest_logical_hash": "4" * 64,
        "label_manifest_logical_hashes": {"development": "5" * 64, "bridge": "restricted_until_freeze", "final": "restricted_until_final_evaluator"},
        "reviewer": "codex",
        "review_policy": "automatic_progression_v1",
        "reviewed_at_utc": "2026-08-11T00:00:00Z",
        "verdict": "advance",
    }
    path = tmp_path / "SOURCE_REVIEW.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    sidecar = tmp_path / "SOURCE_REVIEW.sha256"
    import hashlib
    sidecar.write_text(hashlib.sha256(path.read_bytes()).hexdigest() + "  SOURCE_REVIEW.json\n", encoding="ascii")
    assert validate_source_review(path, sidecar)["verdict"] == "advance"
    sidecar.write_text("0" * 64, encoding="ascii")
    with pytest.raises(ContractError, match="sidecar"):
        validate_source_review(path, sidecar)


def test_candidate_identity_is_canonical_and_forbids_runtime_fields() -> None:
    payload = {
        "family": "raw_ridge", "preprocessing_mode": "same_day_robust_z_clip10",
        "feature_inventory_hash": "a" * 64, "representation": "raw",
        "representation_version": "v1", "dimension": 127,
        "model_hyperparameters": {"normalized_lambda": 1.0}, "half_life_H": 120,
        "checkpoint": None,
    }
    first = candidate_identity(payload, "raw_ridge")
    assert first == candidate_identity(dict(reversed(list(payload.items()))), "raw_ridge")
    invalid = dict(payload, seed=20260804)
    with pytest.raises(ContractError, match="fields"):
        candidate_identity(invalid, "raw_ridge")
