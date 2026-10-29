"""Profile bounded F40 stock tasks from retained signed calibration facts."""
from __future__ import annotations
import argparse
from contextlib import ExitStack, nullcontext
from dataclasses import asdict
import json
import os
from pathlib import Path
import pstats
import re
import subprocess
import time
import _bootstrap

from algobench.artifact_io import ObjectPublication
from algobench.formal_f40_stages import collect_f40_stage,local_f40_sources
from algobench.formal_pair_native import PairNativeExecution,pair_native_execution
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from benchmark_sse_h2_h3_speed import OUTPUT,CONTROL,HOT,persist
from run_sse_public340_calibration import check_signed,signed,Calibration,parse_args
import run_sse_public340_calibration as job
from run_sse_adapter_acceptance import scope_sample
from calibrate_open5m_f40_stages import _matching_pool,_bounded_map,_collect_f40_stage_with_resources

NATIVE={}
PROFILE=True
BOUNDARY_CPU=False
BORROW_SIDES=False
STAGES=('cost','match')


def profile_stock(task):
    path,source,parameters=task
    os.environ['SIRUI_F40_CURRENT_STOCK']=source['date']+'/'+source['code']
    rows=[]
    with pair_native_execution(PairNativeExecution(**(NATIVE or {}))):
        for stage in STAGES:
            started=time.process_time()
            task=(path,source,stage,parameters,1.)
            worker=_collect_f40_stage_with_resources if BORROW_SIDES else collect_f40_stage
            if BOUNDARY_CPU:
                from benchmark_pair_native_round3 import stage_clocks
            with stage_clocks() if BOUNDARY_CPU else nullcontext() as diagnostic:
                result=(job.profile_worker_call(stage,worker,task) if PROFILE else worker(task))
            rows.append(dict(stage=stage,cpu_seconds=time.process_time()-started,
                eligible={name:run.eligible_observations for name,run in result[2].items()},
                support_identity={name:job.support_identity(run) for name,run in result[2].items()},
                science=result[3],**(dict(boundary_cpu=diagnostic['phases']) if BOUNDARY_CPU else {})))
    return dict(date=source['date'],code=source['code'],stages=rows)


def main():
    global NATIVE,PROFILE,BOUNDARY_CPU,BORROW_SIDES,STAGES
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',required=True);parser.add_argument('--build',type=Path)
    parser.add_argument('--label',default='sh6-f40-stock-profile-r01')
    parser.add_argument('--component-workers',type=int,choices=(1,2,4),default=1)
    parser.add_argument('--unprofiled',action='store_true')
    parser.add_argument('--boundary-cpu',action='store_true')
    parser.add_argument('--date')
    parser.add_argument('--borrow-sides',action='store_true')
    parser.add_argument('--stages',nargs='+',choices=('cost','match'),default=['cost','match'])
    parser.add_argument('--prewarm-candidates',action='store_true')
    args=parser.parse_args();assert os.getuid()==1005
    if args.prewarm_candidates and (not args.unprofiled or not args.date or args.component_workers!=1):
        parser.error('candidate preparation comparison requires one unprofiled date and sixteen workers')
    if args.boundary_cpu and (not args.unprofiled or args.borrow_sides or not args.date or args.component_workers!=1):
        parser.error('boundary CPU requires --unprofiled, one --date and single-threaded sides')
    BOUNDARY_CPU=args.boundary_cpu
    if args.borrow_sides and (not args.unprofiled or args.component_workers!=1):
        parser.error('side borrowing uses unprofiled, single-threaded component solvers')
    BORROW_SIDES=args.borrow_sides
    STAGES=tuple(args.stages)
    for name in (args.source,args.label):assert re.fullmatch('[a-z0-9-]{1,64}',name)
    from cleanup_s3_retired_trials import client
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie');objects=client('wenjie')
    source_root=OUTPUT/args.source;complete=check_signed(pub.read_json(source_root/'COMPLETE.json'))
    dates=complete['dates'] if args.date is None else [args.date]
    if not set(dates)<=set(complete['dates']):
        parser.error('component date must belong to the signed source')
    root=HOT/args.label;root.mkdir(exist_ok=False)
    os.environ['SIRUI_F40_TEMP_ROOT']=str(root)
    telemetry=root/'telemetry';telemetry.mkdir()
    os.environ['SIRUI_F40_TELEMETRY_DIR']=str(telemetry)
    revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    options=['--output',str(OUTPUT/args.label),'--control',str(CONTROL/args.label),
        '--hot',str(root),'--expected-revision',revision,'--timing-only',
        '--overlap-days','3']
    if args.build is not None:
        options.extend(['--pair-native-build',str(args.build)])
    config=parse_args(options)
    calibration=Calibration(config)
    NATIVE=calibration.native_options(f40=True)
    native_identity=calibration.native_identity()
    PROFILE=not args.unprofiled
    job.STATE=dict(function_profile_root=root/'profiles') if PROFILE else {}
    sampled=[];parameters={};prepared={}
    with ExitStack() as stack:
        for day in dates:
            receipt=pub.read_json(source_root/'f40/f40_stages/match_1'/('date='+day)/'receipt.json')
            parameters[day]=asdict(StructuralCalibrationParameters(**receipt['parameters']))
            audit=root/(day+'-audit.jsonl')
            pub.stage_verified(source_root/'f40/f40_stages/match_1'/('date='+day)/'stock_audit.jsonl',audit,
                expected_sha256=receipt['audit_sha256'],maximum_bytes=64*1024**2)
            sampled.extend(json.loads(line) for line in audit.read_text().splitlines())
            prefix=(source_root/'f40/f40_episode_cache'/('date='+day)).relative_to('/home/wenjie/hdd-store').as_posix()+'/'
            page=objects.page(prefix);assert page['complete']
            paths=[Path('/home/wenjie/hdd-store')/row['key'] for row in page['rows'] if row['key'].endswith('/manifest.json')]
            assert len(paths)==1
            manifest=pub.read_json(paths[0])
            folder=stack.enter_context(local_f40_sources(paths[0],manifest))
            prepared[day]={row['code']:(str(folder/row['file']),row) for row in manifest['sources']}
        sampled.sort(key=lambda row:(row['worker_wall_seconds'],row['date'],row['code']))
        probabilities=(0.,.05,.1,.2,.3,.4,.5,.6,.7,.8,.85,.9,.95)
        indices={int(round(p*(len(sampled)-1))) for p in probabilities}|set(range(len(sampled)-3,len(sampled)))
        selected=[sampled[i] for i in sorted(indices)]
        tasks=[(*prepared[row['date']][row['code']],parameters[row['date']]) for row in reversed(selected)]
        before=scope_sample();start=time.monotonic()
        preparation={}
        if args.prewarm_candidates:
            from algobench.formal_f40_candidates import prepare_f40_candidate_kernel
            warm_wall,warm_cpu=time.perf_counter(),time.process_time()
            prepare_f40_candidate_kernel()
            preparation=dict(wall_seconds=time.perf_counter()-warm_wall,cpu_seconds=time.process_time()-warm_cpu)
        with _matching_pool(16//args.component_workers,args.component_workers,process_context='fork',borrow_sides=BORROW_SIDES) as pool:
            results=list(_bounded_map(pool,tasks,profile_stock))
        seconds=time.monotonic()-start;cpu=scope_sample()['cpu_seconds']-before['cpu_seconds']
    profiles={}
    for stage in STAGES if PROFILE else ():
        files=sorted((root/'profiles').glob(stage+'-*.pstats'))
        stats=pstats.Stats(*map(str,files))
        top=sorted(stats.stats.items(),key=lambda row:row[1][2],reverse=True)[:40]
        profiles[stage]=dict(self_cpu_seconds=sum(row[2] for row in stats.stats.values()),
            top40=[dict(file=key[0],line=key[1],function=key[2],calls=value[1],self_cpu=value[2],cumulative_cpu=value[3]) for key,value in top])
    events=[json.loads(line) for p in telemetry.glob('*.jsonl') for line in p.read_text().splitlines()]
    result=signed(dict(source=args.source,source_complete_sha256=complete['content_sha256'],
        revision=revision,native_identity=native_identity,
        component_workers=args.component_workers,stock_workers=16//args.component_workers,profiled=PROFILE,borrow_sides=BORROW_SIDES,
        boundary_cpu=BOUNDARY_CPU,dates=dates,candidate_preparation=preparation,
        prewarm_candidates=args.prewarm_candidates,preparation_included_in_component_timing=True,
        selected=[{k:row[k] for k in ('date','code','worker_wall_seconds')} for row in selected],
        seconds=seconds,cpu_seconds=cpu,profiles=profiles,matching_events=events,stocks=results,
        purpose='bounded_component_attribution_not_a_full_period_speed_estimate'))
    persist(args.label+'.json',result,retain_control=False)
    print(json.dumps(dict(stocks=len(selected),seconds=seconds,cpu_seconds=cpu,content_sha256=result['content_sha256'])),flush=True)


if __name__=='__main__':main()
