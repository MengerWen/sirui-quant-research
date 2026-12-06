"""Extend a signed SZSE workload campaign using the pinned collector and guard."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

from algobench.artifact_io import ObjectPublication
from cleanup_s3_retired_trials import client
from measure_szse_intraday_workload_campaign import (
    CUTOFFS, METRICS, encode, require, restore, sha256, unpack_inputs, upload_json,
)
from snapshot.account_sql import account_sql_limit, configure_account_sql
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES


ZONE = ZoneInfo('Asia/Shanghai')
BASE_SLOTS, RUN_SLOTS = 2, 8
RUN_ARGS = ('--account-slots', str(RUN_SLOTS), '--lanes', '3', '--stock-workers', '3', '--query-workers', '3')
BINARIES = {'collector_sha256': 'collect_szse_intraday_workload',
            'library_sha256': 'libszse_intraday_counts.so', 'prepared_mysql_sha256': 'doris_prepared_mysql'}


def revision():
    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()


def event(name, **fields):
    print(json.dumps(dict(event=name, **fields), separators=(',', ':')), flush=True)


def verify_group(publication, root, expected_header, expected_summary, wanted=None, *, content=False):
    header, run_sha = publication.read_json(root / 'run.json', with_sha256=True)
    summary, summary_sha = publication.read_json(root / 'complete.json', with_sha256=True)
    require(not expected_summary or summary_sha == expected_summary, f'{root} summary SHA differs')
    require(all(header[k] == v for k, v in expected_header.items()) and summary['run_sha256'] == run_sha,
            f'{root} execution identity differs')
    require(summary['cutoffs'] == CUTOFFS and summary['metrics'] == METRICS, f'{root} science contract differs')
    days = set(summary['accepted'])
    require(len(header['dates']) == len(days) and set(header['dates']) == days, f'{root} date coverage differs')
    require({path.stem for path in publication.json_paths(root / 'accepted')} == days,
            f'{root} stored receipt coverage differs')
    selected = sorted(days if wanted is None else days & wanted)

    def read(day):
        receipt = (restore(day, run_sha, publication, root) if content else
                   publication.read_json(root / 'accepted' / f'{day}.json'))
        accepted = summary['accepted'][day]
        keys = ('rows', 'result_sha256', 'science_sha256', 'missing_with_l1')
        require(receipt['date'] == day and receipt['run_sha256'] == run_sha
                and all(receipt[k] == accepted[k] for k in keys), f'{day} durable receipt differs')
        return receipt

    with ThreadPoolExecutor(max_workers=6) as workers:
        receipts = list(workers.map(read, selected))
    return run_sha, summary_sha, receipts


def capacity():
    account = client('wangly').account()
    quota = account['details']['quota']['quota']
    used = account['size']
    reserve = 20 * 1024**3
    requested = 3 * 1024**3
    require(used + reserve + requested < quota, 'S3 capacity below extension admission budget')
    quota_rows = subprocess.run(['quota', '-w'], capture_output=True, text=True).stdout.splitlines()
    row = next(line.split() for line in quota_rows if line.lstrip().startswith('/dev/'))
    disk_free = (int(row[3]) - int(row[1])) * 1024
    require(disk_free >= SYSTEM_FREE_RESERVE_BYTES + 32 * 1024**2, 'system disk reserve exceeded')
    return dict(used=used, quota=quota, reserved=reserve, planned_addition=requested, disk_free=disk_free)


def make_plan(args, publication):
    require(revision() == args.revision, 'pinned collector revision differs')
    require(account_sql_limit() == BASE_SLOTS, 'account is not at its expected idle SQL limit')
    require(not publication.directory_has_entries(args.output), 'extension output root already exists')
    calendar = json.loads(args.calendar.read_bytes())['dates']
    require(len(calendar) == 683 and calendar == sorted(set(calendar)), 'expected the 683-date calendar')
    expected = {key: sha256((args.binary_dir / name).read_bytes()) for key, name in BINARIES.items()}
    expected.update(revision=args.revision, cutoffs=CUTOFFS, account_slots=RUN_SLOTS, lanes=3,
                    query_workers=3, stock_workers=3,
                    launcher_sha256=sha256(Path('scripts/measure_szse_intraday_workload_campaign.py').read_bytes()))
    reused = set()
    groups = []
    for path, digest in args.reuse:
        root = Path(path)
        run_sha, complete_sha, receipts = verify_group(publication, root, expected, digest,
                                                       set(calendar) - reused, content=True)
        frozen = publication.read_json(root / 'inputs' / 'input.json')
        header = publication.read_json(root / 'run.json')
        require(header['input_sha256'] == sha256(encode(frozen)), f'{root} frozen input SHA differs')
        _, picks, counts = unpack_inputs(frozen, publication, args.control)
        require(set(header['dates']) <= picks.keys() <= set(calendar), f'{root} frozen calendar differs')
        selected = []
        for receipt in receipts:
            day = receipt['date']
            require(receipt['picks_sha256'] == sha256(encode({day: picks[day]}))
                    and receipt['l1_sha256'] == sha256(encode({day: counts[day]})), f'{day} frozen daily inputs differ')
            selected.append(day)
        reused.update(selected)
        groups.append(dict(root=path, run_sha256=run_sha, complete_sha256=complete_sha, dates=selected))
    missing = [day for day in calendar if day not in reused]
    require(missing, 'calendar is already covered')
    with args.frame.open(newline='', encoding='utf-8-sig') as stream:
        physical = {row['date']: sum(int(row[key]) for key in ('full_order_manifest_rows',
                    'full_trade_manifest_rows', 'full_cancel_manifest_rows')) for row in csv.DictReader(stream)}
    require(set(calendar) <= physical.keys(), 'physical workload frame differs')
    now = datetime.now(ZONE)
    cutoff = now.replace(hour=8, minute=45, second=0, microsecond=0)
    after = now.replace(hour=9, minute=35, second=5, microsecond=0)
    available = int((cutoff - now).total_seconds())
    first_count = min(200, len(missing), max(0, (available - 120) // 19)) if available >= 10 * 60 else 0
    waves = {'before-window': missing[:first_count], 'after-window': missing[first_count:]}
    plan = dict(calendar=calendar, calendar_sha256=sha256(('\n'.join(calendar) + '\n').encode()),
                expected=expected, reused=groups, waves=waves, capacity=capacity(),
                missing_physical_rows=sum(physical[day] for day in missing),
                before_deadline=cutoff.isoformat(), after_start=after.isoformat(), binary_dir=str(args.binary_dir),
                coordinator_sha256=sha256(Path(__file__).read_bytes()))
    upload_json(publication, plan, args.control / 'plan.json', args.output / 'plan.json')
    event('planned', reused=len(reused), new=len(missing), waves={key: len(value) for key, value in waves.items()},
          calendar_sha256=plan['calendar_sha256'], missing_physical_rows=plan['missing_physical_rows'])


def restore_slots(marker):
    config = Path(f'/tmp/sirui-doris-sql-{os.getuid()}.json')
    if marker.exists() and config.is_file() and json.loads(config.read_bytes()) == json.loads(marker.read_bytes()):
        configure_account_sql(BASE_SLOTS)
    require(account_sql_limit() == BASE_SLOTS, 'shared SQL limit changed by another task')


def worker(args):
    require(account_sql_limit() == BASE_SLOTS, 'unexpected SQL limit before collector startup')
    with args.marker.open('x', encoding='utf-8') as stream:
        json.dump(configure_account_sql(RUN_SLOTS), stream)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        argv = [sys.executable, 'scripts/measure_szse_intraday_workload_campaign.py',
                '--binary-dir', args.binary_dir, '--output', args.output, '--hot', args.hot, *RUN_ARGS]
        argv += ['--resume'] if args.resume else ['--fresh-calendar', args.calendar]
        return subprocess.call(argv)
    finally:
        restore_slots(args.marker)


def wait_until(moment):
    while (left := (moment - datetime.now(ZONE)).total_seconds()) > 0:
        time.sleep(min(left, 30))


def wait_for_account(deadline=None):
    while True:
        scopes = subprocess.check_output(['systemctl', '--user', 'list-units', 'guard-*', '--type=scope',
                                          '--state=running', '--no-legend'], text=True)
        if not scopes.strip():
            require(account_sql_limit() == BASE_SLOTS, 'idle account SQL configuration differs')
            return True
        if deadline and (deadline - datetime.now(ZONE)).total_seconds() < 300:
            return False
        time.sleep(10)


def run_wave(args, plan, publication, wave, days, label, deadline=None):
    root = args.output / wave
    if publication.read_json(root / 'complete.json', optional=True) is not None:
        return root
    if not wait_for_account(deadline):
        return None
    capacity()
    require(revision() == plan['expected']['revision'], 'pinned checkout changed while waiting')
    resume = publication.read_json(root / 'run.json', optional=True) is not None
    if not resume and publication.directory_has_entries(root):
        require(label == 'before-window-resume', f'{root} has unbound input objects')
        root = args.output / label
        if publication.read_json(root / 'complete.json', optional=True) is not None:
            return root
        resume = publication.read_json(root / 'run.json', optional=True) is not None
    attempt = args.control / f'{label}-{time.time_ns()}'
    attempt.mkdir(mode=0o700)
    calendar = attempt / 'calendar.txt'
    calendar.write_text('\n'.join(days) + '\n', encoding='ascii')
    marker = attempt / 'sql.json'
    command = [sys.executable, str(Path(__file__).resolve()), 'worker', '--output', str(root),
               '--binary-dir', plan['binary_dir'], '--hot', str(attempt / 'hot'),
               '--marker', str(marker), '--calendar', str(calendar)]
    if resume:
        command.append('--resume')
    if deadline:
        seconds = int((deadline - datetime.now(ZONE)).total_seconds())
        if seconds < 300:
            return None
        command[:0] = ['timeout', '--kill-after=10s', f'{seconds}s']
    guard = [sys.executable, 'scripts/run_guarded.py', '--name', f'szse683-{label}', '--cpu-quota', '1600%',
             '--memory-max', '100G', '--memory-swap-max', '0', '--lock-name', 'szse_intraday_preflight_opt',
             '--manifest-pointer', '--manifest-out', str(attempt / 'guard.txt'), '--log', str(attempt / 'run.log')]
    event('phase_start', phase=label, dates=len(days), output=str(root))
    try:
        status = subprocess.call([*guard, '--', *command])
    finally:
        restore_slots(marker)
    if deadline and status in (124, 137):
        event('protection_checkpoint', phase=label, exit_code=status)
        return None
    require(status == 0, f'{label} guard exited {status}')
    return root


def finalize(args, publication, plan, roots):
    records, receipts = {}, []
    groups = [*plan['reused'], *(dict(root=str(root)) for root in roots)]
    for group in groups:
        root = Path(group['root'])
        days = set(group['dates']) if 'dates' in group else None
        run_sha, summary_sha, daily = verify_group(publication, root, plan['expected'], group.get('complete_sha256'), days)
        group.update(run_sha256=run_sha, complete_sha256=summary_sha, dates=[r['date'] for r in daily])
        for receipt in daily:
            day = receipt['date']
            require(day not in records, f'{day} selected twice')
            records[day] = dict(root=str(root), result_sha256=receipt['result_sha256'],
                                science_sha256=receipt['science_sha256'], rows=receipt['rows'],
                                missing_with_l1=receipt['missing_with_l1'])
        receipts.extend(daily)
    require(sorted(records) == plan['calendar'], 'complete 683-date coverage differs')
    result = dict(dates=len(records), calendar_sha256=plan['calendar_sha256'], cutoffs=CUTOFFS, metrics=METRICS,
                  inputs=groups, accepted=records, rows=sum(r['rows'] for r in receipts),
                  stock_days=sum(r['stocks'] for r in receipts), missing=sum(r['missing'] for r in receipts),
                  curve=[[sum(r['curve'][t][m] for r in receipts) for m in range(len(METRICS))]
                         for t in range(len(CUTOFFS))],
                  guard_manifests=[p.read_text().strip() for p in sorted(args.control.glob('*/guard.txt'))])
    upload_json(publication, result, args.control / 'complete.json', args.output / 'complete.json')
    event('complete', dates=len(records), output=str(args.output), summary_sha256=sha256(encode(result)))


def run(args, publication):
    plan = publication.read_json(args.output / 'plan.json')
    require(plan['coordinator_sha256'] == sha256(Path(__file__).read_bytes()), 'extension coordinator differs')
    deadline = datetime.fromisoformat(plan['before_deadline'])
    before, after = plan['waves']['before-window'], plan['waves']['after-window']
    roots = []
    if before and datetime.now(ZONE) < deadline:
        early = run_wave(args, plan, publication, 'before-window', before, 'before-window', deadline)
        if early:
            roots.append(early)
    post = datetime.fromisoformat(plan['after_start'])
    if (after or (before and not roots)) and datetime.now(ZONE) < post:
        event('scheduled_protection_wait', until=post.isoformat())
        wait_until(post)
    if before and not roots:
        roots.append(run_wave(args, plan, publication, 'before-window', before, 'before-window-resume'))
    if after:
        roots.append(run_wave(args, plan, publication, 'after-window', after, 'after-window'))
    finalize(args, publication, plan, roots)


def command_line():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    plan, run = modes.add_parser('plan'), modes.add_parser('run')
    for mode in (plan, run):
        mode.add_argument('--output', type=Path, required=True)
        mode.add_argument('--control', type=Path, required=True)
    for argument in ('binary-dir', 'calendar', 'frame'):
        plan.add_argument(f'--{argument}', type=Path, required=True)
    plan.add_argument('--revision', required=True)
    plan.add_argument('--reuse', action='append', nargs=2, required=True, metavar=('ROOT', 'SUMMARY_SHA256'))
    wave = modes.add_parser('worker')
    for argument in ('binary-dir', 'output', 'hot', 'marker', 'calendar'):
        wave.add_argument(f'--{argument}', required=True, type=Path)
    wave.add_argument('--resume', action='store_true')
    return parser.parse_args()


if __name__ == '__main__':
    args = command_line()
    if args.mode == 'worker':
        raise SystemExit(worker(args))
    publication = ObjectPublication.for_path(args.output)
    require(publication is not None and publication.prefix == 'sirui-wangly/wangly', 'expected wangly object storage')
    (make_plan if args.mode == 'plan' else run)(args, publication)
