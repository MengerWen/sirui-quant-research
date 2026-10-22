"""公开 L 订单的金额基准说明来自公开提交价。"""
import pandas as pd

from algobench.event_prestate import _PostStateFrame
from algobench.sse_visible_input import substitute_public_input
from test_public_factor_input import public_fixture


def test_public_amount_reference_reason_matches_price_in_all_three_layers():
    events,replay,facts = public_fixture()
    replay.lifecycle['amount_reference_reason_pre'] = ['same_side_bbo','opponent_bbo']
    replay.event_prestate['amount_reference_reason_pre'] = ['same_side_bbo','opponent_bbo']
    cancel = replay.event_prestate.iloc[[0]].copy()
    cancel['event_leg'] = 'cancel'
    cancel['seq'] = 3
    cancel['amount_reference_reason_pre'] = 'not_applicable'
    replay.event_prestate = pd.concat([replay.event_prestate,cancel],ignore_index=True)
    replay.event_prestate.attrs['szse_post_state_frame'] = _PostStateFrame(replay.event_prestate.copy())
    value = substitute_public_input(events,replay,facts,variant='px')
    assert value.lifecycle.amount_reference_reason_pre.eq('submit_price').all()
    for frame in (value.event_prestate,value.event_prestate.attrs['szse_post_state_frame'].frame):
        assert frame.loc[frame.event_leg.eq('order'),'amount_reference_reason_pre'].eq('submit_price').all()
        assert frame.loc[frame.event_leg.eq('cancel'),'amount_reference_reason_pre'].eq('not_applicable').all()
    assert replay.lifecycle.amount_reference_reason_pre.tolist() == ['same_side_bbo','opponent_bbo']
