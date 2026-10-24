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


def test_daily_inventory_counts_all_sources_and_binds_page_prefixes():
    class Client:
        calls=[]
        def page(self,prefix,token=None,limit=1000):
            assert limit==4
            self.calls.append((prefix,token))
            return dict(rows=[dict(bytes=7)],complete=True,next_token=None)
    client=Client()
    result=m.day_inventory(client,Path(m.PRODUCTION_BANK),"2024-01-02","r01")
    assert result==dict(bytes=70,objects=10)
    assert len({prefix for prefix,token in client.calls})==10
    assert all("2024-01-02" in prefix and token is None for prefix,token in client.calls)


def test_daily_inventory_fails_before_unbounded_listing():
    class Client:
        calls=0
        def page(self,prefix,token=None,limit=1000):
            assert limit==4
            self.calls+=1
            return dict(rows=[],complete=False,next_token="next")
    client=Client()
    with pytest.raises(ValueError):m.day_inventory(client,Path(m.PRODUCTION_BANK),"2024-01-02","r01")
    assert client.calls==20


def test_small_object_pages_preserve_the_final_page_and_byte_total():
    class Client:
        calls=[]
        def page(self,prefix,token=None,limit=1000):
            assert limit==4
            self.calls.append((prefix,token))
            if token is None:
                return dict(rows=[dict(bytes=7)]*4,complete=False,next_token='page2')
            assert token=='page2'
            return dict(rows=[dict(bytes=11)],complete=True,next_token=None)
    client=Client()
    assert m.day_inventory(client,Path(m.PRODUCTION_BANK),'2024-01-02','r01')==dict(bytes=390,objects=50)
    assert len(client.calls)==20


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
