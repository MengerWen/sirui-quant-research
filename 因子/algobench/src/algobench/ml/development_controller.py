"""Single-controller contract for a formal no-RF Development study.

The controller owns the Development DAG and is itself the only command placed
behind ``run_guarded``.  Individual stages remain capability-sandboxed business
commands and must never acquire the global heavy-task lock again.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
import shlex
from typing import Any, Mapping

from .contracts import ContractError
from .development_dag import DevelopmentDag
from .no_rf_contract import NO_RF_FAMILY


DEVELOPMENT_ARTIFACT_PATHS: Mapping[str, str] = {
    "source_preflight_proposal": "PREFLIGHT_PROPOSAL.json",
    "dataset_manifest": "dataset/MANIFEST.json",
    "dataset_build_result": "DATASET_BUILD_RESULT.json",
    "nested_fold_manifest": "NESTED_FOLDS.json",
    "protocol_core_result": "DEVELOPMENT_RESULT.json",
    "raw_linear_oof_predictions": "predictions/RAW_LINEAR_OUTER_OOF.parquet",
    "raw_linear_daily_rankic": "evaluation/RAW_LINEAR_DAILY_RANKIC.parquet",
    "raw_linear_inner_selections": "RAW_LINEAR_INNER_SELECTIONS.json",
    "raw_linear_final_config_selections": "RAW_LINEAR_FINAL_CONFIG_SELECTIONS.json",
    "raw_linear_outer_refit_models": "RAW_LINEAR_OUTER_REFIT_MODELS.joblib",
    "raw_linear_result": "DEVELOPMENT_RESULT.json",
    "structural_predictive_oof_predictions": "predictions/STRUCTURAL_PREDICTIVE_OUTER_OOF.parquet",
    "structural_predictive_daily_rankic": "evaluation/STRUCTURAL_PREDICTIVE_DAILY_RANKIC.parquet",
    "structural_predictive_inner_selections": "STRUCTURAL_PREDICTIVE_INNER_SELECTIONS.json",
    "structural_predictive_final_config_selections": "STRUCTURAL_PREDICTIVE_FINAL_CONFIG_SELECTIONS.json",
    "structural_predictive_outer_refit_models": "STRUCTURAL_PREDICTIVE_OUTER_REFIT_MODELS.joblib",
    "structural_predictive_result": "DEVELOPMENT_RESULT.json",
    "nonlinear_oof_predictions": "predictions/NONLINEAR_OUTER_OOF.parquet",
    "nonlinear_daily_rankic": "evaluation/NONLINEAR_DAILY_RANKIC.parquet",
    "nonlinear_inner_selections": "NONLINEAR_INNER_SELECTIONS.json",
    "nonlinear_final_config_selections": "NONLINEAR_FINAL_CONFIG_SELECTIONS.json",
    "nonlinear_outer_refit_models": "NONLINEAR_OUTER_REFIT_MODELS.joblib",
    "nonlinear_result": "DEVELOPMENT_RESULT.json",
    "advanced_sparse_oof_predictions": "predictions/ADVANCED_SPARSE_OUTER_OOF.parquet",
    "advanced_sparse_daily_rankic": "evaluation/ADVANCED_SPARSE_DAILY_RANKIC.parquet",
    "advanced_sparse_inner_selections": "ADVANCED_SPARSE_INNER_SELECTIONS.json",
    "advanced_sparse_final_config_selections": "ADVANCED_SPARSE_FINAL_CONFIG_SELECTIONS.json",
    "advanced_sparse_outer_refit_models": "ADVANCED_SPARSE_OUTER_REFIT_MODELS.joblib",
    "advanced_sparse_result": "DEVELOPMENT_RESULT.json",
    "autoencoder_oof_predictions": "predictions/AUTOENCODER_OUTER_OOF.parquet",
    "autoencoder_daily_rankic": "evaluation/AUTOENCODER_DAILY_RANKIC.parquet",
    "autoencoder_inner_selections": "AUTOENCODER_INNER_SELECTIONS.json",
    "autoencoder_final_config_selections": "AUTOENCODER_FINAL_CONFIG_SELECTIONS.json",
    "autoencoder_outer_refit_models": "AUTOENCODER_OUTER_REFIT_MODELS.joblib",
    "autoencoder_result": "DEVELOPMENT_RESULT.json",
    "correlation_clusters": "diagnostics/TRAIN_ONLY_CORRELATION_CLUSTERS.json",
    "structural_diagnosis_result": "DEVELOPMENT_RESULT.json",
    "portfolio_diagnostics": "PORTFOLIO_DIAGNOSTICS.parquet",
    "combinations_portfolios_result": "DEVELOPMENT_RESULT.json",
    "attribution_unit_specs": "ATTRIBUTION_UNIT_SPECS.json",
    "attribution_inputs_result": "ATTRIBUTION_INPUTS_RESULT.json",
    "attribution_result": "DEVELOPMENT_RESULT.json",
    "pbo_daily_rankic_matrix": "PBO_DAILY_RANKIC_MATRIX.npy",
    "pbo_pipeline_order": "PBO_PIPELINE_ORDER.json",
    "pbo_input_manifest": "PBO_INPUT_MANIFEST.json",
    "pbo_inputs_result": "PBO_INPUTS_RESULT.json",
    "pbo_result": "PBO_RESULT.json",
    "development_review": "DEVELOPMENT_REVIEW.json",
    "development_study_result": "DEVELOPMENT_STUDY_RESULT.json",
    "development_validation_result": "DEVELOPMENT_VALIDATION_RESULT.json",
}

DEVELOPMENT_STAGE_RESULT_ROLES: Mapping[str, str] = {
    "source_preflight": "source_preflight_proposal",
    "dataset_build": "dataset_build_result",
    "protocol_core": "protocol_core_result",
    "raw_linear": "raw_linear_result",
    "structural_predictive": "structural_predictive_result",
    "nonlinear": "nonlinear_result",
    "advanced_sparse": "advanced_sparse_result",
    "autoencoder": "autoencoder_result",
    "structural_diagnosis": "structural_diagnosis_result",
    "combinations_portfolios": "combinations_portfolios_result",
    "attribution_inputs": "attribution_inputs_result",
    "attribution": "attribution_result",
    "pbo_inputs": "pbo_inputs_result",
    "pbo": "pbo_result",
    "development_review": "development_review",
    "development_result_build": "development_study_result",
    "development_validate": "development_validation_result",
}


def _is_sha256(value: object) -> bool:
    text = str(value)
    return len(text) == 64 and all(character in "0123456789abcdef" for character in text)


def validate_formal_development_authorization(
    manifest: Mapping[str, Any],
    *,
    business_revision: str,
    dag_logical_hash: str,
    controller_plan_sha256: str,
    formal_run_decision_sha256: str,
) -> None:
    """Fail closed unless the study manifest freezes the Prompt 12 boundary."""

    expected = {
        "research_contract": "no_rf",
        "random_forest": "excluded_by_user_approved_contract",
        "rf_required": False,
        "rf_parent_allowed": False,
        "rf_task_dispatch_allowed": False,
        "formal_development_authorized": True,
        "authorization_scope": "complete_no_rf_development_only",
        "design_freeze_authorized": False,
        "bridge_authorized": False,
        "final_authorized": False,
        "final_label_capability_open": False,
        "business_run_revision": business_revision,
        "dag_logical_hash": dag_logical_hash,
        "controller_plan_sha256": controller_plan_sha256,
        "formal_run_decision_sha256": formal_run_decision_sha256,
    }
    if (
        len(business_revision) != 40
        or any(character not in "0123456789abcdef" for character in business_revision)
        or not all(_is_sha256(value) for value in (
            dag_logical_hash, controller_plan_sha256, formal_run_decision_sha256,
        ))
        or any(manifest.get(key) != value for key, value in expected.items())
    ):
        raise ContractError("formal Development authorization boundary differs")


def bind_formal_development_authorization(
    manifest: dict[str, Any],
    *,
    business_revision: str,
    dag_logical_hash: str,
    controller_plan_sha256: str,
    formal_run_decision_sha256: str,
) -> None:
    """Freeze the user-approved Development-only boundary into the manifest."""

    manifest.update({
        "research_contract": "no_rf",
        "random_forest": "excluded_by_user_approved_contract",
        "rf_required": False,
        "rf_parent_allowed": False,
        "rf_task_dispatch_allowed": False,
        "formal_development_authorized": True,
        "authorization_scope": "complete_no_rf_development_only",
        "design_freeze_authorized": False,
        "bridge_authorized": False,
        "final_authorized": False,
        "final_label_capability_open": False,
        "business_run_revision": business_revision,
        "dag_logical_hash": dag_logical_hash,
        "controller_plan_sha256": controller_plan_sha256,
        "formal_run_decision_sha256": formal_run_decision_sha256,
    })
    validate_formal_development_authorization(
        manifest,
        business_revision=business_revision,
        dag_logical_hash=dag_logical_hash,
        controller_plan_sha256=controller_plan_sha256,
        formal_run_decision_sha256=formal_run_decision_sha256,
    )


def build_controller_plan(dag: DevelopmentDag, *, business_revision: str) -> dict[str, Any]:
    if len(business_revision) != 40 or any(char not in "0123456789abcdef" for char in business_revision):
        raise ContractError("controller business revision is invalid")
    stages = []
    for stage in dag.topological_stages:
        spec = dag.stage(stage)
        stages.append({
            "stage": stage,
            "required_parent_roles": list(spec.required_parent_roles),
            "artifacts": [
                {"role": role, "relative_path": DEVELOPMENT_ARTIFACT_PATHS.get(role)}
                for role in spec.produced_artifact_roles
            ],
            "families": list(spec.families),
        })
    result = {
        "schema_version": "intraday_ml_no_rf_development_controller_plan_v1",
        "business_revision": business_revision,
        "dag_logical_hash": dag.inventory_record()["dag_logical_hash"],
        "scheduler_count": 1,
        "outer_guard_count": 1,
        "stage_guard_count": 0,
        "formal_run_scope": "complete_no_rf_development_only",
        "final_label_capability_open": False,
        "stages": stages,
    }
    validate_controller_plan(result, dag)
    return result


def validate_controller_plan(plan: Mapping[str, Any], dag: DevelopmentDag) -> dict[str, Any]:
    expected_stages = tuple(dag.topological_stages)
    rows = plan.get("stages")
    if not isinstance(rows, list) or tuple(str(row.get("stage")) for row in rows) != expected_stages:
        raise ContractError("controller stage inventory differs from the frozen Development DAG")
    if (
        plan.get("schema_version") != "intraday_ml_no_rf_development_controller_plan_v1"
        or plan.get("scheduler_count") != 1
        or plan.get("outer_guard_count") != 1
        or plan.get("stage_guard_count") != 0
        or plan.get("formal_run_scope") != "complete_no_rf_development_only"
        or plan.get("final_label_capability_open") is not False
        or plan.get("dag_logical_hash") != dag.inventory_record()["dag_logical_hash"]
    ):
        raise ContractError("controller singleton guard/scheduler contract differs")
    expected_roles = {
        role for spec in dag.specs for role in spec.produced_artifact_roles
    }
    observed_roles: list[str] = []
    for row, stage in zip(rows, expected_stages, strict=True):
        spec = dag.stage(stage)
        if (
            tuple(row.get("required_parent_roles", ())) != spec.required_parent_roles
            or tuple(row.get("families", ())) != spec.families
        ):
            raise ContractError(f"controller stage contract differs: {stage}")
        artifacts = row.get("artifacts")
        if not isinstance(artifacts, list):
            raise ContractError(f"controller artifact inventory missing: {stage}")
        roles = tuple(str(item.get("role")) for item in artifacts)
        if roles != spec.produced_artifact_roles:
            raise ContractError(f"controller artifact roles differ: {stage}")
        for item in artifacts:
            relative = str(item.get("relative_path", ""))
            if not relative or PurePosixPath(relative).is_absolute() or ".." in PurePosixPath(relative).parts:
                raise ContractError(f"controller artifact path is invalid: {item.get('role')}")
        observed_roles.extend(roles)
    if len(observed_roles) != len(set(observed_roles)) or set(observed_roles) != expected_roles:
        raise ContractError("controller artifact role coverage differs")
    encoded = json.dumps(plan, sort_keys=True)
    if any(token in encoded for token in (
        NO_RF_FAMILY, "rf_screening", "rf_stage1", "rf_stage2", "rf_seed_promotion",
        "rf_outer_refit", "rf_oob", '"freeze"', '"bridge"', '"final_prediction"',
        '"final_evaluation"',
    )):
        raise ContractError("controller plan contains a forbidden RF/lifecycle node")
    return {
        "DAG_TOPOLOGICAL_SORT_COMPLETE": True,
        "DANGLING_PARENT_ROLE_COUNT": 0,
        "CYCLIC_DEPENDENCY_COUNT": 0,
        "RF_CANDIDATE_COUNT": 0,
        "RF_TASK_COUNT": 0,
        "RF_DEPENDENCY_COUNT": 0,
        "RF_PARENT_COUNT": 0,
        "RF_OUTPUT_TARGET_COUNT": 0,
        "RF_DISPATCHED_COUNT": 0,
        "RF_ARTIFACT_COUNT": 0,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
    }


def render_global_launcher(
    *,
    run_id: str,
    run_root: Path,
    progress_path: Path,
    controller_contract: Path,
    repo_root: Path,
    runtime_venv: Path,
    revision: str,
) -> str:
    q = shlex.quote
    paths = tuple(PurePosixPath(Path(value).as_posix()) for value in (
        run_root, progress_path, controller_contract, repo_root, runtime_venv,
    ))
    if any(not value.is_absolute() for value in paths):
        raise ContractError("global controller launcher paths must be absolute")
    if len(revision) != 40:
        raise ContractError("global controller revision is invalid")
    run_root_posix, progress_posix, contract_posix, repo_posix, venv_posix = paths
    return f"""#!/usr/bin/env bash
set -euo pipefail
cd {q(str(repo_posix))}
source scripts/server-env.sh
RUN_ID={q(run_id)}
RUN_ROOT={q(str(run_root_posix))}
PROGRESS_PATH={q(str(progress_posix))}
CONTROLLER_CONTRACT={q(str(contract_posix))}
ML_PYTHON={q(str(venv_posix / 'bin/python'))}
EXPECTED_REVISION={q(revision)}
test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain=v1)"
test -x "$ML_PYTHON"
test -f "$CONTROLLER_CONTRACT"
exec "$ML_PYTHON" scripts/run_guarded.py \
  --name "$RUN_ID" --cpu-quota 1600% \
  --memory-high 92G --memory-max 100G --memory-swap-max 0 \
  --manifest-pointer --manifest-out "$RUN_ROOT/guard_manifest.json" --log "$RUN_ROOT/formal.log" \
  --lock-name heavy_task --watchdog-timeout 7200 --watchdog-check-interval 30 \
  --watchdog-path "$PROGRESS_PATH" --watchdog-cpu-progress \
  --watchdog-cpu-min-delta-seconds 1 \
  -- "$ML_PYTHON" scripts/run_intraday_ml_development_controller.py \
     --controller-contract "$CONTROLLER_CONTRACT"
"""
