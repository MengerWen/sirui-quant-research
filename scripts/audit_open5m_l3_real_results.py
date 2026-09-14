#!/usr/bin/env python3
"""Audit the realised L3 Open5m factor bank against formal server outputs.

The audit deliberately separates three questions that the published factor
panel alone cannot answer:

* were the order-level contexts actually observable before missing values were
  encoded as zero;
* how sparse and how collinear are the 140 realised L3 factor columns;
* which columns retain daily cross-sectional Rank-IC in the development and
  2026Q2 observation windows.

Only derived diagnostics are written. Factor blocks, compact context-quality
tables and contribution-run artifacts are read-only.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_SRC = str(REPO_ROOT / "因子" / "algobench" / "src")
if ALGOBENCH_SRC not in sys.path:
    sys.path.insert(0, ALGOBENCH_SRC)

from algobench.historical_factor_retention import (  # noqa: E402
    aggregate_context_quality,
    available_factor_dates,
    read_factor_block_day,
)

PROJECTIONS = ("total", "buy", "sell", "net", "absnet")
DEV_END = "2026-03-31"
Q2_START = "2026-04-01"
Q2_END = "2026-06-30"
TOLERANCE = 1.0e-12
DATE_RE = re.compile(r"date=(\d{4}-\d{2}-\d{2})\.(parquet|telemetry\.json)$")

PAIR_CONTEXTS = (
    ("x04_book_align", "x05_book_oppose", "signed-book positive/negative parts"),
    ("x07_stale_quote_250ms", "x08_stale_quote_1000ms", "same quote age, two saturations"),
    ("x09_ofi8_align", "x11_ofi32_align", "OFI aligned, nested event horizons"),
    ("x10_ofi8_oppose", "x12_ofi32_oppose", "OFI opposed, nested event horizons"),
    ("x19_trend8_align", "x21_trend32_align", "trend aligned, nested event horizons"),
    ("x20_trend8_oppose", "x22_trend32_oppose", "trend opposed, nested event horizons"),
    ("x25_same_book_frontloaded", "x26_opponent_book_frontloaded", "same/opponent book shape"),
    ("x27_same_best_thickness", "x28_opponent_best_thickness", "complementary best thickness"),
    ("x16_depth_consuming", "x17_multilevel_sweep", "lifecycle outcome interactions"),
    ("x16_depth_consuming", "x18_instant_fill", "lifecycle outcome interactions"),
    ("x17_multilevel_sweep", "x18_instant_fill", "lifecycle outcome interactions"),
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _git_revision() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
    ).strip()


def _dated_files(root: Path, suffix: str) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for path in root.glob(f"date=*.{suffix}"):
        match = DATE_RE.fullmatch(path.name)
        if match is not None:
            result[match.group(1)] = path
    return result


def projection_identity_errors(
    values: np.ndarray, projection_indices: Mapping[str, int]
) -> tuple[float, float, float]:
    """Return maximum realised errors for the three directional identities."""

    total = values[:, projection_indices["total"]]
    buy = values[:, projection_indices["buy"]]
    sell = values[:, projection_indices["sell"]]
    net = values[:, projection_indices["net"]]
    absnet = values[:, projection_indices["absnet"]]
    return (
        float(np.nanmax(np.abs(total - buy - sell))),
        float(np.nanmax(np.abs(net - buy + sell))),
        float(np.nanmax(np.abs(absnet - np.abs(net)))),
    )


def aggregate_context_coverage(
    telemetry_rows: Sequence[Mapping[str, Any]], context_ids: Sequence[str]
) -> dict[str, np.ndarray | int]:
    """Aggregate exact order-weighted coverage and stock-day coverage buckets."""

    count = len(context_ids)
    index = {name: position for position, name in enumerate(context_ids)}
    order_total = np.zeros(count, dtype=np.int64)
    observed_total = np.zeros(count, dtype=np.int64)
    stock_days = np.zeros(count, dtype=np.int64)
    complete = np.zeros(count, dtype=np.int64)
    below_99 = np.zeros(count, dtype=np.int64)
    below_90 = np.zeros(count, dtype=np.int64)
    zero = np.zeros(count, dtype=np.int64)
    minimum = np.ones(count, dtype=np.float64)
    unknown_side_orders = 0
    post_cutoff_inputs = 0

    for row in telemetry_rows:
        denominator = int(round(float(row["all_order_denominator"])))
        payload = row["order_contexts"]
        missing = payload["missing_by_context"]
        unknown_side_orders += int(row.get("unknown_side_order_count", 0))
        post_cutoff_inputs += int(payload.get("post_cutoff_input_count", 0))
        for name in context_ids:
            position = index[name]
            miss = int(missing[name])
            observed = denominator - miss
            coverage = observed / denominator if denominator else 0.0
            order_total[position] += denominator
            observed_total[position] += observed
            stock_days[position] += 1
            complete[position] += int(miss == 0)
            below_99[position] += int(coverage < 0.99)
            below_90[position] += int(coverage < 0.90)
            zero[position] += int(observed == 0)
            minimum[position] = min(minimum[position], coverage)
    return {
        "order_total": order_total,
        "observed_total": observed_total,
        "stock_days": stock_days,
        "complete": complete,
        "below_99": below_99,
        "below_90": below_90,
        "zero": zero,
        "minimum": minimum,
        "unknown_side_orders": unknown_side_orders,
        "post_cutoff_inputs": post_cutoff_inputs,
    }


def _quality_day(job: tuple[str, str, tuple[str, ...]]) -> dict[str, Any]:
    day, path_text, context_ids = job
    quality = pd.read_parquet(path_text)
    summary = aggregate_context_quality(quality, context_ids)
    summary["date"] = day
    return summary


def _panel_day(
    job: tuple[
        str,
        str,
        tuple[str, ...],
        tuple[tuple[str, tuple[int, ...]], ...],
        int,
        int,
        int,
    ]
) -> dict[str, Any]:
    (
        day,
        factor_block_root,
        factor_columns,
        component_positions,
        same_thickness_total,
        opponent_thickness_total,
        union_total,
    ) = job
    frame = read_factor_block_day(factor_block_root, day, factor_columns)
    frame = frame.loc[:, list(factor_columns)]
    values = frame.to_numpy(np.float64)
    finite = np.isfinite(values)
    finite_values = np.where(finite, values, 0.0)

    ranks = pd.DataFrame(np.where(finite, values, np.nan)).rank(
        method="average", na_option="keep"
    )
    correlation = ranks.corr(min_periods=30).to_numpy(np.float64)
    correlation_valid = np.isfinite(correlation)

    identity_rows = []
    for component_id, positions in component_positions:
        errors = projection_identity_errors(
            values,
            {projection: positions[i] for i, projection in enumerate(PROJECTIONS)},
        )
        identity_rows.append((component_id, *errors))

    complement_error = np.abs(
        values[:, same_thickness_total]
        + values[:, opponent_thickness_total]
        - values[:, union_total]
    )
    return {
        "date": day,
        "rows": int(len(frame)),
        "finite": finite.sum(axis=0, dtype=np.int64),
        "zero": ((values == 0.0) & finite).sum(axis=0, dtype=np.int64),
        "positive": ((values > 0.0) & finite).sum(axis=0, dtype=np.int64),
        "sum": finite_values.sum(axis=0, dtype=np.float64),
        "sumsq": np.square(finite_values).sum(axis=0, dtype=np.float64),
        "minimum": np.min(np.where(finite, values, np.inf), axis=0),
        "maximum": np.max(np.where(finite, values, -np.inf), axis=0),
        "corr_sum": np.where(correlation_valid, correlation, 0.0),
        "corr_count": correlation_valid.astype(np.int16),
        "identity_rows": identity_rows,
        "thickness_union_max_abs_error": float(np.nanmax(complement_error)),
    }


def _combine_vector_summaries(
    summaries: Sequence[Mapping[str, Any]], key: str, length: int, dtype: Any
) -> np.ndarray:
    result = np.zeros(length, dtype=dtype)
    for summary in summaries:
        result += np.asarray(summary[key], dtype=dtype)
    return result


def _component_ic_summary(
    stats: pd.DataFrame, context_lookup: Mapping[str, str]
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    raw = stats[stats["variant"].eq("raw")].copy()
    neutral = stats[stats["variant"].eq("neutral")].copy()
    for component_id, group in raw.groupby("component_id", sort=True):
        group = group.set_index("projection").reindex(PROJECTIONS)
        neutral_group = (
            neutral[neutral["component_id"].eq(component_id)]
            .set_index("projection")
            .reindex(PROJECTIONS)
        )
        best_dev = group["dev_mean_ic"].abs().idxmax()
        best_q2 = group["q2_mean_ic"].abs().idxmax()
        rows.append(
            {
                "component_id": component_id,
                "context_id": context_lookup[component_id],
                "best_dev_projection": best_dev,
                "best_dev_mean_ic": float(group.loc[best_dev, "dev_mean_ic"]),
                "best_dev_ir": float(group.loc[best_dev, "dev_ir"]),
                "best_q2_projection": best_q2,
                "best_q2_mean_ic": float(group.loc[best_q2, "q2_mean_ic"]),
                "raw_same_sign_projection_count": int(
                    (group["dev_mean_ic"] * group["q2_mean_ic"] > 0).sum()
                ),
                "raw_same_sign_projection_share": float(
                    (group["dev_mean_ic"] * group["q2_mean_ic"] > 0).mean()
                ),
                "neutral_same_sign_projection_count": int(
                    (
                        neutral_group["dev_mean_ic"]
                        * neutral_group["q2_mean_ic"]
                        > 0
                    ).sum()
                ),
                "raw_median_abs_dev_ic": float(group["dev_mean_ic"].abs().median()),
                "neutral_median_abs_dev_ic": float(
                    neutral_group["dev_mean_ic"].abs().median()
                ),
            }
        )
    return pd.DataFrame(rows)


def _effective_rank(correlation: np.ndarray) -> dict[str, float]:
    values = np.linalg.eigvalsh((correlation + correlation.T) / 2.0)
    values = np.clip(values, 0.0, None)[::-1]
    shares = values / values.sum()
    return {
        "pc1_share": float(shares[0]),
        "pc5_share": float(shares[:5].sum()),
        "pc10_share": float(shares[:10].sum()),
        "participation_effective_rank": float(1.0 / np.square(shares).sum()),
    }


def _run(args: argparse.Namespace) -> None:
    from algobench.formal_preregister_loader import load_count_proxy_registry

    factor_block_root = Path(args.factor_block_root).resolve()
    context_quality_root = Path(args.context_quality_root).resolve()
    contribution_root = Path(args.contribution_root).resolve()
    registry_path = Path(args.registry_path).resolve()
    output_root = Path(args.output_root).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    progress = output_root / "progress.txt"

    registry = load_count_proxy_registry(registry_path)
    manifest = pd.DataFrame([dict(item) for item in registry.manifest])
    l3 = manifest[
        manifest["factor_id"].isin(registry.formal_factor_ids)
        & manifest["layer"].eq("L3")
    ].copy()
    l3["record_id"] = l3["factor_id"].astype(str)
    l3["component_id"] = l3["logical_factor_id"].astype(str)
    l3["context_id"] = l3["context"].astype(str)
    l3 = l3.sort_values("record_id", kind="mergesort").reset_index(drop=True)
    if len(l3) != 140 or l3["context_id"].nunique() != 28:
        raise ValueError("registry must contain exactly 28 x 5 L3 factors")
    if tuple(registry.projections) != PROJECTIONS:
        raise ValueError("unexpected projection contract")

    context_ids = tuple(dict.fromkeys(l3["context_id"].tolist()))
    context_lookup = (
        l3[["component_id", "context_id"]]
        .drop_duplicates()
        .set_index("component_id")["context_id"]
        .to_dict()
    )
    factor_columns = tuple(l3["record_id"].tolist())
    factor_index = {name: position for position, name in enumerate(factor_columns)}
    component_positions = []
    for component_id, group in l3.groupby("component_id", sort=True):
        by_projection = group.set_index("projection")["record_id"]
        component_positions.append(
            (
                component_id,
                tuple(factor_index[by_projection[projection]] for projection in PROJECTIONS),
            )
        )

    union_record = str(
        manifest.loc[manifest.get("component_id", pd.Series(dtype=str)).eq("cons_union"), "factor_id"].iloc[0]
    )
    extra_columns = (*factor_columns, union_record)
    same_total = l3.loc[
        l3["context_id"].eq("x27_same_best_thickness")
        & l3["projection"].eq("total"),
        "record_id",
    ].iloc[0]
    opponent_total = l3.loc[
        l3["context_id"].eq("x28_opponent_best_thickness")
        & l3["projection"].eq("total"),
        "record_id",
    ].iloc[0]
    all_index = {name: position for position, name in enumerate(extra_columns)}

    factor_dates = set(available_factor_dates(factor_block_root))
    quality_files = {
        path.parent.name[5:]: path
        for path in context_quality_root.glob("date=*/context_quality.parquet")
        if path.parent.name.startswith("date=")
    }
    contribution_npz = contribution_root / "daily_ic_tensors.npz"
    factor_stats_path = contribution_root / "factor_period_stats.csv"
    contribution_result = contribution_root / "FACTOR_CONTRIBUTION_RESULT.json"
    tensor = np.load(contribution_npz)
    dates = [str(value) for value in tensor["dates"].tolist()]
    if args.max_days:
        dates = dates[: args.max_days]
    missing_panel = sorted(set(dates) - factor_dates)
    missing_quality = sorted(set(dates) - set(quality_files))
    if missing_panel or missing_quality:
        raise FileNotFoundError(
            f"missing factor_blocks={missing_panel[:3]} quality={missing_quality[:3]}"
        )

    panel_jobs = [
        (
            day,
            str(factor_block_root),
            extra_columns,
            tuple(component_positions),
            all_index[same_total],
            all_index[opponent_total],
            all_index[union_record],
        )
        for day in dates
    ]
    quality_jobs = [
        (day, str(quality_files[day]), context_ids) for day in dates
    ]
    panel_summaries = []
    telemetry_summaries = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for position, summary in enumerate(
            pool.map(_panel_day, panel_jobs, chunksize=1), start=1
        ):
            panel_summaries.append(summary)
            if position % 10 == 0 or position == len(panel_jobs):
                progress.write_text(
                    f"panel {position}/{len(panel_jobs)}\n", encoding="utf-8"
                )
        for position, summary in enumerate(
            pool.map(_quality_day, quality_jobs, chunksize=1), start=1
        ):
            telemetry_summaries.append(summary)
            if position % 10 == 0 or position == len(quality_jobs):
                progress.write_text(
                    f"quality {position}/{len(quality_jobs)}\n", encoding="utf-8"
                )

    n_columns = len(extra_columns)
    finite = _combine_vector_summaries(panel_summaries, "finite", n_columns, np.int64)
    zero = _combine_vector_summaries(panel_summaries, "zero", n_columns, np.int64)
    positive = _combine_vector_summaries(panel_summaries, "positive", n_columns, np.int64)
    sums = _combine_vector_summaries(panel_summaries, "sum", n_columns, np.float64)
    sumsq = _combine_vector_summaries(panel_summaries, "sumsq", n_columns, np.float64)
    minimum = np.min(
        np.stack([summary["minimum"] for summary in panel_summaries]), axis=0
    )
    maximum = np.max(
        np.stack([summary["maximum"] for summary in panel_summaries]), axis=0
    )
    corr_sum = np.sum(
        np.stack([summary["corr_sum"] for summary in panel_summaries]), axis=0
    )
    corr_count = np.sum(
        np.stack([summary["corr_count"] for summary in panel_summaries]), axis=0
    )
    mean_corr = np.divide(
        corr_sum,
        corr_count,
        out=np.full_like(corr_sum, np.nan),
        where=corr_count > 0,
    )
    l3_corr = mean_corr[: len(factor_columns), : len(factor_columns)]
    if not np.isfinite(l3_corr).all():
        raise ValueError("L3 daily rank correlation matrix is incomplete")

    value_rows = []
    for position, record_id in enumerate(factor_columns):
        count = int(finite[position])
        mean = float(sums[position] / count)
        variance = max(float(sumsq[position] / count - mean * mean), 0.0)
        meta = l3[l3["record_id"].eq(record_id)].iloc[0]
        value_rows.append(
            {
                "record_id": record_id,
                "component_id": meta["component_id"],
                "context_id": meta["context_id"],
                "projection": meta["projection"],
                "finite_count": count,
                "finite_share": count / sum(summary["rows"] for summary in panel_summaries),
                "zero_share": float(zero[position] / count),
                "positive_share": float(positive[position] / count),
                "mean": mean,
                "std": variance**0.5,
                "minimum": float(minimum[position]),
                "maximum": float(maximum[position]),
            }
        )
    value_stats = pd.DataFrame(value_rows)
    value_stats.to_csv(output_root / "l3_value_distribution.csv", index=False)

    identity: dict[str, dict[str, float]] = {}
    for summary in panel_summaries:
        for component_id, total_error, net_error, absnet_error in summary[
            "identity_rows"
        ]:
            row = identity.setdefault(
                component_id,
                {"total_error": 0.0, "net_error": 0.0, "absnet_error": 0.0},
            )
            row["total_error"] = max(row["total_error"], total_error)
            row["net_error"] = max(row["net_error"], net_error)
            row["absnet_error"] = max(row["absnet_error"], absnet_error)
    identity_table = pd.DataFrame(
        [
            {
                "component_id": component_id,
                "context_id": context_lookup[component_id],
                "published_projection_count": 5,
                "independent_directional_degrees": 2,
                "deterministically_redundant_projection_count": 3,
                "total_eq_buy_plus_sell_max_abs_error": row["total_error"],
                "net_eq_buy_minus_sell_max_abs_error": row["net_error"],
                "absnet_eq_abs_net_max_abs_error": row["absnet_error"],
            }
            for component_id, row in sorted(identity.items())
        ]
    )
    identity_table.to_csv(output_root / "l3_projection_identities.csv", index=False)

    telemetry_length = len(context_ids)
    telemetry_keys = (
        "order_total",
        "observed_total",
        "stock_days",
        "complete",
        "below_99",
        "below_90",
        "zero",
    )
    telemetry_agg = {
        key: _combine_vector_summaries(
            telemetry_summaries, key, telemetry_length, np.int64
        )
        for key in telemetry_keys
    }
    telemetry_minimum = np.min(
        np.stack([summary["minimum"] for summary in telemetry_summaries]), axis=0
    )
    coverage_table = pd.DataFrame(
        {
            "context_id": context_ids,
            "order_count": telemetry_agg["order_total"],
            "observed_order_count": telemetry_agg["observed_total"],
            "missing_order_count": telemetry_agg["order_total"]
            - telemetry_agg["observed_total"],
            "order_weighted_coverage": telemetry_agg["observed_total"]
            / telemetry_agg["order_total"],
            "stock_day_count": telemetry_agg["stock_days"],
            "complete_stock_day_share": telemetry_agg["complete"]
            / telemetry_agg["stock_days"],
            "stock_day_below_99pct_share": telemetry_agg["below_99"]
            / telemetry_agg["stock_days"],
            "stock_day_below_90pct_share": telemetry_agg["below_90"]
            / telemetry_agg["stock_days"],
            "zero_coverage_stock_day_share": telemetry_agg["zero"]
            / telemetry_agg["stock_days"],
            "minimum_stock_day_coverage": telemetry_minimum,
        }
    )
    coverage_table.to_csv(output_root / "l3_context_coverage.csv", index=False)

    corr_frame = pd.DataFrame(l3_corr, index=factor_columns, columns=factor_columns)
    corr_frame.to_csv(output_root / "l3_mean_daily_rank_correlation.csv")
    pair_rows = []
    context_projection_record = l3.set_index(["context_id", "projection"])[
        "record_id"
    ].to_dict()
    for left, right, rationale in PAIR_CONTEXTS:
        for projection in PROJECTIONS:
            left_record = context_projection_record[(left, projection)]
            right_record = context_projection_record[(right, projection)]
            pair_rows.append(
                {
                    "left_context": left,
                    "right_context": right,
                    "rationale": rationale,
                    "projection": projection,
                    "left_record_id": left_record,
                    "right_record_id": right_record,
                    "mean_daily_spearman": float(
                        l3_corr[factor_index[left_record], factor_index[right_record]]
                    ),
                }
            )
    pair_table = pd.DataFrame(pair_rows)
    pair_table.to_csv(output_root / "l3_named_pair_correlations.csv", index=False)

    factor_stats = pd.read_csv(factor_stats_path)
    factor_stats = factor_stats[factor_stats["record_id"].isin(factor_columns)].copy()
    factor_stats = factor_stats.merge(
        l3[["record_id", "context_id"]], on="record_id", how="left", validate="many_to_one"
    )
    factor_stats.to_csv(output_root / "l3_factor_period_stats.csv", index=False)
    component_summary = _component_ic_summary(factor_stats, context_lookup)
    component_summary.to_csv(output_root / "l3_component_ic_summary.csv", index=False)

    tensor_columns = [str(value) for value in tensor["factor_columns"].tolist()]
    tensor_index = {name: position for position, name in enumerate(tensor_columns)}
    date_array = np.asarray([str(value) for value in tensor["dates"].tolist()])
    masks = {
        "dev": date_array <= DEV_END,
        "q2": (date_array >= Q2_START) & (date_array <= Q2_END),
    }
    validation_errors = []
    for variant in ("raw", "neutral"):
        cov = tensor[f"{variant}_cov_target"].astype(np.float64)
        for period, mask in masks.items():
            expected = np.nanmean(cov[mask], axis=0)
            rows = factor_stats[factor_stats["variant"].eq(variant)]
            for row in rows.itertuples(index=False):
                validation_errors.append(
                    abs(
                        float(getattr(row, f"{period}_mean_ic"))
                        - float(expected[tensor_index[row.record_id]])
                    )
                )

    raw_stats = factor_stats[factor_stats["variant"].eq("raw")]
    neutral_stats = factor_stats[factor_stats["variant"].eq("neutral")]
    max_projection_error = float(
        identity_table[
            [
                "total_eq_buy_plus_sell_max_abs_error",
                "net_eq_buy_minus_sell_max_abs_error",
                "absnet_eq_abs_net_max_abs_error",
            ]
        ].to_numpy().max()
    )
    thickness_union_error = max(
        float(summary["thickness_union_max_abs_error"])
        for summary in panel_summaries
    )
    contracts = {
        "date_count": len(dates),
        "stock_day_rows": int(sum(summary["rows"] for summary in panel_summaries)),
        "l3_context_count": int(l3["context_id"].nunique()),
        "l3_factor_count": len(factor_columns),
        "published_projection_count_per_context": 5,
        "independent_directional_degrees_per_context": 2,
        "deterministically_redundant_l3_columns": 28 * 3,
        "max_projection_identity_abs_error": max_projection_error,
        "best_thickness_total_plus_opponent_equals_union_max_abs_error": thickness_union_error,
        "factor_period_stats_vs_tensor_max_abs_error": float(max(validation_errors)),
        "panel_min_finite_share": float(value_stats["finite_share"].min()),
        "order_context_min_weighted_coverage": float(
            coverage_table["order_weighted_coverage"].min()
        ),
        "order_context_total_missing_assignments": int(
            coverage_table["missing_order_count"].sum()
        ),
        "unknown_side_orders": int(
            sum(summary["unknown_side_orders"] for summary in telemetry_summaries)
        ),
        "post_cutoff_inputs": int(
            sum(summary["post_cutoff_inputs"] for summary in telemetry_summaries)
        ),
        "raw_dev_q2_sign_flip_share": float(
            (raw_stats["dev_mean_ic"] * raw_stats["q2_mean_ic"] < 0).mean()
        ),
        "neutral_dev_q2_sign_flip_share": float(
            (
                neutral_stats["dev_mean_ic"] * neutral_stats["q2_mean_ic"]
                < 0
            ).mean()
        ),
        "raw_l3_value_structure": _effective_rank(l3_corr),
    }
    if max_projection_error > TOLERANCE:
        raise AssertionError(f"directional identity error {max_projection_error}")
    if thickness_union_error > TOLERANCE:
        raise AssertionError(f"best-thickness complement error {thickness_union_error}")
    if contracts["factor_period_stats_vs_tensor_max_abs_error"] > 1.0e-7:
        raise AssertionError("factor stats do not reproduce daily tensors")

    with contribution_result.open("r", encoding="utf-8") as handle:
        contribution_document = json.load(handle)
    result = {
        "status": "success",
        "business_revision": _git_revision(),
        "registry_hash": registry.registry_hash,
        "inputs": {
            "factor_block_root": str(factor_block_root),
            "context_quality_root": str(context_quality_root),
            "contribution_root": str(contribution_root),
            "registry_path": str(registry_path),
            "registry_sha256": _sha256(registry_path),
            "contribution_result_sha256": _sha256(contribution_result),
            "contribution_business_revision": contribution_document.get(
                "business_revision",
                contribution_document.get("inputs", {}).get("business_revision"),
            ),
            "dates": [dates[0], dates[-1]],
            "workers": args.workers,
        },
        "contracts": contracts,
        "highest_zero_share_records": value_stats.nlargest(15, "zero_share")[
            ["record_id", "context_id", "projection", "zero_share"]
        ].to_dict(orient="records"),
        "lowest_context_coverage": coverage_table.nsmallest(
            10, "order_weighted_coverage"
        ).to_dict(orient="records"),
        "strongest_named_pair_correlations": pair_table.assign(
            abs_corr=pair_table["mean_daily_spearman"].abs()
        )
        .nlargest(20, "abs_corr")
        .drop(columns="abs_corr")
        .to_dict(orient="records"),
        "component_ic_summary": component_summary.to_dict(orient="records"),
        "boundaries": [
            "2026Q2 is an observation window, not a clean out-of-sample test.",
            "The five published projections are deterministic transforms of buy and sell; identity checks diagnose redundancy, not causality.",
            "Context coverage comes from pre-aggregation order telemetry; panel finite coverage cannot recover missing contexts because missing inputs are encoded as zero.",
            "Rank correlation and style neutralisation are observational diagnostics, not causal A/B evidence.",
        ],
    }
    (output_root / "L3_REAL_RESULT_AUDIT.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    progress.write_text("done\n", encoding="utf-8")
    print(json.dumps(contracts, ensure_ascii=False, indent=2), flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--factor-block-root", required=True)
    parser.add_argument("--context-quality-root", required=True)
    parser.add_argument("--contribution-root", required=True)
    parser.add_argument("--registry-path", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument(
        "--workers", type=int, default=int(os.environ.get("SIRUI_COMPUTE_WORKERS", "16"))
    )
    parser.add_argument("--max-days", type=int, default=0)
    return parser


if __name__ == "__main__":
    _run(build_parser().parse_args())
