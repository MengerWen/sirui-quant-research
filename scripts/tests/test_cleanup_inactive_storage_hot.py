import json
import os
from pathlib import Path

import pytest

import cleanup_inactive_storage_hot as job
from test_large_s3_artifact_retention import FakeObjects,registry


def fixture_files(tmp_path,monkeypatch):
    root=(tmp_path/'source').resolve();root.mkdir()
    monkeypatch.setattr(os,'getuid',lambda:root.stat().st_uid,raising=False)
    (root/'source.py').write_bytes(b'print(42)\n')
    (root/'result.json').write_bytes(b'{"accepted":true}\n')
    return root,job.inventory(root)


def test_archive_restores_every_source_before_deletion(tmp_path,monkeypatch,registry):
    root,plan=fixture_files(tmp_path,monkeypatch)
    control=tmp_path/'control';hot=tmp_path/'hot';control.mkdir();hot.mkdir()
    objects=FakeObjects({},account='wangly')
    value=job.prepare_chunk(objects,'wangly',root,plan['files'],control,hot,0)
    assert value['actual_restore_verified'] and (root/'result.json').exists()
    assert not list(hot.iterdir())
    monkeypatch.setattr(job,'checked_references',lambda *a,**k:None)
    result=job.apply_chunk(objects,'wangly',value,control/'chunk-0000')
    assert result['files']==2 and not list(root.iterdir())
    again=job.apply_chunk(objects,'wangly',value,control/'chunk-0000')
    assert again['logical_bytes']==result['logical_bytes']


@pytest.mark.parametrize('mutation',['source','archive','proof'])
def test_changed_material_blocks_hot_release(tmp_path,monkeypatch,registry,mutation):
    root,plan=fixture_files(tmp_path,monkeypatch)
    control=tmp_path/'control';hot=tmp_path/'hot';control.mkdir();hot.mkdir()
    objects=FakeObjects({},account='wangly')
    value=job.prepare_chunk(objects,'wangly',root,plan['files'],control,hot,0)
    if mutation=='source':(root/'source.py').write_bytes(b'unsaved change')
    else:
        ref=value['package' if mutation=='archive' else 'persistent_prepared']
        objects.body[ref['identity']['key']]+=b'changed'
    monkeypatch.setattr(job,'checked_references',lambda *a,**k:None)
    with pytest.raises(ValueError):job.apply_chunk(objects,'wangly',value,control/'chunk-0000')
    assert (root/'source.py').exists() and (root/'result.json').exists()


def test_chunk_budget_bounds_uncompressed_restore():
    rows=[dict(bytes=job.CHUNK//2+1,path=str(n)) for n in range(3)]
    assert len(job.groups(rows))==3
