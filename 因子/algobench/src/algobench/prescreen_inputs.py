"""Shared frozen Open5m input contract without unrelated prescreen consumers."""
from __future__ import annotations
from pathlib import Path
from typing import Mapping, Sequence
import numpy as np
import pandas as pd
from .event_windows import CanonicalEventBlock, CanonicalEventArrays
from snapshot.query_plan import QueryPlan

REPO_ROOT = Path(__file__).resolve().parents[4]

PRESCREEN_QUERY_COLUMNS = {
    "order": (
        "seq", "channel_no", "code", "qty", "price", "data_time",
        "side", "order_id", "ord_type",
    ),
    "trade": (
        "seq", "channel_no", "code", "qty", "price", "data_time",
        "bid_id", "ask_id",
    ),
    "cancel": (
        "seq", "channel_no", "code", "qty", "data_time", "order_id",
    ),
}


def build_prescreen_query_plan(
    *,
    day: str,
    codes: Sequence[str],
    table_parallelism: int,
    stream_query_shards_by_table: Mapping[str, int] | None = None,
) -> QueryPlan:
    universe = tuple(str(code) for code in codes)
    if not universe or any(
        len(code) != 6 or code[0] not in {"0", "3"} for code in universe
    ):
        raise ValueError("prescreen query requires a non-empty SZSE 0/3 universe")
    return QueryPlan.create(
        day,
        universe,
        tables=("order", "trade", "cancel"),
        data_time_upper_bound=f"{day} 09:35:00",
        columns_by_table=PRESCREEN_QUERY_COLUMNS,
        table_parallelism=int(table_parallelism),
        order_by_code_only=True,
        stream_query_shards_by_table=stream_query_shards_by_table,
    )


def _load_day_universe(day: str) -> tuple[str, ...]:
    from .config import load_config
    from .formal_reference import load_formal_universe
    config = load_config(
        REPO_ROOT
        / "因子/algobench/configs/open5m_count_proxy_factor_matrix_v2.yaml"
    )
    universe = load_formal_universe(config, [day])
    codes = tuple(sorted(universe["code"].astype(str).unique()))
    if not codes:
        raise ValueError("frozen formal SZSE universe is empty")
    return codes


def _canonical_prescreen_channel_block(
    events: pd.DataFrame,
    *,
    window_spec: object,
    compact: bool = False,
) -> CanonicalEventBlock:
    """Create the frozen Open5m block without re-standardizing typed rows."""

    if events.empty:
        raise ValueError("prescreen channel block must not be empty")
    start_time = getattr(window_spec, "evidence_start", None)
    end_time = getattr(window_spec, "evidence_end_exclusive", None)
    if (
        start_time is None
        or end_time is None
        or start_time.isoformat() != "09:30:00"
        or end_time.isoformat() != "09:35:00"
    ):
        raise ValueError("prescreen channel block requires the frozen Open5m window")
    frame = events.rename(
        columns={"evtype": "etype", "price_i": "price_tick"}, copy=False
    ).copy(deep=False)
    channels = frame["channel_no"].to_numpy(dtype=np.int64, copy=False)
    if np.any(channels != channels[0]):
        raise ValueError("prescreen channel block requires one channel")
    sequences = frame["seq"].to_numpy(dtype=np.int64, copy=False)
    if len(sequences) > 1 and np.any(sequences[1:] < sequences[:-1]):
        raise ValueError("prescreen channel rows must be ordered by seq")
    codes = frame["code"].astype("string")
    if codes.isna().any() or codes.nunique(dropna=False) != 1:
        raise ValueError("prescreen channel block requires one stock")
    code = str(codes.iloc[0]).strip()
    if len(code) != 6 or not code.isdigit():
        raise ValueError("prescreen channel block requires a six-digit code")
    frame["code"] = code
    frame["side"] = frame["side"].fillna("").astype("string").str.upper()
    frame["ord_type"] = (
        frame["ord_type"].fillna("").astype("string").str.upper().str[:1]
    )
    if not compact:
        frame["vendor_aggressor_side_raw"] = pd.Series(
            pd.NA, index=frame.index, dtype="object"
        )
        frame["vendor_cancel_side_raw"] = pd.Series(
            pd.NA, index=frame.index, dtype="object"
        )
    timestamps = frame["ts"]
    if not pd.api.types.is_datetime64_any_dtype(timestamps.dtype):
        timestamps = pd.to_datetime(timestamps, errors="raise")
        frame["ts"] = timestamps
    timestamp_values = timestamps.to_numpy(dtype="datetime64[ns]", copy=False)
    if np.isnat(timestamp_values).any():
        raise ValueError("prescreen channel block contains invalid timestamps")
    day = pd.Timestamp(timestamp_values[0]).normalize()
    day_start = day.to_datetime64()
    day_end = (day + pd.Timedelta(days=1)).to_datetime64()
    if np.any(timestamp_values < day_start) or np.any(timestamp_values >= day_end):
        raise ValueError("prescreen channel block requires one stock-day")
    start = (day + pd.Timedelta(hours=9, minutes=30)).to_datetime64()
    end = (day + pd.Timedelta(hours=9, minutes=35)).to_datetime64()
    context = np.flatnonzero(timestamp_values < start).astype(np.int64, copy=False)
    evidence = np.flatnonzero(
        (timestamp_values >= start) & (timestamp_values < end)
    ).astype(np.int64, copy=False)
    future = np.flatnonzero(timestamp_values >= end).astype(np.int64, copy=False)
    if not compact:
        phase = pd.Series(pd.NA, index=frame.index, dtype="object")
        phase.iloc[evidence] = "cont"
        frame["phase"] = phase
    frame["event_pos"] = np.arange(len(frame), dtype=np.int64)
    frame["formal_view"] = "future_forbidden"
    frame.loc[context, "formal_view"] = "context"
    frame.loc[evidence, "formal_view"] = "evidence"
    event_type = frame["etype"].to_numpy(dtype=object, copy=False)
    kind = np.full(len(frame), -1, dtype=np.int8)
    kind[event_type == "order"] = 0
    kind[event_type == "trade"] = 1
    kind[event_type == "cancel"] = 2
    if np.any(kind < 0):
        raise ValueError("prescreen channel block contains an unknown event type")
    side_text = frame["side"].to_numpy(dtype=object, copy=False)
    side_code = np.zeros(len(frame), dtype=np.int8)
    side_code[side_text == "B"] = 1
    side_code[side_text == "S"] = -1
    if np.any((kind == 0) & (side_code == 0)):
        raise ValueError("prescreen order contains an unknown side")
    order_type_text = frame["ord_type"].to_numpy(dtype=object, copy=False)
    order_type_code = np.zeros(len(frame), dtype=np.int8)
    order_type_code[order_type_text == "M"] = 1
    order_type_code[order_type_text == "U"] = 2
    if np.any(
        (kind == 0)
        & (order_type_text != "L")
        & (order_type_text != "M")
        & (order_type_text != "U")
    ):
        raise ValueError("prescreen order contains an unknown order type")
    evidence_mask = np.zeros(len(frame), dtype=np.bool_)
    evidence_mask[evidence] = True
    event_arrays = CanonicalEventArrays(
        kind=kind,
        evidence=evidence_mask,
        seq=frame["seq"].to_numpy(dtype=np.int64, copy=False),
        event_pos=frame["event_pos"].to_numpy(dtype=np.int64, copy=False),
        ts_ns=timestamp_values.astype(np.int64, copy=False),
        qty=frame["qty"].to_numpy(dtype=np.int64, copy=False),
        price_tick=frame["price_tick"].to_numpy(dtype=np.int64, copy=False),
        order_id=frame["order_id"].to_numpy(dtype=np.int64, copy=False),
        bid_id=frame["bid_id"].to_numpy(dtype=np.int64, copy=False),
        ask_id=frame["ask_id"].to_numpy(dtype=np.int64, copy=False),
        side=side_code,
        ord_type=order_type_code,
    )
    return CanonicalEventBlock(
        frame=frame,
        context_positions=context,
        evidence_positions=evidence,
        future_positions=future,
        window_spec=window_spec,
        event_arrays=event_arrays,
    )
