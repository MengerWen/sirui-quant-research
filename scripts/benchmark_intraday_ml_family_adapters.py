#!/usr/bin/env python3
"""Run real-input boosting or algebra family adapters through one scheduler."""

from __future__ import annotations

import argparse
import copy
from dataclasses import replace
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.algebra_execution import execute_algebra_candidates
from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.boosting_execution import (
    BoostingFitData, execute_boosting_task_isolated,
    materialize_boosting_prediction_hashes,
)
from algobench.ml.boosting_tasks import BoostingTaskContext, build_boosting_task_graph
from algobench.ml.contracts import ContractError, load_contract_bundle, logical_hash
from algobench.ml.execution_contracts import family_resource_policy, make_task_spec
from algobench.ml.family_execution import (
    FAMILY_ADAPTER_REGISTRY,
    TaskInvocation,
    build_unified_execution_plan,
    run_unified_family_execution,
)
from algobench.ml.model_adapters import PredictiveCandidate
from algobench.ml.pspline_execution import execute_pspline_candidates
from algobench.ml.sparse_execution import execute_sparse_candidates
from algobench.ml.stage_runtime import THREAD_ENVIRONMENT_VARIABLES
from algobench.ml.weights import date_balanced_decay_weights


BOOSTING_FAMILIES = ("regression_tree", "adaboost", "hist_gbrt", "lightgbm", "xgboost")
ALGEBRA_FAMILIES = (
    "pcr_ridge", "weighted_pls", "adaptive_lasso", "sparse_group_lasso", "pspline_gam",
)
SUITE_OUTPUTS = {
    "boosting": "BOOSTING_TREE_COMPARISON.json",
    "algebra": "ALGEBRA_SPARSE_PSPLINE_COMPARISON.json",
}


def _verify_checkout(expected_revision: str) -> None:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    status = subprocess.check_output(
        ["git", "status", "--porcelain=v1"], cwd=ROOT, text=True,
    ).strip()
    if revision != expected_revision or status:
        raise ContractError("family adapter canary checkout differs or is not clean")


def _array_sha256(values: Any) -> str:
    array = np.ascontiguousarray(values)
    digest = hashlib.sha256()
    digest.update(array.dtype.str.encode("ascii"))
    digest.update(json.dumps(array.shape).encode("ascii"))
    digest.update(array.view(np.uint8))
    return digest.hexdigest()


def _candidates(task: Mapping[str, Any]) -> tuple[PredictiveCandidate, ...]:
    return tuple(PredictiveCandidate(
        str(item["candidate_id"]), str(item["family"]), str(item["base_id"]),
        int(item["half_life"]), dict(item["hyperparameters"]),
        None if item["checkpoint"] is None else int(item["checkpoint"]), int(item["order"]),
    ) for item in task["candidates"])


def _arrays(task: Mapping[str, Any]) -> tuple[np.ndarray, np.ndarray, tuple[date, ...], np.ndarray]:
    context_path = Path(str(task["context_npz_path"]))
    if sha256_file(context_path) != task["context_npz_sha256"]:
        raise ContractError("family canary context NPZ hash differs")
    with np.load(context_path, allow_pickle=False) as archive:
        x = np.asarray(archive["x"], dtype=np.float64)
        y = np.asarray(archive["y"], dtype=np.float64)
        row_dates = tuple(date.fromisoformat(str(item)) for item in archive["row_dates"])
    candidates = _candidates(task)
    weight = date_balanced_decay_weights(
        row_dates, np.ones(len(row_dates), dtype=bool),
        half_life=int(candidates[0].half_life),
    ).values
    return x, y, row_dates, weight


def _boosting_worker(
    task_spec, fit_data: BoostingFitData, prediction_x: np.ndarray,
) -> dict[str, Any]:
    outcome = execute_boosting_task_isolated(task_spec, fit_data)
    predictions = materialize_boosting_prediction_hashes(
        outcome, prediction_x, hash_function=_array_sha256,
    )
    payload = {
        "status": (
            "complete" if not predictions.failures
            else "complete_with_candidate_failures"
        ),
        "task_id": task_spec.task_id,
        "family": task_spec.family,
        "candidate_ids": list(outcome.candidate_ids),
        "completed_candidate_ids": list(predictions.completed_candidate_ids),
        "failed_candidate_ids": list(predictions.failed_candidate_ids),
        "selection_eligible_candidate_ids": list(predictions.completed_candidate_ids),
        "prediction_hashes": dict(predictions.prediction_hashes),
        "failures": [item.to_dict() for item in predictions.failures],
        "checkpoint_diagnostics": (
            None if outcome.diagnostics is None else outcome.diagnostics.to_dict()
        ),
    }
    payload["result_logical_hash"] = logical_hash(payload)
    return payload


def _algebra_worker(
    family: str,
    context_id: str,
    candidates: Sequence[PredictiveCandidate],
    x: np.ndarray,
    y: np.ndarray,
    weights: Mapping[int, np.ndarray],
    prediction_x: np.ndarray,
) -> dict[str, Any]:
    if family in {"pcr_ridge", "weighted_pls"}:
        result = execute_algebra_candidates(context_id, candidates, x, y, weights)
    elif family in {"adaptive_lasso", "sparse_group_lasso"}:
        groups = tuple(np.asarray(item, dtype=np.int64) for item in np.array_split(
            np.arange(127), [47, 51, 79, 91],
        ))
        result = execute_sparse_candidates(
            context_id, candidates, x, y, weights, groups=groups,
        )
    elif family == "pspline_gam":
        result = execute_pspline_candidates(
            context_id, candidates, x, y, weights, gram_row_block_size=50_000,
        )
    else:
        raise ContractError(f"unknown algebra canary family: {family}")
    failures = [
        {
            "candidate_id": item.candidate_id,
            "error_type": item.error_type,
            "error": item.error,
        }
        for item in result.outcomes if not item.succeeded
    ]
    if failures:
        return {"status": "failed", "family": family, "failures": failures}
    prediction_hashes = {
        item.candidate_id: _array_sha256(item.predictor.predict(prediction_x))
        for item in result.outcomes
    }
    return {
        "status": "complete",
        "family": family,
        "candidate_ids": [item.candidate_id for item in result.outcomes],
        "prediction_hashes": prediction_hashes,
        "reuse_counts": dict(result.reuse_counts),
        "result_logical_hash": logical_hash({
            "predictions": prediction_hashes,
            "reuse_counts": dict(result.reuse_counts),
        }),
    }


def _task_documents(manifest_path: Path, families: Sequence[str]) -> list[dict[str, Any]]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    documents = []
    for record in manifest["tasks"]:
        path = Path(str(record["path"]))
        if sha256_file(path) != record["sha256"]:
            raise ContractError("family canary task manifest hash differs")
        task = json.loads(path.read_text(encoding="utf-8"))
        if task["family"] in families:
            documents.append(task)
    if {item["family"] for item in documents} != set(families):
        raise ContractError("family canary task inventory is incomplete")
    return documents


def _invocations(
    suite: str,
    task_documents: Sequence[Mapping[str, Any]],
    *,
    revision: str,
    pspline_concurrency: int,
) -> tuple[TaskInvocation, ...]:
    invocations = []
    for order, task in enumerate(task_documents):
        family = str(task["family"])
        candidates = _candidates(task)
        x, y, row_dates, weight = _arrays(task)
        input_hashes = {
            "task": str(task["input_logical_sha256"]),
            "context_npz": str(task["context_npz_sha256"]),
        }
        if suite == "boosting":
            context = BoostingTaskContext(
                str(task["context_id"]),
                str(task["context_id"]),
                {"kind": "real_family_canary"},
                input_hashes,
                estimated_rows=len(x),
            )
            graph = build_boosting_task_graph(
                (context,), candidates, seeds=(int(task["seed"]),),
                base_config_path="因子/algobench/configs/intraday_ml_candidate_tables_v1.yaml",
                producer_revision=revision,
                stage="boosting_real_canary",
            )
            if graph.total_units != 1:
                raise ContractError("representative boosting group did not map to one task")
            spec = graph.tasks[0]
            fit_data = BoostingFitData(x, y, weight, row_dates)
            function = _boosting_worker
            args = (spec, fit_data, np.asarray(x[: min(256, len(x))]))
        else:
            policy = family_resource_policy(family)
            max_concurrency = pspline_concurrency if family == "pspline_gam" else policy.max_concurrency
            spec = make_task_spec(
                order=order,
                stage="algebra_real_canary",
                family=family,
                selection_context={
                    "kind": "real_family_canary",
                    "context_id": task["context_id"],
                    "representative_number": task["representative_number"],
                },
                outer_fold=str(task["context_id"]), inner_fold=str(task["context_id"]),
                H=int(candidates[0].half_life),
                base_config={"candidate_ids": [item.candidate_id for item in candidates]},
                base_config_path="因子/algobench/configs/intraday_ml_candidate_tables_v1.yaml",
                seed=int(task["seed"]), checkpoint_group=str(task["task_id"]),
                input_hashes=input_hashes, dependencies=(),
                resource_request=policy.request, estimated_cost=policy.estimated_cost,
                producer_revision=revision, candidate="|".join(item.candidate_id for item in candidates),
                max_concurrency=max_concurrency,
            )
            weights = {int(candidates[0].half_life): weight}
            function = _algebra_worker
            args = (
                family, str(task["context_id"]), candidates, x, y, weights,
                np.asarray(x[: min(256, len(x))]),
            )
        invocations.append(TaskInvocation(
            spec, function, args,
            adapter_api_version=FAMILY_ADAPTER_REGISTRY[family].api_version,
        ))
    return tuple(invocations)


def _family_task_metrics(mode_root: Path, families: Sequence[str]) -> dict[str, Any]:
    hashes = {}
    wall_seconds = {}
    for family in families:
        payload = json.loads(
            (mode_root / "families" / family / "FAMILY_RESULT.json").read_text(encoding="utf-8")
        )
        for task in payload["tasks"]:
            hashes[str(task["task_id"])] = str(task["value_sha256"])
            wall_seconds[str(task["task_id"])] = float(task["wall_seconds"])
    return {
        "task_hashes": hashes,
        "task_wall_seconds": wall_seconds,
        "sum_task_wall_seconds": float(sum(wall_seconds.values())),
        "max_task_wall_seconds": float(max(wall_seconds.values(), default=0.0)),
    }


def _boosting_logical_summary(
    task_values: Mapping[str, Any],
    task_order: Sequence[str],
) -> dict[str, Any]:
    completed: list[str] = []
    failed: list[str] = []
    eligible: list[str] = []
    failures: list[dict[str, Any]] = []
    prediction_hashes: dict[str, str] = {}
    result_hashes: dict[str, str] = {}
    diagnostics: dict[str, Any] = {}
    for task_id in task_order:
        value = dict(task_values[task_id])
        for field, target in (
            ("completed_candidate_ids", completed),
            ("failed_candidate_ids", failed),
            ("selection_eligible_candidate_ids", eligible),
        ):
            target.extend(f"{task_id}:{item}" for item in value[field])
        failures.extend({"task_id": task_id, **item} for item in value["failures"])
        prediction_hashes.update({
            f"{task_id}:{candidate_id}": digest
            for candidate_id, digest in value["prediction_hashes"].items()
        })
        result_hashes[task_id] = str(value["result_logical_hash"])
        diagnostics[task_id] = value["checkpoint_diagnostics"]
    payload = {
        "completed_candidate_ids": completed,
        "failed_candidate_ids": failed,
        "selection_eligible_candidate_ids": eligible,
        "failures": failures,
        "prediction_hashes": prediction_hashes,
        "task_result_logical_hashes": result_hashes,
        "checkpoint_diagnostics": diagnostics,
    }
    payload["result_logical_hash"] = logical_hash(payload)
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("boosting", "algebra"), required=True)
    parser.add_argument("--task-manifest", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    args = parser.parse_args()
    _verify_checkout(args.expected_revision)
    if args.output_root.exists() or args.scratch_root.exists():
        raise ContractError("family canary output and scratch roots must be absent")
    args.output_root.mkdir(parents=True)
    args.scratch_root.mkdir(parents=True)
    for name in THREAD_ENVIRONMENT_VARIABLES:
        os.environ[name] = "1"
    families = BOOSTING_FAMILIES if args.suite == "boosting" else ALGEBRA_FAMILIES
    documents = _task_documents(args.task_manifest, families)
    runtime = load_contract_bundle(ROOT / "因子/algobench/configs").stages["runtime_compute"]
    modes = (
        ("serial", 1, 1),
        ("resource_aware", 12, 2),
    )
    summaries = {}
    identity_payloads = {}
    for mode, slots, pspline_concurrency in modes:
        contract = copy.deepcopy(runtime)
        contract["cpu"]["dispatch_slots"] = slots
        plan = build_unified_execution_plan(
            _invocations(
                args.suite, documents, revision=args.expected_revision,
                pspline_concurrency=pspline_concurrency,
            ),
            expected_families=families,
        )
        identity_payloads[mode] = [task.identity_payload() for task in plan.graph.tasks]
        mode_started = time.perf_counter()
        result = run_unified_family_execution(
            plan, {"runtime_compute": contract},
            output_root=args.output_root / mode,
            scratch_root=args.scratch_root / mode,
            business_revision=args.expected_revision,
        )
        metrics = _family_task_metrics(args.output_root / mode, families)
        summaries[mode] = {
            "dispatch_slots": slots,
            "pspline_concurrency": pspline_concurrency if args.suite == "algebra" else None,
            **metrics,
            "wall_seconds": float(time.perf_counter() - mode_started),
            "scheduler_contract": dict(result.scheduler_contract),
            "scheduler_events": [dict(item) for item in result.scheduler_events],
        }
        if args.suite == "boosting":
            summaries[mode]["candidate_results"] = _boosting_logical_summary(
                result.task_values, plan.graph.task_ids,
            )
    identity_equal = identity_payloads["serial"] == identity_payloads["resource_aware"]
    hashes_equal = summaries["serial"]["task_hashes"] == summaries["resource_aware"]["task_hashes"]
    candidate_equivalence = None
    if args.suite == "boosting":
        left = summaries["serial"]["candidate_results"]
        right = summaries["resource_aware"]["candidate_results"]
        candidate_equivalence = {
            "completed_candidate_ids_equal": left["completed_candidate_ids"] == right["completed_candidate_ids"],
            "failed_candidate_ids_equal": left["failed_candidate_ids"] == right["failed_candidate_ids"],
            "selection_eligible_candidate_ids_equal": left["selection_eligible_candidate_ids"] == right["selection_eligible_candidate_ids"],
            "failure_records_equal": left["failures"] == right["failures"],
            "prediction_hashes_equal": left["prediction_hashes"] == right["prediction_hashes"],
            "result_logical_hash_equal": left["result_logical_hash"] == right["result_logical_hash"],
        }
    passed = identity_equal and hashes_equal and (
        candidate_equivalence is None or all(candidate_equivalence.values())
    )
    comparison_path = args.output_root / SUITE_OUTPUTS[args.suite]
    comparison = {
        "schema_version": f"intraday_ml_{args.suite}_family_comparison_v1",
        "status": "pass" if passed else "fail",
        "business_run_revision": args.expected_revision,
        "observational_comparison_only": True,
        "controlled_fields": {
            "task_manifest_path": str(args.task_manifest.resolve()),
            "task_manifest_sha256": sha256_file(args.task_manifest),
            "task_identities_equal": identity_equal,
            "candidate_fold_seed_numerical_contract_equal": identity_equal,
        },
        "only_intended_mode_difference": {
            "serial": {"dispatch_slots": 1, "pspline_concurrency": 1},
            "resource_aware": {
                "dispatch_slots": 12,
                "pspline_concurrency": 2 if args.suite == "algebra" else None,
            },
        },
        "families": list(families),
        "task_count": len(summaries["serial"]["task_hashes"]),
        "task_hashes_equal": hashes_equal,
        "candidate_equivalence": candidate_equivalence,
        "observed_wall_speedup": (
            summaries["serial"]["wall_seconds"]
            / summaries["resource_aware"]["wall_seconds"]
        ),
        "serial": summaries["serial"],
        "resource_aware": summaries["resource_aware"],
        "restricted_label_roles_opened": [],
        "formal_research_run_started": False,
    }
    comparison_sha = atomic_write_json(comparison_path, comparison)
    result_name = (
        "BOOSTING_TREE_CANARY_RESULT.json"
        if args.suite == "boosting" else f"{args.suite.upper()}_CANARY_RESULT.json"
    )
    result_path = args.output_root / result_name
    atomic_write_json(result_path, {
        "schema_version": f"intraday_ml_{args.suite}_canary_result_v1",
        "status": "complete" if passed else "failed",
        "business_run_revision": args.expected_revision,
        "comparison_path": str(comparison_path.resolve()),
        "comparison_sha256": comparison_sha,
        "restricted_label_roles_opened": [],
        "eligible_as_parent": False,
        "parent_eligibility": "canary_not_parent",
    })
    print(json.dumps({
        "status": "pass" if passed else "fail",
        "comparison": str(comparison_path),
        "result": str(result_path),
    }, sort_keys=True))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
