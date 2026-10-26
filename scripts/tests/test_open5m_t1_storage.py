from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _open5m_t1_storage import capacity, ENVELOPE, PENDING, RESERVE


def account(size=250_000_000_000, quota=500_000_000_000):
    return dict(size=size, details=dict(quota=dict(quota=quota)))


def test_capacity_reserves_all_growth_and_accounts_for_lagging_summary():
    result = capacity(account(), baseline=427_000_000_000, task_bytes=2_000_000_000,
        production_bytes=1_000_000_000, completed=100)
    assert result['conservative_bytes'] == 429_000_000_000
    assert result['planned_peak_bytes'] == 427_000_000_000 + ENVELOPE + PENDING + RESERVE
    assert result['projected_retained_bytes'] == 2_000_000_000 + 10_000_000 * 501 * 1.25


@pytest.mark.parametrize('change', [dict(completed=5, production_bytes=150_000_000),
    dict(task_bytes=ENVELOPE+1), dict(baseline=480_000_000_000), dict(completed=602)])
def test_capacity_stops_on_actual_growth_projection_or_account_failure(change):
    args=dict(baseline=427_000_000_000, task_bytes=1_000_000_000, production_bytes=20_000_000, completed=4)
    args.update(change)
    with pytest.raises(ValueError):
        capacity(account(), **args)


def test_capacity_records_first_four_dates_without_using_an_unmeasured_forecast():
    result=capacity(account(), baseline=427_000_000_000, task_bytes=1_000_000_000,
        production_bytes=150_000_000, completed=4)
    assert result['projected_retained_bytes'] is None


def test_checkpoint_retries_same_page_and_accounts_each_object_once(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import _open5m_t1_storage as storage
    import _storage_reads
    from cleanup_wangly_s3 import StorageError
    tokens = []
    account_calls = []
    def page(prefix, *, token):
        tokens.append(token)
        if len(tokens) == 2:
            raise StorageError(0, 'TimeoutError')
        return dict(rows=[dict(key=prefix + ('a' if token is None else 'b'), bytes=10)],
                    complete=token is not None, next_token='second')
    def read_account():
        account_calls.append(1)
        if len(account_calls) == 1:
            raise StorageError(503, 'SlowDown')
        return account()
    monkeypatch.setattr(_storage_reads.time, 'sleep', lambda _: None)
    monkeypatch.setattr(storage.subprocess, 'check_output', lambda *a, **k: '/dev/sdi2 1 10000000 10000000')
    budget = storage.T1StorageBudget.__new__(storage.T1StorageBudget)
    budget.client = SimpleNamespace(page=page, account=read_account)
    budget.prefix = budget.production_prefix = 'outputs/task/'
    budget.baseline = 427_000_000_000
    budget.output = budget.control = budget.scratch = tmp_path
    budget.durations = {'2024-01-02': 2.0}
    written = []
    budget.daily = SimpleNamespace(atomic_write_json=lambda path, value: written.append(value))
    result = budget.checkpoint({'2024-01-02': {}}, day='2024-01-02', day_seconds=2)
    assert tokens == [None, 'second', 'second']
    assert len(account_calls) == 2
    assert result['task_bytes'] == result['production_bytes'] == 20
    assert result['objects'] == 2
    assert written == [result]
