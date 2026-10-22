"""Timestamp premise and channel-interleaving audit cases."""
from pathlib import Path
import sys
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scan_sse_matching_timestamps_r3 import scan, compact_tables, canonical_tables


def events(*, residual_time='09:30:00.100', foreign=False, gap=False):
    day = '2026-06-01'
    rows = [dict(seq=1, etype='trade', code='600000', side='B', bid_id=50, ask_id=1,
                 order_id=0, ts=day+' 09:30:00.100')]
    if foreign:
        rows.append(dict(seq=2, etype='order', code='600001', side='S', bid_id=0,
                         ask_id=0, order_id=2, ts=day+' 09:30:00.100'))
    rows += [dict(seq=3 if foreign else 2, etype='trade', code='600000', side='B', bid_id=50,
                  ask_id=3, order_id=0, ts=day+' 09:30:00.100'),
             dict(seq=8 if gap else 4 if foreign else 3, etype='order', code='600000',
                  side='B', bid_id=0, ask_id=0, order_id=50, ts=day+' '+residual_time)]
    frame = pd.DataFrame(rows)
    frame['channel_no'] = 1
    frame['ts'] = pd.to_datetime(frame.ts)
    return frame


def test_same_timestamp_segment_and_residual_are_adjacent():
    result = scan(events(), '2026-06-01')
    assert result['counts']['matching_segments'] == 1
    assert result['counts']['timestamp_exceptions'] == 0
    assert result['counts']['residual_sequence_not_plus_one'] == 0


def test_later_residual_falsifies_timestamp_premise():
    result = scan(events(residual_time='09:30:00.110'), '2026-06-01')
    assert result['counts']['timestamp_exceptions_outside_known'] == 1
    assert result['span_ns_distribution'] == {'10000000': 1}


def test_foreign_message_between_trades_and_missing_channel_sequence_are_separate():
    result = scan(events(foreign=True, gap=True), '2026-06-01')['counts']
    assert result['trade_segments_other_stock_interleaved'] == 1
    assert result['trade_segments_same_stock_interleaved'] == 0
    assert result['residual_not_next_cached_channel_message'] == 0
    assert result['residual_sequence_not_plus_one'] == 1


def test_projection_preserves_timestamp_and_native_adjacency_statistics():
    from test_sse_certification_r2 import source, DAY
    frames = source()
    assert scan(compact_tables(frames, DAY), DAY) == scan(canonical_tables(frames, DAY), DAY)
