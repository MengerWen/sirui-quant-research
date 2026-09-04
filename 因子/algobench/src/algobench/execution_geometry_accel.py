"""Compiled event replay for C7.1 execution geometry."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from .event_prestate_accel import FusedExecutionGeometry
    from .event_windows import EventWindows

try:
    from numba import njit
except ImportError:  # pragma: no cover - the formal runtime includes Numba.
    njit = None


_NA_INT = np.iinfo(np.int64).min


def materialize_execution_geometry_replay(
    events: pd.DataFrame,
    replay: FusedExecutionGeometry,
) -> pd.DataFrame:
    """Materialize geometry already accumulated by the shared replay."""

    from .event_prestate_accel import (
        _GEOM_ACTIVE,
        _GEOM_BEST_TRADE_QTY,
        _GEOM_LIFECYCLE_OBSERVABLE,
        _GEOM_OPPONENT_DEPTH,
        _GEOM_ORD_TYPE,
        _GEOM_PENETRATED,
        _GEOM_PRE_ASK,
        _GEOM_PRE_BID,
        _GEOM_PRE_COMPLETE,
        _GEOM_SIDE,
        _GEOM_SUBMIT_PRICE,
        _GEOM_SUBMIT_QTY,
        _GEOM_SUBMIT_SEQ,
        _GEOM_SUBMIT_TS_NS,
        _GEOM_TARGET,
        _GEOM_TOTAL_TRADE_QTY,
        _GEOM_TRADE_COUNT,
        _GEOM_VALID,
    )

    scalar = np.asarray(replay.scalar, dtype=np.int64)
    flags = np.asarray(replay.flags, dtype=np.bool_)
    if scalar.shape != (len(replay.order_ids), 12) or flags.shape != (
        len(replay.order_ids),
        6,
    ):
        raise ValueError("fused execution geometry arrays are misaligned")
    selected = np.flatnonzero(flags[:, _GEOM_ACTIVE] & flags[:, _GEOM_TARGET])
    selected = selected[
        np.argsort(scalar[selected, _GEOM_SUBMIT_SEQ], kind="stable")
    ]
    side = np.where(scalar[selected, _GEOM_SIDE] == 1, "B", "S")
    bid = scalar[selected, _GEOM_PRE_BID].astype(float)
    ask = scalar[selected, _GEOM_PRE_ASK].astype(float)
    bid[bid < 0] = np.nan
    ask[ask < 0] = np.nan
    best = np.where(side == "B", ask, bid)
    depth = scalar[selected, _GEOM_OPPONENT_DEPTH].astype(float)
    observable = (
        flags[selected, _GEOM_LIFECYCLE_OBSERVABLE]
        & flags[selected, _GEOM_VALID]
        & flags[selected, _GEOM_PRE_COMPLETE]
        & np.isfinite(depth)
        & (depth > 0)
        & np.isfinite(best)
        & (best > 0)
    )
    submit_qty = scalar[selected, _GEOM_SUBMIT_QTY]
    trade_count = scalar[selected, _GEOM_TRADE_COUNT]
    total_trade_qty = scalar[selected, _GEOM_TOTAL_TRADE_QTY]
    best_trade_qty = scalar[selected, _GEOM_BEST_TRADE_QTY]
    ratio = np.full(len(selected), np.nan, dtype=float)
    ratio[observable] = submit_qty[observable] / depth[observable]
    decidable = observable & (trade_count > 0)
    status = np.full(len(selected), "indeterminate", dtype=object)
    status[decidable] = "blocked_by_best"
    status[decidable & flags[selected, _GEOM_PENETRATED]] = (
        "penetrated_next_level"
    )
    exact = (
        decidable
        & ~flags[selected, _GEOM_PENETRATED]
        & (best_trade_qty == depth)
        & (total_trade_qty == best_trade_qty)
    )
    status[exact] = "exact_best_depletion"
    depth_output = np.where(decidable, depth, np.nan)

    from .execution_geometry_prescreen import ratio_native_bins

    result = pd.DataFrame(
        {
            "date": np.repeat(
                pd.Timestamp(events["ts"].iloc[0]).date().isoformat(),
                len(selected),
            ),
            "code": np.repeat(str(events["code"].iloc[0]), len(selected)),
            "channel_no": np.repeat(
                int(events["channel_no"].iloc[0]), len(selected)
            ).astype(np.int64),
            "order_id": replay.order_ids[selected],
            "submit_seq": scalar[selected, _GEOM_SUBMIT_SEQ],
            "submit_ts": scalar[selected, _GEOM_SUBMIT_TS_NS]
            .view("datetime64[ns]")
            .astype(events["ts"].to_numpy().dtype),
            "side": side,
            "submit_qty": submit_qty,
            "opponent_best_qty_pre": depth_output,
            "best_price_tick_pre": best,
            "trade_message_count": trade_count,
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


def classify_execution_geometry_events_accelerated(
    windows: EventWindows,
    events: pd.DataFrame,
    event_prestate: pd.DataFrame,
) -> pd.DataFrame | None:
    """Return geometry directly from canonical events, or ``None`` to fall back."""

    if njit is None or events.empty:
        return None
    prepared = _prepare_inputs(windows, events, event_prestate)
    if prepared is None:
        return None
    (
        kind,
        seq,
        event_pos,
        qty,
        price_tick,
        order_slot,
        bid_slot,
        ask_slot,
        order_ids,
        submit_seq,
        submit_ts,
        submit_side,
        submit_ord_type,
        submit_price,
        submit_qty,
        target,
        state_found,
        pre_bid,
        pre_ask,
        opponent_depth,
        pre_complete,
    ) = prepared
    (
        active,
        lifecycle_observable,
        trade_count,
        total_trade_qty,
        best_trade_qty,
        penetrated,
        geometry_valid,
    ) = _compiled_geometry_replay(
        kind,
        seq,
        event_pos,
        qty,
        price_tick,
        order_slot,
        bid_slot,
        ask_slot,
        submit_seq,
        submit_side,
        submit_ord_type,
        submit_price,
        submit_qty,
        target,
        pre_bid,
        pre_ask,
    )

    selected = np.flatnonzero(active & target)
    selected = selected[np.argsort(submit_seq[selected], kind="stable")]
    side = np.where(submit_side[selected] == 1, "B", "S")
    bid = pre_bid[selected].astype(float)
    ask = pre_ask[selected].astype(float)
    bid[pre_bid[selected] == _NA_INT] = np.nan
    ask[pre_ask[selected] == _NA_INT] = np.nan
    best = np.where(side == "B", ask, bid)
    depth = opponent_depth[selected]
    observable = (
        lifecycle_observable[selected]
        & geometry_valid[selected]
        & state_found[selected]
        & pre_complete[selected]
        & np.isfinite(depth)
        & (depth > 0)
        & np.isfinite(best)
        & (best > 0)
    )
    ratio = np.full(len(selected), np.nan, dtype=float)
    ratio[observable] = submit_qty[selected][observable] / depth[observable]
    decidable = observable & (trade_count[selected] > 0)
    status = np.full(len(selected), "indeterminate", dtype=object)
    status[decidable] = "blocked_by_best"
    status[decidable & penetrated[selected]] = "penetrated_next_level"
    exact = (
        decidable
        & ~penetrated[selected]
        & (best_trade_qty[selected] == depth)
        & (total_trade_qty[selected] == best_trade_qty[selected])
    )
    status[exact] = "exact_best_depletion"
    depth_output = np.where(decidable, depth, np.nan)

    from .execution_geometry_prescreen import ratio_native_bins

    result = pd.DataFrame(
        {
            "date": np.repeat(
                pd.Timestamp(events["ts"].iloc[0]).date().isoformat(), len(selected)
            ),
            "code": np.repeat(str(events["code"].iloc[0]), len(selected)),
            "channel_no": np.repeat(
                int(events["channel_no"].iloc[0]), len(selected)
            ).astype(np.int64),
            "order_id": order_ids[selected],
            "submit_seq": submit_seq[selected],
            "submit_ts": submit_ts[selected],
            "side": side,
            "submit_qty": submit_qty[selected],
            "opponent_best_qty_pre": depth_output,
            "best_price_tick_pre": best,
            "trade_message_count": trade_count[selected],
            "best_trade_qty": best_trade_qty[selected],
            "total_trade_qty": total_trade_qty[selected],
            "ratio": ratio,
            "ratio_bin": ratio_native_bins(ratio),
            "geometry_status": status,
            "decidable": decidable,
        }
    )
    if result.duplicated(["date", "code", "channel_no", "order_id"]).any():
        raise RuntimeError("one active order contributed more than one observation")
    return result


def _slots(order_ids: np.ndarray, values: np.ndarray) -> np.ndarray:
    positions = np.searchsorted(order_ids, values)
    valid = positions < len(order_ids)
    clipped = np.minimum(positions, len(order_ids) - 1)
    valid &= order_ids[clipped] == values
    return np.where(valid, positions, -1).astype(np.int64, copy=False)


def _prepare_inputs(
    windows: EventWindows,
    events: pd.DataFrame,
    event_prestate: pd.DataFrame,
) -> tuple[np.ndarray, ...] | None:
    required_events = {
        "etype",
        "formal_view",
        "seq",
        "event_pos",
        "ts",
        "qty",
        "price_tick",
        "order_id",
        "bid_id",
        "ask_id",
        "side",
        "ord_type",
        "code",
        "channel_no",
    }
    required_prestate = {
        "event_leg",
        "action_order_id",
        "seq",
        "best_bid_tick_pre",
        "best_ask_tick_pre",
        "opponent_best_qty_pre",
        "pre_state_complete_pre",
    }
    if not required_events.issubset(events.columns) or not required_prestate.issubset(
        event_prestate.columns
    ):
        return None
    from .event_prestate_accel import _compact_event_arrays

    compact = _compact_event_arrays(windows, events)
    if compact is None:
        if events["code"].astype(str).nunique() != 1:
            return None
        if pd.to_numeric(events["channel_no"], errors="coerce").nunique() != 1:
            return None
        if events.duplicated(["channel_no", "seq"]).any():
            return None
        if "vendor_cancel_side_raw" in events.columns:
            vendor = events["vendor_cancel_side_raw"].dropna().astype(str).str.strip()
            if vendor.ne("").any():
                return None

        etype = events["etype"].astype(str)
        kind_series = etype.map({"order": 0, "trade": 1, "cancel": 2})
        if kind_series.isna().any():
            return None
        kind = kind_series.to_numpy(dtype=np.int8)
        numeric: dict[str, np.ndarray] = {}
        for column in (
            "seq",
            "event_pos",
            "qty",
            "price_tick",
            "order_id",
            "bid_id",
            "ask_id",
        ):
            values = pd.to_numeric(events[column], errors="coerce")
            if values.isna().any():
                return None
            numeric[column] = values.to_numpy(dtype=np.int64, copy=False)
        side_text = events["side"].astype(str).str.strip().str.upper()
        side_values = side_text.map({"B": 1, "S": -1}).fillna(0).to_numpy(
            dtype=np.int8
        )
        ord_text = events["ord_type"].astype(str).str.strip().str.upper().str[:1]
        ord_mapped = ord_text.map({"L": 0, "M": 1, "U": 2})
        ord_valid = ord_mapped.notna().to_numpy(dtype=bool)
        ord_values = ord_mapped.fillna(0).to_numpy(dtype=np.int8)
        timestamps = events["ts"]
        if not pd.api.types.is_datetime64_any_dtype(timestamps.dtype):
            return None
        timestamp_values = timestamps.to_numpy()
        target_values = events["formal_view"].astype(str).eq("evidence").to_numpy(
            dtype=bool
        )
    else:
        kind, target_values, numeric, ts_ns, side_values, ord_values = compact
        timestamp_values = ts_ns.view("datetime64[ns]")
        ord_valid = np.ones(len(kind), dtype=bool)
    if np.any(numeric["qty"] <= 0):
        return None

    order_positions = np.flatnonzero(kind == 0)
    submitted = numeric["order_id"][order_positions]
    if (
        not len(submitted)
        or np.any(submitted <= 0)
        or len(np.unique(submitted)) != len(submitted)
    ):
        return None
    by_id = np.argsort(submitted, kind="stable")
    order_positions = order_positions[by_id]
    order_ids = submitted[by_id].astype(np.int64, copy=False)
    order_side = side_values[order_positions]
    if np.any(order_side == 0):
        return None
    if not np.all(ord_valid[order_positions]):
        return None
    order_type = ord_values[order_positions]

    state_found = np.zeros(len(order_ids), dtype=np.bool_)
    pre_bid = np.full(len(order_ids), _NA_INT, dtype=np.int64)
    pre_ask = np.full(len(order_ids), _NA_INT, dtype=np.int64)
    opponent_depth = np.full(len(order_ids), np.nan, dtype=float)
    pre_complete = np.zeros(len(order_ids), dtype=np.bool_)
    state = event_prestate.loc[
        event_prestate["event_leg"].astype(str).eq("order")
    ]
    state_ids = pd.to_numeric(state["action_order_id"], errors="coerce")
    if state_ids.isna().any() or state_ids.duplicated().any():
        return None
    state_slots = _slots(order_ids, state_ids.to_numpy(dtype=np.int64))
    matched = state_slots >= 0
    if matched.any():
        slots = state_slots[matched]
        matched_state = state.iloc[np.flatnonzero(matched)]
        state_found[slots] = True
        for column, destination in (
            ("best_bid_tick_pre", pre_bid),
            ("best_ask_tick_pre", pre_ask),
        ):
            values = pd.to_numeric(matched_state[column], errors="coerce").to_numpy(
                dtype=float
            )
            finite = np.isfinite(values)
            destination[slots[finite]] = values[finite].astype(np.int64)
        opponent_depth[slots] = pd.to_numeric(
            matched_state["opponent_best_qty_pre"], errors="coerce"
        ).to_numpy(dtype=float)
        pre_complete[slots] = matched_state["pre_state_complete_pre"].fillna(
            False
        ).to_numpy(dtype=bool)

    return (
        kind,
        numeric["seq"],
        numeric["event_pos"],
        numeric["qty"],
        numeric["price_tick"],
        _slots(order_ids, numeric["order_id"]),
        _slots(order_ids, numeric["bid_id"]),
        _slots(order_ids, numeric["ask_id"]),
        order_ids,
        numeric["seq"][order_positions],
        timestamp_values[order_positions],
        order_side,
        order_type,
        numeric["price_tick"][order_positions],
        numeric["qty"][order_positions],
        target_values[order_positions],
        state_found,
        pre_bid,
        pre_ask,
        opponent_depth,
        pre_complete,
    )


def _compiled_geometry_replay_impl(
    kind: np.ndarray,
    seq: np.ndarray,
    event_pos: np.ndarray,
    qty: np.ndarray,
    price_tick: np.ndarray,
    order_slot: np.ndarray,
    bid_slot: np.ndarray,
    ask_slot: np.ndarray,
    submit_seq: np.ndarray,
    submit_side: np.ndarray,
    submit_ord_type: np.ndarray,
    submit_price: np.ndarray,
    submit_qty: np.ndarray,
    target: np.ndarray,
    pre_bid: np.ndarray,
    pre_ask: np.ndarray,
) -> tuple[np.ndarray, ...]:
    size = len(submit_seq)
    seen = np.zeros(size, dtype=np.bool_)
    remaining = np.zeros(size, dtype=np.int64)
    traded = np.zeros(size, dtype=np.int64)
    cancelled = np.zeros(size, dtype=np.int64)
    last_pos = np.full(size, -1, dtype=np.int64)
    ref_complete = np.ones(size, dtype=np.bool_)
    anomaly = np.zeros(size, dtype=np.bool_)
    active = np.zeros(size, dtype=np.bool_)
    trade_count = np.zeros(size, dtype=np.int64)
    total_trade_qty = np.zeros(size, dtype=np.int64)
    best_trade_qty = np.zeros(size, dtype=np.int64)
    penetrated = np.zeros(size, dtype=np.bool_)
    geometry_valid = np.ones(size, dtype=np.bool_)

    for position in range(len(kind)):
        event_kind = kind[position]
        event_qty = qty[position]
        if event_kind == 0:
            slot = order_slot[position]
            seen[slot] = True
            remaining[slot] = event_qty
            last_pos[slot] = event_pos[position]
            continue

        if event_kind == 1:
            bid = bid_slot[position]
            ask = ask_slot[position]
            bid_exists = bid >= 0 and seen[bid]
            ask_exists = ask >= 0 and seen[ask]
            determined = False
            candidate = -1
            if bid_exists and ask_exists and submit_seq[bid] != submit_seq[ask]:
                candidate = bid if submit_seq[bid] > submit_seq[ask] else ask
                expected_side = 1 if candidate == bid else -1
                if (
                    submit_side[candidate] == expected_side
                    and seq[position] > submit_seq[candidate]
                    and event_pos[position] == last_pos[candidate] + 1
                ):
                    opponent_best = (
                        pre_ask[candidate]
                        if submit_side[candidate] == 1
                        else pre_bid[candidate]
                    )
                    if opponent_best != _NA_INT and opponent_best > 0:
                        if submit_ord_type[candidate] == 1:
                            determined = True
                        elif submit_ord_type[candidate] == 0 and submit_price[candidate] > 0:
                            determined = (
                                submit_price[candidate] >= opponent_best
                                if submit_side[candidate] == 1
                                else submit_price[candidate] <= opponent_best
                            )
            if determined and target[candidate]:
                active[candidate] = True
                trade_count[candidate] += 1
                total_trade_qty[candidate] += event_qty
                trade_price = price_tick[position]
                if trade_price <= 0 or event_qty <= 0:
                    geometry_valid[candidate] = False
                elif trade_price == opponent_best:
                    best_trade_qty[candidate] += event_qty
                elif (
                    submit_side[candidate] == 1 and trade_price > opponent_best
                ) or (
                    submit_side[candidate] == -1 and trade_price < opponent_best
                ):
                    penetrated[candidate] = True

            missing = not bid_exists or not ask_exists
            for slot in (bid, ask):
                if slot < 0 or not seen[slot]:
                    continue
                if missing:
                    ref_complete[slot] = False
                    anomaly[slot] = True
                before = remaining[slot]
                if before <= 0 or event_qty <= 0 or event_qty > before:
                    anomaly[slot] = True
                remaining[slot] = before - event_qty
                traded[slot] += event_qty
                last_pos[slot] = event_pos[position]
            continue

        slot = order_slot[position]
        if slot < 0 or not seen[slot]:
            continue
        before = remaining[slot]
        if before <= 0 or event_qty <= 0 or event_qty > before:
            anomaly[slot] = True
        remaining[slot] = before - event_qty
        cancelled[slot] += event_qty
        last_pos[slot] = event_pos[position]

    conservation = submit_qty == traded + cancelled + remaining
    lifecycle_observable = (
        conservation & (remaining >= 0) & ref_complete & ~anomaly
    )
    return (
        active,
        lifecycle_observable,
        trade_count,
        total_trade_qty,
        best_trade_qty,
        penetrated,
        geometry_valid,
    )


_compiled_geometry_replay = (
    njit(cache=True, nogil=True)(_compiled_geometry_replay_impl)
    if njit is not None
    else _compiled_geometry_replay_impl
)
