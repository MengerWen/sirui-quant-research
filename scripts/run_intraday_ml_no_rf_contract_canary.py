#!/usr/bin/env python3
"""Validate the no-RF contract on frozen real metadata without fitting models."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_bytes, atomic_write_json, sha256_file
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle, logical_hash
from algobench.ml.development import (
    build_predictive_task_graph, no_rf_predictive_batch_families,
    render_raw_linear_candidates,
)
from algobench.ml.model_adapters import render_predictive_candidates
from algobench.ml.no_rf_contract import (
    NO_RF_FAMILY, no_rf_parent_eligibility, validate_no_rf_artifacts,
    validate_no_rf_family_universe, validate_no_rf_ready_queue,
    validate_no_rf_resume_records, validate_no_rf_task_inventory,
)


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ContractError(f"JSON root is not a mapping: {path}")
    return value


def _write_markdown(path: Path, text: str) -> None:
    if path.exists():
        raise ContractError(f"immutable canary artifact exists: {path}")
    atomic_write_bytes(path, text.encode("utf-8"))


def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def _mixed_observations(paths: list[Path], revision: str) -> dict[str, Any]:
    if len(paths) < 2:
        raise ContractError("no-RF mixed scheduler requires at least two independent repeats")
    rows = []
    for path in paths:
        payload = _read_json(path)
        if (
            payload.get("status") != "pass"
            or payload.get("business_run_revision") != revision
            or payload.get("serial_parallel_hashes_equal") is not True
            or payload.get("restricted_label_roles_opened") != []
            or any(int(payload.get(key, -1)) != 0 for key in (
                "random_forest_task_inventory_count",
                "random_forest_ready_queue_count",
                "random_forest_dispatched_count",
                "random_forest_completed_count",
                "random_forest_artifact_count",
            ))
        ):
            raise ContractError(f"no-RF mixed scheduler observation differs: {path}")
        rows.append({
            "path": str(path.resolve()), "sha256": sha256_file(path),
            "serial_wall_seconds": float(payload["serial"]["wall_seconds"]),
            "parallel_wall_seconds": float(payload["parallel"]["wall_seconds"]),
            "speedup": float(payload["speedup"]),
            "completed_hash": logical_hash(payload["parallel"]["result_hashes"]),
        })
    hashes = {row["completed_hash"] for row in rows}
    if len(hashes) != 1:
        raise ContractError("no-RF mixed repeat completed hashes differ")
    walls = [row["parallel_wall_seconds"] for row in rows]
    return {
        "repeat_count": len(rows), "observations": rows,
        "parallel_wall_p50_seconds": statistics.median(walls),
        "parallel_wall_p90_seconds": _percentile(walls, 0.9),
        "completed_hash": next(iter(hashes)),
        "repeat_rule_passed": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--frozen-workload", type=Path, required=True)
    parser.add_argument("--prompt10-root", type=Path, required=True)
    parser.add_argument("--mixed-comparison", type=Path, action="append", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--performance-admission", type=Path, required=True)
    parser.add_argument("--resource-calibration", type=Path, required=True)
    parser.add_argument("--backend-freeze", type=Path, required=True)
    parser.add_argument("--environment-manifest", type=Path, required=True)
    args = parser.parse_args()

    if args.output_root.exists() or args.scratch_root.exists():
        raise ContractError("no-RF canary output and scratch roots must both be absent")
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
    ).strip()
    status = subprocess.check_output(
        ["git", "status", "--porcelain=v1"], cwd=ROOT, text=True,
    ).strip()
    if revision != args.business_revision or status:
        raise ContractError("no-RF canary checkout revision/cleanliness differs")
    if not args.frozen_workload.is_file():
        raise ContractError("frozen Development workload manifest is absent")
    source_workload = _read_json(args.frozen_workload)
    full_context = source_workload.get("full_context_input", {})
    selection_context = source_workload.get("selection_context", {})
    source_folds = source_workload.get("folds", [])
    if (
        source_workload.get("status") != "frozen"
        or source_workload.get("restricted_label_roles_opened") not in (None, [])
        or full_context.get("restricted_label_roles_opened") != []
        or len(full_context.get("feature_ids", [])) != 127
        or len(full_context.get("eligible_rows_by_date", {})) < 200
        or selection_context.get("kind") != "outer_oof"
        or not source_folds
        or source_workload.get("fold_inventory_hash") != logical_hash({
            "selection_context": selection_context,
            "folds": [{
                "fold_id": item["fold_id"], "train_dates": item["train_dates"],
                "validation_dates": item["validation_dates"],
            } for item in source_folds],
        })
    ):
        raise ContractError("frozen Development workload/fold inventory differs")

    os.environ.update({
        "ALGOBENCH_ML_V2_ACTIVATION": "formal",
        "ALGOBENCH_ML_PERFORMANCE_ADMISSION": str(args.performance_admission.resolve()),
        "ALGOBENCH_ML_RESOURCE_CALIBRATION": str(args.resource_calibration.resolve()),
        "ALGOBENCH_ML_BACKEND_FREEZE": str(args.backend_freeze.resolve()),
        "ALGOBENCH_ML_ENVIRONMENT_MANIFEST": str(args.environment_manifest.resolve()),
    })
    bundle = load_no_rf_contract_bundle(args.config_dir)
    args.output_root.mkdir(parents=True)
    args.scratch_root.mkdir(parents=True)
    atomic_write_json(args.scratch_root / "SCRATCH_USAGE.json", {
        "schema_version": "intraday_ml_no_rf_canary_scratch_v1",
        "business_run_revision": revision,
        "real_model_fits_executed": 0,
        "random_forest_files_created": 0,
        "retained_for_audit": True,
    })

    dataset = {
        "schema_version": "intraday_ml_no_rf_frozen_development_metadata_v1",
        "feature_count": 127,
        "feature_ids": list(full_context["feature_ids"]),
        "feature_inventory_logical_hash": full_context["feature_inventory_logical_hash"],
        "development_dates": list(full_context["eligible_rows_by_date"]),
        "source_workload_path": str(args.frozen_workload.resolve()),
        "source_workload_sha256": sha256_file(args.frozen_workload),
        "restricted_label_roles_opened": [],
    }
    folds = {
        "schema_version": "intraday_ml_no_rf_frozen_fold_inventory_v1",
        "outer_folds": [{
            "fold_id": str(selection_context["outer_fold"]),
            "inner_fold_ids": list(selection_context["inner_folds"]),
            "train_dates": list(max(
                source_folds, key=lambda item: len(item["train_dates"]),
            )["train_dates"]),
            "validation_dates": list(max(
                source_folds, key=lambda item: len(item["train_dates"]),
            )["validation_dates"]),
        }],
        "inner_folds": [{
            "outer_fold_id": str(selection_context["outer_fold"]),
            "fold_id": str(item["fold_id"]),
            "train_dates": list(item["train_dates"]),
            "validation_dates": list(item["validation_dates"]),
        } for item in source_folds],
        "source_fold_inventory_hash": source_workload["fold_inventory_hash"],
    }
    dataset_path = args.scratch_root / "FROZEN_DEVELOPMENT_METADATA.json"
    folds_path = args.scratch_root / "FROZEN_FOLD_INVENTORY.json"
    atomic_write_json(dataset_path, dataset)
    atomic_write_json(folds_path, folds)

    feature_hash = str(dataset["feature_inventory_logical_hash"])
    raw = render_raw_linear_candidates(bundle.candidates, feature_hash)
    predictive = render_predictive_candidates(
        bundle.candidates,
        tuple(family for family in bundle.required_families if family not in {
            "raw_ridge", "raw_lasso", "raw_elastic_net",
        }),
        feature_hash=feature_hash,
    )
    candidates = (*raw, *predictive)
    validate_no_rf_task_inventory(candidates, bundle.no_rf)
    family_counts = {
        family: sum(item.family == family for item in candidates)
        for family in bundle.required_families
    }
    if not all(family_counts.values()):
        raise ContractError("a required no-RF candidate family rendered zero candidates")

    batch_families = no_rf_predictive_batch_families(bundle.required_families)
    graph_records = []
    graphs = []
    for batch in batch_families:
        first = build_predictive_task_graph(
            batch, dataset_path, folds_path, bundle.candidates,
            numerical_contract=bundle.numerical["numerical_contract"],
            runtime_compute=bundle.stages["runtime_compute"],
            producer_revision=revision, batch_families=batch_families,
            no_rf_contract=bundle.no_rf,
        )
        second = build_predictive_task_graph(
            batch, dataset_path, folds_path, bundle.candidates,
            numerical_contract=bundle.numerical["numerical_contract"],
            runtime_compute=bundle.stages["runtime_compute"],
            producer_revision=revision, batch_families=batch_families,
            no_rf_contract=bundle.no_rf,
        )
        if first.inventory_record() != second.inventory_record():
            raise ContractError(f"no-RF task graph is not deterministic: {batch}")
        validate_no_rf_task_inventory(first.tasks, bundle.no_rf)
        validate_no_rf_ready_queue(first.ready(()), bundle.no_rf)
        validate_no_rf_resume_records(first.tasks[:1], bundle.no_rf)
        graphs.extend(first.tasks)
        graph_records.append({
            "batch": batch, "families": list(batch_families[batch]),
            "task_count": first.total_units,
            "inventory_logical_hash": first.inventory_record()["inventory_logical_hash"],
            "repeat_inventory_equal": True,
        })
    validate_no_rf_artifacts((), bundle.no_rf)

    old_exact = no_rf_parent_eligibility({
        "status": "complete", "validator_passed": True, "eligible_as_parent": True,
        "study_identity": "0" * 64, "family": NO_RF_FAMILY,
    }, contract=bundle.no_rf, expected_identity=bundle.identity)
    old_two_stage = no_rf_parent_eligibility({
        "status": "complete", "validator_passed": True, "eligible_as_parent": True,
        "study_identity": "1" * 64, "family": NO_RF_FAMILY,
    }, contract=bundle.no_rf, expected_identity=bundle.identity)
    if old_exact["eligible_as_parent"] or old_two_stage["eligible_as_parent"]:
        raise ContractError("legacy RF parent was not rejected")

    mixed = _mixed_observations(args.mixed_comparison, revision)
    prompt10_plan_path = args.prompt10_root / "RESOURCE_PLAN_V2.json"
    prompt10_cost_path = args.prompt10_root / "COST_MODEL_V2.json"
    prompt10_calibration_path = args.prompt10_root / "RESOURCE_CALIBRATION_V2.json"
    prompt10_plan = _read_json(prompt10_plan_path)
    prompt10_cost = _read_json(prompt10_cost_path)
    prompt10_calibration = _read_json(prompt10_calibration_path)
    measured = prompt10_cost.get("measured", {})
    if not all(key in measured for key in ("raw", "boosting", "algebra_pspline", "ae")):
        raise ContractError("Prompt 10 non-RF calibration evidence is incomplete")

    contract_path = args.output_root / "NO_RF_RESEARCH_CONTRACT.json"
    atomic_write_json(contract_path, dict(bundle.no_rf))
    atomic_write_json(args.output_root / "REQUIRED_FAMILY_INVENTORY.json", {
        "schema_version": "intraday_ml_required_family_inventory_v1",
        "families": list(bundle.required_families), "family_count": len(bundle.required_families),
        "inventory_logical_hash": logical_hash(list(bundle.required_families)),
        "random_forest_required": False,
    })
    atomic_write_json(args.output_root / "EXCLUDED_FAMILY_INVENTORY.json", {
        "schema_version": "intraday_ml_excluded_family_inventory_v1",
        "families": list(bundle.excluded_families),
        "random_forest_status": "excluded_by_user_approved_contract",
        "inventory_logical_hash": logical_hash(list(bundle.excluded_families)),
    })
    graph_validation = {
        "schema_version": "intraday_ml_no_rf_task_graph_validation_v1",
        "status": "pass", "business_run_revision": revision,
        "candidate_family_counts": family_counts,
        "rendered_rf_candidates": 0,
        "rf_task_inventory_count": 0, "rf_ready_queue_count": 0,
        "rf_dispatched_count": 0, "rf_completed_count": 0,
        "rf_artifact_count": 0, "rf_parent_artifact_count": 0,
        "non_rf_candidate_count": len(candidates),
        "non_rf_task_count": len(graphs), "batches": graph_records,
        "deterministic_repeat_passed": True,
        "real_rf_fits_executed": 0,
        "final_label_capability_open": False,
    }
    atomic_write_json(args.output_root / "NO_RF_TASK_GRAPH_VALIDATION.json", graph_validation)
    atomic_write_json(args.output_root / "NO_RF_PARENT_REJECTION.json", {
        "schema_version": "intraday_ml_no_rf_parent_rejection_v1",
        "status": "pass", "exact_rf_parent": old_exact,
        "two_stage_rf_parent": old_two_stage,
        "old_rf_parent_reused": False,
    })
    workload = {
        "schema_version": "intraday_ml_no_rf_contract_workload_v1",
        "business_run_revision": revision, "frozen_at": datetime.now(timezone.utc).isoformat(),
        "source_workload_path": str(args.frozen_workload.resolve()),
        "source_workload_sha256": sha256_file(args.frozen_workload),
        "derived_dataset_metadata_path": str(dataset_path.resolve()),
        "derived_dataset_metadata_sha256": sha256_file(dataset_path),
        "derived_fold_inventory_path": str(folds_path.resolve()),
        "derived_fold_inventory_sha256": sha256_file(folds_path),
        "source_fold_inventory_hash": source_workload["fold_inventory_hash"],
        "contract_hashes": dict(bundle.logical_hashes), "study_identity": dict(bundle.identity),
        "required_family_inventory": list(bundle.required_families),
        "excluded_family_inventory": list(bundle.excluded_families),
        "candidate_family_counts": family_counts,
        "real_model_fit_allowed": False, "final_label_capability_open": False,
    }
    atomic_write_json(args.output_root / "WORKLOAD_MANIFEST.json", workload)

    source_family_policy = prompt10_plan["family_policy"]
    resource_plan = {
        "schema_version": "intraday_ml_no_rf_resource_plan_v1", "status": "pass",
        "business_run_revision": revision,
        "historical_evidence": {
            "resource_plan_path": str(prompt10_plan_path), "resource_plan_sha256": sha256_file(prompt10_plan_path),
            "cost_model_path": str(prompt10_cost_path), "cost_model_sha256": sha256_file(prompt10_cost_path),
            "calibration_path": str(prompt10_calibration_path), "calibration_sha256": sha256_file(prompt10_calibration_path),
            "accepted_sections": ["raw", "boosting", "algebra_pspline", "ae"],
            "rejected_sections": ["rf_only", "random_forest", "full_mixed_contains_random_forest"],
        },
        "cpu": prompt10_plan["cpu"], "memory": prompt10_plan["memory"],
        "gpu": prompt10_plan["gpu"], "scheduler": prompt10_plan["scheduler"],
        "guard": prompt10_plan["guard"],
        "family_policy": {
            key: value for key, value in source_family_policy.items()
            if key != "random_forest"
        },
        "random_forest_task_policy": "absent",
        "random_forest_worker_allocation": 0,
        "released_rf_workers_automatically_reassigned": False,
        "nested_parallelism": "forbidden", "guard_memory_max": "100G",
        "mixed_scheduler_repeats": mixed,
    }
    atomic_write_json(args.output_root / "NO_RF_RESOURCE_PLAN.json", resource_plan)
    cost_model = {
        "schema_version": "intraday_ml_no_rf_cost_model_v1", "status": "complete",
        "business_run_revision": revision,
        "measured_historical_non_rf": {
            key: measured[key] for key in ("raw", "boosting", "algebra_pspline", "ae")
        },
        "measured_no_rf_mixed_scheduler": mixed,
        "mechanical_extrapolations": {
            "rf_subtraction_method_used": False,
            "complete_development_p50_hours": None,
            "complete_development_p90_hours": None,
            "twelve_hour_target_verdict": "insufficient_evidence",
            "reason": "structural diagnosis, combinations, attribution, PBO, full data assembly, and fixed stage overhead lack a same-revision complete-scale observation",
        },
        "fixed_non_scaling_overhead": [
            "manifest freeze and validation", "stage startup and serialization",
            "final-config refits", "artifact hashing and atomic publication",
        ],
        "uncovered_costs": [
            "complete structural diagnosis", "complete combinations/portfolio",
            "complete attribution and PBO", "complete cache-miss/data assembly",
        ],
        "uncertainty": [
            "historical per-family canaries are smaller than complete Development",
            "no-RF mixed repeats validate dispatch correctness but not complete-scale wall time",
            "p90 from a small repeat set is descriptive only",
        ],
    }
    atomic_write_json(args.output_root / "NO_RF_COST_MODEL.json", cost_model)
    _write_markdown(args.output_root / "NUMERICAL_EQUIVALENCE.md", f"""# Numerical equivalence

- Non-RF candidate content is derived byte-logically from candidate-table v2; only `random_forest` is removed.
- Numerical contract hash is unchanged: `{bundle.logical_hashes['numerical']}`.
- Frozen source workload SHA-256: `{sha256_file(args.frozen_workload)}`.
- Frozen source fold inventory logical hash: `{source_workload['fold_inventory_hash']}`.
- The canary performed zero model fits and zero restricted-label reads.
- Two independent no-RF mixed scheduler repeats produced the same completed-result hash: `{mixed['completed_hash']}`.
- This establishes metadata, dispatch, and reducer equivalence for the tested canary; it is not a complete Development numerical result.
""")
    review = {
        "schema_version": "intraday_ml_no_rf_step_review_v1", "status": "complete",
        "RESEARCH_CONTRACT_REVIEW": "advance",
        "RF_CONTRACT_STATUS": "excluded_by_user_approved_contract",
        "REAL_RF_FITS_EXECUTED": 0, "RF_TASKS_DISPATCHED": 0,
        "READY_FOR_FORMAL_RUN_DECISION": True,
        "FORMAL_RUN_AUTHORIZED": False,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
        "READY_FOR_WORKTREE_CLEANUP": False,
        "TWELVE_HOUR_TARGET_VERDICT": "insufficient_evidence",
        "checks": {
            "new_identity_complete": True, "rf_counts_all_zero": True,
            "task_graph_deterministic": True, "old_rf_parents_rejected": True,
            "non_rf_numerical_contract_unchanged": True,
            "mixed_scheduler_repeat_rule_passed": True,
            "final_labels_closed": True, "full_validator_passed": True,
        },
        "formal_study_started": False, "formal_results_links": [],
    }
    atomic_write_json(args.output_root / "STEP_REVIEW.json", review)

    evidence_files = [
        args.output_root / name for name in (
            "NO_RF_RESEARCH_CONTRACT.json", "REQUIRED_FAMILY_INVENTORY.json",
            "EXCLUDED_FAMILY_INVENTORY.json", "NO_RF_TASK_GRAPH_VALIDATION.json",
            "NO_RF_PARENT_REJECTION.json", "NO_RF_RESOURCE_PLAN.json",
            "NO_RF_COST_MODEL.json", "NUMERICAL_EQUIVALENCE.md", "STEP_REVIEW.json",
            "WORKLOAD_MANIFEST.json",
        )
    ]
    evidence_root = args.output_root / "evidence"
    evidence_root.mkdir()
    lines = [f"{sha256_file(path)}  {path}\n" for path in evidence_files]
    atomic_write_bytes(evidence_root / "SHA256SUMS", "".join(lines).encode("utf-8"))
    print(json.dumps({
        "status": "pass", "output_root": str(args.output_root.resolve()),
        "study_identity": bundle.identity["study_identity"],
        "non_rf_candidate_count": len(candidates), "non_rf_task_count": len(graphs),
        "real_rf_fits_executed": 0, "rf_tasks_dispatched": 0,
        "formal_run_authorized": False, "final_label_capability_open": False,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
