#!/usr/bin/env python3
"""Reproduce the cross-period diagnostics for the 2026-08-07 Open5m report."""

from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


REPORT_DATA_RE = re.compile(
    r'<script[^>]+id=["\']report-data["\'][^>]*>(.*?)</script>', re.DOTALL
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-html", type=Path, required=True)
    parser.add_argument("--artifact-root", type=Path, required=True)
    parser.add_argument("--assert-contracts", action="store_true")
    return parser.parse_args()


def load_report(path: Path) -> dict[str, Any]:
    match = REPORT_DATA_RE.search(path.read_text(encoding="utf-8"))
    if match is None:
        raise ValueError(f"report-data JSON not found in {path}")
    return json.loads(html.unescape(match.group(1)))


def weighted_mean(values: pd.Series, weights: pd.Series) -> float:
    mask = values.notna() & weights.notna() & weights.gt(0)
    if not mask.any():
        return float("nan")
    return float(np.average(values[mask], weights=weights[mask]))


def summarize_groups(
    group_40: pd.DataFrame, formal_ids: set[str]
) -> dict[str, Any]:
    groups = group_40[
        group_40["record_id"].isin(formal_ids) & group_40["count"].gt(0)
    ].copy()
    populated = groups.groupby("record_id")["group_id"].nunique()
    low = groups.loc[groups.groupby("record_id")["group_id"].idxmin()].set_index(
        "record_id"
    )
    high = groups.loc[groups.groupby("record_id")["group_id"].idxmax()].set_index(
        "record_id"
    )
    unconditional = groups.groupby("record_id").apply(
        lambda frame: weighted_mean(frame["return_bps"], frame["return_count"]),
        include_groups=False,
    )
    aligned = pd.concat(
        {
            "low": low["return_bps"],
            "high": high["return_bps"],
            "unconditional": unconditional,
        },
        axis=1,
    ).dropna()
    aligned["low_excess"] = aligned["low"] - aligned["unconditional"]
    aligned["high_low"] = aligned["high"] - aligned["low"]

    tails = groups.groupby("record_id").apply(
        lambda frame: pd.Series(
            {
                "bottom_20pct": weighted_mean(
                    frame.loc[frame["group_id"].le(7), "return_bps"],
                    frame.loc[frame["group_id"].le(7), "return_count"],
                ),
                "top_20pct": weighted_mean(
                    frame.loc[frame["group_id"].ge(32), "return_bps"],
                    frame.loc[frame["group_id"].ge(32), "return_count"],
                ),
            }
        ),
        include_groups=False,
    ).dropna()
    tails["top_minus_bottom"] = tails["top_20pct"] - tails["bottom_20pct"]
    return {
        "factor_count": int(len(aligned)),
        "low_raw_positive_count": int(aligned["low"].gt(0).sum()),
        "low_raw_positive_share": float(aligned["low"].gt(0).mean()),
        "low_excess_positive_count": int(aligned["low_excess"].gt(0).sum()),
        "low_excess_positive_share": float(aligned["low_excess"].gt(0).mean()),
        "median_unconditional_return_bps": float(aligned["unconditional"].median()),
        "median_low_return_bps": float(aligned["low"].median()),
        "median_low_excess_bps": float(aligned["low_excess"].median()),
        "median_high_minus_low_bps": float(aligned["high_low"].median()),
        "tail_factor_count": int(len(tails)),
        "bottom_20pct_raw_positive_count": int(tails["bottom_20pct"].gt(0).sum()),
        "top_20pct_raw_positive_count": int(tails["top_20pct"].gt(0).sum()),
        "median_bottom_20pct_return_bps": float(tails["bottom_20pct"].median()),
        "median_top_20pct_return_bps": float(tails["top_20pct"].median()),
        "median_top_minus_bottom_20pct_bps": float(
            tails["top_minus_bottom"].median()
        ),
        "top_minus_bottom_20pct_negative_count": int(
            tails["top_minus_bottom"].lt(0).sum()
        ),
        "median_populated_group_count": float(populated.median()),
        "fewer_than_40_groups_count": int(populated.lt(40).sum()),
    }


def summarize_effective_dimension(
    daily_ic: pd.DataFrame, formal_ids: set[str]
) -> dict[str, Any]:
    matrix = daily_ic[daily_ic["record_id"].isin(formal_ids)].pivot(
        index="date", columns="record_id", values="rank_ic"
    )
    matrix = matrix.dropna(axis=1)
    centered = matrix.to_numpy(dtype=float)
    centered -= centered.mean(axis=0, keepdims=True)
    singular_values = np.linalg.svd(centered, full_matrices=False, compute_uv=False)
    shares = np.square(singular_values)
    shares /= shares.sum()
    return {
        "date_count": int(matrix.shape[0]),
        "complete_factor_count": int(matrix.shape[1]),
        "pc1_variance_share": float(shares[0]),
        "pc5_cumulative_share": float(shares[:5].sum()),
        "pc10_cumulative_share": float(shares[:10].sum()),
        "participation_effective_rank": float(1.0 / np.square(shares).sum()),
    }


def main() -> None:
    args = parse_args()
    report = load_report(args.report_html)
    records = pd.DataFrame(report["records"])
    formal = records.loc[~records["diagnostic"].astype(bool)].copy()
    formal_ids = set(formal["record_id"])

    daily = pd.read_parquet(args.artifact_root / "daily_ic.parquet")
    daily["date"] = pd.to_datetime(daily["date"])
    daily = daily[daily["record_id"].isin(formal_ids)].copy()
    pre = daily[daily["date"].lt("2026-04-01")]
    q2 = daily[daily["date"].between("2026-04-01", "2026-06-30")]
    period_means = pd.concat(
        {
            "pre_q2": pre.groupby("record_id")["rank_ic"].mean(),
            "q2": q2.groupby("record_id")["rank_ic"].mean(),
        },
        axis=1,
    ).dropna()
    sign_flip = period_means["pre_q2"].mul(period_means["q2"]).lt(0)

    metadata = formal.set_index("record_id")[["layer", "projection"]]
    period_with_meta = period_means.join(metadata, how="left")
    by_layer = (
        period_with_meta.groupby("layer")
        .apply(
            lambda frame: pd.Series(
                {
                    "factor_count": len(frame),
                    "sign_flip_share": frame["pre_q2"]
                    .mul(frame["q2"])
                    .lt(0)
                    .mean(),
                    "median_pre_q2_rank_ic": frame["pre_q2"].median(),
                    "median_q2_rank_ic": frame["q2"].median(),
                }
            ),
            include_groups=False,
        )
        .to_dict(orient="index")
    )
    by_projection = (
        period_with_meta.groupby("projection", dropna=False)
        .apply(
            lambda frame: pd.Series(
                {
                    "factor_count": len(frame),
                    "sign_flip_share": frame["pre_q2"]
                    .mul(frame["q2"])
                    .lt(0)
                    .mean(),
                    "median_pre_q2_rank_ic": frame["pre_q2"].median(),
                    "median_q2_rank_ic": frame["q2"].median(),
                }
            ),
            include_groups=False,
        )
        .to_dict(orient="index")
    )

    daily_cross_section = daily.groupby("date")["rank_ic"].agg(
        median_rank_ic="median", mean_rank_ic="mean"
    )
    daily_cross_section["positive_factor_share"] = daily.groupby("date")[
        "rank_ic"
    ].apply(lambda values: values.gt(0).mean())
    monthly = (
        daily_cross_section.groupby(daily_cross_section.index.to_period("M"))
        .mean()
        .reset_index(names="month")
    )
    monthly["month"] = monthly["month"].astype(str)

    group_summary = summarize_groups(
        pd.read_parquet(args.artifact_root / "group_40.parquet"), formal_ids
    )
    distributions = pd.read_csv(args.artifact_root / "factor_distribution.csv")
    distributions = distributions[distributions["record_id"].isin(formal_ids)]
    zero_share = distributions["zero_share"].dropna()

    result = {
        "source": {
            "report_html": str(args.report_html.resolve()),
            "artifact_root": str(args.artifact_root.resolve()),
            "report_schema_version": report.get("schema_version"),
            "business_revision": report.get("source", {}).get("revision"),
            "label": report.get("source", {}).get("label"),
        },
        "counts": {
            "formal_factors": int(len(formal_ids)),
            "pre_q2_dates": int(pre["date"].nunique()),
            "q2_dates": int(q2["date"].nunique()),
            "period_comparable_factors": int(len(period_means)),
        },
        "cross_period": {
            "sign_flip_count": int(sign_flip.sum()),
            "sign_flip_share": float(sign_flip.mean()),
            "pre_q2_q2_factor_correlation": float(
                period_means["pre_q2"].corr(period_means["q2"])
            ),
            "median_pre_q2_rank_ic": float(period_means["pre_q2"].median()),
            "median_q2_rank_ic": float(period_means["q2"].median()),
            "by_layer": by_layer,
            "by_projection": by_projection,
        },
        "monthly": monthly.to_dict(orient="records"),
        "group_returns": group_summary,
        "distribution": {
            "median_zero_share": float(zero_share.median()),
            "zero_share_above_50pct_count": int(zero_share.gt(0.5).sum()),
            "zero_share_above_90pct_count": int(zero_share.gt(0.9).sum()),
        },
        "effective_dimension": summarize_effective_dimension(daily, formal_ids),
    }

    if args.assert_contracts:
        assert result["counts"]["formal_factors"] == 490
        assert result["counts"]["q2_dates"] == 60
        assert result["cross_period"]["sign_flip_share"] > 0.30
        assert result["group_returns"]["low_raw_positive_share"] > 0.70
        assert result["effective_dimension"]["participation_effective_rank"] < 10

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
