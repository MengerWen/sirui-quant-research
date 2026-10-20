"""在候选批进入正式在线归约前，按公开资格分开A和三值候选域。"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np

from .formal_pair_reducers import PairReducerSink, PairReductionPlan
from .formal_pair_stream import ReducedPairCandidateSource
from .formal_pairing import PairCandidateBatchView
from .visible_candidate_policy import _A_PAIR_LOGICS
from .visible_order_predicates import Truth
from .visible_response_execution import VisibleResponseBatchEvaluator


@dataclass
class VisibleReductionBundle:
    scopes: dict
    telemetry_details: dict


class VisibleReducedPairSource(ReducedPairCandidateSource):
    def __init__(self, *, summary, bundle, policy, telemetry, date, code):
        self.summary, self.bundle, self.policy = summary, bundle, policy
        self._pair_scoring_mode = 'stream'
        self._stream_telemetry = telemetry
        self.date, self.code = date, code

    @property
    def _pair_reduction_result(self):
        if self.bundle is None:
            return None
        scope = self.policy.cache_group
        if scope not in self.bundle.scopes and not self.policy.member and len(self.bundle.scopes) == 1:
            return next(iter(self.bundle.scopes.values()))
        return self.bundle.scopes[scope]

    def close(self, *, remove_owned_staging=True):
        self.bundle = None


class VisiblePairReducerSink(PairReducerSink):
    """每个域复用一个正式PairReducerSink，不重写任何评分或匹配。"""
    def __init__(self, values, *, policy, response_execution_mode='optimized', capture_exactness_evidence=False,
                 enable_adaptive_response_prelookup=False):
        values = tuple(values)
        self.policy = policy
        self.plan = PairReductionPlan.from_parameter_specs(values)
        scopes = defaultdict(list)
        for logic, params in values:
            scope = (policy.scope_for(logic, params) if hasattr(policy, 'scope_for') else
                'A' if policy.version == 1 or logic in _A_PAIR_LOGICS else 'three-valued')
            scopes[scope].append((logic,params))
            if hasattr(policy, 'classic_scales'):
                key = (params.c_price, params.c_quantity_reduction, params.c_queue_improvement)
                theta = float(params.theta_marketability_ticks)
                if key in policy.classic_scales and policy.classic_scales[key] != theta:
                    raise ValueError('v3 response signature has conflicting marketability scales')
                policy.classic_scales[key] = theta
        self.sinks = {scope:PairReducerSink(PairReductionPlan.from_parameter_specs(specs),
            response_execution_mode=response_execution_mode,
            capture_exactness_evidence=capture_exactness_evidence,
            enable_adaptive_response_prelookup=False) for scope,specs in scopes.items()}
        self.response_execution_mode = response_execution_mode
        self.result = None
        self._pair_stock_context = None
        self.policy.stream_decision_counts = defaultdict(Counter)
        self.accepted_batches = self.accepted_rows = 0

    @property
    def pair_stock_context(self):
        return self._pair_stock_context

    def set_telemetry_enabled(self, enabled):
        for sink in self.sinks.values():
            sink.set_telemetry_enabled(enabled)

    def bind_context(self, artifacts):
        for sink in self.sinks.values():
            sink.bind_context(artifacts)
            self._pair_stock_context = sink.pair_stock_context
            if sink._response_evaluator is not None:
                sink._response_evaluator = VisibleResponseBatchEvaluator(pure_ids=self.policy.pure_ids,
                    policy=self.policy,
                    context=sink.pair_stock_context, plan=sink.plan.response_plan,
                    execution_mode=self.response_execution_mode, enable_edge_pruning=False,
                    enable_adaptive_prelookup=False)

    def begin(self, *, schema, metadata):
        for sink in self.sinks.values():
            sink.begin(schema=schema,metadata=metadata)

    def consume(self, batch):
        self.consume_view(PairCandidateBatchView.create(batch,metadata={}))

    def consume_view(self, view):
        self.accepted_batches += 1
        self.accepted_rows += view.num_rows
        if hasattr(self.policy, 'prepare_pairs'):
            view = PairCandidateBatchView.from_arrays(self.policy.prepare_pairs(
                {name: view.array(name) for name in view.column_names}), metadata=view.metadata)
        positions = self.policy._pure_index.get_indexer(view.array('replacement_order_id'))
        pure = positions >= 0
        decisions = np.ones(view.num_rows,dtype=np.int8)
        decisions[pure] = self.policy._certificate_array[positions[pure]]
        sequences = view.array('sequence_mode')
        for sequence in ('cancel_first','replace_first'):
            selected = pure & (sequences == sequence)
            counter = self.policy.stream_decision_counts[sequence]
            for decision in Truth:
                counter[decision.name] += int(np.count_nonzero(selected & (decisions == int(decision))))
        for scope,sink in self.sinks.items():
            keep = ~pure if scope == 'A' else decisions == int(Truth.TRUE)
            if np.all(keep):
                filtered = view
            else:
                filtered = PairCandidateBatchView.from_arrays(
                    {name:view.array(name)[keep] for name in view.column_names},metadata=view.metadata)
            sink.consume_view(filtered)

    def finish(self, *, stats):
        scopes = {scope:sink.finish(stats=stats) for scope,sink in self.sinks.items()}
        details = dict(accepted_batch_count=self.accepted_batches, accepted_pair_rows=self.accepted_rows,
            retained_bytes=self.retained_bytes(), visible_scopes={scope:sink.telemetry_details() for scope,sink in self.sinks.items()})
        self.result = VisibleReductionBundle(scopes=scopes,telemetry_details=details)
        return self.result

    def abort(self, error):
        for sink in self.sinks.values():
            sink.abort(error)
        self.result = None

    def retained_bytes(self):
        return sum(sink.retained_bytes() for sink in self.sinks.values())

    def telemetry_phase_seconds(self):
        total = Counter()
        for sink in self.sinks.values():
            total.update(sink.telemetry_phase_seconds())
        return dict(total)


def record_online_qualification(params, *, times=1):
    from .visible_candidate_policy import active_policy
    policy = active_policy()
    if policy is None or not policy.online_pair_reduction:
        return
    sequence = params.sequence.removeprefix('seq_')
    modes = ('cancel_first','replace_first') if sequence == 'both' else (sequence,)
    total = Counter()
    for mode in modes:
        total.update(policy.stream_decision_counts[mode])
    if not sum(total.values()):
        return
    counts = policy.counts[policy.member]
    if policy.cache_group == 'A':
        n = sum(total.values())*times
        counts['FALSE'] += n
        counts['requires_A_excluded'] += n
    else:
        for name,value in total.items():
            counts[name] += value*times
