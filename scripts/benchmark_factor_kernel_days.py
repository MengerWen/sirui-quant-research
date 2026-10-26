"""Compare two bounded SZSE kernel days with the shared day scheduler."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import runpy
import subprocess

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.artifact_io import ObjectPublication
from algobench.audits.server_inputs import Budget, sha
from algobench.durable_control import durable_json
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_model328_manifest import content_hash
from snapshot.account_sql import account_sql_limit
from _factor_speed_storage import benchmark_storage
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


def run(args):
    revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=kernel.REPO_ROOT,text=True).strip()
    resources=observe_scope_resources()
    if (os.name!='posix' or os.getuid()!=1005 or revision!=args.expected_revision or account_sql_limit()!=2
            or resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3):
        raise ValueError('kernel benchmark requires its exact revision and wenjie 16-core/100-GiB guard')
    for name in (args.run_id,args.baseline_run_id):
        if name is not None and (not name or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for c in name)):
            raise ValueError('run id must be lowercase alphanumeric with hyphens')
    control=Path('/home/wenjie/.local/state/sirui/factor-speed-20261026')/args.run_id
    output=ROOT/args.run_id
    hot=Path('/tmp/wenjie-factor-speed-20261026')/(args.run_id+'-hot')
    scratch=hot.with_name(args.run_id+'-scratch')
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    if (control.exists() or hot.exists() or scratch.exists()
            or publication.read_json(output/'RESEARCH_MANIFEST.json',optional=True) is not None):
        raise ValueError('kernel benchmark requires fresh independent roots')
    admission=benchmark_storage(hot)
    durable_json(control/'storage-admission.json',admission)
    if not admission['admitted']:raise ValueError('kernel benchmark storage admission failed')
    budget=KernelBudget(control/'query-budget')
    budget.value['XSHE'].update(max_queries=1000,max_bytes=20_000_000_000)
    budget.install('factor-speed-kernel-two-days')
    argv=['--config',str(kernel.REPO_ROOT/'因子/algobench/configs/formal_kernel_calibration_open5m_corrected_344_v1.yaml'),
        '--start-date',DATES[0],'--end-date',DATES[-1],'--output-root',str(output),
        '--scratch-root',str(scratch),'--hot-root',str(hot),'--revision',args.expected_revision,
        '--extract-workers','1','--compute-workers','12','--compute-workers-after-extraction','16',
        '--compute-queue-depth','32','--compute-memory-budget-gib','64','--parser-threads','4',
        '--materialized-day-limit','1','--candidate-retention','none','--large-stock-shards','16',
        '--compute-memory-bytes-per-input-row','26000','--replay-version',kernel.CUTOFF_REPLAY,
        '--overlap-days',str(args.overlap_days)]
    before=scope_sample()
    code=kernel.run(kernel.build_parser().parse_args(argv))
    after=scope_sample()
    if code!=0:raise ValueError('bounded kernel runner failed')
    days=[day_scientific_identity(output,day) for day in DATES]
    baseline=None
    if args.baseline_run_id:
        baseline=publication.read_json(ROOT/args.baseline_run_id/'kernel-comparison.json')
        if baseline['revision']!=revision or baseline['days']!=days or baseline['overlap_days']!=1:
            raise ValueError('overlapped kernel supports or scientific receipts differ')
    result=dict(schema_version='factor-kernel-overlap-comparison-v1',revision=revision,days=days,
        overlap_days=args.overlap_days,baseline_run_id=args.baseline_run_id,
        identical_to_baseline=True if baseline else None,argv=argv,admission=admission,
        wall_seconds=after['wall']-before['wall'],cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],
        peak_bytes=after['memory_peak_bytes'],resources=observe_scope_resources(),
        pipeline=kernel.read_committed_json(output/'day_pipeline.json',optional=True),
        progress=kernel.read_committed_json(output/'progress.json'),raw_three_table_persisted=False)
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
    parser.add_argument('--baseline-run-id')
    run(parser.parse_args())
