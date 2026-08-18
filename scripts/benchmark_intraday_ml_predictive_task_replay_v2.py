#!/usr/bin/env python3
"""Replay one frozen predictive fit task on its exact real-data fold.

This diagnostic deliberately executes the production fit implementation.  It
can narrow a multi-half-life task to one H without changing candidates within
that H, and can switch LightGBM gradient quantization only for an explicit
backend-failure comparison.  The output is evidence, never a Development
result or a parent-eligible artifact.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import sys
import time
import traceback

import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import logical_hash
from algobench.ml.execution_contracts import ResourceRequest, TaskSpec
from algobench.ml.model_adapters import render_predictive_candidates
from algobench.ml.predictive_execution_v2 import (
    _execute_task,
    _initialize_predictive_worker,
)


def _task_spec(row: dict[str, object]) -> TaskSpec:
    request = row["resource_request"]
    assert isinstance(request, dict)
    return TaskSpec(
        task_id=str(row["task_id"]), stage=str(row["stage"]),
        family=str(row["family"]), selection_context=row["selection_context"],
        outer_fold=row.get("outer_fold"), inner_fold=row.get("inner_fold"),
        H=row.get("H"), base_config=row["base_config"],
        base_config_path=row.get("base_config_path"), seed=int(row["seed"]),
        checkpoint_group=row.get("checkpoint_group"),
        input_hashes=row["input_hashes"],
        dependencies=tuple(str(item) for item in row["dependencies"]),
        resource_request=ResourceRequest(
            int(request["cpu_tokens"]), int(request["memory_bytes"]),
            int(request.get("gpu_tokens", 0)),
        ),
        estimated_cost=float(row["estimated_cost"]),
        producer_revision=str(row["producer_revision"]),
        candidate=str(row.get("candidate", "")), order=int(row["order"]),
        max_concurrency=(
            None if row.get("max_concurrency") is None
            else int(row["max_concurrency"])
        ),
    )


def _narrow_half_life(
    task: TaskSpec, candidate_table: dict[str, object],
    dataset_manifest: dict[str, object], half_life: int,
) -> TaskSpec:
    rendered = render_predictive_candidates(
        candidate_table, (task.family,),
        feature_hash=str(dataset_manifest["feature_inventory_logical_hash"]),
    )
    by_id = {item.candidate_id: item for item in rendered}
    ids = tuple(str(item) for item in task.selection_context["candidate_ids"])
    narrowed = tuple(item for item in ids if by_id[item].half_life == half_life)
    if not narrowed:
        raise RuntimeError(f"task has no candidates for H={half_life}")
    context = dict(task.identity_payload()["selection_context"])
    context["candidate_ids"] = list(narrowed)
    context["candidate_orders"] = [by_id[item].order for item in narrowed]
    context["diagnostic_parent_task_id"] = task.task_id
    identity = {
        **task.identity_payload(), "selection_context": context, "H": half_life,
        "candidate": "|".join(narrowed),
    }
    return replace(
        task, task_id=logical_hash(identity), selection_context=context,
        H=half_life, candidate="|".join(narrowed),
    )


def _install_lightgbm_mode(use_quantized_grad: bool) -> None:
    from algobench.ml import tree_models

    original = tree_models.render_lightgbm_config

    def render(*args, **kwargs):
        output = original(*args, **kwargs)
        output["use_quantized_grad"] = use_quantized_grad
        if not use_quantized_grad:
            output.pop("num_grad_quant_bins", None)
            output.pop("stochastic_rounding", None)
            output.pop("quant_train_renew_leaf", None)
        return output

    tree_models.render_lightgbm_config = render


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-inventory", type=Path, required=True)
    parser.add_argument("--task-id", action="append", required=True)
    parser.add_argument("--dependency-shards", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--fold-manifest", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
    parser.add_argument("--feature-root", type=Path, required=True)
    parser.add_argument("--label-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--half-life", type=int, choices=(20, 40, 60, 120))
    parser.add_argument(
        "--lightgbm-gradient-mode", choices=("quantized", "full_precision"),
        default="quantized",
    )
    parser.add_argument("--repeat-count", type=int, default=1)
    args = parser.parse_args()
    if args.repeat_count <= 0:
        raise RuntimeError("repeat count must be positive")

    if any(os.environ.get(key) != "1" for key in (
        "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS", "BLIS_NUM_THREADS",
    )):
        raise RuntimeError("single-thread identity environment is not active")

    inventory = json.loads(args.task_inventory.read_text(encoding="utf-8"))
    rows = inventory.get("tasks", inventory)
    specs = tuple(_task_spec(dict(row)) for row in rows)
    originals = tuple(
        next(item for item in specs if item.task_id == task_id)
        for task_id in args.task_id
    )
    candidate_table = yaml.safe_load(
        args.candidate_table.read_text(encoding="utf-8")
    )
    manifest = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))
    if args.half_life is not None and len(originals) != 1:
        raise RuntimeError("half-life narrowing requires exactly one source task")
    tasks = tuple(
        original if args.half_life is None
        else _narrow_half_life(
            original, candidate_table, manifest, args.half_life,
        )
        for original in originals
    )
    if any(task.family != "lightgbm" for task in tasks):
        raise RuntimeError("this replay currently freezes only LightGBM mode")
    _install_lightgbm_mode(args.lightgbm_gradient_mode == "quantized")

    shard_root = args.scratch_root / "predictive_v2_shards"
    shared_root = args.scratch_root / "predictive_v2_shared"
    shard_root.mkdir(parents=True, exist_ok=True)
    shared_root.mkdir(parents=True, exist_ok=True)
    specs_by_id = {item.task_id: item for item in specs}
    specs_by_id.update({task.task_id: task for task in tasks})
    for dependency in dict.fromkeys(
        dependency for task in tasks for dependency in task.dependencies
    ):
        source = args.dependency_shards / dependency
        target = shard_root / dependency
        if not source.is_dir():
            raise RuntimeError(f"dependency shard is absent: {source}")
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target)

    _initialize_predictive_worker(
        tuple(specs_by_id.values()),
        {item.task_id: tuple(item.dependencies) for item in specs_by_id.values()},
        args.dataset_manifest, args.fold_manifest, candidate_table,
        ("regression_tree", "hist_gbrt", "lightgbm", "xgboost"),
        args.feature_root, args.label_root, shared_root, shard_root, 50_000,
        str(tasks[0].producer_revision),
    )
    started = time.perf_counter()
    status = "pass"
    error = None
    results = []
    repeat_seconds = []
    for repeat_index in range(args.repeat_count):
        for sequence_index, task in enumerate(tasks):
            shutil.rmtree(shard_root / task.task_id, ignore_errors=True)
            repeat_started = time.perf_counter()
            try:
                result = _execute_task(task)
                results.append({
                    "repeat_index": repeat_index,
                    "sequence_index": sequence_index,
                    "task_id": task.task_id,
                    "result": result,
                })
            except BaseException as exc:
                status = "fail"
                error = {
                    "repeat_index": repeat_index,
                    "sequence_index": sequence_index,
                    "task_id": task.task_id, "type": type(exc).__name__,
                    "message": str(exc), "traceback": traceback.format_exc(),
                }
                break
            finally:
                repeat_seconds.append({
                    "repeat_index": repeat_index,
                    "sequence_index": sequence_index,
                    "task_id": task.task_id,
                    "seconds": time.perf_counter() - repeat_started,
                })
        if status != "pass":
            break
    elapsed = time.perf_counter() - started
    payload = {
        "schema_version": "intraday_ml_predictive_task_real_replay_v2",
        "status": status, "synthetic_or_sampled_data_used": False,
        "formal_development_started": False,
        "parent_eligible": False, "restricted_label_roles_opened": [],
        "source_task_ids": [item.task_id for item in originals],
        "replay_task_ids": [item.task_id for item in tasks],
        "family": "lightgbm", "half_life_filter": args.half_life,
        "gradient_mode": args.lightgbm_gradient_mode,
        "requested_repeat_count": args.repeat_count,
        "completed_task_execution_count": len(results),
        "repeat_seconds": repeat_seconds,
        "candidate_counts_before_promotion": [
            len(task.selection_context["candidate_ids"]) for task in tasks
        ],
        "dataset_manifest_sha256": sha256_file(args.dataset_manifest),
        "task_inventory_sha256": sha256_file(args.task_inventory),
        "elapsed_seconds": elapsed, "results": results, "error": error,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        "status": status, "source_task_ids": payload["source_task_ids"],
        "replay_task_ids": payload["replay_task_ids"],
        "half_life_filter": args.half_life,
        "gradient_mode": args.lightgbm_gradient_mode,
        "requested_repeat_count": args.repeat_count,
        "completed_task_execution_count": len(results),
        "candidate_counts_before_promotion": payload[
            "candidate_counts_before_promotion"
        ],
        "elapsed_seconds": elapsed, "error": error,
    }, sort_keys=True))
    return 0 if status == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
