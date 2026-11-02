from pathlib import Path
import sys
sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'因子/algobench/src')]
import pandas as pd
import pytest
from algobench.factor_candidates_round8 import corrected_limit_band
from algobench.anchors.l1_io import sql_l1_day_page

def test_listing_exception_preserves_every_other_value_and_native_categories():
    old=pd.Series(pd.Categorical(['未知','10%','缺失','5%','未知',None],categories=['未知','10%','缺失','5%','无涨跌幅限制']))
    age=pd.Series([1.,5.,6.,100.,float('nan'),4.]);result=corrected_limit_band(old,age)
    assert result.iloc[[0,1,5]].tolist()==['无涨跌幅限制']*3
    pd.testing.assert_series_equal(result.iloc[[2,3,4]],old.iloc[[2,3,4]])
    assert result.cat.categories.equals(old.cat.categories) and pd.isna(old.iloc[5])
    with pytest.raises(ValueError):corrected_limit_band(old,age.set_axis(range(6,12)))

def test_field_inspection_is_single_security_and_single_day():
    sql=sql_l1_day_page('instrument_daily',day='2025-09-05',lower='000711',upper='000711',exchange='XSHE',inspect_all=True)
    assert sql.startswith('SELECT * ') and "\x60date\x60 = '2025-09-05'" in sql
    for kwargs in [dict(lower='000710',upper='000711'),dict(lower='000711',upper='000711',columns=('order_book_id','date'))]:
        with pytest.raises(ValueError):sql_l1_day_page('instrument_daily',day='2025-09-05',inspect_all=True,**kwargs)


from algobench.factor_candidates_round8 import reopen_features,REOPEN
import numpy as np

def test_reopen_episodes_and_today_mask_keep_unknown_origin_separate():
    f=pd.DataFrame({'is_suspended':[False,True,True,False,False,False,False,False,True,False]})
    a=reopen_features(f,origin_complete=False)
    assert a.iloc[0].tolist()[2:]==['未知','未知']
    assert a.iloc[3].tolist()==[2.,1.,'有历史停牌','首个复牌交易日']
    assert a.iloc[7].tolist()==[2.,5.,'有历史停牌','复牌第2–5个交易日']
    assert a.iloc[9].tolist()==[1.,1.,'有历史停牌','首个复牌交易日']
    assert a.iloc[8,:2].isna().all() and a.iloc[8,2:].tolist()==['缺失','缺失']
    changed=f.copy();changed.loc[4:,'is_suspended']=True;changed['volume']=1e12
    pd.testing.assert_frame_equal(a.iloc[:4],reopen_features(changed,origin_complete=False).iloc[:4])

def test_left_censored_stop_has_known_resume_age_and_unknown_duration():
    f=pd.DataFrame({'is_suspended':[True,True,False]})
    incomplete=reopen_features(f,origin_complete=False).iloc[-1]
    assert np.isnan(incomplete.iloc[0]) and incomplete.iloc[1]==1
    assert reopen_features(f,origin_complete=True).iloc[-1,0]==2
    no_stop=reopen_features(pd.DataFrame({'is_suspended':[False]*4}),origin_complete=True)
    assert no_stop[REOPEN[:2]].isna().all().all()
    assert no_stop[REOPEN[2]].eq('无历史停牌').all() and no_stop[REOPEN[3]].eq('无复牌事件').all()
    with pytest.raises(ValueError):reopen_features(pd.DataFrame({'is_suspended':[False,None]}),origin_complete=False)

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from fetch_factor_candidates_round8_suspensions import validate_states

def test_state_signoff_requires_every_active_cell_without_inventing_false():
    scope=dict(calendar=['2024-01-02','2024-01-03','2024-01-04'],instruments={'000001':dict(listed_date='2024-01-03',de_listed_date='2024-01-04')})
    frame=pd.DataFrame(dict(code=['000001']*3,date=scope['calendar'],is_suspended=[None,True,False]))
    assert validate_states(frame,scope,['000001']).is_suspended.tolist()==[True,False]
    with pytest.raises(ValueError):validate_states(frame.iloc[:2],scope,['000001'])
    with pytest.raises(ValueError):validate_states(pd.concat([frame,frame.iloc[[1]]]),scope,['000001'])


from run_factor_candidates_round8_reopen import scalar_prefix
@pytest.mark.parametrize('complete',[False,True])
def test_vectorized_reopen_matches_literal_prefixes_for_multiple_episodes(complete):
    rng=np.random.default_rng(81102)
    for flags in [rng.random(35)<.3,np.r_[np.ones(8,dtype=bool),np.zeros(27,dtype=bool)]]:
        f=pd.DataFrame({'is_suspended':flags});actual=reopen_features(f,origin_complete=complete)
        for i in range(len(f)):
            expected=scalar_prefix(f,i,complete)
            for a,b in zip(actual.iloc[i],expected):
                assert a==b or pd.isna(a) and pd.isna(b)


from fetch_factor_candidates_round8_suspensions import minute_stock_code
@pytest.mark.parametrize('code,expected',[('000711','000711.XSHE'),('300059','300059.XSHE'),('600000','600000.XSHG'),('688041','688041.XSHG')])
def test_suspension_batches_use_shared_a_share_identities(code,expected):
    assert minute_stock_code(code)==expected
