import importlib.util
from pathlib import Path
import pytest


def module():
    path=Path(__file__).resolve().parents[3]/'scripts/sse_original_v2_cancel_ids.py'
    spec=importlib.util.spec_from_file_location('order_only_cancel_ids',path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m


def test_identity_completion_prefers_a_matching_cache_without_touching_persistent_source(tmp_path,monkeypatch):
    m=module();cache=tmp_path/'cache';cache.write_bytes(b'archived first stage')
    item=dict(bytes=cache.stat().st_size,sha256=m.sha(cache))
    monkeypatch.setattr(m.subprocess,'run',lambda *a,**k:pytest.fail('matching cache needs no object request'))
    path,method=m.verified_first_stage(tmp_path/'unavailable',item,cache,tmp_path/'restored')
    assert path==cache and method=='verified_task_cache'


def test_object_restoration_requires_the_registered_size_and_checksum(tmp_path,monkeypatch):
    m=module();payload=b'archived first stage';expected=tmp_path/'expected';expected.write_bytes(payload)
    item=dict(bytes=len(payload),sha256=m.sha(expected));calls=[]
    def restore(command,**kwargs):
        calls.append(command);kwargs['stdout'].write(payload)
    monkeypatch.setattr(m.subprocess,'run',restore)
    source=Path('/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013/order-ids/day/first-appearance.parquet')
    restored,method=m.verified_first_stage(source,item,tmp_path/'absent',tmp_path/'restored')
    assert restored.read_bytes()==payload and method=='verified_object_restore'
    assert calls==[['mc','cat','quota/wenjie/outputs/sirui/sse-original-v2-20261013/order-ids/day/first-appearance.parquet']]
    monkeypatch.setattr(m.subprocess,'run',lambda command,**kwargs:kwargs['stdout'].write(b'corrupted'))
    with pytest.raises(ValueError,match='checksum differs'):
        m.verified_first_stage(source,item,tmp_path/'absent',tmp_path/'different')
