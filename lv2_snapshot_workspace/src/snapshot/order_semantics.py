"""Explicit order-flow semantics carried from tables through event replay."""
from __future__ import annotations

import pandas as pd

SEMANTICS_KEY = "order_flow_semantics"
SSE_ADAPTED = "sse-visible-v1"


def is_adapted_frame(frame: pd.DataFrame) -> bool:
    if SEMANTICS_KEY in frame and not frame.empty:
        values = frame[SEMANTICS_KEY]
        if not values.eq(SSE_ADAPTED).all():
            raise ValueError("mixed or unknown order-flow semantics in one stock-day")
        return True
    value = frame.attrs.get(SEMANTICS_KEY)
    if value is not None and value != SSE_ADAPTED:
        raise ValueError(f"unknown order-flow semantics: {value!r}")
    return value == SSE_ADAPTED


def is_native_sse_frame(frame: pd.DataFrame) -> bool:
    return (not frame.empty and not is_adapted_frame(frame)
            and frame['code'].astype(str).str.split('.').str[0].str.startswith('6').any())


def table_semantics(*frames: pd.DataFrame) -> str | None:
    marked = [is_adapted_frame(f) for f in frames]
    if any(marked) and not all(marked):
        raise ValueError("all three adapter tables must carry the same order-flow semantics")
    return SSE_ADAPTED if all(marked) else None


def carry_order_semantics(source: pd.DataFrame, target: pd.DataFrame) -> pd.DataFrame:
    if is_adapted_frame(source):
        target.attrs[SEMANTICS_KEY] = SSE_ADAPTED
    return target
