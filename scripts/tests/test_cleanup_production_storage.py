import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import cleanup_production_storage as job
from test_large_s3_artifact_retention import production_log, registry


def setup_batch(tmp_path, registry, monkeypatch):
    key,raw,objects,value=production_log(registry)
    del objects.body[key+'.gz']
    plan=dict(batch='logs',revision='a'*40,targets=[objects.head(key)],preserved=[],z5_gate=None)
    control=tmp_path/'control';hot=tmp_path/'hot';control.mkdir();hot.mkdir()
    monkeypatch.setenv('SIRUI_F40_TEMP_ROOT',str(hot))
    monkeypatch.setattr(job,'checked_references',lambda paths,account:None)
    monkeypatch.setattr(job,'filesystem_check',lambda account,identity,objects:dict(projection='verified-test'))
    def readback(path):
        with job.policy.original_stream(str(path),objects=objects) as stream:
            return job.sha(stream.read())
    monkeypatch.setattr(job.ObjectPublication,'for_path',lambda path:SimpleNamespace(readback_sha256=readback))
    return key,raw,objects,plan,control,hot


def test_committed_catalog_covers_exact_approved_scopes():
    for batch in job.EXPECTED:
        rows,digest=job.catalog(batch)
        assert (len(rows),sum(v['bytes'] for v in rows))==job.EXPECTED[batch]
        assert len(digest)==64 and len({v['key'] for v in rows})==len(rows)


def test_preparation_keeps_original_until_complete_restored_persistent_proof(tmp_path,registry,monkeypatch):
    key,raw,objects,plan,control,hot=setup_batch(tmp_path,registry,monkeypatch)
    row=job.prepare_one(objects,plan,'a'*64,plan['targets'][0],control,hot)
    assert objects.body[key]==raw and not objects.deleted
    assert row['record']['original_sha256']==job.sha(raw)
    assert objects.hash(row['persistent_prepared']['identity'])==row['persistent_prepared']['sha256']
    result=job.apply_one(objects,plan,'a'*64,plan['targets'][0],control)
    assert result['source_absent'] and objects.deleted==[key]
    assert job.verify(objects,plan,'a'*64,control,workers=1)['passed']


def test_missing_completion_receipt_resumes_after_exact_deletion(tmp_path,registry,monkeypatch):
    key,raw,objects,plan,control,hot=setup_batch(tmp_path,registry,monkeypatch)
    job.prepare_one(objects,plan,'a'*64,plan['targets'][0],control,hot)
    original=objects.request
    def unavailable(method,path,**kwargs):
        if method=='PUT' and '/removed/' in path:raise OSError('completion receipt unavailable')
        return original(method,path,**kwargs)
    objects.request=unavailable
    with pytest.raises(OSError):job.apply_one(objects,plan,'a'*64,plan['targets'][0],control)
    assert key not in objects.body and objects.deleted==[key]
    objects.request=original
    result=job.apply_one(objects,plan,'a'*64,plan['targets'][0],control)
    assert result['source_absent'] and objects.deleted==[key]


@pytest.mark.parametrize('changed',['source','archive','plan'])
def test_changed_sources_replacements_and_plan_stop_deletion(tmp_path,registry,monkeypatch,changed):
    key,raw,objects,plan,control,hot=setup_batch(tmp_path,registry,monkeypatch)
    job.prepare_one(objects,plan,'a'*64,plan['targets'][0],control,hot)
    expected_sha='a'*64
    if changed=='source':objects.body[key]+=b'changed'
    if changed=='archive':objects.body[key+'.gz']+=b'changed'
    if changed=='plan':expected_sha='b'*64
    with pytest.raises(ValueError):job.apply_one(objects,plan,expected_sha,plan['targets'][0],control)
    assert key in objects.body and not objects.deleted


def test_failed_z5_cannot_publish_a_retirement_gate(tmp_path,registry):
    from test_large_s3_artifact_retention import FakeObjects
    path=tmp_path/'gate.json';path.write_text(json.dumps(dict(schema_version='r05-retirement-z5-acceptance-v1',passed=False)))
    objects=FakeObjects({},account='wangly')
    with pytest.raises(ValueError,match='complete passed Z5'):job.gate_reference(objects,path)
    assert not objects.body
