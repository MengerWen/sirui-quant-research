"""只读既有 Q_equity 时钟，单股验收 H2 与 H3 双 BBO 变体。"""
from dataclasses import asdict, replace
from contextlib import contextmanager, nullcontext
import argparse
import json
from pathlib import Path
import subprocess

import _bootstrap
import numpy as np
import pandas as pd

from benchmark_pair_native_stock import measured,capture_pair_stream,compare_streams
from algobench.formal_pair_native import PairNativeExecution,pair_native_execution,current_native_library
from algobench.formal_tolerance import frame_tolerance_comparison,stock_support_tolerance_comparison
from snapshot.resource_ledger import ResourceLedger

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def capture_structural_scores(trace):
    from algobench.formal_bbo_matching import BboResponseCollector
    from algobench.formal_sse_calibration import _PublicDualVariantReducer
    finish = BboResponseCollector.finish
    consume = _PublicDualVariantReducer._consume_response_sources
    fields = ('cancel_order_id', 'replacement_order_id', 'cancel_seq', 'replacement_submit_seq')
    remaining = 500_000

    def capture_candidates(sink, view, scored, response):
        nonlocal remaining
        for spec in sink._bbo_collectors:
            rows = scored[spec.signature]
            remaining -= rows.num_rows
            if remaining < 0:
                raise ValueError('structural score trace exceeds 500,000 rows for one mode')
            keys = tuple(np.asarray(rows.array(name), dtype=np.int64).copy() for name in fields)
            scores = np.asarray(rows.array('edge_score'), dtype=np.float64).copy()
            trace['candidates'].setdefault(spec.params.registered_logic, []).append((keys, scores))
        return consume(sink, view, scored, response)

    def capture_events(collector):
        result = finish(collector)
        if result.event_best is not None:
            variant = collector.inputs.input_options.response_variant
            key = variant, collector.params.registered_logic
            trace['events'][key] = (collector.seq, collector.ts, result.event_best)
        return result

    _PublicDualVariantReducer._consume_response_sources = capture_candidates
    BboResponseCollector.finish = capture_events
    try:
        yield
    finally:
        BboResponseCollector.finish = finish
        _PublicDualVariantReducer._consume_response_sources = consume


def structural_score_differences(left, right):
    def score_difference(a, b):
        return dict(left=float(a), right=float(b),
                    left_bits=f'{a.view(np.uint64):016x}', right_bits=f'{b.view(np.uint64):016x}')

    def order_candidates(parts):
        keys = np.concatenate([np.stack(keys, axis=1) for keys, _ in parts])
        values = np.concatenate([values for _, values in parts])
        order = np.lexsort(keys.T[::-1])
        return keys[order], values[order]

    if left['events'].keys() != right['events'].keys():
        raise ValueError('structural score modes produced different quote specifications')
    candidates, events = {}, {}
    for name in sorted(left['candidates'].keys() & right['candidates'].keys()):
        akeys, a = order_candidates(left['candidates'][name])
        bkeys, b = order_candidates(right['candidates'][name])
        equal_keys = np.array_equal(akeys, bkeys)
        diff = np.flatnonzero(a.view(np.uint64) != b.view(np.uint64)) if equal_keys else []
        candidates[name] = dict(rows=[len(a), len(b)], candidate_keys_exact=equal_keys,
            differing_score_bits=len(diff) if equal_keys else None,
            examples=[dict(cancel_id=int(akeys[i, 0]), replacement_id=int(akeys[i, 1]),
                cancel_seq=int(akeys[i, 2]), replacement_seq=int(akeys[i, 3]), **score_difference(a[i], b[i]))
                for i in diff[:5]])
    for key, (aseq, ats, a) in left['events'].items():
        bseq, bts, b = right['events'][key]
        equal_axis = np.array_equal(aseq, bseq) and np.array_equal(ats, bts)
        diff = np.argwhere(a.view(np.uint64) != b.view(np.uint64)) if equal_axis else []
        events['/'.join(key)] = dict(events=[len(aseq), len(bseq)], quote_axis_exact=equal_axis,
            differing_best_bits=len(diff) if equal_axis else None,
            examples=[dict(quote_seq=int(aseq[event]), quote_ts_ns=int(ats[event]),
                order_side='B' if side == 0 else 'S', **score_difference(a[side, event], b[side, event]))
                for side, event in diff[:5]])
    return dict(candidates=candidates, event_best=events, candidate_trace_specs={
        'reference': sorted(left['candidates']), 'comparison': sorted(right['candidates'])})


def support_bits(reference, candidate):
    return dict(eligible=[reference.eligible_observations, candidate.eligible_observations],
        rows=[len(reference.values), len(candidate.values)],
        values_exact=np.array_equal(reference.values.view(np.uint64), candidate.values.view(np.uint64)),
        weights_exact=np.array_equal(reference.weights.view(np.uint64), candidate.weights.view(np.uint64)))


def run(args,settings,*,context_consumer=None):
    from algobench.artifact_io import ObjectPublication
    from algobench.formal_sse_calibration import collect_kernels,collect_structural,kernel_config
    from algobench.formal_sse_inputs import FIELDS
    from algobench.formal_pair_native_bbo import frozen_bbo_math
    from algobench.formal_pair_native_stock import frozen_score_math
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench.sse_channel_sequence import ChannelSequenceIndex,EQUITY_CLOCK
    from snapshot.query_plan import QueryPlan
    from benchmark_production_pair_stock import read_matching_stock_input
    from factor_computation_sse_phases import OUTPUT as PHASE_ROOT,read_day
    from run_sse_public340_calibration import SpecialGapSink,SPEC
    import run_sse_adapter_acceptance as adapter
    publication = ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    engineering_source = (getattr(args, 'engineering_source', None)
        or Path('/home/wenjie/hdd-store/outputs/sirui/sse-marketability-f26-research-20261025/p75-r01/summary.json'))
    engineering,digest = publication.read_json(engineering_source,with_sha256=True)
    expected_engineering = getattr(args, 'engineering_sha256', None)
    if expected_engineering is not None and digest != expected_engineering:
        raise ValueError('SSE comparison engineering input hash differs')
    scales = engineering['pilot_scales'] if 'pilot_scales' in engineering else engineering['parameters']
    config = kernel_config(method_version=3)
    catalog = publication.read_json(PHASE_ROOT/'catalog.json')
    phase_entry = catalog['days'][args.date]
    phase = adapter.phase_statuses(read_day(publication,phase_entry,scratch=args.hot),[args.code])[args.code]
    if phase.excluded: raise ValueError('acceptance stock is excluded by the certified phase')
    queries = []
    query = QueryPlan.for_research(args.date,[args.code],tables=tuple(FIELDS),columns_by_table=FIELDS,
        data_time_upper_bound=args.date+' 09:35:00')
    item,read_timing = measured(lambda:read_matching_stock_input(query,code=args.code,
        telemetry_sink=lambda value:queries.append(asdict(value))))
    frames = [getattr(item,name).copy() for name in FIELDS]
    for frame in frames: frame['data_time'] = pd.to_datetime(frame.data_time,format='mixed')
    events = adapter.build_event_stream(*frames)
    events = events.loc[events.ts.lt(args.date+' 09:35:00')].copy()
    events = events.drop_duplicates([name for name in events if name != 'received_ts'])
    events = events.sort_values(['channel_no','seq'],kind='stable').reset_index(drop=True)
    events['event_pos'] = np.arange(len(events),dtype=np.int64)
    if events.channel_no.nunique() != 1: raise ValueError('SSE stock requires one certified channel')
    channel = int(events.channel_no.iloc[0])
    clock_root = (getattr(args, 'clock_root', None)
        or Path('/home/wenjie/hdd-store/outputs/sirui/sse-stage1-20261011/integrity'))
    clock_path = clock_root/f'equity-{args.date}-channel-{channel}.npz'
    local_clock = clock_path
    if getattr(args,'object_clock_copy',False):
        identity = publication.read_json(clock_path.with_suffix('.npz.json'))
        local_clock = args.hot/clock_path.name
        publication.stage_verified(clock_path,local_clock,expected_sha256=identity['payload_sha256'],maximum_bytes=64*1024**2)
        local_clock.with_suffix('.npz.json').write_text(json.dumps(identity),encoding='utf-8')
    clock = ChannelSequenceIndex.load(local_clock,expected_clock=EQUITY_CLOCK)
    quote = resolve_quote_tick_metadata(date=args.date,code=args.code,exchange='XSHG')
    results,comparisons = {},[]
    def table(name,a,b,discrete=()):
        comparisons.append(dict(name=name,**frame_tolerance_comparison(a,b,discrete_columns=discrete)))
    def support(name,a,b):
        table(name+'/eligible',pd.DataFrame({'count':[a.eligible_observations]}),
            pd.DataFrame({'count':[b.eligible_observations]}),('count',))
        comparisons.append(dict(name=name,**stock_support_tolerance_comparison(a,b)))
    for stage in getattr(args,'sse_stages',None) or ('kernel','structural'):
        value,input_timing = measured(lambda:adapter.build_public_input(events,window_spec=SPEC,channel_index=clock,
            phase=phase,kernel_projection=stage == 'kernel',calibration_projection=stage == 'structural'))
        public,diagnostics = value
        if context_consumer is not None:
            import algobench.formal_engine as engine
            original = engine.produce_pair_candidate_stream
            calls = []
            class ContextReady(BaseException):
                pass
            def capture(lifecycle,prestate,**kwargs):
                calls.append(dict(lifecycle=lifecycle,prestate=prestate,kwargs=kwargs))
                raise ContextReady()
            engine.produce_pair_candidate_stream = capture
            try:
                with pair_native_execution(settings):
                    try:
                        if stage == 'kernel':
                            collect_kernels(public,window_spec=SPEC,quote=quote,config=config)
                        else:
                            collect_structural(public,window_spec=SPEC,quote=quote,scales=scales,method_version=3)
                    except ContextReady:
                        pass
            finally:
                engine.produce_pair_candidate_stream = original
            if len(calls) != 1: raise ValueError('SSE diagnostic requires one prepared pair context')
            results[stage] = context_consumer(calls[0])
            continue
        outputs,rows,traces = {},{},{}
        trace_scores = stage == 'structural' and getattr(args, 'trace_structural_scores', False)
        modes = ('python','native','native_batch') if trace_scores else ('python','native')
        if stage == 'structural' and getattr(args, 'exact_bbo_exponential', False):
            modes = (*modes, 'native_exact_bbo')
        if stage == 'structural' and getattr(args, 'exact_fused_scores', False):
            modes = (*modes, 'native_exact_scores')
        if stage == 'structural' and getattr(args, 'exact_bbo_amplitudes', False):
            modes = (*modes, 'native_exact_action')
            if getattr(args, 'exact_fused_scores', False) and getattr(args, 'exact_bbo_exponential', False):
                modes = (*modes, 'native_frozen_math')
        for mode in modes:
            print(json.dumps(dict(phase=stage,mode=mode,date=args.date,code=args.code)),flush=True)
            if mode == 'native_batch':
                active = replace(settings, threads=1, fused_stock=False, logical_partitions=1)
            else:
                active = settings if mode.startswith('native') else PairNativeExecution()
            execution,entry = {},{}
            gap = SpecialGapSink()
            folder = args.hot/stage/mode
            folder.mkdir(parents=True)
            def collect():
                if stage == 'kernel':
                    summary = collect_kernels(public,window_spec=SPEC,quote=quote,config=config,
                        marketability_out=entry,diagnostic_sinks=(gap,))
                    return dict(summary=summary,entry=entry['sample'].support,gap=gap.count)
                return collect_structural(public,window_spec=SPEC,quote=quote,scales=scales,
                    f40_source_path=folder/'f40.parquet',telemetry_out=execution,method_version=3)
            scope = nullcontext()
            if trace_scores:
                traces[mode] = dict(candidates={}, events={})
                scope = capture_structural_scores(traces[mode])
            with pair_native_execution(active),capture_pair_stream(capture_graphs=False) as calls,scope, \
                    frozen_bbo_math(window_exp=mode in ('native_exact_bbo', 'native_frozen_math'),
                        action_amplitudes=mode in ('native_exact_action', 'native_frozen_math')), \
                    frozen_score_math(mode in ('native_exact_scores', 'native_frozen_math')):
                output,timing = measured(collect)
            if len(calls) != 1: raise ValueError('SSE acceptance requires one complete pair stream')
            rows[mode] = dict(timing=timing,pair_timing=calls[0]['timing'],stats=asdict(calls[0]['result'].stats),
                execution=execution)
            outputs[mode] = output,calls[0]
        comparisons.extend(dict(row,name=stage+'/'+row['name']) for row in compare_streams(
            outputs['python'][1]['result'],outputs['native'][1]['result']))
        a,b = outputs['python'][0],outputs['native'][0]
        if stage == 'kernel':
            table('kernel/summary',pd.DataFrame([a['summary']]),pd.DataFrame([b['summary']]),
                [name for name in a['summary'] if name.endswith('_count')])
            table('kernel/special_gap',pd.DataFrame({'count':[a['gap']]}),pd.DataFrame({'count':[b['gap']]}),('count',))
            support('kernel/public_entry',a['entry'],b['entry'])
        else:
            for name in a[0].supports: support('structural/'+name,a[0].supports[name],b[0].supports[name])
            for variant in a[3]: support('structural/bbo-'+variant,a[3][variant],b[3][variant])
            for mode in modes[2:]:
                other = outputs[mode][0]
                for name in a[0].supports:
                    support('structural/'+mode+'/'+name,a[0].supports[name],other[0].supports[name])
                for variant in a[3]:
                    support('structural/'+mode+'/bbo-'+variant,a[3][variant],other[3][variant])
            table('structural/f40_source',pd.read_parquet(args.hot/stage/'python/f40.parquet'),
                pd.read_parquet(args.hot/stage/'native/f40.parquet'))
            table('structural/lineage',pd.DataFrame([a[2]]),pd.DataFrame([b[2]]))
        results[stage] = dict(input_timing=input_timing,input_phases=diagnostics['phases'],modes=rows)
        if traces:
            evidence = results[stage]['score_differences'] = {}
            for mode in modes[1:]:
                other = outputs[mode][0]
                evidence[mode] = structural_score_differences(traces['python'], traces[mode])
                evidence[mode]['support_bits'] = {name: support_bits(a[0].supports[name], other[0].supports[name])
                    for name in a[0].supports}
    return dict(read=read_timing,queries=queries,input_rows=item.input_rows,events=len(events),
        clock_path=str(clock_path),clock_identity=clock.identity,phase_source=phase_entry,
        engineering_source=str(engineering_source),engineering_sha256=digest,engineering_scales=scales,
        stages=results,comparisons=comparisons)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('build-manifest','output','hot'): parser.add_argument('--'+name,type=Path,required=True)
    for name in ('expected-revision','date','code'): parser.add_argument('--'+name,required=True)
    parser.add_argument('--sse-stage',choices=('kernel','structural'),action='append',dest='sse_stages')
    parser.add_argument('--engineering-source',type=Path)
    parser.add_argument('--engineering-sha256')
    parser.add_argument('--clock-root',type=Path)
    parser.add_argument('--native-threads',type=int,choices=(1,2,4,8,16),default=16)
    parser.add_argument('--trace-structural-scores',action='store_true')
    parser.add_argument('--exact-bbo-exponential',action='store_true')
    parser.add_argument('--exact-fused-scores',action='store_true')
    parser.add_argument('--exact-bbo-amplitudes',action='store_true')
    args = parser.parse_args()
    if (args.engineering_source is None) != (args.engineering_sha256 is None):
        parser.error('engineering source and signed hash are required together')
    if (args.exact_bbo_exponential or args.exact_fused_scores or args.exact_bbo_amplitudes) and not args.trace_structural_scores:
        parser.error('frozen arithmetic comparison requires the structural score trace')
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if revision != args.expected_revision: raise ValueError('SSE acceptance revision differs')
    from algobench.formal_factor_resources import observe_scope_resources
    resources = observe_scope_resources()
    if resources['cpu_cores'] != 16 or resources['memory_max_bytes'] != 100*1024**3:
        raise ValueError('SSE acceptance requires the sixteen-core, 100 GiB guard')
    if args.output.exists() or args.hot.exists(): raise FileExistsError('SSE acceptance outputs must be new')
    args.hot.mkdir(parents=True)
    ledger = ResourceLedger(str(args.hot/'compute-ledger'),16,80*1024**3)
    settings = PairNativeExecution(True,str(args.build_manifest),threads=args.native_threads,ledger=ledger,
        fused_stock=True,maximum_workspace_bytes=512*1024**2,maximum_state_bytes=64*1024**3)
    payload = dict(schema_version='pair-native-sse-single-stock-v1',revision=revision,date=args.date,code=args.code,
        raw_data_persisted=False,complete_day_receipt=False,resources=resources,passed=False)
    try:
        with ledger.acquire(1,28*1024**3,label='pair-native-sse-stock-parent'):
            payload.update(run(args,settings))
        payload['passed'] = all(row['passed'] for row in payload['comparisons'])
        payload['ledger'] = ledger.snapshot()
        with pair_native_execution(settings): payload['build_identity'] = current_native_library().identity
        if not payload['passed']: raise ValueError('SSE single-stock comparison failed')
    except BaseException as error:
        payload['error'] = str(error)
        raise
    finally:
        def encode(value):
            if isinstance(value,np.generic): return value.item()
            if isinstance(value,(Path,pd.Timestamp)): return str(value)
            if isinstance(value,np.ndarray): return value.tolist()
            raise TypeError(type(value).__name__)
        args.output.write_text(json.dumps(payload,ensure_ascii=False,indent=2,default=encode)+'\n',encoding='utf-8')
        print(json.dumps({key:payload.get(key) for key in ('passed','error','date','code')}),flush=True)


if __name__ == '__main__': main()
