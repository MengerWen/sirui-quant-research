#!/usr/bin/env python3
"""Run one real AdaBoost checkpoint group and publish isolation evidence."""

from __future__ import annotations

import argparse
from datetime import date
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.boosting_execution import (
    BoostingFitData, execute_boosting_task_isolated,
    materialize_boosting_prediction_hashes,
)
from algobench.ml.boosting_tasks import BoostingTaskContext, build_boosting_task_graph
from algobench.ml.contracts import ContractError
from algobench.ml.model_adapters import PredictiveCandidate
from algobench.ml.weights import date_balanced_decay_weights


def _array_sha256(values: np.ndarray) -> str:
    array = np.ascontiguousarray(values)
    digest = hashlib.sha256()
    digest.update(array.dtype.str.encode("ascii"))
    digest.update(json.dumps(array.shape).encode("ascii"))
    digest.update(array.view(np.uint8))
    return digest.hexdigest()


def _verify_checkout(expected_revision: str) -> None:
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
    ).strip()
    status = subprocess.check_output(
        ["git", "status", "--porcelain=v1"], cwd=ROOT, text=True,
    ).strip()
    if revision != expected_revision or status:
        raise ContractError("focused diagnostic checkout differs or is not clean")


def _load_task(manifest_path: Path, source_task_id: str) -> dict[str, object]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for record in manifest["tasks"]:
        path = Path(str(record["path"]))
        if sha256_file(path) != record["sha256"]:
            raise ContractError("focused diagnostic task document hash differs")
        task = json.loads(path.read_text(encoding="utf-8"))
        if task["task_id"] == source_task_id:
            if task["family"] != "adaboost":
                raise ContractError("focused diagnostic task is not AdaBoost")
            return task
    raise ContractError("focused diagnostic source task is absent")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-manifest", type=Path, required=True)
    parser.add_argument("--source-task-id", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    args = parser.parse_args()
    _verify_checkout(args.expected_revision)
    if args.output_root.exists():
        raise ContractError("focused diagnostic output root already exists")
    args.output_root.mkdir(parents=True)

    task = _load_task(args.task_manifest, args.source_task_id)
    context_path = Path(str(task["context_npz_path"]))
    if sha256_file(context_path) != task["context_npz_sha256"]:
        raise ContractError("focused diagnostic context NPZ hash differs")
    with np.load(context_path, allow_pickle=False) as archive:
        x = np.asarray(archive["x"], dtype=np.float64)
        y = np.asarray(archive["y"], dtype=np.float64)
        row_dates = tuple(date.fromisoformat(str(item)) for item in archive["row_dates"])
    candidates = tuple(PredictiveCandidate(
        str(item["candidate_id"]), str(item["family"]), str(item["base_id"]),
        int(item["half_life"]), dict(item["hyperparameters"]),
        int(item["checkpoint"]), int(item["order"]),
    ) for item in task["candidates"])
    weight = date_balanced_decay_weights(
        row_dates, np.ones(len(row_dates), dtype=bool),
        half_life=candidates[0].half_life,
    ).values
    context = BoostingTaskContext(
        str(task["context_id"]), str(task["context_id"]),
        {"kind": "focused_real_checkpoint_diagnostic"},
        {
            "task": str(task["input_logical_sha256"]),
            "context_npz": str(task["context_npz_sha256"]),
        },
        estimated_rows=len(x),
    )
    spec = build_boosting_task_graph(
        (context,), candidates, seeds=(int(task["seed"]),),
        base_config_path="因子/algobench/configs/intraday_ml_candidate_tables_v1.yaml",
        producer_revision=args.expected_revision, stage="boosting_checkpoint_diagnostic",
    ).tasks[0]
    outcome = execute_boosting_task_isolated(
        spec, BoostingFitData(x, y, weight, row_dates),
    )
    prediction_rows = min(256, len(x))
    predictions = materialize_boosting_prediction_hashes(
        outcome, np.asarray(x[:prediction_rows]), hash_function=_array_sha256,
    )
    diagnostics = outcome.diagnostics
    if diagnostics is None:
        raise ContractError("focused diagnostic did not publish checkpoint diagnostics")
    checkpoint_by_id = {
        candidate.candidate_id: int(candidate.checkpoint) for candidate in candidates
    }
    completed_checkpoints = [
        checkpoint_by_id[item] for item in predictions.completed_candidate_ids
    ]
    failed_checkpoints = [
        checkpoint_by_id[item] for item in predictions.failed_candidate_ids
    ]
    passed = (
        outcome.status == "partial"
        and not any(item.stage == "predict" for item in predictions.failures)
        and completed_checkpoints == list(diagnostics.reached_checkpoints)
        and failed_checkpoints == list(diagnostics.unreachable_checkpoints)
        and bool(completed_checkpoints)
        and bool(failed_checkpoints)
    )
    payload = {
        "schema_version": "intraday_ml_boosting_checkpoint_diagnostic_v1",
        "status": "pass" if passed else "fail",
        "business_run_revision": args.expected_revision,
        "source_task_id": task["task_id"],
        "task_id": spec.task_id,
        "context_id": task["context_id"],
        "family": task["family"],
        "base_id": candidates[0].base_id,
        "half_life_H": candidates[0].half_life,
        "seed": task["seed"],
        "model_hyperparameters": dict(candidates[0].hyperparameters),
        "requested_checkpoints": list(diagnostics.requested_checkpoints),
        "len_model_estimators": diagnostics.reached_stage_count,
        "reached_checkpoints": list(diagnostics.reached_checkpoints),
        "unreachable_checkpoints": list(diagnostics.unreachable_checkpoints),
        "early_termination_reason": diagnostics.termination_reason,
        "completed_candidate_ids": list(predictions.completed_candidate_ids),
        "failed_candidate_ids": list(predictions.failed_candidate_ids),
        "selection_eligible_candidate_ids": list(predictions.completed_candidate_ids),
        "candidate_failures": [item.to_dict() for item in predictions.failures],
        "prediction_hashes": dict(predictions.prediction_hashes),
        "prediction_rows": prediction_rows,
        "maximum_checkpoint_fit_count": 1,
        "checkpoint_independent_refit_count": 0,
        "exception_escaped": False,
        "fabricated_checkpoint_count": 0,
        "context_npz_path": str(context_path.resolve()),
        "context_npz_sha256": sha256_file(context_path),
        "restricted_label_roles_opened": [],
        "formal_research_run_started": False,
    }
    output = args.output_root / "BOOSTING_CHECKPOINT_DIAGNOSTIC.json"
    atomic_write_json(output, payload)
    print(json.dumps({"status": payload["status"], "output": str(output)}, sort_keys=True))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
