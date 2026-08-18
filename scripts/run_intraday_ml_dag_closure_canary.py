#!/usr/bin/env python3
"""Run a light metadata/synthetic canary for the no-RF Development DAG closure."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_bytes, atomic_write_json, sha256_file
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle, logical_hash
from algobench.ml.development_dag import (
    DEVELOPMENT_REQUIRED_STAGES, FORBIDDEN_DEVELOPMENT_STAGES,
    NO_RF_MODEL_STAGE_FAMILIES, build_no_rf_development_dag,
    validate_development_stage_runs, validate_full_lifecycle_stage_runs,
)
from algobench.ml.development_controller import (
    build_controller_plan, render_global_launcher, validate_controller_plan,
)
from algobench.ml.pbo import compute_pbo
from algobench.ml.pbo_inputs import (
    PBO_DAILY_PARENT_FAMILIES, build_pbo_inputs, validate_pbo_input_bundle,
)


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ContractError(f"JSON root is not a mapping: {path}")
    return value


def _run(
    stage: str, index: int, required_families: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    registered = NO_RF_MODEL_STAGE_FAMILIES.get(stage, ())
    active = set(required_families) if required_families is not None else set(registered)
    return {
        "run_id": f"canary-{stage}-{index}", "stage": stage,
        "status": "complete", "validator_passed": True,
        "eligible_as_parent": True,
        "registered_at_utc": f"2026-08-17T00:{index:02d}:00+00:00",
        "family_inventory": [family for family in registered if family in active],
        "parent_artifacts": [], "artifacts": [],
    }


def _workload_dates(workload: dict[str, Any]) -> list[str]:
    full = workload.get("full_context_input", {})
    values = full.get("eligible_rows_by_date", {})
    if isinstance(values, dict):
        dates = sorted(str(item) for item in values)
    else:
        dates = []
    if len(dates) < 80:
        dates = sorted(str(item) for item in workload.get("development_dates", ()))
    if len(dates) < 80:
        raise ContractError("frozen workload does not expose at least 80 Development dates")
    return dates[:min(96, len(dates))]


def _build_synthetic_parents(
    root: Path, dates: list[str], required_families: tuple[str, ...],
) -> dict[str, Path]:
    root.mkdir(parents=True)
    family_order = {family: index for index, family in enumerate(required_families)}
    paths: dict[str, Path] = {}
    for role, role_families in PBO_DAILY_PARENT_FAMILIES.items():
        rows = []
        for family in required_families:
            if family not in role_families:
                continue
            family_index = family_order[family]
            for day_index, value in enumerate(dates):
                rows.append({
                    "date": value,
                    "fold_id": f"outer-{day_index // 20}",
                    "family": family,
                    "candidate_id": f"synthetic-{family}",
                    "daily_rankic": (
                        0.002 * math.sin((day_index + 1) * (family_index + 1) / 17.0)
                        + 0.0001 * (family_index + 1)
                    ),
                })
        path = root / f"{role}.parquet"
        pd.DataFrame(rows).to_parquet(path, index=False)
        paths[role] = path
    return paths


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--source-workload", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--performance-admission", type=Path, required=True)
    parser.add_argument("--resource-calibration", type=Path, required=True)
    parser.add_argument("--backend-freeze", type=Path, required=True)
    parser.add_argument("--environment-manifest", type=Path, required=True)
    args = parser.parse_args()
    if args.output_root.exists() or args.scratch_root.exists():
        raise ContractError("canary output and scratch roots must both be absent")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    status = subprocess.check_output(
        ["git", "status", "--porcelain=v1"], cwd=ROOT, text=True,
    ).strip()
    if revision != args.business_revision or status:
        raise ContractError("canary checkout revision/cleanliness differs")
    args.output_root.mkdir(parents=True)
    args.scratch_root.mkdir(parents=True)
    progress_path = args.output_root / "PROGRESS.json"
    atomic_write_json(progress_path, {
        "schema_version": "intraday_ml_dag_closure_canary_progress_v1",
        "status": "running", "progress_seq": 1, "completed_units": 0,
        "total_units": 5, "active_units": ["dag"],
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    })

    os.environ.update({
        "ALGOBENCH_ML_V2_ACTIVATION": "formal",
        "ALGOBENCH_ML_PERFORMANCE_ADMISSION": str(args.performance_admission.resolve()),
        "ALGOBENCH_ML_RESOURCE_CALIBRATION": str(args.resource_calibration.resolve()),
        "ALGOBENCH_ML_BACKEND_FREEZE": str(args.backend_freeze.resolve()),
        "ALGOBENCH_ML_ENVIRONMENT_MANIFEST": str(args.environment_manifest.resolve()),
    })
    bundle = load_no_rf_contract_bundle(args.config_dir)
    first_graph = build_no_rf_development_dag(bundle.required_families)
    second_graph = build_no_rf_development_dag(bundle.required_families)
    first_inventory = first_graph.inventory_record()
    second_inventory = second_graph.inventory_record()
    if first_inventory != second_inventory:
        raise ContractError("Development DAG logical inventory is not deterministic")
    dag_validation = first_graph.validation_record()
    if not dag_validation["DAG_TOPOLOGICAL_SORT_COMPLETE"] or any(
        dag_validation[key] != 0 for key in (
            "DANGLING_PARENT_ROLE_COUNT", "CYCLIC_DEPENDENCY_COUNT",
            "RF_CANDIDATE_COUNT", "RF_TASK_COUNT", "RF_DEPENDENCY_COUNT",
            "RF_PARENT_COUNT", "RF_OUTPUT_TARGET_COUNT",
        )
    ):
        raise ContractError("Development DAG closure/no-RF validation failed")
    atomic_write_json(args.output_root / "DEVELOPMENT_DAG.json", first_inventory)
    first_controller_plan = build_controller_plan(
        first_graph, business_revision=revision,
    )
    second_controller_plan = build_controller_plan(
        second_graph, business_revision=revision,
    )
    if first_controller_plan != second_controller_plan:
        raise ContractError("Development controller plan is not deterministic")
    controller_review = validate_controller_plan(first_controller_plan, first_graph)
    controller_plan_path = args.output_root / "CONTROLLER_PLAN.json"
    atomic_write_json(controller_plan_path, first_controller_plan)
    launcher_text = render_global_launcher(
        run_id=f"canary_controller_{revision[:8]}",
        run_root=Path("/outputs/canary/runs/controller"),
        progress_path=Path("/outputs/canary/runtime/DEVELOPMENT_PROGRESS.json"),
        controller_contract=Path("/outputs/canary/runtime/CONTROLLER_CONTRACT.json"),
        repo_root=Path("/home/wenjie/src/sirui-quant-research"),
        runtime_venv=Path("/home/wenjie/hdd-store/.venvs/sirui"),
        revision=revision,
    )
    if (
        launcher_text.count("scripts/run_guarded.py") != 1
        or "scripts/run_intraday_ml_development_controller.py" not in launcher_text
        or "--memory-max 100G" not in launcher_text
        or "--watchdog-timeout 7200" not in launcher_text
        or "--watchdog-cpu-min-delta-seconds 1" not in launcher_text
    ):
        raise ContractError("formal global controller launcher contract differs")
    controller_launcher_path = args.output_root / "CONTROLLER_LAUNCHER.sh"
    controller_launcher_path.write_text(launcher_text, encoding="utf-8", newline="\n")

    workload = _read_json(args.source_workload)
    dates = _workload_dates(workload)
    parents = _build_synthetic_parents(
        args.scratch_root / "synthetic_daily_rankic", dates, bundle.required_families,
    )
    contract_hash = bundle.logical_hashes["no_rf_contract"]
    first_pbo = args.output_root / "pbo_repeat_1"
    second_pbo = args.output_root / "pbo_repeat_2"
    first_manifest = build_pbo_inputs(
        parents, first_pbo, required_families=bundle.required_families,
        selection_universe_hash=bundle.identity["selection_universe_hash"],
        no_rf_contract_hash=contract_hash, producer_revision=revision,
        study_id="dag-closure-canary", study_identity=bundle.identity["study_identity"],
        input_parent_producer_run_ids={
            role: f"synthetic-canary-{role}" for role in PBO_DAILY_PARENT_FAMILIES
        },
    )
    second_manifest = build_pbo_inputs(
        parents, second_pbo, required_families=bundle.required_families,
        selection_universe_hash=bundle.identity["selection_universe_hash"],
        no_rf_contract_hash=contract_hash, producer_revision=revision,
        study_id="dag-closure-canary", study_identity=bundle.identity["study_identity"],
        input_parent_producer_run_ids={
            role: f"synthetic-canary-{role}" for role in PBO_DAILY_PARENT_FAMILIES
        },
    )
    if (
        first_manifest["matrix_sha256"] != second_manifest["matrix_sha256"]
        or first_manifest["pipeline_order_sha256"]
        != second_manifest["pipeline_order_sha256"]
    ):
        raise ContractError("PBO input producer repeat hashes differ")
    order = validate_pbo_input_bundle(
        first_pbo / "PBO_DAILY_RANKIC_MATRIX.npy",
        first_pbo / "PBO_PIPELINE_ORDER.json",
        first_pbo / "PBO_INPUT_MANIFEST.json",
        selection_universe_hash=bundle.identity["selection_universe_hash"],
        no_rf_contract_hash=contract_hash, producer_revision=revision,
        study_id="dag-closure-canary", study_identity=bundle.identity["study_identity"],
    )
    import numpy as np
    matrix = np.load(first_pbo / "PBO_DAILY_RANKIC_MATRIX.npy", allow_pickle=False)
    pbo_result = compute_pbo(
        matrix, order["pipeline_order"], pipeline_families=order["pipeline_families"],
        no_rf_contract=bundle.no_rf,
    )
    if pbo_result.get("status") != "complete":
        raise ContractError(f"synthetic PBO consumer was not estimable: {pbo_result}")
    atomic_write_json(args.output_root / "PBO_CONSUMER_RESULT.json", {
        "schema_version": "intraday_ml_dag_closure_pbo_consumer_canary_v1",
        "status": "pass", "pbo": pbo_result,
        "input_manifest_sha256": sha256_file(first_pbo / "PBO_INPUT_MANIFEST.json"),
        "manifest_parent_resolution_only": True,
    })

    development_runs = [
        _run(stage, index, bundle.required_families)
        for index, stage in enumerate(DEVELOPMENT_REQUIRED_STAGES)
    ]
    development = validate_development_stage_runs(
        development_runs, bundle.required_families,
    )
    try:
        validate_full_lifecycle_stage_runs(
            [_run("development_validate", 0)],
            development_validation_sha256="d" * 64,
        )
    except ContractError:
        lifecycle_missing_final_rejected = True
    else:
        lifecycle_missing_final_rejected = False
    if not lifecycle_missing_final_rejected:
        raise ContractError("full lifecycle accepted missing Freeze/Final stages")
    lifecycle_stages = (
        "development_validate", "freeze", "final_prediction", "final_evaluation",
        "result_build",
    )
    lifecycle_runs = [_run(stage, index) for index, stage in enumerate(lifecycle_stages)]
    lifecycle_runs[1]["parent_artifacts"] = [{
        "role": "development_validation_result", "sha256": "d" * 64,
    }]
    lifecycle_runs[2]["parent_artifacts"] = [{
        "role": "bridge_access_review", "sha256": "b" * 64,
    }]
    lifecycle_runs[3]["parent_artifacts"] = [{
        "role": "final_label_access_review", "sha256": "f" * 64,
    }]
    lifecycle = validate_full_lifecycle_stage_runs(
        lifecycle_runs, development_validation_sha256="d" * 64,
    )

    result = {
        "schema_version": "intraday_ml_dag_closure_canary_v1",
        "status": "pass", "business_run_revision": revision,
        "source_workload_path": str(args.source_workload.resolve()),
        "source_workload_sha256": sha256_file(args.source_workload),
        "small_real_input_scope": "frozen_Development_date_inventory_only",
        "synthetic_metric_values": True, "real_model_fits_executed": 0,
        "dag_logical_hash": first_inventory["dag_logical_hash"],
        "dag_repeat_hash_equal": True,
        "controller_plan_repeat_equal": True,
        "controller_scheduler_count": first_controller_plan["scheduler_count"],
        "controller_outer_guard_count": first_controller_plan["outer_guard_count"],
        "controller_stage_guard_count": first_controller_plan["stage_guard_count"],
        "controller_artifact_role_count": sum(
            len(item["artifacts"]) for item in first_controller_plan["stages"]
        ),
        "controller_plan_review": controller_review,
        "pbo_matrix_sha256": first_manifest["matrix_sha256"],
        "pbo_pipeline_order_sha256": first_manifest["pipeline_order_sha256"],
        "pbo_repeat_hashes_equal": True,
        "pbo_manifest_parent_resolution_only": True,
        "development_validator": development,
        "full_lifecycle_missing_freeze_final_rejected": True,
        "full_lifecycle_validator": lifecycle,
        **dag_validation,
        "RF_DISPATCHED_COUNT": 0, "RF_ARTIFACT_COUNT": 0,
        "restricted_label_roles_opened": [],
        "FINAL_LABEL_CAPABILITY_OPEN": False,
        "orphan_process_count": 0,
    }
    result_path = args.output_root / "DAG_CANARY_RESULT.json"
    atomic_write_json(result_path, result)
    atomic_write_json(progress_path, {
        "schema_version": "intraday_ml_dag_closure_canary_progress_v1",
        "status": "complete", "progress_seq": 2, "completed_units": 5,
        "total_units": 5, "active_units": [],
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "last_completed_artifact": str(result_path.resolve()),
    })
    evidence_files = [
        args.output_root / "DEVELOPMENT_DAG.json",
        controller_plan_path, controller_launcher_path,
        first_pbo / "PBO_DAILY_RANKIC_MATRIX.npy",
        first_pbo / "PBO_PIPELINE_ORDER.json",
        first_pbo / "PBO_INPUT_MANIFEST.json",
        args.output_root / "PBO_CONSUMER_RESULT.json",
        progress_path, result_path,
    ]
    evidence_root = args.output_root / "evidence"
    evidence_root.mkdir()
    atomic_write_bytes(
        evidence_root / "SHA256SUMS",
        "".join(f"{sha256_file(path)}  {path.resolve()}\n" for path in evidence_files).encode("utf-8"),
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
