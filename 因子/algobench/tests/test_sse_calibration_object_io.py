import hashlib
import os
from pathlib import Path

import pytest
from algobench.artifact_io import ObjectPublication
from algobench import formal_f40_stages as facts

pytestmark=pytest.mark.skipif(os.name!='posix',reason='canonical company mounts are POSIX paths')


def test_account_mapping_keeps_existing_wangly_native_reader():
    sse=ObjectPublication.for_path('/home/wenjie/hdd-store/outputs/owned/data.json')
    szse=ObjectPublication.for_path('/home/wangly/hdd-store/outputs/owned/data.json')
    assert sse.prefix=='quota/wenjie' and not sse.native_control_reads
    assert szse.prefix=='sirui-wangly/wangly' and szse.native_control_reads
    assert ObjectPublication.for_path('/home/wenjie/hdd-store-other/data') is None


def test_sse_archive_stages_signed_bytes_with_a_size_limit(tmp_path,monkeypatch):
    data=b'bounded-derived-support'
    digest=hashlib.sha256(data).hexdigest()
    staged=[]
    class Publication:
        def object_size(self,path): return len(data)
        def stage_verified(self,path,destination,*,expected_sha256,maximum_bytes):
            assert expected_sha256==digest and maximum_bytes>=len(data)
            staged.append(destination)
            destination.write_bytes(data)
    monkeypatch.setattr(ObjectPublication,'for_path',lambda path:Publication())
    monkeypatch.setenv('SIRUI_F40_TEMP_ROOT',str(tmp_path))
    path=Path('/home/wenjie/hdd-store/outputs/owned/facts.tar')
    with facts._archive_reader(path,expected_sha256=digest,maximum_bytes=len(data)) as handle:
        assert handle.read()==data
        assert Path(handle.name).parent.is_relative_to(tmp_path)
    assert not staged[0].exists()
    with pytest.raises(ValueError,match='bounded'):
        with facts._archive_reader(path,expected_sha256=digest,maximum_bytes=len(data)-1):
            pass
