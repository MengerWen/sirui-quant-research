"""Measure full-pool Shenzhen kernel days and their bounded interval freeze."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import runpy
import subprocess
import time

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.artifact_io import ObjectPublication
from algobench.audits.server_inputs import Budget, sha
from algobench.durable_control import durable_json
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_model328_manifest import content_hash
from snapshot.account_sql import account_sql_limit
from _factor_speed_storage import benchmark_storage, SZSE_TRIAL
from run_sse_adapter_acceptance import scope_sample
import run_open5m_kernel_calibration_szse_history as kernel

DATES=('2024-10-08','2024-10-09')
ROOT=Path('/home/wenjie/hdd-store/outputs/sirui/factor-speed-20261026')


class KernelBudget(Budget):
    def reserve(self):return super().reserve('XSHE')
    def record(self,row):return super().record(row,'XSHE')


def day_scientific_identity(root,day):
    receipt=kernel.read_committed_json(root/'completed_dates'/f'date={day}.json')
    if receipt['status']!='complete' or receipt['candidate_retention_policy']!='none' or receipt['archive_retained']:
        raise ValueError('kernel benchmark date is not a complete sufficient-statistic receipt')
    summary=kernel.read_committed_parquet(receipt['summary_path'],expected_sha256=receipt['summary_sha256'])
    median=kernel.read_committed_parquet(receipt['date_median_path'],expected_sha256=receipt['date_median_sha256'])
    # Timings differ with scheduling; every input, support and numeric field remains in the comparison.
    summary=summary.drop(columns=['metrics_json']).sort_values(['date','code']).reset_index(drop=True)
    excluded={'completed_at','summary_path','summary_sha256','summary_bytes','date_median_path'}
    scientific={key:value for key,value in receipt.items() if key not in excluded}
    return dict(date=day,receipt_identity=scientific,receipt_sha256=content_hash(scientific),
                summary=frame_exactness_identity(summary),date_median=frame_exactness_identity(median))


def _recover_comparison(completed, output, revision, dates, sql_limit, publication):
    restored = json.loads(completed.read_bytes())
    if (restored.get('revision') != revision or restored.get('dates') != list(dates)
            or restored.get('sql_limit') != sql_limit):
        raise ValueError('recovered kernel comparison identity differs')
    frozen = output / 'BOUNDED_KERNEL_SCALE_BUNDLE.json'
    if publication.readback_sha256(frozen) != restored['frozen_kernel']['bundle_file_sha256']:
        raise ValueError('recovered kernel parameter bundle differs')
    target = output / completed.name
    if publication.read_json(target, optional=True) is None:
        publication.upload(completed, target)
    if publication.readback_sha256(target) != sha(completed):
        raise ValueError('recovered kernel comparison readback differs')
    return restored


def run(args):
    revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=kernel.REPO_ROOT,text=True).strip()
    resources=observe_scope_resources()
    expected_sql_limit = getattr(args, "expected_sql_limit", 2)
    if (os.name!='posix' or os.getuid()!=1005 or revision!=args.expected_revision or account_sql_limit()!=expected_sql_limit
            or resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3 or resources['swap_current_bytes']!=0):
        raise ValueError('kernel benchmark requires its exact revision and wenjie 16-core/100-GiB guard')
    for name in (args.run_id,args.baseline_run_id):
        if name is not None and (not name or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for c in name)):
            raise ValueError('run id must be lowercase alphanumeric with hyphens')
    selected_dates = getattr(args, "dates", None)
    campaign = SZSE_TRIAL if selected_dates else ROOT.name
    base = ROOT.with_name(campaign)
    dates = tuple(selected_dates or DATES)
    if selected_dates:
        from algobench.formal_runtime_corrected344 import validate_trial_dates
        validate_trial_dates(list(dates), list(kernel.load_history_dates(kernel.DEFAULT_REFERENCE_ROOT)))
    control=Path('/home/wenjie/.local/state/sirui')/campaign/args.run_id
    output=base/args.run_id
    hot=Path('/tmp')/('wenjie-'+campaign)/(args.run_id+'-hot')
    scratch=hot.with_name(args.run_id+'-scratch')
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    resume = getattr(args, 'resume', False)
    if resume and not selected_dates:
        raise ValueError('kernel benchmark recovery requires the original bounded interval')
    identity = dict(revision=revision, dates=dates, overlap_days=args.overlap_days,
        baseline=args.baseline_run_id, sql_limit=expected_sql_limit,
        pair_build=str(args.pair_native_build.resolve()) if getattr(args,'pair_native_build',None) else None)
    from snapshot.native_doris_prepared import prepared_mysql_identity
    prepared = prepared_mysql_identity(getattr(args,'prepared_mysql',None),
        expected_sha256=getattr(args,'prepared_mysql_sha256',None))
    if prepared:
        identity['prepared_mysql'] = prepared
    marker = control / 'kernel-invocation.json'
    if resume and marker.is_file():
        if json.loads(marker.read_bytes()) != {**identity, 'dates': list(dates)}:
            raise ValueError('bounded kernel execution identity changed on resume')
    else:
        if (hot.exists() or scratch.exists()
                or publication.read_json(output/'RESEARCH_MANIFEST.json',optional=True) is not None):
            raise ValueError('kernel benchmark requires fresh independent roots')
        control.mkdir(parents=True, exist_ok=False)
        durable_json(marker, identity)
    import fcntl
    with (control / 'kernel-run.lock').open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        completed = control / 'kernel-comparison.json'
        if resume and completed.is_file():
            return _recover_comparison(completed, output, revision, dates, expected_sql_limit, publication)
        admission=benchmark_storage(hot,campaign=campaign)
        durable_json(control/'storage-admission.json',admission)
        if not admission['admitted']:raise ValueError('kernel benchmark storage admission failed')
        budget=KernelBudget(control/'query-budget')
        budget.value['XSHE'].update(max_queries=1000,max_bytes=20_000_000_000)
        budget.install(campaign if selected_dates else "factor-speed-kernel-two-days")
        argv=['--config',str(kernel.REPO_ROOT/'因子/algobench/configs/formal_kernel_calibration_open5m_day_pipeline_v1.yaml'),
            '--start-date',dates[0],'--end-date',dates[-1],'--output-root',str(output),
            '--scratch-root',str(scratch),'--hot-root',str(hot),'--revision',args.expected_revision,
            '--extract-workers','1','--compute-workers','12','--compute-workers-after-extraction','16',
            '--compute-queue-depth','32','--compute-memory-budget-gib','64','--parser-threads','4',
            '--materialized-day-limit','1','--candidate-retention','none','--large-stock-shards','16',
            '--compute-memory-bytes-per-input-row','26000','--replay-version',kernel.CUTOFF_REPLAY,
            '--overlap-days',str(args.overlap_days)]
        native_build = getattr(args, "pair_native_build", None)
        if native_build:
            argv.extend(["--pair-native-build", str(native_build)])
        if prepared:
            argv.extend(['--prepared-mysql',prepared['path'],'--prepared-mysql-sha256',prepared['sha256']])
        before=scope_sample()
        started=time.perf_counter()
        code=kernel.run(kernel.build_parser().parse_args(argv))
        if code!=0:raise ValueError('bounded kernel runner failed')
        frozen = {}
        if selected_dates:
            from build_open5m_kernel_calibration_result import run as finish, build_parser
            finish(build_parser().parse_args(['--bounded-interval','--config',argv[1],
                '--output-root',str(output),'--revision',revision]))
            frozen = publication.read_json(output/'BOUNDED_KERNEL_CALIBRATION_RESULT.json')
            if not frozen['timing_only'] or publication.readback_sha256(frozen['bundle_path']) != frozen['bundle_file_sha256']:
                raise ValueError('bounded six-kernel bundle readback differs')
        elapsed=time.perf_counter()-started
        after=scope_sample()
        days=[day_scientific_identity(output,day) for day in dates]
        baseline=None
        if args.baseline_run_id:
            baseline=publication.read_json(output.parent/args.baseline_run_id/'kernel-comparison.json')
            if baseline['revision']!=revision or baseline['days']!=days or baseline['overlap_days']!=1:
                raise ValueError('overlapped kernel supports or scientific receipts differ')
        result=dict(schema_version='factor-kernel-overlap-comparison-v1',revision=revision,days=days,
            overlap_days=args.overlap_days,baseline_run_id=args.baseline_run_id,
            identical_to_baseline=True if baseline else None,argv=argv,admission=admission,
            wall_seconds=elapsed,active_seconds=after['wall']-before['wall'],cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],
            peak_bytes=after['memory_peak_bytes'],resources=observe_scope_resources(),
            pipeline=kernel.read_committed_json(output/'day_pipeline.json',optional=True),
            progress=kernel.read_committed_json(output/'progress.json'),raw_three_table_persisted=False)
        if frozen:
            result.update(frozen_kernel=frozen,dates=dates,sql_limit=expected_sql_limit)
        if prepared:
            result['prepared_mysql'] = prepared
        result['average_effective_cores']=result['cpu_seconds']/result['wall_seconds']
        durable_json(control/'kernel-comparison.json',result)
        publication.upload(control/'kernel-comparison.json',output/'kernel-comparison.json')
        if publication.readback_sha256(output/'kernel-comparison.json')!=sha(control/'kernel-comparison.json'):
            raise ValueError('kernel comparison receipt readback differs')
        print(json.dumps(dict(status='passed',wall_seconds=result['wall_seconds'],
            average_effective_cores=result['average_effective_cores'],identical_to_baseline=result['identical_to_baseline'])),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--run-id',required=True)
    parser.add_argument('--overlap-days',type=int,choices=(1,2),required=True)
    parser.add_argument('--resume',action='store_true',help='resume the same registered bounded kernel run')
    parser.add_argument('--baseline-run-id')
    parser.add_argument('--dates',nargs='+',help='one to five contiguous formal dates for an isolated trial with final kernel fit')
    parser.add_argument('--pair-native-build', type=Path, help='verified C++ pair engine build manifest')
    parser.add_argument('--prepared-mysql', type=Path, help='frozen Doris prepared-statement client')
    parser.add_argument('--prepared-mysql-sha256')
    parser.add_argument('--expected-sql-limit',type=int,choices=range(1,17),default=2)
    run(parser.parse_args())
