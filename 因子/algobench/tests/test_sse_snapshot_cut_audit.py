from types import SimpleNamespace
import pandas as pd
from algobench.paths import ensure_reuse_paths
ensure_reuse_paths()
from snapshot.orderbook import OrderBook
from algobench.sse_snapshot_cut_audit import SnapshotCutAudit


def frame():
    return pd.DataFrame([dict(mdtime='93003000',numtrades='1',totalvolumetrade='100',
                              buypricequeue='24900',buyorderqtyqueue='100',sellpricequeue='25000',sellorderqtyqueue='200')])


def test_exact_cut_can_be_between_order_messages_after_same_trade_total():
    a=SnapshotCutAudit(frame(),'2024-01-02');b=OrderBook()
    b.apply_order(1,'B',24900,100)
    a(SimpleNamespace(etype='trade',qty=100,seq=1,ts=pd.Timestamp('2024-01-02 09:30:01')),b)
    b.apply_order(2,'S',25000,200)
    a(SimpleNamespace(etype='order',qty=200,seq=2,ts=pd.Timestamp('2024-01-02 09:30:02')),b)
    assert a.result()['matched']==1 and a.snapshots[0]['candidate_positions']==2


def test_all_levels_must_match_at_one_position_and_volume_is_independent():
    a=SnapshotCutAudit(frame(),'2024-01-02');b=OrderBook()
    b.apply_order(1,'B',24900,100)
    a(SimpleNamespace(etype='trade',qty=100,seq=1,ts=pd.Timestamp('2024-01-02 09:30:01')),b)
    b.apply_cancel(1,100);b.apply_order(2,'S',25000,200)
    a(SimpleNamespace(etype='order',qty=200,seq=2,ts=pd.Timestamp('2024-01-02 09:30:02')),b)
    assert a.result()['matched']==0
    assert a.result()['mismatches'][0]['closest']['differences'][0]['side'] in ('B','S')
    a=SnapshotCutAudit(frame().assign(totalvolumetrade='101'),'2024-01-02')
    a(SimpleNamespace(etype='trade',qty=100,seq=1,ts=pd.Timestamp('2024-01-02 09:30:01')),b)
    assert a.result()['no_cumulative_interval']==1


def test_each_source_snapshot_is_counted_and_unavailable_replay_is_separate():
    a=SnapshotCutAudit(pd.concat([frame(),frame()]),'2024-01-02')
    r=a.result(native_failure={'error':'missing passive order'})
    assert r['snapshots']==2 and r['unique_frames']==1
    assert r['mismatches'][0]['classification']=='native_replay_unavailable'
    assert not r['sustained'][0]['missing_message_evidence']


def test_unavailable_official_queue_is_not_zero_filled_or_missing_trade_evidence():
    a=SnapshotCutAudit(frame().assign(buypricequeue=None),'2024-01-02')
    r=a.result()
    assert r['official_fields_unavailable']==1 and r['no_cumulative_interval']==0
    assert r['mismatches'][0]['classification']=='official_fields_unavailable'


def test_multiple_snapshots_after_replay_failure_preserve_unavailable_classification():
    f=pd.concat([frame(),frame().assign(mdtime='93006000')],ignore_index=True)
    r=SnapshotCutAudit(f,'2024-01-02').result(native_failure={'error':'missing passive order'})
    assert r['sustained'][0]['seconds']==3
    assert r['sustained'][0]['classification']=='native_replay_unavailable'
    assert not r['sustained'][0]['missing_message_evidence']
