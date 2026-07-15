from __future__ import annotations

import inspect

import clusterlob.run as run_module


def test_raw_like_prepared_cache_is_disabled() -> None:
    source = inspect.getsource(run_module)

    assert "prepared_cache" not in source
    assert "standardized.parquet" not in source
    assert "order_features.parquet" not in source
    assert "event_records.parquet" not in source
    assert 'if name == "events"' in source
    assert "_write_prepared_cache" not in source
    assert "_read_prepared_cache" not in source
