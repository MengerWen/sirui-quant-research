from __future__ import annotations

import sys
from pathlib import Path
from typing import Sequence

import pandas as pd


def add_snapshot_engine_path(snapshot_engine_root: str | Path) -> None:
    src = Path(snapshot_engine_root).resolve() / "src"
    if not src.exists():
        raise FileNotFoundError(f"snapshot engine src not found: {src}")
    text = str(src)
    if text not in sys.path:
        sys.path.insert(0, text)


def load_raw_day_slice(
    snapshot_engine_root: str | Path,
    date: str,
    codes: Sequence[str] | None,
):
    """Load one logical day at the orchestration boundary."""
    add_snapshot_engine_path(snapshot_engine_root)
    from snapshot.query_plan import QueryPlan, load_raw_day

    normalized = None if codes is None else [str(code).zfill(6) for code in codes]
    return load_raw_day(QueryPlan.create(date, normalized))


def build_event_stream(
    snapshot_engine_root: str | Path,
    order: pd.DataFrame,
    trade: pd.DataFrame,
    cancel: pd.DataFrame,
    *,
    price_scale: int = 10000,
) -> pd.DataFrame:
    """Build events from already-loaded in-memory tables."""
    add_snapshot_engine_path(snapshot_engine_root)
    from snapshot.events import build_event_stream as snapshot_build_event_stream

    return snapshot_build_event_stream(order, trade, cancel, price_scale=price_scale)


def audit_order_types(order: pd.DataFrame, date: str, code: str) -> dict[str, object]:
    """Audit order types without issuing another database query."""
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
