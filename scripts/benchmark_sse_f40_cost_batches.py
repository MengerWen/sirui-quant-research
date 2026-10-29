"""Compare bounded cost-task batches on the same retained SSE stock inputs."""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import subprocess
import time

import _bootstrap
import numpy as np
from algobench.artifact_io import ObjectPublication
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_f40_stages import local_f40_sources
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from benchmark_sse_f40_encoding import prepared_source
from benchmark_sse_f40_native import summary
from benchmark_sse_h2_h3_speed import HOT,OUTPUT,persist
from calibrate_open5m_f40_stages import (
    _load_sources,_matching_pool,_bounded_map,_bounded_cost_map,
    _collect_f40_stage_with_resources,small_cost_task_batches,
)
from run_sse_adapter_acceptance import scope_sample
from run_sse_public340_calibration import check_signed,signed,support_identity


def scientific_results(results):
    return sorted(json.dumps(dict(date=day,code=code,
        supports={name:support_identity(run) for name,run in supports.items()},
        science={key:value for key,value in telemetry.items() if not key.startswith('worker_')}),
        sort_keys=True) for day,code,supports,telemetry in results)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--source',default='r11-public-copy-r01')
    parser.add_argument('--date',default='2025-02-10')
    parser.add_argument('--label',required=True)
    args=parser.parse_args()
    if not all(re.fullmatch('[a-z0-9-]{1,64}',value) for value in (args.source,args.label)):
        parser.error('comparison requires bounded source and output labels')
    revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    scope=observe_scope_resources()
    if (revision!=args.expected_revision or os.getuid()!=1005 or scope['cpu_cores']!=16
            or scope['memory_max_bytes']!=100*1024**3):
        raise ValueError('cost batching requires its published code and sixteen-core/100-GiB guard')
    root=OUTPUT/args.source
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    complete=check_signed(pub.read_json(root/'COMPLETE.json'))
    if args.date not in complete['dates']:
        raise ValueError('component date must belong to the accepted source')
    stages=check_signed(pub.read_json(root/'f40/f40_stages.json'))['stages']
    definition=next(row for row in stages if row['stage']=='cost')
    parameters=StructuralCalibrationParameters(**definition['input_parameters'])
    source_path,source=_load_sources(root,[args.date],complete['revision'])[args.date]
    path,manifest=prepared_source(pub,root,args.date,source)
    eligible=sorted((row for row in manifest['sources']
        if 0<row.get('orders',0)*row.get('episodes',0)<=30_000
        and 0<row.get('episodes',0)<=128 and row['bytes']<=256*1024),key=lambda row:row['code'])
    if len(eligible)<16:
        raise ValueError('component requires sixteen nonempty ordinary stock inputs')
    selected=[eligible[int(index)] for index in np.linspace(0,len(eligible)-1,16,dtype=int)]
    hot=HOT/args.label;hot.mkdir(exist_ok=False)
    os.environ['SIRUI_F40_TEMP_ROOT']=str(hot)
    measurements=[];reference=None;startup={}
    with local_f40_sources(path,manifest) as folder, _matching_pool(16,1,
            process_context='fork',startup_measurements=startup,resource_sample=scope_sample) as pool:
        tasks=[(str(folder/row['file']),row,'cost',asdict(parameters),definition['theta40_L_input'])
            for _ in range(32) for row in selected]
        batches=list(small_cost_task_batches(tasks))
        for repeat in range(6):
            for mode in (('python','native') if repeat%2==0 else ('native','python')):
                before=scope_sample();started=time.perf_counter()
                results=list(_bounded_cost_map(pool,tasks) if mode=='native' else
                    _bounded_map(pool,tasks,_collect_f40_stage_with_resources))
                timing=dict(cpu_seconds=scope_sample()['cpu_seconds']-before['cpu_seconds'],
                    wall_seconds=time.perf_counter()-started)
                science=scientific_results(results)
                if reference is None:reference=science
                if science!=reference or len(results)!=512:
                    raise ValueError('cost batches changed a stock support, count or multiplicity')
                measurements.append(dict(repeat=repeat,mode=mode,timing=timing))
    result=signed(dict(schema_version='sse-small-cost-batch-component-v1',revision=revision,
        source=args.source,source_complete_sha256=complete['content_sha256'],date=args.date,
        selected=selected,ordinary_stock_replays=32,tasks=512,batches=len(batches),workers=16,
        measurements=measurements,summary=summary(measurements),startup=startup,
        scientific_identity=reference,comparisons=12,bitwise_passed=True,
        raw_data_persisted=False,formal_601_days_started=False,
        timing_boundary='dispatch_read_compute_return_and_pool_handoff',
        purpose='same-input scheduling component; no full-period speed estimate'))
    persist(args.label+'.json',result,retain_control=False)
    print(json.dumps(dict(tasks=512,batches=len(batches),summary=result['summary'])),flush=True)


if __name__=='__main__':
    main()
