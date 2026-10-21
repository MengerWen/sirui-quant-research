"""批量订单定位保留原生整数身份与匹配块释放边界。"""
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_szse_replay_production import market_source
from test_szse_replay_book import normalized
from algobench.event_prestate_accel import _prepare_episodes
from algobench.replay_options import ReplayOptions
from algobench.szse_replay import ReplayPlan


@pytest.mark.parametrize('wide',[False,True])
def test_episode_indices_use_exact_native_order_ids_and_endpoints(wide):
    source=market_source();offset=2**53 if wide else 0
    for table in source:
        for name in ('seq','order_id','bid_id','ask_id'):
            if name in table:table[name]+=offset
    events=normalized(source);options=ReplayOptions.corrected()
    plan=ReplayPlan.from_events(events,cancel_classification=options.cancel_classification,
        terminal_closure=options.terminal_closure)
    ids=np.array([1,2,10,20,30,40],np.int64)+offset
    deferred,releases,prices,_=_prepare_episodes(events,ids,np.array([99900,100000,100100],np.int64),options,plan)
    np.testing.assert_array_equal(deferred,[False,False,False,False,True,False])
    np.testing.assert_array_equal(releases,[-1,-1,-1,2,-1,-1,4,-1])
    np.testing.assert_array_equal(prices,[0,0,100000,0,100000,0])


def test_missing_episode_endpoint_is_still_rejected():
    events=normalized(market_source());options=ReplayOptions.corrected()
    plan=ReplayPlan.from_events(events,cancel_classification=options.cancel_classification,
        terminal_closure=options.terminal_closure)
    plan.orders[10]=plan.orders[10]._replace(initial_end_seq=9)
    with pytest.raises(ValueError,match='endpoint absent'):
        _prepare_episodes(events,np.array([1,2,10,20,30,40],np.int64),np.array([99900,100000,100100],np.int64),options,plan)
