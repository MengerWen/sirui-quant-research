from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import retire_factor_candidates_round15 as r


def plan():
    root=r.BASE/'batch2/fc-batch2-tplusone-20261104-r01/runs/round15-r01'
    prefix=(root/'primitives').relative_to('/home/wangly/hdd-store').as_posix()+'/'
    entry=dict(identity=dict(key=prefix+'month.parquet',uid='1007',bytes=3),sha256='a'*64)
    return dict(root=str(root),prefixes=[prefix],primitive_attempts=[],entries=[entry])


class Objects:
    def __init__(self):self.missing=False;self.deleted=[];self.digest='a'*64
    def absent(self,key):return self.missing
    def hash(self,identity):return self.digest
    def delete(self,identity):self.deleted.append(identity['key']);self.missing=True


def test_changed_payload_is_refused_and_confirmed_deletion_is_idempotent(monkeypatch):
    monkeypatch.setattr(r,'filesystem_check',lambda *a:None)
    value=plan();objects=Objects()
    objects.digest='b'*64
    with pytest.raises(ValueError,match='bytes changed'):
        r.remove_entries(value,objects)
    assert not objects.deleted
    objects.digest='a'*64
    assert r.remove_entries(value,objects)[0]['absent']
    assert r.remove_entries(value,objects)[0]['absent']
    assert len(objects.deleted)==1


def test_owner_and_prefix_cannot_expand_the_retirement_scope(monkeypatch):
    monkeypatch.setattr(r,'filesystem_check',lambda *a:None)
    value=plan();objects=Objects()
    value['prefixes']=['outputs/sirui/another-task/']
    with pytest.raises(ValueError,match='prefixes differ'):
        r.remove_entries(value,objects)
    value=plan();value['entries'][0]['identity']['uid']='1006'
    with pytest.raises(ValueError,match='owner/prefix'):
        r.remove_entries(value,objects)
    assert not objects.deleted


def test_incomplete_results_prevent_inventory_and_deletion(monkeypatch):
    monkeypatch.setattr(r.batch2.guard,'identity',lambda *a:None)
    monkeypatch.setattr(r.os,'getuid',lambda:1007,raising=False)
    monkeypatch.setattr(r.batch2,'reuse_complete',lambda *a:False)
    monkeypatch.setattr(r,'client',lambda *a:pytest.fail('must not list or delete before final acceptance'))
    args=SimpleNamespace(root=Path(plan()['root']),revision='published',preregister_sha256='frozen')
    with pytest.raises(ValueError,match='complete final acceptance'):
        r.prepare(args)
