"""在正式单股上下文中测配对分项；行情和候选仅驻留服务器内存。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
from dataclasses import asdict, replace
import gzip
import hashlib
import io
import json
import os
import multiprocessing
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

import _bootstrap
from benchmark_pair_native_stock import measured, json_value, compare_streams, stream_bit_identity, frame_bit_identity, run_szse
from algobench.formal_pair_native import PairNativeExecution, pair_native_execution, current_native_library
from algobench.formal_pair_reducers import PairReducerSink, PairReductionResult
from snapshot.resource_ledger import ResourceLedger

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def dispatcher_clocks():
    from algobench.formal_pair_stream import _PairSinkDispatcher
    totals = {name:dict(cpu_seconds=0.,wall_seconds=0.,calls=0) for name in ('dispatch','finish')}
    originals = _PairSinkDispatcher.consume_view,_PairSinkDispatcher.finish
    def wrap(function,name):
        def call(self,*args,**kwargs):
            cpu,wall = time.process_time(),time.perf_counter()
            try:
                return function(self,*args,**kwargs)
            finally:
                item = totals[name]
                item['cpu_seconds'] += time.process_time()-cpu
                item['wall_seconds'] += time.perf_counter()-wall
                item['calls'] += 1
        return call
    _PairSinkDispatcher.consume_view = wrap(originals[0],'dispatch')
    _PairSinkDispatcher.finish = wrap(originals[1],'finish')
    try:
        yield totals
    finally:
        _PairSinkDispatcher.consume_view,_PairSinkDispatcher.finish = originals


def fresh_sinks(call):
    from algobench.formal_pair_stream import PairStreamSummarySink
    from algobench.formal_pairing import CalibrationObservabilitySink
    from run_open5m_kernel_calibration_szse_history import _StreamingCalibrationSummarySink
    def calibration(source):
        if isinstance(source,CalibrationObservabilitySink):
            return CalibrationObservabilitySink(calibration(source._downstream),
                evidence_start_ns=source._evidence_start_ns,
                evidence_end_exclusive_ns=source._evidence_end_exclusive_ns,
                candidate_window_ns=source._candidate_window_ns)
        if isinstance(source,_StreamingCalibrationSummarySink):
            return _StreamingCalibrationSummarySink('.',run_id='pair-component-profile',date=source._date,
                code=source._code,config=source._config,compute_fingerprint=source._compute_fingerprint,
                reduce_workers=source._reduce_workers,reduce_queue_depth=source._reduce_queue_depth)
        raise TypeError('unregistered calibration sink in pair measurement')
    sinks = []
    for source in call['kwargs']['sinks']:
        if isinstance(source,PairReducerSink):
            if hasattr(source,'window_features'):
                from algobench.formal_bbo_matching import BboWindowFeatureCache
                sink = type(source)(source.plan,window_features=BboWindowFeatureCache(maximum_bytes=64*1024**2))
            else:
                sink = PairReducerSink(source.plan,response_execution_mode=source.response_execution_mode,
                    capture_exactness_evidence=source.capture_exactness_evidence,
                    enable_adaptive_response_prelookup=source.enable_adaptive_response_prelookup)
            sink.bind_context(source._native_artifacts)
        elif isinstance(source,PairStreamSummarySink):
            sink = PairStreamSummarySink(compute_logical_fingerprint=source._compute_logical_fingerprint,
                collect_replacement_order_ids=source._collect_replacement_order_ids)
        elif getattr(source,'_pair_sink_kind',None) == 'calibration':
            sink = calibration(source)
        else:
            sink = deepcopy(source)
        sinks.append(sink)
    return tuple(sinks)


def compare_contexts(before,after,active):
    from algobench.formal_tolerance import frame_tolerance_comparison
    from benchmark_pair_native_boundaries import response_boundaries,bbo_boundaries
    values = compare_streams(before['result'],after['result'])
    import pandas as pd
    for number,(a,b) in enumerate(zip(before['result'].sink_results,after['result'].sink_results,strict=True)):
        if hasattr(a,'summary'):
            columns = [key for key in a.summary if key.endswith('_count')]
            values.append(dict(name=f'calibration/{number}',**frame_tolerance_comparison(
                pd.DataFrame([a.summary]),pd.DataFrame([b.summary]),discrete_columns=columns)))
    for identity,bbo in before.get('act_bbo_results',{}).items():
        other = after['act_bbo_results'][identity]
        values.append(dict(name='act/'+repr(identity),**frame_tolerance_comparison(
            pd.DataFrame({'value':bbo.best_positive}),pd.DataFrame({'value':other.best_positive}))))
    boundaries = None
    if not all(row['passed'] for row in values):
        source = next((s for s in after['kwargs']['sinks'] if isinstance(s,PairReducerSink)),None)
        if source is not None:
            for envelope in (before,after):
                reduction = next(value for value in envelope['result'].sink_results if isinstance(value,PairReductionResult))
                envelope['bbo_graphs'] = [dict(data=None,scores=None,penalty=spec.params.lambda42,
                    matches=reduction.bbo_results[spec.identity].matches,
                    complete_graph_edges=reduction.bbo_results[spec.identity].telemetry['matching_graph_edges'])
                    for spec in source.plan.bbo_specs]
            boundaries = dict(response=response_boundaries(before,after,active),bbo=bbo_boundaries(before,after,active))
    return dict(passed=all(row['passed'] for row in values),tables=values,boundaries=boundaries)


def load_reusable_reference(args):
    if args.market != 'szse' or args.code != '300059' or not args.profile_only:
        raise ValueError('saved Python reference requires the two profiled long-tail partition groups')
    packed = args.reuse_reference.read_bytes()
    if len(packed) > 64*1024**2: raise ValueError('packed pair reference exceeds 64 MiB')
    raw = (gzip.GzipFile(fileobj=io.BytesIO(packed)).read(256*1024**2+1)
        if args.reuse_reference.suffix == '.gz' else packed)
    if len(raw) > 256*1024**2: raise ValueError('saved pair reference exceeds 256 MiB')
    source = json.loads(raw)
    if source.get('error') or any(source.get(k) != getattr(args,k) for k in ('market','date','code')):
        raise ValueError('saved pair reference is incomplete or belongs to a different input')
    if source['result']['runtime_sha256'] != hashlib.sha256(args.runtime.read_bytes()).hexdigest():
        raise ValueError('saved pair runtime identity differs')
    changed = subprocess.check_output(['git','-c','core.quotePath=false','diff','--name-only',source['revision'],'HEAD','--',
        '因子/algobench/src/algobench','scripts/benchmark_pair_native_stock.py'],cwd=ROOT,text=True,
        encoding='utf-8').splitlines()
    native_modules = ('formal_pair_native','formal_bbo_native.py','formal_f40_native.py','formal_f42_native.py')
    scientific_changes = [p for p in changed if p.endswith('.py') and
        (p == 'scripts/benchmark_pair_native_stock.py' or
            Path(p).parent.as_posix() == '因子/algobench/src/algobench' and
            not Path(p).name.startswith(native_modules))]
    if scientific_changes:
        raise ValueError('saved Python scientific code differs: '+repr(scientific_changes))
    diagnostic = source['result']['diagnostic']
    from benchmark_pair_native_bbo_review import unclassified_bounded_comparisons
    comparison = diagnostic['comparisons']['native-p16-profile']
    boundaries = comparison.get('boundaries') or {}
    if (any(value.get('defects') for value in boundaries.values()) or
            boundaries.get('bbo',{}).get('source_cross_score_pending',0)):
        raise ValueError('saved pair comparison has unresolved boundary evidence')
    if unclassified_bounded_comparisons(dict(comparisons=comparison['tables'],boundaries=comparison.get('boundaries'))):
        raise ValueError('saved pair comparison has unclassified differences')
    compact = dict(source,result={k:source['result'][k] for k in ('input_identity','runtime_sha256')})
    saved = dict(runs=diagnostic['runs'],comparisons={k:dict(passed=v['passed'])
        for k,v in diagnostic['comparisons'].items()})
    return dict(source=compact,diagnostic=saved,
        identity=dict(path=str(args.reuse_reference),sha256=hashlib.sha256(raw).hexdigest(),
            packed_sha256=hashlib.sha256(packed).hexdigest(),revision=source['revision'],
            python_scientific_code_unchanged=True))


def check_reference_output(record,baseline):
    names = [k for k in baseline['stats'] if not k.endswith('_seconds') and k not in
        ('batch_count','max_raw_pair_count','max_output_batch_rows','arrow_bytes')]
    counters = ('positive_response_candidates','penalty_rejected_candidates','matching_graph_edges','matched_edges')
    def bbo_counts(run):
        return {row['identity']:{k:row['telemetry'][k] for k in counters} for row in run['bbo']}
    if (record['bits'] != baseline['bits'] or any(record['stats'][k] != baseline['stats'][k] for k in names)
            or bbo_counts(record) != bbo_counts(baseline)):
        raise ValueError('native output differs from saved reference; a new Python comparison is required')


def evaluate_context(call,settings,args,reference=None):
    from algobench.formal_pair_stream import produce_pair_candidate_stream
    records,comparisons = [],{}
    before = None
    checkpoint = args.hot/f'pair-progress-{len(list(args.hot.glob("pair-progress-*.json.gz")))+1}.json.gz'
    def save():
        checkpoint.write_bytes(gzip.compress(json.dumps(dict(revision=args.expected_revision,code=args.code,
            date=args.date,input_identity=call.get('input_identity'),runs=records,comparisons=comparisons),
            ensure_ascii=False,default=json_value).encode()))
    if reference is not None:
        if call.get('input_identity') != reference['source']['result']['input_identity']:
            raise ValueError('saved pair input identity differs')
        records.append(dict(next(r for r in reference['diagnostic']['runs'] if r['mode'] == 'python'),
            reused_reference=reference['identity']))
    modes = ([('python-cold',PairNativeExecution())] if args.code != '300059' else [])
    if reference is None: modes.append(('python',PairNativeExecution()))
    for partitions in (1,16):
        for profile in ((True,) if args.profile_only else (False,True)):
            modes.append((f'native-p{partitions}'+('-profile' if profile else ''),
                replace(settings,threads=1,logical_partitions=partitions,profile_components=profile)))
    if args.parallel_tail:
        modes.append(('native-p16-t16',replace(settings,threads=16,logical_partitions=16)))
    modes = [(name,active,iteration) for name,active in modes
        for iteration in range(1,(1 if name == 'python-cold' else args.repetitions)+1)]
    for name,active,iteration in modes:
        started_cpu,started_wall = time.process_time(),time.perf_counter()
        try:
            with pair_native_execution(active):
                sinks = fresh_sinks(call)
                arguments = dict(call['kwargs'],sinks=sinks)
                with dispatcher_clocks() as clocks:
                    result,timing = measured(lambda:produce_pair_candidate_stream(call['lifecycle'],call['prestate'],**arguments))
        except (RuntimeError,MemoryError) as error:
            if not active.enabled or 'budget' not in str(error): raise
            records.append(dict(mode=name,iteration=iteration,status='resource_limit',error=repr(error),
                timing=dict(cpu_seconds=time.process_time()-started_cpu,wall_seconds=time.perf_counter()-started_wall)))
            comparisons[name] = dict(passed=False,comparison='resource_limit',error=repr(error))
            save()
            print(json.dumps(dict(phase='pair_resource_limit',mode=name,error=repr(error))),flush=True)
            del sinks,arguments
            continue
        details = [dict(value.telemetry_details) for value in result.sink_results if isinstance(value,PairReductionResult)]
        record = dict(mode=name,timing=timing,dispatcher=clocks,stats=asdict(result.stats),details=details,
            iteration=iteration,warmup=args.repetitions > 1 and iteration == 1,
            native_stream=dict(result.telemetry.sinks.get('native_pair_engine',{})),
            pid=os.getpid(),native_threads=active.threads,logical_partitions=active.logical_partitions,
            component_profile=active.profile_components,bits=stream_bit_identity(result))
        record['bbo'] = [dict(identity=repr(identity),telemetry=dict(bbo.telemetry))
            for value in result.sink_results if isinstance(value,PairReductionResult)
            for identity,bbo in value.bbo_results.items()]
        after = dict(call,result=result,kwargs=arguments)
        if hasattr(sinks[-1],'act_bbo_results'):
            after['act_bbo_results'] = sinks[-1].act_bbo_results
            record['bbo_act'] = [dict(identity=repr(identity),telemetry=dict(bbo.telemetry))
                for identity,bbo in sinks[-1].act_bbo_results.items()]
            for identity,bbo in sinks[-1].act_bbo_results.items():
                record['bits']['act/bbo_matches/'+repr(identity)] = frame_bit_identity(bbo.matches)
                record['bits']['act/bbo_support/'+repr(identity)] = hashlib.sha256(bbo.best_positive.tobytes()).hexdigest()
        records.append(record)
        if name.startswith('native'):
            comparisons[name] = dict(passed=False,comparison='pending',iteration=iteration)
        save()
        print(json.dumps(dict(phase='pair_complete',mode=name,iteration=iteration,code=args.code,cpu_seconds=timing['cpu_seconds'])),flush=True)
        if name == 'python': before = after
        elif name != 'python-cold' and (not active.profile_components or args.profile_only):
            if reference is None:
                comparisons[name] = compare_contexts(before,after,active)
            else:
                baseline_name = 'native-p16-profile' if name == 'native-p16-t16' else name
                baseline = next(r for r in reference['diagnostic']['runs'] if r['mode'] == baseline_name)
                check_reference_output(record,baseline)
                inherited = reference['diagnostic']['comparisons'][baseline_name]
                comparisons[name] = dict(passed=inherited['passed'],comparison='identical_native_reference_output',
                    native_reference_byte_identity_passed=True,reference=reference['identity'],
                    inherited_comparison=baseline_name,review_required=not inherited['passed'])
        save()
        del after,result,sinks,arguments
    # 插桩必须与同分区的原生基线逐位一致；分区数变化另走容差合同。
    for partitions in (1,16):
        a,b = f'native-p{partitions}',f'native-p{partitions}-profile'
        if args.profile_only: continue
        selected = [{r['iteration']:r for r in records if r['mode'] == key} for key in (a,b)]
        if selected[0].keys() == selected[1].keys() and all('bits' in r for group in selected for r in group.values()):
            comparisons[b] = dict(passed=all(selected[0][i]['bits'] == selected[1][i]['bits'] for i in selected[0]),
                comparison='same_partition_output_bytes',iterations=sorted(selected[0]))
    save()
    return dict(runs=records,comparisons=comparisons)


def run_stock(args):
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if revision != args.expected_revision: raise ValueError('round two revision differs')
    if args.output.exists() or args.hot.exists(): raise FileExistsError('round two paths must be new')
    reference = load_reusable_reference(args) if args.reuse_reference is not None else None
    args.hot.mkdir(parents=True)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    ledger = ResourceLedger(str(args.hot/'ledger'),16,96*1024**3)
    heavy = args.code == '300059'
    settings = PairNativeExecution(True,str(args.build_manifest),fused_stock=True,ledger=ledger,
        maximum_workspace_bytes=(8192 if heavy else 512)*1024**2,maximum_state_bytes=(80 if heavy else 64)*1024**3,
        partition_state_bytes=3*1024**3 if heavy else 0,partition_graph_bytes=128*1024**2 if heavy else 0,
        root_state_bytes=32*1024**3 if heavy else 0,finalization_state_bytes=40*1024**3 if heavy else 0)
    from algobench.formal_factor_resources import observe_scope_resources
    resources = observe_scope_resources()
    if resources['cpu_cores'] != 16 or resources['memory_max_bytes'] != 100*1024**3:
        raise ValueError('round two requires sixteen cores and the 100 GiB guard')
    payload = dict(schema_version='pair-native-round2-profile-v1',revision=revision,date=args.date,code=args.code,
        market=args.market,resources=resources,raw_data_persisted=False,complete_day_receipt=False)
    if reference is not None: payload['reused_python_reference'] = reference['identity']
    stock = SimpleNamespace(**vars(args),reference_only=False,bounded_python=True,profile_pair=False,counterfactual=False,
        object_clock_copy=True)
    try:
        with ledger.acquire(1,(48 if heavy else 28)*1024**3,label='pair-round2-parent'):
            if args.market == 'szse':
                payload['result'] = run_szse(stock,settings,ledger,
                    expected_inputs=None if reference is None else reference['source']['result']['input_identity'],
                    context_consumer=lambda call:evaluate_context(call,settings,args,reference))
            else:
                from benchmark_pair_native_sse_stock import run
                payload['result'] = run(stock,settings,context_consumer=lambda call:evaluate_context(call,settings,args))
        with pair_native_execution(settings): payload['build_identity'] = current_native_library().identity
        payload['ledger'] = ledger.snapshot()
    except BaseException as error:
        payload['error'] = repr(error)
        raise
    finally:
        encoded = json.dumps(payload,ensure_ascii=False,default=json_value).encode()
        args.output.write_bytes(gzip.compress(encoded))
        print(json.dumps(dict(phase='round2_complete',code=args.code,output=str(args.output),error=payload.get('error'))),flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('build-manifest','output','hot'):
        parser.add_argument('--'+key,type=Path,required=True)
    for key in ('runtime','parameter-sources'):
        parser.add_argument('--'+key,type=Path)
    for key in ('expected-revision','date','code'):
        parser.add_argument('--'+key,required=True)
    parser.add_argument('--market',choices=('szse','sse'),required=True)
    parser.add_argument('--parallel-tail',action='store_true')
    parser.add_argument('--profile-only',action='store_true',help='长尾只跑两组分项计时，插桩开销沿用普通股对照')
    parser.add_argument('--reuse-reference',type=Path,help='只对长尾复用源码与输入均未改变的 Python 对照')
    parser.add_argument('--repetitions',type=int,choices=range(1,7),default=1)
    parser.add_argument('--sse-stages',nargs='+',choices=('kernel','structural'),default=['kernel','structural'])
    args = parser.parse_args()
    if args.code == '300059' and args.repetitions != 1:
        raise ValueError('long-tail measurement requires exactly one repetition')
    for name in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMBA_NUM_THREADS'):
        os.environ[name] = '1'
    with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('spawn')) as pool:
        pool.submit(run_stock,args).result()


if __name__ == '__main__': main()
