"""Fail-closed disk validation for formal no-RF Development inputs."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .artifacts import sha256_file
from .contracts import ContractError, logical_hash
from .no_rf_contract import NO_RF_FAMILY


FORMAL_WORKLOAD_SCHEMA = "intraday_ml_no_rf_development_workload_v3_formal_input"
FORMAL_DAG_REVIEW_SCHEMA = "intraday_ml_no_rf_dag_closure_review_v2_formal_input"
FORMAL_INPUT_REVIEW_SCHEMA = "intraday_ml_formal_input_contract_review_v1"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_TOPOLOGY_FIELDS = (
    "DAG_TOPOLOGICAL_SORT_COMPLETE",
    "DANGLING_PARENT_ROLE_COUNT",
    "CYCLIC_DEPENDENCY_COUNT",
)
_RF_FIELDS = (
    "RF_CANDIDATE_COUNT",
    "RF_TASK_COUNT",
    "RF_DEPENDENCY_COUNT",
    "RF_PARENT_COUNT",
    "RF_OUTPUT_TARGET_COUNT",
)
_ADABOOST_FIELDS = (
    "ADABOOST_CANDIDATE_COUNT",
    "ADABOOST_TASK_COUNT",
    "ADABOOST_DEPENDENCY_COUNT",
    "ADABOOST_PARENT_COUNT",
    "ADABOOST_OUTPUT_TARGET_COUNT",
)
_BOUND_CONTRACTS = {
    "NO_RF_EXECUTION_STAGE_CONTRACT.json": (
        "intraday_ml_no_rf_execution_stage_contract_v2_formal_input", "business_revision",
    ),
    "NO_RF_RESOURCE_PLAN.json": (
        "intraday_ml_no_rf_resource_plan_v3_formal_input", "business_run_revision",
    ),
    "NO_RF_COST_MODEL.json": (
        "intraday_ml_no_rf_cost_model_v3_formal_input", "business_run_revision",
    ),
    "FORMAL_EXECUTION_PROGRESS_CONTRACT.json": (
        "formal_execution_progress_contract_v2_formal_input", "business_revision",
    ),
}


def _read_mapping(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot read formal input JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ContractError(f"formal input JSON root is not a mapping: {path}")
    return value


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def build_dag_review_fields(validation: Mapping[str, Any]) -> dict[str, Any]:
    """Copy the verified DAG counters into a fail-closed review gate."""

    missing = [
        key for key in (*_TOPOLOGY_FIELDS, *_RF_FIELDS)
        if key not in validation
    ]
    if missing:
        raise ContractError(f"DAG validation record lacks required fields: {missing}")
    topological = validation["DAG_TOPOLOGICAL_SORT_COMPLETE"]
    dangling = validation["DANGLING_PARENT_ROLE_COUNT"]
    cyclic = validation["CYCLIC_DEPENDENCY_COUNT"]
    ada_present = any(key in validation for key in _ADABOOST_FIELDS)
    counters = {
        key: validation.get(key, 0)
        for key in (*_TOPOLOGY_FIELDS[1:], *_RF_FIELDS, *_ADABOOST_FIELDS)
    }
    if topological not in (True, False) or any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0
        for value in counters.values()
    ):
        raise ContractError("DAG validation topology/RF counter types differ")
    adaboost_ready = (
        not ada_present
        or validation.get("ADABOOST_CANDIDATE_COUNT") == 1
        or all(validation.get(key, 0) == 0 for key in _ADABOOST_FIELDS)
    )
    ready = bool(
        topological is True
        and dangling == 0
        and cyclic == 0
        and all(validation.get(key, 0) == 0 for key in _RF_FIELDS)
        and adaboost_ready
    )
    return {
        "DAG_TOPOLOGICAL_SORT_COMPLETE": topological,
        "DANGLING_PARENT_ROLE_COUNT": dangling,
        "CYCLIC_DEPENDENCY_COUNT": cyclic,
        **{key: validation[key] for key in _RF_FIELDS},
        **({
            key: validation.get(key, 0) for key in _ADABOOST_FIELDS
        } if ada_present else {}),
        "DAG_CLOSURE_REVIEW": "advance" if ready else "repair_and_recheck",
        "READY_FOR_PROMPT_12": ready,
    }


def _validate_inventory(
    *,
    root: Path,
    workload: Mapping[str, Any],
    prefix: str,
    filename: str,
    expected_families: Sequence[str],
    expected_revision: str,
    expected_no_rf_contract_hash: str,
    expected_selection_universe_hash: str,
    expected_manifest_hash: str,
    expected_study_identity: str,
) -> tuple[dict[str, Any], str]:
    path_key = f"{prefix}_family_inventory_path"
    digest_key = f"{prefix}_family_inventory_sha256"
    logical_key = f"{prefix}_family_inventory_logical_hash"
    count_key = f"{prefix}_family_count"
    inline_key = f"{prefix}_family_inventory"
    path_value = workload.get(path_key)
    digest = workload.get(digest_key)
    if not isinstance(path_value, str) or not path_value or not _is_digest(digest):
        raise ContractError(f"{prefix} inventory path/SHA-256 binding is absent")
    path = Path(path_value)
    if not path.is_absolute():
        raise ContractError(f"{prefix} inventory path is not absolute")
    expected_path = (root / filename).resolve()
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise ContractError(f"{prefix} inventory file is absent: {path}") from exc
    if resolved != expected_path or resolved.parent != root:
        raise ContractError(f"{prefix} inventory path is outside this review output")
    if sha256_file(resolved) != digest:
        raise ContractError(f"{prefix} inventory SHA-256 differs")
    inventory = _read_mapping(resolved)
    expected = list(expected_families)
    expected_logical = logical_hash(expected)
    expected_schema = (
        "intraday_ml_required_family_inventory_v3_formal_input"
        if prefix == "required"
        else "intraday_ml_excluded_family_inventory_v3_formal_input"
    )
    if (
        inventory.get("schema_version") != expected_schema
        or inventory.get("business_revision") != expected_revision
        or inventory.get("families") != expected
        or inventory.get("family_count") != len(expected)
        or inventory.get("inventory_logical_hash") != expected_logical
        or inventory.get("no_rf_contract_hash") != expected_no_rf_contract_hash
        or inventory.get("selection_universe_hash") != expected_selection_universe_hash
        or inventory.get("manifest_hash") != expected_manifest_hash
        or inventory.get("study_identity") != expected_study_identity
        or workload.get(inline_key) != expected
        or workload.get(count_key) != len(expected)
        or workload.get(logical_key) != expected_logical
    ):
        raise ContractError(f"{prefix} inventory content/identity differs")
    return inventory, str(digest)


def validate_prompt12_formal_inputs(
    output_root: str | Path,
    *,
    expected_revision: str,
    expected_no_rf_contract_hash: str,
    expected_selection_universe_hash: str,
    expected_dag_hash: str,
    expected_required_families: Sequence[str],
) -> dict[str, Any]:
    """Re-read the complete Prompt-12 input gate from one output directory."""

    root = Path(output_root).resolve()
    workload = _read_mapping(root / "WORKLOAD_MANIFEST.json")
    dag = _read_mapping(root / "DEVELOPMENT_DAG.json")
    review = _read_mapping(root / "DAG_CLOSURE_REVIEW.json")
    if workload.get("schema_version") != FORMAL_WORKLOAD_SCHEMA:
        raise ContractError("legacy or unknown formal workload schema")
    identity = workload.get("study_identity")
    hashes = workload.get("contract_hashes")
    if not isinstance(identity, dict) or not isinstance(hashes, dict):
        raise ContractError("formal workload identity mappings are absent")
    identity_without_study = {
        key: value for key, value in identity.items() if key != "study_identity"
    }
    if (
        set(identity) != {
            "candidate_table_logical_hash", "design_logical_hash",
            "protocol_logical_hash", "manifest_hash",
            "selection_universe_hash", "study_identity",
        }
        or any(not _is_digest(value) for value in identity.values())
        or identity.get("study_identity") != logical_hash(identity_without_study)
    ):
        raise ContractError("formal workload manifest/study identity is invalid")
    if (
        workload.get("business_revision") != expected_revision
        or hashes.get("no_rf_contract") != expected_no_rf_contract_hash
        or identity.get("selection_universe_hash") != expected_selection_universe_hash
        or workload.get("dag_logical_hash") != expected_dag_hash
        or dag.get("dag_logical_hash") != expected_dag_hash
        or review.get("dag_logical_hash") != expected_dag_hash
        or review.get("business_revision") != expected_revision
        or review.get("schema_version") != FORMAL_DAG_REVIEW_SCHEMA
        or review.get("manifest_hash") != identity.get("manifest_hash")
        or review.get("study_identity") != identity.get("study_identity")
    ):
        raise ContractError("formal input revision/contract/DAG identity differs")
    research_contract = _read_mapping(root / "NO_RF_RESEARCH_CONTRACT.json")
    if logical_hash(research_contract) != expected_no_rf_contract_hash:
        raise ContractError("formal no-RF research contract hash differs")
    bound_contracts: dict[str, dict[str, Any]] = {}
    for filename, (schema, revision_key) in _BOUND_CONTRACTS.items():
        item = _read_mapping(root / filename)
        if (
            item.get("schema_version") != schema
            or item.get(revision_key) != expected_revision
            or item.get("manifest_hash") != identity.get("manifest_hash")
            or item.get("study_identity") != identity.get("study_identity")
            or item.get("no_rf_contract_hash", item.get("no_rf_scientific_contract_hash"))
            != expected_no_rf_contract_hash
            or item.get("selection_universe_hash") != expected_selection_universe_hash
            or item.get("dag_logical_hash") != expected_dag_hash
        ):
            raise ContractError(f"formal bound contract identity differs: {filename}")
        bound_contracts[filename] = item
    execution = bound_contracts["NO_RF_EXECUTION_STAGE_CONTRACT.json"]
    progress = bound_contracts["FORMAL_EXECUTION_PROGRESS_CONTRACT.json"]
    resource = bound_contracts["NO_RF_RESOURCE_PLAN.json"]
    if (
        workload.get("execution_stage_contract_sha256")
        != sha256_file(root / "NO_RF_EXECUTION_STAGE_CONTRACT.json")
        or workload.get("formal_progress_contract_sha256")
        != sha256_file(root / "FORMAL_EXECUTION_PROGRESS_CONTRACT.json")
        or execution.get("formal_progress_contract_sha256")
        != sha256_file(root / "FORMAL_EXECUTION_PROGRESS_CONTRACT.json")
        or execution.get("formal_run_authorized") is not False
        or execution.get("final_label_capability_open") is not False
        or progress.get("watchdog") != {
            "timeout_seconds": 7200,
            "check_interval_seconds": 30,
            "cpu_progress": True,
            "cpu_min_delta_seconds": 1,
            "semantic_kind": "no_progress_timeout",
            "overall_wall_clock_limit_seconds": 10_800,
        }
        or resource.get("watchdog_timeout_seconds") != 7200
        or resource.get("watchdog_check_interval_seconds") != 30
        or resource.get("watchdog_cpu_progress") is not True
        or resource.get("watchdog_cpu_min_delta_seconds") != 1
        or resource.get("overall_wall_clock_limit_seconds") != 10_800
        or resource.get("guard_memory_max") != "100G"
    ):
        raise ContractError("formal execution/resource/progress contract differs")
    _validate_inventory(
        root=root,
        workload=workload,
        prefix="required",
        filename="REQUIRED_FAMILY_INVENTORY.json",
        expected_families=expected_required_families,
        expected_revision=expected_revision,
        expected_no_rf_contract_hash=expected_no_rf_contract_hash,
        expected_selection_universe_hash=expected_selection_universe_hash,
        expected_manifest_hash=str(identity["manifest_hash"]),
        expected_study_identity=str(identity["study_identity"]),
    )
    _validate_inventory(
        root=root,
        workload=workload,
        prefix="excluded",
        filename="EXCLUDED_FAMILY_INVENTORY.json",
        expected_families=(
            (NO_RF_FAMILY, "adaboost")
            if "adaboost" not in expected_required_families
            else (NO_RF_FAMILY,)
        ),
        expected_revision=expected_revision,
        expected_no_rf_contract_hash=expected_no_rf_contract_hash,
        expected_selection_universe_hash=expected_selection_universe_hash,
        expected_manifest_hash=str(identity["manifest_hash"]),
        expected_study_identity=str(identity["study_identity"]),
    )
    validation = dag.get("validation")
    if not isinstance(validation, dict) or validation.get("DAG_LOGICAL_HASH") != expected_dag_hash:
        raise ContractError("verified DAG validation record/hash is absent")
    expected_review_fields = build_dag_review_fields(validation)
    for key, value in expected_review_fields.items():
        if review.get(key) != value:
            raise ContractError(f"DAG review did not copy verified DAG field: {key}")
    if (
        workload.get("formal_run_authorized") is not False
        or workload.get("final_label_capability_open") is not False
        or review.get("FORMAL_RUN_AUTHORIZED") is not False
        or review.get("FINAL_LABEL_CAPABILITY_OPEN") is not False
        or expected_review_fields["READY_FOR_PROMPT_12"] is not True
    ):
        raise ContractError("formal authorization/capability/preflight gate differs")
    return {
        "REQUIRED_FAMILY_INVENTORY_PATH_PRESENT": True,
        "REQUIRED_FAMILY_INVENTORY_SHA256_PRESENT": True,
        "REQUIRED_FAMILY_INVENTORY_SHA256_VALID": True,
        "EXCLUDED_FAMILY_INVENTORY_PATH_PRESENT": True,
        "EXCLUDED_FAMILY_INVENTORY_SHA256_PRESENT": True,
        "EXCLUDED_FAMILY_INVENTORY_SHA256_VALID": True,
        "REQUIRED_FAMILY_INVENTORY_BOUND": True,
        "EXCLUDED_FAMILY_INVENTORY_BOUND": True,
        "INVENTORY_FILE_HASHES_VALID": True,
        "INLINE_AND_FILE_INVENTORIES_EQUAL": True,
        "INVENTORY_CONTENT_MATCH": True,
        "INVENTORY_REVISION_MATCH": True,
        "INVENTORY_SELECTION_UNIVERSE_MATCH": True,
        "REQUIRED_FAMILY_COUNT": len(tuple(expected_required_families)),
        "EXCLUDED_FAMILIES": (
            f"{NO_RF_FAMILY},adaboost"
            if "adaboost" not in expected_required_families
            else NO_RF_FAMILY
        ),
        **{
            key: expected_review_fields[key]
            for key in (*_TOPOLOGY_FIELDS, *_RF_FIELDS)
        },
        **({
            key: expected_review_fields[key] for key in _ADABOOST_FIELDS
        } if "adaboost" not in expected_required_families else {}),
        "PROMPT_12_EXACT_PREFLIGHT": "pass",
        "READY_FOR_PROMPT_12": True,
        "FORMAL_RUN_AUTHORIZED": False,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
    }
