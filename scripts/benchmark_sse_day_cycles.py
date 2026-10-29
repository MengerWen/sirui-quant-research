"""用正式三日在途调度的连续周期测量两遍取数、计算及签收。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from copy import copy
import json
import multiprocessing
import os
from pathlib import Path
import re
import subprocess

import _bootstrap
import run_sse_public340_calibration as job
from benchmark_sse_h2_h3_speed import OUTPUT,CONTROL,HOT,compare_daily_outputs,complete_dispatch_cycles,read_day_receipt
from algobench.formal_factor_resources import observe_scope_resources
from sirui_trading_window import active_monotonic


def cycle_day(task):
    cycle,phase,day,codes=task
    context=job.DAY_CONTEXT
    original=context['args']
    settings=copy(original)
    for field in ('output','control','hot'):
        setattr(settings,field,getattr(original,field)/('cycle-'+str(cycle)))
    context['args']=settings
    try:
        return job.collect_day_process((phase,day,codes))
    finally:
        context['args']=original


def scope_sample():
    row=job.adapter.scope_sample()
    return dict(active_seconds=row['wall'],cpu_seconds=row['cpu_seconds'],memory_bytes=row['memory_bytes'])


def cycle_campaign(settings,identity,cycle):
    child_settings=copy(settings)
    for field in ('output','control','hot'):
        setattr(child_settings,field,getattr(settings,field)/('cycle-'+str(cycle)))
    child=job.Calibration(child_settings)
    child.identity=identity
    child.publish('run_identity.json',identity)
    return child


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--source',required=True)
    parser.add_argument('--source-guard',type=Path,required=True)
    parser.add_argument('--label',required=True)
    args=parser.parse_args()
    if any(not re.fullmatch('[a-z0-9-]{1,64}',value) for value in (args.source,args.label)):
        parser.error('source and label must be bounded task names')
    if subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()!=args.expected_revision:
        raise ValueError('day cycle execution revision differs')
    resources=observe_scope_resources()
    if os.getuid()!=1005 or resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3:
        raise ValueError('day cycles require the wenjie sixteen-core/100-GiB guard')
    from algobench.artifact_io import ObjectPublication
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    source=OUTPUT/args.source
    complete=job.check_signed(pub.read_json(source/'COMPLETE.json'))
    guard=pub.read_json(args.source_guard)
    if (complete['revision']!=args.expected_revision or not complete['timing_only']
            or complete['formal_601_days_started'] or len(complete['dates'])!=3
            or guard['exit_code']!=0 or guard['git_revision']!=args.expected_revision):
        raise ValueError('day cycles require a completed same-revision three-date source')
    command=guard['business_command_timing']['command']
    index=next(i for i,part in enumerate(command) if Path(part).name=='run_sse_public340_calibration.py')
    settings=job.parse_args(command[index+1:])
    if (settings.output!=source or settings.expected_revision!=args.expected_revision or settings.overlap_days not in (3,4,6)
            or settings.pair_native_build is not None or getattr(settings,'retain_day_memory',False) or settings.profile_daily_only):
        raise ValueError('day cycle source must use the formal bounded Python day schedule')
    settings=copy(settings)
    settings.output,settings.control,settings.hot=OUTPUT/args.label,CONTROL/args.label,HOT/args.label
    if settings.hot.exists():raise FileExistsError('day cycle timing requires a fresh label: '+args.label)
    campaign=job.Calibration(settings)
    dates,members,catalog=campaign.references()
    original_identity=job.check_signed(pub.read_json(source/'run_identity.json'))
    if campaign.identity!=original_identity:
        raise ValueError('day cycle configuration differs from its source')
    admission=campaign.capacity()
    payload=sum(sum(int(item['bytes']) for item in read_day_receipt(pub,source,phase,day)['artifacts'].values())
        for phase in ('kernel','structural') for day in dates)
    concurrency=settings.overlap_days
    repetitions=concurrency
    future=repetitions*payload+64*1024**2
    if admission['known_write_bytes']+future>admission['envelope_bytes']:
        raise ValueError('continuous day payloads exceed the existing timing envelope')
    campaign.publish('admission.json',{**admission,'planned_cycle_payload_bytes':future,
        'source_daily_payload_bytes':payload,'metadata_reserve_bytes':64*1024**2})
    from snapshot.account_sql import configure_account_sql
    configure_account_sql(settings.sql_limit)
    from algobench.event_prestate_accel import prepare_event_prestate_kernel
    from algobench.formal_lifecycle_accel import prepare_lifecycle_kernel
    from algobench.formal_real_data_calibration import _prepare_structural_numeric_kernels
    prepare_event_prestate_kernel();prepare_lifecycle_kernel();_prepare_structural_numeric_kernels()
    engineering=pub.read_json(settings.engineering_kernel)
    if job.sha(settings.engineering_kernel)!=settings.engineering_kernel_sha256:
        raise ValueError('day cycle engineering kernel changed')
    values=engineering.get('pilot_scales',engineering.get('parameters'))
    from snapshot.day_pipeline import DayPipeline
    stages={}
    for phase in ('kernel','structural'):
        context=multiprocessing.get_context('fork')
        stop=context.Event()
        ledger=str(settings.hot/'resource-ledgers'/phase)
        from algobench.formal_worker_memory import SharedByteBudget
        raw_budget=SharedByteBudget(16*1024**3,context)
        pipeline=DayPipeline(max_days=concurrency)
        boundaries={};receipts=[];controls=[]
        children=[cycle_campaign(settings,campaign.identity,cycle) for cycle in range(repetitions)]
        before=scope_sample()
        with job.PhaseSampler() as sampler, ProcessPoolExecutor(max_workers=concurrency,mp_context=context,
                initializer=job.initialize_day_process,
                initargs=(settings,campaign.identity,catalog,values if phase=='structural' else None,ledger,stop,raw_budget)) as pool:
            for future in [pool.submit(job.ready_day_process) for _ in range(concurrency)]:future.result()
            def collect(item,tail):
                cycle,day=item
                key=str(cycle)+'/'+day
                boundaries[key]=dict(compute_started_active_seconds=active_monotonic())
                future=pool.submit(cycle_day,(cycle,phase,day,members[day]))
                tail()
                return future.result()
            for result in pipeline.map([(cycle,day) for cycle in range(repetitions) for day in dates],collect):
                if result.error is not None:raise result.error
                cycle,day=result.item;receipt=result.value;child=children[cycle]
                start=active_monotonic()
                child.publish(Path(phase)/day/'receipt.json',receipt)
                receipts.append((cycle,receipt))
                selected=[r for c,r in receipts if c==cycle]
                if phase=='structural':
                    month=job.sum_censoring_counts(r['censoring'] for r in selected if r['date'][:7]==day[:7])
                    if not month['passed']:raise ValueError('day cycle D9 failed')
                    child.publish(Path('monthly')/(day[:7]+'.json'),month)
                child.publish('progress.json',dict(phase=phase,completed_dates=[r['date'] for r in selected]))
                child.publish('daily_capacity.json',child.incremental_capacity(selected))
                controls.append(active_monotonic()-start)
                boundaries[str(cycle)+'/'+day]['ended_active_seconds']=active_monotonic()
        if raw_budget.used.value:raise ValueError('day cycle owners left raw-memory reservations')
        after=scope_sample()
        samples=[before,*sampler.samples,after]
        stages[phase]=dict(jobs=boundaries,samples=samples,
            peak_pending_days=pipeline.peak_days,peak_active_days=pipeline.peak_active_days,
            steady=complete_dispatch_cycles(samples,list(boundaries.values()),inflight=concurrency),
            per_date_control_seconds=controls,wall_seconds=after['active_seconds']-before['active_seconds'],
            cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],raw_memory_peak_bytes=raw_budget.peak.value)
        campaign.publish('progress.json',dict(completed_phases=list(stages)))
    checks=[]
    for cycle in range(repetitions):
        checks.extend(dict(cycle=cycle,**row) for row in compare_daily_outputs(pub,[source,settings.output/('cycle-'+str(cycle))],dates))
    campaign.f40_inventory_pending=True
    campaign.publish('final_capacity.json',campaign.capacity(completed=3))
    result=job.signed(dict(schema_version='sse-complete-day-cycle-probe-v1',revision=args.expected_revision,
        source_root=str(source),source_complete_sha256=complete['content_sha256'],dates=dates,
        repetitions=repetitions,day_concurrency=concurrency,
        parser_threads=settings.parser_threads,
        resources=resources,pair_native_enabled=campaign.identity.get('pair_dispatch') is not None,
        pair_dispatch=campaign.identity.get('pair_dispatch'),priority_native=campaign.identity.get('priority_native'),
        exact_object_native=campaign.identity.get('exact_object_native'),
        event_order_native=campaign.identity.get('event_order_native'),
        formal_601_days_started=False,raw_data_persisted=False,
        cycle_boundary='parent_dispatch_to_next_parent_dispatch_including_acceptance',
        stages=stages,checks=checks,passed=len(checks)==6*repetitions and all(row['passed'] for row in checks)))
    campaign.publish('result.json',result)
    print(json.dumps(dict(passed=result['passed'],checks=len(checks),
        effective_cores={phase:row['steady']['effective_cores'] for phase,row in stages.items()})),flush=True)


if __name__=='__main__':main()
