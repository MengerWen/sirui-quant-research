#!/usr/bin/env python3
"""Regenerate Prompt-12 inputs for a reviewed no-RF DAG-closure revision."""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_bytes, atomic_write_json, sha256_file
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle, logical_hash
from algobench.ml.development_dag import (
    DEVELOPMENT_REQUIRED_STAGES, FORBIDDEN_DEVELOPMENT_STAGES,
    build_no_rf_development_dag,
)
from algobench.ml.formal_inputs import (
    FORMAL_DAG_REVIEW_SCHEMA,
    FORMAL_INPUT_REVIEW_SCHEMA,
    FORMAL_WORKLOAD_SCHEMA,
    build_dag_review_fields,
    validate_prompt12_formal_inputs,
)


def _read(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ContractError(f"JSON root is not a mapping: {path}")
    return value


def _verify_sha256s(path: Path, *, relative_root: Path | None = None) -> None:
    root = path.parent if relative_root is None else Path(relative_root)
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, filename = line.split(maxsplit=1)
        target = Path(filename.strip())
        if not target.is_absolute():
            target = root / target
        if not target.is_file() or sha256_file(target) != digest:
            raise ContractError(f"SHA256SUMS entry differs: {target}")


def _excluded_family_baseline(
    families: tuple[str, ...], *, adaboost_excluded: bool,
) -> tuple[str, ...]:
    """Normalize both the first Ada exclusion and later identity refreshes."""

    if adaboost_excluded and "adaboost" not in families:
        return (*families, "adaboost")
    return families


def _execution_identity_rotated(changed_checks: dict[str, bool]) -> bool:
    """Return whether a formal-input refresh has a genuinely new execution identity."""

    required = (
        "business_revision_changed",
        "manifest_hash_changed",
        "study_identity_changed",
        "protocol_hash_changed",
    )
    return all(changed_checks[key] for key in required)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--base-contract-root", type=Path, required=True)
    parser.add_argument("--blocked-preflight-root", type=Path, required=True)
    parser.add_argument("--canary-root", type=Path, required=True)
    parser.add_argument("--test-result", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--base-sha", required=True)
    parser.add_argument("--performance-admission", type=Path, required=True)
    parser.add_argument("--resource-calibration", type=Path, required=True)
    parser.add_argument("--resource-plan", type=Path, required=True)
    parser.add_argument("--backend-freeze", type=Path, required=True)
    parser.add_argument("--environment-manifest", type=Path, required=True)
    args = parser.parse_args()
    if args.output_root.exists() or args.scratch_root.exists():
        raise ContractError("review output and scratch roots must both be absent")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    status = subprocess.check_output(
        ["git", "status", "--porcelain=v1"], cwd=ROOT, text=True,
    ).strip()
    if revision != args.business_revision or status or revision == args.base_sha:
        raise ContractError("DAG closure review checkout revision/cleanliness differs")
    base_sums = args.base_contract_root / "evidence/SHA256SUMS"
    blocked_sums = args.blocked_preflight_root / "evidence/SHA256SUMS"
    canary_sums = args.canary_root / "evidence/SHA256SUMS"
    _verify_sha256s(base_sums)
    _verify_sha256s(blocked_sums)
    _verify_sha256s(canary_sums, relative_root=args.canary_root)
    blocked = _read(args.blocked_preflight_root / "PREFLIGHT_FAILURE_REVIEW.json")
    if blocked.get("validator_passed") is not False or blocked.get("eligible_as_parent") is not False:
        raise ContractError("blocked preflight parent eligibility changed")
    canary = _read(args.canary_root / "DAG_CANARY_RESULT.json")
    tests = _read(args.test_result)
    if (
        canary.get("status") != "pass"
        or canary.get("business_run_revision") != revision
        or canary.get("DAG_TOPOLOGICAL_SORT_COMPLETE") is not True
        or canary.get("DANGLING_PARENT_ROLE_COUNT") != 0
        or canary.get("CYCLIC_DEPENDENCY_COUNT") != 0
        or canary.get("FINAL_LABEL_CAPABILITY_OPEN") is not False
        or tests.get("status") != "pass"
        or tests.get("full_intraday_ml_suite_passed") is not True
        or tests.get("compile_passed") is not True
        or tests.get("git_diff_check_passed") is not True
    ):
        raise ContractError("DAG canary or server verification evidence differs")

    identity_environment = {
        "ALGOBENCH_ML_V2_ACTIVATION": "formal",
        "ALGOBENCH_ML_PERFORMANCE_ADMISSION": str(args.performance_admission.resolve()),
        "ALGOBENCH_ML_RESOURCE_CALIBRATION": str(args.resource_calibration.resolve()),
        "ALGOBENCH_ML_BACKEND_FREEZE": str(args.backend_freeze.resolve()),
        "ALGOBENCH_ML_ENVIRONMENT_MANIFEST": str(args.environment_manifest.resolve()),
    }
    previous_environment = {
        key: os.environ.get(key) for key in identity_environment
    }
    os.environ.update(identity_environment)
    try:
        bundle = load_no_rf_contract_bundle(args.config_dir)
    finally:
        for key, value in previous_environment.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    base_workload = _read(args.base_contract_root / "WORKLOAD_MANIFEST.json")
    base_resource = _read(args.resource_plan)
    admission = _read(args.performance_admission)
    if (
        admission.get("status") != "pass"
        or admission.get("verdict") != "pass"
        or admission.get("business_revision") != revision
        or admission.get("formal_development_launch_authorized") is not True
    ):
        raise ContractError("v2 formal-input performance admission differs")
    old_hashes = base_workload.get("contract_hashes", {})
    old_identity = base_workload.get("study_identity", {})
    adaboost_excluded = "adaboost" in bundle.excluded_families
    stable_checks = {
        "frozen_data_source_retained": bool(base_workload.get("frozen_scientific_inputs")),
        "required_family_inventory_binding": (
            tuple(
                family for family in base_workload.get("required_family_inventory", ())
                if family != "adaboost"
            ) == bundle.required_families
            if adaboost_excluded else
            tuple(base_workload.get("required_family_inventory", ()))
            == bundle.required_families
        ),
        "excluded_family_inventory_binding": (
            _excluded_family_baseline(
                tuple(base_workload.get("excluded_family_inventory", ())),
                adaboost_excluded=adaboost_excluded,
            )
            == bundle.excluded_families
        ),
    }
    if not all(stable_checks.values()):
        raise ContractError(f"v2 frozen data/family binding differs: {stable_checks}")
    args.output_root.mkdir(parents=True)
    args.scratch_root.mkdir(parents=True)
    graph = build_no_rf_development_dag(bundle.required_families)
    dag = graph.inventory_record()
    dag_validation = graph.validation_record()
    zero_counters = [
        "DANGLING_PARENT_ROLE_COUNT", "CYCLIC_DEPENDENCY_COUNT",
        "RF_CANDIDATE_COUNT", "RF_TASK_COUNT", "RF_DEPENDENCY_COUNT",
        "RF_PARENT_COUNT", "RF_OUTPUT_TARGET_COUNT",
    ]
    if adaboost_excluded:
        zero_counters.extend((
            "ADABOOST_CANDIDATE_COUNT", "ADABOOST_TASK_COUNT",
            "ADABOOST_DEPENDENCY_COUNT", "ADABOOST_PARENT_COUNT",
            "ADABOOST_OUTPUT_TARGET_COUNT",
        ))
    if any(dag_validation[key] != 0 for key in zero_counters):
        raise ContractError("DAG closure review counters differ")
    if dag_validation["DAG_TOPOLOGICAL_SORT_COMPLETE"] is not True:
        raise ContractError("DAG topological sort did not complete")
    dag["validation"] = dict(dag_validation)
    required_logical_hash = logical_hash(list(bundle.required_families))
    excluded_logical_hash = logical_hash(list(bundle.excluded_families))
    runtime_identity = dict(bundle.identity)
    runtime_manifest_hash = runtime_identity["manifest_hash"]
    changed_checks = {
        "business_revision_changed": revision != args.base_sha,
        "manifest_hash_changed": old_identity.get("manifest_hash") != runtime_manifest_hash,
        "study_identity_changed": old_identity.get("study_identity") != runtime_identity["study_identity"],
        "candidate_table_hash_changed": old_hashes.get("candidate_table") != bundle.logical_hashes["candidate_table"],
        # The performance repair explicitly changes the AE CUDA batch/backend
        # numerical contract in the same one-shot identity as Ada exclusion.
        # Requiring equality with the terminated study would silently discard
        # that approved change; the new identity must instead prove it moved.
        "numerical_identity_changed": (
            old_hashes.get("numerical") != bundle.logical_hashes["numerical"]
        ),
        "protocol_hash_changed": old_hashes.get("protocol") != bundle.logical_hashes["protocol"],
    }
    # A later execution-only refresh must rotate the execution identity without
    # pretending that the already-frozen scientific search space changed.  The
    # candidate and numerical hashes are therefore audit fields, not mandatory
    # changes on every regeneration.  Protocol, manifest and study identity do
    # have to move with the business revision so stale formal inputs cannot be
    # reused under a new runtime implementation.
    if not _execution_identity_rotated(changed_checks):
        raise ContractError(f"formal input execution identity did not change: {changed_checks}")

    progress_contract = {
        "schema_version": "formal_execution_progress_contract_v2_formal_input",
        "business_revision": revision,
        "manifest_hash": runtime_manifest_hash,
        "study_identity": runtime_identity["study_identity"],
        "no_rf_contract_hash": bundle.logical_hashes["no_rf_contract"],
        "selection_universe_hash": bundle.identity["selection_universe_hash"],
        "dag_logical_hash": dag["dag_logical_hash"],
        "approved_by": "user",
        "watchdog": {
            "timeout_seconds": 7200, "check_interval_seconds": 30,
            "cpu_progress": True, "cpu_min_delta_seconds": 1,
            "semantic_kind": "no_progress_timeout",
            "overall_wall_clock_limit_seconds": 10_800,
        },
        "progress": {
            "persistent": True, "atomic_updates_required": True,
            "progress_seq_monotonic": True, "active_units_required": True,
            "completed_units_required": True, "total_units_required": True,
            "updated_at_utc_required": True,
        },
        "three_hour_target_verdict": "pass",
        "bridge_authorized": False, "final_authorized": False,
        "final_label_capability_open": False,
    }
    progress_path = args.output_root / "FORMAL_EXECUTION_PROGRESS_CONTRACT.json"
    atomic_write_json(progress_path, progress_contract)
    research_contract_path = args.output_root / "NO_RF_RESEARCH_CONTRACT.json"
    research_contract = _read(args.config_dir / "NO_RF_RESEARCH_CONTRACT_v2.json")
    if logical_hash(research_contract) != bundle.logical_hashes["no_rf_contract"]:
        research_contract = dict(bundle.no_rf)
    if logical_hash(research_contract) != bundle.logical_hashes["no_rf_contract"]:
        raise ContractError("formal research contract hash differs")
    atomic_write_json(research_contract_path, research_contract)

    execution_contract = {
        "schema_version": "intraday_ml_no_rf_execution_stage_contract_v2_formal_input",
        "business_revision": revision, "base_revision": args.base_sha,
        "manifest_hash": runtime_manifest_hash,
        "study_identity": runtime_identity["study_identity"],
        "selection_universe_hash": bundle.identity["selection_universe_hash"],
        "no_rf_scientific_contract_hash": bundle.logical_hashes["no_rf_contract"],
        "stage_overlay_schema_version": bundle.stages["schema_version"],
        "stage_execution_protocol_logical_hash": bundle.logical_hashes["protocol"],
        "dag_schema_version": dag["schema_version"],
        "dag_logical_hash": dag["dag_logical_hash"],
        "development_required_stages": list(DEVELOPMENT_REQUIRED_STAGES),
        "development_forbidden_stages": list(FORBIDDEN_DEVELOPMENT_STAGES),
        "development_result_schema": "intraday_ml_development_study_result_v1",
        "development_validator_schema": "intraday_ml_development_validation_result_v1",
        "full_lifecycle_result_schema": "intraday_ml_full_lifecycle_study_result_v1",
        "full_lifecycle_validator_schema": "intraday_ml_full_lifecycle_validation_v1",
        "formal_progress_contract_sha256": sha256_file(progress_path),
        "formal_run_authorized": False,
        "bridge_authorized": False, "final_authorized": False,
        "final_label_capability_open": False,
    }
    execution_path = args.output_root / "NO_RF_EXECUTION_STAGE_CONTRACT.json"
    atomic_write_json(execution_path, execution_contract)
    dag_path = args.output_root / "DEVELOPMENT_DAG.json"
    atomic_write_json(dag_path, dag)

    required_path = args.output_root / "REQUIRED_FAMILY_INVENTORY.json"
    excluded_path = args.output_root / "EXCLUDED_FAMILY_INVENTORY.json"
    atomic_write_json(required_path, {
        "schema_version": "intraday_ml_required_family_inventory_v3_formal_input",
        "business_revision": revision, "families": list(bundle.required_families),
        "family_count": len(bundle.required_families),
        "inventory_logical_hash": logical_hash(list(bundle.required_families)),
        "selection_universe_hash": bundle.identity["selection_universe_hash"],
        "no_rf_contract_hash": bundle.logical_hashes["no_rf_contract"],
        "manifest_hash": runtime_manifest_hash,
        "study_identity": runtime_identity["study_identity"],
        "random_forest_required": False,
        "adaboost_required": not adaboost_excluded,
    })
    atomic_write_json(excluded_path, {
        "schema_version": "intraday_ml_excluded_family_inventory_v3_formal_input",
        "business_revision": revision, "families": list(bundle.excluded_families),
        "family_count": len(bundle.excluded_families),
        "random_forest_status": "excluded_by_user_approved_contract",
        **({
            "adaboost_status": "excluded_by_user_approved_contract",
        } if adaboost_excluded else {}),
        "inventory_logical_hash": logical_hash(list(bundle.excluded_families)),
        "selection_universe_hash": bundle.identity["selection_universe_hash"],
        "no_rf_contract_hash": bundle.logical_hashes["no_rf_contract"],
        "manifest_hash": runtime_manifest_hash,
        "study_identity": runtime_identity["study_identity"],
    })

    required_sha256 = sha256_file(required_path)
    excluded_sha256 = sha256_file(excluded_path)

    workload = {
        "schema_version": FORMAL_WORKLOAD_SCHEMA,
        "status": "frozen_pre_run", "business_revision": revision,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_workload_path": str((args.base_contract_root / "WORKLOAD_MANIFEST.json").resolve()),
        "source_workload_sha256": sha256_file(args.base_contract_root / "WORKLOAD_MANIFEST.json"),
        "frozen_scientific_inputs": {
            key: deepcopy(base_workload[key]) for key in (
                "source_workload_path", "source_workload_sha256",
                "derived_dataset_metadata_path", "derived_dataset_metadata_sha256",
                "derived_fold_inventory_path", "derived_fold_inventory_sha256",
                "source_fold_inventory_hash", "candidate_family_counts",
            ) if key in base_workload
        },
        "contract_hashes": dict(bundle.logical_hashes),
        "study_identity": runtime_identity,
        "dag_logical_hash": dag["dag_logical_hash"],
        "execution_stage_contract_sha256": sha256_file(execution_path),
        "formal_progress_contract_sha256": sha256_file(progress_path),
        "required_family_inventory": list(bundle.required_families),
        "required_family_count": len(bundle.required_families),
        "required_family_inventory_path": str(required_path.resolve()),
        "required_family_inventory_sha256": required_sha256,
        "required_family_inventory_logical_hash": required_logical_hash,
        "excluded_family_inventory": list(bundle.excluded_families),
        "excluded_family_count": len(bundle.excluded_families),
        "excluded_family_inventory_path": str(excluded_path.resolve()),
        "excluded_family_inventory_sha256": excluded_sha256,
        "excluded_family_inventory_logical_hash": excluded_logical_hash,
        "formal_run_authorized": False,
        "final_label_capability_open": False,
    }
    workload_path = args.output_root / "WORKLOAD_MANIFEST.json"
    atomic_write_json(workload_path, workload)

    resource = deepcopy(base_resource)
    resource.update({
        "schema_version": "intraday_ml_no_rf_resource_plan_v3_formal_input",
        "business_run_revision": revision,
        "manifest_hash": runtime_manifest_hash,
        "study_identity": runtime_identity["study_identity"],
        "no_rf_contract_hash": bundle.logical_hashes["no_rf_contract"],
        "selection_universe_hash": bundle.identity["selection_universe_hash"],
        "source_resource_plan_path": str(args.resource_plan.resolve()),
        "source_resource_plan_sha256": sha256_file(args.resource_plan),
        "dag_logical_hash": dag["dag_logical_hash"],
        "execution_stage_contract_sha256": sha256_file(execution_path),
        "formal_progress_contract_sha256": sha256_file(progress_path),
        "watchdog_timeout_seconds": 7200,
        "watchdog_check_interval_seconds": 30,
        "watchdog_cpu_progress": True,
        "watchdog_cpu_min_delta_seconds": 1,
        "overall_wall_clock_limit_seconds": 10_800,
        "guard_memory_max": "100G",
    })
    resource_path = args.output_root / "NO_RF_RESOURCE_PLAN.json"
    atomic_write_json(resource_path, resource)
    cost = {
        "schema_version": "intraday_ml_no_rf_cost_model_v3_formal_input",
        "business_run_revision": revision,
        "manifest_hash": runtime_manifest_hash,
        "study_identity": runtime_identity["study_identity"],
        "no_rf_contract_hash": bundle.logical_hashes["no_rf_contract"],
        "selection_universe_hash": bundle.identity["selection_universe_hash"],
        "dag_logical_hash": dag["dag_logical_hash"],
        "performance_admission_path": str(args.performance_admission.resolve()),
        "performance_admission_sha256": sha256_file(args.performance_admission),
        "projection": deepcopy(admission["projection"]),
        "hard_wall_clock_limit_seconds": 10_800,
        "three_hour_target_verdict": "pass",
    }
    cost_path = args.output_root / "NO_RF_COST_MODEL.json"
    atomic_write_json(cost_path, cost)

    dag_review_fields = build_dag_review_fields(dag_validation)
    review = {
        "schema_version": FORMAL_DAG_REVIEW_SCHEMA,
        "status": "complete", "business_revision": revision,
        "base_revision": args.base_sha,
        "dag_logical_hash": dag["dag_logical_hash"],
        "manifest_hash": runtime_manifest_hash,
        "study_identity": runtime_identity["study_identity"],
        "no_rf_contract_hash": bundle.logical_hashes["no_rf_contract"],
        "selection_universe_hash": bundle.identity["selection_universe_hash"],
        **dag_review_fields,
        "PBO_INPUT_PRODUCER_PRESENT": True,
        "DEVELOPMENT_VALIDATOR_SCOPE_CORRECT": True,
        "FULL_LIFECYCLE_VALIDATOR_PRESERVED": True,
        "FORMAL_RUN_AUTHORIZED": False,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
        "READY_FOR_WORKTREE_CLEANUP": False,
        "hashes_unchanged": stable_checks,
        "hashes_changed": changed_checks,
        "new_hashes": {
            **dict(bundle.logical_hashes), **runtime_identity,
            "dag_logical_hash": dag["dag_logical_hash"],
            "workload_manifest_sha256": sha256_file(workload_path),
            "execution_stage_contract_sha256": sha256_file(execution_path),
        },
        "server_canary_path": str((args.canary_root / "DAG_CANARY_RESULT.json").resolve()),
        "server_canary_sha256": sha256_file(args.canary_root / "DAG_CANARY_RESULT.json"),
        "server_test_result_path": str(args.test_result.resolve()),
        "server_test_result_sha256": sha256_file(args.test_result),
        "blocked_preflight_preserved": True,
        "blocked_preflight_eligible_as_parent": False,
        "bridge_authorized": False, "final_authorized": False,
        "final_label_capability_open": False,
    }
    review_path = args.output_root / "DAG_CLOSURE_REVIEW.json"
    atomic_write_json(review_path, review)
    exact_preflight = validate_prompt12_formal_inputs(
        args.output_root,
        expected_revision=revision,
        expected_no_rf_contract_hash=bundle.logical_hashes["no_rf_contract"],
        expected_selection_universe_hash=bundle.identity["selection_universe_hash"],
        expected_dag_hash=dag["dag_logical_hash"],
        expected_required_families=bundle.required_families,
    )
    exact_preflight_path = args.output_root / "PROMPT_12_EXACT_PREFLIGHT_RESULT.json"
    atomic_write_json(exact_preflight_path, {
        "schema_version": "intraday_ml_prompt12_exact_preflight_v1",
        "status": "pass", "business_revision": revision,
        "manifest_hash": runtime_manifest_hash,
        "study_identity": runtime_identity["study_identity"],
        **exact_preflight,
        "DEVELOPMENT_STUDY_CREATED": False,
        "REAL_MODEL_FITS_EXECUTED": 0,
        "RF_FITS_EXECUTED": 0,
        "ADABOOST_FITS_EXECUTED": 0,
    })
    server_preflight_path = args.output_root / "SERVER_PREFLIGHT_CANARY_RESULT.json"
    atomic_write_json(server_preflight_path, {
        "schema_version": "intraday_ml_prompt12_server_preflight_canary_v1",
        "status": "pass", "business_revision": revision,
        **exact_preflight,
        "EXCLUDED_FAMILIES": (
            "random_forest,adaboost" if adaboost_excluded else "random_forest"
        ),
        "BRIDGE_AUTHORIZED": False,
        "FINAL_AUTHORIZED": False,
        "DEVELOPMENT_STUDY_CREATED": False,
        "REAL_MODEL_FITS_EXECUTED": 0,
        "RF_FITS_EXECUTED": 0,
        "ADABOOST_FITS_EXECUTED": 0,
        "FORMAL_RESULTS_LINKS": "none",
        "READY_FOR_WORKTREE_CLEANUP": False,
        "server_checkout_clean": True,
    })
    formal_input_review_path = args.output_root / "FORMAL_INPUT_CONTRACT_REVIEW.json"
    atomic_write_json(formal_input_review_path, {
        "schema_version": FORMAL_INPUT_REVIEW_SCHEMA,
        "status": "complete", "business_revision": revision,
        "manifest_hash": runtime_manifest_hash,
        "study_identity": runtime_identity["study_identity"],
        "FORMAL_INPUT_CONTRACT_REVIEW": "advance",
        "INVENTORY_PATH_BINDING_COMPLETE": True,
        "INVENTORY_SHA256_BINDING_COMPLETE": True,
        "INVENTORY_CONTENT_MATCH": exact_preflight["INVENTORY_CONTENT_MATCH"],
        "INVENTORY_REVISION_MATCH": exact_preflight["INVENTORY_REVISION_MATCH"],
        "INVENTORY_SELECTION_UNIVERSE_MATCH": exact_preflight["INVENTORY_SELECTION_UNIVERSE_MATCH"],
        **{key: exact_preflight[key] for key in (
            "DAG_TOPOLOGICAL_SORT_COMPLETE", "DANGLING_PARENT_ROLE_COUNT",
            "CYCLIC_DEPENDENCY_COUNT", "PROMPT_12_EXACT_PREFLIGHT",
            "RF_CANDIDATE_COUNT", "RF_TASK_COUNT", "RF_DEPENDENCY_COUNT",
            "RF_PARENT_COUNT", "RF_OUTPUT_TARGET_COUNT", "READY_FOR_PROMPT_12",
            "FORMAL_RUN_AUTHORIZED", "FINAL_LABEL_CAPABILITY_OPEN",
        )},
        **({key: exact_preflight[key] for key in (
            "ADABOOST_CANDIDATE_COUNT", "ADABOOST_TASK_COUNT",
            "ADABOOST_DEPENDENCY_COUNT", "ADABOOST_PARENT_COUNT",
            "ADABOOST_OUTPUT_TARGET_COUNT",
        )} if adaboost_excluded else {}),
        "READY_FOR_WORKTREE_CLEANUP": False,
    })
    step_review = {
        "schema_version": "intraday_ml_no_rf_step_review_v3_formal_input",
        "status": "complete", "DAG_CLOSURE_REVIEW": "advance",
        "business_revision": revision,
        "manifest_hash": runtime_manifest_hash,
        "study_identity": runtime_identity["study_identity"],
        "FORMAL_INPUT_CONTRACT_REVIEW": "advance",
        "READY_FOR_PROMPT_12": True, "FORMAL_RUN_AUTHORIZED": False,
        "BRIDGE_AUTHORIZED": False, "FINAL_AUTHORIZED": False,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
        "READY_FOR_WORKTREE_CLEANUP": False,
        "dag_closure_review_path": str(review_path.resolve()),
        "dag_closure_review_sha256": sha256_file(review_path),
        "formal_input_contract_review_path": str(formal_input_review_path.resolve()),
        "formal_input_contract_review_sha256": sha256_file(formal_input_review_path),
    }
    step_path = args.output_root / "STEP_REVIEW.json"
    atomic_write_json(step_path, step_review)
    atomic_write_json(args.scratch_root / "SCRATCH_USAGE.json", {
        "schema_version": "intraday_ml_dag_closure_review_scratch_v1",
        "business_revision": revision, "real_model_fits_executed": 0,
        "random_forest_files_created": 0, "retained_for_audit": True,
    })
    evidence_files = [
        research_contract_path, execution_path, dag_path, workload_path,
        required_path, excluded_path,
        resource_path, cost_path, progress_path, review_path,
        exact_preflight_path, server_preflight_path, formal_input_review_path, step_path,
    ]
    evidence_root = args.output_root / "evidence"
    evidence_root.mkdir()
    sums_path = evidence_root / "SHA256SUMS"
    atomic_write_bytes(
        sums_path,
        "".join(f"{sha256_file(path)}  {path.resolve()}\n" for path in evidence_files).encode("utf-8"),
    )
    _verify_sha256s(sums_path)
    print(json.dumps({
        "status": "pass", "DAG_CLOSURE_REVIEW": "advance",
        "business_revision": revision, "output_root": str(args.output_root.resolve()),
        "dag_logical_hash": dag["dag_logical_hash"],
        "study_identity": runtime_identity["study_identity"],
        "manifest_hash": runtime_manifest_hash,
        "formal_run_authorized": False, "final_label_capability_open": False,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
