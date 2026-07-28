"""Frozen ``bbb9125`` scalar pair-candidate oracle used only by tests.

Keep the candidate loop and formulas independent from the production
columnar implementation.  This module deliberately preserves the original
33-column v1 surface so schema migration tests can compare canonical values.
"""

from __future__ import annotations

import math
from typing import Mapping

import pandas as pd

from algobench.formal_candidate_gates import (
    CandidateGateConfig,
    evaluate_price_gate,
    quantity_gate_distances,
)

REFERENCE_SCHEMA_VERSION = "pair_candidates_v1"
REFERENCE_COLUMNS = (
    "schema_version",
    "date",
    "code",
    "channel_no",
    "cancel_order_id",
    "cancel_seq",
    "cancel_ts",
    "replacement_order_id",
    "replacement_submit_seq",
    "replacement_submit_ts",
    "side",
    "sequence_mode",
    "cancel_segment_id",
    "replacement_segment_id",
    "delta_t_seconds",
    "delta_event_count",
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "cancel_event_qty",
    "cancel_remaining_before",
    "cancel_remaining_after",
    "replacement_submit_qty",
    "abs_log_qty_ratio_cancelled",
    "abs_log_qty_ratio_residual",
    "old_price_tick",
    "new_price_tick",
    "price_change_ticks",
    "directed_price_change_ticks",
    "abs_price_diff_ticks",
    "cancel_spread_ticks_pre",
    "price_distance_spread_units",
    "replace_live_at_cancel",
    "replace_traded_before_cancel",
)
_INTEGER_COLUMNS = (
    "channel_no",
    "cancel_order_id",
    "cancel_seq",
    "replacement_order_id",
    "replacement_submit_seq",
)
_FLOAT_COLUMNS = (
    "delta_t_seconds",
    "delta_event_count",
    "abs_delta_t_seconds",
    "abs_delta_event_count",
    "cancel_event_qty",
    "cancel_remaining_before",
    "cancel_remaining_after",
    "replacement_submit_qty",
    "abs_log_qty_ratio_cancelled",
    "abs_log_qty_ratio_residual",
    "old_price_tick",
    "new_price_tick",
    "price_change_ticks",
    "directed_price_change_ticks",
    "abs_price_diff_ticks",
    "cancel_spread_ticks_pre",
    "price_distance_spread_units",
)
_BOOLEAN_COLUMNS = ("replace_live_at_cancel", "replace_traded_before_cancel")
_EDGE_KEY = ("cancel_order_id", "cancel_seq", "replacement_order_id")
_DEFAULT_SEGMENT_ID = "continuous_0930_1030"


def reference_build_pair_candidates(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    source_events: pd.DataFrame | None = None,
    max_wall_seconds: float = 300.0,
    max_event_count: int = 100_000,
    candidate_gate_config: CandidateGateConfig | None = None,
    raw_units_per_tick: int = 100,
) -> pd.DataFrame:
    """Return the frozen scalar v1 candidate table from revision ``bbb9125``."""

    wall_limit = _positive(max_wall_seconds, "max_wall_seconds")
    event_limit = _positive_integer(max_event_count, "max_event_count")
    gate_config = candidate_gate_config or CandidateGateConfig(
        pair_horizon_seconds=wall_limit,
        event_horizon=event_limit,
    )
    _require_columns(
        lifecycle,
        {
            "date",
            "code",
            "channel_no",
            "order_id",
            "submit_seq",
            "submit_ts",
            "side",
            "submit_price_tick",
            "submit_qty",
            "trade_events",
            "cancel_events",
        },
        "lifecycle",
    )
    _require_columns(
        event_prestate,
        {"seq", "event_leg", "action_order_id", "spread_ticks_pre"},
        "event_prestate",
    )
    if lifecycle.empty:
        return _empty()

    segment_by_seq, explicit_segments, suspended = _segment_map(source_events)
    if suspended:
        return _empty()

    work = lifecycle.copy()
    work["submit_ts"] = pd.to_datetime(work["submit_ts"], errors="coerce")
    work["submit_seq"] = pd.to_numeric(work["submit_seq"], errors="coerce")
    work["order_id"] = pd.to_numeric(work["order_id"], errors="coerce")
    if work[["submit_ts", "submit_seq", "order_id"]].isna().any().any():
        raise ValueError("lifecycle contains invalid submit identity fields")
    if work["order_id"].duplicated().any():
        raise ValueError("pair candidate lifecycle requires unique order_id")
    work = work.sort_values("submit_seq", kind="mergesort").reset_index(drop=True)
    orders = list(work.itertuples(index=False))
    spread_by_cancel = _cancel_spread_map(event_prestate)

    rows: list[dict[str, object]] = []
    for old in orders:
        old_side = _side(old.side)
        if old_side is None:
            continue
        old_submit_seq = int(old.submit_seq)
        old_submit_ts = pd.Timestamp(old.submit_ts)
        for cancel in _event_dicts(old.cancel_events):
            cancel_seq = _optional_integer(cancel.get("seq"))
            cancel_ts = _optional_timestamp(cancel.get("ts"))
            remaining_before = _optional_non_negative(cancel.get("remaining_before"))
            remaining_after = _optional_non_negative(cancel.get("remaining_after"))
            if (
                cancel_seq is None
                or cancel_ts is None
                or remaining_before is None
                or remaining_after is None
                or remaining_after > remaining_before
            ):
                continue
            cancelled_event_qty = remaining_before - remaining_after
            if cancelled_event_qty <= 0:
                continue
            cancel_segment = _segment_for(
                cancel_seq,
                segment_by_seq=segment_by_seq,
                explicit=explicit_segments,
            )
            if cancel_segment is None:
                continue

            for replacement in orders:
                replacement_id = int(replacement.order_id)
                if replacement_id == int(old.order_id) or _side(replacement.side) != old_side:
                    continue
                replacement_seq = int(replacement.submit_seq)
                replacement_ts = pd.Timestamp(replacement.submit_ts)
                if replacement_seq <= old_submit_seq or replacement_ts < old_submit_ts:
                    continue
                delta_seconds = (replacement_ts - cancel_ts).total_seconds()
                raw_seq_delta = replacement_seq - cancel_seq
                event_distance = max(abs(raw_seq_delta) - 1, 0)
                if abs(delta_seconds) > wall_limit or event_distance > event_limit:
                    continue
                replacement_segment = _segment_for(
                    replacement_seq,
                    segment_by_seq=segment_by_seq,
                    explicit=explicit_segments,
                )
                if replacement_segment is None or replacement_segment != cancel_segment:
                    continue

                live_at_cancel, traded_before_cancel = _replacement_overlap_state(
                    replacement, cancel_seq
                )
                if replacement_seq > cancel_seq and replacement_ts >= cancel_ts:
                    sequence_mode = "cancel_first"
                elif (
                    old_submit_seq < replacement_seq < cancel_seq
                    and old_submit_ts <= replacement_ts <= cancel_ts
                    and (live_at_cancel or traded_before_cancel)
                ):
                    sequence_mode = "replace_first"
                else:
                    continue

                replacement_qty = _optional_non_negative(replacement.submit_qty)
                if replacement_qty is None or replacement_qty <= 0:
                    continue
                quantity_gate = quantity_gate_distances(
                    replacement_qty,
                    cancelled_event_qty,
                    remaining_before,
                )
                if not math.isfinite(quantity_gate.fraction):
                    continue
                if (
                    gate_config.quantity_gate_fraction is not None
                    and quantity_gate.fraction
                    > gate_config.quantity_gate_fraction
                ):
                    continue
                old_price = _optional_positive(old.submit_price_tick)
                new_price = _optional_positive(replacement.submit_price_tick)
                opponent = (
                    getattr(replacement, "pre_best_ask_tick", math.nan)
                    if old_side == "B"
                    else getattr(
                        replacement,
                        "pre_best_bid_tick",
                        math.nan,
                    )
                )
                price_gate = evaluate_price_gate(
                    side=old_side,
                    cancel_ord_type=getattr(old, "ord_type", ""),
                    replacement_ord_type=getattr(
                        replacement, "ord_type", ""
                    ),
                    cancel_price_tick=old.submit_price_tick,
                    replacement_price_tick=replacement.submit_price_tick,
                    replacement_best_opponent_tick_pre=opponent,
                    replacement_effective_price_tick_pre=getattr(
                        replacement,
                        "effective_price_tick_pre",
                        math.nan,
                    ),
                    limit_price_gate_ticks=(
                        gate_config.limit_price_gate_ticks
                        if gate_config.limit_price_gate_ticks is not None
                        else 2**31 - 1
                    ),
                    raw_units_per_tick=raw_units_per_tick,
                )
                if not price_gate.accepted:
                    continue
                spread = spread_by_cancel.get((cancel_seq, int(old.order_id)), math.nan)
                price_values = _price_components(
                    old_side,
                    (
                        old_price / raw_units_per_tick
                        if old_price is not None
                        else None
                    ),
                    (
                        new_price / raw_units_per_tick
                        if new_price is not None
                        else None
                    ),
                    spread / raw_units_per_tick,
                )
                signed_event_distance = (
                    float(event_distance)
                    if raw_seq_delta > 0
                    else -float(event_distance)
                    if raw_seq_delta < 0
                    else 0.0
                )
                rows.append(
                    {
                        "schema_version": REFERENCE_SCHEMA_VERSION,
                        "date": str(old.date),
                        "code": str(old.code),
                        "channel_no": int(old.channel_no),
                        "cancel_order_id": int(old.order_id),
                        "cancel_seq": cancel_seq,
                        "cancel_ts": cancel_ts,
                        "replacement_order_id": replacement_id,
                        "replacement_submit_seq": replacement_seq,
                        "replacement_submit_ts": replacement_ts,
                        "side": old_side,
                        "sequence_mode": sequence_mode,
                        "cancel_segment_id": str(cancel_segment),
                        "replacement_segment_id": str(replacement_segment),
                        "delta_t_seconds": float(delta_seconds),
                        "delta_event_count": signed_event_distance,
                        "abs_delta_t_seconds": abs(float(delta_seconds)),
                        "abs_delta_event_count": float(event_distance),
                        "cancel_event_qty": float(cancelled_event_qty),
                        "cancel_remaining_before": float(remaining_before),
                        "cancel_remaining_after": float(remaining_after),
                        "replacement_submit_qty": float(replacement_qty),
                        "abs_log_qty_ratio_cancelled": _abs_log_ratio(
                            replacement_qty, cancelled_event_qty
                        ),
                        "abs_log_qty_ratio_residual": _abs_log_ratio(
                            replacement_qty, remaining_before
                        ),
                        **price_values,
                        "replace_live_at_cancel": bool(live_at_cancel),
                        "replace_traded_before_cancel": bool(traded_before_cancel),
                    }
                )

    result = pd.DataFrame(rows, columns=REFERENCE_COLUMNS)
    if not result.empty and result.duplicated(list(_EDGE_KEY)).any():
        raise ValueError("pair candidate construction produced duplicate edge keys")
    return _normalise(result)


def _replacement_overlap_state(replacement: object, cancel_seq: int) -> tuple[bool, bool]:
    remaining = _optional_non_negative(getattr(replacement, "submit_qty", None))
    if remaining is None:
        return False, False
    traded = False
    children: list[tuple[int, str, float]] = []
    for event in _event_dicts(getattr(replacement, "trade_events", [])):
        seq = _optional_integer(event.get("seq"))
        qty = _optional_non_negative(event.get("qty"))
        if seq is not None and qty is not None and seq <= cancel_seq:
            children.append((seq, "trade", qty))
    for event in _event_dicts(getattr(replacement, "cancel_events", [])):
        seq = _optional_integer(event.get("seq"))
        if seq is None or seq > cancel_seq:
            continue
        before = _optional_non_negative(event.get("remaining_before"))
        after = _optional_non_negative(event.get("remaining_after"))
        qty = (
            before - after
            if before is not None and after is not None
            else _optional_non_negative(event.get("qty"))
        )
        if qty is not None:
            children.append((seq, "cancel", qty))
    for _, kind, qty in sorted(children):
        remaining -= qty
        traded |= kind == "trade" and qty > 0
    return remaining > 0, traded


def _cancel_spread_map(event_prestate: pd.DataFrame) -> dict[tuple[int, int], float]:
    cancel = event_prestate.loc[event_prestate["event_leg"].astype(str).eq("cancel")].copy()
    values: dict[tuple[int, int], float] = {}
    for row in cancel.itertuples(index=False):
        seq = _optional_integer(row.seq)
        order_id = _optional_integer(row.action_order_id)
        spread = _optional_non_negative(row.spread_ticks_pre)
        if seq is None or order_id is None:
            continue
        key = (seq, order_id)
        if key in values:
            raise ValueError(f"duplicate cancellation pre-state row: {key}")
        values[key] = float(spread) if spread is not None else math.nan
    return values


def _segment_map(
    source_events: pd.DataFrame | None,
) -> tuple[Mapping[int, str], bool, bool]:
    if source_events is None:
        return {}, False, False
    if "is_suspended" in source_events.columns:
        suspended = source_events["is_suspended"].astype("boolean").fillna(False)
        if bool(suspended.any()):
            return {}, True, True
    segment_column = next(
        (
            column
            for column in ("trading_segment_id", "segment_id", "phase")
            if column in source_events.columns
        ),
        None,
    )
    if segment_column is None:
        return {}, False, False
    if "seq" not in source_events.columns:
        raise ValueError("source_events with explicit segments must contain seq")
    values: dict[int, str] = {}
    for row in source_events[["seq", segment_column]].itertuples(index=False, name=None):
        seq = _optional_integer(row[0])
        segment = str(row[1]).strip() if not pd.isna(row[1]) else ""
        if seq is None or not segment:
            continue
        previous = values.get(seq)
        if previous is not None and previous != segment:
            raise ValueError(f"conflicting trading segment for seq={seq}")
        values[seq] = segment
    return values, True, False


def _segment_for(
    seq: int, *, segment_by_seq: Mapping[int, str], explicit: bool
) -> str | None:
    return segment_by_seq.get(seq) if explicit else _DEFAULT_SEGMENT_ID


def _price_components(
    side: str,
    old_price: float | None,
    new_price: float | None,
    spread: float,
) -> dict[str, float]:
    if old_price is None or new_price is None:
        return {
            "old_price_tick": math.nan,
            "new_price_tick": math.nan,
            "price_change_ticks": math.nan,
            "directed_price_change_ticks": math.nan,
            "abs_price_diff_ticks": math.nan,
            "cancel_spread_ticks_pre": float(spread),
            "price_distance_spread_units": math.nan,
        }
    change = new_price - old_price
    directed = change if side == "B" else -change
    distance = abs(change)
    denominator = max(1.0, float(spread)) if math.isfinite(float(spread)) else math.nan
    return {
        "old_price_tick": float(old_price),
        "new_price_tick": float(new_price),
        "price_change_ticks": float(change),
        "directed_price_change_ticks": float(directed),
        "abs_price_diff_ticks": float(distance),
        "cancel_spread_ticks_pre": float(spread),
        "price_distance_spread_units": (
            float(distance / denominator) if math.isfinite(denominator) else math.nan
        ),
    }


def _normalise(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.loc[:, REFERENCE_COLUMNS].copy()
    for column in _INTEGER_COLUMNS:
        result[column] = pd.to_numeric(result[column], errors="raise").astype("int64")
    for column in _FLOAT_COLUMNS:
        result[column] = pd.to_numeric(result[column], errors="coerce").astype("float64")
    for column in _BOOLEAN_COLUMNS:
        result[column] = result[column].astype("boolean").fillna(False).astype(bool)
    for column in ("cancel_ts", "replacement_submit_ts"):
        result[column] = pd.to_datetime(result[column], errors="raise")
    for column in (
        "schema_version",
        "date",
        "code",
        "side",
        "sequence_mode",
        "cancel_segment_id",
        "replacement_segment_id",
    ):
        result[column] = result[column].astype("object")
    result.attrs["pair_candidate_schema_version"] = REFERENCE_SCHEMA_VERSION
    return result.reset_index(drop=True)


def _empty() -> pd.DataFrame:
    return _normalise(
        pd.DataFrame({column: pd.Series(dtype="object") for column in REFERENCE_COLUMNS})
    )


def _abs_log_ratio(numerator: float, denominator: float, epsilon: float = 1e-12) -> float:
    return abs(math.log((float(numerator) + epsilon) / (float(denominator) + epsilon)))


def _event_dicts(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [event for event in value if isinstance(event, dict)]


def _side(value: object) -> str | None:
    text = str(value).strip().upper()
    return text if text in {"B", "S"} else None


def _optional_timestamp(value: object) -> pd.Timestamp | None:
    timestamp = pd.Timestamp(value)
    return None if pd.isna(timestamp) else timestamp


def _optional_integer(value: object) -> int | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if math.isfinite(number) and number.is_integer() else None


def _optional_non_negative(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _optional_positive(value: object) -> float | None:
    number = _optional_non_negative(value)
    return number if number is not None and number > 0 else None


def _positive(value: object, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be positive") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be positive")
    return number


def _positive_integer(value: object, name: str) -> int:
    number = _positive(value, name)
    if not number.is_integer():
        raise ValueError(f"{name} must be an integer")
    return int(number)


def _require_columns(frame: pd.DataFrame, required: set[str], name: str) -> None:
    missing = sorted(required - set(frame.columns))
    if missing:
        raise KeyError(f"{name} is missing required columns: {missing}")
