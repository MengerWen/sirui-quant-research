from pathlib import Path
from dataclasses import replace
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
sys.path.insert(0,str(ROOT/'因子/algobench/tests'))
from algobench.formal_scorers import _build_response_pair_transform
from algobench.visible_candidate_policy import _ACTIVE
from test_formal_response_scorers import _artifacts, _params


@pytest.mark.parametrize('mode,column,price', [
    ('aggressive','aggressive_trade_pressure_strength',102),
    ('retreat','retreat_trade_pressure_strength',98),
    ('queue','queue_dilution_strength',100)])
@pytest.mark.parametrize('pure',[False,True])
def test_visible_response_batch_is_bitwise_reference_with_known_and_pure_nodes(mode,column,price,pure):
    artifacts=_artifacts(new_price=price,shock_column=column,replacement_ahead=0.)
    sell=artifacts.market_impacts.copy()
    sell['response_side']='S'
    sell[column]=0.
    artifacts=replace(artifacts,market_impacts=pd.concat([artifacts.market_impacts,sell],ignore_index=True))
    params=_params('depletion_or_large_trade_response')
    frame=artifacts.pair_candidates.copy()
    frame['edge_score']=.73
    if pure:
        frame['directed_price_change_ticks']=np.nan
        frame['replacement_submit_qty']=50.
    rules=((column,mode,'proof_response'),)
    results=[]
    for reference in (True,False):
        token=_ACTIVE.set(SimpleNamespace(pure_ids=frozenset({2}) if pure else frozenset(),reference_response=reference))
        try:
            results.append(_build_response_pair_transform(artifacts,params,rules=rules)(frame.copy()))
        finally:
            _ACTIVE.reset(token)
    pd.testing.assert_frame_equal(results[0],results[1],check_exact=True)
    if not pure or mode=='retreat':
        assert results[0].edge_score.iloc[0]>0
