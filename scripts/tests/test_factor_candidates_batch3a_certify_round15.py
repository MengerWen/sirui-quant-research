import numpy as np
import pandas as pd
import pytest

import certify_factor_candidates_batch3a_round15 as certify


def test_gate_compatibility_accepts_only_the_recorded_verifier_change():
    old={'verifier_sha256':'old','kernel':'fixed','source':{'clock':'fixed'}}
    new={**old,'verifier_sha256':'new'}
    certify.compatible_science(old,new,'old')
    with pytest.raises(ValueError,match='生产公式'):
        certify.compatible_science(old,{**new,'kernel':'changed'},'old')
    with pytest.raises(ValueError,match='复算器身份'):
        certify.compatible_science(old,new,'unmatched')


def audit_frame():
    days=pd.bdate_range('2024-06-01',periods=21).strftime('%Y-%m-%d').tolist()
    x=51.12449951379647
    frames=[]
    for code,level,current in [('000001',x,x),('000002',1.,2.),('000003',1.,.5)]:
        frames.append(pd.DataFrame({'date':days,'code':code,'spread':[level]*20+[current],
            'spread_threshold':level,'is_suspended':False,'upper_touch':0.,'upper_unlocked':1.,
            'lower_touch':0.,'lower_unlocked':1.}))
    return pd.concat(frames,ignore_index=True),days


def test_boundary_audit_explains_the_aggregate_by_exact_ties():
    frame,days=audit_frame()
    proof=certify.audit_quantile(frame,days,{'date':days[-1],'expected':2/3,'actual':1/3})
    assert proof['verified'] and proof['eligible_observed']==3
    assert len(proof['changes'])==1 and proof['changes'][0]['code']=='000001'
    assert proof['changes'][0]['exact_tie']


def test_boundary_audit_rejects_an_unexplained_production_threshold():
    frame,days=audit_frame()
    frame.loc[frame.code.eq('000001'),'spread_threshold']+=1
    with pytest.raises(ValueError,match='不能由'):
        certify.audit_quantile(frame,days,{'date':days[-1],'expected':2/3,'actual':1/3})


def test_published_parity_preserves_valid_signed_zero_bits(monkeypatch):
    record={'variant_id':'VAR-X-001-01','scope':'market','shared_market_column':'market_x'}
    manifest={'records':[record],'files':[{'path':'/result/market-2024.parquet','sha256':'a'}]}
    actual=pd.DataFrame({'date':['2024-01-02'],'market_x':[-0.]})
    expected=pd.DataFrame({'date':['2024-01-02'],'VAR-X-001-01':[0.]})
    monkeypatch.setattr(certify.run.base,'read_checked',lambda r:actual)
    monkeypatch.setattr(certify.run.batch2,'native_readback',lambda *a:None)
    with pytest.raises(ValueError,match='有效浮点位'):
        certify.published_exact(manifest,pd.DataFrame(),expected,pd.DataFrame())
