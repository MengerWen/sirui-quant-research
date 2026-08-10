#!/usr/bin/env python3
"""Add order-weighted coverage summaries to a completed all-order run."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Sequence

import numpy as np
import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_ROOT = REPO_ROOT / "因子" / "algobench"
if str(ALGOBENCH_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ALGOBENCH_ROOT / "src"))

from algobench.all_order_count_comparison import coverage_weighted_moments  # noqa: E402
from algobench.interday_count_comparison import DEFAULT_PERIODS  # noqa: E402


def augment(run_root: str | Path) -> Path:
    root = Path(run_root).expanduser().resolve()
    if not (root / "COMPLETE").is_file():
        raise ValueError(f"run is not complete: {root}")
    dictionary = pd.read_csv(root / "audits" / "derived_factor_dictionary.csv")
    coverage_meta = dictionary.loc[
        dictionary["factor_variant"].eq("coverage_count")
    ].copy()
    if len(coverage_meta) != 55:
        raise ValueError(f"expected 55 coverage records, got {len(coverage_meta)}")
    factor_meta = coverage_meta.loc[
        :,
        [
            "base_record_id",
            "base_short_alias",
            "aggregation",
            "source_formal_column",
        ],
    ].rename(
        columns={
            "base_record_id": "record_id",
            "base_short_alias": "short_alias",
            "source_formal_column": "formal_column",
        }
    )
    coverage_columns = coverage_meta["formal_column"].astype(str).tolist()
    columns = ["date", "window_total_count", *coverage_columns]
    accumulators: list[pd.DataFrame] = []
    shards = sorted((root / "derived_panel").glob("month=*.parquet"))
    if len(shards) != 19:
        raise ValueError(f"expected 19 monthly derived shards, got {len(shards)}")
    for shard in shards:
        frame = pd.read_parquet(shard, columns=columns)
        frame["date"] = pd.to_datetime(frame["date"], errors="raise")
        for period in DEFAULT_PERIODS:
            selected = frame.loc[frame["date"].between(period.start, period.end)]
            if selected.empty:
                continue
            moments = coverage_weighted_moments(selected, factor_meta)
            moments["period"] = period.period_id
            moments["period_start"] = period.start
            moments["period_end"] = period.end
            accumulators.append(moments)
    additive = pd.concat(accumulators, ignore_index=True)
    group = [
        "period",
        "period_start",
        "period_end",
        "base_record_id",
        "base_short_alias",
        "coverage_column",
    ]
    sums = [
        "coverage_stockday_sum",
        "coverage_stockday_n",
        "determinable_order_sum",
        "window_order_sum",
    ]
    weighted = additive.groupby(group, sort=False, as_index=False)[sums].sum()
    weighted["coverage_mean_stockday_equal"] = np.where(
        weighted["coverage_stockday_n"].gt(0),
        weighted["coverage_stockday_sum"] / weighted["coverage_stockday_n"],
        np.nan,
    )
    weighted["coverage_mean_order_weighted"] = np.where(
        weighted["window_order_sum"].gt(0),
        weighted["determinable_order_sum"] / weighted["window_order_sum"],
        np.nan,
    )

    existing = pd.read_csv(root / "coverage" / "coverage_summary.csv")
    merged = existing.merge(
        weighted.loc[
            :,
            [
                "period",
                "base_record_id",
                "coverage_mean_stockday_equal",
                "coverage_mean_order_weighted",
                "determinable_order_sum",
                "window_order_sum",
            ],
        ],
        on=["period", "base_record_id"],
        how="left",
        validate="one_to_one",
    )
    if not np.allclose(
        merged["coverage_mean"],
        merged["coverage_mean_stockday_equal"],
        equal_nan=True,
        atol=1e-12,
    ):
        raise ValueError("stock-day coverage mean fails to reproduce the completed run")
    _atomic_write_csv(
        merged,
        root / "coverage" / "coverage_summary_both_weightings.csv",
    )

    comparison = pd.read_csv(
        root / "results" / "comparison_by_denominator_valid_54.csv"
    )
    comparison = comparison.merge(
        merged.loc[
            :, ["period", "base_record_id", "coverage_mean_order_weighted"]
        ],
        on=["period", "base_record_id"],
        how="left",
        validate="many_to_one",
    )
    _atomic_write_csv(
        comparison,
        root
        / "results"
        / "comparison_by_denominator_valid_54_with_coverage_weights.csv",
    )

    pivot = merged.loc[
        merged["base_short_alias"].ne("c04_oneshot_c"),
        [
            "period",
            "base_record_id",
            "base_short_alias",
            "coverage_mean_stockday_equal",
            "coverage_mean_order_weighted",
        ],
    ].pivot(
        index=["base_record_id", "base_short_alias"],
        columns="period",
        values=["coverage_mean_stockday_equal", "coverage_mean_order_weighted"],
    )
    pivot.columns = [f"{value}__{period}" for value, period in pivot.columns]
    gaps = pivot.reset_index()
    for weighting in (
        "coverage_mean_stockday_equal",
        "coverage_mean_order_weighted",
    ):
        gaps[f"{weighting}__q2_minus_full"] = (
            gaps[f"{weighting}__2026q2"]
            - gaps[f"{weighting}__2025_to_20260731"]
        )
    _atomic_write_csv(
        gaps,
        root / "coverage" / "coverage_q2_gaps_both_weightings_valid_54.csv",
    )

    daily = pd.read_parquet(root / "results" / "daily_ic_all_variants.parquet")
    identifiers = daily["record_id"].astype(str).str.rsplit("::", n=1, expand=True)
    daily["base_record_id"] = identifiers[0]
    daily["factor_variant"] = identifiers[1]
    daily = daily.loc[
        daily["base_record_id"].isin(gaps["base_record_id"])
        & daily["factor_variant"].isin(["c_cond", "c_all"])
    ].copy()
    dates = pd.to_datetime(daily["date"], errors="raise")
    q2 = dates.between("2026-04-01", "2026-06-30")
    samples = {
        "q2": q2,
        "full_nonq2": ~q2,
        "2026_nonq2": dates.between("2026-01-05", "2026-07-31") & ~q2,
    }
    sample_parts: list[pd.DataFrame] = []
    for sample, mask in samples.items():
        grouped = daily.loc[mask].groupby(
            ["label", "base_record_id", "factor_variant"],
            sort=False,
        )
        summary = grouped.agg(
            IC=("pearson_ic", "mean"),
            Rank_IC=("rank_ic", "mean"),
            std_rank_ic=("rank_ic", lambda values: values.std(ddof=1)),
            n_days=("rank_ic", "count"),
        ).reset_index()
        summary["ICIR"] = np.where(
            summary["std_rank_ic"].gt(0),
            summary["Rank_IC"] / summary["std_rank_ic"],
            np.nan,
        )
        summary["sample"] = sample
        sample_parts.append(summary)
    sample_summary = pd.concat(sample_parts, ignore_index=True)
    values = ["IC", "Rank_IC", "ICIR", "n_days"]
    direct = sample_summary.pivot(
        index=["label", "base_record_id"],
        columns=["sample", "factor_variant"],
        values=values,
    )
    direct.columns = [
        f"{metric}__{sample}__{variant}"
        for metric, sample, variant in direct.columns
    ]
    direct = direct.reset_index().merge(
        gaps,
        on="base_record_id",
        how="left",
        validate="many_to_one",
    )
    for outside in ("full_nonq2", "2026_nonq2"):
        for metric in ("IC", "Rank_IC", "ICIR"):
            cond = (
                direct[f"{metric}__q2__c_cond"]
                - direct[f"{metric}__{outside}__c_cond"]
            )
            all_order = (
                direct[f"{metric}__q2__c_all"]
                - direct[f"{metric}__{outside}__c_all"]
            )
            direct[f"q2_minus_{outside}__{metric}__c_cond"] = cond
            direct[f"q2_minus_{outside}__{metric}__c_all"] = all_order
            direct[f"q2_minus_{outside}__{metric}__denominator_attribution"] = (
                all_order - cond
            )
    _atomic_write_csv(
        direct,
        root
        / "results"
        / "q2_vs_nonq2_denominator_attribution_valid_54.csv",
    )
    _atomic_write_json(
        {
            "status": "complete",
            "schema_version": "open3m-order-weighted-coverage-augmentation-v1",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_run": str(root),
            "source_monthly_shards": len(shards),
            "factor_count_total": 55,
            "factor_count_research": 54,
            "raw_l2_read": False,
            "formulae": {
                "coverage_mean_stockday_equal": "mean_stockday(determinable/window)",
                "coverage_mean_order_weighted": "sum(determinable)/sum(window)",
            },
            "validation": {
                "stockday_mean_reproduces_completed_run": True,
                "absolute_tolerance": 1e-12,
            },
            "files": {
                "coverage_both_weightings": str(
                    root / "coverage" / "coverage_summary_both_weightings.csv"
                ),
                "coverage_q2_gaps": str(
                    root
                    / "coverage"
                    / "coverage_q2_gaps_both_weightings_valid_54.csv"
                ),
                "comparison_with_coverage_weights": str(
                    root
                    / "results"
                    / "comparison_by_denominator_valid_54_with_coverage_weights.csv"
                ),
                "q2_vs_nonq2_attribution": str(
                    root
                    / "results"
                    / "q2_vs_nonq2_denominator_attribution_valid_54.csv"
                ),
            },
        },
        root / "audits" / "order_weighted_coverage_augmentation.json",
    )
    return root


def _atomic_write_csv(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    frame.to_csv(temporary, index=False, encoding="utf-8-sig")
    temporary.replace(path)


def _atomic_write_json(payload: dict[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    augment(args.run_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
