from types import SimpleNamespace

import pytest

import recover_sse_bbo_grid as recovery
from snapshot.resource_ledger import ResourceLedger


@pytest.mark.parametrize('fails', [False, True])
def test_event_workers_share_parent_budget_and_release_after_call(tmp_path, monkeypatch, fails):
    ledger = ResourceLedger(str(tmp_path / 'ledger'), 16, 80 * 1024**3)
    parent = ledger.acquire(1, 73419580000, label='probe-parent')
    def calculate(source, task, args):
        state = ledger.snapshot()
        assert state['active_slots'] == 16
        assert state['reserved_bytes'] == 85499175520
        if fails:
            raise RuntimeError('candidate failure')
        return 'complete'
    monkeypatch.setattr(recovery, '_bounded_side', calculate)
    with parent:
        if fails:
            with pytest.raises(RuntimeError, match='candidate failure'):
                recovery.bounded_side({'resource_ledger': ledger}, (1, 1), SimpleNamespace(event_workers=16))
        else:
            assert recovery.bounded_side({'resource_ledger': ledger}, (1, 1), SimpleNamespace(event_workers=16)) == 'complete'
        assert ledger.snapshot()['active_slots'] == 1
        assert ledger.snapshot()['reserved_bytes'] == 73419580000
    assert ledger.snapshot()['active_slots'] == 0


def test_busy_parent_budget_rejects_event_dispatch(tmp_path, monkeypatch):
    ledger = ResourceLedger(str(tmp_path / 'ledger'), 16, 80 * 1024**3)
    def calculate(*args):
        pytest.fail('unadmitted event calculation')
    monkeypatch.setattr(recovery, '_bounded_side', calculate)
    with ledger.acquire(2, 73419580000, label='occupied'):
        with pytest.raises(MemoryError, match='worker'):
            recovery.bounded_side({'resource_ledger': ledger}, (1, 1), SimpleNamespace(event_workers=16))


@pytest.mark.parametrize('fails', [False, True])
def test_construction_affinity_restores_original_mask_after_side_exit(tmp_path, monkeypatch, fails):
    state={'mask':set(range(16))}
    monkeypatch.setattr(recovery.os,'sched_getaffinity',lambda pid:set(state['mask']),raising=False)
    monkeypatch.setattr(recovery.os,'sched_setaffinity',
        lambda pid,mask:state.update(mask=set(mask)),raising=False)
    def calculate(source, task):
        assert state['mask']=={0,1,2,3}
        if fails:
            raise RuntimeError('bounded side failure')
        return 'complete'
    monkeypatch.setattr(recovery.sides,'run_bbo_side',calculate)
    args=SimpleNamespace(grid_side_only=False,control=tmp_path,profile_first_bbo_batch=False,
        construction_cpus='0,1,2,3')
    if fails:
        with pytest.raises(RuntimeError,match='bounded side failure'):
            recovery._bounded_side({},(1,1),args)
    else:
        assert recovery._bounded_side({},(1,1),args)=='complete'
    assert state['mask']==set(range(16))


def test_construction_affinity_rejects_unavailable_cpu_before_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery.os,'sched_getaffinity',lambda pid:{0,1,2,3},raising=False)
    args=SimpleNamespace(grid_side_only=False,control=tmp_path,profile_first_bbo_batch=False,
        construction_cpus='0,4')
    with pytest.raises(ValueError,match='亲和性'):
        recovery._bounded_side({},(1,1),args)
