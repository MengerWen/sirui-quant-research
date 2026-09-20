"""Build the Development selection and the human review package.

The Test tables carry one rank column per metric.  They are deliberately not
combined into a score: when RankIC, NDCG, the long leg, the short leg and the
spread disagree, that disagreement is the finding, and resolving it is the
reader's call rather than this script's.
"""

from __future__ import annotations

import argparse
import html
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd  # noqa: E402

from _open5m_330_common import (  # noqa: E402
    add_common_arguments,
    candidate_subset,
    load_study,
    write_json,
)
from algobench.ml.open5m_330_selection import (  # noqa: E402
    build_development_selection,
    build_test_rankings,
    review_tables,
    validate_development_selection,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument("--development-output", type=Path, required=True)
    parser.add_argument("--test-output", type=Path, default=None)
    parser.add_argument("--stage", choices=("selection", "review"), default="selection")
    parser.add_argument("--limit-candidates", type=int, default=None)
    args = parser.parse_args(argv)

    study = load_study(args)
    contract = study["contract"]
    identities = study["identities"]
    candidates = candidate_subset(
        study["manifest"], args.limit_candidates, None,
    )

    per_round = pd.read_parquet(
        args.development_output / "metrics" / "per_round_metrics.parquet"
    )
    selection = build_development_selection(
        contract, candidates, per_round,
        contract_hash=identities["contract_hash"],
        input_hash=identities["input_hash"],
        candidate_hash=identities["candidate_hash"],
    )
    receipt = validate_development_selection(
        contract, selection, candidates,
        contract_hash=identities["contract_hash"],
        input_hash=identities["input_hash"],
        candidate_hash=identities["candidate_hash"],
    )
    selection.to_parquet(
        args.development_output / "development_selection.parquet", index=False,
    )
    write_json(args.development_output / "development_selection.json", receipt)

    if args.stage == "selection" or args.test_output is None:
        import json

        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return 0

    summary = pd.read_parquet(
        args.test_output / "metrics" / "test_candidate_summary.parquet"
    )
    rankings = build_test_rankings(contract, summary)
    rankings.to_parquet(
        args.test_output / "metrics" / "test_candidate_rankings.parquet", index=False,
    )
    merged = review_tables(selection, rankings)
    review_dir = args.test_output / "review"
    review_dir.mkdir(parents=True, exist_ok=True)
    merged.to_csv(review_dir / "review_tables.csv", index=False, encoding="utf-8")
    (review_dir / "review.html").write_text(
        _render_html(contract, merged, receipt), encoding="utf-8",
    )
    import json

    print(json.dumps({
        "candidate_count": int(len(merged)),
        "development_selection": receipt,
        "review_html": str(review_dir / "review.html"),
        "review_csv": str(review_dir / "review_tables.csv"),
        "rankings": str(
            args.test_output / "metrics" / "test_candidate_rankings.parquet"
        ),
        "declares_winner": False,
    }, ensure_ascii=False, indent=2))
    return 0


def _render_html(contract, merged: pd.DataFrame, receipt: dict) -> str:
    preview = merged.head(200)
    boundary = (
        "Test is this study's final model-selection set. It is not an untouched "
        "confirmatory holdout; an unbiased generalization estimate would need "
        "future data that nobody has seen yet."
    )
    columns = [
        column for column in (
            "candidate_id", "development_target_id", "development_primary_metric",
            "development_selected_iteration", "development_primary_value",
            "development_worst_fold_value", "test_mean_daily_rankic",
            "test_mean_ndcg", "test_long_sharpe", "test_short_sharpe",
            "test_long_short_sharpe", "test_rank_rankic", "test_rank_ndcg",
            "test_rank_long", "test_rank_short", "test_rank_long_short",
        ) if column in preview.columns
    ]
    rows = "\n".join(
        "<tr>" + "".join(
            f"<td>{html.escape(str(row[column]))}</td>" for column in columns
        ) + "</tr>"
        for _, row in preview.iterrows()
    )
    header = "".join(f"<th>{html.escape(column)}</th>" for column in columns)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Open5m 330 LightGBM review</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2rem; }}
table {{ border-collapse: collapse; font-size: 0.85rem; }}
th, td {{ border: 1px solid #ccc; padding: 0.3rem 0.5rem; text-align: right; }}
th:first-child, td:first-child {{ text-align: left; }}
.boundary {{ background: #fff6e5; padding: 1rem; border-left: 4px solid #e0a000; }}
</style></head><body>
<h1>Open5m 330-factor LightGBM study</h1>
<p class="boundary">{html.escape(boundary)}</p>
<p>Candidates: {len(merged)}. Development folds: {receipt['fold_count']}.
Development OOF dates: {receipt['oof_date_count']}.</p>
<p>This page ranks each metric separately and does not name an overall winner.
Read the per-fold consistency, the per-round curves, the coverage counts and
the metric conflicts together before choosing a model.</p>
<h2>First {len(preview)} candidates</h2>
<table><thead><tr>{header}</tr></thead><tbody>
{rows}
</tbody></table>
<h2>Unapproved defaults</h2>
<ul>{''.join(
    f'<li>{html.escape(row.key)} = {html.escape(str(row.value))} ({html.escape(row.status)})</li>'
    for row in contract.unapproved_defaults
)}</ul>
</body></html>
"""


if __name__ == "__main__":
    raise SystemExit(main())
