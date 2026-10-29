"""复用正式股票消费者，在内存中核对配对引擎；不生成整日签收。"""
from __future__ import annotations

import argparse
from copy import copy
from contextlib import contextmanager
from dataclasses import asdict, fields, replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

import _bootstrap
import numpy as np
import pandas as pd

from algobench.formal_pair_native import PairNativeExecution, pair_native_execution, current_native_library
from algobench.formal_pair_reducers import PairReducerSink, PairReductionResult
from algobench.formal_pair_stream import PairStreamSummarySink, PreparedPairCandidateInputs
from algobench.formal_tolerance import frame_tolerance_comparison
from snapshot.resource_ledger import ResourceLedger

ROOT = Path(__file__).resolve().parents[1]


def json_value(value):
    if isinstance(value,np.generic): return value.item()
    if isinstance(value,(Path,pd.Timestamp)): return str(value)
    if isinstance(value,np.ndarray): return value.tolist()
    raise TypeError(type(value).__name__)


def measured(function):
    from run_sse_adapter_acceptance import scope_sample
    before = scope_sample()
    wall, cpu = time.perf_counter(), time.process_time()
    result = function()
    after = scope_sample()
    return result, dict(wall_seconds=time.perf_counter()-wall, cpu_seconds=time.process_time()-cpu,
        scope_cpu_seconds=after['cpu_seconds']-before['cpu_seconds'], memory_peak_bytes=after['memory_peak_bytes'],
        memory_current_bytes=after['memory_bytes'])


def frame_bit_identity(frame):
    import pyarrow as pa
    frame = frame.copy(deep=False)
    frame.attrs = {}
    table = pa.Table.from_pandas(frame,preserve_index=True)
    output = pa.BufferOutputStream()
    with pa.ipc.new_stream(output,table.schema) as writer: writer.write_table(table)
    return hashlib.sha256(output.getvalue()).hexdigest()


def stream_bit_identity(stream):
    result = {}
    for number,value in enumerate(stream.sink_results):
        if not isinstance(value,PairReductionResult):
            if hasattr(value,'logical_fingerprint'):
                result[f'{number}/candidate_fingerprint'] = value.logical_fingerprint
            continue
        for name in ('local_best','transformed_local_best'):
            for key,frame in getattr(value,name).items(): result[f'{number}/{name}/{key!r}'] = frame_bit_identity(frame)
        for name in ('split_groups','merge_groups'):
            for key,view in getattr(value,name).items(): result[f'{number}/{name}/{key!r}'] = frame_bit_identity(view._frame)
        for key,rows in value.burst_evidence.items():
            result[f'{number}/burst/{key!r}'] = frame_bit_identity(pd.DataFrame(rows,columns=('order_ids','score','anchor_ts','kind')))
        for key,bbo in value.bbo_results.items():
            result[f'{number}/bbo_matches/{key!r}'] = frame_bit_identity(bbo.matches)
            result[f'{number}/bbo_support/{key!r}'] = hashlib.sha256(bbo.best_positive.tobytes()).hexdigest()
    return result


@contextmanager
def capture_pair_stream(*, capture_graphs=True,profile_native=False,selected_graphs_only=False,on_complete=None):
    import algobench.formal_engine as engine
    from algobench.formal_bbo_matching import BboEdgeAccumulator
    original, calls = engine.produce_pair_candidate_stream, []
    original_match, graphs = BboEdgeAccumulator.match, []
    original_prepare = engine._StockDayExecution._prepare_scorers
    def prepare(execution):
        if calls:
            calls[-1]['execution_snapshot'] = {name:copy(value) if isinstance(value,(dict,list)) else value
                for name,value in execution.__dict__.items()}
        return original_prepare(execution)
    def match(graph, ts, seq, penalty, **kwargs):
        result = original_match(graph,ts,seq,penalty,**kwargs)
        if capture_graphs:
            # Compact complete edge keys and scores stay in this stock's RAM;
            # no graph or source input is serialized.
            wall,cpu = time.perf_counter(),time.process_time()
            retained = sum(value['data'].nbytes+value['scores'].nbytes for value in graphs if value['data'] is not None)
            data,scores = (None,None) if selected_graphs_only or retained+graph.count*32 > 2*1024**3 else (
                graph.data[:3,:graph.count].copy(),graph.scores[:graph.count].copy())
            graphs.append(dict(data=data,scores=scores,penalty=penalty,matches=result,
                complete_graph_edges=graph.count,complete_graph_retained=data is not None,
                diagnostic_copy_wall_seconds=time.perf_counter()-wall,diagnostic_copy_cpu_seconds=time.process_time()-cpu))
        return result
    def capture(lifecycle, prestate, **kwargs):
        start = len(graphs)
        from algobench.formal_pair_native import current_pair_native_execution
        profile = None
        if profile_native and current_pair_native_execution().enabled:
            import cProfile,pstats
            profiler = cProfile.Profile()
            result,timing = measured(lambda:profiler.runcall(original,lifecycle,prestate,**kwargs))
            stats = pstats.Stats(profiler)
            profile = [dict(file=key[0],line=key[1],function=key[2],calls=value[1],self_wall=value[2],cumulative_wall=value[3])
                for key,value in sorted(stats.stats.items(),key=lambda item:item[1][3],reverse=True)[:80]]
        else:
            result, timing = measured(lambda:original(lifecycle, prestate, **kwargs))
        calls.append(dict(lifecycle=lifecycle, prestate=prestate, kwargs=kwargs, result=result, timing=timing,bbo_graphs=graphs[start:],profile=profile))
        if on_complete is not None:
            on_complete(calls[-1])
        return result
    engine.produce_pair_candidate_stream = capture
    BboEdgeAccumulator.match = match
    engine._StockDayExecution._prepare_scorers = prepare
    try:
        yield calls
    finally:
        engine.produce_pair_candidate_stream = original
        BboEdgeAccumulator.match = original_match
        engine._StockDayExecution._prepare_scorers = original_prepare


def compare_streams(before, after):
    comparisons = []
    def table(name, left, right):
        comparison = frame_tolerance_comparison(left,right,discrete_columns=[name for name in left
            if name.endswith('_count') or name in ('abs_delta_event_count',)])
        comparisons.append(dict(name=name, **comparison))
    def burst(values):
        return pd.DataFrame(values, columns=('order_ids','score','anchor_ts','kind'))
    # Batch, allocation and timing counters describe the chosen execution.
    names = [f.name for f in fields(before.stats) if not f.name.endswith('_seconds') and f.name not in
        ('batch_count','max_raw_pair_count','max_output_batch_rows','arrow_bytes')]
    table('scientific_candidate_counts',pd.DataFrame([{name:getattr(before.stats,name) for name in names}]),
        pd.DataFrame([{name:getattr(after.stats,name) for name in names}]))
    left = [value for value in before.sink_results if isinstance(value,PairReductionResult)]
    right = [value for value in after.sink_results if isinstance(value,PairReductionResult)]
    if len(left) != len(right): raise ValueError('pair reducer inventory differs')
    for index,(a,b) in enumerate(zip(left,right,strict=True)):
        for attribute in ('local_best','transformed_local_best'):
            x,y = getattr(a,attribute),getattr(b,attribute)
            if set(x) != set(y): raise ValueError(attribute+' identity inventory differs')
            for key in x: table(f'{index}/{attribute}/{key!r}',x[key],y[key])
        for attribute in ('split_groups','merge_groups'):
            x,y = getattr(a,attribute),getattr(b,attribute)
            if set(x) != set(y): raise ValueError(attribute+' inventory differs')
            for key in x:
                if len(x[key]) or len(y[key]):
                    table(f'{index}/{attribute}/{key!r}',x[key]._frame,y[key]._frame)
        if set(a.burst_evidence) != set(b.burst_evidence): raise ValueError('burst inventory differs')
        for key in a.burst_evidence:
            table(f'{index}/burst/{key!r}',burst(a.burst_evidence[key]),burst(b.burst_evidence[key]))
        if {key:str(error) for key,error in a.transform_errors.items()} != {key:str(error) for key,error in b.transform_errors.items()}:
            raise ValueError('pair transform errors differ')
        if set(a.bbo_results) != set(b.bbo_results): raise ValueError('BBO inventory differs')
        for key in a.bbo_results:
            x,y = a.bbo_results[key],b.bbo_results[key]
            table(f'{index}/bbo_matches/{key!r}',x.matches,y.matches)
            table(f'{index}/bbo_support/{key!r}',pd.DataFrame({'value':x.best_positive}),pd.DataFrame({'value':y.best_positive}))
            counters = ('positive_response_candidates','penalty_rejected_candidates','matching_graph_edges','matched_edges')
            table(f'{index}/bbo_counts/{key!r}',pd.DataFrame([{name:x.telemetry[name] for name in counters}]),
                pd.DataFrame([{name:y.telemetry[name] for name in counters}]))
    return comparisons


def bounded_pair_comparison(call, settings, *, maximum_positions=1_000_000, maximum_cancels=32):
    from algobench import formal_pairing as pairing
    from algobench.formal_parallel_production_pairs import candidate_pair_workload
    kwargs = dict(call['kwargs'])
    sink = next(s for s in kwargs['sinks'] if isinstance(s,PairReducerSink))
    prepared = kwargs.get('prepared_inputs')
    if prepared is None:
        orders = pairing._prepare_order_columns(call['lifecycle'])
        prepared = PreparedPairCandidateInputs(orders,pairing._flatten_cancel_columns(orders),pairing._build_child_event_csr(orders))
    workload = candidate_pair_workload(prepared,kwargs['max_wall_seconds'])
    stop = max(1,min(maximum_cancels,int(np.searchsorted(np.cumsum(workload),maximum_positions,side='right'))))
    stop = min(stop,len(prepared.cancels))
    if int(workload[:stop].sum()) > maximum_positions:
        raise ValueError('one cancellation exceeds the bounded Python comparison envelope')
    cancels = replace(prepared.cancels, **{field.name:getattr(prepared.cancels,field.name)[:stop] for field in fields(prepared.cancels)})
    kwargs['prepared_inputs'] = replace(prepared,cancels=cancels)
    kwargs.update(cancel_shard_index=0,cancel_shard_count=1)
    def run(execution):
        summary = PairStreamSummarySink(compute_logical_fingerprint=False)
        reducer = PairReducerSink(sink.plan,response_execution_mode='optimized',capture_exactness_evidence=True)
        with pair_native_execution(execution):
            reducer.bind_context(sink._native_artifacts)
            from algobench.formal_pair_stream import produce_pair_candidate_stream
            arguments = dict(kwargs,sinks=(summary,reducer))
            result,timing = measured(lambda:produce_pair_candidate_stream(call['lifecycle'],call['prestate'],**arguments))
        envelope = dict(lifecycle=call['lifecycle'],prestate=call['prestate'],kwargs=arguments,result=result)
        reduction = next(value for value in result.sink_results if isinstance(value,PairReductionResult))
        envelope['bbo_graphs'] = [dict(data=None,scores=None,penalty=spec.params.lambda42,
            matches=reduction.bbo_results[spec.identity].matches,
            complete_graph_edges=reduction.bbo_results[spec.identity].telemetry['matching_graph_edges']) for spec in sink.plan.bbo_specs]
        return result,timing,envelope
    (before,reference_timing,before_call),(after,native_timing,after_call) = run(PairNativeExecution()),run(settings)
    comparisons = compare_streams(before,after)
    boundaries = None
    if not all(row['passed'] for row in comparisons):
        from benchmark_pair_native_boundaries import response_boundaries,bbo_boundaries
        boundaries = dict(response=response_boundaries(before_call,after_call,settings),
            bbo=bbo_boundaries(before_call,after_call,settings))
    return dict(cancel_prefix=stop,raw_window_upper_bound=int(workload[:stop].sum()),
        maximum_positions=maximum_positions,reference=reference_timing,native=native_timing,
        comparisons=comparisons,boundaries=boundaries)


def counterfactual_pair_choices(before,after,settings):
    """只把配对赢家换回参照，复用同一原生输入重新执行正式评分。"""
    from algobench.formal_engine import _StockDayExecution
    old = next(value for value in before['result'].sink_results if isinstance(value,PairReductionResult))
    current = next(value for value in after['result'].sink_results if isinstance(value,PairReductionResult))
    replacement = replace(current,transformed_local_best=old.transformed_local_best,bbo_results=old.bbo_results)
    execution = object.__new__(_StockDayExecution)
    execution.__dict__.update(after['execution_snapshot'])
    source = copy(execution.artifacts.pair_candidates)
    source._pair_reduction_result = replacement
    execution.artifacts = replace(execution.artifacts,pair_candidates=source)
    def score():
        execution._prepare_scorers();execution._score_specifications();execution._reduce_outputs()
        return execution._assemble_result().row
    try:
        with pair_native_execution(settings): row,timing = measured(score)
        return row,timing
    finally:
        execution.__dict__.clear()


def run_szse(args, settings, ledger, *, context_consumer=None, expected_inputs=None):
    from benchmark_production_pair_stock import read_matching_stock_input
    from algobench.config import load_config
    from algobench.formal_panel import FormalPanelConsumer, FORMAL_L2_COLUMNS_BY_TABLE, _dated_query_intervals
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_engine import load_frozen_gate_bundle
    from algobench.formal_runtime_corrected344 import local_parameter_sources
    from benchmark_pair_native_sources import local_compatibility_sources
    from algobench.replay_options import ReplayOptions
    from snapshot.query_plan import QueryPlan
    runtime = json.loads(args.runtime.read_bytes())
    sources = {source['sha256']:args.parameter_sources/(name+'.json')
        for name,source in runtime['source_files'].items()} if args.parameter_sources else {}
    if args.parameter_sources:
        # Composite T1 bundles validate their retained core/F40/T1 sources too.
        # Resolve byte-identical local files without changing any source identity.
        for path in args.parameter_sources.glob('*.json'):
            if path.stat().st_size > 8*1024**2: raise ValueError('local parameter source exceeds eight MiB')
            sources.setdefault(hashlib.sha256(path.read_bytes()).hexdigest(),path)
    specs = load_formal_evaluation_specs(ROOT/'因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml')
    window = specs.factor_windows['open5m_v1']
    intervals = specs.consumer_required_time_intervals(['intraday_open5m_vwap0944_0945_v1'],build_labels=False)
    query = QueryPlan.for_research(args.date,[args.code],tables=tuple(FORMAL_L2_COLUMNS_BY_TABLE),
        columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,data_time_intervals_by_table=_dated_query_intervals(args.date,intervals))
    from algobench.formal_reference import load_formal_universe
    cfg = load_config(ROOT/'因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v8.yaml')
    if args.code not in set(load_formal_universe(cfg,[args.date]).code.astype(str)):
        raise ValueError('acceptance stock is outside the point-in-time formal universe')
    with local_parameter_sources(sources),local_compatibility_sources(args.parameter_sources):
        gate = load_frozen_gate_bundle(args.runtime,window_spec=window)
    candidates = [ROOT/f'因子/algobench/configs/open5m_corrected_344_scope_v{version}.json' for version in (1,2,3)]
    matching = [path for path in candidates if json.loads(path.read_bytes())['content_sha256']
        == runtime['feature_scope_identity']['content_sha256']]
    if len(matching) != 1: raise ValueError('runtime has no unique registered feature manifest')
    manifest = matching[0]
    method = int(json.loads(manifest.read_bytes())['schema_version'].rsplit('v',1)[1])
    registry = ROOT/f'PLAN/factor_preregister_intraday_open5m_raw_bank_v{method+4}.yaml'
    with local_parameter_sources(sources),local_compatibility_sources(args.parameter_sources):
        cfg = load_config(ROOT/'因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v8.yaml')
        def consumer(mode):
            return FormalPanelConsumer(cfg=cfg,output_root=args.hot/mode,
                preregister_path=registry,
                feature_manifest_path=manifest,frozen_parameters_path=args.runtime,phase='evaluation',
                train_artifact_mode='sufficient',pair_scoring_mode='stream',event_replay_mode='fused',
                response_execution_mode='optimized',capture_exactness_evidence=True,order_audit_storage='summary',
                derived_scratch_root=args.hot/mode/'derived',derived_run_id='pair-native-single-stock',window_spec=window,
                candidate_gate_config=gate.gate,frozen_gate_bundle_hash=gate.bundle_sha256,
                replay_options=ReplayOptions(runtime['structural_calibration']['replay_options']['version'],True))
        modes = (['native'] if context_consumer is not None else
            ['python'] if args.reference_only else ['native'] if args.bounded_python else ['python','native'])
        rows,outputs,runners = {},{},{}
        from algobench.formal_array_native import ArrayNativeExecution, array_native_execution, current_array_native_execution
        for mode in modes:
            array_build = getattr(args, 'native_array_build_manifest', None)
            arrays = (ArrayNativeExecution(mode == 'native', str(array_build),
                cancel_price=getattr(args, 'native_array_cancel_price', False),
                object_hash_manifest=getattr(args, 'native_object_hash_manifest', None),
                lifecycle_children_manifest=getattr(args, 'native_lifecycle_children_manifest', None),
                directional_reduction_manifest=getattr(args, 'native_directional_manifest', None),
                directional_minimum_c_cells=getattr(args, 'native_directional_minimum_c_cells', 0),
                directional_minimum_f_rows=getattr(args, 'native_directional_minimum_f_rows', 0),
                directional_f_columns=getattr(args, 'native_directional_f_columns', 0),
                trade_payload_manifest=getattr(args, 'native_trade_payload_manifest', None),
                trade_execution_minimum_events=getattr(args, 'native_trade_execution_minimum_events', 0),
                trade_aggressive_minimum_orders=getattr(args, 'native_trade_aggressive_minimum_orders', 0),
                event_identity_manifest=getattr(args, 'native_event_identity_manifest', None),
                event_identity_minimum_groups=getattr(args, 'native_event_identity_minimum_groups', 0),
                object_numeric_sequence_minimum_rows=getattr(args, 'native_object_numeric_sequence_minimum_rows', 0))
                if array_build else current_array_native_execution())
            with pair_native_execution(settings if mode == 'native' else PairNativeExecution()), array_native_execution(arrays):
                runners[mode] = consumer(mode)
                runners[mode].prepare_profile(None)
        print(json.dumps(dict(phase='preflight_complete',manifest=str(manifest),registry=str(registry))),flush=True)
        queries = []
        item,read_timing = measured(lambda:read_matching_stock_input(query,code=args.code,expected=expected_inputs,
            telemetry_sink=lambda value:queries.append(asdict(value))))
        from algobench.formal_exactness import frame_exactness_identity
        input_identity = expected_inputs if expected_inputs is not None else {
            table:frame_exactness_identity(getattr(item,table)) for table in FORMAL_L2_COLUMNS_BY_TABLE}
        print(json.dumps(dict(phase='read_complete',date=args.date,code=args.code,input_rows=item.input_rows,queries=queries)),flush=True)
        if context_consumer is not None:
            import algobench.formal_engine as engine
            class ContextReady(BaseException):
                pass
            calls = []
            original = engine.produce_pair_candidate_stream
            def capture_context(lifecycle,prestate,**kwargs):
                calls.append(dict(lifecycle=lifecycle,prestate=prestate,kwargs=kwargs))
                raise ContextReady()
            engine.produce_pair_candidate_stream = capture_context
            try:
                with pair_native_execution(settings):
                    try:
                        runners['native'](item)
                    except ContextReady:
                        pass
            finally:
                engine.produce_pair_candidate_stream = original
            if len(calls) != 1:
                raise ValueError('boundary review did not capture one prepared pair context')
            calls[0]['input_identity'] = input_identity
            with pair_native_execution(settings):
                diagnostic,timing = measured(lambda:context_consumer(calls[0]))
            return dict(read=read_timing,queries=queries,diagnostic=diagnostic,diagnostic_timing=timing,
                input_identity=input_identity,input_identity_matched=expected_inputs is not None,
                runtime_sha256=hashlib.sha256(args.runtime.read_bytes()).hexdigest())
        for mode in modes:
            print(json.dumps(dict(phase='stock',mode=mode,date=args.date,code=args.code)),flush=True)
            active = settings if mode == 'native' else PairNativeExecution()
            def pair_checkpoint(call):
                if mode == 'native':
                    call['bit_identity'] = stream_bit_identity(call['result'])
                checkpoint = dict(mode=mode,date=args.date,code=args.code,timing=call['timing'],
                    stats=asdict(call['result'].stats),revision=subprocess.check_output(
                        ['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
                    input_identity=input_identity,pair_bit_identity=call.get('bit_identity'),
                    native_execution=[dict(value.telemetry_details.get('native_pair_engine',{}))
                        for value in call['result'].sink_results if isinstance(value,PairReductionResult)],
                    runtime_sha256=hashlib.sha256(args.runtime.read_bytes()).hexdigest(),raw_data_persisted=False)
                (args.hot/(mode+'-pair-checkpoint.json')).write_text(
                    json.dumps(checkpoint,ensure_ascii=False,default=json_value)+'\n',encoding='utf-8')
            with pair_native_execution(active),capture_pair_stream(capture_graphs=not (args.bounded_python or args.reference_only),
                    profile_native=args.profile_pair,selected_graphs_only=args.code == '300059',on_complete=pair_checkpoint) as calls:
                runner = runners[mode]
                payload,timing = measured(lambda:runner(item).payload)
            if len(calls) != 1: raise ValueError('single-stock pair stream coverage differs')
            rows[mode] = dict(timing=timing,pair_timing=calls[0]['timing'],
                native_array_execution=asdict(runner.array_native_resources),
                stats=asdict(calls[0]['result'].stats),counts=payload.get('counts'),
                pair_reduction=payload.get('pair_reduction_telemetry'),
                pair_profile=calls[0]['profile'],
                factors=len(payload['row'].columns),derived_bytes=sum(path.stat().st_size for path in args.hot.rglob('*') if path.is_file()))
            if rows[mode]['derived_bytes'] > 768*1024**2: raise MemoryError('single-stock derived outputs exceed retention budget')
            outputs[mode] = payload,calls[0]
            # Aggregate rows are sufficient to retain the completed formal
            # reference if a later native phase fails; source inputs stay in RAM.
            import pyarrow as pa
            import pyarrow.parquet as pq
            row_path = args.hot/(mode+'-formal-row.parquet')
            pq.write_table(pa.Table.from_pandas(payload['row'],preserve_index=True),row_path,compression='zstd')
            checkpoint = dict(date=args.date,code=args.code,mode=mode,metrics=rows[mode],
                formal_row=row_path.name,formal_row_sha256=hashlib.sha256(row_path.read_bytes()).hexdigest(),
                revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
                runtime_sha256=hashlib.sha256(args.runtime.read_bytes()).hexdigest(),raw_data_persisted=False)
            (args.hot/(mode+'-checkpoint.json')).write_text(json.dumps(checkpoint,ensure_ascii=False,default=json_value)+'\n',encoding='utf-8')
        comparisons = []
        boundaries = None
        if 'python' in outputs and 'native' in outputs:
            comparisons = compare_streams(outputs['python'][1]['result'],outputs['native'][1]['result'])
            comparisons.append(dict(name='formal_output',**frame_tolerance_comparison(outputs['python'][0]['row'],outputs['native'][0]['row'])))
            from benchmark_pair_native_boundaries import response_boundaries,bbo_boundaries
            boundaries = dict(downstream_formal=comparisons[-1])
            try:
                boundaries['response'] = response_boundaries(outputs['python'][1],outputs['native'][1],settings)
                boundaries['bbo'] = bbo_boundaries(outputs['python'][1],outputs['native'][1],settings)
            except Exception as error:
                boundaries['diagnostic_error'] = str(error)
            if args.counterfactual:
                try:
                    counterfactual,timing = counterfactual_pair_choices(outputs['python'][1],outputs['native'][1],settings)
                    boundaries['counterfactual'] = dict(timing=timing,comparison=frame_tolerance_comparison(
                        outputs['python'][0]['row'],counterfactual))
                except Exception as error:
                    boundaries['counterfactual_error'] = str(error)
        bounded = bounded_pair_comparison(outputs['native'][1],settings) if args.bounded_python else None
        bits = None if 'native' not in outputs else dict(formal=frame_bit_identity(outputs['native'][0]['row']),
            pair=outputs['native'][1].get('bit_identity') or stream_bit_identity(outputs['native'][1]['result']))
        return dict(read=read_timing,queries=queries,modes=rows,comparisons=comparisons,bounded_python=bounded,boundaries=boundaries,native_bit_identity=bits,
            formal_bit_identical=(frame_bit_identity(outputs['python'][0]['row']) == frame_bit_identity(outputs['native'][0]['row'])
                if 'python' in outputs and 'native' in outputs else None),
            input_identity=input_identity,
            runtime_sha256=hashlib.sha256(args.runtime.read_bytes()).hexdigest(),runtime_content_sha256=runtime['bundle_content_sha256'],feature_manifest=str(manifest),preregister=str(registry))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime','build-manifest','output','hot'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--parameter-sources',type=Path)
    for name in ('expected-revision','date','code'): parser.add_argument('--'+name,required=True)
    parser.add_argument('--threads',type=int,choices=(1,4,8,16),default=16)
    parser.add_argument('--bounded-python',action='store_true')
    parser.add_argument('--reference-only',action='store_true')
    parser.add_argument('--profile-pair',action='store_true')
    parser.add_argument('--counterfactual',action='store_true')
    parser.add_argument('--production-algorithms', action='store_true')
    parser.add_argument('--minimum-stock-workload', type=int, default=0)
    args = parser.parse_args()
    if args.bounded_python and args.reference_only:
        raise ValueError('bounded comparison requires the full native run')
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if revision != args.expected_revision: raise ValueError('native stock harness revision differs')
    if args.code == '001391' and args.date == '2024-12-30' and not args.bounded_python:
        raise ValueError('001391 requires the bounded Python comparison')
    from algobench.formal_factor_resources import observe_scope_resources
    resources = observe_scope_resources()
    if resources['cpu_cores'] != 16 or resources['memory_max_bytes'] != 100*1024**3:
        raise ValueError('single-stock acceptance requires the sixteen-core, 100 GiB guard')
    if args.output.exists() or args.hot.exists(): raise FileExistsError('acceptance outputs must be new')
    args.hot.mkdir(parents=True)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    heavy = args.code in ('001391','300059')
    ledger = ResourceLedger(str(args.hot/'compute-ledger'),16,(96 if heavy else 80)*1024**3)
    settings = PairNativeExecution(True,str(args.build_manifest),threads=args.threads,ledger=ledger,
        fused_stock=not args.production_algorithms, production_algorithms=args.production_algorithms,
        minimum_stock_workload=args.minimum_stock_workload,
        maximum_workspace_bytes=(8192 if heavy else 512)*1024**2,maximum_state_bytes=(80 if heavy else 64)*1024**3,
        partition_state_bytes=3*1024**3 if heavy else 0,
        partition_graph_bytes=(512 if args.code == '001391' else 128)*1024**2 if heavy else 0,
        root_state_bytes=32*1024**3 if heavy else 0,finalization_state_bytes=40*1024**3 if heavy else 0)
    payload = dict(schema_version='pair-native-single-stock-acceptance-v1',revision=revision,date=args.date,code=args.code,
        raw_data_persisted=False,complete_day_receipt=False,resources=resources,passed=False,
        runtime_sha256=hashlib.sha256(args.runtime.read_bytes()).hexdigest())
    try:
        with ledger.acquire(1,(48 if heavy else 28)*1024**3,label='pair-native-stock-parent'):
            result = run_szse(args,settings,ledger)
        payload.update(result)
        all_comparisons = result['comparisons']+(result['bounded_python']['comparisons'] if result['bounded_python'] else [])
        payload['comparison_performed'] = bool(all_comparisons)
        payload['passed'] = bool(args.reference_only) or bool(all_comparisons) and all(row['passed'] for row in all_comparisons)
        payload['ledger'] = ledger.snapshot()
        with pair_native_execution(settings): payload['build_identity'] = current_native_library().identity
        if not payload['passed']: raise ValueError('single-stock tolerance comparison failed')
    except BaseException as error:
        payload['error'] = str(error)
        raise
    finally:
        payload['completed_mode_checkpoints'] = {mode:json.loads(path.read_bytes()) for mode in ('python','native')
            if (path := args.hot/(mode+'-checkpoint.json')).exists()}
        payload['completed_pair_checkpoints'] = {mode:json.loads(path.read_bytes()) for mode in ('python','native')
            if (path := args.hot/(mode+'-pair-checkpoint.json')).exists()}
        args.output.write_text(json.dumps(payload,ensure_ascii=False,indent=2,default=json_value)+'\n',encoding='utf-8')
        print(json.dumps({key:payload.get(key) for key in ('passed','error','date','code')}),flush=True)


if __name__ == '__main__': main()
