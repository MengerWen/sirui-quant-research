from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
import json
import multiprocessing
import os
import sys
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))

import run_sse_adapter_acceptance as adapter
import run_sse_public340_calibration as calibration
from snapshot.resource_ledger import ResourceLedger


class InlinePool:
    def __init__(self):
        self.terminated = False
        self.closed = False

    def submit(self, function, *args, **kwargs):
        result = Future()
        result.set_result(function(*args, **kwargs))
        return result

    def terminate_workers(self):
        self.terminated = True

    def shutdown(self, wait=True):
        self.closed = True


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


def test_dedicated_pool_rejects_excess_scope_memory(monkeypatch):
    configure_scope(monkeypatch, lambda: 76 * 1024**3)
    with pytest.raises(MemoryError, match='scope exceeds admission'):
        adapter.pool_run(lambda code: code, ['600000'], budget=1.0,
                         max_workers=1, executor=InlinePool())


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


PROCESS_SOURCE = None


def initialize_process_source(source):
    global PROCESS_SOURCE
    PROCESS_SOURCE = source


def process_identity(code):
    import psutil
    return dict(code=code, status='passed', worker_pid=os.getpid(),
                worker_created=psutil.Process().create_time(), source=PROCESS_SOURCE)


def test_idle_worker_pool_is_rebuilt_and_closed_after_memory_pressure(tmp_path, monkeypatch):
    import psutil
    from concurrent.futures import ProcessPoolExecutor

    ledger = ResourceLedger(str(tmp_path / 'ledger'), 16, 64 * 1024**3)
    calls = 0
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context('spawn'),
                             initializer=initialize_process_source, initargs=('frozen-input',)) as original:
        def sample():
            nonlocal calls
            calls += 1
            memory = 76 * 1024**3 if calls >= 3 and not original._shutdown_thread else 0
            return dict(wall=time.monotonic(), cpu_seconds=0., memory_bytes=memory,
                        memory_peak_bytes=76 * 1024**3)
        monkeypatch.setattr(adapter, 'scope_sample', sample)
        monkeypatch.setattr(adapter, 'reclaim_worker_memory', lambda: None)
        executor = calibration.StockExecutor(original, ledger)
        rows, timing = adapter.pool_run(process_identity, ['600000', '600001'],
                                       budget=60.0, max_workers=1, executor=executor)
    assert [row['code'] for row in rows] == ['600000', '600001']
    assert [row['source'] for row in rows] == ['frozen-input', 'frozen-input']
    assert (rows[0]['worker_pid'], rows[0]['worker_created']) != (rows[1]['worker_pid'], rows[1]['worker_created'])
    for row in rows:
        if psutil.pid_exists(row['worker_pid']):
            assert psutil.Process(row['worker_pid']).create_time() != row['worker_created']
    assert timing['memory_pool_recycles'] == 1 and timing['completed_tasks'] == 2
    assert ledger.snapshot()['active_slots'] == 0


def test_idle_memory_wait_has_one_rebuild_until_computation_progresses(tmp_path, monkeypatch):
    configure_scope(monkeypatch, lambda: 76 * 1024**3)
    replacements = []

    def create_pool(**kwargs):
        pool = InlinePool()
        replacements.append(pool)
        return pool

    monkeypatch.setattr(calibration, 'ProcessPoolExecutor', create_pool)
    ledger = ResourceLedger(str(tmp_path / 'ledger'), 16, 64 * 1024**3)
    original = InlinePool()
    executor = calibration.StockExecutor(original, ledger)
    rows, timing = adapter.pool_run(lambda code: code, ['600000'],
                                   budget=0.02, max_workers=1, executor=executor)
    assert len(replacements) == 1 and replacements[0].closed
    assert original.closed and replacements[0].terminated
    assert rows[0]['error'] == 'registered stage compute budget exceeded'
    assert timing['memory_pool_recycles'] == 1
