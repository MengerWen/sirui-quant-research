from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import check_factor_candidates_round10 as check
import factor_candidates_round10_support as support
import pandas as pd
import pytest
import numpy as np
from algobench.factor_candidates_round8 import reopen_features,REOPEN
from run_factor_candidates_round8_reopen import scalar_prefix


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


@pytest.mark.parametrize('complete',[False,True])
def test_window_prefixes_match_scalar_at_resumption_and_full_history_boundary(complete):
    rng=np.random.default_rng(103)
    for flags in [rng.random(35)<.2,np.r_[np.ones(10,dtype=bool),np.zeros(25,dtype=bool)]]:
        f=pd.DataFrame({'is_suspended':flags});a=reopen_features(f,origin_complete=complete,lookback=7)
        for i in range(len(f)):
            expected=scalar_prefix(f,i,complete,7)
            assert all(x==y or pd.isna(x) and pd.isna(y) for x,y in zip(a.iloc[i],expected))


def test_120_day_left_boundary_keeps_age_121_and_t_resumption():
    flags=np.zeros(145,dtype=bool);flags[4]=True
    f=pd.DataFrame({'is_suspended':flags});a=reopen_features(f,origin_complete=False,lookback=120)
    assert a.loc[119,REOPEN[2:]].tolist()==['未知','未知']
    assert a.loc[125,REOPEN[0:2]].tolist()==[1.,121.]
    assert a.loc[125,REOPEN[2]]=='无'
    assert a.loc[126,REOPEN[:2]].isna().all() and a.loc[126,REOPEN[3]]=='窗口内无复牌'
    flags=np.r_[np.ones(130,dtype=bool),np.zeros(5,dtype=bool)]
    a=reopen_features(pd.DataFrame({'is_suspended':flags}),origin_complete=False,lookback=120)
    assert pd.isna(a.loc[130,REOPEN[0]]) and a.loc[130,REOPEN[1]]==1 and a.loc[130,REOPEN[3]]=='首个复牌交易日'
    b=reopen_features(pd.DataFrame({'is_suspended':flags}),origin_complete=True,lookback=120)
    assert b.loc[130,REOPEN[0]]==130


def test_window_uses_full_listing_prefix_for_young_stock_and_ignores_future():
    f=pd.DataFrame({'is_suspended':[False,True,False,False,False,False]})
    a=reopen_features(f,origin_complete=True,lookback=120)
    assert a.loc[0,REOPEN[2:]].tolist()==['无','窗口内无复牌']
    assert a.loc[2,REOPEN].tolist()==[1.,1.,'有','首个复牌交易日']
    changed=f.copy();changed.loc[3:,'is_suspended']=True;changed['close']=1e9
    pd.testing.assert_frame_equal(a.iloc[:3],reopen_features(changed,origin_complete=True,lookback=120).iloc[:3])


def test_revision_replaces_only_four_reopen_definitions_with_native_categories():
    import yaml,hashlib
    from algobench.formal.preregister import load_preregister_document
    root=Path(__file__).resolve().parents[2]
    document=load_preregister_document(root/'PLAN/factor_preregister_candidates_batch1c_round10_v1.yaml')
    family=yaml.safe_load((root/'research/factor-candidates/families/FAM-REGIME-REOPEN-001.yaml').read_text(encoding='utf-8'))
    assert {r['variant_id'] for r in document['records']}==set(REOPEN)
    assert document['replaces_registry_sha256']==hashlib.sha256((root/document['replaces_registry']).read_bytes()).hexdigest()
    definitions={v['variant_id']:v['definition'] for v in family['variants']}
    assert all(r['definition']==definitions[r['variant_id']] for r in document['records'])
    assert next(r for r in document['records'] if r['variant_id']==REOPEN[2])['categorical']['values']==['无','有','未知','缺失']
