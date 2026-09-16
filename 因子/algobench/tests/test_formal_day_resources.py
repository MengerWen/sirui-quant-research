from pathlib import Path
import json

import pytest

from algobench.formal_day_resources import choose_day_workers, load_day_resource_policy, SCHEMA


def choose(rows, known_heavy=False):
    return choose_day_workers(rows, default_workers=16, memory_bytes=60 * 1024**3,
        bytes_per_row=20000, worker_overhead_bytes=512 * 1024**2, known_heavy=known_heavy)


def test_ordinary_dates_retain_sixteen_workers():
    workers, estimate = choose([100000] * 40)
    assert workers == 16
    assert estimate == 16 * (100000 * 20000 + 512 * 1024**2)


def test_concentrated_heavy_stocks_reduce_daily_concurrency():
    workers, estimate = choose([400000] * 16 + [1000] * 2000)
    assert workers == 4
    assert estimate < 60 * 1024**3
    assert choose([100000] * 40, known_heavy=True)[0] == 8


def test_unbounded_single_stock_is_rejected():
    with pytest.raises(ValueError, match="even one stock"):
        choose([4000000])


@pytest.mark.parametrize("complete,days", [(False, []), (True, []), (True, [{"date": "2026-01-13", "compute_workers": 17}])])
def test_policy_rejects_incomplete_or_invalid_day_schedule(tmp_path, complete, days):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"schema_version": SCHEMA, "complete": complete, "days": days}))
    with pytest.raises(ValueError):
        load_day_resource_policy(path)
