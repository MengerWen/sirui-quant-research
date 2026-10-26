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
    def page(prefix, *, token, limit):
        assert limit == 200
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


def inventory_fixture():
    from types import SimpleNamespace
    import _open5m_t1_storage as storage
    prefix = 'outputs/task/'
    production = prefix + 'run/'
    objects = {prefix + 'reference': 11, production + 'daily_supports/manifest.json': 12,
               production + 'daily_supports/date=2024-01-02/day_pack.arrow': 100,
               production + 'daily_evidence/date=2024-01-02/trace.gz': 20}
    calls = []
    def page(key, *, token=None, limit=200):
        calls.append(key)
        return dict(rows=[dict(key=k, bytes=v) for k, v in sorted(objects.items()) if k.startswith(key)],
                    complete=True, next_token=None)
    def head(key):
        from cleanup_wangly_s3 import StorageError
        if key not in objects:
            raise StorageError(404, 'NoSuchKey')
        return dict(key=key, bytes=objects[key])
    inventory = storage.T1RetainedInventory(SimpleNamespace(page=page, head=head), prefix, production)
    return inventory, objects, calls, prefix, production


def test_accepted_day_updates_only_its_objects_and_shared_manifest():
    inventory, objects, calls, prefix, production = inventory_fixture()
    inventory.refresh()
    objects.update({production + 'daily_supports/manifest.json': 22,
                    production + 'daily_supports/date=2024-01-03/day_pack.arrow': 120,
                    production + 'daily_evidence/date=2024-01-03/extra.json': 9,
                    production + 'daily_logs/date=2024-01-03-attempt=01.log': 5})
    inventory.update('2024-01-03')
    assert inventory.sizes == objects
    assert calls.count(prefix) == 1
    inventory.reconcile()
    assert inventory.sizes == objects


def test_inventory_uses_dedicated_listing_client_and_original_head_client():
    from types import SimpleNamespace
    inventory, objects, calls, _, _ = inventory_fixture()
    page = inventory.client.page
    listing_calls = []
    head_calls = []
    head = inventory.client.head
    def list_page(prefix, **kwargs):
        listing_calls.append(prefix)
        return page(prefix, **kwargs)
    def read_head(key):
        head_calls.append(key)
        return head(key)
    inventory = type(inventory)(SimpleNamespace(head=read_head), inventory.prefix,
        inventory.production_prefix, listing_client=SimpleNamespace(page=list_page))
    inventory.refresh()
    inventory.update('2024-01-02')
    inventory.reconcile()
    assert inventory.sizes == objects
    assert len(listing_calls) == 6
    assert len(head_calls) == 6


def tree_fixture(objects):
    from types import SimpleNamespace
    def page(prefix, *, token=None, delimiter=None, limit=None):
        assert token is None and delimiter == '/' and limit == 200
        rows, children = [], set()
        for key, size in sorted(objects.items()):
            if not key.startswith(prefix):
                continue
            relative = key[len(prefix):]
            if '/' in relative:
                children.add(prefix + relative.split('/', 1)[0] + '/')
            else:
                rows.append(dict(key=key, bytes=size))
        return dict(rows=rows, children=sorted(children), complete=True, next_token=None)
    return SimpleNamespace(page=page)


def test_tree_inventory_keeps_directory_markers_and_all_nested_objects(tmp_path):
    import _open5m_t1_storage as storage
    prefix = 'outputs/sirui/t1-test/'
    objects = {prefix: 0, prefix + 'manifest.json': 10, prefix + 'date=2026-04-15/': 0,
               prefix + 'date=2026-04-15/pack.arrow': 200,
               prefix + 'date=2026-04-16/receipt.json': 30}
    assert storage.tree_sizes(tree_fixture(objects), prefix, scratch_root=tmp_path) == objects
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('size', [-1, 1.5])
def test_tree_inventory_rejects_invalid_sizes(tmp_path, size):
    import _open5m_t1_storage as storage
    prefix = 'outputs/sirui/t1-test/'
    with pytest.raises(ValueError, match='invalid objects'):
        storage.tree_sizes(tree_fixture({prefix + 'pack': size}), prefix, scratch_root=tmp_path)
    assert not list(tmp_path.iterdir())


def test_incomplete_tree_does_not_replace_accepted_inventory(tmp_path):
    from functools import partial
    import _open5m_t1_storage as storage
    from cleanup_wangly_s3 import StorageError
    prefix = 'outputs/sirui/t1-test/'
    objects = {prefix + 'manifest.json': 10, prefix + 'day/pack': 200}
    client = tree_fixture(objects)
    inventory = storage.T1RetainedInventory(client, prefix, prefix,
        full_listing=partial(storage.tree_sizes, client, scratch_root=tmp_path))
    inventory.refresh()
    original = client.page
    def page(current, **kwargs):
        if current.endswith('day/'):
            raise StorageError(403, 'AccessDenied')
        return original(current, **kwargs)
    client.page = page
    with pytest.raises(ValueError, match='incomplete'):
        inventory.refresh()
    assert inventory.sizes == objects
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('change', ['new', 'removed', 'resized'])
def test_full_reconciliation_rejects_unregistered_changes(change):
    inventory, objects, _, prefix, _ = inventory_fixture()
    inventory.refresh()
    if change == 'new':
        objects[prefix + 'unexpected'] = 17
    elif change == 'removed':
        del objects[prefix + 'reference']
    else:
        objects[prefix + 'reference'] += 1
    with pytest.raises(ValueError, match='reconciliation'):
        inventory.reconcile()


def test_failed_incremental_read_does_not_commit_partial_inventory():
    inventory, objects, _, _, production = inventory_fixture()
    inventory.refresh()
    before = dict(inventory.sizes)
    from cleanup_wangly_s3 import StorageError
    del objects[production + 'daily_supports/manifest.json']
    with pytest.raises(StorageError):
        inventory.update('2024-01-03')
    assert inventory.sizes == before


def test_capacity_receipt_is_counted_once_and_replaced_by_exact_size():
    inventory, objects, _, _, production = inventory_fixture()
    inventory.refresh()
    key = production + 'capacity_checks/admission.json'
    inventory.record(key, 80)
    inventory.record(key, 90)
    objects[key] = 90
    inventory.reconcile()
    assert inventory.sizes == objects


def test_checkpoint_counts_published_receipts_and_reconciles_at_fifty_dates(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from algobench.ml.contracts import canonical_json_bytes
    import _open5m_t1_storage as storage
    inventory, objects, calls, prefix, production = inventory_fixture()
    monkeypatch.setattr(storage, 'local_bytes', lambda _: 0)
    monkeypatch.setattr(storage.subprocess, 'check_output', lambda *a, **k: '/dev/sdi2 1 10000000 10000000')
    budget = storage.T1StorageBudget.__new__(storage.T1StorageBudget)
    budget.inventory = inventory
    budget.client = SimpleNamespace(account=account)
    budget.prefix, budget.production_prefix = prefix, production
    budget.baseline = 427_000_000_000
    budget.output = budget.control = budget.scratch = tmp_path
    dates = {f'2024-{i//28+1:02d}-{i%28+1:02d}': {} for i in range(50)}
    budget.durations = dict.fromkeys(dates, 2.)
    def publish(path, value):
        objects[production + path.relative_to(tmp_path).as_posix()] = len(canonical_json_bytes(value)) + 1
    budget.daily = SimpleNamespace(atomic_write_json=publish)
    budget.checkpoint(dict(list(dates.items())[:-1]))
    assert inventory.sizes == objects
    last = list(dates)[-1]
    objects[production + 'daily_supports/date=' + last + '/day_pack.arrow'] = 71
    result = budget.checkpoint(dates, day=last, day_seconds=2.)
    assert result['inventory_method'] == 'full-reconciliation'
    assert calls.count(prefix) == 2
    assert inventory.sizes == objects
    inventory.reconcile()


@pytest.mark.parametrize('row', [dict(key='outside/object', bytes=1),
                              dict(key='outputs/task/object', bytes=-1),
                              dict(key='outputs/task/object', bytes=1.5)])
def test_inventory_rejects_invalid_objects(row):
    inventory, _, _, _, _ = inventory_fixture()
    inventory.client.page = lambda *a, **k: dict(rows=[row], complete=True, next_token=None)
    with pytest.raises(ValueError, match='invalid objects'):
        inventory.refresh()


def test_live_local_inventory_tolerates_atomic_file_replacement(tmp_path,monkeypatch):
    import _open5m_t1_storage as storage
    from pathlib import Path
    import os
    first, second=tmp_path/'removed',tmp_path/'retained'
    first.write_bytes(b'123'); second.write_bytes(b'1234')
    original=Path.lstat
    def lstat(path,*a,**kw):
        if path==first: raise FileNotFoundError(str(path))
        return original(path,*a,**kw)
    monkeypatch.setattr(Path,'lstat',lstat)
    if not hasattr(os,'getuid'): monkeypatch.setattr(os,'getuid',lambda:second.stat().st_uid,raising=False)
    assert storage.local_bytes(tmp_path)==4
