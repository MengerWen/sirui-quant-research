"""按独立的规格和买卖侧求完整 BBO 匹配，只向父进程传回匹配结果。"""
from dataclasses import fields, replace
import json
import os
import time

import numpy as np
import pandas as pd

from .formal_pair_reducers import PairReducerSink, PairReductionPlan
from .formal_bbo_matching import BboEdgeAccumulator, _edge_slot, njit


class BboBatchDiagnostic(RuntimeError):
    def __init__(self, record):
        self.record = record
        super().__init__('BBO 首批完整图对照结束；没有生产因子结果')


def _same_graph_rows(data, score_bits, count, other, other_bits, slots):
    for row in range(count):
        slot = _edge_slot(data[0,row],data[1,row],data[2,row],len(slots)-1)
        position = slots[slot]
        while position >= 0 and (other[0,position]!=data[0,row]
                or other[1,position]!=data[1,row] or other[2,position]!=data[2,row]):
            slot = (slot+1)&(len(slots)-1)
            position = slots[slot]
        if position < 0 or score_bits[row] != other_bits[position]:
            return False
        for column in range(9):
            if data[column,row] != other[column,position]:
                return False
    return True


_same_graph_rows = njit(cache=True)(_same_graph_rows) if njit else _same_graph_rows


def compare_complete_graphs(reference, indexed):
    left = reference._accumulator
    left = left._complete_graph() if hasattr(left,'_complete_graph') else left
    right = indexed._accumulator
    if not isinstance(right,BboEdgeAccumulator):
        raise ValueError('范围索引对照要求完整哈希目标图')
    passed = (left.count == right.count and reference._accumulator.source_count==right.source_count
        and reference.positive_count==indexed.positive_count and reference.rejected_count==indexed.rejected_count
        and np.array_equal(reference.best.view(np.uint64),indexed.best.view(np.uint64))
        and _same_graph_rows(left.data,left.scores.view(np.uint64),left.count,
            right.data,right.scores.view(np.uint64),right.slots))
    if not passed:
        raise ValueError('BBO 范围索引改变完整图、响应支持或获胜来源')
    return dict(passed=True,compared_graph_edges=left.count,
        compared_candidate_products=reference._accumulator.source_count,all_nine_integer_columns=True,
        float_bits_exact=True,source_ordinals_exact=True,best_support_exact=True)


def configure_general_index(collector,minimum_density=None):
    from . import formal_bbo_matching as matching
    collector.general_range_index = True
    collector.range_index_min_density = (min(1,matching._INDEXED_MIN_DENSITY)
        if minimum_density is None else minimum_density)
    collector._accumulator = BboEdgeAccumulator()


class BboSideSink(PairReducerSink):
    first_batch_diagnostic = False

    def _consume_response_sources(self,view,scored_arrays,response_arrays):
        if not self.first_batch_diagnostic:
            return super()._consume_response_sources(view,scored_arrays,response_arrays)
        from .formal_bbo_matching import BboResponseCollector
        spec, reference = next(iter(self._bbo_collectors.items()))
        arrays = scored_arrays[spec.signature]
        reference.general_range_index = False
        started = time.perf_counter()
        reference.consume(arrays)
        reference_seconds = time.perf_counter()-started
        indexed = BboResponseCollector(self._native_artifacts,spec.params)
        configure_general_index(indexed,minimum_density=0)
        started = time.perf_counter()
        indexed.consume(arrays)
        indexed_seconds = time.perf_counter()-started
        comparison = compare_complete_graphs(reference,indexed)
        raise BboBatchDiagnostic(dict(diagnostic=True,factor_production_accepted=False,
            input_candidate_rows=view.num_rows,reference_seconds=reference_seconds,indexed_seconds=indexed_seconds,
            reference_accumulator=type(reference._accumulator).__name__,
            reference_traversal=dict(reference.traversal_diagnostics),
            indexed_traversal=dict(indexed.traversal_diagnostics),comparison=comparison))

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
    from .formal_engine import _produce_pair_candidate_source
    from .formal_pair_batch_execution import PairBatchExecution, pair_batch_execution
    from .formal_worker_memory import reclaim_worker_memory
    specification, side = task
    spec = source['bbo_specs'][specification]
    kwargs = source['kwargs']
    prepared = kwargs['prepared_inputs']
    selected = prepared.orders.side_code[prepared.cancels.cancel_old_position] == (1 if side == 0 else -1)
    cancels = replace(prepared.cancels,
        **{field.name:getattr(prepared.cancels, field.name)[selected] for field in fields(prepared.cancels)})
    plan = PairReductionPlan((spec.signature,), bbo_specs=(spec,))
    started, cpu = time.perf_counter(), time.process_time()
    sink = BboSideSink(plan, response_execution_mode='optimized')
    sink.bind_context(source['context'])
    sink.first_batch_diagnostic = source.get('bbo_first_batch_diagnostic',False)
    if source.get('bbo_general_range_index',False) and not sink.first_batch_diagnostic:
        for collector in sink._bbo_collectors.values():
            configure_general_index(collector)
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
            wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)
        print(json.dumps({k:v for k,v in row.items() if k not in {'stats','matches','best_positive','telemetry'}},
            default=str), flush=True)
        return row
    except BboBatchDiagnostic as error:
        return dict(error.record,specification=specification,side='B' if side==0 else 'S',pid=os.getpid())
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
