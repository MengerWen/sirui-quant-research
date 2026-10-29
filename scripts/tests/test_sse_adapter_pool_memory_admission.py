from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
import json
import sys
import threading

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))

import run_sse_adapter_acceptance as adapter
import run_sse_public340_calibration as calibration
from snapshot.resource_ledger import ResourceLedger


class InlinePool:
    def __init__(self):
        self.terminated = False

    def submit(self, function, *args, **kwargs):
        result = Future()
        result.set_result(function(*args, **kwargs))
        return result

    def terminate_workers(self):
        self.terminated = True


def configure_scope(monkeypatch, memory):
    clock = {'now': 0.0}

    def sample():
        return dict(wall=clock['now'], cpu_seconds=0.0,
                    memory_bytes=memory(), memory_peak_bytes=76 * 1024**3)

    def pause(seconds):
        clock['now'] += seconds

    monkeypatch.setattr(adapter, 'scope_sample', sample)
    monkeypatch.setattr(adapter, 'active_monotonic', lambda: clock['now'])
    monkeypatch.setattr(adapter, 'reclaim_worker_memory', lambda: None)
    monkeypatch.setattr(adapter.time, 'sleep', pause)
    return clock


def test_shared_day_waits_for_transient_scope_memory_and_preserves_results(tmp_path, monkeypatch):
    memory = iter([0, 76 * 1024**3, 0, 0, 0])
    configure_scope(monkeypatch, lambda: next(memory, 0))
    ledger = ResourceLedger(str(tmp_path / 'ledger'), 16, 64 * 1024**3)
    executor = calibration.StockExecutor(InlinePool(), ledger)
    with ledger.acquire(1, 4 * 1024**3, label='other_date'):
        rows, timing = adapter.pool_run(
            lambda code: dict(code=code, status='passed'), ['600000', '600001'],
            budget=1.0, max_workers=1, executor=executor,
        )
    assert rows == [dict(code=code, status='passed') for code in ['600000', '600001']]
    assert timing['completed_tasks'] == 2 and timing['budget_incomplete'] == 0
    assert ledger.snapshot()['active_slots'] == 0


def test_scope_memory_without_other_shared_work_remains_an_admission_error(tmp_path, monkeypatch):
    configure_scope(monkeypatch, lambda: 76 * 1024**3)
    ledger = ResourceLedger(str(tmp_path / 'ledger'), 16, 64 * 1024**3)
    executor = calibration.StockExecutor(InlinePool(), ledger)
    with pytest.raises(MemoryError, match='scope exceeds admission'):
        adapter.pool_run(lambda code: code, ['600000'], budget=1.0,
                         max_workers=1, executor=executor)


def test_shared_scope_memory_wait_obeys_the_existing_stage_budget(tmp_path, monkeypatch):
    configure_scope(monkeypatch, lambda: 76 * 1024**3)
    ledger = ResourceLedger(str(tmp_path / 'ledger'), 16, 64 * 1024**3)
    pool = InlinePool()
    executor = calibration.StockExecutor(pool, ledger)
    with ledger.acquire(1, 4 * 1024**3, label='other_date'):
        rows, timing = adapter.pool_run(lambda code: code, ['600000'], budget=0.02,
                                       max_workers=1, executor=executor)
    assert pool.terminated
    assert rows == [dict(code='600000', status='error',
                         error='registered stage compute budget exceeded')]
    assert timing['budget_incomplete'] == 1


def test_day_failure_records_the_cause_before_shared_cancellation(tmp_path, monkeypatch, capsys):
    import algobench.audits.server_inputs as inputs

    class Budget:
        def __init__(self, path):
            self.value = {'XSHG': {}}

        def install(self, name):
            pass

    def fail(*args):
        raise MemoryError('scope exceeds admission after reclaim')

    args = SimpleNamespace(control=tmp_path / 'control', overlap_days=6)
    stop = threading.Event()
    monkeypatch.setattr(calibration, 'DAY_CONTEXT', dict(args=args, identity={}, catalog={},
                        scales={}, ledger_path=str(tmp_path / 'ledger'), stop=stop))
    monkeypatch.setattr(calibration, 'Calibration', lambda args: SimpleNamespace(collect_day=fail))
    monkeypatch.setattr(inputs, 'Budget', Budget)
    monkeypatch.setattr(calibration.BOUNDED_INPUTS, '_read_one', calibration.ORIGINAL_BOUNDED_READER)
    with pytest.raises(MemoryError, match='scope exceeds admission'):
        calibration.collect_day_process(('structural', '2024-01-09', ['600000']))
    event = json.loads(capsys.readouterr().out)
    assert event['event'] == 'day_failed' and event['date'] == '2024-01-09'
    assert event['error'] == 'scope exceeds admission after reclaim'
    assert 'MemoryError' in event['traceback'] and stop.is_set()
