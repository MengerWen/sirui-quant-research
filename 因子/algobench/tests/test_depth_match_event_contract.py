from datetime import time

import numpy as np
import pandas as pd
import pytest

from algobench.depth_match_panel import project_depth_match_events

DAY = '2026-04-01'


def event(seq, clock, kind='order', **kw):
    row = dict(channel_no=1, code='000001', seq=seq, ts=pd.Timestamp(f'{DAY} {clock}'),
               etype=kind, qty=100, price_tick=0, side='', ord_type='',
               order_id=0, bid_id=0, ask_id=0)
    row.update(kw)
    return row


def book():
    return [event(1, '09:29:58', order_id=1, side='B', ord_type='L', price_tick=99),
            event(2, '09:29:58.100', order_id=2, side='S', ord_type='L', price_tick=101, qty=200),
            event(3, '09:29:58.200', order_id=3, side='S', ord_type='L', price_tick=102, qty=300)]


def test_prestate_and_confirmed_initial_fill():
    rows = book() + [event(4, '09:30:00', order_id=4, side='B', ord_type='L', price_tick=101, qty=200),
                     event(5, '09:30:00', 'trade', bid_id=4, ask_id=2, price_tick=101, qty=200)]
    p = project_depth_match_events(pd.DataFrame(rows))
    r = p.iloc[0]
    assert (r.Q, r.D1, r.D2, r.p1, r.p2, r.A, r.R2, r.B1, r.E) == (200, 200, 300, 101, 102, 1, 0, 1, 1)
    assert r.lag_D1 == 200


def test_cutoff_invariance_and_unfinished_phase():
    rows = book() + [event(4, '09:34:59.990', order_id=4, side='B', ord_type='L', price_tick=101, qty=200)]
    p = project_depth_match_events(pd.DataFrame(rows))
    assert p.E.tolist() == [-1]
    for qty in [200, 999]:
        future = event(5, '09:35:00', 'trade', bid_id=4, ask_id=2, price_tick=101, qty=qty)
        pd.testing.assert_frame_equal(p, project_depth_match_events(pd.DataFrame(rows + [future])))


def test_partial_cancels_and_passive_role():
    rows = book() + [event(4, '09:30:00', order_id=4, side='B', ord_type='L', price_tick=101, qty=300),
                     event(5, '09:30:00.010', 'trade', bid_id=4, ask_id=2, price_tick=101, qty=200),
                     event(6, '09:30:00.040', 'cancel', order_id=4, qty=40),
                     event(7, '09:30:00.110', 'cancel', order_id=4, qty=60)]
    p = project_depth_match_events(pd.DataFrame(rows))
    assert (p.iloc[0].E, p.iloc[0].excess_cancel) == (1, 1)
    rows[-1]['ts'] += pd.Timedelta(milliseconds=1)
    assert project_depth_match_events(pd.DataFrame(rows)).iloc[0].excess_cancel == 0
    rows = rows[:5] + [event(6, '09:30:00.020', order_id=6, side='S', ord_type='L', price_tick=101, qty=100),
                      event(7, '09:30:00.030', 'trade', bid_id=4, ask_id=6, price_tick=101, qty=100)]
    r = project_depth_match_events(pd.DataFrame(rows)).iloc[0]
    assert r.E == 1
    assert r.active_qty == 200
    assert r.excess_cancel == 0


def test_strict_lag_boundary_and_unknown_type():
    rows = book() + [event(4, '09:29:59', 'cancel', order_id=2, qty=100),
                     event(5, '09:30:00', order_id=5, side='B', ord_type='L', price_tick=101)]
    r = project_depth_match_events(pd.DataFrame(rows)).iloc[0]
    assert r.lag_D1 == 200
    assert r.D1 == 100
    assert r.A == 1
    assert r.R2 == 0
    rows[-1]['ord_type'] = '?'
    with pytest.raises(ValueError, match='unknown source order type'):
        project_depth_match_events(pd.DataFrame(rows))


def test_rolling_window_keeps_pre_window_orders_and_excludes_exact_one_second_state():
    rows = [
        event(1, '09:30:58', order_id=1, side='B', ord_type='L', price_tick=99),
        event(2, '09:30:58.100', order_id=2, side='S', ord_type='L', price_tick=101, qty=200),
        event(3, '09:30:58.200', order_id=3, side='S', ord_type='L', price_tick=102, qty=300),
        event(4, '09:30:59', 'cancel', order_id=2, qty=100),
        event(5, '09:31:00', order_id=5, side='B', ord_type='L', price_tick=101),
        event(6, '09:36:00', 'trade', bid_id=5, ask_id=2, qty=100, price_tick=101),
    ]
    timing = dict(window_start=time(9, 31), cutoff=time(9, 36))
    projection = project_depth_match_events(pd.DataFrame(rows), **timing)
    pd.testing.assert_frame_equal(projection, project_depth_match_events(pd.DataFrame(rows[:-1]), **timing))
    assert len(projection) == 1
    match = projection.iloc[0]
    assert (match.D1, match.lag_D1, match.p1, match.lag_p1, match.lag_observable) == (100, 200, 101, 101, True)


def test_market_type_does_not_invent_second_level_reach():
    rows = book() + [event(4, '09:30:00', order_id=4, side='B', ord_type='M'),
                     event(5, '09:30:00', 'trade', bid_id=4, ask_id=2, price_tick=101)]
    r = project_depth_match_events(pd.DataFrame(rows)).iloc[0]
    assert (r.A, r.R2, r.B1) == (1, -1, -1)


def test_one_sided_book_is_legal_and_empty_opponent_is_known_nonmarketable():
    rows=[event(1,'09:29:58',order_id=1,side='B',ord_type='L',price_tick=99,qty=100),
          event(2,'09:30:00',order_id=2,side='B',ord_type='L',price_tick=99,qty=100),
          event(3,'09:30:00.010',order_id=3,side='S',ord_type='L',price_tick=99,qty=200),
          event(4,'09:30:00.011','trade',bid_id=1,ask_id=3,price_tick=99,qty=100),
          event(5,'09:30:00.012','trade',bid_id=2,ask_id=3,price_tick=99,qty=100)]
    p=project_depth_match_events(pd.DataFrame(rows))
    assert p.A.tolist()==[0,1]
    assert p.D1.tolist()==[0,200]
    assert p.E.iloc[-1]==1


def test_order_keys_duplicates_and_conservation():
    rows = book() + [event(4, '09:30:00', order_id=4, side='B', ord_type='L', price_tick=101)]
    pd.testing.assert_frame_equal(project_depth_match_events(pd.DataFrame(rows)),
                                  project_depth_match_events(pd.DataFrame(rows + [rows[-1]])))
    bad = dict(rows[-1], qty=200)
    with pytest.raises(ValueError, match='conflict'):
        project_depth_match_events(pd.DataFrame(rows + [bad]))
    with pytest.raises(ValueError, match='qty exceeds remaining'):
        project_depth_match_events(pd.DataFrame(rows + [event(5, '09:30:01', 'cancel', order_id=4, qty=101)]))


def test_two_channels_do_not_invent_book_or_adjacent_order():
    rows = book() + [event(4, '09:30:00', order_id=4, side='B', ord_type='L', price_tick=101)]
    rows += [dict(r, channel_no=2) for r in rows]
    p = project_depth_match_events(pd.DataFrame(rows))
    assert len(p) == 2
    assert p.A.eq(-1).all()
    assert p.order_key.nunique() == 2


def test_random_valid_events_match_known_book_and_execution_reference():
    rng=np.random.default_rng(713)
    rows=book();expected=[];seq=4;oid=4
    depth=200
    for i in range(80):
        clock=pd.Timestamp(f'{DAY} 09:30')+pd.Timedelta(milliseconds=i*500)
        q=depth
        rows.append(event(seq,str(clock.time()),order_id=oid,side='B',ord_type='L',price_tick=101,qty=q))
        rows.append(event(seq+1,str((clock+pd.Timedelta(milliseconds=1)).time()),'trade',bid_id=oid,
                          ask_id=2 if i==0 else oid-1,price_tick=101,qty=q))
        expected.append((q,depth,300,101,102,1))
        depth=int(rng.choice([100,199,200,350,10000]))
        rows.append(event(seq+2,str((clock+pd.Timedelta(milliseconds=2)).time()),order_id=oid+1,
                          side='S',ord_type='L',price_tick=101,qty=depth))
        seq+=3;oid+=2
    p=project_depth_match_events(pd.DataFrame(rows))
    observed=p.loc[p.side.eq(1),['Q','D1','D2','p1','p2','E']]
    np.testing.assert_array_equal(observed.to_numpy(),np.array(expected))
    reference=project_depth_match_events(pd.DataFrame(rows),compact=False)
    pd.testing.assert_frame_equal(p,reference)


def test_factor_cutoff_invariance_includes_denominator_and_unknown_counts():
    from algobench.depth_match_factors import aggregate_depth_match
    rows=book()+[event(4,'09:34:59.950',order_id=4,side='B',ord_type='L',price_tick=101,qty=300),
                 event(5,'09:34:59.960','trade',bid_id=4,ask_id=2,price_tick=101,qty=200)]
    for prefix in (rows, rows+[event(6,'09:34:59.970','cancel',order_id=4,qty=100)]):
        before=aggregate_depth_match(project_depth_match_events(pd.DataFrame(prefix)))
        after=aggregate_depth_match(project_depth_match_events(pd.DataFrame(prefix+[
            event(7,'09:35:00','cancel',order_id=4,qty=100),
            event(8,'09:35:00.100',order_id=8,side='S',ord_type='L',price_tick=101,qty=100)])))
        for left,right in zip(before,after):
            pd.testing.assert_series_equal(pd.Series(left),pd.Series(right))


def test_shared_input_only_compilation_preserves_numeric_projection():
    from algobench.depth_match_panel import prepare_depth_match_kernels
    from algobench.depth_match_factors import aggregate_depth_match
    rows=pd.DataFrame(book()+[event(4,'09:30:00',order_id=4,side='B',ord_type='L',price_tick=101,qty=200),
        event(5,'09:30:00.010','trade',bid_id=4,ask_id=2,price_tick=101,qty=200)])
    expected=project_depth_match_events(rows,compact=False)
    prepare_depth_match_kernels()
    prepare_depth_match_kernels()
    actual=project_depth_match_events(rows,canonical_ordered=True)
    pd.testing.assert_frame_equal(actual,expected)
    for a,b in zip(aggregate_depth_match(actual),aggregate_depth_match(expected)):
        pd.testing.assert_series_equal(pd.Series(a),pd.Series(b))
