import json
from pathlib import Path

import pytest

import close_large_s3_cleanup as closing
import retire_large_s3_artifacts as op
from algobench import formal_large_artifact_retention as policy
from test_large_s3_artifact_retention import FakeObjects, deletion_plan, registry


@pytest.fixture
def accepted(tmp_path,monkeypatch,registry):
    home=tmp_path/'home'/'wenjie';home.mkdir(parents=True)
    monkeypatch.setattr(Path,'home',classmethod(lambda cls:home))
    control=home/'.local/state/sirui/large-s3-cleanup-20261031';folder=control/'sources-r01';folder.mkdir(parents=True)
    objects=FakeObjects({});plan,_=deletion_plan(folder,objects)
    plan.update(sample_limit=None,execution_revision='a'*40)
    op.durable_json(folder/'plan.json',plan);sha=op.digest(folder/'plan.json')
    monkeypatch.setitem(closing.BATCHES,'wenjie',('sources',))
    monkeypatch.setitem(op.EXPECTED,('wenjie','sources'),(1,7))
    monkeypatch.setattr(op,'no_references',lambda *args,**kwargs:None)
    monkeypatch.setattr(op,'filesystem_check',lambda *args:None)
    monkeypatch.setattr(op.storage,'BUCKET','wenjie');monkeypatch.setattr(op.storage,'MOUNT','/home/wenjie/hdd-store/')
    monkeypatch.setenv('SIRUI_CLEANUP_ADDITIONS',str(control/'s3-additions.jsonl'))
    op.put(objects,'wenjie',policy.CERTIFICATE+'wenjie/sources-r01/plan.json',(folder/'plan.json').read_bytes())
    op.apply(objects,folder,sha);op.verify(objects,folder,sha)
    return objects,control


def test_space_closure_counts_its_own_index_and_receipt_and_is_idempotent(accepted):
    objects,control=accepted
    first=closing.closeout(objects,'wenjie',control)
    actual=sum(len(raw) for key,raw in objects.body.items() if key.startswith(policy.CERTIFICATE))
    doc=first['document']
    assert doc['removed_bytes']==7 and doc['added_bytes_total']==actual
    assert doc['net_logical_reduction']==7-actual
    assert doc['closeout_self_bytes']==len(objects.body[doc['closeout_key']])
    before=dict(objects.body);ledger=(control/'s3-additions.jsonl').read_bytes()
    assert closing.closeout(objects,'wenjie',control)==first
    assert objects.body==before and (control/'s3-additions.jsonl').read_bytes()==ledger


def test_interrupted_final_receipt_reuses_the_persistent_index(accepted):
    objects,control=accepted;request=objects.request;failed=False
    def fail_once(method,path,**kwargs):
        nonlocal failed
        if method=='PUT' and path.endswith('/closeout.json') and not failed:
            failed=True;raise OSError('receipt interrupted')
        return request(method,path,**kwargs)
    objects.request=fail_once
    with pytest.raises(OSError,match='interrupted'):closing.closeout(objects,'wenjie',control)
    index=policy.CERTIFICATE+'wenjie/actual-additions.json.gz';raw=objects.body[index]
    result=closing.closeout(objects,'wenjie',control)
    assert objects.body[index]==raw
    assert result['document']['added_bytes_total']==sum(len(v) for k,v in objects.body.items() if k.startswith(policy.CERTIFICATE))


def test_corrupt_signed_verification_stops_space_publication(accepted):
    objects,control=accepted
    objects.body[policy.CERTIFICATE+'wenjie/sources-r01/verification.json']=b'changed'
    with pytest.raises(ValueError,match='签收不同'):closing.closeout(objects,'wenjie',control)
    assert policy.CERTIFICATE+'wenjie/closeout.json' not in objects.body


def test_late_addition_cannot_silently_change_an_existing_closeout(accepted):
    objects,control=accepted
    first=closing.closeout(objects,'wenjie',control)
    op.put(objects,'wenjie',policy.CERTIFICATE+'late.json',b'late')
    with pytest.raises(ValueError,match='新对象'):closing.closeout(objects,'wenjie',control)
    assert json.loads(objects.body[first['document']['closeout_key']])==first['document']


def test_foreign_ledger_entry_and_control_root_are_rejected(accepted,tmp_path):
    objects,control=accepted
    row=dict(account='wangly',key=policy.CERTIFICATE+'foreign.json',bytes=1,sha256='a'*64)
    with (control/'s3-additions.jsonl').open('ab') as stream:stream.write(op.raw_json(row))
    with pytest.raises(ValueError,match='账户'):closing.closeout(objects,'wenjie',control)
    with pytest.raises(ValueError,match='越界'):closing.closeout(objects,'wenjie',tmp_path)


def test_write_intent_and_equal_size_do_not_replace_content_verification(accepted):
    objects,control=accepted
    key=policy.CERTIFICATE+'control.json'
    op.put(objects,'wenjie',key,b'accepted')
    objects.body[key]=b'corrupt!'
    with pytest.raises(ValueError,match='完整 SHA'):closing.closeout(objects,'wenjie',control)
