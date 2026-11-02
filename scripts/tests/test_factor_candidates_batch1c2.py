from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_factor_candidates_batch1c2 as runner
from algobench.factor_candidates_batch1c2 import features,COLUMNS,EXPIRY,OI,CURVE
import pandas as pd
import numpy as np
import pytest


def fixture():
    full=pd.bdate_range('2024-01-02',periods=110).strftime('%Y-%m-%d').tolist();days=full[:85]
    info={};rows=[]
    for s in ('IC','IM'):
        for j,end in enumerate((40,70,100,109)):
            code=s+str(j);info[code]=dict(listed_date=days[0],last_trading_date=full[end])
            for i,d in enumerate(days):
                close=100.+2*j+i*(.2+.03*j)+i*i*.0001*(j+1)
                rows.append(dict(rq_code=code,date=d,close=close,volume=100.,open_interest=1000.+(-1)**j*i*(j+2)))
    return pd.DataFrame(rows),info,days,full


def test_rolls_use_same_pair_for_all_lags_and_each_historical_days_own_curve():
    daily,info,days,full=fixture();actual,selection=features(daily,info,days,full)
    assert actual.loc[40,EXPIRY]==0 and actual.loc[41,EXPIRY]==29
    assert selection.loc[(selection.date==days[41])&(selection.symbol=='IC'),'near'].item()=='IC1'
    for i in (0,1,2,3,39,40,41,70,71,84):
        expected=runner.oracle(days[i],daily,info,days,full)
        for c in COLUMNS:
            a,b=actual.loc[i,c],expected[c]
            assert pd.isna(a) and pd.isna(b) or a==pytest.approx(b,rel=1e-8,abs=1e-8),(i,c,a,b)
    assert actual.loc[:40,CURVE['IC'][2]].isna().all()
    assert np.isfinite(actual.loc[41,CURVE['IC'][2]])


def test_no_trade_and_zero_oi_propagate_missing_without_using_today():
    daily,info,days,full=fixture();original,_=features(daily,info,days,full)
    current=daily.copy();current.loc[current.date.ge(days[25]),['close','volume','open_interest']]=1e7
    altered,_=features(current,info,days,full)
    pd.testing.assert_frame_equal(original.iloc[:26],altered.iloc[:26])
    bad=daily.copy();bad.loc[bad.date.eq(days[24]),'volume']=0
    empty,_=features(bad,info,days,full)
    assert pd.isna(empty.loc[25,CURVE['IC'][0]])
    bad=daily.copy();bad.loc[bad.date.eq(days[23]),'open_interest']=0
    empty,_=features(bad,info,days,full)
    assert pd.isna(empty.loc[25,OI['IC'][0]])
    with pytest.raises(ValueError,match='duplicate'):features(pd.concat([daily,daily.iloc[:1]]),info,days,full)


def test_newly_listed_next_expiry_has_no_history_before_listing():
    daily,info,days,full=fixture()
    for s in ('IC','IM'):
        info[s+'2']['listed_date']=days[41]
        daily=daily.loc[~(daily.rq_code.eq(s+'2')&daily.date.lt(days[41]))]
    actual,selection=features(daily,info,days,full)
    assert actual.loc[41,OI['IC']+CURVE['IC'][:2]].isna().all()
    assert np.isfinite(actual.loc[42,CURVE['IC'][0]])
    assert np.isfinite(actual.loc[44,OI['IC'][2]])
    gaps=runner.check_lag_coverage(selection,daily,info,days)
    assert any(r['date']==days[41] and r['contract']=='IC2' and r['reason']=='该实际合约尚未挂牌' for r in gaps)
    with pytest.raises(ValueError,match='lag row missing'):
        runner.check_lag_coverage(selection,daily.loc[~(daily.rq_code.eq('IC1')&daily.date.eq(days[50]))],info,days)
