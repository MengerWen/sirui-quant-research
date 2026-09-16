"""完整日级提交后的主进程回收边界。"""

import weakref

import numpy as np
import pytest


@pytest.mark.parametrize("failed", [False, True])
def test_verified_day_reclaims_after_retirement_returns(monkeypatch, failed):
    import algobench.formal_worker_memory as memory
    from algobench.formal_raw_bank_startup import retire_day_with_memory_reclaim
    events = []
    references = []
    record = {"date": "2026-01-09", "retention_reference": {"sha256": "frozen"}}

    def retirement(manifest):
        values = np.ones(100)
        references.append(weakref.ref(values))
        events.extend(["verified", "released"])
        if failed:
            raise ValueError("提交未完成")
        return record

    def reclaim():
        assert references[0]() is None
        events.append("reclaimed")
        return {"resident_before_bytes": 4096, "resident_after_bytes": 1024}

    monkeypatch.setattr(memory, "reclaim_worker_memory", reclaim)
    if failed:
        with pytest.raises(ValueError, match="提交未完成"):
            retire_day_with_memory_reclaim(retirement, {"date": "2026-01-09"})
        assert events == ["verified", "released"]
    else:
        assert retire_day_with_memory_reclaim(retirement, {"date": "2026-01-09"}) is record
        assert events == ["verified", "released", "reclaimed"]


def test_verified_day_real_reclaim_preserves_next_day_live_values(capsys):
    import pyarrow as pa
    from algobench.formal_raw_bank_startup import retire_day_with_memory_reclaim
    values = np.arange(1000, dtype=np.int64)
    table = pa.table({"value": values})
    record = {"date": "2026-01-09"}
    assert retire_day_with_memory_reclaim(lambda manifest: record, record) is record
    np.testing.assert_array_equal(values, np.arange(1000))
    assert table.column("value").to_pylist() == list(range(1000))
    assert '"event": "parent_memory_reclaimed"' in capsys.readouterr().out
