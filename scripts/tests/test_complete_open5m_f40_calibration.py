from copy import deepcopy
import hashlib
from pathlib import Path

import pytest

from complete_open5m_f40_calibration import complete_bundle, CORE_GROUPS, publish_control, write_measurement, owned_entries, inventory_run, admitted_inventory
from cleanup_wangly_s3 import StorageError
from calibrate_open5m_f40_stages import _canonical
from algobench.formal_calibration_scope import FULL_DATES_SHA256, CORRECTED344_GROUPS


def inputs():
    root = Path(__file__).resolve().parents[2]
    dates = (root/'因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt').read_text().splitlines()
    core = dict(dates=dates, schema_version='open5m-structural-calibration-corrected-344-core-bundle-v1',
        calibration_status='complete', business_revision='source-revision',
        parameter_groups={n: dict(values={'preserved': n}, sample_quality={'count': 601}) for n in CORE_GROUPS})
    staged = dict(business_revision='execution-revision', dates=dates, selected_dates_sha256=FULL_DATES_SHA256,
        parameters=dict(f40_episode_wall_seconds=0.2, f40_episode_event_gap=11,
            f40_search_wall_seconds=1.1, f40_search_event_gap=27, f40_price_upper_ticks=4, lambda40=0.03),
        theta40_L=2., rounds=[dict(round=1, theta40_L_output=2.)],
        stages=[dict(stage=s, daily_receipt_hashes={d:'a'*64 for d in dates})
            for s in ['episode','anchor','cost','match_1']])
    staged['content_sha256'] = hashlib.sha256(_canonical(staged)).hexdigest()
    return core, staged


def build(core, staged):
    return complete_bundle(core, staged, revision='execution-revision', core_path='/source/core.json',
        core_sha256='b'*64, staged_path='/output/f40_stages.json', science={'identity': 'f40-execution'})


def test_completed_bundle_keeps_core_values_and_source_identity():
    core, staged = inputs()
    original = deepcopy(core)
    result = build(core, staged)
    assert core == original
    assert tuple(result['parameter_groups']) == CORRECTED344_GROUPS
    assert all(result['parameter_groups'][n] == original['parameter_groups'][n] for n in CORE_GROUPS)
    assert result['frozen_core_source']['business_revision'] == 'source-revision'
    assert result['f40_execution_scientific_code'] == {'identity': 'f40-execution'}
    assert result['parameter_groups']['lambda40']['values'] == {'lambda40': 0.03}


def test_final_publication_preserves_the_actual_stage_producer():
    core, staged = inputs()
    result = complete_bundle(core,staged,revision='publication-revision',producer_revision='execution-revision',
        core_path='/source/core.json',core_sha256='b'*64,staged_path='/output/f40_stages.json',science={})
    assert result['business_revision']=='publication-revision'
    assert result['numerical_kernel_revision']=='execution-revision'
    assert staged['business_revision']=='execution-revision'


@pytest.mark.parametrize('corrupt',[None,'support','receipt','source'])
def test_completed_stage_readback_requires_signed_payloads_without_computation(tmp_path,monkeypatch,corrupt):
    import json
    import numpy as np
    import complete_open5m_f40_calibration as entry
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    from dataclasses import asdict
    day='2026-06-30';source=tmp_path/'source';root=tmp_path/'output'
    source_path=source/'daily_supports'/('date='+day)/'f40_sources.json'
    source_path.parent.mkdir(parents=True)
    facts=dict(date=day,universe_hash='universe',sources=[],no_evidence_codes=[],calibration_identity={})
    source_path.write_text(json.dumps(facts))
    parameters=StructuralCalibrationParameters()
    staged=dict(dates=[day],stages=[],source_manifest_sha256_by_date={day:entry.stages.file_sha256(source_path)})
    for stage in entry.STAGES:
        directory=root/'f40_stages'/stage/('date='+day);directory.mkdir(parents=True)
        np.savez(directory/'supports.npz',x_values=np.array([1.]),x_weights=np.array([1.]))
        (directory/'stock_audit.jsonl').write_text(json.dumps(dict(code='000001'))+'\n')
        identity=dict(schema_version=entry.stages.STAGE_SCHEMA,stage=stage,
            facts_sha256=hashlib.sha256(_canonical(facts)).hexdigest(),parameters=entry.stages.stage_parameters(stage,parameters))
        receipt=dict(**identity,identity_sha256=hashlib.sha256(_canonical(identity)).hexdigest(),
            eligible={'x':1},completed_stocks=1,support_sha256=entry.stages.file_sha256(directory/'supports.npz'),
            audit_sha256=entry.stages.file_sha256(directory/'stock_audit.jsonl'))
        (directory/'receipt.json').write_text(json.dumps(receipt))
        staged['stages'].append(dict(stage=stage,input_parameters=asdict(parameters),
            daily_receipt_hashes={day:hashlib.sha256(_canonical(receipt)).hexdigest()}))
    def compute(**kwargs):raise AssertionError('completed-stage verification cannot compute')
    monkeypatch.setattr(entry.stages,'_day_stage',compute)
    if corrupt=='support':
        np.savez(directory/'supports.npz',x_values=np.array([2.]),x_weights=np.array([1.]))
    if corrupt=='receipt':(directory/'receipt.json').write_text('{}')
    if corrupt=='source':source_path.write_text('{}')
    if corrupt:
        with pytest.raises(ValueError):entry.verify_completed_stages(root,source,staged,tmp_path/'progress.json')
    else:
        assert entry.verify_completed_stages(root,source,staged,tmp_path/'progress.json')=={s:1 for s in entry.STAGES}


def test_repeated_finalization_uses_the_original_capacity_control(tmp_path):
    import json
    from complete_open5m_f40_calibration import completed_output_bound
    path=tmp_path/'producer/daily_measurements/match_1/2026-06-30.json';path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(stage='match_1',date='2026-06-30',execution_revision='calculation',
        persistent_reread_passed=True,output_bytes_with_control_reserve=123)))
    identity=dict(resource_control_execution_id='finalization',
        completed_stage_reuse=dict(capacity_control_execution_id='producer'))
    assert completed_output_bound(tmp_path,identity,dict(dates=['2026-06-30'],business_revision='calculation'))==123


def test_completed_numerical_identity_allows_only_publication_io_changes():
    from complete_open5m_f40_calibration import completed_numerical_identity
    prior=dict(schema_version='identity',files={'numerical.py':'original','scripts/build_open5m_runtime_parameters.py':'old'})
    prior['content_sha256']=hashlib.sha256(_canonical(prior)).hexdigest()
    current=deepcopy(prior);current['files']['scripts/build_open5m_runtime_parameters.py']='new'
    identity=dict(f40_execution_scientific_code_sha256=prior['content_sha256'])
    assert completed_numerical_identity(current,{'f40_execution_scientific_code':prior},identity)==prior
    current['files']['numerical.py']='changed'
    with pytest.raises(ValueError,match='numerical files changed'):
        completed_numerical_identity(current,{'f40_execution_scientific_code':prior},identity)


@pytest.mark.parametrize('change', ['dates','stage','round','receipt','hash'])
def test_incomplete_or_modified_stages_cannot_be_published(change):
    core, staged = inputs()
    if change == 'dates': staged['dates'] = staged['dates'][:-1]
    if change == 'stage': staged['stages'].pop()
    if change == 'round': staged['rounds'].append(dict(round=2))
    if change == 'receipt': staged['stages'][0]['daily_receipt_hashes'].pop(core['dates'][0])
    if change != 'hash':
        staged['content_sha256'] = hashlib.sha256(_canonical({k:v for k,v in staged.items() if k!='content_sha256'})).hexdigest()
    else: staged['theta40_L'] = 3.
    with pytest.raises(ValueError):
        build(core, staged)


def test_resource_measurement_is_durable_without_object_upload(tmp_path, monkeypatch):
    import calibrate_open5m_f40_stages as stages
    def unavailable(*args, **kwargs):raise StorageError(0,'TimeoutError')
    monkeypatch.setattr(stages,'_publish_stage_record',unavailable)
    path=tmp_path/'control.json'
    row=dict(stage='match_1',date='2024-08-26',wall_seconds=1.,reused_stage_result=True,
        persistent_reread_passed=True,slowest_stocks=[dict(code='000001',matches=3,large_detail=['unused']*1000)])
    assert write_measurement(path,row)==path.stat().st_size
    import json
    actual=json.loads(path.read_text())
    assert actual['persistent_reread_passed'] is True
    assert actual['reused_stage_result'] is True
    assert actual['slowest_stocks']==[dict(code='000001',matches=3)]


def test_acknowledgement_timeout_accepts_only_matching_persisted_control():
    calls=[];record={'complete':True}
    def publish(path,value):calls.append(value);raise StorageError(0,'TimeoutError')
    assert publish_control(Path('record.json'),record,publisher=publish,reader=lambda *a,**k:record)
    assert calls==[record]


def test_control_timeout_has_one_bounded_retry():
    calls=[]
    def publish(path,value):calls.append(value);raise StorageError(0,'TimeoutError')
    with pytest.raises(StorageError):
        publish_control(Path('record.json'),{'complete':True},publisher=publish,reader=lambda *a,**k:None)
    assert len(calls)==2


def test_quota_failure_is_not_retried():
    calls=[]
    def publish(path,value):calls.append(value);raise StorageError(403,'XMinioAdminBucketQuotaExceeded')
    with pytest.raises(StorageError):
        publish_control(Path('record.json'),{'complete':True},publisher=publish)
    assert len(calls)==1


def test_inventory_reads_root_with_delimiter_and_bounded_pages(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import complete_open5m_f40_calibration as entry
    calls=[]
    def page(prefix,**kwargs):
        calls.append(kwargs)
        assert kwargs['limit']==250 and kwargs['delimiter']=='/'
        return dict(rows=[dict(key=prefix+'identity.json',bytes=7)],children=[prefix+'f40_stages/'],complete=True)
    reader=SimpleNamespace(key=lambda path:'owned/'+path.name,objects=SimpleNamespace(page=page))
    publication=SimpleNamespace(native_control_reads=True,_native_reader=lambda:reader)
    monkeypatch.setattr(entry.ObjectPublication,'for_path',lambda path:publication)
    assert sum(owned_entries(tmp_path,recursive=False,allowed_children={'f40_stages'}).values())==7
    assert len(calls)==1


def test_leaf_inventory_keeps_all_registered_payload_bytes(tmp_path):
    files={'identity.json':b'a','f40_stages/episode/date=2024-01-02/supports.npz':b'bb',
        'f40_episode_cache/date=2024-01-02/hash/episodes.tar':b'ccc',
        'daily_measurements/episode/2024-01-02.json':b'dddd','cache_retirement/receipt.json':b'eeeee'}
    for name,raw in files.items():
        path=tmp_path/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw)
    assert sum(inventory_run(tmp_path,['2024-01-02']).values())==15


def test_inventory_never_lists_broad_stage_or_date_parents(tmp_path,monkeypatch):
    import complete_open5m_f40_calibration as entry
    broad={tmp_path/'f40_stages',tmp_path/'f40_episode_cache',tmp_path/'daily_measurements',
        *(tmp_path/'f40_stages'/stage for stage in entry.STAGES),
        *(tmp_path/'daily_measurements'/stage for stage in entry.STAGES)}
    calls=[]
    def leaf(path,**kwargs):
        assert path not in broad
        calls.append(path)
        return {}
    monkeypatch.setattr(entry,'owned_entries',leaf)
    monkeypatch.setattr(entry,'known_file_entry',lambda path:{})
    entry.inventory_run(tmp_path,['2024-01-02'])
    assert tmp_path/'f40_stages/episode/date=2024-01-02' in calls


def test_inventory_admission_keeps_root_source_and_prior_execution_bound():
    prior={'revision':'original'};science={'content_sha256':'science'};root=Path('/owned/calibration')
    document=dict(schema='f40-known-output-inventory-admission-v1',passed=True,guard_exit_code=0,
        root=str(root),core_sha256='core',dates_sha256=FULL_DATES_SHA256,
        prior_identity_sha256=hashlib.sha256(_canonical(prior)).hexdigest(),scientific_code_sha256='science',bytes=123)
    sha=hashlib.sha256(_canonical(document)).hexdigest()
    assert admitted_inventory(document,sha,root=root,core_sha256='core',prior_identity=prior,science=science)==123
    with pytest.raises(ValueError,match='admission differs'):
        admitted_inventory(document,sha,root=Path('/other'),core_sha256='core',prior_identity=prior,science=science)
    changed={**document,'bytes':1}
    with pytest.raises(ValueError,match='admission differs'):
        admitted_inventory(changed,sha,root=root,core_sha256='core',prior_identity=prior,science=science)


def test_full_entry_writes_durable_measurement_after_source_receipt_validation(tmp_path,monkeypatch):
    import json
    from types import SimpleNamespace
    import complete_open5m_f40_calibration as entry
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    source=tmp_path/'source';source.mkdir()
    output=tmp_path/'output'
    home=tmp_path/'home';home.mkdir()
    control_root=home/'.local/state/sirui/f40-full-period-20261024'
    dates=inputs()[0]['dates']
    core=dict(dates=dates,business_revision='source-revision',daily_manifest_sha256='manifest',
        kernel_source={'sha256':'kernel'},scientific_code={'content_sha256':'science'})
    (source/'FROZEN_STRUCTURAL_CORE_BUNDLE.json').write_text(json.dumps(core))
    (source/'STRUCTURAL_COLLECTION_COMPLETE.json').write_text(json.dumps(dict(status='complete',
        bundle_sha256='core',acceptance=dict(passed=True,manifest_sha256='manifest'))))
    (source/'daily_supports').mkdir()
    (source/'daily_supports/manifest.json').write_text(json.dumps(dict(files=[dict(date=d,
        receipt_sha256='receipt') for d in dates])))
    def digest(path,**kwargs):
        return {'FROZEN_STRUCTURAL_CORE_BUNDLE.json':'core','manifest.json':'manifest','receipt.json':'receipt'}.get(path.name,'bound')
    monkeypatch.setattr(entry.Path,'home',lambda:home)
    monkeypatch.setattr(entry.subprocess,'check_output',lambda *a,**k:'execution-revision\n')
    monkeypatch.setattr(entry.stages,'file_sha256',digest)
    monkeypatch.setattr(entry,'validate_replay_receipts',lambda core:None)
    monkeypatch.setattr(entry,'load_calibration_kernels',lambda path:(StructuralCalibrationParameters(),{'sha256':'kernel'}))
    monkeypatch.setattr(entry,'scientific_code_identity',lambda:{'content_sha256':'science'})
    monkeypatch.setattr(entry.stages,'_read_stage_record',lambda *a,**k:None)
    monkeypatch.setattr(entry,'publish_control',lambda *a,**k:None)
    monkeypatch.setattr(entry,'inventory_run',lambda *a,**k:{})
    monkeypatch.setattr(entry,'scope_path',lambda:tmp_path)
    monkeypatch.setattr(entry,'_read_cgroup_resource_snapshot',lambda scope:{})
    monkeypatch.setattr(entry,'_resource_usage_delta',lambda *a:dict(wall_seconds=1.,average_effective_cores=1.,memory_current_end_bytes=1))
    monkeypatch.setattr(entry,'verify_day_output',lambda *a:[])
    monkeypatch.setattr(entry.stages,'_day_stage',lambda **k:({},dict(completed_stocks=1,counts={},eligible={})))
    class MeasurementReached(Exception):pass
    def calibrate(**kwargs):
        entry.stages._day_stage(root=output,day=dates[0],stage='episode')
        raise MeasurementReached()
    monkeypatch.setattr(entry.stages,'calibrate_f40_stages',calibrate)
    args=SimpleNamespace(expected_revision='execution-revision',control_root=control_root,
        max_control_bytes=50*1024**2,source_root=source,output_root=output,core_sha256='core',
        kernel_bundle=tmp_path/'kernel.json',max_output_bytes=140*1024**3,
        inventory_admission=None,inventory_admission_sha256=None,progress_path=tmp_path/'progress.json')
    with pytest.raises(MeasurementReached):
        entry.run(args)
    records=list(control_root.rglob('*.json'))
    assert len(records)==1
    assert json.loads(records[0].read_text())['stage']=='episode'
