from __future__ import annotations

from datetime import date, timedelta
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.ml.artifacts import atomic_write_json, create_no_rf_study_manifest, sha256_file
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle, logical_hash
from algobench.ml.development_dag import (
    DEVELOPMENT_REQUIRED_STAGES,
    DEVELOPMENT_WORK_STAGES,
    FORBIDDEN_DEVELOPMENT_STAGES,
    build_no_rf_development_dag,
    validate_development_stage_runs,
    validate_development_work_stage_runs,
    validate_full_lifecycle_stage_runs,
)
from algobench.ml.pbo_inputs import build_pbo_inputs, validate_pbo_input_bundle
from algobench.ml.runner import NO_RF_STAGE_FAMILIES
from algobench.ml.runner import register_terminated_run


REPO = Path(__file__).resolve().parents[3]
CONFIGS = REPO / "因子/algobench/configs"
REVISION = "a" * 40


def _bundle():
    return load_no_rf_contract_bundle(CONFIGS)


def _completed_run(stage: str, index: int) -> dict[str, object]:
    return {
        "run_id": f"{stage}-{index}",
        "stage": stage,
        "status": "complete",
        "validator_passed": True,
        "eligible_as_parent": True,
        "registered_at_utc": f"2026-08-16T00:{index:02d}:00+00:00",
        "family_inventory": list(NO_RF_STAGE_FAMILIES.get(stage, ())),
        "parent_artifacts": [],
        "artifacts": [],
    }


def test_empty_manifest_development_dag_is_closed_and_no_rf() -> None:
    bundle = _bundle()
    graph = build_no_rf_development_dag(bundle.required_families)
    record = graph.validation_record()

    assert record["DAG_TOPOLOGICAL_SORT_COMPLETE"] is True
    assert record["DANGLING_PARENT_ROLE_COUNT"] == 0
    assert record["CYCLIC_DEPENDENCY_COUNT"] == 0
    assert record["RF_CANDIDATE_COUNT"] == 0
    assert record["RF_TASK_COUNT"] == 0
    assert record["RF_DEPENDENCY_COUNT"] == 0
    assert record["RF_PARENT_COUNT"] == 0
    assert record["RF_OUTPUT_TARGET_COUNT"] == 0
    assert record["FREEZE_STAGE_IN_DEVELOPMENT_GRAPH"] is False
    assert record["FINAL_STAGE_IN_DEVELOPMENT_GRAPH"] is False
    assert set(DEVELOPMENT_REQUIRED_STAGES).issubset(graph.topological_stages)
    assert not set(FORBIDDEN_DEVELOPMENT_STAGES).intersection(graph.topological_stages)
    assert graph.producer_for("pbo_daily_rankic_matrix").stage == "pbo_inputs"
    assert graph.producer_for("pbo_pipeline_order").stage == "pbo_inputs"
    assert graph.stage("pbo").required_parent_roles == (
        "pbo_daily_rankic_matrix",
        "pbo_pipeline_order",
        "pbo_input_manifest",
    )


def _daily_parent_files(tmp_path: Path) -> dict[str, Path]:
    bundle = _bundle()
    roles = {
        "raw_linear_daily_rankic": ("raw_ridge", "raw_lasso", "raw_elastic_net"),
        "structural_predictive_daily_rankic": ("pcr_ridge", "weighted_pls"),
        "nonlinear_daily_rankic": (
            "regression_tree", "pspline_gam", "adaboost", "hist_gbrt",
            "lightgbm", "xgboost",
        ),
        "advanced_sparse_daily_rankic": ("adaptive_lasso", "sparse_group_lasso"),
        "autoencoder_daily_rankic": ("ae_ridge", "raw_plus_ae_ridge"),
    }
    assert {family for families in roles.values() for family in families} == set(bundle.required_families)
    days = [(date(2025, 1, 2) + timedelta(days=index)).isoformat() for index in range(85)]
    output: dict[str, Path] = {}
    for role_index, (role, families) in enumerate(roles.items()):
        rows = []
        for family_index, family in enumerate(families):
            for day_index, value in enumerate(days):
                rows.append({
                    "date": value,
                    "fold_id": f"outer-{day_index // 20}",
                    "family": family,
                    "candidate_id": f"{family}-selected",
                    "daily_rankic": 0.001 * (role_index + family_index + 1) + day_index * 1e-7,
                })
        path = tmp_path / f"{role}.parquet"
        pd.DataFrame(rows).to_parquet(path, index=False)
        output[role] = path
    return output


def test_pbo_input_producer_is_deterministic_typed_and_consumer_ready(tmp_path: Path) -> None:
    bundle = _bundle()
    contract_hash = logical_hash(bundle.no_rf)
    first = tmp_path / "first"
    second = tmp_path / "second"
    parents = _daily_parent_files(tmp_path)

    first_manifest = build_pbo_inputs(
        parents,
        first,
        required_families=bundle.required_families,
        selection_universe_hash=bundle.identity["selection_universe_hash"],
        no_rf_contract_hash=contract_hash,
        producer_revision=REVISION,
        study_id="study", study_identity=bundle.identity["study_identity"],
        input_parent_producer_run_ids={role: f"run-{role}" for role in parents},
    )
    second_manifest = build_pbo_inputs(
        parents,
        second,
        required_families=bundle.required_families,
        selection_universe_hash=bundle.identity["selection_universe_hash"],
        no_rf_contract_hash=contract_hash,
        producer_revision=REVISION,
        study_id="study", study_identity=bundle.identity["study_identity"],
        input_parent_producer_run_ids={role: f"run-{role}" for role in parents},
    )

    assert first_manifest["matrix_sha256"] == second_manifest["matrix_sha256"]
    assert first_manifest["pipeline_order_sha256"] == second_manifest["pipeline_order_sha256"]
    assert first_manifest["input_parent_hashes"] == second_manifest["input_parent_hashes"]
    validated = validate_pbo_input_bundle(
        first / "PBO_DAILY_RANKIC_MATRIX.npy",
        first / "PBO_PIPELINE_ORDER.json",
        first / "PBO_INPUT_MANIFEST.json",
        selection_universe_hash=bundle.identity["selection_universe_hash"],
        no_rf_contract_hash=contract_hash,
        producer_revision=REVISION,
        study_id="study", study_identity=bundle.identity["study_identity"],
    )
    matrix = np.load(first / "PBO_DAILY_RANKIC_MATRIX.npy")
    assert matrix.shape == (85, len(bundle.required_families))
    assert validated["pipeline_order"] == list(bundle.required_families)
    assert validated["pipeline_families"] == list(bundle.required_families)
    assert validated["date_order"] == sorted(validated["date_order"])
    assert "random_forest" not in validated["pipeline_order"]


def test_pbo_input_producer_rejects_nonfinite_or_duplicate_keys(tmp_path: Path) -> None:
    bundle = _bundle()
    parents = _daily_parent_files(tmp_path)
    frame = pd.read_parquet(parents["raw_linear_daily_rankic"])
    frame.loc[0, "daily_rankic"] = np.nan
    frame.to_parquet(parents["raw_linear_daily_rankic"], index=False)
    with pytest.raises(ContractError, match="finite"):
        build_pbo_inputs(
            parents,
            tmp_path / "bad",
            required_families=bundle.required_families,
            selection_universe_hash=bundle.identity["selection_universe_hash"],
            no_rf_contract_hash=logical_hash(bundle.no_rf),
            producer_revision=REVISION,
            study_id="study", study_identity=bundle.identity["study_identity"],
            input_parent_producer_run_ids={role: f"run-{role}" for role in parents},
        )


def test_development_milestone_excludes_freeze_and_final() -> None:
    bundle = _bundle()
    runs = [_completed_run(stage, index) for index, stage in enumerate(DEVELOPMENT_REQUIRED_STAGES)]
    result = validate_development_stage_runs(runs, bundle.required_families)
    assert result == {
        "DEVELOPMENT_COMPLETE": True,
        "FULL_LIFECYCLE_COMPLETE": False,
        "VALIDATOR_PASSED": True,
        "ELIGIBLE_AS_PARENT_FOR_DESIGN_FREEZE": True,
        "ELIGIBLE_AS_PARENT_FOR_BRIDGE": False,
        "ELIGIBLE_AS_PARENT_FOR_FINAL": False,
        "READY_FOR_DESIGN_FREEZE": True,
        "BRIDGE_AUTHORIZED": False,
        "FINAL_AUTHORIZED": False,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
    }
    for forbidden in FORBIDDEN_DEVELOPMENT_STAGES:
        with pytest.raises(ContractError, match="forbidden"):
            validate_development_stage_runs(
                [*runs, _completed_run(forbidden, len(runs))],
                bundle.required_families,
            )


def test_development_milestone_ignores_failed_audit_attempts() -> None:
    bundle = _bundle()
    runs = [
        _completed_run(stage, index)
        for index, stage in enumerate(DEVELOPMENT_REQUIRED_STAGES)
    ]
    failed_attempts = [{
        "run_id": "failed-nonlinear", "stage": "nonlinear",
        "status": "failed", "validator_passed": False,
    }, {
        "run_id": "failed-review", "stage": "development_review",
        "status": "failed", "validator_passed": False,
    }]

    work = validate_development_work_stage_runs(
        [
            *(
                item for item in runs
                if item["stage"] in DEVELOPMENT_WORK_STAGES
            ),
            *failed_attempts,
        ],
        bundle.required_families,
    )
    assert work["work_stage_count"] == len(DEVELOPMENT_WORK_STAGES)
    assert validate_development_stage_runs(
        [*runs, *failed_attempts], bundle.required_families,
    )["VALIDATOR_PASSED"] is True


def test_full_lifecycle_validator_enforces_development_only_refit_and_final_boundary() -> None:
    digest = "d" * 64
    stages = ("development_validate", "freeze", "final_prediction", "final_evaluation", "result_build")
    runs = [_completed_run(stage, index) for index, stage in enumerate(stages)]
    runs[1]["parent_artifacts"] = [{"role": "development_validation_result", "sha256": digest}]
    runs[2]["parent_artifacts"] = [
        {"role": "design_freeze", "sha256": "b" * 64},
        {"role": "dataset_manifest", "sha256": "c" * 64},
    ]
    runs[3]["parent_artifacts"] = [{"role": "final_label_access_review", "sha256": "f" * 64}]
    semantics = validate_full_lifecycle_stage_runs(
        runs, development_validation_sha256=digest,
    )
    assert semantics["FULL_LIFECYCLE_COMPLETE"] is True
    assert semantics["BRIDGE_EXECUTED"] is False
    assert semantics["REFIT_SCOPE"] == "development_only"
    assert semantics["FINAL_EVALUATION_COUNT"] == 1
    prelabel_failure = {
        "run_id": "final-eval-prelabel-failure", "stage": "final_evaluation",
        "status": "failed", "validator_passed": False,
    }
    assert validate_full_lifecycle_stage_runs(
        [*runs[:3], prelabel_failure, *runs[3:]],
        development_validation_sha256=digest,
    )["FINAL_EVALUATION_COUNT"] == 1
    bridge_parent = [dict(item) for item in runs]
    bridge_parent[2] = dict(runs[2])
    bridge_parent[2]["parent_artifacts"] = [
        *runs[2]["parent_artifacts"],
        {"role": "bridge_access_review", "sha256": "e" * 64},
    ]
    with pytest.raises(ContractError, match="Development-only"):
        validate_full_lifecycle_stage_runs(
            bridge_parent, development_validation_sha256=digest,
        )
    for missing in ("freeze", "final_prediction", "final_evaluation"):
        with pytest.raises(ContractError):
            validate_full_lifecycle_stage_runs(
                [item for item in runs if item["stage"] != missing],
                development_validation_sha256=digest,
            )
    reordered = [runs[0], runs[2], runs[1], runs[3], runs[4]]
    with pytest.raises(ContractError, match="temporal"):
        validate_full_lifecycle_stage_runs(
            reordered, development_validation_sha256=digest,
        )


def test_registered_development_validation_parent_scope_is_design_freeze_only(tmp_path: Path) -> None:
    bundle = _bundle()
    study = tmp_path / "study"
    create_no_rf_study_manifest(
        study, "study", REVISION, no_rf_contract=bundle.no_rf,
        identity=bundle.identity, required_families=bundle.required_families,
        excluded_families=bundle.excluded_families,
    )
    result_path = tmp_path / "DEVELOPMENT_VALIDATION_RESULT.json"
    artifact_path = tmp_path / "validation-artifact.json"
    atomic_write_json(result_path, {"status": "complete", "study_identity": bundle.identity["study_identity"]})
    atomic_write_json(artifact_path, {"status": "pass"})
    artifact = {
        "role": "development_validation_result", "producer_run_id": "dev-validate",
        "path": str(artifact_path), "sha256": sha256_file(artifact_path),
    }
    register_terminated_run(
        study, expected_manifest_sha256=sha256_file(study / "STUDY_MANIFEST.json"),
        run_id="dev-validate", stage="development_validate", status="complete",
        result_path=result_path, parent_artifacts=(), artifacts=(artifact,),
        validator_passed=True,
    )
    manifest = json.loads((study / "STUDY_MANIFEST.json").read_text(encoding="utf-8"))
    run = manifest["runs"][0]
    assert run["eligible_as_parent"] is True
    assert run["parent_eligibility_scope"] == "design_freeze_only"
    assert manifest["active_artifacts"]["development_validation_result"] == artifact


def test_failed_nonlinear_run_filters_explicitly_excluded_adaboost(tmp_path: Path) -> None:
    legacy = _bundle()
    research = json.loads(json.dumps(legacy.no_rf))
    required = tuple(
        family for family in legacy.required_families if family != "adaboost"
    )
    excluded = ("random_forest", "adaboost")
    research["required_family_inventory"] = list(required)
    research["excluded_family_inventory"] = [
        {
            "family": family,
            "status": "excluded_by_user_approved_contract",
            "reason": "User explicitly excluded this family from future research",
        }
        for family in excluded
    ]
    research["adaboost"] = dict(research["random_forest"])
    assert "adaboost" not in required
    assert "adaboost" in excluded
    identity = {
        "candidate_table_logical_hash": "1" * 64,
        "design_logical_hash": "2" * 64,
        "protocol_logical_hash": "3" * 64,
        "manifest_hash": "4" * 64,
        "selection_universe_hash": "5" * 64,
        "study_identity": "6" * 64,
    }
    study = tmp_path / "study"
    create_no_rf_study_manifest(
        study, "study", REVISION, no_rf_contract=research,
        identity=identity, required_families=required,
        excluded_families=excluded,
    )
    result_path = tmp_path / "NONLINEAR_FAILURE.json"
    atomic_write_json(result_path, {
        "status": "failed", "error": "candidate score failure",
    })

    register_terminated_run(
        study, expected_manifest_sha256=sha256_file(study / "STUDY_MANIFEST.json"),
        run_id="nonlinear-failed", stage="nonlinear", status="failed",
        result_path=result_path, parent_artifacts=(), artifacts=(),
        validator_passed=False,
    )

    manifest = json.loads((study / "STUDY_MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["runs"][0]["family_inventory"] == [
        "regression_tree", "pspline_gam", "hist_gbrt", "lightgbm", "xgboost",
    ]


def test_dag_closure_review_resolves_relative_sha256sum_paths(tmp_path: Path) -> None:
    payload = tmp_path / "artifact.json"
    atomic_write_json(payload, {"status": "pass"})
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    sums = evidence / "SHA256SUMS"
    sums.write_text(
        f"{sha256_file(payload)}  artifact.json\n", encoding="utf-8",
    )
    script = REPO / "scripts/build_intraday_ml_dag_closure_review.py"
    spec = importlib.util.spec_from_file_location("dag_closure_review", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._verify_sha256s(sums, relative_root=tmp_path)


def test_dag_closure_review_exclusion_refresh_is_idempotent() -> None:
    script = REPO / "scripts/build_intraday_ml_dag_closure_review.py"
    spec = importlib.util.spec_from_file_location("dag_closure_review_exclusions", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    expected = ("random_forest", "adaboost")
    assert module._excluded_family_baseline(
        ("random_forest",), adaboost_excluded=True,
    ) == expected
    assert module._excluded_family_baseline(
        expected, adaboost_excluded=True,
    ) == expected


def test_dag_closure_review_allows_execution_only_identity_refresh() -> None:
    script = REPO / "scripts/build_intraday_ml_dag_closure_review.py"
    spec = importlib.util.spec_from_file_location("dag_closure_review_identity", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    checks = {
        "business_revision_changed": True,
        "manifest_hash_changed": True,
        "study_identity_changed": True,
        "candidate_table_hash_changed": False,
        "numerical_identity_changed": False,
        "protocol_hash_changed": True,
    }
    assert module._execution_identity_rotated(checks) is True
    checks["protocol_hash_changed"] = False
    assert module._execution_identity_rotated(checks) is False
