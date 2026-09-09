import numpy as np
import pandas as pd

from algobench.c33_state import causal_checkpoint_indices, prior_trade_volume, attach_c33_state
from algobench.event_prestate_accel import CompactDepthCheckpoints


def test_causal_ties_and_lag_boundaries():
    t = np.array([0, 10, 10, 20])
    seq = np.array([1, 2, 3, 4])
    assert causal_checkpoint_indices(t, seq, [10, 20]).tolist() == [0, 2]
    assert causal_checkpoint_indices(t, seq, [10, 10], [2, 3]).tolist() == [0, 1]


def test_trade_messages_count_once_and_include_only_prior_sequence():
    t = np.array([0, 0, 1_000_000_000])
    seq = np.array([1, 3, 5])
    qty = np.array([100, 200, 300])
    assert prior_trade_volume(t, seq, qty, [0, 1_000_000_000], [2, 5], 1000).tolist() == [100, 300]


def test_own_order_excluded_and_zero_trade_stays_missing():
    start = pd.Timestamp('2026-04-01 09:30').value
    points = CompactDepthCheckpoints(np.array([start - 1, start, start + 1]),
                                    np.array([1, 2, 3]),
                                    np.array([[100000, 100, -1, 100100, 200, -1, 100, 200],
                                              [100000, 1000, -1, 100100, 200, -1, 1000, 200],
                                              [100000, 1000, -1, 100100, 1200, -1, 1000, 1200]]))
    frame = pd.DataFrame({'ts': [pd.Timestamp(start)], 'seq': [2], 'side': ['B'],
                          'ord_type': ['L'], 'price_tick': [100100], 'qty': [100], 'code': ['000001']})
    trades = pd.DataFrame({'ts': pd.to_datetime([]), 'seq': np.array([], dtype=np.int64),
                           'qty': np.array([], dtype=np.int64)})
    result, grid = attach_c33_state(frame, points, trades, day='2026-04-01')
    assert result.q_depth_opponent_best_0ms.iloc[0] == .5
    assert np.isnan(result.q_volume_1000ms.iloc[0])
    assert np.isnan(result.rv_10s.iloc[0])
    assert grid.loc[grid.window_ms.eq(1000), 'order_count'].sum() == 1


def test_one_pass_top5_checkpoints_match_independent_book():
    from algobench.event_prestate_accel import build_event_prestate_with_depth_accelerated
    from algobench.event_windows import canonicalize_event_block, split_event_windows
    from snapshot.orderbook import OrderBook
    rows = []
    for i in range(12):
        rows.append(dict(channel_no=1, seq=i + 1, ts=pd.Timestamp('2026-04-01 09:30') + pd.Timedelta(i, 'ms'),
                         etype='order', code='000001', side='B' if i < 6 else 'S', price_tick=1000 + i,
                         qty=100 * (i + 1), order_id=i + 1, bid_id=0, ask_id=0, ord_type='L'))
    rows.append(dict(rows[-1], seq=13, ts=pd.Timestamp('2026-04-01 09:30:00.013'),
                     etype='cancel', order_id=12, qty=1200))
    frame = pd.DataFrame(rows)
    windows = split_event_windows(canonicalize_event_block(frame))
    _, checkpoints = build_event_prestate_with_depth_accelerated(
        windows, top_n=5, event_prestate_columns=('seq',), include_future=False, checkpoint_top_n=5)
    book = OrderBook(strict=False)
    for i, row in enumerate(rows):
        if row['etype'] == 'order':
            book.apply_order(row['order_id'], row['side'], row['price_tick'], row['qty'])
        else:
            book.apply_cancel(row['order_id'], row['qty'])
        assert checkpoints.values[i, 6] == sum(book.depth('B', 5)[1])
        assert checkpoints.values[i, 7] == sum(book.depth('S', 5)[1])


def test_preopen_context_supplies_trade_and_volatility_history():
    start = pd.Timestamp('2026-04-01 09:30').value
    checkpoints = CompactDepthCheckpoints(np.array([start - 62_000_000_000]), np.array([1]),
        np.array([[100000, 100, -1, 100100, 200, -1, 100, 200]]))
    orders = pd.DataFrame({'ts': [pd.Timestamp(start)], 'seq': [3], 'side': ['B'], 'ord_type': ['L'],
                          'price_tick': [100100], 'qty': [100], 'code': ['000001']})
    trades = pd.DataFrame({'ts': [pd.Timestamp(start - 500_000_000)], 'seq': [2], 'qty': [200]})
    frame, _ = attach_c33_state(orders, checkpoints, trades, day='2026-04-01')
    assert frame.volume_1000ms.iloc[0] == 200
    assert frame.history_1000ms.iloc[0] == 1
    assert frame.rv_60s.iloc[0] == 0
