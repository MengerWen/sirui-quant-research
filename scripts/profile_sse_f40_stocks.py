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
TASK_INDEX=0


def validate_signed_day_stage(receipt,source):
    from sse_f40_exactness import validate_stage_binding
    from algobench.formal_f40_stages import STAGE_SCHEMA
    validate_stage_binding(receipt,source)
    if (receipt['schema_version']!=STAGE_SCHEMA or receipt['stage']!='match_1'
            or receipt['completed_stocks']!=len(source['sources'])):
        raise ValueError('single-day matching stage differs from its verified facts')


def profile_stock(task):
    global TASK_INDEX
    TASK_INDEX+=1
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
    from algobench.formal_worker_memory import _resident_bytes
    return dict(date=source['date'],code=source['code'],stages=rows,
        worker_pid=os.getpid(),worker_task_index=TASK_INDEX,resident_after_bytes=_resident_bytes())


def main():
    global NATIVE,PROFILE,BOUNDARY_CPU,BORROW_SIDES,STAGES
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',required=True);parser.add_argument('--build',type=Path)
    parser.add_argument('--source-root',type=Path)
    parser.add_argument('--signed-day-source',action='store_true')
    parser.add_argument('--stock-workers',type=int)
    parser.add_argument('--repeats',type=int,default=1)
    parser.add_argument('--label',default='sh6-f40-stock-profile-r01')
    parser.add_argument('--component-workers',type=int,choices=(1,2,4),default=1)
    parser.add_argument('--unprofiled',action='store_true')
    parser.add_argument('--boundary-cpu',action='store_true')
    parser.add_argument('--date')
    parser.add_argument('--borrow-sides',action='store_true')
    parser.add_argument('--stages',nargs='+',choices=('cost','match'),default=['cost','match'])
    args=parser.parse_args();assert os.getuid()==1005
    if args.stock_workers is None:args.stock_workers=16//args.component_workers
    if not 1<=args.stock_workers<=16 or not 1<=args.repeats<=4:
        parser.error('stock workers must fit sixteen cores and repeats must be one through four')
    if args.stock_workers*args.component_workers>16:
        parser.error('stock and component workers exceed sixteen cores')
    if args.signed_day_source and (not args.date or not args.unprofiled or args.stages!=['match']):
        parser.error('signed-day profiling requires one explicit date and unprofiled matching')
    if args.boundary_cpu and (not args.unprofiled or args.borrow_sides or not args.date or args.component_workers!=1):
        parser.error('boundary CPU requires --unprofiled, one --date and single-threaded sides')
    BOUNDARY_CPU=args.boundary_cpu
    if args.borrow_sides and (not args.unprofiled or args.component_workers!=1):
        parser.error('side borrowing uses unprofiled, single-threaded component solvers')
    BORROW_SIDES=args.borrow_sides
    STAGES=tuple(args.stages)
    for name in (args.source,args.label):assert re.fullmatch('[a-z0-9-]{1,64}',name)
    from cleanup_s3_retired_trials import client
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True);objects=client('wenjie')
    source_root=args.source_root or OUTPUT/args.source
    if ('..' in source_root.parts or not source_root.is_absolute()
            or Path('/home/wenjie/hdd-store/outputs/sirui') not in source_root.parents):
        parser.error('source root must be below the canonical wenjie result directory')
    proof_kind='run_identity' if args.signed_day_source else 'COMPLETE'
    source_proof=check_signed(pub.read_json(source_root/(proof_kind+'.json')))
    if args.signed_day_source:
        from algobench.formal_calibration_lineage import scientific_code_identity
        if source_proof['scientific_code']['content_sha256']!=scientific_code_identity()['content_sha256']:
            raise ValueError('single-day source scientific code identity differs')
    dates=source_proof['dates'] if args.date is None else [args.date]
    if not set(dates)<=set(source_proof['dates']):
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
            if args.signed_day_source:
                from calibrate_open5m_f40_stages import _load_sources
                source_path,source=_load_sources(source_root,[day],revision)[day]
                validate_signed_day_stage(receipt,source)
                if pub.readback_sha256(source_root/'f40/f40_stages/match_1'/('date='+day)/'supports.npz')!=receipt['support_sha256']:
                    raise ValueError('single-day matching support hash differs')
            parameters[day]=asdict(StructuralCalibrationParameters(**receipt['parameters']))
            audit=root/(day+'-audit.jsonl')
            pub.stage_verified(source_root/'f40/f40_stages/match_1'/('date='+day)/'stock_audit.jsonl',audit,
                expected_sha256=receipt['audit_sha256'],maximum_bytes=64*1024**2)
            sampled.extend(json.loads(line) for line in audit.read_text().splitlines())
            if args.signed_day_source:
                from benchmark_sse_f40_encoding import prepared_source
                manifest_path,manifest=prepared_source(pub,source_root,day,source,
                    parameters=parameters[day],execution=source_proof['f40_date_schedule'])
            else:
                prefix=(source_root/'f40/f40_episode_cache'/('date='+day)).relative_to('/home/wenjie/hdd-store').as_posix()+'/'
                page=objects.page(prefix);assert page['complete']
                paths=[Path('/home/wenjie/hdd-store')/row['key'] for row in page['rows'] if row['key'].endswith('/manifest.json')]
                assert len(paths)==1
                manifest_path=paths[0];manifest=pub.read_json(manifest_path)
            if sum(row['bytes'] for row in manifest['sources'])>1024**3:
                raise MemoryError('single-day prepared source exceeds one GiB')
            folder=stack.enter_context(local_f40_sources(manifest_path,manifest))
            prepared[day]={row['code']:(str(folder/row['file']),row) for row in manifest['sources']}
        sampled.sort(key=lambda row:(row['worker_wall_seconds'],row['date'],row['code']))
        probabilities=(0.,.05,.1,.2,.3,.4,.5,.6,.7,.8,.85,.9,.95)
        indices={int(round(p*(len(sampled)-1))) for p in probabilities}|set(range(len(sampled)-3,len(sampled)))
        selected=[sampled[i] for i in sorted(indices)]
        tasks=[(*prepared[row['date']][row['code']],parameters[row['date']]) for row in reversed(selected)]
        before=scope_sample();start=time.monotonic()
        with _matching_pool(args.stock_workers,args.component_workers,process_context='fork',borrow_sides=BORROW_SIDES) as pool:
            results=list(_bounded_map(pool,tasks*args.repeats,profile_stock))
        seconds=time.monotonic()-start;cpu=scope_sample()['cpu_seconds']-before['cpu_seconds']
    profiles={}
    for stage in STAGES if PROFILE else ():
        files=sorted((root/'profiles').glob(stage+'-*.pstats'))
        stats=pstats.Stats(*map(str,files))
        top=sorted(stats.stats.items(),key=lambda row:row[1][2],reverse=True)[:40]
        profiles[stage]=dict(self_cpu_seconds=sum(row[2] for row in stats.stats.values()),
            top40=[dict(file=key[0],line=key[1],function=key[2],calls=value[1],self_cpu=value[2],cumulative_cpu=value[3]) for key,value in top])
    events=[json.loads(line) for p in telemetry.glob('*.jsonl') for line in p.read_text().splitlines()]
    allocator_names=('MALLOC_ARENA_MAX','MALLOC_MMAP_THRESHOLD_','MALLOC_TRIM_THRESHOLD_')
    result=signed(dict(source=args.source,source_root=str(source_root),source_complete_sha256=source_proof['content_sha256'] if proof_kind=='COMPLETE' else None,
        source_proof_kind=proof_kind,source_run_identity_sha256=source_proof['content_sha256'] if args.signed_day_source else None,
        revision=revision,native_identity=native_identity,
        component_workers=args.component_workers,stock_workers=args.stock_workers,repeats=args.repeats,profiled=PROFILE,borrow_sides=BORROW_SIDES,
        allocator_environment={name:os.environ.get(name) for name in allocator_names},
        boundary_cpu=BOUNDARY_CPU,dates=dates,
        selected=[{k:row[k] for k in ('date','code','worker_wall_seconds')} for row in selected],
        seconds=seconds,cpu_seconds=cpu,profiles=profiles,matching_events=events,stocks=results,
        purpose='bounded_component_attribution_not_a_full_period_speed_estimate'))
    persist(args.label+'.json',result,retain_control=False)
    print(json.dumps(dict(stocks=len(selected),seconds=seconds,cpu_seconds=cpu,content_sha256=result['content_sha256'])),flush=True)


if __name__=='__main__':main()
