"""Final validator for the 330-factor study.

The validator refuses to call an incomplete or leaky run complete.  It checks
Development coverage, that all 133 method configurations survived, that every
strategy result chose on a concatenated-OOF Sharpe rather than a diagnostic or
an average of per-fold Sharpes, that each regression method produced both of
its independent lanes, that joint ranker results stayed pinned to one tree and
round, that every selected model was refit exactly once and stopped at the
Development end, and that Test trained nothing and fed nothing back.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd  # noqa: E402

from _open5m_330_common import (  # noqa: E402
    add_common_arguments,
    load_study,
    read_json,
    write_json,
)
from algobench.ml.open5m_330_runtime import (  # noqa: E402
    TaskStore,
    frozen_test_task_identities,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument("--development-output", type=Path, required=True)
    parser.add_argument("--final-refit-output", type=Path, required=True)
    parser.add_argument("--test-output", type=Path, required=True)
    parser.add_argument("--limit-results", type=int, default=None)
    parser.add_argument("--strategy-result-id", action="append",
                        default=None)
    args = parser.parse_args(argv)

    study = load_study(args)
    contract = study["contract"]
    identities = study["identities"]
    manifest = study["manifest"]
    strategy_results = list(manifest["strategy_results"])
    if args.strategy_result_id:
        wanted = set(args.strategy_result_id)
        strategy_results = [
            row for row in strategy_results
            if row["strategy_result_id"] in wanted
        ]
        if len(strategy_results) != len(wanted):
            raise SystemExit("some requested strategy result ids are unknown")
    if args.limit_results is not None:
        strategy_results = strategy_results[: args.limit_results]
    checks: list[dict] = []

    def check(name: str, passed: bool, detail: object = None) -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    # ---- Development ----------------------------------------------------
    development = read_json(args.development_output / "development_result.json")
    for field in ("contract_hash", "input_hash", "candidate_hash", "backend_identity"):
        check(f"development_{field}", development.get(field) == identities[field],
              {"expected": identities[field], "observed": development.get(field)})
    check("development_no_failures", development.get("failed_task_count") == 0,
          development.get("failures"))
    check("development_no_scratch_orphans",
          not development.get("scratch_orphans"), development.get("scratch_orphans"))
    check("development_covered_every_fold",
          development.get("fold_count") == contract.dates.development_fold_count,
          development.get("fold_count"))

    # ---- Selection ------------------------------------------------------
    selection_path = args.development_output / "development_selection.parquet"
    selection = None
    if selection_path.is_file():
        selection = pd.read_parquet(selection_path)
        receipt = read_json(args.development_output / "development_selection.json")
        check("selection_validator_passed", receipt.get("status") == "pass", receipt)
        check("selection_one_row_per_strategy_result",
              len(selection) == len(strategy_results)
              and not selection["strategy_result_id"].duplicated().any(),
              {"results": len(strategy_results), "rows": int(len(selection))})
        check("selection_covers_the_manifest",
              set(selection["strategy_result_id"]) == {
                  row["strategy_result_id"] for row in strategy_results
              })
        check("all_method_configurations_preserved",
              receipt.get("method_configurations_preserved")
              == len({name for row in strategy_results
                      for name in row["method_ids"]}),
              receipt.get("method_configurations_preserved"))
        check("selection_used_all_folds",
              bool((selection["fold_count"]
                    == contract.dates.development_fold_count).all()))
        check("sharpe_came_from_the_concatenated_oof",
              receipt.get("sharpe_source")
              == contract.selection.sharpe_source
              and contract.selection.fold_sharpe_averaging_forbidden is True,
              receipt.get("sharpe_source"))
        check("sharpe_formula_is_frozen",
              receipt.get("sharpe_formula") == "sqrt(252) * mean / std(ddof=1)",
              receipt.get("sharpe_formula"))
        check("diagnostics_did_not_select",
              contract.selection.diagnostics_may_not_select is True
              and set(selection["sharpe_metric"])
              <= {"long_sharpe", "short_sharpe", "long_short_sharpe"},
              sorted(set(selection["sharpe_metric"])))
        lanes = selection.groupby("method_id")["result_id"].nunique()
        regression_rows = selection[selection["family"] == "regression"]
        check("every_regression_method_has_two_independent_lanes",
              bool((lanes.reindex(
                  regression_rows["method_id"].unique()
              ) == 2).all()) if len(regression_rows) else True,
              int(len(regression_rows)))
        pure_long = set(
            regression_rows[
                regression_rows["result_id"] == "regression_pure_long"
            ]["method_id"]
        )
        long_short = set(
            regression_rows[
                regression_rows["result_id"] == "regression_long_short"
            ]["method_id"]
        )
        check("regression_lanes_cover_the_same_methods",
              pure_long == long_short, len(pure_long ^ long_short))
        joint = selection[selection["is_joint"]]
        check("joint_results_name_two_models_on_one_tree_and_round",
              all(len(str(value).split("+")) == 2 for value in joint["method_id"]),
              int(len(joint)))
        check("joint_results_exist_for_every_paired_history",
              len(joint) == sum(
                  1 for row in strategy_results if row["is_joint"]
              ), int(len(joint)))
    else:
        check("selection_present", False, str(selection_path))

    # ---- Final refits ---------------------------------------------------
    refit_path = args.final_refit_output / "final_refit_result.json"
    refit = None
    if refit_path.is_file():
        refit = read_json(refit_path)
        check("final_refit_passed", refit.get("status") == "pass",
              refit.get("failures"))
        check("final_refit_scope_is_every_selected_result",
              refit.get("scope") == "every_selected_strategy_result"
              and refit.get("refit_count_rule") == "one_per_selected_model")
        expected_models = sum(
            len(str(value).split("+")) for value in selection["method_id"]
        ) if selection is not None else None
        check("one_refit_per_selected_model",
              refit.get("model_count") == expected_models
              and refit.get("completed_task_count", 0)
              == expected_models,
              {"expected": expected_models, "observed": refit.get("model_count")})
        check("final_refit_no_failures", refit.get("failed_task_count") == 0,
              refit.get("failures"))
        check("final_refit_did_not_read_test", refit.get("reads_test") is False)
        models = refit.get("models") or []
        check("every_frozen_model_stopped_at_development_end",
              all(row.get("history_ends_at_development_end") is True
                  for row in models), len(models))
        check("every_frozen_model_used_its_own_selected_iteration",
              selection is not None and all(
                  row["selected_iteration"] == int(
                      selection.loc[
                          selection["strategy_result_id"]
                          == row["strategy_result_id"], "selected_iteration",
                      ].iloc[0]
                  )
                  for row in models
              ), len(models))
        missing_fields = [
            row["candidate_id"] for row in models
            if [
                name for name in contract.final_refit.frozen_fields
                if name not in (row.get("frozen") or {})
            ]
        ]
        check("every_freeze_receipt_is_complete", not missing_fields,
              missing_fields[:5])
        joint_pinned = []
        for row in (selection[selection["is_joint"]].to_dict("records")
                    if selection is not None else []):
            legs = [
                item for item in models
                if item["strategy_result_id"] == row["strategy_result_id"]
            ]
            if len(legs) != 2 or len({item["tree_id"] for item in legs}) != 1 \
                    or len({item["selected_iteration"] for item in legs}) != 1:
                joint_pinned.append(row["strategy_result_id"])
        check("joint_pairs_share_tree_and_round", not joint_pinned,
              joint_pinned[:5])
    else:
        check("final_refit_present", False, str(refit_path))

    # ---- Test -----------------------------------------------------------
    test_result_path = args.test_output / "test_result.json"
    if test_result_path.is_file():
        test_result = read_json(test_result_path)
        check("test_scored_every_strategy_result",
              test_result.get("strategy_result_count") == len(strategy_results)
              and test_result.get("completed_task_count", 0)
              == len(strategy_results),
              {"expected": len(strategy_results),
               "observed": test_result.get("strategy_result_count")})
        check("test_did_not_retrain",
              test_result.get("retraining_in_test") is False
              and test_result.get("test_refit_count") == 0
              and contract.test.retraining_forbidden is True)
        check("test_informs_no_selection",
              test_result.get("test_informs_any_selection") is False
              and test_result.get("is_final_model_selection_set") is False)
        check("test_is_not_claimed_as_a_clean_holdout",
              test_result.get("is_untouched_confirmatory_holdout") is False
              and bool(str(test_result.get("holdout_caveat") or "").strip()))
        check("test_covered_every_test_date",
              test_result.get("test_date_count")
              == contract.dates.test_trading_days,
              {"expected": contract.dates.test_trading_days,
               "observed": test_result.get("test_date_count")})
        check("test_no_failures", test_result.get("failed_task_count") == 0,
              test_result.get("failures"))
        check("test_model_history_ends_before_test",
              refit is not None
              and test_result.get("model_history_end")
              == refit.get("development_end"))
        if selection is not None:
            store = TaskStore(args.test_output / "tasks")
            wanted = frozen_test_task_identities(
                contract, manifest, selection.to_dict("records"),
                input_hash=identities["input_hash"],
                backend_identity=identities["backend_identity"],
            )
            unusable = [
                item.candidate_id for item in wanted if not store.reusable(item)
            ]
            check("every_test_receipt_is_reusable", not unusable, unusable[:5])
    else:
        check("test_result_present", False, str(test_result_path))

    report_path = args.test_output / "review" / "test_report.json"
    if report_path.is_file():
        report = read_json(report_path)
        check("test_report_ranks_nothing",
              report.get("retraining_in_test") is False
              and report.get("test_refit_count") == 0)
        check("test_report_covers_every_result",
              report.get("strategy_result_count") == len(strategy_results),
              report.get("strategy_result_count"))
        check("test_report_records_that_diagnostics_did_not_select",
              report.get("diagnostics_did_not_select") is True)
    else:
        check("test_report_present", False, str(report_path))

    passed = all(row["passed"] for row in checks)
    payload = {
        "schema_version": "open5m_330_final_validation_v3",
        "status": "pass" if passed else "fail",
        **identities,
        "protocol": (
            "all candidates through Development; inside each of the 133 method "
            "configurations the best tree and round are chosen on the "
            "concatenated Development OOF Sharpe; every selected result is "
            "refit once and frozen; Test predicts only"
        ),
        "expected_strategy_result_count": len(strategy_results),
        "expected_model_count": sum(
            row["model_count"] for row in strategy_results
        ),
        "expected_development_tasks": manifest["counts"]["development_task_count"],
        "expected_test_tasks": len(strategy_results),
        "checks": checks,
        "failed_checks": [row["check"] for row in checks if not row["passed"]],
        "unapproved_defaults": [
            {"key": row.key, "value": row.value, "status": row.status,
             "source": row.source}
            for row in contract.unapproved_defaults
        ],
    }
    write_json(args.output / "final_validation.json", payload)
    print(json.dumps({
        "status": payload["status"],
        "strategy_results": payload["expected_strategy_result_count"],
        "models": payload["expected_model_count"],
        "failed_checks": payload["failed_checks"],
        "output": str(args.output / "final_validation.json"),
    }, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
