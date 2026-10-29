import copy
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_corrected344_factor_production as m


def account(size=407_181_086_695,quota=500_000_000_000):
    return dict(size=size,details=dict(quota=dict(quota=quota)))


def test_admission_reserves_all_retained_growth_and_temporary_peak():
    observed=account()
    result=m.capacity(observed,baseline=observed["size"],retained=0,reserve_full_run=True)
    assert result["conservative_bytes"]+m.RETAINED_BUDGET+m.TEMPORARY_BUDGET+m.RESERVE<=result["quota_bytes"]
    with pytest.raises(ValueError):
        m.capacity(account(size=420_000_000_001),baseline=420_000_000_001,retained=0,reserve_full_run=True)


def test_lagging_account_summary_does_not_hide_task_growth():
    result=m.capacity(account(size=400_000_000_000),baseline=407_181_086_695,retained=20_000_000_000)
    assert result["conservative_bytes"]==427_181_086_695
    with pytest.raises(ValueError):
        m.capacity(account(),baseline=407_181_086_695,retained=m.RETAINED_BUDGET+1)
    with pytest.raises(ValueError):
        m.capacity(account(size=480_000_000_001),baseline=407_181_086_695,retained=0)


def test_registered_gap_remains_an_explicit_pending_date():
    rows={"2024-01-02":{},"2026-06-30":dict(data_source_gaps=[dict(code="302132",source_identity="frozen")])}
    original=copy.deepcopy(rows)
    assert m.source_gap_dates(rows)=={"2026-06-30":rows["2026-06-30"]["data_source_gaps"]}
    assert rows==original
    for changed in ({}, {"2026-06-30":dict(data_source_gaps=[dict(code="000001")])},
                    {**rows,"2026-06-29":dict(data_source_gaps=[dict(code="302132")])}):
        with pytest.raises(ValueError):m.source_gap_dates(changed)


def test_named_inventory_counts_exact_files_and_optional_absence():
    from cleanup_wangly_s3 import StorageError
    root=Path(m.PRODUCTION_BANK)
    paths={root/'a',root/'b',root/'optional'}
    class Client:
        calls=[]
        def head(self,key):
            self.calls.append(key)
            if key.endswith('/optional'):raise StorageError(404,'NoSuchKey')
            return dict(bytes=7,uid='1007',mode=str(0o100644))
    client=Client()
    result=m.measure_registered_files(client,root,paths,{root/'optional'},{root/'a':7})
    assert len(result)==2 and sum(v['bytes'] for v in result)==14
    assert len(client.calls)==3 and all(v.startswith('outputs/sirui/') for v in client.calls)


@pytest.mark.parametrize('change',[dict(bytes=8),dict(bytes=-1),dict(bytes=True),dict(uid='1'),dict(mode=str(0o40755))])
def test_named_inventory_rejects_wrong_owner_type_or_component_size(change):
    root=Path(m.PRODUCTION_BANK)
    class Client:
        def head(self,key):return dict(dict(bytes=7,uid='1007',mode=str(0o100644)),**change)
    with pytest.raises(ValueError):m.measure_registered_files(Client(),root,{root/'a'},set(),{root/'a':7})


def test_named_inventory_requires_registered_paths_and_only_optional_404_is_absent():
    from cleanup_wangly_s3 import StorageError
    root=Path(m.PRODUCTION_BANK)
    class Client:
        def head(self,key):raise StorageError(404,'NoSuchKey')
    with pytest.raises(StorageError):m.measure_registered_files(Client(),root,{root/'a'},set(),{})
    for path in (root.parent/'other',root/'..'/'other'):
        with pytest.raises(ValueError):m.measure_registered_files(Client(),root,{path},set(),{})


def test_attempt_registry_requires_complete_bound_bootstrap_and_is_idempotent(tmp_path):
    import json
    class Store:
        root=Path(m.PRODUCTION_BANK);identity_hash='identity';record=None;writes=0
        def read_json(self,*a,**k):return self.record
        def write_json(self,path,value):self.record=copy.deepcopy(value);self.writes+=1
    store=Store()
    seed=dict(schema_version='corrected344-attempt-bootstrap-v1',root=str(store.root),
        run_identity_sha256=store.identity_hash,attempts=['r01'],complete=True)
    seed['content_sha256']=m.content_hash(seed)
    (tmp_path/'attempt-bootstrap.json').write_text(json.dumps(seed))
    assert m.register_attempts(store,tmp_path,'r02')==['r01','r02']
    assert m.register_attempts(store,tmp_path,'r02')==['r01','r02'] and store.writes==1
    store.record['root']='other'
    store.record['content_sha256']=m.content_hash({k:v for k,v in store.record.items() if k!='content_sha256'})
    with pytest.raises(ValueError):m.register_attempts(store,tmp_path,'r03')


def test_registered_source_rejects_an_additional_attempt_with_unaccounted_outputs():
    receipts={source:dict(attempt='r01') for source in m.SOURCES}
    class Store:
        identity_hash='identity'
        def receipt_hash(self,*a):return 'receipt'
        def read_json(self,path,**k):
            attempt=path.parts[1]
            return dict(date='2024-01-02',source=path.stem,attempt=attempt,
                run_identity_sha256=self.identity_hash,status='accepted',receipt_sha256='receipt')
    m.verify_registered_sources(Store(),'2024-01-02',['r01'],receipts)
    with pytest.raises(ValueError):m.verify_registered_sources(Store(),'2024-01-02',['r01','r02'],receipts)


def test_inventory_record_is_immutable_and_its_bytes_are_included(monkeypatch):
    root=Path(m.PRODUCTION_BANK)
    class Store:
        identity_hash='identity';record=None;writes=0
        def receipt_hash(self,*a):return 'source-sha'
        def read_json(self,path,**k):return self.record if str(path).endswith("inventory.json") else None
        def write_json(self,path,value):
            self.record=copy.deepcopy(value);self.writes+=1
            return m.content_hash(value)
    store=Store();store.root=root
    from types import SimpleNamespace
    store.publisher=SimpleNamespace(read_json=lambda *a,**k:(store.record,m.content_hash(store.record)))
    monkeypatch.setattr(m,'registered_day_paths',lambda *a:({root/'a'},set(),{}))
    class Client:
        def head(self,key):return dict(bytes=11 if key.endswith('/inventory.json') else 7,uid='1007',
            mode=str(0o100644),etag='"same"',modified='fixed')
    first=m.registered_day_inventory(Client(),store,'2024-01-02',['r01'])
    assert first['bytes']==sum(v['bytes'] for v in store.record['artifacts'])+11
    assert first['objects']==len(store.record['artifacts'])+1
    assert m.registered_day_inventory(Client(),store,'2024-01-02',['r01'])==first and store.writes==1
    store.record['artifacts'][0]['bytes']=8
    with pytest.raises(ValueError):m.registered_day_inventory(Client(),store,'2024-01-02',['r01'])


def test_resource_counters_distinguish_unavailable_io_from_zero(tmp_path,monkeypatch):
    monkeypatch.setattr(m,"observe_scope_resources",lambda:dict(scope=str(tmp_path)))
    (tmp_path/"cpu.stat").write_text("usage_usec 1200000\n")
    assert m.counters()==dict(cpu_seconds=1.2,rbytes=None,wbytes=None,io_status="unavailable")
    (tmp_path/"io.stat").write_text("8:0 rbytes=0 wbytes=123 rios=0 wios=1\n")
    assert m.counters()==dict(cpu_seconds=1.2,rbytes=0,wbytes=123,io_status="observed")


def test_continuation_writes_execution_proof_without_changing_original_identity(tmp_path,monkeypatch):
    import json
    from types import SimpleNamespace
    root=tmp_path/'bank';root.mkdir()
    resource=tmp_path/'resource.json';resource.write_text(json.dumps({'cpu':16}))
    columns=[f'f{i}' for i in range(344)];day='2026-06-30'
    old_code=dict(files=[dict(path='scripts/run_corrected344_factor_production.py',sha256='a'*64)])
    old_code['sha256']=m.content_hash(old_code['files'])
    new_code=dict(files=[dict(path='scripts/run_corrected344_factor_production.py',sha256='b'*64)])
    new_code['sha256']=m.content_hash(new_code['files'])
    scientific=dict(runtime_content_sha256='runtime',feature_manifest_sha256='scope',replay_parameter_binding={})
    original=dict(schema_version='corrected-344-production-run-v1',revision='old',canonical_dates=[day],
        priority_dates=[],performance_policy='record_only',model_columns=columns,resource_configs={'cpu':16},
        stock_keys_sha256={day:'stocks'},input_preflight_content_sha256='old',scientific_identity=scientific,
        business_code=old_code,selected_trial={'path':'sample','sha256':'c'*64})
    original_bytes=json.dumps(original).encode();(root/'run_identity.json').write_bytes(original_bytes)
    preflight=dict(revision='new',resource_config=m.file_identity(resource),dates=[day],stock_keys_sha256={day:'stocks'},
        runtime_content_sha256='runtime',replay_parameter_binding={},selected_version={'complete_process_sample':original['selected_trial']},
        storage_admission={'account_bytes':1},held_source_gap_dates={day:[{'code':'302132'}]})
    preflight['content_sha256']=m.content_hash(preflight)
    source=tmp_path/'input.json';source.write_text(json.dumps(preflight))
    monkeypatch.setattr(m,'revision',lambda _:None)
    monkeypatch.setattr(m,'selected_files',lambda:None)
    monkeypatch.setattr(m,'verify_preflight_files',lambda _:None)
    monkeypatch.setattr(m,'native_allocation_environment',lambda **_:None)
    monkeypatch.setattr(m,'PRODUCTION_BANK',str(root)+'/')
    monkeypatch.setattr(m,'load_corrected344_manifest',lambda:dict(content_sha256='scope',features=[{'model_column':v} for v in columns]))
    monkeypatch.setattr(m,'business_code_identity',lambda _, resources=None:new_code)
    monkeypatch.setattr(m,'object_publication_settings',lambda _:None)
    monkeypatch.setattr(m,'probe_write',lambda _:dict(available=True))
    monkeypatch.setattr(m,'Objects',lambda **_:None)
    monkeypatch.setattr(m,'register_attempts',lambda *a:['resume'])
    sample=dict(schema_version='szse-model328-complete-process-sample-v1',date=day,business_wall_seconds=388.,
        source='model328',role='optimized',fresh_process=True,complete_business_timing=True,
        business_correctness_passed=True,resource_passed=True,profile_instrumented=False,columns=columns,identity=original)
    monkeypatch.setattr(m,'read_reference',lambda _:sample)
    args=SimpleNamespace(expected_revision='new',input_preflight=source,resource_config=resource,
        output_root=root,hot_root=tmp_path/'hot',state_root=tmp_path/'state',attempt='resume')
    assert m.run(args)==2
    assert (root/'run_identity.json').read_bytes()==original_bytes
    record=json.loads((root/'attempts/resume/execution_identity.json').read_text())
    assert record['receipt_identity_sha256']==m.content_hash(original)
    assert record['execution_identity']['revision']=='new'
    assert json.loads((args.state_root/'progress.json').read_text(encoding='utf-8'))['status']=='held_source_gap'


@pytest.mark.parametrize('scope_version', [1, 2, 3])
def test_complete_process_reader_uses_the_corrected_scope(tmp_path,monkeypatch,scope_version):
    import json
    import build_szse_model328_performance_gate as gate
    guard=tmp_path/'guard.json';guard.write_text('{}')
    scope=gate.ROOT/f'因子/algobench/configs/open5m_corrected_344_scope_v{scope_version}.json'
    scope_sha=json.loads(scope.read_text(encoding='utf8'))['content_sha256']
    sample=dict(schema_version='szse-model328-complete-process-sample-v1',columns=[f'f{i}' for i in range(344)],
        identity={'scientific_identity':{'feature_manifest_sha256':scope_sha}},business_wall_seconds=388.,guard=dict(path=str(guard),sha256=m.sha256_file(guard)),
        output_root=str(tmp_path/'bank'),hot_root=str(tmp_path/'hot'),resource_history_sha256='history',
        date='2026-03-19',source_receipts={'old':'source'},merged_receipt_sha256='merged')
    path=tmp_path/'sample.json';path.write_text(json.dumps(sample))
    def selected(path):
        assert path==scope
        return {'corrected':True}
    monkeypatch.setattr(gate,'load_corrected344_manifest',selected)
    monkeypatch.setattr(gate,'load_feature_manifest',lambda _:pytest.fail('wrong scope'))
    monkeypatch.setattr(gate,'guard_business_acceptance',lambda *a:388.)
    seen=[]
    class Store:
        def __init__(self,root,hot,identity,manifest,**kwargs):self.root=Path(root);seen.append(manifest)
        def _hash(self,path):return 'history'
        def load(self,*a):return {'source_receipts':sample['source_receipts']}
        def receipt_hash(self,*a):return 'merged'
    monkeypatch.setattr(gate,'ReceiptStore',Store)
    assert gate.read_reference(dict(path=str(path),sha256=m.sha256_file(path)))==sample
    assert seen==[{'corrected':True}]


@pytest.mark.parametrize('page', [dict(rows=[{'key':'orphan'}],complete=True),
    dict(rows=[],children=['child/'],complete=True), dict(rows=[],complete=False)])
def test_new_v3_bank_rejects_native_objects_even_without_run_identity(page):
    from types import SimpleNamespace
    root=Path(m.PRODUCTION_BANK)
    with pytest.raises(ValueError,match='empty native'):
        m.require_empty_bank(SimpleNamespace(page=lambda *a,**k:page),root)


def test_fresh_attempt_registry_requires_no_external_bootstrap(tmp_path):
    class Store:
        root=Path(m.PRODUCTION_BANK);identity_hash='new-run';record=None
        def read_json(self,*a,**k):return self.record
        def write_json(self,path,value):self.record=copy.deepcopy(value)
    store=Store()
    assert m.register_attempts(store,tmp_path,'r01',fresh=True)==['r01']
    assert m.register_attempts(store,tmp_path,'r02')==['r01','r02']


def test_full_reconciliation_rechecks_immutable_daily_inventories(monkeypatch):
    snapshots={'2024-01-02':dict(bytes=11,objects=2),'2024-01-03':dict(bytes=17,objects=3)}
    calls=[]
    def inventory(objects,store,day,attempts):calls.append(day);return snapshots[day].copy()
    monkeypatch.setattr(m,'registered_day_inventory',inventory)
    assert m.reconcile_inventories(None,None,snapshots,['r01'])==dict(dates=2,bytes=28)
    assert calls==list(snapshots)
    expected=copy.deepcopy(snapshots);expected['2024-01-02']['bytes']+=1
    with pytest.raises(ValueError,match='full reconciliation'):
        m.reconcile_inventories(None,None,expected,['r01'])


def test_global_inventory_counts_months_and_attempt_proofs_once(monkeypatch):
    from types import SimpleNamespace
    root=Path(m.PRODUCTION_BANK)
    def measure(objects,bank,paths,optional,expected):
        assert bank==root and len(paths)==7 and len(optional)==2 and not expected
        assert root/'production_audits/2024-01.json' in paths
        return [dict(key=str(path),bytes=7) for path in paths]
    monkeypatch.setattr(m,'measure_registered_files',measure)
    assert m.global_inventory(None,SimpleNamespace(root=root),['r01'],{'2024-01','2024-02'})['bytes']==49


def test_progress_accounts_for_its_final_serialized_bytes():
    from algobench.ml.contracts import canonical_json_bytes
    progress={'retained_bytes':0,'global_inventory':{'bytes':10,'artifacts':[
        {'key':'bank/run_identity.json','bytes':123}, {'key':'bank/production_progress.json','bytes':0}]}}
    m.settle_progress_inventory(progress,daily_bytes=999)
    size=len(canonical_json_bytes(progress))+1
    assert progress['global_inventory']['artifacts'][-1]['bytes']==size
    assert progress['retained_bytes']==999+123+size
    progress['status']='complete'
    m.settle_progress_inventory(progress,daily_bytes=999)
    assert progress['global_inventory']['artifacts'][-1]['bytes']==len(canonical_json_bytes(progress))+1


@pytest.mark.parametrize('fail_forecast', [False, True])
def test_v3_resume_finishes_registered_source_gap_date_and_audits_each_day(tmp_path,monkeypatch,fail_forecast):
    import json
    from types import SimpleNamespace
    from algobench import formal_production_audit
    resource=tmp_path/'resources.json';resource.write_text('{}')
    days=['2026-06-29','2026-06-30'];selection={'complete_process_sample':{'sha256':'d'*64}}
    preflight=dict(revision='new',production_method='v3',resource_config=m.file_identity(resource),dates=days,
        stock_keys_sha256={day:'stocks' for day in days},runtime_content_sha256='runtime',
        replay_parameter_binding={},held_source_gap_dates={},registered_source_gap_dates={days[-1]:['302132']},
        selected_version=selection,storage_admission={'account_bytes':1})
    preflight['content_sha256']=m.content_hash(preflight)
    source=tmp_path/'preflight.json';source.write_text(json.dumps(preflight))
    args=SimpleNamespace(method='v3',expected_revision='new',input_preflight=source,resource_config=resource,
        output_root=tmp_path/'bank',hot_root=tmp_path/'hot',state_root=tmp_path/'state',attempt='r01')
    calls=[];saved={}
    class Store:
        def __init__(self,root,hot,identity,manifest,**kwargs):
            self.root=root;self.identity=identity;self.manifest=manifest;self.identity_hash='identity'
        def read_json(self,path,**kwargs):return self.identity if path=='run_identity.json' else None
        def write_json(self,path,value):saved[str(path)]=copy.deepcopy(value)
        def load(self,day,source):return {'completion_timing':{}}
    class Journal:
        def __init__(self,store):self.days={}
        def record(self,day):self.days[day]={};calls.append(('audit',day))
    monkeypatch.setattr(m,'ReceiptStore',Store)
    monkeypatch.setattr(formal_production_audit,'ProductionAuditJournal',Journal)
    monkeypatch.setattr(m,'revision',lambda _:None)
    monkeypatch.setattr(m,'selected_files',lambda:pytest.fail('legacy selection'))
    monkeypatch.setattr(m,'current_inputs',lambda _:None)
    monkeypatch.setattr(m,'current_selection',lambda *a:selection)
    monkeypatch.setattr(m,'verify_preflight_files',lambda _:None)
    monkeypatch.setattr(m,'native_allocation_environment',lambda **k:None)
    monkeypatch.setattr(m,'current_production_bank',lambda _:True)
    monkeypatch.setattr(m,'local_storage_checkpoint',lambda _:dict(control_bytes=0,hot_bytes=0))
    monkeypatch.setattr(m,'load_corrected344_manifest',lambda path:dict(content_sha256='scope',features=[{'model_column':'f1'}]))
    monkeypatch.setattr(m,'business_code_identity',lambda _, resources=None:{})
    monkeypatch.setattr(m,'object_publication_settings',lambda _:None)
    monkeypatch.setattr(m,'probe_write',lambda _:dict(available=True))
    monkeypatch.setattr(m,'Objects',lambda **k:SimpleNamespace(account=lambda:account(size=1)))
    monkeypatch.setattr(m,'register_attempts',lambda *a,**k:['r01'])
    monkeypatch.setattr(m,'finalize_accepted_day',lambda store,day:calls.append(('finalize',day)))
    monkeypatch.setattr(m,'registered_day_inventory',lambda objects,store,day,attempts:dict(bytes=7,objects=2))
    monkeypatch.setattr(m,'global_inventory',lambda *a:dict(bytes=3,objects=1))
    if fail_forecast:
        original_capacity=m.capacity
        def limited(account, **kwargs):
            if kwargs.get('completed')==2:
                raise ValueError('retained forecast exceeds sixty GB')
            return original_capacity(account,**kwargs)
        monkeypatch.setattr(m,'capacity',limited)
        with pytest.raises(ValueError,match='forecast exceeds'):
            m.run(args)
        result=saved['production_progress.json']
        assert result['status']=='failed' and result['error']=='retained forecast exceeds sixty GB'
        return
    assert m.run(args)==0
    result=saved['production_progress.json']
    assert result['status']=='complete' and result['accepted_dates']==days and result['retained_bytes']==17
    assert calls==[('finalize',days[0]),('audit',days[0]),('finalize',days[1]),('audit',days[1])]
    assert args.feature_manifest==m.CURRENT_METHOD_SCOPE and result['columns']==1


@pytest.mark.parametrize('method', ['v2', 'v3'])
def test_preparation_uses_z3_selection_for_current_execution_resources(tmp_path, monkeypatch, method):
    import json
    from types import SimpleNamespace
    resource = tmp_path/'resources.json';resource.write_text('{}')
    runtime = tmp_path/'runtime.json'
    runtime.write_text(json.dumps({'structural_calibration':{'dates':['2024-01-02'], 'daily_replay_receipts':{}}}))
    seed = dict(status='accepted', fixed_inputs={'runtime':{'path':str(runtime), 'file_sha256':'changed'}},
        replay_parameter_binding={}, config={'path':'config'})
    seed['content_sha256'] = m.content_hash(seed)
    path = tmp_path/'seed.json';path.write_text(json.dumps(seed))
    args = SimpleNamespace(method=method, expected_revision='revision', accepted_preflight=path, resource_config=resource)
    monkeypatch.setattr(m,'revision',lambda _:None)
    monkeypatch.setattr(m,'selected_files',lambda:{})
    monkeypatch.setattr(m,'verify_preflight_files',lambda _:None)
    monkeypatch.setattr(m,'resource_settings',lambda _:None)
    monkeypatch.setattr(m,'native_allocation_environment',lambda **k:None)
    monkeypatch.setattr(m,'current_replay_parameter_binding',lambda _: {})
    monkeypatch.setattr(m,'load_config',lambda _:None)
    monkeypatch.setattr(m,'load_formal_dates',lambda *a,**k:['2024-01-02'])
    monkeypatch.setattr(m,'load_formal_universe',lambda *a:None)
    monkeypatch.setattr(m,'coverage',lambda *a:{})
    monkeypatch.setattr(m,'source_gap_dates',lambda _, runtime=None: {})
    def current_inputs(_):
        raise ValueError('matched T1 validation reached')
    monkeypatch.setattr(m,'current_inputs',current_inputs)
    expected = 'matched T1 validation reached' if method=='v3' else 'selected runtime and resource files'
    with pytest.raises(ValueError,match=expected):
        m.prepare(args)


def test_current_selection_binds_full_execution_resource_configuration(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    resource = tmp_path/'resources.json'
    config = {'production_pair_sharding':{'enabled':True, 'max_shards':3}}
    resource.write_text(json.dumps(config))
    seed = dict(runtime_content_sha256='runtime', replay_parameter_binding={})
    sample = dict(date='2026-03-19',schema_version='szse-model328-complete-process-sample-v1',
        source='model328',role='optimized',business_correctness_passed=True,resource_passed=True,
        fresh_process=True,complete_business_timing=True,profile_instrumented=False,
        identity=dict(scientific_identity=dict(runtime_content_sha256='runtime',
            feature_manifest_sha256='scope',replay_parameter_binding={}),business_code={'sha256':'code'},
            resource_configs=config),columns=['f1'],business_wall_seconds=100.)
    monkeypatch.setattr(m,'object_publication_settings',lambda _:SimpleNamespace(read_json=lambda *a,**k:(sample,'a'*64)))
    monkeypatch.setattr(m,'business_code_identity',lambda _, resources=None:{'sha256':'code'})
    monkeypatch.setattr(m,'load_corrected344_manifest',lambda _:dict(content_sha256='scope',features=[{'model_column':'f1'}]))
    args = SimpleNamespace(complete_process_sample='sample',expected_sample_sha256='a'*64,resource_config=resource)
    assert m.current_selection(args,seed)['business_seconds']==100.
    monkeypatch.setattr(m,'business_code_identity',lambda _, resources=None:{'sha256':'candidate'})
    with pytest.raises(ValueError,match='Z3-D acceptance differs'):
        m.current_selection(args,seed)
    assert m.current_selection(args,seed,expected_business_code={'sha256':'code'})['business_seconds']==100.
    resource.write_text(json.dumps({'production_pair_sharding':{'enabled':False,'max_shards':3}}))
    with pytest.raises(ValueError,match='Z3-D acceptance differs'):
        m.current_selection(args,seed,expected_business_code={'sha256':'code'})


@pytest.mark.parametrize('observed,declared,expected', [(100, 150, 150), (200, 150, 200)])
def test_account_admission_keeps_conservative_evidence_and_newer_observation(tmp_path, observed, declared, expected):
    import json
    from types import SimpleNamespace
    evidence = dict(schema_version='sirui-account-admission-baseline-v1', account='wangly',
        quota_bytes=500_000_000_000, conservative_bytes=declared)
    evidence['content_sha256'] = m.content_hash(evidence)
    path = tmp_path / 'account-baseline.json'
    path.write_text(json.dumps(evidence))
    baseline, identity = m.admission_baseline(SimpleNamespace(account_baseline=path), account(size=observed))
    assert baseline == expected
    assert identity == m.file_identity(path)
    assert m.admission_baseline(SimpleNamespace(), account(size=observed)) == (observed, None)


@pytest.mark.parametrize('change', [dict(account='wenjie'), dict(quota_bytes=1),
    dict(conservative_bytes=-1), dict(conservative_bytes=True), dict(conservative_bytes=1.5)])
def test_account_admission_rejects_incompatible_evidence(tmp_path, change):
    import json
    from types import SimpleNamespace
    evidence = dict(schema_version='sirui-account-admission-baseline-v1', account='wangly',
        quota_bytes=500_000_000_000, conservative_bytes=100)
    evidence.update(change)
    evidence['content_sha256'] = m.content_hash(evidence)
    path = tmp_path / 'account-baseline.json'
    path.write_text(json.dumps(evidence))
    with pytest.raises(ValueError, match='baseline evidence'):
        m.admission_baseline(SimpleNamespace(account_baseline=path), account(size=100))



def test_v3_source_gap_dates_follow_frozen_strictly_validated_zero_gap_runtime():
    receipts = {'2026-06-30': {'data_source_gap_stock_days': 0}}
    runtime = {'structural_calibration': {'data_source_gap_stock_days': 0,
        'registered_source_gap_strict_validations': [{'date': '2026-06-30', 'code': '302132', 'status': 'passed'}]}}
    assert m.source_gap_dates(receipts, runtime=runtime) == {}
    with pytest.raises(ValueError, match='full-period'):
        m.source_gap_dates(receipts, runtime={'structural_calibration': {'data_source_gap_stock_days': 1}})
    with pytest.raises(ValueError, match='daily'):
        m.source_gap_dates({'2026-06-30': {'data_source_gap_stock_days': 1}}, runtime=runtime)
    with pytest.raises(ValueError, match='boundary'):
        m.source_gap_dates(receipts)


def compatibility_case(tmp_path):
    import json
    from types import SimpleNamespace
    original = dict(sha256='1'*64, files=[{'path': 'scripts/run_corrected344_factor_production.py', 'sha256': 'a'*64},
        {'path': 'factor.py', 'sha256': 'b'*64}])
    target = copy.deepcopy(original)
    target['sha256'] = '2'*64
    target['files'][0]['sha256'] = 'c'*64
    evidence = dict(schema_version='corrected344-control-entry-compatibility-v1', source_sample_sha256='3'*64,
        source_business_code_sha256=original['sha256'], target_business_code_sha256=target['sha256'],
        allowed_control_files=['scripts/run_corrected344_factor_production.py'])
    evidence['content_sha256'] = m.content_hash(evidence)
    path = tmp_path / 'compatibility.json'
    path.write_text(json.dumps(evidence))
    return SimpleNamespace(selected_execution_compatibility=path), original, target, evidence


def test_control_entry_compatibility_preserves_original_sample_and_exact_scientific_files(tmp_path):
    args, original, target, evidence = compatibility_case(tmp_path)
    before = copy.deepcopy(original)
    proof = m.selected_code_compatibility(args, original, target, '3'*64)
    assert proof['source_sample_sha256'] == evidence['source_sample_sha256']
    assert proof['declaration'] == m.file_identity(args.selected_execution_compatibility)
    assert original == before
    assert m.selected_code_compatibility(args, original, original, '3'*64) is None


@pytest.mark.parametrize('fault', ['factor', 'added', 'backend', 'sample', 'missing'])
def test_control_entry_compatibility_rejects_scientific_or_unbound_changes(tmp_path, fault):
    from types import SimpleNamespace
    args, original, target, evidence = compatibility_case(tmp_path)
    digest = '3'*64
    if fault == 'factor': target['files'][1]['sha256'] = 'd'*64
    elif fault == 'added': target['files'].append({'path': 'new.py', 'sha256': 'd'*64})
    elif fault == 'backend': target['native_pair_engine'] = {'enabled': True}
    elif fault == 'sample': digest = '4'*64
    else: args = SimpleNamespace()
    with pytest.raises(ValueError):
        m.selected_code_compatibility(args, original, target, digest)


@pytest.mark.parametrize('fault', [None, 'factor', 'source', 'missing', 'unbound', 'payload'])
def test_detail_inventory_migration_preserves_original_sources_and_factor_bytes(monkeypatch, fault):
    from types import SimpleNamespace
    from algobench import formal_accepted_detail_retention as policy
    root=Path(m.PRODUCTION_BANK);day='2024-01-02';prefix=root.relative_to('/home/wangly/hdd-store').as_posix()+'/'
    rows=[dict(key=prefix+name,bytes=100,etag='original') for name in ('manifest','telemetry','factor')]
    original=dict(schema_version='corrected344-registered-artifact-inventory-v2',date=day,
        run_identity_sha256='identity',source_receipts={'old':'frozen'},artifacts=copy.deepcopy(rows),
        registered_attempts=['r01'],optional_absent=[])
    updated=copy.deepcopy(original)
    certificates={}
    for row,kind in zip(updated['artifacts'][:2], ('manifest','telemetry')):
        row.update(bytes=10,etag='summary')
        certificates['/home/wangly/hdd-store/'+row['key']]=dict(category=kind,storage='s3',original_bytes=100,
            summary_bytes=10,summary_sha256='summary-sha')
    saved={}
    store=SimpleNamespace(root=root,identity_hash='identity',
        publisher=SimpleNamespace(read_json=lambda *a,**k:(original,'original-file-sha')),
        read_json=lambda *a,**k:None,write_json=lambda path,value:saved.update({str(path):value}))
    client=SimpleNamespace(head=lambda key:{'key':key},hash=lambda identity:'summary-sha')
    monkeypatch.setattr(policy,'record',lambda path:certificates.get(path))
    if fault=='factor':updated['artifacts'][-1]['etag']='changed'
    elif fault=='source':updated['source_receipts']={}
    elif fault=='missing':updated['artifacts'].pop()
    elif fault=='unbound':certificates.clear()
    elif fault=='payload':client.hash=lambda identity:'tampered'
    if fault:
        with pytest.raises(ValueError):m.detail_inventory_migration(client,store,day,original,updated)
        assert not saved
    else:
        m.detail_inventory_migration(client,store,day,original,updated)
        proof=next(iter(saved.values()))
        assert proof['original_inventory_sha256']=='original-file-sha'
        assert proof['current_artifacts_sha256']==m.content_hash(updated['artifacts'])
        assert original['artifacts'][-1]==updated['artifacts'][-1]
