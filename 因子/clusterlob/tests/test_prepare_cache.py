from __future__ import annotations

import shutil
from pathlib import Path

import pandas as pd

from clusterlob.book_state import ReplayResult
from clusterlob.run import _prepared_cache_exists, _read_prepared_cache, _write_prepared_cache
from clusterlob.standardize import StandardizeStats


def test_prepared_cache_roundtrip() -> None:
    cache_dir = Path("tests/_tmp_prepared_cache")
    if cache_dir.exists():
        shutil.rmtree(cache_dir)
    standardized = pd.DataFrame(
        {
            "code": ["000001", "000001"],
            "date": ["2024-01-02", "2024-01-02"],
            "order_id": [1, 2],
            "seq": [1, 2],
            "channel_no": [1, 1],
            "side": ["B", "S"],
            "price_tick": [100, 102],
            "qty": [10, 20],
            "ord_type": ["L", "L"],
            "data_time": pd.to_datetime(["2024-01-02 09:30:00", "2024-01-02 09:30:01"]),
            "eligible_for_cluster": [False, True],
        }
    )
    event_records = pd.DataFrame(
        {
            "order_id": [1, 2],
            "event_type": ["add", "add"],
            "qty": [10, 20],
            "data_time": pd.to_datetime(["2024-01-02 09:30:00", "2024-01-02 09:30:01"]),
        }
    )
    replay = ReplayResult(
        order_features=standardized,
        event_records=event_records,
        midpoints=pd.DataFrame({"data_time": standardized["data_time"], "mid_tick": [101.0, 101.0]}),
        lifecycle=pd.DataFrame(),
        quality={"code": "000001", "date": "2024-01-02", "n_events": 2},
    )
    prepared = {
        "replay": replay,
        "standardized": standardized,
        "eligible": standardized[standardized["eligible_for_cluster"]],
        "standardize_stats": StandardizeStats(degenerate_std={"V": 0}, insufficient_rows=1),
    }

    try:
        _write_prepared_cache(cache_dir, prepared)
        assert _prepared_cache_exists(cache_dir)
        loaded = _read_prepared_cache(cache_dir)

        assert len(loaded["standardized"]) == 2
        assert len(loaded["eligible"]) == 1
        assert loaded["replay"].quality["n_events"] == 2
        assert loaded["standardize_stats"].insufficient_rows == 1
    finally:
        if cache_dir.exists():
            shutil.rmtree(cache_dir)
