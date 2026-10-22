"""Independent certificate invariants and real production-interface checks."""
from dataclasses import replace
from pathlib import Path
import sys
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import certify_sse_native_replay_r2 as cert
from sse_certification_r2_independent import ReferenceBook, Event, canonical_raw, stamp
from sse_certification_r2_external import aligned_external, ExternalAudit

DAY='2026-06-30'


def source():
    common=dict(channel_no=1,code='600000')
    orders=[];trades=[];cancels=[]
    def order(seq,oid,side,price,qty,at):
        orders.append(dict(common,seq=seq,order_id=oid,side=side,price=price,qty=qty,ord_type='L',data_time=DAY+' '+at))
    def trade(seq,bid,ask,side,price,qty,at):
        trades.append(dict(common,seq=seq,bid_id=bid,ask_id=ask,side=side,price=price,qty=qty,data_time=DAY+' '+at))
    order(1,1,'B',10.1,20,'09:15:00')
    order(2,2,'S',10.0,150,'09:15:01')
    trade(3,1,2,'N',10.0,20,'09:25:00.050')
    order(4,20,'B',9.8,100,'09:29:00')
    order(5,3,'S',10.0,50,'09:30:00')
    trade(6,99,2,'B',10.0,50,'09:30:00.100')
    cancels.append(dict(common,seq=7,order_id=20,side='B',qty=10,data_time=DAY+' 09:30:00.150'))
    trade(8,100,2,'B',10.0,80,'09:30:00.200')
    trade(9,100,3,'B',10.0,50,'09:30:00.200')
    order(10,100,'B',9.9,30,'09:30:00.200')
    order(11,4,'S',10.2,100,'09:30:00.300')
    cancels.append(dict(common,seq=12,order_id=20,side='B',qty=90,data_time=DAY+' 09:30:01'))
    return tuple(pd.DataFrame(rows) for rows in (orders,trades,cancels))


def reference(source_frames):
    events,_=canonical_raw([f.to_dict('records') for f in source_frames],stamp(DAY+' 09:35:00'))
    book=ReferenceBook(evidence_start=stamp(DAY+' 09:30:00'))
    for event in events:
        book.apply(event)
    return events,book


def test_independent_module_has_only_static_standard_library_edges():
    result=cert.isolation_certificate()
    assert result['project_dependency_edges']==result['dynamic_imports']==0


def test_quantity_and_fifo_reference_uses_two_leg_trades_and_residual_adds():
    _,book=reference(source())
    assert not book.rules
    assert book.facts[100].visible==160
    assert book.facts[100].initial_qty==130
    assert book.facts[100].remaining==30
    assert book.facts[2].remaining==0
    assert book.facts[20].cancelled==100
    assert all(f.remaining>=0 for f in book.facts.values())


def test_independent_reference_detects_fifo_failure_and_nonexhausting_add():
    frames=tuple(f.copy() for f in source())
    frames[1].loc[frames[1].seq.eq(6),'ask_id']=3
    _,book=reference(frames)
    assert book.rules['passive_not_fifo_head']>0
    events,book=reference(source())
    partial=events[5]
    b=ReferenceBook(evidence_start=stamp(DAY+' 09:30:00'))
    for e in events[:6]: b.apply(e)
    b.apply(replace(events[9],seq=7,oid=99))
    assert b.rules['residual_before_level_exhaustion']==1
    assert b.patterns['residual_without_exhaustion']==1


def test_last_partial_execution_proves_completion_without_future_payload():
    events,_=reference(source())
    b=ReferenceBook(evidence_start=stamp(DAY+' 09:30:00'))
    for e in events[:6]: b.apply(e)
    assert b.facts[99].complete
    assert b.facts[99].episode_end is None
    assert b.facts[99].last_initial_seq==6


def test_external_latest_price_requires_matching_cumulative_row():
    cached=pd.DataFrame([dict(mdtime=93000000,numtrades=1,totalvolumetrade=20)])
    extra=pd.DataFrame([dict(mdtime=93000000,numtrades=2,totalvolumetrade=20,lastpx=100000)])
    rows,count=aligned_external(cached,extra,DAY)
    assert not rows[0]['external_last_price']
    assert count['count_mismatch']==1
    assert 'lastpx' in rows[0] and rows[0]['lastpx'] is None


def test_raw_duplicate_receipts_cannot_double_count_visible_quantity():
    frames=list(source())
    frames[0]=pd.concat([frames[0],frames[0].iloc[[0]]],ignore_index=True)
    events,duplicates=canonical_raw([f.to_dict('records') for f in frames],stamp(DAY+' 09:35:00'))
    assert duplicates==1
    assert len(events)==12


def test_production_comparison_matches_all_34_columns_and_causal_grid(monkeypatch):
    tables=dict(zip(('order','trade','cancel'),source()))
    monkeypatch.setattr(cert,'DAY',DAY)
    monkeypatch.setattr(cert,'IDENTITY','synthetic')
    monkeypatch.setattr(cert,'TABLES',tables)
    monkeypatch.setattr(cert,'INDICES',{t:f.groupby('code').indices for t,f in tables.items()})
    monkeypatch.setattr(cert,'SNAPSHOTS',{})
    monkeypatch.setattr(cert,'SUPPLEMENTS',{})
    monkeypatch.setattr(cert,'AUCTIONS',{})
    monkeypatch.setattr(cert,'CHANNEL_LAST',{1:12})
    result=cert.certify_stock('600000')
    assert result['internal_passed'],result
    assert result['status']=='unverified_external'
    assert set(result['w3_compared'])==set(cert.PRE_STATE_FEATURE_COLUMNS)
    assert not any(result['w3_differences'].values())
    assert not any(result['w1_differences'].values())
    assert not any(result['w5_differences'].values())
    assert result['grid']['points']==300
    assert result['grid']['source_after_grid']==result['grid']['differences']==0


def test_single_stock_rule_failure_does_not_rewrite_production(monkeypatch):
    frames=list(source())
    row=frames[0].loc[frames[0].order_id.eq(100)].copy()
    row['order_id']=99;row['seq']=7
    frames[0]=pd.concat([frames[0].loc[frames[0].seq.lt(7)],row],ignore_index=True)
    frames[1]=frames[1].loc[frames[1].seq.lt(7)]
    frames[2]=frames[2].iloc[:0]
    tables=dict(zip(('order','trade','cancel'),frames))
    for key,value in dict(DAY=DAY,IDENTITY='synthetic',TABLES=tables,
        INDICES={t:f.groupby('code').indices for t,f in tables.items()},SNAPSHOTS={},SUPPLEMENTS={},AUCTIONS={},CHANNEL_LAST={1:7}).items():
        monkeypatch.setattr(cert,key,value)
    result=cert.certify_stock('600000')
    assert result['status']=='unusable'
    assert result['w6']['residual_without_exhaustion']==1
    assert result['failures'][0]['kind']=='production_replay_error'
    assert result['production_replayed_events']==6
    assert result['w3_compared']


def test_closure_witness_reproduces_partial_last_trade_without_future_payload(monkeypatch):
    import inspect_sse_certification_r2_samples as witness
    frames=tuple(f.loc[f.seq.le(6)].copy() for f in source())
    tables=dict(zip(('order','trade','cancel'),frames))
    for key,value in dict(DAY=DAY,TABLES=tables,
        INDICES={t:f.groupby('code').indices for t,f in tables.items()},CHANNEL_LAST={1:6}).items():
        monkeypatch.setattr(cert,key,value)
    monkeypatch.setattr(witness,'TARGETS',{'600000':[dict(category='w5',order_id=99)]})
    monkeypatch.setattr(witness,'LAST_MESSAGES',{})
    result=witness.inspect_stock('600000')
    row=result['closures'][0]
    assert row['independent_complete'] and not row['production_complete']
    assert row['last_execution_exhausted_level'] is False
    assert row['last_initial_seq']==6
    assert row['after_last_trade_bbo'][3]==130


def test_opening_cutoffs_do_not_use_later_auction_messages(monkeypatch):
    import audit_sse_certification_r2_opening as opening
    tables=dict(zip(('order','trade','cancel'),source()))
    def snapshot(at,bid,bq,aq):
        return dict(mdtime=at,numtrades=0,totalvolumetrade=0,lastpx=0,
            buypricequeue=[bid]+[0]*9,buyorderqtyqueue=[bq]+[0]*9,
            sellpricequeue=[100000]+[0]*9,sellorderqtyqueue=[aq]+[0]*9)
    frames=pd.DataFrame([snapshot(92500000,101000,20,150),snapshot(92501000,0,0,130)])
    for key,value in dict(DAY=DAY,TABLES=tables,INDICES={t:f.groupby('code').indices for t,f in tables.items()},
        AUCTIONS={'600000':frames}).items():monkeypatch.setattr(cert,key,value)
    result=opening.opening_stock('600000')['counts']
    assert result['source_0925_book_equal']==1
    assert result['source_0925_to_first_after_book_equal']==0
    assert result['auction_result_book_equal']==1
    assert result['first_label_book_equal']==1
    assert result['source_0925_future_source_used']==result['first_label_future_source_used']==0
