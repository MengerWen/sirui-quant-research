"""编译可与取数重叠；消费者必须等待完成且传播编译错误。"""
import threading
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_open5m_kernel_calibration_szse_history as kernel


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
