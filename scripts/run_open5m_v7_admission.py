"""Guarded Linux, cutoff, P75 and exact source-transition admission."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import _bootstrap  # noqa: F401
import run_open5m_kernel_calibration_szse_history as kernel
from run_open5m_kernel_campaign import validate_p75_performance, validate_v7_date_exceptions
from compare_open5m_calibration_compatibility import compare_compatibility_date
from algobench.artifact_io import publish_file
from algobench.formal_calibration_lineage import scientific_code_identity
from cleanup_wangly_s3 import Objects


def select_cold_replicates(proofs):
    passing, seen = [], set()
    for row in proofs:
        seconds = row.get('whole_command_seconds', float('inf'))
        if row.get('admitted') is not True or not 0 < seconds < 60 or row['guard_path'] in seen:
            continue
        seen.add(row['guard_path'])
        passing.append(row)
    if len(passing) < 2:
        return None
    selected = passing[:2]
    return {**max(selected, key=lambda row: row['whole_command_seconds']), 'cold_replicates': selected}


class Admission:
    def __init__(self, args):
        self.args = args
        self.root = args.output_root
        self.hot = args.hot_root
        self.science = scientific_code_identity()
        self.rows = []

    def save(self, name, value):
        kernel.atomic_write_json(self.root/name, value)

    def guard(self, name, command, *, cache=None):
        hot = self.hot/name
        if self.args.resume and (hot/'guard.path').is_file():
            guard = kernel.read_committed_json(Path((hot/'guard.path').read_text().strip()))
            def scientific_command(values):
                values = list(values)
                if '--revision' in values:
                    index = values.index('--revision')
                    del values[index:index+2]
                return values
            if guard['exit_code'] or scientific_command(guard['argv']) != scientific_command(command):
                raise ValueError('saved admission guard command or exit status differs')
            print(json.dumps(dict(stage=name, execution_reused=True)), flush=True)
            return guard
        hot.mkdir(parents=True, exist_ok=False)
        env = os.environ.copy()
        if cache is not None:
            cache.mkdir(parents=True, exist_ok=False)
            if list(cache.iterdir()):
                raise ValueError('cold Numba cache is not empty')
            env['NUMBA_CACHE_DIR'] = str(cache)
        guard_path = hot/'guard.path'
        log = hot/'command.log'
        with log.open('w') as stream:
            run = subprocess.run([sys.executable, 'scripts/run_guarded.py', '--name', 'v7-'+name,
                '--memory-max', '100G', '--cpu-quota', '1600%', '--manifest-pointer', '--manifest-out', str(guard_path),
                '--watchdog-cpu-progress', '--watchdog-timeout', '600', '--', *command],
                env=env, stdout=stream, stderr=subprocess.STDOUT)
        if not guard_path.is_file():
            raise RuntimeError(f'{name}: guard did not publish a manifest; see {log}')
        guard = kernel.read_committed_json(Path(guard_path.read_text().strip()))
        self.save(name+'/guard.json', guard)
        publication = kernel._object_publication_for(self.root/name/'command.log')
        publish_file(log, self.root/name/'command.log', object_publication=publication)
        if run.returncode or guard['exit_code']:
            raise RuntimeError(f'{name}: guarded command failed; see {self.root/name/"command.log"}')
        return guard

    def command(self, day, output, hot):
        return [sys.executable, 'scripts/run_open5m_kernel_calibration_szse_history.py',
            '--config', str(self.args.config), '--revision', self.args.expected_revision,
            '--start-date', day, '--end-date', day, '--output-root', str(output),
            '--hot-root', str(hot/'business'), '--scratch-root', str(output/'candidate-scratch'),
            '--reference-root', str(self.args.reference_root), '--extract-workers', '1',
            '--compute-workers', '12', '--compute-workers-after-extraction', '16',
            '--compute-queue-depth', '32', '--parser-threads', '4', '--materialized-day-limit', '1',
            '--candidate-retention', 'none', '--large-stock-shards', '16',
            '--compute-memory-bytes-per-input-row', '26000', '--compute-memory-budget-gib', '64',
            '--replay-version', kernel.CUTOFF_REPLAY, '--source-gap-registry', str(self.args.source_gap_registry),
            '--source-gap-registry-sha256', self.args.source_gap_registry_sha256]

    def baseline(self, day):
        for root in self.args.baseline_root:
            if kernel.read_committed_json(kernel.completed_date_receipt_path(root, day), optional=True) is not None:
                return root
        raise ValueError(f'S1 receipt missing: {day}')

    def run_day(self, day, name, *, cold=False, codes=()):
        output, hot = self.root/name, self.hot/name
        command = self.command(day, output, hot)
        if codes:
            command += ['--codes', *codes]
        cache = self.hot/(name+'-numba') if cold else None
        guard = self.guard(name, command, cache=cache)
        receipt_path = kernel.completed_date_receipt_path(output, day)
        receipt = kernel.read_committed_json(receipt_path)
        if receipt['calibration_lineage']['scientific_code_sha256'] != self.science['content_sha256']:
            raise ValueError('admission receipt belongs to a different scientific identity')
        validate_v7_date_exceptions(day, receipt['calibration_lineage'])
        if codes:
            self.save(name+'/real-cutoff-acceptance.json', dict(receipt=receipt,
                source_identity=receipt['calibration_lineage']['cutoff_truncations'][0]['source_identity']))
            return
        compared = compare_compatibility_date(self.baseline(day), output, day)
        self.save(name+'/exact-comparison.json', compared)
        self.rows.append(compared)
        self.save('empirical-progress.json', dict(status='running', dates=self.rows))
        print(json.dumps(dict(stage=name, date=day, status='exact', seconds=guard['resource_usage']['wall_seconds'])), flush=True)
        if cold:
            proof = dict(schema_version='open5m-kernel-p75-admission-v1', date=day,
                fresh_empty_numba_cache=True, cache_path=str(cache), cache_entries_before=0,
                reused_daily_results=False, statistics_exact=True, input_identity_exact=True,
                candidate_fingerprints_exact=True, revision=receipt['revision'],
                guard_path=str(self.root/name/'guard.json'),
                guard_sha256=kernel.sha256_file(self.root/name/'guard.json'),
                receipt_path=str(receipt_path), receipt_sha256=kernel.sha256_file(receipt_path),
                whole_command_seconds=guard['resource_usage']['wall_seconds'])
            expected = dict(scientific_code_sha256=self.science['content_sha256'],
                **{k: receipt[k] for k in ('config_hash', 'source_universe_sha256', 'stock_day_count')})
            try:
                validate_p75_performance(proof, guard, receipt, expected)
                proof['admitted'] = True
            except ValueError:
                if guard['resource_usage']['wall_seconds'] < 60:
                    raise
                proof['admitted'] = False
            self.save(name+'/performance-proof.json', proof)
            return proof

    def run(self):
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
        if revision != self.args.expected_revision:
            raise ValueError('admission checkout differs from pinned revision')
        if self.args.resume:
            previous = kernel.read_committed_json(self.root/'preflight.json')
            if previous['scientific_code']['content_sha256'] != self.science['content_sha256']:
                raise ValueError('admission resume scientific identity differs')
        elif self.hot.exists() or self.root.exists():
            raise ValueError('admission requires new unique persistent and hot roots')
        self.hot.mkdir(parents=True, exist_ok=self.args.resume)
        account = Objects(timeout=30).account()
        if account['size']+80*1024**3 >= account['details']['quota']['quota']:
            raise RuntimeError('account capacity does not cover 16 GiB plus 64 GiB reserve')
        self.save('preflight.json' if not self.args.resume else 'preflight-resume-'+revision[:12]+'.json',
            dict(revision=revision, scientific_code=self.science, account=account,
            quota=subprocess.run(['quota', '-w'], capture_output=True, text=True).stdout,
            hot_mount=subprocess.check_output(['findmnt', '-T', str(self.hot)], text=True),
            persistent_budget_bytes=16*1024**3, hot_budget_bytes=8*1024**3,
            raw_l2_persisted=False))
        tests = ['scripts/tests/test_szse_cutoff_truncation.py', 'scripts/tests/test_szse_limit_terminal_closure.py',
            'scripts/tests/test_calibration_source_gaps.py', 'scripts/tests/test_calibration_compatibility.py',
            '因子/algobench/tests/test_formal_calibration_lineage.py',
            '因子/algobench/tests/test_open5m_kernel_calibration_history.py']
        self.guard('linux-regression', [sys.executable, '-m', 'pytest', *tests, '-v', '--tb=short',
            '--basetemp', str(self.hot/'pytest')])
        self.run_day('2025-09-02', 'cutoff-002838', codes=('002838',))
        cold = []
        for index in range(1, self.args.p75_start_index):
            output = self.root/f'p75-cold-r{index:02d}'
            compared = compare_compatibility_date(self.baseline('2026-04-22'), output, '2026-04-22')
            self.save(f'p75-cold-r{index:02d}/exact-comparison.json', compared)
            self.rows.append(compared)
            previous = kernel.read_committed_json(output/'performance-proof.json', optional=True)
            if previous is not None:
                cold.append(previous)
        needed = max(0, 2-sum(row.get('admitted') is True for row in cold))
        for i in range(self.args.p75_start_index, self.args.p75_start_index+needed):
            cold.append(self.run_day('2026-04-22', f'p75-cold-r{i:02d}', cold=True))
        admitted = select_cold_replicates(cold)
        if admitted is not None:
            self.save('P75_ADMISSION.json', admitted)
        for day in ('2024-01-02', '2024-07-08', '2024-12-30', '2025-09-03', '2026-06-29'):
            self.run_day(day, 'compare-'+day)
        self.save('empirical-proof.json', dict(status='exact', target_scientific_code_sha256=self.science['content_sha256'],
            revision=revision, comparisons=self.rows, p75_cold_runs=cold,
            performance_admitted=admitted is not None))
        self.save('COMPLETE.json', dict(status='complete' if admitted else 'compatible-performance-pending', revision=revision,
            empirical_proof_sha256=kernel.sha256_file(self.root/'empirical-proof.json')))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('output-root', 'hot-root', 'config', 'reference-root', 'source-gap-registry'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--source-gap-registry-sha256', required=True)
    parser.add_argument('--baseline-root', type=Path, action='append', required=True)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--p75-start-index', type=int, default=1)
    admission = Admission(parser.parse_args())
    try:
        admission.run()
    except BaseException as error:
        if admission.hot.exists():
            admission.save('FAILED.json', dict(status='failed', error=f'{type(error).__name__}: {error}',
                comparisons=admission.rows, revision=admission.args.expected_revision))
        raise


if __name__ == '__main__':
    main()
