from __future__ import annotations

import sys
from pathlib import Path
from typing import Literal

import pandas as pd
import pyarrow.parquet as pq


TABLE_COLUMNS = {
    "order": ["seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side", "order_id", "ord_type"],
    "trade": ["seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "bid_id", "ask_id"],
    "cancel": ["seq", "channel_no", "code", "qty", "data_time", "received_time", "order_id"],
}


def add_snapshot_engine_path(snapshot_engine_root: str | Path) -> None:
    src = Path(snapshot_engine_root).resolve() / "src"
    if not src.exists():
        raise FileNotFoundError(f"snapshot engine src not found: {src}")
    text = str(src)
    if text not in sys.path:
        sys.path.insert(0, text)


def table_path(raw_root: str | Path, date: str, table: Literal["order", "trade", "cancel"]) -> Path:
    return Path(raw_root) / "data" / "parquet_by_day" / str(date) / f"{table}.parquet"


def read_table_for_code(
    raw_root: str | Path,
    date: str,
    table: Literal["order", "trade", "cancel"],
    code: str,
) -> pd.DataFrame:
    path = table_path(raw_root, date, table)
    if not path.exists():
        raise FileNotFoundError(path)
    filters = [("code", "==", str(code).zfill(6).encode("ascii"))]
    return pq.read_table(path, columns=TABLE_COLUMNS[table], filters=filters).to_pandas()


def read_day_code(raw_root: str | Path, date: str, code: str) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    return (
        read_table_for_code(raw_root, date, "order", code),
        read_table_for_code(raw_root, date, "trade", code),
        read_table_for_code(raw_root, date, "cancel", code),
    )


def build_event_stream(
    raw_root: str | Path,
    snapshot_engine_root: str | Path,
    date: str,
    code: str,
    *,
    price_scale: int = 10000,
) -> pd.DataFrame:
    add_snapshot_engine_path(snapshot_engine_root)
    from snapshot.events import build_event_stream as snapshot_build_event_stream

    order, trade, cancel = read_day_code(raw_root, date, code)
    return snapshot_build_event_stream(order, trade, cancel, price_scale=price_scale)


def audit_order_types(raw_root: str | Path, date: str, code: str) -> dict[str, object]:
    order = read_table_for_code(raw_root, date, "order", code)
    ord_type = order["ord_type"].map(_decode)
    price0 = pd.to_numeric(order["price"], errors="coerce").eq(0)
    counts = ord_type.value_counts(dropna=False).to_dict()
    return {
        "date": str(date),
        "code": str(code).zfill(6),
        "n_orders": int(len(order)),
        "ord_type_counts": {str(k): int(v) for k, v in counts.items()},
        "price0_mean": float(price0.mean()) if len(order) else 0.0,
    }


def _decode(value: object) -> str:
    if isinstance(value, (bytes, bytearray)):
        return value.decode("ascii", errors="ignore")
    return str(value)
