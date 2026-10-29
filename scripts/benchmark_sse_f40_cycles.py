"""用三日派生事实的连续周期测量 F40 稳态交接与未命中缓存的完整开销。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import _bootstrap
import numpy as np

from algobench.artifact_io import ObjectPublication
from algobench.formal_calibration_quantiles import WeightedSupportRun
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_pair_native import PairNativeExecution,pair_native_execution
from algobench.formal_calibration_assignment_native import calibration_assignment_execution
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from benchmark_open5m_f40_resource_pipeline import compare_stage
from benchmark_sse_h2_h3_speed import OUTPUT,CONTROL,HOT
from calibrate_open5m_f40_stages import _load_sources,_matching_pool,_bounded_days,_day_stage,stage_workers
from run_sse_public340_calibration import PhaseSampler,check_signed,signed,Calibration,parse_args
from run_sse_adapter_acceptance import scope_sample
from sirui_trading_window import active_monotonic


def sample():
    row=scope_sample()
    return dict(active_seconds=row['wall'],cpu_seconds=row['cpu_seconds'],memory_bytes=row['memory_bytes'])


def reference(pub,root,stage,day,local):
    folder=root/'f40/f40_stages'/stage/('date='+day)
    receipt=pub.read_json(folder/'receipt.json')
    paths={}
    for name,field in [('supports.npz','support_sha256'),('stock_audit.jsonl','audit_sha256')]:
        paths[name]=local/(stage+'-'+day+'-'+name)
        pub.stage_verified(folder/name,paths[name],expected_sha256=receipt[field],maximum_bytes=1024**3)
    with np.load(paths['supports.npz'],allow_pickle=False) as arrays:
        supports={name:WeightedSupportRun(arrays[name+'_values'],arrays[name+'_weights'],eligible)
            for name,eligible in receipt['eligible'].items()}
    return supports,paths['stock_audit.jsonl'],receipt


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--source',required=True)
    parser.add_argument('--label',required=True)
    parser.add_argument('--day-concurrency',type=int,choices=(3,6),default=3)
    parser.add_argument('--anchor-concurrency',type=int,choices=(1,3,6))
    parser.add_argument('--only-anchor',action='store_true')
    args=parser.parse_args()
    if args.anchor_concurrency is not None and args.anchor_concurrency>args.day_concurrency:
        parser.error('anchor concurrency must fit the day budget')
    if any(not re.fullmatch('[a-z0-9-]{1,64}',value) for value in (args.source,args.label)):
        parser.error('source and label must be bounded task names')
    if subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()!=args.expected_revision:
        raise ValueError('cycle probe revision differs')
    resources=observe_scope_resources()
    if os.getuid()!=1005 or resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3:
        raise ValueError('cycle probe requires the wenjie sixteen-core/100-GiB guard')
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    source_root=OUTPUT/args.source
    complete=check_signed(pub.read_json(source_root/'COMPLETE.json'))
    if not complete['timing_only'] or complete['formal_601_days_started'] or len(complete['dates'])!=3:
        raise ValueError('cycle probe requires one completed three-date timing run')
    identity=check_signed(pub.read_json(source_root/'run_identity.json'))
    if identity.get('pair_native_execution') is not None:
        raise ValueError('cycle probe requires Python matching')
    assignment=identity.get('f40_assignment_native')
    assignment_build=assignment['build_manifest'] if assignment is not None else None
    prepared_dictionary=identity['f40_date_schedule'].get('prepared_use_dictionary',True)
    configured={stage:args.day_concurrency for stage in ('episode','anchor','cost','match_1')}
    configured['anchor']=args.anchor_concurrency or args.day_concurrency
    stages=check_signed(pub.read_json(source_root/'f40/f40_stages.json'))
    sources=_load_sources(source_root,complete['dates'],complete['revision'])
    hot=HOT/args.label
    hot.mkdir(exist_ok=False)
    os.environ['SIRUI_F40_TEMP_ROOT']=str(hot)
    settings=parse_args(['--output',str(OUTPUT/args.label),'--control',str(CONTROL/args.label),
        '--hot',str(hot),'--expected-revision',args.expected_revision,'--dates',*complete['dates'],'--timing-only'])
    capacity=Calibration(settings)
    admission=capacity.capacity()
    capacity.publish('admission.json',admission)
    measurements={};checks=[]
    with tempfile.TemporaryDirectory(prefix='reference-',dir=hot) as directory, pair_native_execution(PairNativeExecution()), calibration_assignment_execution(assignment_build):
        local=Path(directory)
        for specification in stages['stages']:
            stage=specification['stage']
            if args.only_anchor and stage!='anchor':continue
            expected={day:reference(pub,source_root,stage,day,local) for day in complete['dates']}
            parameters=StructuralCalibrationParameters(**specification['input_parameters'])
            concurrency=configured[stage]
            jobs=[(str(cycle)+'/'+day,(cycle,day,*sources[day])) for cycle in range(args.day_concurrency) for day in complete['dates']]
            boundaries={};outputs={};startup={}
            before=sample()
            with PhaseSampler() as sampler, _matching_pool(stage_workers(stage,16,concurrency),1,
                    process_context='fork',startup_measurements=startup,resource_sample=scope_sample,
                    borrow_sides=stage=='match_1') as pool:
                def run_job(key,inputs):
                    cycle,day,path,source=inputs
                    start=active_monotonic()
                    combined,receipt=_day_stage(root=OUTPUT/args.label/('cycle-'+str(cycle)),day=day,
                        source_path=path,source=source,stage=stage,parameters=parameters,
                        theta_length=specification['theta40_L_input'],pool=pool,
                        progress_path=CONTROL/args.label/'progress.json',input_cache=None,
                        prepared_use_dictionary=prepared_dictionary)
                    boundaries[key]=dict(compute_started_active_seconds=start,ended_active_seconds=active_monotonic())
                    return combined,receipt
                for key,value in _bounded_days(jobs,run_job,concurrency):outputs[key]=value
            after=sample()
            samples=[before,*sampler.samples,after]
            measurements[stage]=dict(jobs=boundaries,samples=samples,startup=startup,
                day_concurrency=concurrency,
                wall_seconds=after['active_seconds']-before['active_seconds'],
                cpu_seconds=after['cpu_seconds']-before['cpu_seconds'])
            for key,(combined,receipt) in outputs.items():
                cycle,day=key.split('/')
                audit=local/(stage+'-'+cycle+'-'+day+'-actual.jsonl')
                pub.stage_verified(OUTPUT/args.label/('cycle-'+cycle)/'f40_stages'/stage/('date='+day)/'stock_audit.jsonl',
                    audit,expected_sha256=receipt['audit_sha256'],maximum_bytes=128*1024**2)
                checks.append(dict(job=key,stage=stage,**compare_stage(expected[day],(combined,audit,receipt))))
            outputs.clear()
            capacity.publish('progress.json',dict(completed_stages=list(measurements)))
    result=dict(schema_version='sse-f40-complete-cycle-probe-v1',revision=args.expected_revision,
        source_root=str(source_root),source_revision=complete['revision'],source_complete_sha256=complete['content_sha256'],
        source_stages_sha256=stages['content_sha256'],dates=complete['dates'],repetitions=args.day_concurrency,
        resources=resources,input_cache_bytes=0,prepared_use_dictionary=prepared_dictionary,
        cache_policy='all_archive_misses_conservative_for_full_period',
        pair_native_enabled=False,day_concurrency=args.day_concurrency,stage_day_concurrency=configured,
        f40_assignment_native=assignment,
        component_only=args.only_anchor,component_workers=1,borrow_sides='match_1' in measurements,
        raw_doris_queries=0,formal_601_days_started=False,stages=measurements,checks=checks,
        passed=len(checks)==(3 if args.only_anchor else 12)*args.day_concurrency and all(row['passed'] for row in checks))
    capacity.f40_inventory_pending=True
    capacity.capacity(completed=3)
    capacity.publish('result.json',signed(result))
    print(json.dumps(dict(passed=result['passed'],checks=len(checks),stages=list(measurements))),flush=True)


if __name__=='__main__':main()
