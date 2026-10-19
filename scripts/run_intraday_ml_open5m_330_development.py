"""Run the Development stage of the 330-factor study.

Every formal candidate runs every one of the fifteen monthly expanding folds.
Every candidate receives a minimum training budget. Stopping uses all folds
at common checkpoints, with no candidate elimination or successive halving.

Work is batched by method group rather than by candidate, because a
Long-10/Short-10 pair has to be scored on the same day at the same round for
its spread to exist at all.  Grouping changes nothing about how many boosters
are trained.
"""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd  # noqa: E402

from _open5m_330_common import (  # noqa: E402
    add_common_arguments,
    load_study,
    work_unit_subset,
    write_json,
)
from algobench.ml.contracts import ContractError  # noqa: E402
from algobench.ml.open5m_330_runtime import (  # noqa: E402
    AdmissionController,
    GIB,
    TaskIdentity,
    TaskStore,
    directory_bytes,
    load_day_block,
    resource_snapshot,
    run_development_fold,
    run_development_fold_pair,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument("--limit-candidates", type=int, default=None)
    parser.add_argument("--candidate-id", action="append", default=None)
    parser.add_argument("--group-id", action="append", default=None)
    parser.add_argument("--limit-trees", type=int, default=None)
    parser.add_argument("--fold-id", action="append", default=None)
    parser.add_argument("--peak-task-gib", type=float, default=28.0)
    parser.add_argument("--canary", action="store_true")
    parser.add_argument("--benchmark-rounds", type=int, default=None)
    args = parser.parse_args(argv)

    study = load_study(args)
    contract = study["contract"]
    identities = study["identities"]
    runtime = study["runtime"]
    units = work_unit_subset(
        study["manifest"], args.limit_candidates, args.candidate_id,
        args.group_id, args.limit_trees,
    )
    if args.benchmark_rounds is not None:
        if not args.canary or args.benchmark_rounds < 1:
            raise SystemExit("benchmark rounds require --canary and a positive budget")
        for unit in units:
            unit["candidates"] = [{**c, "max_boost_round": min(c["max_boost_round"], args.benchmark_rounds)} for c in unit["candidates"]]
    folds = study["folds"]
    if args.fold_id:
        wanted = set(args.fold_id)
        folds = tuple(fold for fold in folds if fold.fold_id in wanted)
        if not folds:
            raise SystemExit("no fold matches --fold-id")
    elif not args.canary and len(folds) != contract.dates.development_fold_count:
        raise SystemExit(
            f"expected {contract.dates.development_fold_count} folds, got {len(folds)}"
        )

    store = TaskStore(args.output / "tasks")
    controller = AdmissionController(
        guard_bytes=100 * GIB, reserve_bytes=20 * GIB,
        peak_task_bytes=int(args.peak_task_gib * GIB),
        cache_budget_bytes=runtime.cache_budget_bytes,
        max_concurrent_tasks=runtime.concurrent_tasks,
    )
    write_json(args.output / "runtime_config.json", runtime.payload())
    write_json(args.output / "resource_snapshot.json", resource_snapshot(
        hot_root=args.hot_root, run_root=args.run_root, output_root=args.output,
    ))

    from concurrent.futures import ProcessPoolExecutor, as_completed
    import multiprocessing
    import shutil
    task_identities = [_identity(study, unit, fold) for unit in units for fold in folds]
    slots = controller.safe_slots(hot_root_bytes=directory_bytes(args.hot_root))
    if slots < 1:
        raise SystemExit("no memory-safe cohort slot is available")
    from dataclasses import replace
    runtime = replace(runtime, concurrent_tasks=slots,
        threads_per_task=max(1, runtime.concurrent_tasks * runtime.threads_per_task // slots))
    args.effective_runtime = runtime
    write_json(args.output / "runtime_config.json", runtime.payload())
    # Each worker owns complete fold cohorts; no fold is pruned independently.
    with ProcessPoolExecutor(max_workers=slots, mp_context=multiprocessing.get_context("spawn")) as pool:
        futures = [pool.submit(_execute_unit, args, unit, folds) for unit in units]
        outcomes = [future.result() for future in as_completed(futures)]
    reused = sum(row["reused"] for row in outcomes)
    completed = sum(row["completed"] for row in outcomes)
    metrics_root = args.output / "metrics"
    metrics_root.mkdir(parents=True, exist_ok=True)
    staging = metrics_root / ("partitions-" + str(__import__('time').time_ns()))
    staging.mkdir()
    # Rebuild the dataset from every validated receipt, including reused tasks.
    for identity in task_identities:
        if store.reusable(identity):
            source = identity.directory(store.root) / "per_round_metrics.parquet"
            shutil.copyfile(source, staging / (identity.key() + ".parquet"))
    destination = metrics_root / "per_round_metrics.parquet"
    if destination.exists():
        destination.rename(metrics_root / ("archived-" + str(__import__('time').time_ns())))
    staging.rename(destination)
    summary = store.summarize(task_identities)
    result = {
        "schema_version": "open5m_330_development_result_v1",
        "stage": "development_canary" if args.canary else "development",
        "benchmark_rounds": args.benchmark_rounds,
        **identities,
        "runtime_config": runtime.payload(),
        "actual_concurrent_cohorts": slots,
        "cohorts": outcomes,
        "candidate_count": sum(len(unit["candidates"]) for unit in units),
        "work_unit_count": len(units),
        "pair_unit_count": sum(1 for unit in units if unit["kind"] == "pair"),
        "fold_count": len(folds),
        "expected_task_count": summary["expected"],
        "completed_task_count": summary["completed"],
        "reused_task_count": reused,
        "failed_task_count": summary["failed"],
        "newly_completed_task_count": completed,
        "complete_business_run": summary["complete_business_run"] and not args.canary,
        "correctness_passed": summary["failed"] == 0,
        "failures": summary["failures"][:20],
        "scratch_orphans": store.orphan_directories(task_identities),
        "output": str(args.output),
        "hot_root": str(args.hot_root),
        "throttle_events": controller.throttle_events[-20:],
        "unapproved_defaults": [
            row["key"] for row in study["manifest"]["unapproved_defaults"]
        ],
    }
    write_json(args.output / "development_result.json", result)
    print(canonical_summary(result))
    return 0 if summary["failed"] == 0 else 1


_WORKER_STUDY = None
_WORKER_BLOCKS = None


def _identity(study, unit, fold):
    ids = study["identities"]
    return TaskIdentity(stage="development", candidate_id=unit["task_id"], fold_id=fold.fold_id,
        seed=study["contract"].execution.seed, backend_identity=ids["backend_identity"],
        contract_hash=ids["contract_hash"], input_hash=ids["input_hash"], candidate_hash=ids["candidate_hash"])


def _execute_unit(args, unit, folds):
    global _WORKER_STUDY, _WORKER_BLOCKS
    from collections import OrderedDict
    from algobench.ml.open5m_330_cohort import run_cohort
    from algobench.ml.open5m_330_ranking import assert_effective_identity
    from _open5m_330_common import read_json
    if _WORKER_STUDY is None:
        _WORKER_STUDY = load_study(args)
        _WORKER_STUDY["runtime"] = args.effective_runtime
        _WORKER_BLOCKS = OrderedDict()
    study = _WORKER_STUDY
    store = TaskStore(args.output / "tasks")
    identities = [_identity(study, unit, fold) for fold in folds]
    stamp = args.output / "cohorts" / (unit["task_id"] + ".json")
    keys = [i.key() for i in identities]
    if stamp.is_file() and read_json(stamp).get("task_keys") == keys and all(store.reusable(i) for i in identities):
        return dict(unit=unit["task_id"], reused=len(folds), completed=0, timing=read_json(stamp)["timing"])
    # Cohort stopping depends on every fold, so partial cohorts restart together.
    for identity in identities:
        directory = identity.directory(store.root)
        if directory.exists() and (directory / "receipt.json").exists():
            directory.rename(directory.with_name(directory.name + ".partial-" + str(__import__('time').time_ns())))
        store.discard_incomplete(identity)
        store.begin(identity)
    budget = study["runtime"].cache_budget_bytes // max(1, study["runtime"].concurrent_tasks)
    def block_for(day):
        if day in _WORKER_BLOCKS:
            _WORKER_BLOCKS.move_to_end(day)
            return _WORKER_BLOCKS[day]
        block = load_day_block(study["contract"], hot_root=args.hot_root, labels_root=args.labels_root,
            trade_date=day, feature_columns=study["feature_columns"])
        _WORKER_BLOCKS[day] = block
        while len(_WORKER_BLOCKS) > 1 and sum(b.features.nbytes + b.size * 40 for b in _WORKER_BLOCKS.values()) > budget:
            _WORKER_BLOCKS.popitem(last=False)
        return block
    try:
        states, timing = run_cohort(study["contract"], unit, folds, block_for,
            num_threads=study["runtime"].threads_per_task,
            cache_root=args.run_root / "dataset-cache" / str(__import__('os').getpid()),
            cache_budget_bytes=budget, peak_bytes=int(args.peak_task_gib * GIB))
        for identity, state in zip(identities, states, strict=True):
            directory = identity.directory(store.root)
            receipt = {"timing": timing, "model_path": "model.txt", "metrics_path": "per_round_metrics.parquet",
                "validator": {"passed": True, "checks": ["complete_common_oof_checkpoints", "effective_parameters_match_contract"]},
                "rounds": timing["stopped_iteration"], "oof_date_count": len(state["fold"].validation_dates)}
            for index, leg in enumerate(state["legs"]):
                name = "model.txt" if index == 0 else "model_short.txt"
                leg["booster"].save_model(str(directory / name))
                prefix = "" if index == 0 else "short_"
                receipt[prefix + "effective_parameters"] = assert_effective_identity(study["contract"], leg["spec"], leg["booster"])
                receipt[prefix + "native_tree_count"] = leg["booster"].num_trees()
                receipt[prefix + "native_terminal"] = leg["terminal"]
                if index:
                    receipt["short_model_path"] = name
            pd.DataFrame(state["records"]).to_parquet(directory / "per_round_metrics.parquet", index=False)
            store.complete(identity, receipt)
        write_json(stamp, {"task_keys": keys, "timing": timing})
        return dict(unit=unit["task_id"], reused=0, completed=len(folds), timing=timing)
    except Exception as error:
        for identity in identities:
            if store.state(identity) == "running":
                store.fail(identity, error=str(error), traceback=traceback.format_exc())
        return dict(unit=unit["task_id"], reused=0, completed=0, error=str(error))


def canonical_summary(result: dict) -> str:
    import json

    return json.dumps({
        key: result[key] for key in (
            "stage", "contract_hash", "input_hash", "candidate_hash",
            "candidate_count", "work_unit_count", "fold_count",
            "expected_task_count",
            "completed_task_count", "reused_task_count", "failed_task_count",
            "complete_business_run", "correctness_passed", "output",
        )
    }, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    raise SystemExit(main())
