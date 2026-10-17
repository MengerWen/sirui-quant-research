from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audit_szse_replay_rules import initial_block_audit
from test_szse_visible_tables import frames


def source():
    return frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 2, 'S', 100, 10.01, 'L', '09:29:00'),
        (3, 10, 'B', 200, 10.01, 'L', '09:30:00')],
        [(4, 10, 1, 100, 10., 'N', '09:30:00'),
         (5, 10, 2, 100, 10.01, 'N', '09:30:00')])


def test_continuous_two_level_initial_block():
    result = initial_block_audit(*source())
    group, = result['groups']
    assert group['active_orders'] == group['valid_blocks'] == 1
    assert group['sweep'] == 'multiple' and group['trade_messages'] == 2
    assert not result['violations']


def test_first_adjacency_internal_gaps_and_time_are_separate():
    for changed, expected in [('first', (False, True, True)),
                              ('internal', (True, False, True)),
                              ('time', (True, True, False))]:
        order, trade, cancel = source()
        if changed == 'first':
            trade['seq'] += 1
        elif changed == 'internal':
            trade.loc[1, 'seq'] += 1
        else:
            trade.loc[0, 'data_time'] += pd.Timedelta(milliseconds=1)
        result = initial_block_audit(order, trade, cancel, sample_limit=50)
        violation, = result['violations']
        assert tuple(violation[k] for k in ('first_adjacent', 'internally_adjacent', 'same_time')) == expected
        assert len(result['raw_samples']) == 1


def test_large_native_sequences_and_source_sequence_aggressor():
    order, trade, cancel = source()
    for frame in (order, trade, cancel):
        frame['seq'] += 2**53
    result = initial_block_audit(order, trade, cancel)
    assert result['groups'][0]['valid_blocks'] == 1


def test_unknown_references_and_auction_trades_are_separate():
    order, trade, cancel = source()
    trade.loc[0, 'data_time'] = pd.Timestamp('2026-06-30 09:25:00')
    trade.loc[1, 'ask_id'] = 999
    result = initial_block_audit(order, trade, cancel)
    assert result['unknown_trade_references'] == 1
    assert result['continuous_trade_rows'] == 1 and not result['groups']
