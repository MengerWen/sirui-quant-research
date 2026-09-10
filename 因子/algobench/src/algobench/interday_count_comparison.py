"""Pure helpers for the open-3m D1-to-D2 count-factor comparison."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

from .formal_naming import render_formal_column_for_window
from .formal_preregister_loader import (
    load_preregister_document,
    select_study_registry,
)


LABEL_D2_OPEN = "ret_d2_open_from_d1_l1_0933_close"
LABEL_D2_VWAP_3M = "ret_d2_l1_vwap0930_0933_from_d1_l1_0933_close"
LABEL_COLUMNS = (LABEL_D2_OPEN, LABEL_D2_VWAP_3M)
MIN_NAMES = 30


@dataclass(frozen=True)
class ComparisonPeriod:
    period_id: str
    start: str
    end: str


DEFAULT_PERIODS = (
    ComparisonPeriod("2026q2", "2026-04-01", "2026-06-30"),
    ComparisonPeriod("2026_to_20260731", "2026-01-05", "2026-07-31"),
    ComparisonPeriod("2025_to_20260731", "2025-01-02", "2026-07-31"),
)


def load_count_factor_metadata(
    registry_path: str | Path,
    *,
    window_token: str = "win_0930_0933",
) -> pd.DataFrame:
    """Select every active count record and render its open-3m column."""

    selection = select_study_registry(load_preregister_document(registry_path))
    rows: list[dict[str, object]] = []
    for record in selection.active_records:
        if str(record.get("aggregation")) != "count":
            continue
        source_column = str(record["formal_column"])
        rows.append(
            {
                "record_id": str(record["record_id"]),
                "base_factor_id": str(record["base_factor_id"]),
                "specification_id": str(record["specification_id"]),
                "short_alias": str(record["short_alias"]),
                "aggregation": "count",
                "formal_column": render_formal_column_for_window(
                    source_column, window_token
                ),
                "source_formal_column": source_column,
            }
        )
    result = pd.DataFrame(rows)
    if result.empty:
        raise ValueError("registry contains no active count factors")
    if result["record_id"].duplicated().any():
        raise ValueError("count-factor record_id values are not unique")
    if result["formal_column"].duplicated().any():
        raise ValueError("count-factor formal columns are not unique")
    if not result["short_alias"].str.endswith("_c").all():
        raise ValueError("count-factor short aliases must end with '_c'")
    return result.reset_index(drop=True)


def next_trading_date_map(
    d1_dates: Sequence[object],
    trading_dates: Sequence[object],
) -> dict[str, str | None]:
    """Map each D1 to the next exchange date, never the next panel date."""

    calendar = sorted({_date_text(value) for value in trading_dates})
    if not calendar or "" in calendar:
        raise ValueError("trading calendar contains invalid dates")
    positions = {day: index for index, day in enumerate(calendar)}
    mapping: dict[str, str | None] = {}
    for value in d1_dates:
        day = _date_text(value)
        if not day or day not in positions:
            raise ValueError(f"D1 date is absent from trading calendar: {value!r}")
        position = positions[day]
        mapping[day] = calendar[position + 1] if position + 1 < len(calendar) else None
    return mapping


def collapse_l1_boundary_snapshots(
    frame: pd.DataFrame,
    *,
    price_scale: int = 10000,
) -> pd.DataFrame:
    """Collapse two reconstructed L1 states into open, last and 3m VWAP prices."""

    columns = [
        "code",
        "date",
        "price_l1_0933_close_raw",
        "price_l1_open_raw",
        "volume_l1_0930_0933",
        "turnover_l1_0930_0933",
        "price_l1_vwap0930_0933_raw",
    ]
    if frame is None or frame.empty:
        return pd.DataFrame(columns=columns)
    _require_columns(
        frame,
        {"code", "date", "boundary", "last_px", "open_px", "cum_vol", "cum_amt"},
        "reconstructed L1 boundary snapshots",
    )
    if price_scale <= 0:
        raise ValueError("price_scale must be positive")
    source = frame.loc[
        :, ["code", "date", "boundary", "last_px", "open_px", "cum_vol", "cum_amt"]
    ].copy()
    source["code"] = source["code"].astype(str).str.zfill(6)
    source["date"] = source["date"].map(_date_text)
    if not set(source["boundary"]).issubset({"start_pre", "end_pre"}):
        raise ValueError("L1 snapshots contain an unknown boundary")
    if source.duplicated(["code", "date", "boundary"]).any():
        raise ValueError("L1 snapshots contain duplicate stock-day boundaries")
    counts = source.groupby(["code", "date"])["boundary"].nunique()
    if not counts.eq(2).all():
        raise ValueError("every L1 stock-day must contain both boundary states")
    for column in ("last_px", "open_px", "cum_vol", "cum_amt"):
        source[column] = pd.to_numeric(source[column], errors="coerce")
    wide = source.pivot(index=["code", "date"], columns="boundary")
    start_vol = wide[("cum_vol", "start_pre")]
    end_vol = wide[("cum_vol", "end_pre")]
    start_amt = wide[("cum_amt", "start_pre")]
    end_amt = wide[("cum_amt", "end_pre")]
    delta_vol = end_vol - start_vol
    delta_amt = end_amt - start_amt
    result = pd.DataFrame(
        {
            "code": wide.index.get_level_values("code"),
            "date": wide.index.get_level_values("date"),
            "price_l1_0933_close_raw": wide[("last_px", "end_pre")].to_numpy()
            / price_scale,
            "price_l1_open_raw": wide[("open_px", "end_pre")].to_numpy()
            / price_scale,
            "volume_l1_0930_0933": delta_vol.to_numpy(),
            "turnover_l1_0930_0933": delta_amt.to_numpy(),
        }
    )
    result["price_l1_vwap0930_0933_raw"] = np.where(
        result["volume_l1_0930_0933"].gt(0)
        & result["turnover_l1_0930_0933"].gt(0),
        result["turnover_l1_0930_0933"] / result["volume_l1_0930_0933"],
        np.nan,
    )
    return result.loc[:, columns].sort_values(
        ["date", "code"], kind="mergesort"
    ).reset_index(drop=True)


def assemble_interday_labels(
    panel_keys: pd.DataFrame,
    prepared_daily_prices: pd.DataFrame,
    l1_3m: pd.DataFrame,
    date_mapping: Mapping[str, str | None],
) -> pd.DataFrame:
    """Build both D2 returns from reconstructed L1 states and daily adjustment."""

    _require_columns(panel_keys, {"code", "date"}, "factor-panel keys")
    _require_columns(
        prepared_daily_prices,
        {
            "code",
            "date",
            "is_suspended",
            "adjustment_factor",
        },
        "prepared daily price table",
    )
    _require_columns(
        l1_3m,
        {
            "code",
            "date",
            "price_l1_0933_close_raw",
            "price_l1_open_raw",
            "price_l1_vwap0930_0933_raw",
        },
        "reconstructed L1 boundary-price table",
    )

    base = panel_keys.loc[:, ["code", "date"]].copy()
    base["code"] = base["code"].astype(str).str.zfill(6)
    base["date"] = base["date"].map(_date_text)
    base["target_date"] = base["date"].map(date_mapping)
    if base[["code", "date"]].isna().any(axis=None) or base["date"].eq("").any():
        raise ValueError("factor-panel keys contain invalid keys")
    if base.duplicated(["code", "date"]).any():
        raise ValueError("factor-panel keys contain duplicate keys")

    bars = l1_3m.loc[
        :, ["code", "date", "price_l1_0933_close_raw", "price_l1_open_raw", "price_l1_vwap0930_0933_raw"]
    ].copy()
    bars["code"] = bars["code"].astype(str).str.zfill(6)
    bars["date"] = bars["date"].map(_date_text)
    if bars.duplicated(["code", "date"]).any():
        raise ValueError("reconstructed L1 boundary-price table contains duplicate keys")
    d1_bars = bars.drop(columns=["price_l1_open_raw", "price_l1_vwap0930_0933_raw"]).rename(
        columns={"price_l1_0933_close_raw": "price_d1_l1_0933_close_raw"}
    )
    result = base.merge(d1_bars, on=["code", "date"], how="left", validate="one_to_one")
    d2_bars = bars.drop(columns="price_l1_0933_close_raw").rename(
        columns={
            "date": "target_date",
            "price_l1_open_raw": "price_d2_l1_open_raw",
            "price_l1_vwap0930_0933_raw": "price_d2_l1_vwap0930_0933_raw",
        }
    )
    result = result.merge(
        d2_bars, on=["code", "target_date"], how="left", validate="many_to_one"
    )

    prices = prepared_daily_prices.loc[
        :, ["code", "date", "is_suspended", "adjustment_factor"]
    ].copy()
    prices["code"] = prices["code"].astype(str).str.zfill(6)
    prices["date"] = prices["date"].map(_date_text)
    if prices.duplicated(["code", "date"]).any():
        raise ValueError("prepared daily price table contains duplicate keys")

    d1_prices = prices.rename(
        columns={
            "is_suspended": "d1_is_suspended",
            "adjustment_factor": "d1_adjustment_factor",
        }
    )
    result = result.merge(d1_prices, on=["code", "date"], how="left", validate="many_to_one")

    d2_prices = prices.rename(
        columns={
            "date": "target_date",
            "is_suspended": "d2_is_suspended",
            "adjustment_factor": "d2_adjustment_factor",
        }
    )
    result = result.merge(
        d2_prices,
        on=["code", "target_date"],
        how="left",
        validate="many_to_one",
    )

    numeric = (
        "price_d1_l1_0933_close_raw",
        "d1_adjustment_factor",
        "price_d2_l1_open_raw",
        "d2_adjustment_factor",
        "price_d2_l1_vwap0930_0933_raw",
    )
    for column in numeric:
        result[column] = pd.to_numeric(result[column], errors="coerce")
    d1_ok = (
        ~result["d1_is_suspended"].fillna(True).astype(bool)
        & result["price_d1_l1_0933_close_raw"].gt(0)
        & result["d1_adjustment_factor"].gt(0)
    )
    d2_ok = ~result["d2_is_suspended"].fillna(True).astype(bool)
    result["price_d1_l1_0933_close"] = np.where(
        d1_ok,
        result["price_d1_l1_0933_close_raw"] * result["d1_adjustment_factor"],
        np.nan,
    )
    result["price_d2_open"] = np.where(
        d2_ok
        & result["price_d2_l1_open_raw"].gt(0)
        & result["d2_adjustment_factor"].gt(0),
        result["price_d2_l1_open_raw"] * result["d2_adjustment_factor"],
        np.nan,
    )
    result["price_d2_l1_vwap0930_0933"] = np.where(
        d2_ok
        & result["price_d2_l1_vwap0930_0933_raw"].gt(0)
        & result["d2_adjustment_factor"].gt(0),
        result["price_d2_l1_vwap0930_0933_raw"]
        * result["d2_adjustment_factor"],
        np.nan,
    )
    anchor = result["price_d1_l1_0933_close"]
    result[LABEL_D2_OPEN] = np.where(
        anchor.gt(0) & result["price_d2_open"].gt(0),
        result["price_d2_open"] / anchor - 1.0,
        np.nan,
    )
    result[LABEL_D2_VWAP_3M] = np.where(
        anchor.gt(0) & result["price_d2_l1_vwap0930_0933"].gt(0),
        result["price_d2_l1_vwap0930_0933"] / anchor - 1.0,
        np.nan,
    )
    ordered = [
        "code",
        "date",
        "target_date",
        "price_d1_l1_0933_close_raw",
        "price_d1_l1_0933_close",
        "price_d2_l1_open_raw",
        "price_d2_open",
        "price_d2_l1_vwap0930_0933_raw",
        "price_d2_l1_vwap0930_0933",
        *LABEL_COLUMNS,
    ]
    return result.loc[:, ordered].sort_values(
        ["date", "code"], kind="mergesort"
    ).reset_index(drop=True)


def daily_cross_sectional_ics(
    panel_day: pd.DataFrame,
    labels_day: pd.DataFrame,
    factor_metadata: pd.DataFrame,
    *,
    min_names: int = MIN_NAMES,
    label_columns: Sequence[str] = LABEL_COLUMNS,
) -> pd.DataFrame:
    """Compute Pearson IC and Spearman Rank IC for one D1 cross-section."""

    labels = tuple(str(value) for value in label_columns)
    if not labels or len(labels) != len(set(labels)):
        raise ValueError("label_columns must be non-empty and unique")
    factor_columns = factor_metadata["formal_column"].astype(str).tolist()
    _require_columns(panel_day, {"code", "date", *factor_columns}, "factor panel")
    _require_columns(labels_day, {"code", "date", *labels}, "label table")
    if min_names < 2:
        raise ValueError("min_names must be at least two")
    if panel_day["date"].astype(str).nunique() != 1:
        raise ValueError("panel_day must contain exactly one date")
    merged = panel_day.loc[:, ["code", "date", *factor_columns]].merge(
        labels_day.loc[:, ["code", "date", *labels]],
        on=["code", "date"],
        how="left",
        validate="one_to_one",
    )
    day = str(merged["date"].iloc[0])
    meta = factor_metadata.set_index("formal_column")
    rows: list[dict[str, object]] = []
    for factor_column in factor_columns:
        x = pd.to_numeric(merged[factor_column], errors="coerce")
        factor_count = int(x.notna().sum())
        for label in labels:
            y = pd.to_numeric(merged[label], errors="coerce")
            valid = x.notna() & y.notna() & np.isfinite(x) & np.isfinite(y)
            n = int(valid.sum())
            pearson = x[valid].corr(y[valid], method="pearson") if n >= min_names else np.nan
            rank_ic = x[valid].corr(y[valid], method="spearman") if n >= min_names else np.nan
            record = meta.loc[factor_column]
            rows.append(
                {
                    "date": day,
                    "label": label,
                    "record_id": str(record["record_id"]),
                    "short_alias": str(record["short_alias"]),
                    "formal_column": factor_column,
                    "aggregation": str(record["aggregation"]),
                    "factor_count": factor_count,
                    "n": n,
                    "pearson_ic": pearson,
                    "rank_ic": rank_ic,
                }
            )
    return pd.DataFrame(rows)


def summarise_daily_ics(
    daily: pd.DataFrame,
    periods: Sequence[ComparisonPeriod] = DEFAULT_PERIODS,
    *,
    label_columns: Sequence[str] = LABEL_COLUMNS,
) -> pd.DataFrame:
    """Summarise requested nested periods using the project's raw Rank-IC IR."""

    _require_columns(
        daily,
        {
            "date",
            "label",
            "record_id",
            "short_alias",
            "formal_column",
            "aggregation",
            "factor_count",
            "n",
            "pearson_ic",
            "rank_ic",
        },
        "daily IC table",
    )
    rows: list[dict[str, object]] = []
    for period in periods:
        selected = daily.loc[daily["date"].between(period.start, period.end)].copy()
        for keys, group in selected.groupby(
            ["label", "record_id", "short_alias", "formal_column", "aggregation"],
            sort=False,
        ):
            label, record_id, short_alias, formal_column, aggregation = keys
            rank = pd.to_numeric(group["rank_ic"], errors="coerce").dropna()
            pearson = pd.to_numeric(group["pearson_ic"], errors="coerce").dropna()
            std_rank = rank.std(ddof=1)
            icir = (
                float(rank.mean() / std_rank)
                if len(rank) > 1 and np.isfinite(std_rank) and std_rank > 0
                else np.nan
            )
            ic = float(pearson.mean()) if len(pearson) else np.nan
            rank_ic = float(rank.mean()) if len(rank) else np.nan
            factor_observations = int(group["factor_count"].sum())
            sample_count = int(group["n"].sum())
            rows.append(
                {
                    "period": period.period_id,
                    "period_start": period.start,
                    "period_end": period.end,
                    "label": str(label),
                    "record_id": str(record_id),
                    "short_alias": str(short_alias),
                    "formal_column": str(formal_column),
                    "aggregation": str(aggregation),
                    "IC": ic,
                    "Rank_IC": rank_ic,
                    "ICIR": icir,
                    "mean_pearson": ic,
                    "mean_rank_ic": rank_ic,
                    "icir_raw": icir,
                    "std_rank_ic": float(std_rank) if len(rank) > 1 else np.nan,
                    "n_days": int(len(rank)),
                    "pearson_n_days": int(len(pearson)),
                    "sample_count": sample_count,
                    "factor_observations": factor_observations,
                    "coverage": (
                        sample_count / factor_observations
                        if factor_observations
                        else np.nan
                    ),
                    "pos_share": float((rank > 0).mean()) if len(rank) else np.nan,
                    "t_naive": (
                        float(rank.mean() / std_rank * np.sqrt(len(rank)))
                        if len(rank) > 1 and np.isfinite(std_rank) and std_rank > 0
                        else np.nan
                    ),
                    "t_nw_lag1": _nw_tstat(rank, lag=1),
                }
            )
    ordered = [
        "period",
        "period_start",
        "period_end",
        "label",
        "record_id",
        "short_alias",
        "formal_column",
        "aggregation",
        "IC",
        "Rank_IC",
        "ICIR",
        "mean_pearson",
        "mean_rank_ic",
        "icir_raw",
        "std_rank_ic",
        "n_days",
        "pearson_n_days",
        "sample_count",
        "factor_observations",
        "coverage",
        "pos_share",
        "t_naive",
        "t_nw_lag1",
    ]
    result = pd.DataFrame(rows, columns=ordered)
    period_order = {period.period_id: i for i, period in enumerate(periods)}
    labels = tuple(str(value) for value in label_columns)
    label_order = {label: i for i, label in enumerate(labels)}
    result["_period_order"] = result["period"].map(period_order)
    result["_label_order"] = result["label"].map(label_order)
    return result.sort_values(
        ["_period_order", "_label_order", "record_id"], kind="mergesort"
    ).drop(columns=["_period_order", "_label_order"]).reset_index(drop=True)


def newey_west_standard_error(values, lag: int) -> float:
    """Bartlett HAC standard error under the registered daily-IC convention."""
    x = np.asarray(values, dtype=float)
    x = x[~np.isnan(x)]
    n = len(x)
    if n < 3:
        return float("nan")
    mean = x.mean()
    residual = x - mean
    variance = float(residual @ residual) / n
    for offset in range(1, min(lag, n - 1) + 1):
        covariance = float(residual[offset:] @ residual[:-offset]) / n
        variance += 2.0 * (1.0 - offset / (lag + 1.0)) * covariance
    if not np.isfinite(variance) or variance < 0:
        return float("nan")
    return float(np.sqrt(variance / n))


def _nw_tstat(values: pd.Series, lag: int) -> float:
    x = values.dropna().to_numpy(dtype=float)
    se = newey_west_standard_error(x, lag)
    return float(x.mean() / se) if se > 0 else float("nan")


def _date_text(value: object) -> str:
    try:
        parsed = pd.Timestamp(value)
    except (TypeError, ValueError):
        return ""
    if pd.isna(parsed):
        return ""
    if parsed.tzinfo is not None:
        parsed = parsed.tz_convert("Asia/Shanghai").tz_localize(None)
    return parsed.normalize().date().isoformat()


def _require_columns(frame: pd.DataFrame, required: set[str], label: str) -> None:
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise ValueError(f"{label} missing columns: {missing}")


__all__ = [
    "ComparisonPeriod",
    "DEFAULT_PERIODS",
    "LABEL_COLUMNS",
    "LABEL_D2_OPEN",
    "LABEL_D2_VWAP_3M",
    "assemble_interday_labels",
    "daily_cross_sectional_ics",
    "newey_west_standard_error",
    "load_count_factor_metadata",
    "next_trading_date_map",
    "collapse_l1_boundary_snapshots",
    "summarise_daily_ics",
]
