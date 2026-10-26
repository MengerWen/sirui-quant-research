"""只读核对 T1 全量盘点与单日增量盘点的账目及耗时。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

import _bootstrap  # noqa: F401
from _open5m_t1_storage import T1RetainedInventory, capacity
from _storage_reads import storage_read
from cleanup_calibration_storage import no_references
from cleanup_wangly_s3 import Objects
from algobench.durable_control import durable_json
from algobench.formal_factor_resources import observe_scope_resources


def run(args):
    root = Path(__file__).resolve().parents[1]
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    resources = observe_scope_resources()
    output = args.output_root
    if (revision != args.expected_revision or Path.home() != Path('/home/wangly')
            or resources['cpu_cores'] != 16 or resources['memory_max_bytes'] != 100 * 1024**3
            or output.parent.parent != Path('/home/wangly/hdd-store/outputs/sirui')
            or args.result.parent.parent != Path('/home/wangly/.local/state/sirui') / output.parent.name):
        raise ValueError('T1 benchmark execution or storage boundary differs')
    ancestors, pid = [], os.getppid()
    while pid > 1:
        ancestors.append(pid)
        status = Path('/proc') / str(pid) / 'status'
        fields = dict(line.split(':', 1) for line in status.read_text().splitlines() if ':' in line)
        pid = int(fields['PPid'])
    no_references([output], ignored_command_pids=ancestors)
    progress = json.loads(args.progress_path.read_text())
    dates = progress['completed_dates']
    if not dates or len(dates) != progress['completed_date_count']:
        raise ValueError('T1 benchmark requires an accepted date boundary')
    client = Objects(timeout=20)
    prefix = output.parent.relative_to('/home/wangly/hdd-store').as_posix() + '/'
    production = output.relative_to('/home/wangly/hdd-store').as_posix() + '/'
    inventory = T1RetainedInventory(client, prefix, production)
    start = time.perf_counter()
    inventory.refresh()
    full_seconds = time.perf_counter() - start
    expected = dict(inventory.sizes)
    incremental = []
    for _ in range(3):
        start = time.perf_counter()
        inventory.update(dates[-1])
        incremental.append(time.perf_counter() - start)
        if inventory.sizes != expected:
            raise ValueError('T1 incremental inventory differs from its full reference')
    start = time.perf_counter()
    inventory.reconcile()
    reconciliation_seconds = time.perf_counter() - start
    account = storage_read(client.account)
    totals = dict(task_bytes=sum(expected.values()),
                  production_bytes=sum(size for key, size in expected.items() if key.startswith(production)))
    result = dict(status='passed', revision=revision, output_root=str(output), date=dates[-1],
        completed_dates=len(dates), objects=len(expected), **totals,
        inventory_sha256=hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest(),
        full_inventory_seconds=full_seconds, incremental_seconds=incremental,
        full_reconciliation_seconds=reconciliation_seconds,
        exact_key_and_byte_equality=True, capacity=capacity(account,
            baseline=max(account['size'], 407_181_086_695 + 20_122_985_327),
            completed=len(dates), **totals), resources=resources,
        measurement_boundary='native metadata reads; no SQL, payload reads or capacity receipt writes')
    durable_json(args.result, result)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('output-root', 'progress-path', 'result'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--expected-revision', required=True)
    raise SystemExit(run(parser.parse_args()))
