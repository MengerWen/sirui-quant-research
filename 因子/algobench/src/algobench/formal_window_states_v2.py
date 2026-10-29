"""按固定墙钟路径与事件盘口生成十二个正式L4状态。"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy.stats import kurtosis

from .formal_contexts import WindowStateResult
from .formal_open5m_observation import (
    MIN_MOMENT_CHANGES, MIN_PATH_COVERAGE, MOMENT_VARIANCE_FLOOR,
    grid_from_causal_quote_rows, causal_quote_rows, quote_microprice_spread,
)


WINDOW_STATE_IDS_V2 = (
    "z02_return_excess_kurtosis", "z03_realized_semivariance_balance",
    "z04_contiguous_path_efficiency", "z05_max_drawdown_strength",
    "z05b_max_runup_strength", "z06_trade_price_concentration",
    "z07_trade_direction_price_change_alignment", "z08_spread_normalized_realized_volatility",
    "z09_detected_jump_path_share", "z10_trade_count_impact_illiquidity",
    "z11_time_weighted_spread_wide", "z12_time_weighted_two_sided_depth_thinness",
)


def _window_event_inputs(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ("ts", "event_pos", "seq", "best_bid_tick_pre", "best_ask_tick_pre",
        "best_bid_qty_pre", "best_ask_qty_pre", "bid_depth_topn_pre", "ask_depth_topn_pre",
        "event_leg", "price_tick", "trade_price_tick", "trade_direction", "last_trade_direction_pre")
    source = pd.DataFrame(frame, copy=False)
    return source.loc[:, [name for name in columns if name in source]]


def build_window_states_v2(event_prestate: pd.DataFrame, *, lambda_rv: float | None, bid_depth_scale: float | None, ask_depth_scale: float | None, raw_units_per_tick: float, trade_price_concentration: bool = True, state_ids=None, _temporal_quote_rows=None) -> WindowStateResult:
    if _temporal_quote_rows is None:
        from .replay_options import temporal_quote_frame
        try:
            _temporal_quote_rows = temporal_quote_frame(event_prestate, columns=(
                "ts", "event_pos", "seq", "best_bid_tick_pre", "best_ask_tick_pre",
                "best_bid_qty_pre", "best_ask_qty_pre", "bid_depth_topn_pre", "ask_depth_topn_pre"))
        except KeyError:
            # 外部后态可以只含所选状态所需的列，沿用完整读取的验证。
            _temporal_quote_rows = temporal_quote_frame(event_prestate)
    ids = WINDOW_STATE_IDS_V2 if state_ids is None else tuple(state_ids)
    if len(set(ids)) != len(ids) or any(name not in WINDOW_STATE_IDS_V2 for name in ids):
        raise ValueError("selected window-state inventory differs")
    required_scales = [("raw_units_per_tick", raw_units_per_tick)]
    if set(ids).intersection({"z03_realized_semivariance_balance", "z09_detected_jump_path_share"}):
        required_scales.append(("lambda_rv", lambda_rv))
    if "z12_time_weighted_two_sided_depth_thinness" in ids:
        required_scales.extend((("bid_depth_scale", bid_depth_scale), ("ask_depth_scale", ask_depth_scale)))
    for name, value in required_scales:
        if value is None or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be a frozen positive finite scale")
    values, coverage = np.zeros(len(ids)), np.zeros(len(ids), dtype=bool)
    positions = {name[:name.index("_")]: i for i, name in enumerate(ids)}
    telemetry: dict[str, object] = {"observation_schema": "open5m_spread_normalized_observation_v1", "lambda_RV": lambda_rv, "bid_depth_scale": bid_depth_scale, "ask_depth_scale": ask_depth_scale,
        "computed_state_ids": list(ids), "skipped_state_ids": [name for name in WINDOW_STATE_IDS_V2 if name not in ids]}

    def publish(token, value):
        if token in positions and math.isfinite(value):
            values[positions[token]], coverage[positions[token]] = value, True

    rows = causal_quote_rows(_window_event_inputs(event_prestate))
    from .visible_candidate_policy import active_policy
    visibility = active_policy()
    if visibility is not None and visibility.version == 2:
        rows = visibility.window_trade_rows(rows, raw_units_per_tick=raw_units_per_tick)
    grid_rows = rows if _temporal_quote_rows is None else causal_quote_rows(_temporal_quote_rows)
    grid = grid_from_causal_quote_rows(grid_rows, raw_units_per_tick=raw_units_per_tick)
    if rows.empty or not len(grid.timestamps_ns):
        return WindowStateResult(ids, values, coverage, telemetry)
    times = pd.to_datetime(rows.ts).to_numpy(dtype="datetime64[ns]").astype(np.int64)
    start, end = grid.timestamps_ns[0], grid.timestamps_ns[0] + 300_000_000_000
    inside = (times >= start) & (times < end)
    rows, times = rows.loc[inside].reset_index(drop=True), times[inside]
    temporal = None
    if _temporal_quote_rows is not None:
        temporal = grid_rows.set_index('event_pos').loc[rows.event_pos].reset_index()
    returns = grid.changes[grid.change_observed]
    valid_count = len(returns)
    path_ok = grid.coverage >= MIN_PATH_COVERAGE
    telemetry.update(valid_changes=valid_count, path_coverage=grid.coverage)
    if path_ok and set(positions).intersection({"z02", "z03", "z04", "z05", "z05b", "z08"}):
        if "z02" in positions and valid_count >= MIN_MOMENT_CHANGES and np.var(returns, ddof=1) > MOMENT_VARIANCE_FLOOR:
            excess = float(kurtosis(returns, fisher=True, bias=False))
            publish("z02", excess / (1. + abs(excess)))
        squares = returns ** 2
        rv_plus, rv_minus = float(squares[returns > 0].sum()), float(squares[returns < 0].sum())
        if "z03" in positions:
            publish("z03", (rv_plus - rv_minus) / (rv_plus + rv_minus + valid_count * lambda_rv))
        telemetry.update(rv_plus=rv_plus, rv_minus=rv_minus)
        boundaries = np.diff(np.r_[False, grid.observed, False].astype(np.int8))
        begins, ends = np.flatnonzero(boundaries == 1), np.flatnonzero(boundaries == -1)
        displacement, variation, drawdown, runup = 0., 0., 0., 0.
        lengths = []
        for begin, stop in zip(begins, ends):
            segment = grid.microprice[begin:stop]
            if len(segment) < 2:
                continue
            lengths.append(len(segment) - 1)
            displacement += abs(segment[-1] - segment[0])
            variation += np.abs(np.diff(segment)).sum()
            drawdown = max(drawdown, float(np.max(np.maximum.accumulate(segment) - segment)))
            runup = max(runup, float(np.max(segment - np.minimum.accumulate(segment))))
        publish("z04", displacement / variation if variation > 0 else 0.)
        median_spread = float(np.median(grid.spread_price[grid.observed]))
        publish("z05", drawdown / (median_spread + drawdown))
        publish("z05b", runup / (median_spread + runup))
        energy = math.sqrt(len(grid.changes) / valid_count * float(squares.sum()))
        publish("z08", energy / (1. + energy))
        telemetry.update(contiguous_segments=len(lengths), longest_segment_seconds=max(lengths, default=0))

    if "z09" in positions:
        windows = np.lib.stride_tricks.sliding_window_view(grid.changes, 36)
        complete = np.isfinite(windows).all(axis=1)
        telemetry["jump_window_coverage"] = float(np.mean(complete))
        if np.count_nonzero(complete) >= 30 and np.mean(complete) >= MIN_PATH_COVERAGE:
            observed = windows[complete]
            baseline = np.mean(observed[:, :32] ** 2, axis=1)
            short = np.mean(observed[:, 32:] ** 2, axis=1)
            strength = np.clip((short - baseline) / (short + baseline + lambda_rv), 0, 1)
            amplitude = np.abs(observed[:, -1])
            publish("z09", float(np.dot(amplitude, strength) / amplitude.sum()) if amplitude.sum() > 0 else 0.)

    def numeric(name):
        if name not in rows:
            return np.full(len(rows), np.nan)
        return pd.to_numeric(rows[name], errors="coerce").to_numpy(dtype=float, na_value=np.nan)

    trade_mask = rows.event_leg.astype(str).str.startswith("trade").to_numpy()
    execution_prices = event_prestate.attrs.get('trade_price_source') == 'execution-v1'
    if execution_prices and 'trade_price_tick' not in rows:
        raise ValueError('execution price contract requires trade_price_tick')
    trade_prices = numeric("trade_price_tick" if execution_prices else "price_tick")[trade_mask]
    telemetry['trade_price_source'] = 'execution-v1' if execution_prices else 'order-action-v1'
    finite_prices = trade_prices[np.isfinite(trade_prices) & (trade_prices > 0)]
    if "z06" in positions and len(finite_prices) and trade_price_concentration:
        _, counts = np.unique(finite_prices, return_counts=True)
        probabilities = counts / counts.sum()
        concentration = 1. if len(counts) == 1 else 1. + float(np.dot(probabilities, np.log(probabilities))) / math.log(len(counts))
        publish("z06", min(max(concentration, 0.), 1.))
    directions = numeric("trade_direction")
    next_directions = np.r_[numeric("last_trade_direction_pre")[1:], np.nan]
    directions = np.where(np.isin(directions, [-1., 1.]), directions, next_directions)[trade_mask]
    adjacent = np.isfinite(trade_prices[1:]) & np.isfinite(trade_prices[:-1])
    adjacent &= (trade_prices[1:] > 0) & (trade_prices[:-1] > 0) & np.isin(directions[1:], [-1., 1.])
    if "z07" in positions and np.count_nonzero(adjacent) >= 10:
        publish("z07", float(np.mean(directions[1:][adjacent] * np.sign(np.diff(trade_prices)[adjacent]))))
    telemetry.update(trade_count=int(trade_mask.sum()), valid_trade_pairs=int(adjacent.sum()), same_price_pairs=int(np.count_nonzero(adjacent & (np.diff(trade_prices) == 0))))
    micro, spread, quote_valid = quote_microprice_spread(rows)
    observable_trade = trade_mask[:-1] & quote_valid[:-1] & quote_valid[1:]
    valid_trades = int(np.count_nonzero(observable_trade))
    trade_count = int(trade_mask.sum())
    telemetry.update(observable_impact_trades=valid_trades, right_censored_trades=int(trade_mask[-1]) if len(trade_mask) else 0)
    if "z10" in positions and valid_trades >= 10 and valid_trades / max(trade_count, 1) >= MIN_PATH_COVERAGE:
        impact = np.abs(np.diff(micro))[observable_trade] / np.maximum(spread[:-1][observable_trade], raw_units_per_tick)
        mean_impact = float(np.mean(impact))
        publish("z10", mean_impact / (1. + mean_impact))
    if len(times):
        if temporal is None:
            held_spread, held_valid = spread, quote_valid
        else:
            _, held_spread, held_valid = quote_microprice_spread(temporal)
        duration = np.minimum(np.diff(np.r_[times, end]), 1_000_000_000) / 1e9
        span = float(duration[held_valid].sum())
        telemetry["spread_time_coverage"] = span / 300.
        if "z11" in positions and span / 300. >= MIN_PATH_COVERAGE:
            spreads_in_ticks = held_spread[held_valid] / raw_units_per_tick
            telemetry["time_weighted_spread_ticks"] = float(np.dot(spreads_in_ticks, duration[held_valid]) / span)
            wide = np.maximum(spreads_in_ticks - 1., 0.) / np.maximum(spreads_in_ticks, 1.)
            publish("z11", float(np.dot(wide, duration[held_valid]) / span))
        if "z12" in positions:
            bid, ask = numeric("bid_depth_topn_pre"), numeric("ask_depth_topn_pre")
            if temporal is not None:
                bid = pd.to_numeric(temporal.bid_depth_topn_pre, errors='coerce').to_numpy(dtype=float, na_value=np.nan)
                ask = pd.to_numeric(temporal.ask_depth_topn_pre, errors='coerce').to_numpy(dtype=float, na_value=np.nan)
            depth_valid = np.isfinite(bid) & np.isfinite(ask) & (bid >= 0) & (ask >= 0)
            depth_span = float(duration[depth_valid].sum())
            telemetry["depth_time_coverage"] = depth_span / 300.
            if depth_span / 300. >= MIN_PATH_COVERAGE:
                telemetry["time_weighted_two_sided_topn_depth_shares"] = float(np.dot(bid[depth_valid] + ask[depth_valid], duration[depth_valid]) / depth_span)
                thin = .5 * (bid_depth_scale / (bid_depth_scale + bid[depth_valid]) + ask_depth_scale / (ask_depth_scale + ask[depth_valid]))
                publish("z12", float(np.dot(thin, duration[depth_valid]) / depth_span))
    telemetry["coverage_by_state"] = dict(zip(ids, coverage.tolist()))
    return WindowStateResult(ids, values, coverage, telemetry)
