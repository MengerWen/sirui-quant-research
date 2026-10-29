"""单股单遍对照生产算法；总 CPU 不插桩，分段诊断独立运行。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, fields, replace
from functools import wraps
import gzip
import hashlib
import inspect
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

import _bootstrap
import numpy as np

from benchmark_pair_native_round2 import fresh_sinks, compare_contexts
from benchmark_pair_native_stock import measured, json_value, stream_bit_identity, frame_bit_identity, run_szse
from algobench.formal_pair_native import PairNativeExecution, pair_native_execution, current_native_library
from algobench.formal_pair_reducers import PairReducerSink, PairReductionResult
from snapshot.resource_ledger import ResourceLedger

ROOT = Path(__file__).resolve().parents[1]
_BATCH_KEYS = ('cancel_order_id', 'cancel_seq', 'replacement_order_id', 'replacement_submit_seq')


@contextmanager
def stage_clocks(*, native_library=None):
    """诊断时按函数/批计时；exclusive CPU 排除已列出的子阶段。"""
    from algobench import formal_pair_stream as stream, formal_pairing as pairing
    from algobench import formal_pair_reducers as reducers, formal_response_engine as response
    from algobench import formal_bbo_matching as bbo, formal_bbo_range_index as range_index
    from algobench import formal_bbo_interval as interval
    from algobench import formal_pair_native_batch as native_batch, formal_bbo_native as native_bbo
    from algobench import formal_f40_candidates as f40
    from algobench import formal_f40_stages as f40_stages, formal_structural_calibration as structural
    restored, stack, phases = [], [], {}
    trace = dict(rows=[], identity=hashlib.sha256())

    @contextmanager
    def clock(name):
        frame = dict(start_cpu=time.process_time(), start_wall=time.perf_counter(), children=0.)
        stack.append(frame)
        try:
            yield
        finally:
            cpu, wall = time.process_time()-frame['start_cpu'], time.perf_counter()-frame['start_wall']
            stack.pop()
            target = phases.setdefault(name, dict(cpu_seconds=0., exclusive_cpu_seconds=0., wall_seconds=0., calls=0))
            target['cpu_seconds'] += cpu
            target['exclusive_cpu_seconds'] += max(0., cpu-frame['children'])
            target['wall_seconds'] += wall
            target['calls'] += 1
            if stack:
                stack[-1]['children'] += cpu

    def patch(owner, attribute, name):
        original = getattr(owner, attribute)
        if inspect.isgeneratorfunction(original):
            @wraps(original)
            def call(*args, **kwargs):
                iterator = original(*args, **kwargs)
                while True:
                    with clock(name):
                        try:
                            value = next(iterator)
                        except StopIteration:
                            return
                    yield value
        else:
            @wraps(original)
            def call(*args, **kwargs):
                with clock(name):
                    return original(*args, **kwargs)
        setattr(owner, attribute, call)
        restored.append((owner, attribute, original))

    registrations = [
        (pairing, '_prepare_order_columns', 'prepare.orders'),
        (pairing, '_flatten_cancel_columns', 'prepare.cancels'),
        (pairing, '_build_child_event_csr', 'prepare.child_csr'),
        (pairing, '_build_child_event_lookup', 'prepare.child_lookup'),
        (pairing, '_prepare_spread_lookup', 'prepare.spread'),
        (pairing, '_encode_segments', 'prepare.segments'),
        (pairing, '_prepare_pair_tick_projection', 'prepare.tick_projection'),
        (pairing, '_iter_candidate_pair_windows', 'enumeration'),
        (pairing, '_candidate_record_batch', 'candidate_materialization'),
        (pairing, '_evaluate_candidate_gates_vectorized', 'candidate_gates'),
        (pairing._ChildEventLookup, 'predecessor', 'overlap'),
        (stream._PairSinkDispatcher, 'consume_view', 'dispatch'),
        (stream._PairSinkDispatcher, 'finish', 'finish'),
        (stream.PairStreamSummarySink, 'consume_view', 'audit_fingerprint'),
        (pairing.CalibrationObservabilitySink, 'consume_view', 'calibration'),
        (reducers, 'score_many', 'score.native_binding'),
        (reducers.PairReducerSink, '_score_view_signature_arrays', 'score.signature'),
        (reducers._BoundedGroupReducer, 'consume', 'group'),
        (reducers._ArrayBurstReducer, 'consume', 'burst'),
        (response.ArrayLocalBestPairReducer, 'consume_arrays', 'local'),
        (response.ResponseArrayLocalBestReducer, 'consume_response', 'response.local'),
        (response.ResponseBatchEvaluator, 'evaluate', 'response'),
        (response.ResponseBatchEvaluator, '_batch_action_profiles', 'response.action_profiles'),
        (response.ResponseBatchEvaluator, '_time_weighted_batch_lookup', 'response.lookup'),
        (response.ResponseBatchEvaluator, '_time_weighted_batch_rule_range_winners_no_exclusion', 'response.rmq'),
        (response.ResponseBatchEvaluator, '_adaptive_prelookup_mask', 'response.adaptive_prelookup'),
        (bbo, 'consume_zero_penalty_variants', 'bbo.shared_variants'),
        (bbo.BboResponseCollector, 'consume', 'bbo.collector'),
        (bbo.BboResponseCollector, '_consume_actions', 'bbo.actions'),
        (bbo.BboResponseCollector, '_weight_action_windows', 'bbo.weighted_windows'),
        (bbo.BboResponseCollector, 'finish', 'bbo.finish'),
        (bbo.BboResponseInputs, 'prepare_pairs', 'bbo.prepare_pairs'),
        (bbo.BboResponseInputs, 'prepare_zero_penalty_actions', 'bbo.prepare_zero_actions'),
        (bbo, '_counted_response_windows', 'bbo.counted_window_prepare'),
        (range_index.BboRangeIndex, 'query', 'bbo.range_index'),
        (f40, 'linear_candidate_blocks', 'f40.candidates'),
        (f40, '_linear_features', 'f40.linear_features'),
        (structural, 'build_f40_trade_episodes', 'f40.episode'),
        (structural, 'build_f40_candidates', 'f40.build_candidates'),
        (structural, '_f40_weighted_blocks', 'f40.weighted_blocks'),
        (structural, '_global_positive_matching_pairs', 'f40.global_matching'),
        (f40_stages, 'match_f40_sources', 'f40.matching'),
        (f40_stages, 'score_f40_paths', 'f40.paths'),
        (reducers, 'group_update', 'binding.group'),
        (reducers, 'burst_union', 'binding.burst'),
        (response, 'local_best_offsets', 'binding.local'),
    ]
    for name in ('response_range_winners', 'response_excluding_winners', 'reduce_weighted_bbo_support',
            'bbo_range_query', 'f40_linear_features'):
        registrations.append((native_batch, name, 'binding.'+name))
    for name in ('rehash_edges', 'accumulate_edges', 'accumulate_ranges', 'accumulate_event_ranges',
            'flush_event_edges', 'accumulate_indexed_edges', 'accumulate_intervals'):
        registrations.append((native_bbo, name, 'binding.bbo.'+name))
    for owner in (bbo.BboEdgeAccumulator, interval.BboIntervalAccumulator):
        for name in ('append_ranges', 'append_event_ranges', 'append_indexed_event_ranges', 'match'):
            registrations.append((owner, name, 'bbo.'+name))
    try:
        for registration in registrations:
            patch(*registration)
        consume = stream._PairSinkDispatcher.consume_view
        def traced(self, view):
            trace['rows'].append(int(view.num_rows))
            trace['identity'].update(np.asarray([view.num_rows], dtype=np.int64).tobytes())
            for name in _BATCH_KEYS:
                if name in view.column_names:
                    trace['identity'].update(name.encode())
                    trace['identity'].update(np.ascontiguousarray(view.array(name), dtype=np.int64).tobytes())
            return consume(self, view)
        stream._PairSinkDispatcher.consume_view = traced
        if native_library is not None:
            for name in list(vars(native_library.library)):
                if name.startswith('pair_') and callable(getattr(native_library.library, name)):
                    patch(native_library.library, name, 'cpp.'+name)
        yield dict(phases=phases, trace=trace)
    finally:
        for owner, attribute, original in reversed(restored):
            setattr(owner, attribute, original)


def _metadata(call):
    from algobench import formal_pairing as pairing
    from algobench.formal_pair_stream import PreparedPairCandidateInputs
    from algobench.formal_parallel_production_pairs import candidate_pair_workload
    kwargs = call['kwargs']
    result = {name: kwargs.get(name) for name in ('max_wall_seconds', 'max_event_count',
        'full_enumeration_audit', 'projected_columns', 'candidate_batch_workers',
        'cancel_shard_index', 'cancel_shard_count', 'cancel_shard_mode')}
    result['batch_config'] = asdict(kwargs.get('batch_config')) if kwargs.get('batch_config') is not None else None
    prepared = kwargs.get('prepared_inputs')
    if prepared is None:
        orders = pairing._prepare_order_columns(call['lifecycle'])
        prepared = PreparedPairCandidateInputs(orders, pairing._flatten_cancel_columns(orders), None)
    workload = candidate_pair_workload(prepared, kwargs['max_wall_seconds'])
    result['stock_workload_upper_bound'] = int(workload.sum())
    result['workload_proxy'] = 'candidate_pair_workload_time_window_upper_bound'
    result['sinks'] = [type(sink).__name__ for sink in kwargs['sinks']]
    result['plans'] = [dict(signatures=[repr(s) for s in sink.plan.signatures],
        group_specs=[repr(s) for s in sink.plan.group_specs], burst_specs=[repr(s) for s in sink.plan.burst_specs],
        transforms=[repr(s) for s in sink.plan.transform_specs], bbo=[repr(s) for s in sink.plan.bbo_specs],
        adaptive_response_prelookup=sink.enable_adaptive_response_prelookup)
        for sink in kwargs['sinks'] if isinstance(sink, PairReducerSink)]
    return result


def cancel_prefix_context(call, maximum_raw_positions):
    """只缩短诊断的撤单输入轴，保留正式顺序、窗口和批次规则。"""
    if maximum_raw_positions is None:
        return call, None
    if maximum_raw_positions < 1:
        raise ValueError('component raw-position budget must be positive')
    from algobench import formal_pairing as pairing
    from algobench.formal_pair_stream import PreparedPairCandidateInputs
    from algobench.formal_parallel_production_pairs import candidate_pair_workload
    arguments = dict(call['kwargs'])
    prepared = arguments.get('prepared_inputs')
    if prepared is None:
        orders = pairing._prepare_order_columns(call['lifecycle'])
        prepared = PreparedPairCandidateInputs(orders, pairing._flatten_cancel_columns(orders),
            pairing._build_child_event_csr(orders))
    workload = candidate_pair_workload(prepared, arguments['max_wall_seconds'])
    stop = int(np.searchsorted(np.cumsum(workload), maximum_raw_positions, side='right'))
    if len(workload) and stop == 0:
        raise ValueError('one cancellation exceeds the component raw-position budget')
    cancels = replace(prepared.cancels, **{field.name:getattr(prepared.cancels,field.name)[:stop]
        for field in fields(prepared.cancels)})
    arguments.update(prepared_inputs=replace(prepared,cancels=cancels),
        cancel_shard_index=0,cancel_shard_count=1)
    return dict(call,kwargs=arguments), dict(maximum_raw_positions=maximum_raw_positions,
        full_stock_workload=int(workload.sum()),selected_workload=int(workload[:stop].sum()),
        full_cancel_count=len(workload),selected_cancel_count=stop,complete_stock=False)


def evaluate_context(call, settings, args):
    from algobench.formal_pair_stream import produce_pair_candidate_stream
    call, prefix = cancel_prefix_context(call, getattr(args, 'maximum_raw_positions', None))
    records, comparisons = [], {}
    result_payload = dict(contract=_metadata(call), runs=records, comparisons=comparisons)
    if prefix is not None:
        result_payload['cancel_prefix_component'] = prefix
    progress = args.hot / f'progress-{args.code}-{len(list(args.hot.glob("progress-*.json.gz")))}.json.gz'
    before = None
    baseline_bits = {}
    def save():
        progress.write_bytes(gzip.compress(json.dumps(result_payload, default=json_value, ensure_ascii=False).encode()))
    def run(name, iteration, profile):
        nonlocal before
        active = PairNativeExecution() if name == 'python' else settings
        with pair_native_execution(active):
            sinks = fresh_sinks(call)
            arguments = dict(call['kwargs'], sinks=sinks, telemetry_enabled=profile)
            if int(arguments.get('cancel_shard_count', 1)) != 1 or int(arguments.get('candidate_batch_workers', 1)) != 1:
                raise ValueError('round three requires one production stream and one candidate worker')
            library = current_native_library() if active.enabled else None
            with stage_clocks(native_library=library) if profile else nullcontext(None) as diagnostic:
                result, timing = measured(lambda: produce_pair_candidate_stream(call['lifecycle'], call['prestate'], **arguments))
        row = dict(mode=name, iteration=iteration, profile=profile, timing=timing,
            stats=asdict(result.stats), bits=stream_bit_identity(result), single_thread=True, logical_partitions=1,
            details=[dict(value.telemetry_details) for value in result.sink_results if isinstance(value, PairReductionResult)])
        row['bbo'] = [dict(identity=repr(identity), telemetry=dict(bbo.telemetry))
            for value in result.sink_results if isinstance(value, PairReductionResult)
            for identity, bbo in value.bbo_results.items()]
        if diagnostic is not None:
            row['stages'] = diagnostic['phases']
            row['batch_trace'] = dict(rows=diagnostic['trace']['rows'], sha256=diagnostic['trace']['identity'].hexdigest())
        after = dict(call, result=result, kwargs=arguments)
        for sink in sinks:
            if hasattr(sink, 'act_bbo_results'):
                after['act_bbo_results'] = sink.act_bbo_results
                for identity, bbo in sink.act_bbo_results.items():
                    row['bits']['act/matches/'+repr(identity)] = frame_bit_identity(bbo.matches)
                    row['bits']['act/support/'+repr(identity)] = hashlib.sha256(bbo.best_positive.tobytes()).hexdigest()
        records.append(row)
        save()
        print(json.dumps(dict(phase='round3_pair_complete', code=args.code, mode=name, iteration=iteration,
            profile=profile, cpu_seconds=timing['cpu_seconds'], wall_seconds=timing['wall_seconds'])), flush=True)
        key = name+('-profile' if profile else '')
        if not profile:
            if name in baseline_bits and baseline_bits[name] != row['bits']:
                raise ValueError('same-version repeated output bytes differ')
            baseline_bits[name] = row['bits']
        else:
            comparisons[key+'/uninstrumented_bits'] = dict(passed=row['bits'] == baseline_bits[name])
            if not comparisons[key+'/uninstrumented_bits']['passed']:
                raise ValueError('diagnostic clocks changed the output bytes')
        if name == 'python':
            before = after
        else:
            a, b = asdict(before['result'].stats), asdict(result.stats)
            comparisons[key+f'/{iteration}/stream_counts'] = dict(passed=all(
                a[name] == b[name] for name in a if not name.endswith('_seconds')))
            if not comparisons[key+f'/{iteration}/stream_counts']['passed']:
                raise ValueError('production stream counts or batch statistics differ')
            comparisons[key+f'/{iteration}'] = compare_contexts(before, after, settings)
            if profile:
                python_trace = next(r['batch_trace'] for r in records if r['mode'] == 'python' and r['profile'])
                comparisons['production_batch_boundaries'] = dict(passed=python_trace == row['batch_trace'])
                if not comparisons['production_batch_boundaries']['passed']:
                    raise ValueError('native batches differ from the production batch boundaries')
            before = None
        save()
    for iteration in range(1, args.repetitions+1):
        run('python', iteration, False)
        run('native', iteration, False)
    if not args.no_profile:
        run('python', 1, True)
        run('native', 1, True)
    return result_payload


def evaluate_f40_context(call, settings, args):
    """复用正式 F40 消费函数；阶段参数来自已完成的正式冻结记录。"""
    import pandas as pd
    from algobench import formal_f40_stages as stages, formal_structural_calibration as structural
    from algobench.formal_f40_execution import F40Execution, f40_execution
    from algobench.formal_tolerance import frame_tolerance_comparison, stock_support_tolerance_comparison
    sink = next(sink for sink in call['kwargs']['sinks'] if isinstance(sink, PairReducerSink))
    artifacts = sink._native_artifacts
    canonical = call['canonical_events']
    tick = artifacts.quote_tick_metadata.raw_units_per_tick
    if args.market == 'sse':
        from algobench.artifact_io import ObjectPublication
        publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
        frozen, digest = publication.read_json(args.sse_f40_reference, with_sha256=True)
        definitions = frozen['stages']
        source = dict(path=args.sse_f40_reference, sha256=digest)
        orders = artifacts.lifecycle.loc[artifacts.lifecycle.ord_type.astype(str).eq('L'), list(stages.ORDER_COLUMNS)].copy()
        trades = structural._f40_passive_trade_frame(artifacts.lifecycle, canonical)
    else:
        runtime = json.loads(args.runtime.read_bytes())
        groups = runtime['structural_calibration']['parameter_groups']
        gates = groups['f40_matching_gates']['values']
        parameters = structural.StructuralCalibrationParameters(**runtime['parameters'],
            f40_episode_wall_seconds=gates['episode_wall_seconds'], f40_episode_event_gap=gates['episode_event_gate'],
            f40_search_wall_seconds=gates['search_wall_seconds'], f40_search_event_gap=gates['search_event_gate'],
            f40_price_upper_ticks=gates['price_upper_ticks'], lambda40=groups['lambda40']['values']['lambda40'])
        definitions = [dict(stage='production', input_parameters=asdict(parameters), theta40_L_input=gates['theta40_L'])]
        source = dict(path=str(args.runtime), sha256=hashlib.sha256(args.runtime.read_bytes()).hexdigest())
        orders, trades = artifacts.lifecycle, None
    output = dict(parameter_source=source, input_rows=len(orders), stages={})
    execution = F40Execution(matching_component_workers=1, matching_max_side_workers=1,
        candidate_memory_bytes=(512 if args.market == 'sse' else 1024)*1024**2, matching_memory_bytes=48*1024**3)
    for definition in definitions:
        stage = definition['stage']
        parameters = structural.StructuralCalibrationParameters(**definition['input_parameters'])
        records, comparisons, bits = [], [], {}
        before = None
        def compute():
            frames = {}
            if stage == 'episode':
                _, wall, event = structural.build_f40_trade_episodes(orders, passive_trades=trades,
                    episode_wall_seconds=0., episode_event_gap=0, emit_episodes=False)
                frames['episode_support'] = pd.DataFrame({'wall': pd.Series(wall), 'event': pd.Series(event)})
                return frames, {}, {}
            episodes, _, _ = structural.build_f40_trade_episodes(orders,
                passive_trades=trades, canonical_events=None if trades is not None else canonical,
                episode_wall_seconds=parameters.f40_episode_wall_seconds, episode_event_gap=parameters.f40_episode_event_gap)
            if stage == 'production':
                matches, telemetry = stages.match_f40_sources(episodes, orders, parameters, raw_units_per_tick=tick)
                scores, evidence = stages.score_f40_paths(matches, episodes,
                    orders.order_id.to_numpy(dtype=np.int64), theta_length=definition['theta40_L_input'])
                frames.update(matches=matches, scores=pd.DataFrame({'value': scores}), evidence=evidence)
                return frames, {}, telemetry
            original = stages.match_f40_sources
            def match(*arguments, **kwargs):
                value = original(*arguments, **kwargs)
                frames['matches'] = value[0]
                return value
            stages.match_f40_sources = match
            try:
                value = stages._collect_f40_frames(dict(date=args.date, code=args.code),
                    'match' if stage.startswith('match') else stage, parameters, definition['theta40_L_input'],
                    orders, episodes, tick)
            finally:
                stages.match_f40_sources = original
            return frames, value[2], value[3]
        modes = [(iteration, profile) for iteration in range(1, args.repetitions+1) for profile in (False,)]
        if not args.no_profile:
            modes.append((1, True))
        for iteration, profile in modes:
            for name in ('python', 'native'):
                active = PairNativeExecution() if name == 'python' else settings
                with pair_native_execution(active), f40_execution(execution):
                    library = current_native_library() if active.enabled else None
                    with stage_clocks(native_library=library) if profile else nullcontext(None) as diagnostic:
                        result, timing = measured(compute)
                frames, supports, telemetry = result
                identity = {key: frame_bit_identity(frame) for key, frame in frames.items()}
                identity.update({key: hashlib.sha256(str(support.eligible_observations).encode()+support.values.tobytes()+support.weights.tobytes()).hexdigest()
                    for key, support in supports.items()})
                row = dict(mode=name, iteration=iteration, profile=profile, timing=timing, bits=identity, telemetry=telemetry)
                if profile:
                    row['stages'] = diagnostic['phases']
                    comparisons.append(dict(name=name+'/diagnostic_bits', passed=identity == bits[name]))
                elif name in bits:
                    if identity != bits[name]:
                        raise ValueError('same-version F40 output bytes differ')
                bits[name] = identity
                records.append(row)
                if name == 'python':
                    before = result
                else:
                    for key in frames:
                        comparisons.append(dict(name=key, iteration=iteration, profile=profile,
                            **frame_tolerance_comparison(before[0][key], frames[key])))
                    for key in supports:
                        comparisons.append(dict(name=key, iteration=iteration, profile=profile,
                            **stock_support_tolerance_comparison(before[1][key], supports[key])))
                    comparisons.append(dict(name='telemetry', iteration=iteration, profile=profile, passed=before[2] == telemetry))
                    before = None
                print(json.dumps(dict(phase='round3_f40_complete', stage=stage, code=args.code, mode=name,
                    iteration=iteration, profile=profile, cpu_seconds=timing['cpu_seconds'])), flush=True)
        output['stages'][stage] = dict(parameters=definition, runs=records, comparisons=comparisons)
    return output


@contextmanager
def capture_raw_identity():
    import benchmark_production_pair_stock as production
    from algobench.formal_exactness import frame_exactness_identity
    original, identities = production.read_matching_stock_input, []
    def read(*args, **kwargs):
        item = original(*args, **kwargs)
        identities.append({name: frame_exactness_identity(getattr(item, name))
            for name in ('order', 'trade', 'cancel') if getattr(item, name, None) is not None})
        return item
    production.read_matching_stock_input = read
    try:
        yield identities
    finally:
        production.read_matching_stock_input = original


@contextmanager
def capture_canonical_handoff():
    """在正式生产者交接时借用完整规范事件，保留其可观测性投影。"""
    import algobench.formal_engine as engine
    original_build = engine._SharedArtifactBuild._build_graph
    original_produce = engine._produce_pair_candidate_source
    stack, frames = [], []
    def build(self, *args, **kwargs):
        stack.append(self)
        try:
            return original_build(self, *args, **kwargs)
        finally:
            stack.pop()
    def produce(*args, **kwargs):
        if not stack:
            raise ValueError('canonical event handoff has no active artifact build')
        frames.append(stack[-1].canonical_events.frame)
        return original_produce(*args, **kwargs)
    engine._SharedArtifactBuild._build_graph = build
    engine._produce_pair_candidate_source = produce
    try:
        yield frames
    finally:
        engine._SharedArtifactBuild._build_graph = original_build
        engine._produce_pair_candidate_source = original_produce


def run_stock(args):
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('round three revision differs from the published target')
    if args.output.exists() or args.hot.exists():
        raise FileExistsError('round three output and hot paths must be new')
    args.hot.mkdir(parents=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    ledger = ResourceLedger(str(args.hot/'ledger'), 16, 96*1024**3)
    settings = PairNativeExecution(enabled=True, build_manifest=str(args.build_manifest), threads=1,
        production_algorithms=True, logical_partitions=1, ledger=ledger,
        maximum_workspace_bytes=8*1024**3 if args.code == '300059' else 1024**3,
        maximum_state_bytes=80*1024**3)
    from algobench.formal_factor_resources import observe_scope_resources
    resources = observe_scope_resources()
    if resources['cpu_cores'] != 16 or resources['memory_max_bytes'] != 100*1024**3:
        raise ValueError('round three requires the shared sixteen-core, 100 GiB guard')
    changed = subprocess.check_output(['git', '-c', 'core.quotePath=false', 'diff', '--name-only',
        'cde33acb7873a88c544e6e73b2d2246e279892b8', revision, '--', '因子/algobench/src/algobench'],
        cwd=ROOT, text=True, encoding='utf-8').splitlines()
    payload = dict(schema_version='pair-native-round3-production-algorithms-v1', revision=revision,
        market=args.market, date=args.date, code=args.code, resources=resources,
        previous_reference_reused=False, previous_reference_source_changes=changed,
        raw_data_persisted=False, complete_day_receipt=False, scientific_method_changed=False)
    stock = SimpleNamespace(**vars(args), reference_only=False, bounded_python=True, profile_pair=False,
        counterfactual=False, object_clock_copy=True)
    consume = evaluate_f40_context if args.f40_only else evaluate_context
    try:
        with ledger.acquire(1, (64 if args.code == '300059' else 28)*1024**3, label='pair-round3-parent'), capture_raw_identity() as raw_identity, (capture_canonical_handoff() if args.f40_only else nullcontext(None)) as canonical:
            def ready(call):
                if args.f40_only:
                    if len(canonical) != 1:
                        raise ValueError('F40 measurement requires one complete canonical event handoff')
                    call = dict(call, canonical_events=canonical[0])
                return consume(call, settings, args)
            if args.market == 'szse':
                payload['result'] = run_szse(stock, settings, ledger, context_consumer=ready)
            else:
                from benchmark_pair_native_sse_stock import run
                if args.f40_only:
                    stock.sse_stages = ['structural']
                payload['result'] = run(stock, settings, context_consumer=ready)
            if len(raw_identity) != 1 or len(raw_identity[0]) != 3:
                raise ValueError('round three must retain the complete three-table input identity')
            payload['input_identity'] = raw_identity[0]
        with pair_native_execution(settings):
            payload['build_identity'] = current_native_library().identity
        payload['ledger'] = ledger.snapshot()
    except BaseException as error:
        payload['error'] = repr(error)
        raise
    finally:
        args.output.write_bytes(gzip.compress(json.dumps(payload, default=json_value, ensure_ascii=False).encode()))
        print(json.dumps(dict(phase='round3_complete', code=args.code, output=str(args.output), error=payload.get('error'))), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('build-manifest', 'output', 'hot'):
        parser.add_argument('--'+name, type=Path, required=True)
    for name in ('runtime', 'parameter-sources'):
        parser.add_argument('--'+name, type=Path)
    for name in ('expected-revision', 'date', 'code'):
        parser.add_argument('--'+name, required=True)
    parser.add_argument('--market', choices=('szse', 'sse'), required=True)
    parser.add_argument('--repetitions', type=int, choices=(1, 3, 6), required=True)
    parser.add_argument('--no-profile', action='store_true')
    parser.add_argument('--maximum-raw-positions', type=int)
    parser.add_argument('--f40-only', action='store_true')
    parser.add_argument('--sse-f40-reference', default='/home/wenjie/hdd-store/outputs/sirui/sse-h2-h3-speed-20261027/r11-raw6-r01/f40/f40_stages.json')
    parser.add_argument('--sse-stages', nargs='+', choices=('kernel', 'structural'), default=['kernel', 'structural'])
    args = parser.parse_args()
    if args.code == '001391':
        raise ValueError('001391 is outside round three')
    if args.maximum_raw_positions is not None and args.maximum_raw_positions < 1:
        raise ValueError('component raw-position budget must be positive')
    if args.code == '300059' and args.repetitions != 1 and args.maximum_raw_positions is None:
        raise ValueError('300059 uses a single pass per invocation')
    for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMBA_NUM_THREADS'):
        os.environ[name] = '1'
    with ProcessPoolExecutor(max_workers=16, mp_context=multiprocessing.get_context('spawn')) as pool:
        pool.submit(run_stock, args).result()


if __name__ == '__main__':
    main()
