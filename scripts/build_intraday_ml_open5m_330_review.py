"""Build the Development selection and render the review.

The selection stage closes Development: inside every method configuration, the
best tree and round are chosen on the concatenated Development OOF Sharpe of
that method's strategy lane.  All 133 configurations survive; a regression
method produces two independent results and a Long-10/Short-10 pair produces
one joint result covering both models.  The review stage runs after Test and
reports each frozen result's Test evidence beside the Development evidence
that chose it.
"""

from __future__ import annotations

import argparse
import html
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
from algobench.ml.open5m_330_selection import (  # noqa: E402
    build_development_selection,
    build_test_report,
    validate_development_selection,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument("--development-output", type=Path, required=True)
    parser.add_argument("--test-output", type=Path, default=None)
    parser.add_argument("--final-refit-output", type=Path, default=None)
    parser.add_argument("--stage", choices=("selection", "review"), default="selection")
    parser.add_argument("--limit-results", type=int, default=None)
    parser.add_argument("--strategy-result-id", action="append",
                        default=None)
    args = parser.parse_args(argv)

    study = load_study(args)
    contract = study["contract"]
    identities = study["identities"]
    manifest = study["manifest"]
    methods = manifest["method_candidates"]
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

    development = read_json(args.development_output / "development_result.json")
    if development.get("stage") != "development" or development.get("failed_task_count") != 0 or development.get("completed_task_count") != development.get("expected_task_count"):
        raise SystemExit("selection requires a complete, successful Development scope")
    pieces = []
    for result in strategy_results:
        method_id = "+".join(result["method_ids"])
        per_round = pd.read_parquet(
            args.development_output / "metrics" / "per_round_metrics.parquet",
            filters=[("method_id", "==", method_id)],
        )
        from algobench.ml.open5m_330_runtime import TaskIdentity, TaskStore, file_sha256
        from _open5m_330_common import work_unit_subset
        source_store = TaskStore(args.development_output / "tasks")
        declared = {row["unit"] for row in development["cohorts"]}
        expected = [unit for unit in work_unit_subset(manifest, None, None)
                    if unit["task_id"] in declared and [c["method_id"] for c in unit["candidates"]] == result["method_ids"]]
        if not expected or set(per_round["tree_id"]) != {unit["tree_id"] for unit in expected}:
            raise SystemExit("selection metrics do not cover every declared tree")
        for unit in expected:
            for fold in study["folds"]:
                identity = TaskIdentity("development", unit["task_id"], fold.fold_id, contract.execution.seed,
                    identities["backend_identity"], identities["contract_hash"], identities["input_hash"], identities["candidate_hash"])
                if not source_store.reusable(identity):
                    raise SystemExit("selection source task has no valid completion receipt")
                receipt = source_store.receipt(identity)
                partition = args.development_output / "metrics/per_round_metrics.parquet" / (identity.key() + ".parquet")
                if file_sha256(partition) != receipt["artifact_sha256"]["metrics_path"]:
                    raise SystemExit("published metrics differ from the completed task")
                checkpoints = [row["iteration"] for row in receipt["timing"]["checkpoint_curve"]]
                observed = per_round.loc[(per_round.tree_id == unit["tree_id"]) & (per_round.fold_id == fold.fold_id), "iteration"].tolist()
                if sorted(observed) != checkpoints:
                    raise SystemExit("selection metrics contain an incomplete checkpoint grid")
        pieces.append(build_development_selection(
            contract, [result], methods, per_round,
            contract_hash=identities["contract_hash"], input_hash=identities["input_hash"],
            candidate_hash=identities["candidate_hash"],
        ))
    selection = pd.concat(pieces, ignore_index=True)
    receipt = validate_development_selection(
        contract, selection, strategy_results, _methods_in(methods, strategy_results),
        contract_hash=identities["contract_hash"],
        input_hash=identities["input_hash"],
        candidate_hash=identities["candidate_hash"],
    )
    selection.to_parquet(
        args.development_output / "development_selection.parquet", index=False,
    )
    selection.to_parquet(
        args.development_output / "development_strategy_results.parquet", index=False,
    )
    write_json(args.development_output / "development_selection.json", receipt)

    if args.stage == "selection" or args.test_output is None:
        print(json.dumps({
            "stage": "selection",
            "development_selection": receipt,
            "strategy_result_count": int(len(selection)),
            "model_count": receipt["model_count"],
            "results_by_lane": (
                selection.groupby("result_id").size().to_dict()
            ),
        }, ensure_ascii=False, indent=2))
        return 0

    summary_path = args.test_output / "metrics" / "test_result_summary.parquet"
    test_summary = pd.read_parquet(summary_path)
    report = build_test_report(contract, selection, test_summary)
    merged = report.pop("table")

    review_dir = args.test_output / "review"
    review_dir.mkdir(parents=True, exist_ok=True)
    merged.to_parquet(review_dir / "review_tables.parquet", index=False)
    merged.to_csv(review_dir / "review_tables.csv", index=False, encoding="utf-8")
    write_json(review_dir / "test_report.json", report)
    (review_dir / "review.html").write_text(
        _render_html(contract, merged, report), encoding="utf-8",
    )
    print(json.dumps({
        "stage": "review",
        "strategy_result_count": report["strategy_result_count"],
        "model_count": report["model_count"],
        "retraining_in_test": report["retraining_in_test"],
        "review_html": str(review_dir / "review.html"),
        "test_report": str(review_dir / "test_report.json"),
    }, ensure_ascii=False, indent=2))
    return 0


def _methods_in(methods, strategy_results) -> list[dict]:
    """Only the methods the selected lanes actually cover."""

    names = {name for row in strategy_results for name in row["method_ids"]}
    return [row for row in methods if row["method_id"] in names]


def _render_html(contract, merged: pd.DataFrame, report: dict) -> str:
    columns = [
        column for column in (
            "strategy_result_id", "development_result_id", "development_method_id",
            "development_tree_id", "development_selected_iteration",
            "development_sharpe", "test_sharpe",
            "development_diagnostic_mean_daily_rankic",
            "development_margin_over_runner_up",
        ) if column in merged.columns
    ]
    ordered = merged.sort_values(
        "development_sharpe", ascending=False,
    ) if "development_sharpe" in merged.columns else merged
    preview = ordered.head(200)
    header = "".join(f"<th>{html.escape(column)}</th>" for column in columns)
    rows = "\n".join(
        "<tr>" + "".join(
            f"<td>{html.escape(str(row[column]))}</td>" for column in columns
        ) + "</tr>"
        for _, row in preview.iterrows()
    )
    lanes = (
        merged.groupby("development_result_id").size().to_dict()
        if "development_result_id" in merged.columns else {}
    )
    lane_rows = "".join(
        f"<li>{html.escape(str(key))}: {value}</li>" for key, value in lanes.items()
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Open5m 330 LightGBM review</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2rem; }}
table {{ border-collapse: collapse; font-size: 0.82rem; }}
th, td {{ border: 1px solid #ccc; padding: 0.3rem 0.5rem; text-align: right; }}
th:first-child, td:first-child {{ text-align: left; }}
.boundary {{ background: #fff6e5; padding: 1rem; border-left: 4px solid #e0a000; }}
</style></head><body>
<h1>Open5m 330-factor LightGBM study</h1>
<p class="boundary">{html.escape(contract.test.holdout_caveat)}</p>
<h2>Protocol</h2>
<p>All {contract.selection.method_configurations_preserved} method
configurations were kept. Inside each one, the tree candidate and boosting
round were chosen on <code>{html.escape(contract.selection.sharpe_formula)}</code>
over the concatenated Development OOF day series
({html.escape(contract.selection.sharpe_source)}); per-fold Sharpes were never
averaged. RankIC and NDCG appear here only as diagnostics and selected
nothing. That produced {report['strategy_result_count']} frozen results
covering {report['model_count']} models, each refit once on the full
Development range and scored across Test with
{report['test_refit_count']} refits.</p>
<h2>Results per lane</h2>
<ul>{lane_rows}</ul>
<h2>Frozen results (top {len(preview)} of {len(merged)} by Development Sharpe)</h2>
<table><thead><tr>{header}</tr></thead><tbody>
{rows}
</tbody></table>
<h2>Unapproved defaults</h2>
<ul>{''.join(
    f'<li>{html.escape(row.key)} = {html.escape(str(row.value))} '
    f'({html.escape(row.status)})</li>'
    for row in contract.unapproved_defaults
)}</ul>
</body></html>
"""


if __name__ == "__main__":
    raise SystemExit(main())
