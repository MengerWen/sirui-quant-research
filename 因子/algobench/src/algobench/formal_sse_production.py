"""沪市正式参数、公开输入和公共因子引擎的生产绑定。"""
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from datetime import time
from functools import lru_cache
from pathlib import Path
import json
import hashlib
import time as timing

from .formal_model328_manifest import content_hash
from .formal_sse_calibration import scope_manifest

ROOT = Path(__file__).resolve().parents[4]
PREREGISTER = ROOT / 'PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml'


@lru_cache(maxsize=1)
def production_window():
    from .formal_evaluation_specs import FactorWindowSpec
    contract = dict(market='XSHG', start='09:30:00', end_exclusive='09:35:00',
        preopen_context='all', message_axis='Q_equity', public_definition='v5',
        scope_sha256=scope_manifest(method_version=3)['content_sha256'])
    return FactorWindowSpec('open5m_v1', 'XSHG', 'win_0930_0935', time(9,30), time(9,35),
        'all', content_hash(contract))


@lru_cache(maxsize=1)
def _manifest():
    from .formal_corrected344_manifest import load_corrected344_manifest, CURRENT_METHOD_SCOPE
    scope = scope_manifest(method_version=3)
    reference = load_corrected344_manifest(CURRENT_METHOD_SCOPE)
    by_name = {}
    for feature in reference['features']:
        name = feature['original_column']
        if feature['source'] in ('cancel_buy', 'cancel_sell'):
            name += '__side_' + feature['direction']
        by_name[name] = feature
    features = [dict(by_name[name], index=index, model_column=name)
        for index, name in enumerate(scope['columns'])]
    counts = dict(Counter(row['source'] for row in features))
    if counts != dict(old=272, cancel_buy=24, cancel_sell=24, depth=20):
        raise ValueError('沪市生产来源与冻结的 340 列不一致')
    result = dict(schema_version='sse-public340-production-manifest-v1', exchange='XSHG',
        scope_sha256=scope['content_sha256'], features=features, source_counts=counts,
        window=reference['window'], registry_hashes=reference['registry_hashes'],
        shared_old_scope_sha256=reference['content_sha256'])
    result['content_sha256'] = content_hash(result)
    return result


def production_manifest():
    return deepcopy(_manifest())


def build_production_engine(runtime, output_root, *, scoring_mode='matrix', capture_scores=False,
                            additional_stock_metadata=None, interval_probe=False, fixed_interval_upstream=None,
                            capture_exactness_evidence=True, capture_version_comparisons=True):
    from .formal_sse_runtime import validate_sse_runtime
    from .formal_corrected344_manifest import load_corrected344_manifest, CURRENT_METHOD_SCOPE
    from .formal_feature_scope import dependency_inventory, scoped_registry
    from .formal_preregister_loader import load_preregister_document, load_count_proxy_registry, apply_study_exclusions
    from .formal_engine import FormalFactorEngine, PreregisterCatalog, EngineConfig, _merge_intraday_gate_parameters
    from .formal_scorers import build_formal_scorer_registry
    from .formal_structural_binding import overlay_structural_scales
    from .replay_options import ReplayOptions, NATIVE_SSE_CUTOFF_REPLAY
    binding = dict(validate_sse_runtime(runtime,timing_only=interval_probe), benchmark_only=interval_probe)
    if interval_probe:
        bundle = binding['bundle']
        if (bundle.get('engineering_kernel_source_sha256') != fixed_interval_upstream or
                fixed_interval_upstream is None and bundle.get('kernel_estimation_scope') != 'selected_dates'):
            raise ValueError('区间因子核对的参数估计范围或固定上游身份不符')
    if additional_stock_metadata:
        from .formal_sse_incremental import scoring_binding
        binding = scoring_binding(binding, additional_stock_metadata)
    if runtime.get('execution_policy') != 'score_only_frozen_parameters_no_calibration':
        raise ValueError('沪市生产只能消费已冻结参数')
    manifest = load_corrected344_manifest(CURRENT_METHOD_SCOPE)
    registry = load_count_proxy_registry(PREREGISTER, historical_registration=True)
    document = load_preregister_document(PREREGISTER)
    if document.get('study_exclusions'):
        document = apply_study_exclusions(document)
    document['feature_scope'] = dependency_inventory(registry, manifest)
    registry = scoped_registry(registry, manifest)
    template = {key:value for key,value in runtime.items() if key != 'structural_calibration'}
    document = overlay_structural_scales(_merge_intraday_gate_parameters(document, template), binding)
    document['sse_production_scope_sha256'] = production_manifest()['scope_sha256']
    catalog = PreregisterCatalog.from_document(document, count_proxy_registry=registry)
    engine = FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(output_root=Path(output_root), phase='score', train_artifact_mode='sufficient',
            pair_scoring_mode='stream', event_replay_mode='fused', response_execution_mode='optimized',
            stock_scoring_mode=scoring_mode, order_audit_storage='summary',
            capture_order_scores=capture_scores, capture_exactness_evidence=capture_exactness_evidence, prestate_top_n=5,
            capture_version_comparisons=capture_version_comparisons,
            replay_options=ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY, True),
            pair_candidate_window_seconds=3.11, pair_candidate_window_events=None,
            quantity_gate_fraction=.1, limit_price_gate_ticks=None, response_lookback_seconds=3.11,
            frozen_gate_bundle_hash=runtime['content_sha256'], window_spec=production_window()))
    expected = {row['original_column'] for row in production_manifest()['features'] if row['source']=='old'}
    if set(engine.formal_columns) != expected or engine.historical_baseline_kinds:
        raise ValueError('沪市公共引擎输出或历史依赖与正式范围不一致')
    return engine


_WORKER = {}


def f40_cache_entries_by_stock(roots):
    from .formal_f40_cache import index_matching_cache
    grouped={}
    for key,path in index_matching_cache(roots).items():
        stock=json.loads(Path(path).read_text(encoding='utf-8'))['identity']['stock']
        grouped.setdefault(stock,{})[key]=path
    return grouped


def initialize_worker(runtime_path, sources, clock_root, ledger, shard_settings, candidate_memory_bytes=1024**3,
                      f40_cache_roots=(), worker_reclaim_threshold_bytes=1536*1024**2,
                      additional_stock_metadata=None, assignment_build=None, exact_object_build=None, *,
                      interval_probe=False, fixed_interval_upstream=None, cancel_phase_library=None,
                      native_stock_stream=None, native_arrays=None, f40_grouped_assignment=False):
    from .formal_runtime_corrected344 import local_parameter_sources
    from .formal_worker_memory import freeze_shared_runtime
    if type(worker_reclaim_threshold_bytes) is not int or worker_reclaim_threshold_bytes < 0:
        raise ValueError('沪市worker回收阈值必须为非负整数字节')
    runtime = json.loads(Path(runtime_path).read_text(encoding='utf-8'))
    with local_parameter_sources(sources):
        # 正式逐股收据由源行情身份、候选计数和逐单审计绑定。
        # 直接调用引擎时可保留中间表指纹及历史公式对照。
        engine = build_production_engine(runtime, clock_root,
            additional_stock_metadata=additional_stock_metadata,interval_probe=interval_probe,
            fixed_interval_upstream=fixed_interval_upstream,capture_exactness_evidence=False,
            capture_version_comparisons=False)
    _WORKER.clear()
    _WORKER.update(runtime=runtime, sources=sources, engine=engine, clock_root=Path(clock_root),
        ledger=ledger, shard_settings=shard_settings, candidate_memory_bytes=candidate_memory_bytes,clocks={}, proofs={})
    _WORKER['f40_cache_by_stock']=f40_cache_entries_by_stock(f40_cache_roots)
    _WORKER['worker_reclaim_threshold_bytes']=worker_reclaim_threshold_bytes
    _WORKER['additional_stock_metadata']=additional_stock_metadata
    _WORKER['interval_probe']=interval_probe
    _WORKER['fixed_interval_upstream']=fixed_interval_upstream
    _WORKER['assignment_build']=assignment_build
    _WORKER['exact_object_build']=exact_object_build
    _WORKER['native_stock_stream']=native_stock_stream
    _WORKER['f40_grouped_assignment'] = f40_grouped_assignment
    if native_arrays is not None:
        from .formal_array_native import ArrayNativeExecution
        _WORKER['native_arrays'] = ArrayNativeExecution(**native_arrays['execution'])
    if cancel_phase_library:
        from .formal_cancel_phase_native import load_cancel_phase_reducer
        _WORKER['cancel_phase_reducer'] = load_cancel_phase_reducer(**cancel_phase_library)
    _WORKER['startup']=freeze_shared_runtime()


def score_stock(item, phase, *, reference=False, shards=None, audit_root=None,
                f40_memo=None, on_phase=None, use_native_exact_object=True, f40_candidate_reservation_bytes=0,
                post_quote_projection=False, use_native_cancel_phase=True, use_native_stock_stream=True,
                use_native_arrays=True, native_stock_probe=None, f40_parallel_graph=None,
                f40_grouped_observation=False, profile_scorers=False):
    """股票临时对象退出作用域后回收，完整计时覆盖回收与子进程收尾。"""
    import gc
    import resource
    from .formal_exactness_native import exact_object_execution
    from .formal_array_native import array_native_execution
    from .formal_worker_memory import begin_worker_stock, reclaim_worker_memory
    started, cpu = timing.perf_counter(), timing.process_time()
    child_cpu = sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])
    lifecycle = begin_worker_stock(item.date)
    exact_object_build = _WORKER.get('exact_object_build')
    exact_object_scope = (exact_object_execution(exact_object_build if use_native_exact_object and not reference else None)
        if exact_object_build else nullcontext())
    arrays = _WORKER.get('native_arrays')
    array_scope = array_native_execution(arrays) if arrays and use_native_arrays and not reference else nullcontext()
    enabled = gc.isenabled()
    gc.disable()
    try:
        with exact_object_scope, array_scope:
            value = _score_stock(item, phase, reference=reference, shards=shards,
                audit_root=audit_root, f40_memo=f40_memo, on_phase=on_phase,
                f40_candidate_reservation_bytes=f40_candidate_reservation_bytes,post_quote_projection=post_quote_projection,
                use_native_cancel_phase=use_native_cancel_phase,use_native_stock_stream=use_native_stock_stream,
                native_stock_probe=native_stock_probe,f40_parallel_graph=f40_parallel_graph,
                f40_grouped_observation=f40_grouped_observation,profile_scorers=profile_scorers)
    finally:
        if enabled:
            gc.enable()
        if item.input_rows and not phase.excluded:
            reclaimed = reclaim_worker_memory(minimum_resident_bytes=
                _WORKER.get('worker_reclaim_threshold_bytes',1536*1024**2))
            lifecycle.update(allocator_reclaim_attempted=True,
                allocator_reclaimed=reclaimed['reclaimed'], **reclaimed)
            if on_phase:
                on_phase('worker_memory_reclaim', **reclaimed)
    value.update(worker_lifecycle=lifecycle, wall_seconds=timing.perf_counter()-started,
        cpu_seconds=timing.process_time()-cpu+
            sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])-child_cpu)
    return value


def f40_candidate_workload(telemetry):
    records=telemetry.get('f40_matching',[])
    if not records:return None
    counts={(int(row['candidates']),int(row['retained_candidates']),
        max((int(side['episode']['edge_count']) for side in row['positive_candidate_degree_by_side']),default=0))
        for row in records}
    if len(counts)!=1:
        raise ValueError('F40正式评分存在不同候选门，需分别核对内存准入')
    candidates,retained,maximum=next(iter(counts))
    return dict(candidate_edges=candidates,positive_edges=retained,maximum_side_edges=maximum)


def _score_stock(item, phase, *, reference=False, shards=None, audit_root=None,
                 f40_memo=None, on_phase=None, f40_candidate_reservation_bytes=0, post_quote_projection=False,
                 use_native_cancel_phase=True, use_native_stock_stream=True, native_stock_probe=None,
                 f40_parallel_graph=None, f40_grouped_observation=False, profile_scorers=False):
    """同一公开生命周期用于主因子、撤单和深度来源；原始输入不返回父进程。"""
    import resource
    import numpy as np
    from .formal_sse_clock_stream import clock_source_identity
    from .sse_channel_sequence import ChannelSequenceIndex, EQUITY_CLOCK
    from .formal_sse_inputs import stock_event_stream
    from .sse_phase import reconstruct_eligible, SSEDayExcluded
    from .sse_public_adapter import build_public_input
    from .formal_sse_depth import score_public_depth
    from .cancel_phase_panel import compute_phase_from_lifecycle
    from .formal_raw_bank_diagnostics import verify_in_memory_order_audits
    from .formal_pair_shard_execution import PairShardExecution, pair_shard_execution
    from .formal_sse_pair_dispatch import sse_stock_stream, stock_stream_settings
    from .formal_f40_execution import F40Execution, f40_execution
    from .formal_array_native import current_array_native_execution
    from .formal_lifecycle_accel import capture_replayed_pair_children
    from .formal_runtime_corrected344 import local_parameter_sources
    start, cpu = timing.perf_counter(), timing.process_time()
    child_cpu = sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])
    state = _WORKER
    names = [row['model_column'] for row in production_manifest()['features']]
    basic = dict(date=item.date,code=item.code,input_rows=item.input_rows)
    if phase.excluded or not item.input_rows:
        return dict(**basic,values=np.full(340,np.nan),status='excluded' if phase.excluded else 'no_evidence',
            wall_seconds=timing.perf_counter()-start,cpu_seconds=timing.process_time()-cpu, audit=None)
    if item.date not in state['clocks']:
        directory = state['clock_root']/item.date
        proof = json.loads((directory/'clock.json').read_text(encoding='utf-8'))
        state['proofs'][item.date] = proof
        state['clocks'][item.date] = {int(channel):ChannelSequenceIndex.load(directory/entry['name'],
            expected_clock=EQUITY_CLOCK,expected_identity=entry['identity']) for channel,entry in proof['indices'].items()}
        while len(state['clocks']) > 2:
            prior = next(day for day in state['clocks'] if day != item.date)
            state['clocks'].pop(prior)
            state['proofs'].pop(prior)
    mark = timing.perf_counter()
    if clock_source_identity(item) != state['proofs'][item.date]['stock_sources'][item.code]:
        raise ValueError('沪市评分来源与已验收的频道时钟不一致')
    source_identity_seconds = timing.perf_counter() - mark
    mark = timing.perf_counter()
    events = stock_event_stream(item.order,item.trade,item.cancel,day=item.date)
    event_normalization_seconds = timing.perf_counter() - mark
    channel = int(events.channel_no.iloc[0])
    engine = state['engine']
    if reference:
        with local_parameter_sources(state['sources']):
            engine = build_production_engine(state['runtime'],state['clock_root'],scoring_mode='reference',
                additional_stock_metadata=state.get('additional_stock_metadata'),interval_probe=state.get('interval_probe',False),
                fixed_interval_upstream=state.get('fixed_interval_upstream'))
    settings = dict(state['shard_settings'] if shards is None else shards)
    stock_stream = (native_stock_probe or stock_stream_settings(state.get('native_stock_stream'),item.input_rows)) \
        if use_native_stock_stream and not reference else None
    if stock_stream is not None:
        settings['enabled'] = False
    settings = PairShardExecution(**settings,ledger=state['ledger'],input_rows=item.input_rows)
    result = None
    capture_pair_children = current_array_native_execution().replay_pair_children and not reference
    try:
        if on_phase: on_phase('public_input_begin')
        mark = timing.perf_counter()
        try:
            replay = reconstruct_eligible(events,window_spec=production_window(),status=phase,capture_book_state=True,
                accelerated=not reference,compact_public_depth=not reference)
        except SSEDayExcluded as error:
            return dict(**basic,values=np.full(340,np.nan),status='excluded',reason=error.reason,audit=None,
                wall_seconds=timing.perf_counter()-start,cpu_seconds=timing.process_time()-cpu)
        order_replay_seconds = timing.perf_counter() - mark
        capture = capture_replayed_pair_children() if capture_pair_children else nullcontext(())
        with capture as pair_children:
            public,diagnostic = build_public_input(events,window_spec=production_window(),
                channel_index=state['clocks'][item.date][channel],phase=phase,reconstruction=replay,
                post_quote_projection=post_quote_projection)
        if len(pair_children) == 1:
            public = replace(public, _pair_children=pair_children[0])
        input_seconds = timing.perf_counter()-mark
        if on_phase: on_phase('public_input_complete')
        f40_cache_telemetry={}
        f40_cache_entries=state.get('f40_cache_by_stock',{}).get(item.date+'/'+item.code,{})
        grouped_assignment = state.get('f40_grouped_assignment', False) and not reference
        parallel_f40 = {'matching_compute_ledger': state['ledger']} if grouped_assignment else {}
        if f40_parallel_graph and not reference:
            path, graph_bytes = f40_parallel_graph
            parallel_f40 = dict(matching_lock=path, matching_memory_bytes=graph_bytes,
                matching_compute_ledger=state['ledger'], matching_max_side_workers=2)
        f40 = F40Execution(candidate_memory_bytes=f40_candidate_reservation_bytes or state['candidate_memory_bytes'],
            candidate_memory_reservation_bytes=f40_candidate_reservation_bytes,stock=item.date+'/'+item.code,
            matching_memo=f40_memo,cache_entries=f40_cache_entries,
            require_matching_cache=bool(f40_cache_entries),
            grouped_observation=(f40_grouped_observation or grouped_assignment) and not reference,
            certified_reverse=grouped_assignment,
            matching_cache_telemetry=f40_cache_telemetry,**parallel_f40)
        if on_phase: on_phase('main_engine_begin')
        from .formal_calibration_assignment_native import calibration_assignment_execution
        assignment = None if reference else state.get('assignment_build')
        with pair_shard_execution(settings), f40_execution(f40), calibration_assignment_execution(assignment), \
                sse_stock_stream(stock_stream):
            result = engine.run_stock_day(events,date=item.date,code=item.code,factor_input=public)
        if f40.require_matching_cache and (not f40_cache_telemetry.get('reused_keys')
                or f40_cache_telemetry.get('requested_keys')!=f40_cache_telemetry.get('reused_keys')):
            raise ValueError('沪市指定 F40 股票未消费已验收的精确匹配结果')
        if on_phase: on_phase('main_engine_complete')
        values = result.row.iloc[0].to_dict()
        mark = timing.perf_counter()
        phase_reducer = state.get('cancel_phase_reducer') if use_native_cancel_phase and not reference else None
        for side in ('buy','sell'):
            if on_phase: on_phase('cancel_phase_begin',side=side)
            part,_,_ = compute_phase_from_lifecycle(public.lifecycle,public.events,
                window_spec=production_window(),direction=side,reducer=phase_reducer)
            values.update({name+'__side_'+side:value for name,value in part.items()})
            if on_phase: on_phase('cancel_phase_complete',side=side)
        if on_phase: on_phase('depth_begin')
        depth,_ = score_public_depth(replay, collect_diagnostics=reference)
        if on_phase: on_phase('depth_complete')
        values.update(depth)
        missing = set(names)-set(values)
        if missing:
            raise ValueError('沪市正式输出列缺失：'+str(sorted(missing)))
        vector = np.array([values[name] for name in names],dtype=np.float64)
        if np.isinf(vector).any():
            raise ValueError('沪市因子输出包含无穷值')
        auxiliary_seconds = timing.perf_counter()-mark
        mark = timing.perf_counter()
        if on_phase: on_phase('order_audit_begin')
        prepared,audit = verify_in_memory_order_audits(result.audit_tables,dict(result.proxy_bank_telemetry),
            date=item.date,code=item.code,window_token=production_window().output_token)
        if on_phase: on_phase('order_audit_complete')
        fragments = []
        if audit_root is not None:
            from .formal_derived_fragments import write_raw_bank_audit_fragments
            fragments = [fragment.as_payload() for fragment in write_raw_bank_audit_fragments(
                audit_root,run_id='h4-independent-reference',date=item.date,code=item.code,
                tables=prepared,metadata=dict(verification_sha256=audit['content_sha256']))]
        gap = result.proxy_bank_telemetry.get('special_positive_gap_edges')
        if gap != 0:
            raise ValueError('沪市特殊通道正 gap 计数缺失或不为零：'+str(gap))
        telemetry = getattr(result.pair_candidates,'stream_telemetry',{}) or {}
        return dict(**basic,values=vector,status='computed',audit=audit,input_seconds=input_seconds,
            input_breakdown=dict(source_identity_seconds=source_identity_seconds,
                event_normalization_seconds=event_normalization_seconds,order_replay_seconds=order_replay_seconds,
                public_input_seconds=input_seconds-order_replay_seconds),
            factor_values_sha256=hashlib.sha256(vector.astype('<f8',copy=False).tobytes()).hexdigest(),
            factor_column_count=len(vector),factor_nan_count=int(np.isnan(vector).sum()),
            events=len(events),orders=len(public.lifecycle),audit_fragments=fragments,
            auxiliary_seconds=auxiliary_seconds,audit_seconds=timing.perf_counter()-mark,
            cancel_phase_backend='native' if phase_reducer is not None else 'python',
            **({'native_pair_stream_used':True} if stock_stream is not None else {}),
            **({'native_pair_stock_probe': result.pair_reduction_telemetry.get('native_pair_engine')}
                if native_stock_probe is not None else {}),
            wall_seconds=timing.perf_counter()-start,
            cpu_seconds=timing.process_time()-cpu+sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])-child_cpu,
            phases=dict(result.phase_seconds),scorers=dict(result.scorer_phase_seconds),
            **({'scorer_execution_seconds':dict(result.proxy_bank_telemetry['scorer_execution_seconds'])}
                if profile_scorers else {}),
            pair_counts=dict(result.pair_reduction_counts),shards=telemetry.get('production_pair_shards',{}),
            **({'pair_child_axes_reused': bool(telemetry.get('pair_child_axes_reused'))}
                if capture_pair_children else {}),
            shard_admission=result.pair_reduction_telemetry.get('production_pair_admission'),
            special_positive_gap_edges=gap,
            f40_matching_cache=f40_cache_telemetry,
            f40_candidate_workload=f40_candidate_workload(result.proxy_bank_telemetry),
            f40_matching_timing=[row['phase_seconds'] for row in result.proxy_bank_telemetry.get('f40_matching', [])
                if 'phase_seconds' in row],
            censoring=result.proxy_bank_telemetry.get('aggressive_censoring'),
            adapter_phases=diagnostic.get('phases',{}))
    finally:
        if result is not None and result.pair_candidates is not None:
            result.pair_candidates.close()
