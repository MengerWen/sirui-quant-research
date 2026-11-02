from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'因子/algobench/src'))
from algobench.factor_candidates_batch1a import stock_features,industry_relative,lifecycle_grid,consecutive


def bars(n=120):
    return pd.DataFrame(dict(volume=np.full(n,1000.),total_turnover=np.arange(n)+10000.,
        num_trades=np.full(n,10.),circulation_a=np.full(n,1e6),close=np.arange(n)*.01+10.,
        prev_close=np.arange(n)*.01+9.99,open=np.arange(n)*.01+10.,high=np.arange(n)*.01+10.1,
        low=np.arange(n)*.01+9.9,limit_up=np.full(n,15.),limit_down=np.full(n,5.)))


def test_post_decision_daily_fields_do_not_change_same_day():
    f=bars();expected=stock_features(f).iloc[100]
    f.loc[100,['close','high','low','volume','total_turnover','num_trades']]=[999,1000,1,1000000,1e12,12345]
    pd.testing.assert_series_equal(expected,stock_features(f).iloc[100])


def test_minimum_valid_observations_and_independent_grain_window():
    f=bars();f.loc[80:84,'volume']=0
    result=stock_features(f)
    assert result.loc[100,'VAR-ACTIVITY-CAPACITY-001-01']==np.mean(f.loc[85:99,'total_turnover'])
    f.loc[85,'volume']=0
    assert np.isnan(stock_features(f).loc[100,'VAR-ACTIVITY-CAPACITY-001-01'])
    f=bars();current=np.log(f.loc[99,'total_turnover']/f.loc[99,'num_trades'])
    history=np.log(f.loc[79:98,'total_turnover']/f.loc[79:98,'num_trades'])
    assert np.isclose(stock_features(f).loc[100,'VAR-ACTIVITY-GRAIN-001-02'],(current-history.mean())/history.std(ddof=1))


def test_signed_industry_deletions_match_literal_peer_samples():
    values=pd.Series([-4.,0.,0.,7.,2.])
    f=pd.DataFrame(dict(date=['a']*5,industry=['x']*4+['y']))
    actual=industry_relative(f,values)
    for i in range(4):assert actual[i]==values[i]-np.median(values.loc[[j for j in range(4) if j!=i]])
    assert np.isnan(actual[4])


def test_listing_intervals_include_delisting_day_and_preserve_suspension():
    f=bars(2);f['code']='000001';f['date']=['2024-01-02','2024-01-03']
    f['listed_date']='2024-01-02';f['de_listed_date']='2024-01-03';f['volume']=0
    out=lifecycle_grid(f,['2024-01-01','2024-01-02','2024-01-03','2024-01-04'])
    assert out.pool.tolist()==[False,True,True,False]


def test_limit_streak_breaks_and_caps_and_unknowns_remain_missing():
    x=pd.Series([1.]*12+[0.,-1.,-1.,np.nan,-1.])
    actual=consecutive(x)
    assert actual[11]==10 and actual[12]==0 and actual[14]==-2 and np.isnan(actual[15]) and np.isnan(actual[16])
    assert actual.iloc[:9].isna().all()
    assert consecutive(pd.Series([np.nan,1.,-1.])).iloc[-1]==-1


def test_sse_daily_instrument_membership_matches_formal_reference():
    f=bars(2);f['date']=['2024-01-02','2024-01-04'];f['code']='600001'
    f['listed_date']='2024-01-02';f['de_listed_date']=''
    days=['2024-01-02','2024-01-03','2024-01-04']
    assert lifecycle_grid(f,days).pool.tolist()==[True,False,True]
    f['code']='000001'
    assert lifecycle_grid(f,days).pool.tolist()==[True,True,True]


def test_comparable_multiday_return_uses_effective_daily_reference():
    f=bars();f.loc[97:99,'close']=[20.,10.,11.];f.loc[97:99,'prev_close']=[19.,10.,10.]
    expected=np.prod([20/19,10/10,11/10])-1
    assert np.isclose(stock_features(f).loc[100,'VAR-PREV-PATH-001-02'],expected)


def test_independent_scalar_audit_covers_each_stock_formula_and_state_boundaries():
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from verify_factor_candidates_batch1a import scalar_oracle,RTOL,ATOL
    f=bars();f.loc[84:86,'volume']=0;f.loc[92:95,'close']=15.
    f.loc[70,'circulation_a']=np.nan
    production=stock_features(f);oracle=scalar_oracle(f)
    for day in [0,1,16,59,87,94,100,119]:
        for column in production:
            assert np.isclose(production.loc[day,column],oracle(column[4:],day),rtol=RTOL,atol=ATOL,equal_nan=True),(day,column)
