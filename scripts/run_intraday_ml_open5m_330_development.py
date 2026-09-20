"""Run the Development stage of the 330-factor study.

Every formal candidate runs every one of the fifteen monthly expanding folds.
There is no runtime elimination, no successive halving and no early stopping:
a candidate that performs badly still produces a complete per-round record.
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
    candidate_subset,
    load_study,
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
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument("--limit-candidates", type=int, default=None)
    parser.add_argument("--candidate-id", action="append", default=None)
    parser.add_argument("--fold-id", action="append", default=None)
    parser.add_argument("--peak-task-gib", type=float, default=8.0)
    parser.add_argument("--canary", action="store_true")
    args = parser.parse_args(argv)

    study = load_study(args)
    contract = study["contract"]
    identities = study["identities"]
    runtime = study["runtime"]
    candidates = candidate_subset(
        study["manifest"], args.limit_candidates, args.candidate_id,
    )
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

    blocks: dict[date, object] = {}

    def block_for(trade_date: date):
        if trade_date not in blocks:
            blocks[trade_date] = load_day_block(
                contract, hot_root=args.hot_root, labels_root=args.labels_root,
                trade_date=trade_date, feature_columns=study["feature_columns"],
            )
        return blocks[trade_date]

    per_round_rows: list[dict] = []
    task_identities: list[TaskIdentity] = []
    completed = reused = failed = 0
    for candidate in candidates:
        for fold in folds:
            identity = TaskIdentity(
                stage="development", candidate_id=candidate["candidate_id"],
                fold_id=fold.fold_id, seed=contract.execution.seed,
                backend_identity=identities["backend_identity"],
                contract_hash=identities["contract_hash"],
                input_hash=identities["input_hash"],
                candidate_hash=identities["candidate_hash"],
            )
            task_identities.append(identity)
            if store.reusable(identity):
                reused += 1
                continue
            store.discard_incomplete(identity)
            if not controller.admit(hot_root_bytes=directory_bytes(args.hot_root)):
                raise SystemExit(
                    "no memory-safe slot is available; the guard is not negotiable"
                )
            directory = store.begin(identity)
            try:
                result = run_development_fold(
                    contract, candidate,
                    train_blocks=[block_for(day) for day in fold.train_dates],
                    validation_blocks=[block_for(day) for day in fold.validation_dates],
                    num_threads=runtime.threads_per_task,
                )
                model_path = directory / "model.txt"
                result["booster"].save_model(str(model_path))
                metrics = pd.DataFrame(result["per_round_metrics"])
                metrics["fold_id"] = fold.fold_id
                metrics["oof_date_count"] = result["oof_date_count"]
                metrics_path = directory / "per_round_metrics.parquet"
                metrics.to_parquet(metrics_path, index=False)
                per_round_rows.append(metrics)
                store.complete(identity, {
                    "model_path": "model.txt",
                    "metrics_path": "per_round_metrics.parquet",
                    "effective_parameters": result["timing"]["effective_parameters"],
                    "timing": {
                        key: value for key, value in result["timing"].items()
                        if key != "effective_parameters"
                    },
                    "validator": {
                        "passed": True,
                        "checks": [
                            "effective_parameters_match_contract",
                            "round_ceiling_reached",
                            "per_round_metrics_complete",
                        ],
                    },
                    "rounds": int(metrics["iteration"].max()),
                    "oof_date_count": result["oof_date_count"],
                })
                completed += 1
            except Exception as error:  # noqa: BLE001 - a failure is evidence
                store.fail(
                    identity, error=str(error), traceback=traceback.format_exc(),
                )
                failed += 1
            finally:
                controller.release()

    if per_round_rows:
        combined = pd.concat(per_round_rows, ignore_index=True)
        (args.output / "metrics").mkdir(parents=True, exist_ok=True)
        combined.to_parquet(
            args.output / "metrics" / "per_round_metrics.parquet", index=False,
        )

    summary = store.summarize(task_identities)
    result = {
        "schema_version": "open5m_330_development_result_v1",
        "stage": "development_canary" if args.canary else "development",
        **identities,
        "runtime_config": runtime.payload(),
        "candidate_count": len(candidates),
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


def canonical_summary(result: dict) -> str:
    import json

    return json.dumps({
        key: result[key] for key in (
            "stage", "contract_hash", "input_hash", "candidate_hash",
            "candidate_count", "fold_count", "expected_task_count",
            "completed_task_count", "reused_task_count", "failed_task_count",
            "complete_business_run", "correctness_passed", "output",
        )
    }, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    raise SystemExit(main())
