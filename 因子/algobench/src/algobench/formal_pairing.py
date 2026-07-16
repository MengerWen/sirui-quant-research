"""Scale-free PLAN §3.8 cancel/replacement candidates and matching solvers.

Candidate construction is deliberately independent of calibrated kernel
scales.  The wide wall/event limits are computational crop guards only;
economic scales and weights are applied later by formal scorers.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Mapping

import numpy as np
import pandas as pd

from .formal_primitives import (
    link_score_full,
    link_score_minus_price,
    stretched_exponential_kernel,
)


PAIR_CANDIDATE_SCHEMA_VERSION = "pair_candidates_v1"
DEFAULT_SEGMENT_ID = "continuous_0930_1030"
PAIR_CANDIDATE_COLUMNS = (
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


def build_pair_candidates(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    source_events: pd.DataFrame | None = None,
    max_wall_seconds: float = 300.0,
    max_event_count: int = 100_000,
) -> pd.DataFrame:
    """Collect legal same-side candidates around every evidence cancellation.

    ``max_wall_seconds`` and ``max_event_count`` are intentionally wide crop
    limits, not kernel scales.  When the caller supplies an explicit segment
    column (``trading_segment_id``, ``segment_id``, or ``phase``), both events
    must belong to the same segment.  A supplied suspension marker disables
    all pairing for that stock-day.
    """

    wall_limit = _positive(max_wall_seconds, "max_wall_seconds")
    event_limit = _positive_integer(max_event_count, "max_event_count")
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
        return _empty_pair_candidates()

    segment_by_seq, explicit_segments, suspended = _segment_map(source_events)
    if suspended:
        return _empty_pair_candidates()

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
                cancel_seq, segment_by_seq=segment_by_seq, explicit=explicit_segments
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
                old_price = _optional_positive(old.submit_price_tick)
                new_price = _optional_positive(replacement.submit_price_tick)
                spread = spread_by_cancel.get((cancel_seq, int(old.order_id)), math.nan)
                price_values = _price_components(old_side, old_price, new_price, spread)
                signed_event_distance = (
                    float(event_distance)
                    if raw_seq_delta > 0
                    else -float(event_distance)
                    if raw_seq_delta < 0
                    else 0.0
                )
                rows.append(
                    {
                        "schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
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

    result = pd.DataFrame(rows, columns=PAIR_CANDIDATE_COLUMNS)
    if not result.empty and result.duplicated(list(_EDGE_KEY)).any():
        raise ValueError("pair candidate construction produced duplicate edge keys")
    return _normalise_pair_candidates(result)


def filter_candidate_sequence(candidates: pd.DataFrame, sequence: str) -> pd.DataFrame:
    """Return candidates allowed by one formal sequence version."""

    value = str(sequence).strip().lower()
    if value.startswith("seq_"):
        value = value.removeprefix("seq_")
    if value == "both":
        allowed = {"cancel_first", "replace_first"}
    elif value in {"cancel_first", "replace_first"}:
        allowed = {value}
    else:
        raise ValueError(f"unsupported sequence mode: {sequence!r}")
    return candidates.loc[candidates["sequence_mode"].isin(allowed)].copy()


def score_candidate_components(
    candidates: pd.DataFrame,
    *,
    theta_wall_seconds: float,
    theta_events: float,
    theta_qty: float,
    theta_price: float,
    p: float = 1.0,
    w_t: float = 1.0,
    w_q: float = 1.0,
    w_p: float = 1.0,
    quantity_component: str = "cancelled",
    include_price: bool = True,
) -> pd.DataFrame:
    """Apply calibrated kernels to a copy of the scale-free component table."""

    required = {
        "abs_delta_t_seconds",
        "abs_delta_event_count",
        "abs_log_qty_ratio_cancelled",
        "abs_log_qty_ratio_residual",
        "price_distance_spread_units",
    }
    _require_columns(candidates, required, "candidates")
    wall_scale = _positive(theta_wall_seconds, "theta_wall_seconds")
    event_scale = _positive(theta_events, "theta_events")
    qty_scale = _positive(theta_qty, "theta_qty")
    price_scale = _positive(theta_price, "theta_price")
    power = _positive(p, "p")
    for value, name in ((w_t, "w_t"), (w_q, "w_q"), (w_p, "w_p")):
        if float(value) < 0:
            raise ValueError(f"{name} must be non-negative")
    quantity_column = {
        "cancelled": "abs_log_qty_ratio_cancelled",
        "residual": "abs_log_qty_ratio_residual",
    }.get(str(quantity_component))
    if quantity_column is None:
        raise ValueError(f"unsupported quantity component: {quantity_component!r}")

    result = candidates.copy()
    wall = pd.to_numeric(result["abs_delta_t_seconds"], errors="coerce").map(
        lambda value: stretched_exponential_kernel(value, theta=wall_scale, p=power)
        if pd.notna(value)
        else math.nan
    )
    event = pd.to_numeric(result["abs_delta_event_count"], errors="coerce").map(
        lambda value: stretched_exponential_kernel(value, theta=event_scale, p=power)
        if pd.notna(value)
        else math.nan
    )
    result["time_similarity"] = np.sqrt(wall * event)
    result["quantity_similarity"] = np.exp(
        -pd.to_numeric(result[quantity_column], errors="coerce") / qty_scale
    )
    result["price_similarity"] = np.exp(
        -pd.to_numeric(result["price_distance_spread_units"], errors="coerce")
        / price_scale
    )

    def edge_score(row: object) -> float:
        if pd.isna(row.time_similarity) or pd.isna(row.quantity_similarity):
            return math.nan
        if include_price:
            if pd.isna(row.price_similarity):
                return math.nan
            return link_score_full(
                True,
                float(row.time_similarity),
                float(row.quantity_similarity),
                float(row.price_similarity),
                w_t=float(w_t),
                w_q=float(w_q),
                w_p=float(w_p),
            )
        return link_score_minus_price(
            True,
            float(row.time_similarity),
            float(row.quantity_similarity),
            w_t=float(w_t),
            w_q=float(w_q),
        )

    result["edge_score"] = [edge_score(row) for row in result.itertuples(index=False)]
    return result


def match_candidate_edges(
    scored_edges: pd.DataFrame,
    *,
    mode: str,
    score_column: str = "edge_score",
) -> pd.DataFrame:
    """Select deterministic local, mutual, or maximum-weight 1:1 edges."""

    _require_columns(
        scored_edges,
        {
            "cancel_order_id",
            "cancel_seq",
            "replacement_order_id",
            "replacement_submit_seq",
            "abs_delta_t_seconds",
            score_column,
        },
        "scored_edges",
    )
    if scored_edges.empty:
        return scored_edges.copy()
    frame = scored_edges.copy()
    frame[score_column] = pd.to_numeric(frame[score_column], errors="coerce")
    frame = frame.loc[frame[score_column].notna()].copy()
    invalid = ~frame[score_column].between(0.0, 1.0, inclusive="both")
    if invalid.any():
        raise ValueError("edge scores must be inside [0, 1]")
    if frame.duplicated(list(_EDGE_KEY)).any():
        raise ValueError("scored edge keys must be unique")
    if frame.empty:
        return frame

    value = str(mode).strip().lower()
    if value.startswith("match_"):
        value = value.removeprefix("match_")
    ordered = _ordered_edges(frame, score_column)
    left_key = ["cancel_order_id", "cancel_seq"]
    if value == "local_best":
        selected = ordered.drop_duplicates(left_key, keep="first")
    elif value == "mutual_best":
        left_best = ordered.drop_duplicates(left_key, keep="first")
        right_best = ordered.drop_duplicates(["replacement_order_id"], keep="first")
        selected_keys = set(map(tuple, right_best[list(_EDGE_KEY)].itertuples(index=False, name=None)))
        selected = left_best.loc[
            [tuple(row) in selected_keys for row in left_best[list(_EDGE_KEY)].itertuples(index=False, name=None)]
        ]
    elif value == "global1to1":
        selected = _global_one_to_one(ordered, score_column)
    else:
        raise ValueError(f"unsupported matching mode: {mode!r}")
    return selected.sort_values(
        ["cancel_order_id", "cancel_seq", "replacement_order_id"], kind="mergesort"
    ).reset_index(drop=True)


def write_pair_candidates(frame: pd.DataFrame, path: str | Path) -> Path:
    """Atomically persist one component table without dataframe attrs."""

    target = Path(path)
    normalised = _normalise_pair_candidates(frame)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    normalised.to_parquet(temporary, index=False)
    temporary.replace(target)
    return target


def read_pair_candidates(path: str | Path) -> pd.DataFrame:
    """Read and validate a persisted scale-free component table."""

    source = Path(path)
    result = _normalise_pair_candidates(pd.read_parquet(source))
    versions = result["schema_version"].dropna().unique().tolist()
    if versions not in ([], [PAIR_CANDIDATE_SCHEMA_VERSION]):
        raise ValueError(f"unsupported pair candidate schema versions: {versions}")
    return result


def _global_one_to_one(ordered: pd.DataFrame, score_column: str) -> pd.DataFrame:
    from scipy.optimize import linear_sum_assignment

    left_nodes = sorted(
        set(
            zip(
                ordered["cancel_order_id"].astype(int),
                ordered["cancel_seq"].astype(int),
            )
        )
    )
    right_nodes = sorted(ordered["replacement_order_id"].astype(int).unique().tolist())
    left_index = {node: idx for idx, node in enumerate(left_nodes)}
    right_index = {node: idx for idx, node in enumerate(right_nodes)}
    # One private dummy column per left node permits every cancellation to stay unmatched.
    weights = np.zeros((len(left_nodes), len(right_nodes) + len(left_nodes)), dtype="float64")
    row_lookup: dict[tuple[int, int], int] = {}
    for preference_rank, (row_index, row) in enumerate(ordered.iterrows()):
        left = left_index[(int(row["cancel_order_id"]), int(row["cancel_seq"]))]
        right = right_index[int(row["replacement_order_id"])]
        tie_bonus = 1e-12 / float(preference_rank + 1)
        weight = float(row[score_column]) + tie_bonus
        if weight > weights[left, right]:
            weights[left, right] = weight
            row_lookup[(left, right)] = int(row_index)
    assigned_left, assigned_right = linear_sum_assignment(weights, maximize=True)
    indices = [
        row_lookup[(left, right)]
        for left, right in zip(assigned_left, assigned_right)
        if right < len(right_nodes) and (left, right) in row_lookup and weights[left, right] > 0
    ]
    return ordered.loc[indices].copy()


def _ordered_edges(frame: pd.DataFrame, score_column: str) -> pd.DataFrame:
    return frame.sort_values(
        [
            score_column,
            "abs_delta_t_seconds",
            "replacement_submit_seq",
            "replacement_order_id",
            "cancel_order_id",
            "cancel_seq",
        ],
        ascending=[False, True, True, True, True, True],
        kind="mergesort",
    )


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
        qty = before - after if before is not None and after is not None else _optional_non_negative(event.get("qty"))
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
    return segment_by_seq.get(seq) if explicit else DEFAULT_SEGMENT_ID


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
        "price_distance_spread_units": float(distance / denominator)
        if math.isfinite(denominator)
        else math.nan,
    }


def _normalise_pair_candidates(frame: pd.DataFrame) -> pd.DataFrame:
    missing = sorted(set(PAIR_CANDIDATE_COLUMNS) - set(frame.columns))
    extra = sorted(set(frame.columns) - set(PAIR_CANDIDATE_COLUMNS))
    if missing or extra:
        raise ValueError(f"pair candidate columns mismatch; missing={missing} extra={extra}")
    result = frame.loc[:, PAIR_CANDIDATE_COLUMNS].copy()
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
    result.attrs["pair_candidate_schema_version"] = PAIR_CANDIDATE_SCHEMA_VERSION
    return result.reset_index(drop=True)


def _empty_pair_candidates() -> pd.DataFrame:
    raw = pd.DataFrame({column: pd.Series(dtype="object") for column in PAIR_CANDIDATE_COLUMNS})
    return _normalise_pair_candidates(raw)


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
