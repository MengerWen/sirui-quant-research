from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock

import pytest

from algobench.formal_f40_execution import weighted_file_slots


def test_weighted_slots_admit_independent_graphs_and_bound_the_total(tmp_path):
    path = tmp_path / "matching.lock"
    first_ready, release, light_ready, heavy_ready = Event(), Event(), Event(), Event()
    state_lock = Lock()
    state = {"active": 0, "peak": 0}

    def work(required, ready):
        with weighted_file_slots(path, required=required, capacity=3):
            with state_lock:
                state["active"] += required
                state["peak"] = max(state["peak"], state["active"])
                assert state["active"] <= 3
            ready.set()
            assert release.wait(5)
            with state_lock:
                state["active"] -= required

    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(work, 2, first_ready)
        assert first_ready.wait(3)
        light = pool.submit(work, 1, light_ready)
        heavy = pool.submit(work, 2, heavy_ready)
        try:
            assert light_ready.wait(3), "剩余名额应允许独立图并行"
            assert not heavy_ready.is_set(), "内存不足时不能越过准入"
        finally:
            release.set()
        for future in (first, light, heavy):
            future.result()
    assert state == {"active": 0, "peak": 3}


def test_weighted_slots_release_all_reservations_on_failure(tmp_path):
    path = tmp_path / "matching.lock"
    with pytest.raises(RuntimeError):
        with weighted_file_slots(path, required=3, capacity=3):
            raise RuntimeError("计算失败")
    with weighted_file_slots(path, required=3, capacity=3):
        pass


@pytest.mark.parametrize("required,capacity", [(0, 3), (4, 3), (1, 0), (True, 3)])
def test_impossible_memory_admission_fails_before_waiting(tmp_path, required, capacity):
    with pytest.raises(ValueError):
        with weighted_file_slots(tmp_path / "matching.lock", required=required, capacity=capacity):
            pytest.fail("无效预算不能进入计算")


def test_current_worker_initialization_pins_both_memory_budgets(tmp_path, monkeypatch):
    import sys
    from pathlib import Path
    from algobench.formal_f40_execution import current_f40_execution
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    from calibrate_open5m_f40_stages import _initialize_f40_worker
    for name in ("SIRUI_F40_MATCH_LOCK", "SIRUI_F40_COMPONENT_WORKERS", "SIRUI_F40_MATCH_MEMORY_BYTES", "SIRUI_F40_CANDIDATE_MEMORY_BYTES"):
        monkeypatch.setenv(name, "0")
    path = str(tmp_path / "matching.lock")
    _initialize_f40_worker(path)
    actual = current_f40_execution()
    assert actual.matching_lock == path
    assert actual.matching_memory_bytes == 48 * 1024**3
    assert actual.candidate_memory_bytes == 512 * 1024**2
    import pyarrow as pa
    assert pa.cpu_count() == 1
    assert pa.io_thread_count() == 1
