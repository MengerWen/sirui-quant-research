"""记录真实首批调用粒度，并在有界事件网格中回放原范围内核。"""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import cProfile
import hashlib
import json
from pathlib import Path
import pstats
import subprocess
import sys
import time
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
        if int(event) not in seen and len(seen) == maximum_events:
            break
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
    return starts[:end], selected_stops, np.unique(events[:end]), count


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


def diagnostic_args(request, control, hot):
    argv = request['command'][request['command'].index('--') + 3:]
    remove_values = {'--helper-revision', '--expected-bbo-identity', '--specification', '--event-workers'}
    remove_switches = {'--grid-side-only', '--prefault-grid', '--profile-first-bbo-batch'}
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


def run(args):
    production = exclusive.production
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
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('request', 'control', 'hot'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--helper-revision', required=True)
    run(parser.parse_args())


if __name__ == '__main__':
    main()
