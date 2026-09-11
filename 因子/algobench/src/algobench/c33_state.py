"""Shared causal liquidity coordinates for C3.3; all raw events stay in memory."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .c33_contract import C33Config


def causal_checkpoint_indices(ts_ns, seq, query_ns, query_seq=None):
    times = np.asarray(ts_ns, dtype=np.int64)
    sequence = np.asarray(seq, dtype=np.int64)
    query = np.asarray(query_ns, dtype=np.int64)
    if len(times) > 1 and (np.any(np.diff(times) < 0) or np.any(np.diff(sequence) <= 0)):
        raise ValueError('checkpoint time and sequence must preserve causal ordering')
    source = np.searchsorted(times, query, side='left') - 1
    if query_seq is not None:
        left = source + 1
        right = np.searchsorted(times, query, side='right')
        sequence_position = np.searchsorted(sequence, query_seq, side='left')
        source = np.minimum(right, np.maximum(left, sequence_position)) - 1
    return source


def prior_trade_volume(trade_ns, trade_seq, trade_qty, query_ns, query_seq, window_ms):
    return prior_trade_volumes(trade_ns, trade_seq, trade_qty, query_ns, query_seq, (window_ms,))[window_ms]


def prior_trade_volumes(trade_ns, trade_seq, trade_qty, query_ns, query_seq, windows_ms):
    times = np.asarray(trade_ns, dtype=np.int64)
    amounts = np.asarray(trade_qty, dtype=np.int64)
    if np.any(amounts < 0) or (len(amounts) and int(amounts.max()) * len(amounts) > np.iinfo(np.int64).max
                             and sum(map(int, amounts)) > np.iinfo(np.int64).max):
        raise ValueError('invalid trade quantity or integer volume overflow')
    prefix = np.r_[np.int64(0), np.cumsum(amounts)]
    right = causal_checkpoint_indices(times, trade_seq, query_ns, query_seq) + 1
    return {window: prefix[right] - prefix[np.searchsorted(times, np.asarray(query_ns) - window * 1_000_000, side='left')]
            for window in windows_ms}


def _sample(values, source):
    result = np.full((len(source), values.shape[1]), np.nan)
    valid = source >= 0
    result[valid] = values[source[valid]]
    return result


def attach_c33_state(orders, checkpoints, trade_events, *, day, config=None):
    config = config or C33Config()
    summary = config.schema_version == 'c33-full-market-summary-v2'
    frame = orders.copy().reset_index(drop=True)
    query = frame.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64)
    seq = frame.seq.to_numpy(np.int64)
    start = pd.Timestamp(day + ' 09:30').value
    end = start + 300_000_000_000
    values = np.asarray(checkpoints.values)
    if values.shape != (len(checkpoints.ts_ns), 10 if summary else 8):
        raise ValueError('C33 requires BBO and five-level post-event depth checkpoints')
    trades = trade_events
    history_start = int(checkpoints.ts_ns[0]) if len(checkpoints.ts_ns) else start
    trade_ns = trades.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64)
    trade_seq = trades.seq.to_numpy(np.int64)
    trade_qty = trades.qty.to_numpy(np.int64)
    buy = frame.side.eq('B').to_numpy()
    limit = frame.ord_type.eq('L').to_numpy() & frame.price_tick.gt(0).to_numpy()
    qty = frame.qty.to_numpy(dtype=float)
    price = frame.price_tick.to_numpy(dtype=float)
    frame['amount_limit'] = np.where(limit, qty * (price / 10000.), np.nan)
    for lag in config.state_lags_ms:
        sources = causal_checkpoint_indices(checkpoints.ts_ns, checkpoints.seq,
                                            query - lag * 1_000_000, seq if lag == 0 else None)
        state = _sample(values, sources)
        bid, ask = state[:, 0], state[:, 3]
        quoted = (bid > 0) & (ask > 0) & (ask >= bid)
        opponent = np.where(buy, ask, bid)
        same = np.where(buy, bid, ask)
        active = limit & quoted & np.where(buy, price >= opponent, price <= opponent)
        at_same = limit & quoted & (price == same) & ~active
        position = np.where(active, 'marketable_limit', np.where(at_same, 'same_best_limit',
                            np.where(~limit, 'other_type_or_invalid_price', 'other_limit')))
        frame[f'position_{lag}ms'] = position
        frame[f'spread_{lag}ms'] = np.where(quoted, ask - bid, np.nan)
        frame[f'depth_{lag}ms'] = np.where(quoted, state[:, 6] + state[:, 7], np.nan)
        for label, amount, valid in (
            ('opponent_best', np.where(buy, state[:, 4], state[:, 1]), active),
            ('opponent_top5', np.where(buy, state[:, 7], state[:, 6]), active),
            ('same_best', np.where(buy, state[:, 1], state[:, 4]), at_same),
        ):
            coordinate = np.full(len(frame), np.nan)
            np.divide(qty, amount, out=coordinate, where=valid & (amount > 0))
            frame[f'q_depth_{label}_{lag}ms'] = coordinate
        if lag == 0:
            frame['amount_mid'] = np.where(quoted, qty * ((bid + ask) / 20000.), np.nan)
            if summary:
                midpoint = (bid + ask) / 2.
                frame['spread_bps'] = np.where((bid > 0) & (ask > 0), (ask - bid) / midpoint * 10000., np.nan)
                opposite_levels = np.where(buy, state[:, 9], state[:, 8])
                depth_valid = active & (opposite_levels == 5)
                frame['q_opposite_depth5'] = np.where(depth_valid, frame['q_depth_opponent_top5_0ms'], np.nan)
                frame['depth_invalid_reason'] = np.select(
                    [~limit, ~quoted, ~active, opposite_levels < 5, np.where(buy, state[:, 7], state[:, 6]) <= 0],
                    ['invalid_type_or_price', 'invalid_quote', 'nonmarketable_limit', 'insufficient_levels', 'nonpositive_depth'],
                    default='valid')
    recent_volumes = prior_trade_volumes(trade_ns, trade_seq, trade_qty, query, seq, config.trade_windows_ms)
    for window in config.trade_windows_ms:
        volume = recent_volumes[window]
        history = np.minimum(np.maximum(query - history_start, 0), window * 1_000_000) / 1e9
        frame[f'volume_{window}ms'] = volume
        frame[f'history_{window}ms'] = history
        coordinate = np.full(len(frame), np.nan)
        np.divide(qty, volume, out=coordinate, where=volume > 0)
        frame[f'q_volume_{window}ms'] = coordinate
        if summary:
            frame['q_volume_10s'] = np.where(history >= 10., coordinate, np.nan)
            frame['volume_invalid_reason'] = np.where(history < 10., 'insufficient_history', np.where(volume <= 0, 'zero_volume', 'valid'))

    volatility_grid = np.arange(start - 61_000_000_000, end, 1_000_000_000, dtype=np.int64)
    grid_sources = causal_checkpoint_indices(checkpoints.ts_ns, checkpoints.seq, volatility_grid)
    grid_state = _sample(values, grid_sources)
    midpoint = (grid_state[:, 0] + grid_state[:, 3]) / 2.
    midpoint[(grid_state[:, 0] <= 0) | (grid_state[:, 3] < grid_state[:, 0])] = np.nan
    returns = np.r_[np.nan, np.diff(np.log(midpoint))]
    # The order uses grid observations strictly before its own timestamp.
    order_grid = np.searchsorted(volatility_grid, query, side='left') - 1
    for window in config.volatility_windows_s:
        squared = pd.Series(returns * returns)
        count = squared.rolling(window, min_periods=1).count().to_numpy()
        rv = np.sqrt(squared.rolling(window, min_periods=window).sum().to_numpy())
        rv_partial = np.sqrt(squared.rolling(window, min_periods=1).sum().to_numpy())
        frame[f'rv_{window}s'] = np.where(order_grid >= 0, rv[np.maximum(order_grid, 0)], np.nan)
        frame[f'rv_partial_{window}s'] = np.where(order_grid >= 0, rv_partial[np.maximum(order_grid, 0)], np.nan)
        frame[f'rv_history_{window}s'] = np.where(order_grid >= 0, count[np.maximum(order_grid, 0)], 0)
    grid_rows = []
    grid = np.arange(start, end, 1_000_000_000, dtype=np.int64)
    for window in config.trade_windows_ms:
        volumes = prior_trade_volume(trade_ns, trade_seq, trade_qty, grid, None, window)
        for direction in ('B', 'S'):
            selected = frame.side.eq(direction).to_numpy()
            buckets = ((query[selected] - start) // 1_000_000_000).astype(int)
            counts = np.bincount(buckets, minlength=300)
            quantities = np.zeros(300, dtype=np.int64)
            np.add.at(quantities, buckets, frame.qty.to_numpy(np.int64)[selected])
            for k in range(300):
                grid_rows.append((day, str(frame.code.iloc[0]) if len(frame) else '', direction,
                                  k, window, int(volumes[k]), min(max(0, (int(grid[k]) - history_start) / 1e9), window / 1000),
                                  int(counts[k]), quantities[k], quantities[k] / counts[k] if counts[k] else np.nan))
    grid_frame = pd.DataFrame(grid_rows, columns=['date', 'code', 'side', 'second', 'window_ms',
                                                'prior_volume', 'history_s', 'order_count', 'qty_sum', 'mean_qty'])
    return frame, grid_frame
