import json
import os
import pytest
import seal_storage_cleanup as job
from test_large_s3_artifact_retention import FakeObjects,registry


def test_receipt_accounts_for_its_own_encoded_bytes():
    raw=job.self_counted_receipt(dict(removed_s3_bytes=10_000,other_added_bytes=987,account='wangly'))
    value=json.loads(raw)
    assert value['receipt_bytes']==len(raw)
    assert value['added_bytes']==987+len(raw)
    assert value['net_s3_released_bytes']==10_000-987-len(raw)


@pytest.mark.parametrize('changed',[False,True])
def test_control_release_restores_archive_and_preserves_changed_files(tmp_path,monkeypatch,registry,changed):
    base=tmp_path/'control';source=base/'logs/prepared/object.json';source.parent.mkdir(parents=True)
    source.write_bytes(b'{"completed":true}\n')
    monkeypatch.setattr(os,'getuid',lambda:base.stat().st_uid,raising=False)
    monkeypatch.setattr(job,'checked_references',lambda *a,**k:None)
    objects=FakeObjects({},account='wangly')
    raw,rows=job.evidence_archive(base)
    evidence=job.put(objects,'wangly',job.PRODUCTION_CERTIFICATE+'test/evidence.zip',raw)
    seal=job.put(objects,'wangly',job.PRODUCTION_CERTIFICATE+'test/final.json',b'final')
    (base/'seal-result.json').write_text(json.dumps(dict(final=seal,result=dict(evidence=evidence))))
    if changed:source.write_bytes(b'new unique evidence')
    result=job.release_control(objects,'wangly',base,tmp_path/'restored')
    assert result['actual_archive_restore_verified']
    assert source.exists() is changed
    assert result['removed_files']==(0 if changed else 1)
    assert not (tmp_path/'restored').exists()
