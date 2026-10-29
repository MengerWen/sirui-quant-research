"""用已登记日期的单股与认证时钟诊断 Python 公开输入准备。"""
from __future__ import annotations

import argparse
import cProfile
import gc
import json
import os
from pathlib import Path
import pstats
import re
import statistics
import subprocess
import time
from types import ModuleType,SimpleNamespace

import _bootstrap
from algobench.formal_pair_native import PairNativeExecution
from algobench.formal_factor_resources import observe_scope_resources
from benchmark_sse_h2_h3_speed import HOT,CONTROL,persist
from run_sse_public340_calibration import signed

BOUNDARY_CPU=False
PRIORITY_BUILD=None


def priority_call(function):
    from algobench import formal_structural_calibration as structural
    from algobench.formal_calibration_priority_native import load_calibration_priority
    from benchmark_sse_f40_native import summary
    native=load_calibration_priority(str(PRIORITY_BUILD))
    original=structural.build_f16_priority_primitives
    components=[]
    def compare(*args,**kwargs):
        rows=[]
        expected=None
        selected=None
        for repeat in range(6):
            for mode in (('python','native') if repeat%2==0 else ('native','python')):
                started,cpu=time.perf_counter(),time.process_time()
                result=(original if mode=='python' else native.primitives)(*args,**kwargs)
                timing=dict(cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-started)
                if result is None:
                    components.append(dict(applicable=False,reason='reference_domain_fallback'))
                    return original(*args,**kwargs)
                if mode=='native':selected=result
                if expected is None:expected=result
                for name in expected.__dataclass_fields__:
                    left,right=getattr(expected,name),getattr(result,name)
                    if left.dtype!=right.dtype or left.shape!=right.shape or left.tobytes()!=right.tobytes():
                        raise ValueError('F16 priority component differs: '+name)
                rows.append(dict(mode=mode,repeat=repeat,timing=timing))
        components.append(dict(applicable=True,input_rows=[len(frame) for frame in args],
            records=rows,bitwise_passed=True,**summary(rows)))
        return selected
    structural.build_f16_priority_primitives=compare
    try:
        result=function()
    finally:
        structural.build_f16_priority_primitives=original
    return result,dict(priority_components=components,priority_native_identity=native.identity)


def boundary_call(function):
    from measure_sse_cpu_boundaries import BoundaryTimer
    from algobench import formal_impacts as impacts
    timer=BoundaryTimer()
    names=('build_market_impacts','_validate_common_state_per_event','_queue_dilution_arrays',
           '_trade_pressure_arrays','_prior_rolling_rms','_inclusive_rolling_rms')
    originals={name:getattr(impacts,name) for name in names}
    try:
        for name,original in originals.items():
            setattr(impacts,name,timer.wrap('formal_impacts.'+name,original))
        with timer.capture() as functions:
            value=function()
        return value,dict(boundary_cpu=functions)
    finally:
        for name,original in originals.items():
            setattr(impacts,name,original)


def profile_call(function,*args,**kwargs):
    profiler=cProfile.Profile(timer=time.process_time)
    value=profiler.runcall(function,*args,**kwargs)
    functions=[]
    for key,row in pstats.Stats(profiler).stats.items():
        functions.append(dict(file=key[0],line=key[1],function=key[2],calls=row[1],
            self_seconds=row[2],cumulative_seconds=row[3],callers=[dict(file=caller[0],
                line=caller[1],function=caller[2],calls=cost[1],cumulative_seconds=cost[3])
                for caller,cost in row[4].items()]))
    return value,dict(self_cost=sorted(functions,key=lambda row:-row['self_seconds'])[:50],
        cumulative_cost=sorted(functions,key=lambda row:-row['cumulative_seconds'])[:50])


def profile_builder(function,records,*,captured=None):
    def collect(*args,**kwargs):
        value,cost=(profile_call(function,*args,**kwargs) if captured is None else
            (function(*args,**kwargs),{}))
        if captured is not None:captured.append(value[0])
        records.append(dict(phase='kernel' if kwargs.get('kernel_projection') else 'structural',
            input_phases=value[1]['phases'],numeric_prestate=value[1]['numeric_prestate'],
            **cost))
        return value
    return collect


def comparison_builder(function,reference,records):
    from run_sse_adapter_acceptance import input_frame_identity
    def collect(*args,**kwargs):
        samples=[]
        for repeat in range(4):
            outputs={}
            for mode in (('reference','candidate') if repeat%2==0 else ('candidate','reference')):
                started,cpu=time.perf_counter(),time.process_time()
                outputs[mode]=(reference if mode=='reference' else function)(*args,**kwargs)
                samples.append(dict(repeat=repeat,mode=mode,wall_seconds=time.perf_counter()-started,
                    cpu_seconds=time.process_time()-cpu))
            checks={}
            for name in ('events','lifecycle','event_prestate'):
                left=input_frame_identity(getattr(outputs['reference'][0],name),{})
                right=input_frame_identity(getattr(outputs['candidate'][0],name),{})
                checks[name]=dict(reference_sha256=left['hash'],candidate_sha256=right['hash'],
                    equal=left['hash']==right['hash'])
            if not all(row['equal'] for row in checks.values()):
                raise ValueError('public input comparison differs: '+str(checks))
            samples[-1]['comparison']=checks
        records.append(dict(phase='kernel' if kwargs.get('kernel_projection') else 'structural',
            samples=samples,median_cpu_seconds={mode:statistics.median(row['cpu_seconds']
                for row in samples if row['mode']==mode) for mode in ('reference','candidate')},
            input_phases=outputs['candidate'][1]['phases']))
        return outputs['candidate']
    return collect


def profile_collectors(value,local,*,date,code,scales):
    from algobench.formal_sse_calibration import collect_structural
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench.formal_exactness import frame_exactness_identity
    from algobench.formal_pair_native import pair_native_execution
    from run_sse_public340_calibration import SPEC,support_identity
    import pandas as pd
    quote=resolve_quote_tick_metadata(date=date,code=code,exchange='XSHG')
    results=[]
    with pair_native_execution(PairNativeExecution()):
        diagnostic_mode='priority_components' if PRIORITY_BUILD else 'boundaries' if BOUNDARY_CPU else 'profile'
        for mode in ('timing',diagnostic_mode):
            telemetry={};source=local/(mode+'-f40.parquet')
            def collect():
                return collect_structural(value,window_spec=SPEC,quote=quote,scales=scales,
                    f40_source_path=source,telemetry_out=telemetry,method_version=3)
            start=time.perf_counter();cpu=time.process_time()
            output,cost=(profile_call(collect) if mode=='profile' else
                         priority_call(collect) if mode=='priority_components' else
                         boundary_call(collect) if mode=='boundaries' else (collect(),{}))
            measured=dict(wall_seconds=time.perf_counter()-start,cpu_seconds=time.process_time()-cpu)
            result,facts,lineage,variants=output
            science=dict(supports={name:support_identity(run) for name,run in result.supports.items()},
                variants={name:support_identity(run) for name,run in variants.items()},
                facts=frame_exactness_identity(pd.read_parquet(source)),lineage=lineage)
            results.append(dict(mode=mode,timing=measured,execution=telemetry,science=science,**cost))
    if results[0]['science']!=results[1]['science']:
        raise ValueError('collector profiling changes scientific output')
    return dict(passed=True,profile_timer=('process_time component calls' if PRIORITY_BUILD else
        'thread_time function boundaries' if BOUNDARY_CPU else 'process_time'),runs=results)


def main():
    global BOUNDARY_CPU,PRIORITY_BUILD
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--label',required=True)
    parser.add_argument('--date',default='2026-06-30')
    parser.add_argument('--codes',nargs='+',default=['600839','603322'])
    parser.add_argument('--collectors',action='store_true')
    parser.add_argument('--boundary-cpu',action='store_true')
    parser.add_argument('--priority-build',type=Path)
    parser.add_argument('--reference-revision')
    args=parser.parse_args()
    if args.boundary_cpu and not args.collectors:
        parser.error('boundary CPU requires collector mode')
    if args.priority_build and (not args.collectors or args.boundary_cpu):
        parser.error('priority comparison requires collector mode without boundary timing')
    BOUNDARY_CPU=args.boundary_cpu
    PRIORITY_BUILD=args.priority_build
    if args.reference_revision and (args.collectors or not re.fullmatch('[0-9a-f]{40}',args.reference_revision)):
        parser.error('input comparison requires a full reference revision and no collector profiling')
    if not re.fullmatch('[a-z0-9-]{1,64}',args.label) or not 1<=len(args.codes)<=2:
        parser.error('profile requires one or two stocks and a bounded label')
    if any(not re.fullmatch('(?:60|68)[0-9]{4}',code) for code in args.codes):
        parser.error('profile requires native SSE stock codes')
    if subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()!=args.expected_revision:
        raise ValueError('single-stock input profile revision differs')
    resources=observe_scope_resources()
    if os.getuid()!=1005 or resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3:
        raise ValueError('input profile requires the wenjie sixteen-core/100-GiB guard')
    dates=json.loads((CONTROL/'cold-read-ledger.json').read_text())
    if args.date not in dates:
        raise ValueError('input profile may reuse only an already registered date')
    root=HOT/args.label
    root.mkdir(exist_ok=False)
    from algobench.audits.server_inputs import Budget
    from snapshot.account_sql import configure_account_sql
    configure_account_sql(3)
    budget=Budget(CONTROL/args.label/'query-budget')
    budget.value['XSHG'].update(max_queries=24,max_bytes=512*1024**2)
    budget.install('sse-single-stock-public-input-profile')
    from algobench.event_prestate_accel import prepare_event_prestate_kernel
    from algobench.formal_lifecycle_accel import prepare_lifecycle_kernel
    from algobench.formal_real_data_calibration import _prepare_structural_numeric_kernels
    prepare_event_prestate_kernel();prepare_lifecycle_kernel();_prepare_structural_numeric_kernels()
    import benchmark_pair_native_sse_stock as reference
    import run_sse_adapter_acceptance as adapter
    reference_builder=None
    if args.reference_revision:
        subprocess.run(['git','merge-base','--is-ancestor',args.reference_revision,'origin/main'],check=True)
        path='因子/algobench/src/algobench/sse_public_adapter.py'
        source=subprocess.check_output(['git','show',args.reference_revision+':'+path])
        module=ModuleType('algobench._sse_public_input_reference')
        module.__package__='algobench'
        exec(compile(source,args.reference_revision+':'+path,'exec'),module.__dict__)
        reference_builder=module.build_public_input
    scales=None
    if args.collectors:
        from algobench.artifact_io import ObjectPublication
        engineering,source_sha=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True).read_json(
            Path('/home/wenjie/hdd-store/outputs/sirui/sse-marketability-f26-research-20261025/p75-r01/summary.json'),with_sha256=True)
        if source_sha!='4856863f8fdc851a7a3dea437b5868badbfb208f1796f9f098f092fa38eaf947':
            raise ValueError('collector profile engineering scales differ')
        scales=engineering['pilot_scales']
    output=[]
    for code in args.codes:
        local=root/code
        local.mkdir()
        records=[]
        captured=[] if args.collectors else None
        original=adapter.build_public_input
        adapter.build_public_input=(comparison_builder(original,reference_builder,records)
            if reference_builder is not None else profile_builder(original,records,captured=captured))
        gc_enabled=gc.isenabled()
        gc.disable()
        try:
            settings=SimpleNamespace(date=args.date,code=code,hot=local,object_clock_copy=True)
            if args.collectors:settings.sse_stages=('structural',)
            def consume(context):
                return (profile_collectors(captured[-1],local,date=args.date,code=code,scales=scales)
                    if args.collectors else dict(pairing_skipped=True))
            source=reference.run(settings,PairNativeExecution(),context_consumer=consume)
        finally:
            adapter.build_public_input=original
            if gc_enabled:gc.enable()
        output.append(dict(code=code,input_rows=source['input_rows'],events=source['events'],
            clock_identity=source['clock_identity'],queries=source['queries'],profiles=records,
            collector_profiles=source['stages'] if args.collectors else None))
    result=signed(dict(revision=args.expected_revision,reference_revision=args.reference_revision,
        date=args.date,codes=args.codes,stocks=output,
        pair_native_enabled=False,raw_data_persisted=False,complete_day_receipt=False,
        boundary_cpu=BOUNDARY_CPU,
        cyclic_gc_enabled_during_stock=False,
        purpose=('single_stock_priority_component_comparison_excluded_from_speed_projection' if PRIORITY_BUILD else
            'single_stock_input_revision_comparison_excluded_from_speed_projection' if args.reference_revision else
            'single_stock_collector_call_attribution_excluded_from_speed_projection' if args.collectors else
            'single_stock_input_call_attribution_excluded_from_speed_projection')))
    persist(args.label+'.json',result,retain_control=False)
    print(json.dumps(dict(stocks=len(output),content_sha256=result['content_sha256'])),flush=True)


if __name__=='__main__':main()
