"""Frozen D1-10:30 price fields and the nine formal forward-return labels.

This module is deliberately data-source agnostic.  It combines one locked
RQData cache batch with raw prices supplied by the existing daily Doris
scheduler; it never opens either data source itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

import numpy as np
import pandas as pd


FORMAL_PRICE_COLUMNS: tuple[str, ...] = (
    "price_d1_1030_close",
    "price_d2_open",
    "price_d2_close",
    "price_d2_vwap",
    "price_d3_open",
    "price_d3_close",
    "price_d3_vwap",
    "price_d4_open",
    "price_d4_close",
    "price_d4_vwap",
)
FORMAL_RETURN_COLUMNS: tuple[str, ...] = tuple(
    f"ret_d{day}_{price}_from_d1_1030_close"
    for day in (2, 3, 4)
    for price in ("open", "close", "vwap")
)
VWAP_SOURCES = frozenset({"rqdata", "doris"})


@dataclass(frozen=True)
class PriceBatch:
    """One immutable logical batch of raw/pre-adjusted RQData daily prices."""

    frame: pd.DataFrame
    calendar: tuple[pd.Timestamp, ...]
    fingerprint: str
    anchor_date: pd.Timestamp

    def __post_init__(self) -> None:
        required = {
            "code",
            "date",
            "open_adj",
            "close_adj",
            "close_raw",
            "low_raw",
            "high_raw",
            "total_turnover",
            "volume",
            "is_suspended",
            "adjustment_factor",
            "vwap_raw",
            "vwap_adj",
        }
        missing = sorted(required.difference(self.frame.columns))
        if missing:
            raise ValueError(f"price batch missing columns: {missing}")
        if self.frame.duplicated(["code", "date"]).any():
            raise ValueError("price batch contains duplicate code-date keys")
        normalized = tuple(sorted({_date(value) for value in self.calendar}))
        if normalized != self.calendar:
            object.__setattr__(self, "calendar", normalized)
        object.__setattr__(self, "anchor_date", _date(self.anchor_date))


def prepare_rqdata_price_frame(
    adjusted: pd.DataFrame,
    raw: pd.DataFrame,
) -> pd.DataFrame:
    """Join the two frozen RQData caches and derive one adjustment batch.

    ``adjusted`` is the existing pre-adjusted open/close cache. ``raw`` is the
    existing unadjusted daily cache containing close, high, low, turnover and
    volume.  Suspended adjusted rows are retained even when the raw cache has
    no row because the raw fetch intentionally skips suspensions.
    """

    adjusted_required = {"code", "date", "open_adj", "close_adj", "is_suspended"}
    raw_required = {
        "code",
        "date",
        "close",
        "low",
        "high",
        "total_turnover",
        "volume",
    }
    _require_columns(adjusted, adjusted_required, "adjusted RQData cache")
    _require_columns(raw, raw_required, "raw RQData cache")

    adj = adjusted.loc[:, sorted(adjusted_required)].copy()
    raw_frame = raw.loc[:, sorted(raw_required)].copy()
    for frame in (adj, raw_frame):
        frame["code"] = frame["code"].astype(str)
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.normalize()
        if frame[["code", "date"]].isna().any(axis=None):
            raise ValueError("RQData cache contains missing code/date keys")
        if frame.duplicated(["code", "date"]).any():
            raise ValueError("RQData cache contains duplicate code-date keys")

    raw_frame = raw_frame.rename(
        columns={"close": "close_raw", "low": "low_raw", "high": "high_raw"}
    )
    result = adj.merge(raw_frame, on=["code", "date"], how="left", validate="one_to_one")
    result["is_suspended"] = result["is_suspended"].map(_as_bool).astype(bool)
    numeric = (
        "open_adj",
        "close_adj",
        "close_raw",
        "low_raw",
        "high_raw",
        "total_turnover",
        "volume",
    )
    for column in numeric:
        result[column] = pd.to_numeric(result[column], errors="coerce")

    close_raw = result["close_raw"]
    result["adjustment_factor"] = np.where(
        close_raw.gt(0) & result["close_adj"].gt(0),
        result["close_adj"] / close_raw,
        np.nan,
    )
    result["vwap_raw"] = np.where(
        result["volume"].gt(0) & result["total_turnover"].gt(0),
        result["total_turnover"] / result["volume"],
        np.nan,
    )
    result["vwap_adj"] = result["vwap_raw"] * result["adjustment_factor"]
    ordered = [
        "code",
        "date",
        "open_adj",
        "close_adj",
        "close_raw",
        "low_raw",
        "high_raw",
        "total_turnover",
        "volume",
        "is_suspended",
        "adjustment_factor",
        "vwap_raw",
        "vwap_adj",
    ]
    return result.loc[:, ordered].sort_values(["code", "date"]).reset_index(drop=True)


def extract_d1_1030_close_raw(
    trades: pd.DataFrame,
    date: object,
) -> float:
    """Return the last valid Doris trade price strictly before 10:30 on D1."""

    _require_columns(trades, {"data_time", "price", "qty"}, "Doris trade frame")
    if trades.empty:
        return float("nan")
    work = _deduplicate_trades(trades)
    # Doris DATETIME is exchange-local (Beijing) with no timezone: naive values
    # must pass through unchanged; only tz-aware inputs (synthetic tests) get
    # converted.  Forcing utc=True shifted real trades +8h out of the morning
    # window and produced all-NaN D1 prices (server pilot, 2026-07-16).
    parsed = pd.to_datetime(work["data_time"], errors="coerce")
    if isinstance(parsed.dtype, pd.DatetimeTZDtype):
        parsed = parsed.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    elif parsed.dtype == object:
        parsed = (
            pd.to_datetime(parsed, errors="coerce", utc=True)
            .dt.tz_convert("Asia/Shanghai")
            .dt.tz_localize(None)
        )
    work["data_time"] = parsed
    work["price"] = pd.to_numeric(work["price"], errors="coerce")
    work["qty"] = pd.to_numeric(work["qty"], errors="coerce")
    day = _date(date)
    cutoff = day + pd.Timedelta(hours=10, minutes=30)
    valid = work.loc[
        work["data_time"].dt.normalize().eq(day)
        & work["data_time"].lt(cutoff)
        & work["price"].gt(0)
        & work["qty"].gt(0)
        & np.isfinite(work["price"])
        & np.isfinite(work["qty"])
    ].copy()
    if valid.empty:
        return float("nan")
    sort_columns = ["data_time"]
    for column in ("channel_no", "seq"):
        if column in valid:
            sort_columns.append(column)
    return float(valid.sort_values(sort_columns, kind="mergesort").iloc[-1]["price"])


def aggregate_full_day_vwap_raw(trades: pd.DataFrame) -> float:
    """Aggregate raw Doris trade VWAP without opening another query path."""

    _require_columns(trades, {"price", "qty"}, "Doris trade frame")
    work = _deduplicate_trades(trades)
    price = pd.to_numeric(work["price"], errors="coerce")
    qty = pd.to_numeric(work["qty"], errors="coerce")
    valid = price.gt(0) & qty.gt(0) & np.isfinite(price) & np.isfinite(qty)
    if not valid.any():
        return float("nan")
    denominator = float(qty.loc[valid].sum())
    if not np.isfinite(denominator) or denominator <= 0:
        return float("nan")
    return float((price.loc[valid] * qty.loc[valid]).sum() / denominator)


def audit_rqdata_vwap_units(
    frame: pd.DataFrame,
    *,
    sample_size: int = 20,
    min_coverage: float = 0.95,
    price_tolerance: float = 1e-8,
    relative_tolerance: float = 1e-4,
) -> dict[str, object]:
    """Check that turnover/volume yields a raw-price-scale daily VWAP.

    The range check allows ``price_tolerance`` (absolute CNY) plus
    ``relative_tolerance`` (fraction of the daily bound) because exchange
    turnover is truncated to 0.01 CNY: on one-price days (low == high) the
    quotient lands just below the bound.  Server measurement 2026-07-16:
    1,854 / 4,186,515 rows violated the old zero-tolerance rule, all below
    ``low``, maximum excess 0.08 bp (GEM one-price days, 2020-2021).  Real
    unit errors (CNY vs 1e4 CNY, share vs lot) are >=100x and stay detected.
    """

    required = {
        "code",
        "date",
        "open_adj",
        "close_adj",
        "close_raw",
        "low_raw",
        "high_raw",
        "total_turnover",
        "volume",
        "is_suspended",
    }
    _require_columns(frame, required, "prepared RQData price frame")
    if sample_size <= 0:
        raise ValueError("sample_size must be positive")
    if not 0 <= min_coverage <= 1:
        raise ValueError("min_coverage must be within [0, 1]")

    work = frame.copy()
    numeric = ("open_adj", "close_adj", "close_raw", "low_raw", "high_raw", "total_turnover", "volume")
    for column in numeric:
        work[column] = pd.to_numeric(work[column], errors="coerce")
    work["is_suspended"] = work["is_suspended"].map(_as_bool).astype(bool)
    eligible = ~work["is_suspended"] & work["open_adj"].gt(0) & work["close_adj"].gt(0)
    valid = (
        eligible
        & work["close_raw"].gt(0)
        & work["low_raw"].gt(0)
        & work["high_raw"].gt(0)
        & work["total_turnover"].gt(0)
        & work["volume"].gt(0)
    )
    computed = pd.Series(np.nan, index=work.index, dtype=float)
    computed.loc[valid] = work.loc[valid, "total_turnover"] / work.loc[valid, "volume"]
    if not 0 <= relative_tolerance < 1:
        raise ValueError("relative_tolerance must be within [0, 1)")
    low_bound = work["low_raw"] * (1.0 - relative_tolerance) - price_tolerance
    high_bound = work["high_raw"] * (1.0 + relative_tolerance) + price_tolerance
    in_range = computed.ge(low_bound) & computed.le(high_bound)
    out_of_range = valid & ~in_range
    eligible_rows = int(eligible.sum())
    valid_rows = int(valid.sum())
    coverage = valid_rows / eligible_rows if eligible_rows else 0.0

    candidates = work.loc[valid].sort_values(["code", "date"], kind="mergesort")
    selected_count = min(sample_size, len(candidates))
    positions = (
        np.linspace(0, len(candidates) - 1, num=selected_count, dtype=int)
        if selected_count
        else np.array([], dtype=int)
    )
    sample_indices = candidates.iloc[positions].index
    samples: list[dict[str, object]] = []
    for index in sample_indices:
        samples.append(
            {
                "code": str(work.at[index, "code"]),
                "date": _date(work.at[index, "date"]).date().isoformat(),
                "total_turnover": float(work.at[index, "total_turnover"]),
                "volume": float(work.at[index, "volume"]),
                "vwap_raw": float(computed.at[index]),
                "low_raw": float(work.at[index, "low_raw"]),
                "high_raw": float(work.at[index, "high_raw"]),
                "within_daily_range": bool(in_range.at[index]),
            }
        )

    missing_volume = eligible & ~(work["volume"].gt(0))
    return {
        "schema_version": "rqdata-vwap-unit-audit-v2",
        "price_tolerance": float(price_tolerance),
        "relative_tolerance": float(relative_tolerance),
        "expected_units": {
            "total_turnover": "CNY",
            "volume": "share",
            "daily_price": "CNY/share, unadjusted",
            "computed_vwap": "CNY/share, unadjusted",
        },
        "passed": bool(eligible_rows > 0 and coverage >= min_coverage and not out_of_range.any()),
        "eligible_rows": eligible_rows,
        "valid_vwap_rows": valid_rows,
        "coverage": float(coverage),
        "minimum_coverage": float(min_coverage),
        "missing_or_nonpositive_volume_rows": int(missing_volume.sum()),
        "out_of_price_range_rows": int(out_of_range.sum()),
        "sample_size": len(samples),
        "samples": samples,
    }


def assemble_formal9_labels(
    d1_raw_prices: pd.DataFrame,
    price_batch: PriceBatch,
    *,
    d1_dates: Iterable[object] | None = None,
    vwap_source: str,
    doris_vwap: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Assemble ten adjusted prices and nine simple returns for each D1 key."""

    if vwap_source not in VWAP_SOURCES:
        raise ValueError(f"vwap_source must be one of {sorted(VWAP_SOURCES)}")
    required = {"code", "date", "price_d1_1030_close_raw"}
    _require_columns(d1_raw_prices, required, "D1 raw-close frame")
    base = d1_raw_prices.loc[:, ["code", "date", "price_d1_1030_close_raw"]].copy()
    base["code"] = base["code"].astype(str)
    base["date"] = pd.to_datetime(base["date"], errors="coerce").dt.normalize()
    base["price_d1_1030_close_raw"] = pd.to_numeric(
        base["price_d1_1030_close_raw"], errors="coerce"
    )
    if base[["code", "date"]].isna().any(axis=None):
        raise ValueError("D1 raw-close frame contains missing code/date keys")
    if base.duplicated(["code", "date"]).any():
        raise ValueError("D1 raw-close frame contains duplicate code-date keys")
    if d1_dates is not None:
        requested = {_date(value) for value in d1_dates}
        base = base.loc[base["date"].isin(requested)]

    vwap_index: Mapping[tuple[str, pd.Timestamp], float] = {}
    if vwap_source == "doris":
        if doris_vwap is None:
            raise ValueError("doris_vwap is required when vwap_source='doris'")
        _require_columns(doris_vwap, {"code", "date", "price_vwap_raw"}, "Doris VWAP frame")
        prepared_vwap = doris_vwap.loc[:, ["code", "date", "price_vwap_raw"]].copy()
        prepared_vwap["code"] = prepared_vwap["code"].astype(str)
        prepared_vwap["date"] = pd.to_datetime(prepared_vwap["date"], errors="coerce").dt.normalize()
        prepared_vwap["price_vwap_raw"] = pd.to_numeric(prepared_vwap["price_vwap_raw"], errors="coerce")
        if prepared_vwap.duplicated(["code", "date"]).any():
            raise ValueError("Doris VWAP frame contains duplicate code-date keys")
        vwap_index = prepared_vwap.set_index(["code", "date"])["price_vwap_raw"].to_dict()

    prices = price_batch.frame.set_index(["code", "date"], drop=False)
    calendar = list(price_batch.calendar)
    positions = {day: position for position, day in enumerate(calendar)}
    rows: list[dict[str, object]] = []
    for record in base.sort_values(["code", "date"], kind="mergesort").to_dict("records"):
        code = str(record["code"])
        d1 = _date(record["date"])
        row: dict[str, object] = {"code": code, "date": d1}
        d1_cache = _cache_row(prices, code, d1)
        factor = _positive_or_nan(d1_cache.get("adjustment_factor", np.nan))
        raw_close = _positive_or_nan(record["price_d1_1030_close_raw"])
        d1_suspended = _as_bool(d1_cache.get("is_suspended", True))
        d1_close = (
            raw_close * factor
            if not d1_suspended and np.isfinite(raw_close) and np.isfinite(factor)
            else np.nan
        )
        row["price_d1_1030_close"] = float(d1_close)

        position = positions.get(d1)
        for horizon, day_number in enumerate((2, 3, 4), start=1):
            target_date = (
                calendar[position + horizon]
                if position is not None and position + horizon < len(calendar)
                else None
            )
            target = _cache_row(prices, code, target_date) if target_date is not None else {}
            suspended = _as_bool(target.get("is_suspended", True))
            open_price = np.nan if suspended else _positive_or_nan(target.get("open_adj", np.nan))
            close_price = np.nan if suspended else _positive_or_nan(target.get("close_adj", np.nan))
            if suspended:
                vwap_price = np.nan
            elif vwap_source == "rqdata":
                vwap_price = _positive_or_nan(target.get("vwap_adj", np.nan))
            else:
                raw_vwap = _positive_or_nan(vwap_index.get((code, target_date), np.nan))
                target_factor = _positive_or_nan(target.get("adjustment_factor", np.nan))
                vwap_price = (
                    raw_vwap * target_factor
                    if np.isfinite(raw_vwap) and np.isfinite(target_factor)
                    else np.nan
                )
            row[f"price_d{day_number}_open"] = float(open_price)
            row[f"price_d{day_number}_close"] = float(close_price)
            row[f"price_d{day_number}_vwap"] = float(vwap_price)

        for day_number in (2, 3, 4):
            for price_name in ("open", "close", "vwap"):
                target = row[f"price_d{day_number}_{price_name}"]
                label = f"ret_d{day_number}_{price_name}_from_d1_1030_close"
                row[label] = (
                    float(target / d1_close - 1.0)
                    if np.isfinite(d1_close) and d1_close > 0 and np.isfinite(target)
                    else np.nan
                )
        rows.append(row)

    ordered = ["code", "date", *FORMAL_PRICE_COLUMNS, *FORMAL_RETURN_COLUMNS]
    return pd.DataFrame(rows, columns=ordered)


def _cache_row(
    indexed: pd.DataFrame,
    code: str,
    date: pd.Timestamp | None,
) -> dict[str, object]:
    if date is None or (code, date) not in indexed.index:
        return {}
    value = indexed.loc[(code, date)]
    if isinstance(value, pd.DataFrame):
        raise ValueError(f"duplicate price cache key: {(code, date)}")
    return value.to_dict()


def _deduplicate_trades(trades: pd.DataFrame) -> pd.DataFrame:
    identity = [column for column in ("channel_no", "seq") if column in trades]
    if len(identity) == 2:
        return trades.drop_duplicates(identity, keep="last").copy()
    available = [
        column
        for column in ("data_time", "price", "qty", "bid_id", "ask_id")
        if column in trades
    ]
    return trades.drop_duplicates(available, keep="last").copy() if available else trades.copy()


def _positive_or_nan(value: object) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float("nan")
    return number if np.isfinite(number) and number > 0 else float("nan")


def _as_bool(value: object) -> bool:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return False
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"", "0", "false", "f", "no", "n"}:
            return False
        if normalized in {"1", "true", "t", "yes", "y"}:
            return True
    return bool(value)


def _date(value: object) -> pd.Timestamp:
    parsed = pd.Timestamp(value)
    if parsed.tzinfo is not None:
        parsed = parsed.tz_localize(None)
    return parsed.normalize()


def _require_columns(frame: pd.DataFrame, required: Sequence[str] | set[str], label: str) -> None:
    missing = sorted(set(required).difference(frame.columns))
    if missing:
        raise ValueError(f"{label} missing columns: {missing}")
