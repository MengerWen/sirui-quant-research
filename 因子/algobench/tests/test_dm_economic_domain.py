import pandas as pd

from algobench.depth_match_panel import project_depth_match_events
from algobench.replay_options import ReplayOptions
from algobench.szse_replay import ReplayPlan
from snapshot.replay.visible import OBSERVABLE_IMMEDIATE_RESIDUAL, LIMIT_TERMINAL_CLOSURE


def test_dm_default_excludes_zero_execution_without_display_and_history_is_explicit():
    rows = []
    for seq,stamp,kind,oid,side,otype,price,quantity in (
        (1,'09:29:59','order',1,'B','L',10000,1000),
        (2,'09:29:59.001','order',2,'S','L',10200,1000),
        (3,'09:30:00','order',3,'B','M',0,100),
        (4,'09:30:00','cancel',3,'B','M',0,100),
        (5,'09:30:00.001','order',5,'B','L',10000,100),
    ):
        rows.append(dict(code='000001',channel_no=1,seq=seq,ts=pd.Timestamp('2026-06-30 '+stamp),
            etype=kind,order_id=oid,bid_id=0,ask_id=0,side=side,ord_type=otype,price_tick=price,qty=quantity))
    events = pd.DataFrame(rows)
    plan = ReplayPlan.from_events(events,cancel_classification=OBSERVABLE_IMMEDIATE_RESIDUAL,
        terminal_closure=LIMIT_TERMINAL_CLOSURE)
    assert plan.classifications[3].initial_quantity == 0
    assert not plan.classifications[3].has_visible_add
    kwargs = dict(replay_plan=plan,replay_options=ReplayOptions())
    current = project_depth_match_events(events,**kwargs)
    historical = project_depth_match_events(events,order_domain='historical_all_submissions',**kwargs)
    assert current.order_key.str.rsplit(':',n=1).str[-1].tolist() == ['5']
    assert historical.order_key.str.rsplit(':',n=1).str[-1].tolist() == ['3','5']
