"""Compare complete v1 frame identities on bounded real SSE public inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import time

import _bootstrap
import benchmark_pair_native_round3 as comparison
import run_sse_adapter_acceptance as adapter
from benchmark_sse_f40_native import summary
from benchmark_sse_h2_h3_speed import CONTROL,HOT,OUTPUT
from algobench.artifact_io import ObjectPublication
from algobench.audits.server_inputs import Budget
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_exactness_native import exact_object_execution,load_exact_object_library
from algobench.formal_array_native import current_array_native_execution
from algobench.formal_sse_pair_dispatch import sse_pair_workload


def compare_frames(public,call,canonical,manifest):
    if current_array_native_execution().enabled:
        raise ValueError('object comparison requires the other array kernels to be disabled')
    output={}
    for name,frame in [('events',canonical),('lifecycle',call['lifecycle']),
                       ('prestate',call['prestate'])]:
        rows=[]
        reference=None
        for repeat in range(6):
            modes=('python','native') if repeat%2==0 else ('native','python')
            for mode in modes:
                started=time.process_time()
                with exact_object_execution(manifest if mode=='native' else None):
                    identity=frame_exactness_identity(frame)
                elapsed=time.process_time()-started
                if reference is None:
                    reference=identity
                if identity!=reference:
                    raise ValueError('complete v1 '+name+' identity differs')
                rows.append(dict(repeat=repeat,mode=mode,timing=dict(cpu_seconds=elapsed)))
        output[name]=dict(rows=len(frame),columns=list(frame.columns),identity=reference,
            comparisons=12,passed=True,measurements=rows,summary=summary(rows))
    workloads=[]
    for repeat in range(6):
        started=time.process_time()
        value=sse_pair_workload(public)
        elapsed=time.process_time()-started
        if workloads and workloads[0]['workload']!=value:
            raise ValueError('entry workload differs between repeats')
        workloads.append(dict(repeat=repeat,workload=value,cpu_seconds=elapsed))
    return dict(frames=output,entry_workload=workloads,
        entry_cartesian_upper_bound=len(public.lifecycle)*len(public.event_prestate),
        input_tables_unchanged=True,other_array_kernels_enabled=False,
        frame_boundary='collector_canonical_events_lifecycle_and_prestate')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--build-manifest',type=Path,required=True)
    parser.add_argument('--object-build',type=Path,required=True)
    parser.add_argument('--label',required=True)
    parser.add_argument('--code',required=True)
    parser.add_argument('--date',default='2026-06-30')
    args=parser.parse_args()
    if not re.fullmatch('[a-z0-9-]{1,64}',args.label) or not re.fullmatch('6[0-9]{5}',args.code):
        parser.error('component requires a bounded SSE stock and label')
    if args.date not in json.loads((CONTROL/'cold-read-ledger.json').read_text()):
        raise ValueError('component date must already be registered in the cold-read ledger')
    native=load_exact_object_library(str(args.object_build))
    budget=Budget(CONTROL/args.label/'query-budget')
    budget.value['XSHG'].update(max_queries=24,max_bytes=512*1024**2)
    budget.install('sse-object-identity-component')
    options=argparse.Namespace(**vars(args),market='sse',runtime=None,parameter_sources=None,
        output=HOT/(args.label+'.json.gz'),hot=HOT/args.label,repetitions=1,no_profile=True,
        f40_only=False,sse_stages=['kernel','structural'],sse_f40_reference=None)
    original_builder,original_evaluate=adapter.build_public_input,comparison.evaluate_context
    pending=[]
    def build(*values,**kwargs):
        result=original_builder(*values,**kwargs)
        pending.append(result[0])
        return result
    def evaluate(*values,**kwargs):
        if len(pending)!=1 or len(canonical)!=1:
            raise ValueError('component requires exactly one public input context')
        return compare_frames(pending.pop(),values[0],canonical.pop(),str(args.object_build))
    adapter.build_public_input,comparison.evaluate_context=build,evaluate
    try:
        with comparison.capture_canonical_handoff() as canonical:
            comparison.run_stock(options)
    finally:
        adapter.build_public_input,comparison.evaluate_context=original_builder,original_evaluate
    import gzip
    payload=json.loads(gzip.decompress(options.output.read_bytes()))
    payload.update(schema_version='sse-exact-object-component-v1',object_build_identity=native.identity,
        warm_repetitions=1,retained_repetitions=5,profile_enabled=False,
        pair_context_only=True,pair_backends_measured=False)
    options.output.write_bytes(gzip.compress(json.dumps(payload,ensure_ascii=False).encode()))
    if options.output.stat().st_size>16*1024**2:
        raise ValueError('component evidence exceeds sixteen MiB')
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    target=OUTPUT/(args.label+'.json.gz')
    publication.upload(options.output,target)
    digest=hashlib.sha256(options.output.read_bytes()).hexdigest()
    if publication.readback_sha256(target)!=digest:
        raise ValueError('component evidence readback differs')
    print(json.dumps(dict(path=str(target),sha256=digest,budget=budget.value)),flush=True)


if __name__=='__main__':
    main()
