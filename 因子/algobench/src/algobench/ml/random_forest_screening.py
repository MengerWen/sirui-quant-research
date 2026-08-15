"""Two-stage RandomForest screening contract identities and parent gates."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from .contracts import ContractError, logical_hash


RF_SCREENING_SCHEMA = "intraday_ml_rf_screening_contract_v1"
RF_SCREENING_CANDIDATE_COUNT = 72
RF_SCREENING_ADVANCE_COUNT = 18
RF_SCREENING_N_ESTIMATORS = 100
RF_EXACT_N_ESTIMATORS = 500
RF_BROAD_SEED = 20260804
RF_SEEDS = (20260804, 20260817, 20260831)


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ContractError(f"RF screening {name} must be a mapping")
    return value


def _identity_hash(payload: Mapping[str, Any], key: str) -> dict[str, Any]:
    result = dict(payload)
    result[key] = logical_hash(result)
    return result


def validate_random_forest_screening_contract(
    contract: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Validate the approved screening contract without accepting lookalikes."""

    required = {
        "schema_version", "family", "stage1", "advancement", "stage2",
        "selection_contexts", "identity", "parallelism", "failure_semantics",
        "labels", "compatibility",
    }
    if set(contract) != required:
        raise ContractError("RF screening contract root fields differ")
    if (
        contract.get("schema_version") != RF_SCREENING_SCHEMA
        or contract.get("family") != "random_forest"
    ):
        raise ContractError("RF screening contract identity differs")
    if _mapping(contract["stage1"], "stage1") != {
        "candidate_count": RF_SCREENING_CANDIDATE_COUNT,
        "n_estimators": RF_SCREENING_N_ESTIMATORS,
        "seed": RF_BROAD_SEED,
        "fold_policy": "all_frozen_inner_folds",
        "data_policy": "complete_frozen_development_context",
        "metric": "mean_daily_rankic",
        "n_jobs": 1,
        "library_threads": 1,
        "compute_oob_diagnostic": False,
    }:
        raise ContractError("RF Stage 1 contract differs")
    if _mapping(contract["advancement"], "advancement") != {
        "count": RF_SCREENING_ADVANCE_COUNT,
        "candidate_fraction": 0.25,
        "tie_break": ["candidate_table_order", "candidate_id_lexical"],
        "dynamic_thresholds": False,
        "fail_closed": True,
    }:
        raise ContractError("RF screening advancement contract differs")
    stage2 = _mapping(contract["stage2"], "stage2")
    if stage2 != {
        "all_seeds": list(RF_SEEDS),
        "broad_seed": RF_BROAD_SEED,
        "candidate_count": RF_SCREENING_ADVANCE_COUNT,
        "n_estimators": RF_EXACT_N_ESTIMATORS,
        "n_jobs": 1,
        "oob_semantics": "unchanged_delayed",
        "seed_promotion": {"paired_se_multiplier": 2.0, "top_n": 5},
    }:
        raise ContractError("RF Stage 2 contract differs")
    if _mapping(contract["selection_contexts"], "selection_contexts") != {
        "full_development": "independent",
        "outer_oof": "independently_nested_per_outer_fold",
        "outer_validation_in_screening": False,
    }:
        raise ContractError("RF screening nesting contract differs")
    if _mapping(contract["parallelism"], "parallelism") != {
        "library_threads": 1,
        "nested_process_x_rf_n_jobs": False,
        "outer_process_workers_only": True,
        "rf_n_jobs": 1,
    }:
        raise ContractError("RF screening parallelism contract differs")
    if _mapping(contract["labels"], "labels") != {
        "allowed": ["development"], "forbidden": ["bridge", "final"],
    }:
        raise ContractError("RF screening label capability differs")
    compatibility = _mapping(contract["compatibility"], "compatibility")
    if (
        compatibility.get("exact_contract_v1") != "incompatible"
        or compatibility.get("legacy_parent_reuse") != "forbidden"
    ):
        raise ContractError("RF screening compatibility declaration differs")
    proxy_binds = tuple(_mapping(contract["identity"], "identity").get("proxy_binds", ()))
    stage2_binds = tuple(contract["identity"].get("stage2_binds", ()))
    if proxy_binds != (
        "candidate_id", "selection_context", "inner_fold", "fold_inventory_hash",
        "seed", "n_estimators", "screening_contract_hash", "input_hashes",
    ) or stage2_binds != (
        "candidate_id", "selection_context", "screening_decision_hash",
        "study_identity", "input_hashes",
    ):
        raise ContractError("RF screening identity bindings differ")
    return contract


def load_random_forest_screening_contract(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot load RF screening contract: {exc}") from exc
    if not isinstance(raw, dict):
        raise ContractError("RF screening contract root must be a mapping")
    validate_random_forest_screening_contract(raw)
    return raw


def random_forest_proxy_task_identity(
    candidate_id: str,
    *,
    selection_context: Mapping[str, Any],
    inner_fold: str,
    fold_inventory_hash: str,
    screening_contract_hash: str,
    input_hashes: Mapping[str, str],
) -> dict[str, Any]:
    if not candidate_id or not inner_fold or not input_hashes:
        raise ContractError("RF proxy task identity is incomplete")
    payload = {
        "schema_version": "intraday_ml_rf_proxy_task_identity_v1",
        "candidate_id": str(candidate_id),
        "selection_context": dict(selection_context),
        "inner_fold": str(inner_fold),
        "fold_inventory_hash": str(fold_inventory_hash),
        "seed": RF_BROAD_SEED,
        "n_estimators": RF_SCREENING_N_ESTIMATORS,
        "screening_contract_hash": str(screening_contract_hash),
        "input_hashes": dict(sorted(input_hashes.items())),
    }
    return _identity_hash(payload, "task_id")


def random_forest_stage2_run_identity(
    candidate_id: str,
    *,
    selection_context: Mapping[str, Any],
    screening_decision_hash: str,
    study_identity: str,
    input_hashes: Mapping[str, str],
) -> dict[str, Any]:
    if not candidate_id or not screening_decision_hash or not study_identity or not input_hashes:
        raise ContractError("RF Stage 2 run identity is incomplete")
    payload = {
        "schema_version": "intraday_ml_rf_stage2_run_identity_v1",
        "candidate_id": str(candidate_id),
        "selection_context": dict(selection_context),
        "screening_decision_hash": str(screening_decision_hash),
        "study_identity": str(study_identity),
        "input_hashes": dict(sorted(input_hashes.items())),
    }
    return _identity_hash(payload, "run_identity")


def build_random_forest_study_identity(
    *,
    candidate_table_hash: str,
    design_contract_hash: str,
    protocol_contract_hash: str,
    screening_contract_hash: str,
    numerical_contract_hash: str,
    producer_revision: str,
    input_hashes: Mapping[str, str],
) -> dict[str, Any]:
    payload = {
        "schema_version": "intraday_ml_rf_screened_study_identity_v1",
        "candidate_table_logical_hash": str(candidate_table_hash),
        "design_contract_logical_hash": str(design_contract_hash),
        "protocol_contract_logical_hash": str(protocol_contract_hash),
        "screening_contract_logical_hash": str(screening_contract_hash),
        "numerical_contract_logical_hash": str(numerical_contract_hash),
        "producer_revision": str(producer_revision),
        "input_hashes": dict(sorted(input_hashes.items())),
        "compatible_with_intraday_ml_exact_contract_v1": False,
    }
    if not producer_revision or not input_hashes:
        raise ContractError("RF study identity is incomplete")
    return _identity_hash(payload, "study_identity")


def build_random_forest_design_contract_hash(
    *,
    base_design_hash: str,
    candidate_table_hash: str,
    protocol_contract_hash: str,
    screening_contract_hash: str,
) -> str:
    """Bind the unchanged base design to the approved screened RF universe."""

    values = (
        base_design_hash, candidate_table_hash, protocol_contract_hash,
        screening_contract_hash,
    )
    if any(not value or len(value) != 64 for value in values):
        raise ContractError("screened RF design contract identity is incomplete")
    return logical_hash({
        "schema_version": "intraday_ml_screened_design_contract_v1",
        "base_design_logical_hash": base_design_hash,
        "candidate_table_logical_hash": candidate_table_hash,
        "protocol_contract_logical_hash": protocol_contract_hash,
        "screening_contract_logical_hash": screening_contract_hash,
        "compatible_with_intraday_ml_exact_contract_v1": False,
    })


def random_forest_selection_universe_hash(
    decisions: Mapping[str, Mapping[str, Any]], *, study_identity: str,
) -> str:
    if not decisions or not study_identity:
        raise ContractError("RF selection universe identity is incomplete")
    rows = []
    for context_id in sorted(decisions):
        decision = decisions[context_id]
        advanced = tuple(decision.get("advanced_candidate_ids", ()))
        rejected = tuple(decision.get("rejected_candidate_ids", ()))
        if len(advanced) != RF_SCREENING_ADVANCE_COUNT or len(rejected) != 54:
            raise ContractError("RF screening decision does not define a 72 to 18 universe")
        rows.append({
            "context_id": context_id,
            "screening_decision_hash": decision.get("screening_decision_hash"),
            "advanced_candidate_ids": list(advanced),
            "rejected_candidate_ids": list(rejected),
        })
    return logical_hash({"study_identity": study_identity, "contexts": rows})


def random_forest_parent_eligibility(
    result: Mapping[str, Any],
    *,
    expected_revision: str,
    expected_manifest_hash: str,
    expected_study_identity: str,
    expected_screening_contract_hash: str,
) -> dict[str, Any]:
    """Return a fail-closed parent decision; never repair legacy results."""

    failures: list[str] = []
    checks = (
        (result.get("schema_version") == "intraday_ml_rf_screening_result_v1", "schema_mismatch"),
        (result.get("status") == "complete", "status_not_complete"),
        (result.get("business_run_revision") == expected_revision, "revision_mismatch"),
        (result.get("manifest_hash") == expected_manifest_hash, "manifest_mismatch"),
        (result.get("study_identity") == expected_study_identity, "study_identity_mismatch"),
        (
            result.get("screening_contract_logical_hash")
            == expected_screening_contract_hash,
            "screening_contract_mismatch",
        ),
        (bool(result.get("selection_universe_hash")), "selection_universe_missing"),
        (result.get("validator_passed") is True, "validator_not_passed"),
        (
            result.get("artifact_completeness_passed") is True,
            "artifact_completeness_not_passed",
        ),
        (
            result.get("prediction_tolerance_passed") is True,
            "prediction_tolerance_not_passed",
        ),
        (
            result.get("tree_structure_validation_passed") is True,
            "tree_structure_validation_not_passed",
        ),
        (
            result.get("selection_validation_passed") is True,
            "selection_validation_not_passed",
        ),
        (result.get("stage1_candidate_count") == 72, "stage1_candidate_count_mismatch"),
        (result.get("stage2_candidate_count") == 18, "stage2_candidate_count_mismatch"),
        (result.get("guard_exit_code") == 0, "guard_exit_nonzero"),
        (result.get("failures") == [], "result_failures_present"),
        (result.get("old_parent_reused") is False, "legacy_parent_reused"),
        (
            result.get("compatible_with_intraday_ml_exact_contract_v1") is False,
            "legacy_contract_compatibility_not_rejected",
        ),
        (result.get("restricted_label_roles_opened") == [], "restricted_labels_opened"),
    )
    for passed, reason in checks:
        if not passed:
            failures.append(reason)
    return {
        "eligible_as_parent": not failures,
        "failures": failures,
        "legacy_result_rewrapped": False,
        "expected_revision": expected_revision,
        "expected_study_identity": expected_study_identity,
    }
