import importlib.util
import json
from pathlib import Path
import numpy as np
import pandas as pd
import pytest


def module():
    path=Path(__file__).resolve().parents[3]/'scripts/sse_original_v2_evidence.py'
    spec=importlib.util.spec_from_file_location('order_only_evidence',path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m


def fixture():
    m=module();f=pd.DataFrame(dict(market=['XSHG']*2,version=[m.VERSION]*2,seed=[m.SEED]*2,
        model_parameter_sha256=['model']*2,rule_text_sha256=['rules']*2,fitting_dates=['2024-01-02']*2,
        types=[1,3],proof_price=[205,-1],proof_type=['L',''],proof_qty=[300,-1],
        executed=[100,100],residual_qty=[200,0],hidden_remainder_probability=[0,np.nan],
        limit_lower=[205,200],limit_upper=[205,210],limit_point_conditional_L=[205,203],quantity_point=[300,-1],
        quantity_lower_by_type=[[300,-1,-1,-1,-1,-1,-1],[100,100,-1,-1,-1,-1,-1]],
        quantity_upper_by_type=[[300,-1,-1,-1,-1,-1,-1],[100,1000,-1,-1,-1,-1,-1]],
        limit_estimate_unavailable=[False,False],quantity_estimate_unavailable=[False,True],
        sample_limit_conditional_L=[[205]*20,[203]*20],sample_quantity=[[300]*20,[-1]*20],
        sample_type_feasible=[[1]*20,[3]*20],sample_hidden_remainder=[[0]*20,[-1]*20]))
    identity=dict(market='XSHG',model_parameter_sha256='model',rules={'official_sse_text_sha256':'rules'},fitting_dates=['2024-01-02'])
    return m,f,identity


def test_contract_rejects_changed_proofs_outside_bounds_and_unknown_endpoint_draws():
    m,f,i=fixture();assert m.validate_contract_frame(f,i)==dict(rows=2,limit_unknown=0,quantity_unknown=1)
    for column,value in [('sample_limit_conditional_L',[206]*20),('sample_quantity',[299]*20),('sample_type_feasible',[2]*20)]:
        g=f.copy();g.at[0,column]=value
        with pytest.raises(ValueError):m.validate_contract_frame(g,i)
    g=f.copy();g.at[1,'sample_quantity']=[100]*20
    with pytest.raises(ValueError,match='unknown quantity'):m.validate_contract_frame(g,i)
    g=f.copy();g.at[1,'sample_limit_conditional_L']=[211]*20
    with pytest.raises(ValueError,match='outside feasible interval'):m.validate_contract_frame(g,i)
    g=f.copy();g.at[0,'hidden_remainder_probability']=.1
    with pytest.raises(ValueError,match='proved quantity contradicts'):m.validate_contract_frame(g,i)
    g=f.copy();g.at[0,'sample_hidden_remainder']=[1]*20
    with pytest.raises(ValueError,match='proved hidden remainder'):m.validate_contract_frame(g,i)


def test_histogram_quantiles_use_order_counts_and_preserve_signed_and_absolute_errors():
    m=module();h={'-10':1,'0':98,'5':1}
    assert m.histogram_quantiles(h)['0']==-10
    assert m.histogram_quantiles(h)['0.99']==0
    assert m.histogram_quantiles(h,True)['1']==10
    assert m.compact_metrics({'orders':100,'tick_error_histogram':h})['orders']==100


def test_resource_receipts_only_bind_completed_guard_manifests(tmp_path):
    m=module()
    for name,exit_code in [('finished',0),('running',None)]:
        target=tmp_path/(name+'.json');target.write_text(json.dumps({'exit_code':exit_code,'scope_unit':name}))
        (tmp_path/(name+'-guard.pointer')).write_text(str(target))
    receipts=m.guard_receipts(tmp_path)
    assert len(receipts)==1 and receipts[0]['scope_unit']=='finished'
    assert receipts[0]['sha256']==m.sha(tmp_path/'finished.json')


def test_zero_fill_truth_requires_same_security_no_trade_and_immediate_full_cancel():
    m=module();order=pd.DataFrame(dict(code=['000001','000002','300001'],channel_no=[1]*3,order_id=[1]*3,
        qty=[100]*3,data_time=['2024-01-02 09:30:10']*3))
    cancel=order.assign(seq=[2,4,6])
    r=m.zero_market_strata(order,{('000002',1,1)},cancel,{'000001':8,'300001':20})
    assert r['verified_zero_market']==2
    assert {s['stratum']['board'] for s in r['strata'] if set(s['stratum'])=={'board'}}=={'main','chinext'}
    cancel.loc[2,'qty']=99
    r=m.zero_market_strata(order,{('000002',1,1)},cancel,{})
    assert r['verified_zero_market']==1 and r['no_trade_without_immediate_full_cancel']==1
    assert m.zero_market_strata(order.iloc[:0],set(),cancel,{})['verified_zero_market']==0


def test_zero_trade_own_best_is_counted_without_claiming_disappearance():
    m=module();order=pd.DataFrame(dict(code=['000001','000002','300001'],channel_no=[1]*3,order_id=[1]*3,
        qty=[100]*3,data_time=['2024-01-02 09:30:10']*3,ord_type=[b'M',b'U',b'U']))
    cancel=order.assign(seq=[2,4,6]);cancel.loc[1,'data_time']='2024-01-02 09:31:10'
    r=m.zero_market_strata(order,set(),cancel,{})
    assert r['verified_zero_market']==2
    assert r['verified_zero_market_by_vendor_type']=={'M':1,'U':1}
    assert r['zero_trade_observation_window']['orders']==3
    assert r['zero_trade_observation_window']['by_vendor_type']=={'U':2,'M':1}
    assert r['no_trade_without_immediate_full_cancel']==1
    assert len([s for s in r['zero_trade_observation_window']['strata'] if set(s['stratum'])=={'vendor_type'}])==2


def test_zero_trade_window_uses_ashare_membership_of_a_reused_superset():
    m=module();order=pd.DataFrame(dict(code=['000001','200521'],channel_no=[1,1],order_id=[1,1],
        qty=[100,100],data_time=['2026-06-30 09:30:10']*2,ord_type=['M','M']))
    r=m.zero_market_strata(order,set(),order.assign(seq=[2,4]),{})
    assert r['source_out_of_scope_window_orders']==1
    assert r['verified_zero_market']==r['zero_trade_observation_window']['orders']==1
