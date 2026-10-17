from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from diagnose_szse_snapshots import align_positions, level_differences, DiagnosticBook, reproduction_matches
from algobench.szse_replay import ReplayPlan, SZSEReplayBook
from snapshot.events import build_event_stream
from test_szse_visible_tables import frames
import diagnose_szse_snapshots as diagnosis


def events():
    source = frames([(1,1,'S',300,10.,'L','09:24:00'),
                     (2,2,'B',100,10.,'L','09:24:00'),
                     (4,4,'B',100,10.,'L','09:30:01')],
                    [(3,2,1,100,10.,'N','09:25:00'),
                     (5,4,1,100,10.,'N','09:30:01')])
    return source, build_event_stream(*source).rename(columns={'evtype':'etype','price_i':'price_tick'})


def test_volume_alignment_includes_auction_and_retains_order_interval():
    _, stream = events()
    snapshots = pd.DataFrame([dict(source_event_time='2026-06-30 09:30:00',total_volume=200,num_trades=2,last_price=10.),
                              dict(source_event_time='2026-06-30 09:30:00',total_volume=100,num_trades=1,last_price=10.)])
    aligned, _ = align_positions(stream, snapshots)
    assert aligned[0]['volume_position'] == 4
    assert aligned[0]['timestamp_position'] == 2
    assert aligned[1]['interval_low'] == 2
    assert aligned[1]['interval_high'] == 3
    assert aligned[1]['volume_position'] == 2


def test_volume_match_alone_does_not_certify_trade_count_or_last_price():
    _, stream = events()
    snapshots = pd.DataFrame([dict(source_event_time='2026-06-30 09:30:00',total_volume=100,num_trades=2,last_price=10.),
                              dict(source_event_time='2026-06-30 09:30:00',total_volume=100,num_trades=1,last_price=11.),
                              dict(source_event_time='2026-06-30 09:30:00',total_volume=150,num_trades=1,last_price=10.)])
    aligned, _ = align_positions(stream, snapshots)
    assert [r['status'] for r in aligned] == ['trade_count_mismatch','last_price_mismatch','no_volume_match']
    assert all(r['volume_position'] == -1 for r in aligned)


def test_depth_quantity_extra_and_missing_have_signed_differences():
    a = ([100000,99900],[200,100])
    e = ([100000,99800],[100,300])
    result = level_differences(a,e,'B')
    assert [(r['kind'],r['delta_qty']) for r in result] == [('quantity',100),('replay_extra',100),('replay_missing',-300)]
    assert result[0]['first_rank'] == 1
    assert result[-1]['distance_ticks'] == 2


def test_tenth_level_does_not_claim_eleven_is_missing():
    a = (list(range(1000,0,-100)),[100]*10)
    e = (list(range(1100,100,-100)),[100]*10)
    result = level_differences(a,e,'B')
    assert [(r['kind'],r['price_tick']) for r in result] == [('replay_missing',1100)]


def test_diagnostic_checkpoint_preserves_existing_replay_state():
    source, stream = events()
    plan = ReplayPlan.from_tables(*source,day='2026-06-30')
    for fix in (False,True):
        diagnostic = DiagnosticBook(plan,fix_a=fix,fix_c=fix)
        reference = SZSEReplayBook(plan,fix_a=fix,fix_c=fix,validate=False)
        for event in stream.itertuples(index=False):
            for book in (diagnostic,reference):
                book.begin_event(event)
                if event.etype=='order':
                    book.apply_order(event.order_id,event.side,event.price_tick,event.qty,event.ord_type)
                elif event.etype=='trade':
                    book.apply_trade(event.bid_id,event.ask_id,event.qty)
                else:
                    book.apply_cancel(event.order_id,event.qty)
                book.finish_event()
            assert diagnostic.checkpoint() == [reference.depth(s,10) for s in ('B','S')]
            assert diagnostic.orders == reference.orders


def test_reproduction_gate_uses_previous_original_and_perfect_ac():
    previous = dict(records=[dict(code='000001',snapshots=dict(quiet_snapshots=10,
        original_all_levels_equal=9,AC_all_levels_equal=10))])
    records = [dict(code='000001',board='000',counts=dict(quiet_snapshots=10,
        original_quiet_timestamp_equal=9,AC_quiet_timestamp_equal=10))]
    assert reproduction_matches(records,previous)
    records[0]['counts']['AC_quiet_timestamp_equal'] = 9
    assert not reproduction_matches(records,previous)


def test_feasible_interval_distinguishes_order_cancel_timing(monkeypatch):
    source = frames([(1,1,'S',300,10.,'L','09:24:00'),
                     (2,2,'B',100,10.,'L','09:24:00'),
                     (4,4,'B',100,9.99,'L','09:30:01')],
                    [(3,2,1,100,10.,'N','09:25:00')],
                    [(5,1,'S',100,'09:30:02')])
    row = dict(source_event_time='2026-06-30 09:30:03',total_volume=100,num_trades=1,last_price=10.)
    for side in ('bid','ask'):
        for i in range(1,11):
            row[f'{side}_price_{i}'] = (9.99 if side=='bid' else 10.) if i==1 else 0
            row[f'{side}_qty_{i}'] = (100 if side=='bid' else 200) if i==1 else 0
    monkeypatch.setattr(diagnosis,'PROBE_INTERVALS',True)
    result = diagnosis.audit_stock(source,pd.DataFrame([row]),'000001')
    assert result['counts']['AC_quiet_volume_equal']==0
    assert result['counts']['AC_quiet_feasible_equal']==1
    assert min(map(float,result['distributions']['AC_feasible_nearest_hold_lag_ms']))>=1000


def test_offset_fitting_uses_training_grid_and_strict_next_trade_bound():
    stamp = diagnosis.OPEN
    positions = [dict(snapshot_ns=stamp,volume_position=0,interval_low=0,interval_high=0),
                 dict(snapshot_ns=stamp+3_000_000_000,volume_position=2,interval_low=2,interval_high=2)]
    times = [stamp+590_000_000,stamp+600_000_000,stamp+5_000_000_000,stamp+5_100_000_000]
    result = diagnosis.fit_snapshot_offset(positions,times)
    assert result['training_samples']==1
    assert result['offset_ms']==595
    assert result['lower_ms']==590 and result['upper_ms']==600
