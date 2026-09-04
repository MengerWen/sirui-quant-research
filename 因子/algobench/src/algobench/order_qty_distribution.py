"""订单股数分布的稀疏计数与只读 Doris 聚合。"""

from __future__ import annotations

from typing import Mapping, Sequence

import numpy as np
import pandas as pd


EXACT_COLUMNS = (
    "scope_type",
    "scope_value",
    "qty",
    "order_count",
    "order_mass",
    "cumulative_mass",
    "qty_rank",
)


def period_for_date(day: str) -> str:
    if "2024-01-01" <= str(day) <= "2024-12-31":
        return "2024"
    if "2025-01-01" <= str(day) <= "2025-12-31":
        return "2025"
    if "2026-01-01" <= str(day) <= "2026-06-30":
        return "2026H1"
    raise ValueError(f"date is outside the frozen study periods: {day!r}")


def _validated_daily_counts(daily: pd.DataFrame) -> pd.DataFrame:
    required = {"date", "qty", "side", "ord_type", "board", "order_count"}
    missing = sorted(required - set(daily.columns))
    if missing:
        raise ValueError(f"daily counts are missing columns: {missing}")
    result = daily.loc[:, list(required)].copy()
    qty = pd.to_numeric(result["qty"], errors="coerce")
    count = pd.to_numeric(result["order_count"], errors="coerce")
    if (
        qty.isna().any()
        or count.isna().any()
        or not np.equal(qty, np.floor(qty)).all()
        or not np.equal(count, np.floor(count)).all()
        or qty.le(0).any()
        or count.le(0).any()
        or qty.gt(np.iinfo(np.int64).max).any()
        or count.gt(np.iinfo(np.int64).max).any()
    ):
        raise ValueError("qty and order_count must be positive int64 values")
    result["qty"] = qty.astype("int64")
    result["order_count"] = count.astype("int64")
    result["date"] = result["date"].astype(str)
    result["period"] = result["date"].map(period_for_date)
    for column in ("side", "ord_type", "board"):
        result[column] = result[column].fillna("UNKNOWN").astype(str)
    return result


def _ranked_scope(frame: pd.DataFrame, scope_type: str, scope_value: str) -> pd.DataFrame:
    grouped = (
        frame.groupby("qty", sort=True, as_index=False)["order_count"]
        .sum()
        .sort_values(["order_count", "qty"], ascending=[False, True], kind="mergesort")
        .reset_index(drop=True)
    )
    total = int(grouped["order_count"].sum())
    if total <= 0:
        raise ValueError("scope order count must be positive")
    grouped.insert(0, "scope_value", scope_value)
    grouped.insert(0, "scope_type", scope_type)
    grouped["order_count"] = grouped["order_count"].astype("int64")
    grouped["order_mass"] = grouped["order_count"].astype(float) / total
    grouped["cumulative_mass"] = grouped["order_mass"].cumsum()
    grouped["qty_rank"] = np.arange(1, len(grouped) + 1, dtype=np.int64)
    return grouped.loc[:, EXACT_COLUMNS]


def reduce_exact_counts(daily: pd.DataFrame) -> pd.DataFrame:
    source = _validated_daily_counts(daily)
    pieces = [_ranked_scope(source, "all", "all")]
    for scope_type in ("period", "side", "board", "ord_type"):
        for scope_value, group in source.groupby(scope_type, sort=True, dropna=False):
            pieces.append(_ranked_scope(group, scope_type, str(scope_value)))
    return pd.concat(pieces, ignore_index=True)


def weighted_qty_quantiles(
    counts: pd.DataFrame, probabilities: Sequence[float]
) -> dict[str, int]:
    if not {"qty", "order_count"}.issubset(counts.columns):
        raise ValueError("counts must contain qty and order_count")
    qty = pd.to_numeric(counts["qty"], errors="coerce")
    weight = pd.to_numeric(counts["order_count"], errors="coerce")
    if (
        counts.empty
        or qty.isna().any()
        or weight.isna().any()
        or not np.equal(qty, np.floor(qty)).all()
        or not np.equal(weight, np.floor(weight)).all()
        or qty.le(0).any()
        or weight.le(0).any()
        or qty.gt(np.iinfo(np.int64).max).any()
        or weight.gt(np.iinfo(np.int64).max).any()
    ):
        raise ValueError("quantile counts must be positive int64 values")
    values = pd.DataFrame(
        {"qty": qty.astype("int64"), "order_count": weight.astype("int64")}
    )
    values = values.groupby("qty", sort=True, as_index=False)["order_count"].sum()
    total = int(values["order_count"].sum())
    cumulative = values["order_count"].cumsum().to_numpy(dtype=np.int64)
    result: dict[str, int] = {}
    for probability in probabilities:
        value = float(probability)
        if not np.isfinite(value) or not 0 < value <= 1:
            raise ValueError(f"quantile probability must be in (0, 1]: {probability!r}")
        threshold = max(1, int(np.ceil(value * total)))
        position = int(np.searchsorted(cumulative, threshold, side="left"))
        percent = f"{value * 100:.9f}".rstrip("0").rstrip(".").replace(".", "_")
        result[f"p{percent}"] = int(values.iloc[position]["qty"])
    return result


def build_log_binned_distribution(
    counts: pd.DataFrame, edges: np.ndarray
) -> pd.DataFrame:
    boundaries = np.asarray(edges)
    if (
        boundaries.ndim != 1
        or len(boundaries) < 2
        or not np.issubdtype(boundaries.dtype, np.integer)
        or np.any(boundaries <= 0)
        or np.any(boundaries[1:] <= boundaries[:-1])
    ):
        raise ValueError("log-bin edges must be increasing positive integers")
    boundaries = boundaries.astype(np.int64, copy=False)
    exact = counts.copy() if "scope_type" in counts.columns else reduce_exact_counts(counts)
    required = {"scope_type", "scope_value", "qty", "order_count"}
    if not required.issubset(exact.columns):
        raise ValueError("exact counts have an invalid schema")
    exact = exact.loc[exact["scope_type"].isin(["all", "period"]), list(required)]
    if exact.empty:
        raise ValueError("log-bin distribution requires all or period counts")
    qty = pd.to_numeric(exact["qty"], errors="coerce")
    order_count = pd.to_numeric(exact["order_count"], errors="coerce")
    if (
        qty.isna().any()
        or order_count.isna().any()
        or not np.equal(qty, np.floor(qty)).all()
        or not np.equal(order_count, np.floor(order_count)).all()
        or qty.le(0).any()
        or order_count.le(0).any()
        or int(qty.min()) < int(boundaries[0])
        or int(qty.max()) >= int(boundaries[-1])
    ):
        raise ValueError("log-bin edges do not cover positive integer counts")
    exact["qty"] = qty.astype("int64")
    exact["order_count"] = order_count.astype("int64")

    pieces: list[pd.DataFrame] = []
    for (scope_type, scope_value), group in exact.groupby(
        ["scope_type", "scope_value"], sort=True, dropna=False
    ):
        positions = np.searchsorted(
            boundaries, group["qty"].to_numpy(dtype=np.int64), side="right"
        ) - 1
        max_position = int(positions.max())
        histogram = np.bincount(
            positions,
            weights=group["order_count"].to_numpy(dtype=np.int64),
            minlength=max_position + 1,
        )
        if not np.equal(histogram, np.floor(histogram)).all():
            raise OverflowError("log-bin count aggregation lost integer precision")
        binned = pd.DataFrame(
            {
                "scope_type": str(scope_type),
                "scope_value": str(scope_value),
                "bin_index": np.arange(max_position + 1, dtype=np.int64),
                "bin_left": boundaries[: max_position + 1],
                "bin_right": boundaries[1 : max_position + 2],
                "order_count": histogram.astype(np.int64),
            }
        )
        total = int(binned["order_count"].sum())
        binned["order_mass"] = binned["order_count"].astype(float) / total
        binned["ccdf"] = binned["order_mass"][::-1].cumsum()[::-1]
        pieces.append(binned)
    return pd.concat(pieces, ignore_index=True)


def build_remainder100_distribution(counts: pd.DataFrame) -> pd.DataFrame:
    if "scope_type" in counts.columns:
        selected = counts.loc[
            counts["scope_type"].eq("side"),
            ["scope_value", "qty", "order_count"],
        ].rename(columns={"scope_value": "side"})
        if selected.empty:
            raise ValueError("exact counts contain no side scopes")
    else:
        selected = _validated_daily_counts(counts)[["side", "qty", "order_count"]]
    pieces: list[pd.DataFrame] = []
    for side, group in selected.groupby("side", sort=True, dropna=False):
        qty = pd.to_numeric(group["qty"], errors="coerce")
        order_count = pd.to_numeric(group["order_count"], errors="coerce")
        if (
            qty.isna().any()
            or order_count.isna().any()
            or not np.equal(qty, np.floor(qty)).all()
            or not np.equal(order_count, np.floor(order_count)).all()
            or qty.le(0).any()
            or order_count.le(0).any()
        ):
            raise ValueError("remainder counts must be positive integers")
        histogram = np.bincount(
            np.remainder(qty.astype("int64").to_numpy(), 100),
            weights=order_count.astype("int64").to_numpy(),
            minlength=100,
        )
        if not np.equal(histogram, np.floor(histogram)).all():
            raise OverflowError("remainder count aggregation lost integer precision")
        total = int(histogram.sum())
        piece = pd.DataFrame(
            {
                "side": str(side),
                "remainder100": np.arange(100, dtype=np.int64),
                "order_count": histogram.astype(np.int64),
                "order_mass": histogram.astype(float) / total,
            }
        )
        pieces.append(piece)
    return pd.concat(pieces, ignore_index=True)


def build_qty_summary(counts: pd.DataFrame) -> pd.DataFrame:
    exact = counts.copy() if "scope_type" in counts.columns else reduce_exact_counts(counts)
    required = {"scope_type", "scope_value", "qty", "order_count"}
    if not required.issubset(exact.columns):
        raise ValueError("exact counts have an invalid schema")
    exact = exact.loc[
        exact["scope_type"].isin(["all", "period", "side"]),
        ["scope_type", "scope_value", "qty", "order_count"],
    ]
    rows: list[dict[str, object]] = []
    probabilities = (0.5, 0.75, 0.9, 0.95, 0.99, 0.999)
    for (scope_type, scope_value), group in exact.groupby(
        ["scope_type", "scope_value"], sort=True, dropna=False
    ):
        total = int(group["order_count"].sum())
        if total <= 0:
            raise ValueError("summary scope order count must be positive")
        quantiles = weighted_qty_quantiles(group, probabilities)
        row: dict[str, object] = {
            "scope_type": str(scope_type),
            "scope_value": str(scope_value),
            "valid_order_count": total,
            "invalid_order_count": 0,
            "unique_qty_count": int(group["qty"].nunique()),
            "min_qty": int(group["qty"].min()),
            "max_qty": int(group["qty"].max()),
        }
        row.update({f"{key}_qty": value for key, value in quantiles.items()})
        qty_values = group["qty"].to_numpy(dtype=np.int64)
        weights = group["order_count"].to_numpy(dtype=np.int64)
        for divisor in (100, 200, 500, 1_000):
            row[f"divisible_{divisor}_mass"] = float(
                weights[np.remainder(qty_values, divisor) == 0].sum() / total
            )
            row[f"exact_{divisor}_mass"] = float(
                weights[qty_values == divisor].sum() / total
            )
        ranked = group.sort_values(
            ["order_count", "qty"], ascending=[False, True], kind="mergesort"
        )
        for top_n in (10, 50, 100):
            row[f"top_{top_n}_mass"] = float(
                ranked.head(top_n)["order_count"].sum() / total
            )
        rows.append(row)
    result = pd.DataFrame(rows)
    integer_columns = [
        "valid_order_count",
        "invalid_order_count",
        "unique_qty_count",
        "min_qty",
        "max_qty",
        "p50_qty",
        "p75_qty",
        "p90_qty",
        "p95_qty",
        "p99_qty",
        "p99_9_qty",
    ]
    result[integer_columns] = result[integer_columns].astype("int64")
    return result


def validate_distribution_bundle(bundle: Mapping[str, pd.DataFrame]) -> None:
    required = {"exact", "log_bins", "remainder100", "summary"}
    missing = sorted(required - set(bundle))
    if missing:
        raise ValueError(f"distribution bundle is missing tables: {missing}")
    exact = bundle["exact"]
    log_bins = bundle["log_bins"]
    remainder = bundle["remainder100"]
    summary = bundle["summary"]
    if tuple(exact.columns) != EXACT_COLUMNS:
        raise ValueError("exact distribution schema mismatch")
    numeric_tables = (
        (exact, ("qty", "order_count", "order_mass", "cumulative_mass", "qty_rank")),
        (log_bins, ("bin_left", "bin_right", "order_count", "order_mass", "ccdf")),
        (remainder, ("remainder100", "order_count", "order_mass")),
    )
    for frame, columns in numeric_tables:
        if frame.empty or any(column not in frame.columns for column in columns):
            raise ValueError("distribution bundle table is empty or malformed")
        values = frame.loc[:, columns].apply(pd.to_numeric, errors="coerce")
        if not np.isfinite(values.to_numpy(dtype=float)).all():
            raise ValueError("distribution bundle contains NaN or infinite values")

    all_exact = exact.loc[
        exact["scope_type"].eq("all") & exact["scope_value"].eq("all")
    ]
    if all_exact.empty:
        raise ValueError("exact distribution has no all scope")
    overall_total = int(all_exact["order_count"].sum())
    for (scope_type, scope_value), group in exact.groupby(
        ["scope_type", "scope_value"], sort=True, dropna=False
    ):
        total = int(group["order_count"].sum())
        expected_mass = group["order_count"].to_numpy(dtype=float) / total
        if (
            total <= 0
            or not np.allclose(group["order_mass"], expected_mass, rtol=0, atol=1e-12)
            or not np.allclose(
                group["cumulative_mass"], np.cumsum(expected_mass), rtol=0, atol=1e-12
            )
            or group["qty_rank"].tolist() != list(range(1, len(group) + 1))
        ):
            raise ValueError(
                f"exact distribution mass or rank failed: {scope_type}/{scope_value}"
            )
    for scope_type in ("period", "side", "board", "ord_type"):
        scoped_total = int(
            exact.loc[exact["scope_type"].eq(scope_type), "order_count"].sum()
        )
        if scoped_total != overall_total:
            raise ValueError(f"exact {scope_type} count conservation failed")

    for (scope_type, scope_value), group in log_bins.groupby(
        ["scope_type", "scope_value"], sort=True, dropna=False
    ):
        masses = group["order_mass"].to_numpy(dtype=float)
        ccdf = group["ccdf"].to_numpy(dtype=float)
        if (
            int(group["order_count"].sum()) <= 0
            or not np.isclose(masses.sum(), 1.0, rtol=0, atol=1e-12)
            or np.any(np.diff(ccdf) > 1e-12)
            or not np.isclose(ccdf[-1], masses[-1], rtol=0, atol=1e-12)
        ):
            raise ValueError(f"log-bin mass failed: {scope_type}/{scope_value}")
    log_total = int(
        log_bins.loc[
            log_bins["scope_type"].eq("all") & log_bins["scope_value"].eq("all"),
            "order_count",
        ].sum()
    )
    if log_total != overall_total:
        raise ValueError("log-bin count conservation failed")

    for side, group in remainder.groupby("side", sort=True, dropna=False):
        if (
            int(group["order_count"].sum()) <= 0
            or not np.isclose(group["order_mass"].sum(), 1.0, rtol=0, atol=1e-12)
            or set(group["remainder100"].astype(int)) != set(range(100))
        ):
            raise ValueError(f"remainder mass failed: {side}")
    if int(remainder["order_count"].sum()) != overall_total:
        raise ValueError("remainder count conservation failed")

    summary_all = summary.loc[
        summary["scope_type"].eq("all") & summary["scope_value"].eq("all")
    ]
    if len(summary_all) != 1 or int(summary_all.iloc[0]["valid_order_count"]) != overall_total:
        raise ValueError("summary count conservation failed")


__all__ = [
    "EXACT_COLUMNS",
    "build_log_binned_distribution",
    "build_qty_summary",
    "build_remainder100_distribution",
    "period_for_date",
    "reduce_exact_counts",
    "validate_distribution_bundle",
    "weighted_qty_quantiles",
]
