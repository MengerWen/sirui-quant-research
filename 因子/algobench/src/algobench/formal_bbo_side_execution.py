"""按独立的规格和买卖侧求完整 BBO 匹配，只向父进程传回匹配结果。"""
from dataclasses import fields, replace
import json
import os
import time

import numpy as np
import pandas as pd

from .formal_pair_reducers import PairReducerSink, PairReductionPlan


class BboSideSink(PairReducerSink):
    def consume_view(self, view):
        super().consume_view(view)
        now = time.monotonic()
        if now - getattr(self, '_memory_observed_at', 0.) >= 30.:
            self._memory_observed_at = now
            self.memory_progress('consume')

    def memory_progress(self, phase):
        from .formal_worker_memory import _resident_bytes
        graphs = [dict(identity=spec.params.registered_logic,
            edges=collector._accumulator.count, retained_bytes=collector.retained_bytes())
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
            wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)
        print(json.dumps({k:v for k,v in row.items() if k not in {'stats','matches','best_positive','telemetry'}},
            default=str), flush=True)
        return row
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
