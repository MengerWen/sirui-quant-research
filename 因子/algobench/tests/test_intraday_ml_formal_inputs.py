from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import pytest

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.contracts import load_no_rf_contract_bundle
from algobench.ml.formal_inputs import (
    build_dag_review_fields,
    validate_prompt12_formal_inputs,
)


REVISION = "b" * 40
NO_RF_CONTRACT = {"schema_version": "fixture_no_rf_contract"}
NO_RF_HASH = logical_hash(NO_RF_CONTRACT)
SELECTION_HASH = "d" * 64
DAG_HASH = "e" * 64
REQUIRED = (
    "raw_ridge", "raw_lasso", "raw_elastic_net", "adaptive_lasso",
    "sparse_group_lasso", "pcr_ridge", "weighted_pls", "regression_tree",
    "pspline_gam", "ae_ridge", "raw_plus_ae_ridge", "adaboost",
    "hist_gbrt", "lightgbm", "xgboost",
)
REPO = Path(__file__).resolve().parents[3]
CONFIGS = REPO / "因子/algobench/configs"


def _validation(*, cyclic: int = 0, dangling: int = 0) -> dict[str, object]:
    return {
        "DAG_TOPOLOGICAL_SORT_COMPLETE": cyclic == 0 and dangling == 0,
        "DANGLING_PARENT_ROLE_COUNT": dangling,
        "CYCLIC_DEPENDENCY_COUNT": cyclic,
        "RF_CANDIDATE_COUNT": 0,
        "RF_TASK_COUNT": 0,
        "RF_DEPENDENCY_COUNT": 0,
        "RF_PARENT_COUNT": 0,
        "RF_OUTPUT_TARGET_COUNT": 0,
        "DAG_LOGICAL_HASH": DAG_HASH,
    }


def _write_bundle(root: Path) -> None:
    root.mkdir()
    identity = {
        "candidate_table_logical_hash": "2" * 64,
        "design_logical_hash": "3" * 64,
        "protocol_logical_hash": "4" * 64,
        "manifest_hash": "f" * 64,
        "selection_universe_hash": SELECTION_HASH,
    }
    identity["study_identity"] = logical_hash(identity)
    required = {
        "schema_version": "intraday_ml_required_family_inventory_v3_formal_input",
        "business_revision": REVISION,
        "families": list(REQUIRED),
        "family_count": len(REQUIRED),
        "inventory_logical_hash": logical_hash(list(REQUIRED)),
        "selection_universe_hash": SELECTION_HASH,
        "no_rf_contract_hash": NO_RF_HASH,
        "manifest_hash": identity["manifest_hash"],
        "study_identity": identity["study_identity"],
        "random_forest_required": False,
    }
    excluded = {
        "schema_version": "intraday_ml_excluded_family_inventory_v3_formal_input",
        "business_revision": REVISION,
        "families": ["random_forest"],
        "family_count": 1,
        "inventory_logical_hash": logical_hash(["random_forest"]),
        "selection_universe_hash": SELECTION_HASH,
        "no_rf_contract_hash": NO_RF_HASH,
        "manifest_hash": identity["manifest_hash"],
        "study_identity": identity["study_identity"],
        "random_forest_status": "excluded_by_user_approved_contract",
    }
    required_path = root / "REQUIRED_FAMILY_INVENTORY.json"
    excluded_path = root / "EXCLUDED_FAMILY_INVENTORY.json"
    atomic_write_json(required_path, required)
    atomic_write_json(excluded_path, excluded)
    dag = {
        "schema_version": "intraday_ml_no_rf_development_dag_v1",
        "dag_logical_hash": DAG_HASH,
        "validation": _validation(),
    }
    atomic_write_json(root / "DEVELOPMENT_DAG.json", dag)
    progress = {
        "schema_version": "formal_execution_progress_contract_v2_formal_input",
        "business_revision": REVISION,
        "manifest_hash": identity["manifest_hash"],
        "study_identity": identity["study_identity"],
        "no_rf_contract_hash": NO_RF_HASH,
        "selection_universe_hash": SELECTION_HASH,
        "dag_logical_hash": DAG_HASH,
        "watchdog": {
            "timeout_seconds": 7200, "check_interval_seconds": 30,
            "cpu_progress": True, "cpu_min_delta_seconds": 1,
            "semantic_kind": "no_progress_timeout",
            "overall_wall_clock_limit_seconds": 36_000,
        },
    }
    atomic_write_json(root / "FORMAL_EXECUTION_PROGRESS_CONTRACT.json", progress)
    execution = {
        "schema_version": "intraday_ml_no_rf_execution_stage_contract_v2_formal_input",
        "business_revision": REVISION,
        "manifest_hash": identity["manifest_hash"],
        "study_identity": identity["study_identity"],
        "no_rf_scientific_contract_hash": NO_RF_HASH,
        "selection_universe_hash": SELECTION_HASH,
        "dag_logical_hash": DAG_HASH,
        "formal_progress_contract_sha256": sha256_file(
            root / "FORMAL_EXECUTION_PROGRESS_CONTRACT.json"
        ),
        "formal_run_authorized": False,
        "final_label_capability_open": False,
    }
    atomic_write_json(root / "NO_RF_EXECUTION_STAGE_CONTRACT.json", execution)
    resource = {
        "schema_version": "intraday_ml_no_rf_resource_plan_v3_formal_input",
        "business_run_revision": REVISION,
        "manifest_hash": identity["manifest_hash"],
        "study_identity": identity["study_identity"],
        "no_rf_contract_hash": NO_RF_HASH,
        "selection_universe_hash": SELECTION_HASH,
        "dag_logical_hash": DAG_HASH,
        "watchdog_timeout_seconds": 7200,
        "watchdog_check_interval_seconds": 30,
        "watchdog_cpu_progress": True,
        "watchdog_cpu_min_delta_seconds": 1,
        "overall_wall_clock_limit_seconds": 36_000,
        "guard_memory_max": "100G",
    }
    atomic_write_json(root / "NO_RF_RESOURCE_PLAN.json", resource)
    atomic_write_json(root / "NO_RF_COST_MODEL.json", {
        "schema_version": "intraday_ml_no_rf_cost_model_v3_formal_input",
        "business_run_revision": REVISION,
        "manifest_hash": identity["manifest_hash"],
        "study_identity": identity["study_identity"],
        "no_rf_contract_hash": NO_RF_HASH,
        "selection_universe_hash": SELECTION_HASH,
        "dag_logical_hash": DAG_HASH,
    })
    atomic_write_json(root / "NO_RF_RESEARCH_CONTRACT.json", NO_RF_CONTRACT)
    workload = {
        "schema_version": "intraday_ml_no_rf_development_workload_v3_formal_input",
        "business_revision": REVISION,
        "contract_hashes": {"no_rf_contract": NO_RF_HASH},
        "study_identity": identity,
        "dag_logical_hash": DAG_HASH,
        "execution_stage_contract_sha256": sha256_file(
            root / "NO_RF_EXECUTION_STAGE_CONTRACT.json"
        ),
        "formal_progress_contract_sha256": sha256_file(
            root / "FORMAL_EXECUTION_PROGRESS_CONTRACT.json"
        ),
        "required_family_inventory": list(REQUIRED),
        "required_family_count": len(REQUIRED),
        "required_family_inventory_path": str(required_path.resolve()),
        "required_family_inventory_sha256": sha256_file(required_path),
        "required_family_inventory_logical_hash": required["inventory_logical_hash"],
        "excluded_family_inventory": ["random_forest"],
        "excluded_family_count": 1,
        "excluded_family_inventory_path": str(excluded_path.resolve()),
        "excluded_family_inventory_sha256": sha256_file(excluded_path),
        "excluded_family_inventory_logical_hash": excluded["inventory_logical_hash"],
        "formal_run_authorized": False,
        "final_label_capability_open": False,
    }
    atomic_write_json(root / "WORKLOAD_MANIFEST.json", workload)
    review = {
        "schema_version": "intraday_ml_no_rf_dag_closure_review_v2_formal_input",
        "business_revision": REVISION,
        "dag_logical_hash": DAG_HASH,
        "manifest_hash": identity["manifest_hash"],
        "study_identity": identity["study_identity"],
        **build_dag_review_fields(dag["validation"]),
        "FORMAL_RUN_AUTHORIZED": False,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
    }
    atomic_write_json(root / "DAG_CLOSURE_REVIEW.json", review)


def _validate(root: Path) -> dict[str, object]:
    return validate_prompt12_formal_inputs(
        root,
        expected_revision=REVISION,
        expected_no_rf_contract_hash=NO_RF_HASH,
        expected_selection_universe_hash=SELECTION_HASH,
        expected_dag_hash=DAG_HASH,
        expected_required_families=REQUIRED,
    )


def test_inventory_bindings_and_exact_prompt12_preflight_read_disk(tmp_path: Path) -> None:
    root = tmp_path / "review-output"
    _write_bundle(root)
    record = _validate(root)
    assert record == {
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
        "REQUIRED_FAMILY_COUNT": 15,
        "EXCLUDED_FAMILIES": "random_forest",
        "DAG_TOPOLOGICAL_SORT_COMPLETE": True,
        "DANGLING_PARENT_ROLE_COUNT": 0,
        "CYCLIC_DEPENDENCY_COUNT": 0,
        "RF_CANDIDATE_COUNT": 0,
        "RF_TASK_COUNT": 0,
        "RF_DEPENDENCY_COUNT": 0,
        "RF_PARENT_COUNT": 0,
        "RF_OUTPUT_TARGET_COUNT": 0,
        "PROMPT_12_EXACT_PREFLIGHT": "pass",
        "READY_FOR_PROMPT_12": True,
        "FORMAL_RUN_AUTHORIZED": False,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
    }


@pytest.mark.parametrize("failure", ["tamper", "old_path", "inline", "missing"])
def test_inventory_binding_fails_closed(tmp_path: Path, failure: str) -> None:
    root = tmp_path / "review-output"
    _write_bundle(root)
    workload_path = root / "WORKLOAD_MANIFEST.json"
    workload = json.loads(workload_path.read_text(encoding="utf-8"))
    required_path = root / "REQUIRED_FAMILY_INVENTORY.json"
    if failure == "tamper":
        payload = json.loads(required_path.read_text(encoding="utf-8"))
        payload["families"] = payload["families"][:-1]
        atomic_write_json(required_path, payload)
    elif failure == "old_path":
        old = tmp_path / "old-run"
        old.mkdir()
        old_path = old / required_path.name
        old_path.write_bytes(required_path.read_bytes())
        workload["required_family_inventory_path"] = str(old_path.resolve())
        workload["required_family_inventory_sha256"] = sha256_file(old_path)
        atomic_write_json(workload_path, workload)
    elif failure == "inline":
        workload["required_family_inventory"] = workload["required_family_inventory"][:-1]
        atomic_write_json(workload_path, workload)
    else:
        required_path.unlink()
    with pytest.raises(ContractError):
        _validate(root)


def test_missing_manifest_binding_is_not_replaced_by_filename_search(tmp_path: Path) -> None:
    root = tmp_path / "review-output"
    _write_bundle(root)
    workload_path = root / "WORKLOAD_MANIFEST.json"
    workload = json.loads(workload_path.read_text(encoding="utf-8"))
    workload.pop("required_family_inventory_path")
    workload.pop("required_family_inventory_sha256")
    atomic_write_json(workload_path, workload)
    assert (root / "REQUIRED_FAMILY_INVENTORY.json").is_file()
    with pytest.raises(ContractError):
        _validate(root)


def test_cycle_and_dangling_records_fail_review_closed() -> None:
    valid = build_dag_review_fields(_validation())
    assert valid["DAG_CLOSURE_REVIEW"] == "advance"
    assert valid["READY_FOR_PROMPT_12"] is True
    cycle = build_dag_review_fields(_validation(cyclic=1))
    assert cycle["DAG_TOPOLOGICAL_SORT_COMPLETE"] is False
    assert cycle["CYCLIC_DEPENDENCY_COUNT"] == 1
    assert cycle["DAG_CLOSURE_REVIEW"] == "repair_and_recheck"
    assert cycle["READY_FOR_PROMPT_12"] is False
    dangling = build_dag_review_fields(_validation(dangling=1))
    assert dangling["DANGLING_PARENT_ROLE_COUNT"] == 1
    assert dangling["DAG_CLOSURE_REVIEW"] == "repair_and_recheck"


def test_dag_hash_must_match_dag_workload_and_review(tmp_path: Path) -> None:
    root = tmp_path / "review-output"
    _write_bundle(root)
    review_path = root / "DAG_CLOSURE_REVIEW.json"
    review = json.loads(review_path.read_text(encoding="utf-8"))
    review["dag_logical_hash"] = "0" * 64
    atomic_write_json(review_path, review)
    with pytest.raises(ContractError, match="DAG"):
        _validate(root)


def _write_sums(path: Path, files: list[Path], *, relative_to: Path | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for item in files:
        name = item.resolve() if relative_to is None else item.resolve().relative_to(relative_to.resolve())
        lines.append(f"{sha256_file(item)}  {name}\n")
    path.write_text("".join(lines), encoding="utf-8")


def test_review_generator_writes_inventories_before_bound_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = load_no_rf_contract_bundle(CONFIGS)
    base = tmp_path / "base"
    base.mkdir()
    base_files = []
    for name, payload in (
        ("NO_RF_RESEARCH_CONTRACT.json", dict(bundle.no_rf)),
        ("WORKLOAD_MANIFEST.json", {
            "contract_hashes": {
                **dict(bundle.logical_hashes),
                "candidate_table": "0" * 64,
                "numerical": "1" * 64,
                "protocol": "2" * 64,
            },
            "study_identity": {
                **dict(bundle.identity),
                "manifest_hash": "3" * 64,
                "study_identity": "4" * 64,
            },
            "frozen_scientific_inputs": {"fixture": True},
            "required_family_inventory": list(bundle.required_families),
            "excluded_family_inventory": list(bundle.excluded_families),
        }),
        ("NO_RF_RESOURCE_PLAN.json", {"schema_version": "fixture_resource"}),
        ("NO_RF_COST_MODEL.json", {"schema_version": "fixture_cost"}),
    ):
        item = base / name
        atomic_write_json(item, payload)
        base_files.append(item)
    _write_sums(base / "evidence/SHA256SUMS", base_files)
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    blocked_result = blocked / "PREFLIGHT_FAILURE_REVIEW.json"
    atomic_write_json(blocked_result, {
        "validator_passed": False, "eligible_as_parent": False,
    })
    _write_sums(blocked / "evidence/SHA256SUMS", [blocked_result])
    canary = tmp_path / "canary"
    canary.mkdir()
    canary_result = canary / "DAG_CANARY_RESULT.json"
    atomic_write_json(canary_result, {
        "status": "pass", "business_run_revision": REVISION,
        "DAG_TOPOLOGICAL_SORT_COMPLETE": True,
        "DANGLING_PARENT_ROLE_COUNT": 0,
        "CYCLIC_DEPENDENCY_COUNT": 0,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
    })
    _write_sums(
        canary / "evidence/SHA256SUMS", [canary_result], relative_to=canary,
    )
    test_result = tmp_path / "SERVER_TEST_RESULT.json"
    atomic_write_json(test_result, {
        "status": "pass", "full_intraday_ml_suite_passed": True,
        "compile_passed": True, "git_diff_check_passed": True,
    })
    admission = tmp_path / "PERFORMANCE_ADMISSION.json"
    atomic_write_json(admission, {
        "status": "pass", "verdict": "pass", "business_revision": REVISION,
        "formal_development_launch_authorized": True,
        "projection": {"overlapped_schedule_seconds": 1.0},
    })
    resource_calibration = tmp_path / "RESOURCE_CALIBRATION.json"
    atomic_write_json(resource_calibration, {"schema_version": "fixture_calibration"})
    resource_plan = tmp_path / "RESOURCE_PLAN.json"
    atomic_write_json(resource_plan, {"schema_version": "fixture_resource"})
    backend = tmp_path / "BACKEND_FREEZE.json"
    atomic_write_json(backend, {"schema_version": "fixture_backend"})
    environment = tmp_path / "ENVIRONMENT_MANIFEST.json"
    atomic_write_json(environment, {"schema_version": "fixture_environment"})
    output = tmp_path / "new-output"
    scratch = tmp_path / "new-scratch"
    script = REPO / "scripts/build_intraday_ml_dag_closure_review.py"
    spec = importlib.util.spec_from_file_location("formal_input_generator", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "load_no_rf_contract_bundle", lambda _root: bundle)
    monkeypatch.setattr(
        module.subprocess,
        "check_output",
        lambda command, **_: REVISION + "\n" if "rev-parse" in command else "",
    )
    writes: list[str] = []
    original_write = module.atomic_write_json

    def tracked_write(path: Path, payload: dict[str, object]) -> str:
        writes.append(Path(path).name)
        return original_write(path, payload)

    monkeypatch.setattr(module, "atomic_write_json", tracked_write)
    monkeypatch.setattr(sys, "argv", [
        str(script), "--config-dir", str(CONFIGS),
        "--base-contract-root", str(base),
        "--blocked-preflight-root", str(blocked),
        "--canary-root", str(canary),
        "--test-result", str(test_result),
        "--output-root", str(output),
        "--scratch-root", str(scratch),
        "--business-revision", REVISION,
        "--base-sha", "a" * 40,
        "--performance-admission", str(admission),
        "--resource-calibration", str(resource_calibration),
        "--resource-plan", str(resource_plan),
        "--backend-freeze", str(backend),
        "--environment-manifest", str(environment),
    ])
    assert module.main() == 0
    assert writes.index("REQUIRED_FAMILY_INVENTORY.json") < writes.index("WORKLOAD_MANIFEST.json")
    assert writes.index("EXCLUDED_FAMILY_INVENTORY.json") < writes.index("WORKLOAD_MANIFEST.json")
    workload = json.loads((output / "WORKLOAD_MANIFEST.json").read_text(encoding="utf-8"))
    assert workload["required_family_inventory_path"] == str(
        (output / "REQUIRED_FAMILY_INVENTORY.json").resolve()
    )
    assert workload["excluded_family_inventory_path"] == str(
        (output / "EXCLUDED_FAMILY_INVENTORY.json").resolve()
    )
    assert workload["required_family_inventory_sha256"] == sha256_file(
        output / "REQUIRED_FAMILY_INVENTORY.json"
    )
    assert workload["excluded_family_inventory_sha256"] == sha256_file(
        output / "EXCLUDED_FAMILY_INVENTORY.json"
    )
    assert workload["study_identity"] == bundle.identity
    server_preflight_path = output / "SERVER_PREFLIGHT_CANARY_RESULT.json"
    server_preflight = json.loads(server_preflight_path.read_text(encoding="utf-8"))
    assert server_preflight["schema_version"] == "intraday_ml_prompt12_server_preflight_canary_v1"
    assert server_preflight["status"] == "pass"
    assert server_preflight["business_revision"] == REVISION
    assert server_preflight["PROMPT_12_EXACT_PREFLIGHT"] == "pass"
    assert server_preflight["READY_FOR_PROMPT_12"] is True
    assert server_preflight["FORMAL_RUN_AUTHORIZED"] is False
    assert server_preflight["DEVELOPMENT_STUDY_CREATED"] is False
    assert server_preflight["REAL_MODEL_FITS_EXECUTED"] == 0
    assert server_preflight["RF_FITS_EXECUTED"] == 0
    sums = (output / "evidence/SHA256SUMS").read_text(encoding="utf-8")
    assert str(server_preflight_path.resolve()) in sums
