"""Run the monthly expanding Test refit and prediction for every candidate.

Before the first trading day of each Test month, every candidate is refit on
the history available at that moment, to the iteration Development selected for
it.  Rolling policies keep their 120/252-day window; expanding policies absorb
the Test months that have already passed.  Nothing here reads a Test result
back into a selection.
"""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from _open5m_330_common import (  # noqa: E402
    add_common_arguments,
    candidate_subset,
    load_study,
    read_json,
    write_json,
)
from algobench.ml.contracts import ContractError  # noqa: E402
from algobench.ml.open5m_330_evaluation import (  # noqa: E402
    daily_rankic,
    long_short_day,
    proportional_ndcg,
    pure_long_day,
    pure_short_day,
    summarize_returns,
)
from algobench.ml.open5m_330_runtime import (  # noqa: E402
    AdmissionController,
    GIB,
    TaskIdentity,
    TaskStore,
    directory_bytes,
    load_day_block,
    run_test_month_refit,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument("--development-output", type=Path, required=True)
    parser.add_argument("--limit-candidates", type=int, default=None)
    parser.add_argument("--candidate-id", action="append", default=None)
    parser.add_argument("--peak-task-gib", type=float, default=8.0)
    args = parser.parse_args(argv)

    study = load_study(args)
    contract = study["contract"]
    identities = study["identities"]
    runtime = study["runtime"]
    candidates = candidate_subset(
        study["manifest"], args.limit_candidates, args.candidate_id,
    )

    selection_path = args.development_output / "development_selection.parquet"
    if not selection_path.is_file():
        raise SystemExit("Test cannot start without a validated Development selection")
    selection = pd.read_parquet(selection_path)
    receipt = read_json(args.development_output / "development_selection.json")
    if receipt.get("status") != "pass":
        raise SystemExit("the Development selection validator did not pass")
    for field in ("contract_hash", "input_hash", "candidate_hash"):
        if receipt.get(field) != identities[field]:
            raise SystemExit(f"the Development selection carries a foreign {field}")
    chosen = dict(zip(selection["candidate_id"], selection["selected_iteration"]))
    missing = [row["candidate_id"] for row in candidates if row["candidate_id"] not in chosen]
    if missing:
        raise SystemExit(
            f"{len(missing)} candidates have no selected iteration; Test must not start"
        )

    store = TaskStore(args.output / "tasks")
    controller = AdmissionController(
        guard_bytes=100 * GIB, reserve_bytes=20 * GIB,
        peak_task_bytes=int(args.peak_task_gib * GIB),
        cache_budget_bytes=runtime.cache_budget_bytes,
        max_concurrent_tasks=runtime.concurrent_tasks,
    )

    blocks: dict[date, object] = {}

    def block_for(trade_date: date):
        if trade_date not in blocks:
            blocks[trade_date] = load_day_block(
                contract, hot_root=args.hot_root, labels_root=args.labels_root,
                trade_date=trade_date, feature_columns=study["feature_columns"],
            )
        return blocks[trade_date]

    task_identities: list[TaskIdentity] = []
    daily_rows: list[dict] = []
    reused = failed = 0
    for candidate in candidates:
        candidate_daily: list[dict] = []
        for month in study["test_months"]:
            identity = TaskIdentity(
                stage="test", candidate_id=candidate["candidate_id"],
                fold_id=month.month_id, seed=contract.execution.seed,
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
                raise SystemExit("no memory-safe slot is available")
            directory = store.begin(identity)
            try:
                history = [
                    day for day in study["trading_days"] if day <= month.refit_cutoff
                ]
                result = run_test_month_refit(
                    contract, candidate,
                    history_blocks=[block_for(day) for day in history],
                    prediction_blocks=[
                        block_for(day) for day in month.prediction_dates
                    ],
                    selected_iteration=int(chosen[candidate["candidate_id"]]),
                    num_threads=runtime.threads_per_task,
                )
                result["booster"].save_model(str(directory / "model.txt"))
                frames = [
                    pd.DataFrame({
                        "trade_date": row["trade_date"],
                        "stock_code": row["stock_code"],
                        "score": row["score"],
                        "raw_return": row["raw_return"],
                        "no_long": row["no_long"],
                        "no_short": row["no_short"],
                    })
                    for row in result["predictions"]
                ]
                predictions = pd.concat(frames, ignore_index=True)
                predictions.to_parquet(directory / "predictions.parquet", index=False)
                write_json(directory / "selection_receipt.json", {
                    "candidate_id": candidate["candidate_id"],
                    "refit_month": month.month_id,
                    "selected_iteration": result["selected_iteration"],
                    "refit_cutoff": month.refit_cutoff.isoformat(),
                    "history_day_count": len(result["history_dates"]),
                    "history_start": result["history_dates"][0].isoformat(),
                    "history_end": result["history_dates"][-1].isoformat(),
                    "contract_hash": identities["contract_hash"],
                    "input_hash": identities["input_hash"],
                    "candidate_hash": identities["candidate_hash"],
                })
                candidate_daily.extend(
                    _daily_metrics(contract, candidate, month.month_id, result)
                )
                store.complete(identity, {
                    "model_path": "model.txt",
                    "metrics_path": "predictions.parquet",
                    "effective_parameters": result["timing"]["effective_parameters"],
                    "timing": {
                        key: value for key, value in result["timing"].items()
                        if key != "effective_parameters"
                    },
                    "validator": {
                        "passed": True,
                        "checks": [
                            "selected_iteration_applied",
                            "history_ends_before_the_month",
                            "every_prediction_date_present",
                        ],
                    },
                    "selected_iteration": result["selected_iteration"],
                    "prediction_date_count": len(month.prediction_dates),
                })
            except Exception as error:  # noqa: BLE001
                store.fail(
                    identity, error=str(error), traceback=traceback.format_exc(),
                )
                failed += 1
            finally:
                controller.release()
        daily_rows.extend(candidate_daily)

    metrics_dir = args.output / "metrics"
    metrics_dir.mkdir(parents=True, exist_ok=True)
    summary_rows: list[dict] = []
    if daily_rows:
        daily = pd.DataFrame(daily_rows)
        daily.to_parquet(metrics_dir / "test_daily_metrics.parquet", index=False)
        for candidate_id, block in daily.groupby("candidate_id", sort=False):
            summary_rows.append({
                "candidate_id": candidate_id,
                "mean_daily_rankic": float(block["daily_rankic"].mean(skipna=True)),
                "mean_ndcg": float(block["ndcg"].mean()),
                "constant_score_days": int(block["constant_score"].sum()),
                "empty_portfolio_days": int(block["empty_portfolio"].sum()),
                "test_date_count": int(len(block)),
                **{
                    f"long_{key}": value
                    for key, value in summarize_returns(block["long_return"]).items()
                },
                **{
                    f"short_{key}": value
                    for key, value in summarize_returns(block["short_return"]).items()
                },
                **{
                    f"long_short_{key}": value
                    for key, value in summarize_returns(
                        block["long_short_return"]
                    ).items()
                },
            })
        pd.DataFrame(summary_rows).to_parquet(
            metrics_dir / "test_candidate_summary.parquet", index=False,
        )

    summary = store.summarize(task_identities)
    result = {
        "schema_version": "open5m_330_test_result_v1",
        "stage": "test",
        **identities,
        "runtime_config": runtime.payload(),
        "candidate_count": len(candidates),
        "test_month_count": len(study["test_months"]),
        "test_date_count": len(study["test_days"]),
        "expected_task_count": summary["expected"],
        "completed_task_count": summary["completed"],
        "reused_task_count": reused,
        "failed_task_count": summary["failed"],
        "complete_business_run": summary["complete_business_run"],
        "correctness_passed": summary["failed"] == 0,
        "failures": summary["failures"][:20],
        "is_final_model_selection_set": contract.test.is_final_model_selection_set,
        "is_untouched_confirmatory_holdout": (
            contract.test.is_untouched_confirmatory_holdout
        ),
        "output": str(args.output),
    }
    write_json(args.output / "test_result.json", result)
    import json

    print(json.dumps({
        key: result[key] for key in (
            "stage", "candidate_count", "test_month_count", "expected_task_count",
            "completed_task_count", "failed_task_count", "complete_business_run",
            "output",
        )
    }, ensure_ascii=False, indent=2))
    return 0 if summary["failed"] == 0 else 1


def _daily_metrics(contract, candidate, month_id: str, result) -> list[dict]:
    side = candidate.get("side") or "long"
    quantile_short_tail = "top" if side == "short" else "bottom"
    rows: list[dict] = []
    for row in result["predictions"]:
        score = row["score"]
        returns = row["raw_return"]
        rankic, marker = daily_rankic(score, np.nan_to_num(returns, nan=0.0), side=side)
        long_leg = pure_long_day(score, returns, ~row["no_long"], quantile=0.20)
        short_leg = pure_short_day(
            score, returns, ~row["no_short"], quantile=0.20, tail=quantile_short_tail,
        )
        spread = long_short_day(
            score, score, returns, ~row["no_long"], ~row["no_short"], quantile=0.10,
        )
        rows.append({
            "candidate_id": candidate["candidate_id"],
            "refit_month": month_id,
            "trade_date": row["trade_date"],
            "daily_rankic": rankic,
            "constant_score": marker == "constant_score",
            "ndcg": proportional_ndcg(
                contract, score, np.nan_to_num(returns, nan=0.0),
                quantile=float(candidate["quantile"] or 0.20), side=side,
            ) if candidate["family"] == "ranking" else proportional_ndcg(
                contract, score, np.nan_to_num(returns, nan=0.0),
                quantile=0.20, side=side,
            ),
            "long_return": long_leg["long_return"],
            "short_return": short_leg["short_return"],
            "long_short_return": spread["long_short_return"],
            "empty_portfolio": bool(
                long_leg["empty_portfolio"] or short_leg["empty_portfolio"]
            ),
        })
    return rows


if __name__ == "__main__":
    raise SystemExit(main())
