"""可见候选复用正式响应批评分器，保留参考路径用于逐位审计。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .formal_pair_reducers import PairScoreSignature
from .formal_response_engine import (
    ResponseBatchEvaluator, ResponseActionProfileSignature, ResponseComputeGroup,
    ResponseKernelSignature, ResponseOutputSpec, ResponseReductionPlan, ResponseRuleSpec,
    build_pair_stock_context,
)


class VisibleResponseBatchEvaluator(ResponseBatchEvaluator):
    def __init__(self, *, pure_ids, policy=None, **kwargs):
        self.pure_ids = np.asarray(sorted(pure_ids), dtype=np.int64)
        self.policy = policy
        super().__init__(**kwargs)

    def _batch_action_profiles(self, **kwargs):
        profiles = super()._batch_action_profiles(**kwargs)
        if self.policy is not None and hasattr(self.policy, 'classic_profiles'):
            return self.policy.classic_profiles(profiles, self.context, kwargs)
        pure = np.isin(kwargs['replacement_ids'], self.pure_ids)
        if np.any(pure):
            for aggressive, retreat, queue in profiles.values():
                queue[pure] = 0.0
        return profiles


def build_visible_response_transform(artifacts, params, *, rules, policy):
    """只替换执行方式；候选资格过滤仍先于本函数和local-best。"""
    context = artifacts.pair_stock_context or build_pair_stock_context(artifacts)
    if hasattr(policy, 'classic_scales'):
        policy.classic_scales[(params.c_price, params.c_quantity_reduction,
                               params.c_queue_improvement)] = float(params.theta_marketability_ticks)
    pair = PairScoreSignature.from_parameters(params, include_price=False)
    kernel = ResponseKernelSignature.from_parameters(params)
    profile = ResponseActionProfileSignature(semantics='replacement_action_profile_v1',
        c_price=float(params.c_price), c_quantity_reduction=float(params.c_quantity_reduction),
        c_queue_improvement=float(params.c_queue_improvement))
    specs = tuple(ResponseRuleSpec(*rule) for rule in rules)
    group = ResponseComputeGroup(base_logic='visible_response', evaluator='market_impact_exact_v1',
        pair_score_signature=pair.cache_key, kernel_signature=kernel,
        action_profile_signature=profile, rule_specs=specs)
    identity = ('visible_response',)
    plan = ResponseReductionPlan(kernel_signatures=(kernel,), rule_specs=specs,
        compute_groups=(group,), outputs=(ResponseOutputSpec(output_identity=identity,
            base_logic='visible_response', registered_logic=str(params.registered_logic), compute_group=group),))
    evaluator = VisibleResponseBatchEvaluator(pure_ids=policy.pure_ids, policy=policy, context=context,
        plan=plan, execution_mode='optimized', enable_edge_pruning=False,
        enable_adaptive_prelookup=False)

    def transform(batch):
        result = evaluator.evaluate(None, {pair: batch})[identity]
        if result.source_edge_positions is not None or len(result.edge_score) != len(batch):
            raise ValueError('visible response transform requires a full aligned batch')
        batch['edge_score'] = result.edge_score
        batch['response_action_ts'] = pd.to_datetime(result.response_action_ts_ns, unit='ns')
        batch['response_source'] = np.asarray(result.source_labels, dtype=object)[result.response_source_code]
        return batch
    return transform
