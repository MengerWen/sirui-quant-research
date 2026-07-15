from __future__ import annotations

from pathlib import Path
from typing import Literal

import pandas as pd

from .paths import ensure_snapshot_on_path


EventKind = Literal["order", "trade", "cancel"]


def normalize_code(code: str) -> str:
    text = str(code).strip().upper()
    if text.endswith((".SZ", ".XSHE", ".SH", ".XSHG")):
        text = text.split(".", 1)[0]
    return text


def is_sz_code(code: str) -> bool:
    code6 = normalize_code(code)
    return code6.startswith(("0", "3"))


def standardize_events(events: pd.DataFrame) -> pd.DataFrame:
    """Return a lowlat-standard event frame while accepting snapshot names."""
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
    tod = values.dt.strftime("%H:%M:%S.%f")
    cont = (
        ((tod >= "09:30:00.000000") & (tod <= "11:30:00.000000"))
        | ((tod >= "13:00:00.000000") & (tod < "14:57:00.000000"))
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
    )


def events_from_tables(
    order: pd.DataFrame,
    trade: pd.DataFrame,
    cancel: pd.DataFrame,
    *,
    price_scale: int = 10000,
    continuous_only: bool = True,
) -> pd.DataFrame:
    """Create lowlat events from an already-loaded in-memory day slice."""
    ensure_snapshot_on_path()
    from snapshot.events import build_event_stream

    events = build_event_stream(order, trade, cancel, price_scale=price_scale)
    events = standardize_events(events)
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
