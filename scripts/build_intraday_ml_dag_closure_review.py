#!/usr/bin/env python3
"""Regenerate Prompt-12 inputs for a reviewed no-RF DAG-closure revision."""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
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
        or canary.get("FINAL_LABEL_CAPABILITY_OPEN") is not False
        or tests.get("status") != "pass"
        or tests.get("full_intraday_ml_suite_passed") is not True
        or tests.get("compile_passed") is not True
        or tests.get("git_diff_check_passed") is not True
    ):
        raise ContractError("DAG canary or server verification evidence differs")

    bundle = load_no_rf_contract_bundle(args.config_dir)
    base_contract = _read(args.base_contract_root / "NO_RF_RESEARCH_CONTRACT.json")
    base_workload = _read(args.base_contract_root / "WORKLOAD_MANIFEST.json")
    base_resource = _read(args.base_contract_root / "NO_RF_RESOURCE_PLAN.json")
    base_cost = _read(args.base_contract_root / "NO_RF_COST_MODEL.json")
    if logical_hash(base_contract) != logical_hash(bundle.no_rf):
        raise ContractError("no-RF scientific contract changed during DAG closure")
    old_hashes = base_workload.get("contract_hashes", {})
    old_identity = base_workload.get("study_identity", {})
    stable_checks = {
        "no_rf_contract_hash_unchanged": old_hashes.get("no_rf_contract") == bundle.logical_hashes["no_rf_contract"],
        "candidate_table_hash_unchanged": old_hashes.get("candidate_table") == bundle.logical_hashes["candidate_table"],
        "numerical_hash_unchanged": old_hashes.get("numerical") == bundle.logical_hashes["numerical"],
        "design_hash_unchanged": old_identity.get("design_logical_hash") == bundle.identity["design_logical_hash"],
        "selection_universe_hash_unchanged": old_identity.get("selection_universe_hash") == bundle.identity["selection_universe_hash"],
    }
    if not all(stable_checks.values()):
        raise ContractError(f"scientific identity changed unexpectedly: {stable_checks}")
    changed_checks = {
        "protocol_hash_changed": old_hashes.get("protocol") != bundle.logical_hashes["protocol"],
        "manifest_hash_changed": old_identity.get("manifest_hash") != bundle.identity["manifest_hash"],
        "study_identity_changed": old_identity.get("study_identity") != bundle.identity["study_identity"],
    }
    if not all(changed_checks.values()):
        raise ContractError(f"execution identity did not change: {changed_checks}")

    args.output_root.mkdir(parents=True)
    args.scratch_root.mkdir(parents=True)
    graph = build_no_rf_development_dag(bundle.required_families)
    dag = graph.inventory_record()
    dag_validation = graph.validation_record()
    if any(dag_validation[key] != 0 for key in (
        "DANGLING_PARENT_ROLE_COUNT", "CYCLIC_DEPENDENCY_COUNT",
        "RF_CANDIDATE_COUNT", "RF_TASK_COUNT", "RF_DEPENDENCY_COUNT",
        "RF_PARENT_COUNT", "RF_OUTPUT_TARGET_COUNT",
    )):
        raise ContractError("DAG closure review counters differ")

    progress_contract = {
        "schema_version": "formal_execution_progress_contract_v1",
        "business_revision": revision,
        "approved_by": "user",
        "watchdog": {
            "timeout_seconds": 7200, "check_interval_seconds": 30,
            "cpu_progress": True, "cpu_min_delta_seconds": 1,
            "semantic_kind": "no_progress_timeout",
            "overall_wall_clock_limit_seconds": None,
        },
        "progress": {
            "persistent": True, "atomic_updates_required": True,
            "progress_seq_monotonic": True, "active_units_required": True,
            "completed_units_required": True, "total_units_required": True,
            "updated_at_utc_required": True,
        },
        "twelve_hour_target_verdict": "insufficient_evidence",
        "bridge_authorized": False, "final_authorized": False,
        "final_label_capability_open": False,
    }
    progress_path = args.output_root / "FORMAL_EXECUTION_PROGRESS_CONTRACT.json"
    atomic_write_json(progress_path, progress_contract)
    research_contract_path = args.output_root / "NO_RF_RESEARCH_CONTRACT.json"
    atomic_write_json(research_contract_path, dict(bundle.no_rf))

    execution_contract = {
        "schema_version": "intraday_ml_no_rf_execution_stage_contract_v1",
        "business_revision": revision, "base_revision": args.base_sha,
        "no_rf_scientific_contract_hash": logical_hash(bundle.no_rf),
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
        "schema_version": "intraday_ml_required_family_inventory_v2_dag_closure",
        "business_revision": revision, "families": list(bundle.required_families),
        "family_count": len(bundle.required_families),
        "inventory_logical_hash": logical_hash(list(bundle.required_families)),
        "random_forest_required": False,
    })
    atomic_write_json(excluded_path, {
        "schema_version": "intraday_ml_excluded_family_inventory_v2_dag_closure",
        "business_revision": revision, "families": ["random_forest"],
        "random_forest_status": "excluded_by_user_approved_contract",
        "inventory_logical_hash": logical_hash(["random_forest"]),
    })

    workload = {
        "schema_version": "intraday_ml_no_rf_development_workload_v2_dag_closure",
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
        "study_identity": dict(bundle.identity),
        "dag_logical_hash": dag["dag_logical_hash"],
        "execution_stage_contract_sha256": sha256_file(execution_path),
        "formal_progress_contract_sha256": sha256_file(progress_path),
        "required_family_inventory": list(bundle.required_families),
        "excluded_family_inventory": ["random_forest"],
        "formal_run_authorized": False,
        "final_label_capability_open": False,
    }
    workload_path = args.output_root / "WORKLOAD_MANIFEST.json"
    atomic_write_json(workload_path, workload)

    resource = deepcopy(base_resource)
    resource.update({
        "schema_version": "intraday_ml_no_rf_resource_plan_v2_dag_closure",
        "business_run_revision": revision,
        "source_resource_plan_path": str((args.base_contract_root / "NO_RF_RESOURCE_PLAN.json").resolve()),
        "source_resource_plan_sha256": sha256_file(args.base_contract_root / "NO_RF_RESOURCE_PLAN.json"),
        "dag_logical_hash": dag["dag_logical_hash"],
        "execution_stage_contract_sha256": sha256_file(execution_path),
        "formal_progress_contract_sha256": sha256_file(progress_path),
        "watchdog_timeout_seconds": 7200,
        "watchdog_check_interval_seconds": 30,
        "watchdog_cpu_progress": True,
        "watchdog_cpu_min_delta_seconds": 1,
        "overall_wall_clock_limit_seconds": None,
    })
    resource_path = args.output_root / "NO_RF_RESOURCE_PLAN.json"
    atomic_write_json(resource_path, resource)
    cost = deepcopy(base_cost)
    cost.update({
        "schema_version": "intraday_ml_no_rf_cost_model_v2_dag_closure",
        "business_run_revision": revision,
        "source_cost_model_path": str((args.base_contract_root / "NO_RF_COST_MODEL.json").resolve()),
        "source_cost_model_sha256": sha256_file(args.base_contract_root / "NO_RF_COST_MODEL.json"),
        "dag_closure_changes_cost_evidence": False,
        "twelve_hour_target_verdict": "insufficient_evidence",
    })
    cost_path = args.output_root / "NO_RF_COST_MODEL.json"
    atomic_write_json(cost_path, cost)

    review = {
        "schema_version": "intraday_ml_no_rf_dag_closure_review_v1",
        "status": "complete", "business_revision": revision,
        "base_revision": args.base_sha,
        "DAG_CLOSURE_REVIEW": "advance",
        "PBO_INPUT_PRODUCER_PRESENT": True,
        "DEVELOPMENT_VALIDATOR_SCOPE_CORRECT": True,
        "FULL_LIFECYCLE_VALIDATOR_PRESERVED": True,
        "DAG_TOPOLOGICAL_SORT_COMPLETE": True,
        "DANGLING_PARENT_ROLE_COUNT": 0,
        "RF_CANDIDATE_COUNT": 0, "RF_TASK_COUNT": 0,
        "RF_DEPENDENCY_COUNT": 0, "RF_PARENT_COUNT": 0,
        "RF_OUTPUT_TARGET_COUNT": 0,
        "READY_FOR_PROMPT_12": True,
        "FORMAL_RUN_AUTHORIZED": False,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
        "READY_FOR_WORKTREE_CLEANUP": False,
        "hashes_unchanged": stable_checks,
        "hashes_changed": changed_checks,
        "new_hashes": {
            **dict(bundle.logical_hashes), **dict(bundle.identity),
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
    step_review = {
        "schema_version": "intraday_ml_no_rf_step_review_v2_dag_closure",
        "status": "complete", "DAG_CLOSURE_REVIEW": "advance",
        "READY_FOR_PROMPT_12": True, "FORMAL_RUN_AUTHORIZED": False,
        "BRIDGE_AUTHORIZED": False, "FINAL_AUTHORIZED": False,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
        "READY_FOR_WORKTREE_CLEANUP": False,
        "dag_closure_review_path": str(review_path.resolve()),
        "dag_closure_review_sha256": sha256_file(review_path),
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
        resource_path, cost_path, progress_path, review_path, step_path,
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
        "study_identity": bundle.identity["study_identity"],
        "formal_run_authorized": False, "final_label_capability_open": False,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
