"""有界并行准备原BBO响应窗口，按原顺序交付完整候选范围。"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from threading import Lock, local
from types import MethodType

import numpy as np

from algobench import formal_bbo_matching as original
from algobench.formal_pair_native import submit_pair_task


_SEQUENTIAL = original.BboResponseCollector._consume_actions


def _fast_ranges_impl(values, offsets, groups, kernels, penalty):
    """用原乘法检查排序幅度的端点，其余保留原二分边界。"""
    positive = rejected = 0
    stops = offsets[groups+1].copy()
    starts = stops.copy()
    for i in range(len(groups)):
        kernel = kernels[i]
        if not np.isfinite(kernel) or kernel <= 0.:
            continue
        start, stop = offsets[groups[i]], offsets[groups[i]+1]
        if start == stop:
            continue
        first_score = kernel*values[start]
        if first_score > 0.:
            first = start
        else:
            low, high = start, stop
            while low < high:
                mid = (low+high)//2
                if kernel*values[mid] <= 0.:
                    low = mid+1
                else:
                    high = mid
            first = low
        positive += stop-first
        if penalty == 0.:
            starts[i] = first
            continue
        if first == stop:
            continue
        lower_score = first_score if first == start else kernel*values[first]
        if lower_score > penalty:
            starts[i] = first
        elif kernel*values[stop-1] <= penalty:
            rejected += stop-first
        else:
            low, high = first, stop
            while low < high:
                mid = (low+high)//2
                if kernel*values[mid] <= penalty:
                    low = mid+1
                else:
                    high = mid
            starts[i] = low
            rejected += low-first
    return positive, rejected, starts, stops


fast_product_ranges = (original.njit(cache=True, nogil=True)(_fast_ranges_impl)
    if original.njit is not None else _fast_ranges_impl)


def _compact_ranges_impl(groups,events,kernels,starts,stops):
    count=0
    for index in range(len(groups)):
        if stops[index]>starts[index]:
            groups[count],events[count],kernels[count]=groups[index],events[index],kernels[index]
            starts[count],stops[count]=starts[index],stops[index]
            count+=1
    return groups[:count],events[:count],kernels[:count],starts[:count],stops[:count]


compact_ranges=(original.njit(cache=True,nogil=True)(_compact_ranges_impl)
    if original.njit is not None else _compact_ranges_impl)


class ParallelWindows:
    def __init__(self, collector, workers, *, fast_ranges=False, parallel_dispatch=False,inplace_ranges=False):
        if type(workers) is not int or not 2 <= workers <= 15:
            raise ValueError('BBO窗口准备并发须在2至15之间')
        self.collector, self.workers = collector, workers
        self.fast_ranges = bool(fast_ranges)
        self.parallel_dispatch=bool(parallel_dispatch)
        self.inplace_ranges=bool(inplace_ranges)
        if parallel_dispatch and (not getattr(collector._accumulator,'buffered_events',False)
                or collector._accumulator.event_workers<3):
            raise ValueError('并行范围派发需要至少两条稳定事件队列')
        self.ranges = fast_product_ranges if fast_ranges else original._product_ranges
        self.pool = ThreadPoolExecutor(max_workers=workers)
        self.local, self.lock, self.bests = local(), Lock(), []
        self.maximum_pending_bytes = 512 * 1024**2
        self.pending_peak_bytes = self.chunks = 0
        self.closed = False
        self.error = None
        self.previous_consume = collector._consume_actions

    def _prepare(self, p, amplitudes, window):
        collector = self.collector
        best = getattr(self.local, 'best', None)
        if best is None:
            best = np.zeros_like(collector.best)
            self.local.best = best
            with self.lock:
                self.bests.append(best)
        edge,event=window
        chase=np.where(p['buy'][edge],1,-1)*collector.delta[event]>0
        active=np.where(chase,amplitudes[0][2][edge],amplitudes[1][2][edge])>0
        # 对应幅度轴为空时，支持及正/拒绝计数均为零；保留原窗口块和非空项顺序。
        window=edge[active],event[active]
        edge, event, chase, weighted = next(collector._weight_action_windows(p, (window,)))
        response = weighted * np.where(chase, amplitudes[0][2][edge], amplitudes[1][2][edge])
        original._update_response_best(best, p['buy'], edge, event, response)
        result = []
        for kind, wanted in enumerate((True, False)):
            use = chase == wanted
            groups, events, kernels = edge[use], event[use], weighted[use]
            values, offsets, _, _ = amplitudes[kind]
            positive, rejected, starts, stops = self.ranges(
                values, offsets, groups, kernels, collector.penalty)
            if self.inplace_ranges:
                groups,events,kernels,starts,stops=compact_ranges(groups,events,kernels,starts,stops)
            else:
                active=stops>starts
                groups,events,kernels,starts,stops=(array[active] for array in (groups,events,kernels,starts,stops))
            dispatch=(collector._accumulator.prepare_event_dispatch(starts,stops,events)
                if self.parallel_dispatch else None)
            result.append((kind, groups, events, kernels, starts, stops, int(positive), int(rejected),dispatch))
        return result

    def _consume(self, result, prepared, amplitudes):
        collector = self.collector
        for kind, groups, events, kernels, starts, stops, positive, rejected,dispatch in result:
            collector.positive_count += positive
            collector.rejected_count += rejected
            count = positive - rejected
            accumulator = collector._accumulator
            use_index = (getattr(accumulator, 'supports_range_index', True)
                and not getattr(accumulator, 'prefer_direct_ranges', False))
            indexed = False
            if count >= original._INDEXED_MIN_CANDIDATES and use_index:
                monotone = original._ranges_have_monotone_kernels(starts, stops, events, kernels,
                    groups, collector.inputs.group_priority(prepared)[1])
                if monotone or collector.general_range_index:
                    index = collector.inputs.range_index(prepared, kind)
                    active = stops > starts
                    indexed = count >= getattr(collector, 'range_index_min_density',
                        original._INDEXED_MIN_DENSITY) * index.query_row_upper_bound(groups[active], events[active])
                if not indexed:
                    collector.traversal_diagnostics['low_density_candidates' if monotone
                        else 'nonmonotone_candidates'] += count
            values, _, _, sources = amplitudes[kind]
            dispatch_options={} if dispatch is None else dict(dispatch=dispatch)
            if indexed:
                collector.traversal_diagnostics['indexed_candidates'] += count
                accumulator.append_indexed_event_ranges(starts, stops, events, kernels, groups,
                    collector.inputs.range_index(prepared, kind), prepared, collector.penalty)
                collector.traversal_diagnostics['indexed_nodes_visited'] = accumulator.indexed_nodes_visited
                collector.traversal_diagnostics['indexed_candidates_evaluated'] = accumulator.indexed_candidates_evaluated
            elif count >= original._EVENT_GROUP_MIN_CANDIDATES:
                collector.traversal_diagnostics['event_candidates'] += count
                accumulator.append_event_ranges(starts, stops, events, kernels, values, sources, prepared,
                    amplitude_encoding=collector.inputs.amplitude_encoding(prepared, kind) if use_index else None,
                    **dispatch_options)
            else:
                collector.traversal_diagnostics['direct_candidates'] += count
                accumulator.append_ranges(starts, stops, events, kernels, values, sources, prepared,**dispatch_options)

    def consume(self, p, amplitudes, *, zero_penalty_support, prepared=None):
        if self.error is not None:
            raise self.error
        try:
            return self._run(p, amplitudes, zero_penalty_support=zero_penalty_support, prepared=prepared)
        except BaseException as error:
            self.error = error
            self.close()
            raise

    def _run(self, p, amplitudes, *, zero_penalty_support, prepared=None):
        collector = self.collector
        if self.closed:
            raise RuntimeError('BBO窗口准备器已关闭')
        if collector.support_only or zero_penalty_support or prepared is None:
            return _SEQUENTIAL(collector, p, amplitudes,
                zero_penalty_support=zero_penalty_support, prepared=prepared)
        viable = p['is_limit'] & (p['old_price'] > 0) & (p['submit_ts'] != np.iinfo(np.int64).min)
        viable &= (amplitudes[0][2] > 0) | (amplitudes[1][2] > 0)
        pending, charged = deque(), 0
        def drain():
            nonlocal charged
            future, size = pending.popleft()
            self._consume(future.result(), prepared, amplitudes)
            charged -= size
        for window in collector.inputs.support_windows(p, viable, own=collector.own):
            size = 1024**2 + len(window[0]) * (192 if self.parallel_dispatch else 128)
            if size > self.maximum_pending_bytes:
                raise MemoryError('单个BBO窗口块超过512MiB准备预算')
            while pending and (len(pending) >= 2*self.workers or charged+size > self.maximum_pending_bytes):
                drain()
            pending.append((submit_pair_task(self.pool, self._prepare, p, amplitudes, window), size))
            charged += size
            self.pending_peak_bytes = max(self.pending_peak_bytes, charged)
            self.chunks += 1
        while pending:
            drain()
        for best in self.bests:
            np.maximum(collector.best, best, out=collector.best)

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.closed = True
        if self.error is None:
            self.collector._consume_actions = self.previous_consume

    def summary(self):
        return dict(workers=self.workers, chunks=self.chunks, pending_peak_estimate_bytes=self.pending_peak_bytes,
            pending_limit_bytes=self.maximum_pending_bytes,
            fast_range_counts=self.fast_ranges,
            inplace_ranges=self.inplace_ranges,
            parallel_event_dispatch=self.parallel_dispatch,
            private_support_bytes=sum(value.nbytes for value in self.bests))


def bind_parallel_windows(collector, workers, *, fast_ranges=False, parallel_dispatch=False,inplace_ranges=False):
    if workers == 1:
        if fast_ranges or parallel_dispatch or inplace_ranges:
            raise ValueError('端点检查或并行派发需要启用窗口准备器')
        return None
    dispatcher = ParallelWindows(collector, workers, fast_ranges=fast_ranges,parallel_dispatch=parallel_dispatch,
        inplace_ranges=inplace_ranges)
    def consume(self, *args, **kwargs):
        return dispatcher.consume(*args, **kwargs)
    collector._consume_actions = MethodType(consume, collector)
    return dispatcher
