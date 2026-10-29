"""Capacity checks at accepted date boundaries for the T1 structural campaign."""
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
from types import SimpleNamespace
from _storage_reads import storage_read

ENVELOPE = 20_000_000_000
PENDING = 8_000_000_000
RESERVE = 20_000_000_000
CONTROL = 50 * 1024**2
HOT = 8 * 1024**3
RECONCILE_DATES = 50


def account_peak(account, *, baseline, task_bytes, envelope, pending, reserve):
    values=(baseline,task_bytes,envelope,pending,reserve)
    if any(type(value) is not int or value<0 for value in values) or task_bytes>envelope:
        raise ValueError('account storage projection has invalid byte budgets')
    used=max(account['size'],baseline+task_bytes)
    remaining=envelope-task_bytes
    return dict(conservative_bytes=used,remaining_envelope_bytes=remaining,
        planned_peak_bytes=used+remaining+pending+reserve,
        quota_bytes=account['details']['quota']['quota'])


def capacity(account, *, baseline, task_bytes, production_bytes, completed, total=601):
    if (type(completed) is not int or not 0 <= completed <= total
            or not 0 <= production_bytes <= task_bytes <= ENVELOPE):
        raise ValueError("T1 retained output exceeds its twenty-GB envelope")
    projection=account_peak(account,baseline=baseline,task_bytes=task_bytes,
        envelope=ENVELOPE,pending=PENDING,reserve=RESERVE)
    used,quota,planned_peak=(projection[key] for key in
        ('conservative_bytes','quota_bytes','planned_peak_bytes'))
    if planned_peak > quota:
        raise ValueError("T1 account admission exceeds the hard quota")
    forecast = (task_bytes + production_bytes / completed * (total - completed) * 1.25
                if completed >= 5 else None)
    if forecast is not None and forecast > ENVELOPE:
        raise ValueError("T1 five-date storage forecast exceeds its twenty-GB envelope")
    return dict(conservative_bytes=used, quota_bytes=quota, planned_peak_bytes=planned_peak,
        envelope_bytes=ENVELOPE, pending_peak_bytes=PENDING, reserve_bytes=RESERVE,
        task_bytes=task_bytes, production_bytes=production_bytes, completed_dates=completed,
        projected_retained_bytes=forecast)


def local_bytes(root):
    if not root.exists():
        return 0
    if root.is_symlink():
        raise ValueError("T1 local storage may not be a symlink")
    device, size = root.stat().st_dev, 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in [*dirs, *files]:
            path = Path(directory) / name
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or info.st_dev != device or info.st_uid != os.getuid():
                raise ValueError("T1 local storage ownership, link or device differs")
            if stat.S_ISREG(info.st_mode):
                size += info.st_size
    return size


def tree_sizes(client, prefix, *, scratch_root):
    from cleanup_wangly_s3 import tree_inventory
    local_bytes(scratch_root)
    scratch_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='inventory-', dir=scratch_root) as temporary:
        folder = Path(temporary)
        with ThreadPoolExecutor(max_workers=4) as pool:
            result = tree_inventory(SimpleNamespace(page=partial(storage_read, client.page)),
                prefix, folder, max_pages=4096, seconds=900, page_size=200, page_executor=pool)
        if not result['complete'] or result.get('error') or result.get('blocked'):
            raise ValueError('T1 full tree inventory is incomplete')
        sizes = {}
        for index in range(1, result['pages'] + 1):
            page = json.loads((folder / f'page-{index:05d}.json').read_text())
            for row in page['rows']:
                key, size = row['key'], row['bytes']
                if (not key.startswith(prefix) or key in sizes
                        or type(size) is not int or size < 0):
                    raise ValueError('T1 storage inventory has duplicate or invalid objects')
                sizes[key] = size
        if (len(sizes) != result['objects'] or len(sizes) > 12_800
                or sum(sizes.values()) != result['logical_bytes']):
            raise ValueError('T1 tree inventory totals differ')
        return sizes


class T1RetainedInventory:
    """累计单一写入方的已签收对象，定期核对整个任务前缀。"""

    def __init__(self, client, prefix, production_prefix, *, listing_client=None, full_listing=None):
        if not prefix.endswith('/') or not production_prefix.startswith(prefix):
            raise ValueError('T1 inventory prefixes differ')
        self.client, self.prefix, self.production_prefix = client, prefix, production_prefix
        self.listing_client = client if listing_client is None else listing_client
        self.full_listing = self._list if full_listing is None else full_listing
        self.sizes = None

    def _list(self, prefix):
        token, tokens, sizes = None, set(), {}
        for index in range(64):
            started = time.perf_counter()
            page = storage_read(self.listing_client.page, prefix, token=token, limit=200)
            for row in page['rows']:
                key, size = row['key'], row['bytes']
                if (not key.startswith(prefix) or key in sizes
                        or type(size) is not int or size < 0):
                    raise ValueError('T1 storage inventory has duplicate or invalid objects')
                sizes[key] = size
            if prefix == self.prefix:
                print(json.dumps(dict(storage_inventory_page=index + 1, objects=len(sizes),
                    complete=page['complete'], seconds=time.perf_counter() - started)), flush=True)
            if page['complete']:
                return sizes
            next_token = page['next_token']
            if not next_token or next_token == token or next_token in tokens:
                raise ValueError('T1 storage inventory did not advance')
            tokens.add(next_token)
            token = next_token
        raise ValueError('T1 storage inventory exceeds its bounded page count')

    def refresh(self):
        self.sizes = self.full_listing(self.prefix)

    def record(self, key, size):
        if self.sizes is None or not key.startswith(self.prefix) or type(size) is not int or size < 0:
            raise ValueError('T1 inventory publication differs')
        self.sizes[key] = size

    def update(self, day):
        if self.sizes is None or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
            raise ValueError('T1 inventory requires an admitted date')
        root = self.production_prefix
        prefixes = [root + 'daily_supports/date=' + day + '/',
                    root + 'daily_evidence/date=' + day + '/',
                    root + 'daily_logs/date=' + day + '-',
                    root + 'retries/date=' + day + '-']
        manifest = root + 'daily_supports/manifest.json'
        markers = [root + name + '/' for name in
                   ('daily_supports', 'daily_evidence', 'daily_logs', 'capacity_checks', 'retries')]
        def head(key):
            try:
                row = storage_read(self.client.head, key)
            except Exception as error:
                if key in markers and getattr(error, 'status', None) == 404:
                    return key, None
                raise
            if row['key'] != key or type(row['bytes']) is not int or row['bytes'] < 0:
                raise ValueError('T1 inventory object size differs')
            return key, row['bytes']
        with ThreadPoolExecutor(max_workers=4) as pool:
            lists = list(pool.map(self._list, prefixes))
            shared = dict(pool.map(head, [manifest, *markers]))
        updated = {key: size for key, size in self.sizes.items()
                   if not any(key.startswith(prefix) for prefix in prefixes) and key not in shared}
        for rows in lists:
            updated.update(rows)
        updated.update({key: size for key, size in shared.items() if size is not None})
        self.sizes = updated

    def reconcile(self):
        observed = self.full_listing(self.prefix)
        if observed != self.sizes:
            expected = self.sizes or {}
            changed = sorted(key for key in set(observed) | set(expected)
                             if observed.get(key) != expected.get(key))
            raise ValueError('T1 full inventory reconciliation differs: ' + repr(changed[:10]))


class T1StorageBudget:
    def __init__(self, *, output_root, scratch_root, progress_path):
        from cleanup_wangly_s3 import Objects
        from run_open5m_t1_structural_check import wangly_storage_admission
        import run_open5m_real_data_calibration as daily
        self.output, self.scratch = output_root, scratch_root
        self.task = output_root.parent
        self.control = progress_path.parent.parent
        self.durations = {}
        if (Path.home() != Path('/home/wangly')
                or self.task.parent != Path('/home/wangly/hdd-store/outputs/sirui')
                or not re.fullmatch(r'szse-t1-structural-\d{8}', self.task.name)
                or self.control != Path('/home/wangly/.local/state/sirui') / self.task.name
                or self.scratch.parent != Path('/tmp/wangly-' + self.task.name)):
            raise ValueError("T1 campaign roots differ from their owned storage boundaries")
        wangly_storage_admission(output_root)
        self.client = Objects(timeout=20)
        self.baseline = max(storage_read(self.client.account)['size'], 407_181_086_695 + 20_122_985_327)
        self.prefix = self.task.relative_to('/home/wangly/hdd-store').as_posix() + '/'
        self.production_prefix = self.output.relative_to('/home/wangly/hdd-store').as_posix() + '/'
        self.daily = daily
        listing_client = Objects(timeout=90)
        self.inventory = T1RetainedInventory(self.client, self.prefix, self.production_prefix,
            listing_client=listing_client,
            full_listing=partial(tree_sizes, listing_client, scratch_root=self.scratch))

    def checkpoint(self, rows_by_date, *, day=None, day_seconds=None):
        started = time.perf_counter()
        if day is not None:
            if day not in rows_by_date:
                raise ValueError('T1 storage date is not accepted')
            self.durations[day] = float(day_seconds)
        if not hasattr(self, 'inventory'):
            self.inventory = T1RetainedInventory(self.client, self.prefix, self.production_prefix)
        inventory = self.inventory
        full = inventory.sizes is None or day is None
        if full:
            inventory.refresh()
        else:
            inventory.update(day)
            if len(rows_by_date) % RECONCILE_DATES == 0 or len(rows_by_date) == 601:
                inventory.reconcile()
                full = True
        inventory_seconds = time.perf_counter() - started
        total_bytes = sum(inventory.sizes.values())
        production_bytes = sum(size for key, size in inventory.sizes.items() if key.startswith(self.production_prefix))
        mark = time.perf_counter()
        account = storage_read(self.client.account)
        account_seconds = time.perf_counter() - mark
        result = capacity(account, baseline=self.baseline, task_bytes=total_bytes,
            production_bytes=production_bytes, completed=len(rows_by_date))
        mark = time.perf_counter()
        quota_text = subprocess.check_output(['quota', '-w'], text=True, stderr=subprocess.PIPE)
        quota_row = next((line.split() for line in quota_text.splitlines() if re.match(r'\s*/dev/', line)), None)
        if quota_row is None:
            raise ValueError('T1 system-disk quota is unavailable')
        available = (int(quota_row[3]) - int(quota_row[1])) * 1024
        control, hot = local_bytes(self.control), local_bytes(self.scratch)
        from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
        if available < SYSTEM_FREE_RESERVE_BYTES or control > CONTROL or hot > HOT:
            raise ValueError('T1 system, control or hot-storage budget exceeded')
        local_seconds = time.perf_counter() - mark
        mark = time.perf_counter()
        missing = [date for date in rows_by_date if date not in self.durations]
        def read_timing(completed_day):
            path = self.output / 'daily_evidence' / ('date=' + completed_day) / 'collection_timing.json'
            return completed_day, self.daily.read_artifact_json(path)['collection_and_publication_wall_seconds']
        if missing:
            with ThreadPoolExecutor(max_workers=min(8, len(missing))) as readers:
                self.durations.update(readers.map(read_timing, missing))
        timing_seconds = time.perf_counter() - mark
        measured = sum(self.durations.values())
        result.update(time=datetime.now(timezone.utc).isoformat(), date=day, objects=len(inventory.sizes),
            system_available_bytes=available, control_bytes=control, hot_boundary_bytes=hot,
            measured_date_count=len(self.durations), measured_collection_seconds=measured,
            projected_collection_seconds=(measured / len(self.durations) * 601
                if len(self.durations) >= 10 and getattr(self, 'collection_day_concurrency', 1) == 1 else None),
            projection_boundary='sum of per-date latencies; overlapping dates do not define elapsed throughput',
            collection_day_concurrency=getattr(self, 'collection_day_concurrency', 1),
            inventory_method='full-reconciliation' if full else 'accepted-day-incremental',
            checkpoint_seconds=dict(inventory=inventory_seconds, account=account_seconds,
                local=local_seconds, historical_timings=timing_seconds,
                before_receipt_publication=time.perf_counter() - started),
            inventory_boundary='before current capacity receipt publication')
        path = self.output / 'capacity_checks' / ((day or 'admission') + '.json')
        self.daily.atomic_write_json(path, result)
        from algobench.ml.contracts import canonical_json_bytes
        inventory.record(self.production_prefix + path.relative_to(self.output).as_posix(),
                         len(canonical_json_bytes(result)) + 1)
        return result
