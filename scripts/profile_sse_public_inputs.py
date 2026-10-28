"""用已登记日期的单股与认证时钟诊断 Python 公开输入准备。"""
from __future__ import annotations

import argparse
import cProfile
import json
import os
from pathlib import Path
import pstats
import re
import subprocess
from types import SimpleNamespace

import _bootstrap
from algobench.formal_pair_native import PairNativeExecution
from algobench.formal_factor_resources import observe_scope_resources
from benchmark_sse_h2_h3_speed import HOT,CONTROL,persist
from run_sse_public340_calibration import signed


def profile_builder(function,records):
    def collect(*args,**kwargs):
        profiler=cProfile.Profile()
        value=profiler.runcall(function,*args,**kwargs)
        stats=pstats.Stats(profiler)
        functions=[]
        for key,row in stats.stats.items():
            functions.append(dict(file=key[0],line=key[1],function=key[2],calls=row[1],
                self_seconds=row[2],cumulative_seconds=row[3],callers=[dict(file=caller[0],
                    line=caller[1],function=caller[2],calls=cost[1],cumulative_seconds=cost[3])
                    for caller,cost in row[4].items()]))
        records.append(dict(phase='kernel' if kwargs.get('kernel_projection') else 'structural',
            input_phases=value[1]['phases'],numeric_prestate=value[1]['numeric_prestate'],
            self_cost=sorted(functions,key=lambda row:-row['self_seconds'])[:50],
            cumulative_cost=sorted(functions,key=lambda row:-row['cumulative_seconds'])[:50]))
        return value
    return collect


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--label',required=True)
    parser.add_argument('--date',default='2026-06-30')
    parser.add_argument('--codes',nargs='+',default=['600839','603322'])
    args=parser.parse_args()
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
    output=[]
    for code in args.codes:
        local=root/code
        local.mkdir()
        records=[]
        original=adapter.build_public_input
        adapter.build_public_input=profile_builder(original,records)
        try:
            source=reference.run(SimpleNamespace(date=args.date,code=code,hot=local,object_clock_copy=True),
                PairNativeExecution(),context_consumer=lambda context:dict(pairing_skipped=True))
        finally:
            adapter.build_public_input=original
        output.append(dict(code=code,input_rows=source['input_rows'],events=source['events'],
            clock_identity=source['clock_identity'],queries=source['queries'],profiles=records))
    result=signed(dict(revision=args.expected_revision,date=args.date,codes=args.codes,stocks=output,
        pair_native_enabled=False,raw_data_persisted=False,complete_day_receipt=False,
        purpose='single_stock_input_call_attribution_excluded_from_speed_projection'))
    persist(args.label+'.json',result)
    print(json.dumps(dict(stocks=len(output),content_sha256=result['content_sha256'])),flush=True)


if __name__=='__main__':main()
