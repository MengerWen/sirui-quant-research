import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_visible_tables import frames, DAY
from snapshot.replay.visible import szse_next_level_within_cage, szse_cancel_adjacency


@pytest.mark.parametrize('side,prices,expected', [
    ('B', [100000, 102000], True), ('B', [100000, 102100], False),
    ('S', [100000, 98000], True), ('S', [100000, 97900], False),
    ('B', [30000, 31000], True), ('B', [30000, 31100], False),
    ('S', [30000, 29000], True), ('S', [30000, 28900], False),
    ('B', [100000], False), ('S', [100000], False),
])
def test_price_cage_uses_wider_bound_and_includes_boundary(side, prices, expected):
    assert szse_next_level_within_cage(side, prices) == expected


def test_limit_cancel_can_be_immediate_after_order_or_matching_block():
    source = frames([
        (1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 2, 'B', 100, 9.99, 'L', '09:30:00'),
        (4, 3, 'B', 200, 10., 'L', '09:30:01')],
        [(5, 3, 1, 100, 10., 'N', '09:30:01')],
        [(3, 2, 'B', 100, '09:30:00'), (6, 3, 'B', 100, '09:30:01')])
    result = szse_cancel_adjacency(*source, day=DAY)['L']
    assert result['messages'] == result['adjacent_same_initial_block'] == 2
    assert result['adjacent_same_order'] == result['adjacent_same_execution_block'] == 1
    assert result['adjacent_same_full_remainder'] == 2
    assert result['native_gap_bins']['1'] == 2


def test_timestamp_alone_or_sequence_alone_does_not_prove_joint_adjacency():
    source = frames([(1, 1, 'B', 100, 10., 'L', '09:30:00')],
        cancels=[(2, 1, 'B', 100, '09:30:00.001')])
    row = szse_cancel_adjacency(*source, day=DAY)['L']
    assert row['native_adjacent'] == 1 and row['adjacent_same_initial_block'] == 0
    source[2].loc[:, 'seq'] = 3
    source[2].loc[:, 'data_time'] = source[0].data_time.iloc[0]
    row = szse_cancel_adjacency(*source, day=DAY)['L']
    assert row['same_timestamp'] == 1 and row['adjacent_same_initial_block'] == 0


def test_no_data_stock_remains_in_adjacency_accounting():
    from types import SimpleNamespace
    from audit_open5m_cancel_adjacency import summarize_stock
    item = SimpleNamespace(code='000001', **dict(zip(('order', 'trade', 'cancel'), frames([]))))
    row = summarize_stock(item)
    assert row == dict(code='000001', rows=0, statistics=None, status='no_data')
