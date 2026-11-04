import json
from types import SimpleNamespace

import pytest

from sse_bbo_runtime_control import RuntimeBboControl,original


def configure(root,workers=1,index=False,**extra):
    (root/'bbo-execution.json').write_text(json.dumps(dict(
        event_workers=workers,range_index_enabled=index,**extra)))


def test_execution_modes_restore_dispatch_and_preserve_result_across_batches(tmp_path):
    grid=SimpleNamespace(event_workers=16);control=RuntimeBboControl(tmp_path)
    original_limit=original._INDEXED_MIN_CANDIDATES
    configure(tmp_path)
    def calculate():
        assert original._INDEXED_MIN_CANDIDATES==2**63-1
        assert grid.event_workers==1
        return (3.5,17,'complete')
    assert control.consume(grid,calculate)==(3.5,17,'complete')
    assert original._INDEXED_MIN_CANDIDATES==original_limit
    configure(tmp_path,16,True)
    assert control.consume(grid,lambda:original._INDEXED_MIN_CANDIDATES)==original_limit
    assert grid.event_workers==16


def test_failed_batch_restores_dispatch_and_keeps_first_error(tmp_path,monkeypatch):
    grid=SimpleNamespace(event_workers=16);control=RuntimeBboControl(tmp_path,profile_first=True)
    configure(tmp_path);previous=original._INDEXED_MIN_CANDIDATES
    def calculate():raise RuntimeError('original scientific failure')
    def capture(*args):raise OSError('diagnostic quota')
    monkeypatch.setattr(control,'_save_profile',capture)
    with pytest.raises(RuntimeError,match='original scientific failure'):
        control.consume(grid,calculate)
    assert original._INDEXED_MIN_CANDIDATES==previous


@pytest.mark.parametrize('values',[
    dict(event_workers=17,range_index_enabled=False),
    dict(event_workers=True,range_index_enabled=False),
    dict(event_workers=1,range_index_enabled=1),
    dict(event_workers=1,range_index_enabled=False,lambda42=0),
])
def test_configuration_cannot_expand_admission_or_change_science(tmp_path,values):
    (tmp_path/'bbo-execution.json').write_text(json.dumps(values))
    control=RuntimeBboControl(tmp_path);grid=SimpleNamespace(event_workers=16)
    with pytest.raises(ValueError):control.consume(grid,lambda:pytest.fail('invalid dispatch'))


def test_first_batch_profile_is_bounded_and_written_once(tmp_path):
    configure(tmp_path);control=RuntimeBboControl(tmp_path,profile_first=True,label='1-S')
    grid=SimpleNamespace(event_workers=16)
    assert control.consume(grid,lambda:23)==23
    path=tmp_path/'first-bbo-batch-profile-1-S.json';before=path.read_bytes()
    assert control.consume(grid,lambda:42)==42
    assert path.read_bytes()==before and len(before)<128*1024


def test_event_owner_change_drains_existing_queues_before_rebinding(tmp_path):
    closed=[]
    grid=SimpleNamespace(event_workers=8,minimum_event_workers=3)
    def close():closed.append(grid.event_workers)
    grid.close_workers=close
    control=RuntimeBboControl(tmp_path)
    configure(tmp_path,4,False)
    assert control.consume(grid,lambda:(grid.event_workers,grid.prefer_direct_ranges))==(4,True)
    assert closed==[8]
    configure(tmp_path,2,True)
    with pytest.raises(ValueError,match='worker'):
        control.consume(grid,lambda:pytest.fail('unadmitted owner count'))
    assert closed==[8] and grid.event_workers==4
    configure(tmp_path,8,True)
    assert control.consume(grid,lambda:(grid.event_workers,grid.prefer_direct_ranges))==(8,False)
    assert closed==[8,4]
