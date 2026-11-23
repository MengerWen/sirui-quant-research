"""公开价位量按实际挂出和减量计算，不使用原始委托价格。"""
import os

import pandas as pd
import pytest

from algobench.sse_visible_input import public_price_level_quantities,substitute_public_input
from algobench.event_prestate import _PostStateFrame
from test_public_factor_input import public_fixture


@pytest.mark.parametrize('native', [False, True])
def test_price_level_uses_public_price_and_defers_initial_execution_remainder(native):
    facts=pd.DataFrame(dict(order_id=[1,2,3],side=['B','S','B'],has_add=[True,True,True],
        display_price=[100.,102.,101.],quantity=[500,300,200],initial_quantity=[0,0,100],
        initial_end_seq=[1,2,5])).set_index('order_id',drop=False)
    events=pd.DataFrame(dict(seq=[1,2,3,5,7,8],etype=['order','order','order','trade','cancel','trade'],
        order_id=[1,2,3,0,1,0],bid_id=[0,0,0,3,0,3],ask_id=[0,0,0,2,0,2],
        qty=[500,300,200,100,100,50]))
    rows=pd.DataFrame(dict(seq=[3,5,6,7,8,9],action_side=['B','B','B','B','S','B'],
        price_tick=[100.,101.,101.,100.,102.,101.]))
    expected = [500,0,100,500,200,50]
    if native:
        from algobench.formal_array_native import ArrayNativeExecution, array_native_execution
        from algobench.sse_public_levels_native import load_public_levels

        manifest = os.environ.get('SIRUI_SSE_PUBLIC_LEVELS_MANIFEST')
        if not manifest:
            pytest.skip('explicit frozen public-level build required')
        library = load_public_levels(manifest)
        assert library.before(events,facts,rows).tolist()==expected
        assert library.before(events,facts,rows.iloc[::-1]) is None
        with array_native_execution(ArrayNativeExecution(True, manifest, public_level_manifest=manifest)):
            observation = {}
            assert public_price_level_quantities(events,facts,rows,observation=observation).tolist()==expected
            assert observation['backend']=='native'
            assert public_price_level_quantities(events,facts,rows.iloc[::-1],observation=observation).tolist()==expected[::-1]
            assert observation['backend']=='reference'
            events.loc[len(events)] = [10,'cancel',3,0,0,100]
            assert library.before(events,facts,rows) is None
            with pytest.raises(ValueError,match='became negative'):
                public_price_level_quantities(events,facts,rows)
    else:
        assert public_price_level_quantities(events,facts,rows).tolist()==expected


def test_poststate_action_price_and_initial_queue_use_public_action_definition():
    events,replay,facts=public_fixture()
    trade=events.iloc[[1]].copy()
    trade['etype']='trade';trade['seq']=3;trade['price_tick']=100000.
    events=pd.concat([events,trade],ignore_index=True)
    post=replay.event_prestate.copy()
    leg=post.iloc[[1]].copy();leg['event_leg']='trade_bid';leg['seq']=3;leg['price_tick']=0.
    post=pd.concat([post,leg],ignore_index=True)
    replay.event_prestate.attrs['szse_post_state_frame']=_PostStateFrame(post)
    value=substitute_public_input(events,replay,facts,variant='px')
    post=value.event_prestate.attrs['szse_post_state_frame'].frame
    assert post.loc[post.event_leg.eq('trade_bid'),'price_tick'].tolist()==[100000.]
    assert post.loc[post.event_leg.eq('order') & post.action_order_id.eq(2),'qty_ahead_pre'].tolist()==[0.]
