import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '因子/algobench/src'))
from algobench.visible_order_flow import szse_cancel_adjacency


DAY = '2026-06-30'


def tables(*, gap=0, late=False, kind='M', limit_cancel=False):
    common = dict(channel_no=1, code='000001', data_time=pd.Timestamp(DAY + ' 09:30:00'))
    order = pd.DataFrame([dict(common, seq=1, order_id=1, qty=100, side='S', price=10., ord_type='L'),
                          dict(common, seq=2, order_id=2, qty=100, side='S', price=10.01, ord_type='L'),
                          dict(common, seq=3, order_id=10, qty=300, side='B', price=0., ord_type=kind)])
    trade = pd.DataFrame([dict(common, seq=4, bid_id=10, ask_id=1, qty=100, side='N', price=10.),
                          dict(common, seq=5, bid_id=10, ask_id=2, qty=100, side='N', price=10.01)])
    cancel = pd.DataFrame([dict(common, seq=6 + gap, order_id=10, qty=100, side='B',
        data_time=pd.Timestamp(DAY + (' 09:30:00.010' if late else ' 09:30:00')))])
    if limit_cancel:
        cancel = pd.concat([cancel, pd.DataFrame([dict(common, seq=8 + gap, order_id=1, qty=1, side='S')])], ignore_index=True)
    return order, trade, cancel


def test_two_level_market_cancel_is_a_positive_adjacency_control():
    result = szse_cancel_adjacency(*tables(), day=DAY)
    assert result['multi_level_M']['orders'] == 1
    assert result['multi_level_M']['adjacent_same_initial_block'] == 1
    assert result['multi_level_M']['full_remainder'] == 1


def test_foreign_channel_sequence_or_later_time_breaks_adjacency():
    for kw in ({'gap': 1}, {'late': True}):
        result = szse_cancel_adjacency(*tables(**kw), day=DAY)
        assert result['multi_level_M']['adjacent_same_initial_block'] == 0


def test_limit_order_controls_keep_native_adjacency_visible():
    result = szse_cancel_adjacency(*tables(kind='L'), day=DAY)
    assert result['multi_level_M']['messages'] == 0
    assert result['L']['messages'] == 1
    assert result['L']['adjacent_same_initial_block'] == 1


def test_interrupted_initial_block_is_not_certified_by_last_trade_alone():
    order, trade, cancel = tables()
    trade.loc[0, 'seq'] = 5
    trade.loc[1, 'seq'] = 7
    cancel['seq'] = 8
    result = szse_cancel_adjacency(order, trade, cancel, day=DAY)
    assert result['multi_level_M']['native_adjacent'] == 1
    assert result['multi_level_M']['adjacent_same_initial_block'] == 0
