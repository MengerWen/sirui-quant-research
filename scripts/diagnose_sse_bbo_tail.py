"""记录真实首批调用粒度，并在有界事件网格中回放原范围内核。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import fields, replace
import cProfile
import hashlib
import importlib.util
import json
from pathlib import Path
import pstats
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path.cwd() / 'scripts'))
import _bootstrap
sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np
import recover_sse_bbo_exclusive as exclusive
from algobench import formal_bbo_side_execution as sides
from algobench.durable_control import durable_json
from algobench.formal_worker_memory import _resident_bytes
from sse_bbo_grid import BboTimeGrid


class BatchCaptured(BaseException):
    pass


def range_prefix(starts, stops, events, *, maximum_visits, maximum_events):
    """只取连续前缀，保持原调用的来源序号偏移。"""
    if maximum_visits < 1 or maximum_events < 1 or np.any(stops < starts):
        raise ValueError('真实范围切片边界非法')
    seen, count, end, final_stop = set(), 0, 0, None
    for index, (start, stop, event) in enumerate(zip(starts, stops, events)):
        if stop > start and int(event) not in seen and len(seen) == maximum_events:
            break
        if stop > start:
            seen.add(int(event))
        take = min(int(stop - start), maximum_visits - count)
        count += take
        end = index + 1
        final_stop = int(start) + take
        if count == maximum_visits:
            break
    if not count:
        return None
    selected_stops = stops[:end].copy()
    selected_stops[-1] = final_stop
    return starts[:end], selected_stops, np.unique(events[:end][selected_stops > starts[:end]]), count


class RangeCapture:
    supports_range_index = True
    prefer_direct_ranges = False
    count = source_count = indexed_nodes_visited = indexed_candidates_evaluated = 0

    def __init__(self, maximum_visits=2_000_000, maximum_events=64):
        self.maximum_visits, self.maximum_events = maximum_visits, maximum_events
        self.calls, self.samples = [], {}

    def retained_bytes(self):
        return 0

    def append_ranges(self, *args, **kwargs):
        return self.append_event_ranges(*args, **kwargs, _route='direct')

    def append_event_ranges(self, starts, stops, events, kernels, values, sources,
                            prepared, *, _route='event', **options):
        lengths = stops - starts
        visits = int(lengths.sum())
        active = lengths > 0
        _, event_ranges = np.unique(events[active], return_counts=True)
        row = dict(route=_route, ranges=len(starts), nonempty_ranges=int(active.sum()),
            events=len(event_ranges), visits=visits, source_offset=self.source_count,
            maximum_ranges_per_event=int(event_ranges.max(initial=0)))
        self.calls.append(row)
        if visits:
            candidate = (starts, stops, events, kernels, values, sources, prepared, options,
                self.source_count)
            self.samples.setdefault('first', candidate)
            if visits > self.samples.get('largest_visits', -1):
                self.samples['largest'], self.samples['largest_visits'] = candidate, visits
            self.samples['last'] = candidate
        self.source_count += visits

    def append_indexed_event_ranges(self, *args, **kwargs):
        raise ValueError('本次诊断预期的零索引命中不成立，须单独核对真实分支')


def replay_call(call, source, collector, *, maximum_visits, maximum_events, maximum_grid_bytes):
    starts, stops, events, kernels, values, sources, prepared, options, offset = call
    prefix = range_prefix(starts, stops, events, maximum_visits=min(maximum_visits, 750_000),
        maximum_events=maximum_events)
    if prefix is None:
        raise ValueError('真实范围切片没有响应访问')
    starts, stops, selected, visits = prefix
    size = len(starts)
    mapped = np.searchsorted(selected, events[:size])
    inputs = source['kwargs']['prepared_inputs']
    # 先只构造轴，按实际局部单元数准入后才分配数值网格。
    def allocate(name, dtype, count, zero=False):
        if count * 28 > maximum_grid_bytes:
            raise MemoryError('真实事件切片的网格超过诊断预算')
        return np.zeros(count, dtype=dtype) if zero else np.empty(count, dtype=dtype)
    def new_grid(workers):
        return BboTimeGrid(inputs.orders, inputs.cancels, collector.ts[selected],
            collector.seq[selected], collector.bid_changed[selected], own=collector.own, side=1,
            max_wall_seconds=source['kwargs']['max_wall_seconds'],
            native_manifest=source.get('bbo_native_build_manifest'),
            event_workers=workers, allocate=allocate)
    while True:
        try:
            axis_probe = new_grid(1)
            del axis_probe
            break
        except MemoryError:
            if maximum_events == 1:
                raise
            maximum_events = max(1, maximum_events // 2)
            starts, stops, selected, visits = range_prefix(call[0], call[1], call[2],
                maximum_visits=min(maximum_visits, 750_000), maximum_events=maximum_events)
            size = len(starts)
            mapped = np.searchsorted(selected, call[2][:size])
    reference = sides.NativeBboEdgeAccumulator(source['bbo_native_build_manifest'])
    reference.source_count = offset
    reference.append_event_ranges(starts, stops, mapped, kernels[:size], values, sources,
        prepared, **options)
    order = np.argsort(reference.data[8, :reference.count], kind='stable')
    expected_data, expected_bits = reference.data[:, order], reference.scores[order].view(np.uint64)
    measurements = []
    for repeat, workers in enumerate((1, 1, 16)):
        grid = new_grid(workers)
        grid.source_count = offset
        started, cpu = time.perf_counter(), time.process_time()
        lease = (source['resource_ledger'].acquire(workers - 1, (workers - 1) * 768 * 1024**2,
            label='bounded-bbo-real-range') if workers > 1 else nullcontext())
        if lease is None:
            raise MemoryError('真实范围回放超过父任务共享资源账本')
        with lease:
            grid.append_event_ranges(starts, stops, mapped, kernels[:size], values, sources,
                prepared, **options)
        wall, cpu = time.perf_counter() - started, time.process_time() - cpu
        graph = grid._complete_graph()
        np.testing.assert_array_equal(graph.data, expected_data)
        np.testing.assert_array_equal(graph.scores.view(np.uint64), expected_bits)
        assert graph.source_count == reference.source_count
        measurements.append(dict(workers=workers, actual_workers=grid.event_workers, cold=repeat == 0,
            wall_seconds=wall, cpu_seconds=cpu, effective_cores=cpu / wall,
            visits=visits, events=len(selected), ranges=size, graph_edges=grid.count,
            grid_bytes=grid.cells * 28, source_offset=offset,
            nine_fields_and_weight_bits_equal=True, original_call_complete=size == len(events)
                and np.array_equal(stops, call[1])))
        del grid
    return measurements


def profile_rows(profile):
    rows = [dict(file=key[0], line=key[1], function=key[2], calls=value[1],
        self_seconds=value[2], cumulative_seconds=value[3])
        for key, value in pstats.Stats(profile).stats.items()]
    return dict(self_time=sorted(rows, key=lambda x:x['self_seconds'], reverse=True)[:40],
        cumulative_time=sorted(rows, key=lambda x:x['cumulative_seconds'], reverse=True)[:40])


def save_fixture(source, collector, capture, path):
    prepared = capture.samples['first'][6]
    axes = source['kwargs']['prepared_inputs']
    arrays = {'prepared__' + name:np.asarray(value) for name, value in prepared.items()}
    for name in ('ts', 'seq', 'bid', 'ask', 'bid_changed', 'delta', 'strength'):
        arrays['event__' + name] = np.asarray(getattr(collector, name))
    for name in ('order_id', 'submit_ts_ns', 'submit_seq', 'side_code'):
        arrays['order__' + name] = np.asarray(getattr(axes.orders, name))
    for name in ('cancel_ts_ns', 'cancel_seq'):
        arrays['cancel__' + name] = np.asarray(getattr(axes.cancels, name))
    if any(value.dtype.hasobject for value in arrays.values()):
        raise TypeError('派生响应夹具只接受有类型的数值数组')
    if sum(value.nbytes for value in arrays.values()) > 512 * 1024**2:
        raise MemoryError('派生首批夹具超过512MiB原数组预算')
    if path.exists() or path.with_suffix('.json').exists():
        raise ValueError('派生首批夹具已存在，拒绝覆盖')
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(path, **arrays)
    if path.stat().st_size > 128 * 1024**2:
        raise MemoryError('派生首批夹具超过128MiB压缩载荷预算')
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    metadata = dict(schema_version='sse-bbo-derived-first-batch-v1', payload=str(path),
        payload_sha256=digest, payload_bytes=path.stat().st_size,
        array_bytes=sum(value.nbytes for value in arrays.values()),
        source_identity=source['bbo_checkpoint_identity'],
        diagnostic_selection=source.get('diagnostic_selection'),
        max_wall_seconds=source['kwargs']['max_wall_seconds'],
        native_manifest=source['bbo_native_build_manifest'], own=collector.own,
        params={name:getattr(collector.params, name) for name in
            ('registered_logic', 'p', 'theta_wall_seconds', 'theta_events', 'lambda42')},
        expected=dict(source_count=capture.source_count, positive_count=collector.positive_count,
            rejected_count=collector.rejected_count, traversal=dict(collector.traversal_diagnostics),
            best_sha256=hashlib.sha256(collector.best.tobytes()).hexdigest()),
        arrays={name:dict(shape=list(value.shape), dtype=value.dtype.str,
            sha256=hashlib.sha256(np.ascontiguousarray(value).tobytes()).hexdigest())
            for name, value in arrays.items()},
        contents='派生候选分数、响应幅度与窗口、BBO状态轴、订单生命周期轴；无原始三表')
    durable_json(path.with_suffix('.json'), metadata)
    return metadata


def load_fixture(path):
    from algobench.formal_bbo_matching import BboResponseCollector, BboResponseInputs
    meta = json.loads(path.read_bytes())
    payload = Path(meta['payload'])
    with payload.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != meta['payload_sha256']:
            raise ValueError('派生首批夹具原字节不符')
    with np.load(payload, allow_pickle=False) as archive:
        arrays = {name:archive[name] for name in archive.files}
    if set(arrays) != set(meta['arrays']):
        raise ValueError('派生首批夹具数组集合不符')
    for name, value in arrays.items():
        row = meta['arrays'][name]
        if (list(value.shape) != row['shape'] or value.dtype.str != row['dtype']
                or hashlib.sha256(value.tobytes()).hexdigest() != row['sha256']):
            raise ValueError('派生首批夹具数组身份不符：' + name)
    inputs = BboResponseInputs.__new__(BboResponseInputs)
    inputs.clear_batch()
    for name in ('ts', 'seq', 'bid', 'ask', 'bid_changed', 'delta', 'strength'):
        setattr(inputs, name, arrays['event__' + name])
    inputs.seq_monotonic = bool(np.all(inputs.seq[1:] >= inputs.seq[:-1]))
    inputs.window_features = None
    inputs.changed_axes = {flag:np.flatnonzero(inputs.bid_changed == flag) for flag in (False, True)}
    inputs.direction_axes = {(flag, positive):np.flatnonzero(
        (inputs.bid_changed == flag) & ((inputs.delta > 0) == positive))
        for flag in (False, True) for positive in (False, True)}
    collector = BboResponseCollector.__new__(BboResponseCollector)
    collector.inputs, collector.params = inputs, SimpleNamespace(**meta['params'])
    collector.own, collector.penalty = meta['own'], float(meta['params']['lambda42'])
    collector.support_only, collector.general_range_index = False, True
    collector.best = np.zeros((2, len(inputs.ts)))
    collector.positive_count = collector.rejected_count = 0
    collector.traversal_diagnostics = {name:0 for name in meta['expected']['traversal']}
    for name in ('ts', 'seq', 'bid', 'ask', 'bid_changed', 'delta', 'strength'):
        setattr(collector, name, getattr(inputs, name))
    orders = SimpleNamespace(**{name.split('__', 1)[1]:value
        for name, value in arrays.items() if name.startswith('order__')})
    cancels = SimpleNamespace(**{name.split('__', 1)[1]:value
        for name, value in arrays.items() if name.startswith('cancel__')})
    prepared = {name.split('__', 1)[1]:value
        for name, value in arrays.items() if name.startswith('prepared__')}
    return meta, collector, orders, cancels, prepared


def graph_digest(grid):
    if hasattr(grid,'flush'):
        grid.flush()
    digest = hashlib.sha256()
    for begin in range(0, grid.cells, 1_000_000):
        end = min(begin + 1_000_000, grid.cells)
        selected = np.flatnonzero(grid.scores[begin:end] > 0) + begin
        digest.update(np.array([begin,len(selected)],np.int64).tobytes())
        digest.update(selected.tobytes())
        for name in ('scores', 'times', 'sequences', 'cancels', 'ordinals'):
            digest.update(getattr(grid, name)[selected].tobytes())
    return digest.hexdigest()


def assess_replay(actual, expected, *, fixture_sha256, graph_edges, graph_sha256,
                  reference, wall_seconds, maximum_seconds=None):
    """逻辑计数、支持和完整获胜图共同判定；访问路线只作性能观测。"""
    mismatches = [name for name in ('source_count', 'positive_count', 'rejected_count',
        'best_sha256') if actual.get(name) != expected[name]]
    if reference is not None:
        observed = dict(fixture_sha256=fixture_sha256, graph_edges=graph_edges,
            graph_sha256=graph_sha256)
        mismatches.extend(name for name, value in observed.items() if value != reference.get(name))
    return dict(correctness_passed=False if mismatches else (True if reference is not None else None),
        logical_counts_and_support_equal=not any(name in mismatches for name in
            ('source_count', 'positive_count', 'rejected_count', 'best_sha256')),
        complete_graph_reference_checked=reference is not None, mismatches=mismatches,
        performance_passed=None if maximum_seconds is None else wall_seconds <= maximum_seconds,
        maximum_seconds=maximum_seconds)


def replay_fixture(args):
    command_started, command_cpu = time.perf_counter(), time.process_time()
    production=exclusive.production
    production.revision('154e2b8fa949deb7b25ce78373b2e8dfc1c05ce6')
    for name in (Path(__file__).name,'sse_bbo_grid.py','sse_bbo_grid_exec.py','sse_bbo_windows.py'):
        raw=subprocess.check_output(['git','show',args.helper_revision+':scripts/'+name],cwd=production.ROOT)
        if hashlib.sha256(raw).digest()!=hashlib.sha256(Path(__file__).with_name(name).read_bytes()).digest():
            raise ValueError('首批回放操作源码与已发布 Git 对象不符：'+name)
    meta, collector, orders, cancels, prepared = load_fixture(args.fixture)
    if args.control.exists():
        raise ValueError('真实首批回放控制目录已存在')
    args.control.mkdir(parents=True)
    grid_type=BboTimeGrid
    if args.grid_revision:
        path=Path(__file__).parent.parent/args.grid_revision/'sse_bbo_grid.py'
        raw=subprocess.check_output(['git','show',args.grid_revision+':scripts/sse_bbo_grid.py'],cwd=production.ROOT)
        if hashlib.sha256(raw).digest()!=hashlib.sha256(path.read_bytes()).digest():
            raise ValueError('基准网格源码与已发布 Git 对象不符')
        name='sse_bbo_grid_reference_'+args.grid_revision
        spec=importlib.util.spec_from_file_location(name,path)
        module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module)
        grid_type=module.BboTimeGrid
    from sse_bbo_grid_exec import MemfdStore
    store=MemfdStore()
    engine_options=({'range_engine':args.range_engine}
        if args.grid_revision is None or args.range_engine!='local' else {})
    if args.buffered_events:
        engine_options['buffered_events']=True
        engine_options['event_owner_block']=args.event_owner_block
        engine_options['event_dispatch_batch']=args.event_dispatch_batch
    extra_windows=args.window_workers if args.window_workers>1 else 0
    event_slots=(max(0,args.workers-1) if args.buffered_events else
        (args.workers if args.workers>1 else 0))
    if extra_windows+event_slots+1>16:
        raise ValueError('窗口准备、事件队列与主线程合计超过16核')
    collector._accumulator = grid_type(orders, cancels, collector.ts, collector.seq,
        collector.bid_changed, own=collector.own, side=1,
        max_wall_seconds=meta['max_wall_seconds'], native_manifest=meta['native_manifest'],
        event_workers=args.workers,allocate=store.allocate,**engine_options)
    profile = cProfile.Profile()
    from sse_bbo_windows import bind_parallel_windows
    dispatcher=bind_parallel_windows(collector,args.window_workers,fast_ranges=args.fast_range_counts,
        parallel_dispatch=args.parallel_event_dispatch)
    started, cpu = time.perf_counter(), time.process_time()
    try:
        if args.profile:
            profile.runcall(collector._consume_grouped, prepared)
        else:
            collector._consume_grouped(prepared)
    finally:
        if dispatcher is not None:
            dispatcher.close()
    if hasattr(collector._accumulator,'flush'):
        collector._accumulator.flush()
    wall, cpu = time.perf_counter() - started, time.process_time() - cpu
    grid = collector._accumulator
    actual = dict(source_count=grid.source_count, positive_count=collector.positive_count,
        rejected_count=collector.rejected_count, traversal=dict(collector.traversal_diagnostics),
        best_sha256=hashlib.sha256(collector.best.tobytes()).hexdigest())
    digest = graph_digest(grid)
    reference = json.loads(args.reference_result.read_bytes()) if args.reference_result else None
    verdict = assess_replay(actual, meta['expected'], fixture_sha256=meta['payload_sha256'],
        graph_edges=grid.count, graph_sha256=digest, reference=reference,
        wall_seconds=time.perf_counter() - command_started, maximum_seconds=args.maximum_seconds)
    result = dict(passed=verdict['correctness_passed'] is True, **verdict,
        factor_production_accepted=False, fixture_sha256=meta['payload_sha256'],
        operation_revision=args.helper_revision,grid_revision=args.grid_revision or args.helper_revision,
        grid_storage='memfd',cpu_affinity=sorted(__import__('os').sched_getaffinity(0)),
        workers=args.workers, range_engine=args.range_engine,buffered_events=args.buffered_events,
        event_owner_block=args.event_owner_block,
        event_dispatch_batch=args.event_dispatch_batch,
        parallel_windows=dispatcher.summary() if dispatcher is not None else None,
        wall_seconds=wall, cpu_seconds=cpu, effective_cores=cpu / wall,
        graph_edges=grid.count, graph_sha256=digest, actual=actual,
        preparation_seconds=started-command_started,
        measured_command_seconds=time.perf_counter()-command_started,
        measured_command_cpu_seconds=time.process_time()-command_cpu,
        timing_boundary='版本和夹具核验至完整图摘要；完整进程及持久化成本另见guard',
        resident_bytes=_resident_bytes(), profile=profile_rows(profile) if args.profile else None)
    durable_json(args.control / 'complete.json', result)
    print(json.dumps({name:value for name, value in result.items() if name != 'profile'}), flush=True)
    if verdict['correctness_passed'] is False:
        raise ValueError('真实回放科学结果不符：' + ','.join(verdict['mismatches']))


def diagnostic_args(request, control, hot):
    argv = request['command'][request['command'].index('--') + 3:]
    remove_values = {'--helper-revision', '--expected-bbo-identity', '--specification', '--event-workers',
        '--construction-cpus','--window-workers','--range-engine','--event-owner-block','--event-dispatch-batch'}
    remove_switches = {'--grid-side-only', '--prefault-grid', '--profile-first-bbo-batch',
        '--buffered-events','--parallel-event-dispatch','--fast-range-counts'}
    result, index = [], 0
    while index < len(argv):
        flag = argv[index]
        if flag in remove_values:
            index += 2
        elif flag in remove_switches:
            index += 1
        else:
            result.append(flag)
            index += 1
    for flag, value in (('--control', control), ('--hot', hot), ('--attempt', 'tail-diagnostic')):
        result[result.index(flag) + 1] = str(value)
    return exclusive.production.parser(commands=('stock',)).parse_args(result)


def select_diagnostic_cancels(source, fraction, count):
    """按原撤单轴选连续有界片段，新单和事件前后文保持完整。"""
    if not 0 <= fraction < 1 or not 1 <= count <= 4096:
        raise ValueError('诊断撤单分层参数非法')
    prepared=source['kwargs']['prepared_inputs']
    cancels=prepared.cancels
    axis=np.flatnonzero(prepared.orders.side_code[cancels.cancel_old_position]==-1)
    if not len(axis):
        raise ValueError('诊断来源没有卖侧撤单')
    begin=min(int(len(axis)*fraction),max(0,len(axis)-count))
    selected=axis[begin:begin+count]
    subset=replace(cancels,**{field.name:getattr(cancels,field.name)[selected] for field in fields(cancels)})
    selection=dict(axis='original_sell_cancel_order',fraction=fraction,begin=begin,count=len(selected),
        total=len(axis),original_positions_sha256=hashlib.sha256(selected.tobytes()).hexdigest(),
        full_replacement_and_event_context=True,production_side_accepted=False)
    return dict(source,kwargs=dict(source['kwargs'],prepared_inputs=replace(prepared,cancels=subset)),
        diagnostic_selection=selection)


def non_bbo_identity(result):
    from algobench.formal_bbo_checkpoint import identity_value
    value={name:getattr(result,name) for name in ('local_best','split_groups','merge_groups',
        'burst_evidence','transformed_local_best','telemetry_counts')}
    value['transform_errors']={key:(type(error).__name__,str(error))
        for key,error in result.transform_errors.items()}
    return {name:hashlib.sha256(json.dumps(identity_value(item),sort_keys=True,
        separators=(',',':'),allow_nan=False).encode()).hexdigest() for name,item in value.items()}


def non_bbo_measurement(value,mode,wall,cpu):
    counts={field.name:int(getattr(value.stats,field.name)) for field in fields(value.stats)
        if field.name.endswith('_count') and field.name not in ('batch_count','max_raw_pair_count')}
    return dict(mode=mode,wall_seconds=wall,cpu_seconds=cpu,effective_cores=cpu/wall,
        scientific_counts=counts,scientific_identity=non_bbo_identity(value._pair_reduction_result),
        stream_telemetry=dict(value.stream_telemetry),resident_bytes=_resident_bytes())


@contextmanager
def local_best_execution(settings):
    from algobench import formal_response_engine as response
    from algobench.formal_pair_native import pair_native_execution
    original=response._ordered_group_local_best_offsets
    def ordered(*args,**kwargs):
        with pair_native_execution(settings):
            return original(*args,**kwargs)
    with patch.object(response,'_ordered_group_local_best_offsets',ordered):
        yield


class InterleavedNonBboSinks:
    """同批只读输入依次送两个完整状态，交替先后次序。"""
    _pair_sink_kind='non_bbo_comparison'

    def __init__(self,sinks,contexts,progress=None):
        if len(sinks)!=2 or len(contexts)!=2:
            raise ValueError('交错比较必须包含两个独立sink及上下文')
        self.sinks,self.contexts=tuple(sinks),tuple(contexts)
        self.batches,self.finishes=[],[]
        self.progress=progress

    def set_telemetry_enabled(self,enabled):
        for sink in self.sinks:sink.set_telemetry_enabled(enabled)

    def begin(self,**kwargs):
        for sink in self.sinks:sink.begin(**kwargs)

    def consume_view(self,view):
        index=len(self.batches)
        order=(0,1) if index%2==0 else (1,0)
        measurements=[]
        for position in order:
            started,cpu=time.perf_counter(),time.process_time()
            with self.contexts[position]():
                self.sinks[position].consume_view(view)
            measurements.append(dict(mode=position,wall_seconds=time.perf_counter()-started,
                cpu_seconds=time.process_time()-cpu))
        resident=_resident_bytes()
        self.batches.append(dict(index=index,rows=view.num_rows,order=list(order),measurements=measurements,
            resident_bytes=resident))
        if self.progress is not None:self.progress(self.batches)
        if resident is None:
            raise MemoryError('交错非BBO无法观测实际驻留内存')
        if resident>38*1024**3:
            raise MemoryError('交错非BBO状态未给40GiB guard留下2GiB余量')

    def finish(self,**kwargs):
        for sink in self.sinks:
            started=time.perf_counter()
            sink.finish(**kwargs)
            self.finishes.append(time.perf_counter()-started)
        return self.sinks[0].result

    def abort(self,error):
        for sink in self.sinks:sink.abort(error)

    def retained_bytes(self):
        return sum(sink.retained_bytes() for sink in self.sinks)


def compare_non_bbo_interleaved(source,control,plan,kwargs,execution,native,selection,census):
    from algobench.formal_pair_reducers import PairReducerSink
    from algobench.formal_engine import _produce_pair_candidate_source
    from algobench.formal_f40_execution import f40_execution
    from algobench.formal_pair_native import PairNativeExecution,pair_native_execution
    from algobench.formal_worker_memory import reclaim_worker_memory
    started,cpu=time.perf_counter(),time.process_time()
    sinks=[]
    with pair_native_execution(PairNativeExecution()),f40_execution(execution):
        for _ in range(2):
            sink=PairReducerSink(plan,response_execution_mode='optimized',capture_exactness_evidence=True,
                enable_adaptive_response_prelookup=True)
            sink.bind_context(source['context'])
            sinks.append(sink)
    if _resident_bytes()>34*1024**3:
        raise MemoryError('交错非BBO绑定未给40GiB guard留下6GiB扫描余量')
    composite=InterleavedNonBboSinks(sinks,(nullcontext,lambda:local_best_execution(native)),
        progress=lambda batches:durable_json(control/'non-bbo-interleaved-progress.json',dict(batches=batches)))
    bound,bound_cpu=time.perf_counter(),time.process_time()
    with pair_native_execution(PairNativeExecution()),f40_execution(execution):
        value=_produce_pair_candidate_source(source['lifecycle'],source['prestate'],
            pair_candidate_sinks=(composite,),**kwargs)
    wall,cpu=time.perf_counter()-started,time.process_time()-cpu
    stream_cpu=time.process_time()-bound_cpu
    identities=[non_bbo_identity(sink.result) for sink in sinks]
    passed=identities[0]==identities[1]
    row=non_bbo_measurement(value,'interleaved',wall,cpu)
    row.update(passed=passed,factor_production_accepted=False,source_identity=source['bbo_checkpoint_identity'],
        diagnostic_selection=selection,full_workload_census=census,binding_seconds=bound-started,
        stream_seconds=wall-(bound-started),stream_cpu_seconds=stream_cpu,
        batches=composite.batches,finishes_seconds=composite.finishes,scientific_identities=identities,
        timing_boundary='one canonical producer plus two complete independent reducer states; not formal runtime',
        f40_or_bbo_checkpoints_written=False,raw_three_tables_persisted=False)
    durable_json(control/'non-bbo-interleaved.json',row)
    print(json.dumps({k:row[k] for k in ('passed','wall_seconds','cpu_seconds','binding_seconds','stream_seconds','batches')}),flush=True)
    del value,sink,sinks,composite
    reclaim_worker_memory()
    if not passed:
        raise ValueError('交错非BBO完整科学身份不同')


def compare_non_bbo(source, control, fraction, count, batch_rows, *, profile_reference=False,
                    native_local=False,interleaved=False):
    if not 1<=batch_rows<=1_000_000:
        raise ValueError('非BBO诊断批次须在1至1000000行之间')
    from dataclasses import fields
    from algobench.formal_engine import _produce_pair_candidate_source
    from algobench.formal_pair_reducers import PairReducerSink
    from algobench.formal_pairing import PairCandidateBatchConfig
    from algobench.formal_pair_native import PairNativeExecution,pair_native_execution,NativePairLibrary
    from algobench.formal_f40_execution import current_f40_execution,f40_execution
    from algobench.formal_parallel_production_pairs import candidate_pair_workload
    from algobench.formal_worker_memory import reclaim_worker_memory
    reclaim_worker_memory()
    if _resident_bytes()>34*1024**3:
        raise MemoryError('非BBO诊断来源未给40GiB guard留下6GiB工作区')
    prepared=source['kwargs']['prepared_inputs']
    workload=candidate_pair_workload(prepared,source['kwargs']['max_wall_seconds'])
    sell=prepared.orders.side_code[prepared.cancels.cancel_old_position]==-1
    census=dict(cancels=len(workload),sell_cancels=int(sell.sum()),
        temporal_window_pair_upper_bound=int(workload.sum()),
        sell_temporal_window_pair_upper_bound=int(workload[sell].sum()),
        sell_cancel_workload_quantiles=dict(zip(('0','50','90','99','100'),
            map(float,np.percentile(workload[sell],[0,50,90,99,100])))))
    axis=np.flatnonzero(sell)
    cuts=np.linspace(0,len(axis),17,dtype=np.int64)
    census['sell_axis_blocks']=[dict(begin=int(begin),end=int(end),
        temporal_window_pair_upper_bound=int(workload[axis[begin:end]].sum()))
        for begin,end in zip(cuts[:-1],cuts[1:])]
    durable_json(control/'non-bbo-workload-census.json',census)
    selected=select_diagnostic_cancels(source,fraction,count)
    plan=replace(source['bbo_specs_plan'],bbo_specs=())
    kwargs=dict(selected['kwargs'])
    kwargs['batch_config']=replace(kwargs.get('batch_config') or PairCandidateBatchConfig(),
        max_pairs_per_batch=batch_rows)
    execution=replace(current_f40_execution(),cache_root=None,reuse_roots=(),cache_entries={},
        cache_index_path=None,reference_root=None,matching_memo=None,require_matching_cache=False,
        candidate_spool_root=None)
    native=PairNativeExecution(enabled=True,
        build_manifest=str(source['bbo_native_build_manifest']),production_algorithms=True,
        maximum_workspace_bytes=1024**3,ledger=source.get('resource_ledger'))
    if interleaved:
        if not native_local or profile_reference:
            raise ValueError('交错比较只支持局部原生和无profile的计时')
        return compare_non_bbo_interleaved(source,control,plan,kwargs,execution,native,
            selected['diagnostic_selection'],census)
    modes=(('reference',PairNativeExecution()),)
    modes+=((('local_native',PairNativeExecution()),) if native_local else (('production_native',native),))
    rows=[]
    for name,settings in modes:
        sink=PairReducerSink(plan,response_execution_mode='optimized',capture_exactness_evidence=True,
            enable_adaptive_response_prelookup=True)
        started,cpu=time.perf_counter(),time.process_time()
        with pair_native_execution(settings),f40_execution(execution):
            sink.bind_context(source['context'])
            with (local_best_execution(native) if name=='local_native' else nullcontext()):
                consume=sink.consume_view
                batches=[]
                def measured_consume(view):
                    batch_started,batch_cpu=time.perf_counter(),time.process_time()
                    try:
                        return consume(view)
                    finally:
                        batches.append(dict(rows=view.num_rows,wall_seconds=time.perf_counter()-batch_started,
                            cpu_seconds=time.process_time()-batch_cpu))
                sink.consume_view=measured_consume
                bound,bound_cpu=time.perf_counter(),time.process_time()
                try:
                    value=_produce_pair_candidate_source(source['lifecycle'],source['prestate'],
                        pair_candidate_sinks=(sink,),**kwargs)
                finally:
                    sink.consume_view=consume
        wall,cpu=time.perf_counter()-started,time.process_time()-cpu
        phases=dict(binding_seconds=bound-started,stream_seconds=wall-(bound-started),
            stream_cpu_seconds=time.process_time()-bound_cpu)
        print(json.dumps(dict(event='non_bbo_mode_measured',mode=name,wall_seconds=wall,cpu_seconds=cpu,
            candidate_rows=int(value.stats.candidate_row_count),**phases)),flush=True)
        identity_started=time.perf_counter()
        row=non_bbo_measurement(value,name,wall,cpu)
        row.update(phases,identity_seconds=time.perf_counter()-identity_started,batches=batches,
            plan_sizes=dict(signatures=len(sink.plan.signatures),locals=len(sink.locals),
                transforms=len(sink.transform_reducers),groups=len(sink.groups),bursts=len(sink.bursts)))
        rows.append(row)
        durable_json(control/('non-bbo-'+name+'.json'),row)
        print(json.dumps({k:v for k,v in row.items() if k not in ('stream_telemetry','scientific_identity')}),flush=True)
        del value,sink,consume,measured_consume
        reclaim_worker_memory()
    passed=all(rows[0]['scientific_counts']==row['scientific_counts']
        and rows[0]['scientific_identity']==row['scientific_identity'] for row in rows[1:])
    if profile_reference:
        sink=PairReducerSink(plan,response_execution_mode='optimized',capture_exactness_evidence=True,
            enable_adaptive_response_prelookup=True)
        profiler=cProfile.Profile()
        with pair_native_execution(PairNativeExecution()),f40_execution(execution):
            sink.bind_context(source['context'])
            value=profiler.runcall(_produce_pair_candidate_source,source['lifecycle'],source['prestate'],
                pair_candidate_sinks=(sink,),**kwargs)
        identity=non_bbo_identity(value._pair_reduction_result)
        equal=identity==rows[0]['scientific_identity']
        durable_json(control/'non-bbo-reference-profile.json',dict(
            scientific_identity_equal=equal,profile=profile_rows(profiler)))
        if not equal:
            raise ValueError('非BBO参考计时插桩改变完整科学结果')
        del value,sink
        reclaim_worker_memory()
    result=dict(passed=passed,factor_production_accepted=False,source_identity=source['bbo_checkpoint_identity'],
        diagnostic_selection=selected['diagnostic_selection'],full_workload_census=census,
        input_batch_limit=batch_rows,rows=rows,native_identity=NativePairLibrary(source['bbo_native_build_manifest']).identity,
        f40_or_bbo_checkpoints_written=False,raw_three_tables_persisted=False)
    durable_json(control/'non-bbo-comparison.json',result)
    if not passed:
        raise ValueError('非BBO有界来源的计数或完整科学结果位型不同')


def run(args):
    production = exclusive.production
    if args.interleave_non_bbo and (not args.compare_non_bbo or not args.non_bbo_native_local or args.profile_non_bbo_reference):
        raise ValueError('交错诊断要求仅局部原生非BBO比较，且不同时做profile')
    if args.compare_non_bbo and (args.capture_fixture or not 1<=args.non_bbo_batch_rows<=1_000_000):
        raise ValueError('非BBO诊断不能同时捕获BBO夹具，且批次须在1至1000000行之间')
    raw = subprocess.check_output(['git', 'show', args.helper_revision + ':scripts/' + Path(__file__).name],
        cwd=production.ROOT)
    if hashlib.sha256(raw).digest() != hashlib.sha256(Path(__file__).read_bytes()).digest():
        raise ValueError('真实块诊断入口与已发布 Git 对象不一致')
    request = json.loads(args.request.read_bytes())
    original = request['command']
    old_control = Path(original[original.index('--control') + 1])
    namespace = diagnostic_args(request, args.control, args.hot)
    production.revision(namespace.expected_revision)
    if namespace.date != ['2026-07-27'] or namespace.code != ['688825']:
        raise ValueError('真实块诊断超出本次授权股票日')
    if args.control.exists():
        raise ValueError('诊断控制根已存在，拒绝覆盖证据')
    args.control.mkdir(parents=True)
    (args.control / 'preflight.json').write_bytes((old_control / 'preflight.json').read_bytes())
    preflight = production.load_preflight(namespace)
    captured = {}
    class CaptureSink(sides.BboSideSink):
        def bind_context(self, context):
            super().bind_context(context)
            collector = next(iter(self._bbo_collectors.values()))
            collector.general_range_index = True
            collector._accumulator = RangeCapture()

        def _consume_response_sources(self, view, scored_arrays, response_arrays):
            collector = next(iter(self._bbo_collectors.values()))
            profile = cProfile.Profile()
            started, cpu = time.perf_counter(), time.process_time()
            profile.runcall(super()._consume_response_sources, view, scored_arrays, response_arrays)
            capture = collector._accumulator
            captured.update(candidate_rows=view.num_rows, preparation_wall_seconds=time.perf_counter() - started,
                preparation_cpu_seconds=time.process_time() - cpu, calls=capture.calls,
                traversal=dict(collector.traversal_diagnostics), profile=profile_rows(profile),
                preparation_excludes_accumulation=True)
            durable_json(args.control / 'call-capture.json', captured)
            if args.capture_fixture:
                fixture = save_fixture(captured_source, collector, capture, args.hot / 'first-batch.npz')
                durable_json(args.control / 'fixture.json', fixture)
                raise BatchCaptured()
            tests = []
            for label in ('first', 'largest', 'last'):
                tests.append(dict(label=label, measurements=replay_call(capture.samples[label],
                    captured_source, collector, maximum_visits=2_000_000, maximum_events=64,
                    maximum_grid_bytes=32 * 1024**2)))
                durable_json(args.control / 'real-range-replay.json', dict(samples=tests,
                    factor_production_accepted=False, resident_bytes=_resident_bytes()))
            raise BatchCaptured()

    def single(*, lifecycle, prestate, context, sink, settings, **kwargs):
        nonlocal captured_source
        captured_source, _ = exclusive.complete_side_source(lifecycle, prestate, context,
            sink.plan, settings, kwargs)
        if captured_source['bbo_checkpoint_identity'] != '52232f4b982a06d570ee479c7799e58b25761c13fe5dfaf4ef42afc78e8bab80':
            raise ValueError('诊断来源身份与冻结生产侧不同')
        if args.compare_non_bbo:
            durable_json(args.control/'non-bbo-source-ready.json',dict(
                preparation_seconds=time.perf_counter()-started,resident_bytes=_resident_bytes(),
                source_identity=captured_source['bbo_checkpoint_identity']))
            captured_source=dict(captured_source,bbo_specs_plan=sink.plan)
            compare_non_bbo(captured_source,args.control,args.cancel_fraction if args.cancel_fraction is not None else 1/3,
                args.cancel_count,args.non_bbo_batch_rows,profile_reference=args.profile_non_bbo_reference,
                native_local=args.non_bbo_native_local,interleaved=args.interleave_non_bbo)
            raise BatchCaptured()
        if args.cancel_fraction is not None:
            captured_source=select_diagnostic_cancels(captured_source,args.cancel_fraction,args.cancel_count)
            durable_json(args.control/'diagnostic-selection.json',captured_source['diagnostic_selection'])
        with patch.object(sides, 'BboSideSink', CaptureSink), patch.object(sides, 'native_graph_accumulator',
                lambda storage, manifest:storage):
            sides.run_bbo_side(captured_source, (1, 1))
        raise RuntimeError('真实首批诊断未达到捕获边界')
    captured_source = None
    started = time.perf_counter()
    with patch.object(exclusive.parallel, 'produce_parallel_production_pairs', single):
        try:
            production.stock_probe(namespace, preflight)
        except BatchCaptured:
            durable_json(args.control / 'complete.json', dict(passed=True,
                factor_production_accepted=False, preparation_and_real_slices_only=True,
                production_revision=namespace.expected_revision, operation_revision=args.helper_revision,
                wall_seconds=time.perf_counter() - started, resident_bytes=_resident_bytes()))
            print(json.dumps(dict(event='sse_tail_diagnostic_complete', control=str(args.control))), flush=True)


def main():
    if sys.argv[1:2] == ['replay']:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('mode', choices=['replay'])
        parser.add_argument('--fixture', type=Path, required=True)
        parser.add_argument('--control', type=Path, required=True)
        parser.add_argument('--workers', type=int, choices=(1, 4, 8, 16), required=True)
        parser.add_argument('--profile', action='store_true')
        parser.add_argument('--parallel-event-dispatch',action='store_true')
        parser.add_argument('--event-dispatch-batch',type=int,default=1,choices=range(1,65))
        parser.add_argument('--helper-revision', required=True)
        parser.add_argument('--grid-revision')
        parser.add_argument('--reference-result', type=Path)
        parser.add_argument('--maximum-seconds', type=float)
        parser.add_argument('--range-engine', choices=('local','direct'), default='local')
        parser.add_argument('--buffered-events', action='store_true')
        parser.add_argument('--event-owner-block', type=int, default=512)
        parser.add_argument('--window-workers', type=int, choices=range(1,16), default=1)
        parser.add_argument('--fast-range-counts', action='store_true')
        return replay_fixture(parser.parse_args())
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('request', 'control', 'hot'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--helper-revision', required=True)
    parser.add_argument('--capture-fixture', action='store_true')
    parser.add_argument('--compare-non-bbo',action='store_true')
    parser.add_argument('--non-bbo-batch-rows',type=int,default=50_000)
    parser.add_argument('--non-bbo-native-local',action='store_true')
    parser.add_argument('--interleave-non-bbo',action='store_true')
    parser.add_argument('--profile-non-bbo-reference',action='store_true')
    parser.add_argument('--cancel-fraction', type=float)
    parser.add_argument('--cancel-count', type=int, default=128)
    run(parser.parse_args())


if __name__ == '__main__':
    main()
