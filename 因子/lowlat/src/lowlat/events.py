from __future__ import annotations

from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

from .paths import ensure_snapshot_on_path


EventKind = Literal["order", "trade", "cancel"]
VENDOR_AGGRESSOR_SIDE_COLUMN = "vendor_aggressor_side_raw"
VENDOR_CANCEL_SIDE_COLUMN = "vendor_cancel_side_raw"
VENDOR_SIDE_COLUMNS = (
    VENDOR_AGGRESSOR_SIDE_COLUMN,
    VENDOR_CANCEL_SIDE_COLUMN,
)


def normalize_code(code: str) -> str:
    text = str(code).strip().upper()
    if text.endswith((".SZ", ".XSHE", ".SH", ".XSHG")):
        text = text.split(".", 1)[0]
    return text


def is_sz_code(code: str) -> bool:
    code6 = normalize_code(code)
    return code6.startswith(("0", "3"))


def standardize_events(
    events: pd.DataFrame,
    *,
    passthrough_vendor_side: bool = False,
) -> pd.DataFrame:
    """Return a lowlat-standard event frame while accepting snapshot names.

    Vendor trade/cancel directions are diagnostic-only and require an explicit
    opt-in.  The default drops those columns so historical callers keep their
    established schema and cannot accidentally treat vendor annotations as
    order direction or a scoring input.
    """
    out = events.copy()
    if "etype" not in out.columns and "evtype" in out.columns:
        out = out.rename(columns={"evtype": "etype"})
    if "price_tick" not in out.columns and "price_i" in out.columns:
        out = out.rename(columns={"price_i": "price_tick"})
    required = {
        "channel_no",
        "seq",
        "ts",
        "etype",
        "code",
        "side",
        "price_tick",
        "qty",
        "order_id",
        "bid_id",
        "ask_id",
        "ord_type",
    }
    missing = required.difference(out.columns)
    if missing:
        raise ValueError(f"events missing required columns: {sorted(missing)}")
    out["etype"] = out["etype"].astype(str)
    out["code"] = _normalize_string_dictionary(out["code"], lambda values: values.map(normalize_code))
    out["side"] = _normalize_string_dictionary(out["side"], lambda values: values.fillna("").astype(str).str.upper())
    out["ord_type"] = _normalize_string_dictionary(out["ord_type"], lambda values: values.fillna("").astype(str).str.upper().str[:1])
    if passthrough_vendor_side:
        _normalize_vendor_side_columns(out)
    else:
        out = out.drop(columns=list(VENDOR_SIDE_COLUMNS), errors="ignore")
    for col in ["channel_no", "seq", "qty", "price_tick", "order_id", "bid_id", "ask_id"]:
        if out[col].dtype != np.dtype("int64"):
            out[col] = pd.to_numeric(out[col], errors="coerce").fillna(0).astype("int64")
    if not pd.api.types.is_datetime64_any_dtype(out["ts"].dtype):
        out["ts"] = pd.to_datetime(out["ts"])
    if "phase" not in out.columns:
        out["phase"] = classify_phase(out["ts"])
    channel = out["channel_no"].to_numpy(copy=False)
    sequence = out["seq"].to_numpy(copy=False)
    ordered = np.all((channel[1:] > channel[:-1])
        | ((channel[1:] == channel[:-1]) & (sequence[1:] >= sequence[:-1])))
    if not ordered:
        out = out.sort_values(["channel_no", "seq"], kind="mergesort")
    out.index = pd.RangeIndex(len(out))
    out["event_pos"] = np.arange(len(out), dtype=np.int64)
    return out


def _normalize_string_dictionary(series: pd.Series, normalize) -> pd.Series:
    # 字典键必须全为原生字符串；1/True及不同缺失标记保留逐值转换规则。
    if len(series) < 1024:
        return normalize(series)
    if isinstance(series.dtype, pd.StringDtype):
        if series.hasnans:
            return normalize(series)
        codes, unique = pd.factorize(series, sort=False)
    elif series.dtype == object:
        try:
            codes, unique = pd.factorize(series, sort=False)
        except TypeError:
            return normalize(series)
        if np.any(codes < 0) or any(not isinstance(value, str) for value in unique):
            return normalize(series)
    else:
        return normalize(series)
    dictionary = normalize(pd.Series(unique, name=series.name))
    return pd.Series(dictionary.array.take(codes), index=series.index, name=series.name)


def classify_phase(ts: pd.Series) -> pd.Series:
    values = ts if pd.api.types.is_datetime64_any_dtype(ts.dtype) else pd.to_datetime(ts)
    # Match strftime's local wall clock and microsecond truncation, including
    # the inclusive morning endpoint; nanoseconds below one microsecond stay
    # in the same classification bucket.
    tod = (
        ((values.dt.hour.astype("float64") * 60 + values.dt.minute) * 60 + values.dt.second)
        * 1_000_000 + values.dt.microsecond
    )
    cont = (
        ((tod >= 34_200_000_000) & (tod <= 41_400_000_000))
        | ((tod >= 46_800_000_000) & (tod < 53_820_000_000))
    )
    return pd.Series(pd.NA, index=values.index, dtype="object").mask(cont, "cont")


def filter_continuous(events: pd.DataFrame) -> pd.DataFrame:
    out = standardize_events(events)
    return out[out["phase"] == "cont"].reset_index(drop=True)


def load_day_tables(
    code: str,
    date: str,
    *,
    snapshot_src: str | Path | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    if not is_sz_code(code):
        raise ValueError(f"HS3 first stage only supports SZSE 0/3 codes, got {code!r}")
    if snapshot_src is not None:
        ensure_snapshot_on_path(snapshot_src)
    else:
        ensure_snapshot_on_path()
    from snapshot.snapshot import read_snapshot_source_tables

    return read_snapshot_source_tables(date, normalize_code(code))


def load_day_events(
    code: str,
    date: str,
    *,
    price_scale: int = 10000,
    continuous_only: bool = True,
    passthrough_vendor_side: bool = False,
    snapshot_src: str | Path | None = None,
) -> pd.DataFrame:
    """Single-stock debug loader; batch paths must pass preloaded tables."""
    if snapshot_src is not None:
        ensure_snapshot_on_path(snapshot_src)
    else:
        ensure_snapshot_on_path()
    order, trade, cancel = load_day_tables(
        code,
        date,
        snapshot_src=snapshot_src,
    )
    return events_from_tables(
        order,
        trade,
        cancel,
        price_scale=price_scale,
        continuous_only=continuous_only,
        passthrough_vendor_side=passthrough_vendor_side,
    )


def events_from_tables(
    order: pd.DataFrame,
    trade: pd.DataFrame,
    cancel: pd.DataFrame,
    *,
    price_scale: int = 10000,
    continuous_only: bool = True,
    passthrough_vendor_side: bool = False,
) -> pd.DataFrame:
    """Create lowlat events from an already-loaded in-memory day slice."""
    ensure_snapshot_on_path()
    from snapshot.events import build_event_stream

    events = build_event_stream(order, trade, cancel, price_scale=price_scale)
    if passthrough_vendor_side:
        events[VENDOR_AGGRESSOR_SIDE_COLUMN] = _vendor_side_for_events(
            events,
            trade,
            event_kind="trade",
        )
        events[VENDOR_CANCEL_SIDE_COLUMN] = _vendor_side_for_events(
            events,
            cancel,
            event_kind="cancel",
        )
    events = standardize_events(
        events,
        passthrough_vendor_side=passthrough_vendor_side,
    )
    if continuous_only:
        events = events[events["phase"] == "cont"].reset_index(drop=True)
        events["event_pos"] = range(len(events))
    return events


def write_parquet(df: pd.DataFrame, path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    out.attrs = {}
    out.to_parquet(path, index=False)


def _normalize_vendor_side_columns(events: pd.DataFrame) -> None:
    kinds = {
        VENDOR_AGGRESSOR_SIDE_COLUMN: "trade",
        VENDOR_CANCEL_SIDE_COLUMN: "cancel",
    }
    for column, event_kind in kinds.items():
        if column not in events.columns:
            events[column] = pd.Series(pd.NA, index=events.index, dtype="object")
        elif events[column].dtype==object and len(events)>=1024:
            present=events[column].notna()
            normalized=pd.Series(pd.NA,index=events.index,dtype=object)
            if present.any():
                values=_normalize_string_dictionary(events.loc[present,column],
                    lambda values:values.map(_normalize_vendor_side_value))
                normalized.loc[present]=values.to_numpy()
            events[column]=normalized
        else:
            events[column] = events[column].map(_normalize_vendor_side_value)
        events[column] = events[column].where(events["etype"].eq(event_kind), pd.NA)


def _vendor_side_for_events(
    events: pd.DataFrame,
    source: pd.DataFrame,
    *,
    event_kind: EventKind,
) -> pd.Series:
    if "side" not in source.columns:
        return pd.Series(pd.NA, index=events.index, dtype="object")
    required = {"code", "channel_no", "seq", "side"}
    missing = sorted(required - set(source.columns))
    if missing:
        raise ValueError(f"{event_kind} rows missing vendor-side keys: {missing}")

    source_codes = _normalize_string_dictionary(source["code"],
        lambda values: values.map(lambda value: normalize_code(_decode_scalar(value))))
    lookup = pd.MultiIndex.from_arrays([source_codes,
        _integer_key_values(source["channel_no"]), _integer_key_values(source["seq"])])
    duplicate = lookup.duplicated()
    if duplicate.any():
        key = lookup[np.flatnonzero(duplicate)[0]]
        raise ValueError(f"duplicate {event_kind} vendor-side key: {key}")
    selected = np.flatnonzero(events["evtype"].astype(str).eq(event_kind).to_numpy())
    event_codes = _normalize_string_dictionary(events["code"].iloc[selected],
        lambda values: values.map(lambda value: normalize_code(str(value))))
    keys = pd.MultiIndex.from_arrays([event_codes,
        _integer_key_values(events["channel_no"].iloc[selected]),
        _integer_key_values(events["seq"].iloc[selected])])
    locations = lookup.get_indexer(keys)
    values = np.full(len(events), pd.NA, dtype=object)
    present = locations >= 0
    values[selected[present]] = source["side"].to_numpy(dtype=object, copy=False)[locations[present]]
    return pd.Series(values, index=events.index, dtype="object")


def _integer_key_values(series: pd.Series) -> pd.Series:
    return series if series.dtype == np.dtype("int64") else series.map(int)


def _normalize_vendor_side_value(value: object) -> object:
    if value is None or pd.isna(value):
        return pd.NA
    text = _decode_scalar(value).strip().upper()
    return text if text else pd.NA


def _decode_scalar(value: object) -> str:
    if isinstance(value, (bytes, bytearray)):
        return value.decode("ascii", errors="ignore")
    return str(value)
