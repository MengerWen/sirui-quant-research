"""_mp_safety.py 的跨平台与单线程 fork 门禁测试。"""

from __future__ import annotations

from pathlib import Path
import sys
import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _mp_safety  # noqa: E402


def test_windows_forces_spawn(monkeypatch) -> None:
    captured: list[str] = []
    monkeypatch.setattr(_mp_safety.os, "name", "nt")
    monkeypatch.setattr(_mp_safety.mp, "get_context", lambda method: captured.append(method) or method)
    assert _mp_safety.safe_mp_context(prefer="forkserver") == "spawn"
    assert _mp_safety.safe_mp_context(allow_single_thread_fork=True) == "spawn"
    assert captured == ["spawn", "spawn"]


def test_linux_single_thread_fork_and_rejections(monkeypatch) -> None:
    captured: list[str] = []
    monkeypatch.setattr(_mp_safety.os, "name", "posix")
    monkeypatch.setattr(_mp_safety.sys, "platform", "linux")
    monkeypatch.setattr(_mp_safety.mp, "get_context", lambda method: captured.append(method) or method)

    assert _mp_safety.safe_mp_context() == "forkserver"
    assert _mp_safety.safe_mp_context("spawn") == "spawn"

    with pytest.raises(ValueError, match="禁止未经单线程校验"):
        _mp_safety.safe_mp_context("fork")

    monkeypatch.setattr(_mp_safety, "current_process_thread_count", lambda: 1)
    assert _mp_safety.safe_mp_context(allow_single_thread_fork=True) == "fork"

    monkeypatch.setattr(_mp_safety, "current_process_thread_count", lambda: 2)
    with pytest.raises(RuntimeError, match="Threads=2"):
        _mp_safety.safe_mp_context(allow_single_thread_fork=True)

    monkeypatch.setattr(_mp_safety, "current_process_thread_count", lambda: None)
    with pytest.raises(RuntimeError, match="Threads=None"):
        _mp_safety.safe_mp_context(allow_single_thread_fork=True)


def test_configure_mp_worker_runtime_and_thp_toggle(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(_mp_safety, "disable_process_thp", lambda: calls.append("thp") or True)
    res_on = _mp_safety.configure_mp_worker_runtime(
        threads_per_worker=4,
        max_cores=16,
        disable_thp=True,
        limit_pyarrow=False,
    )
    assert res_on["threads_per_worker"] == 4
    assert res_on["omp_wait_policy"] == "PASSIVE"
    assert res_on["blas_threads"] == 1
    assert res_on["thp_disabled"] is True
    assert calls == ["thp"]
    assert _mp_safety.os.environ["OMP_NUM_THREADS"] == "4"
    assert _mp_safety.os.environ["OPENBLAS_NUM_THREADS"] == "1"
    assert _mp_safety.os.environ["OMP_WAIT_POLICY"] == "PASSIVE"

    res_off = _mp_safety.configure_mp_worker_runtime(
        threads_per_worker=2,
        disable_thp=False,
        limit_pyarrow=False,
    )
    assert res_off["thp_disabled"] is False
    assert calls == ["thp"]

    with pytest.raises(ValueError, match="max_cores"):
        _mp_safety.configure_mp_worker_runtime(threads_per_worker=17, max_cores=16)


def test_managed_shared_array_pool_unlinks_on_exception() -> None:
    import numpy as np

    arr = np.arange(16, dtype=np.float32).reshape(4, 4)
    created_name = ""
    with pytest.raises(RuntimeError, match="boom"):
        with _mp_safety.ManagedSharedArrayPool() as pool:
            spec = pool.put("X", arr)
            created_name = spec[0]
            shm = _mp_safety.open_readonly_shm(created_name)
            try:
                view = np.ndarray(spec[1], dtype=np.dtype(spec[2]), buffer=shm.buf)
                assert np.array_equal(view, arr)
            finally:
                shm.close()
            raise RuntimeError("boom")
    assert created_name
    with pytest.raises(FileNotFoundError):
        _mp_safety.shared_memory.SharedMemory(name=created_name)


def test_managed_worker_pool_budget_and_ipc_warning(monkeypatch) -> None:
    class FakeExecutor:
        def __init__(self, **_kwargs):
            self.submitted: list[tuple] = []

        def submit(self, fn, *args, **kwargs):
            self.submitted.append((fn, args, kwargs))
            return "ok"

        def map(self, fn, *iterables, **kwargs):
            return list(map(fn, *iterables))

        def shutdown(self, wait=True, *, cancel_futures=False):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

    monkeypatch.setattr(_mp_safety, "ProcessPoolExecutor", FakeExecutor)
    with pytest.raises(ValueError, match="超过账户硬上限"):
        _mp_safety.ManagedWorkerPool(workers=5, threads_per_worker=4, max_cores=16)

    with _mp_safety.ManagedWorkerPool(
        workers=4,
        threads_per_worker=4,
        max_cores=16,
        ipc_warn_bytes=1024,
    ) as pool:
        assert _mp_safety._estimate_ipc_payload_bytes((1, "x", {"a": bytearray(2048)})) == 2048
        with pytest.warns(RuntimeWarning, match="ManagedSharedArrayPool"):
            assert pool.submit(lambda x: x, bytearray(2048)) == "ok"
        import warnings

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            assert pool.submit(lambda x: x, 42) == "ok"
            assert caught == []

    with _mp_safety.ManagedWorkerPool(
        workers=2,
        threads_per_worker=2,
        ipc_warn_bytes=0,
    ) as pool_silent:
        import warnings

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            assert pool_silent.submit(lambda x: x, bytearray(4096)) == "ok"
            assert caught == []
