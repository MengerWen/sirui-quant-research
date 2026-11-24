"""按独立的规格和买卖侧求完整 BBO 匹配，只向父进程传回匹配结果。"""
import ctypes as ct
from dataclasses import fields, replace
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import time

import numpy as np
import pandas as pd

from .formal_pair_reducers import PairReducerSink, PairReductionPlan
from .formal_bbo_matching import BboEdgeAccumulator, _edge_slot, _ns, _product_ranges, njit
from .formal_pair_shard_execution import BBO_INTERVAL_BACKENDS


class BboBatchDiagnostic(RuntimeError):
    def __init__(self, record):
        self.record = record
        super().__init__('BBO 首批诊断结束')


def _same_graph_rows(data, score_bits, count, other, other_bits, slots, packed):
    for row in range(count):
        slot = _edge_slot(data[0,row],data[1,row],data[2,row],len(slots)-1)
        while True:
            value = np.int64(slots[slot])
            position = (-1 if value == 0xffffffff else value & (len(slots)-1)) if packed else value
            if position < 0 or (other[0,position]==data[0,row]
                    and other[1,position]==data[1,row] and other[2,position]==data[2,row]):
                break
            slot = (slot+1)&(len(slots)-1)
        if position < 0 or score_bits[row] != other_bits[position]:
            return False
        for column in range(9):
            if data[column,row] != other[column,position]:
                return False
    return True


_same_graph_rows = njit(cache=True)(_same_graph_rows) if njit else _same_graph_rows


def _same_interval_slots(first, second, left_data, right_data, left_scores, right_scores):
    for cell in range(len(first)):
        left, right = first[cell], second[cell]
        if left < 0 or right < 0:
            if left != right:
                return False
            continue
        if left_scores[left] != right_scores[right]:
            return False
        for column in range(9):
            if left_data[column, left] != right_data[column, right]:
                return False
    return True


_same_interval_slots = njit(cache=True)(_same_interval_slots) if njit else _same_interval_slots


def compare_complete_graphs(reference, indexed):
    left, right = reference._accumulator, indexed._accumulator
    if isinstance(right,BboEdgeAccumulator):
        graph = left._complete_graph() if hasattr(left,'_complete_graph') else left
        same_rows = graph.count == right.count and _same_graph_rows(graph.data,
            graph.scores.view(np.uint64),graph.count,right.data,right.scores.view(np.uint64),
            right.slots,right.slots.dtype==np.uint32)
    else:
        from .formal_bbo_interval import BboIntervalAccumulator
        if not isinstance(left,BboIntervalAccumulator) or not isinstance(right,BboIntervalAccumulator):
            raise ValueError('完整图对照需要可比较的哈希或区间布局')
        if not left.order_axis.equals(right.order_axis) or any(
            not np.array_equal(getattr(left, name), getattr(right, name))
            for name in ('starts', 'stops', 'offsets', 'origins', 'event_codes', 'event_sides', 'order_sides')
        ):
            raise ValueError('BBO 区间对照需要相同的订单和报价坐标')
        a, b = left.direct, right.direct
        c, d = left.fallback, right.fallback
        same_rows = (a.count == b.count and c.count == d.count
            and _same_interval_slots(left.slots, right.slots, a.data, b.data,
                a.scores.view(np.uint64), b.scores.view(np.uint64))
            and _same_graph_rows(c.data, c.scores.view(np.uint64), c.count,
                d.data, d.scores.view(np.uint64), d.slots, d.slots.dtype == np.uint32))
    passed = (same_rows and left.source_count==right.source_count
        and reference.positive_count==indexed.positive_count and reference.rejected_count==indexed.rejected_count
        and np.array_equal(reference.best.view(np.uint64),indexed.best.view(np.uint64)))
    if not passed:
        raise ValueError('BBO 对照改变完整图、响应支持或获胜来源')
    return dict(passed=True,compared_graph_edges=left.count,
        compared_candidate_products=reference._accumulator.source_count,all_nine_integer_columns=True,
        float_bits_exact=True,source_ordinals_exact=True,best_support_exact=True)


def configure_range_index_comparison(collector):
    collector.general_range_index = True
    collector.range_index_min_density = 0
    collector._accumulator = BboEdgeAccumulator()


class NativeBboEdgeAccumulator(BboEdgeAccumulator):
    """原生调用计算候选边界并更新既有图数组，完整匹配沿用共用实现。"""
    compact_slot_indices = True
    packed_slot_indices = False
    timing = None

    def __init__(self,manifest, *, packed_slots=True):
        from .formal_pair_native import PairNativeExecution,pair_native_execution,current_native_library
        super().__init__()
        self.execution = PairNativeExecution(enabled=True,build_manifest=str(manifest),
            threads=1,maximum_workspace_bytes=1024**3)
        with pair_native_execution(self.execution):
            native = current_native_library()
            self.native_identity = dict(native.identity)
            linear_windows = getattr(native, 'bbo_linear_windows', None)
            if linear_windows is not None:
                from .formal_pair_native_batch import bbo_linear_windows
                self.linear_windows = partial(bbo_linear_windows, linear_windows)
            self.packed_slot_indices = packed_slots and hasattr(native.library, 'pair_bbo_graph_packed_slot_width')
            if self.packed_slot_indices:
                self.slots = np.full(len(self.slots), np.iinfo(np.uint32).max, dtype=np.uint32)
            self._native_product_ranges = hasattr(native.library, 'pair_bbo_product_ranges')
            if hasattr(native.library, 'pair_bbo_connected_components'):
                self.component_finder = self._connected_components
            if hasattr(native.library, 'pair_bbo_positive_axes'):
                self.positive_axes = self._positive_axes
            if hasattr(native.library, 'pair_bbo_single_side_nodes'):
                self.single_side_node_codes = self._single_side_node_codes

    def _slot_dtype(self, count):
        if self.packed_slot_indices and count <= 2**31:
            return np.uint32
        return super()._slot_dtype(count)

    def _single_side_node_codes(self, graph, ts, seq):
        from .formal_pair_native import pair_native_execution
        from .formal_pair_native_batch import bbo_single_side_node_codes
        with pair_native_execution(self.execution):
            return bbo_single_side_node_codes(graph, ts, seq)

    def _connected_components(self, rows, columns, left_count, right_count):
        from .formal_pair_native import pair_native_execution
        from .formal_pair_native_batch import bbo_connected_components
        with pair_native_execution(self.execution):
            return bbo_connected_components(rows, columns, left_count, right_count)

    def _positive_axes(self, left, right, values, penalty):
        from .formal_pair_native import pair_native_execution
        from .formal_pair_native_batch import bbo_positive_axes
        with pair_native_execution(self.execution):
            return bbo_positive_axes(left, right, values, penalty)

    def component_csr(self, rows, columns, weights, row_ranks, column_ranks):
        from .formal_pair_native import pair_native_execution
        from .formal_pair_native_batch import bbo_component_csr
        started = time.perf_counter()
        with pair_native_execution(self.execution):
            csr = bbo_component_csr(rows, columns, weights, row_ranks, column_ranks)
        self.csr_measurements.append(dict(edges=len(rows), left_nodes=len(row_ranks),
            right_nodes=len(column_ranks), scatter_seconds=time.perf_counter()-started))
        return csr

    def product_ranges(self, values, offsets, groups, kernels, penalty):
        if not self._native_product_ranges:
            return _product_ranges(values, offsets, groups, kernels, penalty)
        from .formal_pair_native import pair_native_execution
        from .formal_pair_native_batch import bbo_product_ranges
        with pair_native_execution(self.execution):
            return bbo_product_ranges(values, offsets, groups, kernels, penalty)

    def _native_call(self,name,*args,**kwargs):
        from .formal_pair_native import pair_native_execution
        started = time.perf_counter() if self.timing is not None else None
        with pair_native_execution(self.execution):
            result = getattr(BboEdgeAccumulator,name)(self,*args,**kwargs)
        if started is not None:
            self.timing[name] = self.timing.get(name, 0.) + time.perf_counter() - started
        return result

    def append(self,*args,**kwargs):
        return self._native_call('append',*args,**kwargs)

    def append_ranges(self,*args,**kwargs):
        return self._native_call('append_ranges',*args,**kwargs)

    def append_event_ranges(self,*args,**kwargs):
        return self._native_call('append_event_ranges',*args,**kwargs)

    def append_indexed_event_ranges(self,*args,**kwargs):
        return self._native_call('append_indexed_event_ranges',*args,**kwargs)


def native_graph_accumulator(storage,manifest, *, packed_slots=True, component_csr=False):
    from .formal_bbo_interval import BboIntervalAccumulator
    if storage.count:
        raise ValueError('原生 BBO 后端在候选消费前绑定')
    if not isinstance(storage,(BboIntervalAccumulator,BboEdgeAccumulator)):
        raise ValueError('原生 BBO 后端不支持此完整图布局')
    native = NativeBboEdgeAccumulator(manifest, packed_slots=packed_slots)
    if component_csr:
        native.csr_measurements = []
        native.unique_csr_builder = native.component_csr
    if isinstance(storage,BboIntervalAccumulator):
        from .formal_pair_native import pair_native_execution
        storage.graph_execution = partial(pair_native_execution, native.execution)
        storage.native_identity = native.native_identity
        storage.product_ranges = native.product_ranges
        storage.single_side_node_codes = native.single_side_node_codes
        storage.component_finder = native.component_finder
        storage.positive_axes = native.positive_axes
        storage.linear_windows = native.linear_windows
        if component_csr:
            storage.csr_measurements = native.csr_measurements
            storage.unique_csr_builder = native.unique_csr_builder
        return storage
    return native


def bind_shared_sparse_assignment(storage, assignment):
    if assignment is None or not assignment.shared_f40:
        raise ValueError('BBO 共用稀疏指派需要已核验的 F40 求解器')
    components = []

    def solve_component(graph):
        # 输入权重已经扣除罚项，按同一顺序给每行添加最小正虚边。
        started = time.perf_counter()
        selected = assignment.solve_f40(graph, 0.0, 0, graph.shape[1])
        components.append(dict(rows=graph.shape[0], columns=graph.shape[1],
            edges=graph.nnz, seconds=time.perf_counter()-started))
        return np.arange(graph.shape[0]), selected

    storage.sparse_solver = solve_component
    return dict(identity=assignment.identity, components=components)


class _BboQuoteAxis(ct.Structure):
    _fields_ = (('sequence',ct.c_void_p),('bid',ct.c_void_p),('ask',ct.c_void_p),
                ('changed',ct.c_void_p*2),('sizes',ct.c_size_t*2),('penalty',ct.c_double),('own',ct.c_uint8))


def _coverage_candidates(prepared):
    return (prepared['is_limit'] & (prepared['old_price'] > 0) & (prepared['starts'] < prepared['stops'])
              & (prepared['submit_ts'] != np.iinfo(np.int64).min)
              & ((prepared['aggressive'] > 0) | (prepared['retreat'] > 0)))


class BboActionCoverage:
    def __init__(self, identity):
        path = Path(identity['path'])
        if sha256(path.read_bytes()).hexdigest() != identity['sha256']:
            raise ValueError('BBO 报价覆盖二进制与试算身份不同')
        self.library = ct.CDLL(str(path))
        self.nominal = self.library.bbo_action_coverage_v1
        pointer = ct.c_void_p
        self.nominal.argtypes = (ct.c_size_t, ct.POINTER(pointer), ct.POINTER(pointer), pointer, pointer)
        self.nominal.restype = ct.c_int
        self.actual = getattr(self.library, 'bbo_action_quote_coverage_v1', None)
        if self.actual is not None:
            self.library.bbo_action_quote_axis_size.restype = ct.c_size_t
            if self.library.bbo_action_quote_axis_size() != ct.sizeof(_BboQuoteAxis):
                raise ValueError('BBO 真实报价窗的原生布局不同')
            self.actual.argtypes = (ct.c_size_t, ct.POINTER(pointer), ct.POINTER(pointer), pointer,
                                    ct.POINTER(_BboQuoteAxis), pointer, pointer)
            self.actual.restype = ct.c_int

    def evaluate(self, prepared, viable, quote_inputs=None, *, nominal=True):
        pointer = ct.c_void_p
        positions = prepared['positions'][viable]
        score = prepared['scores'][positions]
        amplitudes = tuple(np.clip(score * prepared[name][viable], 0., 1.) for name in ('aggressive', 'retreat'))
        integer = tuple(np.ascontiguousarray(array, dtype=np.int64) for array in (
            prepared['new_id'][positions], prepared['old_id'][positions], prepared['action_ts'][viable],
            prepared['action_seq'][viable], prepared['starts'][viable], prepared['stops'][viable]))
        numeric = tuple(np.ascontiguousarray(array, dtype=np.float64) for array in (
            prepared['old_price'][viable], prepared['submit_seq'][viable], prepared['terminal_seq'][viable], *amplitudes))
        buy = np.ascontiguousarray(prepared['buy'][viable], dtype=np.uint8)
        masks = np.empty(len(positions), dtype=np.uint8)
        ints = (pointer*len(integer))(*(array.ctypes.data for array in integer))
        nums = (pointer*len(numeric))(*(array.ctypes.data for array in numeric))
        active = (amplitudes[0] > 0.).astype(np.uint8) | ((amplitudes[1] > 0.).astype(np.uint8) << 1)

        def counts():
            return dict(chase_covered_rows=int(np.count_nonzero(masks & 1)),
                retreat_covered_rows=int(np.count_nonzero(masks & 2)),
                all_active_amplitudes_covered_rows=int(np.count_nonzero((active != 0) & (masks == active))))

        evidence = {}
        if nominal:
            status = self.nominal(len(positions), ints, nums, buy.ctypes.data, masks.ctypes.data)
            if status:
                raise ValueError(f'BBO 同动作报价覆盖检查失败：{status}')
            evidence.update(counts())
        if quote_inputs is not None and self.actual is not None:
            inputs, own, penalty = quote_inputs
            sequence = np.ascontiguousarray(inputs.seq, dtype=np.int64)
            bid = np.ascontiguousarray(inputs.bid, dtype=np.float64)
            ask = np.ascontiguousarray(inputs.ask, dtype=np.float64)
            axes = tuple(np.ascontiguousarray(inputs.changed_axes[side], dtype=np.int64) for side in (False, True))
            quotes = _BboQuoteAxis(sequence.ctypes.data, bid.ctypes.data, ask.ctypes.data,
                (pointer*2)(*(axis.ctypes.data for axis in axes)), (ct.c_size_t*2)(*(len(axis) for axis in axes)),
                float(penalty), int(own))
            checked = np.empty(2, dtype=np.uint64)
            status = self.actual(len(positions), ints, nums, buy.ctypes.data, ct.byref(quotes),
                                 masks.ctypes.data, checked.ctypes.data)
            if status:
                raise ValueError(f'BBO 真实报价窗覆盖检查失败：{status}')
            evidence['actual_quote_coverage'] = dict(**counts(), quotes_examined=int(checked[0]),
                eligible_quotes_for_fully_covered_rows=int(checked[1]))
        return masks, evidence

    def for_graph(self, collector, skipped_products, coverage_evidence):
        if self.actual is None:
            raise ValueError('BBO 原生图试算要求实际报价窗覆盖接口')

        def lane_options(prepared, amplitudes):
            started = time.perf_counter()
            viable = _coverage_candidates(prepared)
            masks, evidence = self.evaluate(prepared, viable, (collector.inputs, collector.own, collector.penalty),
                                            nominal=False)
            coverage_evidence.update(evidence['actual_quote_coverage'])
            candidate_masks = np.zeros(len(viable), dtype=np.uint8)
            candidate_masks[viable] = masks
            options = []
            for lane, (_, _, _, sources) in enumerate(amplitudes):
                covered = (candidate_masks[sources] & (1 << lane)) != 0
                if covered.any():
                    live = ~covered
                    ranks = np.empty(len(sources) + 1, dtype=np.int64)
                    ranks[0] = 0
                    np.cumsum(live, out=ranks[1:])
                    positions = np.flatnonzero(live).astype(np.int64, copy=False)
                    options.append(dict(graph_coverage=(ranks, positions, skipped_products)))
                else:
                    options.append({})
            coverage_evidence['coverage_and_index_seconds'] = time.perf_counter() - started
            return options
        return lane_options


def bbo_replacement_overlap(prepared, coverage=None, quote_inputs=None):
    """Count where the same-replacement action coverage test could apply."""
    if prepared is None:
        return dict(viable_rows=0,replacement_keys=0,action_keys=0,repeated_replacements=0,
                    repeated_action_rows=0,largest_replacement_group=0)
    viable = _coverage_candidates(prepared)
    positions = prepared['positions'][viable]
    keys = pd.DataFrame(dict(replacement=prepared['new_id'][positions],buy=prepared['buy'][viable],
        action_ts=prepared['action_ts'][viable],action_seq=prepared['action_seq'][viable]))
    replacements = keys.groupby(['replacement','buy'],sort=False).size()
    actions = keys.drop_duplicates()
    evidence = dict(viable_rows=len(keys),replacement_keys=len(replacements),action_keys=len(actions),
        repeated_replacements=int((replacements > 1).sum()),repeated_action_rows=len(keys)-len(actions),
        largest_replacement_group=int(replacements.max()) if len(replacements) else 0)
    if coverage is not None:
        _, observed = BboActionCoverage(coverage).evaluate(prepared, viable, quote_inputs)
        evidence.update(coverage_build=coverage, **observed)
    return evidence


class BboSideSink(PairReducerSink):
    first_batch_diagnostic = False
    diagnostic_backend = 'range_index'
    diagnostic_rows = None
    diagnostic_replacements = None
    diagnostic_batch_count = 1
    native_build_manifest = None
    action_coverage = None
    diagnostic_side = None
    diagnostic_pair_orders = None
    _interval_trial = None
    _replacement_sample = None

    def _record_interval_clock_sample(self, arrays, reference, available_rows):
        orders = self.diagnostic_pair_orders
        replacements = np.asarray(arrays.array('replacement_order_id'), dtype=np.int64)
        submitted = _ns(arrays.array('replacement_submit_ts'))
        cancelled = _ns(arrays.array('cancel_ts'))
        nat = np.iinfo(np.int64).min

        def against(ids, reference_times):
            rows = ids.get_indexer(replacements)
            present = rows >= 0
            expected = np.full(len(rows), nat, dtype=np.int64)
            expected[present] = reference_times[rows[present]]
            comparable = (expected != nat) & (submitted != nat)
            difference = submitted[comparable] - expected[comparable]
            return dict(missing_orders=int(np.count_nonzero(~present)),
                comparable_rows=int(np.count_nonzero(comparable)),
                differing_rows=int(np.count_nonzero(difference)),
                minimum_delta_ns=int(difference.min()) if len(difference) else None,
                maximum_delta_ns=int(difference.max()) if len(difference) else None)

        comparable = (submitted != nat) & (cancelled != nat)
        relative = submitted[comparable] - cancelled[comparable]
        if self._interval_trial is None:
            self._interval_trial = []
        self._interval_trial.append(dict(candidate_rows=arrays.num_rows, available_rows=available_rows,
            lifecycle=against(reference.orders.index, reference.inputs.order_projection['submit_ts']),
            prepared_orders=against(pd.Index(orders.order_id), orders.submit_ts_ns),
            missing_candidate_times=int(np.count_nonzero(~comparable)),
            outside_pair_window=int(np.count_nonzero(np.abs(relative) > 3_110_000_000)),
            earliest_relative_ns=int(relative.min()) if len(relative) else None,
            latest_relative_ns=int(relative.max()) if len(relative) else None))
        if len(self._interval_trial) == self.diagnostic_batch_count:
            raise BboBatchDiagnostic(dict(diagnostic=True, factor_production_accepted=False,
                candidate_backend=self.diagnostic_backend, clock_batches=self._interval_trial,
                input_candidate_rows=sum(batch['candidate_rows'] for batch in self._interval_trial)))

    def _diagnostic_pair_sample(self, arrays):
        selection = None
        if self.diagnostic_replacements is not None:
            replacements = arrays.array('replacement_order_id')
            if self._replacement_sample is None:
                ids, counts = np.unique(replacements, return_counts=True)
                ranking = np.lexsort((ids, -counts))
                self._replacement_sample = np.sort(ids[ranking[:self.diagnostic_replacements]])
            selection = np.flatnonzero(np.isin(replacements, self._replacement_sample))[:self.diagnostic_rows]
        elif self.diagnostic_rows is not None and self.diagnostic_rows < arrays.num_rows:
            selection = slice(0, self.diagnostic_rows)
        if selection is not None:
            anchors = arrays.cancel_anchor_position
            arrays = replace(arrays, columns={name: arrays.take_rows(name, selection) for name in arrays.columns},
                cancel_anchor_position=None if anchors is None else anchors[selection])
        return arrays

    def _consume_response_sources(self,view,scored_arrays,response_arrays):
        if not self.first_batch_diagnostic:
            return super()._consume_response_sources(view,scored_arrays,response_arrays)
        from .formal_bbo_matching import BboResponseCollector
        spec, reference = next(iter(self._bbo_collectors.items()))
        arrays = self._diagnostic_pair_sample(scored_arrays[spec.signature])
        if self.diagnostic_backend == 'interval_clock':
            self._record_interval_clock_sample(arrays, reference, view.num_rows)
            return
        if self.diagnostic_backend == 'replacement_overlap':
            started = time.perf_counter()
            overlap = bbo_replacement_overlap(reference.inputs.prepare_pairs(arrays,spec.params),self.action_coverage,
                (reference.inputs,reference.own,reference.penalty))
            raise BboBatchDiagnostic(dict(diagnostic=True,factor_production_accepted=False,
                candidate_backend=self.diagnostic_backend,input_candidate_rows=arrays.num_rows,
                available_batch_rows=view.num_rows,replacement_overlap=overlap,
                observation_seconds=time.perf_counter()-started))
        reference.general_range_index = False
        sparse_components = []
        coverage_comparison = self.diagnostic_backend == 'coverage_graph'
        slot_comparison = self.diagnostic_backend == 'packed_slots'
        interval_comparison = self.diagnostic_backend in BBO_INTERVAL_BACKENDS
        striped_comparison = self.diagnostic_backend == 'interval_striped'
        component_csr = self.diagnostic_backend in ('interval_csr', 'interval_striped')
        compare_matching = interval_comparison or self.diagnostic_backend in ('native_graph', 'coverage_graph', 'packed_slots')
        if self._interval_trial is not None:
            indexed, sparse_components, interval_facts, batch_measurements = self._interval_trial
        else:
            indexed = BboResponseCollector(self._native_artifacts,spec.params,
                inputs=reference.inputs if coverage_comparison or slot_comparison or interval_comparison else None)
            batch_measurements = []
        if compare_matching and self._interval_trial is None:
            if interval_comparison:
                from .formal_bbo_interval import BboIntervalAccumulator, interval_order_bounds, side_interval_geometry
                interval_started = time.perf_counter()
                bounds = interval_order_bounds(indexed.orders,indexed.ts,side=self.diagnostic_side)
                cap = 384_000_000 if self.diagnostic_batch_count == 1 else 768_000_000
                event_sides = (~(indexed.bid_changed if indexed.own else ~indexed.bid_changed)).astype(np.int8)
                sides = indexed.orders['side']
                order_sides = (sides.map({'B': 0, 'S': 1}).fillna(-1).to_numpy(dtype=np.int8))
                full_side_cells = full_side_compatible_cells = cells = 0
                replacement_count = None
                if bounds is not None:
                    starts, stops = bounds
                    full_side_cells = int((stops-starts).sum())
                    geometry = side_interval_geometry(starts, stops, event_sides, order_sides)
                    full_side_compatible_cells = cells = int(geometry[1].sum())
                    if self.diagnostic_batch_count == 1 or self._replacement_sample is not None:
                        replacements = (self._replacement_sample if self._replacement_sample is not None
                            else np.unique(np.asarray(arrays.array('replacement_order_id'), dtype=np.int64)))
                        positions = indexed.orders.index.get_indexer(replacements)
                        present = np.zeros(len(starts), dtype=bool)
                        present[positions[positions >= 0]] = True
                        # 本次消费只有这些替换委托，事件轴和全部匹配候选照常参与。
                        starts[~present] = 0
                        stops[~present] = 0
                        geometry = side_interval_geometry(starts, stops, event_sides, order_sides)
                        cells = int(geometry[1].sum())
                        replacement_count = len(replacements)
                if not 0 < cells <= cap:
                    raise BboBatchDiagnostic(dict(diagnostic=True,factor_production_accepted=False,
                        candidate_backend=self.diagnostic_backend,input_candidate_rows=arrays.num_rows,
                        available_batch_rows=view.num_rows,potential_cells=cells,maximum_cells=cap,
                        full_side_cells=full_side_cells,full_side_compatible_cells=full_side_compatible_cells,
                        sampled_replacement_orders=replacement_count,
                        interval_admitted=False))
                orders = indexed.orders.index.to_numpy(dtype=np.int64)
                indexed._accumulator = BboIntervalAccumulator(orders,
                    *bounds,event_sides,order_sides=order_sides,geometry=geometry,
                    prune_incumbents=self.diagnostic_backend == 'interval_pruned',
                    striped=striped_comparison)
                interval_facts = dict(maximum_cells=cap,full_side_cells=full_side_cells,
                    full_side_compatible_cells=full_side_compatible_cells,
                    sampled_replacement_orders=replacement_count,interval_initialization_seconds=time.perf_counter()-interval_started,
                    interval_slot_bytes=indexed._accumulator.slots.nbytes)
                if striped_comparison:
                    storage = BboIntervalAccumulator(orders, *bounds, event_sides,
                        order_sides=order_sides, geometry=geometry)
                    reference._accumulator = native_graph_accumulator(
                        storage, self.native_build_manifest, component_csr=True)
                else:
                    reference._accumulator = native_graph_accumulator(BboEdgeAccumulator(),self.native_build_manifest)
                    reference._accumulator.supports_range_index = False
                    reference._accumulator.timing = {}
                reference._owns_inputs = False
            indexed._accumulator = native_graph_accumulator(indexed._accumulator,self.native_build_manifest,
                component_csr=component_csr)
            if slot_comparison:
                if not isinstance(indexed._accumulator, NativeBboEdgeAccumulator) or not indexed._accumulator.packed_slot_indices:
                    raise ValueError('BBO slot comparison requires the packed native hash graph')
                reference._accumulator = native_graph_accumulator(reference._accumulator,
                    self.native_build_manifest, packed_slots=False)
                reference._owns_inputs = False
                reference._accumulator.timing = {}
                indexed._accumulator.timing = {}
                prepared = reference.inputs.prepare_pairs(arrays, spec.params)
                if prepared is not None:
                    reference.inputs.prepare_support(prepared)
            if coverage_comparison:
                reference._accumulator = native_graph_accumulator(reference._accumulator,self.native_build_manifest)
                if not isinstance(indexed._accumulator, NativeBboEdgeAccumulator):
                    raise ValueError('BBO 报价覆盖构图试算限定原生哈希图')
                # Compare the same graph traversal with and without the certified pruning.
                reference._accumulator.supports_range_index = False
                indexed._accumulator.supports_range_index = False
                reference._accumulator.timing = {}
                indexed._accumulator.timing = {}
                reference._owns_inputs = False
                started = time.perf_counter()
                prepared = reference.inputs.prepare_pairs(arrays, spec.params)
                if prepared is not None:
                    reference.inputs.prepare_support(prepared)
                preparation_seconds = time.perf_counter() - started
                skipped_products = [0]
                coverage_evidence = {}
                indexed.graph_coverage = BboActionCoverage(self.action_coverage).for_graph(
                    indexed, skipped_products, coverage_evidence)
            from .formal_calibration_assignment_native import current_calibration_assignment
            assignment = current_calibration_assignment()
            if component_csr and (assignment is None or not assignment.shared_f40):
                raise ValueError('BBO CSR 对照需要已核验的 F40 稀疏求解器')
            if assignment is not None and assignment.shared_f40:
                sparse_components = bind_shared_sparse_assignment(indexed._accumulator, assignment)['components']
                if coverage_comparison or slot_comparison or interval_comparison:
                    bind_shared_sparse_assignment(reference._accumulator, assignment)
        elif not compare_matching:
            configure_range_index_comparison(indexed)
        if striped_comparison:
            prepared_at = time.perf_counter()
            prepared = reference.inputs.prepare_pairs(arrays, spec.params)
            if prepared is not None:
                reference.inputs.prepare_support(prepared)
            preparation_seconds = time.perf_counter() - prepared_at

        def consume(collector):
            started, cpu_started = time.perf_counter(), time.process_time()
            collector.consume(arrays)
            return time.perf_counter() - started, time.process_time() - cpu_started

        if striped_comparison and len(batch_measurements) % 2:
            indexed_seconds, indexed_cpu = consume(indexed)
            reference_seconds, reference_cpu = consume(reference)
        else:
            reference_seconds, reference_cpu = consume(reference)
            indexed_seconds, indexed_cpu = consume(indexed)
        input_rows, available_rows = arrays.num_rows, view.num_rows
        if interval_comparison and self.diagnostic_batch_count > 1:
            batch_measurements.append(dict(candidate_rows=input_rows, available_rows=available_rows,
                graph_edges=indexed._accumulator.count, candidate_products=indexed._accumulator.source_count,
                interval_storage=indexed._accumulator.telemetry(),
                reference_seconds=reference_seconds, candidate_seconds=indexed_seconds,
                reference_cpu_seconds=reference_cpu, candidate_cpu_seconds=indexed_cpu,
                **({'shared_preparation_seconds': preparation_seconds} if striped_comparison else {})))
            if len(batch_measurements) < self.diagnostic_batch_count:
                self._interval_trial = (indexed, sparse_components, interval_facts, batch_measurements)
                return
            self._interval_trial = None
            input_rows = sum(row['candidate_rows'] for row in batch_measurements)
            available_rows = sum(row['available_rows'] for row in batch_measurements)
            reference_seconds = sum(row['reference_seconds'] for row in batch_measurements)
            indexed_seconds = sum(row['candidate_seconds'] for row in batch_measurements)
            reference_cpu = sum(row['reference_cpu_seconds'] for row in batch_measurements)
            indexed_cpu = sum(row['candidate_cpu_seconds'] for row in batch_measurements)
        comparison = (compare_complete_graphs(indexed,reference) if interval_comparison
                      else compare_complete_graphs(reference,indexed))
        if interval_comparison:
            comparison.update(**interval_facts,interval_admitted=True,
                interval_storage=indexed._accumulator.telemetry(),
                reference_graph_update_seconds=getattr(reference._accumulator, 'timing', None),
                reference_interval_storage=reference._accumulator.telemetry() if striped_comparison else None,
                component_csr=component_csr)
            if batch_measurements:
                comparison['batch_measurements'] = batch_measurements
            if self._replacement_sample is not None:
                comparison['replacement_sample_sha256'] = sha256(
                    self._replacement_sample.astype('<i8', copy=False).tobytes()).hexdigest()
        if slot_comparison:
            comparison.update(reference_graph_update_seconds=reference._accumulator.timing,
                candidate_graph_update_seconds=indexed._accumulator.timing,
                reference_slot_bytes=reference._accumulator.slots.nbytes,
                candidate_slot_bytes=indexed._accumulator.slots.nbytes)
        if coverage_comparison:
            comparison.update(coverage_evidence=coverage_evidence,
                              shared_candidate_preparation_seconds=preparation_seconds,
                              reference_graph_update_seconds=reference._accumulator.timing,
                              candidate_graph_update_seconds=indexed._accumulator.timing,
                              skipped_graph_products=skipped_products[0],
                              scored_graph_products=indexed._accumulator.source_count-skipped_products[0])
        if compare_matching:
            started = time.perf_counter()
            expected = reference._accumulator.match(reference.ts, reference.seq, reference.penalty)
            reference_matching = time.perf_counter() - started
            started = time.perf_counter()
            actual = indexed._accumulator.match(indexed.ts, indexed.seq, indexed.penalty)
            candidate_matching = time.perf_counter() - started
            pd.testing.assert_frame_equal(expected, actual, check_exact=True)
            comparison.update(matched_edges=len(actual), matching_exact=True,
                shared_sparse_components=sparse_components,
                reference_matching_seconds=reference_matching,
                candidate_matching_seconds=candidate_matching)
            if component_csr:
                comparison['component_csr_measurements'] = indexed._accumulator.csr_measurements
        raise BboBatchDiagnostic(dict(diagnostic=True,factor_production_accepted=False,
            input_candidate_rows=input_rows,available_batch_rows=available_rows,
            reference_seconds=reference_seconds,candidate_seconds=indexed_seconds,
            reference_cpu_seconds=reference_cpu,candidate_cpu_seconds=indexed_cpu,
            candidate_backend=self.diagnostic_backend,
            native_identity=getattr(indexed._accumulator,'native_identity',None),
            reference_accumulator=type(reference._accumulator).__name__,
            reference_traversal=dict(reference.traversal_diagnostics),
            candidate_traversal=dict(indexed.traversal_diagnostics),comparison=comparison))

    def consume_view(self, view):
        super().consume_view(view)
        now = time.monotonic()
        if now - getattr(self, '_memory_observed_at', 0.) >= 30.:
            self._memory_observed_at = now
            self.memory_progress('consume')

    def memory_progress(self, phase):
        from .formal_worker_memory import _resident_bytes
        graphs = [dict(identity=spec.params.registered_logic,
            accumulator=type(collector._accumulator).__name__,general_range_index=collector.general_range_index,
            edges=collector._accumulator.count, retained_bytes=collector.retained_bytes(),
            response_seconds=collector.elapsed,traversal=dict(collector.traversal_diagnostics))
            for spec, collector in self._bbo_collectors.items()]
        print(json.dumps(dict(event='bbo_side_progress', pid=os.getpid(), phase=phase,
            accepted_pairs=self._accepted_pair_rows, graphs=graphs,
            resident_bytes=_resident_bytes())), flush=True)

    def _finish_bbo_results(self):
        self.memory_progress('matching')
        return super()._finish_bbo_results()


def run_bbo_side(source, task):
    from .formal_bbo_checkpoint import load_side,save_side
    previous=load_side(source,task)
    if previous is not None:
        print(json.dumps({k:v for k,v in previous.items() if k not in {'stats','matches','best_positive','telemetry'}},default=str),flush=True)
        return previous
    from .formal_engine import _produce_pair_candidate_source
    from .formal_pair_batch_execution import PairBatchExecution, pair_batch_execution
    from .formal_worker_memory import reclaim_worker_memory
    specification, side = task
    spec = source['bbo_specs'][specification]
    kwargs = source['kwargs']
    prepared = kwargs['prepared_inputs']
    selected = prepared.orders.side_code[prepared.cancels.cancel_old_position] == (1 if side == 0 else -1)
    cancel_sample = None
    percent = source.get('bbo_diagnostic_cancel_start_percent')
    if percent is not None:
        axis = np.flatnonzero(selected)
        if not len(axis):
            raise ValueError('BBO 诊断所选交易侧没有撤单')
        begin = len(axis)*percent//100
        selected = axis[begin:]
        cancel_sample = dict(cancel_start_percent=percent, side_start_position=begin,
            side_cancel_count=len(axis), sampled_axis_count=len(selected),
            original_cancel_positions_sha256=sha256(selected.astype('<i8', copy=False).tobytes()).hexdigest(),
            full_replacement_and_event_context=True)
    cancels = replace(prepared.cancels,
        **{field.name:getattr(prepared.cancels, field.name)[selected] for field in fields(prepared.cancels)})
    plan = PairReductionPlan((spec.signature,), bbo_specs=(spec,))
    started, cpu = time.perf_counter(), time.process_time()
    sink = BboSideSink(plan, response_execution_mode='optimized')
    sink.bind_context(source['context'])
    sink.first_batch_diagnostic = source.get('bbo_first_batch_diagnostic',False)
    sink.diagnostic_backend = source.get('bbo_diagnostic_backend','range_index')
    sink.diagnostic_rows = source.get('bbo_diagnostic_rows')
    sink.diagnostic_replacements = source.get('bbo_diagnostic_replacements')
    sink.diagnostic_batch_count = source.get('bbo_diagnostic_batch_count', 1)
    sink.diagnostic_side = 'B' if side == 0 else 'S'
    sink.diagnostic_pair_orders = prepared.orders if sink.diagnostic_backend == 'interval_clock' else None
    sink.action_coverage = source.get('bbo_action_coverage')
    sink.native_build_manifest = source.get('bbo_native_build_manifest')
    native_identity = None
    shared_assignment = None
    csr_measurements = []
    if sink.native_build_manifest and not sink.first_batch_diagnostic:
        use_shared_assignment = source.get('bbo_shared_assignment') is not None
        for collector in sink._bbo_collectors.values():
            collector._accumulator = native_graph_accumulator(collector._accumulator,sink.native_build_manifest,
                component_csr=use_shared_assignment)
            native_identity = getattr(collector._accumulator,'native_identity',None)
            if use_shared_assignment:
                csr_measurements.append(collector._accumulator.csr_measurements)
                from .formal_calibration_assignment_native import current_calibration_assignment
                assignment = current_calibration_assignment()
                shared_assignment = bind_shared_sparse_assignment(collector._accumulator, assignment)
                if shared_assignment['identity'] != source['bbo_shared_assignment']:
                    raise ValueError('BBO 子进程稀疏指派构建与父进程不一致')
    try:
        with pair_batch_execution(PairBatchExecution()):
            value = _produce_pair_candidate_source(source['lifecycle'], source['prestate'],
                pair_candidate_sinks=(sink,), **dict(kwargs, prepared_inputs=replace(prepared, cancels=cancels)))
        result = value._pair_reduction_result.bbo_results[spec.identity]
        if not result.matches.empty and not result.matches.side.eq('B' if side == 0 else 'S').all():
            raise ValueError('BBO 买卖侧分区含另一侧的匹配')
        row = dict(specification=specification, side='B' if side == 0 else 'S', pid=os.getpid(),
            stats=value.stats, matches=result.matches, best_positive=result.best_positive,
            telemetry=dict(result.telemetry), transferred_graph_edges=0,
            matching_seconds=result.telemetry['matching_seconds'],
            response_seconds=result.telemetry['response_seconds'],
            graph_edges=result.telemetry['matching_graph_edges'],
            traversal=dict(result.telemetry['traversal_diagnostics']),
            native_graph_identity=native_identity,
            wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)
        if shared_assignment is not None:
            row['shared_sparse_assignment'] = shared_assignment
            row['component_csr_measurements'] = [entry for batch in csr_measurements for entry in batch]
        save_side(source,task,row)
        print(json.dumps({k:v for k,v in row.items() if k not in {'stats','matches','best_positive','telemetry'}},
            default=str), flush=True)
        return row
    except BboBatchDiagnostic as error:
        evidence = dict(cancel_sample=cancel_sample) if cancel_sample is not None else {}
        return dict(error.record,specification=specification,side='B' if side==0 else 'S',pid=os.getpid(),**evidence)
    finally:
        del sink
        reclaim_worker_memory()


def merge_bbo_sides(rows):
    from .formal_bbo_matching import BboMatchingResult
    if [row['side'] for row in rows] != ['B', 'S']:
        raise ValueError('BBO 完整买卖侧分区缺失或顺序错误')
    counts = ('positive_response_candidates', 'penalty_rejected_candidates',
        'matching_graph_edges', 'matched_edges', 'response_seconds', 'matching_seconds')
    telemetry = dict(rows[0]['telemetry'])
    for name in counts:
        telemetry[name] = sum(row['telemetry'][name] for row in rows)
    for name in ('traversal_diagnostics', 'action_diagnostics'):
        telemetry[name] = {key:sum(row['telemetry'][name][key] for row in rows)
            for key in telemetry[name]}
    telemetry['graph_storage'] = dict(mode='complete_side_matching',
        partitions=[row['telemetry']['graph_storage'] for row in rows])
    matches = pd.concat([row['matches'] for row in rows], ignore_index=True)
    best = np.concatenate([row['best_positive'] for row in rows])
    return BboMatchingResult(matches, best, telemetry)
