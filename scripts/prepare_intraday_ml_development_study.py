#!/usr/bin/env python3
"""Create one exclusive formal no-RF Development study and global launcher."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import (
    atomic_write_json, create_no_rf_study_manifest, sha256_file,
    update_study_manifest,
)
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle, logical_hash
from algobench.ml.development_controller import (
    bind_formal_development_authorization, build_controller_plan,
    render_global_launcher, validate_controller_plan,
)
from algobench.ml.development_dag import build_no_rf_development_dag
from algobench.ml.formal_inputs import validate_prompt12_formal_inputs


FORMAL_SNAPSHOTS = (
    "REQUIRED_FAMILY_INVENTORY.json", "EXCLUDED_FAMILY_INVENTORY.json",
    "WORKLOAD_MANIFEST.json", "DEVELOPMENT_DAG.json",
    "NO_RF_EXECUTION_STAGE_CONTRACT.json", "NO_RF_RESOURCE_PLAN.json",
    "NO_RF_COST_MODEL.json", "FORMAL_EXECUTION_PROGRESS_CONTRACT.json",
    "NO_RF_RESEARCH_CONTRACT.json", "DAG_CLOSURE_REVIEW.json",
    "FORMAL_INPUT_CONTRACT_REVIEW.json", "STEP_REVIEW.json",
    "PROMPT_12_EXACT_PREFLIGHT_RESULT.json", "SERVER_PREFLIGHT_CANARY_RESULT.json",
)

NETWORK_SCRATCH_FILESYSTEMS = frozenset({
    "s3fs", "fuse.s3fs", "nfs", "nfs4", "cifs", "smb3", "sshfs",
})


def _filesystem_type(path: Path) -> str:
    """Resolve the longest Linux mountpoint covering an existing path."""

    resolved = path.resolve()
    if os.name == "nt":  # pragma: no cover - formal runtime is Linux.
        return "windows"
    rows: list[tuple[int, str]] = []
    for line in Path("/proc/mounts").read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        mount = Path(fields[1].replace("\\040", " ")).resolve()
        try:
            resolved.relative_to(mount)
        except ValueError:
            continue
        rows.append((len(mount.parts), fields[2]))
    if not rows:
        raise ContractError(f"scratch filesystem mount is unresolved: {resolved}")
    return max(rows)[1]


def _require_local_execution_filesystem(
    path: Path,
    *,
    role: str,
    filesystem_resolver: object = _filesystem_type,
) -> str:
    """Reject lazy/network filesystems from the measured execution path."""

    resolver = filesystem_resolver
    if not callable(resolver):
        raise ContractError("filesystem resolver is not callable")
    filesystem = str(resolver(path))
    if (
        filesystem in NETWORK_SCRATCH_FILESYSTEMS
        or filesystem.startswith("fuse.")
    ):
        raise ContractError(
            f"formal {role} must use a local filesystem, not "
            f"{filesystem}: {path}"
        )
    return filesystem


def _read(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ContractError(f"expected JSON object: {path}")
    return value


def _package_versions() -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    for name in (
        "numpy", "pandas", "pyarrow", "scipy", "scikit-learn", "lightgbm",
        "xgboost", "torch", "shap", "psutil", "joblib", "threadpoolctl",
    ):
        try:
            result[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            result[name] = None
    return result


def _verify_sha256s(path: Path, root: Path) -> None:
    if not path.is_file():
        raise ContractError("formal input SHA256SUMS is absent")
    for line in path.read_text(encoding="ascii").splitlines():
        digest, marker, name = line.partition("  ")
        if marker != "  " or len(digest) != 64 or not name:
            raise ContractError("formal input SHA256SUMS line is invalid")
        target = Path(name)
        if not target.is_absolute():
            target = root / target
        if not target.is_file() or sha256_file(target) != digest:
            raise ContractError(f"formal input SHA256SUMS check failed: {name}")


def _runtime_sha256s(runtime: Path, paths: list[Path]) -> None:
    lines = [f"{sha256_file(path)}  {path}\n" for path in paths]
    (runtime / "SHA256SUMS").write_text("".join(lines), encoding="ascii")


def _formal_run_decision(
    *, initial_approved_revision: str, business_revision: str,
    study_identity: str,
) -> dict[str, object]:
    return {
        "schema_version": "intraday_ml_formal_run_decision_v1",
        "AUTHORIZED_BY": "user",
        "AUTHORIZATION_SCOPE": "complete_no_rf_development_only",
        "INITIAL_APPROVED_REVISION": initial_approved_revision,
        "BUSINESS_RUN_REVISION": business_revision,
        "REVISION_CHANGED_DURING_RUN": initial_approved_revision != business_revision,
        "APPROVED_STUDY_IDENTITY": study_identity,
        "FORMAL_RUN_AUTHORIZED": True,
        "AUTO_DIAGNOSE_AUTHORIZED": True,
        "AUTO_REPAIR_AUTHORIZED": True,
        "DESIGN_FREEZE_AUTHORIZED": False,
        "BRIDGE_AUTHORIZED": False,
        "FINAL_AUTHORIZED": False,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
        "authorized_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-root", type=Path, required=True)
    parser.add_argument("--study-parent", type=Path, required=True)
    parser.add_argument("--scratch-parent", type=Path, required=True)
    parser.add_argument("--runtime-venv", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--initial-approved-revision", required=True)
    parser.add_argument("--performance-admission", type=Path, required=True)
    parser.add_argument("--resource-calibration", type=Path, required=True)
    parser.add_argument("--backend-freeze", type=Path, required=True)
    parser.add_argument("--environment-manifest", type=Path, required=True)
    parser.add_argument("--study-id")
    args = parser.parse_args()

    performance_admission = _read(args.performance_admission.resolve())
    resource_calibration = _read(args.resource_calibration.resolve())
    backend_freeze = _read(args.backend_freeze.resolve())
    frozen_environment = _read(args.environment_manifest.resolve())
    if (
        performance_admission.get("status") != "pass"
        or performance_admission.get("verdict") != "pass"
        or performance_admission.get("synthetic_or_sampled_data_used") is not False
        or resource_calibration.get("schema_version") != "intraday_ml_resource_calibration_v2"
        or resource_calibration.get("status") != "pass"
        or resource_calibration.get("synthetic_or_sampled_data_used") is not False
        or backend_freeze.get("schema_version") != "intraday_ml_backend_freeze_v1"
        or backend_freeze.get("status") != "pass"
        or backend_freeze.get("cross_backend_equivalence_claimed") is not False
        or frozen_environment.get("schema_version") != "intraday_ml_environment_manifest_v1"
        or frozen_environment.get("repo_revision") != args.expected_revision
    ):
        raise ContractError("performance/resource/backend admission artifacts are not passing")
    frozen_dataset_row = performance_admission.get(
        "frozen_real_data", {}
    ).get("dataset_manifest", {})
    frozen_dataset_manifest = Path(str(
        frozen_dataset_row.get("path", "")
    )).resolve()
    frozen_dataset_root = frozen_dataset_manifest.parent.parent
    frozen_fold_inventory = frozen_dataset_root / "NESTED_FOLDS.json"
    if (
        not frozen_dataset_manifest.is_file()
        or sha256_file(frozen_dataset_manifest)
        != frozen_dataset_row.get("sha256")
        or not frozen_fold_inventory.is_file()
        or not (
            frozen_dataset_root
            / "dataset/features_same_day_robust_z_clip10"
        ).is_dir()
        or not (
            frozen_dataset_root / "dataset/labels_development"
        ).is_dir()
    ):
        raise ContractError("admitted frozen full-real dataset is unavailable")

    input_root = args.input_root.resolve()
    workload = _read(input_root / "WORKLOAD_MANIFEST.json")
    revision = str(args.expected_revision)
    initial_revision = str(args.initial_approved_revision)
    if subprocess.run(
        ["git", "merge-base", "--is-ancestor", initial_revision, revision],
        cwd=ROOT, check=False,
    ).returncode != 0:
        raise ContractError("business revision is not an ordinary descendant of initial approval")
    if workload.get("business_revision") != revision:
        raise ContractError("formal input business revision differs")
    identities = workload.get("study_identity")
    hashes = workload.get("contract_hashes")
    required = tuple(str(value) for value in workload.get("required_family_inventory", ()))
    if not isinstance(identities, dict) or not isinstance(hashes, dict):
        raise ContractError("formal workload identity mappings are absent")
    validate_prompt12_formal_inputs(
        input_root,
        expected_revision=revision,
        expected_no_rf_contract_hash=str(hashes["no_rf_contract"]),
        expected_selection_universe_hash=str(identities["selection_universe_hash"]),
        expected_dag_hash=str(workload["dag_logical_hash"]),
        expected_required_families=required,
    )
    sums_path = input_root / "evidence/SHA256SUMS"
    _verify_sha256s(sums_path, input_root)

    config_dir = ROOT / "因子/algobench/configs"
    os.environ.update({
        "ALGOBENCH_ML_V2_ACTIVATION": "formal",
        "ALGOBENCH_ML_PERFORMANCE_ADMISSION": str(args.performance_admission.resolve()),
        "ALGOBENCH_ML_RESOURCE_CALIBRATION": str(args.resource_calibration.resolve()),
        "ALGOBENCH_ML_BACKEND_FREEZE": str(args.backend_freeze.resolve()),
        "ALGOBENCH_ML_ENVIRONMENT_MANIFEST": str(args.environment_manifest.resolve()),
    })
    bundle = load_no_rf_contract_bundle(config_dir)
    stable = {
        "candidate_table_logical_hash", "design_logical_hash",
        "protocol_logical_hash", "selection_universe_hash",
    }
    if (
        required != bundle.required_families
        or tuple(workload.get("excluded_family_inventory", ())) != bundle.excluded_families
        or str(hashes["no_rf_contract"]) != bundle.logical_hashes["no_rf_contract"]
        or any(identities.get(key) != bundle.identity.get(key) for key in stable)
    ):
        raise ContractError("formal input scientific identity differs from checked-in no-RF contract")
    dag = build_no_rf_development_dag(required)
    controller_plan = build_controller_plan(dag, business_revision=revision)
    controller_review = validate_controller_plan(controller_plan, dag)
    if dag.inventory_record()["dag_logical_hash"] != workload.get("dag_logical_hash"):
        raise ContractError("checked-in executable DAG differs from formal input DAG")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    study_id = args.study_id or f"mlnorf_development_{stamp}_{revision[:8]}"
    study_root = args.study_parent.resolve() / study_id
    scratch_root = args.scratch_parent.resolve() / study_id
    scratch_filesystem = _require_local_execution_filesystem(
        args.scratch_parent, role="hot scratch",
    )
    runtime_filesystem = _require_local_execution_filesystem(
        args.runtime_venv, role="execution runtime",
    )
    runtime_python = args.runtime_venv.resolve() / "bin/python"
    if not runtime_python.is_file():
        raise ContractError(f"local execution runtime python is absent: {runtime_python}")
    if study_root.exists() or scratch_root.exists():
        raise ContractError("formal study/scratch identity must be new")
    create_no_rf_study_manifest(
        study_root, study_id, revision, no_rf_contract=bundle.no_rf,
        identity=identities, required_families=required,
        excluded_families=bundle.excluded_families,
    )
    scratch_root.mkdir(parents=True)
    contracts = study_root / "contracts"
    runtime = study_root / "runtime"
    reviews = study_root / "reviews"
    for directory in (contracts, runtime, reviews, study_root / "evidence"):
        directory.mkdir()
    for name in FORMAL_SNAPSHOTS:
        source = input_root / name
        if not source.is_file():
            raise ContractError(f"formal input snapshot is absent: {name}")
        shutil.copy2(source, contracts / name)
    shutil.copy2(sums_path, contracts / "INPUT_SHA256SUMS")

    formal_decision = _formal_run_decision(
        initial_approved_revision=initial_revision,
        business_revision=revision,
        study_identity=str(identities["study_identity"]),
    )
    decision_path = contracts / "FORMAL_RUN_DECISION.json"
    atomic_write_json(decision_path, formal_decision)
    plan_path = runtime / "CONTROLLER_PLAN.json"
    atomic_write_json(plan_path, controller_plan)
    gate_path = runtime / "CONTROLLER_PLAN_REVIEW.json"
    atomic_write_json(gate_path, controller_review)
    manifest_path = study_root / "STUDY_MANIFEST.json"
    manifest_sha256 = sha256_file(manifest_path)
    update_study_manifest(
        study_root,
        expected_sha256=manifest_sha256,
        mutate=lambda manifest: bind_formal_development_authorization(
            manifest,
            business_revision=revision,
            dag_logical_hash=str(workload["dag_logical_hash"]),
            controller_plan_sha256=sha256_file(plan_path),
            formal_run_decision_sha256=sha256_file(decision_path),
        ),
    )

    environment_path = runtime / "ENVIRONMENT_MANIFEST.json"
    atomic_write_json(environment_path, {
        "schema_version": "intraday_ml_formal_environment_v1",
        "business_revision": revision,
        "python_executable": str((args.runtime_venv / "bin/python").resolve()),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "packages": _package_versions(),
        "hot_scratch_filesystem": scratch_filesystem,
        "hot_scratch_network_filesystem": False,
        "execution_runtime_filesystem": runtime_filesystem,
        "execution_runtime_network_filesystem": False,
        "performance_admission_sha256": sha256_file(args.performance_admission),
        "resource_calibration_sha256": sha256_file(args.resource_calibration),
        "backend_freeze_sha256": sha256_file(args.backend_freeze),
        "frozen_environment_manifest_sha256": sha256_file(args.environment_manifest),
        "final_label_capability_open": False,
    })
    source_root = Path(str(bundle.main["source"]["source_run_root"])).resolve()
    source_result = source_root / "FORMAL_STUDY_RESULT.json"
    interval = source_root / "run/history_contract/INTERVAL_CONTRACT.json"
    if not source_result.is_file() or not interval.is_file():
        raise ContractError("frozen source evidence is absent")
    source_capability_path = contracts / "SOURCE_CAPABILITY_MANIFEST.json"
    atomic_write_json(source_capability_path, {
        "schema_version": "intraday_ml_source_capability_manifest_v1",
        "source_root": str(source_root),
        "formal_study_result_sha256": sha256_file(source_result),
        "interval_contract_sha256": sha256_file(interval),
        "allowed_phase": "development_only",
        "bridge_labels_open": False,
        "final_labels_open": False,
    })
    frozen_dataset_capability_path = (
        contracts / "FROZEN_DEVELOPMENT_DATASET_CAPABILITY_MANIFEST.json"
    )
    atomic_write_json(frozen_dataset_capability_path, {
        "schema_version": (
            "intraday_ml_frozen_development_dataset_capability_v1"
        ),
        "dataset_root": str(frozen_dataset_root),
        "dataset_manifest_path": str(frozen_dataset_manifest),
        "dataset_manifest_sha256": sha256_file(frozen_dataset_manifest),
        "fold_inventory_path": str(frozen_fold_inventory),
        "fold_inventory_sha256": sha256_file(frozen_fold_inventory),
        "source": "passing_real_data_performance_admission",
        "all_rows_used": True,
        "development_date_count": 292,
        "feature_count": 127,
        "bridge_labels_open": False,
        "final_labels_open": False,
    })

    run_id = f"mlnorf_controller_{stamp}_{revision[:8]}"
    run_root = study_root / "runs" / run_id
    run_root.mkdir()
    progress_path = runtime / "DEVELOPMENT_PROGRESS.json"
    atomic_write_json(progress_path, {
        "schema_version": "intraday_ml_global_development_progress_v1",
        "study_id": study_id, "run_id": run_id, "status": "prepared",
        "progress_seq": 0, "completed_units": 0, "total_units": len(dag.specs),
        "active_units": [], "failed_units": [], "retry_queue": [],
        "rf_dispatched_count": 0, "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    })
    controller_contract_path = runtime / "CONTROLLER_CONTRACT.json"
    atomic_write_json(controller_contract_path, {
        "schema_version": "intraday_ml_no_rf_development_controller_contract_v1",
        "study_id": study_id, "study_root": str(study_root),
        "global_run_id": run_id, "global_run_root": str(run_root),
        "scratch_root": str(scratch_root), "input_root": str(input_root),
        "business_revision": revision, "runtime_venv": str(args.runtime_venv.resolve()),
        "config_dir": str(config_dir.resolve()), "source_root": str(source_root),
        "source_capability_manifest": str(source_capability_path),
        "environment_manifest": str(environment_path),
        "initial_step_review": str(contracts / "STEP_REVIEW.json"),
        "controller_plan": str(plan_path), "progress_path": str(progress_path),
        "required_family_inventory": list(required),
        "excluded_family_inventory": list(bundle.excluded_families),
        "formal_identity": identities, "contract_hashes": hashes,
        "max_transient_retries_per_task": 2,
        "transient_retry_backoff_seconds": 30,
        "watchdog_timeout_seconds": 7200,
        "watchdog_check_interval_seconds": 30,
        "watchdog_cpu_progress": True,
        "watchdog_cpu_min_delta_seconds": 1,
        "overall_wall_clock_limit_seconds": 10_800,
        "guard_memory_max": "100G",
        "final_label_capability_open": False,
        "resource_calibration": str(args.resource_calibration.resolve()),
        "resource_calibration_sha256": sha256_file(args.resource_calibration),
        "backend_freeze": str(args.backend_freeze.resolve()),
        "backend_freeze_sha256": sha256_file(args.backend_freeze),
        "performance_admission": str(args.performance_admission.resolve()),
        "performance_admission_sha256": sha256_file(args.performance_admission),
        "frozen_environment_manifest": str(args.environment_manifest.resolve()),
        "frozen_environment_manifest_sha256": sha256_file(args.environment_manifest),
        "frozen_dataset_root": str(frozen_dataset_root),
        "frozen_dataset_manifest_sha256": sha256_file(
            frozen_dataset_manifest
        ),
        "frozen_dataset_capability_manifest": str(
            frozen_dataset_capability_path
        ),
    })
    launcher_path = run_root / "launcher.sh"
    launcher_path.write_text(render_global_launcher(
        run_id=run_id, run_root=run_root, progress_path=progress_path,
        controller_contract=controller_contract_path,
        repo_root=ROOT, runtime_venv=args.runtime_venv.resolve(), revision=revision,
    ), encoding="utf-8", newline="\n")
    os.chmod(launcher_path, 0o755)
    _runtime_sha256s(runtime, [
        environment_path, plan_path, gate_path, controller_contract_path,
        decision_path, source_capability_path, frozen_dataset_capability_path,
    ])
    result = {
        "schema_version": "intraday_ml_formal_study_preparation_result_v1",
        "status": "prepared", "study_id": study_id, "run_id": run_id,
        "initial_approved_revision": initial_revision,
        "business_revision": revision,
        "revision_changed_during_run": initial_revision != revision,
        "study_root": str(study_root),
        "run_root": str(run_root), "scratch_root": str(scratch_root),
        "launcher_path": str(launcher_path),
        "launcher_log_path": str(run_root / "launcher.log"),
        "formal_log_path": str(run_root / "formal.log"),
        "guard_manifest_path": str(run_root / "guard_manifest.json"),
        "progress_path": str(progress_path),
        "controller_contract_path": str(controller_contract_path),
        "expected_result_pointer": str(study_root / "DEVELOPMENT_RESULT_POINTER.json"),
        "formal_run_decision_path": str(decision_path),
        "controller_plan_review": controller_review,
        "scientific_contract_hash": bundle.logical_hashes["no_rf_contract"],
        "formal_study_identity": identities["study_identity"],
    }
    atomic_write_json(run_root / "PREPARATION_RESULT.json", result)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
