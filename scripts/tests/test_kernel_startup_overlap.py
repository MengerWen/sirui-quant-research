"""编译可与取数重叠；消费者必须等待完成且传播编译错误。"""
import threading
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_open5m_kernel_calibration_szse_history as kernel


@pytest.mark.skipif(os.name != 'posix', reason='Linux pool startup boundary')
def test_compute_pool_starts_before_day_threads_without_waiting_for_compilation(monkeypatch):
    events=[]
    class Pool:
        def __init__(self,**kwargs):events.append(('create',kwargs['max_workers']))
        def submit(self,fn):
            assert fn is kernel._calibration_worker_ready
            events.append('start_workers')
            return type('Ready',(),{'result':lambda self:events.append('worker_ready')})()
    monkeypatch.setattr(kernel,'ProcessPoolExecutor',Pool)
    assert isinstance(kernel.calibration_compute_executor(max_workers=16),Pool)
    assert events==[('create',16),'start_workers','worker_ready']


@pytest.mark.parametrize('fail', [False, True])
def test_worker_initialization_allows_extraction_and_certifies_before_consuming(monkeypatch, fail):
    entered, release = threading.Event(), threading.Event()
    def compile_kernels():
        entered.set()
        assert release.wait(10)
        if fail:
            raise ValueError('kernel compilation failed')
    monkeypatch.setattr(kernel, '_prepare_calibration_kernels', compile_kernels, raising=False)
    monkeypatch.setattr(kernel, '_CALIBRATION_KERNEL_FUTURE', None, raising=False)
    monkeypatch.setattr(kernel, '_CALIBRATION_KERNEL_THREAD', None, raising=False)
    monkeypatch.setattr(kernel, '_CALIBRATION_KERNEL_REPORTED', False, raising=False)
    kernel._initialize_calibration_worker()
    assert entered.wait(10)
    assert not kernel._CALIBRATION_KERNEL_FUTURE.done()
    release.set()
    if fail:
        with pytest.raises(ValueError, match='compilation failed'):
            kernel._wait_calibration_kernels()
    else:
        usage = kernel._wait_calibration_kernels()
        assert usage['wall_seconds'] >= 0 and usage['cpu_seconds'] >= 0
        assert kernel._wait_calibration_kernels() == dict(wall_seconds=0., cpu_seconds=0.)
    assert not kernel._CALIBRATION_KERNEL_THREAD.is_alive()


@pytest.mark.skipif(os.name != 'posix', reason='requires the Linux fork and file-lock runtime')
def test_independent_kernel_families_compile_concurrently_with_per_family_exclusion(tmp_path, monkeypatch):
    import multiprocessing
    import algobench.event_prestate_accel as prestate
    import snapshot.replay.visible_numeric as visible
    context = multiprocessing.get_context('fork')
    entered = [context.Event() for _ in range(3)]
    active = context.Array('i', 3, lock=False)
    maxima = context.Array('i', 3, lock=False)
    calls = context.Array('i', 3, lock=False)
    gate = context.Lock()

    def prepare(index):
        with gate:
            active[index] += 1
            maxima[index] = max(maxima[index], active[index])
            calls[index] += 1
        entered[index].set()
        try:
            assert all(event.wait(8) for event in entered)
        finally:
            with gate:
                active[index] -= 1

    monkeypatch.setenv('NUMBA_CACHE_DIR', str(tmp_path / 'kernels'))
    monkeypatch.setattr(kernel, '_filesystem_type', lambda path: 'tmpfs')
    monkeypatch.setattr(prestate, 'prepare_event_prestate_kernel', lambda: prepare(0))
    monkeypatch.setattr(visible, 'prepare_visible_numeric_kernel', lambda: prepare(1))
    extra = lambda: prepare(2)
    children = [context.Process(target=kernel._prepare_calibration_kernels,
        kwargs={'extra_preparer': extra}) for _ in range(3)]
    try:
        for child in children:
            child.start()
        for child in children:
            child.join(12)
        assert [child.exitcode for child in children] == [0, 0, 0]
        assert list(calls) == [3, 3, 3]
        assert list(maxima) == [1, 1, 1]
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
                child.join(5)
