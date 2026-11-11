"""Replay the registered baselines with the F1–F9 execution rules."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess

import _bootstrap
import pyarrow as pa

from algobench.durable_control import durable_json
from algobench.ml.contracts import ContractError
from baseline_fill_inputs import FillInputs, open_book_stage
from replay_baseline_d2e_fills import (
    MARKETS, ROOT, active_monotonic, client, publish, quota, scope_sample, w5,
)


OUTPUT_LIMIT = 512 << 20
HOT_LIMIT = 1 << 30


def verify_context(args):
    account = Path.home().name
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    branch = subprocess.check_output(['git', 'branch', '--show-current'], text=True).strip()
    dirty = subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all'], text=True)
    if account not in MARKETS or Path.cwd() != ROOT or revision != args.revision or branch != 'main' or dirty:
        raise ContractError('Use the clean, published account checkout')
    scope = w5.queue.scope_path()
    cpu, period = map(int, (scope / 'cpu.max').read_text().split())
    memory = int((scope / 'memory.max').read_text())
    if cpu > 16 * period or memory != 100 << 30 or int((scope / 'memory.swap.max').read_text()):
        raise ContractError('Use a guarded scope within the account resource limits')
    control = args.control.resolve()
    if control.parent != Path('/tmp') or not control.name.startswith(f'{account}-d2e-fill-f1f9-'):
        raise ContractError('Use an account-specific control path under /tmp')
    output = Path.home() / 'hdd-store/outputs/sirui' / control.name
    objects = client(account)
    info = objects.account()
    ext4 = quota()['available_bytes']
    hot = shutil.disk_usage('/tmp').free
    if (info['size'] + OUTPUT_LIMIT + (1 << 30) > info['details']['quota']['quota']
            or ext4 < (1 << 30) + (8 << 20) or hot < HOT_LIMIT):
        raise ContractError('Insufficient S3, personal system disk or hot storage headroom')
    return account, control, output, objects, dict(cores=cpu / period, memory=memory,
        account_bytes=info['size'], account_limit=info['details']['quota']['quota'],
        ext4_free=ext4, hot_free=hot)


def require_frozen_gate(control):
    guard = control / 'verify.guard'
    log = control / 'verify.log'
    if not guard.is_file() or not log.is_file():
        raise ContractError('Original registration verification is required')
    messages = [json.loads(line) for line in log.read_text().splitlines() if line.startswith('{')]
    gate = [row for row in messages if row.get('event') == 'inventory' and row.get('original_cells') == 48]
    if len(gate) != 1 or len([row for row in messages if row.get('event') == 'original_verified']) != 6:
        raise ContractError('The original registration verification did not complete')
    return gate[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', type=Path, required=True)
    parser.add_argument('--pilot', action='store_true')
    args = parser.parse_args()
    account, control, output, objects, admission = verify_context(args)
    gate = require_frozen_gate(control)
    pa.set_cpu_count(4)
    pa.set_io_thread_count(1)
    started = active_monotonic()
    inputs = FillInputs(account, control)
    coverages = inputs.registry['coverage']
    days = [d for d in inputs.dates if coverages['oof']['start'] <= d <= coverages['test_unseen']['end']]
    if args.pilot:
        days = ['2024-07-01', '2025-11-03', '2026-10-30']
    totals = open_book_stage(inputs, days, control, output, objects, publish, pilot=args.pilot)
    summary = dict(account=account, revision=args.revision, inputs=inputs.identity, original=gate,
        admission=admission, scope=scope_sample(), elapsed=active_monotonic()-started, totals=totals)
    report = control / 'open-book-summary.json'
    durable_json(report, summary)
    print(json.dumps(dict(event='open_book_complete', **summary)), flush=True)


if __name__ == '__main__':
    main()
