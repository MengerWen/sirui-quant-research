import pytest
import hashlib
import json
from types import SimpleNamespace

import benchmark_open5m_calibration_v7 as benchmark
from benchmark_open5m_calibration_v7 import DATES, parse_args, structural_profiles, reference_manifest, completed_reference


def arguments(tmp_path):
    names = ('config', 'kernel-bundle', 'dates-file', 'output-root', 'hot-root', 'formal-seed-root')
    args = [part for name in names for part in ('--'+name, str(tmp_path/name))]
    return args + ['--expected-revision', 'a'*40, '--expected-dates-sha256', 'b'*64]


def test_default_admission_requires_both_complete_dates(tmp_path):
    args = parse_args(arguments(tmp_path))
    assert tuple(args.benchmark_dates) == DATES
    assert args.action_mode == 'batch'
    assert structural_profiles(args.action_mode) == (('4-batch', 4, False), ('8-batch', 8, False), ('16-batch', 16, False))


def test_authorized_pressure_date_can_resume_independently(tmp_path):
    assert parse_args(arguments(tmp_path)+['--benchmark-dates', '2024-12-30']).benchmark_dates == ['2024-12-30']


@pytest.mark.parametrize('dates', [('2024-01-02',), ('2024-12-30', '2024-12-30')])
def test_invalid_admission_date_inventory_is_rejected(tmp_path, dates):
    with pytest.raises(SystemExit):
        parse_args(arguments(tmp_path)+['--benchmark-dates', *dates])


def test_reference_manifest_requires_pinned_content(tmp_path):
    path=tmp_path/'reference.json'
    path.write_text(json.dumps(dict(schema_version='structural-v7-complete-reference-manifest-v1',dates={})))
    args=SimpleNamespace(reference_manifest=path,expected_reference_manifest_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    assert reference_manifest(args)['sha256']==args.expected_reference_manifest_sha256
    path.write_text(path.read_text()+' ')
    with pytest.raises(ValueError,match='manifest SHA-256'):
        reference_manifest(args)


@pytest.fixture
def complete_reference(tmp_path,monkeypatch):
    import compare_open5m_structural_observations as comparison
    day='2024-12-30'
    root=tmp_path/'day';root.mkdir()
    receipt=root/'receipt.json';receipt.write_text(json.dumps(dict(pack_sha256='e'*64)))
    profile=dict(execution_settings=dict(bbo_whole_day_actions=False,compute_workers=4,streaming_compute_workers_after_extraction=4),resources=dict(wall_seconds=10))
    result_path=tmp_path/'result.json'
    result=dict(revision='a'*40,scientific_code_sha256='b'*64,kernel_sha256='c'*64,
        measurements={day:dict(profiles={'4-batch':profile})})
    result_path.write_text(json.dumps(result))
    entry=dict(admission_result=str(result_path),result_sha256=hashlib.sha256(result_path.read_bytes()).hexdigest(),
        day_root=str(root),receipt_sha256=hashlib.sha256(receipt.read_bytes()).hexdigest(),pack_sha256='e'*64)
    reference=dict(document=dict(dates={day:entry},scientific_code_sha256='b'*64,kernel_sha256='c'*64),sha256='d'*64)
    calls=[]
    def validate(pack,receipt_path,**kwargs):
        calls.append(kwargs)
        return {}
    monkeypatch.setattr(benchmark.daily,'load_reusable_day_pack',validate)
    monkeypatch.setattr(comparison,'observation_identity',lambda path:dict(date=day))
    kwargs=dict(day=day,identity=dict(business_revision='a'*40),scientific_code_sha256='b'*64,kernel_sha256='c'*64)
    return reference,kwargs,result,result_path,entry,calls


def test_complete_reference_reuses_only_validated_statistical_package(complete_reference):
    reference,kwargs,result,path,entry,calls=complete_reference
    root,profile=completed_reference(reference,**kwargs)
    assert str(root)==entry['day_root'] and profile['reused']
    assert profile['reference_result_sha256']==entry['result_sha256']
    assert calls==[dict(expected_identity=kwargs['identity'],materialize=False)]


@pytest.mark.parametrize('field', ['revision','scientific_code_sha256','kernel_sha256'])
def test_complete_reference_rejects_different_scientific_dependencies(complete_reference,field):
    reference,kwargs,result,path,entry,calls=complete_reference
    result[field]='changed'
    path.write_text(json.dumps(result));entry['result_sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError,match='scientific dependencies'):
        completed_reference(reference,**kwargs)
    assert calls==[]


def test_complete_reference_rejects_modified_result(complete_reference):
    reference,kwargs,result,path,entry,calls=complete_reference
    path.write_text(path.read_text()+' ')
    with pytest.raises(ValueError,match='result SHA-256'):
        completed_reference(reference,**kwargs)


def test_complete_reference_rejects_modified_receipt(complete_reference):
    reference,kwargs,result,path,entry,calls=complete_reference
    (path.parent/'day/receipt.json').write_text('{"changed":true}')
    with pytest.raises(ValueError,match='receipt SHA-256'):
        completed_reference(reference,**kwargs)


def test_complete_reference_requires_four_worker_batch_settings(complete_reference):
    reference,kwargs,result,path,entry,calls=complete_reference
    result['measurements'][kwargs['day']]['profiles']['4-batch']['execution_settings']['bbo_whole_day_actions']=True
    path.write_text(json.dumps(result));entry['result_sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError,match='four-worker batch'):
        completed_reference(reference,**kwargs)


def test_complete_reference_rejects_a_different_declared_package(complete_reference):
    reference,kwargs,result,path,entry,calls=complete_reference
    entry['pack_sha256']='f'*64
    with pytest.raises(ValueError,match='declared pack SHA-256'):
        completed_reference(reference,**kwargs)
