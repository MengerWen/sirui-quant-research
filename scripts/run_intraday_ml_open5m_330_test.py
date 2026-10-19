"""Score the whole Test range once with every frozen result.

Models arrive as saved boosters and are only ever asked to predict.  There is
no training call, no label read into a dataset and no month boundary, so no
Test day can reach a tree.  A joint result loads both legs and forms the same
spread Development selected it on.  Test metrics are written and nothing reads
them back into a choice.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from _open5m_330_common import (  # noqa: E402
    add_common_arguments,
    load_study,
    read_json,
    write_json,
)
from algobench.ml.open5m_330_evaluation import (  # noqa: E402
    daily_rankic,
    long_short_day,
    proportional_ndcg,
    pure_long_day,
    pure_short_day,
    summarize_returns,
)
from algobench.ml.open5m_330_ranking import (  # noqa: E402
    effective_parameters,
    require_booster_dependencies,
)
from algobench.ml.open5m_330_runtime import (  # noqa: E402
    TaskStore,
    frozen_test_task_identities,
    load_day_block,
    run_frozen_test_prediction,
    file_sha256,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument("--development-output", type=Path, required=True)
    parser.add_argument("--final-refit-output", type=Path, required=True)
    args = parser.parse_args(argv)

    study = load_study(args)
    contract = study["contract"]
    identities = study["identities"]
    runtime = study["runtime"]
    window = study["test_window"]
    manifest = study["manifest"]

    refit = read_json(args.final_refit_output / "final_refit_result.json")
    if refit.get("status") != "pass":
        raise SystemExit("Test cannot start without a complete final refit stage")
    for field in ("contract_hash", "input_hash", "candidate_hash", "backend_identity"):
        if refit.get(field) != identities[field]:
            raise SystemExit(f"the frozen models carry a foreign {field}")
    if refit.get("reads_test") is not False:
        raise SystemExit("the freeze receipts do not attest that Test was unread")

    frozen_by_result: dict[str, list[dict]] = {}
    for row in refit["models"]:
        frozen_by_result.setdefault(row["strategy_result_id"], []).append(row)

    selection = pd.read_parquet(
        args.development_output / "development_selection.parquet"
    ).to_dict("records")
    by_candidate = {
        row["candidate_id"]: row for row in manifest["formal_candidates"]
    }

    require_booster_dependencies("lightgbm")
    import lightgbm as lgb

    store = TaskStore(args.output / "tasks")
    task_identities = frozen_test_task_identities(
        contract, manifest, selection,
        input_hash=identities["input_hash"],
        backend_identity=identities["backend_identity"],
    )
    metrics_dir = args.output / "metrics"
    metrics_dir.mkdir(parents=True, exist_ok=True)

    blocks = [
        load_day_block(
            contract, hot_root=args.hot_root, labels_root=args.labels_root,
            trade_date=day, feature_columns=study["feature_columns"],
        )
        for day in window.prediction_dates
    ]

    daily_frames: list[pd.DataFrame] = []
    summary_rows: list[dict] = []
    reused = 0
    for row, identity in zip(selection, task_identities, strict=True):
        models = frozen_by_result.get(row["strategy_result_id"])
        if not models:
            raise SystemExit(
                f"{row['strategy_result_id']} has no frozen model"
            )
        if store.reusable(identity):
            reused += 1
            directory = identity.directory(store.root)
            daily_frames.append(pd.read_parquet(directory / "daily_metrics.parquet"))
            summary_rows.append(read_json(directory / "summary.json"))
            continue
        store.discard_incomplete(identity)
        directory = store.begin(identity)
        try:
            scored = []
            for model in models:
                if file_sha256(model["model_path"]) != model.get("model_sha256"):
                    raise ValueError("frozen model content hash mismatch")
                if int(model["selected_iteration"]) != int(row["selected_iteration"]) or model["tree_id"] != row["tree_id"]:
                    raise ValueError("frozen model differs from selected tree or iteration")
                booster = lgb.Booster(model_file=str(model["model_path"]))
                if booster.num_trees() != model["trained_rounds"]:
                    raise ValueError("frozen tree count mismatch")
                observed = effective_parameters(booster)
                drifted = [
                    key for key, value in (model["effective_parameters"] or {}).items()
                    if key in observed and observed[key] != value
                ]
                if drifted:
                    raise ValueError(
                        f"{model['candidate_id']}: Test model parameters differ "
                        f"from the freeze: {drifted}"
                    )
                started = time.perf_counter()
                result = run_frozen_test_prediction(
                    contract, booster=booster, prediction_blocks=blocks,
                    num_threads=runtime.threads_per_task,
                )
                result["prediction_seconds"] = time.perf_counter() - started
                result["model"] = model
                result["candidate"] = by_candidate[model["candidate_id"]]
                result["effective_parameters"] = observed
                scored.append(result)

            daily = pd.DataFrame(_daily_metrics(contract, row, scored))
            daily.to_parquet(directory / "daily_metrics.parquet", index=False)
            pd.concat(
                [
                    pd.DataFrame({
                        "trade_date": item["trade_date"],
                        "stock_code": item["stock_code"],
                        "score": item["score"],
                        "candidate_id": leg["model"]["candidate_id"],
                    })
                    for leg in scored for item in leg["predictions"]
                ],
                ignore_index=True,
            ).to_parquet(directory / "predictions.parquet", index=False)
            summary = _summarize(row, daily, scored)
            write_json(directory / "summary.json", summary)
            summary_rows.append(summary)
            daily_frames.append(daily)
            write_json(directory / "prediction_receipt.json", {
                "strategy_result_id": row["strategy_result_id"],
                "model_count": len(scored),
                "candidate_ids": [
                    leg["model"]["candidate_id"] for leg in scored
                ],
                "frozen_tree_counts": [leg["frozen_tree_count"] for leg in scored],
                "retraining_in_test": False,
                "prediction_start": window.prediction_dates[0].isoformat(),
                "prediction_end": window.prediction_dates[-1].isoformat(),
                "prediction_date_count": len(window.prediction_dates),
                "model_history_end": window.model_history_end.isoformat(),
                "contract_hash": identities["contract_hash"],
                "input_hash": identities["input_hash"],
                "candidate_hash": identities["candidate_hash"],
            })
            store.complete(identity, {
                "model_path": str(models[0]["model_path"]),
                **({"short_model_path": str(models[1]["model_path"])} if len(models) == 2 else {}),
                "metrics_path": "daily_metrics.parquet",
                "summary_path": "summary.json",
                "predictions_path": "predictions.parquet",
                "prediction_receipt_path": "prediction_receipt.json",
                "effective_parameters": scored[0]["effective_parameters"],
                "timing": {
                    "prediction_seconds": sum(
                        leg["prediction_seconds"] for leg in scored
                    ),
                    "training_seconds": 0.0,
                    "prediction_date_count": len(window.prediction_dates),
                },
                "validator": {
                    "passed": True,
                    "checks": [
                        "models_were_frozen_before_test",
                        "no_training_call_in_test",
                        "every_test_date_scored",
                        "tree_count_unchanged",
                    ],
                },
                "prediction_date_count": len(window.prediction_dates),
            })
        except Exception as error:  # noqa: BLE001
            store.fail(identity, error=str(error), traceback=traceback.format_exc())

    if daily_frames:
        pd.concat(daily_frames, ignore_index=True).to_parquet(
            metrics_dir / "test_daily_metrics.parquet", index=False,
        )
    if summary_rows:
        columns = ["strategy_result_id", "result_id", "sharpe_metric", "model_count",
            "selected_iteration", "sharpe", "mean_daily_return", "return_std",
            "effective_days", "test_date_count", "diagnostic_mean_daily_rankic",
            "diagnostic_mean_ndcg", "constant_score_days", "empty_portfolio_days"]
        pd.DataFrame(summary_rows).reindex(columns=columns).to_parquet(
            metrics_dir / "test_result_summary.parquet", index=False,
        )

    task_summary = store.summarize(task_identities)
    payload = {
        "schema_version": "open5m_330_test_result_v3",
        "stage": "test",
        **identities,
        "runtime_config": runtime.payload(),
        "mode": contract.test.mode,
        "models_entering_test_rule": contract.test.models_entering_test_rule,
        "strategy_result_count": len(selection),
        "model_count": refit["model_count"],
        "test_refit_count": contract.test.test_refit_count,
        "retraining_in_test": False,
        "model_source": contract.test.model_source,
        "model_history_end": window.model_history_end.isoformat(),
        "test_date_count": len(window.prediction_dates),
        "expected_task_count": task_summary["expected"],
        "completed_task_count": task_summary["completed"],
        "reused_task_count": reused,
        "failed_task_count": task_summary["failed"],
        "complete_business_run": task_summary["complete_business_run"],
        "correctness_passed": task_summary["failed"] == 0,
        "failures": task_summary["failures"][:20],
        "test_informs_any_selection": contract.test.test_informs_any_selection,
        "is_final_model_selection_set": contract.test.is_final_model_selection_set,
        "is_untouched_confirmatory_holdout": (
            contract.test.is_untouched_confirmatory_holdout
        ),
        "holdout_caveat": contract.test.holdout_caveat,
        "output": str(args.output),
    }
    write_json(args.output / "test_result.json", payload)
    print(json.dumps({
        key: payload[key] for key in (
            "stage", "mode", "strategy_result_count", "model_count",
            "test_refit_count", "retraining_in_test", "test_date_count",
            "completed_task_count", "failed_task_count",
            "complete_business_run", "output",
        )
    }, ensure_ascii=False, indent=2))
    return 0 if task_summary["failed"] == 0 else 1


def _summarize(row, daily: pd.DataFrame, scored) -> dict:
    metric = str(row["sharpe_metric"])
    leg = {"long_sharpe": "long", "short_sharpe": "short",
           "long_short_sharpe": "long_short"}[metric]
    stats = summarize_returns(daily[f"{leg}_return"])
    return {
        "strategy_result_id": row["strategy_result_id"],
        "result_id": row["result_id"],
        "sharpe_metric": metric,
        "model_count": len(scored),
        "selected_iteration": int(row["selected_iteration"]),
        "sharpe": stats["sharpe"],
        "mean_daily_return": stats["mean"],
        "return_std": stats["std"],
        "effective_days": stats["effective_days"],
        "test_date_count": int(len(daily)),
        "diagnostic_mean_daily_rankic": float(
            daily["daily_rankic"].mean(skipna=True)
        ),
        "diagnostic_mean_ndcg": float(daily["ndcg"].mean()),
        "constant_score_days": int(daily["constant_score"].sum()),
        "empty_portfolio_days": int(daily["empty_portfolio"].sum()),
    }


def _daily_metrics(contract, row, scored) -> list[dict]:
    """One row per Test day for this result's own portfolio."""

    if len(scored) == 2:
        scored = sorted(scored, key=lambda leg: leg["candidate"].get("side") != "long")
        if [leg["candidate"].get("side") for leg in scored] != ["long", "short"]:
            raise ValueError("a paired result requires exactly one long and one short ranker")
    lead = scored[0]
    candidate = lead["candidate"]
    side = candidate.get("side") or "long"
    short_tail = "top" if side == "short" or len(scored) == 2 else "bottom"
    quantile = (
        float(candidate["quantile"] or 0.20)
        if candidate["family"] == "ranking" else 0.20
    )
    short_leg_source = scored[-1]
    rows: list[dict] = []
    for index, item in enumerate(lead["predictions"]):
        score = item["score"]
        short_score = short_leg_source["predictions"][index]["score"]
        returns = item["raw_return"]
        rankic, marker = daily_rankic(
            score, returns, side=side,
        )
        long_leg = pure_long_day(score, returns, ~item["no_long"], quantile=0.20)
        short_leg = pure_short_day(
            short_score, returns, ~item["no_short"], quantile=0.20,
            tail=short_tail,
        )
        spread = long_short_day(
            score, short_score, returns, ~item["no_long"], ~item["no_short"],
            quantile=0.10, short_tail=short_tail,
        )
        rows.append({
            "strategy_result_id": row["strategy_result_id"],
            "trade_date": item["trade_date"],
            "daily_rankic": rankic,
            "constant_score": marker == "constant_score",
            "ndcg": proportional_ndcg(
                contract, score, returns,
                quantile=quantile, side=side,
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
