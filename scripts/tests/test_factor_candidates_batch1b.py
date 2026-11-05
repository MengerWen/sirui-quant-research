from pathlib import Path
import sys
import statistics

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import factor_candidates_batch1b as m


def stock(n=80):
    days=pd.bdate_range('2024-01-02',periods=n).strftime('%Y-%m-%d').tolist()
    f=pd.DataFrame(dict(date=days,code='000001',pool=True,is_suspended=False,
                        **{name:np.arange(n)/100 if i%2==0 else np.zeros(n)
                           for i,name in enumerate(m.FACTORS)}))
    return f,days


def test_crossday_five_day_mean_uses_only_prior_dates_and_frozen_warmup():
    f,days=stock();r=m.stock_history(f,days)
    mean=m.vid('EXEC-CROSSDAY-001',1);z=m.vid('EXEC-CROSSDAY-001',5)
    assert r.loc[:4,mean].isna().all()
    assert r.loc[5,mean]==pytest.approx(statistics.mean([0.,.01,.02,.03,.04]))
    assert r.loc[:44,z].isna().all() and np.isfinite(r.loc[45,z])
    changed=f.copy();changed.loc[changed.index>=31,list(m.FACTORS)]=.99
    r2=m.stock_history(changed,days)
    pd.testing.assert_series_equal(r.loc[30,[mean,z]],r2.loc[30,[mean,z]])


def test_missing_suspension_and_zero_interrupt_direction_run():
    f,days=stock(12)
    f[m.FACTORS[0]]=.1
    f.loc[5,'is_suspended']=True
    f.loc[8,m.FACTORS[0]]=0.
    result=m.stock_history(f,days);name=m.vid('EXEC-CROSSDAY-001',2)
    assert result.loc[5,name]==5
    assert pd.isna(result.loc[6,name])
    assert result.loc[7,name]==1
    assert result.loc[9,name]==0
    assert result.loc[10,name]==1


def test_withdrawal_history_counts_valid_observations_and_linear_quantiles():
    f,days=stock(35)
    f.loc[range(0,20,2),list(m.FACTORS[2:4])]=np.nan
    r=m.stock_history(f,days)
    assert r.loc[:19,'withdrawal_exceeds'].isna().all()
    assert r.loc[20,'withdrawal_exceeds']==1.
    f2,days2=stock(60);f2[list(m.FACTORS[2:4])]=.2
    r2=m.stock_history(f2,days2)
    assert r2.withdrawal_z.isna().all()


def test_market_zeros_remain_in_breadth_and_concentration_denominators():
    f=pd.DataFrame(dict(date=['2024-01-02']*3,current54=[.2,-.1,0.],current133=[.6,.2,-.2],
                        withdrawal_exceeds=[1.,0.,np.nan],withdrawal_z=[1.,-1.,np.nan]))
    r=m.market_day(f)
    assert r[m.vid('CROWD-COMMONFLOW-001',3)]==0.
    assert r[m.vid('CROWD-SYNC-001',2)]==pytest.approx(3*(.2**2+.1**2)/.3**2)
    assert r[m.vid('CROWD-WITHDRAWAL-001',1)]==.5
    f.current54=0.
    assert pd.isna(m.market_day(f)[m.vid('CROWD-SYNC-001',2)])


def test_industry_mean_excludes_self_and_requires_five_peers_and_outside():
    f=pd.DataFrame(dict(date=['2024-01-02']*12,code=[str(x) for x in range(12)],
                        industry=['A']*6+['B']*6,current54=np.arange(1,13)/100))
    result=m.industry_main(f)
    assert result.iloc[0]==pytest.approx(statistics.mean([.02,.03,.04,.05,.06])-statistics.mean([.07,.08,.09,.10,.11,.12]))
    f.loc[0,'current54']=np.nan
    assert m.industry_main(f).iloc[0]==pytest.approx(result.iloc[0])
    f.loc[1,'current54']=np.nan
    assert pd.isna(m.industry_main(f).iloc[0])


def test_crossday_industry_uses_an_available_peer_without_new_coverage_gate():
    name=m.vid('EXEC-CROSSDAY-001',1)
    f=pd.DataFrame(dict(date=['2024-01-02']*3,industry=['A','A','B'],**{name:[.2,.5,.9]}))
    result=m.crossday_industry(f)
    assert result.iloc[0]==pytest.approx(-.3)
    assert result.iloc[1]==pytest.approx(.3)
    assert pd.isna(result.iloc[2])


def test_supplement_replaces_only_the_confirmed_definition_and_keeps_seven_templates():
    import hashlib
    import yaml
    repo=Path(__file__).resolve().parents[2]
    raw=(repo/'PLAN/factor_preregister_candidates_batch1_v1.yaml').read_bytes().replace(b'\r\n',b'\n')
    base=yaml.safe_load(raw)
    supplement=yaml.safe_load((repo/'PLAN/factor_preregister_candidates_batch1b_round18_v1.yaml').read_text(encoding='utf-8'))
    assert supplement['replaces_registry_sha256']==hashlib.sha256(raw).hexdigest()
    assert supplement['replaces_registry']=='PLAN/factor_preregister_candidates_batch1_v1.yaml'
    assert len(supplement['records'])==1
    actual=supplement['records'][0];original=next(r for r in base['records'] if r['variant_id']==actual['variant_id'])
    assert {k:v for k,v in actual.items() if k!='definition'}=={k:v for k,v in original.items() if k!='definition'}
    suffix='行业相对值减去当时已公开且生效的行业内、剔除本股后的同口径中位数。'
    assert sum(suffix in r['definition'] for r in base['records'])==8
    assert suffix not in actual['definition'] and '（第 18 轮，用户 2026-11-05 确认）' in actual['definition']
    assert original['definition'].endswith(suffix)
