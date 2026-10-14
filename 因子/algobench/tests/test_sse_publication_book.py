from types import SimpleNamespace
import pandas as pd
import pytest
from algobench.sse_publication_book import SSEPublicationBook
from algobench.sse_snapshot_cut_audit import SnapshotCutAudit


def event(kind, **fields):
    return SimpleNamespace(etype=kind, seq=1, ts=pd.Timestamp('2024-01-02 09:30:01'),
                           order_id=fields.pop('order_id', 0), **fields)


def test_published_residual_after_partial_execution_updates_exact_visible_state():
    book = SSEPublicationBook()
    book.apply_source_event(event('order', order_id=1, side='S', price_tick=25000, qty=200))
    book.apply_source_event(event('trade', bid_id=2, ask_id=1, side='B', price_tick=25000, qty=100))
    row = event('order', order_id=2, side='B', price_tick=25000, qty=50)
    book.apply_source_event(row)
    assert book.depth('B') == ([25000], [50])
    assert book.depth('S') == ([25000], [100])
    frame = pd.DataFrame([dict(mdtime='93001000', numtrades='1', totalvolumetrade='100',
                              buypricequeue='25000', buyorderqtyqueue='50',
                              sellpricequeue='25000', sellorderqtyqueue='100')])
    audit = SnapshotCutAudit(frame, '2024-01-02')
    audit(event('trade', qty=100), book)
    assert audit.result()['matched'] == 1


def test_publication_book_rejects_missing_passive_identity_and_excess_cancellation():
    book = SSEPublicationBook()
    with pytest.raises(ValueError, match='passive'):
        book.apply_source_event(event('trade', bid_id=2, ask_id=1, side='B', price_tick=25000, qty=100))
    book.apply_source_event(event('order', order_id=1, side='S', price_tick=25000, qty=100))
    with pytest.raises(ValueError, match='exceeds remaining'):
        book.apply_source_event(event('cancel', order_id=1, side='S', qty=101))
    assert book.depth('S') == ([25000], [100])


def test_auction_trade_reduces_both_published_orders():
    book = SSEPublicationBook()
    for oid, side, price in [(1, 'B', 25100), (2, 'S', 24900)]:
        book.apply_source_event(event('order', order_id=oid, side=side, price_tick=price, qty=100))
    book.apply_source_event(event('trade', bid_id=1, ask_id=2, side='N', price_tick=25000, qty=100))
    assert book.depth('B') == book.depth('S') == ([], [])


def test_cancellation_direction_uses_known_resting_identity_when_unspecified():
    book = SSEPublicationBook()
    book.apply_source_event(event('order', order_id=1, side='S', price_tick=25000, qty=100))
    with pytest.raises(ValueError, match='matching published'):
        book.apply_source_event(event('cancel', order_id=1, side='B', qty=50))
    book.apply_source_event(event('cancel', order_id=1, side='N', qty=50))
    assert book.depth('S') == ([25000], [50])
