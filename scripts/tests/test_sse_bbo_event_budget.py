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
