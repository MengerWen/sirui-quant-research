from pathlib import Path
import sys
import pandas as pd
import pytest
sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'因子/algobench/src'),str(Path(__file__).resolve().parents[2]/'lv2_snapshot_workspace/src')]
from algobench.anchors import l1_io


def test_projection_keeps_default_queries_and_requires_raw_keys():
    base=l1_io.sql_l1_day_page('share_structure',day='2024-01-02',lower='000001',upper='000001',exchange='XSHE')
    assert 'total_a' not in base
    projected=l1_io.sql_l1_day_page('share_structure',day='2024-01-02',lower='000001',upper='000001',exchange='XSHE',columns=['order_book_id','date','circulation_a','total_a'])
    assert 'total_a' in projected and "= '2024-01-02'" in projected
    assert not any(x in projected.upper() for x in [' JOIN ',' BETWEEN ',' GROUP BY','OFFSET'])
    for columns in [('order_book_id','total_a'),('order_book_id','date','total_a;DROP'),('order_book_id','date','date')]:
        with pytest.raises(ValueError):l1_io.sql_l1_day_page('share_structure',day='2024-01-02',lower='000001',upper='000001',columns=columns)


def test_projection_survives_bisection_and_default_reader_signature():
    from snapshot.bounded_page_io import PageBudgetExceeded
    calls=[]
    def reader(table,**kw):
        calls.append(kw)
        if kw['lower']!=kw['upper']:raise PageBudgetExceeded('split')
        return pd.DataFrame([dict(order_book_id=kw['lower']+'.XSHE',date=kw['day'],total_a=10)])
    cols=('order_book_id','date','total_a')
    f=l1_io.fetch_l1_day('share_structure',day='2024-01-02',exchange='XSHE',ranges=(('000001','000002'),),reader=reader,columns=cols)
    assert len(f)==2 and all(x['columns']==cols for x in calls)
    def legacy(table,*,day,lower,upper,exchange,telemetry):
        return pd.DataFrame([dict(order_book_id=lower+'.XSHE',date=day)])
    assert len(l1_io.fetch_l1_day('share_structure',day='2024-01-02',exchange='XSHE',ranges=(('000001','000001'),),reader=legacy))==1


from algobench.factor_candidates_batch1c import stock_features,listing_age,limit_category,cross_features,vid
import numpy as np


def control_bars():
    days=pd.bdate_range('2024-01-02',periods=40).strftime('%Y-%m-%d').tolist()
    return pd.DataFrame(dict(code='000001',listed_date=days[0],close=10.,prev_close=10.,volume=100.,
        limit_up=11.,limit_down=9.,circulation_a=1000.,total_a=2000.,ratio_circulation_a=1000.,
        share_present=True,board_type='MainBoard',is_st=0.,instrument_present=True),index=days),days


def test_listing_age_includes_current_day_and_history_requires_complete_origin():
    f,days=control_bars();out=stock_features(f,days)
    assert out[vid('REGIME-LISTINGAGE','01')].iloc[[0,4,5,19,20]].tolist()==[1,5,6,20,21]
    assert out[vid('REGIME-LISTINGAGE','04')].iloc[[0,4,5,19,20]].tolist()==['第1–5交易日','第1–5交易日','第6–20交易日','第6–20交易日','第21交易日及以后']
    assert out[vid('REGIME-LISTINGAGE','02')].iloc[10]==10
    f.loc[days[2],'volume']=0
    assert stock_features(f,days)[vid('REGIME-LISTINGAGE','02')].iloc[10]==9
    f.loc[days[2],'volume']=np.nan
    assert np.isnan(stock_features(f,days)[vid('REGIME-LISTINGAGE','02')].iloc[10])
    f['listed_date']='2020-01-01'
    assert stock_features(f,days)[vid('REGIME-LISTINGAGE','02')].isna().all()


def test_share_versions_shift_together_and_future_outcomes_do_not_affect_current_day():
    f,days=control_bars();a=stock_features(f,days)
    assert np.isclose(a[vid('FLOAT-SUPPLY','01')].iloc[10],np.log(10000))
    assert a[vid('FLOAT-SUPPLY','04')].iloc[10]==.5
    f.loc[days[10],['close','volume']]=[10000,1e12]
    pd.testing.assert_series_equal(a.iloc[10],stock_features(f,days).iloc[10])
    f.loc[days[8],['total_a','ratio_circulation_a']]=[np.nan,1200.]
    f.loc[days[9],'share_present']=False
    assert np.isnan(stock_features(f,days)[vid('FLOAT-SUPPLY','04')].iloc[10])


def test_limits_use_actual_rounded_prices_and_do_not_infer_no_limit_from_age():
    assert limit_category(10.,11.,9.)=='10%'
    assert limit_category(10.,10.5,9.5)=='5%'
    assert limit_category(10.,12.,8.)=='20%'
    assert limit_category(10.,np.nan,np.nan)=='未知'
    assert limit_category(10.,np.nan,np.nan,no_limit=True)=='无涨跌幅限制'
    assert limit_category(10.,11.,9.,source_present=False)=='缺失'
    assert limit_category(10.,13.,8.)=='其他有限制'


def test_native_categories_keep_missing_separate_and_industry_needs_five_other_members():
    f,days=control_bars();f.loc[days[2],'board_type']='mystery';f.loc[days[3],'board_type']=None
    a=stock_features(f,days)
    assert a[vid('REGIME-RULESET','02')].iloc[2:4].tolist()==['未知','缺失']
    p=pd.DataFrame(dict(date=['2024-01-02']*7,industry=['x']*6+['y']))
    p[vid('FLOAT-SUPPLY','01')]=np.log(np.arange(1,8)*1e5)
    p[vid('TICK-DISCRETENESS','01')]=np.arange(1,8,dtype=float)
    out=cross_features(p)
    for i in range(6):
        expected=p[vid('FLOAT-SUPPLY','01')][i]-np.median(p[vid('FLOAT-SUPPLY','01')].iloc[[j for j in range(6) if j!=i]])
        assert np.isclose(out[vid('FLOAT-SUPPLY','08')][i],expected)
    assert np.isnan(out[vid('FLOAT-SUPPLY','08')][6])
    assert cross_features(p.iloc[:5])[vid('FLOAT-SUPPLY','08')].isna().all()



def test_independent_scalar_oracle_matches_observed_structural_states():
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from verify_factor_candidates_batch1c import scalar_oracle,equal
    f,days=control_bars();f.loc[days[8],'volume']=0
    f.loc[days[12],['prev_close','limit_up','limit_down']]=[10.,10.5,9.5]
    f.loc[days[15],'board_type']='GEM'
    f.loc[days[18],'is_st']=1.
    f.loc[days[20],['total_a','ratio_circulation_a']]=[3000.,1200.]
    out=stock_features(f,days)
    for i in [0,1,9,12,15,18,21,39]:
        expected=scalar_oracle(f,i,days)
        for c in out:assert equal(out[c].iloc[i],expected[c]),(i,c,out[c].iloc[i],expected[c])



def test_future_check_handles_numeric_and_native_categories_and_detects_changes():
    from verify_factor_candidates_batch1c import assert_future_equal
    original=pd.Series({'scale':22.16513854905999,'board':'主板','unknown':np.nan})
    assert_future_equal(original,original.copy())
    changed=original.copy();changed['scale']+=1
    with pytest.raises(AssertionError,match='future information changed'):assert_future_equal(original,changed)
    changed=original.copy();changed['board']='创业板'
    with pytest.raises(AssertionError,match='future information changed'):assert_future_equal(original,changed)
