"""完整响应动作的列式准备；数值核保留逐动作表达式和原因顺序。"""
from .formal_text import normalized_text
from functools import lru_cache
import math
from typing import Mapping

import numpy as np
import pandas as pd
from .formal_response_templates import THETA_PRICE_TICKS, THETA_MARKETABILITY_TICKS

try:
    from numba import njit
except ImportError:
    njit = None


_REASONS = ("", "missing_pair_wall_seconds", "missing_pair_event_distance",
    "missing_replacement_qty", "missing_cancel_remaining_before", "invalid_pair_quantity",
    "missing_directed_price_change_ticks", "missing_old_effective_price",
    "missing_opponent_bbo", "missing_new_effective_price")


def _replacement_features(wall, events, quantity, remaining, directed, old_price,
        new_price, bbo, buy, market, theta_wall, theta_events, theta_qty, theta_price, theta_market):
    count = len(wall)
    values = np.full((5, count), np.nan)
    reasons = np.zeros((3, count), dtype=np.uint8)
    for i in range(count):
        t, e, q, r = wall[i], events[i], quantity[i], remaining[i]
        reason = 0
        if not math.isfinite(t):
            reason = 1
        elif not math.isfinite(e):
            reason = 2
        elif not math.isfinite(q):
            reason = 3
        elif not math.isfinite(r):
            reason = 4
        elif t < 0.0 or t > 3.11 or e < 0.0:
            values[0, i] = 0.0
        elif q <= 0.0 or r <= 0.0:
            reason = 5
        elif max(q, r) / min(q, r) - 1.0 > 0.10:
            values[0, i] = 0.0
        else:
            residual = abs(math.log(q / r))
            strength = math.sqrt(math.exp(-t / theta_wall) * math.exp(-e / theta_events)) * math.exp(-residual / theta_qty)
            values[0, i] = min(max(strength, 0.0), 1.0)
        reasons[0, i] = reason
        if math.isfinite(directed[i]):
            values[1, i] = min(max(1.0 - math.exp(-max(directed[i], 0.0) / theta_price), 0.0), 1.0)
            values[4, i] = min(max(1.0 - math.exp(-max(-directed[i], 0.0) / theta_price), 0.0), 1.0)
        else:
            reasons[1, i] = 6
        if not math.isfinite(old_price[i]):
            reasons[2, i] = 7
        elif not math.isfinite(bbo[i]):
            reasons[2, i] = 8
        elif not market[i] and not math.isfinite(new_price[i]):
            reasons[2, i] = 9
        else:
            sign = 1 if buy[i] else -1
            old_m = math.exp(-max(sign * (bbo[i] - old_price[i]), 0.0) / theta_market)
            new_m = 1.0 if market[i] else math.exp(-max(sign * (bbo[i] - new_price[i]), 0.0) / theta_market)
            values[2, i] = min(max(new_m - old_m, 0.0), 1.0)
        if reasons[1, i] == 0 and reasons[2, i] == 0:
            values[3, i] = max(values[1, i], values[2, i])
    return values, reasons


if njit is not None:
    _replacement_features = njit(cache=True, nogil=True)(_replacement_features)


@lru_cache(maxsize=1000)
def _action_reason(pair, price, active):
    pair, price, active = _REASONS[pair], _REASONS[price], _REASONS[active]
    priority = "|".join(sorted({value for value in (price, active) if value}))
    return "|".join(sorted({value for value in (pair, price, priority) if value}))


def _numbers(frame, name, positions=None):
    if name not in frame:
        return np.full(len(frame) if positions is None else len(positions), np.nan)
    values = pd.to_numeric(frame[name], errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan)
    values = values.copy() if positions is None else values[positions]
    values[~np.isfinite(values)] = np.nan
    return values


def _integer_values(frame, name):
    values = frame[name]
    if values.dtype == np.dtype("int64"):
        return values.to_numpy(copy=False)
    return pd.to_numeric(values, errors="raise").to_numpy(dtype=np.int64, na_value=-1)


def encoded_response_actions(lifecycle, prestate, edges, *, theta_wall_seconds, theta_events, theta_qty, input_options=None,
        theta_price_ticks=THETA_PRICE_TICKS, theta_marketability_ticks=THETA_MARKETABILITY_TICKS, raw_units_per_tick=1.0):
    """Return owned arrays for numeric input, or defer unsupported schemas."""
    from .formal_response_templates import (
        _EncodedResponseActions, response_shrink_strength,
        THETA_PRICE_TICKS, THETA_MARKETABILITY_TICKS,
    )
    if njit is None or any(not math.isfinite(float(value)) or float(value) <= 0
            for value in (theta_wall_seconds, theta_events, theta_qty)):
        return None
    if any(not math.isfinite(float(value)) or float(value) <= 0
            for value in (theta_price_ticks, theta_marketability_ticks, raw_units_per_tick)):
        raise ValueError('response actions require positive marketability scale and quote units')
    required = {"order_id", "submit_seq", "submit_ts", "side", "ord_type",
        "effective_price_tick_pre", "terminal_seq", "cancel_events"}
    edge_required = {"cancel_order_id", "replacement_order_id", "replacement_submit_seq", "replacement_submit_ts", "side"}
    if not required.issubset(lifecycle) or (len(edges) and not edge_required.issubset(edges)):
        return None
    for frame, columns in ((lifecycle, ("order_id", "submit_seq")),
            (edges, ("cancel_order_id", "replacement_order_id", "replacement_submit_seq"))):
        if len(frame) and any(frame[name].dtype != np.dtype("int64") for name in columns):
            return None
    numeric_optional = {"effective_price_tick_pre", "terminal_seq", "best_ask_tick_pre", "best_bid_tick_pre", "qty_ahead_pre",
        "abs_delta_t_seconds", "delta_t_seconds", "abs_delta_event_count", "delta_event_count", "replacement_submit_qty",
        "cancel_remaining_before", "directed_price_change_ticks", "abs_log_qty_ratio_residual"}
    for frame in (lifecycle, prestate, edges):
        if any(frame[name].dtype.kind not in "biuf" for name in numeric_optional.intersection(frame)):
            return None
    terminal_column = lifecycle.terminal_seq
    if terminal_column.dtype.kind == "u":
        maximum = terminal_column.max()
        if pd.notna(maximum) and int(maximum) >= 2**63:
            return None
    elif terminal_column.dtype.kind == "f":
        terminal_values = terminal_column.to_numpy(dtype=np.float64, na_value=np.nan)
        valid = ~np.isnan(terminal_values)
        if np.any(valid & (~np.isfinite(terminal_values) | (terminal_values < -(2**63)) | (terminal_values >= 2**63))):
            return None
    elif terminal_column.dtype.kind not in "ib":
        return None
    ids = lifecycle.order_id.to_numpy(dtype=np.int64)
    if lifecycle.order_id.duplicated().any():
        return None
    axis = pd.Index(ids)
    side = lifecycle.side.astype(str).to_numpy()
    order_type = normalized_text(lifecycle.ord_type.astype(str)).to_numpy()
    submit = _integer_values(lifecycle, "submit_seq")
    terminal = _integer_values(lifecycle, "terminal_seq")
    prices = _numbers(lifecycle, "effective_price_tick_pre")
    cancel_positions, sequences, timestamps, shrinks, cancel_reasons = [], [], [], [], []
    for position, cancels in enumerate(lifecycle.cancel_events):
        for cancel in cancels or ():
            if not isinstance(cancel, Mapping):
                continue
            shrink = response_shrink_strength(cancel.get("qty"), cancel.get("remaining_before"))
            cancel_positions.append(position)
            sequences.append(int(cancel.get("seq")))
            timestamps.append(int(pd.Timestamp(cancel.get("ts")).value))
            shrinks.append(shrink.value if shrink.observed else np.nan)
            cancel_reasons.append(shrink.reason)
    cp = np.asarray(cancel_positions, dtype=np.int64)
    n_cancel = len(cp)
    if len(edges):
        old_position = axis.get_indexer(edges.cancel_order_id)
        new_position = axis.get_indexer(edges.replacement_order_id)
        selected = np.flatnonzero((old_position >= 0) & (new_position >= 0))
        old_position, new_position = old_position[selected], new_position[selected]
        edge_side = edges.side.astype(str).to_numpy()[selected]
        edge_seq = edges.replacement_submit_seq.to_numpy(dtype=np.int64)[selected]
        if edges.replacement_submit_ts.dtype.kind != "M":
            return None
        edge_ts = edges.replacement_submit_ts.to_numpy(dtype="datetime64[ns]").view(np.int64)[selected]
    else:
        selected = old_position = new_position = np.empty(0, dtype=np.int64)
        edge_side = np.empty(0, dtype=object)
        edge_seq = edge_ts = np.empty(0, dtype=np.int64)
    total = n_cancel + len(selected)
    action_position = np.concatenate((cp, new_position))
    old_all = np.concatenate((cp, old_position))
    is_replace = np.arange(total) >= n_cancel
    all_side = np.concatenate((side[cp], edge_side))
    side_codes = np.where(all_side == "B", 0, np.where(all_side == "S", 1, -1)).astype(np.int8)
    if len(prestate) and "event_leg" in prestate:
        prestate = prestate.loc[prestate.event_leg.astype(str).eq("order")]
    if len(prestate):
        if "action_order_id" not in prestate or prestate.action_order_id.dtype != np.dtype("int64"):
            return None
        prestate = prestate.drop_duplicates("action_order_id", keep="last")
        pre_positions = pd.Index(prestate.action_order_id).get_indexer(ids[new_position])
        def pre_numbers(name):
            source = _numbers(prestate, name)
            return np.where(pre_positions >= 0, source[np.maximum(pre_positions, 0)], np.nan)
        bbo = np.where(edge_side == "B", pre_numbers("best_ask_tick_pre"), pre_numbers("best_bid_tick_pre"))
        ahead = pre_numbers("qty_ahead_pre")
    else:
        bbo = np.full(len(selected), np.nan)
        ahead = bbo.copy()
    wall_name = "abs_delta_t_seconds" if "abs_delta_t_seconds" in edges else "delta_t_seconds"
    event_name = "abs_delta_event_count" if "abs_delta_event_count" in edges else "delta_event_count"
    wall, event_gap = np.abs(_numbers(edges, wall_name, selected)), np.abs(_numbers(edges, event_name, selected))
    quantity, remaining = _numbers(edges, "replacement_submit_qty", selected), _numbers(edges, "cancel_remaining_before", selected)
    visible_pure = order_type[new_position] == "V"
    market = np.isin(order_type[new_position], ("M", "V"))
    directed = _numbers(edges, "directed_price_change_ticks", selected)
    # The price-amplitude branch is ineligible; its zero contribution leaves
    # the separately proved active branch intact.
    from .visible_candidate_policy import active_policy
    visibility = active_policy()
    public = input_options is not None and input_options.public_order_behavior
    if public:
        visible_pure = ~lifecycle.visible_has_add.to_numpy(bool)[new_position]
        market |= lifecycle.visible_initial_quantity.to_numpy(np.int64)[new_position] > 0
    target_market = visible_pure if public else market
    if public and input_options.public_definition != 'v3':
        target_market = np.zeros(len(selected), dtype=bool)
    if not public:
        directed[visible_pure] = 0.0
    ahead[visible_pure] = 0.0 if public else np.nan
    from .formal_pair_native import current_pair_native_execution, response_features
    feature_kernel = response_features if current_pair_native_execution().enabled else _replacement_features
    features, reason_codes = feature_kernel(wall, event_gap, quantity, remaining,
        directed, prices[old_position], prices[new_position],
        bbo, edge_side == "B", market, float(theta_wall_seconds), float(theta_events), float(theta_qty),
        float(theta_price_ticks), float(theta_marketability_ticks)*float(raw_units_per_tick))
    if public:
        features[1, visible_pure] = (features[2, visible_pure] if input_options.response_variant == 'act'
                                    else features[1, visible_pure])
        features[3, visible_pure] = (features[2, visible_pure] if input_options.response_variant == 'act'
                                    else np.maximum(features[1, visible_pure], features[2, visible_pure]))
        features[4, visible_pure] = 0.0
    if visibility is not None and getattr(visibility, 'version', 2) == 1:
        active = np.clip(visibility.v1_marketability(ids[new_position])-visibility.v1_marketability(ids[old_position]), 0., 1.)
        features[2] = active
        reason_codes[2] = 0
        features[3] = np.maximum(features[1], active)
    def numeric_tail(values, prefix=np.nan):
        return np.concatenate((np.full(n_cancel, prefix), values))
    reasons = np.asarray(cancel_reasons + [_action_reason(int(a), int(b), int(c))
        for a, b, c in reason_codes.T], dtype=object)
    return _EncodedResponseActions((action_position, ids[action_position], ids[old_all], side_codes,
        np.concatenate((np.asarray(sequences, dtype=np.int64), edge_seq)),
        np.concatenate((np.asarray(timestamps, dtype=np.int64), edge_ts)), is_replace,
        numeric_tail(features[0], 1.), submit[old_all], terminal[old_all], prices[old_all],
        numeric_tail(prices[new_position]), numeric_tail(ahead), np.concatenate((np.zeros(n_cancel, dtype=bool), target_market)),
        numeric_tail(features[1]), numeric_tail(features[3]), np.concatenate((np.asarray(shrinks), features[4]))),
        audit_columns={"pair_wall_seconds": numeric_tail(wall), "pair_event_distance": numeric_tail(event_gap),
            "replacement_quantity": numeric_tail(quantity), "remaining_quantity": numeric_tail(remaining),
            "residual_log_quantity_distance": numeric_tail(_numbers(edges, "abs_log_qty_ratio_residual", selected)),
            "channel_active": numeric_tail(features[2]), "channel_shrink": np.concatenate((np.asarray(shrinks), np.full(len(selected), np.nan))),
            "unobservable_reason": reasons})


@lru_cache(maxsize=1)
def prepare_response_action_kernel():
    if njit is None:
        return
    from numba import types
    floating = types.Array(types.float64, 1, "A", readonly=True)
    boolean = types.Array(types.boolean, 1, "A", readonly=True)
    _replacement_features.compile((floating,) * 8 + (boolean,) * 2 + (types.float64,) * 5)
    _replacement_features.disable_compile()
