from types import SimpleNamespace
import pickle

import numpy as np
import pandas as pd
import pytest

from algobench.formal_sse_clock_stream import StreamingEquityClock, clock_columns, stock_clock_part
from algobench.sse_channel_sequence import build_channel_index, EQUITY_CLOCK

DAY = '2024-10-29'


def stock(code, channel, offset):
    frames = {
        'trade': pd.DataFrame(dict(seq=[offset+10, offset+20], channel_no=channel, code=code,
            side=['B','S'], bid_id=[101,102], ask_id=[201,202], data_time=DAY+' 09:30:00')),
        'order': pd.DataFrame(dict(seq=[offset+5, offset+30], channel_no=channel, code=code,
            order_id=[202,101], data_time=DAY+' 09:30:01')),
        'cancel': pd.DataFrame(dict(seq=[offset+40], channel_no=channel, code=code,
            data_time=DAY+' 09:30:02')),
    }
    return SimpleNamespace(date=DAY, code=code, **frames)


def test_streaming_stocks_match_complete_channel_arrays_and_completeness():
    parts = [stock('600000',1,0), stock('600001',1,50)]
    streamed = StreamingEquityClock(DAY)
    for item in reversed(parts):
        streamed.consume(item)
    result, proof = streamed.finish()
    reference = build_channel_index(*(pd.concat([getattr(p,k) for p in parts]) for k in ('trade','order','cancel')),
        day=DAY, channel_no=1, clock=EQUITY_CLOCK)
    for name in ('births','residuals','observed'):
        np.testing.assert_array_equal(getattr(result[1],name), getattr(reference,name))
    assert result[1].completeness == reference.completeness
    np.testing.assert_array_equal(result[1].map_sequence(np.array([10,30,80])), reference.map_sequence(np.array([10,30,80])))
    assert proof['stocks'] == 2 and proof['raw_rows_persisted'] is False


def test_conflicting_cross_stock_channel_sequence_is_rejected():
    streamed = StreamingEquityClock(DAY)
    streamed.consume(stock('600000',1,0))
    streamed.consume(stock('600001',1,0))
    with pytest.raises(ValueError, match='unique|conflict'):
        streamed.finish()


def test_streaming_clock_isolated_channels_and_duplicate_stock_rejection():
    stream = StreamingEquityClock(DAY)
    stream.consume(stock('600000',1,0))
    stream.consume(stock('688000',2,0))
    clocks, proof = stream.finish()
    assert set(clocks) == {1,2}
    assert proof['stock_sources']['600000'] != proof['stock_sources']['688000']
    stream = StreamingEquityClock(DAY)
    item = stock('600000',1,0)
    stream.consume(item)
    with pytest.raises(ValueError, match='duplicate'):
        stream.consume(item)


def test_clock_query_uses_only_required_fields_and_keeps_cancel_cutoff():
    assert clock_columns()['cancel'] == ('seq','channel_no','code','data_time')
    assert all('price' not in columns and 'qty' not in columns for columns in clock_columns().values())


def test_independently_built_stock_parts_merge_identically_in_reverse_order():
    items = [stock('600000',1,0),stock('600001',1,50),stock('688000',2,0)]
    serial,parallel = StreamingEquityClock(DAY),StreamingEquityClock(DAY)
    for item in items:
        serial.consume(item)
    for part in reversed([pickle.loads(pickle.dumps(stock_clock_part(item))) for item in items]):
        parallel.merge(part)
    left,proof = serial.finish()
    right,other = parallel.finish()
    assert proof==other
    for channel in left:
        assert left[channel].identity==right[channel].identity
        for name in ('births','residuals','observed'):
            np.testing.assert_array_equal(getattr(left[channel],name),getattr(right[channel],name))
