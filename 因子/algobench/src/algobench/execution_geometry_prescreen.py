"""Order-attributable C7.1 execution-geometry prescreen statistics."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np
import pandas as pd


_LIFECYCLE_COLUMNS = (
    "date",
    "code",
    "channel_no",
    "order_id",
    "submit_seq",
    "submit_ts",
    "side",
    "submit_qty",
    "observable_for_lifecycle",
    "trade_events",
)
_PRESTATE_COLUMNS = (
    "event_leg",
    "action_order_id",
    "seq",
    "best_bid_tick_pre",
    "best_ask_tick_pre",
    "opponent_best_qty_pre",
    "pre_state_complete_pre",
)


def _require(frame: pd.DataFrame, columns: Sequence[str], *, name: str) -> None:
    missing = sorted(set(columns).difference(frame.columns))
    if missing:
        raise ValueError(f"{name} is missing required columns: {missing}")


def _finite_positive(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) and number > 0 else None


def classify_execution_geometry(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
) -> pd.DataFrame:
    _require(lifecycle, _LIFECYCLE_COLUMNS, name="lifecycle")
    _require(event_prestate, _PRESTATE_COLUMNS, name="event_prestate")
    lifecycle_keys = ["date", "code", "channel_no", "order_id"]
    if lifecycle.duplicated(lifecycle_keys).any():
        raise ValueError("execution geometry requires one lifecycle row per order")
    prestate = event_prestate.loc[
        event_prestate["event_leg"].astype(str).eq("order")
    ].copy()
    composite_prestate = {"date", "code", "channel_no"}.issubset(prestate.columns)
    prestate_keys = (
        ["date", "code", "channel_no", "action_order_id"]
        if composite_prestate
        else ["action_order_id"]
    )
    if prestate.duplicated(prestate_keys).any():
        raise ValueError("order prestate must be unique by stock-day order key")
    join_keys = (
        ["date", "code", "channel_no", "order_id"]
        if composite_prestate
        else ["order_id"]
    )
    state_columns = [
        *prestate_keys,
        "best_bid_tick_pre",
        "best_ask_tick_pre",
        "opponent_best_qty_pre",
        "pre_state_complete_pre",
    ]
    state = prestate.loc[:, state_columns].rename(
        columns={"action_order_id": "order_id"}
    )
    state["_state_found"] = True
    merged = lifecycle.merge(
        state,
        on=join_keys,
        how="left",
        sort=False,
        validate="one_to_one",
    )
    side = merged["side"].astype(str).str.upper().to_numpy()
    depth = pd.to_numeric(
        merged["opponent_best_qty_pre"], errors="coerce"
    ).to_numpy(dtype=float)
    bid = pd.to_numeric(merged["best_bid_tick_pre"], errors="coerce").to_numpy(
        dtype=float
    )
    ask = pd.to_numeric(merged["best_ask_tick_pre"], errors="coerce").to_numpy(
        dtype=float
    )
    best = np.where(side == "B", ask, np.where(side == "S", bid, np.nan))
    observable = (
        merged["observable_for_lifecycle"].fillna(False).to_numpy(dtype=bool)
        & merged["_state_found"].fillna(False).to_numpy(dtype=bool)
        & merged["pre_state_complete_pre"].fillna(False).to_numpy(dtype=bool)
        & np.isfinite(depth)
        & (depth > 0)
        & np.isfinite(best)
        & (best > 0)
    )
    order_ids = pd.to_numeric(merged["order_id"]).to_numpy(dtype=np.int64)
    trade_message_count = np.zeros(len(merged), dtype=np.int64)
    total_trade_qty = np.zeros(len(merged), dtype=np.int64)
    best_trade_qty = np.zeros(len(merged), dtype=np.int64)
    penetrated = np.zeros(len(merged), dtype=bool)
    for position, (order_id, order_side, best_tick, events) in enumerate(
        zip(order_ids, side, best, merged["trade_events"], strict=True)
    ):
        if not isinstance(events, list):
            continue
        for event in events:
            if not isinstance(event, Mapping):
                continue
            if not (
                event.get("formal_aggressor_determined") is True
                and int(event.get("formal_aggressor_order_id", -1)) == order_id
            ):
                continue
            quantity = int(event.get("qty", 0))
            trade_message_count[position] += 1
            total_trade_qty[position] += quantity
            if not observable[position]:
                continue
            price = _finite_positive(event.get("price_tick"))
            if price is None or quantity <= 0:
                observable[position] = False
                continue
            if price == best_tick:
                best_trade_qty[position] += quantity
            elif (order_side == "B" and price > best_tick) or (
                order_side == "S" and price < best_tick
            ):
                penetrated[position] = True

    ratio = np.full(len(merged), np.nan, dtype=float)
    ratio[observable] = (
        pd.to_numeric(merged.loc[observable, "submit_qty"]).to_numpy(dtype=float)
        / depth[observable]
    )
    decidable = observable & (trade_message_count > 0)
    status = np.full(len(merged), "indeterminate", dtype=object)
    status[decidable] = "blocked_by_best"
    status[decidable & penetrated] = "penetrated_next_level"
    exact = (
        decidable
        & ~penetrated
        & (best_trade_qty == depth)
        & (total_trade_qty == best_trade_qty)
    )
    status[exact] = "exact_best_depletion"
    depth_output = np.where(decidable, depth, np.nan)
    result = pd.DataFrame(
        {
            "date": merged["date"].astype(str).to_numpy(),
            "code": merged["code"].astype(str).to_numpy(),
            "channel_no": pd.to_numeric(merged["channel_no"]).to_numpy(dtype=np.int64),
            "order_id": order_ids,
            "submit_seq": pd.to_numeric(merged["submit_seq"]).to_numpy(dtype=np.int64),
            "submit_ts": pd.to_datetime(merged["submit_ts"]).to_numpy(),
            "side": side,
            "submit_qty": pd.to_numeric(merged["submit_qty"]).to_numpy(dtype=np.int64),
            "opponent_best_qty_pre": depth_output,
            "best_price_tick_pre": best,
            "trade_message_count": trade_message_count,
            "best_trade_qty": best_trade_qty,
            "total_trade_qty": total_trade_qty,
            "ratio": ratio,
            "ratio_bin": ratio_native_bins(ratio),
            "geometry_status": status,
            "decidable": decidable,
        }
    )
    if result.duplicated(["date", "code", "channel_no", "order_id"]).any():
        raise RuntimeError("one active order contributed more than one observation")
    return result


def ratio_native_bins(values: Sequence[object]) -> np.ndarray:
    ratio = pd.to_numeric(pd.Series(values), errors="coerce").to_numpy(dtype=float)
    result = np.full(len(ratio), None, dtype=object)
    finite = np.isfinite(ratio)
    result[finite & (ratio < 0.5)] = "under_0.5"
    result[finite & (ratio >= 0.5) & (ratio < 0.8)] = "0.5-0.8"
    result[finite & (ratio >= 0.8) & (ratio < 0.95)] = "0.8-0.95"
    result[finite & (ratio >= 0.95) & (ratio < 0.99)] = "0.95-0.99"
    result[finite & (ratio >= 0.99) & (ratio < 1.0)] = "0.99-1.00"
    result[finite & (ratio == 1.0)] = "exactly_1.00"
    result[finite & (ratio > 1.0) & (ratio < 1.01)] = "1.00-1.01"
    result[finite & (ratio >= 1.01) & (ratio < 1.05)] = "1.01-1.05"
    result[finite & (ratio >= 1.05) & (ratio < 1.2)] = "1.05-1.2"
    result[finite & (ratio >= 1.2)] = "over_1.2"
    return result


def local_repair_null(
    geometry: pd.DataFrame,
    *,
    seed: int,
    block_seconds: int,
) -> pd.DataFrame:
    required = (
        "date",
        "code",
        "side",
        "order_id",
        "submit_ts",
        "submit_qty",
        "opponent_best_qty_pre",
    )
    _require(geometry, required, name="geometry")
    if int(block_seconds) <= 0:
        raise ValueError("block_seconds must be positive")
    result = geometry.copy()
    timestamp = pd.to_datetime(result["submit_ts"], errors="coerce")
    elapsed = (timestamp - timestamp.dt.normalize()).dt.total_seconds()
    result["_local_block"] = np.floor(elapsed / int(block_seconds)).astype("Int64")
    result["repaired_best_qty"] = pd.to_numeric(
        result["opponent_best_qty_pre"], errors="coerce"
    )
    rng = np.random.default_rng(int(seed))
    strata = ["date", "code", "side", "_local_block"]
    result["_source_position"] = np.arange(len(result), dtype=np.int64)
    result["_finite_depth"] = np.isfinite(result["repaired_best_qty"])
    result["_random_order"] = rng.random(len(result))
    target = result.sort_values(
        [*strata, "_finite_depth", "_source_position"], kind="mergesort"
    )["_source_position"].to_numpy(dtype=np.int64)
    repaired = result.sort_values(
        [*strata, "_finite_depth", "_random_order", "_source_position"],
        kind="mergesort",
    )["repaired_best_qty"].to_numpy(dtype=float, copy=True)
    result.iloc[target, result.columns.get_loc("repaired_best_qty")] = repaired
    result["null_ratio"] = pd.to_numeric(
        result["submit_qty"], errors="coerce"
    ) / result["repaired_best_qty"]
    result["null_ratio_bin"] = ratio_native_bins(result["null_ratio"].tolist())
    return result.drop(
        columns=[
            "_local_block",
            "_source_position",
            "_finite_depth",
            "_random_order",
        ]
    )


def execution_geometry_coverage(geometry: pd.DataFrame) -> dict[str, int | float]:
    _require(geometry, ("geometry_status", "side"), name="geometry")
    status = geometry["geometry_status"].astype(str)
    decidable = ~status.eq("indeterminate")
    eligible = len(geometry)
    return {
        "eligible_orders": eligible,
        "decidable_orders": int(decidable.sum()),
        "exact_best_depletion_orders": int(status.eq("exact_best_depletion").sum()),
        "blocked_by_best_orders": int(status.eq("blocked_by_best").sum()),
        "penetrated_next_level_orders": int(status.eq("penetrated_next_level").sum()),
        "indeterminate_orders": int(status.eq("indeterminate").sum()),
        "buy_decidable_orders": int((decidable & geometry["side"].eq("B")).sum()),
        "sell_decidable_orders": int((decidable & geometry["side"].eq("S")).sum()),
        "decidable_coverage": float(decidable.mean()) if eligible else 0.0,
    }


__all__ = [
    "classify_execution_geometry",
    "execution_geometry_coverage",
    "local_repair_null",
    "ratio_native_bins",
]
