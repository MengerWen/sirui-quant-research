"""逐股候选游标：借用原始列，在 C++ 内完成窗口、门槛和重叠判定。"""
import ctypes as ct
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import weakref
import time

import numpy as np

from .formal_pair_native import (_I, _P, _Signature, _signature_parameter, _array, _pointer,
    current_native_library, current_pair_native_execution)

_EXACT_SCORE_MATH = ContextVar('frozen_native_score_math', default=False)


@contextmanager
def frozen_score_math(enabled):
    token = _EXACT_SCORE_MATH.set(enabled)
    try:
        yield
    finally:
        _EXACT_SCORE_MATH.reset(token)

class _Stock(ct.Structure):
    _fields_ = [(name, _I) for name in ('orders', 'cancels', 'children', 'axis_count', 'event_limit',
        'wall_limit', 'canonical_axis', 'workspace_limit')] + [
        (name, ct.c_double) for name in ('quantity_fraction', 'price_limit')] + [
        (name, _P) for name in ('integer', 'floating', 'side', 'kind')]


class _Transform(ct.Structure):
    _fields_ = [('signature', _I), ('kind', _I), ('scale', ct.c_double)]+[
        (name, _P) for name in ('left', 'right', 'extra', 'identities')]


COUNT_NAMES = ('raw_pair_count', 'basic_rejected_count', 'segment_rejected_count',
    'missing_segment_rejected_count', 'quantity_unobservable_rejected_count',
    'quantity_distance_rejected_count', 'ordinary_price_unobservable_rejected_count',
    'limit_price_gate_rejected_count', 'special_price_unobservable_rejected_count',
    'gate_accepted_count', 'overlap_checked_count', 'replace_first_live_count',
    'replace_first_traded_count', 'accepted_pair_count', 'scanned_window_positions')
VALUE_NAMES = ('qty_gate_distance_fraction', 'qty_log_distance_best', 'price_gate_distance_ticks',
    'replacement_marketability', 'special_marketability_tick_gap', 'abs_delta_t_seconds',
    'abs_delta_event_count', 'abs_log_qty_ratio_cancelled', 'abs_log_qty_ratio_residual',
    'directed_price_change_ticks', 'old_price_tick', 'cancel_spread_ticks_pre', 'bbo_distance_ticks')


@dataclass(frozen=True)
class NativeCandidateChunk:
    cancel_positions: np.ndarray
    replacement_positions: np.ndarray
    values: np.ndarray
    gate_flags: np.ndarray
    modes: np.ndarray
    counts: np.ndarray

    def columns(self):
        return dict(zip(VALUE_NAMES, self.values))


def _window_plan(orders, cancels, order_segments, cancel_segments, wall_limit, *, grouped):
    from .formal_pairing import _build_grouped_order_index
    timestamps = cancels.cancel_ts_ns
    if len(timestamps) and (int(timestamps.min())-wall_limit < np.iinfo(np.int64).min
            or int(timestamps.max())+wall_limit > np.iinfo(np.int64).max):
        lower = np.fromiter((max(int(t)-wall_limit, np.iinfo(np.int64).min) for t in timestamps), np.int64, len(timestamps))
        upper = np.fromiter((min(int(t)+wall_limit, np.iinfo(np.int64).max) for t in timestamps), np.int64, len(timestamps))
    else:
        lower, upper = timestamps-wall_limit, timestamps+wall_limit
    if not grouped:
        axis = np.argsort(orders.submit_ts_ns, kind='stable').astype(np.int64, copy=False)
        values = orders.submit_ts_ns[axis]
        starts = np.searchsorted(values, lower, side='left').astype(np.int64, copy=False)
        stops = np.searchsorted(values, upper, side='right').astype(np.int64, copy=False)
        return axis, starts, stops, bool(np.all(axis[1:] > axis[:-1]))
    index = _build_grouped_order_index(orders, order_segments, include_event_index=False)
    axes, offset, canonical = [], 0, True
    starts, stops = np.zeros(len(cancels), np.int64), np.zeros(len(cancels), np.int64)
    old = cancels.cancel_old_position
    for (side, segment), group in index.groups.items():
        selected = (orders.side_code[old] == side) & (cancel_segments == segment)
        starts[selected] = offset+np.searchsorted(group.time_values, lower[selected], side='left')
        stops[selected] = offset+np.searchsorted(group.time_values, upper[selected], side='right')
        axes.append(group.time_sorted_positions)
        offset += len(group.time_sorted_positions)
        canonical = canonical and group.time_order_is_canonical
    axis = np.concatenate(axes).astype(np.int64, copy=False) if axes else np.empty(0, np.int64)
    return axis, starts, stops, canonical


class NativeTickProjectionUnavailable(ValueError):
    """The fused stock cursor requires a valid projection for every priced input row."""


class NativeCandidateCursor:
    def __init__(self, orders, cancels, csr, *, order_segments, cancel_segments,
            cancel_spreads, tick_projection, config, full_enumeration_audit=True, selected_pairs=None):
        settings = current_pair_native_execution()
        self.native = current_native_library()
        if tick_projection is None:
            raise NativeTickProjectionUnavailable('native stock candidates require a validated tick projection')
        if settings.maximum_workspace_bytes < 512:
            raise MemoryError('native candidate cursor cannot fit its bounded workspace')
        self._keep = []
        self._borrowers, self._started = 0, False
        self.orders, self.cancels = orders, cancels
        n, c = len(orders), len(cancels)
        self._wall_seconds = config.pair_horizon_seconds
        wall_limit = round(config.pair_horizon_seconds*1_000_000_000)
        order_segments = _array(order_segments, np.int64, n)
        cancel_segments = _array(cancel_segments, np.int64, c)
        if selected_pairs is None:
            axis, starts, stops, canonical = _window_plan(orders, cancels, order_segments, cancel_segments,
                wall_limit, grouped=not full_enumeration_audit)
        else:
            # An acceptance probe may evaluate a bounded set of already selected
            # pairs through the same gate/score visitor, without enumerating a stock again.
            selected = np.asarray(selected_pairs)
            if selected.ndim != 2 or selected.shape[0] != 2 or selected.dtype.kind not in 'iu' or selected.shape[1] > 1_000_000:
                raise ValueError('native selected pair probe requires at most one million typed positions')
            cancel, replacement = selected.astype(np.int64, copy=False)
            if (np.any(cancel < 0) or np.any(cancel >= c) or np.any(replacement < 0) or np.any(replacement >= n)):
                raise ValueError('native selected pair probe is outside the stock axes')
            if any(abs(int(orders.submit_ts_ns[new])-int(cancels.cancel_ts_ns[old])) > wall_limit
                    for old,new in zip(cancel,replacement,strict=True)):
                raise ValueError('native selected pair probe is outside the wall window')
            order = np.lexsort((replacement,cancel))
            cancel, axis = cancel[order], replacement[order]
            if np.any((cancel[1:] == cancel[:-1]) & (axis[1:] == axis[:-1])):
                raise ValueError('native selected pair probe contains duplicate pairs')
            starts = np.searchsorted(cancel,np.arange(c),side='left').astype(np.int64,copy=False)
            stops = np.searchsorted(cancel,np.arange(c),side='right').astype(np.int64,copy=False)
            canonical = True
        if axis.nbytes+starts.nbytes+stops.nbytes > settings.maximum_workspace_bytes:
            raise MemoryError('native candidate window index exceeds workspace bound')
        integers = [orders.order_id, orders.submit_seq, orders.submit_ts_ns, orders.channel_no,
            cancels.cancel_old_position, cancels.cancel_seq, cancels.cancel_ts_ns,
            csr.child_offsets, csr.child_seq, csr.child_cum_trade_count, axis, starts, stops,
            order_segments, cancel_segments]
        floats = [orders.submit_qty, orders.submit_price_tick, tick_projection['submit_price_tick'],
            orders.pre_best_bid_tick, tick_projection['pre_best_bid_tick'],
            orders.pre_best_ask_tick, tick_projection['pre_best_ask_tick'],
            orders.effective_price_tick_pre, tick_projection['effective_price_tick_pre'],
            cancels.cancel_event_qty, cancels.remaining_before, cancel_spreads,
            tick_projection['cancel_spreads'], csr.child_cum_consumed]
        children = len(csr.child_seq)
        integer_lengths = (n, n, n, n, c, c, c, n+1, children, children, len(axis), c, c, n, c)
        float_lengths = (n,)*9+(c,)*4+(children,)
        self._integer = [_array(a, np.int64, length) for a, length in zip(integers, integer_lengths, strict=True)]
        self._floating = [_array(a, np.float64, length) for a, length in zip(floats, float_lengths, strict=True)]
        side, kind = _array(orders.side_code, np.int8, n), _array(orders.ord_type_code, np.int8, n)
        if (np.any(self._integer[4] < 0) or np.any(self._integer[4] >= n)
            or len(csr.child_offsets) != n+1 or csr.child_offsets[0] != 0
            or np.any(csr.child_offsets[1:] < csr.child_offsets[:-1])
            or csr.child_offsets[-1] != len(csr.child_seq)
            or len(csr.child_cum_consumed) != len(csr.child_seq)
            or len(csr.child_cum_trade_count) != len(csr.child_seq)):
            raise ValueError('native candidate stock has invalid order references or child CSR')
        ip = (_P*len(self._integer))(*[_pointer(a) for a in self._integer])
        fp = (_P*len(self._floating))(*[_pointer(a) for a in self._floating])
        self._keep = [*self._integer, *self._floating, side, kind, ip, fp]
        stock = _Stock(n, c, len(csr.child_seq), len(axis),
            -1 if config.event_horizon is None else config.event_horizon, wall_limit, int(canonical),
            settings.maximum_workspace_bytes//4,
            -1. if config.quantity_gate_fraction is None else config.quantity_gate_fraction,
            -1. if config.limit_price_gate_ticks is None else config.limit_price_gate_ticks,
            ct.cast(ip, _P), ct.cast(fp, _P), _pointer(side), _pointer(kind))
        self._handle = _P()
        self.native.check(self.native.library.pair_candidate_create(ct.byref(stock), ct.byref(self._handle)))
        self._release = weakref.finalize(self, self.native.library.pair_candidate_destroy, self._handle)

    @property
    def finished(self):
        if not self._release.alive:
            raise RuntimeError('native candidate cursor is closed')
        return bool(self.native.library.pair_candidate_finished(self._handle))

    @property
    def identity_prefix_skips(self):
        if not self._release.alive:
            raise RuntimeError('native candidate cursor is closed')
        count = getattr(self.native.library, 'pair_candidate_identity_prefix_skips', None)
        return int(count(self._handle)) if count is not None else 0

    def close(self):
        if self._borrowers:
            raise RuntimeError('native candidate cursor is leased to a reducer')
        if getattr(self, '_audit_attached', False):
            raise RuntimeError('native candidate cursor has a live audit')
        self._release()
        self._keep.clear()
        self._integer.clear()
        self._floating.clear()

    def next(self, maximum_scanned):
        if not self._release.alive:
            raise RuntimeError('native candidate cursor is closed')
        if self._borrowers:
            raise RuntimeError('native candidate cursor is leased to a reducer')
        if (type(maximum_scanned) is not int or maximum_scanned < 1
            or maximum_scanned*125+128 > current_pair_native_execution().maximum_workspace_bytes*3//4):
            raise MemoryError('native candidate output exceeds bounded workspace')
        positions = np.empty((2, maximum_scanned), np.int64)
        values = np.empty((len(VALUE_NAMES), maximum_scanned))
        flags, modes = np.empty(maximum_scanned, np.uint32), np.empty(maximum_scanned, np.uint8)
        counts, emitted = np.empty(15, np.int64), np.empty(1, np.int64)
        pointers = (_P*2)(*[_pointer(a) for a in positions])
        self._started = True
        self.native.check(self.native.library.pair_candidate_next(self._handle, maximum_scanned,
            pointers, _pointer(values), _pointer(flags), _pointer(modes), _pointer(counts), _pointer(emitted)))
        size = int(emitted[0])
        for array in (positions, values, flags, modes, counts):
            array.flags.writeable = False
        return NativeCandidateChunk(positions[0, :size], positions[1, :size], values[:, :size],
            flags[:size], modes[:size], counts)


def _release_local_plan(cursor, destroy, handle, borrowed=()):
    destroy(handle)
    cursor._borrowers -= 1
    for item in borrowed:
        item.release()


class NativeLocalReducerPlan:
    """在候选 visitor 内打分和保留局部赢家，不生成候选评分数组。"""

    _plan_prefix = 'pair_local_plan'

    def __init__(self, cursor, signatures, *, order_displayed=None, state_budget=None):
        settings = current_pair_native_execution()
        if not cursor._release.alive or cursor._borrowers or cursor._started:
            raise ValueError('native local reducer requires an unconsumed exclusive candidate cursor')
        self.cursor, self.native = cursor, cursor.native
        self._audit_owner = getattr(cursor, '_audit_owner', lambda:None)()
        self.signatures = tuple(signatures)
        budget = settings.maximum_workspace_bytes if state_budget is None else state_budget
        if type(budget) is not int or budget < 1:
            raise ValueError('native local reducer state budget must be a positive integer')
        self._state_budget = budget
        parameters = (_Signature*len(self.signatures))(*[_signature_parameter(s) for s in self.signatures])
        displayed = np.asarray([s.display_only for s in self.signatures], np.uint8)
        visible = np.ones(len(cursor.orders), np.uint8) if order_displayed is None else _array(
            order_displayed, np.uint8, len(cursor.orders))
        if any(s.display_only for s in self.signatures) and order_displayed is None:
            raise ValueError('native display-only signatures require explicit visibility evidence')
        self._keep = parameters, displayed, visible
        self._handle = _P()
        self._create_native(parameters, displayed, visible, budget-displayed.nbytes-visible.nbytes)
        cursor._borrowers += 1
        self._release = weakref.finalize(self, _release_local_plan, cursor,
            getattr(self.native.library, self._plan_prefix+'_destroy'), self._handle,
            getattr(self, '_native_borrowed', ()))

    def _create_native(self, parameters, displayed, visible, budget):
        self.native.check(self.native.library.pair_local_plan_create(self.cursor._handle, len(self.signatures),
            parameters, _pointer(displayed), _pointer(visible), budget, ct.byref(self._handle)))

    def close(self):
        self._release()
        self._keep = ()

    def retained_bytes(self):
        if not self._release.alive:
            return 0
        return int(getattr(self.native.library, self._plan_prefix+'_retained')(self._handle)) + sum(
            a.nbytes for a in self._keep[1:])

    def advance(self, maximum_scanned):
        if not self._release.alive:
            raise RuntimeError('native local reducer is closed')
        if type(maximum_scanned) is not int or maximum_scanned < 1:
            raise ValueError('native local reducer scan bound must be positive')
        counts, emitted = np.empty(len(COUNT_NAMES), np.int64), np.empty(1, np.int64)
        self.cursor._started = True
        self.native.check(getattr(self.native.library, self._plan_prefix+'_advance')(self._handle, maximum_scanned,
            _pointer(counts), _pointer(emitted)))
        return counts, int(emitted[0])

    def snapshot(self):
        if not self._release.alive:
            raise RuntimeError('native local reducer is closed')
        count = int(getattr(self.native.library, self._plan_prefix+'_count')(self._handle))
        if count*56 > current_pair_native_execution().maximum_workspace_bytes:
            raise MemoryError('native local winner export exceeds output workspace')
        integers, values = np.empty((3, count), np.int64), np.empty((4, count))
        self.native.check(getattr(self.native.library, self._plan_prefix+'_export')(self._handle,
            *[_pointer(a) for a in integers], _pointer(values)))
        integers.flags.writeable = values.flags.writeable = False
        return integers, values


class NativePairReducerPlan(NativeLocalReducerPlan):
    """同一候选 visitor 更新局部最优、split/merge 与 burst 状态。"""

    _plan_prefix = 'pair_plan'

    def __init__(self, cursor, signatures, *, group_specs=(), burst_specs=(), transforms=(), responses=None, bbos=None,
            order_displayed=None, state_budget=None):
        signatures = tuple(signatures)
        self.group_specs = tuple(group_specs)
        self.burst_specs = tuple(burst_specs)
        if responses is not None and (responses.orders is not cursor.orders or responses.cancels is not cursor.cancels):
            raise ValueError('native response bundle belongs to a different stock cursor')
        self._response_bundle = responses
        if bbos is not None and (bbos.orders is not cursor.orders or bbos.cancels is not cursor.cancels):
            raise ValueError('native BBO bundle belongs to a different stock cursor')
        self._bbo_bundle = bbos
        self._bbo_results = None
        self._exact_score_binding = None
        if _EXACT_SCORE_MATH.get():
            from .formal_pair_native_batch import numpy_math_loops
            self._exact_score_binding = numpy_math_loops()
        self.response_groups = () if responses is None else responses.groups
        self.response_source_labels = () if responses is None else responses.source_labels
        transforms = tuple(transforms)
        self.transform_specs = tuple(t.spec for t in transforms)
        self._transform_aux = []
        parameters = []
        for transform in transforms:
            left, right = None, None
            if transform.kind >= 4:
                left = _array(transform.left, np.float64, len(cursor.orders) if transform.kind == 5 else len(cursor.cancels))
                self._transform_aux.append(left)
            if transform.kind in (4, 5, 7):
                right = _array(transform.right, np.float64, len(cursor.orders))
                self._transform_aux.append(right)
            extra, identities = None, None
            if transform.kind == 7:
                extra = _array(np.asarray(transform.extra).reshape(-1), np.float64, len(cursor.cancels)*3)
                identities = _array(np.asarray(transform.identities).reshape(-1), np.int64, len(cursor.cancels)*2)
                self._transform_aux.extend((extra, identities))
            parameters.append(_Transform(signatures.index(transform.spec.signature), transform.kind, transform.scale,
                _pointer(left) if left is not None else None, _pointer(right) if right is not None else None,
                _pointer(extra) if extra is not None else None, _pointer(identities) if identities is not None else None))
        self._transform_parameters = (_Transform*len(parameters))(*parameters)
        self._burst_parameters = np.asarray([signatures.index(spec.signature) for spec in self.burst_specs], np.int64)
        self._group_parameters = np.asarray([(signatures.index(spec.signature), spec.group_max_orders)
            for spec in self.group_specs], np.int64).reshape(-1, 2)
        super().__init__(cursor, signatures, order_displayed=order_displayed, state_budget=state_budget)
        self._keep = (*self._keep, *self._transform_aux)
        del self._group_parameters
        del self._burst_parameters
        del self._transform_parameters
        del self._transform_aux

    def _create_native(self, parameters, displayed, visible, budget):
        budget -= sum(a.nbytes for a in self._transform_aux)
        if self._response_bundle is not None:
            budget -= self._response_bundle.retained_bytes()
        if self._bbo_bundle is not None:
            budget -= self._bbo_bundle.retained_bytes()
        self.native.check(self.native.library.pair_plan_create(self.cursor._handle, len(self.signatures),
            parameters, _pointer(displayed), _pointer(visible), len(self.group_specs),
            _pointer(self._group_parameters), len(self.burst_specs), _pointer(self._burst_parameters),
            len(self.transform_specs), self._transform_parameters, budget,
            ct.byref(self._handle)))
        borrowed = []
        try:
            if self._exact_score_binding is not None:
                self.native.check(self.native.library.pair_plan_bind_exact_score_math(
                    self._handle, self._exact_score_binding[0]))
            for bundle, name in ((self._response_bundle, 'response'), (self._bbo_bundle, 'bbo')):
                if bundle is None:
                    continue
                if name == 'bbo' and bundle.math_loops is not None:
                    self.native.check(self.native.library.pair_plan_bind_bbo_frozen_math(
                        self._handle, ct.byref(bundle.config), budget, *bundle.math_loops))
                else:
                    self.native.check(getattr(self.native.library, 'pair_plan_bind_'+name)(self._handle,
                        ct.byref(bundle.config), budget))
                bundle.acquire()
                borrowed.append(bundle)
            self._native_borrowed = tuple(borrowed)
        except BaseException:
            for bundle in borrowed:
                bundle.release()
            self.native.library.pair_plan_destroy(self._handle)
            raise

    def retained_bytes(self):
        base = super().retained_bytes()
        return base+(sum(bundle.retained_bytes() for bundle in (self._response_bundle, self._bbo_bundle)
            if bundle is not None) if base else 0)

    def close(self):
        super().close()
        self._exact_score_binding = None
        self._response_bundle = None
        self._bbo_bundle = None
        self._native_borrowed = ()

    def bbo_info(self, index):
        if not self._release.alive:
            raise RuntimeError('native pair reducer is closed')
        output = np.empty(8, np.int64)
        self.native.check(self.native.library.pair_plan_bbo_info(self._handle, index, _pointer(output)))
        return output

    def bbo_graph_chunks(self, index):
        count = int(self.bbo_info(index)[0])
        limit = current_pair_native_execution().maximum_workspace_bytes//80
        if limit < 1:
            raise MemoryError('native BBO graph export cannot fit one edge')
        for offset in range(0, count, limit):
            rows = min(limit, count-offset)
            integers, scores = np.empty((9, rows), np.int64), np.empty(rows)
            self.native.check(self.native.library.pair_plan_bbo_graph(self._handle, index, offset, rows,
                _pointer(integers), _pointer(scores)))
            yield integers, scores

    def bbo_work(self,index):
        if not self._release.alive:
            raise RuntimeError('native pair reducer is closed')
        output = np.empty(9,np.int64)
        self.native.check(self.native.library.pair_plan_bbo_work(self._handle,index,_pointer(output)))
        return output

    def bbo_results(self, *, release_graphs=False):
        from .formal_bbo_matching import BboEdgeAccumulator
        from .formal_pair_native_batch import bbo_connected_components, bbo_positive_axes
        if self._bbo_results is not None:
            return self._bbo_results
        if not self.cursor.finished or self._bbo_bundle is None:
            raise RuntimeError('native BBO results require a complete candidate cursor and bound collectors')
        results = []
        seal = getattr(self.native.library, 'pair_plan_seal_bbo_graphs', None)
        release = getattr(self.native.library, 'pair_plan_release_bbo_graph', None)
        if release_graphs and seal is not None and release is not None:
            self.native.check(seal(self._handle))
        else:
            release = None
        for index, collector in enumerate(self._bbo_bundle.collectors):
            started_wall,started_cpu = time.perf_counter(),time.process_time()
            info = self.bbo_info(index)
            work = self.bbo_work(index)
            count = int(info[0])
            if len(collector.ts)*16 > current_pair_native_execution().maximum_workspace_bytes:
                raise MemoryError('native BBO event support export exceeds output workspace')
            self.native.check(self.native.library.pair_plan_bbo_best(self._handle, index, _pointer(collector.best)))
            collector.positive_count, collector.rejected_count = int(info[1]), int(info[2])
            if not collector.support_only and count:
                transfer_budget = current_pair_native_execution().finalization_state_bytes or self._state_budget
                if count*80+self.retained_bytes() > transfer_budget:
                    raise MemoryError('native BBO final graph transfer exceeds reducer state budget')
                graph = BboEdgeAccumulator()
                if hasattr(self.native.library, 'pair_bbo_positive_axes'):
                    graph.positive_axes = bbo_positive_axes
                if hasattr(self.native.library, 'pair_bbo_connected_components'):
                    graph.component_finder = bbo_connected_components
                graph.data, graph.scores = np.empty((9, count), np.int64), np.empty(count)
                graph.count, graph.source_count = count, int(info[3])
                limit = current_pair_native_execution().maximum_workspace_bytes//80
                if limit < 1: raise MemoryError('native BBO graph export cannot fit one edge')
                for offset in range(0,count,limit):
                    self.native.check(self.native.library.pair_plan_bbo_graph_into(self._handle,index,offset,
                        min(limit,count-offset),count,_P(graph.data.ctypes.data+offset*8),
                        _P(graph.scores.ctypes.data+offset*8)))
                collector._accumulator = graph
                if release is not None:
                    self.native.check(release(self._handle, index))
            export_wall,export_cpu = time.perf_counter()-started_wall,time.process_time()-started_cpu
            matching_wall,matching_cpu = time.perf_counter(),time.process_time()
            result = collector.finish()
            result.telemetry['action_diagnostics'] = dict(scope='native_fused_window_cache_v1',
                requested_whole_day_actions=collector.whole_day_actions,
                requested_action_diagnostics=collector.record_action_diagnostics,
                window_traversals=int(info[4]), window_cache_hits=int(info[5]))
            result.telemetry['native_fused'] = dict(window_traversals=int(info[4]), window_cache_hits=int(info[5]),
                retained_bytes=int(info[6]), component_clock_collected=False,
                work_counters_collected=bool(work[8]),work_counters=dict(zip(('requested_candidate_rows',
                    'eligible_candidate_rows','memo_reuses','direct_count_kinds','underflow_count_scans',
                    'support_maximum_updates','cached_window_entries_visited','uncached_window_entries_visited'),map(int,work[:8]))),
                graph_export_wall_seconds=export_wall,graph_export_cpu_seconds=export_cpu,
                matching_wall_seconds=time.perf_counter()-matching_wall,matching_cpu_seconds=time.process_time()-matching_cpu)
            results.append(result)
        self._bbo_results = tuple(results)
        return self._bbo_results

    def response_snapshot(self):
        if not self._release.alive:
            raise RuntimeError('native pair reducer is closed')
        count = int(self.native.library.pair_plan_response_count(self._handle))
        if count*80 > current_pair_native_execution().maximum_workspace_bytes:
            raise MemoryError('native response winner export exceeds output workspace')
        indices, values, counters = np.empty((6, count), np.int64), np.empty((4, count)), np.empty(3, np.int64)
        self.native.check(self.native.library.pair_plan_response_export(self._handle,
            _pointer(indices), _pointer(values), _pointer(counters)))
        indices.flags.writeable = values.flags.writeable = counters.flags.writeable = False
        return indices, values, counters

    def transform_snapshot(self):
        if not self._release.alive:
            raise RuntimeError('native pair reducer is closed')
        count = int(self.native.library.pair_plan_transform_count(self._handle))
        if count*56 > current_pair_native_execution().maximum_workspace_bytes:
            raise MemoryError('native transform winner export exceeds output workspace')
        indices, values = np.empty((3, count), np.int64), np.empty((4, count))
        self.native.check(self.native.library.pair_plan_transform_export(self._handle, _pointer(indices), _pointer(values)))
        indices.flags.writeable = values.flags.writeable = False
        return indices, values

    def burst_evidence(self):
        from types import MappingProxyType
        from .formal_pair_reducers import _ArrayBurstReducer
        if not self._release.alive:
            raise RuntimeError('native pair reducer is closed')
        orders, cancels = self.cursor.orders, self.cursor.cancels
        total = len(orders)+len(cancels)
        if total*256 > current_pair_native_execution().maximum_workspace_bytes:
            raise MemoryError('native burst export exceeds output workspace')
        result = {}
        for index, spec in enumerate(self.burst_specs):
            integers, sums, flags = np.empty((5, total), np.int64), np.empty((2, total)), np.empty((4, total), np.uint8)
            self.native.check(self.native.library.pair_plan_burst_export(self._handle, index,
                _pointer(integers), _pointer(sums), _pointer(flags)))
            positions = np.flatnonzero(integers[0] >= 0)
            remap = np.full(total, -1, np.int64)
            remap[positions] = np.arange(len(positions))
            reducer = object.__new__(_ArrayBurstReducer)
            reducer.spec, reducer.node_count, reducer.capacity = spec, len(positions), len(positions)
            reducer.parent = remap[integers[0, positions]]
            for column, name in enumerate(('first_seen', 'time_count', 'price_count'), 1):
                setattr(reducer, name, integers[column, positions])
            reducer.member_first_seen = integers[4, positions]
            reducer.time_log_sum, reducer.price_log_sum = sums[:, positions]
            for column, name in enumerate(('time_zero', 'time_invalid', 'price_zero', 'price_invalid')):
                setattr(reducer, name, flags[column, positions].astype(bool))
            is_cancel = positions < len(cancels)
            cancel = positions[is_cancel]
            new = positions[~is_cancel]-len(cancels)
            reducer.node_kind = np.where(is_cancel, 1, 2).astype(np.int8)
            reducer.node_identity = np.empty(len(positions), np.int64)
            reducer.node_identity[is_cancel] = orders.order_id[cancels.cancel_old_position[cancel]]
            reducer.node_identity[~is_cancel] = orders.order_id[new]
            reducer.node_sequence = np.zeros(len(positions), np.int64)
            reducer.node_sequence[is_cancel] = cancels.cancel_seq[cancel]
            reducer.node_quantity = np.empty(len(positions))
            reducer.node_quantity[is_cancel] = cancels.cancel_event_qty[cancel]
            reducer.node_quantity[~is_cancel] = orders.submit_qty[new]
            reducer.node_timestamp_ns = np.zeros(len(positions), np.int64)
            reducer.node_timestamp_ns[is_cancel] = cancels.cancel_ts_ns[cancel]
            result[spec] = reducer.finish()
        return MappingProxyType(result)

    def group_views(self):
        from types import MappingProxyType
        from .formal_pair_reducers import _BoundedGroupView, _BoundedGroupReducer, _bounded_group_frame
        if not self._release.alive:
            raise RuntimeError('native pair reducer is closed')
        result = {}
        for index, spec in enumerate(self.group_specs):
            views = []
            for merge in (False, True):
                count = int(self.native.library.pair_plan_group_count(self._handle, index, int(merge)))
                if count < 0:
                    raise RuntimeError('native group index outside plan')
                if count*96 > current_pair_native_execution().maximum_workspace_bytes:
                    raise MemoryError('native bounded group export exceeds output workspace')
                integers, floating = np.empty((6, count), np.int64), np.empty((6, count))
                self.native.check(self.native.library.pair_plan_group_export(self._handle, index, int(merge),
                    _pointer(integers), _pointer(floating)))
                keys = ('replacement_order_id',) if merge else ('cancel_order_id', 'cancel_seq')
                frame = _bounded_group_frame(integers, floating, _BoundedGroupReducer._ORDINAL_COLUMN)
                if len(frame):
                    frame = frame.sort_values(list(keys), kind='stable').reset_index(drop=True)
                views.append(_BoundedGroupView(frame, group_columns=keys,
                    ordinal_column=_BoundedGroupReducer._ORDINAL_COLUMN))
            result[spec] = tuple(views)
        return MappingProxyType(result)
