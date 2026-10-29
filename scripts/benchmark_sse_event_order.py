"""Compare complete stable event sorting on real third-round SSE stock inputs."""
import argparse
import gc
import gzip
import hashlib
import json
from pathlib import Path
import re
import time

import _bootstrap
import pandas as pd
import benchmark_pair_native_round3 as comparison
from benchmark_pair_native_stock import frame_bit_identity
from benchmark_sse_f40_native import summary
from benchmark_sse_h2_h3_speed import CONTROL,HOT,OUTPUT
from algobench.artifact_io import ObjectPublication
from algobench.audits.server_inputs import Budget
from algobench.formal_sse_event_order_native import load_sse_event_order
from snapshot import events
from snapshot.event_order import event_order_execution


def _compare_sort(frame,provider,sorter):
    reference=None
    records=[]
    for repeat in range(6):
        for mode in (('python','native') if repeat%2==0 else ('native','python')):
            started=time.process_time()
            with event_order_execution(provider if mode=='native' else None):
                result=sorter(frame)
            elapsed=time.process_time()-started
            if reference is None:reference=result
            pd.testing.assert_frame_equal(result,reference,check_exact=True)
            records.append(dict(repeat=repeat,mode=mode,timing=dict(cpu_seconds=elapsed)))
    return reference,dict(input_rows=len(frame),scientific_identity=frame_bit_identity(reference),
        measurements=records,summary=summary(records),comparisons=12,bitwise_passed=True)


def compare_sort(frame,provider,sorter):
    enabled=gc.isenabled()
    gc.disable()
    try:
        result,record=_compare_sort(frame,provider,sorter)
        record['gc_policy']='stock_worker_disabled_during_work_generation0_on_exit'
        return result,record
    finally:
        gc.collect(0)
        if enabled:gc.enable()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--build-manifest',type=Path,required=True)
    parser.add_argument('--order-build',type=Path,required=True)
    parser.add_argument('--label',required=True)
    parser.add_argument('--code',required=True)
    parser.add_argument('--date',default='2026-06-30')
    args=parser.parse_args()
    if not re.fullmatch('[a-z0-9-]{1,64}',args.label) or not re.fullmatch('6[0-9]{5}',args.code):
        parser.error('component requires a bounded SSE stock and label')
    if args.date not in json.loads((CONTROL/'cold-read-ledger.json').read_text()):
        raise ValueError('component date must already be registered')
    provider=load_sse_event_order(str(args.order_build))
    budget=Budget(CONTROL/args.label/'query-budget')
    budget.value['XSHG'].update(max_queries=24,max_bytes=512*1024**2)
    budget.install('sse-event-order-component')
    options=argparse.Namespace(**vars(args),market='sse',runtime=None,parameter_sources=None,
        output=HOT/(args.label+'.json.gz'),hot=HOT/args.label,repetitions=1,no_profile=True,
        f40_only=False,sse_stages=['kernel'],sse_f40_reference=None)
    sorter,evaluate=events.stable_event_sort,comparison.evaluate_context
    components=[]
    def sort(frame):
        result,record=compare_sort(frame,provider,sorter)
        components.append(record)
        return result
    events.stable_event_sort=sort
    comparison.evaluate_context=lambda *values,**kwargs:dict(pair_context_only=True)
    try:
        comparison.run_stock(options)
    finally:
        events.stable_event_sort,comparison.evaluate_context=sorter,evaluate
    if not components:raise ValueError('stock did not use the normalized event ordering boundary')
    payload=json.loads(gzip.decompress(options.output.read_bytes()))
    payload.update(schema_version='sse-event-order-component-v1',order_build_identity=provider.identity,
        components=components,warm_repetitions=1,retained_repetitions=5,profile_enabled=False,
        pair_backends_measured=False)
    options.output.write_bytes(gzip.compress(json.dumps(payload,ensure_ascii=False).encode()))
    if options.output.stat().st_size>16*1024**2:
        raise ValueError('component evidence exceeds sixteen MiB')
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    target=OUTPUT/(args.label+'.json.gz')
    publication.upload(options.output,target)
    digest=hashlib.sha256(options.output.read_bytes()).hexdigest()
    if publication.readback_sha256(target)!=digest:
        raise ValueError('component evidence readback differs')
    print(json.dumps(dict(path=str(target),sha256=digest,budget=budget.value,
        components=[row['summary'] for row in components])),flush=True)


if __name__=='__main__':
    main()
