"""Measure aligned pair backends and the SSE entry workload on one real stock."""
import argparse
import hashlib
import json
from pathlib import Path
from dataclasses import replace

import _bootstrap
import benchmark_pair_native_round3 as comparison
import run_sse_adapter_acceptance as adapter
from algobench.audits.server_inputs import Budget
from algobench.artifact_io import ObjectPublication
from algobench.formal_sse_pair_dispatch import sse_pair_workload
from algobench.formal_pair_native import current_pair_native_execution
from benchmark_sse_h2_h3_speed import HOT,CONTROL,OUTPUT


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--build-manifest',type=Path,required=True)
    parser.add_argument('--label',required=True)
    parser.add_argument('--code',required=True)
    parser.add_argument('--date',default='2026-06-30')
    parser.add_argument('--kernel-prefix-budgets',nargs='+',type=int)
    args=parser.parse_args()
    import re
    if (not re.fullmatch('[a-z0-9-]{1,64}',args.label) or not re.fullmatch('6[0-9]{5}',args.code)
            or (args.kernel_prefix_budgets and (len(args.kernel_prefix_budgets)>4 or
                any(cap<1 for cap in args.kernel_prefix_budgets)))):
        parser.error('SSE comparison requires a bounded label and native stock code')
    ledger=json.loads((CONTROL/'cold-read-ledger.json').read_text())
    if args.date not in ledger:
        raise ValueError('SSE pair component may read only an already registered sample date')
    budget=Budget(CONTROL/args.label/'query-budget')
    budget.value['XSHG'].update(max_queries=24,max_bytes=512*1024**2)
    budget.install('sse-pair-dispatch-component')
    options=argparse.Namespace(**vars(args),market='sse',runtime=None,parameter_sources=None,
        output=HOT/(args.label+'.json.gz'),hot=HOT/args.label,repetitions=6,no_profile=True,
        f40_only=False,sse_stages=['kernel'] if args.kernel_prefix_budgets else ['kernel','structural'],
        sse_f40_reference=None)
    original_builder,original_evaluate=adapter.build_public_input,comparison.evaluate_context
    pending=[]
    def build(*values,**kwargs):
        result=original_builder(*values,**kwargs)
        pending.append(result[0])
        return result
    def evaluate(*values,**kwargs):
        if len(pending)!=1:
            raise ValueError('SSE workload must bind exactly one public-input build')
        public=pending.pop()
        def compare(call,public_value):
            measure=comparison.measured
            def measured(function):
                def execute():
                    if current_pair_native_execution().enabled:
                        sse_pair_workload(public_value)
                    return function()
                return measure(execute)
            comparison.measured=measured
            try:
                result=original_evaluate(call,*values[1:],**kwargs)
            finally:
                comparison.measured=measure
            result['sse_entry_workload']=sse_pair_workload(public_value)
            result['native_timing_includes_entry_workload']=True
            return result
        if not args.kernel_prefix_budgets:
            return compare(values[0],public)
        output={}
        for cap in args.kernel_prefix_budgets:
            call,prefix=comparison.cancel_prefix_context(values[0],cap)
            selected=call['kwargs']['prepared_inputs'].cancels.cancel_seq
            prestate=public.event_prestate
            keep=~prestate.event_leg.eq('cancel') | prestate.seq.isin(selected)
            bounded=replace(public,event_prestate=prestate.loc[keep])
            result=compare(call,bounded)
            result['cancel_prefix_component']=prefix
            output[str(cap)]=result
        return dict(prefixes=output)
    adapter.build_public_input,comparison.evaluate_context=build,evaluate
    try:
        comparison.run_stock(options)
    finally:
        adapter.build_public_input,comparison.evaluate_context=original_builder,original_evaluate
    if options.output.stat().st_size>16*1024**2:
        raise ValueError('SSE pair component evidence exceeds sixteen MiB')
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    target=OUTPUT/(args.label+'.json.gz')
    publication.upload(options.output,target)
    digest=hashlib.sha256(options.output.read_bytes()).hexdigest()
    if publication.readback_sha256(target)!=digest:
        raise ValueError('SSE pair component evidence readback differs')
    print(json.dumps(dict(path=str(target),sha256=digest,budget=budget.value)),flush=True)


if __name__=='__main__':
    main()
