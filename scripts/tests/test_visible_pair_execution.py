from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
sys.path.insert(0,str(ROOT/'因子/algobench/tests'))
from algobench.formal_scorers import build_pair_stream_transform
from algobench.visible_candidate_policy import _ACTIVE
from test_formal_response_scorers import _artifacts, _params


@pytest.mark.parametrize('logic', ('urgent_repost','same_level_refresh','price_saving_repost','aggressive_repost','queue_improving_repost','cancel_to_marketable'))
def test_visible_pair_columnar_transform_matches_reference_frame(logic):
    artifacts = _artifacts(new_price=102,shock_column='aggressive_trade_pressure_strength',replacement_ahead=0.)
    sell = artifacts.market_impacts.copy()
    sell['response_side']='S'
    sell['aggressive_trade_pressure_strength']=0.
    artifacts=replace(artifacts,market_impacts=pd.concat([artifacts.market_impacts,sell],ignore_index=True))
    frame=artifacts.pair_candidates.copy()
    frame['edge_score']=.73
    params=_params(logic)
    results=[]
    for reference in (True,False):
        token=_ACTIVE.set(SimpleNamespace(pure_ids=frozenset(),reference_pair_transforms=reference))
        try:
            results.append(build_pair_stream_transform(artifacts,params,base_logic=logic)(frame.copy()))
        finally:
            _ACTIVE.reset(token)
    pd.testing.assert_frame_equal(results[0],results[1],check_exact=True)
