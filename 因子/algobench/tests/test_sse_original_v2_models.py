import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pandas as pd
import numpy as np


def module():
    path=Path(__file__).resolve().parents[3]/'scripts/sse_original_v2_models.py'
    spec=importlib.util.spec_from_file_location('order_only_models',path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m


def test_fitting_view_excludes_native_truth_labels():
    m=module()
    assert not any(c.startswith('true_') for c in m.FIT_COLUMNS)
    assert 'previous_activity_missing' in m.FIT_COLUMNS and 'lower_k' in m.FIT_COLUMNS


def test_fitted_rule_reuse_requires_the_verified_pair_and_same_rule_contract():
    import json
    m=module();path=m.REPOSITORY/'docs/sse-original-order-v2/rule-implementation-compatibility.json'
    entry=json.loads(path.read_text(encoding='utf-8'))['equivalences'][0]
    previous=dict(entry['rule_contract'],implementation_sha256=entry['from_sha256'])
    current=dict(entry['rule_contract'],implementation_sha256=entry['to_sha256'])
    assert m.compatible_fitted_rules(previous,current)
    assert not m.compatible_fitted_rules(previous,dict(current,implementation_sha256='unverified'))
    assert not m.compatible_fitted_rules(previous,dict(current,catalog_sha256='different rules'))


def test_estimate_checkpoint_preserves_source_keys_model_and_input_hash(tmp_path):
    import json
    import pytest
    m=module();source=pd.DataFrame(dict(market=['XSHG'],date=['2024-01-02'],code=['600000'],channel_no=[1],order_id=[7]))
    identity=dict(version='v2',model_parameter_sha256='model',seed=20261013,rules={'official_sse_text_sha256':'rules'})
    saved=source.assign(version='v2',model_parameter_sha256='model',seed=20261013,rule_text_sha256='rules',quantity_point=200)
    path=tmp_path/'orders.parquet';saved.to_parquet(path,index=False);registered=dict(sha256=m.sha(path))
    m.write(path.with_suffix('.receipt.json'),dict(input_sha256='input',identity=identity,payload_sha256=registered['sha256']))
    restored=m.verify_estimate_page(path,source,identity,registered,input_sha256='input')
    assert restored.quantity_point.tolist()==[200]
    recovered=m.verify_estimate_page(path,source,identity,None,input_sha256='input')
    pd.testing.assert_frame_equal(restored,recovered,check_exact=True)
    with pytest.raises(ValueError,match='source receipt differs'):
        m.verify_estimate_page(path,source,identity,registered,input_sha256='other')
    with pytest.raises(AssertionError):
        m.verify_estimate_page(path,source.assign(order_id=8),identity,registered,input_sha256='input')
    path.write_bytes(b'changed')
    with pytest.raises(ValueError,match='registered checksum'):
        m.verify_estimate_page(path,source,identity,registered,input_sha256='input')


def test_complete_day_reuse_checks_input_recipe_and_saved_bytes(tmp_path):
    import pytest
    m=module();path=tmp_path/'orders.parquet';path.write_bytes(b'closed result')
    payload=dict(path=str(path),sha256=m.sha(path));identity={'version':'v2'};sources=[{'sha256':'input'}]
    prior=dict(identity=identity,source_order_payloads=sources,payloads=[payload])
    assert m.verified_complete_estimate(prior,dict(payloads=sources),identity,tmp_path) is prior
    with pytest.raises(ValueError,match='identity differs'):
        m.verified_complete_estimate(prior,dict(payloads=[{'sha256':'other'}]),identity,tmp_path)
    path.write_bytes(b'corrupted')
    with pytest.raises(ValueError,match='checksum differs'):
        m.verified_complete_estimate(prior,dict(payloads=sources),identity,tmp_path)


def test_estimate_reuses_persistent_page_when_local_cache_is_absent(tmp_path):
    import pytest
    m=module();local=tmp_path/'local.parquet';target=tmp_path/'persistent.parquet'
    target.write_bytes(b'closed result');registered={'path':str(target),'sha256':m.sha(target)}
    assert m.estimate_page_path(local,target,registered)==target
    target.unlink()
    with pytest.raises(FileNotFoundError,match='preserve progress'):
        m.estimate_page_path(local,target,registered)
    assert m.estimate_page_path(local,target,None) is None


def test_visible_excess_hypothesis_is_checked_against_hidden_truth():
    m=module()
    f=pd.DataFrame(dict(true_type=['M','M'],true_qty=[300,300],active=[True,True],residual_qty=[0,0],
                        executed=[100,100],side=['B','B'],board=['main','main'],log_price_tick=[np.log(1000)]*2,
                        seconds=[10,10],levels=[1,1]))
    model=SimpleNamespace(hidden=SimpleNamespace(excess={'main|2|0|1':{'values':[200],'cdf':[1.]}}))
    r=m.quantity_hypothesis(f,model)
    assert r['hidden_truth_orders']==2 and r['strata'][0]['ks_distance']==0


def test_page_scoring_preserves_all_strata_global_auc_ties_and_denominators():
    m=module();n=8
    f=pd.DataFrame({name:np.zeros(n) for name in m.SCORING_COLUMNS})
    f=f.assign(date='2026-01-05',board=['growth','main']*4,side='S',seconds=[10,40,70,130]*2,
        true_type=['M','M','L','M']*2,true_qty=[100]*4+[300]*4,true_price=1000,
        v1_computable=True,estimate_unavailable=False,active=True,lower_k=-1,upper_k=-1,
        types=3,quantity_point=100,v1_qty=100,v1_price=1000,executed=100,residual_qty=0,
        proof_qty=-1,hidden_remainder_probability=[.1,.2,.2,np.nan,.1,.2,.9,.9],
        limit_point_conditional_L=1000,limit_q10_conditional_L=1000,limit_q90_conditional_L=1000,
        opposite_best=[400,600,1500,2500]*2)
    original=f.copy(deep=True);model=SimpleNamespace()
    expected=[dict(stratum=s,metrics=m.score_estimates(part,model)) for s,part in m.score_strata(f)]
    scorecard=m.EstimateScorecard(model)
    scorecard.add(f.iloc[:4]);scorecard.add(f.iloc[4:]);actual,hypothesis=scorecard.finish()
    assert [x['stratum'] for x in actual]==[x['stratum'] for x in expected]
    for before,after in zip(expected,actual):
        for key,value in before['metrics'].items():
            other=after['metrics'][key]
            if isinstance(value,float):assert np.isclose(value,other,rtol=1e-12,atol=1e-12)
            elif key=='hidden_calibration':
                assert len(value)==len(other)
                for a,b in zip(value,other):
                    assert a['bin']==b['bin'] and a['orders']==b['orders']
                    assert np.isclose(a['mean_probability'],b['mean_probability'])
                    assert np.isclose(a['observed_rate'],b['observed_rate'])
            else:assert value==other
    assert hypothesis==dict(hidden_truth_orders=0,strata=[])
    pd.testing.assert_frame_equal(f,original,check_exact=True)


def test_fitting_admission_discards_passive_and_incomplete_rows_per_page(monkeypatch):
    m=module();f=pd.DataFrame(dict(active=[True,False,True,True],stock_complete=[True,True,False,True],
                                 episode_complete=[True,True,True,False],order_id=[1,2,3,4]))
    monkeypatch.setattr(m,'sha',lambda p:'hash')
    monkeypatch.setattr(m.pd,'read_parquet',lambda path,columns:f)
    result=m.read_training([{'payloads':[{'path':'page','sha256':'hash'}]}])
    assert result.order_id.tolist()==[1]


def test_source_pages_reuse_verified_local_bytes_and_validate_persistent_fallback(tmp_path):
    import pytest
    m=module();persistent=tmp_path/'persistent.parquet';persistent.write_bytes(b'order payload')
    item={'path':str(persistent),'sha256':m.sha(persistent)}
    record={'market':'XSHG','date':'2024-01-02'}
    cache=tmp_path/'local';local=cache/'XSHG/2024-01-02'/persistent.name
    local.parent.mkdir(parents=True);local.write_bytes(persistent.read_bytes())
    assert m.source_order_page(record,item,cache)==local
    local.write_bytes(b'other identity')
    assert m.source_order_page(record,item,cache)==persistent
    persistent.write_bytes(b'corrupt source')
    with pytest.raises(ValueError,match='checksum differs'):m.source_order_page(record,item,cache)


def test_persistent_v2_view_retains_contract_without_duplicating_truth_or_features():
    m=module()
    columns=['order_id','proof_qty','types','sample_quantity','version','levels','true_qty','v1_price',
             'log_qty_depth1','opposite_quantities']
    assert m.output_columns(pd.DataFrame(columns=columns))==columns[:6]


def test_endpoint_stream_reads_verified_contract_projection_and_rejects_v1(tmp_path):
    import json
    import pytest
    m=module();p=tmp_path/'orders.parquet'
    pd.DataFrame(dict(order_id=[1,2],lower_flow_quantity=[100,200],upper_flow_quantity=[100,1000])).to_parquet(p,index=False)
    view=dict(schema='original-order-v2-flow-view-v1',direction='lower',identity={'cache_namespace':'original-order-v2-research'},
              columns=['order_id','lower_flow_quantity'],pages=[{'path':str(p),'sha256':m.sha(p)}])
    catalog=tmp_path/'lower-flow.json';catalog.write_text(json.dumps(view))
    assert list(m.flow_pages(catalog))[0].lower_flow_quantity.tolist()==[100,200]
    view['identity']['cache_namespace']='sse-visible-v1';catalog.write_text(json.dumps(view))
    with pytest.raises(ValueError,match='identity'):list(m.flow_pages(catalog))
    view['identity']['cache_namespace']='original-order-v2-research';catalog.write_text(json.dumps(view));p.write_bytes(b'changed')
    with pytest.raises(ValueError,match='checksum'):list(m.flow_pages(catalog))
