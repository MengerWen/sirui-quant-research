"""Monotone-path, queue-order and source-time evidence boundaries."""
from pathlib import Path
import sys
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sse_certification_r3_external import OrderedExternalAudit, queue_equal, queue_signature, decode_clock, describe_times,has_queue,parse_order_prefix
from sse_certification_r3_forensics import auction_price_volume
from snapshot.sse_orderbook import SSEOrderBook


def snapshot(price, second, *, second_price=0):
    def queue(values):
        return '|'.join(str(v) for v in values)
    return dict(mdtime=93000000+second*1000, numtrades=0, totalvolumetrade=0,
        lastpx=0, external_last_price=True, buypricequeue=queue([price,second_price]+[0]*8),
        buyorderqtyqueue=queue([100,100 if second_price else 0]+[0]*8), sellpricequeue=queue([0]*10), sellorderqtyqueue=queue([0]*10))


def test_existence_does_not_imply_a_monotone_snapshot_path():
    events = pd.DataFrame([dict(etype='order', seq=i+1, ts=pd.Timestamp('2026-06-01 09:30:00')+pd.Timedelta(milliseconds=i),
        price_tick=p, qty=100, order_id=i+1, side='B', ord_type='L', bid_id=0, ask_id=0)
        for i, p in enumerate((100000, 100100))])
    audit = OrderedExternalAudit(events, [snapshot(100100, 1,second_price=100000), snapshot(100000, 2)], pd.DataFrame(), '2026-06-01')
    book = SSEOrderBook()
    audit.bind_book(book)
    audit.consume(-1, (tuple([0]*10),)*4)
    for pos, row in enumerate(events.itertuples(index=False)):
        book.apply_source_event(row)
        signature = []
        for side in ('B', 'S'):
            p, q = book.depth(side, 10)
            signature.extend((tuple((p+[0]*10)[:10]), tuple((q+[0]*10)[:10])))
        audit.consume(pos, tuple(signature))
    result = audit.result(processed=2)
    assert result['counts']['existence_equal'] == 2
    assert result['monotone']['path_exists'] is False
    assert result['monotone']['first_breakpoint']['mdtime'] == 93002000


def test_native_queue_order_detects_a_depth_invariant_swap():
    first, second = SSEOrderBook(), SSEOrderBook()
    for book, quantities in ((first, (100, 200)), (second, (200, 100))):
        for oid, quantity in enumerate(quantities, 1):
            book.apply_order(oid, 'B', 100000, quantity)
    assert first.depth('B', 10) == second.depth('B', 10)
    expected = queue_signature(first)
    assert not queue_equal(expected, queue_signature(second))
    assert queue_equal(((100,), (), *expected[2:]), expected)


def test_sql_null_queue_fields_are_missing_inputs():
    assert not has_queue(dict.fromkeys(('buyorderqueue','sellorderqueue','buynumordersqueue','sellnumordersqueue'),'NULL'))


def test_best_price_prefix_accepts_fifty_slots_and_trims_only_empty_tail():
    assert parse_order_prefix('|'.join(map(str,[13589,30000]+[0]*48)))==(13589,30000)
    assert parse_order_prefix('|'.join(['0']*50))==()
    with pytest.raises(ValueError):
        parse_order_prefix('100|0|200')


def test_source_subseconds_require_variation_within_one_mdtime_second():
    rows = pd.DataFrame(dict(code=['600000']*2, mdtime=[93000000]*2,
        exchangetime=[93000010, 93000020], receivedatetime=[20260601093000010, 20260601093000020]))
    result = describe_times(rows, '2026-06-01')
    assert result['fields']['exchangetime']['has_registered_subsecond_information']
    assert result['fields']['receivedatetime']['unparsed'] == 0
    decoded = decode_clock(rows.receivedatetime, '2026-06-01')
    assert decoded.iloc[1] == pd.Timestamp('2026-06-01 09:30:00.020')


def test_auction_midpoint_and_maximum_volume_use_full_pretrade_depth():
    result = auction_price_volume({110000: 100}, {90000: 100})
    assert result['price'] == 100000 and result['volume'] == 100
    assert result['candidate_prices'] == 2
    assert auction_price_volume({90000: 100}, {110000: 100})['volume'] == 0


def test_forensic_counts_continue_after_a_strict_known_failure(monkeypatch):
    import certify_sse_native_replay_r2 as cert
    from test_sse_certification_r2 import source,DAY
    from snapshot.replay.options import ReplayOptions
    frames=source()
    frames[1].loc[frames[1].seq.eq(9),'qty']=30
    tables=dict(zip(('order','trade','cancel'),frames))
    for key,value in dict(DAY=DAY,TABLES=tables,INDICES={t:f.groupby('code').indices for t,f in tables.items()},
        SNAPSHOTS={},SUPPLEMENTS={},AUCTIONS={},CHANNEL_LAST={1:12},ExternalAudit=OrderedExternalAudit).items():
        monkeypatch.setattr(cert,key,value)
    result=cert.certify_stock('600000',replay_options=ReplayOptions('sse-native-resting-v2',True))
    assert result['production_replayed_events']<result['canonical_events']
    assert result['w4']['forensic_reference_fallback'] is True
    assert result['w4']['forensic']['opening']['actual']['volume']==20


def test_fast_cancellation_keeps_continuous_clock_evidence():
    from sse_certification_r3_forensics import ForensicAudit
    common=dict(ts=pd.Timestamp('2026-06-01 09:30:01.100'),side='B',qty=100,order_id=1,
        bid_id=0,ask_id=0,ord_type='L',price_tick=100000)
    events=pd.DataFrame([dict(common,seq=1,etype='order'),dict(common,seq=2,etype='cancel')])
    forensic=ForensicAudit(events,pd.DataFrame(),'2026-06-01')
    book=SSEOrderBook()
    for pos,row in enumerate(events.itertuples(index=False)):
        forensic.before(pos,row,book)
        book.apply_source_event(row)
    assert forensic.result(2)['cancellation_continuous_second']['same_timestamp_adjacent|1']==1


def test_exact_0925_phase3_is_a_postauction_frame():
    from sse_certification_r3_forensics import ForensicAudit
    from test_sse_certification_r2 import source,DAY
    from scan_sse_matching_timestamps_r3 import canonical_tables
    events=canonical_tables(source(),DAY)
    row=dict(mdtime=92500000,tradingphasecode='3',numtrades=1,totalvolumetrade=20,lastpx=100000,
        buypricequeue='|'.join(['0']*10),buyorderqtyqueue='|'.join(['0']*10),
        sellpricequeue='100000|'+'|'.join(['0']*9),sellorderqtyqueue='130|'+'|'.join(['0']*9))
    audit=ForensicAudit(events,pd.DataFrame([row]),DAY)
    book=SSEOrderBook()
    for pos,event in enumerate(events.itertuples(index=False)):
        audit.before(pos,event,book)
        book.apply_source_event(event)
        if audit.needs_signature(pos):
            signature=[]
            for side in ('B','S'):
                prices,quantities=book.depth(side,10)
                signature.extend((tuple((prices+[0]*10)[:10]),tuple((quantities+[0]*10)[:10])))
            audit.consume(pos,tuple(signature))
    result=audit.result(len(events))['opening']
    assert result['virtual_frames']==0
    assert result['exact_0925_nonvirtual_frames']==1
    assert result['after_cumulative']['existence_equal']==1


def test_normal_zero_turnover_opening_frames_remain_comparable():
    from audit_sse_zero_auction_r3 import zero_rows
    base=dict(mdtime=92501000,tradingphasecode='3',numtrades=0,totalvolumetrade=0)
    rows=zero_rows(pd.DataFrame([base,dict(base,tradingphasecode='1'),dict(base,numtrades=1,totalvolumetrade=100)]))
    assert len(rows)==1
    assert rows[0]['external_last_price'] is True


def test_auction_midpoint_uses_sse_minimum_quote_rounding():
    value=auction_price_volume({225300:100},{225200:100})
    assert value['midpoint_price']==225250
    assert value['price']==225300
    assert value['volume']==100
