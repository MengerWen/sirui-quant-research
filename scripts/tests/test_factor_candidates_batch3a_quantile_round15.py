import numpy as np
import pandas as pd
import pytest

import verify_factor_candidates_batch3a_round15 as oracle


@pytest.mark.parametrize('count,value', [
    (15,15.845905932564259), (17,55.609955182945804),
    (18,.7816388404971347), (19,14.230450610501785), (20,51.12449951379647),
])
def test_scalar_prefix_keeps_constant_quantile_exact_and_equality_non_abnormal(monkeypatch,count,value):
    days=pd.bdate_range('2024-06-01',periods=21).strftime('%Y-%m-%d').tolist()
    day=days[-1]
    history=np.array([value]*count+[np.nan]*(20-count)+[value])
    frame=pd.DataFrame({'date':days,'code':'000001','spread':history,'depth':history,
        'close':1.,'volume':1.,'total_turnover':1.,'circulation_a':1.})
    monkeypatch.setattr(oracle,'_DAY_FRAMES',{day:frame.tail(1).copy()})
    monkeypatch.setattr(oracle,'_HISTORY',{'000001':{'spread':history,'depth':history}})
    monkeypatch.setattr(oracle,'_HISTORY_CALENDAR',days)
    monkeypatch.setattr(oracle,'_PREFIX_GROUPS',{'000001':frame})
    def aggregate(f,bounds):
        threshold=f.spread_threshold.iloc[0]
        assert threshold==value, 'constant linear quantile must preserve its exact endpoint'
        assert not (value>threshold), 'a threshold tie is not an abnormal observation'
        return {},{}
    def temporal(f,calendar):
        out=f[['date']].copy()
        for name in ['spread_median','depth_median','spread_threshold','depth_threshold','spread_z','depth_z']:
            out[name]=value
        return out
    monkeypatch.setattr(oracle,'scalar_aggregate',aggregate)
    monkeypatch.setattr(oracle.production,'stock_history',temporal)
    monkeypatch.setattr(oracle.production,'market_day',lambda f,b:({},[]))
    oracle.scalar_market_prefix((day,{}))
