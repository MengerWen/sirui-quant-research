import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import diagnose_factor_candidates_batch3b_pressure03 as diagnostic


def test_formal_pool_identity_is_checked_against_the_same_calendar_subset():
    metadata=dict(days=['2023-12-29','2024-01-02'],
                  pool_keys_sha256={'2023-12-29':'warmup','2024-01-02':'formal'})
    source=dict(days=1,calendar=['2024-01-02'],pool_keys_sha256={'2024-01-02':'formal'})
    diagnostic.check_pool_identity(source,metadata)
    with pytest.raises(ValueError,match='PIT identity'):
        diagnostic.check_pool_identity(dict(source,pool_keys_sha256={'2024-01-02':'wrong'}),metadata)


def weights(day='2023-06-30'):
    return pd.DataFrame([dict(etf=e,date=day,code=('300001' if e=='159915' else '600001'),weight=1.)
                         for e in diagnostic.ETF_CODES])


def test_structural_membership_keeps_the_nine_and_ten_etf_universes_separate():
    codes=['600001','300001','600002']
    assert diagnostic.membership(weights(),'2024-01-02',codes,diagnostic.ETFS).tolist()==[True,False,False]
    assert diagnostic.membership(weights(),'2024-01-02',codes,diagnostic.ETF_CODES).tolist()==[True,True,False]
    with pytest.raises(ValueError,match='unknown index coverage'):
        diagnostic.membership(weights('2024-01-01'),'2024-01-02',codes,diagnostic.ETFS)


def test_warmup_validity_preserves_nonmember_zeros_and_fifteen_day_adv_boundary():
    days=pd.bdate_range('2023-09-01',periods=22).strftime('%Y-%m-%d').tolist()
    raw=pd.DataFrame([dict(date=d,code=c,total_turnover=10.,volume=1.,
                          listed_date=days[0],de_listed_date='') for d in days for c in ['600001','600002']])
    quality={d:dict(empty_etfs=[],direction_below_95_etfs=[]) for d in days}
    quality[days[20]]['direction_below_95_etfs']=['510050']
    valid=diagnostic.warmup_validity(raw,days,['600001','600002'],weights(),quality)
    assert not valid['600001'].iloc[:15].any()
    assert valid.loc[days[15],'600001']
    assert not valid.loc[days[20],'600001']
    assert valid['600002'].all()
    raw.loc[raw.code.eq('600002'),['total_turnover','volume']]=np.nan
    assert diagnostic.warmup_validity(raw,days,['600001','600002'],weights(),quality)['600002'].all()


def test_missing_attribution_is_disjoint_and_does_not_count_current_day_in_history():
    current=pd.Series([np.nan,0.,0.,2.])
    signed=pd.Series([np.nan,np.nan,np.nan,1.])
    prior=pd.Series([0,39,40,40])
    reasons=diagnostic.classify(current,signed,prior)
    assert reasons.to_numpy().tolist()==[[True,False,False,False],[False,True,False,False],
                                        [False,False,True,False],[False,False,False,True]]
    with pytest.raises(ValueError,match='availability'):
        diagnostic.classify(current,pd.Series([np.nan,0.,np.nan,1.]),prior)


def test_retained_variable_history_cannot_be_attributed_to_zero_variance():
    with pytest.raises(ValueError,match='retained main history'):
        diagnostic.classify(pd.Series([0.]),pd.Series([np.nan]),pd.Series([40]),pd.Series([False]))
    diagnostic.classify(pd.Series([0.]),pd.Series([np.nan]),pd.Series([40]),pd.Series([np.nan]))


def test_overlap_ratios_use_zero_variance_stock_days_as_the_requested_denominator():
    f=pd.DataFrame(dict(date=['2024-01-02']*4,market=['sse']*4,
        main_missing=[True,False,False,False],insufficient_history=[False]*4,
        zero_standard_deviation=[False,True,True,False],valid=[False,False,False,True],
        outside_pressure=[False,True,True,False],lead_structural=[False,True,False,False],
        lead_missing=[True,True,True,False],uses_warmup=[True]*4))
    g=diagnostic.count_groups(f)[0]
    assert g['outside_pressure_given_zero']['ratio']==1.
    assert g['lead_structural_given_zero']==dict(numerator=1,denominator=2,ratio=.5)
    assert g['zero_given_lead_structural']['ratio']==1.
    assert g['missing']==3
