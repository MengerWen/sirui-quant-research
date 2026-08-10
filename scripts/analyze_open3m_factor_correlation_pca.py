#!/usr/bin/env python3
"""Diagnose cross-sectional redundancy in the 54 valid open-3m ``c_all`` factors.

The primary correlation statistic is the cross-date median of daily
cross-sectional Spearman correlations.  PCA uses equal-date covariance after
within-date z-scoring, so a date with more listed stocks does not receive more
weight.  A within-date rank-z PCA is emitted as a tail-robust sensitivity.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sys
from typing import Iterable, Mapping, Sequence

for _variable in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
):
    os.environ.setdefault(_variable, "1")

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from scipy.cluster.hierarchy import fcluster, leaves_list, linkage
from scipy.linalg import subspace_angles
from scipy.spatial.distance import squareform


SCHEMA_VERSION = "open3m-c-all-correlation-pca-v1"
EXPECTED_FACTORS = 54
PERIODS: Mapping[str, tuple[str, str]] = {
    "full_2025_to_20260731": ("2025-01-02", "2026-07-31"),
    "2025": ("2025-01-02", "2025-12-31"),
    "2026q1": ("2026-01-01", "2026-03-31"),
    "2026q2": ("2026-04-01", "2026-06-30"),
    "2026jul": ("2026-07-01", "2026-07-31"),
}
PAIR_THRESHOLDS = (0.98, 0.95, 0.90, 0.80, 0.70, 0.50)
TOP_LOADING_COMPONENTS = 10
TOP_LOADING_FACTORS = 10


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel-root", type=Path)
    parser.add_argument("--factor-dictionary", type=Path)
    parser.add_argument("--valid-factor-table", type=Path)
    parser.add_argument("--source-manifest", type=Path)
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if not args.self_test:
        missing = [
            name
            for name in (
                "panel_root",
                "factor_dictionary",
                "valid_factor_table",
                "source_manifest",
                "output_root",
            )
            if getattr(args, name) is None
        ]
        if missing:
            parser.error(f"missing required arguments: {', '.join(missing)}")
    return args


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _period_ids(day: str) -> list[str]:
    return [name for name, (start, end) in PERIODS.items() if start <= day <= end]


def _within_date_z(values: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    finite = np.isfinite(values)
    counts = finite.sum(axis=0)
    safe = np.where(finite, values, 0.0)
    means = np.divide(
        safe.sum(axis=0), counts, out=np.zeros(values.shape[1]), where=counts > 0
    )
    centered = np.where(finite, values - means, 0.0)
    variances = np.divide(
        np.square(centered).sum(axis=0),
        counts,
        out=np.zeros(values.shape[1]),
        where=counts > 0,
    )
    std = np.sqrt(np.maximum(variances, 0.0))
    valid_scale = np.isfinite(std) & (std > 1e-15)
    z = np.zeros_like(values, dtype=np.float64)
    np.divide(centered, std, out=z, where=finite & valid_scale)
    return z, counts, ~valid_scale


def _daily_statistics(values: np.ndarray) -> dict[str, np.ndarray]:
    frame = pd.DataFrame(values)
    spearman = frame.corr(method="spearman", min_periods=20).to_numpy(dtype=float)
    raw_z, counts, constant = _within_date_z(values)
    ranks = frame.rank(axis=0, method="average", na_option="keep").to_numpy(dtype=float)
    rank_z, _, rank_constant = _within_date_z(ranks)
    n_rows = values.shape[0]
    return {
        "spearman": spearman,
        "raw_cov": raw_z.T @ raw_z / n_rows,
        "rank_cov": rank_z.T @ rank_z / n_rows,
        "counts": counts,
        "constant": constant,
        "rank_constant": rank_constant,
    }


def _pca(matrix: np.ndarray) -> dict[str, np.ndarray | float | int]:
    symmetric = (matrix + matrix.T) / 2.0
    eigenvalues, eigenvectors = np.linalg.eigh(symmetric)
    order = np.argsort(eigenvalues)[::-1]
    eigenvalues = eigenvalues[order]
    eigenvectors = eigenvectors[:, order]
    tolerance = max(float(eigenvalues[0]), 1.0) * 1e-12
    eigenvalues = np.where(eigenvalues > tolerance, eigenvalues, 0.0)
    total = float(eigenvalues.sum())
    if total <= 0:
        raise ValueError("PCA covariance has no positive variance")
    ratio = eigenvalues / total
    cumulative = np.cumsum(ratio)
    positive = ratio > 0
    entropy_rank = float(np.exp(-(ratio[positive] * np.log(ratio[positive])).sum()))
    participation_ratio = float(total * total / np.square(eigenvalues).sum())
    positive_eigenvalues = eigenvalues[eigenvalues > tolerance]
    condition = (
        float(eigenvalues[0] / positive_eigenvalues[-1])
        if len(positive_eigenvalues)
        else math.inf
    )
    return {
        "eigenvalues": eigenvalues,
        "eigenvectors": eigenvectors,
        "explained_ratio": ratio,
        "cumulative": cumulative,
        "entropy_effective_rank": entropy_rank,
        "participation_ratio": participation_ratio,
        "positive_rank": int(len(positive_eigenvalues)),
        "condition_number_positive": condition,
        "kaiser_components": int(np.count_nonzero(eigenvalues > eigenvalues.mean())),
    }


def _components_for(cumulative: np.ndarray, threshold: float) -> int:
    return int(np.searchsorted(cumulative, threshold, side="left") + 1)


class _UnionFind:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, item: int) -> int:
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, left: int, right: int) -> None:
        left_root = self.find(left)
        right_root = self.find(right)
        if left_root != right_root:
            self.parent[right_root] = left_root


def _correlation_components(
    correlation: np.ndarray, factor_ids: Sequence[str], threshold: float
) -> list[dict[str, object]]:
    absolute = np.abs(correlation)
    union = _UnionFind(len(factor_ids))
    for left in range(len(factor_ids)):
        for right in range(left + 1, len(factor_ids)):
            if np.isfinite(absolute[left, right]) and absolute[left, right] >= threshold:
                union.union(left, right)
    groups: dict[int, list[int]] = defaultdict(list)
    for index in range(len(factor_ids)):
        groups[union.find(index)].append(index)
    ordered = sorted(groups.values(), key=lambda group: (-len(group), group[0]))
    rows: list[dict[str, object]] = []
    for cluster_number, members in enumerate(ordered, start=1):
        within = absolute[np.ix_(members, members)]
        if len(members) == 1:
            representative = members[0]
        else:
            representative = members[int(np.nanargmax((within.sum(axis=1) - 1) / (len(members) - 1)))]
        for member in members:
            rows.append(
                {
                    "threshold": threshold,
                    "cluster_id": cluster_number,
                    "cluster_size": len(members),
                    "factor_id": factor_ids[member],
                    "representative_factor_id": factor_ids[representative],
                    "is_representative": member == representative,
                }
            )
    return rows


def _complete_linkage_clusters(
    correlation: np.ndarray, factor_ids: Sequence[str], threshold: float
) -> list[dict[str, object]]:
    """Return tight clusters whose complete-link distance is at most 1-threshold."""

    absolute = np.abs(np.nan_to_num(correlation, nan=0.0))
    distance = np.clip(1.0 - absolute, 0.0, 1.0)
    np.fill_diagonal(distance, 0.0)
    tree = linkage(squareform(distance, checks=False), method="complete")
    raw_labels = fcluster(tree, t=(1.0 - threshold) + 1e-12, criterion="distance")
    groups: dict[int, list[int]] = defaultdict(list)
    for index, label in enumerate(raw_labels):
        groups[int(label)].append(index)
    ordered = sorted(groups.values(), key=lambda group: (-len(group), group[0]))
    rows: list[dict[str, object]] = []
    for cluster_number, members in enumerate(ordered, start=1):
        within = absolute[np.ix_(members, members)]
        if len(members) == 1:
            representative = members[0]
            minimum_pair = math.nan
        else:
            representative = members[
                int(np.nanargmax((within.sum(axis=1) - 1) / (len(members) - 1)))
            ]
            minimum_pair = float(within[np.triu_indices(len(members), k=1)].min())
        for member in members:
            rows.append(
                {
                    "threshold": threshold,
                    "cluster_id": cluster_number,
                    "cluster_size": len(members),
                    "minimum_within_cluster_abs_spearman": minimum_pair,
                    "factor_id": factor_ids[member],
                    "representative_factor_id": factor_ids[representative],
                    "is_representative": member == representative,
                }
            )
    return rows


def _write_csv(frame: pd.DataFrame, path: Path) -> None:
    frame.to_csv(path, index=False, encoding="utf-8")


def _jsonable(value: object) -> object:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, np.ndarray):
        return [_jsonable(item) for item in value.tolist()]
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (np.floating, float)):
        return None if not np.isfinite(value) else float(value)
    if isinstance(value, (np.integer, int)):
        return int(value)
    return value


def _plot_outputs(
    output: Path,
    correlation: np.ndarray,
    aliases: Sequence[str],
    pca: Mapping[str, object],
) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figures = output / "figures"
    figures.mkdir(exist_ok=True)
    distance = np.clip(1.0 - np.abs(np.nan_to_num(correlation, nan=0.0)), 0.0, 1.0)
    np.fill_diagonal(distance, 0.0)
    ordering = leaves_list(linkage(squareform(distance, checks=False), method="average"))
    ordered = correlation[np.ix_(ordering, ordering)]

    fig, axis = plt.subplots(figsize=(13, 11))
    image = axis.imshow(ordered, cmap="RdBu_r", vmin=-1, vmax=1, interpolation="nearest")
    labels = [aliases[index] for index in ordering]
    axis.set_xticks(range(len(labels)))
    axis.set_xticklabels(labels, rotation=90, fontsize=5)
    axis.set_yticks(range(len(labels)))
    axis.set_yticklabels(labels, fontsize=5)
    axis.set_title("Median daily cross-sectional Spearman correlation (54 c_all factors)")
    fig.colorbar(image, ax=axis, fraction=0.046, pad=0.04)
    fig.tight_layout()
    fig.savefig(figures / "spearman_correlation_heatmap.png", dpi=180)
    plt.close(fig)

    ratio = np.asarray(pca["explained_ratio"], dtype=float)
    cumulative = np.asarray(pca["cumulative"], dtype=float)
    components = np.arange(1, len(ratio) + 1)
    fig, left = plt.subplots(figsize=(10, 6))
    left.bar(components, ratio * 100, color="#4C78A8", alpha=0.85)
    left.set_xlabel("Principal component")
    left.set_ylabel("Explained variance per component (%)", color="#4C78A8")
    right = left.twinx()
    right.plot(components, cumulative * 100, color="#E45756", linewidth=2)
    right.axhline(80, color="#777777", linestyle="--", linewidth=1)
    right.axhline(90, color="#777777", linestyle=":", linewidth=1)
    right.set_ylabel("Cumulative explained variance (%)", color="#E45756")
    left.set_title("Equal-date PCA scree curve (within-date z-scored c_all factors)")
    fig.tight_layout()
    fig.savefig(figures / "pca_scree_curve.png", dpi=180)
    plt.close(fig)


def _self_test() -> None:
    rng = np.random.default_rng(20260806)
    daily_spearman = []
    covariance = np.zeros((4, 4), dtype=float)
    for _ in range(8):
        base = rng.normal(size=300)
        independent = rng.normal(size=300)
        values = np.column_stack(
            [base, base + rng.normal(scale=0.01, size=300), independent, -base]
        )
        stats = _daily_statistics(values)
        daily_spearman.append(stats["spearman"])
        covariance += stats["raw_cov"]
    median = np.nanmedian(np.stack(daily_spearman), axis=0)
    assert abs(median[0, 1]) > 0.99
    assert abs(median[0, 3]) > 0.99
    result = _pca(covariance / 8)
    assert _components_for(np.asarray(result["cumulative"]), 0.90) <= 2
    clusters = _correlation_components(median, ["a", "b", "c", "d"], 0.95)
    largest = max(int(row["cluster_size"]) for row in clusters)
    assert largest == 3
    tight = _complete_linkage_clusters(median, ["a", "b", "c", "d"], 0.95)
    tight_largest = max(int(row["cluster_size"]) for row in tight)
    assert tight_largest == 3
    print("self-test passed")


def run_analysis(
    *,
    panel_root: Path,
    factor_dictionary: Path,
    valid_factor_table: Path,
    source_manifest: Path,
    output_root: Path,
) -> None:
    started = datetime.now(timezone.utc)
    panel_root = panel_root.expanduser().resolve()
    factor_dictionary = factor_dictionary.expanduser().resolve()
    valid_factor_table = valid_factor_table.expanduser().resolve()
    source_manifest = source_manifest.expanduser().resolve()
    output_root = output_root.expanduser().resolve()
    if output_root.exists() and any(output_root.iterdir()):
        raise FileExistsError(f"output root must be fresh: {output_root}")
    output_root.mkdir(parents=True, exist_ok=True)

    dictionary = pd.read_csv(factor_dictionary)
    valid = pd.read_csv(valid_factor_table)
    valid_ids = set(valid["base_record_id"].astype(str).unique())
    factors = dictionary.loc[
        dictionary["factor_variant"].eq("c_all")
        & dictionary["base_record_id"].astype(str).isin(valid_ids)
    ].copy()
    factors = factors.drop_duplicates("base_record_id", keep="first").reset_index(drop=True)
    if len(factors) != EXPECTED_FACTORS:
        raise ValueError(f"expected {EXPECTED_FACTORS} valid c_all factors, got {len(factors)}")
    if factors["formal_column"].duplicated().any():
        raise ValueError("factor columns are not unique")
    factor_ids = factors["base_record_id"].astype(str).tolist()
    aliases = factors["base_short_alias"].astype(str).tolist()
    columns = factors["formal_column"].astype(str).tolist()
    alias_by_id = dict(zip(factor_ids, aliases))

    shards = sorted(panel_root.glob("month=*.parquet"))
    if not shards:
        raise FileNotFoundError(f"no monthly parquet shards under {panel_root}")
    for shard in shards:
        schema = set(pq.read_schema(shard).names)
        missing = sorted(set(["date", "code", *columns]).difference(schema))
        if missing:
            raise ValueError(f"{shard.name} missing columns: {missing[:5]}")

    spearman_by_period: dict[str, list[np.ndarray]] = {name: [] for name in PERIODS}
    raw_cov_sum = {name: np.zeros((EXPECTED_FACTORS, EXPECTED_FACTORS)) for name in PERIODS}
    rank_cov_sum = {name: np.zeros((EXPECTED_FACTORS, EXPECTED_FACTORS)) for name in PERIODS}
    period_days = defaultdict(int)
    quality_rows: list[dict[str, object]] = []
    seen_dates: set[str] = set()
    total_rows = 0

    for shard_number, shard in enumerate(shards, start=1):
        panel = pd.read_parquet(shard, columns=["date", "code", *columns])
        panel["date"] = panel["date"].astype(str)
        panel["code"] = panel["code"].astype(str)
        if panel.duplicated(["date", "code"]).any():
            raise ValueError(f"duplicate stock-day keys in {shard.name}")
        total_rows += len(panel)
        for day, daily in panel.groupby("date", sort=True):
            if day in seen_dates:
                raise ValueError(f"date appears in multiple shards: {day}")
            seen_dates.add(day)
            values = daily[columns].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
            stats = _daily_statistics(values)
            period_ids = _period_ids(day)
            if "full_2025_to_20260731" not in period_ids:
                raise ValueError(f"date outside declared full period: {day}")
            for period_id in period_ids:
                spearman_by_period[period_id].append(stats["spearman"])
                raw_cov_sum[period_id] += stats["raw_cov"]
                rank_cov_sum[period_id] += stats["rank_cov"]
                period_days[period_id] += 1
            counts = np.asarray(stats["counts"])
            quality_rows.append(
                {
                    "date": day,
                    "rows": len(daily),
                    "min_factor_coverage": float(counts.min() / len(daily)),
                    "median_factor_coverage": float(np.median(counts / len(daily))),
                    "constant_factors": int(np.count_nonzero(stats["constant"])),
                    "rank_constant_factors": int(np.count_nonzero(stats["rank_constant"])),
                }
            )
        print(f"processed {shard_number}/{len(shards)} {shard.name}", flush=True)

    expected_period_days = {
        "full_2025_to_20260731": 364,
        "2025": 233,
        "2026q1": 49,
        "2026q2": 60,
        "2026jul": 22,
    }
    if dict(period_days) != expected_period_days:
        raise ValueError(f"period day mismatch: actual={dict(period_days)} expected={expected_period_days}")

    period_correlations: dict[str, np.ndarray] = {}
    pca_results: dict[tuple[str, str], dict[str, object]] = {}
    period_summary_rows: list[dict[str, object]] = []
    for period_id in PERIODS:
        stack = np.stack(spearman_by_period[period_id])
        correlation = np.nanmedian(stack, axis=0)
        correlation = (correlation + correlation.T) / 2.0
        np.fill_diagonal(correlation, 1.0)
        period_correlations[period_id] = correlation
        _write_csv(
            pd.DataFrame(correlation, index=aliases, columns=aliases)
            .rename_axis("factor")
            .reset_index(),
            output_root / f"spearman_median_daily__{period_id}.csv",
        )
        for representation, covariance in (
            ("raw_z", raw_cov_sum[period_id] / period_days[period_id]),
            ("rank_z", rank_cov_sum[period_id] / period_days[period_id]),
        ):
            result = _pca(covariance)
            pca_results[(period_id, representation)] = result
            cumulative = np.asarray(result["cumulative"])
            period_summary_rows.append(
                {
                    "period": period_id,
                    "representation": representation,
                    "days": period_days[period_id],
                    "pc1_explained": float(np.asarray(result["explained_ratio"])[0]),
                    "pc2_cumulative": float(cumulative[1]),
                    "pc5_cumulative": float(cumulative[4]),
                    "pc10_cumulative": float(cumulative[9]),
                    "components_50": _components_for(cumulative, 0.50),
                    "components_80": _components_for(cumulative, 0.80),
                    "components_90": _components_for(cumulative, 0.90),
                    "components_95": _components_for(cumulative, 0.95),
                    "participation_ratio": result["participation_ratio"],
                    "entropy_effective_rank": result["entropy_effective_rank"],
                    "kaiser_components": result["kaiser_components"],
                    "positive_rank": result["positive_rank"],
                    "condition_number_positive": result["condition_number_positive"],
                }
            )

    full_spearman_stack = np.stack(spearman_by_period["full_2025_to_20260731"])
    upper = np.triu_indices(EXPECTED_FACTORS, k=1)
    daily_pairs = full_spearman_stack[:, upper[0], upper[1]]
    pair_rows: list[dict[str, object]] = []
    for pair_index, (left, right) in enumerate(zip(*upper)):
        values = daily_pairs[:, pair_index]
        finite = values[np.isfinite(values)]
        median = float(np.median(finite)) if len(finite) else math.nan
        pair_rows.append(
            {
                "left_factor_id": factor_ids[left],
                "left_alias": aliases[left],
                "right_factor_id": factor_ids[right],
                "right_alias": aliases[right],
                "median_spearman": median,
                "abs_median_spearman": abs(median),
                "mean_spearman": float(np.mean(finite)) if len(finite) else math.nan,
                "q10_spearman": float(np.quantile(finite, 0.10)) if len(finite) else math.nan,
                "q90_spearman": float(np.quantile(finite, 0.90)) if len(finite) else math.nan,
                "n_days": len(finite),
                "same_sign_share": (
                    float(np.mean(np.sign(finite) == np.sign(median)))
                    if len(finite) and median != 0
                    else math.nan
                ),
            }
        )
    pairs = pd.DataFrame(pair_rows).sort_values(
        ["abs_median_spearman", "left_alias", "right_alias"],
        ascending=[False, True, True],
        kind="mergesort",
    )
    _write_csv(pairs, output_root / "pairwise_spearman_summary.csv")

    full_correlation = period_correlations["full_2025_to_20260731"]
    redundancy_rows: list[dict[str, object]] = []
    for index, factor_id in enumerate(factor_ids):
        absolute = np.abs(full_correlation[index]).copy()
        absolute[index] = -np.inf
        closest = int(np.nanargmax(absolute))
        finite_other = absolute[np.isfinite(absolute) & (absolute >= 0)]
        redundancy_rows.append(
            {
                "factor_id": factor_id,
                "alias": aliases[index],
                "closest_factor_id": factor_ids[closest],
                "closest_alias": aliases[closest],
                "closest_spearman": float(full_correlation[index, closest]),
                "closest_abs_spearman": float(absolute[closest]),
                "mean_abs_spearman_other": float(np.mean(finite_other)),
                "pairs_abs_ge_090": int(np.count_nonzero(finite_other >= 0.90)),
                "pairs_abs_ge_080": int(np.count_nonzero(finite_other >= 0.80)),
                "pairs_abs_ge_070": int(np.count_nonzero(finite_other >= 0.70)),
            }
        )
    redundancy = pd.DataFrame(redundancy_rows).sort_values(
        ["closest_abs_spearman", "alias"], ascending=[False, True]
    )
    _write_csv(redundancy, output_root / "redundancy_by_factor.csv")

    all_clusters: list[dict[str, object]] = []
    all_tight_clusters: list[dict[str, object]] = []
    threshold_rows: list[dict[str, object]] = []
    for threshold in PAIR_THRESHOLDS:
        cluster_rows = _correlation_components(full_correlation, factor_ids, threshold)
        for row in cluster_rows:
            row["alias"] = alias_by_id[str(row["factor_id"])]
            row["representative_alias"] = alias_by_id[str(row["representative_factor_id"])]
        all_clusters.extend(cluster_rows)
        tight_cluster_rows = _complete_linkage_clusters(
            full_correlation, factor_ids, threshold
        )
        for row in tight_cluster_rows:
            row["alias"] = alias_by_id[str(row["factor_id"])]
            row["representative_alias"] = alias_by_id[
                str(row["representative_factor_id"])
            ]
        all_tight_clusters.extend(tight_cluster_rows)
        qualifying = pairs[pairs["abs_median_spearman"].ge(threshold)]
        touched = set(qualifying["left_factor_id"]).union(qualifying["right_factor_id"])
        threshold_rows.append(
            {
                "abs_spearman_threshold": threshold,
                "qualifying_pairs": len(qualifying),
                "share_of_all_pairs": len(qualifying) / len(pairs),
                "factors_in_any_pair": len(touched),
                "connected_components_including_singletons": len(
                    {int(row["cluster_id"]) for row in cluster_rows}
                ),
                "non_singleton_components": len(
                    {
                        int(row["cluster_id"])
                        for row in cluster_rows
                        if int(row["cluster_size"]) > 1
                    }
                ),
                "largest_component": max(int(row["cluster_size"]) for row in cluster_rows),
                "tight_complete_linkage_clusters_including_singletons": len(
                    {int(row["cluster_id"]) for row in tight_cluster_rows}
                ),
                "tight_non_singleton_clusters": len(
                    {
                        int(row["cluster_id"])
                        for row in tight_cluster_rows
                        if int(row["cluster_size"]) > 1
                    }
                ),
                "tight_largest_cluster": max(
                    int(row["cluster_size"]) for row in tight_cluster_rows
                ),
            }
        )
    clusters = pd.DataFrame(all_clusters)
    _write_csv(clusters, output_root / "redundancy_connected_components.csv")
    tight_clusters = pd.DataFrame(all_tight_clusters)
    _write_csv(
        tight_clusters, output_root / "redundancy_complete_linkage_clusters.csv"
    )
    threshold_summary = pd.DataFrame(threshold_rows)
    _write_csv(threshold_summary, output_root / "correlation_threshold_summary.csv")

    pca_summary = pd.DataFrame(period_summary_rows)
    _write_csv(pca_summary, output_root / "pca_period_summary.csv")
    eigen_rows: list[dict[str, object]] = []
    loading_rows: list[dict[str, object]] = []
    top_loading_rows: list[dict[str, object]] = []
    for (period_id, representation), result in pca_results.items():
        eigenvalues = np.asarray(result["eigenvalues"])
        ratios = np.asarray(result["explained_ratio"])
        cumulative = np.asarray(result["cumulative"])
        eigenvectors = np.asarray(result["eigenvectors"])
        for component in range(EXPECTED_FACTORS):
            eigen_rows.append(
                {
                    "period": period_id,
                    "representation": representation,
                    "component": component + 1,
                    "eigenvalue": float(eigenvalues[component]),
                    "explained_variance_ratio": float(ratios[component]),
                    "cumulative_explained_variance": float(cumulative[component]),
                }
            )
            for factor_index, factor_id in enumerate(factor_ids):
                loading = float(eigenvectors[factor_index, component])
                loading_rows.append(
                    {
                        "period": period_id,
                        "representation": representation,
                        "component": component + 1,
                        "factor_id": factor_id,
                        "alias": aliases[factor_index],
                        "eigenvector_loading": loading,
                        "component_contribution": loading * loading,
                        "correlation_loading": loading * math.sqrt(max(eigenvalues[component], 0.0)),
                    }
                )
            if component < TOP_LOADING_COMPONENTS:
                order = np.argsort(np.abs(eigenvectors[:, component]))[::-1][
                    :TOP_LOADING_FACTORS
                ]
                for rank, factor_index in enumerate(order, start=1):
                    top_loading_rows.append(
                        {
                            "period": period_id,
                            "representation": representation,
                            "component": component + 1,
                            "loading_rank": rank,
                            "factor_id": factor_ids[factor_index],
                            "alias": aliases[factor_index],
                            "eigenvector_loading": float(eigenvectors[factor_index, component]),
                            "component_contribution": float(
                                eigenvectors[factor_index, component] ** 2
                            ),
                        }
                    )
    _write_csv(pd.DataFrame(eigen_rows), output_root / "pca_eigenvalues.csv")
    _write_csv(pd.DataFrame(loading_rows), output_root / "pca_loadings.csv")
    top_loadings = pd.DataFrame(top_loading_rows)
    _write_csv(top_loadings, output_root / "pca_top_loadings.csv")

    correlation_similarity_rows: list[dict[str, object]] = []
    period_names = list(PERIODS)
    for left_index, left_period in enumerate(period_names):
        for right_period in period_names[left_index + 1 :]:
            left_values = period_correlations[left_period][upper]
            right_values = period_correlations[right_period][upper]
            mask = np.isfinite(left_values) & np.isfinite(right_values)
            correlation_similarity_rows.append(
                {
                    "left_period": left_period,
                    "right_period": right_period,
                    "pairwise_matrix_pearson_similarity": float(
                        np.corrcoef(left_values[mask], right_values[mask])[0, 1]
                    ),
                    "median_abs_pair_change": float(
                        np.median(np.abs(left_values[mask] - right_values[mask]))
                    ),
                    "max_abs_pair_change": float(
                        np.max(np.abs(left_values[mask] - right_values[mask]))
                    ),
                }
            )
    correlation_similarity = pd.DataFrame(correlation_similarity_rows)
    _write_csv(correlation_similarity, output_root / "period_correlation_similarity.csv")

    subspace_rows: list[dict[str, object]] = []
    full_vectors = np.asarray(pca_results[("full_2025_to_20260731", "raw_z")]["eigenvectors"])
    for period_id in PERIODS:
        if period_id == "full_2025_to_20260731":
            continue
        vectors = np.asarray(pca_results[(period_id, "raw_z")]["eigenvectors"])
        for components in (1, 3, 5, 10):
            angles = np.degrees(
                subspace_angles(full_vectors[:, :components], vectors[:, :components])
            )
            subspace_rows.append(
                {
                    "period": period_id,
                    "components": components,
                    "mean_principal_angle_degrees": float(np.mean(angles)),
                    "max_principal_angle_degrees": float(np.max(angles)),
                }
            )
    _write_csv(pd.DataFrame(subspace_rows), output_root / "period_pca_subspace_angles.csv")
    _write_csv(pd.DataFrame(quality_rows), output_root / "daily_data_quality.csv")
    _write_csv(factors, output_root / "factor_universe.csv")

    full_raw = pca_results[("full_2025_to_20260731", "raw_z")]
    full_rank = pca_results[("full_2025_to_20260731", "rank_z")]
    tight_cluster_records: dict[str, list[dict[str, object]]] = {}
    for threshold in (0.90, 0.80):
        selected = tight_clusters.loc[
            tight_clusters["threshold"].eq(threshold)
            & tight_clusters["cluster_size"].gt(1)
        ].copy()
        records: list[dict[str, object]] = []
        for cluster_id, group in selected.groupby("cluster_id", sort=True):
            records.append(
                {
                    "cluster_id": int(cluster_id),
                    "size": int(group["cluster_size"].iloc[0]),
                    "minimum_within_cluster_abs_spearman": float(
                        group["minimum_within_cluster_abs_spearman"].iloc[0]
                    ),
                    "representative": str(group["representative_alias"].iloc[0]),
                    "members": group["alias"].astype(str).tolist(),
                }
            )
        tight_cluster_records[f"{threshold:.2f}"] = sorted(
            records, key=lambda item: (-int(item["size"]), int(item["cluster_id"]))
        )

    summary = {
        "schema_version": SCHEMA_VERSION,
        "factor_variant": "c_all",
        "factor_count": EXPECTED_FACTORS,
        "rows": total_rows,
        "days": len(seen_dates),
        "months": len(shards),
        "methodology": {
            "correlation": "median across dates of daily cross-sectional Spearman",
            "primary_pca": "equal-date covariance of within-date raw c_all z-scores",
            "sensitivity_pca": "equal-date covariance of within-date average-rank z-scores",
            "missing": "finite observations standardized within date; missing filled with zero after centering",
        },
        "correlation": {
            "all_pairs": len(pairs),
            "median_abs_pair_correlation": float(pairs["abs_median_spearman"].median()),
            "q75_abs_pair_correlation": float(pairs["abs_median_spearman"].quantile(0.75)),
            "q90_abs_pair_correlation": float(pairs["abs_median_spearman"].quantile(0.90)),
            "max_abs_pair_correlation": float(pairs["abs_median_spearman"].max()),
            "thresholds": threshold_summary.to_dict("records"),
            "top_pairs": pairs.head(20).to_dict("records"),
            "tight_complete_linkage_clusters": tight_cluster_records,
        },
        "pca": {
            "raw_z": pca_summary.loc[
                pca_summary["period"].eq("full_2025_to_20260731")
                & pca_summary["representation"].eq("raw_z")
            ].iloc[0].to_dict(),
            "rank_z": pca_summary.loc[
                pca_summary["period"].eq("full_2025_to_20260731")
                & pca_summary["representation"].eq("rank_z")
            ].iloc[0].to_dict(),
            "raw_top_loadings_pc1_to_pc5": top_loadings.loc[
                top_loadings["period"].eq("full_2025_to_20260731")
                & top_loadings["representation"].eq("raw_z")
                & top_loadings["component"].le(5)
                & top_loadings["loading_rank"].le(8)
            ].to_dict("records"),
        },
        "period_pca": pca_summary.to_dict("records"),
        "period_correlation_similarity": correlation_similarity.to_dict("records"),
        "input": {
            "analysis_script": str(Path(__file__).resolve()),
            "analysis_script_sha256": _sha256(Path(__file__).resolve()),
            "panel_root": str(panel_root),
            "factor_dictionary": str(factor_dictionary),
            "factor_dictionary_sha256": _sha256(factor_dictionary),
            "valid_factor_table": str(valid_factor_table),
            "valid_factor_table_sha256": _sha256(valid_factor_table),
            "source_manifest": str(source_manifest),
            "source_manifest_sha256": _sha256(source_manifest),
            "shards": [
                {"name": shard.name, "bytes": shard.stat().st_size} for shard in shards
            ],
        },
        "created_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_seconds": (datetime.now(timezone.utc) - started).total_seconds(),
    }
    (output_root / "summary.json").write_text(
        json.dumps(_jsonable(summary), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    _plot_outputs(output_root, full_correlation, aliases, full_raw)
    print(json.dumps(_jsonable(summary), ensure_ascii=False, indent=2), flush=True)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.self_test:
        _self_test()
        return 0
    run_analysis(
        panel_root=args.panel_root,
        factor_dictionary=args.factor_dictionary,
        valid_factor_table=args.valid_factor_table,
        source_manifest=args.source_manifest,
        output_root=args.output_root,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
