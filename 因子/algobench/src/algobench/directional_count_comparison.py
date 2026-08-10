"""Derive directional count-factor variants from persisted side diagnostics.

For each factor the final per-order score mass is split by the original new-order
side only after all direct/pair/chain evidence has been capped at one score per
order.  With ``N`` denoting every valid deduplicated new order in [09:30, 09:33),
the published variants are::

    total           = (B + S) / N
    buy             = B / N
    sell            = S / N
    signed_trace    = (B - S) / N
    one_sidedness   = abs(B - S) / (B + S), defined only when B + S > 0

``B`` and ``S`` are soft score counts, not literal algorithm-order counts.
"""

from __future__ import annotations

from typing import Sequence

import numpy as np
import pandas as pd

from .all_order_count_comparison import diagnostic_prefix


IDENTITY_ATOL = 1e-12
IDENTITY_RTOL = 1e-12
DIRECTIONAL_VARIANTS = (
    "total",
    "buy",
    "sell",
    "signed_trace",
    "one_sidedness",
)
SOURCE_DIAGNOSTICS = (
    "share_count",
    "coverage_count",
    "activity_count",
    "activity_count_buy",
    "activity_count_sell",
    "activity_count_unknown_side",
    "positive_activity_order_count_buy",
    "positive_activity_order_count_sell",
    "positive_activity_order_count_unknown_side",
    "determinable_total_count",
    "determinable_total_count_buy",
    "determinable_total_count_sell",
    "determinable_total_count_unknown_side",
    "window_total_count",
    "window_total_count_buy",
    "window_total_count_sell",
    "window_total_count_unknown_side",
)


def directional_column_names(short_alias: str) -> dict[str, str]:
    alias = str(short_alias)
    if not alias.endswith("_c"):
        raise ValueError(f"count short_alias must end with '_c': {alias}")
    return {
        "total": f"{alias}_all",
        "buy": f"{alias}_buy_all",
        "sell": f"{alias}_sell_all",
        "signed_trace": f"{alias}_signed_trace_all",
        "one_sidedness": f"{alias}_one_sidedness",
    }


def required_directional_source_columns(
    factor_metadata: pd.DataFrame,
) -> list[str]:
    _validate_factor_metadata(factor_metadata)
    columns = ["code", "date"]
    for row in factor_metadata.itertuples(index=False):
        columns.append(str(row.formal_column))
        prefix = diagnostic_prefix(str(row.record_id))
        columns.extend(f"{prefix}__{name}" for name in SOURCE_DIAGNOSTICS)
    return list(dict.fromkeys(columns))


def directional_factor_metadata(
    factor_metadata: pd.DataFrame,
    *,
    variants: Sequence[str] = DIRECTIONAL_VARIANTS,
) -> pd.DataFrame:
    _validate_factor_metadata(factor_metadata)
    requested = tuple(str(value) for value in variants)
    if not requested or len(requested) != len(set(requested)):
        raise ValueError("variants must be non-empty and unique")
    unknown = sorted(set(requested).difference(DIRECTIONAL_VARIANTS))
    if unknown:
        raise ValueError(f"unknown directional variants: {unknown}")
    denominators = {
        "total": "window_total_count",
        "buy": "window_total_count",
        "sell": "window_total_count",
        "signed_trace": "window_total_count",
        "one_sidedness": "activity_count",
    }
    interpretations = {
        "total": "direction-free observable algorithm-trace proxy/lower bound",
        "buy": "buy-order-side observable algorithm-trace contribution among all orders",
        "sell": "sell-order-side observable algorithm-trace contribution among all orders",
        "signed_trace": "raw buy-side minus sell-side algorithm-trace contribution among all orders",
        "one_sidedness": "absolute raw side imbalance conditional on positive trace activity",
    }
    rows: list[dict[str, object]] = []
    for source in factor_metadata.to_dict("records"):
        names = directional_column_names(str(source["short_alias"]))
        for variant in requested:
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
                    "denominator_column": denominators[variant],
                    "interpretation": interpretations[variant],
                }
            )
            rows.append(item)
    result = pd.DataFrame(rows)
    if result["formal_column"].duplicated().any():
        raise ValueError("directional formal columns are not unique")
    return result.reset_index(drop=True)


def derive_directional_count_panel(
    panel: pd.DataFrame,
    factor_metadata: pd.DataFrame,
    *,
    atol: float = IDENTITY_ATOL,
    reject_unknown_side: bool = True,
) -> tuple[pd.DataFrame, dict[str, object]]:
    """Derive five directional variants with strict additive identities."""

    if atol < 0:
        raise ValueError("atol must be non-negative")
    _validate_factor_metadata(factor_metadata)
    _require_columns(
        panel,
        set(required_directional_source_columns(factor_metadata)),
        "directional source panel",
    )
    if panel.duplicated(["code", "date"]).any():
        raise ValueError("source panel contains duplicate stock-day keys")

    output: dict[str, object] = {
        "code": panel["code"].to_numpy(copy=True),
        "date": panel["date"].to_numpy(copy=True),
    }
    reference_window = np.full(len(panel), np.nan, dtype=np.float64)
    reference_buy = np.full(len(panel), np.nan, dtype=np.float64)
    reference_sell = np.full(len(panel), np.nan, dtype=np.float64)
    reference_unknown = np.full(len(panel), np.nan, dtype=np.float64)
    output.update(
        {
            "window_total_count": reference_window,
            "window_total_count_buy": reference_buy,
            "window_total_count_sell": reference_sell,
            "window_total_count_unknown_side": reference_unknown,
        }
    )
    maxima = {
        "activity_side_sum": 0.0,
        "determinable_side_sum": 0.0,
        "window_side_sum": 0.0,
        "source_total": 0.0,
        "total_buy_plus_sell": 0.0,
        "signed_buy_minus_sell": 0.0,
        "one_sidedness": 0.0,
    }
    unknown_activity_sum = 0.0
    unknown_window_sum = 0.0
    row_has_factor_evidence = np.zeros(len(panel), dtype=bool)

    for position, row in enumerate(factor_metadata.itertuples(index=False)):
        record_id = str(row.record_id)
        prefix = diagnostic_prefix(record_id)
        names = directional_column_names(str(row.short_alias))
        source_conditional = _numeric(panel[str(row.formal_column)])
        source_share = _numeric(panel[f"{prefix}__share_count"])
        source_coverage = _numeric(panel[f"{prefix}__coverage_count"])
        activity = _numeric(panel[f"{prefix}__activity_count"])
        buy = _numeric(panel[f"{prefix}__activity_count_buy"])
        sell = _numeric(panel[f"{prefix}__activity_count_sell"])
        unknown_activity = _numeric(
            panel[f"{prefix}__activity_count_unknown_side"]
        )
        positive_buy = _numeric(
            panel[f"{prefix}__positive_activity_order_count_buy"]
        )
        positive_sell = _numeric(
            panel[f"{prefix}__positive_activity_order_count_sell"]
        )
        positive_unknown = _numeric(
            panel[f"{prefix}__positive_activity_order_count_unknown_side"]
        )
        determinable = _numeric(panel[f"{prefix}__determinable_total_count"])
        determinable_buy = _numeric(
            panel[f"{prefix}__determinable_total_count_buy"]
        )
        determinable_sell = _numeric(
            panel[f"{prefix}__determinable_total_count_sell"]
        )
        determinable_unknown = _numeric(
            panel[f"{prefix}__determinable_total_count_unknown_side"]
        )
        window = _numeric(panel[f"{prefix}__window_total_count"])
        window_buy = _numeric(panel[f"{prefix}__window_total_count_buy"])
        window_sell = _numeric(panel[f"{prefix}__window_total_count_sell"])
        window_unknown = _numeric(
            panel[f"{prefix}__window_total_count_unknown_side"]
        )
        row_has_factor_evidence |= (
            np.isfinite(source_conditional)
            | np.isfinite(source_share)
            | np.isfinite(source_coverage)
            | np.isfinite(activity)
            | np.isfinite(buy)
            | np.isfinite(sell)
            | np.isfinite(unknown_activity)
            | np.isfinite(positive_buy)
            | np.isfinite(positive_sell)
            | np.isfinite(positive_unknown)
            | np.isfinite(determinable)
            | np.isfinite(determinable_buy)
            | np.isfinite(determinable_sell)
            | np.isfinite(determinable_unknown)
            | np.isfinite(window)
            | np.isfinite(window_buy)
            | np.isfinite(window_sell)
            | np.isfinite(window_unknown)
        )

        for values, label in (
            (source_conditional, "formal count share"),
            (source_share, "share_count"),
            (source_coverage, "coverage_count"),
            (activity, "activity_count"),
            (buy, "activity_count_buy"),
            (sell, "activity_count_sell"),
            (unknown_activity, "activity_count_unknown_side"),
            (positive_buy, "positive_activity_order_count_buy"),
            (positive_sell, "positive_activity_order_count_sell"),
            (positive_unknown, "positive_activity_order_count_unknown_side"),
            (determinable, "determinable_total_count"),
            (determinable_buy, "determinable_total_count_buy"),
            (determinable_sell, "determinable_total_count_sell"),
            (determinable_unknown, "determinable_total_count_unknown_side"),
            (window, "window_total_count"),
            (window_buy, "window_total_count_buy"),
            (window_sell, "window_total_count_sell"),
            (window_unknown, "window_total_count_unknown_side"),
        ):
            _require_nonnegative(values, f"{record_id} {label}", atol)

        activity_sum = buy + sell + unknown_activity
        positive_sum = positive_buy + positive_sell + positive_unknown
        determinable_sum = (
            determinable_buy + determinable_sell + determinable_unknown
        )
        window_sum = window_buy + window_sell + window_unknown
        maxima["activity_side_sum"] = max(
            maxima["activity_side_sum"],
            _max_abs_difference(activity, activity_sum),
        )
        maxima["determinable_side_sum"] = max(
            maxima["determinable_side_sum"],
            _max_abs_difference(determinable, determinable_sum),
        )
        maxima["window_side_sum"] = max(
            maxima["window_side_sum"],
            _max_abs_difference(window, window_sum),
        )
        _assert_close(activity, activity_sum, f"{record_id}: activity side sum", atol)
        _assert_close(
            determinable,
            determinable_sum,
            f"{record_id}: determinable side sum",
            atol,
        )
        _assert_close(window, window_sum, f"{record_id}: window side sum", atol)
        _assert_close(
            source_conditional,
            source_share,
            f"{record_id}: source share diagnostic",
            atol,
        )
        conditional_ratio = _safe_ratio(activity, determinable)
        coverage_ratio = _safe_ratio(determinable, window)
        _assert_close(
            source_conditional,
            conditional_ratio,
            f"{record_id}: source share != activity / determinable",
            atol,
        )
        _assert_close(
            source_coverage,
            coverage_ratio,
            f"{record_id}: coverage != determinable / window",
            atol,
        )

        for lower, upper, label in (
            (activity, positive_sum, "activity exceeds positive-order count"),
            (positive_sum, determinable, "positive-order count exceeds determinable"),
            (determinable, window, "determinable exceeds window"),
            (buy, positive_buy, "buy activity exceeds positive-order count"),
            (positive_buy, determinable_buy, "buy positive-order count exceeds determinable"),
            (determinable_buy, window_buy, "buy determinable exceeds window"),
            (sell, positive_sell, "sell activity exceeds positive-order count"),
            (positive_sell, determinable_sell, "sell positive-order count exceeds determinable"),
            (determinable_sell, window_sell, "sell determinable exceeds window"),
            (
                unknown_activity,
                positive_unknown,
                "unknown-side activity exceeds positive-order count",
            ),
            (
                positive_unknown,
                determinable_unknown,
                "unknown-side positive-order count exceeds determinable",
            ),
            (
                determinable_unknown,
                window_unknown,
                "unknown-side determinable exceeds window",
            ),
        ):
            _assert_not_greater(lower, upper, f"{record_id}: {label}", atol)

        for current, reference, label in (
            (window, reference_window, "window total differs"),
            (window_buy, reference_buy, "buy window total differs"),
            (window_sell, reference_sell, "sell window total differs"),
            (
                window_unknown,
                reference_unknown,
                "unknown-side window total differs",
            ),
        ):
            _assert_overlapping_close(current, reference, label, atol)
            fill = ~np.isfinite(reference) & np.isfinite(current)
            reference[fill] = current[fill]

        total = _safe_ratio(activity, window)
        buy_share = _safe_ratio(buy, window)
        sell_share = _safe_ratio(sell, window)
        signed = _safe_ratio(buy - sell, window)
        one_sidedness = _safe_ratio(np.abs(buy - sell), buy + sell)
        via_source = source_conditional * source_coverage
        maxima["source_total"] = max(
            maxima["source_total"], _max_abs_difference(total, via_source)
        )
        maxima["total_buy_plus_sell"] = max(
            maxima["total_buy_plus_sell"],
            _max_abs_difference(total, buy_share + sell_share),
        )
        maxima["signed_buy_minus_sell"] = max(
            maxima["signed_buy_minus_sell"],
            _max_abs_difference(signed, buy_share - sell_share),
        )
        implied_one_sidedness = _safe_ratio(np.abs(signed), total)
        maxima["one_sidedness"] = max(
            maxima["one_sidedness"],
            _max_abs_difference(one_sidedness, implied_one_sidedness),
        )
        comparable = np.isfinite(total) & np.isfinite(via_source)
        _assert_close(
            total[comparable],
            via_source[comparable],
            f"{record_id}: total differs from existing c_all",
            atol,
        )
        _assert_close(
            total,
            buy_share + sell_share,
            f"{record_id}: total != buy + sell",
            atol,
        )
        _assert_close(
            signed,
            buy_share - sell_share,
            f"{record_id}: signed != buy - sell",
            atol,
        )
        one_valid = np.isfinite(one_sidedness) & np.isfinite(implied_one_sidedness)
        _assert_close(
            one_sidedness[one_valid],
            implied_one_sidedness[one_valid],
            f"{record_id}: one-sidedness identity",
            atol,
        )
        finite_bound = np.isfinite(signed) & np.isfinite(total)
        if np.any(np.abs(signed[finite_bound]) > total[finite_bound] + atol):
            raise ValueError(f"{record_id}: abs(signed_trace) exceeds total")

        unknown_activity_sum += float(np.nansum(unknown_activity))
        output[names["total"]] = total
        output[names["buy"]] = buy_share
        output[names["sell"]] = sell_share
        output[names["signed_trace"]] = signed
        output[names["one_sidedness"]] = one_sidedness

    window_components_finite = np.column_stack(
        [
            np.isfinite(reference_window),
            np.isfinite(reference_buy),
            np.isfinite(reference_sell),
            np.isfinite(reference_unknown),
        ]
    )
    fully_recovered = window_components_finite.all(axis=1)
    partially_recovered = window_components_finite.any(axis=1) & ~fully_recovered
    if partially_recovered.any():
        sample_codes = panel.loc[partially_recovered, "code"].astype(str).head(5).tolist()
        raise ValueError(
            "partially recovered unified window side totals; "
            f"rows={int(partially_recovered.sum())}, sample_codes={sample_codes}"
        )
    unrecoverable = ~fully_recovered
    inconsistent_unrecoverable = unrecoverable & row_has_factor_evidence
    if inconsistent_unrecoverable.any():
        sample_codes = (
            panel.loc[inconsistent_unrecoverable, "code"].astype(str).head(5).tolist()
        )
        raise ValueError(
            "factor evidence exists without a recoverable unified window denominator; "
            f"rows={int(inconsistent_unrecoverable.sum())}, "
            f"sample_codes={sample_codes}"
        )
    unknown_window_sum = float(np.nansum(reference_unknown))
    output["ordinary_order_side_imbalance"] = _safe_ratio(
        reference_buy - reference_sell, reference_window
    )
    if reject_unknown_side and (
        unknown_activity_sum > atol or unknown_window_sum > atol
    ):
        raise ValueError(
            "production directional panel contains unknown-side orders or activity"
        )
    result = pd.DataFrame(output)
    audit: dict[str, object] = {
        "rows": int(len(result)),
        "factor_count": int(len(factor_metadata)),
        "factor_variant_count": len(DIRECTIONAL_VARIANTS),
        "directional_factor_columns": int(
            len(factor_metadata) * len(DIRECTIONAL_VARIANTS)
        ),
        "window_side_totals_unified": True,
        "recoverable_source_rows": int(fully_recovered.sum()),
        "unrecoverable_source_rows": int(unrecoverable.sum()),
        "unrecoverable_source_row_fraction": (
            float(unrecoverable.mean()) if len(unrecoverable) else 0.0
        ),
        "unknown_activity_sum_across_factors": unknown_activity_sum,
        "unknown_window_order_sum": unknown_window_sum,
        "max_abs_identity_error": maxima,
    }
    return result, audit


def daily_side_statistics(
    panel_day: pd.DataFrame,
    factor_metadata: pd.DataFrame,
) -> pd.DataFrame:
    """Return small order-weighted side coverage/support diagnostics by factor."""

    if panel_day["date"].astype(str).nunique() != 1:
        raise ValueError("panel_day must contain exactly one date")
    _require_columns(
        panel_day,
        set(required_directional_source_columns(factor_metadata)),
        "directional source panel",
    )
    day = str(panel_day["date"].iloc[0])
    rows: list[dict[str, object]] = []
    for record in factor_metadata.itertuples(index=False):
        prefix = diagnostic_prefix(str(record.record_id))
        values = {
            name: _numeric(panel_day[f"{prefix}__{name}"])
            for name in SOURCE_DIAGNOSTICS
            if name not in {"share_count", "coverage_count"}
        }
        window_buy = float(np.nansum(values["window_total_count_buy"]))
        window_sell = float(np.nansum(values["window_total_count_sell"]))
        determinable_buy = float(
            np.nansum(values["determinable_total_count_buy"])
        )
        determinable_sell = float(
            np.nansum(values["determinable_total_count_sell"])
        )
        rows.append(
            {
                "date": day,
                "base_record_id": str(record.record_id),
                "base_short_alias": str(record.short_alias),
                "activity_count_buy_sum": float(
                    np.nansum(values["activity_count_buy"])
                ),
                "activity_count_sell_sum": float(
                    np.nansum(values["activity_count_sell"])
                ),
                "positive_activity_order_count_buy_sum": float(
                    np.nansum(values["positive_activity_order_count_buy"])
                ),
                "positive_activity_order_count_sell_sum": float(
                    np.nansum(values["positive_activity_order_count_sell"])
                ),
                "determinable_total_count_buy_sum": determinable_buy,
                "determinable_total_count_sell_sum": determinable_sell,
                "window_total_count_buy_sum": window_buy,
                "window_total_count_sell_sum": window_sell,
                "coverage_buy_order_weighted": (
                    determinable_buy / window_buy if window_buy > 0 else np.nan
                ),
                "coverage_sell_order_weighted": (
                    determinable_sell / window_sell if window_sell > 0 else np.nan
                ),
                "unknown_activity_count_sum": float(
                    np.nansum(values["activity_count_unknown_side"])
                ),
                "unknown_window_total_count_sum": float(
                    np.nansum(values["window_total_count_unknown_side"])
                ),
            }
        )
    result = pd.DataFrame(rows)
    result["coverage_gap_buy_minus_sell"] = (
        result["coverage_buy_order_weighted"]
        - result["coverage_sell_order_weighted"]
    )
    return result


def _validate_factor_metadata(factor_metadata: pd.DataFrame) -> None:
    required = {"record_id", "short_alias", "formal_column", "aggregation"}
    _require_columns(factor_metadata, required, "factor metadata")
    if factor_metadata.empty:
        raise ValueError("factor metadata is empty")
    if not factor_metadata["aggregation"].astype(str).eq("count").all():
        raise ValueError("factor metadata contains a non-count record")
    if factor_metadata["record_id"].astype(str).duplicated().any():
        raise ValueError("factor metadata record_id values are not unique")
    if not factor_metadata["short_alias"].astype(str).str.endswith("_c").all():
        raise ValueError("directional derivation accepts count factors only")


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
    return pd.to_numeric(values, errors="coerce").to_numpy(
        dtype=np.float64, copy=True
    )


def _require_nonnegative(values: np.ndarray, name: str, atol: float) -> None:
    if np.any(np.isinf(values)):
        raise ValueError(f"{name} contains infinite values")
    if np.any(np.isfinite(values) & (values < -atol)):
        raise ValueError(f"{name} contains negative values")


def _assert_not_greater(
    lower: np.ndarray,
    upper: np.ndarray,
    message: str,
    atol: float,
) -> None:
    if lower.shape != upper.shape:
        raise ValueError(f"{message}; shape mismatch")
    valid = np.isfinite(lower) & np.isfinite(upper)
    difference = lower[valid] - upper[valid]
    scale = np.maximum(np.abs(lower[valid]), np.abs(upper[valid]))
    tolerance = atol + IDENTITY_RTOL * scale
    if np.any(difference > tolerance):
        raise ValueError(
            f"{message}; max_excess={difference.max():.17g}"
        )


def _max_abs_difference(left: np.ndarray, right: np.ndarray) -> float:
    if left.shape != right.shape:
        raise ValueError("identity arrays have different shapes")
    valid = np.isfinite(left) & np.isfinite(right)
    return float(np.max(np.abs(left[valid] - right[valid]))) if np.any(valid) else 0.0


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
    difference = np.abs(left[valid] - right[valid])
    scale = np.maximum(np.abs(left[valid]), np.abs(right[valid]))
    tolerance = atol + IDENTITY_RTOL * scale
    if np.any(difference > tolerance):
        raise ValueError(
            f"{message}; tolerance exceeded; max_abs={difference.max():.17g}; "
            f"max_rel={(difference / np.maximum(scale, atol)).max():.17g}"
        )


def _assert_overlapping_close(
    left: np.ndarray,
    right: np.ndarray,
    message: str,
    atol: float,
) -> None:
    if left.shape != right.shape:
        raise ValueError(f"{message}; shape mismatch")
    if np.any(np.isinf(left)) or np.any(np.isinf(right)):
        raise ValueError(f"{message}; infinite value")
    valid = np.isfinite(left) & np.isfinite(right)
    difference = np.abs(left[valid] - right[valid])
    scale = np.maximum(np.abs(left[valid]), np.abs(right[valid]))
    tolerance = atol + IDENTITY_RTOL * scale
    if np.any(difference > tolerance):
        raise ValueError(
            f"{message}; tolerance exceeded; max_abs={difference.max():.17g}; "
            f"max_rel={(difference / np.maximum(scale, atol)).max():.17g}"
        )


def _require_columns(frame: pd.DataFrame, required: set[str], label: str) -> None:
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise ValueError(f"{label} missing columns: {missing}")


__all__ = [
    "DIRECTIONAL_VARIANTS",
    "daily_side_statistics",
    "derive_directional_count_panel",
    "directional_column_names",
    "directional_factor_metadata",
    "required_directional_source_columns",
]
