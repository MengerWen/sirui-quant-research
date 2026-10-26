"""Measure one RAM-only prefetch mode against all nine certified H1 content identities."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import partial
import json
import multiprocessing
import os
from pathlib import Path
import runpy

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.artifact_io import ObjectPublication
from algobench.audits.server_inputs import sha
from algobench.durable_control import durable_json
from algobench.formal_sse_inputs import iter_memory_days
from snapshot.account_sql import account_sql_limit
from benchmark_factor_sql_concurrency import comparison_summary
import verify_factor_computation_sse_inputs as verify
from run_sse_adapter_acceptance import scope_sample
from _factor_speed_storage import benchmark_storage


def run(args):
    if os.name != 'posix' or os.getuid() != 1005 or account_sql_limit()!=2:
        raise ValueError('the bounded prefetch benchmark requires wenjie and account SQL limit two')
    if not args.run_id or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for c in args.run_id):
        raise ValueError('run id must be lowercase alphanumeric with hyphens')
    control=Path('/home/wenjie/.local/state/sirui/factor-speed-20261026')/args.run_id
    output=Path('/home/wenjie/hdd-store/outputs/sirui/factor-speed-20261026')/args.run_id
    hot=Path('/tmp/wenjie-factor-speed-20261026')/args.run_id
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    if control.exists() or hot.exists() or publication.read_json(output/'prefetch.json',optional=True) is not None:
        raise ValueError('prefetch comparison requires a fresh task namespace')
    reference_path=verify.REPO/'reports/2026-10/2026-10-26-factor-computation-evidence/h1-inputs-complete.json'
    reference=json.loads(reference_path.read_text())
    live,digest=publication.read_json(verify.OUTPUT/'complete.json',with_sha256=True)
    if digest!=reference['complete_sha256'] or not live['passed']:
        raise ValueError('persistent H1 completion differs')
    verify.CONTROL,verify.OUTPUT,verify.HOT=control,output,hot
    stream=iter_memory_days(verify.DATES,prefetch=bool(args.prefetch),raw_memory_budget_bytes=16*1024**3)
    observations=[]
    def load(day):
        before=scope_sample()
        actual,result=next(stream)
        if actual!=day:raise ValueError('prefetch date ordering differs')
        observations.append(dict(date=day,wait_seconds=scope_sample()['wall']-before['wall'],
                                 raw_retained_bytes=result[1]['raw_retained_bytes']))
        return result
    before=scope_sample()
    # Start workers before the prefetch thread; four CPU slots remain for parsing.
    try:
        with ProcessPoolExecutor(max_workers=12,mp_context=multiprocessing.get_context('forkserver')) as pool:
            pool.submit(os.getpid).result()
            verify.run(args.expected_revision,day_loader=load,
                table_comparer=partial(verify.compare_table,executor=pool,executor_workers=12),reference_workers=12,
                admission_check=partial(benchmark_storage,hot))
    finally:
        stream.close()
    after=scope_sample()
    records={day:publication.read_json(output/(day+'.json')) for day in verify.DATES}
    result=dict(schema_version='h1-day-prefetch-comparison-v1',prefetch=bool(args.prefetch),
        revision=args.expected_revision,h1_evidence_sha256=sha(reference_path),
        **comparison_summary(reference,records),observations=observations,
        raw_memory_budget_bytes=16*1024**3,maximum_raw_days=2 if args.prefetch else 1,
        whole_wall_seconds=after['wall']-before['wall'],
        whole_cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],
        whole_peak_bytes=after['memory_peak_bytes'],
        adapter_seconds=sum(row['telemetry']['elapsed_seconds'] for row in records.values()),
        input_wait_seconds=sum(row['wait_seconds'] for row in observations),
        comparison_seconds=sum(c['wall_seconds'] for row in records.values() for c in row['comparisons']),
        reference_stage_seconds=sum(row['certified_reference_stage_seconds'] for row in records.values()),
        passed=True,raw_three_table_persisted=False,
        boundary='complete H1 input acquisition and exactness work; overlapping stage CPU is not additive')
    result['whole_effective_cores']=result['whole_cpu_seconds']/result['whole_wall_seconds']
    durable_json(control/'prefetch.json',result)
    publication.upload(control/'prefetch.json',output/'prefetch.json')
    if publication.readback_sha256(output/'prefetch.json')!=sha(control/'prefetch.json'):
        raise ValueError('prefetch receipt readback differs')
    print(json.dumps(result),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--run-id',required=True)
    parser.add_argument('--prefetch',type=int,choices=(0,1),required=True)
    run(parser.parse_args())
