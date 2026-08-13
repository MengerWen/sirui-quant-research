#!/usr/bin/env python3
"""Run a real-input raw-linear serial/parallel equivalence canary."""

from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
MIN_DAILY_RANKIC_ROWS = 1_000

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import ContractError, load_contract_bundle, logical_hash
from algobench.ml.development import _select_family, render_raw_linear_candidates
from algobench.ml.raw_linear_execution import (
    RawLinearExecutionAdapter,
    _output_digest,
    build_raw_linear_selection_plan,
    reduce_raw_linear_outputs,
    select_raw_linear_scores,
)
from algobench.ml.raw_linear_tasks import (
    RawLinearContextInput,
    RawLinearFoldInput,
    RawLinearValidationDay,
    execute_raw_linear_task,
)
from algobench.ml.stage_runtime import THREAD_ENVIRONMENT_VARIABLES
from algobench.ml.weights import HALF_LIVES, date_balanced_decay_weights


def _verify_checkout(expected_revision: str) -> None:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    status = subprocess.check_output(
        ["git", "status", "--porcelain=v1"], cwd=ROOT, text=True,
    ).strip()
    if revision != expected_revision or status:
        raise ContractError("raw-linear canary checkout differs or is not clean")


def _load_context(path: Path) -> tuple[np.ndarray, np.ndarray, tuple[date, ...]]:
    with np.load(path, allow_pickle=False) as arrays:
        x = np.asarray(arrays["x"], dtype=np.float64)
        y = np.asarray(arrays["y"], dtype=np.float64)
        row_dates = tuple(date.fromisoformat(str(item)) for item in arrays["row_dates"])
    if x.ndim != 2 or x.shape[1] != 127 or y.shape != (len(x),) or len(row_dates) != len(x):
        raise ContractError("raw-linear canary context arrays differ")
    return x, y, row_dates


def _context_input(path: Path) -> RawLinearContextInput:
    x, y, row_dates = _load_context(path)
    unique_dates = tuple(dict.fromkeys(row_dates))
    if len(unique_dates) <= 20:
        raise ContractError("raw-linear canary needs more than twenty real dates")
    validation_dates = set(unique_dates[-5:])
    fit_mask = np.asarray([value not in validation_dates for value in row_dates], dtype=np.bool_)
    fit_dates = tuple(value for value, keep in zip(row_dates, fit_mask, strict=True) if keep)
    weights = {
        H: date_balanced_decay_weights(
            fit_dates, np.ones(len(fit_dates), dtype=bool), half_life=H,
        ).values
        for H in HALF_LIVES
    }
    validation = []
    row_dates_array = np.asarray(row_dates, dtype=object)
    for value in unique_dates[-5:]:
        mask = row_dates_array == value
        day_x = np.asarray(x[mask], dtype=np.float64)
        day_y = np.asarray(y[mask], dtype=np.float64)
        if len(day_y) < MIN_DAILY_RANKIC_ROWS:
            raise ContractError(
                "raw-linear canary validation day is below the frozen "
                f"daily RankIC minimum: {value.isoformat()} rows={len(day_y)} "
                f"minimum={MIN_DAILY_RANKIC_ROWS}"
            )
        validation.append(RawLinearValidationDay(
            value.isoformat(), day_x, day_y,
            np.ones(len(day_y), dtype=np.bool_), True,
        ))
    return RawLinearContextInput(
        "real_raw_linear_canary", "outer_oof", "outer_canary",
        (RawLinearFoldInput(
            "inner_canary", np.asarray(x[fit_mask]), np.asarray(y[fit_mask]),
            weights, tuple(validation),
        ),),
    )


def _selection_record(selections) -> list[dict[str, object]]:
    return [
        {
            "context_id": context.context_id,
            "selected_candidate_ids": dict(context.selected_candidate_ids),
            "selection_logical_hash": context.selection_logical_hash,
        }
        for context in selections.contexts
    ]


def _failure_record(scores) -> list[dict[str, object]]:
    return [
        {
            "context_id": context.context_id,
            "failed_candidate_ids": list(context.failed_candidate_ids),
            "failures": [
                {
                    "candidate_id": item.candidate_id,
                    "error_type": item.error_type,
                    "error": item.error,
                }
                for item in context.failures
            ],
        }
        for context in scores.contexts
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context-npz", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--workers", type=int, choices=range(2, 13), default=12)
    args = parser.parse_args()
    _verify_checkout(args.expected_revision)
    if args.output_root.exists() or args.scratch_root.exists():
        raise ContractError("raw-linear canary output and scratch roots must be absent")
    args.output_root.mkdir(parents=True)
    args.scratch_root.mkdir(parents=True)
    for name in THREAD_ENVIRONMENT_VARIABLES:
        os.environ[name] = "1"
    bundle = load_contract_bundle(ROOT / "因子/algobench/configs")
    candidates = render_raw_linear_candidates(
        bundle.candidates, feature_hash="real-canary-total127",
    )
    plan = build_raw_linear_selection_plan(
        (_context_input(args.context_npz),), candidates,
        array_root=args.scratch_root / "arrays",
        producer_revision=args.expected_revision,
        input_hashes={
            "context_npz": sha256_file(args.context_npz),
            "candidate_table": logical_hash(bundle.candidates),
            "numerical_contract": logical_hash(bundle.numerical["numerical_contract"]),
        },
        base_config_path=str((ROOT / "因子/algobench/configs/intraday_ml_candidate_tables_v1.yaml").resolve()),
    )
    serial_started = time.perf_counter()
    serial_outputs = tuple(
        execute_raw_linear_task(plan.payloads[task.task_id]) for task in plan.graph.tasks
    )
    serial_wall = time.perf_counter() - serial_started
    parallel_started = time.perf_counter()
    parallel_run = RawLinearExecutionAdapter(
        bundle.stages, worker_count=args.workers,
    ).execute(plan)
    parallel_wall = time.perf_counter() - parallel_started
    serial_scores = reduce_raw_linear_outputs(plan, serial_outputs)
    parallel_scores = reduce_raw_linear_outputs(plan, parallel_run.outputs)
    serial_selection = select_raw_linear_scores(serial_scores, candidates, _select_family)
    parallel_selection = select_raw_linear_scores(parallel_scores, candidates, _select_family)
    serial_hashes = {item.task_id: _output_digest(item) for item in serial_outputs}
    parallel_hashes = {item.task_id: _output_digest(item) for item in parallel_run.outputs}
    serial_selected = _selection_record(serial_selection)
    parallel_selected = _selection_record(parallel_selection)
    serial_failures = _failure_record(serial_scores)
    parallel_failures = _failure_record(parallel_scores)
    passed = (
        serial_hashes == parallel_hashes
        and serial_selected == parallel_selected
        and serial_failures == parallel_failures
        and len(serial_hashes) == plan.graph.total_units
    )
    comparison_path = args.output_root / "RAW_LINEAR_COMPARISON.json"
    comparison = {
        "schema_version": "intraday_ml_raw_linear_comparison_v1",
        "status": "pass" if passed else "fail",
        "business_run_revision": args.expected_revision,
        "observational_comparison_only": True,
        "controlled_fields": {
            "context_npz_path": str(args.context_npz.resolve()),
            "context_npz_sha256": sha256_file(args.context_npz),
            "candidate_table_logical_hash": logical_hash(bundle.candidates),
            "numerical_contract_logical_hash": logical_hash(bundle.numerical["numerical_contract"]),
            "task_inventory_logical_hash": plan.graph.inventory_record()["inventory_logical_hash"],
        },
        "only_intended_mode_difference": {
            "serial": {"dispatch_mode": "in_process", "workers": 1},
            "parallel": {"dispatch_mode": "shared_resource_scheduler", "workers": args.workers},
        },
        "task_count": plan.graph.total_units,
        "task_output_hashes_equal": serial_hashes == parallel_hashes,
        "selections_equal": serial_selected == parallel_selected,
        "failures_equal": serial_failures == parallel_failures,
        "serial_task_output_hashes": serial_hashes,
        "parallel_task_output_hashes": parallel_hashes,
        "serial_selection": serial_selected,
        "parallel_selection": parallel_selected,
        "serial_failures": serial_failures,
        "parallel_failures": parallel_failures,
        "serial_wall_seconds": serial_wall,
        "parallel_wall_seconds": parallel_wall,
        "observed_wall_speedup": serial_wall / parallel_wall,
        "parallel_attempts": dict(parallel_run.attempts),
        "parallel_scheduler_events": [dict(item) for item in parallel_run.scheduler_events],
        "restricted_label_roles_opened": [],
        "formal_research_run_started": False,
    }
    comparison_sha = atomic_write_json(comparison_path, comparison)
    result_path = args.output_root / "RAW_LINEAR_CANARY_RESULT.json"
    atomic_write_json(result_path, {
        "schema_version": "intraday_ml_raw_linear_canary_result_v1",
        "status": "complete" if passed else "failed",
        "business_run_revision": args.expected_revision,
        "comparison_path": str(comparison_path.resolve()),
        "comparison_sha256": comparison_sha,
        "task_count": plan.graph.total_units,
        "restricted_label_roles_opened": [],
        "eligible_as_parent": False,
        "parent_eligibility": "canary_not_parent",
    })
    print(json.dumps({
        "status": "pass" if passed else "fail",
        "comparison": str(comparison_path),
        "result": str(result_path),
        "speedup": serial_wall / parallel_wall,
    }, sort_keys=True))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
