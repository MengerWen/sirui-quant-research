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
    prestate_by_order = {}
    for row in prestate.itertuples(index=False):
        key = (
            (str(row.date), str(row.code), int(row.channel_no), int(row.action_order_id))
            if composite_prestate
            else int(row.action_order_id)
        )
        prestate_by_order[key] = row
    rows: list[dict[str, object]] = []
    for order in lifecycle.itertuples(index=False):
        order_id = int(order.order_id)
        side = str(order.side).upper()
        lookup_key = (
            (str(order.date), str(order.code), int(order.channel_no), order_id)
            if composite_prestate
            else order_id
        )
        state = prestate_by_order.get(lookup_key)
        observable = bool(order.observable_for_lifecycle) and state is not None
        if state is not None:
            observable = observable and bool(state.pre_state_complete_pre)
        depth = (
            _finite_positive(state.opponent_best_qty_pre)
            if observable and state is not None
            else None
        )
        best_tick = None
        if observable and state is not None and side in {"B", "S"}:
            best_tick = _finite_positive(
                state.best_ask_tick_pre if side == "B" else state.best_bid_tick_pre
            )
        if depth is None or best_tick is None:
            observable = False

        events = order.trade_events if isinstance(order.trade_events, list) else []
        attributed: list[Mapping[str, object]] = []
        for event in events:
            if not isinstance(event, Mapping):
                continue
            if (
                event.get("formal_aggressor_determined") is True
                and int(event.get("formal_aggressor_order_id", -1)) == order_id
            ):
                attributed.append(event)
        trade_message_count = len(attributed)
        total_trade_qty = int(
            sum(int(event.get("qty", 0)) for event in attributed)
        )
        best_trade_qty = 0
        penetrated = False
        if observable:
            assert best_tick is not None
            for event in attributed:
                price = _finite_positive(event.get("price_tick"))
                quantity = int(event.get("qty", 0))
                if price is None or quantity <= 0:
                    observable = False
                    break
                if price == best_tick:
                    best_trade_qty += quantity
                elif (side == "B" and price > best_tick) or (
                    side == "S" and price < best_tick
                ):
                    penetrated = True

        ratio = (
            float(order.submit_qty) / float(depth)
            if observable and depth is not None
            else float("nan")
        )
        if not observable or trade_message_count == 0:
            status = "indeterminate"
            depth_value = float("nan")
            best_trade_qty = 0 if not attributed else best_trade_qty
        elif penetrated:
            status = "penetrated_next_level"
            depth_value = float(depth)
        elif best_trade_qty == int(depth) and total_trade_qty == best_trade_qty:
            status = "exact_best_depletion"
            depth_value = float(depth)
        else:
            status = "blocked_by_best"
            depth_value = float(depth)
        rows.append(
            {
                "date": str(order.date),
                "code": str(order.code),
                "channel_no": int(order.channel_no),
                "order_id": order_id,
                "submit_seq": int(order.submit_seq),
                "submit_ts": pd.Timestamp(order.submit_ts),
                "side": side,
                "submit_qty": int(order.submit_qty),
                "opponent_best_qty_pre": depth_value,
                "best_price_tick_pre": float(best_tick) if best_tick is not None else np.nan,
                "trade_message_count": trade_message_count,
                "best_trade_qty": int(best_trade_qty),
                "total_trade_qty": total_trade_qty,
                "ratio": ratio,
                "ratio_bin": ratio_native_bins([ratio])[0],
                "geometry_status": status,
                "decidable": status != "indeterminate",
            }
        )
    result = pd.DataFrame(rows)
    if result.duplicated(["date", "code", "channel_no", "order_id"]).any():
        raise RuntimeError("one active order contributed more than one observation")
    return result


def ratio_native_bins(values: Sequence[object]) -> np.ndarray:
    result = np.empty(len(values), dtype=object)
    for index, value in enumerate(values):
        try:
            ratio = float(value)
        except (TypeError, ValueError):
            ratio = float("nan")
        if not np.isfinite(ratio):
            result[index] = None
        elif ratio < 0.5:
            result[index] = "under_0.5"
        elif ratio < 0.8:
            result[index] = "0.5-0.8"
        elif ratio < 0.95:
            result[index] = "0.8-0.95"
        elif ratio < 0.99:
            result[index] = "0.95-0.99"
        elif ratio < 1.0:
            result[index] = "0.99-1.00"
        elif ratio == 1.0:
            result[index] = "exactly_1.00"
        elif ratio < 1.01:
            result[index] = "1.00-1.01"
        elif ratio < 1.05:
            result[index] = "1.01-1.05"
        elif ratio < 1.2:
            result[index] = "1.05-1.2"
        else:
            result[index] = "over_1.2"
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
    grouped = result.groupby(
        ["date", "code", "side", "_local_block"], sort=True, dropna=False
    ).indices
    column = result.columns.get_loc("repaired_best_qty")
    for positions in grouped.values():
        index = np.asarray(positions, dtype=np.int64)
        values = result.iloc[index]["repaired_best_qty"].to_numpy(
            dtype=float, copy=True
        )
        finite_positions = np.flatnonzero(np.isfinite(values))
        values[finite_positions] = values[
            finite_positions[rng.permutation(len(finite_positions))]
        ]
        result.iloc[index, column] = values
    result["null_ratio"] = pd.to_numeric(
        result["submit_qty"], errors="coerce"
    ) / result["repaired_best_qty"]
    result["null_ratio_bin"] = ratio_native_bins(result["null_ratio"].tolist())
    return result.drop(columns=["_local_block"])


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
