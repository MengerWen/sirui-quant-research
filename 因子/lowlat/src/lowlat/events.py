from __future__ import annotations

from pathlib import Path
from typing import Literal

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
    out["code"] = out["code"].map(normalize_code)
    out["side"] = out["side"].fillna("").astype(str).str.upper()
    out["ord_type"] = out["ord_type"].fillna("").astype(str).str.upper().str[:1]
    if passthrough_vendor_side:
        _normalize_vendor_side_columns(out)
    else:
        out = out.drop(columns=list(VENDOR_SIDE_COLUMNS), errors="ignore")
    for col in ["channel_no", "seq", "qty", "price_tick", "order_id", "bid_id", "ask_id"]:
        out[col] = pd.to_numeric(out[col], errors="coerce").fillna(0).astype("int64")
    out["ts"] = pd.to_datetime(out["ts"])
    if "phase" not in out.columns:
        out["phase"] = classify_phase(out["ts"])
    out = out.sort_values(["channel_no", "seq"], kind="mergesort").reset_index(drop=True)
    out["event_pos"] = range(len(out))
    return out


def classify_phase(ts: pd.Series) -> pd.Series:
    values = pd.to_datetime(ts)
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
    from snapshot.io import read_day_code

    return read_day_code(date, normalize_code(code))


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

    lookup: dict[tuple[str, int, int], object] = {}
    for row in source.loc[:, ["code", "channel_no", "seq", "side"]].itertuples(
        index=False
    ):
        key = (
            normalize_code(_decode_scalar(row.code)),
            int(row.channel_no),
            int(row.seq),
        )
        if key in lookup:
            raise ValueError(f"duplicate {event_kind} vendor-side key: {key}")
        lookup[key] = row.side

    values: list[object] = []
    for row in events.loc[:, ["evtype", "code", "channel_no", "seq"]].itertuples(
        index=False
    ):
        if str(row.evtype) != event_kind:
            values.append(pd.NA)
            continue
        key = (normalize_code(str(row.code)), int(row.channel_no), int(row.seq))
        values.append(lookup.get(key, pd.NA))
    return pd.Series(values, index=events.index, dtype="object")


def _normalize_vendor_side_value(value: object) -> object:
    if value is None or pd.isna(value):
        return pd.NA
    text = _decode_scalar(value).strip().upper()
    return text if text else pd.NA


def _decode_scalar(value: object) -> str:
    if isinstance(value, (bytes, bytearray)):
        return value.decode("ascii", errors="ignore")
    return str(value)
