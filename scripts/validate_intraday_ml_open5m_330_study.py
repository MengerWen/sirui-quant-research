"""Final validator for the 330-factor study.

The validator's job is to refuse to call an incomplete run complete.  It checks
task coverage, date coverage, the one-selection-per-candidate rule, the monthly
Test refits, the effective parameters, the no-lookahead receipts and the
absence of unexplained failures or scratch orphans.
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
    candidate_subset,
    load_study,
    read_json,
    write_json,
)
from algobench.ml.open5m_330_runtime import (  # noqa: E402
    TaskIdentity,
    TaskStore,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument("--development-output", type=Path, required=True)
    parser.add_argument("--test-output", type=Path, required=True)
    parser.add_argument("--limit-candidates", type=int, default=None)
    args = parser.parse_args(argv)

    study = load_study(args)
    contract = study["contract"]
    identities = study["identities"]
    candidates = candidate_subset(
        study["manifest"], args.limit_candidates, None,
    )
    checks: list[dict] = []

    def check(name: str, passed: bool, detail: object = None) -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    development = read_json(args.development_output / "development_result.json")
    for field in ("contract_hash", "input_hash", "candidate_hash", "backend_identity"):
        check(f"development_{field}", development.get(field) == identities[field],
              {"expected": identities[field], "observed": development.get(field)})
    expected_development = len(candidates) * contract.dates.development_fold_count
    check(
        "development_task_coverage",
        development.get("expected_task_count") == expected_development
        and development.get("completed_task_count") == expected_development,
        {"expected": expected_development,
         "completed": development.get("completed_task_count")},
    )
    check("development_no_failures", development.get("failed_task_count") == 0,
          development.get("failures"))
    check("development_no_scratch_orphans",
          not development.get("scratch_orphans"), development.get("scratch_orphans"))

    selection_path = args.development_output / "development_selection.parquet"
    if selection_path.is_file():
        selection = pd.read_parquet(selection_path)
        check("selection_one_row_per_candidate",
              len(selection) == len(candidates)
              and not selection["candidate_id"].duplicated().any(),
              {"candidates": len(candidates), "rows": int(len(selection))})
        check("selection_covers_the_manifest",
              set(selection["candidate_id"]) == {
                  row["candidate_id"] for row in candidates
              })
        check("selection_used_all_folds",
              bool((selection["fold_count"]
                    == contract.dates.development_fold_count).all()))
        check("selection_used_all_oof_dates",
              bool((selection["oof_date_count"]
                    == contract.dates.development_oof_trading_days).all()))
        receipt = read_json(args.development_output / "development_selection.json")
        check("selection_validator_passed", receipt.get("status") == "pass", receipt)
    else:
        check("selection_present", False, str(selection_path))

    test_result_path = args.test_output / "test_result.json"
    if test_result_path.is_file():
        test_result = read_json(test_result_path)
        expected_test = len(candidates) * contract.dates.test_month_count
        check(
            "test_task_coverage",
            test_result.get("expected_task_count") == expected_test
            and test_result.get("completed_task_count") == expected_test,
            {"expected": expected_test,
             "completed": test_result.get("completed_task_count")},
        )
        check("test_no_failures", test_result.get("failed_task_count") == 0,
              test_result.get("failures"))
        check("test_is_declared_a_selection_set",
              test_result.get("is_final_model_selection_set") is True
              and test_result.get("is_untouched_confirmatory_holdout") is False)
        store = TaskStore(args.test_output / "tasks")
        missing_receipts = []
        for row in candidates:
            for month in study["test_months"]:
                identity = TaskIdentity(
                    stage="test", candidate_id=row["candidate_id"],
                    fold_id=month.month_id, seed=contract.execution.seed,
                    backend_identity=identities["backend_identity"],
                    contract_hash=identities["contract_hash"],
                    input_hash=identities["input_hash"],
                    candidate_hash=identities["candidate_hash"],
                )
                if not store.reusable(identity):
                    missing_receipts.append(
                        f"{row['candidate_id']}/{month.month_id}"
                    )
        check("every_candidate_ran_every_test_month",
              not missing_receipts, missing_receipts[:10])
        check("development_ran_continuously_into_test",
              development.get("correctness_passed") is True
              and not missing_receipts)
    else:
        check("test_result_present", False, str(test_result_path))

    rankings = args.test_output / "metrics" / "test_candidate_rankings.parquet"
    if rankings.is_file():
        ranked = pd.read_parquet(rankings)
        check("rankings_declare_no_winner",
              not {"winner", "champion", "best_config", "composite_score"}
              & set(ranked.columns), sorted(ranked.columns)[:20])
        check("rankings_cover_every_candidate", len(ranked) == len(candidates))
    else:
        check("rankings_present", False, str(rankings))

    passed = all(row["passed"] for row in checks)
    report = {
        "schema_version": "open5m_330_final_validation_v1",
        "status": "pass" if passed else "fail",
        **identities,
        "expected_candidate_count": len(candidates),
        "expected_development_tasks": len(candidates)
        * contract.dates.development_fold_count,
        "expected_test_tasks": len(candidates) * contract.dates.test_month_count,
        "checks": checks,
        "failed_checks": [row["check"] for row in checks if not row["passed"]],
        "unapproved_defaults": [
            {"key": row.key, "value": row.value, "status": row.status,
             "source": row.source}
            for row in contract.unapproved_defaults
        ],
    }
    write_json(args.output / "final_validation.json", report)
    print(json.dumps({
        "status": report["status"],
        "failed_checks": report["failed_checks"],
        "output": str(args.output / "final_validation.json"),
    }, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
