import hashlib
import json

import pytest

import benchmark_sse_h2_h3_speed as speed


def publication(monkeypatch,tmp_path,*,valid=True):
    uploaded={}
    class Publisher:
        def __init__(self,*args,**kwargs):
            pass
        def upload(self,local,target):
            uploaded[target]=local.read_bytes()
        def readback_sha256(self,target):
            return hashlib.sha256(uploaded[target]).hexdigest() if valid else '0'*64
    monkeypatch.setattr(speed,'CONTROL',tmp_path/'control')
    monkeypatch.setattr(speed,'OUTPUT',tmp_path/'output')
    monkeypatch.setattr(speed,'ObjectPublication',Publisher)
    return uploaded


@pytest.mark.parametrize('retain',[True,False])
def test_verified_evidence_retains_only_requested_control_copies(monkeypatch,tmp_path,retain):
    uploaded=publication(monkeypatch,tmp_path)
    value=dict(count=3,values=[1.,2.])
    assert speed.persist('component.json',value,retain_control=retain) is value
    assert json.loads(uploaded[speed.OUTPUT/'component.json'])==value
    assert (speed.CONTROL/'component.json').exists()==retain


def test_control_inputs_remain_available_by_default(monkeypatch,tmp_path):
    publication(monkeypatch,tmp_path)
    speed.persist('workload.json',dict(days=[1,2,3]))
    assert json.loads((speed.CONTROL/'workload.json').read_text())==dict(days=[1,2,3])


def test_failed_readback_preserves_the_local_recovery_copy(monkeypatch,tmp_path):
    publication(monkeypatch,tmp_path,valid=False)
    with pytest.raises(ValueError,match='readback differs'):
        speed.persist('component.json',dict(count=3),retain_control=False)
    assert json.loads((speed.CONTROL/'component.json').read_text())==dict(count=3)
