import weakref
from types import SimpleNamespace

import numpy as np
import pytest

from algobench.formal_panel import FormalPanelConsumer


@pytest.mark.parametrize("failed", [False, True])
def test_worker_reclaims_after_stock_arrays_leave_scope(monkeypatch, failed):
    import algobench.formal_worker_memory as memory
    from algobench.formal_f40_execution import current_f40_execution
    from algobench.formal_pair_batch_execution import current_pair_batch_execution
    references = []
    calls = []
    output = object()

    def consume(self, item):
        values = np.ones(100)
        references.append(weakref.ref(values))
        if failed:
            raise ValueError("stock failure")
        return output

    def reclaim(**kwargs):
        assert kwargs == {"minimum_resident_bytes": 0}
        calls.append(True)
        if not failed:
            assert references[0]() is None
        return {}

    monkeypatch.setattr(FormalPanelConsumer, "_consume", consume)
    monkeypatch.setattr(memory, "reclaim_worker_memory", reclaim)
    consumer = object.__new__(FormalPanelConsumer)
    object.__setattr__(consumer, "f40_resources", current_f40_execution())
    object.__setattr__(consumer, "pair_batch_resources", current_pair_batch_execution())
    object.__setattr__(consumer, "release_worker_memory", True)
    item = SimpleNamespace(date="2026-01-13", code="002195")
    if failed:
        with pytest.raises(ValueError, match="stock failure"):
            consumer(item)
    else:
        assert consumer(item) is output
    assert calls == [True]


def test_reclaim_releases_unreachable_cycles_before_allocator_pools(monkeypatch):
    import algobench.formal_worker_memory as memory
    calls = []
    monkeypatch.setattr(memory.gc, "collect", lambda: calls.append("cycles") or 3)
    monkeypatch.setattr(memory, "_release_arrow", lambda: calls.append("arrow"))
    monkeypatch.setattr(memory, "_trim_allocator", lambda: calls.append("glibc") or 1)
    monkeypatch.setattr(memory, "_resident_bytes", lambda: 4096)
    result = memory.reclaim_worker_memory()
    assert calls == ["cycles", "arrow", "glibc"]
    assert result["collected_objects"] == 3
    assert result["malloc_trim_result"] == 1
    assert result["resident_before_bytes"] == result["resident_after_bytes"] == 4096


def test_real_allocator_reclaim_preserves_live_values_and_collects_dead_cycles():
    import pyarrow as pa
    from algobench.formal_worker_memory import reclaim_worker_memory

    class Cycle:
        pass

    values = np.arange(1000, dtype=np.int64)
    table = pa.table({"value": values})
    dead = Cycle()
    dead.self = dead
    dead.array = np.ones(1000)
    reference = weakref.ref(dead.array)
    del dead
    result = reclaim_worker_memory()
    assert reference() is None
    np.testing.assert_array_equal(values, np.arange(1000))
    assert table.column("value").to_pylist() == list(range(1000))
    assert result["reclaim_seconds"] >= 0


def test_reclaim_threshold_releases_at_boundary_and_when_rss_is_unavailable(monkeypatch):
    import algobench.formal_worker_memory as memory
    calls = []
    monkeypatch.setattr(memory.gc, "collect", lambda: calls.append("cycles") or 0)
    monkeypatch.setattr(memory, "_release_arrow", lambda: None)
    monkeypatch.setattr(memory, "_trim_allocator", lambda: 1)
    monkeypatch.setattr(memory, "_resident_bytes", lambda: 1023)
    assert memory.reclaim_worker_memory(minimum_resident_bytes=1024)["reclaimed"] is False
    assert calls == []
    monkeypatch.setattr(memory, "_resident_bytes", lambda: 1024)
    assert memory.reclaim_worker_memory(minimum_resident_bytes=1024)["reclaimed"] is True
    monkeypatch.setattr(memory, "_resident_bytes", lambda: None)
    assert memory.reclaim_worker_memory(minimum_resident_bytes=1024)["reclaimed"] is True
    assert calls == ["cycles", "cycles"]
    with pytest.raises(ValueError, match="nonnegative"):
        memory.reclaim_worker_memory(minimum_resident_bytes=-1)
