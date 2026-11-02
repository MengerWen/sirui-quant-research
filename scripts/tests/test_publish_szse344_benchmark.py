"""基准证据的固定容量基数和不可覆盖发布。"""
import hashlib
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import publish_szse344_benchmark as publish


def test_capacity_keeps_fixed_basis_and_counts_unaccepted_objects():
    account={'size':289_819_207_187,'details':{'quota':{'quota':500_000_000_000}}}
    initial=publish.admit(account,kept_bytes=0,covered_bytes=0)
    assert publish.admit(account,kept_bytes=100,covered_bytes=0)==initial+100
    assert publish.admit(account,kept_bytes=100,covered_bytes=100)==initial
    with pytest.raises(ValueError):publish.admit(account,kept_bytes=10,covered_bytes=11)
    with pytest.raises(ValueError):publish.admit({**account,'size':490_000_000_000},kept_bytes=0,covered_bytes=0)


def test_publication_reuses_exact_object_and_rejects_changed_bytes(tmp_path,monkeypatch):
    source=tmp_path/'model.tar';source.write_bytes(b'model proof')
    target=Path('/home/wangly/hdd-store/outputs/sirui/model-szse344-b/proof.tar')
    objects={};calls=[]
    class Reader:
        def absent(self,key):return str(target) not in objects
    class Publication:
        def upload(self,path,destination):
            calls.append(destination);objects[str(destination)]=path.read_bytes()
        def object_size(self,path):return len(objects[str(path)])
        def readback_sha256(self,path):return hashlib.sha256(objects[str(path)]).hexdigest()
    monkeypatch.setattr(publish,'client',lambda account:Reader())
    publication=Publication()
    first=publish.publish_file(publication,source,target)
    assert publish.publish_file(publication,source,target)==first
    assert calls==[target]
    source.write_bytes(b'other proof')
    with pytest.raises(ValueError,match='回读'):publish.publish_file(publication,source,target)
    assert objects[str(target)]==b'model proof'
