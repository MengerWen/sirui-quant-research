"""Summarize all completed SSE clock/stock CPU profiles and verify daily science."""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import pstats

import _bootstrap
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from benchmark_sse_h2_h3_speed import compare_daily_outputs, OUTPUT, HOT
from run_sse_public340_calibration import check_signed, signed
from algobench.formal_sse_calibration_records import read_day_receipt


def category(key):
    file,_,name=key
    if any(part in file.replace('\\','/') for part in ('/pandas/','/numpy/','/pyarrow/')):
        return 'numpy_pandas'
    if file=='~' and any(token in name for token in ('numpy','ndarray','pandas')):
        return 'numpy_pandas'
    if file=='~' and ('builtins.' in name or any(f"of '{kind}'" in name
            for kind in ('list','dict','tuple','str','set','bytes','frozenset'))):
        return 'python'
    if file=='~' or '/numba/' in file.replace('\\','/') or 'CPUDispatcher' in name:
        return 'numba_native'
    return 'python'


def summarize_directory(root):
    files=sorted(root.glob('*.pstats'))
    if not files:
        raise ValueError('missing worker profiles: '+str(root))
    merged=pstats.Stats(str(files[0]))
    for file in files[1:]:
        merged.add(str(file))
    costs=[dict(file=key[0],line=key[1],function=key[2],category=category(key),
        primitive_calls=value[0],calls=value[1],self_cpu_seconds=value[2],
        cumulative_cpu_seconds=value[3]) for key,value in merged.stats.items()]
    costs.sort(key=lambda row:(-row['self_cpu_seconds'],row['file'],row['line'],row['function']))
    categories=defaultdict(float)
    for row in costs:
        categories[row['category']]+=row['self_cpu_seconds']
    def cumulative(file,function):
        return sum(row['cumulative_cpu_seconds'] for row in costs
            if row['file'].endswith(file) and row['function']==function)
    stages={
        'equity_clock':cumulative('run_sse_adapter_acceptance.py','channel_worker'),
        'input_identity':cumulative('formal_sse_inputs.py','stock_row_identity'),
        'public_input':cumulative('sse_public_adapter.py','build_public_input'),
        'kernel_collection':cumulative('formal_sse_calibration.py','collect_kernels'),
        'structural_collection':cumulative('formal_sse_calibration.py','collect_structural'),
        'd9':cumulative('run_sse_public340_calibration.py','monitor_censoring'),
    }
    total=sum(categories.values())
    stages['other_clock_normalization_identity_and_worker']=total-sum(stages.values())
    if stages['other_clock_normalization_identity_and_worker'] < -1e-7:
        raise ValueError('overlapping CPU stage roots')
    pair=cumulative('formal_pair_stream.py','produce_pair_candidate_stream')
    return dict(files=len(files),profiled_thread_cpu_seconds=total,category_cpu_seconds=dict(categories),
        stage_cpu_seconds=stages,pair_stream_cpu_seconds=pair,
        pair_stream_share=pair/total,top50_self=costs[:50],
        top50_cumulative=sorted(costs,key=lambda row:-row['cumulative_cpu_seconds'])[:50])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',required=True)
    parser.add_argument('--baseline',default='baseline-r01')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    complete=check_signed(pub.read_json(OUTPUT/args.run/'DAILY_PROFILE_COMPLETE.json'))
    result=dict(schema_version='sse-whole-day-function-profile-v1',run=args.run,
        revision=complete['revision'],dates=complete['dates'],profile_complete_sha256=complete['content_sha256'],
        timer='cProfile with time.thread_time; cumulative worker profiles; excludes profiler dump and dispatch',
        native_visibility='native calls visible at Python boundary; compiled inner instructions are not separately resolved',
        intended_use='CPU cost ranking only, excluded from speed gate',phases={})
    for phase in ('kernel','structural'):
        summary=summarize_directory(HOT/args.run/'function-profiles'/phase)
        receipt=check_signed(read_day_receipt(pub,OUTPUT/args.run,phase,complete['dates'][0]))
        stocks=pub.read_json(receipt['artifacts']['stocks']['path'])
        summary.update(day_process_tree_cpu_seconds=receipt['timing']['day_cpu_seconds'],
            extraction_cpu_seconds=receipt['timing']['extraction_cpu_seconds'],
            clock_process_tree_cpu_seconds=receipt['timing']['clock']['cpu_seconds'],
            stock_process_cpu_seconds=sum(row.get('cpu_seconds',0) for row in stocks),
            stock_worker_pids=sorted({row['worker_pid'] for row in stocks}),
            clock_worker_pids=receipt['timing']['clock']['worker_pids'])
        expected=set(summary['stock_worker_pids'])|set(summary['clock_worker_pids'])
        observed={int(path.stem.rsplit('-',1)[1]) for path in (HOT/args.run/'function-profiles'/phase).glob('*.pstats')}
        if observed!=expected:
            raise ValueError('profile PID coverage differs: '+phase)
        summary['all_computing_worker_pids_profiled']=True
        result['phases'][phase]=summary
    result['bitwise_daily_comparison']=compare_daily_outputs(pub,[OUTPUT/args.baseline,OUTPUT/args.run],complete['dates'])
    result=signed(result)
    durable_json(args.output,result)
    print(json.dumps({key:value for key,value in result.items() if key!='phases'}))
    for phase,summary in result['phases'].items():
        print(json.dumps(dict(phase=phase,**{key:value for key,value in summary.items()
            if key not in ('top50_self','top50_cumulative')})))


if __name__=='__main__':
    main()
