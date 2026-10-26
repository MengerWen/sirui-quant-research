"""逐日执行已准入的六核采集，并在 guard 退出后发布同一终态。"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time

import _bootstrap  # noqa: F401
import run_open5m_kernel_calibration_szse_history as kernel
from algobench.artifact_io import ObjectPublication, publish_file
from algobench.formal_calibration_lineage import scientific_code_identity
from cleanup_wangly_s3 import Objects, StorageError
from _storage_reads import storage_read
from run_open5m_kernel_calibration_szse_history import (
    atomic_write_json, calibration_termination_signal, load_history_dates, terminal_progress_payload,
)


MOUNT = Path('/home/wangly/hdd-store')
DATE_PUBLICATION_LIMIT = 16 * 1024**2
NONDATE_PUBLICATION_LIMIT = 4 * 1024**3
NONDATE_OUTPUTS = ('RESEARCH_MANIFEST.json', 'SOURCE_UNIVERSE.parquet', 'progress.json',
    'scheduler_manifest.jsonl', 'scheduler_manifest.failures.jsonl', 'scheduler_progress.jsonl',
    'scheduler_progress.checkpoint.json', 'performance/query_telemetry.jsonl',
    'SELECTED_RUN_COMPLETE.json', 'date_medians.parquet', 'FROZEN_KERNEL_SCALE_BUNDLE.json',
    'OPEN5M_KERNEL_CALIBRATION_RESULT.json', 'day_pipeline.json')
P75_REFERENCE_DATE = '2026-04-22'


def validate_p75_performance(proof, guard, receipt, expected):
    """完整命令、完整总体和当前科学身份必须同时达到准入条件。"""
    valid = (proof.get('schema_version') == 'open5m-kernel-p75-admission-v1'
        and proof.get('date') == receipt.get('date') == P75_REFERENCE_DATE
        and all(proof.get(name) is True for name in ('fresh_empty_numba_cache',
            'statistics_exact', 'input_identity_exact', 'candidate_fingerprints_exact'))
        and proof.get('reused_daily_results') is False
        and receipt.get('status') == 'complete'
        and receipt.get('candidate_retention_policy') == 'none'
        and receipt.get('archive_retained') is False
        and proof.get('revision') == receipt.get('revision') == guard.get('git_revision')
        and receipt.get('calibration_lineage', {}).get('scientific_code_sha256') == expected['scientific_code_sha256']
        and all(receipt.get(name) == expected[name] for name in
            ('config_hash', 'source_universe_sha256', 'stock_day_count'))
        and guard.get('exit_code') == 0 and guard.get('killed_by_guard') is False
        and guard.get('guard_error') is None and not guard.get('watchdog', {}).get('triggered', True)
        and guard.get('cpu_quota') == '1600%' and guard.get('memory_max') == '100G')
    usage = guard.get('resource_usage', {})
    seconds = usage.get('wall_seconds')
    if (not valid or not isinstance(seconds, (int, float)) or isinstance(seconds, bool)
            or not math.isfinite(seconds) or not 0 < seconds < 60
            or usage.get('swap_peak_bytes') != 0
            or not 0 < usage.get('memory_peak_bytes', 0) <= 100*1024**3
            or any(guard.get('scope', {}).get('events_delta', {}).get(name, -1) != 0
                for name in ('oom', 'oom_kill', 'max'))):
        raise ValueError('P75完整冷启动60秒准入未通过：计时、结果、资源或身份不符')
    command = guard.get('argv', [])
    options = {'--start-date': P75_REFERENCE_DATE, '--end-date': P75_REFERENCE_DATE,
        '--revision': proof['revision'], '--extract-workers': '1', '--compute-queue-depth': '32',
        '--compute-workers': '12', '--compute-workers-after-extraction': '16',
        '--parser-threads': '4', '--materialized-day-limit': '1',
        '--candidate-retention': 'none', '--large-stock-shards': '16',
        '--compute-memory-budget-gib': '64', '--compute-memory-bytes-per-input-row': '26000'}
    if (any(value in command for value in ('--codes', '--reuse-root', '--manifest-only'))
            or any(command.count(name) != 1 or command.index(name)+1 >= len(command)
                or command[command.index(name)+1] != value for name, value in options.items())):
        raise ValueError('P75测速命令与正式计算配置或日期范围不符')
    return dict(date=P75_REFERENCE_DATE, whole_command_seconds=float(seconds),
        measured_revision=proof['revision'], scientific_code_sha256=expected['scientific_code_sha256'])


def validate_v7_date_exceptions(day, lineage):
    """Campaign admission permits only the two registered source exceptions."""
    count = int(lineage.get('cutoff_truncated_blocks', 0))
    quantity = int(lineage.get('cutoff_unpublished_quantity', 0))
    truncations = lineage.get('cutoff_truncations', [])
    if count or quantity or truncations:
        expected = dict(code='002838', blocks=1, quantity=3400,
            source_identity='6c8c76eed6481aff163dde0cb75d3e293aa4d0f2021403e18f781d721be5ea37')
        if (day != '2025-09-02' or count != 1 or quantity != 3400 or len(truncations) != 1
                or any(truncations[0].get(k) != v for k, v in expected.items())):
            raise ValueError('unexpected cutoff truncation in v7 calibration campaign')
    gaps = lineage.get('data_source_gaps', [])
    if lineage.get('data_source_gap_stock_days', 0) or gaps:
        if (day != '2026-06-30' or len(gaps) != 1 or lineage['data_source_gap_stock_days'] != 1
                or gaps[0].get('code') != '302132'
                or gaps[0].get('source_identity') != '7d4716ddaf39c51ac1dde1e9632391ea70d5566db5f3e12c33516bfb8c823500'
                or gaps[0].get('rejection_reason') != 'corrected replay has unknown order references'):
            raise ValueError('unexpected source gap in v7 calibration campaign')


class Campaign:
    def __init__(self, args):
        self.args = args
        self.publication = ObjectPublication(str(MOUNT), 'sirui-wangly/wangly', native_control_reads=True)
        self.hot = args.control_hot
        self.hot.mkdir(parents=True, exist_ok=True)
        self.date_publications = {}
        self.progress = dict(status='starting', terminal=False, revision=args.expected_revision,
            completed_dates=[], completed_date_count=0, expected_date_count=601, selected_date_count=601,
            output_root=str(args.output_root), control_root=str(args.control_root))

    def save(self, name, value):
        local = atomic_write_json(self.hot/name, value)
        publish_file(local, self.args.control_root/name, prepare_parent=False,
            object_publication=self.publication)

    def update(self, **fields):
        self.progress.update(fields)
        self.save('progress.json', self.progress)
        self.save('current.json', self.progress)
        if self.progress.get('terminal') and self.progress['exit_code'] != 0:
            existing = self.args.output_root/'progress.json'
            original = self.publication.read_json(existing, optional=True) or {}
            original.update(self.progress)
            local = atomic_write_json(self.hot/'business-progress.json', original)
            publish_file(local, existing, prepare_parent=False, object_publication=self.publication)

    def command(self):
        a = self.args
        command = [sys.executable, 'scripts/run_open5m_kernel_calibration_szse_history.py',
            '--config', str(a.config), '--output-root', str(a.output_root),
            '--scratch-root', str(a.scratch_root), '--hot-root', str(a.work_hot),
            '--reference-root', str(a.reference_root), '--revision', a.expected_revision,
            '--extract-workers', '1', '--compute-workers', '12', '--compute-workers-after-extraction', '16',
            '--compute-queue-depth', '32',
            '--compute-memory-budget-gib', '64',
            '--parser-threads', '4', '--materialized-day-limit', '1', '--candidate-retention', 'none',
            '--large-stock-shards', '16', '--compute-memory-bytes-per-input-row', '26000']
        command.extend(['--overlap-days', str(getattr(a, 'overlap_days', 1))])
        for name in ('replay_version', 'source_gap_registry', 'source_gap_registry_sha256',
                     'compatibility_declaration', 'compatibility_declaration_sha256'):
            value = getattr(a, name, None)
            if value is not None:
                command.extend(['--'+name.replace('_', '-'), str(value)])
        for root in a.reuse_root:
            command.extend(['--reuse-root', str(root)])
        if a.reuse_root:
            for revision in a.reuse_compatible_revision or [a.expected_revision]:
                command.extend(['--reuse-compatible-revision', revision])
        return command

    def storage_read(self, operation, *args, **kwargs):
        """仅重试有界只读容量请求；权限与数据契约错误立即传播。"""
        def retry(attempt,error):
            self.progress['storage_retry_count'] = self.progress.get('storage_retry_count', 0)+1
            print(json.dumps(dict(storage_read_retry=attempt,status=error.status,code=error.code)),flush=True)
        return storage_read(operation,*args,on_retry=retry,pause=time.sleep,**kwargs)

    def check_performance_admission(self, science):
        path = getattr(self.args, 'performance_admission', None)
        if path is None:
            raise ValueError('正式计算需要P75完整冷启动60秒准入凭证')
        proof, proof_sha = self.publication.read_json(path, with_sha256=True)
        guard, guard_sha = self.publication.read_json(proof['guard_path'], with_sha256=True)
        receipt, receipt_sha = self.publication.read_json(proof['receipt_path'], with_sha256=True)
        if guard_sha != proof['guard_sha256'] or receipt_sha != proof['receipt_sha256']:
            raise ValueError('P75原始guard或日期收据哈希不符')
        config = kernel.load_full_period_calibration_config(self.args.config)
        universe = kernel.load_cancel_lag_universe(self.args.reference_root, (P75_REFERENCE_DATE,))
        codes = sorted(universe.loc[universe.market.astype(str).eq('szse')
            & universe.code.astype(str).str.fullmatch(config.code_pattern), 'code'].astype(str))
        if not codes or len(set(codes)) != len(codes):
            raise ValueError('P75完整参照总体为空或重复')
        expected = dict(scientific_code_sha256=science, config_hash=config.config_hash,
            stock_day_count=len(codes), source_universe_sha256=kernel.sequence_hash(
                [P75_REFERENCE_DATE+'|'+code for code in codes]))
        result = validate_p75_performance(proof, guard, receipt, expected)
        if getattr(self.args, 'replay_version', None) == kernel.CUTOFF_REPLAY:
            replicates = proof.get('cold_replicates', [])
            if len(replicates) != 2 or len({row['guard_path'] for row in replicates}) != 2:
                raise ValueError('v7 requires two distinct complete P75 cold runs')
            seconds = []
            for row in replicates:
                raw_guard, guard_hash = self.publication.read_json(row['guard_path'], with_sha256=True)
                raw_receipt, receipt_hash = self.publication.read_json(row['receipt_path'], with_sha256=True)
                if guard_hash != row['guard_sha256'] or receipt_hash != row['receipt_sha256']:
                    raise ValueError('P75 replicate evidence SHA-256 differs')
                seconds.append(validate_p75_performance(row, raw_guard, raw_receipt, expected)['whole_command_seconds'])
                if raw_receipt['calibration_lineage']['resolved_replay_options']['version'] != kernel.CUTOFF_REPLAY:
                    raise ValueError('P75 replicate did not execute v7')
            if result['whole_command_seconds'] != max(seconds):
                raise ValueError('P75 admission must use the slower cold run')
        subprocess.run(['git', 'merge-base', '--is-ancestor', proof['revision'],
            self.args.expected_revision], check=True, capture_output=True)
        return {**result, 'proof_path': str(path), 'proof_sha256': proof_sha}

    def account_date_publication(self, objects, day, receipt, receipt_sha256):
        """按日期收据核对唯一产物及字节数，不枚举对象前缀。"""
        if receipt.get('candidate_retention_policy') != 'none' or receipt.get('archive_retained'):
            raise ValueError('campaign publication accounting requires summary-only receipts')
        root = self.args.output_root
        total = 0
        for name, subdir in (('summary', 'stock_day_medians'), ('date_median', 'date_medians')):
            path = root/subdir/('date='+day+'.parquet')
            if str(path) != receipt.get(name+'_path'):
                raise ValueError('date publication path differs from its canonical receipt')
            observed = self.storage_read(objects.head, path.relative_to(MOUNT).as_posix())
            if observed['bytes'] != receipt[name+'_bytes']:
                raise ValueError('date publication byte count differs from its signed receipt')
            total += observed['bytes']
        path = root/('completed_dates/date='+day+'.json')
        total += self.storage_read(objects.head, path.relative_to(MOUNT).as_posix())['bytes']
        if total > DATE_PUBLICATION_LIMIT:
            raise RuntimeError('date publication exceeds its storage budget')
        value = dict(bytes=total, receipt_sha256=receipt_sha256)
        if day in self.date_publications and self.date_publications[day] != value:
            raise ValueError('accounted date publication identity changed')
        self.date_publications[day] = value

    def check_storage(self, objects, *, check_account):
        size = sum(value['bytes'] for value in self.date_publications.values())
        nondate_size = 0
        for name in NONDATE_OUTPUTS:
            try:
                value = self.storage_read(objects.head,
                    (self.args.output_root/name).relative_to(MOUNT).as_posix())
            except StorageError as error:
                if error.status != 404:
                    raise
            else:
                nondate_size += value['bytes']
        if nondate_size > NONDATE_PUBLICATION_LIMIT:
            raise RuntimeError('campaign control and reduction storage budget requires review')
        hot_size = 0
        control_hot_size = 0
        for root in (self.hot, self.args.work_hot):
            if root.exists():
                for path in root.rglob('*'):
                    if path.is_symlink():
                        raise RuntimeError('unexpected symlink in campaign hot root')
                    if path.is_file():
                        hot_size += path.stat().st_size
                        if root == self.hot:
                            control_hot_size += path.stat().st_size
        if nondate_size+control_hot_size > NONDATE_PUBLICATION_LIMIT:
            raise RuntimeError('campaign control and reduction storage budget requires review')
        if size+NONDATE_PUBLICATION_LIMIT > 16*1024**3 or hot_size > 8*1024**3:
            raise RuntimeError('campaign storage budget requires review')
        if check_account:
            account = self.storage_read(objects.account)
            if account['size']+80*1024**3 >= account['details']['quota']['quota']:
                raise RuntimeError('account storage admission requires review')
        self.progress.update(persistent_bytes=size+nondate_size+control_hot_size,
            persistent_budget_bound_bytes=size+NONDATE_PUBLICATION_LIMIT,
            storage_accounting='signed-date-artifact-heads-v1', hot_bytes=hot_size)

    def run(self):
        started = time.monotonic()
        try:
            revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
            if revision != self.args.expected_revision:
                raise ValueError('campaign revision differs from admission')
            science = scientific_code_identity()['content_sha256']
            performance = self.check_performance_admission(science)
            dates = list(load_history_dates(self.args.reference_root))
            if len(dates) != 601:
                raise ValueError('campaign requires the exact 601-date source calendar')
            common = self.command()
            self.save('schedule.json', dict(dates=dates, dispatch_order=dates, common_command=common,
                scientific_code_sha256=science, revision=revision, old_contract_reuse=False,
                performance_admission=performance))
            objects = Objects(timeout=20)
            last_account_check = 0.

            def capacity_check():
                nonlocal last_account_check
                now = time.monotonic()
                self.check_storage(objects, check_account=now-last_account_check >= 86400)
                if now-last_account_check >= 86400:
                    last_account_check = now

            last_completion = time.monotonic()

            def date_complete(day, completed_dates, *, reused=False):
                nonlocal last_completion
                receipt, sha = self.publication.read_json(
                    self.args.output_root/('completed_dates/date='+day+'.json'), with_sha256=True)
                actual_science = receipt['calibration_lineage']['scientific_code_sha256']
                reuse = receipt.get('reuse', {})
                declared_source = (actual_science != science and reuse.get('source_scientific_code_sha256') == actual_science
                    and reuse.get('target_scientific_code_sha256') == science
                    and reuse.get('compatibility_declaration_sha256') == getattr(self.args, 'compatibility_declaration_sha256', None))
                if (receipt['status'] != 'complete' or receipt['revision'] != revision
                        or (actual_science != science and not declared_source)):
                    raise ValueError('campaign day receipt differs from admitted identity')
                if getattr(self.args, 'replay_version', None) == kernel.CUTOFF_REPLAY:
                    validate_v7_date_exceptions(day, receipt['calibration_lineage'])
                if set(completed_dates) != set(self.progress['completed_dates']) | {day}:
                    raise ValueError('campaign completion observer skipped a date receipt')
                now = time.monotonic()
                interval = None if reused else now-last_completion
                last_completion = now
                self.save('dates/date='+day+'.json', dict(date=day, receipt_sha256=sha,
                    stock_day_count=receipt['stock_day_count'], lineage=receipt['calibration_lineage'],
                    signed_date_interval_seconds=interval, reused=reused))
                self.update(status='running', terminal=False, date=day,
                    completed_dates=list(completed_dates), completed_date_count=len(completed_dates),
                    latest_signed_date_interval_seconds=interval, latest_date_reused=reused,
                    elapsed_wall_seconds=now-started)
                print(json.dumps(dict(date=day, completed_date_count=len(completed_dates),
                    signed_date_interval_seconds=interval)), flush=True)
                self.account_date_publication(objects, day, receipt, sha)
                capacity_check()

            capacity_check()
            self.update(status='running', terminal=False, scientific_code_sha256=science)
            business_args = kernel.build_parser().parse_args(
                [*common[2:], '--start-date', dates[0], '--end-date', dates[-1]])
            code = kernel.run(business_args, date_complete_observer=date_complete)
            if code or set(self.progress['completed_dates']) != set(dates):
                raise RuntimeError('full-period computation ended without every signed date')
            final = terminal_progress_payload(self.progress, exit_code=0, status='six-kernel-stage-complete')
            final['elapsed_wall_seconds'] = time.monotonic()-started
            self.update(**final)
            return 0
        except BaseException as error:
            code = error.code if isinstance(error, SystemExit) and isinstance(error.code, int) else 1
            self.update(**terminal_progress_payload(self.progress, exit_code=code,
                error=f'{type(error).__name__}: {error}'))
            raise

    def collect(self):
        a = self.args
        stat = Path(f'/proc/{a.guard_pid}/stat')
        try:
            descriptor = (os.pidfd_open(a.guard_pid)
                if stat.exists() and stat.read_text().split()[21] == a.guard_start_ticks else None)
        except (ProcessLookupError, FileNotFoundError):
            descriptor = None
        if descriptor is not None:
            try:
                event = select.poll()
                event.register(descriptor, select.POLLIN)
                event.poll()
            finally:
                os.close(descriptor)
        if (self.hot/'progress.json').exists():
            self.progress = json.loads((self.hot/'progress.json').read_text())
        try:
            source = Path(a.guard_path.read_text().strip())
            manifest = kernel.read_committed_json(source)
        except (FileNotFoundError, json.JSONDecodeError):
            source = None
            manifest = dict(exit_code=1, termination_reason='guard_manifest_unavailable')
        guard_code = int(manifest['exit_code'])
        code = guard_code or (0 if self.progress.get('terminal') else 1)
        status = self.progress.get('status') if code == 0 and self.progress.get('terminal') else None
        final = terminal_progress_payload(self.progress, exit_code=code, status=status,
            error=(self.progress.get('error') or manifest.get('termination_reason')) if code else None)
        final.update(guard_exit_code=guard_code, guard_manifest_available=source is not None,
            guard_resource_usage=manifest.get('resource_usage'),
            guard_termination_reason=manifest.get('termination_reason'))
        self.update(**final)
        if source is not None:
            kernel._atomic_copy_verified(source, a.control_root/'guard_manifest.json', kernel.sha256_file(source))
        self.save('terminal-receipt.json', final)
        return 0


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('run', 'collect'), default='run')
    parser.add_argument('--expected-revision', required=True)
    for name in ('config', 'output-root', 'control-root', 'control-hot', 'work-hot', 'scratch-root', 'reference-root'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--reuse-root', type=Path, action='append', default=[])
    parser.add_argument('--reuse-compatible-revision', action='append', default=[])
    parser.add_argument('--performance-admission', type=Path)
    parser.add_argument('--overlap-days', type=int, choices=(1, 2), default=1)
    parser.add_argument('--replay-version', choices=(kernel.DEFAULT_REPLAY_OPTIONS.version, kernel.CUTOFF_REPLAY))
    parser.add_argument('--source-gap-registry', type=Path)
    parser.add_argument('--source-gap-registry-sha256')
    parser.add_argument('--compatibility-declaration', type=Path)
    parser.add_argument('--compatibility-declaration-sha256')
    parser.add_argument('--guard-pid', type=int)
    parser.add_argument('--guard-start-ticks')
    parser.add_argument('--guard-path', type=Path)
    return parser.parse_args()


if __name__ == '__main__':
    args = parse_args()
    signal.signal(signal.SIGTERM, calibration_termination_signal)
    campaign = Campaign(args)
    raise SystemExit(campaign.collect() if args.mode == 'collect' else campaign.run())
