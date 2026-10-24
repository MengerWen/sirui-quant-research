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
        def read_json(self,*a,**k):return self.record
        def write_json(self,path,value):self.record=copy.deepcopy(value);self.writes+=1
    store=Store();store.root=root
    monkeypatch.setattr(m,'registered_day_paths',lambda *a:({root/'a'},set(),{}))
    class Client:
        def head(self,key):return dict(bytes=11 if key.endswith('/inventory.json') else 7,uid='1007',mode=str(0o100644))
    first=m.registered_day_inventory(Client(),store,'2024-01-02',['r01'])
    assert first['bytes']==18 and first['objects']==2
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
    monkeypatch.setattr(m,'business_code_identity',lambda _:new_code)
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
    assert json.loads((args.state_root/'progress.json').read_text())['status']=='held_source_gap'


def test_complete_process_reader_uses_the_corrected_scope(tmp_path,monkeypatch):
    import json
    import build_szse_model328_performance_gate as gate
    guard=tmp_path/'guard.json';guard.write_text('{}')
    sample=dict(schema_version='szse-model328-complete-process-sample-v1',columns=[f'f{i}' for i in range(344)],
        identity={},business_wall_seconds=388.,guard=dict(path=str(guard),sha256=m.sha256_file(guard)),
        output_root=str(tmp_path/'bank'),hot_root=str(tmp_path/'hot'),resource_history_sha256='history',
        date='2026-03-19',source_receipts={'old':'source'},merged_receipt_sha256='merged')
    path=tmp_path/'sample.json';path.write_text(json.dumps(sample))
    monkeypatch.setattr(gate,'load_corrected344_manifest',lambda:{'corrected':True})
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
