"""Incremental SSE levels equal the sorting primitive after every event."""
import random
from types import SimpleNamespace

import pandas as pd
import pytest

from snapshot.orderbook import OrderBook, normalize_side
from snapshot.sse_orderbook import SSEOrderBook, source_event_rows


class SortingBook(SSEOrderBook):
    _add_level = OrderBook._add_level
    depth = OrderBook.depth
    best_price = OrderBook.best_price


@pytest.mark.parametrize('seed', [11, 29, 83])
def test_random_native_stream_matches_sorting_reference(seed):
    rng = random.Random(seed)
    actual, reference = SSEOrderBook(), SortingBook()
    next_id = 1
    for seq in range(1, 2501):
        live = [oid for oid,s in actual.orders.items() if s.remaining > 0]
        mode = rng.randrange(4) if live else 0
        values = dict(seq=seq, ts=pd.Timestamp('2026-06-30 09:30:00'),
                      order_id=0,bid_id=0,ask_id=0,side='',ord_type='L',price_tick=0,qty=0)
        if mode < 2:
            side = rng.choice(('B','S'))
            price = rng.randrange(900,1000) if side == 'B' else rng.randrange(1001,1101)
            values.update(etype='order', order_id=next_id,side=side,price_tick=price,qty=rng.randrange(1,101))
            next_id += 1
        elif mode == 2:
            oid = rng.choice(live)
            state = actual.orders[oid]
            values.update(etype='cancel',order_id=oid,side=state.side,qty=rng.randrange(1,state.remaining+1))
        else:
            passive_side = rng.choice(('B','S'))
            price = actual.best_price(passive_side)
            if price is None:
                continue
            queue = actual.queues[(passive_side,price)]
            oid = next(oid for oid in queue if actual.orders[oid].remaining > 0)
            values.update(etype='trade',side='S' if passive_side=='B' else 'B',price_tick=price,
                bid_id=oid if passive_side=='B' else next_id,
                ask_id=oid if passive_side=='S' else next_id,
                qty=rng.randrange(1,actual.orders[oid].remaining+1))
            next_id += 1
        event = SimpleNamespace(**values)
        actual.apply_source_event(event)
        reference.apply_source_event(event)
        for side in ('B','S',' buy ',b'SELL'):
            assert actual.best_price(side) == reference.best_price(side)
            for top_n in (None,0,1,2,10,-1,-10000):
                assert actual.depth(side,top_n) == reference.depth(side,top_n)
        assert actual.observed_orders == reference.observed_orders
    actual.assert_conservation()
    reference.assert_conservation()


def test_level_reappearance_zero_delta_and_negative_failure_preserve_index():
    book = SSEOrderBook()
    for side in ('B','S'):
        book._add_level(side,100,0)
        book._add_level(side,100,10)
        book._add_level(side,100,-10)
        assert book.depth(side) == ([],[])
        book._add_level(side,100,7)
        with pytest.raises(ValueError,match='negative book level'):
            book._add_level(side,100,-8)
        assert book.depth(side) == ([100],[7])
        with pytest.raises(TypeError):
            book.depth(side,0.0)


def test_column_clock_matches_timestamp_clock_at_every_boundary():
    times = ['09:29:59.999999999','09:30:00','11:30:00','11:30:00.999999999',
             '11:30:01','12:59:59','13:00:00','14:56:59.999999999','14:57:00']
    frame = pd.DataFrame({'ts':pd.to_datetime(['2026-06-30 '+t for t in times],format='mixed')})
    for row in source_event_rows(frame):
        seconds = row.ts.hour*3600+row.ts.minute*60+row.ts.second
        assert row.sse_continuous_clock == (34200 <= seconds <= 41400 or 46800 <= seconds < 53820)
    assert list(frame) == ['ts']


@pytest.mark.parametrize('value,expected',[('B','B'),('S','S'),(' buy ','B'),(b'sell','S'),(1,'B'),(2,'S')])
def test_normalized_side_fast_path_preserves_supported_values(value,expected):
    assert normalize_side(value) == expected
