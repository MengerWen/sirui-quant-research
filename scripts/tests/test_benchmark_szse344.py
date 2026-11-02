"""测速覆盖、用途隔离及输入完整性的本地验收。"""
from datetime import date
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

SCRIPTS=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SCRIPTS))
import benchmark_szse344 as bench


def test_representative_cases_cover_extremes_and_windows():
    cases=bench.representative_cases(bench.load_contract())
    first=cases[:7]
    candidates=[r['candidate'] for r in first]
    assert {r['learning_rate'] for r in candidates}>={.01,.1}
    assert {r['num_leaves'] for r in candidates}>={3,63}
    assert {r['max_bin'] for r in candidates}>={63,255}
    assert any(r['feature_fraction']<1 for r in candidates)
    assert any(r['bagging_fraction']<1 for r in candidates)
    assert {r['family'] for r in candidates}=={'regression','ranking'}
    assert {r['fold'] for r in first}=={0,7,14}
    assert any(r['history_id']=='rolling_120' for r in candidates)
    assert len({r['id'] for r in cases})==19


def test_timing_inputs_check_hash_and_keep_missing_returns(tmp_path):
    path=tmp_path/'day.npz'
    np.savez(path,x=np.asfortranarray([[1.,2.],[3.,4.]]),codes=np.array(['000001','000002']),close=np.array([.1,np.nan]))
    document=dict(schema='szse344-benchmark-input-v1',purpose=bench.PURPOSE,
        days=[dict(date='2024-01-02',path=str(path),sha256=bench.sha256(path))])
    manifest=tmp_path/'inputs.json'
    manifest.write_text(json.dumps(document))
    block=bench.Inputs(manifest).block(date(2024,1,2))
    assert block.features.flags.f_contiguous and not block.features.flags.c_contiguous
    assert block.label_valid.tolist()==[True,False]
    assert np.isnan(block.raw_return[1])
    contiguous=bench.Inputs(manifest,feature_order='C').block('2024-01-02')
    assert contiguous.features.flags.c_contiguous
    assert contiguous.features.tobytes()==block.features.tobytes()
    path.write_bytes(b'corrupt')
    with pytest.raises(bench.ContractError,match='字节'):
        bench.Inputs(manifest).block('2024-01-02')
    document['purpose']='research'
    manifest.write_text(json.dumps(document))
    with pytest.raises(bench.ContractError,match='测速输入'):
        bench.Inputs(manifest)


def test_equivalence_checks_model_and_relative_prediction_error(tmp_path):
    def run(name,threads,prediction,tree='split_feature=2'):
        root=tmp_path/name
        root.mkdir()
        (root/'model.txt').write_text(f'{tree}\n[num_threads: {threads}]\n')
        np.savez(root/'predictions.npz',**{'0':np.array([prediction])})
        (root/'result.json').write_text(json.dumps(dict(status='patience',rounds=200,curve=[],threads=threads,
            model_sha256=bench.sha256(root/'model.txt'))))
        return root
    first=run('first',16,.1)
    equivalent=run('equivalent',8,.1*(1+1e-13))
    report=bench.compare_runs(first,equivalent)
    assert report['passed'] and not report['raw_model_identical']
    assert not bench.compare_runs(first,run('drift',8,.1*(1+1e-8)))['passed']
    assert not bench.compare_runs(first,run('tree',8,.1,tree='split_feature=3'))['passed']


@pytest.mark.parametrize('tail',['top','bottom'])
@pytest.mark.parametrize('q',[.01,.05,.1,.2,.999])
def test_partition_preserves_rank_boundary_and_all_ties(tail,q):
    rng=np.random.default_rng(43)
    for score in (rng.normal(size=3001),rng.integers(-3,4,size=3001).astype(float),
            np.zeros(3),np.array([-0.,0.,1.,-1.]),np.array([1.,np.inf,np.nan])):
        a=bench.select_quantile_group(score,quantile=q,tail=tail)
        for selector in (bench.partition_selector,bench.SortedSelector()):
            b=selector(score,quantile=q,tail=tail)
            np.testing.assert_array_equal(a.members,b.members)
            assert (a.boundary_size,a.tie_inclusions)==(b.boundary_size,b.tie_inclusions)


def test_sorted_selector_checks_reused_array_values():
    selector=bench.SortedSelector()
    score=np.arange(20,dtype=float)
    selector(score,quantile=.1,tail='top')
    score[:]=score[::-1]
    for q in (.01,.05,.1,.2):
        for tail in ('top','bottom'):
            a=selector(score,quantile=q,tail=tail)
            b=bench.select_quantile_group(score,quantile=q,tail=tail)
            np.testing.assert_array_equal(a.members,b.members)


def test_selection_evidence_uses_evaluated_selector_and_strategy_tail():
    block=bench.DayBlock(date(2024,1,2),np.zeros((3,1)),np.array([.1,.2,.3]),np.ones(3,bool),
        np.zeros(3,bool),np.zeros(3,bool),np.array(['000001','000002','000003']))
    candidate=dict(family='ranking',side='long',quantile=.2)
    scores=[np.array([-1.,0.,1.])]
    result=bench.selected_keys(candidate,scores,[block])
    assert result[0]['groups']['L:0.2']==bench.logical_hash(['000003'])
    assert result[0]['groups']['S:0.2']==bench.logical_hash(['000001'])
    def all_members(*args,**kwargs):return bench.QuantileGroup(np.ones(3,bool),1,2)
    assert bench.selected_keys(candidate,scores,[block],all_members)!=result


@pytest.mark.parametrize('use_bins',[False,True])
@pytest.mark.parametrize('formal',[False,True])
def test_cohort_probe_records_each_fold_and_closes_paths(tmp_path,monkeypatch,use_bins,formal):
    days=[date(2024,1,2),date(2024,1,3),date(2024,1,4)]
    folds=[SimpleNamespace(fold_id='first',train_dates=days[:1],validation_dates=days[1:2]),
        SimpleNamespace(fold_id='second',train_dates=days[:2],validation_dates=days[2:])]
    contract=SimpleNamespace(config={'resource':{'memory_limit_gib':100}},folds=lambda calendar:folds)
    monkeypatch.setattr(bench,'load_contract',lambda:contract)
    def block(day):
        return bench.DayBlock(day,np.zeros((2,1)),np.array([.1,.2]),np.ones(2,bool),
            np.zeros(2,bool),np.zeros(2,bool),np.array(['000001','000002']))
    monkeypatch.setattr(bench,'Inputs',lambda path:SimpleNamespace(doc={'dates':days},load=block))
    subset_days=[]
    if formal:
        import algobench.ml.szse344_inputs as inputs_module
        def prepared(c,path,horizon,*,cache_days):
            assert c is contract and horizon=='morning' and cache_days==8
            def subsets(selected):
                subset_days.extend(selected)
                return {'zz500':{str(d):{'000001'} for d in selected}}
            return SimpleNamespace(document={'dates':days,'input_hash':'formal-input'},load=block,subsets=subsets)
        monkeypatch.setattr(inputs_module,'PreparedInputs',prepared)
    created=[]
    closed_bins=[]
    bins=SimpleNamespace(close=lambda:closed_bins.append(True),summary=lambda:{'hits':2}) if use_bins else None
    cache_calls=[]
    def create(*args,**kwargs):cache_calls.append(kwargs);return bins
    monkeypatch.setattr(bench,'create_dataset_cache',create)
    class PathDouble:
        def __init__(self,contract,candidate,train,validation,*,threads,observer,dataset_cache=None):
            assert dataset_cache is bins
            self.validation=validation
            self.closed=False
            created.append(self)
            observer('binning',.1)
        def advance(self,iteration):return [np.array([0.,1.]) for _ in self.validation]
        def save(self,path):path.write_text('tree\n');return {'actual_trees':10}
        def close(self):self.closed=True
    monkeypatch.setattr(bench,'NativePath',PathDouble)
    source=tmp_path/'inputs.json';source.write_text('{}')
    case=dict(id='test',candidate=dict(family='regression',learning_rate=.1,max_boost_round=10))
    output=tmp_path/'cohort'
    bench.cohort_probe(source,case,output,fold_indices=(0,1),dataset_cache=tmp_path/'bins' if use_bins else None,
        formal_horizon='morning' if formal else None,temporary_root=tmp_path if formal else None)
    assert all(p.closed for p in created)
    assert len(created)==2
    result=json.loads((output/'cohort.json').read_text())
    assert result['counters']['day_loads']==3
    assert result['cache']['hits']>0
    assert (output/'first/model.txt').is_file() and (output/'second/model.txt').is_file()
    assert bench.compare_runs(output/'first',output/'first')['passed']
    assert bool(closed_bins)==use_bins
    assert result['purpose']==(bench.FORMAL_TRIAL_PURPOSE if formal else bench.PURPOSE)
    if formal:
        assert subset_days==days[1:]
        assert cache_calls==[dict(input_identity='formal-input',temporary_root=tmp_path)]
        assert any(r['subset']=='zz500' for r in result['result']['records'])


def test_capacity_case_uses_only_registered_tree_and_method():
    contract=bench.load_contract()
    tree=next(t for t in bench.tree_catalog(contract) if t['learning_rate']==.1 and t['num_leaves']==7)
    case=bench.registered_case('tree0-fold0',method_id='LONG20-full_no_decay',tree_id=tree['tree_id'])
    assert case['candidate']['tree_id']==tree['tree_id'] and case['candidate']['method_id']=='LONG20-full_no_decay'
    assert case['fold']==0
    with pytest.raises(bench.ContractError,match='已登记'):
        bench.registered_case('tree0-fold0',tree_id='unknown')


def test_suite_resumes_only_complete_bound_cases(tmp_path,monkeypatch):
    cases=[dict(id='complete',candidate={'seed':1},fold=0),dict(id='pending',candidate={'seed':1},fold=7)]
    monkeypatch.setattr(bench,'load_contract',lambda:None)
    monkeypatch.setattr(bench,'representative_cases',lambda contract:cases)
    previous=tmp_path/'previous'/'complete';previous.mkdir(parents=True)
    (previous/'model.txt').write_bytes(b'model')
    (previous/'predictions.npz').write_bytes(b'predictions')
    row=dict(case=cases[0],purpose=bench.PURPOSE,threads=16,
        model_sha256=bench.sha256(previous/'model.txt'),prediction_sha256=bench.sha256(previous/'predictions.npz'))
    (previous/'result.json').write_text(json.dumps(row))
    calls=[]
    def fit(inputs,case,output,**kwargs):
        calls.append(case['id'])
        return dict(case=case)
    monkeypatch.setattr(bench,'fit_case',fit)
    bench.suite(tmp_path/'inputs.json',tmp_path/'new',completed_root=previous.parent)
    assert calls==['pending']
    summary=json.loads((tmp_path/'new'/'summary.json').read_text())
    assert summary['completed']==2 and len(summary['reused'])==1
    (previous/'model.txt').write_bytes(b'corrupt')
    with pytest.raises(bench.ContractError,match='载荷'):
        bench.suite(tmp_path/'inputs.json',tmp_path/'corrupt',completed_root=previous.parent)


def test_best_checkpoint_comparison_detects_near_boundary_flip():
    def checkpoint(iteration,value):
        return dict(iteration=iteration,metrics=[dict(subset='all',strategy='L',q=.05,mean_bp=value)])
    a=[checkpoint(10,1.),checkpoint(20,1.+1e-13)]
    b=[checkpoint(10,1.+1e-13),checkpoint(20,1.)]
    assert bench.equivalent_payload(a,b)
    assert bench.best_checkpoints(a)!=bench.best_checkpoints(b)
    tied=[checkpoint(10,1.),checkpoint(20,1.)]
    assert list(bench.best_checkpoints(tied).values())==[[10,20]]
    assert not bench.equivalent_payload({'count':1},{'count':2})
    assert not bench.equivalent_payload([0.],[1e-30])


def test_inventory_counts_valid_rows_after_history_window(tmp_path,monkeypatch):
    days=bench.pd.bdate_range('2024-01-02',periods=121).date.tolist()
    rows=[]
    for day in days:
        path=tmp_path/f'{day}.npz'
        np.savez(path,codes=np.array(['000001','000002','000003']),
            m10=np.array([.1,.2,.3]),morning=np.array([.1,np.nan,np.nan]),close=np.array([.1,np.nan,.3]))
        rows.append(dict(date=str(day),path=str(path),sha256=bench.sha256(path)))
    source=tmp_path/'inputs.json'
    source.write_text(json.dumps(dict(schema='szse344-benchmark-input-v1',purpose=bench.PURPOSE,
        dates=list(map(str,days)),days=rows)))
    fold=SimpleNamespace(fold_id='fold',train_dates=days)
    monkeypatch.setattr(bench,'load_contract',lambda:SimpleNamespace(folds=lambda calendar:[fold]))
    method=dict(history_id='rolling_120',history_mode='rolling',history_window=120,history_half_life=None)
    monkeypatch.setattr(bench,'representative_cases',lambda contract:[dict(id='rolling',fold=0,candidate=method)])
    report=bench.inventory(source,tmp_path/'inventory.json')
    assert report['cases']==[dict(id='rolling',fold_id='fold',provided_days=121,provided_rows=363,
        admitted_days=120,admitted_rows=dict(m10=360,morning=120,close=240))]


def test_coordination_lock_prevents_overlap_and_releases_after_failure(tmp_path,monkeypatch):
    from run_guarded import LockBusyError
    path=tmp_path/'heavy_task.lock';path.touch()
    called=[]
    monkeypatch.setattr(bench,'execute',lambda args:called.append(args.phase))
    monkeypatch.setattr(sys,'argv',['benchmark_szse344.py','inventory','--output',str(tmp_path/'out.json'),
        '--coordination-lock',str(path)])
    with pytest.raises(RuntimeError,match='business failure'):
        with bench.coordination_lock(path):
            with pytest.raises(LockBusyError):bench.main()
            assert not called
            raise RuntimeError('business failure')
    bench.main()
    assert called==['inventory']
    with pytest.raises(bench.ContractError,match='现有heavy_task'):
        with bench.coordination_lock(tmp_path/'missing'/'heavy_task.lock'):pass


@pytest.mark.parametrize('fail_save',[False,True])
def test_single_case_passes_bin_cache_and_closes_resources(tmp_path,monkeypatch,fail_save):
    days=[date(2024,1,i) for i in (2,3,4)]
    candidate={**bench.representative_cases(bench.load_contract())[0]['candidate'],'max_boost_round':10}
    fold=SimpleNamespace(train_dates=days[:2],validation_dates=days[2:])
    monkeypatch.setattr(bench,'load_contract',lambda:SimpleNamespace(folds=lambda calendar:[fold]))
    def block(day):return bench.DayBlock(day,np.zeros((3,1)),np.array([.1,.2,.3]),np.ones(3,bool),
        np.zeros(3,bool),np.zeros(3,bool),np.array(['000001','000002','000003']))
    monkeypatch.setattr(bench,'Inputs',lambda path:SimpleNamespace(doc={'dates':days},block=block))
    closed=[]
    bins=SimpleNamespace(close=lambda:closed.append('bins'),summary=lambda:{'hits':1})
    source=tmp_path/'inputs.json';source.write_text('{}')
    def create(path,root,threads):
        assert path==source and root==tmp_path/'bins' and threads==16
        return bins
    monkeypatch.setattr(bench,'create_dataset_cache',create)
    class PathDouble:
        def __init__(self,contract,c,train,validation,*,threads,observer,dataset_cache):
            assert dataset_cache is bins and threads==16
            self.iteration=0;self.training_rows=6;self.validation=validation;self.observe=observer
        def advance(self,iteration):
            while self.iteration<iteration:self.iteration+=1;self.observe('round',.01)
            return [np.arange(3,dtype=float)]
        def save(self,path):
            if fail_save:raise RuntimeError('save failed')
            path.write_text('model');return {'actual_trees':10}
        def close(self):closed.append('path')
    monkeypatch.setattr(bench,'NativePath',PathDouble)
    kwargs=dict(threads=16,dataset_cache=tmp_path/'bins',bin_threads=16)
    if fail_save:
        with pytest.raises(RuntimeError,match='save failed'):
            bench.fit_case(source,dict(id='case',candidate=candidate,fold=0),tmp_path/'out',**kwargs)
    else:
        result=bench.fit_case(source,dict(id='case',candidate=candidate,fold=0),tmp_path/'out',**kwargs)
        assert result['dataset_cache']=={'hits':1} and result['rounds']==10
    assert closed==['path','bins']
