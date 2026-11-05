from pathlib import Path
import hashlib
import io
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import transfer_factor_candidates_batch1b as t


def row(payload=b'signed immutable data'):
    return dict(id='one',target=str(t.TARGET_ROOT/'one.parquet'),bytes=len(payload),
                sha256=hashlib.sha256(payload).hexdigest())


def test_inventory_bounds_the_target_and_counts_identical_physical_files_once():
    a=row();b={**a,'id':'two'}
    _,size=t.validate_inventory(dict(files=[a,b],already_transferred_unique_bytes=123))
    assert size==a['bytes']+123
    with pytest.raises(ValueError,match='scratch root'):
        t.validate_inventory(dict(files=[{**a,'target':'/home/wenjie/one.parquet'}],already_transferred_unique_bytes=0))
    with pytest.raises(ValueError,match='three GiB'):
        t.validate_inventory(dict(files=[a],already_transferred_unique_bytes=3<<30))


def test_exact_frame_reader_preserves_boundaries_and_rejects_partial_payload():
    stream=io.BytesIO(b'firstsecond')
    assert t.read_exact(stream,5)==b'first' and t.read_exact(stream,6)==b'second'
    with pytest.raises(ValueError,match='inside a declared file'):t.read_exact(stream,1)


def test_native_receiver_checks_payload_and_complete_readback(monkeypatch):
    raw=b'signed immutable data';r=row(raw);stored={}
    monkeypatch.setattr(t.os,'getuid',lambda:1005,raising=False)
    monkeypatch.setattr(t.os,'getgid',lambda:1006,raising=False)
    class Missing(Exception):status=404
    class Objects:
        def head(self,key):
            if key not in stored:raise Missing()
            return dict(key=key,bytes=len(stored[key]))
        def hash(self,identity):return hashlib.sha256(stored[identity['key']]).hexdigest()
        def request(self,method,path,*,data,headers):
            assert method=='PUT' and headers['x-amz-meta-uid']=='1005'
            stored[path[len('/wenjie/'):]]=data
            return io.BytesIO(b'')
    objects=Objects()
    assert not t.existing_verified(objects,r)
    t.receive_payload(objects,r,raw);assert t.existing_verified(objects,r)
    with pytest.raises(ValueError,match='payload checksum'):t.receive_payload(objects,r,b'wrong')
    stored[next(iter(stored))]=b'changed'
    with pytest.raises(ValueError,match='existing target differs'):t.existing_verified(objects,r)
