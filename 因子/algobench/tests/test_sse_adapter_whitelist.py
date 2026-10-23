"""扰动必须保持行序、消息身份与跨表动作对应。"""
import numpy as np

from algobench.audits.public_input_whitelist import perturb
from algobench.event_prestate import _PostStateFrame
from algobench.formal_factor_input import FactorInput
from test_public_factor_input import public_fixture


def test_event_position_perturbation_preserves_order_and_all_table_correspondence():
    events,replay,_=public_fixture()
    events['event_pos']=[0,2]
    replay.event_prestate['event_pos']=[0,2]
    replay.event_prestate.attrs['szse_post_state_frame']=_PostStateFrame(replay.event_prestate.copy())
    value=FactorInput(events,replay.lifecycle,replay.event_prestate)
    changed=perturb(value,'event_pos',seed=7)
    assert np.all(np.diff(changed.events.event_pos)>1)
    assert changed.events.event_pos.tolist()==changed.event_prestate.event_pos.tolist()
    assert changed.events.event_pos.tolist()==changed.event_prestate.attrs['szse_post_state_frame'].frame.event_pos.tolist()
    assert value.events.event_pos.tolist()==[0,2]


def test_provenance_perturbation_preserves_numerical_tables():
    events,replay,_=public_fixture()
    replay.event_prestate.attrs['replay_options']={'version':'v6','post':True}
    replay.event_prestate.attrs['szse_post_state_frame']=_PostStateFrame(replay.event_prestate.copy())
    value=FactorInput(events,replay.lifecycle,replay.event_prestate)
    changed=perturb(value,'attrs.replay_options',seed=7)
    assert changed.event_prestate.equals(value.event_prestate)
    assert changed.event_prestate.attrs['replay_options']!={'version':'v6','post':True}
    assert value.event_prestate.attrs['replay_options']=={'version':'v6','post':True}


def test_provenance_candidate_absent_from_source_is_still_perturbed():
    events,replay,_=public_fixture()
    replay.event_prestate.attrs['szse_post_state_frame']=_PostStateFrame(replay.event_prestate.copy())
    value=FactorInput(events,replay.lifecycle,replay.event_prestate)
    changed=perturb(value,'attrs.legal_unrested_trade_legs',seed=7)
    assert 'legal_unrested_trade_legs' not in value.event_prestate.attrs
    assert 'legal_unrested_trade_legs' in changed.event_prestate.attrs
