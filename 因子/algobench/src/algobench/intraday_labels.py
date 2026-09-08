"""Pure, parameterized trade-price primitives for intraday return labels."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

from .formal_evaluation_specs import IntradayLabelSpec


@dataclass(frozen=True)
class TradePricePrimitive:
    """One raw price and the complete audit of rows used to derive it."""

    price: float
    valid_trade_count: int
    valid_qty: float
    audit: Mapping[str, int | float]

    def __post_init__(self) -> None:
        object.__setattr__(self, "price", float(self.price))
        object.__setattr__(self, "valid_trade_count", int(self.valid_trade_count))
        object.__setattr__(self, "valid_qty", float(self.valid_qty))
        object.__setattr__(self, "audit", MappingProxyType(dict(self.audit)))


def extract_last_valid_trade_before(
    trades: pd.DataFrame,
    date: object,
    cutoff: time | str,
    *,
    return_audit: bool = False,
) -> float | TradePricePrimitive:
    """Return the last positive finite trade strictly before ``cutoff``.

    Naive timestamps are interpreted as Shanghai exchange-local wall time.
    Timezone-aware timestamps are converted to Asia/Shanghai before comparison.
    """

    cutoff_time = _wall_time(cutoff, "cutoff")
    work, common = _prepare_trades(trades, date)
    primitive = _extract_last_valid_trade_before_prepared(
        work, common, cutoff_time
    )
    return primitive if return_audit else primitive.price


def _extract_last_valid_trade_before_prepared(
    work: pd.DataFrame,
    common: Mapping[str, object],
    cutoff_time: time,
) -> TradePricePrimitive:
    cutoff_at = common["day"] + _time_delta(cutoff_time)
    valid_base = common["valid_base"]
    same_day = common["same_day"]
    timestamps = work["data_time"]
    valid = valid_base & same_day & timestamps.lt(cutoff_at)
    selected = work.loc[valid].sort_values(
        _sort_columns(work), kind="mergesort"
    )
    price = float("nan") if selected.empty else float(selected.iloc[-1]["price"])
    valid_qty = float(selected["qty"].sum()) if not selected.empty else 0.0
    audit = {
        **common["audit"],
        "anchor_valid_trade_count": int(valid.sum()),
        "anchor_valid_qty": valid_qty,
        "anchor_before_cutoff_count": int((same_day & timestamps.lt(cutoff_at)).sum()),
        "anchor_at_cutoff_count": int((same_day & timestamps.eq(cutoff_at)).sum()),
        "anchor_after_cutoff_count": int((same_day & timestamps.gt(cutoff_at)).sum()),
    }
    return TradePricePrimitive(
        price=price,
        valid_trade_count=int(valid.sum()),
        valid_qty=valid_qty,
        audit=audit,
    )


def aggregate_trade_vwap(
    trades: pd.DataFrame,
    date: object,
    start_inclusive: time | str,
    end_exclusive: time | str,
    *,
    return_audit: bool = False,
) -> float | TradePricePrimitive:
    """Return positive finite quantity-weighted VWAP inside ``[start, end)``."""

    start_time = _wall_time(start_inclusive, "start_inclusive")
    end_time = _wall_time(end_exclusive, "end_exclusive")
    if not start_time < end_time:
        raise ValueError("start_inclusive must precede end_exclusive")
    work, common = _prepare_trades(trades, date)
    primitive = _aggregate_trade_vwap_prepared(
        work, common, start_time, end_time
    )
    return primitive if return_audit else primitive.price


def _aggregate_trade_vwap_prepared(
    work: pd.DataFrame,
    common: Mapping[str, object],
    start_time: time,
    end_time: time,
) -> TradePricePrimitive:
    start_at = common["day"] + _time_delta(start_time)
    end_at = common["day"] + _time_delta(end_time)
    valid_base = common["valid_base"]
    same_day = common["same_day"]
    timestamps = work["data_time"]
    in_window = same_day & timestamps.ge(start_at) & timestamps.lt(end_at)
    valid = valid_base & in_window
    valid_qty = float(work.loc[valid, "qty"].sum()) if valid.any() else 0.0
    if not np.isfinite(valid_qty) or valid_qty <= 0:
        price = float("nan")
    else:
        notional = float(
            (work.loc[valid, "price"] * work.loc[valid, "qty"]).sum()
        )
        price = notional / valid_qty if np.isfinite(notional) else float("nan")
    audit = {
        **common["audit"],
        "target_valid_trade_count": int(valid.sum()),
        "target_valid_qty": valid_qty,
        "target_before_start_count": int((same_day & timestamps.lt(start_at)).sum()),
        "target_at_start_count": int((same_day & timestamps.eq(start_at)).sum()),
        "target_inside_window_count": int(in_window.sum()),
        "target_at_end_count": int((same_day & timestamps.eq(end_at)).sum()),
        "target_after_end_count": int((same_day & timestamps.gt(end_at)).sum()),
    }
    return TradePricePrimitive(
        price=price,
        valid_trade_count=int(valid.sum()),
        valid_qty=valid_qty,
        audit=audit,
    )


def build_intraday_price_primitives(
    trades: pd.DataFrame,
    date: object,
    spec: IntradayLabelSpec,
) -> dict[str, object]:
    """Build the two raw prices and flattened audit payload for one stock-day."""

    _require_spec(spec)
    work, common = _prepare_trades(trades, date)
    anchor = _extract_last_valid_trade_before_prepared(
        work,
        common,
        _wall_time(spec.anchor_time, "cutoff"),
    )
    start_time = _wall_time(
        spec.target_start_inclusive, "start_inclusive"
    )
    end_time = _wall_time(
        spec.target_end_exclusive, "end_exclusive"
    )
    if not start_time < end_time:
        raise ValueError("start_inclusive must precede end_exclusive")
    target = _aggregate_trade_vwap_prepared(
        work,
        common,
        start_time,
        end_time,
    )
    return {
        spec.price_columns[0]: anchor.price,
        spec.price_columns[1]: target.price,
        "anchor_valid_trade_count": anchor.valid_trade_count,
        "target_valid_trade_count": target.valid_trade_count,
        "target_valid_qty": target.valid_qty,
        "boundary_audit": {
            "anchor": dict(anchor.audit),
            "target": dict(target.audit),
        },
    }


def assemble_intraday_labels(
    price_primitives: pd.DataFrame | Mapping[str, object] | Sequence[Mapping[str, object]],
    spec: IntradayLabelSpec,
) -> pd.DataFrame:
    """Assemble one configured intraday return per unique stock-day key."""

    _require_spec(spec)
    if isinstance(price_primitives, pd.DataFrame):
        frame = price_primitives.copy()
    elif isinstance(price_primitives, Mapping):
        frame = pd.DataFrame([dict(price_primitives)])
    else:
        frame = pd.DataFrame([dict(value) for value in price_primitives])
    required = {"code", "date", *spec.price_columns}
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise ValueError(f"intraday price primitives missing columns: {missing}")
    if frame[["code", "date"]].isna().any(axis=None):
        raise ValueError("intraday price primitives contain missing code/date keys")
    frame["code"] = frame["code"].astype(str)
    frame["date"] = frame["date"].map(_date_text)
    if frame["date"].eq("").any():
        raise ValueError("intraday price primitives contain invalid dates")
    if frame.duplicated(["code", "date"]).any():
        raise ValueError("intraday price primitives contain duplicate code-date keys")
    for column in spec.price_columns:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
        frame.loc[
            ~frame[column].gt(0) | ~np.isfinite(frame[column]), column
        ] = np.nan
    anchor = frame[spec.price_columns[0]]
    target = frame[spec.price_columns[1]]
    valid = anchor.gt(0) & target.gt(0) & np.isfinite(anchor) & np.isfinite(target)
    frame[spec.return_columns[0]] = np.where(
        valid,
        target / anchor - 1.0,
        np.nan,
    )
    ordered = ["code", "date", *spec.price_columns, *spec.return_columns]
    return frame.loc[:, ordered].sort_values(
        ["date", "code"], kind="mergesort"
    ).reset_index(drop=True)


def _prepare_trades(
    trades: pd.DataFrame,
    date: object,
) -> tuple[pd.DataFrame, dict[str, object]]:
    if not isinstance(trades, pd.DataFrame):
        raise TypeError("trades must be a pandas DataFrame")
    missing = sorted({"data_time", "price", "qty"}.difference(trades.columns))
    if missing:
        raise ValueError(f"trade frame missing columns: {missing}")
    input_count = int(len(trades))
    identity = [column for column in ("channel_no", "seq") if column in trades]
    if len(identity) == 2:
        work = trades.drop_duplicates(identity, keep="last").copy()
    else:
        fallback = [
            column
            for column in ("data_time", "price", "qty", "bid_id", "ask_id")
            if column in trades
        ]
        work = (
            trades.drop_duplicates(fallback, keep="last").copy()
            if fallback
            else trades.copy()
        )
    work["data_time"] = _normalize_shanghai_timestamp_series(
        work["data_time"]
    )
    work["price"] = pd.to_numeric(work["price"], errors="coerce")
    work["qty"] = pd.to_numeric(work["qty"], errors="coerce")
    timestamps = work["data_time"]
    day = _day_timestamp(date)
    same_day = timestamps.notna() & timestamps.dt.normalize().eq(day)
    finite_price = np.isfinite(work["price"])
    finite_qty = np.isfinite(work["qty"])
    valid_base = (
        timestamps.notna()
        & work["price"].gt(0)
        & work["qty"].gt(0)
        & finite_price
        & finite_qty
    )
    audit = {
        "input_trade_count": input_count,
        "unique_trade_count": int(len(work)),
        "duplicate_trade_count": input_count - int(len(work)),
        "invalid_timestamp_count": int(timestamps.isna().sum()),
        "invalid_price_or_qty_count": int((timestamps.notna() & ~valid_base).sum()),
        "other_date_count": int((timestamps.notna() & ~same_day).sum()),
    }
    return work, {
        "day": day,
        "same_day": same_day,
        "valid_base": valid_base,
        "audit": audit,
    }


def _normalize_shanghai_timestamp_series(
    values: pd.Series,
) -> pd.Series:
    """Use the native datetime64 path before the mixed-object fallback."""

    if isinstance(values.dtype, pd.DatetimeTZDtype):
        normalized = (
            pd.to_datetime(values, errors="coerce")
            .dt.tz_convert("Asia/Shanghai")
            .dt.tz_localize(None)
        )
    elif pd.api.types.is_datetime64_dtype(values.dtype):
        normalized = pd.to_datetime(values, errors="coerce")
    else:
        normalized = pd.to_datetime(
            values.map(_shanghai_wall_timestamp), errors="coerce",
        )
    # Label timestamp validity is independent of pandas' inferred time unit.
    in_ns_range = normalized.between(pd.Timestamp.min, pd.Timestamp.max)
    return normalized.where(in_ns_range).astype("datetime64[ns]")


def _shanghai_wall_timestamp(value: object) -> pd.Timestamp:
    try:
        parsed = pd.Timestamp(value)
    except (TypeError, ValueError):
        return pd.NaT
    if pd.isna(parsed):
        return pd.NaT
    if parsed.tzinfo is not None:
        parsed = parsed.tz_convert("Asia/Shanghai").tz_localize(None)
    return parsed


def _day_timestamp(value: object) -> pd.Timestamp:
    parsed = _shanghai_wall_timestamp(value)
    if pd.isna(parsed):
        raise ValueError(f"invalid date: {value!r}")
    return parsed.normalize()


def _date_text(value: object) -> str:
    try:
        return _day_timestamp(value).date().isoformat()
    except ValueError:
        return ""


def _wall_time(value: time | str, label: str) -> time:
    if isinstance(value, time):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = time.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{label} must be an ISO wall time: {value!r}") from exc
    else:
        raise TypeError(f"{label} must be datetime.time or an ISO wall time")
    if parsed.tzinfo is not None:
        raise ValueError(f"{label} must be timezone-naive Shanghai wall time")
    return parsed


def _time_delta(value: time) -> pd.Timedelta:
    return pd.Timedelta(
        hours=value.hour,
        minutes=value.minute,
        seconds=value.second,
        microseconds=value.microsecond,
    )


def _sort_columns(frame: pd.DataFrame) -> list[str]:
    return [
        column
        for column in ("data_time", "channel_no", "seq")
        if column in frame.columns
    ]


def _require_spec(spec: IntradayLabelSpec) -> None:
    if not isinstance(spec, IntradayLabelSpec):
        raise TypeError("spec must be an IntradayLabelSpec")
    if len(spec.price_columns) != 2 or len(spec.return_columns) != 1:
        raise ValueError(
            "intraday trade VWAP labels require exactly two prices and one return"
        )


__all__ = [
    "TradePricePrimitive",
    "aggregate_trade_vwap",
    "assemble_intraday_labels",
    "build_intraday_price_primitives",
    "extract_last_valid_trade_before",
]
