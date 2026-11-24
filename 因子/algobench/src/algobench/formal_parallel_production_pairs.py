"""Parallel pair scores with canonical serial order-dependent reductions."""
from __future__ import annotations

from dataclasses import fields, replace
from contextlib import contextmanager, ExitStack
import multiprocessing as mp
import os
import threading
import time
from pathlib import Path

import numpy as np

from .formal_pair_reducers import PairReducerSink
from .formal_pair_workload_routing import slice_prepared_cancels
from .formal_parallel_structural_pairs import _freeze_input, _initialize_structural_shard


_FORK_INPUT = None
_FORK_OWNER = threading.Lock()


@contextmanager
def heavy_production_slot(settings):
    """候选达到分片门槛后，仅一只重股占用完整侧匹配的子进程预算。"""
    if not settings.serialize_heavy_stocks:
        yield
        return
    from .formal_f40_execution import exclusive_file_lock
    with exclusive_file_lock(Path(settings.ledger.path)/'heavy-production.lock'):
        yield


class _GraphShardSink(PairReducerSink):
    def _finish_bbo_results(self):
        return {spec.identity:collector.export_graph() for spec, collector in self._bbo_collectors.items()}


def _initialize_production_shard():
    _initialize_structural_shard()
    import pyarrow as pa
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)


def candidate_pair_workload(prepared, horizon_seconds):
    """A time-window upper bound; it changes execution only, never candidate gates."""
    if not len(prepared.orders) or not len(prepared.cancels):
        return np.zeros(len(prepared.cancels), dtype=np.int64)
    centers = prepared.cancels.cancel_ts_ns
    radius = int(round(horizon_seconds*1_000_000_000))
    from .formal_pair_native import current_pair_native_execution, time_window_workload
    if current_pair_native_execution().enabled and 0 <= radius <= np.iinfo(np.int64).max:
        return time_window_workload(prepared.orders.submit_ts_ns, centers, radius)
    times = np.sort(prepared.orders.submit_ts_ns, kind='stable')
    if centers.min() < np.iinfo(np.int64).min+radius or centers.max() > np.iinfo(np.int64).max-radius:
        return np.full(len(centers), len(times), dtype=np.int64)
    return (np.searchsorted(times, centers+radius, side='right')
        - np.searchsorted(times, centers-radius, side='left'))


def estimate_candidate_pairs(prepared, horizon_seconds):
    return int(np.sum(candidate_pair_workload(prepared, horizon_seconds), dtype=np.int64))


def contiguous_workload_cuts(workload, shards):
    prefix = np.cumsum(workload, dtype=np.int64)
    total = int(prefix[-1]) if len(prefix) else 0
    if not total:
        return tuple(len(workload)*index//shards for index in range(shards+1))
    return (0, *(int(np.searchsorted(prefix, total*index//shards, side='left'))+1
        for index in range(1, shards)), len(workload))


def _run_shard(index):
    from .formal_engine import _produce_pair_candidate_source
    from .formal_pair_batch_execution import PairBatchExecution, pair_batch_execution
    import pyarrow as pa
    source = _FORK_INPUT
    kwargs = source['kwargs']
    shard_index, shard_count = index, source['shards']
    if 'shard_cuts' in source:
        prepared = kwargs['prepared_inputs']
        start, stop = source['shard_cuts'][index:index+2]
        kwargs = dict(kwargs, prepared_inputs=slice_prepared_cancels(prepared, start, stop))
        shard_index, shard_count = 0, 1
    started, cpu = time.perf_counter(), time.process_time()
    sink = _GraphShardSink(source['plan'], response_execution_mode='optimized',
        capture_exactness_evidence=False,
        enable_adaptive_response_prelookup=source.get('enable_adaptive_response_prelookup', False))
    sink.bind_context(source['context'])
    with pair_batch_execution(PairBatchExecution()):
        value = _produce_pair_candidate_source(source['lifecycle'], source['prestate'],
            pair_candidate_sinks=(sink,), cancel_shard_index=shard_index,
            cancel_shard_count=shard_count, cancel_shard_mode='contiguous', **kwargs)
    result = value._pair_reduction_result
    return dict(index=index, pid=os.getpid(), stats=value.stats,
        local_best=dict(result.local_best), transformed_local_best=dict(result.transformed_local_best),
        # 异常类型及状态由主进程按原顺序重现，进程间只传文本诊断。
        transform_errors={key:str(error) for key,error in result.transform_errors.items()},
        graphs=dict(result.bbo_results),
        details=dict(result.telemetry_details), stream=dict(value.stream_telemetry),
        arrow_cpu_threads=pa.cpu_count(), arrow_io_threads=pa.io_thread_count(),
        wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)


def _run_bbo_side(task):
    from .formal_bbo_side_execution import run_bbo_side
    return run_bbo_side(_FORK_INPUT, task)


def _bbo_specification_results(pool, count, specifications_per_wave):
    for begin in range(0, count, specifications_per_wave):
        end = min(begin + specifications_per_wave, count)
        wave = [(index, tuple(pool.submit(_run_bbo_side, (index, side)) for side in (0, 1)))
                for index in range(begin, end)]
        # Collect each complete pair in registered order regardless of worker finish order.
        for index, sides in wave:
            yield index, [future.result() for future in sides]


def merge_local_frames(current, incoming):
    from .formal_pairing import reduce_local_best
    for key, frame in incoming.items():
        if frame.empty:
            previous = current.get(key)
            # A shard with no candidate batches has not initialized payload
            # columns. Preserve the schema of a shard that saw candidates.
            if previous is None or (previous.empty and len(frame.columns) > len(previous.columns)):
                current[key] = frame.copy()
            continue
        current[key] = reduce_local_best(current.get(key), frame)


def split_production_plan(plan, collectors):
    from .formal_pair_reducers import PairReductionPlan
    serial_bbo = []
    for spec, collector in collectors.items():
        # With duplicate event coordinates, original stream ordinals can order
        # distinct graph nodes. Keep that collector on the canonical stream.
        axis = np.rec.fromarrays((collector.ts, collector.seq))
        if (plan.bbo_support_only or plan.bbo_whole_day_actions or plan.bbo_record_action_diagnostics
                or len(np.unique(axis)) != len(axis)):
            serial_bbo.append(spec)
    serial_signatures = set(spec.signature for spec in (*plan.group_specs, *plan.burst_specs, *serial_bbo))
    serial = PairReductionPlan(tuple(signature for signature in plan.signatures if signature in serial_signatures),
        group_specs=plan.group_specs, burst_specs=plan.burst_specs, bbo_specs=tuple(serial_bbo),
        bbo_support_only=plan.bbo_support_only, bbo_whole_day_actions=plan.bbo_whole_day_actions,
        bbo_record_action_diagnostics=plan.bbo_record_action_diagnostics)
    parallel = replace(plan, group_specs=(), burst_specs=(),
        bbo_specs=tuple(spec for spec in plan.bbo_specs if spec not in serial_bbo))
    return serial, parallel


def produce_parallel_production_pairs(*, lifecycle, prestate, context, sink, settings, **kwargs):
    """Keep each process's inherited input owned by one stock until its children exit."""
    if not settings.enabled:
        return None
    if not _FORK_OWNER.acquire(blocking=False):
        sink._production_shard_admission = dict(enabled=True, input_rows=settings.input_rows,
            status='serial', reason='process_fork_input_in_use')
        return None
    try:
        with ExitStack() as ownership:
            return _produce_owned_shards(lifecycle=lifecycle, prestate=prestate, context=context,
                sink=sink, settings=settings, ownership=ownership, **kwargs)
    finally:
        _FORK_OWNER.release()


def _produce_owned_shards(*, lifecycle, prestate, context, sink, settings, ownership, **kwargs):
    """Return None before mutation when the bounded fork path cannot be admitted."""
    from concurrent.futures import ProcessPoolExecutor
    from .formal_engine import _produce_pair_candidate_source
    from .formal_pair_stream import PreparedPairCandidateInputs
    from .formal_pairing import _prepare_order_columns, _flatten_cancel_columns, _build_child_event_csr
    from .formal_pair_reducers import _response_winner_exactness_evidence, _transform_label, _is_response_logic
    from .formal_exactness import identities_sha256
    from snapshot.resource_ledger import scope_memory_headroom
    if not settings.enabled:
        return None
    sink._production_shard_admission = dict(enabled=True, input_rows=settings.input_rows,
        status='serial', reason='input_or_runtime_ineligible')
    if (settings.input_rows < settings.minimum_input_rows
            or 'fork' not in mp.get_all_start_methods() or settings.ledger is None
            or sink.response_execution_mode != 'optimized' or kwargs.get('pair_candidate_replay') is not None
            or kwargs.get('candidate_batch_workers', 1) != 1):
        return None
    prepared = kwargs.get('prepared_inputs')
    if prepared is None:
        orders = _prepare_order_columns(lifecycle)
        prepared = PreparedPairCandidateInputs(orders, _flatten_cancel_columns(orders), _build_child_event_csr(orders))
    workload = candidate_pair_workload(prepared, kwargs['max_wall_seconds'])
    estimated = int(np.sum(workload, dtype=np.int64))
    requested = settings.requested_shards(estimated)
    bounded_bbo_required = bool(settings.bbo_side_partition_minimum_pairs
        and estimated >= settings.bbo_side_partition_minimum_pairs and sink.plan.bbo_specs
        and not (sink.plan.bbo_support_only or sink.plan.bbo_whole_day_actions
            or sink.plan.bbo_record_action_diagnostics))
    sink._production_shard_admission.update(estimated_pairs=estimated, requested_shards=requested,
        reason='candidate_threshold' if not requested else 'cpu_or_memory_budget')
    if not requested:
        if settings.bbo_first_batch_diagnostic:
            raise ValueError('BBO 首批对照要求达到候选分片门槛')
        return None
    queued = time.perf_counter()
    ownership.enter_context(heavy_production_slot(settings))
    sink._production_shard_admission['heavy_queue_wait_seconds'] = time.perf_counter()-queued
    admission_started = time.perf_counter()
    shard_memory_bytes = settings.shard_memory_bytes()
    lease = None
    with settings.ledger.child_admission() as admission:
        if admission is not None:
            while True:
                expired = time.perf_counter()-admission_started >= settings.admission_wait_seconds
                lease = settings.ledger.acquire(requested, shard_memory_bytes,
                    label=f"pair-shards:{context.date}/{context.code}", allow_fewer=True,
                    admission_token=admission,
                    headroom_bytes=scope_memory_headroom(reserve_bytes=settings.memory_reserve_mib*1024**2))
                if lease is not None and (lease.slots == requested or expired):
                    break
                if lease is not None:
                    lease.release()
                    lease = None
                if expired:
                    break
                time.sleep(.05)
    sink._production_shard_admission['wait_seconds'] = time.perf_counter()-admission_started
    if lease is None:
        if bounded_bbo_required:
            raise ValueError('超大 BBO 完整侧匹配需要至少两个已准入子进程；请等待共享资源释放后续跑')
        return None
    if lease.slots < 2:
        lease.release()
        if bounded_bbo_required:
            raise ValueError('超大 BBO 完整侧匹配需要至少两个已准入子进程；请等待共享资源释放后续跑')
        return None
    global _FORK_INPUT
    if _FORK_INPUT is not None:
        lease.release()
        raise RuntimeError('production pair fork input is already active')
    try:
        original_plan = sink.plan
        serial_plan, parallel_plan = split_production_plan(original_plan, sink._bbo_collectors)
        side_partitioned_bbo = bounded_bbo_required
        if side_partitioned_bbo:
            serial_plan = replace(serial_plan, bbo_specs=())
            parallel_plan = replace(parallel_plan, bbo_specs=())
        serial_sink = PairReducerSink(serial_plan, response_execution_mode='optimized')
        serial_sink.bind_context(context)
        # 完整指纹会使主扫描取消列投影；赢家身份须保留同一列集。
        projected_columns = (None if kwargs.get('compute_logical_fingerprint', True)
            or kwargs['execution'].create_parquet_sink else kwargs.get('projected_columns'))
        child_kwargs = dict(kwargs, prepared_inputs=prepared, compute_logical_fingerprint=False,
            collect_replacement_order_ids=False, projected_columns=projected_columns,
            execution=replace(kwargs['execution'], create_parquet_sink=False, persist_full_pairs=False))
        shared = dict(lifecycle=lifecycle, prestate=prestate, context=context, plan=parallel_plan,
            kwargs=child_kwargs, shards=lease.slots,
            bbo_specs=original_plan.bbo_specs if side_partitioned_bbo else (),
            bbo_native_build_manifest=settings.bbo_native_build_manifest,
            bbo_diagnostic_backend=settings.bbo_diagnostic_backend,
            bbo_first_batch_diagnostic=settings.bbo_first_batch_diagnostic,
            bbo_diagnostic_rows=settings.bbo_diagnostic_rows,
            bbo_diagnostic_replacements=settings.bbo_diagnostic_replacements,
            bbo_diagnostic_batch_count=settings.bbo_diagnostic_batch_count,
            bbo_diagnostic_cancel_start_percent=settings.bbo_diagnostic_cancel_start_percent,
            bbo_action_coverage=settings.bbo_action_coverage,
            shard_cuts=contiguous_workload_cuts(workload, lease.slots),
            enable_adaptive_response_prelookup=sink.enable_adaptive_response_prelookup)
        if side_partitioned_bbo and settings.bbo_shared_sparse_assignment:
            from .formal_calibration_assignment_native import current_calibration_assignment
            assignment = current_calibration_assignment()
            if assignment is None or not assignment.shared_f40:
                raise ValueError('BBO 共用稀疏指派需要 F40 原生构建')
            shared['bbo_shared_assignment'] = assignment.identity
        if side_partitioned_bbo and settings.bbo_checkpoint_root and not settings.bbo_first_batch_diagnostic:
            from .formal_bbo_checkpoint import source_identity
            shared.update(bbo_checkpoint_root=settings.bbo_checkpoint_root,
                bbo_checkpoint_scratch=settings.bbo_checkpoint_scratch,
                bbo_checkpoint_identity=source_identity(shared,settings.bbo_checkpoint_contract))
        _freeze_input(shared)
    except BaseException:
        lease.release()
        raise
    sink._production_shard_admission.update(status='parallel', reason='admitted', granted_shards=lease.slots)
    _FORK_INPUT = shared
    started = time.perf_counter()
    local, transformed, errors, records, shard_stats = {}, {}, {}, [], []
    children_details = []
    phases = {}
    wait_seconds = merge_seconds = 0.0
    side_results, side_records = {}, []
    try:
        with lease, ProcessPoolExecutor(max_workers=lease.slots, mp_context=mp.get_context('fork'),
                initializer=_initialize_production_shard) as pool:
            if settings.bbo_first_batch_diagnostic:
                from .formal_bbo_side_execution import BboBatchDiagnostic
                tasks = [(0, 0), (0, 1)]
                if settings.bbo_diagnostic_target is not None:
                    quote, side = settings.bbo_diagnostic_target.split('-')
                    logic = 'best_quote_response_' + quote + '_bbo'
                    specs = [i for i, spec in enumerate(shared['bbo_specs'])
                             if spec.params.registered_logic == logic]
                    if len(specs) != 1:
                        raise ValueError('BBO 首批诊断要求注册唯一的目标规格')
                    tasks = [(specs[0], 0 if side == 'buy' else 1)]
                diagnostics = [pool.submit(_run_bbo_side, task).result() for task in tasks]
                if not all(row.get('diagnostic') for row in diagnostics):
                    raise ValueError('BBO 首批诊断未获得所请求侧的完整对照')
                raise BboBatchDiagnostic(dict(partitions=diagnostics, factor_production_accepted=False))
            futures = [pool.submit(_run_shard, index) for index in range(lease.slots)]
            serial_started = time.perf_counter()
            value = _produce_pair_candidate_source(lifecycle, prestate,
                pair_candidate_sinks=(serial_sink,), **dict(kwargs, prepared_inputs=prepared))
            serial_seconds = time.perf_counter()-serial_started
            for index in range(lease.slots):
                wait_started = time.perf_counter()
                row = futures[index].result()
                wait_seconds += time.perf_counter()-wait_started
                merge_started = time.perf_counter()
                futures[index] = None
                if row['index'] != index:
                    raise ValueError('production shard inventory differs from canonical order')
                merge_local_frames(local, row['local_best'])
                merge_local_frames(transformed, row['transformed_local_best'])
                for key, error in row['transform_errors'].items():
                    errors.setdefault(key, error)
                for spec in parallel_plan.bbo_specs:
                    sink._bbo_collectors[spec].merge_graph(row['graphs'][spec.identity])
                shard_stats.append(row['stats'])
                children_details.append(row['details'])
                for name, seconds in row['stream'].get('phase_seconds', {}).items():
                    phases[name] = phases.get(name, 0.)+seconds
                records.append({name:row[name] for name in ('index', 'pid', 'wall_seconds', 'cpu_seconds',
                    'arrow_cpu_threads', 'arrow_io_threads')})
                del row
                merge_seconds += time.perf_counter()-merge_started
            if side_partitioned_bbo:
                from .formal_bbo_side_execution import merge_bbo_sides
                bbo_specs = original_plan.bbo_specs
                specifications_per_wave = lease.slots // 2 if settings.bbo_parallel_specifications else 1
                for specification, sides in _bbo_specification_results(pool, len(bbo_specs), specifications_per_wave):
                    spec = bbo_specs[specification]
                    if sum(row['stats'].candidate_row_count for row in sides) != value.stats.candidate_row_count:
                        raise ValueError('BBO 买卖侧分区改变候选计数')
                    side_results[spec.identity] = merge_bbo_sides(sides)
                    side_records.extend({name:row[name] for name in ('specification', 'side', 'pid',
                        'wall_seconds', 'cpu_seconds', 'matching_seconds', 'response_seconds',
                        'graph_edges', 'traversal', 'native_graph_identity','transferred_graph_edges')}
                        | {key:row[key] for key in ('checkpoint_reused','checkpoint_key','historical_cost',
                                                   'shared_sparse_assignment','component_csr_measurements') if key in row}
                        for row in sides)
    finally:
        _FORK_INPUT = None
    # Original serial summary remains authoritative; the independent partitions
    # must cover exactly the same candidates and every scientific gate count.
    invariant_counts = [field.name for field in fields(value.stats) if field.name.endswith('_count')
        and field.name not in {'order_count', 'valid_cancel_count', 'batch_count', 'max_raw_pair_count'}]
    for name in invariant_counts:
        if sum(getattr(stats, name) for stats in shard_stats) != getattr(value.stats, name):
            raise ValueError(f'production pair shards changed {name}')
    if errors:
        # 因子异常会停止后续批次；局部赢家不能重建原批边界上的部分结果。
        local.clear()
        transformed.clear()
        sink._bbo_collectors.clear()
        del value, serial_sink
        admission = dict(sink._production_shard_admission, status='serial',
            reason='transform_error_canonical_replay', attempted_shards=lease.slots)
        canonical = PairReducerSink(original_plan, response_execution_mode=sink.response_execution_mode,
            capture_exactness_evidence=sink.capture_exactness_evidence,
            enable_adaptive_response_prelookup=sink.enable_adaptive_response_prelookup)
        canonical._production_shard_admission = admission
        canonical.bind_context(context)
        attempted_seconds = time.perf_counter()-started
        replay_started = time.perf_counter()
        value = _produce_pair_candidate_source(lifecycle, prestate,
            pair_candidate_sinks=(canonical,), **dict(kwargs, prepared_inputs=prepared))
        details = dict(canonical.result.telemetry_details,
            production_pair_attempted_shards=lease.slots,
            production_pair_attempted_wall_seconds=attempted_seconds,
            production_pair_replay_seconds=time.perf_counter()-replay_started,
            production_pair_child_cpu_seconds=sum(row['cpu_seconds'] for row in records),
            production_pair_shard_records=records)
        value._pair_reduction_result = sink.result = replace(canonical.result, telemetry_details=details)
        sink._production_shard_admission = admission
        value._stream_telemetry = dict(value.stream_telemetry, parallel_phase_worker_seconds=phases)
        return value
    serial_result = value._pair_reduction_result
    matching_started = time.perf_counter()
    bbo = dict(serial_result.bbo_results)
    bbo.update(side_results)
    bbo.update({spec.identity:sink._bbo_collectors[spec].finish() for spec in parallel_plan.bbo_specs})
    matching_seconds = time.perf_counter()-matching_started
    details = dict(serial_result.telemetry_details)
    details['production_pair_admission'] = dict(sink._production_shard_admission)
    details['response_plan'] = dict(original_plan.response_plan.manifest)
    details.update(production_pair_shards=lease.slots, production_pair_estimated_candidates=estimated,
        production_pair_serial_seconds=serial_seconds, production_pair_wall_seconds=time.perf_counter()-started,
        production_pair_reserved_bytes=lease.memory_bytes, production_pair_requested_shards=requested,
        production_pair_memory_per_shard_bytes=shard_memory_bytes,
        production_pair_cancel_cuts=shared['shard_cuts'],
        production_pair_shard_estimated_candidates=[int(np.sum(workload[start:stop], dtype=np.int64))
            for start,stop in zip(shared['shard_cuts'],shared['shard_cuts'][1:])],
        production_pair_wait_seconds=wait_seconds, production_pair_merge_seconds=merge_seconds,
        production_pair_matching_seconds=matching_seconds,
        production_pair_child_cpu_seconds=sum(row['cpu_seconds'] for row in (*records, *side_records)),
        production_pair_shard_records=records, production_pair_serial_bbo_specs=len(serial_plan.bbo_specs))
    if side_partitioned_bbo:
        details['production_pair_bbo_side_records'] = side_records
        details['production_pair_bbo_side_cpu_seconds'] = sum(row['cpu_seconds'] for row in side_records)
        details['production_pair_bbo_max_scheduled_tasks'] = 2 * min(specifications_per_wave, len(bbo_specs))
    for name in ('special_gap_audited_rows', 'special_positive_gap_edges'):
        values = [row.get(name) for row in children_details]
        details[name] = sum(values) if all(value is not None for value in values) else None
    details['signature_metrics_shards'] = [row.get('signatures', {}) for row in children_details]
    details['response_execution_shards'] = children_details
    if sink.capture_exactness_evidence:
        winners = {_transform_label(spec):_response_winner_exactness_evidence(transformed[spec.identity])
            for spec in original_plan.transform_specs if _is_response_logic(spec.base_logic)}
        details['response_winner_exactness_evidence'] = winners
        details['response_winner_exactness_sha256'] = identities_sha256(winners)
    merged = replace(serial_result, local_best=local, transformed_local_best=transformed,
        transform_errors=errors, bbo_results=bbo, telemetry_counts=original_plan.telemetry_counts,
        telemetry_details=details)
    value._pair_reduction_result = sink.result = merged
    telemetry = dict(value.stream_telemetry)
    telemetry['production_pair_shards'] = {name:value for name, value in details.items() if name.startswith('production_pair_')}
    telemetry['parallel_phase_worker_seconds'] = phases
    value._stream_telemetry = telemetry
    return value
