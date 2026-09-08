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
                     event(5, '09:30:00', order_id=5, side='B', ord_type='?', price_tick=101)]
    r = project_depth_match_events(pd.DataFrame(rows)).iloc[0]
    assert r.lag_D1 == 200
    assert r.D1 == 100
    assert r.A == -1
    assert r.R2 == -1


def test_market_type_does_not_invent_second_level_reach():
    rows = book() + [event(4, '09:30:00', order_id=4, side='B', ord_type='M')]
    r = project_depth_match_events(pd.DataFrame(rows)).iloc[0]
    assert (r.A, r.R2, r.B1) == (1, -1, -1)


def test_order_keys_duplicates_and_conservation():
    rows = book() + [event(4, '09:30:00', order_id=4, side='B', ord_type='L', price_tick=101)]
    pd.testing.assert_frame_equal(project_depth_match_events(pd.DataFrame(rows)),
                                  project_depth_match_events(pd.DataFrame(rows + [rows[-1]])))
    bad = dict(rows[-1], qty=200)
    with pytest.raises(ValueError, match='conflict'):
        project_depth_match_events(pd.DataFrame(rows + [bad]))
    with pytest.raises(ValueError, match='conservation'):
        project_depth_match_events(pd.DataFrame(rows + [event(5, '09:30:01', 'cancel', order_id=4, qty=101)]))


def test_two_channels_do_not_invent_book_or_adjacent_order():
    rows = book() + [event(4, '09:30:00', order_id=4, side='B', ord_type='L', price_tick=101)]
    rows += [dict(r, channel_no=2) for r in rows]
    p = project_depth_match_events(pd.DataFrame(rows))
    assert len(p) == 2
    assert p.A.eq(-1).all()
    assert p.order_key.nunique() == 2
