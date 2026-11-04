from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import factor_candidates_batch3b as math3


def trades(known=95):
    return pd.DataFrame(dict(code=['510300']*3,
        data_time=['2026-07-03 09:34:59','2026-07-03 09:34:59','2026-07-03 09:35:00'],
        price=[1.,1.,100.],qty=[known,100-known,10000],side=['B',None,'S'],channel_no=[1,1,1],seq=[1,2,3]))


def test_classification_95_percent_boundary_and_0935_causality():
    f=trades();result=math3.trade_flows(f,'2026-07-03',['510300'])
    assert result.loc['510300','net_flow']==95
    assert result.loc['510300','total_amount']==100
    f.loc[2,['price','qty','side']]=[.001,1,'B']
    pd.testing.assert_frame_equal(math3.trade_flows(f,'2026-07-03',['510300']),result)
    assert np.isnan(math3.trade_flows(trades(94),'2026-07-03',['510300']).loc['510300','net_flow'])


def test_trade_identity_is_counted_once_and_conflicting_payload_is_rejected():
    f=trades();duplicate=pd.concat([f,f.iloc[[0]]],ignore_index=True)
    assert math3.trade_flows(duplicate,'2026-07-03',['510300']).loc['510300','rows']==2
    duplicate.loc[3,'price']=2
    with pytest.raises(ValueError,match='conflicting'):
        math3.trade_flows(duplicate,'2026-07-03',['510300'])


def test_unknown_flow_affects_only_known_members_and_nonmembers_remain_zero():
    weights=pd.DataFrame(dict(etf=['510050','510300'],code=['600000','600001'],weight=[.2,.3]))
    flow=pd.Series([np.nan,100.],index=['510050','510300'])
    out=math3.mapped_pressure(flow,weights,['600000','600001','600002'],pd.Series([10.,10.,np.nan],index=['600000','600001','600002']))
    assert np.isnan(out['600000']) and out['600001']==3 and out['600002']==0


def test_m_minus_two_weights_ignore_later_snapshots():
    f=pd.DataFrame(dict(date=['2023-11-30','2023-12-29','2024-01-31'],etf=['510300']*3,code=['600000']*3,weight=[.1,.5,.9]))
    out=math3.lagged_weights(f,'2024-01-02',['510300'])
    assert out.weight.tolist()==[.1]
    f.loc[f.date.gt('2023-11-30'),'weight']=99
    pd.testing.assert_frame_equal(math3.lagged_weights(f,'2024-01-02',['510300']),out)


def test_minute_endpoints_require_trade_and_ignore_0936_values():
    f=pd.DataFrame(dict(rq_code=['510300.XSHG']*6,timestamp=pd.date_range('2026-07-03 09:31',periods=6,freq='min'),
        close=[10,11,12,13,14,99],volume=[1,1,1,1,1,9999],total_turnover=[10,11,12,13,14,999999]))
    out=math3.minute_primitives(f,'2026-07-03')
    assert out.loc['510300','ret']==pytest.approx(.4)
    assert out.loc['510300','early_amount']==60
    f.loc[5,['close','volume','total_turnover']]=[1,1,1]
    pd.testing.assert_frame_equal(math3.minute_primitives(f,'2026-07-03'),out)
    f.loc[0,'volume']=0
    assert np.isnan(math3.minute_primitives(f,'2026-07-03').loc['510300','ret'])


def test_component_endpoint_coverage_retains_the_95_percent_threshold():
    weights=pd.DataFrame(dict(etf=['510300']*2,code=['600000','600001'],weight=[.95,.05]))
    returns=pd.Series({'510300':.02,'600000':.01,'600001':np.nan})
    out=math3.etf_lead(returns,weights,['510300'])
    assert out.loc['510300','lead_bp']==pytest.approx(100)
    weights['weight']=[.94,.06]
    assert np.isnan(math3.etf_lead(returns,weights,['510300']).loc['510300','lead_bp'])


def test_unknown_endpoint_volume_is_not_a_traded_endpoint():
    frame=pd.DataFrame(dict(rq_code=['510300.XSHG']*2,timestamp=pd.to_datetime(['2026-07-03 09:31','2026-07-03 09:35']),
        close=pd.Series([1.,2.],dtype='Float64'),volume=pd.Series([pd.NA,100],dtype='Int64'),total_turnover=[1.,2.]))
    assert np.isnan(math3.minute_primitives(frame,'2026-07-03').loc['510300','ret'])


def test_selection_uses_prior_twenty_days_minimum_fifteen_and_code_ties():
    days=pd.bdate_range('2024-01-01',periods=21).strftime('%Y-%m-%d').tolist()
    amount=pd.DataFrame({'510050':[1.]*21,'510300':[1.]*20+[99999.]},index=days)
    turnover=math3.historical_etf_turnover(amount,days)
    assert turnover.iloc[14].isna().all() and turnover.iloc[15].notna().all()
    weights=pd.DataFrame(dict(etf=['510050','510300'],code=['600000']*2,weight=[.1,.2]))
    assert math3.choose_etf(weights,turnover.iloc[-1],['600000']).iloc[0]=='510050'


def test_change_uses_the_current_etf_for_both_dates():
    days=['2024-01-02','2024-01-03']
    history=math3.lead_histories(pd.DataFrame({'510050':[1.,100.],'510300':[10.,12.]},index=days),days)
    selected=pd.Series(['510300'],index=['600000'])
    out=math3.selected_lead_values(selected,history,days[-1])
    assert out.loc['600000','change_vs_prev_day']==2


def test_industry_relative_requires_five_other_valid_members():
    f=pd.DataFrame(dict(date=['2024-01-02']*6,industry=['a']*6))
    values=pd.Series([1.,2.,3.,4.,5.,100.])
    out=math3.pressure_industry(f,values)
    assert out.iloc[-1]==97
    assert math3.pressure_industry(f.iloc[:5],values.iloc[:5]).isna().all()
