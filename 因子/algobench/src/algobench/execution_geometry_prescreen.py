"""Order-attributable C7.1 execution-geometry prescreen statistics."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np
import pandas as pd

from .prescreen_random import random_index, seed_state


_NA_INT = np.iinfo(np.int64).min

try:
    from numba import njit, prange
except ImportError:  # pragma: no cover - production environment includes Numba.
    njit = None
    prange = range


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
    result = _attach_c7_geometry_fields(
        result,
        lifecycle=merged,
        event_prestate=prestate,
    )
    if result.duplicated(["date", "code", "channel_no", "order_id"]).any():
        raise RuntimeError("one active order contributed more than one observation")
    return result


def classify_execution_geometry_events(
    windows: object,
    event_prestate: pd.DataFrame,
) -> pd.DataFrame:
    """Classify active orders without materialising per-order child dictionaries."""

    from .execution_geometry_accel import (
        classify_execution_geometry_events_accelerated,
    )
    from .formal_lifecycle import _formal_lifecycle_events, build_formal_lifecycle

    events = _formal_lifecycle_events(windows)
    accelerated = classify_execution_geometry_events_accelerated(
        windows, events, event_prestate
    )
    if accelerated is not None:
        return _attach_c7_geometry_fields(
            accelerated,
            lifecycle=None,
            event_prestate=event_prestate,
        )
    lifecycle = build_formal_lifecycle(windows, event_prestate=event_prestate)
    geometry = classify_execution_geometry(lifecycle, event_prestate)
    return geometry.loc[geometry["trade_message_count"].gt(0)].reset_index(drop=True)


def classify_execution_geometry_fused(
    events: pd.DataFrame,
    event_prestate: pd.DataFrame,
    replay: object,
) -> pd.DataFrame:
    """Finalize geometry accumulated by the shared prestate replay."""

    from .execution_geometry_accel import materialize_execution_geometry_replay

    geometry = materialize_execution_geometry_replay(events, replay)
    return _attach_c7_geometry_fields(
        geometry,
        lifecycle=None,
        event_prestate=event_prestate,
    )


def classify_price_reach(
    *,
    side: object,
    ord_type: object,
    submit_price_tick: object,
    opponent_best_price_tick: object,
    opponent_second_price_tick: object,
) -> str:
    """Classify how far one SZSE order could reach at submission."""

    normalized_side = str(side).strip().upper()
    normalized_type = str(ord_type).strip().upper()[:1]
    best = _positive_int(opponent_best_price_tick)
    second = _positive_int(opponent_second_price_tick)
    price = _positive_int(submit_price_tick)
    if normalized_side not in {"B", "S"} or best is None:
        return "unknown"
    if second is None:
        return "second_level_absent"
    if normalized_type == "M":
        return "second_or_deeper"
    if normalized_type != "L" or price is None:
        return "unknown"
    reaches_best = price >= best if normalized_side == "B" else price <= best
    if not reaches_best:
        return "unknown"
    reaches_second = price >= second if normalized_side == "B" else price <= second
    return "second_or_deeper" if reaches_second else "best_only"


def _positive_int(value: object) -> int | None:
    if value is None or pd.isna(value):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError):
        return None
    return result if result > 0 else None


def _second_price(row: pd.Series) -> object:
    explicit = row.get("opponent_second_price_tick_pre", pd.NA)
    if not pd.isna(explicit):
        return explicit
    side = str(row.get("action_side", row.get("side", ""))).upper()
    source = "ask_prices_topn_pre" if side == "B" else "bid_prices_topn_pre"
    values = row.get(source)
    if isinstance(values, np.ndarray):
        return int(values[1]) if len(values) > 1 else pd.NA
    if isinstance(values, (list, tuple)):
        return int(values[1]) if len(values) > 1 else pd.NA
    return pd.NA


def _second_opponent_prices(prestate: pd.DataFrame) -> pd.arrays.IntegerArray:
    explicit = prestate.get("opponent_second_price_tick_pre")
    if explicit is not None:
        return pd.array(explicit, dtype="Int64")
    sides = prestate.get(
        "action_side",
        prestate.get("side", pd.Series("", index=prestate.index)),
    ).astype(str).str.upper().to_numpy()
    bids = prestate.get(
        "bid_prices_topn_pre",
        pd.Series([()] * len(prestate), index=prestate.index),
    ).to_numpy(dtype=object, copy=False)
    asks = prestate.get(
        "ask_prices_topn_pre",
        pd.Series([()] * len(prestate), index=prestate.index),
    ).to_numpy(dtype=object, copy=False)
    values = np.fromiter(
        (
            int(levels[1])
            if isinstance(levels, (list, tuple, np.ndarray)) and len(levels) > 1
            else _NA_INT
            for side, bid_levels, ask_levels in zip(sides, bids, asks, strict=True)
            for levels in (ask_levels if side == "B" else bid_levels if side == "S" else (),)
        ),
        dtype=np.int64,
        count=len(prestate),
    )
    return pd.array(
        [pd.NA if value == _NA_INT else int(value) for value in values],
        dtype="Int64",
    )


def _attach_c7_geometry_fields(
    geometry: pd.DataFrame,
    *,
    lifecycle: pd.DataFrame | None,
    event_prestate: pd.DataFrame,
) -> pd.DataFrame:
    result = geometry.copy()
    key_columns = ["date", "code", "channel_no", "order_id"]
    metadata = pd.DataFrame(index=result.index)
    if lifecycle is not None:
        available = [
            column
            for column in (*key_columns, "ord_type", "submit_price_tick")
            if column in lifecycle
        ]
        if "order_id" in available:
            source = lifecycle.loc[:, available].drop_duplicates(key_columns)
            metadata = result.loc[:, key_columns].merge(
                source, on=key_columns, how="left", validate="one_to_one"
            )
    prestate = event_prestate.loc[
        event_prestate["event_leg"].astype(str).eq("order")
    ].copy()
    prestate["order_id"] = pd.to_numeric(prestate["action_order_id"]).astype("int64")
    prestate["opponent_second_price_tick_pre"] = _second_opponent_prices(prestate)
    prestate_join_keys = (
        key_columns
        if {"date", "code", "channel_no"}.issubset(prestate.columns)
        else ["order_id"]
    )
    prestate_columns = [
        *prestate_join_keys,
        "ord_type",
        "price_tick",
        "opponent_second_price_tick_pre",
    ]
    available = [column for column in prestate_columns if column in prestate]
    prestate_source = prestate.loc[:, available].drop_duplicates(prestate_join_keys)
    state_metadata = result.loc[:, prestate_join_keys].merge(
        prestate_source, on=prestate_join_keys, how="left", validate="one_to_one"
    )
    if metadata.empty:
        metadata = result.loc[:, key_columns].copy()
    lifecycle_type = metadata.get("ord_type", pd.Series(pd.NA, index=result.index))
    lifecycle_price = metadata.get(
        "submit_price_tick", pd.Series(pd.NA, index=result.index)
    )
    state_type = state_metadata.get(
        "ord_type", pd.Series(pd.NA, index=result.index, dtype="object")
    )
    state_price = state_metadata.get(
        "price_tick", pd.Series(pd.NA, index=result.index, dtype="object")
    )
    result["ord_type"] = lifecycle_type.fillna(state_type).astype(str)
    result["submit_price_tick"] = pd.array(
        pd.to_numeric(lifecycle_price, errors="coerce").fillna(
            pd.to_numeric(state_price, errors="coerce")
        ),
        dtype="Int64",
    )
    result["opponent_second_price_tick_pre"] = pd.array(
        state_metadata["opponent_second_price_tick_pre"], dtype="Int64"
    )
    q = pd.to_numeric(result["submit_qty"], errors="coerce").fillna(0).to_numpy(
        dtype=np.int64
    )
    d_numeric = pd.to_numeric(result["opponent_best_qty_pre"], errors="coerce")
    d = d_numeric.fillna(0).to_numpy(dtype=np.int64)
    valid = d_numeric.notna().to_numpy() & (q > 0) & (d > 0)
    relation = np.full(len(result), "indeterminate", dtype=object)
    relation[valid & (q < d)] = "Q<D"
    relation[valid & (q == d)] = "Q=D"
    relation[valid & (q > d)] = "Q>D"
    result["q_relation"] = relation
    result["price_reach"] = [
        classify_price_reach(
            side=side,
            ord_type=order_type,
            submit_price_tick=submit_price,
            opponent_best_price_tick=best,
            opponent_second_price_tick=second,
        )
        for side, order_type, submit_price, best, second in zip(
            result["side"],
            result["ord_type"],
            result["submit_price_tick"],
            result["best_price_tick_pre"],
            result["opponent_second_price_tick_pre"],
            strict=True,
        )
    ]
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


def _ratio_bucket(ratio: float) -> int:
    if ratio < 0.5:
        return 0
    if ratio < 0.8:
        return 1
    if ratio < 0.95:
        return 2
    if ratio < 0.99:
        return 3
    if ratio < 1.0:
        return 4
    if ratio == 1.0:
        return 5
    if ratio < 1.01:
        return 6
    if ratio < 1.05:
        return 7
    if ratio < 1.2:
        return 8
    return 9


_ratio_bucket_kernel = (
    njit(cache=True, inline="always")(_ratio_bucket)
    if njit is not None
    else _ratio_bucket
)


def _ratio_histogram_impl(ratios: np.ndarray) -> np.ndarray:
    result = np.zeros(10, dtype=np.int64)
    for ratio in ratios:
        result[_ratio_bucket_kernel(float(ratio))] += 1
    return result


_ratio_histogram = (
    njit(cache=True, nogil=True)(_ratio_histogram_impl)
    if njit is not None
    else _ratio_histogram_impl
)


def _repair_null_histogram_kernel_impl(
    submit_quantities: np.ndarray,
    grouped_depths: np.ndarray,
    group_offsets: np.ndarray,
    seeds: np.ndarray,
) -> np.ndarray:
    result = np.zeros((len(seeds), 10), dtype=np.int64)
    for replicate in prange(len(seeds)):
        random_state = seed_state(int(seeds[replicate]))
        repaired = grouped_depths.copy()
        for group_position in range(len(group_offsets) - 1):
            start = int(group_offsets[group_position])
            end = int(group_offsets[group_position + 1])
            for position in range(end - 1, start, -1):
                random_state, offset = random_index(
                    random_state, position - start + 1
                )
                other = start + offset
                temporary = repaired[position]
                repaired[position] = repaired[other]
                repaired[other] = temporary
        for position in range(len(repaired)):
            ratio = submit_quantities[position] / repaired[position]
            result[replicate, _ratio_bucket_kernel(ratio)] += 1
    return result


_repair_null_histogram_kernel = (
    njit(cache=True, nogil=True, parallel=True)(_repair_null_histogram_kernel_impl)
    if njit is not None
    else _repair_null_histogram_kernel_impl
)


def _variable_depth_groups_impl(
    values: np.ndarray,
    group_offsets: np.ndarray,
) -> np.ndarray:
    result = np.zeros(len(group_offsets) - 1, dtype=np.bool_)
    for group_position in range(len(result)):
        start = int(group_offsets[group_position])
        end = int(group_offsets[group_position + 1])
        first = values[start]
        for position in range(start + 1, end):
            if values[position] != first:
                result[group_position] = True
                break
    return result


_variable_depth_groups = (
    njit(cache=True, nogil=True)(_variable_depth_groups_impl)
    if njit is not None
    else _variable_depth_groups_impl
)


def local_repair_null_histograms(
    geometry: pd.DataFrame,
    *,
    seeds: Sequence[int],
    block_seconds: int,
) -> np.ndarray:
    """Run all C7.1 local depth-repair replicates on compact arrays."""

    required = (
        "date",
        "code",
        "side",
        "submit_ts",
        "submit_qty",
        "opponent_best_qty_pre",
    )
    _require(geometry, required, name="geometry")
    seed_values = np.asarray(tuple(int(value) for value in seeds), dtype=np.int64)
    if int(block_seconds) <= 0 or not len(seed_values):
        raise ValueError("positive block_seconds and null seeds are required")
    depth = pd.to_numeric(
        geometry["opponent_best_qty_pre"], errors="coerce"
    ).to_numpy(dtype=float)
    finite = np.isfinite(depth)
    selected = geometry.loc[finite].copy()
    if selected.empty:
        return np.zeros((len(seed_values), 10), dtype=np.int64)
    timestamp = pd.to_datetime(selected["submit_ts"], errors="coerce")
    elapsed = (timestamp - timestamp.dt.normalize()).dt.total_seconds()
    blocks = np.floor(elapsed / int(block_seconds)).astype(np.int64).to_numpy()
    dates = pd.factorize(
        selected["date"], sort=True, use_na_sentinel=False
    )[0].astype(np.int64, copy=False)
    codes = pd.factorize(
        selected["code"], sort=True, use_na_sentinel=False
    )[0].astype(np.int64, copy=False)
    sides = pd.factorize(
        selected["side"], sort=True, use_na_sentinel=False
    )[0].astype(np.int64, copy=False)
    source_positions = np.arange(len(selected), dtype=np.int64)
    order = np.lexsort((source_positions, blocks, sides, codes, dates))
    ordered_dates = dates[order]
    ordered_codes = codes[order]
    ordered_sides = sides[order]
    ordered_blocks = blocks[order]
    changes = np.flatnonzero(
        (ordered_dates[1:] != ordered_dates[:-1])
        | (ordered_codes[1:] != ordered_codes[:-1])
        | (ordered_sides[1:] != ordered_sides[:-1])
        | (ordered_blocks[1:] != ordered_blocks[:-1])
    ) + 1
    offsets = np.concatenate(
        (
            np.array([0], dtype=np.int64),
            changes.astype(np.int64, copy=False),
            np.array([len(selected)], dtype=np.int64),
        )
    )
    ordered_submit = pd.to_numeric(selected["submit_qty"]).to_numpy(dtype=float)[
        order
    ]
    ordered_depth = pd.to_numeric(
        selected["opponent_best_qty_pre"]
    ).to_numpy(dtype=float)[order]
    variable_groups = _variable_depth_groups(ordered_depth, offsets)
    group_lengths = np.diff(offsets)
    variable_rows = np.repeat(variable_groups, group_lengths)
    constant_ratios = ordered_submit[~variable_rows] / ordered_depth[~variable_rows]
    constant_histogram = _ratio_histogram(constant_ratios)
    if not variable_rows.any():
        return np.repeat(constant_histogram[None, :], len(seed_values), axis=0)
    variable_lengths = group_lengths[variable_groups]
    variable_offsets = np.concatenate(
        (
            np.array([0], dtype=np.int64),
            np.cumsum(variable_lengths, dtype=np.int64),
        )
    )
    return _repair_null_histogram_kernel(
        ordered_submit[variable_rows],
        ordered_depth[variable_rows],
        variable_offsets,
        seed_values,
    ) + constant_histogram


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
    "classify_price_reach",
    "classify_execution_geometry",
    "classify_execution_geometry_events",
    "classify_execution_geometry_fused",
    "execution_geometry_coverage",
    "local_repair_null",
    "local_repair_null_histograms",
    "ratio_native_bins",
]
