from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import factor_candidates_batch3a_round15 as production
import verify_factor_candidates_batch3a_round15 as oracle
from test_factor_candidates_batch3a_round15 import history


def test_industry_prefixes_cover_first_valid_and_first_day_after_a_holiday():
    _,days=history()
    column=production.vid('LIQCOMMON-INDUSTRY-002',2)
    table=pd.DataFrame([dict(date=d,industry=name,**{column:float(i) if i>=50 else np.nan})
                        for i,d in enumerate(days) for name in ['x','y']])
    picks=oracle.industry_samples(table,column)
    assert len(picks)==10 and not picks.duplicated(['date','industry']).any()
    assert days[50] in set(picks.date) and '2024-02-12' in set(picks.date)


def test_shared_prefixes_recompute_production_history_after_future_perturbation(monkeypatch):
    source,days=history()
    day=days[100]
    groups={};frames=[];arrays={}
    for j in range(10):
        code=f'{j:06d}'
        f=source.assign(code=code)
        n=np.arange(len(f),dtype=float)
        f['spread']=1+.2*np.cos(n*.5+j)
        f['depth']=100+20*np.sin(n+j)+n*.05
        groups[code]=f
        arrays[code]={c:f[c].to_numpy(float) for c in ['spread','depth']}
        values=production.stock_history(f,days).reset_index(drop=True)
        frames.append(f.merge(values,on=['date','code'],validate='one_to_one').assign(industry='x' if j<6 else 'y',is_suspended=False))
    whole=pd.concat(frames,ignore_index=True)
    current=whole.loc[whole.date.eq(day)]
    monkeypatch.setattr(oracle,'_PREFIX_GROUPS',groups)
    monkeypatch.setattr(oracle,'_HISTORY',arrays)
    monkeypatch.setattr(oracle,'_HISTORY_CALENDAR',days)
    monkeypatch.setattr(oracle,'_DAY_FRAMES',{day:current})
    bounds={side:dict(eligible=10,valid=[10]*20,blocked=[0]*20) for side in ['lower','upper']}
    _,proof=oracle.scalar_market_prefix((day,bounds))
    for c,value in proof['independent'][0].items():
        assert oracle.common.equal(value,proof['future_market'][c]),c
    for name,value in proof['independent'][1].items():
        assert oracle.common.equal(value,proof['future_industry'][name]),name
    assert proof['rows']==10 and proof['cpu_seconds']>0
