from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import check_factor_candidates_round10 as check
import factor_candidates_round10_support as support
import pandas as pd
import pytest


def lag_fixture():
    days=pd.bdate_range('2024-01-02',periods=8).strftime('%Y-%m-%d').tolist();rows=[];targets=[]
    for number in range(24):
        code=str(600100+number);targets.append(dict(code=code,date=days[0]))
        for i,d in enumerate(days):
            rows.append(dict(date=d,code=code,market='sse',is_st=float(1<=i<=6),special_type='Normal',prev_close=10.,limit_up=10.5,limit_down=9.5,
                **{support.BOARD:'主板',support.LIMIT:'10%' if i>=6 else '5%'}))
    return pd.DataFrame(rows),days,targets


def test_beginning_and_withdrawal_lag_must_both_be_exactly_one_day():
    f,days,targets=lag_fixture();a=check.lag_check(f,days,targets)
    assert a['status']=='one_day_lag_verified' and a['reverse_next_zero']==24 and len(a['forward'])==144
    f.loc[f.code.eq('600100')&f.date.eq(days[1]),'is_st']=0.
    assert check.lag_check(f,days,targets)['status']=='to_check'
    f,days,targets=lag_fixture();f.loc[f.code.eq('600100')&f.date.eq(days[-1]),'is_st']=1.
    a=check.lag_check(f,days,targets)
    assert a['status']=='to_check' and a['reverse_other']>0


def test_busy_account_stops_preflight_before_any_output_or_capacity_access(tmp_path,monkeypatch):
    monkeypatch.setattr(support,'identity',lambda revision:None)
    monkeypatch.setattr(support,'scopes',lambda:[dict(unit='guard-peer.scope',cpu=16.)])
    target=tmp_path/'not-started'
    with pytest.raises(ValueError,match='CPU admission'):support.preflight(target,'a'*40,1)
    assert not target.exists()
