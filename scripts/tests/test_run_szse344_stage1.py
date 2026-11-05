"""第一段授权、原审计复用、签收恢复与CPU归属。"""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import threading

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_szse344_stage1 as stage
from algobench.ml.contracts import ContractError,logical_hash
from algobench.ml.szse344_contract import load_contract,V2_CONFIG
from algobench.ml.szse344_stage1 import stage1_manifest,validate_stage1,dispatch_order,first_stage_projection,method_results
from algobench.ml.szse344_search import training_units
from test_measure_szse344_cohort_queue import jobs,PathProbe


def approval(contract):
    return dict(user_confirmed=True,phases=['search-stage-1'],reference='bounded-test-user-approval',
        contract_hash=contract.contract_hash(),input_hash='input',allowed_stages=[1],stop_after='stage1')


def test_v2_first_stage_is_bound_to_63_methods_980_fold_models_and_explicit_approval():
    contract=load_contract(V2_CONFIG)
    manifests=[stage1_manifest(contract,h,'input',approval(contract)) for h in stage.HORIZONS]
    assert sum(len(m['candidates'])*5 for m in manifests)==980
    assert len(dispatch_order(manifests))==182
    assert {m['stopping_rule'] for m in manifests}=={'D8'}
    assert all(validate_stage1(contract,m)==m for m in manifests)
    wrong=copy.deepcopy(manifests[0]);wrong['stopping_rule']='R0'
    with pytest.raises(ContractError):validate_stage1(contract,wrong)
    with pytest.raises(ContractError):stage1_manifest(contract,'m10','input',approval(contract))
    no=approval(contract);no['user_confirmed']=False
    with pytest.raises(ContractError):stage1_manifest(contract,'close','input',no)


def test_speed_gate_counts_only_first_stage_plus_reserve_and_requires_cost_strata():
    jobs=[dict(id='a',cost_group='g',proxy_cpu_seconds=100),dict(id='b',cost_group='g',proxy_cpu_seconds=200)]
    completed={'a':dict(raw_cpu_seconds=150,wall_seconds=50)}
    result=first_stage_projection(jobs,completed,100,10)
    assert result['pending_cpu_seconds']==300
    assert result['projected_seconds']==100+30+50+3600
    assert result['admitted']
    assert not first_stage_projection(jobs,completed,39600,10)['admitted']
    jobs[1]['cost_group']='unmeasured'
    with pytest.raises(ContractError,match='stratum'):first_stage_projection(jobs,completed,100,10)


def test_exclusive_check_recognizes_only_the_current_task_guard(monkeypatch):
    from types import SimpleNamespace
    real_path=Path
    monkeypatch.setattr(stage.v4.os,'getuid',lambda:1007,raising=False)
    monkeypatch.setattr(stage.v4.queue,'scope_path',lambda:real_path('/sys/fs/cgroup/guard-own.scope'))
    def path(value):
        if str(value).startswith('/proc/'):
            return SimpleNamespace(read_text=lambda:'0::/user/session-other.scope')
        return real_path(value)
    monkeypatch.setattr(stage.v4,'Path',path)
    def proc(pid,args):
        return SimpleNamespace(pid=pid,info=dict(uids=SimpleNamespace(real=1007),cmdline=args,cwd='/tmp'),
            cpu_times=lambda:SimpleNamespace(user=0.,system=0.),create_time=lambda:1.)
    processes=[proc(17,['python','scripts/run_guarded.py','--manifest-out','/control/task-current/guard']),
               proc(18,['python','scripts/unrelated.py'])]
    monkeypatch.setattr(stage.v4.psutil,'process_iter',lambda fields:processes)
    found=stage.v4.other_computations(task='task-current')
    assert [r['pid'] for r in found]==[18]


def test_fold_date_lookup_and_versioned_execution_preserve_the_first_clock(tmp_path):
    from datetime import date
    block=object();lookup=stage.block_lookup({'2024-09-02':block})
    assert lookup('2024-09-02') is block and lookup(date(2024,9,2)) is block
    initial={'revision':'initial'}
    original=stage.stage_clock(initial,tmp_path)
    subsequent={'revision':'current','initial_plan_hash':logical_hash(initial)}
    assert stage.stage_clock(subsequent,tmp_path)==original
    assert stage.stage_clock(initial,tmp_path)==original
    with pytest.raises(ContractError,match='another plan'):
        stage.stage_clock({'revision':'unrelated'},tmp_path)


def test_cpu_meter_forwards_inputs_counts_worker_cpu_and_releases_exactly_once(monkeypatch):
    class Native:
        def __init__(self,contract,candidate,train,validation,**kwargs):
            assert kwargs['memory_limit']==80<<30 and kwargs['threads']==1
            self.values=validation
        def advance(self,i):return self.values
        def close(self):pass
    monkeypatch.setattr(stage,'NativePath',Native)
    ledger=stage.CpuLedger({'c':'unit'})
    path=ledger.path_factory()(None,{'candidate_id':'c'},[],[1,2],threads=1)
    assert path.advance(10)==[1,2]
    ledger.event('evaluation_process',candidate_id='c',cpu=.75)
    cost=ledger.completed('unit',dict(cohort_thread_cpu_seconds=.25,wall_seconds=2,model_rounds=10))
    assert cost['raw_cpu_seconds']>=1 and cost['evaluation_cpu_seconds']==.75
    path.close();path.close()
    assert ledger.current_models==0 and ledger.peak_models==ledger.created_models==1
    assert stage.RESIDENT_MODELS==24
    assert all(ledger.slots.acquire(blocking=False) for _ in range(stage.RESIDENT_MODELS))
    assert not ledger.slots.acquire(blocking=False)


def test_resume_speed_gate_uses_the_prior_scope_instead_of_cold_start_cores():
    prior=[dict(resources=dict(cpu_seconds=66609.823695,wall_seconds=5549.058214178309))]
    cores=stage.cumulative_cores(prior,240.,120.)
    assert 11.7<cores<11.9
    jobs=[dict(id='done',cost_group='g',proxy_cpu_seconds=1),
          dict(id='pending',cost_group='g',proxy_cpu_seconds=237820.8987366184)]
    completed={'done':dict(raw_cpu_seconds=1.,wall_seconds=2278.7647463399917)}
    assert first_stage_projection(jobs,completed,7200,cores)['admitted']
    assert not first_stage_projection(jobs,completed,7200,240/120)['admitted']


def test_scientific_source_equivalence_requires_an_empty_science_diff(monkeypatch):
    monkeypatch.setattr(stage.subprocess,'check_output',lambda *args,**kw:'')
    assert stage.science_equivalence('prior')['changed_scientific_paths']==[]
    monkeypatch.setattr(stage.subprocess,'check_output',lambda *args,**kw:'szse344_runtime.py\n')
    with pytest.raises(ContractError,match='scientific sources differ'):
        stage.science_equivalence('prior')


def science_fixture():
    c=load_contract(V2_CONFIG);job=jobs(c,1)[0]
    candidate=dict(job['unit']['candidates'][0],tree_id='tree')
    manifest=dict(candidates=[candidate],horizon='close',stage=1,input_hash='input',contract_hash='contract',stopping_rule='D8',
        fold_indices=list(range(len(job['folds']))),stop_after='stage1')
    job.update(unit=training_units(manifest)[0],manifest=manifest,manifest_hash=logical_hash(manifest),
        stopping_rule='D8',horizon='close',family='regression')
    job['id']=job['unit']['unit_id']
    result=stage.run_cohort_queue(c,[job],workers=2,path_factory=PathProbe)[0]
    return job,result,{f.fold_id:len(f.validation_dates) for f in job['folds']}


class LocalStore(stage.Store):
    def __init__(self,root):
        self.root=root/'objects';self.control=root/'control';self.hot=root/'hot'
        for p in (self.root,self.control,self.hot/'reads'):p.mkdir(parents=True)
        self.fail_receipt=False
    def absent(self,path):return not Path(path).exists()
    def publish(self,local,target):
        if self.fail_receipt and Path(target).parent.name=='receipts':
            self.fail_receipt=False;raise OSError('interrupted receipt publication')
        Path(target).parent.mkdir(parents=True,exist_ok=True)
        if Path(target).exists():assert Path(target).read_bytes()==Path(local).read_bytes()
        else:shutil.copyfile(local,target)
        return dict(path=str(target),sha256=stage.sha256(target),bytes=Path(target).stat().st_size)
    def read(self,relative):return json.loads((self.root/relative).read_text(encoding='utf-8'))


class LocalPublication:
    @staticmethod
    def for_path(path):return LocalPublication()
    def stage_verified(self,source,target,*,expected_sha256,maximum_bytes):
        if stage.sha256(source)!=expected_sha256:raise ContractError('corrupted signed payload')
        assert Path(source).stat().st_size<=maximum_bytes
        shutil.copyfile(source,target)


def test_interrupted_publication_reuses_complete_payload_and_rejects_signed_corruption(tmp_path,monkeypatch):
    monkeypatch.setattr(stage,'ObjectPublication',LocalPublication)
    store=LocalStore(tmp_path);job,result,folds=science_fixture()
    store.fail_receipt=True
    measured=dict(raw_cpu_seconds=1.,wall_seconds=1.)
    with pytest.raises(OSError,match='interrupted'):store.unit(job,result,measured,folds)
    assert (store.control/'units'/(job['id']+'.pending.json')).exists()
    recovered,receipt=store.recover(job,folds)
    assert recovered==stage.payload(result) and receipt['cost']==measured
    assert not (store.control/'units'/(job['id']+'.json.gz')).exists()
    recovered['protection_a']['still_climbing']=not recovered['protection_a']['still_climbing']
    with pytest.raises(ContractError):stage.verify_unit(job['manifest'],job['unit'],recovered,folds)
    Path(receipt['artifact']['path']).write_bytes(b'corrupt')
    with pytest.raises(ContractError,match='corrupted'):store.recover(job,folds)


def test_execution_lineage_reuses_the_original_signed_payload_and_rejects_different_coverage(tmp_path,monkeypatch):
    monkeypatch.setattr(stage,'ObjectPublication',LocalPublication)
    source=LocalStore(tmp_path/'source');current=LocalStore(tmp_path/'current')
    old_job,result,folds=science_fixture()
    science,receipt=source.unit(old_job,result,dict(raw_cpu_seconds=1.,wall_seconds=1.),folds)
    original_bytes=Path(receipt['artifact']['path']).read_bytes()
    manifest=dict(old_job['manifest'],contract_hash='execution-current')
    job=dict(old_job,manifest=manifest,manifest_hash=logical_hash(manifest),
        compatible_manifests={old_job['manifest_hash']:old_job['manifest']})
    view,adopted=current.adopt(job,old_job,(science,receipt),source,folds)
    assert view['manifest_hash']==job['manifest_hash']
    assert adopted['artifact']==receipt['artifact'] and adopted['cost']==receipt['cost']
    assert current.recover(job,folds)==(view,adopted)
    assert Path(receipt['artifact']['path']).read_bytes()==original_bytes
    assert not (current.root/'units').exists()
    wrong=dict(job,compatible_manifests={})
    with pytest.raises(ContractError,match='verified execution lineage'):current.recover(wrong,folds)
    changed=copy.deepcopy(manifest);changed['candidates'][0]['max_boost_round']+=10
    with pytest.raises(ContractError,match='coverage differs'):
        current.adopt(dict(job,manifest=changed),old_job,(science,receipt),source,folds)
    Path(receipt['artifact']['path']).write_bytes(b'corrupt')
    with pytest.raises(ContractError,match='corrupted'):current.recover(job,folds)


def test_s5_uses_true_best_checkpoints_across_two_trees_and_keeps_mean_ties():
    candidates=[];results={}
    for target,trees in [('R1',['s','d']),('R3',['s','d']),('LONG20',['s']),('SHORT20',['s'])]:
        for tree in trees:
            family='regression' if target.startswith('R') else 'ranking'
            candidates.append(dict(method_id=target,target_id=target,history_id='full_no_decay',tree_id=tree,
                family=family,side='short' if target=='SHORT20' else 'long',quantile=.2))
    manifest=dict(horizon='close',stage=1,input_hash='input',candidates=candidates)
    for unit in training_units(manifest):
        c=unit['candidates'][0];lanes=[('L',.05),('A',.05),('L',.2),('A',.2)] if c['family']=='regression' else [('S' if c['side']=='short' else 'L',.2)]
        value=3. if c['target_id']=='R1' and c['tree_id']=='d' else 1.
        results[unit['unit_id']]=dict(checkpoint_curve=[dict(iteration=i,metrics=[dict(subset='all',strategy=s,q=q,mean_bp=value,sharpe=1.) for s,q in lanes]) for i in (10,20)])
    rows=method_results(manifest,results)
    first=next(r for r in rows if r['method_id']=='R1')
    assert first['family_rank']==1 and first['s5_score']==1.
    assert len(first['lanes']['L:0.2']['best_points'])==2
    assert {p['tree_id'] for p in first['lanes']['L:0.2']['best_points']}=={'d'}
    assert all('selected' not in r for r in rows)
