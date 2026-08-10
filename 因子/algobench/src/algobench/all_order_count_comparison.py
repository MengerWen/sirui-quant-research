"""Derive all-window-order count factors from persisted formal diagnostics.

The helpers in this module deliberately operate on an existing factor panel.  They
never read raw L2 messages and never invoke an order scorer.  The count-factor
identity is

    c_all = activity_count / window_total_count
          = c_cond * coverage_count

where ``c_all`` is an observable algorithm-trace proxy/lower bound, not a claim
about the true share of algorithmic orders.
"""

from __future__ import annotations

from typing import Sequence

import numpy as np
import pandas as pd

from .interday_count_comparison import ComparisonPeriod, DEFAULT_PERIODS


IDENTITY_ATOL = 1e-12
COUNT_DIAGNOSTICS = (
    "share_count",
    "coverage_count",
    "activity_count",
    "determinable_total_count",
    "window_total_count",
)


def diagnostic_prefix(record_id: str) -> str:
    """Return the persisted diagnostic prefix for an active count record."""

    value = str(record_id)
    if not value.endswith("_count"):
        raise ValueError(f"count record_id must end with '_count': {value}")
    return f"diag__{value.removesuffix('_count')}"


def derived_column_names(short_alias: str) -> dict[str, str]:
    """Render explicit names for conditional, all-order and coverage variants."""

    alias = str(short_alias)
    if not alias.endswith("_c"):
        raise ValueError(f"count short_alias must end with '_c': {alias}")
    return {
        "c_cond": f"{alias}_cond",
        "c_all": f"{alias}_all",
        "coverage_count": f"{alias.removesuffix('_c')}_coverage_count",
    }


def required_source_columns(factor_metadata: pd.DataFrame) -> list[str]:
    """List the minimal existing-panel columns needed for the derivation."""

    _validate_factor_metadata(factor_metadata)
    columns = ["code", "date"]
    for row in factor_metadata.itertuples(index=False):
        columns.append(str(row.formal_column))
        prefix = diagnostic_prefix(str(row.record_id))
        columns.extend(f"{prefix}__{suffix}" for suffix in COUNT_DIAGNOSTICS)
    return list(dict.fromkeys(columns))


def variant_factor_metadata(
    factor_metadata: pd.DataFrame,
    *,
    variants: Sequence[str] = ("c_cond", "c_all"),
) -> pd.DataFrame:
    """Expand base factor metadata to derived columns usable by the IC engine."""

    _validate_factor_metadata(factor_metadata)
    allowed = {"c_cond", "c_all", "coverage_count"}
    unknown = sorted(set(variants).difference(allowed))
    if unknown:
        raise ValueError(f"unknown factor variants: {unknown}")
    rows: list[dict[str, object]] = []
    denominator = {
        "c_cond": "determinable_total_count",
        "c_all": "window_total_count",
        "coverage_count": "window_total_count",
    }
    for source in factor_metadata.to_dict("records"):
        names = derived_column_names(str(source["short_alias"]))
        for variant in variants:
            item = dict(source)
            item.update(
                {
                    "base_record_id": str(source["record_id"]),
                    "base_short_alias": str(source["short_alias"]),
                    "record_id": f"{source['record_id']}::{variant}",
                    "short_alias": names[variant],
                    "formal_column": names[variant],
                    "source_formal_column": str(source["formal_column"]),
                    "factor_variant": variant,
                    "denominator_column": denominator[variant],
                    "interpretation": (
                        "observable algorithm-trace proxy/lower bound"
                        if variant == "c_all"
                        else (
                            "conditional trace concentration among determinable orders"
                            if variant == "c_cond"
                            else "share of all window orders determinable for this trace"
                        )
                    ),
                }
            )
            rows.append(item)
    result = pd.DataFrame(rows)
    if result["formal_column"].duplicated().any():
        raise ValueError("derived formal columns are not unique")
    return result.reset_index(drop=True)


def derive_all_order_count_panel(
    panel: pd.DataFrame,
    factor_metadata: pd.DataFrame,
    *,
    atol: float = IDENTITY_ATOL,
) -> tuple[pd.DataFrame, dict[str, object]]:
    """Derive ``_c_cond``, ``_c_all`` and coverage with strict identity checks."""

    if atol < 0:
        raise ValueError("atol must be non-negative")
    _validate_factor_metadata(factor_metadata)
    _require_columns(panel, set(required_source_columns(factor_metadata)), "source panel")
    if panel.duplicated(["code", "date"]).any():
        raise ValueError("source panel contains duplicate stock-day keys")

    derived_columns: dict[str, object] = {
        "code": panel["code"].to_numpy(copy=True),
        "date": panel["date"].to_numpy(copy=True),
    }
    reference_window: np.ndarray | None = None
    reference_column = ""
    maxima = {
        "source_share": 0.0,
        "conditional_ratio": 0.0,
        "coverage_ratio": 0.0,
        "all_order_identity": 0.0,
    }
    zero_determinable_positive_window = 0
    positive_window_rows = 0

    for row in factor_metadata.itertuples(index=False):
        record_id = str(row.record_id)
        prefix = diagnostic_prefix(record_id)
        names = derived_column_names(str(row.short_alias))
        source_cond = _numeric(panel[str(row.formal_column)])
        diagnostic_cond = _numeric(panel[f"{prefix}__share_count"])
        coverage = _numeric(panel[f"{prefix}__coverage_count"])
        activity = _numeric(panel[f"{prefix}__activity_count"])
        determinable = _numeric(panel[f"{prefix}__determinable_total_count"])
        window = _numeric(panel[f"{prefix}__window_total_count"])

        _require_nonnegative(activity, f"{record_id} activity_count", atol)
        _require_nonnegative(determinable, f"{record_id} determinable_total_count", atol)
        _require_nonnegative(window, f"{record_id} window_total_count", atol)
        finite_bounds = np.isfinite(activity) & np.isfinite(determinable) & np.isfinite(window)
        if np.any(activity[finite_bounds] > determinable[finite_bounds] + atol):
            raise ValueError(f"{record_id}: activity_count exceeds determinable_total_count")
        if np.any(determinable[finite_bounds] > window[finite_bounds] + atol):
            raise ValueError(f"{record_id}: determinable_total_count exceeds window_total_count")

        if reference_window is None:
            reference_window = window.copy()
            reference_column = f"{prefix}__window_total_count"
            derived_columns["window_total_count"] = window
            positive_window_rows = int(np.count_nonzero(np.isfinite(window) & (window > 0)))
        else:
            _assert_close(
                window,
                reference_window,
                f"unified window_total_count differs: {prefix} versus {reference_column}",
                atol,
            )

        maxima["source_share"] = max(
            maxima["source_share"],
            _max_abs_difference(source_cond, diagnostic_cond),
        )
        _assert_close(
            source_cond,
            diagnostic_cond,
            f"{record_id}: formal factor differs from diagnostic share_count",
            atol,
        )

        conditional_ratio = _safe_ratio(activity, determinable)
        coverage_ratio = _safe_ratio(determinable, window)
        all_order = _safe_ratio(activity, window)
        maxima["conditional_ratio"] = max(
            maxima["conditional_ratio"],
            _max_abs_difference(source_cond, conditional_ratio),
        )
        maxima["coverage_ratio"] = max(
            maxima["coverage_ratio"],
            _max_abs_difference(coverage, coverage_ratio),
        )
        _assert_close(
            source_cond,
            conditional_ratio,
            f"{record_id}: c_cond != activity_count / determinable_total_count",
            atol,
        )
        _assert_close(
            coverage,
            coverage_ratio,
            f"{record_id}: coverage_count != determinable_total_count / window_total_count",
            atol,
        )

        via_product = source_cond * coverage
        comparable = np.isfinite(via_product) & np.isfinite(all_order)
        maxima["all_order_identity"] = max(
            maxima["all_order_identity"],
            _max_abs_difference(via_product[comparable], all_order[comparable]),
        )
        _assert_close(
            via_product[comparable],
            all_order[comparable],
            f"{record_id}: c_all != c_cond * coverage_count",
            atol,
        )
        zero_determinable_positive_window += int(
            np.count_nonzero(
                np.isfinite(window)
                & (window > 0)
                & np.isfinite(determinable)
                & (determinable == 0)
            )
        )

        derived_columns[names["c_cond"]] = source_cond
        derived_columns[names["c_all"]] = all_order
        derived_columns[names["coverage_count"]] = coverage

    result = pd.DataFrame(derived_columns)
    audit: dict[str, object] = {
        "rows": int(len(result)),
        "factor_count": int(len(factor_metadata)),
        "derived_factor_columns": int(len(factor_metadata) * 2),
        "coverage_columns": int(len(factor_metadata)),
        "window_total_count_unified": True,
        "positive_window_rows": positive_window_rows,
        "zero_determinable_positive_window_factor_rows": zero_determinable_positive_window,
        "max_abs_identity_error": maxima,
    }
    return result, audit


def daily_coverage_statistics(
    derived_day: pd.DataFrame,
    factor_metadata: pd.DataFrame,
) -> pd.DataFrame:
    """Return mergeable daily coverage moments for every base factor."""

    if derived_day["date"].astype(str).nunique() != 1:
        raise ValueError("derived_day must contain exactly one date")
    day = str(derived_day["date"].iloc[0])
    rows: list[dict[str, object]] = []
    for record in factor_metadata.itertuples(index=False):
        column = derived_column_names(str(record.short_alias))["coverage_count"]
        values = pd.to_numeric(derived_day[column], errors="coerce")
        values = values[np.isfinite(values)]
        rows.append(
            {
                "date": day,
                "base_record_id": str(record.record_id),
                "base_short_alias": str(record.short_alias),
                "coverage_column": column,
                "coverage_n": int(len(values)),
                "coverage_sum": float(values.sum()) if len(values) else 0.0,
                "coverage_sum_sq": float((values * values).sum()) if len(values) else 0.0,
                "coverage_mean": float(values.mean()) if len(values) else np.nan,
                "coverage_median": float(values.median()) if len(values) else np.nan,
                "coverage_q10": float(values.quantile(0.10)) if len(values) else np.nan,
                "coverage_q90": float(values.quantile(0.90)) if len(values) else np.nan,
                "coverage_zero_share": float(values.eq(0).mean()) if len(values) else np.nan,
            }
        )
    return pd.DataFrame(rows)


def coverage_weighted_moments(
    derived_panel: pd.DataFrame,
    factor_metadata: pd.DataFrame,
) -> pd.DataFrame:
    """Return additive coverage moments under stock-day and order weighting.

    ``coverage_order_weighted`` can be reconstructed as
    ``sum(coverage * window_total_count) / sum(window_total_count)``.  This is
    exactly ``sum(determinable_total_count) / sum(window_total_count)`` and is
    intentionally kept distinct from the equal-stock-day coverage mean.
    """

    _validate_factor_metadata(factor_metadata)
    coverage_columns = [
        derived_column_names(str(row.short_alias))["coverage_count"]
        for row in factor_metadata.itertuples(index=False)
    ]
    _require_columns(
        derived_panel,
        {"window_total_count", *coverage_columns},
        "derived coverage panel",
    )
    window = pd.to_numeric(
        derived_panel["window_total_count"], errors="coerce"
    ).to_numpy(dtype=np.float64, copy=False)
    coverage = derived_panel.loc[:, coverage_columns].apply(
        pd.to_numeric, errors="coerce"
    ).to_numpy(dtype=np.float64, copy=False)
    valid = np.isfinite(coverage) & np.isfinite(window[:, None]) & (window[:, None] > 0)
    weighted_window = np.where(valid, window[:, None], 0.0)
    rows: list[dict[str, object]] = []
    for index, record in enumerate(factor_metadata.itertuples(index=False)):
        factor_valid = valid[:, index]
        rows.append(
            {
                "base_record_id": str(record.record_id),
                "base_short_alias": str(record.short_alias),
                "coverage_column": coverage_columns[index],
                "coverage_stockday_sum": float(
                    np.sum(coverage[factor_valid, index])
                ),
                "coverage_stockday_n": int(np.count_nonzero(factor_valid)),
                "determinable_order_sum": float(
                    np.sum(coverage[factor_valid, index] * window[factor_valid])
                ),
                "window_order_sum": float(np.sum(weighted_window[:, index])),
            }
        )
    return pd.DataFrame(rows)


def summarise_coverage_statistics(
    daily: pd.DataFrame,
    periods: Sequence[ComparisonPeriod] = DEFAULT_PERIODS,
) -> pd.DataFrame:
    """Aggregate daily coverage moments over the requested research periods."""

    required = {
        "date",
        "base_record_id",
        "base_short_alias",
        "coverage_column",
        "coverage_n",
        "coverage_sum",
        "coverage_sum_sq",
        "coverage_mean",
        "coverage_median",
        "coverage_q10",
        "coverage_q90",
        "coverage_zero_share",
    }
    _require_columns(daily, required, "daily coverage table")
    rows: list[dict[str, object]] = []
    group_columns = ["base_record_id", "base_short_alias", "coverage_column"]
    for period in periods:
        selected = daily.loc[daily["date"].between(period.start, period.end)]
        for keys, group in selected.groupby(group_columns, sort=False):
            base_record_id, base_short_alias, coverage_column = keys
            n = int(group["coverage_n"].sum())
            total = float(group["coverage_sum"].sum())
            total_sq = float(group["coverage_sum_sq"].sum())
            mean = total / n if n else np.nan
            variance = (
                max((total_sq - total * total / n) / (n - 1), 0.0)
                if n > 1
                else np.nan
            )
            rows.append(
                {
                    "period": period.period_id,
                    "period_start": period.start,
                    "period_end": period.end,
                    "base_record_id": str(base_record_id),
                    "base_short_alias": str(base_short_alias),
                    "coverage_column": str(coverage_column),
                    "coverage_mean": mean,
                    "coverage_std": float(np.sqrt(variance)) if np.isfinite(variance) else np.nan,
                    "coverage_observations": n,
                    "coverage_n_days": int(group["coverage_mean"].notna().sum()),
                    "mean_daily_median": float(group["coverage_median"].mean()),
                    "mean_daily_q10": float(group["coverage_q10"].mean()),
                    "mean_daily_q90": float(group["coverage_q90"].mean()),
                    "mean_daily_zero_share": float(group["coverage_zero_share"].mean()),
                }
            )
    return pd.DataFrame(rows)


def comparison_by_denominator(
    summary: pd.DataFrame,
    coverage_summary: pd.DataFrame,
) -> pd.DataFrame:
    """Place requested IC fields for ``c_cond`` and ``c_all`` side by side."""

    required = {
        "period",
        "label",
        "base_record_id",
        "base_short_alias",
        "factor_variant",
        "IC",
        "Rank_IC",
        "ICIR",
        "n_days",
    }
    _require_columns(summary, required, "variant IC summary")
    selected = summary.loc[summary["factor_variant"].isin(["c_cond", "c_all"])].copy()
    index = ["period", "label", "base_record_id", "base_short_alias"]
    values = ["IC", "Rank_IC", "ICIR", "n_days"]
    wide = selected.pivot(index=index, columns="factor_variant", values=values)
    wide.columns = [f"{metric}_{variant}" for metric, variant in wide.columns]
    wide = wide.reset_index()
    for metric in ("IC", "Rank_IC", "ICIR"):
        wide[f"delta_{metric}_all_minus_cond"] = (
            wide[f"{metric}_c_all"] - wide[f"{metric}_c_cond"]
        )
    coverage = coverage_summary.loc[
        :, ["period", "base_record_id", "coverage_mean", "coverage_std", "coverage_observations"]
    ]
    return wide.merge(
        coverage,
        on=["period", "base_record_id"],
        how="left",
        validate="many_to_one",
    )


def q2_coverage_attribution(comparison: pd.DataFrame) -> pd.DataFrame:
    """Contrast Q2-versus-full-period premiums under the two denominators."""

    required = {
        "period",
        "label",
        "base_record_id",
        "base_short_alias",
        "IC_c_cond",
        "IC_c_all",
        "Rank_IC_c_cond",
        "Rank_IC_c_all",
        "ICIR_c_cond",
        "ICIR_c_all",
        "coverage_mean",
    }
    _require_columns(comparison, required, "denominator comparison")
    index = ["label", "base_record_id", "base_short_alias"]
    fields = [
        "IC_c_cond",
        "IC_c_all",
        "Rank_IC_c_cond",
        "Rank_IC_c_all",
        "ICIR_c_cond",
        "ICIR_c_all",
        "coverage_mean",
    ]
    pivot = comparison.pivot(index=index, columns="period", values=fields)
    pivot.columns = [f"{field}__{period}" for field, period in pivot.columns]
    result = pivot.reset_index()
    q2 = "2026q2"
    long_period = "2025_to_20260731"
    for metric in ("IC", "Rank_IC", "ICIR"):
        cond_premium = (
            result[f"{metric}_c_cond__{q2}"]
            - result[f"{metric}_c_cond__{long_period}"]
        )
        all_premium = (
            result[f"{metric}_c_all__{q2}"]
            - result[f"{metric}_c_all__{long_period}"]
        )
        result[f"q2_vs_full_premium_{metric}_c_cond"] = cond_premium
        result[f"q2_vs_full_premium_{metric}_c_all"] = all_premium
        result[f"coverage_attribution_{metric}"] = all_premium - cond_premium
    result["coverage_mean_q2_minus_full"] = (
        result[f"coverage_mean__{q2}"] - result[f"coverage_mean__{long_period}"]
    )
    return result


def _safe_ratio(numerator: np.ndarray, denominator: np.ndarray) -> np.ndarray:
    result = np.full(numerator.shape, np.nan, dtype=np.float64)
    valid = (
        np.isfinite(numerator)
        & np.isfinite(denominator)
        & (denominator > 0)
    )
    np.divide(numerator, denominator, out=result, where=valid)
    return result


def _numeric(values: pd.Series) -> np.ndarray:
    return pd.to_numeric(values, errors="coerce").to_numpy(dtype=np.float64, copy=True)


def _require_nonnegative(values: np.ndarray, name: str, atol: float) -> None:
    if np.any(np.isinf(values)):
        raise ValueError(f"{name} contains infinite values")
    invalid = np.isfinite(values) & (values < -atol)
    if np.any(invalid):
        raise ValueError(f"{name} contains negative values")


def _max_abs_difference(left: np.ndarray, right: np.ndarray) -> float:
    if len(left) == 0 or len(right) == 0:
        return 0.0
    valid = np.isfinite(left) & np.isfinite(right)
    if not np.any(valid):
        return 0.0
    return float(np.max(np.abs(left[valid] - right[valid])))


def _assert_close(
    left: np.ndarray,
    right: np.ndarray,
    message: str,
    atol: float,
) -> None:
    if left.shape != right.shape:
        raise ValueError(f"{message}; shape mismatch")
    if np.any(np.isinf(left)) or np.any(np.isinf(right)):
        raise ValueError(f"{message}; infinite value")
    if not np.array_equal(np.isnan(left), np.isnan(right)):
        raise ValueError(f"{message}; finite/NaN mismatch")
    valid = np.isfinite(left) & np.isfinite(right)
    if np.any(np.abs(left[valid] - right[valid]) > atol):
        error = float(np.max(np.abs(left[valid] - right[valid])))
        raise ValueError(f"{message}; max_abs_error={error}")


def _validate_factor_metadata(factor_metadata: pd.DataFrame) -> None:
    required = {"record_id", "short_alias", "formal_column", "aggregation"}
    _require_columns(factor_metadata, required, "factor metadata")
    if factor_metadata.empty:
        raise ValueError("factor metadata is empty")
    if not factor_metadata["aggregation"].astype(str).eq("count").all():
        raise ValueError("factor metadata contains a non-count record")
    if factor_metadata["record_id"].duplicated().any():
        raise ValueError("factor record_id values are not unique")


def _require_columns(frame: pd.DataFrame, required: set[str], label: str) -> None:
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise ValueError(f"{label} missing columns: {missing}")


__all__ = [
    "COUNT_DIAGNOSTICS",
    "comparison_by_denominator",
    "coverage_weighted_moments",
    "daily_coverage_statistics",
    "derive_all_order_count_panel",
    "derived_column_names",
    "diagnostic_prefix",
    "q2_coverage_attribution",
    "required_source_columns",
    "summarise_coverage_statistics",
    "variant_factor_metadata",
]
