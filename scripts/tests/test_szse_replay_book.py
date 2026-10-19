from pathlib import Path
import sys

import pandas as pd
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_visible_tables import frames
from sse_stage1_common import ROOT
from algobench.szse_replay import ReplayPlan, SZSEReplayBook
from snapshot.events import build_event_stream
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate


def normalized(source):
    events = build_event_stream(*source).rename(columns=dict(evtype='etype', data_time='ts', price_i='price_tick'))
    events['event_pos'] = np.arange(len(events))
    return events


def run(source, **kwargs):
    book = SZSEReplayBook(ReplayPlan.from_tables(*source, day='2026-06-30'), **kwargs)
    states = []
    for event in normalized(source).itertuples(index=False):
        book.begin_event(event)
        if event.etype == 'order':
            book.apply_order(event.order_id, event.side, event.price_tick, event.qty, event.ord_type)
        elif event.etype == 'trade':
            book.apply_trade(event.bid_id, event.ask_id, event.qty)
        else:
            book.apply_cancel(event.order_id, event.qty)
        book.finish_event()
        states.append((book.best_price('B'), book.best_price('S')))
    return book, states


def sweeping_limit():
    return frames([(1, 1, 'B', 100, 9.99, 'L', '09:24:00'),
        (2, 2, 'S', 100, 10., 'L', '09:24:00'),
        (3, 3, 'S', 200, 10.01, 'L', '09:24:00'),
        (4, 10, 'B', 300, 10.01, 'L', '09:30:00'),
        (7, 20, 'B', 100, 9.99, 'L', '09:30:01')],
        [(5, 10, 2, 100, 10., 'N', '09:30:00'),
         (6, 10, 3, 200, 10.01, 'N', '09:30:00')])


def test_aggressor_is_absent_until_initial_matching_finishes():
    fixed, states = run(sweeping_limit())
    original, old_states = run(sweeping_limit(), fix_a=False, fix_c=False)
    assert states[3] == (99900, 100000)
    assert old_states[3] == (100100, 100000)
    assert not fixed.counts
    assert fixed.finalize(end='2026-06-30 09:35:00')['conservation_violations'] == 0


def test_market_residual_prices_following_own_best_and_fifo():
    source = frames([(1, 1, 'B', 100, 9.99, 'L', '09:24:00'),
        (2, 2, 'S', 100, 10., 'L', '09:24:00'),
        (3, 10, 'B', 200, 0., 'M', '09:30:00'),
        (5, 20, 'B', 100, 0., 'U', '09:30:01'),
        (6, 30, 'S', 100, 10., 'L', '09:30:02'),
        (8, 40, 'S', 100, 10.01, 'L', '09:30:03')],
        [(4, 10, 2, 100, 10., 'N', '09:30:00'),
         (7, 10, 30, 100, 10., 'N', '09:30:02')])
    book, _ = run(source)
    assert book.orders[20].price_i == 100000
    assert book.orders[10].remaining == 0
    assert not book.counts
    assert book.market_best_seconds[10] == 2.
    assert book.finalize(end='2026-06-30 09:35:00')['conservation_violations'] == 0


def test_terminal_matching_residual_is_not_published():
    source = frames([(1, 1, 'S', 100, 10., 'L', '09:24:00'),
        (2, 10, 'B', 200, 10., 'L', '09:34:59.999')],
        [(3, 10, 1, 100, 10., 'N', '09:34:59.999')])
    book, states = run(source)
    assert states[-1] == (None, None)
    result = book.finalize(end='2026-06-30 09:35:00')
    assert result['final_unrested_quantity'] == 100 and not result['conservation_violations']


def test_shared_prestate_hook_preserves_explicit_original_and_captures_event_post_book():
    from algobench.replay_options import ReplayOptions
    source = sweeping_limit()
    windows = split_event_windows(canonicalize_event_block(normalized(source)))
    native = build_event_prestate(windows, accelerated=False, replay_options=ReplayOptions())
    plan = ReplayPlan.from_tables(*source, day='2026-06-30')
    legacy_book = SZSEReplayBook(plan, fix_a=False, fix_c=False)
    legacy = build_event_prestate(windows, accelerated=False, _replay_book=legacy_book, replay_options=ReplayOptions())
    pd.testing.assert_frame_equal(native, legacy, check_exact=True)
    fixed = build_event_prestate(windows, accelerated=False,
        _replay_book=SZSEReplayBook(plan), _capture_post=True, replay_options=ReplayOptions())
    assert fixed.attrs['szse_replay_version'] == 'szse-matching-episodes-v1'
    assert fixed.loc[fixed.seq.eq(5), 'best_bid_tick_pre'].eq(99900).all()
    post = fixed.attrs['szse_post_state_frame'].frame
    assert post.loc[post.seq.eq(5), 'best_ask_tick_pre'].eq(100100).all()


def test_stock_audit_separates_order_trade_and_cancel_prestate():
    from audit_szse_replay_validation import audit_stock
    result = audit_stock(sweeping_limit(), code='000001')
    assert result['comparison']['trade_A_book_differences'] == 2
    assert result['comparison'].get('order_A_book_differences', 0) == 0
    assert result['validation']['AC']['conservation_violations'] == 0


def test_fifo_violation_is_counted_without_stopping_the_stream():
    source = frames([(1, 1, 'S', 100, 10., 'L', '09:24:00'),
        (2, 2, 'S', 100, 10., 'L', '09:24:00'),
        (3, 10, 'B', 100, 10., 'L', '09:30:00'),
        (5, 20, 'B', 100, 9.99, 'L', '09:30:01')],
        [(4, 10, 2, 100, 10., 'N', '09:30:00')])
    book, _ = run(source)
    assert book.counts['passive_fifo'] == 1
    assert book.orders[20].remaining == 100


def test_explicit_context_reaches_fused_and_depth_entries_and_restores_them():
    from algobench import formal_event_replay, depth_match_panel
    from algobench.szse_replay import replay_context
    source = sweeping_limit()
    events = normalized(source)
    windows = split_event_windows(canonicalize_event_block(events))
    original = formal_event_replay.build_event_prestate
    with replay_context(ReplayPlan.from_tables(*source,day='2026-06-30'),fix_a=True,fix_c=True):
        frame = formal_event_replay.build_event_prestate(windows)
        assert frame.loc[frame.seq.eq(5),'best_bid_tick_pre'].eq(99900).all()
        projection = depth_match_panel.project_depth_match_events(events)
        assert len(projection) == 2
    assert formal_event_replay.build_event_prestate is original


def test_snapshot_plan_uses_only_the_authorized_snapshot_table_and_restores_schema():
    from szse_quiet_snapshots import snapshot_gateway, COLUMNS
    from snapshot import io
    from snapshot.query_plan import QueryPlan
    from snapshot.io import DataTimeInterval
    before = dict(io.TABLE_COLUMNS)
    with snapshot_gateway():
        plan = QueryPlan.for_research('2026-06-30',['000001'],tables=('snapshot',),
            columns_by_table={'snapshot':COLUMNS},data_time_intervals_by_table={
                'snapshot':(DataTimeInterval('2026-06-30 09:30:00','2026-06-30 09:35:00'),)})
        sql = io.build_select_sql(plan.code_range_spec('snapshot',['000001']))
        assert 'FROM snapshot' in sql and "date = '2026-06-30'" in sql
        assert 'source_event_time >=' in sql and 'ORDER BY' not in sql
    assert io.TABLE_COLUMNS == before


def test_quiet_snapshots_exclude_half_second_neighborhood_on_both_sides():
    from szse_quiet_snapshots import quiet_frames
    snapshots = pd.DataFrame(dict(source_event_time=pd.to_datetime([
        '2026-06-30 09:30:00','2026-06-30 09:30:01','2026-06-30 09:30:02'])))
    for side in ('bid','ask'):
        for i in range(1,11):
            snapshots[f'{side}_price_{i}'] = 10.+i*.01
            snapshots[f'{side}_qty_{i}'] = 100
    events = pd.to_datetime(['2026-06-30 09:30:00.500','2026-06-30 09:30:02.100']).asi8
    assert not quiet_frames(snapshots,events)


def test_market_residual_uses_published_fill_price_and_keeps_source_conflicts_visible():
    source=frames([(1,1,'S',100,10.,'L','09:24:00'),
        (2,10,'B',200,0.,'M','09:30:00'),(4,20,'B',100,9.99,'L','09:30:01')],
        [(3,10,1,100,10.01,'N','09:30:00')])
    book,_=run(source)
    assert book.orders[10].price_i==100100
    assert book.counts['passive_price']==book.counts['passive_best']==1


def test_unquoted_own_best_order_keeps_the_original_accelerator_zero_action_price():
    source=frames([(1,10,'B',100,7.,'U','09:30:00')],
        cancels=[(2,10,'B',100,'09:30:00')])
    for fix in (False,True):
        book,_=run(source,fix_a=fix,fix_c=fix)
        assert book.orders[10].price_i==0
        assert book.orders[10].remaining==0
