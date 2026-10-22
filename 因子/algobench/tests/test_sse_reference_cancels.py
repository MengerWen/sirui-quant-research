"""公开参照仅保留实际发布的撤单动作。"""
from types import SimpleNamespace

import pandas as pd

from algobench.event_prestate import _PostStateFrame
from algobench.sse_visible_input import substitute_public_input
from algobench.sse_visible_v3 import public_order_facts
from test_public_factor_input import public_fixture


def test_zero_visible_order_still_supplies_automatic_cancel_exclusion():
    plan = SimpleNamespace(source_day='2026-06-30',
        orders={9: SimpleNamespace(seq=5)},
        classifications={9: SimpleNamespace(initial_quantity=0, published_remainder=0,
            removed_cancel_seq=6)})
    facts = public_order_facts(plan, pd.DataFrame(columns=['bid_id','ask_id','data_time']))
    assert facts.empty
    assert facts.attrs['removed_cancel_sequences'] == (6,)


def test_automatic_cancel_exclusion_covers_events_prestate_and_poststate():
    events, replay, facts = public_fixture()
    facts.attrs['removed_cancel_sequences'] = (3,)
    cancels = events.iloc[[0,0]].copy()
    cancels['etype'] = 'cancel'
    cancels['seq'] = [3,4]
    cancels['order_id'] = [9,1]
    events = pd.concat([events,cancels],ignore_index=True)
    states = replay.event_prestate.iloc[[0,0]].copy()
    states['event_leg'] = 'cancel'
    states['seq'] = [3,4]
    states['action_order_id'] = [9,1]
    replay.event_prestate = pd.concat([replay.event_prestate,states],ignore_index=True)
    replay.event_prestate.attrs['szse_post_state_frame'] = _PostStateFrame(replay.event_prestate.copy())
    value = substitute_public_input(events,replay,facts,variant='px')
    for frame in (value.events,value.event_prestate,
                  value.event_prestate.attrs['szse_post_state_frame'].frame):
        assert 3 not in set(frame.seq)
        assert 4 in set(frame.seq)
    assert 3 in set(events.seq)
