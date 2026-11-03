"""成本试验的结构性范围不等于正式搜索授权。"""
from pathlib import Path
import sys
import json
import os
from datetime import datetime,timezone
from types import SimpleNamespace
import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import measure_szse344_search_design as design
from algobench.ml.szse344_contract import load_contract
from algobench.ml.szse344_search import tree_catalog,training_units
from algobench.ml.open5m_330_candidates import build_formal_candidates


def test_attempts_share_three_hour_monotonic_budget(tmp_path):
    path=tmp_path/'budget.json'
    assert design.remaining_budget(path,now=100.,boot_id='same-boot')==10800
    assert design.remaining_budget(path,now=3700.,boot_id='same-boot')==7200
    with pytest.raises(design.ContractError,match='预算已到'):
        design.remaining_budget(path,now=10900.,boot_id='same-boot')
    with pytest.raises(design.ContractError,match='不能重置'):
        design.remaining_budget(path,now=500.,boot_id='new-boot')


def test_capacity_proof_binds_parent_revision_boot_input_and_age():
    proof=dict(purpose=design.PURPOSE,revision='rev',parent_pid=41,boot_id='boot',
        input_sha256='input',created_monotonic=100.,capacity={'projected_bytes':489081720087})
    identity=dict(revision='rev',parent_pid=41,boot_id='boot',input_sha='input',now=101.)
    assert design.check_capacity_proof(proof,**identity)==proof['capacity']
    for changed in ({'revision':'other'},{'parent_pid':42},{'boot_id':'other'},
                    {'input_sha':'other'},{'now':99.},{'now':10901.}):
        with pytest.raises(design.ContractError,match='运行身份不同'):
            design.check_capacity_proof(proof,**(identity|changed))


def test_cost_inventory_requires_the_complete_formal_input(tmp_path,monkeypatch):
    (tmp_path/'inputs.json').write_text('{}')
    monkeypatch.setattr(design.inputs,'HOT',tmp_path)
    monkeypatch.setattr(design.inputs,'capacity',lambda **kwargs:pytest.fail('must refuse before admission'))
    with pytest.raises(design.ContractError,match='正式输入不同'):design.cost_capacity()


def test_native_uniform_weight_rebind_matches_fresh_model(tmp_path):
    lgb=pytest.importorskip('lightgbm')
    rng=np.random.default_rng(207);x=rng.normal(size=(300,6));y=x[:,0]+rng.normal(size=300)*.2
    params=dict(num_threads=1,verbosity=-1,num_leaves=7,min_data_in_leaf=5,max_bin=63,
        feature_pre_filter=False,deterministic=True,seed=20260918)
    source=lgb.Dataset(x,label=-y,weight=np.linspace(.1,3.,len(y)),params=params).construct()
    binary=tmp_path/'weighted.bin';source.save_binary(str(binary))
    ones=np.ones(len(y));training=dict(target=y,weight=ones,group=None)
    recovered=lgb.Dataset(str(binary),label=y,weight=ones,params=params).construct()
    design.restore_current_weights(recovered,training,dict(rows=len(y),columns=x.shape[1]))
    baseline=lgb.Dataset(x,label=y,weight=ones,params=params)
    actual=lgb.train(params,recovered,num_boost_round=25);expected=lgb.train(params,baseline,num_boost_round=25)
    assert actual.model_to_string()==expected.model_to_string()
    np.testing.assert_array_equal(actual.predict(x,num_threads=1),expected.predict(x,num_threads=1))


def test_twelve_trees_are_deterministic_existing_pairwise_rows_with_honest_coverage():
    contract=load_contract();first=design.design_catalog(contract)
    assert first==design.design_catalog(contract)
    assert not first['approved'] and len(set(first['tree_ids']))==12
    assert set(first['tree_ids'])<={r['tree_id'] for r in tree_catalog(contract)}
    receipt=first['coverage']
    assert 0<receipt['covered_pair_count']<=receipt['legal_pair_count']
    assert len(receipt['uncovered_pairs'])==receipt['legal_pair_count']-receipt['covered_pair_count']
    assert len(tree_catalog(contract))==54


def test_probes_cover_four_levers_without_selecting_methods_by_results():
    contract=load_contract();cases=design.cases(contract)
    assert len({r['id'] for r in cases})==len(cases)
    assert {r['horizon'] for r in cases}=={'m10','morning','close'}
    assert next(r for r in cases if r['id']=='reg-full-close')['fold_indices']==list(range(15))
    assert next(r for r in cases if r['id']=='reg-five-close')['fold_indices']==[2,5,8,11,14]
    pair=next(r for r in cases if r['id']=='rank-five-pair10')
    candidates=[r for r in build_formal_candidates(contract.science,
        [t for t in tree_catalog(contract) if t['tree_id']==pair['tree_id']],
        list(contract.science.methods.method_candidates())) if r['method_id'] in pair['method_ids']]
    units=training_units(dict(horizon=pair['horizon'],stage=1,input_hash='measurement',candidates=candidates))
    assert len(units)==1 and len(units[0]['candidates'])==2
    assert len(list(contract.science.methods.method_candidates()))==133


def test_resume_accepts_only_completed_measurements_before_external_detection_interval(tmp_path,monkeypatch):
    hot=tmp_path/'hot';control=tmp_path/'control';control.mkdir();(hot/'b5/probe-r01').mkdir(parents=True)
    monkeypatch.setattr(design.inputs,'HOT',hot);monkeypatch.setattr(design.inputs,'CONTROL',control)
    case=dict(id='probe');identity=dict(input_hash='input',contract_hash='native')
    (hot/'inputs.json').write_text(json.dumps(identity))
    path=hot/'b5/probe-r01/measurement.json'
    path.write_text(json.dumps(dict(case=case,purpose=design.PURPOSE,status='time_limit',**identity)))
    stamp=datetime(2026,11,3,tzinfo=timezone.utc).timestamp()
    (control/'b5-suite-r01-invalidation.json').write_text(json.dumps(dict(
        utc=datetime.fromtimestamp(stamp,timezone.utc).isoformat(),interval=5.)))
    os.utime(path,(stamp-7,stamp-7))
    assert design.reusable_measurement(case,2)[0]==path
    os.utime(path,(stamp-2,stamp-2))
    assert design.reusable_measurement(case,2) is None
    os.utime(path,(stamp-7,stamp-7))
    changed=dict(id='probe',horizon='different')
    with pytest.raises(design.ContractError,match='身份不同'):design.reusable_measurement(changed,2)
    (control/'b5-suite-r01-invalidation.json').unlink()
    (control/'b5-suite-r01-exit.json').write_text(json.dumps(dict(exit_codes=[1],
        utc=datetime.fromtimestamp(stamp+30,timezone.utc).isoformat())))
    value=json.loads(path.read_text());value.update(cpu_seconds=2.,wall_seconds=1.);path.write_text(json.dumps(value))
    os.utime(path,(stamp-7,stamp-7))
    event=dict(event='measurement_complete',case='probe',status='time_limit',cpu=2.,wall=1.)
    log=control/'b5-suite-r01-guard.log';log.write_text(json.dumps(event)+'\n')
    assert design.reusable_measurement(case,2)[0]==path
    event['cpu']=3.;log.write_text(json.dumps(event)+'\n')
    assert design.reusable_measurement(case,2) is None


def test_m10_cost_uses_current_source_rounds_without_training_or_selection(monkeypatch):
    blocks={d:SimpleNamespace(stock_codes=np.array(['000001'])) for d in ('2024-07-01','2024-07-02')}
    data=SimpleNamespace(block=lambda d:blocks[d]);folds=[SimpleNamespace(validation_dates=[d]) for d in blocks]
    called=[]
    class PathProbe:
        def __init__(self,iteration):
            self.iteration=iteration
            self.booster=SimpleNamespace(current_iteration=lambda:iteration,model_to_string=lambda:str(iteration))
        def advance(self,iteration):
            assert iteration==self.iteration;called.append(iteration);return [np.array([1.])]
    paths=[PathProbe(17),PathProbe(23)]
    class Reloaded:
        def __init__(self,model_str):called.append(int(model_str))
        def predict(self,features,**kwargs):
            assert kwargs['num_threads']==1 and kwargs['raw_score'];return np.array([1.])
    monkeypatch.setitem(sys.modules,'lightgbm',SimpleNamespace(Booster=Reloaded))
    for block in blocks.values():block.features=np.array([[1.]])
    monkeypatch.setattr(design,'PreparedInputs',lambda *a,**k:data)
    monkeypatch.setattr(design,'evaluate_checkpoint',lambda *a,**k:(None,[1,2]))
    result=design.measure_m10_supplement(None,folds,paths,data,{},None,source_completed=False)
    assert called==[17,23] and result['source_iterations']==[17,23]
    assert result['records']==4 and not result['source_completed'] and not result['selected_configuration']
